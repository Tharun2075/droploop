"""Property: random write / outside-edit / undo sequences never overwrite a value the undone
writes did not put there."""
from hypothesis import given, settings, strategies as st

from droploop.core import undo
from droploop.core.store import Ctx, reset_store
from tests.core.conftest import biz

PATHS = ["orders/O-101", "orders/O-102", "orders/O-103"]
FIELDS = ["status", "note", "cash_inr"]

write = st.tuples(st.just("write"), st.sampled_from(PATHS),
                  st.lists(st.sampled_from(FIELDS), min_size=1, max_size=3, unique=True),
                  st.sampled_from(["s-1", "s-2", "s-3"]))
raw = st.tuples(st.just("raw"), st.sampled_from(PATHS), st.sampled_from(FIELDS), st.booleans())
und = st.tuples(st.just("undo"), st.integers(min_value=0, max_value=50))


@settings(max_examples=300, deadline=None)
@given(st.lists(st.one_of(write, raw, und), min_size=1, max_size=25))
def test_undo_never_overwrites_foreign_values(ops):
    store = reset_store()
    n, ids = 0, []
    for op in ops:
        n += 1
        if op[0] == "write":
            _, path, fields, sess = op
            changes = {f: f"w{n}-{f}" for f in fields}
            recs = store.transact(lambda tx: store.set_fields(tx, path, changes, Ctx("t", sess)))
            ids.append(recs[0]["write_id"])
        elif op[0] == "raw":
            _, path, field, bump = op
            doc = store.backend.raw_get(path)
            doc[field] = f"raw{n}"
            doc["version"] += int(bump)
            store.backend.raw_put(path, doc)
        elif ids:
            wid = ids[op[1] % len(ids)]
            pre = biz(store)
            res = undo.undo(wid, "d", "s")
            post = biz(store)
            undone = [store.get(f"writes/{w}") for w in res["undone"]]
            for path in pre:
                for f in pre[path]:
                    if pre[path][f] == post[path].get(f):
                        continue
                    assert any(w["record_path"] == path and w["field"] == f
                               and w["after"] == pre[path][f] for w in undone), \
                        f"undo of {wid} overwrote {path}.{f}={pre[path][f]!r}"
                    assert not str(pre[path][f]).startswith("raw")
            assert set(pre) == set(post)
