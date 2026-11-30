"""Diagnostic: discover and read the three input files, print what was parsed.

Reads whatever folder the app would read (BUDGET_DATA_DIR, default data/), so
point it at the synthetic set to try it:

    BUDGET_DATA_DIR=sample-data python scripts/gate_read.py

The assertions that used to live in the gate_*.py scripts are now the pytest
suite under tests/.
"""
import sys, json
sys.path.insert(0, ".")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
from app.discovery import resolve_input
from app.readers import read_bank, read_credit_xlsx, read_dictionary_xlsx

bank, _ = resolve_input("bank")
credit, _ = resolve_input("credit")
dic, _ = resolve_input("dictionary")
print("discovered:")
for c in (bank, credit, dic):
    print("   %-12s %-40s matched_on=%s" % (c.kind, c.name, c.matched_on))
print()

b = read_bank(bank.path)
c = read_credit_xlsx(credit.path)
d = read_dictionary_xlsx(dic.path)

for tag, r in (("BANK", b), ("CREDIT", c), ("DICT", d)):
    print("=== %s ===" % tag)
    print(json.dumps(r.info, ensure_ascii=False, indent=2, default=str))
    for w in r.warnings:
        print("   warn:", w["code"], "-", w.get("message", ""))
    print()

total = len(b.df) + len(c.df)
dropped = c.info["dropped"]["null_date"] + c.info["dropped"]["bad_amount"] \
        + b.info["dropped"]["null_date"] + b.info["dropped"]["bad_amount"]
ck = c.info["checksum"]
# The issuer's own total omits transactions it has not billed yet, so an
# exactly-explained gap is a pass, not a failure.
if ck["ok"]:
    verdict = "OK"
elif ck.get("explained_by") == "unbilled":
    verdict = "OK (file total omits %s of unbilled charges)" % ck.get("gap")
else:
    verdict = "MISMATCH"
print("GATE: %d rows | %d dropped | checksum %s %s" % (
    total, dropped, ck["parsed_total"], verdict))
print()
print("bank sample:")
print(b.df[["date","description","amount_signed"]].head(4).to_string(index=False))
print("credit sample:")
print(c.df[["date","description","amount_signed","card"]].head(4).to_string(index=False))
