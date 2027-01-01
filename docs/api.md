# API and MCP server

The dashboard in `web/` talks to the FastAPI app in
`src/health_dashboard/app.py` (`health serve`, http://127.0.0.1:8765, this machine only). Interactive docs for every endpoint:
http://127.0.0.1:8765/docs.

Every route also answers under `/api` (`/api/dashboard` = `/dashboard`). The
web app uses the `/api` paths, because on Vercel only `/api/*` reaches the
Python function ([vercel.md](vercel.md)); there the docs are at `/api/docs`.

Every route has a Pydantic response model (`src/health_dashboard/core/schemas.py`),
so `/docs` shows each answer's shape and http://127.0.0.1:8765/openapi.json
describes all of them. The web app's TypeScript types are generated from it
(`npm run gen:types` in `web/`, see web/README.md).

Fields that can be empty are always sent, as `null`. A column a script adds
later is passed through before the model lists it.

## Endpoints

Dates are `YYYY-MM-DD`, local. A night is keyed by its wake date. Every read
answer includes the annotations touching it (`annotations`, and `annotation_ids` per row).

| Method | Path | What |
|---|---|---|
| GET | `/meta` | fixed lists: annotation kinds/statuses/sources, sync steps (name + label) by job reason, Recovery and Strain bands, Strain targets, trend metrics |
| POST | `/sync` `{"reason": "open"\|"button"}` | start a sync job, returns its row (`id`, `status`) |
| GET | `/sync/{id}` | job status and steps (`queued`, `running`, `ok`, `partial`, `failed`, `skipped`, `busy`, `interrupted`) |
| GET | `/cron/keepalive` | daily Vercel cron (`Authorization: Bearer $CRON_SECRET`): switch `sync.yml` and `morning.yml` back on; 502 with GitHub's answer if that fails |
| GET | `/status` | last successful sync, newest data per table, health_sync watermarks, sync running?, last 5 runs |
| GET | `/dashboard?date=` | Recovery %, last night's sleep + Sleep Performance, Strain + target, steps, this week's running (with `easy_pct`), daily-check warning, the morning check-in card (`checkin`) |
| GET | `/recovery?from=&to=` | daily Recovery with z-scores and the daily-check flag (default: last 30 days) |
| GET | `/sleep?from=&to=` | Google's sleep summary (main sleep only) + Sleep Performance per night, and the naps in the range |
| GET | `/runs?from=&to=` | runs from `analysis_workouts` (+ Strain) and a `running` summary (runs, km, minutes, TRIMP, `easy_pct`); `&all_types=true` for every workout |
| GET | `/runs/{id}` | one workout: analysis, Google summary, km splits, minutes per HR zone Z1–Z5 (`hr_zones`) (id = short numeric id or full log_id) |
| GET | `/trend/{metric}?from=&to=` | one metric over time (recovery, hrv_ms, rhr, sleep_performance, strain, steps, ...) |
| GET | `/explain/{recovery\|sleep\|strain}?date=` | score broken into components |
| GET | `/activity?from=&to=` | per day: steps (watch), Google steps, distance, floors, calories, AZM, active minutes, sitting time |
| GET | `/day/{date}` | one day intraday: HR (5-min), steps per hour, sedentary periods, sleep, naps, workouts |
| GET | `/training?from=&to=` | daily Strain, weekly load (fitness/fatigue/form), Google ACWR, personal records |
| GET | `/workout-series/{id}` | one workout: HR (10 s), running dynamics, GPS route shape |
| GET | `/longterm` | Healthspan (all variants), monthly averages, VO2 max, weight, ECG list, assessments, all annotations |
| GET | `/ecg/{id}` | one ECG with its waveform |
| GET | `/data` | every table in health.db and the daily cache: rows, columns, date range |
| GET | `/data/{health\|google}/{table}?from=&to=&limit=&offset=&desc=` | raw rows (long text cut, epoch times also as local time) |
| GET | `/annotations?from=&to=&kind=&status=` | annotations touching the range |
| POST | `/annotations` | create (`kind`, `start`, `end`, `target`, `attrs`, `status`, `source`, `confidence`, `raw_text`, `note`) |
| POST | `/annotations/{id}/confirm` | set confirmed |
| POST | `/annotations/{id}/reject` | set rejected |
| DELETE | `/annotations/{id}` | delete |
| POST | `/checkin` `{"night", "feel": 1-5, "reasons": [...], "note", "still_ill"}` | answer or change the morning check-in for a night; returns the new card and a recompute job if the answer changed scores |
| GET | `/push/key` | VAPID public key for `PushManager.subscribe`, number of subscribed devices |
| POST | `/push/subscribe`, `/push/unsubscribe` | a browser's `PushSubscription` JSON |
| POST | `/push/test` | send a test notification to every subscribed device |

Creating, confirming, rejecting or deleting a **confirmed alcohol or illness**
annotation starts a recompute (the four analysis scripts); the response carries
it under `recompute` (poll `/sync/{id}`).

Requests with a `Host` the API doesn't know (anything but `127.0.0.1`,
`localhost`, an IP address, `*.ts.net`, a bare machine name or a name in
`HEALTH_ALLOWED_HOSTS`) get a 403, and so do writes (POST, DELETE) whose
`Origin` is another site. This keeps web pages on other sites from changing
your data through your browser. On Vercel the deployment's own names
(`VERCEL_URL`, `VERCEL_BRANCH_URL`, `VERCEL_PROJECT_PRODUCTION_URL`) are known
too.

### Login

Read from the environment on every request (`auth.py`):

| Setup | Mode | What happens |
|---|---|---|
| no `APP_PASSWORD`, no `SESSION_SECRET`, not on Vercel | `open` | no login, as on the PC today |
| `APP_PASSWORD` and `SESSION_SECRET` (16+ characters) | `login` | every route needs the session cookie |
| login wanted (one of the two set, on Vercel, or `HEALTH_REQUIRE_LOGIN=1`) but incomplete | `closed` | every route answers 503 |

- `GET /session` says the mode and whether this browser is logged in.
- `POST /login {"password": ...}` compares in constant time and sets
  `health_session`: httpOnly, Secure, SameSite=Strict, 90 days. The cookie is
  an expiry signed with a key made from `SESSION_SECRET` and the password, so
  changing either logs every device out. `POST /logout` drops it.
- Wrong passwords wait 1 s each and are counted in `login_failures`
  (health.db): 5 from one address, or 30 from all, within 15 minutes make
  logins answer 429 with `Retry-After` until the window passes. Devices that
  are already logged in keep working.
- `/cron/*` needs `Authorization: Bearer $CRON_SECRET` (16+ characters)
  instead of the cookie.
- `Authorization: Bearer $READ_TOKEN` (optional, 32+ characters) instead of the
  cookie opens the GET routes for looking only: anything that changes something
  (a sync included) and `/data` answer 403. Claude uses it to check the live app.
- Without a login: `/session`, `/login`, `/logout` and the web app's files.
  The same rules hold for a path behind Vercel's `/api` prefix.

## Zones and easy share

Google reports four heart-rate zones; the app shows five. Z1, Z2 and Z5 are
Google's light, moderate and peak zones, and Z3 and Z4 split Google's
vigorous zone at its middle (`split_bpm`, about 72 % of heart-rate reserve).
The minutes per zone come from the run analysis; the vigorous minutes are
shared out between Z3 and Z4 by how the workout's 10-second HR means fall
either side of the split (without HR samples they all count as Z3). In
`hr_zones`, `from_bpm` is the zone's lowest bpm and `to_bpm` the first bpm
above it.

`easy_pct` is the share of run time at or below the top of Z2
(`pct_below_vigorous` of each run, weighted by its minutes). Both are worked
out in `src/health_dashboard/core/zones.py`, so the app and the MCP server show the
same numbers.

## Sync rules

- A sync job runs `health daily-sync` (daily cache: daily values, sleep,
  workouts; step `mcp_cache`), `health sync` (intraday samples), then `health daily-check`,
  `run-report`, `weekly-summary` and `scores`, each as its own process of the
  same environment. Output goes to `data/logs/sync.log`.
- Single flight: it holds `data/.sync.lock`, the same lock as `health sync-on-access`
  (e.g. a Claude Code SessionStart hook). If someone else holds it the request
  returns `busy` (or the id of our own running job).
- `reason=open` is skipped if the last successful full sync (a `sync_runs` row) finished < 15 min ago
  (sync-on-access's `.last_sync` doesn't count: it only runs `health sync`);
  `reason=button` always runs.
- Every run is a row in `sync_runs` (id, reason, started, finished, status, error, origin, steps,
  heartbeat: when a queued recompute last checked for the lock; one silent for 2 min is marked interrupted).
- Jobs run in a detached process, so they finish even if the server stops.
- `health sync` already resumes per type from `sync_state` and re-reads the last
  2 days (upserts keyed by time + source), so nothing was added there.

### In the cloud

When `TURSO_HEALTH_URL` is set (Vercel, GitHub Actions), jobs run in GitHub
Actions instead of child processes (`src/health_dashboard/cloud.py`,
`.github/workflows/sync.yml`):

- `POST /sync` and a recompute add a `queued` row and start `sync.yml` through
  `workflow_dispatch` with its id, using `GH_DISPATCH_TOKEN` (fine-grained,
  this repository, Actions: read and write). The app polls `/sync/{id}` as
  before; a dispatch GitHub refuses fails the row with GitHub's answer, and one
  GitHub doesn't start within 15 min is marked `interrupted`.
- `sync.yml` also runs every 3 hours (reason `scheduled`), so `reason=open`
  skips when the last successful sync is under 3 h old.
- `health cloud-sync` runs every step in one process. The lock is the
  `sync_runs` table: one row may be `running` with a heartbeat (touched at
  every step) under 30 min old. A finished run also closes the rows queued
  before it started (`done by run #N`).
- With `HEALTH_CLOUD_COPIES=1` (off by default) the steps run on local copies of both databases (`mirror.py`): each
  statement over the network is a ~0.3 s round trip from the runner to Turso
  in Frankfurt, which made a sync ~9 minutes. The run downloads both databases
  as libSQL embedded replicas (~20 s), runs the steps on plain SQLite copies,
  and after each step sends what it changed in one transaction (a few HTTP
  requests). Floats go as integers the server turns back into the same double,
  because Turso parses JSON floats only to within the last digit. If the
  download fails, the steps run on Turso directly; if a step's writes can't be
  saved, the run stops there. It is off because each download is a full
  ~370 MB embedded-replica sync, and Turso's free plan allows 3 GB of syncs a
  month (the databases are blocked past it).
- The Actions log is public, so it shows counts only (status, seconds and rows
  written per step). A failed step's output stays in its `output_tail`.
- Runs are skipped without an error while Turso isn't set up or `health.db`
  there has no heart-rate samples yet (`--allow-empty` for a fresh setup).
- `morning.yml` runs `health morning --window 7-12` hourly from 05:00 to 11:00
  UTC. It only runs when the repository variable `MORNING_PUSH` is `cloud`, so
  the PC's scheduled task and the cloud never both send.
- `HEALTH_TZ=Europe/Vienna` on Vercel and in the workflows: they run in UTC,
  and `sync_runs` times must use one clock (`config.local_now`).

## Annotations

Table `annotations` in health.db: kind (alcohol, illness, injury, travel,
late_meal, stress, run_intent, post_run_protocol, bad_sleep_env, note, checkin), start,
end, target (`night:YYYY-MM-DD` = wake date, `day:YYYY-MM-DD`, `workout:<id>`),
attrs (JSON), status (suggested / confirmed / rejected), source (you / ai /
strava / import), confidence, raw_text, note, created_at, updated_at.

Only confirmed ones change numbers, and only kinds listed in
`src/health_dashboard/analysis/annotation_effects.py` `EFFECTS` (now: illness = every night in the range,
alcohol = the night after the drinking evening). Adding a kind's effect is one
entry there.

## Morning check-in

On a night the daily check flags AMBER or RED, the Dashboard shows a check-in
card instead of the warning ([core/checkin.py](../src/health_dashboard/core/checkin.py)):
the markers that are off (difference from the baseline median, columns `d_*`
in `analysis_daily`), "How do you feel?" 1-5, and reasons ordered by what the
night's numbers suggest (skin temperature and breathing up: "Getting sick"
first; Strain the day before ≥ 14: "Hard training" first; and so on). The
order is plain rules, and every reason is always offered.

An answer is saved as one `checkin` annotation (`attrs`: `feel`, `reasons`,
`created`; the free-text `note`) plus one confirmed user annotation per reason
that has a kind: Getting sick → `illness` (that night), Drank → `alcohol`,
Late meal → `late_meal`, Slept badly → `bad_sleep_env`, Stressed → `stress`,
Travel → `travel`. Hard training and "Nothing I know of" are kept in the
check-in only. Changing an answer removes what the old one created.

The day after an illness night the card asks "Still feeling ill?": yes
extends the illness period to that night, no ends it. While a night is logged
as illness the Strain target is 0-8 "rest". The first OK night after flagged
ones shows "Back inside your baseline". The feel rating changes no score.

### Morning push

`health morning` ([push.py](../src/health_dashboard/push.py)) sends one
notification on a morning whose card asks something (mode `ask` or
`followup`); tapping it opens the Dashboard. Run it hourly in the morning from
a scheduled task, e.g. on Windows:

```
schtasks /Create /TN "Health Morning Check-in" /SC HOURLY /ST 07:00 /DU 05:00 /TR "<repo>\.venv\Scripts\health.exe morning"
```

Each run stops once today's push went out (table `push_sent`). While last
night's sleep isn't in the daily cache yet it starts a sync (reason
`morning`) and waits for it; if the night is still missing, the next run tries
again, so the push follows the watch's sync of your night. Subscribe a browser
on the Long-term tab ("Morning check-in"); that needs HTTPS (e.g. `tailscale
serve`) or localhost. The VAPID key pair lives in `data/push_vapid.pem`, or comes from `VAPID_PRIVATE_KEY` (the PEM text) when that is set.
`health morning --test` sends a test, `--dry-run` prints what it would send.

## MCP server "health-app"

A stdio MCP server over the same data, so Claude (or any MCP client) can read
your scores and record context. Add it to Claude Desktop's
`%APPDATA%\Claude\claude_desktop_config.json` and restart Claude Desktop:

```json
"health-app": {
  "command": "C:\\path\\to\\repo\\.venv\\Scripts\\python.exe",
  "args": ["-m", "health_dashboard", "mcp"]
}
```

On Linux the command is `/path/to/repo/.venv/bin/health` with `"args": ["mcp"]`.

Tools: `get_day`, `get_sleep_state`, `get_trend`, `list_runs`, `get_run`, `list_annotations`,
`add_annotation` (confirmed only when the user stated the fact), `delete_annotation`,
`explain_score` (recovery, sleep, strain, healthspan), `get_healthspan`,
`sync_now`, `get_sync_status`. The scores themselves are computed by the sync
(`health scores`); the tools read them. `get_trend` also has `healthspan_age`
and `pace_of_aging` (one value per day the score was computed).

`get_day`, `get_trend`, `list_runs`, `get_run`, `explain_score` and `get_healthspan` start a sync
job (`reason=open`, origin `mcp`) in the background when the last successful
one finished over 3 hours ago, so Claude's next answer has fresh data. If that
sync came mid-sleep, 30 minutes are enough.

### Asleep at the last sync

A sync at 05:00 brings half a night. `core/sleep_state.py` tells that from a
short night: at the newest heart rate sample it looks for steps, a raised heart
rate or hours of data after the recorded sleep. `/status` and `/dashboard`
(today and yesterday), and so `get_sync_status` and `get_day`, carry the answer
as `sleep_state`: `state` (asleep/awake/unknown) at `as_of`, `night_complete`, and a `note` in words.
`sleep.complete`, `incomplete_nights` in `get_trend` and `sleep_state` in
`explain_score` mark the numbers that cover only part of a night. The app shows
"Still asleep", and the check-in card and the morning push wait for the full
night.

### Over HTTPS, for cloud assistants (Meta Muse)

The API also serves the read tools at `/api/mcp` as Streamable HTTP
(stateless, JSON answers): `get_day`, `get_sleep_state`, `get_trend`, `list_runs`, `get_run`,
`list_annotations`, `explain_score`, `get_healthspan`, `get_sync_status`. Nothing
there writes annotations or starts a sync on request.

It needs its own token: set `MCP_TOKEN` (32+ characters, e.g.
`python -c "import secrets; print(secrets.token_urlsafe(32))"`) in Vercel. Send
it as `Authorization: Bearer <MCP_TOKEN>`, or, for an app that only takes a URL,
put it in the address: `https://<app>/api/mcp/<MCP_TOKEN>`. Without `MCP_TOKEN`
the route answers 404. The token doesn't open the rest of the API, and the app
password doesn't open the MCP. Change the token to cut an app off.

Whatever the assistant asks goes to its provider with the answers, so this
sends health data to that company.
