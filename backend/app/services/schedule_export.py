"""Build an .xlsx workbook for a persisted schedule run."""

from __future__ import annotations

import json
import re
from datetime import datetime
from io import BytesIO
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ScheduleRun, ScheduledSession, UnscheduledLesson
from app.scheduler.timeslots import DAY_ORDER, TIMESLOTS
from app.schemas.schedule import SessionOut, UnscheduledOut
from app.services.schedule_query import get_run_or_404

_HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_TITLE_FONT = Font(bold=True, size=14, color="1F4E79")
_LABEL_FONT = Font(bold=True)
_WRAP = Alignment(wrap_text=True, vertical="top")
_THIN = Border(
    left=Side(style="thin", color="D0D7DE"),
    right=Side(style="thin", color="D0D7DE"),
    top=Side(style="thin", color="D0D7DE"),
    bottom=Side(style="thin", color="D0D7DE"),
)
_ALT_FILL = PatternFill("solid", fgColor="F6F8FA")
_GRID_HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
_TIME_FILL = PatternFill("solid", fgColor="E8EEF4")
_MAX_COL_WIDTH = 48
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")

SESSION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", "Session ID"),
    ("lesson_id", "Lesson ID"),
    ("crn", "CRN"),
    ("course_code", "Course code"),
    ("course_title", "Course title"),
    ("instructor_user_id", "Instructor user ID"),
    ("day", "Day"),
    ("start_time", "Start"),
    ("end_time", "End"),
    ("timeslot_id", "Timeslot ID"),
    ("room_id", "Room ID"),
    ("room_name", "Room"),
    ("room_capacity", "Room capacity"),
    ("enrollment", "Enrollment"),
    ("sequence_index", "Sequence"),
    ("preference_match", "Preference match"),
)

UNSCHEDULED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", "Unscheduled ID"),
    ("lesson_id", "Lesson ID"),
    ("crn", "CRN"),
    ("course_code", "Course code"),
    ("course_title", "Course title"),
    ("instructor_user_id", "Instructor user ID"),
    ("times_per_week", "Times per week"),
    ("sessions_assigned", "Sessions assigned"),
    ("sessions_needed", "Sessions needed"),
    ("enrollment", "Enrollment"),
    ("reason", "Reason"),
    ("partial_sessions", "Partial sessions (JSON)"),
)


def export_schedule_xlsx(db: Session, schedule_run_id: int) -> tuple[bytes, str]:
    run = get_run_or_404(db, schedule_run_id)
    sessions = _load_sessions(db, schedule_run_id)
    unscheduled = _load_unscheduled(db, schedule_run_id)
    workbook = build_workbook(run, sessions, unscheduled)
    buf = BytesIO()
    workbook.save(buf)
    return buf.getvalue(), export_filename(run)


def export_filename(run: ScheduleRun) -> str:
    year = _safe_filename_part(run.academic_year)
    semester = _safe_filename_part(run.semester)
    return f"schedule_{year}_{semester}_{run.id}.xlsx"


def build_workbook(
    run: ScheduleRun,
    sessions: list[SessionOut],
    unscheduled: list[UnscheduledOut],
) -> Workbook:
    wb = Workbook()
    _write_summary(wb.active, run, sessions, unscheduled)
    _write_timetable(wb.create_sheet("Timetable"), sessions)
    _write_table(
        wb.create_sheet("Sessions"),
        SESSION_COLUMNS,
        [_session_row(s) for s in sessions],
    )
    _write_table(
        wb.create_sheet("Unscheduled"),
        UNSCHEDULED_COLUMNS,
        [_unscheduled_row(u) for u in unscheduled],
    )
    return wb


def _load_sessions(db: Session, schedule_run_id: int) -> list[SessionOut]:
    rows = db.execute(
        select(ScheduledSession)
        .where(ScheduledSession.schedule_run_id == schedule_run_id)
        .order_by(ScheduledSession.day, ScheduledSession.start_time, ScheduledSession.id)
    ).scalars().all()
    return [SessionOut.model_validate(row) for row in rows]


def _load_unscheduled(db: Session, schedule_run_id: int) -> list[UnscheduledOut]:
    rows = db.execute(
        select(UnscheduledLesson)
        .where(UnscheduledLesson.schedule_run_id == schedule_run_id)
        .order_by(UnscheduledLesson.id)
    ).scalars().all()
    return [UnscheduledOut.model_validate(row) for row in rows]


def _write_summary(
    ws: Worksheet,
    run: ScheduleRun,
    sessions: list[SessionOut],
    unscheduled: list[UnscheduledOut],
) -> None:
    ws.title = "Summary"
    ws["A1"] = "Generated schedule"
    ws["A1"].font = _TITLE_FONT
    ws.merge_cells("A1:B1")

    stored = run.summary if isinstance(run.summary, dict) else {}
    rows: list[tuple[str, Any]] = [
        ("Schedule run ID", run.id),
        ("Academic year", run.academic_year),
        ("Semester", run.semester),
        ("Status", run.status),
        ("Started at", _fmt_dt(run.started_at)),
        ("Completed at", _fmt_dt(run.completed_at)),
        ("Error message", run.error_message or ""),
        ("Total lessons (stored)", stored.get("total_lessons", "")),
        ("Scheduled lessons (stored)", stored.get("scheduled_lesson_count", "")),
        ("Unscheduled lessons (stored)", stored.get("unscheduled_lesson_count", "")),
        ("Scheduled sessions (stored)", stored.get("scheduled_session_count", "")),
        ("Preference-match sessions (stored)", stored.get("preference_match_sessions", "")),
        ("Scheduled sessions in this file", len(sessions)),
        ("Unscheduled lessons in this file", len(unscheduled)),
        ("Preference-match sessions in this file", sum(1 for s in sessions if s.preference_match)),
    ]

    ws.append([])
    ws.append(["Field", "Value"])
    _style_header_row(ws, 3, 2)
    for label, value in rows:
        ws.append([label, _cell_value(value)])

    for row in ws.iter_rows(min_row=4, max_row=ws.max_row, min_col=1, max_col=2):
        row[0].font = _LABEL_FONT
        row[0].alignment = _WRAP
        row[1].alignment = _WRAP
        for cell in row:
            cell.border = _THIN

    _autosize(ws, [1, 2], min_widths={1: 36, 2: 28})
    ws.freeze_panes = "A4"
    ws.print_title_rows = "1:3"


def _write_timetable(ws: Worksheet, sessions: list[SessionOut]) -> None:
    days = _timetable_days(sessions)
    bands = _timetable_bands(sessions)
    by_slot: dict[tuple[str, str, str], list[SessionOut]] = {}
    for session in sessions:
        by_slot.setdefault((session.day, session.start_time, session.end_time), []).append(session)

    ws["A1"] = "Weekly timetable"
    ws["A1"].font = _TITLE_FONT
    last_col = get_column_letter(len(days) + 1)
    ws.merge_cells(f"A1:{last_col}1")

    headers = ["Time", *days]
    ws.append([])
    ws.append(headers)
    _style_header_row(ws, 3, len(headers), fill=_GRID_HEADER_FILL)

    for start, end in bands:
        values: list[Any] = [f"{start}–{end}"]
        for day in days:
            slot_sessions = sorted(
                by_slot.get((day, start, end), []),
                key=lambda s: ((s.crn or ""), (s.course_code or ""), s.lesson_id, s.id),
            )
            values.append("\n".join(_timetable_label(s) for s in slot_sessions))
        ws.append(values)
        row_idx = ws.max_row
        ws.cell(row_idx, 1).fill = _TIME_FILL
        ws.cell(row_idx, 1).font = _LABEL_FONT
        ws.row_dimensions[row_idx].height = max(22, 16 * max((v.count("\n") + 1 for v in values), default=1))
        for col in range(1, len(headers) + 1):
            cell = ws.cell(row_idx, col)
            cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")
            cell.border = _THIN

    _autosize(ws, range(1, len(headers) + 1), min_widths={1: 16}, default_width=22)
    ws.freeze_panes = "B4"
    ws.print_title_rows = "1:3"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _write_table(
    ws: Worksheet,
    columns: tuple[tuple[str, str], ...],
    rows: list[dict[str, Any]],
) -> None:
    headers = [label for _, label in columns]
    keys = [key for key, _ in columns]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))
    for i, row in enumerate(rows):
        values = [_cell_value(row.get(key)) for key in keys]
        ws.append(values)
        fill = _ALT_FILL if i % 2 else None
        for col in range(1, len(headers) + 1):
            cell = ws.cell(ws.max_row, col)
            cell.alignment = _WRAP
            cell.border = _THIN
            if fill is not None:
                cell.fill = fill
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A1:{last_col}{max(ws.max_row, 1)}"
    ws.freeze_panes = "A2"
    _autosize(ws, range(1, len(headers) + 1), min_widths={1: 12})


def _session_row(session: SessionOut) -> dict[str, Any]:
    data = session.model_dump()
    data["preference_match"] = "Yes" if session.preference_match else "No"
    return data


def _unscheduled_row(row: UnscheduledOut) -> dict[str, Any]:
    data = row.model_dump()
    data["partial_sessions"] = (
        json.dumps(row.partial_sessions, ensure_ascii=False, default=str)
        if row.partial_sessions
        else ""
    )
    return data


def _timetable_label(session: SessionOut) -> str:
    crn = (session.crn or "").strip()
    course = (session.course_code or "").strip()
    room = (session.room_name or "").strip() or f"Room {session.room_id}"
    if crn and course:
        head = f"{crn} · {course}"
    else:
        head = crn or course or f"Lesson {session.lesson_id}"
    return f"{head} · {room}"


def _timetable_days(sessions: list[SessionOut]) -> list[str]:
    extra = [s.day for s in sessions if s.day not in DAY_ORDER]
    ordered_extra: list[str] = []
    for day in extra:
        if day not in ordered_extra:
            ordered_extra.append(day)
    return [*DAY_ORDER, *ordered_extra]


def _timetable_bands(sessions: list[SessionOut]) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    for slot in TIMESLOTS:
        band = (slot["start"], slot["end"])
        if band not in seen:
            seen.append(band)
    for session in sessions:
        band = (session.start_time, session.end_time)
        if band not in seen:
            seen.append(band)
    return seen


def _style_header_row(
    ws: Worksheet,
    row: int,
    columns: int,
    fill: PatternFill = _HEADER_FILL,
) -> None:
    for col in range(1, columns + 1):
        cell = ws.cell(row, col)
        cell.fill = fill
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cell.border = _THIN
    ws.row_dimensions[row].height = 20


def _autosize(
    ws: Worksheet,
    columns: Iterable[int],
    min_widths: dict[int, float] | None = None,
    default_width: float = 14,
) -> None:
    mins = min_widths or {}
    for col in columns:
        letter = get_column_letter(col)
        longest = 0
        for cell in ws[letter]:
            if cell.value is None:
                continue
            longest = max(longest, max(len(part) for part in str(cell.value).split("\n")))
        ws.column_dimensions[letter].width = min(
            _MAX_COL_WIDTH,
            max(mins.get(col, default_width), longest + 2),
        )


def _cell_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime):
        return _fmt_dt(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.isoformat()


def _safe_filename_part(value: str) -> str:
    cleaned = _SAFE_FILENAME.sub("_", (value or "").strip())
    return cleaned.strip("._") or "term"
