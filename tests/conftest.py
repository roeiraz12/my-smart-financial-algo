"""Test harness.

Every test runs against freshly generated synthetic data in a temp folder and
a throwaway SQLite file. The environment is set HERE, at import time, because
app.config resolves its paths when it is first imported -- before any test
module can import the app.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import make_sample_data  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="budget-tests-"))
DATA_DIR = _TMP / "data"
SAMPLE = make_sample_data.generate(DATA_DIR)
os.environ["BUDGET_DATA_DIR"] = str(DATA_DIR)
os.environ["BUDGET_DB"] = str(_TMP / "test.sqlite3")

from fastapi.testclient import TestClient  # noqa: E402

from app import pipeline, store  # noqa: E402
from app.config import DATA_DIR as APP_DATA_DIR, DB_PATH, settings  # noqa: E402

# Belt and braces: never let a test touch anything outside the temp folder.
assert APP_DATA_DIR == DATA_DIR.resolve(), APP_DATA_DIR
assert DB_PATH.resolve().parent == _TMP.resolve(), DB_PATH

# The cycle most tests work in: complete in both files, with a non-empty queue.
CYCLE = "2026-10-15"


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="session")
def sample() -> dict[str, Path]:
    return SAMPLE


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return DATA_DIR


@pytest.fixture(scope="session")
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


def reset_state() -> None:
    """Forget every stored decision, split, cash row, override and window."""
    for d in store.list_decisions():
        store.clear_decision(d["txn_id"])
    for tid in list(store.all_splits()):
        store.clear_splits(tid)
    for tid in list(store.get_amount_overrides()):
        store.clear_amount_override(tid)
    for e in store.list_cash_entries():
        store.delete_cash_entry(e["id"])
    with store.connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE key IN ('range_start','range_end')")
    settings.range_start = settings.range_end = ""


@pytest.fixture()
def api(client, sample):
    """A client on a clean slate, with the dictionary restored afterwards."""
    dictionary = sample["dictionary"]
    original = dictionary.read_bytes()
    reset_state()
    client.post("/api/parse", json={"force": True})
    client.put("/api/cycle", json={"key": CYCLE})
    yield client
    lock = dictionary.parent / ("~$" + dictionary.name)
    lock.unlink(missing_ok=True)
    dictionary.write_bytes(original)
    reset_state()
    pipeline.invalidate()
