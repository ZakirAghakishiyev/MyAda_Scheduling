# Scheduling AI

Scheduling microservice that builds a weekly timetable for one academic term. It places each lesson into a room and a timeslot, respects instructor and room conflicts, and honors instructor day and time preferences. A completed run can be edited by hand, exported to Excel, and published to the Attendance service as dated class sessions.

The HTTP API lives in `backend/`. A Vellum workflow at the repository root (`workflow.py`) is the original constraint-solver prototype; the production engine in `backend/app/scheduler/engine.py` is a port of that node.

## What it does

- Loads the term’s lessons (from Attendance, or from bundled CSV fixtures) and the room catalog (from Location, or the same fixtures).
- Runs a greedy constraint solver over a fixed Monday–Friday grid of 90-minute slots.
- Persists the result as a **schedule run** in PostgreSQL: placed sessions, lessons that could not be fully placed, and a summary.
- Stores instructor preferences per `(instructor, academic year, semester)` and feeds them into the next generation.
- Lets an operator move a session or assign a missing session, with server-side conflict checks.
- Exports a run as an `.xlsx` workbook.
- On publish, calls Attendance to generate dated sessions for each scheduled lesson.

Schedule routes do not require a login. Preference edits, manual changes, and publish require an `X-User-Id` header so the change can be attributed to an instructor.

## Architecture

```
Frontend / ApiGateway
        │
        ▼
FastAPI  (backend/app)          PostgreSQL
  /api/v1/schedules/*     ◄──►  schedule runs, sessions,
  /api/v1/instructors/*         unscheduled lessons, preferences, audit
        │
        ├── Attendance   lessons for the term; session generation on publish
        ├── Location     room list (id, name, capacity, building)
        └── Auth         optional instructor directory (not used by generate)
```

When the API runs in Docker behind a local ApiGateway, callers use `http://localhost:5000/scheduling`. Direct access is `http://localhost:5010` (host port 5010 maps to container port 8000). OpenAPI is at `/docs`, `/redoc`, and `/openapi.json`. `GET /` redirects to `/docs`. `GET /health` returns `{ "status": "ok" }`.

`root_path` is `/scheduling`, so the service expects to sit behind a gateway that strips that prefix.

### Repository layout

| Path | Role |
| --- | --- |
| `backend/app/main.py` | FastAPI app, CORS, routers, health |
| `backend/app/api/routers/` | Schedule and preference HTTP routes |
| `backend/app/services/` | Generate, query, manual edit, publish, Excel export, preferences, audit |
| `backend/app/scheduler/` | Timeslot grid and constraint engine |
| `backend/app/clients/` | HTTP clients for Attendance, Location, and Auth |
| `backend/app/db/` | SQLAlchemy models and session |
| `backend/app/mock_data/` | Fall 2026 CSV fixtures used when `USE_MOCK_DATA=true` |
| `backend/alembic/` | Schema migrations (applied on container start) |
| `backend/docs/` | Frontend API reference and Excel export notes |
| `backend/scripts/` | Rebuild mock CSVs from Fall 2026 exports |
| `workflow.py`, `nodes/`, `sandbox.py` | Vellum prototype (not the running API) |

## How scheduling works

Generation is synchronous. `POST /api/v1/schedules/generate` creates a run in status `running`, fetches inputs, solves, writes rows, and returns the full result with status `completed` (or marks the run `failed` and returns `422` if an upstream call fails or no rooms come back).

### Inputs

- **Lessons** for `academic_year` (2000–2100) and `semester` (`Fall`, `Spring`, or `Summer`). Each lesson carries `lesson_id`, optional `instructor_user_id`, course code and title, CRN, `times_per_week`, and a headcount. If Attendance does not send a positive enrollment, the section’s `maxCapacity` is used as the size the room must fit.
- **Rooms** with a numeric id, display name, and capacity.
- **Preferences** already stored for instructors who appear on this term’s lessons. Instructors with no profile are scheduled with no day or time bias.
- **Timeslots**: four slots per weekday, twenty in total. Each slot is 90 minutes: 08:00–09:30, 10:00–11:30, 13:00–14:30, 15:00–16:30. Ids look like `MON_0800`, `TUE_1000`, `FRI_1500`.

Lessons with no instructor are still scheduled. They use a private booking key so they do not block each other as if they shared an instructor.

### Solver rules

The engine walks lessons in input order and, for each weekly meeting the lesson needs:

1. Ranks candidate slots. A slot scores `0` when it matches both preferred days and preferred time of day, `1` when only one matches, and `2` otherwise. Ties break toward the weekday that currently has fewer sessions, which spreads load across the week.
2. If the instructor’s profile is **strict** and at least one slot matches both preferences, only those slots are considered. If none match, the filter is dropped so the lesson can still be placed.
3. Picks the smallest room whose capacity is at least the lesson’s enrollment (or `maxCapacity` when enrollment is 0). A room or instructor already booked in that slot is skipped.
4. Stops early if a meeting cannot be placed. The lesson is then **unscheduled**, with any meetings already chosen kept as `partial_sessions` and a reason string.

Time-of-day buckets used by preferences:

| Category | Slot start |
| --- | --- |
| `morning` | before 12:00 |
| `afternoon` | 12:00 up to but not including 17:00 |
| `evening` | 17:00 or later |

The current grid has no evening slots, so an `evening` preference never matches a generated slot. Strict mode with only `evening` falls back to the full grid.

A session is marked `preference_match` when the instructor has a profile and the chosen slot scores `0`.

Manual edits use the same conflict rules, with one difference: a room may be up to **5 seats** under enrollment (`CAPACITY_SHORTFALL_ALLOWANCE` in `backend/app/services/manual.py`). Generation itself does not allow that shortfall.

### Run lifecycle

| Status | Meaning |
| --- | --- |
| `draft` | Placeholder; completed flows do not stay here |
| `running` | Generation in progress |
| `completed` | Solver finished; sessions and unscheduled rows are stored |
| `failed` | Upstream or empty-room failure; see `error_message` |
| `published` | `POST .../publish` succeeded; only reachable from `completed` |

Manual patch and assign are allowed on `completed` and `published` runs. Publish is allowed only from `completed`. Publishing does not rebuild the timetable; it sends each distinct lesson’s weekly slots to Attendance for a date range (at most 731 days).

## Prerequisites

- Docker and Docker Compose, **or** Python 3.12 and a reachable PostgreSQL 16 database
- For live data: Attendance, Location, and (optionally) Auth, usually through an ApiGateway on port 5000

Python dependencies are pinned in `backend/requirements.txt` (FastAPI, Uvicorn, SQLAlchemy 2, Alembic, psycopg2, Pydantic v2, httpx, openpyxl).

## Run with Docker Compose

From `backend/`:

```bash
cp .env.example .env
docker compose up --build
```

Compose starts:

| Service | Container | Host port |
| --- | --- | --- |
| PostgreSQL 16 | `scheduling-postgres` | `5431` → `5432` (`POSTGRES_HOST_PORT`) |
| API | `scheduling-backend` | `5010` → `8000` |

The entrypoint runs `alembic upgrade head`, then Uvicorn. Schema changes apply on every container start. Postgres data is kept in the `scheduling_pgdata` volume.

Default Compose settings point upstream calls at the host gateway (`host.docker.internal:5000`) and set `USE_MOCK_DATA=true`, so generation works without Attendance or Location. Open `http://localhost:5010/docs`.

Rebuild the image after code changes (`docker compose build`) so `/docs` matches the process that is running.

### Generate a timetable (mock data)

```bash
curl -s -X POST http://localhost:5010/api/v1/schedules/generate \
  -H "Content-Type: application/json" \
  -d "{\"academic_year\":\"2026\",\"semester\":\"Fall\"}"
```

The JSON body includes `schedule_run_id`. Use that id for later reads, edits, export, and publish.

## Run locally (without Docker)

PostgreSQL must already be listening. The default URL in `.env.example` expects Postgres on `localhost:5431`, which matches the Compose port mapping if only the database container is up:

```bash
cd backend
docker compose up -d postgres
python -m venv .venv
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
alembic upgrade head
uvicorn app.main:app --reload --port 5010
```

macOS / Linux:

```bash
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
alembic upgrade head
uvicorn app.main:app --reload --port 5010
```

Run Alembic and Uvicorn from `backend/` so `alembic.ini` and the `app` package resolve.

## Configuration

Settings load from environment variables and `backend/.env` (`pydantic-settings`). Compose overrides `DATABASE_URL` so the API talks to the `postgres` service on the Compose network.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | SQLAlchemy URL. Default `postgresql+psycopg2://postgres:postgres@localhost:5431/scheduling`. |
| `USE_MOCK_DATA` | `true`: rooms, lessons, and instructors come from `backend/app/mock_data/*.csv`. `false`: live Attendance, Location, and Auth. Restart after changing. Compose default is `true`. |
| `ATTENDANCE_BASE_URL` | Attendance origin, no trailing slash. Local gateway: `http://localhost:5000/attendance`. From Docker: `http://host.docker.internal:5000/attendance`. Deploy example: `https://myada.site/attendance`. |
| `ATTENDANCE_ACCESS_TOKEN` | Optional JWT (raw or `Bearer …`) sent on every outbound Attendance call. If empty, a per-request `Authorization` header on schedule routes is reused. |
| `LOCATION_BASE_URL` | Location API root **including** `/api/v1`. Rooms are `GET {LOCATION_BASE_URL}/rooms`. Local: `http://localhost:5000/location/api/v1`. |
| `AUTH_BASE_URL` | Auth host or gateway root. Local: `http://localhost:5000/auth`. |
| `AUTH_SERVICE_ACCESS_TOKEN` | Optional admin Bearer for `GET /api/auth/users-by-role/Instructor`. Generation does not call Auth; lesson instructors come from Attendance. |
| `HTTP_TIMEOUT_SECONDS` | Upstream HTTP timeout. Default `30`. |
| `CORS_ORIGINS` | Comma-separated origins, or `*`. Credentials are disabled when the value is `*`. |
| `DEV_USER_ID_HEADER` | Header that carries the acting instructor id. Default `X-User-Id`. |
| `LOG_DIR` | Log directory. Default `logs`. |
| `LOG_FILENAME` | Active log file. Default `scheduling.txt`. |
| `LOG_LEVEL` | Root level. Default `INFO`. |
| `LOG_BACKUP_COUNT` | Daily rotated files to keep. Default `7`. |
| `POSTGRES_HOST_PORT` | Host port published by Compose for Postgres. Default `5431`. |

Direct diagnostic ports (no gateway), commented in `.env.example`: Attendance `localhost:5009`, Location `localhost:5005/api/v1`, Auth `localhost:5001`.

## API overview

Prefix: `/api/v1`. Full request and response fields, error cases, and TypeScript aliases are in [`backend/docs/FRONTEND_API.md`](backend/docs/FRONTEND_API.md). Excel sheet layout is in [`backend/docs/SCHEDULE_EXCEL_EXPORT.md`](backend/docs/SCHEDULE_EXCEL_EXPORT.md).

### Schedules

| Method | Path | Notes |
| --- | --- | --- |
| `POST` | `/schedules/generate` | Body: `academic_year`, `semester`. No `X-User-Id`. |
| `GET` | `/schedules/{id}` | Run metadata and summary. |
| `GET` | `/schedules/{id}/sessions` | Optional filters: `day`, `instructor_user_id`. |
| `GET` | `/schedules/{id}/unscheduled` | Lessons the solver did not fully place. |
| `GET` | `/schedules/{id}/export` | `.xlsx` download. |
| `GET` | `/schedules/{id}/sessions/{session_id}/options` | Legal room/slot pairs for a move. |
| `PATCH` | `/schedules/{id}/sessions/{session_id}` | Move room and/or timeslot. Requires `X-User-Id`. |
| `GET` | `/schedules/{id}/unscheduled/{unscheduled_id}/options` | Legal pairs for one missing meeting. |
| `POST` | `/schedules/{id}/unscheduled/{unscheduled_id}/assign` | Place exactly one missing meeting. Requires `X-User-Id`. |
| `POST` | `/schedules/{id}/publish` | Body: `from_date`, `to_date`, optional `topic`. Requires `X-User-Id`. |

### Instructor preferences

One profile per instructor and term. The instructor id is the `X-User-Id` header, not a path parameter. `POST` and `PUT` both create or replace the profile.

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/instructors/preferences?academic_year=&semester=` | `404` if none saved. |
| `POST` | `/instructors/preferences` | Upsert. |
| `PUT` | `/instructors/preferences` | Upsert. |

`preferred_days` uses capitalized English names (`Monday` … `Friday`). `preferred_time_categories` is a subset of `morning`, `afternoon`, `evening`. `strict: true` limits generation to slots that satisfy both lists when those lists are non-empty.

### Identity

`instructor_user_id` is stored as a PostgreSQL UUID and returned as a canonical UUID string. Callers may send a normal UUID or a legacy numeric instructor key (for example `"41"`). Numeric keys map to a stable UUID v5 so old rows and new filters stay aligned. Empty or non-numeric, non-UUID values are rejected.

`X-User-Id` uses the same rules. Missing header on a route that requires it → `401`.

### Typical operator flow

1. Instructors save preferences for the term.
2. `POST /schedules/generate` with the year and semester.
3. Read `sessions` and `unscheduled`. For anything left over, `GET .../options` then `POST .../assign` once per missing weekly meeting. Refresh both lists between assigns.
4. `PATCH` a session if a room or slot should change. Fetch `.../options` first; the server rechecks conflicts and does not trust a stale options list.
5. `GET .../export` for the workbook, or `POST .../publish` with the term’s date range to create Attendance sessions.

Conflicts (room or instructor already in that slot, capacity, lesson already fully assigned) return `409`. Unknown runs return `404`. Validation and upstream failures during generate return `422` with `detail`.

## Data model

Alembic revisions under `backend/alembic/versions/` create and evolve the schema. Current tables:

| Table | Contents |
| --- | --- |
| `schedule_runs` | Term, status, timestamps, error message, JSON summary |
| `scheduled_sessions` | One placed meeting: lesson, CRN, instructor, room, timeslot, enrollment, preference flag, sequence index |
| `unscheduled_lessons` | Shortfall: sessions assigned vs needed, reason, partial placements (JSONB) |
| `instructor_preference_profiles` | Strict flag and notes; unique on instructor + year + semester |
| `instructor_preference_days` | Preferred weekdays for a profile |
| `instructor_preference_times` | Preferred time categories for a profile |
| `schedule_change_logs` | Audit of `manual_patch`, `manual_assign`, and `publish` (before/after JSON, actor id) |

There is no read API for the audit log yet. `actor_user_id` is an opaque string, not a UUID column.

Room display names on read are rebuilt from the current Location (or mock) catalog: a building whose name ends in a single letter plus the room number becomes a label like `A101`. The Excel export uses the name stored on the session row, not a live lookup.

## Mock data

`USE_MOCK_DATA=true` serves `backend/app/mock_data/rooms.csv`, `lessons.csv`, and `instructors.csv` and skips Attendance, Location, and Auth. Fixtures are a Fall 2026 catalog. Generation still requires `academic_year` and `semester` in the request; preferences are matched against that term.

Rebuild the CSVs from source exports (run from `backend/`):

```bash
python scripts/import_fall_2026_mock.py
python scripts/import_fall_2026_mock.py --rooms PATH --instructors PATH --courses PATH
python scripts/export_mock_csvs.py
```

`import_fall_2026_mock.py` is the path to use when refreshing fixtures. `export_mock_csvs.py` rewrites instructor ids on the existing lesson file.

## Logging

Logs go to stdout and to `logs/scheduling.txt` (override with `LOG_DIR` and `LOG_FILENAME`). Files rotate at midnight; `LOG_BACKUP_COUNT` older daily files are deleted. The `app.http` logger records `422` validation failures and `4xx`/`5xx` responses, including the captured request body, which is more useful than the one-line Uvicorn access log. Unhandled exceptions are logged with a stack trace.

## Vellum prototype

The repository root is a Vellum workflow labeled **Lesson Scheduler & Room Allocator** (`metadata.json`).

```
ConstraintSolverNode  >>  FormatOutputNode
```

- `inputs.py` — `lessons` plus optional `instructor_preferences`.
- `nodes/constraint_solver_node.py` — same grid and greedy placement, with a small hard-coded room list and instructor **names** as keys.
- `nodes/format_output_node.py` — text and JSON schedule.
- `sandbox.py` — sample datasets (basic mix, heavy load, and others) for `WorkflowSandboxRunner`.
- `display/` — editor layout only.

The prototype is not started by Docker Compose and is not imported by the FastAPI app. Production code uses instructor UUIDs, live or CSV rooms, and persists results. Keep solver experiments in the prototype in mind when changing `backend/app/scheduler/engine.py`, since that file is the port.

## Further reading

- [`backend/docs/FRONTEND_API.md`](backend/docs/FRONTEND_API.md) — request and response contracts, enums, Attendance endpoints this service calls, and the error shape.
- [`backend/docs/SCHEDULE_EXCEL_EXPORT.md`](backend/docs/SCHEDULE_EXCEL_EXPORT.md) — workbook sheets and columns.
- Interactive schemas: `GET /docs` after the API is running. `GET /openapi.json` is the source of truth for generated clients.
