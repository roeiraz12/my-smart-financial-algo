"""Every HTTP endpoint. Same origin, /api prefix, small responses."""
from __future__ import annotations

import io
import re
import shutil
import sys
import urllib.parse
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import APIRouter, Body, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from .. import pipeline, store
from ..categorize import build_dictionary
from ..config import (
    CATEGORY_ORDER,
    DATA_DIR,
    DEFERRED_CATEGORY,
    DOWNLOADS_DIR,
    FINAL_AMOUNT_CATEGORIES,
    MUTABLE_SETTING_KEYS,
    TOTAL_ROW_LABEL,
    UPLOAD_DIR,
    settings,
)
from ..cycles import cycle_label, is_valid_cycle_key
from ..dictionary_write import (
    append_mapping,
    choose_strategy,
    near_duplicates,
    remove_row,
    update_row,
)
from ..discovery import KIND_HE, KINDS, detect_kind, find_candidates
from ..errors import (
    AppError,
    CorruptUpload,
    DictionaryConflict,
    DictionaryLocked,
    DictionaryWriteFailed,
    FileTooLarge,
    InputNotFound,
    ProtectedPath,
    SplitMismatch,
    UnknownCategory,
    UnknownCycle,
    UnknownTransaction,
    UnsupportedType,
    BadCycleKey,
)
from ..readers import read_dictionary_xlsx
from ..serialize import clean, group_json, money, txn_json
from ..settlement import reconcile_cycle
from ..textnorm import normalize_text, trim_branch_suffix

router = APIRouter(prefix="/api")


def ok(**payload: Any) -> dict[str, Any]:
    return {"ok": True, **payload}


# Who put a row where it is. This is the axis of trust: the money balancing
# says the arithmetic is right, not that the categories are. `exact` sits on
# the app's side even though the user wrote the dictionary -- the decision
# THIS month was the app's, and a dictionary key quietly catching the wrong
# merchant is exactly the mistake this is meant to surface.
# A split parent is represented by its parts, which are also rows in the
# frame. Counting both would inflate "total in the files" by the split amount,
# so the parent is left out of every figure that sums money.
def _not_split_parent(frame: pd.DataFrame) -> pd.Series:
    if "is_split_parent" not in frame.columns:
        return pd.Series(True, index=frame.index)
    return ~frame["is_split_parent"].fillna(False).astype(bool)


def _classified_expenses(frame: pd.DataFrame) -> pd.DataFrame:
    """The expense rows that carry the month's total: one row per figure.

    Excludes ignored rows, excluded card bills and split parents, each of
    which is accounted for on its own line of the reconciliation.
    """
    if frame.empty:
        return frame
    return frame[
        frame["category"].notna()
        & ~frame["ignored"]
        & ~_flag(frame, "excluded_from_totals")
        & _not_split_parent(frame)
        & (frame["direction"] == "debit")
    ]


DECIDED_BY_APP = ("exact", "fuzzy", "learned")
DECIDED_BY_HUMAN = ("manual", "dictionary-write", "split", "deferred", "cash", "ignored")


def _decided_by(frame: pd.DataFrame, who: str) -> pd.Series:
    sources = DECIDED_BY_APP if who == "app" else DECIDED_BY_HUMAN
    return frame["match_source"].isin(sources)


def _flag(frame: pd.DataFrame, name: str) -> pd.Series:
    """A boolean column as a real boolean mask, present or not."""
    if name not in frame.columns:
        return pd.Series(False, index=frame.index)
    return frame[name].fillna(False).astype(bool)


def _project_relative(path: Path) -> str:
    """A short path for display, falling back to the absolute one.

    A verification run points the database outside the project, so the
    relative form does not always exist.
    """
    try:
        return str(path.relative_to(DATA_DIR.parent))
    except ValueError:
        return str(path)


# --- health and settings ---------------------------------------------------

@router.get("/health")
def health() -> dict[str, Any]:
    import fastapi
    import openpyxl
    import rapidfuzz

    state = pipeline.get_state(required=False)
    return ok(
        version="1.0.0",
        python=sys.version.split()[0],
        deps={
            "pandas": pd.__version__,
            "openpyxl": openpyxl.__version__,
            "rapidfuzz": rapidfuzz.__version__,
            "fastapi": fastapi.__version__,
        },
        db="ok",
        parsed=state is not None,
        last_parse=state.parsed_at.isoformat(timespec="seconds") if state else None,
    )


def _settings_json() -> dict[str, Any]:
    state = pipeline.get_state(required=False)
    return {
        "selected_cycle": state.selected_cycle if state else store.get_setting("selected_cycle"),
        "default_cycle_policy": settings.default_cycle_policy,
        "credit_cycle_basis": settings.credit_cycle_basis,
        "fuzzy_suggest": settings.fuzzy_suggest,
        "fuzzy_auto": settings.fuzzy_auto,
        "exclude_settlements": settings.exclude_settlements,
        "include_income": settings.include_income,
        "cycle_day": settings.cycle_day,
    }


@router.get("/settings")
def get_settings() -> dict[str, Any]:
    return ok(settings=_settings_json())


@router.put("/settings")
def put_settings(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    changed = False
    for key, value in body.items():
        if key not in MUTABLE_SETTING_KEYS:
            continue
        current = getattr(settings, key)
        if isinstance(current, bool):
            value = bool(value)
        elif isinstance(current, float):
            value = float(value)
        setattr(settings, key, value)
        store.set_setting(key, value)
        changed = True

    state = pipeline.get_state(required=False)
    if changed and state is not None:
        pipeline.reapply(state)
    return ok(settings=_settings_json(), requires_recategorize=changed)


def _load_persisted_settings() -> None:
    stored = store.all_settings()
    for key in MUTABLE_SETTING_KEYS:
        if key not in stored:
            continue
        current = getattr(settings, key)
        raw = stored[key]
        try:
            if isinstance(current, bool):
                setattr(settings, key, raw in ("True", "true", "1"))
            elif isinstance(current, float):
                setattr(settings, key, float(raw))
            else:
                setattr(settings, key, raw)
        except ValueError:
            continue


# --- files -----------------------------------------------------------------

@router.get("/files")
def list_files() -> dict[str, Any]:
    """Never raises: a missing kind renders as an upload prompt."""
    kinds: dict[str, Any] = {}
    for kind in KINDS:
        candidates = find_candidates(kind)
        entry: dict[str, Any] = {
            "label": KIND_HE[kind],
            "resolved": candidates[0].to_json() if candidates else None,
            "ambiguous": len(candidates) > 1,
            "candidates": [c.to_json() for c in candidates],
            "info": None,
            "sniffError": None,
        }
        if candidates:
            # Validate here so a bad file says WHY on the load screen, rather
            # than failing later with a vague parse error.
            try:
                entry["info"] = _sniff(kind, candidates[0].path)
            except AppError as exc:
                entry["sniffError"] = exc.payload()["error"]
            except Exception as exc:  # noqa: BLE001
                entry["sniffError"] = {"code": "unreadable", "message": str(exc)[:200]}
        kinds[kind] = entry
    return ok(data_dir=str(DATA_DIR), kinds=kinds)


@router.get("/files/downloads")
def list_downloads() -> dict[str, Any]:
    """Statement-shaped files sitting in the Downloads folder.

    A web page cannot open a file dialog already pointed at a folder, but the
    server runs on the same machine -- so it can simply list what is there and
    let the user pick, which is what "open my Downloads" actually means here.
    """
    if not DOWNLOADS_DIR.is_dir():
        return ok(path=str(DOWNLOADS_DIR), available=False, items=[])

    items: list[dict[str, Any]] = []
    for path in DOWNLOADS_DIR.iterdir():
        if not path.is_file() or path.name.startswith(("~$", ".")):
            continue
        if path.suffix.lower() not in settings.allowed_extensions:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append(
            {
                "name": path.name,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "guess": detect_kind(path.name),
            }
        )
    items.sort(key=lambda i: i["mtime"], reverse=True)
    return ok(path=str(DOWNLOADS_DIR), available=True, items=items[:60])


@router.post("/files/from-downloads")
def take_from_downloads(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Copy one Downloads file into data/ as the given kind."""
    name = Path(str(body.get("name") or "")).name
    kind = str(body.get("kind") or "")
    if kind not in KINDS:
        raise CorruptUpload("סוג קובץ לא מוכר", detail={"kinds": list(KINDS)})

    source = DOWNLOADS_DIR / name
    # Resolve and re-check: a crafted name must not reach outside Downloads.
    try:
        resolved = source.resolve()
        resolved.relative_to(DOWNLOADS_DIR.resolve())
    except (OSError, ValueError):
        raise ProtectedPath("אפשר לבחור רק קבצים מתיקיית ההורדות") from None
    if not resolved.is_file():
        raise InputNotFound(f"הקובץ '{name}' לא נמצא בתיקיית ההורדות", detail={"name": name})
    if resolved.suffix.lower() not in settings.allowed_extensions:
        raise UnsupportedType(file=name)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    target = DATA_DIR / resolved.name

    # Validate before replacing anything that is already in place.
    try:
        sniff = _sniff(kind, resolved)
    except AppError:
        raise

    # Retire the previous file of this kind so discovery cannot pick the older
    # export next month.
    #
    # Including one with the SAME NAME. The credit export is always called
    # `פירוט עסקאות וזיכויים.xlsx`, so skipping that case meant every month
    # silently overwrote the previous month's statement instead of archiving
    # it -- the one copy of that data, gone without a prompt.
    archive = DATA_DIR / "archive" / datetime.now().strftime("%Y%m%d_%H%M%S")
    archived: list[str] = []
    moved: list[tuple[Path, Path]] = []
    for existing in find_candidates(kind, roots=(DATA_DIR,)):
        archive.mkdir(parents=True, exist_ok=True)
        destination = archive / existing.path.name
        shutil.move(str(existing.path), str(destination))
        moved.append((destination, existing.path))
        archived.append(existing.path.name)

    shutil.copy2(resolved, target)

    # A file whose name carries none of this kind's discovery tokens would
    # leave the app with the old statement archived and the new one invisible,
    # so every later parse would fail. Check before committing to it.
    if not any(c.path.resolve() == target.resolve() for c in find_candidates(kind, roots=(DATA_DIR,))):
        target.unlink(missing_ok=True)
        for destination, original in moved:
            shutil.move(str(destination), str(original))
        raise InputNotFound(
            f"השם '{resolved.name}' לא מזוהה כקובץ {KIND_HE.get(kind, kind)} — "
            "שנה את שם הקובץ או בחר אחר",
            detail={"name": resolved.name, "kind": kind},
        )

    pipeline.invalidate()
    return ok(kind=kind, name=target.name, archived=archived, sniff=sniff)


@router.post("/files/upload")
async def upload(file: UploadFile = File(...), kind: str | None = Form(default=None)) -> dict[str, Any]:
    raw = await file.read()
    name = Path(file.filename or "upload").name

    if name.startswith("~$"):
        raise CorruptUpload(
            "זה קובץ זמני של אקסל, לא הקובץ עצמו",
            hint="סגור את אקסל ובחר את הקובץ המקורי",
            file=name,
        )
    if len(raw) == 0:
        raise CorruptUpload("הקובץ ריק", file=name)
    if len(raw) > settings.max_upload_bytes:
        raise FileTooLarge(
            f"הקובץ גדול מ-{settings.max_upload_bytes // (1024 * 1024)}MB", file=name
        )
    suffix = Path(name).suffix.lower()
    if suffix not in settings.allowed_extensions:
        raise UnsupportedType(file=name)

    resolved_kind = kind or detect_kind(name)
    if resolved_kind not in KINDS:
        raise CorruptUpload(
            "לא הצלחתי לזהות את סוג הקובץ",
            hint="בחר את סוג הקובץ ידנית",
            file=name,
            detail={"kinds": list(KINDS)},
        )

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    target = UPLOAD_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{safe}"
    target.write_bytes(raw)

    # Validate before accepting, so a bad file fails here with a pointed
    # message rather than at parse time with a vague one.
    try:
        sniff = _sniff(resolved_kind, target)
    except AppError:
        target.unlink(missing_ok=True)
        raise

    pipeline.invalidate()
    from ..discovery import _candidate_id

    return ok(
        kind=resolved_kind,
        id=_candidate_id(resolved_kind, target),
        name=target.name,
        size=len(raw),
        sniff=sniff,
    )


def _sniff(kind: str, path: Path) -> dict[str, Any]:
    from ..readers import read_bank, read_credit_xlsx

    if kind == "bank":
        result = read_bank(path)
    elif kind == "credit":
        result = read_credit_xlsx(path)
    else:
        result = read_dictionary_xlsx(path)
    return result.info


@router.delete("/files/{file_id}")
def delete_file(file_id: str) -> dict[str, Any]:
    kind = file_id.split(":", 1)[0]
    if kind not in KINDS:
        raise UnknownTransaction("מזהה קובץ לא תקין")
    for candidate in find_candidates(kind):
        if candidate.id != file_id:
            continue
        # Only uploads may be deleted; the app is not a way to delete the
        # user's real files.
        if UPLOAD_DIR.resolve() not in candidate.path.resolve().parents:
            raise ProtectedPath(file=candidate.name)
        candidate.path.unlink(missing_ok=True)
        pipeline.invalidate()
        return ok(deleted=candidate.name)
    raise UnknownTransaction("הקובץ לא נמצא")


# --- parse and cycles ------------------------------------------------------

@router.post("/parse")
def parse(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    state = pipeline.parse(
        file_ids=body.get("files") or {},
        column_overrides=body.get("column_overrides") or {},
        force=bool(body.get("force")),
    )
    df = state.df
    excluded = df[df.get("excluded_from_totals", False) == True]  # noqa: E712
    kept = df[(df.get("is_settlement", False) == True) & (df.get("excluded_from_totals", False) == False)]  # noqa: E712

    return ok(
        run_id=state.run_id,
        parsed_at=state.parsed_at.isoformat(timespec="seconds"),
        sources=state.sources,
        totals={
            "transactions": int(len(df)),
            "manual": int(df["is_manual"].sum()),
            "ignored": int(df["ignored"].sum()),
            "settlements_excluded": int(len(excluded)),
            "settlements_excluded_amount": money(excluded["amount_abs"].sum()),
            "settlements_kept": int(len(kept)),
            "settlements_kept_amount": money(kept["amount_abs"].sum()),
        },
        cycles=[c.to_json() for c in state.cycles],
        selected_cycle=state.selected_cycle,
        default_policy=settings.default_cycle_policy,
        default_fallback=state.default_fallback,
        categories=list(state.dictionary.categories),
        category_order=list(CATEGORY_ORDER),
        total_row_label=TOTAL_ROW_LABEL,
        deferred_category=DEFERRED_CATEGORY,
        orphan_decisions=len(store.list_orphans(set(df["id"]))),
        warnings=state.warnings,
    )


@router.get("/cycles")
def get_cycles() -> dict[str, Any]:
    state = pipeline.get_state()
    return ok(
        cycles=[c.to_json() for c in state.cycles],
        selected_cycle=state.selected_cycle,
        default_policy=settings.default_cycle_policy,
    )


@router.put("/cycle")
def put_cycle(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    key = str(body.get("key", ""))
    if not is_valid_cycle_key(key):
        raise BadCycleKey(detail={"key": key})
    state = pipeline.get_state()
    match = next((c for c in state.cycles if c.key == key), None)
    if match is None:
        raise UnknownCycle(detail={"key": key})
    store.set_setting("selected_cycle", key)
    state.selected_cycle = key
    return ok(selected_cycle=key, cycle=match.to_json())


def _scoped_rows(state, cycle: str | None = None):
    """The rows the user is allowed to see right now.

    Once a window is chosen, nothing outside it is returned by any endpoint --
    showing a neighbouring month's transactions next to this month's is how a
    total gets misread.
    """
    if pipeline.active_range(state) is not None:
        return pipeline.range_rows(state)
    return pipeline.cycle_rows(state, cycle or state.selected_cycle)


def _resolve_cycle(state, cycle: str | None) -> str:
    key = cycle or state.selected_cycle
    if key is None:
        raise UnknownCycle("אין מחזורים בנתונים")
    if not is_valid_cycle_key(key):
        raise BadCycleKey(detail={"key": key})
    return key


# --- transactions and the review queue -------------------------------------

@router.get("/transactions")
def transactions(
    cycle: str | None = None,
    filter: str = Query(default="review"),
    category: str | None = None,
    q: str | None = None,
    source: str | None = None,
    sort: str = Query(default="amount_desc"),
    limit: int = Query(default=100, le=500),
    offset: int = 0,
    grouped: bool = False,
) -> dict[str, Any]:
    state = pipeline.get_state()
    key = _resolve_cycle(state, cycle)
    rows = _scoped_rows(state, key)

    if filter == "review":
        rows = pipeline.review_queue_rows(rows)
    elif filter == "auto":
        # 'learned' belongs here: a category the app applied from an earlier
        # decision is still something the app decided, and it must be visible
        # and correctable in the audit screen rather than applied invisibly.
        rows = rows[
            rows["match_source"].isin(["exact", "fuzzy", "learned"]) & (~rows["ignored"])
        ]
    elif filter == "manual":
        rows = rows[rows["is_manual"] & (~rows["ignored"])]
    elif filter == "ignored":
        rows = rows[rows["ignored"]]
    elif filter == "uncategorized":
        rows = rows[rows["category"].isna() & (~rows["ignored"])]
    elif filter == "income":
        rows = rows[(rows["direction"] == "credit") & (~rows["ignored"])]
    elif filter == "settlements":
        rows = rows[rows.get("is_settlement", False) == True]  # noqa: E712
    elif filter == "categorized":
        rows = rows[rows["category"].notna() & (~rows["ignored"])]
    elif filter in ("app", "human"):
        # The same population the summary counts: the classified expenses that
        # make up the month's total. Scoped identically on both sides so the
        # count on the summary and the length of this list can never disagree.
        base = _classified_expenses(rows)
        rows = base[_decided_by(base, filter)]

    if category:
        rows = rows[rows["category"] == category]
    if source:
        rows = rows[rows["source"] == source]
    if q:
        needle = normalize_text(q)
        rows = rows[rows["description_norm"].str.contains(needle, na=False, regex=False)]

    if sort == "date_desc":
        rows = rows.sort_values(["date", "amount_abs"], ascending=[False, False])
    elif sort == "date_asc":
        rows = rows.sort_values(["date", "amount_abs"], ascending=[True, False])
    else:
        # Review the money, not the chronology.
        rows = rows.sort_values("amount_abs", ascending=False)

    if grouped:
        groups: list[dict[str, Any]] = []
        for _, group in rows.groupby("description_norm", sort=False):
            groups.append(group_json(group))
        groups.sort(key=lambda g: -g["total"])
        total = len(groups)
        return ok(
            cycle=key,
            filter=filter,
            total=total,
            grouped=True,
            items=groups[offset : offset + limit],
        )

    total = int(len(rows))
    page = rows.iloc[offset : offset + limit]
    with_suggestions = filter in ("review", "uncategorized")
    return ok(
        cycle=key,
        filter=filter,
        total=total,
        limit=limit,
        offset=offset,
        items=[txn_json(r, with_suggestions=with_suggestions) for _, r in page.iterrows()],
    )


@router.get("/transactions/{txn_id}")
def transaction_detail(txn_id: str) -> dict[str, Any]:
    state = pipeline.get_state()
    row = pipeline.find_row(state, txn_id)
    if row is None:
        raise UnknownTransaction(detail={"txn_id": txn_id})
    return ok(
        transaction=txn_json(row, with_suggestions=True, with_raw=True),
        decision=store.get_decision(txn_id),
        history=store.history(txn_id),
    )


# --- decisions -------------------------------------------------------------

def _cycle_counts(state, key: str) -> dict[str, Any]:
    rows = _scoped_rows(state, key)
    queue = pipeline.review_queue_rows(rows)
    return {
        "key": key,
        "review": int(len(queue)),
        "review_groups": int(queue["description_norm"].nunique()) if len(queue) else 0,
        "uncategorized": int((rows["category"].isna() & ~rows["ignored"]).sum()),
        "manual": int(rows["is_manual"].sum()),
        "ignored": int(rows["ignored"].sum()),
    }


@router.post("/decisions/assign")
def assign(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Covers assign, assign+write-dictionary, and editing an auto decision.

    The server detects the override and snapshots the previous auto values
    itself, so there is no second endpoint to keep in sync.
    """
    state = pipeline.get_state()
    txn_ids: list[str] = body.get("txn_ids") or ([body["txn_id"]] if body.get("txn_id") else [])
    if not txn_ids:
        raise UnknownTransaction("לא נבחרה תנועה")
    category = str(body.get("category") or "").strip()
    if not category:
        raise UnknownCategory("לא נבחרה קטגוריה")

    # A `parent:N` id is one part of a split, not a transaction: re-point that
    # part instead of storing a decision that nothing would ever read.
    if len(txn_ids) == 1 and ":" in txn_ids[0]:
        parent_id, _, index = txn_ids[0].rpartition(":")
        category = _split_category(state, category)
        if not store.update_split_part(parent_id, int(index), category):
            raise UnknownTransaction(detail={"txn_id": txn_ids[0]})
        pipeline.reapply(state)
        row = pipeline.find_row(state, parent_id)
        return ok(
            txn_ids=txn_ids,
            assigned=1,
            category=category,
            match_source="split",
            split_part=True,
            cycle_counts=_cycle_counts(state, row["cycle_key"] if row is not None else ""),
        )

    allow_new = bool(body.get("allow_new_category"))
    if category not in state.dictionary.categories and not allow_new:
        raise UnknownCategory(
            f"הקטגוריה '{category}' לא קיימת במילון",
            detail={"categories": list(state.dictionary.categories)},
        )

    rows = []
    for txn_id in txn_ids:
        row = pipeline.find_row(state, txn_id)
        if row is None:
            raise UnknownTransaction(detail={"txn_id": txn_id})
        rows.append(row)

    # THE CLASSIFICATION IS SAVED FIRST, the dictionary write second.
    #
    # The other order meant that with `מילון.xlsx` open in Excel the write
    # raised, nothing was ever stored, and the tap the user had just made was
    # lost -- the one outcome the README promises cannot happen. The write is
    # the fragile half, so it comes after the half that must not fail.
    #
    # `remember` is the user's explicit "שמור וזכור להבא" and is the only
    # thing that teaches the merchant. Never inferred from `write_dictionary`:
    # the conflict fallback writes the dictionary yet must not teach, and a
    # locked dictionary must not cost the learning.
    remember = bool(body.get("remember"))
    result: dict[str, Any] = {}
    for row in rows:
        result = store.upsert_assign(
            row["id"],
            category,
            row=row,
            auto_category=clean(row.get("auto_category")),
            auto_source=clean(row.get("auto_source")),
            auto_score=clean(row.get("auto_score")),
            auto_key=clean(row.get("auto_key")),
            wrote_dict=False,
            note=body.get("note"),
            remember=remember,
        )

    dictionary_result: dict[str, Any] = {"attempted": False}
    if body.get("write_dictionary"):
        try:
            dictionary_result = _write_dictionary(
                state,
                category=category,
                key_text=body.get("dictionary_key")
                or trim_branch_suffix(rows[0]["description_norm"])
                or rows[0]["description"],
                txn_id=rows[0]["id"],
                on_conflict=str(body.get("on_conflict") or "error"),
            )
        except (DictionaryLocked, DictionaryWriteFailed) as exc:
            # Reported, not raised: the transaction keeps its category and the
            # user can retry the dictionary row later.
            dictionary_result = {
                "attempted": True,
                "status": "failed",
                "code": exc.code,
                "message": exc.message,
            }
        if dictionary_result.get("status") == "written":
            store.mark_wrote_dict(rows[0]["id"], True)

    applied = 0
    if dictionary_result.get("status") == "written":
        _, applied = pipeline.refresh_dictionary(state)
        dictionary_result["also_applied_to"] = max(applied - len(rows), 0)
    else:
        pipeline.reapply(state)

    key = rows[0]["cycle_key"]
    return ok(
        txn_ids=[r["id"] for r in rows],
        assigned=len(rows),
        category=category,
        match_source="dictionary-write" if dictionary_result.get("status") == "written" else "manual",
        overrides_auto=bool(result.get("overrides_auto")),
        dictionary=dictionary_result,
        cycle_counts=_cycle_counts(state, key),
    )


def _write_dictionary(
    state, *, category: str, key_text: str, txn_id: str | None, on_conflict: str
) -> dict[str, Any]:
    path = state.files["dictionary"].path
    expense = str(key_text).strip()
    expense_norm = normalize_text(expense)

    existing = state.dictionary.by_norm.get(expense_norm)
    if existing is not None:
        if existing.category == category:
            store.record_dictionary_write(
                category=category,
                expense_raw=expense,
                expense_norm=expense_norm,
                txn_id=txn_id,
                op="append",
                status="duplicate",
            )
            return {
                "attempted": True,
                "status": "duplicate",
                "existing_row": existing.excel_row,
                "message": "המפתח כבר קיים במילון עם אותה קטגוריה",
            }
        if on_conflict == "error":
            raise DictionaryConflict(
                f"'{existing.key_raw}' כבר ממופה לקטגוריה '{existing.category}'",
                detail={
                    "existing_category": existing.category,
                    "existing_row": existing.excel_row,
                    "requested_category": category,
                    "options": ["keep_existing", "append_anyway", "update_existing"],
                },
            )
        if on_conflict == "keep_existing":
            return {"attempted": True, "status": "conflict", "resolution": "keep_existing"}
        if on_conflict == "update_existing":
            result = update_row(path, existing.excel_row, category, existing.key_raw)
            store.record_dictionary_write(
                category=category,
                expense_raw=existing.key_raw,
                expense_norm=expense_norm,
                txn_id=txn_id,
                op="update",
                status="written",
                strategy=result.strategy,
                excel_row=result.excel_row,
                backup_path=result.backup_path,
            )
            payload = result.to_json()
            payload.update({"attempted": True, "key": existing.key_raw})
            return payload

    # Warn about cosmetic near-duplicates -- this is exactly how
    # 'סופר השכונה - הגפן' and 'סופר השכונה הגפן' both end up in the file.
    warnings = near_duplicates(expense_norm, state.dictionary.by_norm)

    result = append_mapping(path, category, expense, warnings=warnings)
    store.record_dictionary_write(
        category=category,
        expense_raw=expense,
        expense_norm=expense_norm,
        txn_id=txn_id,
        op="append",
        status="written",
        strategy=result.strategy,
        excel_row=result.excel_row,
        table_ref=result.table_ref,
        backup_path=result.backup_path,
    )
    payload = result.to_json()
    payload.update({"attempted": True, "key": expense})
    return payload


def _split_category(state, raw: Any) -> str:
    """A split part may name any real category, or `חודש הבא`.

    The deferred marker is accepted ONLY here. It is not a place money goes,
    so it must never reach `assign` for a whole transaction, the dictionary,
    or the copy order.
    """
    category = str(raw or "").strip()
    if category == DEFERRED_CATEGORY:
        return category
    if category not in state.dictionary.categories:
        raise UnknownCategory(
            f"הקטגוריה '{category}' לא קיימת",
            detail={"categories": list(state.dictionary.categories)},
        )
    return category


def _require_a_real_category(parts: list[tuple[float, str]]) -> None:
    if all(category == DEFERRED_CATEGORY for _, category in parts):
        raise SplitMismatch(
            "חלוקה חייבת לכלול לפחות חלק אחד עם קטגוריה — "
            "אם כל ההוצאה שייכת לחודש הבא, השתמש ב'התעלם'"
        )


@router.post("/decisions/split")
def split(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Divide one expense into parts, each with its own category.

    The parts must sum to the original to the agora, so a split can never make
    the cycle total drift.
    """
    state = pipeline.get_state()
    txn_id = str(body.get("txn_id") or "")
    row = pipeline.find_row(state, txn_id)
    if row is None:
        raise UnknownTransaction(detail={"txn_id": txn_id})

    raw_parts = body.get("parts") or []
    if len(raw_parts) < 2:
        raise SplitMismatch("צריך לפחות שני חלקים", detail={"parts": len(raw_parts)})

    parts: list[tuple[float, str]] = []
    for part in raw_parts:
        try:
            amount = round(float(part.get("amount")), 2)
        except (TypeError, ValueError):
            raise SplitMismatch("סכום לא תקין באחד החלקים") from None
        if amount <= 0:
            raise SplitMismatch("כל חלק חייב להיות גדול מאפס")
        parts.append((amount, _split_category(state, part.get("category"))))
    _require_a_real_category(parts)

    total = round(sum(a for a, _ in parts), 2)
    original = round(float(row["amount_abs"]), 2)
    if abs(total - original) > 0.01:
        raise SplitMismatch(
            f"סכום החלקים ({total:,.0f}) לא שווה לסכום המקורי ({original:,.0f})",
            detail={"parts_total": total, "original": original, "remainder": round(original - total, 2)},
        )

    # The transaction's own decision is deliberately LEFT IN PLACE. A split
    # parent contributes nothing to any total -- `_expand_splits` blanks its
    # category and excludes it, and its parts carry the money -- so the stored
    # decision is inert while the split exists. Deleting it instead meant that
    # undoing a split silently threw away the category the user had chosen
    # before splitting, with nothing anywhere to restore it from. That never
    # showed up while splitting was only possible from the review queue, where
    # a row has no decision yet; from the summary every row already has one.
    store.set_splits(txn_id, parts)
    pipeline.reapply(state)
    return ok(
        txn_id=txn_id,
        parts=[{"amount": a, "category": c} for a, c in parts],
        cycle_counts=_cycle_counts(state, row["cycle_key"]),
    )


@router.post("/decisions/split-group")
def split_group(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Divide the COMBINED total of several transactions across categories.

    When the same merchant appears more than once in the window, the useful
    question is "how do I want this shop's ₪225 divided", not "how do I want
    each of its receipts divided". The parts are poured over the transactions
    in order, so each transaction still ends up with splits that sum to its
    own amount -- the stored model is unchanged, and a transaction that falls
    entirely inside one category becomes a plain assignment rather than a
    pointless one-part split.
    """
    state = pipeline.get_state()
    txn_ids: list[str] = list(body.get("txn_ids") or [])
    if len(txn_ids) < 2:
        raise SplitMismatch("חלוקת סך כולל דורשת לפחות שתי עסקאות")

    rows = []
    for txn_id in txn_ids:
        row = pipeline.find_row(state, txn_id)
        if row is None:
            raise UnknownTransaction(detail={"txn_id": txn_id})
        rows.append(row)
    # Largest first, so the biggest transaction absorbs whole categories and
    # the number of split rows stays as small as possible.
    rows.sort(key=lambda r: -float(r["amount_abs"]))

    raw_parts = body.get("parts") or []
    if len(raw_parts) < 2:
        raise SplitMismatch("צריך לפחות שני חלקים", detail={"parts": len(raw_parts)})

    parts: list[list[Any]] = []
    for part in raw_parts:
        try:
            amount = round(float(part.get("amount")), 2)
        except (TypeError, ValueError):
            raise SplitMismatch("סכום לא תקין באחד החלקים") from None
        if amount <= 0:
            raise SplitMismatch("כל חלק חייב להיות גדול מאפס")
        parts.append([amount, _split_category(state, part.get("category"))])
    _require_a_real_category([(a, c) for a, c in parts])

    grand = round(sum(float(r["amount_abs"]) for r in rows), 2)
    total = round(sum(p[0] for p in parts), 2)
    if abs(total - grand) > 0.01:
        raise SplitMismatch(
            f"סכום החלקים ({total:,.0f}) לא שווה לסכום הכולל ({grand:,.0f})",
            detail={"parts_total": total, "original": grand, "remainder": round(grand - total, 2)},
        )

    # Pour the parts over the transactions in order.
    allocation: dict[str, list[tuple[float, str]]] = {}
    index = 0
    for row in rows:
        remaining = round(float(row["amount_abs"]), 2)
        chunks: list[tuple[float, str]] = []
        while remaining > 0.005 and index < len(parts):
            take = min(remaining, parts[index][0])
            take = round(take, 2)
            if take > 0.005:
                chunks.append((take, parts[index][1]))
                remaining = round(remaining - take, 2)
                parts[index][0] = round(parts[index][0] - take, 2)
            if parts[index][0] <= 0.005:
                index += 1
        if remaining > 0.005 and chunks:
            # Rounding crumbs land on this transaction's last chunk, so each
            # transaction still sums to itself exactly.
            chunks[-1] = (round(chunks[-1][0] + remaining, 2), chunks[-1][1])
        allocation[row["id"]] = chunks

    applied = {"assigned": 0, "split": 0}
    for row in rows:
        chunks = allocation[row["id"]]
        if not chunks:
            continue
        store.clear_splits(row["id"])
        if len(chunks) == 1 and chunks[0][1] == DEFERRED_CATEGORY:
            # `חודש הבא` is not a category a transaction can be assigned to;
            # it only exists as a split part, so keep it as a one-part split.
            store.set_splits(row["id"], [(chunks[0][0], chunks[0][1])])
            applied["split"] += 1
        elif len(chunks) == 1:
            store.upsert_assign(
                row["id"],
                chunks[0][1],
                row=row,
                auto_category=clean(row.get("auto_category")),
                auto_source=clean(row.get("auto_source")),
                auto_score=clean(row.get("auto_score")),
                auto_key=clean(row.get("auto_key")),
            )
            applied["assigned"] += 1
        else:
            # Kept for the same reason as in `split` above: undoing the split
            # must give the transaction its previous category back.
            store.set_splits(row["id"], [(amount, category) for amount, category in chunks])
            applied["split"] += 1

    pipeline.reapply(state)
    return ok(
        txn_ids=[r["id"] for r in rows],
        total=money(grand),
        applied=applied,
        allocation={
            rid: [{"amount": money(a), "category": c} for a, c in chunks]
            for rid, chunks in allocation.items()
        },
        cycle_counts=_cycle_counts(state, rows[0]["cycle_key"]),
    )


@router.delete("/decisions/split/{txn_id}")
def unsplit(txn_id: str) -> dict[str, Any]:
    state = pipeline.get_state()
    if not store.clear_splits(txn_id):
        raise UnknownTransaction("לא קיים פיצול עבור התנועה", detail={"txn_id": txn_id})
    pipeline.reapply(state)
    row = pipeline.find_row(state, txn_id)
    return ok(
        txn_id=txn_id,
        cleared=True,
        cycle_counts=_cycle_counts(state, row["cycle_key"] if row is not None else ""),
    )


@router.post("/decisions/ignore")
def ignore(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    state = pipeline.get_state()
    txn_ids: list[str] = body.get("txn_ids") or ([body["txn_id"]] if body.get("txn_id") else [])
    if not txn_ids:
        raise UnknownTransaction("לא נבחרה תנועה")

    removed = 0.0
    key = state.selected_cycle
    for txn_id in txn_ids:
        row = pipeline.find_row(state, txn_id)
        if row is None:
            raise UnknownTransaction(detail={"txn_id": txn_id})
        if row["direction"] == "debit" and not row.get("excluded_from_totals"):
            removed += float(row["amount_abs"])
        key = row["cycle_key"]
        store.upsert_ignore(txn_id, row=row, note=body.get("note"))

    pipeline.reapply(state)
    return ok(
        txn_ids=txn_ids,
        ignored=len(txn_ids),
        totals_delta={"expense": -round(removed, 2)},
        cycle_counts=_cycle_counts(state, key or ""),
    )


@router.delete("/decisions/{txn_id}")
def clear_decision(txn_id: str, remove_dictionary_row: int = 0) -> dict[str, Any]:
    """Revert to auto.

    `remove_dictionary_row` also deletes the mapping this decision wrote --
    without it, "remember for next time" is a one-way trap and a mis-tap in
    the queue poisons every future month.
    """
    state = pipeline.get_state()
    decision = store.get_decision(txn_id)
    if decision is None:
        raise UnknownTransaction("לא קיימת החלטה עבור התנועה", detail={"txn_id": txn_id})

    dictionary_result: dict[str, Any] = {"attempted": False}
    if remove_dictionary_row and decision.get("wrote_dict"):
        expense_norm = normalize_text(decision["description"])
        entry = state.dictionary.by_norm.get(expense_norm)
        if entry is None:
            with store.connect() as conn:
                found = conn.execute(
                    "SELECT expense_norm, excel_row FROM dictionary_writes "
                    "WHERE txn_id = ? AND status='written' ORDER BY id DESC LIMIT 1",
                    (txn_id,),
                ).fetchone()
            if found:
                entry = state.dictionary.by_norm.get(found["expense_norm"])
        if entry is not None:
            result = remove_row(state.files["dictionary"].path, entry.excel_row)
            store.record_dictionary_write(
                category=decision.get("category") or "",
                expense_raw=entry.key_raw,
                expense_norm=entry.key_norm,
                txn_id=txn_id,
                op="delete",
                status="written",
                strategy=result.strategy,
                excel_row=entry.excel_row,
                backup_path=result.backup_path,
            )
            dictionary_result = {"attempted": True, "removed_row": entry.excel_row}

    # Undoing an IGNORE puts back whatever it displaced, which is the whole
    # point of "החזר": the transaction returns with the category the user had
    # chosen, not with whatever the matcher would guess about it today.
    restored_category = None
    if decision["action"] == "ignore":
        restored_category = store.restore_ignored(txn_id)
    else:
        store.clear_decision(txn_id)

    if dictionary_result.get("attempted"):
        pipeline.refresh_dictionary(state)
    else:
        pipeline.reapply(state)

    row = pipeline.find_row(state, txn_id)
    reverted = None
    if row is not None:
        reverted = {
            "category": clean(row["category"]),
            "match_source": row["match_source"],
            "match_score": clean(row["match_score"]),
            "matched_key": clean(row["matched_key"]),
        }
    return ok(
        txn_id=txn_id,
        cleared=True,
        restored_category=restored_category,
        reverted_to=reverted,
        dictionary=dictionary_result,
        cycle_counts=_cycle_counts(state, decision["cycle_key"]),
    )


@router.get("/decisions")
def decisions(cycle: str | None = None, action: str | None = None) -> dict[str, Any]:
    return ok(items=store.list_decisions(cycle, action))


# --- the month's window ----------------------------------------------------

@router.get("/range")
def get_range() -> dict[str, Any]:
    state = pipeline.get_state()
    window = pipeline.active_range(state)
    start, end = window if window else pipeline.default_range(state)
    span = pipeline.range_rows(state) if window else state.df.iloc[0:0]
    last = pipeline.last_filled_date(state)

    bounds = {}
    if not state.df.empty:
        bounds = {
            "min": str(state.df["basis_date"].min()),
            "max": str(state.df["basis_date"].max()),
        }
    stored = store.count_window_work(
        set(span["id"]) if window else set(), start.isoformat(), end.isoformat()
    )
    return ok(
        start=start.isoformat(),
        end=end.isoformat(),
        chosen=window is not None,
        last_filled=last.isoformat() if last else None,
        data_bounds=bounds,
        counts={"total": int(len(span))} if window else None,
        stored=stored,
    )


@router.put("/range")
def put_range(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        start = date.fromisoformat(str(body.get("start")))
        end = date.fromisoformat(str(body.get("end")))
    except (TypeError, ValueError):
        raise BadCycleKey("תאריכים לא תקינים") from None
    if end < start:
        raise BadCycleKey("תאריך הסיום מוקדם מתאריך ההתחלה")

    state = pipeline.get_state()
    pipeline.set_active_range(start, end)
    rows = pipeline.range_rows(state)
    queue = pipeline.review_queue_rows(rows)
    return ok(
        start=start.isoformat(),
        end=end.isoformat(),
        counts={
            "total": int(len(rows)),
            "review": int(len(queue)),
            "review_groups": int(queue["description_norm"].nunique()) if len(queue) else 0,
        },
    )


# --- where the month starts -------------------------------------------------
#
# A date alone cannot settle the boundary: around the 14th-16th the statement
# carries both the tail of one month and the head of the next, and only the
# person who spent the money knows which transaction opens it. This offers the
# rows in that band and remembers the answer, so next month the app proposes
# the row after the one the last month ended on instead of asking blind.

ANCHOR_BAND = (14, 15, 16)


def _window_rows(state, window: tuple[date, date] | None) -> pd.DataFrame:
    """The rows of a window, anchors NOT applied.

    `window` lets the start-row picker preview a range the user is still
    choosing, without committing it: the picker and the date fields now live
    on one screen, and nudging a date must not store a range or throw away an
    anchor until the button is pressed.
    """
    if window is None:
        return pipeline.range_rows(state, anchored=False)
    if state.df.empty:
        return state.df
    basis = state.df["basis_date"]
    return state.df[(basis >= window[0]) & (basis <= window[1])]


def _anchor_rows(state, source: str, window: tuple[date, date] | None) -> pd.DataFrame:
    """Every row of one file, in reading order, with its window membership.

    The whole file, not just the 14th-16th band: the band only decides where
    the picker OPENS. Paging past it is the point -- a boundary does not
    always fall on the day you expect, and an option you cannot reach is not
    an option. ~200 rows of small JSON, so the paging is instant and local.
    """
    rows = state.df[state.df["source"] == source]
    if rows.empty:
        return rows
    rows = pipeline.order_key(rows).sort_values("_order")
    window = window or pipeline.active_range(state)
    if window:
        inside = (rows["basis_date"] >= window[0]) & (rows["basis_date"] <= window[1])
    else:
        inside = pd.Series(True, index=rows.index)
    rows = rows.copy()
    rows["_inside"] = inside
    return rows


def _anchor_row_json(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "date": clean(row["date"]),
        "description": row["description"],
        "amount": money(row["amount_abs"]),
        "direction": row["direction"],
        "card": clean(row["card"]),
        "in_window": bool(row.get("_inside", True)),
    }


def _proposed_start(state, source: str) -> tuple[str | None, str]:
    """Next month's likely first row: the one after where last month stopped.

    Returns the proposed id and a status the screen can speak plainly:
      proposed  -- we know where the last month stopped and this follows it
      stale     -- we remember a stopping point the new export no longer has
      unknown   -- nothing remembered yet, so the user chooses freely
    """
    cursor = store.get_anchor_cursor(source)
    if not cursor:
        return None, "unknown"
    ordered = pipeline.order_key(state.df[state.df["source"] == source])
    previous = ordered[ordered["id"] == cursor]
    if previous.empty:
        return None, "stale"
    after = ordered[ordered["_order"] > float(previous.iloc[0]["_order"])].sort_values("_order")
    if after.empty:
        return None, "stale"
    return str(after.iloc[0]["id"]), "proposed"


def _edge_payload(rows: pd.DataFrame, edge: str, chosen: str | None,
                  proposed: str | None, status: str) -> dict[str, Any]:
    """Where the picker opens for one edge, and what it already holds.

    The fallback position is the row the DATES already pick -- the first in
    the window for a start, the last for an end. Confirming without touching
    anything then reproduces exactly what the dates alone would have done.
    """
    ids = list(rows["id"])
    inside = rows[rows["_inside"]] if "_inside" in rows.columns else rows
    default = None
    if not inside.empty:
        default = str(inside.iloc[0]["id"] if edge == "start" else inside.iloc[-1]["id"])
    target = next((t for t in (chosen, proposed, default) if t and t in ids), None)
    return {
        "chosen": chosen,
        "chosen_missing": bool(chosen) and chosen not in ids,
        "proposed": proposed,
        "status": status,
        "index": ids.index(target) if target else 0,
        "selected": target,
    }


@router.get("/start-rows")
def start_rows(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    """The rows that could open the month, for a window chosen or merely typed.

    `start`/`end` preview a range without storing it, so the merged screen can
    show the picker for a date the user is still adjusting.
    """
    state = pipeline.get_state()
    preview: tuple[date, date] | None = None
    if start and end:
        try:
            preview = (date.fromisoformat(start), date.fromisoformat(end))
        except ValueError:
            raise BadCycleKey("תאריכים לא תקינים") from None
        if preview[1] < preview[0]:
            raise BadCycleKey("תאריך הסיום מוקדם מתאריך ההתחלה")
    elif pipeline.active_range(state) is None:
        raise BadCycleKey("לא נבחר טווח תאריכים")
    stored = {edge: pipeline.anchors(edge) for edge in store.ANCHOR_EDGES}

    sources: list[dict[str, Any]] = []
    for source in store.ANCHOR_SOURCES:
        rows = _anchor_rows(state, source, preview)
        if rows.empty:
            sources.append({"source": source, "rows": [], "start": None, "end": None})
            continue
        entry: dict[str, Any] = {
            "source": source,
            "rows": [_anchor_row_json(r) for _, r in rows.iterrows()],
        }
        for edge in store.ANCHOR_EDGES:
            proposed, status = (
                _proposed_start(state, source)
                if edge == "start"
                else (
                    str(rows[rows["_inside"]].iloc[-1]["id"]) if rows["_inside"].any() else None,
                    "proposed" if rows["_inside"].any() else "unknown",
                )
            )
            entry[edge] = _edge_payload(
                rows, edge, stored[edge].get(source), proposed, status
            )
        sources.append(entry)
    return ok(
        band=list(ANCHOR_BAND),
        preview=bool(preview),
        edges=list(store.ANCHOR_EDGES),
        sources=sources,
    )


@router.put("/start-rows")
def put_start_rows(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Pin (or release) the first and last row of the month, per source.

    Passing null for an edge clears it, so that edge falls back to the date.
    """
    state = pipeline.get_state()
    if pipeline.active_range(state) is None:
        raise BadCycleKey("לא נבחר טווח תאריכים")

    # Body shape: {"credit": {"start": id|null, "end": id|null}, ...}
    for source in store.ANCHOR_SOURCES:
        if source not in body:
            continue
        chosen = body.get(source) or {}
        if not isinstance(chosen, dict):
            raise SplitMismatch(
                "צריך לציין התחלה וסיום לכל קובץ",
                detail={"source": source, "got": chosen},
            )
        for edge in store.ANCHOR_EDGES:
            if edge not in chosen:
                continue
            txn_id = chosen.get(edge)
            if txn_id is None:
                store.set_anchor(edge, source, None)
                continue
            txn_id = str(txn_id)
            row = pipeline.find_row(state, txn_id)
            if row is None or row["source"] != source:
                raise UnknownTransaction(
                    f"התנועה שנבחרה לא שייכת ל{KIND_HE.get(source, source)}",
                    detail={"txn_id": txn_id, "source": source, "edge": edge},
                )
            store.set_anchor(edge, source, txn_id)

    # The month must not end before it begins.
    for source in store.ANCHOR_SOURCES:
        ordered = pipeline.order_key(state.df[state.df["source"] == source])
        lo = pipeline.anchors("start").get(source)
        hi = pipeline.anchors("end").get(source)
        lo_at, hi_at = (
            ordered[ordered["id"] == lo]["_order"],
            ordered[ordered["id"] == hi]["_order"],
        )
        if not lo_at.empty and not hi_at.empty and float(hi_at.iloc[0]) < float(lo_at.iloc[0]):
            raise SplitMismatch(
                f"תנועת הסיום שנבחרה ל{KIND_HE.get(source, source)} מוקדמת מתנועת ההתחלה",
                detail={"source": source},
            )

    # Remember where this month ends, so next month can propose its start.
    rows = pipeline.range_rows(state)
    for source in store.ANCHOR_SOURCES:
        in_source = pipeline.order_key(rows[rows["source"] == source])
        store.set_anchor_cursor(
            source,
            str(in_source.sort_values("_order").iloc[-1]["id"]) if not in_source.empty else None,
        )

    queue = pipeline.review_queue_rows(rows)
    return ok(
        anchors={e: pipeline.anchors(e) for e in store.ANCHOR_EDGES},
        counts={
            "total": int(len(rows)),
            "review": int(len(queue)),
            "review_groups": int(queue["description_norm"].nunique()) if len(queue) else 0,
        },
    )


@router.delete("/range/decisions")
def clear_window_decisions() -> dict[str, Any]:
    """Wipe the chosen month: classifications, ignores, splits and cash.

    Irreversible from the UI, so the database is copied first.
    """
    state = pipeline.get_state()
    window = pipeline.active_range(state)
    if window is None:
        raise BadCycleKey("לא נבחר טווח תאריכים")
    start, end = window

    rows = pipeline.range_rows(state)
    txn_ids = set(rows["id"])
    learned_before = len(store.learned_mappings())
    backup = store.backup_db()
    counts = store.clear_window(txn_ids, start.isoformat(), end.isoformat())
    pipeline.reapply(state)

    after = pipeline.range_rows(state)
    queue = pipeline.review_queue_rows(after)
    return ok(
        start=start.isoformat(),
        end=end.isoformat(),
        deleted=counts,
        learned_forgotten=max(learned_before - len(store.learned_mappings()), 0),
        backup=_project_relative(backup),
        counts={
            "review": int(len(queue)),
            "review_groups": int(queue["description_norm"].nunique()) if len(queue) else 0,
        },
    )


# --- cash entered by hand --------------------------------------------------

@router.get("/cash")
def list_cash() -> dict[str, Any]:
    state = pipeline.get_state()
    window = pipeline.active_range(state)
    start, end = (w.isoformat() for w in window) if window else (None, None)
    entries = store.list_cash_entries(start, end)
    total_out = sum(e["amount"] for e in entries if e["direction"] == "debit")
    total_in = sum(e["amount"] for e in entries if e["direction"] == "credit")
    return ok(
        items=entries,
        totals={"expense": money(total_out), "income": money(total_in)},
        range={"start": start, "end": end},
    )


@router.post("/cash")
def add_cash(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from datetime import date as _date

    state = pipeline.get_state()
    try:
        entry_date = _date.fromisoformat(str(body.get("date")))
    except (TypeError, ValueError):
        raise BadCycleKey("תאריך לא תקין") from None

    try:
        amount = round(float(body.get("amount")), 2)
    except (TypeError, ValueError):
        raise SplitMismatch("סכום לא תקין") from None
    if amount <= 0:
        raise SplitMismatch("הסכום חייב להיות גדול מאפס")

    direction = "credit" if body.get("direction") == "credit" else "debit"
    description = str(body.get("description") or "").strip() or "מזומן"
    category = str(body.get("category") or "").strip() or None

    # Income needs no category; an expense without one would silently sit in
    # the uncategorised bucket and block the dashboard gate.
    if direction == "debit":
        if not category:
            raise UnknownCategory("בחר קטגוריה להוצאה במזומן")
        if category not in state.dictionary.categories:
            raise UnknownCategory(
                f"הקטגוריה '{category}' לא קיימת",
                detail={"categories": list(state.dictionary.categories)},
            )

    entry_id = store.add_cash_entry(
        entry_date=entry_date.isoformat(),
        description=description,
        amount=amount,
        category=category,
        direction=direction,
        note=body.get("note"),
    )
    pipeline.reapply(state)
    return ok(id=entry_id, date=entry_date.isoformat(), amount=money(amount), category=category)


@router.delete("/cash/{entry_id}")
def remove_cash(entry_id: str) -> dict[str, Any]:
    state = pipeline.get_state()
    if not store.delete_cash_entry(entry_id):
        raise UnknownTransaction("הרשומה לא נמצאה", detail={"id": entry_id})
    pipeline.reapply(state)
    return ok(id=entry_id, deleted=True)


@router.get("/decisions/by-cycle")
def decisions_by_cycle() -> dict[str, Any]:
    """How much stored work each cycle holds, so a delete can state the cost."""
    state = pipeline.get_state(required=False)
    labels = {c.key: c.label for c in (state.cycles if state else [])}
    counts = store.decisions_by_cycle()
    return ok(
        cycles=[
            {
                "key": key,
                "label": labels.get(key, cycle_label(key) if is_valid_cycle_key(key) else key),
                "assign": value.get("assign", 0),
                "ignore": value.get("ignore", 0),
                "total": value.get("assign", 0) + value.get("ignore", 0),
                "in_data": key in labels,
            }
            for key, value in sorted(counts.items(), reverse=True)
        ]
    )


@router.delete("/cycle/{key}/decisions")
def clear_cycle_decisions(key: str) -> dict[str, Any]:
    """Wipe one cycle's classifications, ignores and splits.

    Irreversible from the UI, so the database is backed up first. The learned
    merchant mappings derived from these decisions disappear with them, which
    is the point: a month is usually wiped because its categories were wrong.
    """
    if not is_valid_cycle_key(key):
        raise BadCycleKey(detail={"key": key})

    state = pipeline.get_state(required=False)
    txn_ids: set[str] = set()
    if state is not None:
        txn_ids = set(pipeline.cycle_rows(state, key)["id"])

    learned_before = len(store.learned_mappings())
    backup = store.backup_db()
    counts = store.clear_cycle(key, txn_ids)

    if state is not None:
        pipeline.reapply(state)
    learned_after = len(store.learned_mappings())

    return ok(
        cycle=key,
        label=cycle_label(key),
        deleted=counts,
        learned_forgotten=max(learned_before - learned_after, 0),
        backup=_project_relative(backup),
        cycle_counts=_cycle_counts(state, key) if state is not None else None,
    )


# --- closing the month -----------------------------------------------------
#
# Two kinds of row cannot be settled from the file alone and are gathered on
# one screen shown after the queue is empty:
#
#   * a RESERVED card transaction ('עסקה בקליטה'): the pump held a round 300,
#     the real figure arrives days later. For the categories in
#     FINAL_AMOUNT_CATEGORIES the user types the final amount and the
#     provisional one is discarded.
#   * a REFUND (a negative card amount): not income, and not something to
#     classify as if it were a purchase. It only needs the category it should
#     come back off.

def _finalize_rows(state) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = _scoped_rows(state)
    if rows.empty:
        return rows, rows
    live = rows[~_flag(rows, "is_split_parent") & ~_flag(rows, "is_split_part")]
    return live[_flag(live, "is_pending")], live[_flag(live, "is_refund")]


def _finalize_payload(state) -> dict[str, Any]:
    pending_rows, refund_rows = _finalize_rows(state)
    overrides = store.get_amount_overrides()

    # Only the categories where a reserved amount is actually misleading. A
    # shop that holds the price of what you bought needs no correction, and
    # listing those rows here turned one real question into a list to read.
    pending: list[dict[str, Any]] = []
    for _, row in pending_rows.iterrows():
        # A row outside those categories still appears once it carries an
        # override, or a correction entered earlier would be stranded with no
        # way left in the interface to undo it.
        if row["category"] not in FINAL_AMOUNT_CATEGORIES and row["id"] not in overrides:
            continue
        item = txn_json(row)
        item["needs_amount"] = row["id"] not in overrides
        pending.append(item)
    pending.sort(key=lambda i: (not i["needs_amount"], -abs(i["amount"])))

    refunds: list[dict[str, Any]] = []
    for _, row in refund_rows.iterrows():
        item = txn_json(row)
        item["needs_category"] = not item["category"] and not item["ignored"]
        refunds.append(item)
    refunds.sort(key=lambda i: (not i["needs_category"], -abs(i["amount"])))

    return {
        "pending": pending,
        "refunds": refunds,
        "blocking": sum(i["needs_amount"] for i in pending)
        + sum(i["needs_category"] for i in refunds),
        "final_amount_categories": sorted(FINAL_AMOUNT_CATEGORIES),
    }


@router.get("/finalize")
def finalize() -> dict[str, Any]:
    return ok(**_finalize_payload(pipeline.get_state()))


def _override_amount(state, txn_id: str, raw: Any) -> float:
    """Replace what a transaction is worth to this month.

    Two quite different needs, one mechanism: a card hold the issuer has not
    settled (the round 300 a fuel pump reserves), and a charge that was partly
    paid back -- a shared grocery run someone reimbursed. Recording the
    reimbursement as cash income would inflate both sides of the month; the
    honest record is that the expense was smaller.
    """
    row = pipeline.find_row(state, txn_id)
    if row is None:
        raise UnknownTransaction(detail={"txn_id": txn_id})
    try:
        amount = round(float(raw), 2)
    except (TypeError, ValueError):
        raise SplitMismatch("סכום לא תקין", detail={"amount": raw}) from None
    if amount <= 0:
        raise SplitMismatch("הסכום חייב להיות גדול מאפס", detail={"amount": amount})
    if row.get("is_split_part"):
        raise SplitMismatch(
            "אי אפשר לשנות סכום של חלק מחלוקה — בטל את החלוקה קודם",
            detail={"txn_id": txn_id},
        )

    store.set_amount_override(txn_id, amount, original=float(row["amount_abs"]))
    pipeline.reapply(state)
    return amount


@router.put("/transactions/{txn_id}/amount")
def put_transaction_amount(txn_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Set this month's amount for one transaction, or clear it back to the file."""
    state = pipeline.get_state()
    raw = body.get("amount")
    if raw is None:
        store.clear_amount_override(txn_id)
        pipeline.reapply(state)
        amount = None
    else:
        amount = _override_amount(state, txn_id, raw)
    row = pipeline.find_row(state, txn_id)
    return ok(
        txn_id=txn_id,
        amount=amount,
        transaction=txn_json(row) if row is not None else None,
    )


@router.post("/finalize/amount")
def finalize_amount(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    state = pipeline.get_state()
    txn_id = str(body.get("txn_id") or "")
    amount = _override_amount(state, txn_id, body.get("amount"))
    return ok(txn_id=txn_id, amount=amount, **_finalize_payload(state))


@router.delete("/finalize/amount/{txn_id}")
def finalize_amount_clear(txn_id: str) -> dict[str, Any]:
    state = pipeline.get_state()
    removed = store.clear_amount_override(txn_id)
    pipeline.reapply(state)
    return ok(txn_id=txn_id, removed=removed, **_finalize_payload(state))


# --- where the money went, row by row --------------------------------------
#
# The summary's headline is one number. This is the audit trail behind it:
# how many rows each file gave us, what they added up to inside the chosen
# window, and what is left of them once income, double-counted card bills and
# dropped rows are taken out. The two halves must agree to the agora.

def _audit_payload(state, rows: pd.DataFrame) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for kind in ("bank", "credit"):
        info = state.sources.get(kind) or {}
        dropped = info.get("dropped") or {}
        files.append(
            {
                "source": kind,
                "name": info.get("name"),
                "rows_in": info.get("rows_in"),
                "rows_out": info.get("rows_out"),
                # Split apart deliberately. A statement always drops its own
                # footer, blank spacer and prose disclaimer -- those carry no
                # date and are structure, not loss. Only a row that looked
                # like a transaction and could not be read is a problem, and
                # only that may hold the verdict back from green.
                "dropped": int(sum(int(v or 0) for v in dropped.values())),
                "dropped_structural": int(dropped.get("null_date") or 0),
                "dropped_unreadable": int(dropped.get("bad_amount") or 0),
                "checksum": info.get("checksum"),
            }
        )

    # Rows as the FILES have them: a split parent counts once and carries its
    # own amount, its children are not separate rows of anything.
    incoming = rows[~_flag(rows, "is_split_part")]
    window_rows = [
        {
            "source": str(src),
            "count": int(len(group)),
            "total": money(group["amount_abs"].sum()),
        }
        for src, group in incoming.groupby("source")
    ]
    window_total = {
        "count": int(len(incoming)),
        "total": money(incoming["amount_abs"].sum()),
    }

    # What became of them: here it is the children that carry the money, so
    # the parent is the one left out. Same basis as `reconciliation`.
    real = rows[~_flag(rows, "is_split_parent")]
    active = real[~real["ignored"]]
    excluded_mask = _flag(active, "excluded_from_totals")
    deferred_mask = real["match_source"] == "deferred"
    buckets = {
        "income": active[active["direction"] == "credit"],
        "excluded": active[excluded_mask],
        "ignored": real[real["ignored"] & ~deferred_mask],
        "deferred": real[deferred_mask],
    }
    expenses = active[(active["direction"] == "debit") & ~excluded_mask]
    buckets["uncategorized"] = expenses[expenses["category"].isna()]
    buckets["categorized"] = expenses[expenses["category"].notna()]

    outcome = [
        {"key": key, "count": int(len(frame)), "total": money(frame["amount_abs"].sum())}
        for key, frame in buckets.items()
    ]
    delta = round(window_total["total"] - sum(o["total"] for o in outcome), 2)

    # Who decided, over the items that actually carry the money. The three
    # groups are exhaustive: income needs no category, so it is named rather
    # than left to look like an omission.
    income_rows = real[real["direction"] == "credit"]
    expense_rows = real[real["direction"] == "debit"]
    # Counted over the CLASSIFIED expenses -- the rows that add up to the
    # figure at the top of the screen, and exactly the list the counts link
    # into. Income, ignored rows and excluded card bills each have their own
    # line in `outcome`; folding them in here would make a number that no
    # single list could ever show.
    classified = _classified_expenses(real)
    by_human = _decided_by(classified, "human")
    by_app = _decided_by(classified, "app")
    decided = {
        "total": int(len(classified)),
        "human": int(by_human.sum()),
        "app": int(by_app.sum()),
        "undecided": int((~by_human & ~by_app).sum()),
    }

    # IN counts file rows, OUT counts items: a split turns one row into
    # several. Reported as an identity rather than hidden, so the two numbers
    # never look like a bug.
    parents = int(_flag(rows, "is_split_parent").sum())
    parts = int(_flag(rows, "is_split_part").sum())

    window = pipeline.active_range(state)
    return {
        "window": {
            "start": window[0].isoformat() if window else None,
            "end": window[1].isoformat() if window else None,
        },
        "files": files,
        "window_rows": window_rows,
        "window_total": window_total,
        "items": {
            "count": int(len(real)),
            "income_count": int(len(income_rows)),
            "expense_count": int(len(expense_rows)),
        },
        "splits": {"parents": parents, "parts": parts},
        "decided": decided,
        "outcome": outcome,
        "delta": delta,
        "balanced": abs(delta) < 0.02,
        # Green only when the money balances AND every file was read whole and
        # agrees with its own footer. Anything else is not a tick.
        "files_clean": all(
            f["dropped_unreadable"] == 0
            and (f["checksum"] is None or f["checksum"].get("ok") is not False)
            for f in files
        ),
    }


@router.get("/decisions/orphans")
def orphans() -> dict[str, Any]:
    state = pipeline.get_state()
    items = store.list_orphans(set(state.df["id"]))
    return ok(count=len(items), items=items)


# --- summary ---------------------------------------------------------------

@router.get("/summary")
def summary(cycle: str | None = None) -> dict[str, Any]:
    state = pipeline.get_state()
    key = _resolve_cycle(state, cycle)
    rows = _scoped_rows(state, key)
    info = next((c for c in state.cycles if c.key == key), None)

    queue = pipeline.review_queue_rows(rows)
    review_pending = int(len(queue))

    real = rows[_not_split_parent(rows)]

    active = rows[~rows["ignored"]]
    excluded = active[
        (active.get("excluded_from_totals", False) == True)  # noqa: E712
        & _not_split_parent(active)
    ]
    expenses = active[
        (active["direction"] == "debit") & (active.get("excluded_from_totals", False) == False)  # noqa: E712
    ]
    income = active[active["direction"] == "credit"]

    categorized = expenses[expenses["category"].notna()]
    uncategorized = expenses[expenses["category"].isna()]
    expense_total = money(expenses["amount_abs"].sum())

    # Money a split pushed to next month is ignored, but it is not something
    # the user struck out -- it gets its own line everywhere rather than
    # quietly swelling "הוחרגו ידנית".
    deferred = rows[rows["match_source"] == "deferred"]
    dropped = rows[rows["ignored"] & (rows["match_source"] != "deferred")]

    categories: list[dict[str, Any]] = []
    if not categorized.empty:
        grouped = categorized.groupby("category")
        for name, group in grouped:
            total = float(group["amount_abs"].sum())
            categories.append(
                {
                    "category": name,
                    "total": money(total),
                    "count": int(len(group)),
                    "share": round(total / expense_total, 4) if expense_total else 0.0,
                    "auto": int(group["match_source"].isin(["exact", "fuzzy"]).sum()),
                    "manual": int(group["is_manual"].sum()),
                }
            )
        categories.sort(key=lambda c: -c["total"])

    flagged_income = income[
        income["flags"].map(lambda f: "possible_internal_transfer" in (f or []))
    ]
    reconciliations = reconcile_cycle(state.df, key, state.covered_issuers)

    warnings: list[dict[str, Any]] = []
    if rows.empty:
        warnings.append(
            {"code": "empty_cycle", "message": f"אין תנועות במחזור {cycle_label(key)}"}
        )
    # The card-bill-vs-itemized delta is NOT warned about here. It is a normal
    # consequence of foreign-currency conversion and of transactions the
    # issuer has not settled, it needs no action, and on the one screen meant
    # to be read at a glance it was pure noise. /api/reconcile still reports
    # it in full for anyone who wants to look.

    # The label names the window the figures below it actually came from.
    # `selected_cycle` is a 15th-to-15th key that PUT /range never updates, so
    # using it made the summary head a month the numbers were not from --
    # October's heading over November's spending.
    window = pipeline.active_range(state)
    label = (
        f"{window[0].strftime('%d/%m/%Y')} – {window[1].strftime('%d/%m/%Y')}"
        if window
        else cycle_label(key)
    )

    return ok(
        cycle={
            "key": key,
            "label": label,
            "flags": info.flags if info else [],
            "complete": info.complete if info else False,
        },
        gated=review_pending > 0,
        review_pending=review_pending,
        review_groups=int(queue["description_norm"].nunique()) if review_pending else 0,
        expense_total=expense_total,
        income_total=money(income["amount_abs"].sum()),
        income_total_excluding_flagged=money(
            income[~income.index.isin(flagged_income.index)]["amount_abs"].sum()
        ),
        net=money(income["amount_abs"].sum() - expense_total),
        categories=categories,
        uncategorized={
            "total": money(uncategorized["amount_abs"].sum()),
            "count": int(len(uncategorized)),
        },
        ignored={
            "total": money(dropped["amount_abs"].sum()),
            "count": int(len(dropped)),
        },
        deferred={
            "total": money(deferred["amount_abs"].sum()),
            "count": int(len(deferred)),
        },
        by_source={
            src: {
                "expense": money(group["amount_abs"].sum()),
                "count": int(len(group)),
            }
            for src, group in expenses.groupby("source")
        },
        reconciliation={
            "file_total": money(real["amount_abs"].sum()),
            "categorized": money(categorized["amount_abs"].sum()),
            "uncategorized": money(uncategorized["amount_abs"].sum()),
            "excluded": money(excluded["amount_abs"].sum()),
            "income": money(income["amount_abs"].sum()),
            "ignored": money(dropped["amount_abs"].sum()),
            "deferred": money(deferred["amount_abs"].sum()),
        },
        finalize={
            "blocking": _finalize_payload(state)["blocking"],
        },
        audit=_audit_payload(state, rows),
        settlements={
            "excluded": [r.to_json() for r in reconciliations if r.excluded],
            "kept": [r.to_json() for r in reconciliations if not r.excluded],
        },
        warnings=warnings,
    )


@router.get("/reconcile")
def reconcile(cycle: str | None = None) -> dict[str, Any]:
    state = pipeline.get_state()
    key = _resolve_cycle(state, cycle)
    return ok(
        cycle=key,
        items=[r.to_json() for r in reconcile_cycle(state.df, key, state.covered_issuers)],
        covered_issuers=sorted(state.covered_issuers),
    )


# --- dictionary ------------------------------------------------------------

@router.get("/dictionary")
def dictionary(q: str | None = None, category: str | None = None) -> dict[str, Any]:
    state = pipeline.get_state()
    entries = list(state.dictionary.entries)
    if category:
        entries = [e for e in entries if e.category == category]
    if q:
        needle = normalize_text(q)
        entries = [e for e in entries if needle in e.key_norm]

    counts: dict[str, int] = {}
    for entry in state.dictionary.entries:
        counts[entry.category] = counts.get(entry.category, 0) + 1

    return ok(
        rows=state.dictionary.rows,
        distinct_keys=state.dictionary.distinct_keys,
        # .get(): a category from CATEGORY_ORDER is offered before anything is
        # mapped to it, so it legitimately has no entries to count.
        categories=[{"name": n, "n": counts.get(n, 0)} for n in state.dictionary.categories],
        items=[
            {
                "excel_row": e.excel_row,
                "category": e.category,
                "expense": e.key_raw,
                "expense_norm": e.key_norm,
            }
            for e in entries
        ],
        collapsed=list(state.dictionary.collapsed),
        conflicts=list(state.dictionary.conflicts),
        write_strategy=choose_strategy(state.files["dictionary"].path),
    )


@router.post("/dictionary")
def dictionary_add(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    state = pipeline.get_state()
    category = str(body.get("category") or "").strip()
    expense = str(body.get("expense") or "").strip()
    if not category or not expense:
        raise UnknownCategory("נדרשים גם קטגוריה וגם מפתח")
    if category not in state.dictionary.categories and not body.get("allow_new_category"):
        raise UnknownCategory(
            f"הקטגוריה '{category}' לא קיימת במילון",
            detail={"categories": list(state.dictionary.categories)},
        )
    result = _write_dictionary(
        state,
        category=category,
        key_text=expense,
        txn_id=None,
        on_conflict=str(body.get("on_conflict") or "error"),
    )
    rows, changed = pipeline.refresh_dictionary(state)
    return ok(dictionary=result, rows=rows, recategorized=changed)


@router.put("/dictionary/{excel_row}")
def dictionary_update(excel_row: int, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    state = pipeline.get_state()
    category = str(body.get("category") or "").strip()
    expense = str(body.get("expense") or "").strip()
    if category not in state.dictionary.categories and not body.get("allow_new_category"):
        raise UnknownCategory(
            f"הקטגוריה '{category}' לא קיימת במילון",
            detail={"categories": list(state.dictionary.categories)},
        )
    result = update_row(state.files["dictionary"].path, excel_row, category, expense)
    store.record_dictionary_write(
        category=category,
        expense_raw=expense,
        expense_norm=normalize_text(expense),
        txn_id=None,
        op="update",
        status="written",
        strategy=result.strategy,
        excel_row=excel_row,
        backup_path=result.backup_path,
    )
    rows, changed = pipeline.refresh_dictionary(state)
    return ok(dictionary=result.to_json(), rows=rows, recategorized=changed)


@router.delete("/dictionary/{excel_row}")
def dictionary_delete(excel_row: int) -> dict[str, Any]:
    state = pipeline.get_state()
    entry = next((e for e in state.dictionary.entries if e.excel_row == excel_row), None)
    if entry is None:
        raise UnknownTransaction("השורה לא נמצאה במילון", detail={"row": excel_row})

    result = remove_row(state.files["dictionary"].path, excel_row)
    store.record_dictionary_write(
        category=entry.category,
        expense_raw=entry.key_raw,
        expense_norm=entry.key_norm,
        txn_id=None,
        op="delete",
        status="written",
        strategy=result.strategy,
        excel_row=excel_row,
        backup_path=result.backup_path,
    )
    rows, changed = pipeline.refresh_dictionary(state)
    # Rows below the deleted one are renumbered, so every excel_row the
    # client is holding is now stale and it must re-read.
    return ok(
        deleted={"row": excel_row, "category": entry.category, "expense": entry.key_raw},
        backup=result.backup_path,
        rows=rows,
        recategorized=changed,
        renumbered=True,
    )


@router.post("/dictionary/reload")
def dictionary_reload() -> dict[str, Any]:
    state = pipeline.get_state()
    rows, changed = pipeline.refresh_dictionary(state)
    return ok(
        rows=rows,
        distinct_keys=state.dictionary.distinct_keys,
        categories=list(state.dictionary.categories),
        recategorized=changed,
    )


# --- export ----------------------------------------------------------------

@router.get("/export")
def export(cycle: str | None = None) -> StreamingResponse:
    state = pipeline.get_state()
    key = _resolve_cycle(state, cycle)
    rows = _scoped_rows(state, key)
    rows = rows[~rows["ignored"] & (rows.get("excluded_from_totals", False) == False)]  # noqa: E712

    out = rows[
        ["date", "description", "amount_abs", "direction", "source", "card", "category", "match_source"]
    ].copy()
    out.columns = ["תאריך", "תיאור", "סכום", "סוג", "מקור", "כרטיס", "קטגוריה", "אופן סיווג"]

    buffer = io.StringIO()
    # BOM so Hebrew opens correctly in Excel.
    buffer.write("﻿")
    out.to_csv(buffer, index=False)
    buffer.seek(0)

    filename = f"תקציב_{key}.csv"
    quoted = urllib.parse.quote(filename)
    return StreamingResponse(
        io.BytesIO(buffer.getvalue().encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
    )
