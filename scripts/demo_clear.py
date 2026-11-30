"""Remove every stored decision, restoring the pristine state."""
import sys; sys.path.insert(0, ".")
from app import store
rows = store.list_decisions()
for d in rows:
    store.clear_decision(d["txn_id"])
print("cleared %d decisions; remaining: %d" % (len(rows), len(store.list_decisions())))
