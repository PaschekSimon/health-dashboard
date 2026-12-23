"""The two GitHub Actions calls the cloud app makes, with GH_DISPATCH_TOKEN (a
fine-grained token for this repository with Actions: read and write):

    dispatch("sync.yml", {"reason": "button", "run_id": "12"})   start a sync run
    enable("sync.yml")                                            switch a workflow back on

GitHub switches scheduled workflows off after 60 days without activity in the
repository, so a daily Vercel cron (/api/cron/keepalive) calls enable() for
both. Errors say what GitHub answered, never the token.

The repository is HEALTH_GITHUB_REPO (owner/name), else the one Vercel deploys
from (VERCEL_GIT_REPO_OWNER / VERCEL_GIT_REPO_SLUG), else this project's. The
branch the workflow runs on is HEALTH_GITHUB_REF (default master).
"""

import json
import os
import urllib.error
import urllib.request

API = "https://api.github.com"
DEFAULT_REPO = "PaschekSimon/health-dashboard"
TOKEN_ENV = "GH_DISPATCH_TOKEN"
WORKFLOWS = ("sync.yml", "morning.yml")
TIMEOUT = 15


class GitHubError(RuntimeError):
    pass


def repo():
    env = os.environ.get
    if env("HEALTH_GITHUB_REPO"):
        return env("HEALTH_GITHUB_REPO").strip()
    if env("VERCEL_GIT_REPO_OWNER") and env("VERCEL_GIT_REPO_SLUG"):
        return f"{env('VERCEL_GIT_REPO_OWNER')}/{env('VERCEL_GIT_REPO_SLUG')}"
    return DEFAULT_REPO


def configured():
    return bool(os.environ.get(TOKEN_ENV, "").strip())


def _call(method, path, body=None):
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        raise GitHubError(f"{TOKEN_ENV} is not set, so the app can't start GitHub Actions runs")
    req = urllib.request.Request(
        f"{API}/repos/{repo()}/{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "health-dashboard",
                 **({"Content-Type": "application/json"} if body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read() or b"{}").get("message") or ""
        except ValueError:
            message = ""
        raise GitHubError(f"GitHub answered {e.code}{': ' + message if message else ''}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise GitHubError(f"GitHub not reachable ({type(e).__name__})") from None


def dispatch(workflow, inputs):
    """Start a workflow_dispatch run of `workflow` with string inputs."""
    _call("POST", f"actions/workflows/{workflow}/dispatches",
          {"ref": os.environ.get("HEALTH_GITHUB_REF") or "master", "inputs": inputs})


def enable(workflow):
    """Switch a workflow on (a no-op when it is on already)."""
    _call("PUT", f"actions/workflows/{workflow}/enable")
