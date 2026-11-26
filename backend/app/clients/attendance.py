from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.clients.attendance_headers import attendance_auth_headers
from app.core.config import settings
from app.core.errors import UpstreamError, ValidationAppError
from app.core.user_ids import normalize_instructor_user_id

_VALID_SEMESTERS = frozenset({"Fall", "Spring", "Summer"})


class SchedulingLessonDto(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    lesson_id: int = Field(alias="lessonId")
    instructor_user_id: str | None = Field(default=None, alias="instructorUserId")

    @field_validator("instructor_user_id", mode="before")
    @classmethod
    def _coerce_instructor_user_id(cls, v: Any) -> str | None:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return normalize_instructor_user_id(v)

    enrollment: int = 0
    max_capacity: int = Field(default=0, alias="maxCapacity")
    times_per_week: int = Field(default=1, alias="timesPerWeek")
    course_code: str = Field(alias="courseCode")
    course_title: str = Field(alias="courseTitle")
    crn: str | None = None
    # Attendance payload may omit this; scheduler does not use it.
    lesson_type: str = Field(default="Section", alias="lessonType")

    @field_validator("crn", mode="before")
    @classmethod
    def _coerce_crn(cls, v: Any) -> str | None:
        if v is None:
            return None
        s = str(v).strip()
        return s or None

    @model_validator(mode="after")
    def _enrollment_from_max_capacity(self) -> "SchedulingLessonDto":
        """by-term LessonDto has MaxCapacity, not a live headcount; use it as enrollment."""
        if self.enrollment <= 0 and self.max_capacity > 0:
            self.enrollment = self.max_capacity
        return self


def _normalize_lesson_item(item: Any) -> dict[str, Any] | None:
    """
    Map Attendance ``LessonDto`` from ``GET /lessons/by-term`` to scheduling fields.
    Lessons without an instructor are kept (``instructorUserId`` / ``instructorId`` null).
    """
    if not isinstance(item, dict):
        return None
    raw = dict(item)

    if "lessonId" not in raw and "id" in raw:
        raw["lessonId"] = raw["id"]
    if "instructorUserId" not in raw and "instructorId" in raw:
        raw["instructorUserId"] = raw["instructorId"]
    if "courseCode" not in raw and "code" in raw:
        raw["courseCode"] = raw["code"]
    if "courseTitle" not in raw and "name" in raw:
        raw["courseTitle"] = raw["name"]
    if not raw.get("crn"):
        for key, val in raw.items():
            if isinstance(key, str) and key.casefold() == "crn" and val not in (None, ""):
                raw["crn"] = val
                break

    return raw


def _lessons_from_attendance_json(data: Any) -> list[SchedulingLessonDto]:
    """Normalize Attendance by-term JSON to scheduling lessons (several wrapper shapes)."""
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = None
        for key in ("result", "lessons", "data", "items"):
            inner = data.get(key)
            if isinstance(inner, list):
                items = inner
                break
            if isinstance(inner, dict):
                items = [inner]
                break
        if items is None:
            raise UpstreamError(
                "Unexpected Attendance lessons/by-term response shape (expected list or wrapped array)"
            )
    else:
        raise UpstreamError("Unexpected Attendance lessons/by-term response: not an object or array")

    out: list[SchedulingLessonDto] = []
    for item in items:
        normalized = _normalize_lesson_item(item)
        if normalized is None:
            continue
        out.append(SchedulingLessonDto.model_validate(normalized))
    return out


def _parse_attendance_term(academic_year: str, semester: str) -> tuple[int, str]:
    """Map Scheduling generate fields to Attendance query params (academicYear int, semester enum name)."""
    year_raw = academic_year.strip()
    try:
        year = int(year_raw)
    except ValueError as e:
        raise ValidationAppError(
            "academic_year must be a calendar year integer (e.g. 2026) for Attendance lesson fetch"
        ) from e
    if year < 2000 or year > 2100:
        raise ValidationAppError("academic_year must be between 2000 and 2100")

    sem = semester.strip()
    for name in _VALID_SEMESTERS:
        if sem.casefold() == name.casefold():
            return year, name
    raise ValidationAppError("semester must be Fall, Spring, or Summer")


def fetch_lessons_for_scheduling(academic_year: str, semester: str) -> list[SchedulingLessonDto]:
    """Fetch all lessons for the term from Attendance ``GET /api/admin/lessons/by-term``."""
    if settings.use_mock_data:
        from app.mock_data.reader import load_lessons

        return load_lessons()

    year, sem = _parse_attendance_term(academic_year, semester)
    url = f"{settings.attendance_base_url.rstrip('/')}/api/admin/lessons/by-term"
    params = {"academicYear": year, "semester": sem}
    try:
        with httpx.Client(timeout=settings.http_timeout_seconds) as client:
            r = client.get(url, params=params, headers=attendance_auth_headers())
            if r.status_code >= 400:
                raise UpstreamError(f"Attendance service error: {r.status_code} {r.text[:500]}")
            data = r.json()
    except httpx.ConnectError as e:
        raise UpstreamError(
            f"Cannot connect to Attendance at {url} ({e}). "
            "Start the Attendance API on that host/port, or set ATTENDANCE_BASE_URL. "
            "For Docker→host on Windows/macOS the default is host.docker.internal."
        ) from e
    except httpx.TimeoutException as e:
        raise UpstreamError(f"Attendance request timed out: {url}") from e
    return _lessons_from_attendance_json(data)
