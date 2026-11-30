"""Assign the remaining queue via the API so the dashboard can be inspected.
Writes only SQLite decisions -- never the dictionary. Undo with demo_clear.py."""
import sys, json, urllib.request
BASE = "http://localhost:8000"

def call(path, method="GET", body=None):
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(BASE+path, data=data, method=method,
                                 headers={"Content-Type":"application/json"} if data else {})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())

q = call("/api/transactions?filter=review&grouped=true&limit=500")
cats = call("/api/parse", "POST", {})["categories"]
print("queue groups:", q["total"])
# Spread them across categories deterministically; ignore the transfers.
n_assigned = n_ignored = 0
for i, g in enumerate(q["items"]):
    if "העברה" in g["description"]:
        call("/api/decisions/ignore", "POST", {"txn_ids": g["ids"]}); n_ignored += 1
    else:
        call("/api/decisions/assign", "POST", {"txn_ids": g["ids"], "category": cats[i % len(cats)]})
        n_assigned += 1
print("assigned %d groups, ignored %d" % (n_assigned, n_ignored))
s = call("/api/summary")
print("gated:", s["gated"], "| pending:", s["review_pending"], "| expense:", s["expense_total"])
