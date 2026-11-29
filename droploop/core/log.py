"""Read access to the write log."""
from __future__ import annotations


def recent(n: int = 20, store=None) -> list[dict]:
    """Newest first."""
    from .store import get_store
    return list(reversed((store or get_store()).writes()))[:n]
