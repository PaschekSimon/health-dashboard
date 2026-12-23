"""Start the intraday sync in the background when the health data is opened.

Called from the Claude Code SessionStart hook (.claude/settings.json), so
health.db catches up whenever you look at your data instead of on a schedule
(the health-app MCP starts a full sync job itself when the data is stale). Returns at once: the sync runs in
a detached process, is skipped if one finished in the last few hours, and a
lock keeps two from running together. With the data on Turso it does
nothing: GitHub Actions syncs every 3 hours. Output goes to data/logs/sync.log.

    python -m health_dashboard sync-on-access
"""

import argparse
import subprocess
import time

from .. import db, locks, procs
from ..config import append_log, get_paths, log_to_stdout

MIN_INTERVAL = 3 * 3600  # seconds since the last finished sync
STALE_LOCK = 30 * 60  # a lock older than this is from a crashed run


def start(paths) -> None:
    if db.is_remote("health"):
        return  # on Turso the sync runs in GitHub Actions (.github/workflows/sync.yml)
    if locks.age(paths.last_sync) < MIN_INTERVAL:
        return
    if not locks.take(paths.sync_lock, STALE_LOCK):
        return
    procs.spawn(procs.module_cmd("health_dashboard", "sync-on-access", "--run", background=True))


def run(paths) -> None:
    try:
        append_log(paths.sync_log, f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        if log_to_stdout():
            code = subprocess.call(procs.module_cmd("health_dashboard", "sync"), **procs.hidden())
        else:
            with open(paths.sync_log, "a", encoding="utf-8") as log:
                code = subprocess.call(procs.module_cmd("health_dashboard", "sync"),
                                       stdout=log, stderr=log, **procs.hidden())
        append_log(paths.sync_log, f"exit {code}\n")
        paths.last_sync.touch()
    finally:
        paths.sync_lock.unlink(missing_ok=True)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", action="store_true", help="run the sync here (the detached child does this)")
    args = ap.parse_args(argv)
    paths = get_paths()
    run(paths) if args.run else start(paths)


if __name__ == "__main__":
    main()
