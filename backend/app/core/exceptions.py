"""Structured SRS §13.1 API error handling with English & Khmer message catalog."""

from __future__ import annotations

import uuid
from contextvars import ContextVar
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

correlation_id_ctx: ContextVar[str] = ContextVar("correlation_id", default="")


def get_correlation_id() -> str:
    cid = correlation_id_ctx.get()
    if not cid:
        cid = str(uuid.uuid4())
        correlation_id_ctx.set(cid)
    return cid


MESSAGES_KM: dict[str, str] = {
    "MALFORMED_REQUEST": "សំណើមិនត្រឹមត្រូវ។",
    "NOT_AUTHENTICATED": "សូមចូលគណនីជាមុនសិន។",
    "SESSION_EXPIRED": "សម័យប្រើប្រាស់បានផុតកំណត់។",
    "FORBIDDEN": "អ្នកមិនមានសិទ្ធិធ្វើសកម្មភាពនេះទេ។",
    "APPROVAL_LIMIT_EXCEEDED": "ចំនួនទឹកប្រាក់លើសពីកម្រិតអនុម័តរបស់អ្នក។",
    "SOD_VIOLATION": "ការបែងចែកភារកិច្ច៖ អ្នករៀបចំមិនអាចអនុម័ត ឬកត់ត្រាឯកសារខ្លួនឯងបានទេ។",
    "NOT_FOUND": "រកមិនឃើញទិន្នន័យ ឬអ្នកមិនមានសិទ្ធិចូលមើល។",
    "VERSION_CONFLICT": "ទិន្នន័យនេះត្រូវបានកែប្រែដោយអ្នកផ្សេង សូមផ្ទុកឡើងវិញ។",
    "ALREADY_POSTED": "ឯកសារនេះត្រូវបានកត់ត្រារួចហើយ។",
    "ALREADY_RELEASED": "ការទូទាត់នេះត្រូវបានបញ្ចេញរួចហើយ។",
    "INVALID_STATE_TRANSITION": "សកម្មភាពនេះមិនអាចធ្វើបានក្នុងស្ថានភាពបច្ចុប្បន្នទេ។",
    "PERIOD_CLOSED": "ការិយបរិច្ឆេទគណនេយ្យត្រូវបានបិទ។",
    "DUPLICATE_SUPPLIER_INVOICE": "លេខវិក្កយបត្រអ្នកផ្គត់ផ្គង់នេះមានរួចហើយ។",
    "RECONCILIATION_COMPLETED": "ការផ្ទៀងផ្ទាត់ធនាគារនេះត្រូវបានបញ្ចប់ និងចាក់សោរួចហើយ។",
    "IDEMPOTENCY_KEY_REUSED": "Idempotency-Key ត្រូវបានប្រើជាមួយទិន្នន័យផ្សេង។",
    "DUPLICATE_CODE": "លេខកូដនេះមានរួចហើយ។",
    "DUPLICATE_RECORD": "ទិន្នន័យនេះមានរួចហើយ។",
    "VALIDATION_ERROR": "សូមពិនិត្យទិន្នន័យដែលបានបញ្ចូលម្តងទៀត។",
    "JOURNAL_UNBALANCED": "ទឹកប្រាក់ឥណពន្ធ និងឥណទានមិនស្មើគ្នាទេ។",
    "JOURNAL_POSTED": "ទិនានុប្បវត្តិដែលបានកត់ត្រារួចមិនអាចកែប្រែ ឬលុបបានទេ។",
    "ACCOUNT_NOT_POSTABLE": "គណនីនេះមិនអាចកត់ត្រាដោយផ្ទាល់បានទេ។",
    "ACCOUNT_IN_USE": "គណនីនេះមានប្រតិបត្តិការរួចហើយ មិនអាចលុបបានទេ។",
    "RATE_MISSING": "រកមិនឃើញអត្រាប្តូរប្រាក់សម្រាប់កាលបរិច្ឆេទនេះទេ។",
    "ALLOCATION_EXCEEDS_BALANCE": "ចំនួនបែងចែកលើសពីសមតុល្យដែលនៅសល់។",
    "TAX_CODE_UNVERIFIED": "លេខកូដពន្ធមិនទាន់បានផ្ទៀងផ្ទាត់ មិនអាចកត់ត្រាបានទេ។",
    "DIFFERENCE_UNRESOLVED": "នៅមានភាពខុសគ្នាដែលមិនទាន់បានពន្យល់។",
    "UNMAPPED_ACCOUNTS": "មានគណនីដែលមិនទាន់បានភ្ជាប់ទៅរបាយការណ៍ហិរញ្ញវត្ថុ។",
    "ATTACHMENT_REQUIRED": "តម្រូវឱ្យមានឯកសារភ្ជាប់សម្រាប់ចំណាយនេះ។",
    "INSUFFICIENT_BALANCE": "សមតុល្យសាច់ប្រាក់មិនគ្រប់គ្រាន់។",
    "PAYMENT_NOT_APPROVED": "ការទូទាត់ត្រូវតែទទួលបានការអនុម័តមុនពេលបញ្ចេញ។",
    "SUPPLIER_NOT_VERIFIED": "អ្នកផ្គត់ផ្គង់ ឬគណនីធនាគារមិនទាន់បានផ្ទៀងផ្ទាត់។",
    "REASON_REQUIRED": "តម្រូវឱ្យបញ្ជាក់មូលហេតុ។",
    "CURRENCY_IN_USE": "រូបិយប័ណ្ណនេះត្រូវបានប្រើក្នុងឯកសារដែលបានកត់ត្រា។",
    "RECORD_IN_USE": "ទិន្នន័យនេះត្រូវបានប្រើប្រាស់រួចហើយ សូមបិទដំណើរការជំនួសវិញ។",
    "SELF_PERMISSION_CHANGE": "អ្នកមិនអាចផ្លាស់ប្តូរសិទ្ធិរបស់ខ្លួនឯងបានទេ។",
    "SOD_CONFLICT": "ការរួមបញ្ចូលតួនាទីនេះបង្កើតជម្លោះការបែងចែកភារកិច្ច (SoD)។",
    "ERR_INVALID_FILE_SIGNATURE": "ហត្ថលេខាឯកសារមិនត្រឹមត្រូវ ឬប្រភេទឯកសារមិនត្រូវបានអនុញ្ញាត។",
    "INVALID_CREDENTIALS": "ព័ត៌មានចូលគណនីមិនត្រឹមត្រូវ។",
    "LOCKED": "គណនីត្រូវបានចាក់សោជាបណ្តោះអាសន្ន។",
    "MFA_REQUIRED": "តម្រូវឱ្យបញ្ចូលលេខកូដផ្ទៀងផ្ទាត់ពីរជាន់ (MFA)។",
    "INVALID_OTP": "លេខកូដផ្ទៀងផ្ទាត់មិនត្រឹមត្រូវ។",
    "INVALID_TOKEN": "តំណភ្ជាប់ ឬកូដសម្ងាត់មិនត្រឹមត្រូវ ឬផុតកំណត់។",
    "RATE_LIMITED": "សំណើច្រើនពេក សូមព្យាយាមម្តងទៀតនៅពេលក្រោយ។",
    "COMPANY_NOT_ACTIVE": "ក្រុមហ៊ុនមិនទាន់ដំណើរការសម្រាប់ការកត់ត្រាទេ។",
    "BASE_CURRENCY_LOCKED": "រូបិយប័ណ្ណគោលមិនអាចផ្លាស់ប្តូរបានទេបន្ទាប់ពីមានការកត់ត្រា។",
    "INTERNAL_ERROR": "មានបញ្ហាបច្ចេកទេសនៅក្នុងប្រព័ន្ធ។",
}


class AppError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: list[dict] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []
        self.headers = headers or {}


def error_payload(code: str, message: str, details: list[dict] | None = None, locale: str = "en") -> dict:
    msg = MESSAGES_KM.get(code, message) if locale.startswith("km") else message
    return {
        "error": {
            "code": code,
            "message": msg,
            "details": details or [],
            "correlation_id": get_correlation_id(),
        }
    }


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    locale = (request.headers.get("Accept-Language") or "en").lower()
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.code, exc.message, exc.details, locale),
        headers={**exc.headers, "X-Correlation-Id": get_correlation_id()},
    )


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    locale = (request.headers.get("Accept-Language") or "en").lower()
    details = []
    for err in exc.errors():
        loc = [str(p) for p in err.get("loc", []) if p != "body"]
        field = ".".join(loc) if loc else "body"
        details.append(
            {
                "field": field,
                "issue": err.get("type", "invalid"),
                "message": err.get("msg", "Invalid value"),
            }
        )
    return JSONResponse(
        status_code=422,
        content=error_payload("VALIDATION_ERROR", details[0]["message"] if details else "Validation failed.", details, locale),
        headers={"X-Correlation-Id": get_correlation_id()},
    )


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    locale = (request.headers.get("Accept-Language") or "en").lower()
    return JSONResponse(
        status_code=500,
        content=error_payload("INTERNAL_ERROR", "An unexpected internal error occurred.", [], locale),
        headers={"X-Correlation-Id": get_correlation_id()},
    )
