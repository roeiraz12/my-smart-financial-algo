"""User-facing error envelope. Messages are Hebrew; no stack traces, no paths."""
from __future__ import annotations

import logging
import uuid
from typing import Any

logger = logging.getLogger("budget")


class AppError(Exception):
    """Base for everything we deliberately show the user."""

    code = "internal"
    http = 500
    message = "שגיאה לא צפויה"
    hint: str | None = None

    def __init__(
        self,
        message: str | None = None,
        *,
        hint: str | None = None,
        detail: dict[str, Any] | None = None,
        file: str | None = None,
        code: str | None = None,
        http: int | None = None,
    ) -> None:
        self.message = message or self.message
        self.hint = hint if hint is not None else self.hint
        self.detail = detail or {}
        self.file = file
        if code:
            self.code = code
        if http:
            self.http = http
        self.trace_id = uuid.uuid4().hex[:6]
        super().__init__(self.message)

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": self.message, "trace_id": self.trace_id}
        if self.hint:
            body["hint"] = self.hint
        if self.file:
            body["file"] = self.file
        if self.detail:
            body["detail"] = self.detail
        return {"ok": False, "error": body}


# --- discovery -------------------------------------------------------------

class InputNotFound(AppError):
    code, http = "input_not_found", 422
    message = "לא נמצא קובץ קלט"
    hint = "העלה את הקובץ, או העתק אותו לתיקיית data"


class AmbiguousInput(AppError):
    code, http = "ambiguous_input", 409
    message = "נמצא יותר מקובץ אחד מתאים"


class ProtectedPath(AppError):
    code, http = "protected_path", 403
    message = "אפשר למחוק רק קבצים שהועלו דרך האפליקציה"


# --- reading ---------------------------------------------------------------

class EncodingFailed(AppError):
    code, http = "encoding_failed", 422
    message = "לא הצלחתי לקרוא את הקובץ — הקידוד לא מזוהה"
    hint = "שמור את הקובץ מחדש מהאתר של הבנק בפורמט CSV UTF-8"


class MissingColumn(AppError):
    code, http = "missing_column", 422
    message = "עמודה חסרה בקובץ"
    hint = "ייצא את הקובץ מחדש ללא שינוי בכותרות, או מפה את העמודה ידנית"


class AmbiguousColumn(AppError):
    code, http = "ambiguous_column", 422
    message = "יותר מעמודה אחת מתאימה — בחר את הנכונה"


class DateUnparseable(AppError):
    code, http = "date_unparseable", 422
    message = "פורמט התאריך בקובץ השתנה"
    hint = "בדוק שהקובץ יוצא מהאתר הנכון ובפורמט הרגיל"


class AmountUnparseable(AppError):
    code, http = "amount_unparseable", 422
    message = "פורמט הסכומים בקובץ השתנה"


class NoDataRows(AppError):
    code, http = "no_data_rows", 422
    message = "הקובץ נקרא אבל לא נמצאו תנועות"


class CorruptUpload(AppError):
    code, http = "corrupt_upload", 422
    message = "הקובץ אינו קובץ Excel או CSV תקין"


class FileTooLarge(AppError):
    code, http = "file_too_large", 413
    message = "הקובץ גדול מדי"


class UnsupportedType(AppError):
    code, http = "unsupported_type", 415
    message = "סוג קובץ לא נתמך — נדרש CSV או XLSX"


# --- state -----------------------------------------------------------------

class NotParsed(AppError):
    code, http = "not_parsed", 409
    message = "הקבצים עוד לא נטענו"
    hint = "לחץ 'טען ונתח'"


class UnknownCycle(AppError):
    code, http = "unknown_cycle", 404
    message = "המחזור שבחרת לא קיים בנתונים"


class BadCycleKey(AppError):
    code, http = "bad_cycle_key", 400
    message = "מזהה מחזור לא תקין"


class UnknownTransaction(AppError):
    code, http = "unknown_transaction", 404
    message = "התנועה לא נמצאה"


class DbLocked(AppError):
    code, http = "db_locked", 503
    message = "בסיס הנתונים תפוס — נסה שוב"


# --- dictionary write ------------------------------------------------------

class DictionaryLocked(AppError):
    code, http = "dictionary_locked", 409
    message = 'הקובץ מילון.xlsx פתוח באקסל — סגור אותו ונסה שוב'


class DictionaryConflict(AppError):
    code, http = "dictionary_conflict", 409
    message = "המפתח הזה כבר קיים במילון עם קטגוריה אחרת"


class DictionaryStale(AppError):
    code, http = "dictionary_stale", 409
    message = "המילון השתנה מאז הטעינה — רענן ונסה שוב"


class SplitMismatch(AppError):
    code, http = "split_mismatch", 422
    message = "סכום החלקים לא שווה לסכום המקורי"
    hint = "התאם את החלקים כך שיסתכמו בדיוק לסכום ההוצאה"


class UnknownCategory(AppError):
    code, http = "unknown_category", 422
    message = "הקטגוריה לא קיימת במילון"
    hint = "כדי להוסיף קטגוריה חדשה, ערוך את מילון.xlsx באקסל ולחץ 'רענן מילון'"


class DictionaryWriteFailed(AppError):
    code, http = "dictionary_write_failed", 500
    message = "הכתיבה למילון נכשלה — הקובץ שוחזר מהגיבוי"


def install_handlers(app) -> None:
    """Register the two exception handlers on a FastAPI app."""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError):  # noqa: ANN202
        logger.warning("[%s] %s: %s | %s", exc.trace_id, exc.code, exc.message, exc.detail)
        return JSONResponse(status_code=exc.http, content=exc.payload())

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):  # noqa: ANN202
        trace = uuid.uuid4().hex[:6]
        logger.exception("[%s] unhandled", trace)
        return JSONResponse(
            status_code=500,
            content={
                "ok": False,
                "error": {
                    "code": "internal",
                    "message": f"שגיאה לא צפויה (מזהה: {trace})",
                    "trace_id": trace,
                },
            },
        )
