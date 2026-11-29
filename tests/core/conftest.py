import copy

import pytest

from droploop.core.store import SYSTEM_COLLECTIONS, business, reset_store


@pytest.fixture
def store():
    return reset_store()


def biz(store) -> dict:
    """Business view of every non-system record: what a silent overwrite would change."""
    return {p: business(d) for p, d in store.backend.snapshot().items()
            if p.split("/")[0] not in SYSTEM_COLLECTIONS}


def expect(base: dict, **edits) -> dict:
    """base snapshot with {path: {field: value} | None} edits applied."""
    out = copy.deepcopy(base)
    for path, change in edits.get("changes", {}).items():
        if change is None:
            out.pop(path, None)
        else:
            out.setdefault(path, {}).update(change)
    return out


def diff(a: dict, b: dict) -> list[str]:
    lines = []
    for p in sorted(set(a) | set(b)):
        da, db = a.get(p), b.get(p)
        if da == db:
            continue
        if da is None or db is None:
            lines.append(f"{p}: {da!r} -> {db!r}")
            continue
        for f in sorted(set(da) | set(db)):
            if da.get(f) != db.get(f):
                lines.append(f"{p}.{f}: expected {da.get(f)!r}, found {db.get(f)!r}")
    return lines


SNAPSHOT_LINES: list[str] = []


@pytest.fixture
def snap_report(request):
    """Record the expected-vs-actual snapshot diff of a T6 run for the report file."""
    def record(expected: dict, actual: dict):
        d = diff(expected, actual)
        SNAPSHOT_LINES.append(f"{request.node.name}: {'0 silent overwrites' if not d else d}")
        return d
    return record


def pytest_sessionfinish(session, exitstatus):
    if SNAPSHOT_LINES:
        import pathlib
        out = pathlib.Path(__file__).resolve().parents[2] / "droploop/.reports/t6-snapshot-diff.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(sorted(SNAPSHOT_LINES)) + "\n")
