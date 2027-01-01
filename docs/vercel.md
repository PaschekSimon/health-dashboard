# Running on Vercel

The same code runs on the PC (`health serve`) and on Vercel (Hobby plan):

- **Web app**: Vercel builds `web/` (`npm run build` into `public/app/`) and
  serves it from its CDN at `/app/`. `/` and `/app` redirect to `/app/`.
- **API**: `api/index.py` exports the FastAPI app as one Python function.
  `vercel.json` rewrites every `/api/...` request to it, and the app strips the
  `/api` prefix itself (`ApiPrefix` in `app.py`), so the routes are the same as
  on the PC. The function runs in Frankfurt (`fra1`) on Python 3.13
  (`api/.python-version`).
- **Cold starts**: the first request on a fresh instance loads only its own
  half: FastAPI and the routes for the web app, or the MCP library for
  `/api/mcp` (`remote_mcp.py`). Keep `import mcp` and `mcp_server` out of
  everything `app.py` imports, and FastAPI out of `remote_mcp.py`
  (`tests/test_vercel.py` checks both). The tables the app needs are created by
  the sync, not at every start.
- **Dependencies of the function**: `api/requirements.txt`, not
  `pyproject.toml` (Vercel installs from the function's folder). Keep it in
  step when the API imports a new package. The function leaves out tests,
  data, docs and the web sources (`excludeFiles`).
- **Data**: Turso (`TURSO_HEALTH_URL`, `TURSO_CACHE_URL`, `TURSO_AUTH_TOKEN`).
  Nothing is written to disk.
- **Login**: on Vercel every API route needs the session cookie, and answers
  503 until `APP_PASSWORD` and `SESSION_SECRET` are set (`auth.py`).
- **Cron**: once a day Vercel calls `/api/cron/keepalive` with
  `Authorization: Bearer CRON_SECRET` (`crons` in `vercel.json`).

## Environment variables (Project, Settings, Environment Variables)

| Name | Value |
|---|---|
| `TURSO_HEALTH_URL`, `TURSO_CACHE_URL` | the two database URLs |
| `TURSO_AUTH_TOKEN` | the Turso group token |
| `APP_PASSWORD` | the app's login password |
| `SESSION_SECRET`, `CRON_SECRET` | 40+ random characters each |
| `READ_TOKEN` | optional, 32+ random characters: opens the app read-only (`docs/api.md`, login) |
| `VAPID_PRIVATE_KEY` | the whole text of `data/push_vapid.pem` |
| `GH_DISPATCH_TOKEN` | GitHub token that may start the sync workflow |
| `HEALTH_TZ` | `Europe/Vienna` |

Set them for Production and Preview. A change takes effect with the next
deployment (Deployments, ⋯, Redeploy).

## Try the build locally

```
npx vercel build      # after `npx vercel link`, or with a hand-made .vercel/project.json
```

It writes `.vercel/output/`: `static/app/` is the web app,
`functions/api/index.func` the function. The test suite checks the entry point
and `vercel.json` (`tests/test_vercel.py`).

## Moving the PC's data to Turso (done once, 2026-12-23)

1. A consistent copy of each database (SQLite's backup API), then
   `PRAGMA journal_mode=WAL` and `PRAGMA wal_checkpoint(TRUNCATE)` on the copy.
2. Turso loads a file only into a new database, so the empty `health` and
   `health-cache` were destroyed and re-created from the copies with the same
   names (same URLs, the group token keeps working):
   `turso db import health.db --group <group>` (the Turso CLI under WSL; it
   needs a `sqlite3` binary on the PATH).
3. Row counts of every table compared, local copy against Turso.

## The PC on Turso

Every `health` command on the PC loads `personal/cloud.env` (gitignored)
first: `TURSO_HEALTH_URL`, `TURSO_CACHE_URL`, `TURSO_AUTH_TOKEN` (the PC has a
group token of its own), optionally `GH_DISPATCH_TOKEN`. So the Claude Desktop
MCP server and the monthly Takeout import read and write Turso without any
change to their config. `sync-on-access` does nothing while the data is on
Turso. Rename the file to go back to `data/health.db`.

The morning check-in runs in GitHub Actions once the repository variable
`MORNING_PUSH` is `cloud`; the PC's "Health Morning Check-in" task is
disabled then, so it is never sent twice.
