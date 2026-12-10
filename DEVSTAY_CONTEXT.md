# DevStay Project Context

## Purpose

DevStay is a Flask and SQLite hotel-operations service. It connects to the live
Azzurro Hotels assessment API, keeps a durable local operational state, and
runs one background automation worker independently of browser traffic.

The API is the source of truth for live hotel state. SQLite stores event
progress, action state, queues, deadlines, and dashboard history so the worker
can recover after transient API failures or application restarts.

## Practice score audit

The Dec 9 practice run scored 60/100:

- Rooms for guests: 10/30. Missed arrivals were associated with stale or
  temporarily unavailable booking/room snapshots and arrivals that were not
  durably retried.
- Guest requests: 0/15. Floor requirements in booking comments were not
  enforced; for example, a floor-3-or-higher request received floor 2.
- Cleaning: 10/10. Cleaning dispatch and completion were successful.
- Messages and repairs: 15.3/20. The workflow was partially successful, but
  transient API failures could drop an action attempt.
- Notices: 25/25. Notice parsing and inspection handling were successful.

The allocation recovery now retries transient 5xx/429 API responses, refreshes
rooms before giving up on an arrival, persists incomplete arrivals, and treats
explicit floor comments as hard constraints. These paths require live-run
verification in the next practice/final run.

## Technology stack

- Python 3.13 target (the current development machine may use another Python
  interpreter for local verification)
- Flask web server
- SQLite with thread-local connections and a database lock
- Requests HTTP client
- python-dotenv for local configuration
- HTML, CSS, and vanilla JavaScript dashboard
- pytest for unit and integration-style tests

## Runtime architecture

```text
                 +----------------------+
                 |  Azzurro Hotel API   |
                 |  GET snapshots/events|
                 |  POST actions        |
                 +----------+-----------+
                            ^
                            | rate-limited HTTP
                            v
+-------------+     +------+-------+      +------------------+
| Flask app   |---->| Hotel API    |----->| SQLite database  |
| dashboard   |     | client       |      | durable state   |
+------+------+     +------+-------+      +--------+---------+
       |                   ^                        ^
       | polling           |                        |
       v                   |                        |
+------+-------------------+------------------------+------+
|             HotelAutomation background worker             |
| snapshots -> events -> reconciliation -> actions -> logs |
+----------------------------------------------------------+
```

### Application startup

`app.py` loads `.env`, creates the Flask app, and starts one daemon worker when
the application process starts. The request hook is a recovery guard for
development-server reloads; the worker does not depend on a browser request.

The worker runs approximately every five seconds. Each cycle:

1. Gets `/status` and reads API `hotel_time`.
2. Detects a fresh or finished hotel day and clears old operational state.
3. Gets `/rooms` and every page of a consistent `/bookings` report.
4. Pages through `/events?after=...` and persists the numeric cursor.
5. Reconciles jobs and staff against current room state.
6. Prioritizes in-house/arrived/waiting bookings first, then pre-allocates
future bookings in arrival/creation order, and retries active unassigned
arrivals. A cycle aborts before actions when a room or booking snapshot is
unavailable, preventing decisions from partial API state.
7. Queues checkout and dirty-room cleaning.
8. Replies to messages and creates repair jobs.
9. Dispatches cleaners and the repair technician.
10. Processes inspection holds and deadline checks.

## Source files

### Runtime

- `app.py` - Flask routes, dashboard API, and worker lifecycle.
- `automation.py` - hotel rules, event handlers, room planning, queues,
  inspection relocation, messages, repairs, and dispatch.
- `hotel_api.py` - authenticated HTTP client, rate limiter, retries, response
  handling, and API activity logging.
- `database.py` - SQLite schema, migrations, thread-safe queries, and
  persistence.
- `activity_log.py` - durable API/action activity log used by the dashboard.
- `templates/dashboard.html` - single-page dashboard markup.
- `static/css/style.css` - dashboard styling.
- `static/js/app.js` - polling and rendering without page refresh.

### Tests and verification

- `test_audit_fixes.py` - regression tests for recent live-path bugs.
- `test_devstay.py` - database, API client, automation, and Flask tests.
- `test_endpoints.py` - manual localhost endpoint smoke script.
- `test_live_api.py` - optional live API probe using `.env`.
- `verify.py` - environment, schema, API, Flask, and test verification.

### Operational utilities

- `check_status.py` - readable localhost status/activity report.
- `monitor.py` - SQLite state monitor.
- `monitor_live.py` - live dashboard/API monitor.
- `monitor_1hour_test.py` - longer live-run monitor.
- `cleanup_and_restart.py` - explicit local cleanup and restart helper.
- `QUICK_COMMANDS.sh` - command reference for the utilities.

## Database state

Important tables:

- `rooms` - current room floor, type, occupancy, cleanliness, maintenance,
  and inspection hold.
- `bookings` - booking requirements, status, and assigned room.
- `cleaning_jobs` - pending/in-progress/completed cleaning work and deadlines.
- `repair_jobs` - repair queue, priority, technician assignment, and deadline.
- `guest_messages` - original message, escalation, topics, reply, and API result.
- `inspection_holds` - rooms held after an explicit inspector notice.
- `staff_assignments` - cleaner/technician occupancy and completion.
- `api_events_cursor` - durable numeric event pagination cursor.
- `action_history` and `activity_log` - deduplication/audit data.
- `run_state` - current hotel time and finished state for fresh-day detection.

When API hotel time moves backward, or a run finishes, operational tables and
the event cursor are cleared. The in-memory cursor is reset at the same time so
the next hotel day starts at event cursor zero.

## Business workflows

### Room allocation

The planner only selects vacant, clean, working, non-held rooms. A larger room
is allowed, a smaller room is not, and `step_free` guests are restricted to
floor one. Active bookings already holding a room are excluded from selection.
Explicit statements that a guest cannot manage steps are treated as step-free
requirements even when the structured accessibility flag is unset.
An explicit request for the top half of the four-floor building requires
floor 3 or higher; mentions of a top floor without a request do not.
An explicit partner joining a single booking requires at least a double room;
requests for either of the two lowest levels require floor 1 or 2.
Assignments are attempted for new bookings and retried for every active
unassigned booking each cycle. Arrival and booking-created events also seed a
complete local booking record when the hourly booking report has not exposed
the booking yet, allowing assignment in the same cycle. If a suitable room is
not found, the worker refreshes the room snapshot once and retries before
leaving the booking waiting. Explicit floor requests in booking comments are
treated as hard constraints, and arrivals that lack booking details are stored
in a durable pending-arrival queue until the booking snapshot becomes available.
Arrivals without booking details appear on the dashboard by booking ID.
During a lift outage, bookings with children are assigned only to reachable
floors; affected existing assignments are retried until moved. The outage
notice is recovered from event history when the worker restarts.

### Cleaning

Checkout events and reconciliation of dirty vacant rooms create one cleaning
job. Two cleaners are dispatched FIFO with inspection priority and deadline
ordering. Occupied rooms, rooms assigned to active bookings, and rooms with
active cleaning jobs are excluded from allocation and `/clean` dispatch.
Blocked jobs do not stop dispatching later eligible jobs. Completion events
release the cleaner and mark the job complete.

### Repairs and messages

Every message or supported guest-request event is persisted and replied to
once. Safety and refund requests are escalated; ordinary messages are not.
Safety detection includes unsecured doors and falls reported with swelling,
pain, injury, or bleeding.
Room-problem messages create a deduplicated repair job, even if the booking
snapshot arrives later. Supported guest-request event variants are replied to
with the same deadline and escalation rules. One technician receives
urgent/deadline-first work, and completion events release the technician.
Other pending repairs in the same room remain queued until individually completed.

### Inspector notices

Only an explicit notice creates inspection holds. Occupying guests are moved
only to suitable replacements. The original room is vacated, cleaned, and held
from allocation until an explicit inspection-completed event releases it.
Cleaning alone does not release an inspection hold.

## API contract

Base URL and API key are read from `.env`; secrets must never be committed or
printed.

### Reads

- `GET /status`
- `GET /rooms`
- `GET /bookings`
- `GET /events?after=<numeric-cursor>`

### Actions

- `POST /assign` with `{"booking_id": "...", "room": <number>}`
- `POST /clean` with `{"room": <number>}`
- `POST /repair` with `{"room": <number>}`
- `POST /reply` with `message_id`, `text`, `topics`, and `escalate`

The client enforces five requests per second, retries connection/timeout
failures, accepts all successful `2xx` responses, and pauses honestly for
`409`/`410` simulation states.

## Development commands

```bash
pip install -r requirements.txt
python3 app.py
python3 -m pytest -q
python3 verify.py
```

Open `http://localhost:5000`. Start or restart a hotel day on the assessment
page; DevStay does not invent a start-day API endpoint.

## Security and repository hygiene

- `.env` and `devstay.db` are ignored by Git.
- API credentials are loaded only at runtime.
- Do not paste credentials into logs, documentation, tests, or commits.
- Use mock API responses for unit tests and run live probes separately.
