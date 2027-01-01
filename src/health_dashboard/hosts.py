"""Which host names and origins may talk to the API (the guard in app.py says
why). Standard library only: the MCP route checks its caller with this before
anything heavy is imported (remote_mcp.py)."""

import ipaddress
import os
from urllib.parse import urlsplit

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
# this PC, the LAN (IPv4 private ranges, link-local, IPv6 unique local) and
# the tailnet (Tailscale's 100.64.0.0/10; its IPv6 addresses are unique local)
OWN_NETWORKS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
    "::1/128", "fc00::/7", "fe80::/10")]
VERCEL_HOST_VARS = ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL")


def _extra_hosts():
    names = os.environ.get("HEALTH_ALLOWED_HOSTS", "").split(",")
    names += [os.environ.get(v, "") for v in VERCEL_HOST_VARS]
    return {h.strip().lower().rstrip(".") for h in names if h.strip()}


def allowed_host(name):
    """localhost, an IP address, a Tailscale name (*.ts.net), a bare machine
    name without dots, or HEALTH_ALLOWED_HOSTS. A rebinding attack needs a
    public DNS name, and those always have a dot."""
    name = (name or "").lower().rstrip(".")
    if not name:
        return False
    if name in LOCAL_HOSTS or name in _extra_hosts() or name.endswith(".ts.net") or "." not in name:
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def allowed_origin(origin):
    """Origin of a page that may write: one on a name allowed_host accepts, or
    on an IP address of this PC, the LAN or the tailnet."""
    if not origin or origin == "null":
        return False
    name = urlsplit(origin).hostname
    try:
        ip = ipaddress.ip_address(name or "")
    except ValueError:
        return allowed_host(name)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in n for n in OWN_NETWORKS)


def hostname(netloc):
    """The name in a Host header, without the port."""
    try:
        return urlsplit("//" + netloc).hostname
    except ValueError:
        return None
