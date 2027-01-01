"""Vercel entry point: the backend as one Python function under /api.

vercel.json sends every /api/... request here. The app strips the /api prefix
itself (app.py), so the routes are the same as on the PC. The web app is not
served from here: Vercel's CDN serves the Vite build at /app/.

A cold start loads only what its first request needs: FastAPI and the routes
for the web app, or the MCP library for /api/mcp (remote_mcp.py). Each is about
half of the import time. The other half loads if a request for it lands on the
same instance later.
"""

import sys
from pathlib import Path

# The package lives in src/ (src layout) and isn't installed as a package on
# Vercel, so put src/ on the path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from health_dashboard.remote_mcp import McpRoute  # noqa: E402


async def api(scope, receive, send):
    """The FastAPI app, imported by the first request for it.

    The lifespan stops here. Its only job is to create the annotations and
    sync_runs tables, which on Turso the sync does (cloud.py); checking them
    on every cold start took 0.2 s."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            await send({"type": message["type"] + ".complete"})
            if message["type"] == "lifespan.shutdown":
                return
    from health_dashboard.app import app as backend
    await backend(scope, receive, send)


app = McpRoute(api)

__all__ = ["app"]
