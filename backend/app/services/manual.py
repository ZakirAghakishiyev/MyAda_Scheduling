from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.clients.location import RoomDto, fetch_rooms
from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.db.models import ScheduledSession, ScheduleRun, ScheduleRunStatus, UnscheduledLesson
from app.scheduler.timeslots import TIMESLOT_BY_ID
from app.schemas.schedule import (
    SessionAssignRequest,
    SessionOptionsResponse,
    SessionOut,
    SessionPatchRequest,
)
from app.services import audit as audit_service
from app.services.room_labels import enrich_sessions_to_out, format_room_display
from app.services.schedule_query import get_run_or_404

# Manual edit/assign may use a room up to this many seats under enrollment.
CAPACITY_SHORTFALL_ALLOWANCE = 5


def _rooms_by_id(rooms: list[RoomDto]) -> dict[int, RoomDto]:
    return {r.id: r for r in rooms}


def _room_meets_enrollment(capacity: int, enrollment: int) -> bool:
    """True if room capacity is enough, or at most CAPACITY_SHORTFALL_ALLOWANCE short."""
    if enrollment <= 0:
        return True
    return capacity + CAPACITY_SHORTFALL_ALLOWANCE >= enrollment


def _assert_room_capacity(capacity: int, enrollment: int) -> None:
    if _room_meets_enrollment(capacity, enrollment):
        return
    raise ConflictError(
        f"Room capacity {capacity} is more than {CAPACITY_SHORTFALL_ALLOWANCE} "
        f"below required enrollment ({enrollment})"
    )


def _session_snapshot(s: ScheduledSession) -> dict:
    return {
        "room_id": s.room_id,
        "room_name": s.room_name,
        "timeslot_id": s.timeslot_id,
        "day": s.day,
        "start_time": s.start_time,
        "end_time": s.end_time,
    }


def _require_editable_run(run: ScheduleRun) -> None:
    if run.status not in (ScheduleRunStatus.completed.value, ScheduleRunStatus.published.value):
        raise ValidationAppError("Schedule run must be completed or published to edit sessions")


def _get_unscheduled_or_404(
    db: Session, schedule_run_id: int, unscheduled_id: int
) -> UnscheduledLesson:
    row = db.execute(
        select(UnscheduledLesson).where(
            UnscheduledLesson.id == unscheduled_id,
            UnscheduledLesson.schedule_run_id == schedule_run_id,
        )
    ).scalar_one_or_none()
    if not row:
        raise NotFoundError("Unscheduled lesson not found")
    return row


def _partial_slot_id(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    raw = item.get("slot_id", item.get("timeslot_id"))
    return str(raw) if raw is not None else None


def _collect_blocked_slots(
    sessions: list[ScheduledSession],
    unscheduled_rows: list[UnscheduledLesson],
) -> tuple[set[tuple[str, str]], set[tuple[int, str]]]:
    """Return (instructor, timeslot) and (room_id, timeslot) pairs already taken."""
    blocked_inst: set[tuple[str, str]] = set()
    blocked_room: set[tuple[int, str]] = set()
    for o in sessions:
        if o.instructor_user_id:
            blocked_inst.add((o.instructor_user_id, o.timeslot_id))
        blocked_room.add((o.room_id, o.timeslot_id))
    for u in unscheduled_rows:
        for item in u.partial_sessions or []:
            if not isinstance(item, dict):
                continue
            slot_id = _partial_slot_id(item)
            if not slot_id:
                continue
            if u.instructor_user_id:
                blocked_inst.add((u.instructor_user_id, slot_id))
            rid = item.get("room_id")
            if isinstance(rid, int):
                blocked_room.add((rid, slot_id))
    return blocked_inst, blocked_room


def _lesson_occupied_slots(
    sessions: list[ScheduledSession],
    uns: UnscheduledLesson,
) -> set[str]:
    occupied = {s.timeslot_id for s in sessions if s.lesson_id == uns.lesson_id}
    for item in uns.partial_sessions or []:
        slot_id = _partial_slot_id(item)
        if slot_id:
            occupied.add(slot_id)
    return occupied


def _partial_dict_for_placement(
    *,
    timeslot_id: str,
    slot: dict[str, str],
    room: RoomDto,
    preference_match: bool = False,
) -> dict[str, Any]:
    return {
        "slot_id": timeslot_id,
        "day": slot["day"],
        "start": slot["start"],
        "end": slot["end"],
        "room_id": room.id,
        "room_name": format_room_display(room),
        "room_capacity": room.capacity,
        "preference_match": preference_match,
    }


def _promote_partials_to_sessions(
    db: Session,
    *,
    run: ScheduleRun,
    uns: UnscheduledLesson,
    rooms_by_id: dict[int, RoomDto],
) -> int:
    """
    Persist solver partial placements that exist only in JSONB as scheduled_sessions.
    Returns how many new session rows were created.
    """
    existing = db.execute(
        select(ScheduledSession).where(
            ScheduledSession.schedule_run_id == run.id,
            ScheduledSession.lesson_id == uns.lesson_id,
        )
    ).scalars().all()
    existing_slots = {s.timeslot_id for s in existing}
    next_seq = max((s.sequence_index for s in existing), default=-1) + 1
    created = 0
    for item in uns.partial_sessions or []:
        if not isinstance(item, dict):
            continue
        slot_id = _partial_slot_id(item)
        if not slot_id or slot_id in existing_slots:
            continue
        slot = TIMESLOT_BY_ID.get(slot_id)
        rid = item.get("room_id")
        if not slot or not isinstance(rid, int) or rid not in rooms_by_id:
            continue
        room = rooms_by_id[rid]
        db.add(
            ScheduledSession(
                schedule_run_id=run.id,
                lesson_id=uns.lesson_id,
                instructor_user_id=uns.instructor_user_id,
                room_id=rid,
                room_name=format_room_display(room),
                timeslot_id=slot_id,
                day=str(item.get("day") or slot["day"]),
                start_time=str(item.get("start") or slot["start"]),
                end_time=str(item.get("end") or slot["end"]),
                preference_match=bool(item.get("preference_match", False)),
                sequence_index=next_seq,
                course_code=uns.course_code,
                course_title=uns.course_title,
                crn=uns.crn,
                enrollment=uns.enrollment,
                room_capacity=int(item.get("room_capacity") or room.capacity),
            )
        )
        existing_slots.add(slot_id)
        next_seq += 1
        created += 1
    if created:
        db.flush()
    return created


def _bump_run_summary(
    run: ScheduleRun,
    *,
    sessions_added: int,
    lesson_fully_scheduled: bool,
) -> None:
    if not run.summary or not isinstance(run.summary, dict):
        return
    summary = dict(run.summary)
    summary["scheduled_session_count"] = int(summary.get("scheduled_session_count", 0)) + sessions_added
    if lesson_fully_scheduled:
        summary["unscheduled_lesson_count"] = max(
            0, int(summary.get("unscheduled_lesson_count", 0)) - 1
        )
        summary["scheduled_lesson_count"] = int(summary.get("scheduled_lesson_count", 0)) + 1
    run.summary = summary


def patch_session(
    db: Session,
    schedule_run_id: int,
    session_id: int,
    body: SessionPatchRequest,
    actor_user_id: str,
) -> SessionOut:
    run = get_run_or_404(db, schedule_run_id)
    _require_editable_run(run)

    if body.room_id is None and body.timeslot_id is None:
        raise ValidationAppError("Provide room_id and/or timeslot_id")

    sess = db.execute(
        select(ScheduledSession).where(
            ScheduledSession.id == session_id,
            ScheduledSession.schedule_run_id == schedule_run_id,
        )
    ).scalar_one_or_none()
    if not sess:
        raise NotFoundError("Session not found")

    rooms = fetch_rooms()
    rmap = _rooms_by_id(rooms)

    new_room_id = body.room_id if body.room_id is not None else sess.room_id
    new_timeslot_id = body.timeslot_id if body.timeslot_id is not None else sess.timeslot_id

    if new_room_id not in rmap:
        raise ValidationAppError(f"Unknown room_id: {new_room_id}")
    slot = TIMESLOT_BY_ID.get(new_timeslot_id)
    if not slot:
        raise ValidationAppError(f"Unknown timeslot_id: {new_timeslot_id}")

    room = rmap[new_room_id]
    need = sess.enrollment if sess.enrollment > 0 else 0
    _assert_room_capacity(room.capacity, need)

    others = db.execute(
        select(ScheduledSession).where(
            ScheduledSession.schedule_run_id == schedule_run_id,
            ScheduledSession.id != session_id,
        )
    ).scalars().all()
    unscheduled_rows = db.execute(
        select(UnscheduledLesson).where(UnscheduledLesson.schedule_run_id == schedule_run_id)
    ).scalars().all()
    blocked_inst, blocked_room = _collect_blocked_slots(others, unscheduled_rows)
    if sess.instructor_user_id and (sess.instructor_user_id, new_timeslot_id) in blocked_inst:
        raise ConflictError("Instructor already has another session in this timeslot")
    if (new_room_id, new_timeslot_id) in blocked_room:
        raise ConflictError("Room is already booked for this timeslot")

    before = _session_snapshot(sess)

    sess.room_id = new_room_id
    sess.room_name = format_room_display(room)
    sess.timeslot_id = new_timeslot_id
    sess.day = slot["day"]
    sess.start_time = slot["start"]
    sess.end_time = slot["end"]
    sess.room_capacity = room.capacity

    after = _session_snapshot(sess)

    audit_service.log_change(
        db,
        schedule_run_id=schedule_run_id,
        session_id=session_id,
        actor_user_id=actor_user_id,
        action="manual_patch",
        before_state=before,
        after_state=after,
    )
    db.commit()
    db.refresh(sess)
    return enrich_sessions_to_out([sess], rooms)[0]


def session_options(
    db: Session, schedule_run_id: int, session_id: int
) -> SessionOptionsResponse:
    run = get_run_or_404(db, schedule_run_id)
    _require_editable_run(run)

    sess = db.execute(
        select(ScheduledSession).where(
            ScheduledSession.id == session_id,
            ScheduledSession.schedule_run_id == schedule_run_id,
        )
    ).scalar_one_or_none()
    if not sess:
        raise NotFoundError("Session not found")

    rooms = fetch_rooms()
    others = db.execute(
        select(ScheduledSession).where(
            ScheduledSession.schedule_run_id == schedule_run_id,
            ScheduledSession.id != session_id,
        )
    ).scalars().all()
    unscheduled_rows = db.execute(
        select(UnscheduledLesson).where(UnscheduledLesson.schedule_run_id == schedule_run_id)
    ).scalars().all()
    blocked_inst_slots, blocked_room_slots = _collect_blocked_slots(others, unscheduled_rows)

    need = sess.enrollment if sess.enrollment > 0 else 0
    options: list[dict] = []
    for ts_id, slot in TIMESLOT_BY_ID.items():
        for room in sorted(rooms, key=lambda r: r.capacity):
            if not _room_meets_enrollment(room.capacity, need):
                continue
            if sess.instructor_user_id and (sess.instructor_user_id, ts_id) in blocked_inst_slots:
                continue
            if (room.id, ts_id) in blocked_room_slots:
                continue
            options.append(
                {
                    "room_id": room.id,
                    "room_name": format_room_display(room),
                    "room_capacity": room.capacity,
                    "timeslot_id": ts_id,
                    "day": slot["day"],
                    "start": slot["start"],
                    "end": slot["end"],
                }
            )

    return SessionOptionsResponse(options=options)


def unscheduled_options(
    db: Session, schedule_run_id: int, unscheduled_id: int
) -> SessionOptionsResponse:
    run = get_run_or_404(db, schedule_run_id)
    _require_editable_run(run)
    uns = _get_unscheduled_or_404(db, schedule_run_id, unscheduled_id)

    if uns.sessions_assigned >= uns.sessions_needed:
        return SessionOptionsResponse(options=[])

    rooms = fetch_rooms()
    sessions = db.execute(
        select(ScheduledSession).where(ScheduledSession.schedule_run_id == schedule_run_id)
    ).scalars().all()
    unscheduled_rows = db.execute(
        select(UnscheduledLesson).where(UnscheduledLesson.schedule_run_id == schedule_run_id)
    ).scalars().all()
    blocked_inst_slots, blocked_room_slots = _collect_blocked_slots(sessions, unscheduled_rows)
    lesson_slots = _lesson_occupied_slots(sessions, uns)

    need = uns.enrollment if uns.enrollment > 0 else 0
    options: list[dict] = []
    for ts_id, slot in TIMESLOT_BY_ID.items():
        if ts_id in lesson_slots:
            continue
        for room in sorted(rooms, key=lambda r: r.capacity):
            if not _room_meets_enrollment(room.capacity, need):
                continue
            if uns.instructor_user_id and (uns.instructor_user_id, ts_id) in blocked_inst_slots:
                continue
            if (room.id, ts_id) in blocked_room_slots:
                continue
            options.append(
                {
                    "room_id": room.id,
                    "room_name": format_room_display(room),
                    "room_capacity": room.capacity,
                    "timeslot_id": ts_id,
                    "day": slot["day"],
                    "start": slot["start"],
                    "end": slot["end"],
                }
            )

    return SessionOptionsResponse(options=options)


def assign_unscheduled(
    db: Session,
    schedule_run_id: int,
    unscheduled_id: int,
    body: SessionAssignRequest,
    actor_user_id: str,
) -> SessionOut:
    run = get_run_or_404(db, schedule_run_id)
    _require_editable_run(run)
    uns = _get_unscheduled_or_404(db, schedule_run_id, unscheduled_id)

    if uns.sessions_assigned >= uns.sessions_needed:
        raise ConflictError("Lesson is already fully scheduled")

    rooms = fetch_rooms()
    rmap = _rooms_by_id(rooms)

    if body.room_id not in rmap:
        raise ValidationAppError(f"Unknown room_id: {body.room_id}")
    slot = TIMESLOT_BY_ID.get(body.timeslot_id)
    if not slot:
        raise ValidationAppError(f"Unknown timeslot_id: {body.timeslot_id}")

    room = rmap[body.room_id]
    need = uns.enrollment if uns.enrollment > 0 else 0
    _assert_room_capacity(room.capacity, need)

    promoted = _promote_partials_to_sessions(db, run=run, uns=uns, rooms_by_id=rmap)

    sessions = db.execute(
        select(ScheduledSession).where(ScheduledSession.schedule_run_id == schedule_run_id)
    ).scalars().all()
    unscheduled_rows = db.execute(
        select(UnscheduledLesson).where(UnscheduledLesson.schedule_run_id == schedule_run_id)
    ).scalars().all()
    blocked_inst_slots, blocked_room_slots = _collect_blocked_slots(sessions, unscheduled_rows)
    lesson_slots = _lesson_occupied_slots(sessions, uns)

    if body.timeslot_id in lesson_slots:
        raise ConflictError("Lesson already has a session in this timeslot")
    if uns.instructor_user_id and (uns.instructor_user_id, body.timeslot_id) in blocked_inst_slots:
        raise ConflictError("Instructor already has another session in this timeslot")
    if (body.room_id, body.timeslot_id) in blocked_room_slots:
        raise ConflictError("Room is already booked for this timeslot")

    lesson_sessions = [s for s in sessions if s.lesson_id == uns.lesson_id]
    sequence_index = max((s.sequence_index for s in lesson_sessions), default=-1) + 1

    new_sess = ScheduledSession(
        schedule_run_id=schedule_run_id,
        lesson_id=uns.lesson_id,
        instructor_user_id=uns.instructor_user_id,
        room_id=body.room_id,
        room_name=format_room_display(room),
        timeslot_id=body.timeslot_id,
        day=slot["day"],
        start_time=slot["start"],
        end_time=slot["end"],
        preference_match=False,
        sequence_index=sequence_index,
        course_code=uns.course_code,
        course_title=uns.course_title,
        crn=uns.crn,
        enrollment=uns.enrollment,
        room_capacity=room.capacity,
    )
    db.add(new_sess)
    db.flush()

    placement = _partial_dict_for_placement(
        timeslot_id=body.timeslot_id, slot=slot, room=room
    )
    partials = list(uns.partial_sessions or [])
    partials.append(placement)
    uns.partial_sessions = partials
    flag_modified(uns, "partial_sessions")
    uns.sessions_assigned = uns.sessions_assigned + 1
    fully_scheduled = uns.sessions_assigned >= uns.sessions_needed
    if fully_scheduled:
        db.delete(uns)
    else:
        uns.reason = (
            "No available timeslot/room combination found for all sessions. "
            f"Assigned {uns.sessions_assigned}/{uns.sessions_needed}."
        )

    _bump_run_summary(
        run,
        sessions_added=promoted + 1,
        lesson_fully_scheduled=fully_scheduled,
    )
    if run.summary is not None:
        flag_modified(run, "summary")

    audit_service.log_change(
        db,
        schedule_run_id=schedule_run_id,
        session_id=new_sess.id,
        actor_user_id=actor_user_id,
        action="manual_assign",
        before_state=None,
        after_state=_session_snapshot(new_sess),
    )
    db.commit()
    db.refresh(new_sess)
    return enrich_sessions_to_out([new_sess], rooms)[0]
