"""ADK package for DropLoop. `adk run droploop/agent` / `adk web droploop` load root_agent."""
import pathlib
import sys

# `adk run` puts droploop/ (not the repo root) on sys.path; core imports need the root.
_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from . import agent  # noqa: E402,F401
from .agent import root_agent  # noqa: E402,F401
