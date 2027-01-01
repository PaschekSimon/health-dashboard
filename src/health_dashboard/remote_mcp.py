"""The health-app MCP over HTTPS, for AI apps that run in the cloud (Meta Muse).

Claude Desktop starts the MCP on the PC over stdio (mcp_server.py). A cloud
assistant can't reach that, so the API also serves the read tools at /mcp
(on Vercel: https://<app>/api/mcp), as Streamable HTTP:

- Read only: days, whether the user is asleep, trends, runs, scores, annotations and the sync status. No
  tool adds or deletes annotations or starts a sync on request (a question
  still starts one in the background when the data is over 3 h old, as the
  app does when it opens).
- Its own login: MCP_TOKEN (32+ characters), sent as
  `Authorization: Bearer <MCP_TOKEN>`, or in the address for apps that only
  take a URL: /mcp/<MCP_TOKEN>. Without MCP_TOKEN the route answers 404, so a
  deployment never opens it by accident. The app password doesn't open it,
  and the token doesn't open the rest of the API.
- Stateless with JSON answers, because every Vercel request may land on a
  fresh function: each request gets its own session manager.
- The MCP library is loaded by the first request with a valid token, not by
  importing this module: it takes longer to import than the rest of the app,
  and most cold starts on Vercel are for the web app.
"""

import os
from functools import lru_cache

from starlette.responses import JSONResponse, PlainTextResponse

from . import auth
from .hosts import allowed_host, hostname

MIN_TOKEN = 32
READ_TOOLS = ("get_day", "get_sleep_state", "get_trend", "list_runs", "get_run", "list_annotations",
              "explain_score", "get_healthspan", "get_sync_status")


@lru_cache(maxsize=1)
def _server():
    """The MCP server with the read tools of mcp_server.py."""
    from . import mcp_server as local

    server = local.FastMCP("health-app", instructions=(
        "Simon's own health data from his Pixel Watch 3 (Google Health), with WHOOP-style scores: Recovery %, "
        "Sleep Performance, Strain and Healthspan age. Nights are named by the wake-up date. Read only. "
        + local.SLEEP_HINT))
    for name in READ_TOOLS:
        server.add_tool(getattr(local, name))
    return server


def token():
    t = os.environ.get("MCP_TOKEN", "")
    return t if len(t) >= MIN_TOKEN else ""


def _split(path):
    """('', path) or (token from the path, the rest)."""
    parts = path.strip("/").split("/", 1)
    if parts[0] and len(parts[0]) >= MIN_TOKEN:
        return parts[0], "/" + (parts[1] if len(parts) > 1 else "")
    return "", path


def allowed(authorization, path_token):
    want = token()
    if not want:
        return False
    return auth.same(authorization or "", f"Bearer {want}") or auth.same(path_token, want)


async def app(scope, receive, send):
    """ASGI app for /mcp (McpRoute)."""
    if scope["type"] != "http":
        return
    path_token, rest = _split(scope.get("path", "/"))
    headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
    if not token():
        return await JSONResponse({"detail": "not found"}, status_code=404)(scope, receive, send)
    if not allowed(headers.get("authorization"), path_token):
        resp = JSONResponse({"detail": "MCP token required"}, status_code=401,
                            headers={"WWW-Authenticate": 'Bearer realm="health-app"'})
        return await resp(scope, receive, send)
    if rest not in ("/", ""):
        return await JSONResponse({"detail": "not found"}, status_code=404)(scope, receive, send)
    # The token stays out of the path the MCP layer sees (and logs).
    scope = dict(scope, path="/", raw_path=b"/")
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    manager = StreamableHTTPSessionManager(app=_server()._lowlevel_server, json_response=True, stateless=True)
    async with manager.run():
        await manager.handle_request(scope, receive, send)


class McpRoute:
    """Sends /mcp and /mcp/<token> (also under /api) to `app` above and
    everything else to the wrapped app. The Host check holds here too."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if path == "/api" or path.startswith("/api/"):
                path = path[4:] or "/"
            if path == "/mcp" or path.startswith("/mcp/"):
                host = hostname(dict(scope.get("headers", [])).get(b"host", b"").decode("latin-1"))
                if not allowed_host(host):
                    return await PlainTextResponse("unknown host", status_code=403)(scope, receive, send)
                return await app(dict(scope, path=path[4:] or "/"), receive, send)
        await self.app(scope, receive, send)
