"""SQLite persistence for user decisions.

Every decision is keyed by the transaction's content hash, so re-reading next
month's superset file re-applies them automatically: the user never redoes
work. The snapshot columns make an orphaned decision human-readable and make a
future normalize_text() change migratable rather than fatal.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

import pandas as pd

from .config import DB_PATH, ID_RECIPE, NORM_VERSION, SCHEMA_VERSION, ensure_dirs
from .errors import DbLocked

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
  txn_id         TEXT PRIMARY KEY,
  action         TEXT NOT NULL CHECK (action IN ('assign','ignore')),
  category       TEXT,
  note           TEXT,
  wrote_dict     INTEGER NOT NULL DEFAULT 0 CHECK (wrote_dict IN (0,1)),
  overrides_auto INTEGER NOT NULL DEFAULT 0 CHECK (overrides_auto IN (0,1)),
  remember       INTEGER NOT NULL DEFAULT 0 CHECK (remember IN (0,1)),
  prev_category  TEXT,
  prev_source    TEXT,
  prev_score     REAL,
  prev_key       TEXT,
  source_kind    TEXT NOT NULL CHECK (source_kind IN ('bank','credit')),
  txn_date       TEXT NOT NULL,
  cycle_key      TEXT NOT NULL,
  description    TEXT NOT NULL,
  amount_abs     REAL NOT NULL,
  direction      TEXT NOT NULL CHECK (direction IN ('debit','credit')),
  card           TEXT,
  created_at     TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
  last_seen_at   TEXT,
  CHECK (action <> 'assign' OR category IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS ix_decisions_cycle  ON decisions(cycle_key);
CREATE INDEX IF NOT EXISTS ix_decisions_action ON decisions(action);
CREATE INDEX IF NOT EXISTS ix_decisions_seen   ON decisions(last_seen_at);

CREATE TABLE IF NOT EXISTS decision_log (
  seq      INTEGER PRIMARY KEY AUTOINCREMENT,
  txn_id   TEXT NOT NULL,
  op       TEXT NOT NULL CHECK (op IN ('assign','ignore','clear','auto_reapply','relink')),
  category TEXT,
  payload  TEXT,
  at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_log_txn ON decision_log(txn_id);

CREATE TABLE IF NOT EXISTS app_settings (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS dictionary_writes (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  category     TEXT NOT NULL,
  expense_raw  TEXT NOT NULL,
  expense_norm TEXT NOT NULL,
  txn_id       TEXT,
  op           TEXT NOT NULL CHECK (op IN ('append','update','delete')),
  status       TEXT NOT NULL CHECK (status IN ('pending','written','duplicate','conflict','failed')),
  strategy     TEXT,
  excel_row    INTEGER,
  table_ref    TEXT,
  backup_path  TEXT,
  error        TEXT,
  at           TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_dictwrite_live
  ON dictionary_writes(expense_norm, category) WHERE status = 'written';

CREATE TABLE IF NOT EXISTS splits (
  txn_id     TEXT NOT NULL,
  part_index INTEGER NOT NULL,
  amount     REAL NOT NULL,
  category   TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (txn_id, part_index)
);

CREATE TABLE IF NOT EXISTS amount_overrides (
  txn_id     TEXT PRIMARY KEY,
  amount     REAL NOT NULL,
  original   REAL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cash_entries (
  id          TEXT PRIMARY KEY,
  entry_date  TEXT NOT NULL,
  description TEXT NOT NULL,
  amount      REAL NOT NULL,
  category    TEXT,
  direction   TEXT NOT NULL CHECK (direction IN ('debit','credit')),
  note        TEXT,
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_cash_date ON cash_entries(entry_date);

CREATE TABLE IF NOT EXISTS parse_runs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  at          TEXT NOT NULL DEFAULT (datetime('now')),
  bank_path   TEXT, bank_fp   TEXT,
  credit_path TEXT, credit_fp TEXT,
  dict_path   TEXT, dict_fp   TEXT,
  encoding    TEXT,
  n_txn       INTEGER,
  n_cycles    INTEGER,
  column_map  TEXT,
  warnings    TEXT
);
"""


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """A fresh connection per use: FastAPI runs sync endpoints in a threadpool
    and sqlite3 connections are not thread-safe. At a few hundred rows there is no case
    for a pool."""
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc).lower():
            raise DbLocked() from exc
        raise
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for key, value in (
            ("schema_version", SCHEMA_VERSION),
            ("norm_version", NORM_VERSION),
            ("id_recipe", ID_RECIPE),
        ):
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO NOTHING",
                (key, value),
            )
    _migrate_remember_column()


_REMEMBER_DDL = (
    "ALTER TABLE decisions ADD COLUMN remember "
    "INTEGER NOT NULL DEFAULT 0 CHECK (remember IN (0,1))"
)


def _has_remember(conn: sqlite3.Connection) -> bool:
    return any(r["name"] == "remember" for r in conn.execute("PRAGMA table_info(decisions)"))


def _migrate_remember_column() -> None:
    """Add `decisions.remember` to a database created before it existed.

    Only "שמור וזכור להבא" teaches a merchant now. Every decision stored
    before this column existed was taught under the old rule, so those rows are
    grandfathered to remember=1 -- once, in the same transaction that adds the
    column. The column's presence is the marker: on every later startup the
    check below finds it and nothing runs, so a later one-off classification
    is never promoted to a learned one.
    """
    with connect() as conn:
        if _has_remember(conn):
            return
        has_rows = conn.execute("SELECT 1 FROM decisions LIMIT 1").fetchone() is not None
    if has_rows:
        # This rewrites user data. backup_db() opens its own connection and
        # never calls init_db(), so there is no recursion.
        backup_db()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Re-checked under the write lock: a second process starting at
            # the same moment must not grandfather rows twice.
            if not _has_remember(conn):
                conn.execute(_REMEMBER_DDL)
                conn.execute("UPDATE decisions SET remember = 1 WHERE category IS NOT NULL")
                conn.execute(
                    "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (SCHEMA_VERSION,),
                )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def meta_mismatch() -> dict[str, Any] | None:
    """Detect that normalize_text changed under stored decisions."""
    with connect() as conn:
        rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM schema_meta")}
    stale = {
        k: (rows.get(k), current)
        for k, current in (("norm_version", NORM_VERSION), ("id_recipe", ID_RECIPE))
        if rows.get(k) is not None and rows.get(k) != current
    }
    return stale or None


# --- settings --------------------------------------------------------------

def get_setting(key: str, default: str | None = None) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: Any) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
            (key, str(value)),
        )


# --- where the month starts -------------------------------------------------
#
# Two values per source. The ANCHOR is the transaction that opens the current
# window; it is cleared whenever the window moves, because it describes that
# window and no other. The CURSOR is the last transaction the previous
# confirmed month included, and it is what lets the app propose next month's
# start instead of asking from scratch every time.

ANCHOR_SOURCES = ("bank", "credit")


ANCHOR_EDGES = ("start", "end")


def set_anchor(edge: str, source: str, txn_id: str | None) -> None:
    key = f"{edge}_anchor_{source}"
    if txn_id:
        set_setting(key, txn_id)
    else:
        with connect() as conn:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))


def set_start_anchor(source: str, txn_id: str | None) -> None:
    set_anchor("start", source, txn_id)


def clear_start_anchors() -> None:
    """Both edges, both files. They describe one window and no other."""
    with connect() as conn:
        conn.executemany(
            "DELETE FROM app_settings WHERE key = ?",
            [(f"{e}_anchor_{s}",) for e in ANCHOR_EDGES for s in ANCHOR_SOURCES],
        )


def set_anchor_cursor(source: str, txn_id: str | None) -> None:
    key = f"anchor_cursor_{source}"
    if txn_id:
        set_setting(key, txn_id)
    else:
        with connect() as conn:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))


def get_anchor_cursor(source: str) -> str | None:
    return get_setting(f"anchor_cursor_{source}")


def all_settings() -> dict[str, str]:
    with connect() as conn:
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM app_settings")}


# --- decisions -------------------------------------------------------------

def _snapshot(row: Any) -> tuple:
    return (
        row.source,
        row.date.isoformat() if hasattr(row.date, "isoformat") else str(row.date),
        row.cycle_key,
        row.description,
        float(row.amount_abs),
        row.direction,
        row.card,
    )


def _log(conn: sqlite3.Connection, txn_id: str, op: str, category: str | None, payload: dict) -> None:
    conn.execute(
        "INSERT INTO decision_log(txn_id, op, category, payload) VALUES(?,?,?,?)",
        (txn_id, op, category, json.dumps(payload, ensure_ascii=False, default=str)),
    )


def upsert_assign(
    txn_id: str,
    category: str,
    *,
    row: Any,
    auto_category: str | None,
    auto_source: str | None,
    auto_score: float | None,
    auto_key: str | None,
    wrote_dict: bool = False,
    note: str | None = None,
    remember: bool = False,
) -> dict[str, Any]:
    """Store a classification. `remember` is the user's intent ("שמור וזכור
    להבא"), not whether the dictionary write succeeded: only a remembered
    decision teaches the merchant (see `learned_mappings`). Re-assigning
    without it un-teaches this transaction."""
    overrides_auto = bool(auto_category) and auto_source in ("exact", "fuzzy")
    snap = _snapshot(row)
    with connect() as conn:
        prev = conn.execute(
            "SELECT action, category FROM decisions WHERE txn_id = ?", (txn_id,)
        ).fetchone()
        conn.execute(
            """
            INSERT INTO decisions(
                txn_id, action, category, note, wrote_dict, overrides_auto, remember,
                prev_category, prev_source, prev_score, prev_key,
                source_kind, txn_date, cycle_key, description, amount_abs, direction, card,
                last_seen_at)
            VALUES(?, 'assign', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(txn_id) DO UPDATE SET
                action='assign', category=excluded.category, note=excluded.note,
                wrote_dict=MAX(decisions.wrote_dict, excluded.wrote_dict),
                overrides_auto=excluded.overrides_auto,
                remember=excluded.remember,
                prev_category=excluded.prev_category, prev_source=excluded.prev_source,
                prev_score=excluded.prev_score, prev_key=excluded.prev_key,
                cycle_key=excluded.cycle_key, updated_at=datetime('now'),
                last_seen_at=datetime('now')
            """,
            (
                txn_id,
                category,
                note,
                int(wrote_dict),
                int(overrides_auto),
                int(bool(remember)),
                auto_category,
                auto_source,
                auto_score,
                auto_key,
                *snap,
            ),
        )
        _log(
            conn,
            txn_id,
            "assign",
            category,
            {
                "prev": dict(prev) if prev else None,
                "auto": {
                    "category": auto_category,
                    "source": auto_source,
                    "score": auto_score,
                    "key": auto_key,
                },
                "wrote_dict": wrote_dict,
                "remember": bool(remember),
            },
        )
    return {"overrides_auto": overrides_auto, "prev": dict(prev) if prev else None}


def upsert_ignore(txn_id: str, *, row: Any, note: str | None = None) -> dict[str, Any]:
    """Drop a transaction from the totals, remembering what it was.

    The category the user had chosen is kept on the ignore row itself (the
    schema allows it -- only an `assign` is required to have one). Blanking it
    made `החזר` a lie: the transaction came back with whatever the matcher
    would guess today rather than what the user had decided, and the merchant
    was un-learned everywhere else at the same time.

    `remember` is left as it was for the same reason: an ignore keeps whatever
    the previous assign taught. A brand-new ignore row teaches nothing (0).
    """
    snap = _snapshot(row)
    with connect() as conn:
        prev = conn.execute(
            "SELECT action, category FROM decisions WHERE txn_id = ?", (txn_id,)
        ).fetchone()
        kept = prev["category"] if prev and prev["action"] == "assign" else None
        conn.execute(
            """
            INSERT INTO decisions(
                txn_id, action, category, note,
                source_kind, txn_date, cycle_key, description, amount_abs, direction, card,
                last_seen_at)
            VALUES(?, 'ignore', ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(txn_id) DO UPDATE SET
                action='ignore', category=excluded.category, note=excluded.note,
                cycle_key=excluded.cycle_key, updated_at=datetime('now'),
                last_seen_at=datetime('now')
            """,
            (txn_id, kept, note, *snap),
        )
        _log(conn, txn_id, "ignore", kept, {"prev": dict(prev) if prev else None})
    return {"prev": dict(prev) if prev else None, "kept_category": kept}


def mark_wrote_dict(txn_id: str, wrote: bool = True) -> None:
    """Flag a stored decision as having reached `מילון.xlsx`.

    Separate from `upsert_assign` because the decision is now saved BEFORE
    the dictionary write is attempted -- the write is the part that can fail.
    """
    with connect() as conn:
        conn.execute(
            "UPDATE decisions SET wrote_dict = ?, updated_at = datetime('now') WHERE txn_id = ?",
            (1 if wrote else 0, txn_id),
        )


def restore_ignored(txn_id: str) -> str | None:
    """Undo an ignore. Returns the category it was put back to, if any.

    When the ignore displaced a manual classification, that classification
    comes back exactly; otherwise the row is simply removed and the matcher
    decides again.
    """
    with connect() as conn:
        row = conn.execute(
            "SELECT action, category FROM decisions WHERE txn_id = ?", (txn_id,)
        ).fetchone()
        if row is None or row["action"] != "ignore":
            return None
        if row["category"]:
            conn.execute(
                "UPDATE decisions SET action='assign', updated_at=datetime('now') "
                "WHERE txn_id = ?",
                (txn_id,),
            )
            _log(conn, txn_id, "assign", row["category"], {"restored": True})
            return str(row["category"])
        conn.execute("DELETE FROM decisions WHERE txn_id = ?", (txn_id,))
        _log(conn, txn_id, "clear", None, {"restored": True})
        return None


def clear_decision(txn_id: str) -> bool:
    with connect() as conn:
        prev = conn.execute("SELECT * FROM decisions WHERE txn_id = ?", (txn_id,)).fetchone()
        if prev is None:
            return False
        conn.execute("DELETE FROM decisions WHERE txn_id = ?", (txn_id,))
        _log(conn, txn_id, "clear", None, {"prev": dict(prev)})
    return True


def get_decision(txn_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM decisions WHERE txn_id = ?", (txn_id,)).fetchone()
    return dict(row) if row else None


def list_decisions(cycle: str | None = None, action: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM decisions WHERE 1=1"
    args: list[Any] = []
    if cycle:
        sql += " AND cycle_key = ?"
        args.append(cycle)
    if action:
        sql += " AND action = ?"
        args.append(action)
    sql += " ORDER BY updated_at DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def history(txn_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT seq, op, category, payload, at FROM decision_log "
            "WHERE txn_id = ? ORDER BY seq DESC LIMIT ?",
            (txn_id, limit),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["payload"] = json.loads(item["payload"]) if item["payload"] else None
        except json.JSONDecodeError:
            item["payload"] = None
        out.append(item)
    return out


def touch_seen(txn_ids: Iterable[str]) -> None:
    ids = list(txn_ids)
    if not ids:
        return
    with connect() as conn:
        conn.executemany(
            "UPDATE decisions SET last_seen_at = datetime('now') WHERE txn_id = ?",
            [(i,) for i in ids],
        )


def apply_decisions(df: pd.DataFrame) -> pd.DataFrame:
    """Layer stored decisions over freshly computed auto categorisation.

    The auto values are preserved in auto_* columns so the UI can show
    "the robot said X, you changed it to Y".
    """
    df = df.copy()
    n = len(df)
    df["auto_category"] = df["category"]
    df["auto_source"] = df["match_source"]
    df["auto_score"] = df["match_score"]
    df["auto_key"] = df["matched_key"]
    df["ignored"] = False
    df["note"] = None
    df["is_manual"] = False

    if n == 0:
        return df

    stored = {d["txn_id"]: d for d in list_decisions()}
    if not stored:
        touch_seen([])
        return df

    categories = list(df["category"])
    sources = list(df["match_source"])
    scores = list(df["match_score"])
    keys = list(df["matched_key"])
    ignored = list(df["ignored"])
    notes = list(df["note"])
    manual = list(df["is_manual"])

    for pos, txn_id in enumerate(df["id"]):
        decision = stored.get(txn_id)
        if decision is None:
            continue
        notes[pos] = decision.get("note")
        if decision["action"] == "assign":
            categories[pos] = decision["category"]
            sources[pos] = "dictionary-write" if decision["wrote_dict"] else "manual"
            scores[pos] = None
            keys[pos] = None
            manual[pos] = True
        elif decision["action"] == "ignore":
            ignored[pos] = True
            sources[pos] = "ignored"
            manual[pos] = True

    df["category"] = categories
    df["match_source"] = sources
    df["match_score"] = scores
    df["matched_key"] = keys
    df["ignored"] = ignored
    df["note"] = notes
    df["is_manual"] = manual

    touch_seen(set(df["id"]) & set(stored))
    return df


def learned_mappings() -> dict[str, str]:
    """Merchant -> category, learned from the user's own past decisions.

    This is what makes the app get quieter every month. Only decisions the
    user stored with "שמור וזכור להבא" (remember = 1) teach: a plain
    "סווג רק הפעם" is a one-off for that transaction and is never applied to
    the same merchant elsewhere -- some purchases are classified by context
    (e.g. a pharmacy run that belongs to a one-time event), not by the shop.
    Decisions stored before this rule existed were grandfathered to remember=1.

    Most-recent-wins among remembered decisions, so correcting a merchant with
    "שמור וזכור" updates it everywhere, and re-classifying a remembered
    transaction with plain "סווג" un-teaches it. Derived from `decisions`, so there is
    no second store to keep in sync.
    """
    from .textnorm import normalize_text

    with connect() as conn:
        rows = conn.execute(
            # An ignore row carries the category it displaced, and that is
            # still the user's own classification of that merchant -- dropping
            # one transaction must not send every other month's rows of the
            # same shop back to the queue.
            "SELECT description, category FROM decisions "
            "WHERE category IS NOT NULL AND remember = 1 "
            "ORDER BY updated_at ASC, rowid ASC"
        ).fetchall()

    out: dict[str, str] = {}
    for row in rows:
        key = normalize_text(row["description"])
        if key:
            out[key] = row["category"]
    return out


# --- expense splits ---------------------------------------------------------

def set_splits(txn_id: str, parts: list[tuple[float, str]]) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM splits WHERE txn_id = ?", (txn_id,))
        conn.executemany(
            "INSERT INTO splits(txn_id, part_index, amount, category) VALUES(?,?,?,?)",
            [(txn_id, i, float(amount), category) for i, (amount, category) in enumerate(parts)],
        )
        _log(conn, txn_id, "assign", None, {"split": [[a, c] for a, c in parts]})


def get_splits(txn_id: str) -> list[dict[str, Any]]:
    with connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM splits WHERE txn_id = ? ORDER BY part_index", (txn_id,)
            )
        ]


def clear_splits(txn_id: str) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM splits WHERE txn_id = ?", (txn_id,))
        if cur.rowcount:
            _log(conn, txn_id, "clear", None, {"split": "removed"})
        return bool(cur.rowcount)


def all_splits() -> dict[str, list[dict[str, Any]]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM splits ORDER BY txn_id, part_index").fetchall()
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["txn_id"], []).append(dict(row))
    return out


def update_split_part(txn_id: str, part_index: int, category: str) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE splits SET category = ? WHERE txn_id = ? AND part_index = ?",
            (category, txn_id, part_index),
        )
        return bool(cur.rowcount)


# --- final amounts for transactions the issuer only reserved ---------------
#
# A fuel pump reserves a round 300 and settles the real figure days later. The
# user types the real figure once the month is classified; the provisional one
# is deliberately not kept anywhere the app reads -- only `original`, for the
# audit log.

def set_amount_override(txn_id: str, amount: float, original: float | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO amount_overrides(txn_id, amount, original) VALUES(?,?,?) "
            "ON CONFLICT(txn_id) DO UPDATE SET amount = excluded.amount",
            (txn_id, float(amount), None if original is None else float(original)),
        )
        _log(conn, txn_id, "assign", None, {"final_amount": float(amount), "was": original})


def get_amount_overrides() -> dict[str, float]:
    with connect() as conn:
        return {
            r["txn_id"]: float(r["amount"])
            for r in conn.execute("SELECT txn_id, amount FROM amount_overrides")
        }


def clear_amount_override(txn_id: str) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM amount_overrides WHERE txn_id = ?", (txn_id,))
        if cur.rowcount:
            _log(conn, txn_id, "clear", None, {"final_amount": "removed"})
        return bool(cur.rowcount)


def _backup_dir() -> Path:
    """`backups/` next to whichever database is in use."""
    return DB_PATH.parent / "backups"


# --- cash entries ----------------------------------------------------------
#
# Money that never appears in a statement: cash spent, cash received. Entered
# by hand after the queue is cleared, so the month's total is the real total
# rather than only what the bank happened to see.

def add_cash_entry(
    *,
    entry_date: str,
    description: str,
    amount: float,
    category: str | None,
    direction: str,
    note: str | None = None,
) -> str:
    import hashlib

    payload = f"cash\x1f{entry_date}\x1f{description}\x1f{amount:.2f}\x1f{direction}"
    base = hashlib.blake2b(payload.encode("utf-8"), digest_size=6).hexdigest()
    with connect() as conn:
        # A genuine duplicate (two identical cash payments on one day) must be
        # allowed, so collisions get a suffix rather than being rejected.
        entry_id = f"cash:{base}"
        suffix = 0
        while conn.execute(
            "SELECT 1 FROM cash_entries WHERE id = ?", (entry_id,)
        ).fetchone():
            suffix += 1
            entry_id = f"cash:{base}:{suffix}"
        conn.execute(
            "INSERT INTO cash_entries(id, entry_date, description, amount, category, "
            "direction, note) VALUES(?,?,?,?,?,?,?)",
            (entry_id, entry_date, description, round(float(amount), 2), category, direction, note),
        )
    return entry_id


def list_cash_entries(start: str | None = None, end: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM cash_entries"
    args: list[Any] = []
    if start and end:
        sql += " WHERE entry_date >= ? AND entry_date <= ?"
        args = [start, end]
    sql += " ORDER BY entry_date DESC, created_at DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def update_cash_entry(entry_id: str, **fields: Any) -> bool:
    allowed = {"entry_date", "description", "amount", "category", "direction", "note"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return False
    assignments = ", ".join(f"{k} = ?" for k in sets)
    with connect() as conn:
        cur = conn.execute(
            f"UPDATE cash_entries SET {assignments} WHERE id = ?",
            (*sets.values(), entry_id),
        )
        return bool(cur.rowcount)


def delete_cash_entry(entry_id: str) -> bool:
    with connect() as conn:
        return bool(conn.execute("DELETE FROM cash_entries WHERE id = ?", (entry_id,)).rowcount)


def _unique_backup(directory: Path, stem: str, suffix: str) -> Path:
    """A path nothing is using yet.

    A timestamp is not enough on its own: Windows' clock ticks about every
    15 ms, so two backups taken in quick succession can share a name down to
    the microsecond -- and the second one then overwrites the first, which is
    exactly what a double-tapped month delete did to the only copy of the
    data it was about to erase.
    """
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    target = directory / f"{stem}_{stamp}{suffix}"
    counter = 0
    while target.exists():
        counter += 1
        target = directory / f"{stem}_{stamp}-{counter}{suffix}"
    return target


def backup_db() -> Path:
    """Copy the decision database before anything destructive.

    Deleting a cycle's classifications cannot be undone from the UI, and this
    file is the only record of work that took real effort to produce.
    """
    # Derived from the database being backed up, not a fixed path: a
    # verification run pointed at a throwaway DB then backs up beside it,
    # instead of dropping look-alike files into the real backup folder.
    backup_dir = _backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = _unique_backup(backup_dir, "budget", ".sqlite3")
    with connect() as conn:
        # A plain file copy of a WAL database can miss committed pages, so use
        # sqlite's own backup API.
        with sqlite3.connect(target) as dest:
            conn.backup(dest)
    _prune_db_backups()
    return target


def _prune_db_backups(keep: int = 20) -> None:
    # Only auto-generated backups (budget_<timestamp>) are pruned. A file with
    # any other suffix is one someone named deliberately and must survive.
    existing = sorted(
        (p for p in _backup_dir().glob("budget_*.sqlite3")
         # date_time[_micros][-n]. Anything else is a name someone chose
         # deliberately -- budget_USERWORK_* and the like must survive.
         if re.fullmatch(r"budget_\d{8}_\d{6}(?:_\d{6})?(?:-\d+)?", p.stem)),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in existing[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def decisions_by_cycle() -> dict[str, dict[str, int]]:
    """How much stored work each cycle holds, for the delete confirmation."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT cycle_key, action, COUNT(*) AS n FROM decisions GROUP BY cycle_key, action"
        ).fetchall()
    out: dict[str, dict[str, int]] = {}
    for row in rows:
        entry = out.setdefault(row["cycle_key"], {"assign": 0, "ignore": 0, "splits": 0})
        entry[row["action"]] = row["n"]
    return out


def clear_cycle(cycle_key: str, txn_ids: set[str] | None = None) -> dict[str, int]:
    """Delete every stored decision and split belonging to one cycle.

    The learned merchant mappings derived from those decisions disappear with
    them -- deliberately, since a month is usually wiped precisely because its
    categories were wrong.

    `txn_ids` are the transactions currently in that cycle, needed because the
    splits table has no cycle of its own.
    """
    counts = {"assign": 0, "ignore": 0, "splits": 0}
    with connect() as conn:
        for action in ("assign", "ignore"):
            cur = conn.execute(
                "SELECT COUNT(*) AS n FROM decisions WHERE cycle_key = ? AND action = ?",
                (cycle_key, action),
            ).fetchone()
            counts[action] = int(cur["n"])

        rows = conn.execute(
            "SELECT txn_id FROM decisions WHERE cycle_key = ?", (cycle_key,)
        ).fetchall()
        for row in rows:
            _log(conn, row["txn_id"], "clear", None, {"reason": "cycle_wipe", "cycle": cycle_key})
        conn.execute("DELETE FROM decisions WHERE cycle_key = ?", (cycle_key,))

        if txn_ids:
            placeholders = ",".join("?" * len(txn_ids))
            ids = list(txn_ids)
            found = conn.execute(
                f"SELECT DISTINCT txn_id FROM splits WHERE txn_id IN ({placeholders})", ids
            ).fetchall()
            counts["splits"] = len(found)
            conn.execute(f"DELETE FROM splits WHERE txn_id IN ({placeholders})", ids)
            conn.execute(
                f"DELETE FROM amount_overrides WHERE txn_id IN ({placeholders})", ids
            )
    return counts


def count_window_work(txn_ids: set[str], start: str, end: str) -> dict[str, int]:
    """How much stored work the chosen window holds, so a delete can state it."""
    counts = {"assign": 0, "ignore": 0, "splits": 0, "cash": 0, "amounts": 0}
    if not txn_ids:
        with connect() as conn:
            counts["cash"] = int(
                conn.execute(
                    "SELECT COUNT(*) n FROM cash_entries WHERE entry_date BETWEEN ? AND ?",
                    (start, end),
                ).fetchone()["n"]
            )
        return counts

    ids = list(txn_ids)
    marks = ",".join("?" * len(ids))
    with connect() as conn:
        for action in ("assign", "ignore"):
            counts[action] = int(
                conn.execute(
                    f"SELECT COUNT(*) n FROM decisions WHERE action = ? AND txn_id IN ({marks})",
                    (action, *ids),
                ).fetchone()["n"]
            )
        counts["splits"] = int(
            conn.execute(
                f"SELECT COUNT(DISTINCT txn_id) n FROM splits WHERE txn_id IN ({marks})", ids
            ).fetchone()["n"]
        )
        counts["amounts"] = int(
            conn.execute(
                f"SELECT COUNT(*) n FROM amount_overrides WHERE txn_id IN ({marks})", ids
            ).fetchone()["n"]
        )
        counts["cash"] = int(
            conn.execute(
                "SELECT COUNT(*) n FROM cash_entries WHERE entry_date BETWEEN ? AND ?",
                (start, end),
            ).fetchone()["n"]
        )
    return counts


def clear_window(txn_ids: set[str], start: str, end: str) -> dict[str, int]:
    """Delete every stored decision, split and cash row inside one window.

    Keyed by the transactions actually in the window rather than by a cycle
    label, because the window is now chosen by hand and need not line up with
    any 15th-to-15th cycle. The merchant mappings learned from those decisions
    disappear with them -- a month is usually wiped because its categories
    were wrong.
    """
    counts = count_window_work(txn_ids, start, end)
    ids = list(txn_ids)
    with connect() as conn:
        if ids:
            marks = ",".join("?" * len(ids))
            for row in conn.execute(
                f"SELECT txn_id FROM decisions WHERE txn_id IN ({marks})", ids
            ).fetchall():
                _log(conn, row["txn_id"], "clear", None, {"reason": "window_wipe", "from": start, "to": end})
            conn.execute(f"DELETE FROM decisions WHERE txn_id IN ({marks})", ids)
            conn.execute(f"DELETE FROM splits WHERE txn_id IN ({marks})", ids)
            conn.execute(f"DELETE FROM amount_overrides WHERE txn_id IN ({marks})", ids)
        conn.execute(
            "DELETE FROM cash_entries WHERE entry_date BETWEEN ? AND ?", (start, end)
        )
    return counts


def list_orphans(known_ids: set[str]) -> list[dict[str, Any]]:
    """Decisions with no matching transaction in the current files.

    Never auto-deleted and never counted in a total: rendered from the
    snapshot columns so the user can see what it was.
    """
    return [d for d in list_decisions() if d["txn_id"] not in known_ids]


# --- dictionary write audit -------------------------------------------------

def record_dictionary_write(
    *,
    category: str,
    expense_raw: str,
    expense_norm: str,
    txn_id: str | None,
    op: str,
    status: str,
    strategy: str | None = None,
    excel_row: int | None = None,
    table_ref: str | None = None,
    backup_path: str | None = None,
    error: str | None = None,
) -> None:
    with connect() as conn:
        if status == "written":
            conn.execute(
                "DELETE FROM dictionary_writes WHERE expense_norm = ? AND category = ? "
                "AND status = 'written'",
                (expense_norm, category),
            )
        conn.execute(
            "INSERT INTO dictionary_writes(category, expense_raw, expense_norm, txn_id, op, "
            "status, strategy, excel_row, table_ref, backup_path, error) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                category,
                expense_raw,
                expense_norm,
                txn_id,
                op,
                status,
                strategy,
                excel_row,
                table_ref,
                backup_path,
                error,
            ),
        )


def record_parse_run(info: dict[str, Any]) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO parse_runs(bank_path, bank_fp, credit_path, credit_fp, dict_path, "
            "dict_fp, encoding, n_txn, n_cycles, column_map, warnings) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                info.get("bank_path"),
                info.get("bank_fp"),
                info.get("credit_path"),
                info.get("credit_fp"),
                info.get("dict_path"),
                info.get("dict_fp"),
                info.get("encoding"),
                info.get("n_txn"),
                info.get("n_cycles"),
                json.dumps(info.get("column_map"), ensure_ascii=False, default=str),
                json.dumps(info.get("warnings"), ensure_ascii=False, default=str),
            ),
        )
        return int(cur.lastrowid or 0)
