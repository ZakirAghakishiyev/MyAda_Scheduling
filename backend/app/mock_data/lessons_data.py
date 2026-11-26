"""Helpers for Fall 2026 mock CSVs under app/mock_data/.

Authoritative fixtures are rooms.csv, instructors.csv, and lessons.csv
(imported from the Fall 2026 room / instructor / course exports).
Rebuild with: python scripts/import_fall_2026_mock.py
"""

from __future__ import annotations

import csv
from pathlib import Path
from uuid import uuid5

from app.core.user_ids import LEGACY_INSTRUCTOR_USER_ID_NAMESPACE

_DIR = Path(__file__).resolve().parent


def mock_instructor_user_id(name: str) -> str:
    """Stable GUID for a mock instructor display name."""
    return str(uuid5(LEGACY_INSTRUCTOR_USER_ID_NAMESPACE, f"mock-instructor:{name}"))


def lesson_rows() -> list[tuple[int, str, str, str, str, str, int, int]]:
    """Return lesson tuples matching the historical _RAW shape (without instructor_user_id)."""
    path = _DIR / "lessons.csv"
    out: list[tuple[int, str, str, str, str, str, int, int]] = []
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            out.append(
                (
                    int(row["lesson_id"]),
                    row["course_title"],
                    row["subject_description"],
                    row["course_number"],
                    row["crn"],
                    row["instructor"],
                    int(row["available_seats"]),
                    int(row["lessons_per_week"]),
                )
            )
    return out


def instructor_name_to_id() -> dict[str, str]:
    """Map instructor display names to stable mock GUIDs (from instructors.csv)."""
    path = _DIR / "instructors.csv"
    out: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = (row.get("full_name") or "").strip()
            uid = (row.get("instructor_user_id") or "").strip()
            if name and uid:
                out[name] = uid
    return out
