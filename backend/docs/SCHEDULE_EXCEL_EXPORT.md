# Excel export — generated schedule

This document covers **only** the Excel download for a persisted schedule run. For generate, list, patch, assign, and publish, see [FRONTEND_API.md](FRONTEND_API.md).

Base URL (Docker maps host **5010** → container **8000**): `http://localhost:5010`  
Via ApiGateway: `http://localhost:5000/scheduling`  
API prefix: `/api/v1`

The response is an **`.xlsx` file**, not JSON. Do not send or expect `Content-Type: application/json` on success.

---

## Endpoint

```http
GET /api/v1/schedules/{schedule_run_id}/export
```

**Path**

| Name              | Type | Notes                                      |
| ----------------- | ---- | ------------------------------------------ |
| `schedule_run_id` | int  | ID returned by `POST /schedules/generate`. |

**Auth:** same as other schedule GETs — no `X-User-Id` required. Optional `Authorization: Bearer …` is accepted and reused for Attendance on *other* routes; this export does **not** call Attendance or Location.

**When to call:** after `POST /api/v1/schedules/generate` returns a `schedule_run_id`, or whenever the UI already has a run id (including after manual assign/patch). Export reads **persisted rows**, so later edits are included.

**Allowed run statuses:** any existing run (`running`, `completed`, `failed`, `published`, `draft`). A `failed` or in-progress run may have empty **Sessions** / **Unscheduled** sheets; **Summary** still shows `status` and `error_message`.

---

## Success response

**Status:** `200`

| Header               | Value                                                                                          |
| -------------------- | ---------------------------------------------------------------------------------------------- |
| `Content-Type`       | `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`                            |
| `Content-Disposition`| `attachment; filename="schedule_{academic_year}_{semester}_{schedule_run_id}.xlsx"`            |
| `Cache-Control`      | `no-store`                                                                                     |

`academic_year` and `semester` in the filename are sanitized to letters, digits, `.`, `_`, and `-`.

The body is the raw Office Open XML workbook. Save it as `.xlsx` or pass the blob to a download link.

OpenAPI / Swagger: `GET /docs` → **schedules** → **Export generated schedule as Excel**. Use **Download** on the binary response; Swagger will not pretty-print JSON.

---

## Errors

| Status | When                         | Body                                      |
| ------ | ----------------------------- | ----------------------------------------- |
| `404`  | No row in `schedule_runs`     | `{ "detail": "Schedule run not found" }`  |
| `422`  | `schedule_run_id` is not an int | FastAPI validation `{ "detail": [ … ] }` |

No `409`. Export does not require `completed` or `published`.

---

## Workbook layout

Four sheets, in this order. Room names are the values **stored on the run** (from generation / later edits), not a live Location lookup.

### 1. `Summary`

Run metadata plus both **stored** generate `summary` (if present) and **counts from the rows in this file** (useful after manual assign/patch).

| Field (column A)                         | Value (column B)                                      |
| ---------------------------------------- | ----------------------------------------------------- |
| Schedule run ID                          | Integer id                                            |
| Academic year                            | Same as generate request                              |
| Semester                                 | Same as generate request                              |
| Status                                   | See `schedule_run.status` in [FRONTEND_API.md](FRONTEND_API.md) |
| Started at / Completed at                | ISO 8601, or empty                                    |
| Error message                            | Empty unless the run failed                           |
| Total / scheduled / unscheduled lessons (stored) | From `schedule_runs.summary` JSON              |
| Scheduled sessions (stored)              | From stored summary                                   |
| Preference-match sessions (stored)       | From stored summary                                   |
| Scheduled sessions in this file          | Count of exported session rows                        |
| Unscheduled lessons in this file         | Count of exported unscheduled rows                    |
| Preference-match sessions in this file   | Count where `preference_match` is true                |

Empty stored-summary cells mean `summary` was null or the key was missing.

### 2. `Timetable`

Weekly grid: **rows** are time bands (`08:00–09:30`, `10:00–11:30`, `13:00–14:30`, `15:00–16:30`, plus any extra start/end pairs found on sessions). **Columns** are Monday–Friday (plus any unexpected `day` values at the end).

Each cell lists one line per session in that slot:

```text
{crn} · {course_code} · {room_name}
```

If `crn` is missing, the line starts with `course_code`. If both are missing, it uses `Lesson {lesson_id}`. If `room_name` is missing, it uses `Room {room_id}`. Multiple sessions in the same slot are stacked (newline-separated), sorted by CRN then course code then lesson id.

This sheet is for human reading. Use **Sessions** for filters, pivots, or re-import.

### 3. `Sessions`

One row per scheduled session (same data as `GET /schedules/{id}/sessions`, without Location re-labeling). Header row is frozen; autofilter is on.

| Column              | Source field           | Notes                                      |
| ------------------- | ---------------------- | ------------------------------------------ |
| Session ID          | `id`                   |                                            |
| Lesson ID           | `lesson_id`            |                                            |
| CRN                 | `crn`                  | Attendance section CRN; empty if null      |
| Course code         | `course_code`          | Empty if null                              |
| Course title        | `course_title`         | Empty if null                              |
| Instructor user ID  | `instructor_user_id`   | Canonical UUID string; empty if unassigned |
| Day                 | `day`                  | e.g. `Monday`                              |
| Start / End         | `start_time` / `end_time` | `HH:MM`                                 |
| Timeslot ID         | `timeslot_id`          | e.g. `MON_0800`                            |
| Room ID             | `room_id`              |                                            |
| Room                | `room_name`            | Stored label                               |
| Room capacity       | `room_capacity`        |                                            |
| Enrollment          | `enrollment`           | Attendance `maxCapacity` (section size)    |
| Sequence            | `sequence_index`       | Occurrence index for multi-session lessons |
| Preference match    | `preference_match`     | `Yes` or `No`                              |

Sort in the file: day, start time, session id.

### 4. `Unscheduled`

One row per lesson the solver could not fully place (same data as `GET /schedules/{id}/unscheduled`).

| Column                   | Source field         | Notes                                      |
| ------------------------ | -------------------- | ------------------------------------------ |
| Unscheduled ID           | `id`                 |                                            |
| Lesson ID                | `lesson_id`          |                                            |
| CRN                      | `crn`                | Empty if null                              |
| Course code / title      | `course_code` / `course_title` | Empty if null                    |
| Instructor user ID       | `instructor_user_id` | Empty if null                              |
| Times per week           | `times_per_week`     |                                            |
| Sessions assigned        | `sessions_assigned`  |                                            |
| Sessions needed          | `sessions_needed`    |                                            |
| Enrollment               | `enrollment`         |                                            |
| Reason                   | `reason`             | Solver explanation                         |
| Partial sessions (JSON)  | `partial_sessions`   | JSON array string, or empty                |

---

## Frontend integration

Treat the response as a file download. Example:

```ts
async function downloadScheduleExcel(
  baseUrl: string,
  scheduleRunId: number,
  accessToken?: string,
): Promise<void> {
  const headers: HeadersInit = {};
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }

  const res = await fetch(
    `${baseUrl}/api/v1/schedules/${scheduleRunId}/export`,
    { headers },
  );

  if (res.status === 404) {
    throw new Error("Schedule run not found");
  }
  if (!res.ok) {
    throw new Error(`Export failed (${res.status})`);
  }

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const match = /filename="([^"]+)"/.exec(disposition);
  a.href = url;
  a.download = match?.[1] ?? `schedule_${scheduleRunId}.xlsx`;
  a.click();
  URL.revokeObjectURL(url);
}
```

Direct: `baseUrl = "http://localhost:5010"`.  
Gateway: `baseUrl = "http://localhost:5000/scheduling"`.

Do **not** `res.json()` this route. If the UI already loaded sessions as JSON, still prefer this endpoint for Excel so column order and the timetable sheet stay consistent.

---

## Examples

Replace `{id}` with a real `schedule_run_id`.

**curl (save file):**

```bash
curl -L -o schedule.xlsx "http://localhost:5010/api/v1/schedules/{id}/export"
```

**curl via ApiGateway:**

```bash
curl -L -o schedule.xlsx "http://localhost:5000/scheduling/api/v1/schedules/{id}/export"
```

**PowerShell:**

```powershell
Invoke-WebRequest `
  -Uri "http://localhost:5010/api/v1/schedules/{id}/export" `
  -OutFile "schedule.xlsx"
```

Typical flow:

1. `POST /api/v1/schedules/generate` with `{ "academic_year": "2026", "semester": "Fall" }`
2. Read `schedule_run_id` from the JSON body
3. `GET /api/v1/schedules/{schedule_run_id}/export`

---

## Dependency

The API image needs **openpyxl** (`backend/requirements.txt`). Rebuild the Docker image after pulling this change (`docker compose build`) so the running container can write `.xlsx` files.
