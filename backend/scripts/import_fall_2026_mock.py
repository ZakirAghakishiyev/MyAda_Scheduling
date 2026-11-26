"""Import Fall 2026 Excel/CSV exports into app/mock_data/*.csv.

Usage (from backend/):
  python scripts/import_fall_2026_mock.py
  python scripts/import_fall_2026_mock.py --rooms PATH --instructors PATH --courses PATH
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.mock_data.lessons_data import mock_instructor_user_id  # noqa: E402

OUT = ROOT / "app" / "mock_data"
DEFAULT_SEATS = 40
DEFAULT_DOWNLOADS = Path.home() / "Downloads"


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def import_mock(
    rooms_path: Path,
    instructors_path: Path,
    courses_path: Path,
    *,
    default_seats: int = DEFAULT_SEATS,
) -> None:
    rooms = _read_rows(rooms_path)
    inst_rows = _read_rows(instructors_path)
    courses = _read_rows(courses_path)

    OUT.mkdir(parents=True, exist_ok=True)

    with (OUT / "rooms.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["room_id", "name", "capacity"])
        for i, row in enumerate(rooms, start=1):
            name = (row.get("RoomID") or "").strip()
            cap_raw = (row.get("Capacity") or "").strip()
            cap = int(float(cap_raw)) if cap_raw else 0
            w.writerow([i, name, cap])

    names: set[str] = set()
    for row in inst_rows:
        n = (row.get("InstructorName") or "").strip()
        if n:
            names.add(n)
    for row in courses:
        n = (row.get("instructor") or "").strip()
        if n:
            names.add(n)

    mapping = {name: mock_instructor_user_id(name) for name in names}

    with (OUT / "instructors.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["instructor_user_id", "full_name"])
        for name, uid in sorted(mapping.items(), key=lambda x: x[1]):
            w.writerow([uid, name])

    with (OUT / "lessons.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "lesson_id",
                "course_title",
                "subject_description",
                "course_number",
                "crn",
                "instructor",
                "available_seats",
                "lessons_per_week",
                "instructor_user_id",
            ]
        )
        for i, row in enumerate(courses, start=1):
            title = (row.get("courseTitle") or "").strip()
            subject = (row.get("subjectDescription") or "").strip()
            number = (row.get("courseNumber") or "").strip()
            crn = (row.get("CRN") or "").strip()
            instructor = (row.get("instructor") or "").strip()
            seats_raw = (row.get("availableSeats") or "").strip()
            seats = int(float(seats_raw)) if seats_raw else default_seats
            lpw_raw = (row.get("lessonsPWeek") or "").strip()
            lpw = int(float(lpw_raw)) if lpw_raw else 1
            uid = mapping.get(instructor, "") if instructor else ""
            w.writerow([i, title, subject, number, crn, instructor, seats, lpw, uid])

    print(
        f"Wrote {len(rooms)} rooms, {len(mapping)} instructors, {len(courses)} lessons -> {OUT}"
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--rooms",
        type=Path,
        default=DEFAULT_DOWNLOADS / "rooms_fall_2026.xls",
    )
    p.add_argument(
        "--instructors",
        type=Path,
        default=DEFAULT_DOWNLOADS / "instructors_fall_2026.xls",
    )
    p.add_argument(
        "--courses",
        type=Path,
        default=DEFAULT_DOWNLOADS / "courses_combined_fall_2026.xls",
    )
    p.add_argument("--default-seats", type=int, default=DEFAULT_SEATS)
    args = p.parse_args()
    for label, path in (
        ("rooms", args.rooms),
        ("instructors", args.instructors),
        ("courses", args.courses),
    ):
        if not path.is_file():
            raise SystemExit(f"Missing {label} file: {path}")
    import_mock(args.rooms, args.instructors, args.courses, default_seats=args.default_seats)


if __name__ == "__main__":
    main()
