"""Vercel entry point: the FastAPI backend as one Python function under /api.

vercel.json sends every /api/... request here. The app strips the /api prefix
itself (app.py), so the routes are the same as on the PC. The web app is not
served from here: Vercel's CDN serves the Vite build at /app/.
"""

import sys
from pathlib import Path

# The package lives in src/ (src layout) and isn't installed as a package on
# Vercel, so put src/ on the path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from health_dashboard.app import app  # noqa: E402

__all__ = ["app"]
