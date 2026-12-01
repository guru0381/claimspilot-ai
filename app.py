"""Entry point for hosts that look for a web app at the project root (Vercel).

Locally, use `claimspilot serve`. This file only makes the package importable from the
source tree and re-exports the FastAPI app, so there is one app and one way it is built.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from claimspilot.api.main import app  # noqa: E402

__all__ = ["app"]
