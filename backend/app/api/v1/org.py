"""Organisation, Fiscal Periods, Year-End Close, Exchange Rates, Notifications & Search APIs (`ORG`, `FX`, `CLS`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.decimal_math import fmt_money, fmt_rate, quantize_rate, to_decimal
from app.core.deps import RequestContext, get_request_context, paginate_items, require_permission, run_idempotent
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, JournalEntryModel
from app.models.operations import InvoiceModel, PartyModel
from app.models.org import (
    AccountingPeriodModel,
    BranchModel,
    CompanyModel,
    CurrencyModel,
    DepartmentModel,
    DimensionModel,
    ExchangeRateModel,
    FiscalYearModel,
    NotificationModel,
)
from app.services.audit_service import record_audit_log
from app.services.posting_service import create_and_post_system_journal, serialize_journal

router = APIRouter(tags=["Organisation & Periods"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_period(p: AccountingPeriodModel) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": p.id,
        "fiscal_year_id": p.fiscal_year_id,
        "code": p.code,
        "period_no": p.period_no,
        "name": p.name,
        "name_km": p.name_km or p.name,
        "start_date": p.start_date,
        "end_date": p.end_date,
        "status": p.status,
    }
    if p.reopen_request:
        out["reopen_request"] = p.reopen_request
    return out


@router.get("/companies")
async def list_companies(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    stmt = select(CompanyModel)
    if ctx.user.company_ids:
        stmt = stmt.where(CompanyModel.id.in_(ctx.user.company_ids))
    companies = list((await db.scalars(stmt)).all())
    items = []
    for c in companies:
        brs = list((await db.scalars(select(BranchModel).where(BranchModel.company_id == c.id, BranchModel.is_active.is_(True)))).all())
        if ctx.user.branch_ids:
            brs = [b for b in brs if b.id in ctx.user.branch_ids]
        items.append(
            {
                "id": c.id,
                "code": c.code,
                "name": c.name,
                "name_km": c.name_km or c.name,
                "base_currency": c.base_currency,
                "branches": [{"id": b.id, "code": b.code, "name": b.name, "name_km": b.name_km or b.name} for b in brs],
            }
        )
    return paginate_items(items, limit=200)


@router.get("/departments")
async def list_departments(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(DepartmentModel).where(DepartmentModel.company_id == ctx.company.id).order_by(DepartmentModel.code.asc()))).all())
    items = [
        {"id": d.id, "company_id": d.company_id, "code": d.code, "name": d.name, "name_km": d.name_km or d.name, "is_active": d.is_active}
        for d in rows
    ]
    return paginate_items(items, limit=200)


@router.get("/currencies")
async def list_currencies(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(CurrencyModel).order_by(CurrencyModel.code.asc()))).all())
    items = [
        {"code": c.code, "name": c.name, "name_km": c.name_km or c.name, "symbol": c.symbol, "decimals": c.decimals, "is_active": c.is_active}
        for c in rows
    ]
    return paginate_items(items, limit=200)


@router.get("/dimensions")
async def list_dimensions(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(DimensionModel).where(DimensionModel.company_id == ctx.company.id))).all())
    items = [{"id": d.id, "code": d.code, "name": d.name, "name_km": d.name_km or d.name, "values": d.values or []} for d in rows]
    return paginate_items(items, limit=200)


@router.get("/fiscal-years")
async def list_fiscal_years(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fys = list((await db.scalars(select(FiscalYearModel).where(FiscalYearModel.company_id == ctx.company.id).order_by(FiscalYearModel.start_date.asc()))).all())
    items = []
    for fy in fys:
        periods = list(
            (await db.scalars(select(AccountingPeriodModel).where(AccountingPeriodModel.fiscal_year_id == fy.id).order_by(AccountingPeriodModel.period_no.asc()))).all()
        )
        items.append(
            {
                "id": fy.id,
                "company_id": fy.company_id,
                "name": fy.name,
                "start_date": fy.start_date,
                "end_date": fy.end_date,
                "status": fy.status,
                "periods": [_serialize_period(p) for p in periods],
            }
        )
    return paginate_items(items, limit=200)


# --- Exchange Rates (`SCR-24`, `BR-FX-002`, `DECISIONS D-P2-07` 12 decimals) ---

class CreateRateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rate_date: str
    from_currency: str
    to_currency: str | None = None
    rate_type: str = "TRANSACTION"
    rate: str
    source: str = "Manual entry"


@router.get("/exchange-rates")
async def list_exchange_rates(
    from_ccy: str | None = Query(None, alias="from"),
    to_ccy: str | None = Query(None, alias="to"),
    rate_type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    ctx: RequestContext = Depends(require_permission("fx.rate.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(ExchangeRateModel).where(ExchangeRateModel.company_id == ctx.company.id)
    if from_ccy:
        stmt = stmt.where(ExchangeRateModel.from_currency == from_ccy.upper())
    if to_ccy:
        stmt = stmt.where(ExchangeRateModel.to_currency == to_ccy.upper())
    if rate_type:
        stmt = stmt.where(ExchangeRateModel.rate_type == rate_type.upper())
    if date_from:
        stmt = stmt.where(ExchangeRateModel.rate_date >= date_from)
    if date_to:
        stmt = stmt.where(ExchangeRateModel.rate_date <= date_to)
    stmt = stmt.order_by(ExchangeRateModel.rate_date.desc())

    rows = list((await db.scalars(stmt)).all())
    items = [
        {
            "id": r.id,
            "rate_date": r.rate_date,
            "from_currency": r.from_currency,
            "to_currency": r.to_currency,
            "rate_type": r.rate_type,
            "rate": fmt_rate(r.rate),
            "source": r.source,
        }
        for r in rows
    ]
    return paginate_items(items, cursor=cursor, limit=limit)


@router.get("/exchange-rates/lookup")
async def lookup_exchange_rate(
    from_ccy: str = Query(..., alias="from"),
    to_ccy: str = Query("USD", alias="to"),
    date: str = Query(...),
    ctx: RequestContext = Depends(require_permission("fx.rate.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if from_ccy.upper() == to_ccy.upper():
        return {
            "id": f"rate-identity-{date}",
            "rate_date": date,
            "from_currency": from_ccy.upper(),
            "to_currency": to_ccy.upper(),
            "rate_type": "TRANSACTION",
            "rate": fmt_rate(Decimal("1")),
            "source": "Base currency",
        }
    row = await db.scalar(
        select(ExchangeRateModel).where(
            ExchangeRateModel.company_id == ctx.company.id,
            ExchangeRateModel.from_currency == from_ccy.upper(),
            ExchangeRateModel.to_currency == to_ccy.upper(),
            ExchangeRateModel.rate_date == date,
        )
    )
    if not row:
        raise AppError(422, "RATE_MISSING", f"No exchange rate found for {from_ccy.upper()}/{to_ccy.upper()} on {date}.")
    return {
        "id": row.id,
        "rate_date": row.rate_date,
        "from_currency": row.from_currency,
        "to_currency": row.to_currency,
        "rate_type": row.rate_type,
        "rate": fmt_rate(row.rate),
        "source": row.source,
    }


@router.post("/exchange-rates", status_code=201)
async def create_exchange_rate(
    body: CreateRateBody,
    ctx: RequestContext = Depends(require_permission("fx.rate.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        r_dec = quantize_rate(body.rate)
    except ValueError as exc:
        raise AppError(422, "VALIDATION_ERROR", str(exc), [{"field": "rate", "issue": "invalid", "message": str(exc)}]) from exc
    if r_dec <= Decimal("0"):
        raise AppError(422, "VALIDATION_ERROR", "Exchange rate must be greater than zero.", [{"field": "rate", "issue": "positive", "message": "Rate must be > 0."}])

    to_ccy = (body.to_currency or ctx.company.base_currency).upper()
    from_ccy = body.from_currency.upper()
    if from_ccy == to_ccy:
        raise AppError(422, "VALIDATION_ERROR", "from_currency and to_currency must differ.")

    dup = await db.scalar(
        select(ExchangeRateModel).where(
            ExchangeRateModel.company_id == ctx.company.id,
            ExchangeRateModel.from_currency == from_ccy,
            ExchangeRateModel.to_currency == to_ccy,
            ExchangeRateModel.rate_type == body.rate_type.upper(),
            ExchangeRateModel.rate_date == body.rate_date,
        )
    )
    if dup:
        raise AppError(409, "DUPLICATE_RECORD", f"Rate for {from_ccy}/{to_ccy} on {body.rate_date} already exists.")

    row = ExchangeRateModel(
        id=f"rate-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        rate_date=body.rate_date,
        from_currency=from_ccy,
        to_currency=to_ccy,
        rate_type=body.rate_type.upper(),
        rate=r_dec,
        source=body.source.strip() or "Manual entry",
        entered_by=ctx.user.id,
    )
    db.add(row)
    await record_audit_log(
        db,
        event_type="exchange-rates.create",
        entity_type="exchange-rates",
        entity_id=row.id,
        user_id=ctx.user.id,
        user_name=ctx.user.full_name,
        company_id=ctx.company.id,
        changes=[{"field": "rate", "before": None, "after": fmt_rate(r_dec)}],
    )
    await db.commit()
    return {
        "id": row.id,
        "rate_date": row.rate_date,
        "from_currency": row.from_currency,
        "to_currency": row.to_currency,
        "rate_type": row.rate_type,
        "rate": fmt_rate(row.rate),
        "source": row.source,
    }


# --- Accounting Periods & Month-End / Year-End Close (`SCR-17`, `BR-CLS-001..004`, `AT-CLS-01..04`) ---

class ChecklistTickBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    done: bool
    evidence: str | None = None


class ReopenRequestBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: str


class ReopenDecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str  # "approve" | "reject"
    comment: str | None = None


async def _build_checklist(db: AsyncSession, company: CompanyModel, period: AccountingPeriodModel) -> dict[str, Any]:
    journals = list(
        (
            await db.scalars(
                select(JournalEntryModel).where(
                    JournalEntryModel.company_id == company.id,
                    JournalEntryModel.posting_date >= period.start_date,
                    JournalEntryModel.posting_date <= period.end_date,
                )
            )
        ).all()
    )
    approved_unposted = sum(1 for j in journals if j.status == "APPROVED")
    submitted_waiting = sum(1 for j in journals if j.status == "SUBMITTED")

    suspense = await db.scalar(select(AccountModel).where(AccountModel.company_id == company.id, AccountModel.code == "9999"))
    susp_bal = Decimal("0")
    if suspense:
        all_posted = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == company.id, JournalEntryModel.status == "POSTED", JournalEntryModel.posting_date <= period.end_date))).all())
        for j in all_posted:
            for ln in j.lines:
                if ln.account_id == suspense.id:
                    susp_bal += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))

    ticks = period.checklist_ticks or {}

    def manual_item(item_id: str, en: str, km: str, role: str, blocking: bool) -> dict[str, Any]:
        t = ticks.get(item_id)
        done = bool(t and t.get("done"))
        return {
            "id": item_id,
            "task": en,
            "task_km": km,
            "owner_role": role,
            "status": "DONE" if (done or period.status == "CLOSED") else "PENDING",
            "evidence": t.get("evidence") if t else None,
            "completed_by": t.get("by") if t else None,
            "auto_check": None,
            "blocking": blocking,
            "manual": True,
        }

    items = [
        {
            "id": "chk-approved",
            "task": "All approved journals for the period are posted",
            "task_km": "ទិនានុប្បវត្តិអនុម័តទាំងអស់ក្នុងគ្រាត្រូវបានកត់ត្រា",
            "owner_role": "ACCT",
            "status": "DONE" if approved_unposted == 0 else "PENDING",
            "evidence": None,
            "completed_by": None,
            "auto_check": {
                "result": "PASS" if approved_unposted == 0 else "FAIL",
                "message": "0 approved journals unposted" if approved_unposted == 0 else f"{approved_unposted} approved journals not yet posted",
                "message_km": "គ្មានទិនានុប្បវត្តិអនុម័តមិនទាន់កត់ត្រា" if approved_unposted == 0 else f"មាន {approved_unposted} ទិនានុប្បវត្តិមិនទាន់កត់ត្រា",
            },
            "blocking": True,
            "manual": False,
        },
        {
            "id": "chk-submitted",
            "task": "No journals waiting for approval in the period",
            "task_km": "គ្មានទិនានុប្បវត្តិរង់ចាំការអនុម័តក្នុងគ្រា",
            "owner_role": "FINMGR",
            "status": "DONE" if submitted_waiting == 0 else "PENDING",
            "evidence": None,
            "completed_by": None,
            "auto_check": {
                "result": "PASS" if submitted_waiting == 0 else "FAIL",
                "message": "0 submitted journals waiting" if submitted_waiting == 0 else f"{submitted_waiting} journals awaiting approval",
                "message_km": "គ្មានទិនានុប្បវត្តិរង់ចាំ" if submitted_waiting == 0 else f"មាន {submitted_waiting} កំពុងរង់ចាំអនុម័ត",
            },
            "blocking": True,
            "manual": False,
        },
        {
            "id": "chk-suspense",
            "task": "Suspense account (9999) balance is zero",
            "task_km": "សមតុល្យគណនីបណ្តោះអាសន្ន (9999) ស្មើសូន្យ",
            "owner_role": "ACCT",
            "status": "DONE" if susp_bal == Decimal("0") else "PENDING",
            "evidence": None,
            "completed_by": None,
            "auto_check": {
                "result": "PASS" if susp_bal == Decimal("0") else "FAIL",
                "message": "Suspense balance is 0.00" if susp_bal == Decimal("0") else f"Suspense balance is {fmt_money(susp_bal)}",
                "message_km": "សមតុល្យ 0.00" if susp_bal == Decimal("0") else f"សមតុល្យ {fmt_money(susp_bal)}",
            },
            "blocking": True,
            "manual": False,
        },
        manual_item("chk-accruals", "Month-end accruals and prepayments reviewed", "បានពិនិត្យបំណុលបង្គរ និងបុរេប្រទានចុងខែ", "ACCT", False),
        manual_item("chk-signoff", "Finance Manager month-end review sign-off", "ការចុះហត្ថលេខាត្រួតពិនិត្យចុងខែដោយប្រធានហិរញ្ញវត្ថុ", "FINMGR", True),
    ]

    blocking = [
        {
            "message": it["auto_check"]["message"] if it["auto_check"] else f"Mandatory task pending: {it['task']}",
            "message_km": it["auto_check"]["message_km"] if it["auto_check"] else f"ការងារចាំបាច់មិនទាន់បញ្ចប់៖ {it['task_km']}",
        }
        for it in items
        if it["blocking"] and it["status"] != "DONE"
    ]
    return {"period_id": period.id, "status": period.status, "items": items, "blocking": blocking}


@router.get("/accounting-periods/{period_id}/checklist")
async def get_period_checklist(
    period_id: str,
    ctx: RequestContext = Depends(require_permission("cls.period.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    period = await db.get(AccountingPeriodModel, period_id)
    if not period or period.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Accounting period not found.")
    return await _build_checklist(db, ctx.company, period)


@router.patch("/accounting-periods/{period_id}/checklist/{item_id}")
async def tick_period_checklist(
    period_id: str,
    item_id: str,
    body: ChecklistTickBody,
    ctx: RequestContext = Depends(require_permission("cls.period.view", "cls.period.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    period = await db.get(AccountingPeriodModel, period_id)
    if not period or period.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Accounting period not found.")
    if item_id in {"chk-approved", "chk-submitted", "chk-suspense"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Automatic system checks cannot be ticked manually.")
    ticks = dict(period.checklist_ticks or {})
    ticks[item_id] = {"done": body.done, "evidence": (body.evidence or "").strip() or None, "by": ctx.user.full_name}
    period.checklist_ticks = ticks
    await db.commit()
    return await _build_checklist(db, ctx.company, period)


@router.get("/accounting-periods/{period_id}/history")
async def get_period_history(
    period_id: str,
    ctx: RequestContext = Depends(require_permission("cls.period.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    period = await db.get(AccountingPeriodModel, period_id)
    if not period or period.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Accounting period not found.")
    return {"data": period.history or []}


@router.post("/accounting-periods/{period_id}/soft-close")
async def soft_close_period(
    period_id: str,
    request: Request,
    ctx: RequestContext = Depends(require_permission("cls.period.manage")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        period = await db.get(AccountingPeriodModel, period_id)
        if not period or period.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Period not found.")
        if period.status not in {"OPEN", "REOPENED"}:
            raise AppError(409, "INVALID_STATE_TRANSITION", f"Cannot soft-close period in status {period.status}.")
        period.status = "SOFT_CLOSED"
        period.history = [*(period.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "SOFT_CLOSED", "comment": None}]
        await record_audit_log(db, event_type="periods.soft-close", entity_type="periods", entity_id=period.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)
        return 200, _serialize_period(period)

    st, payload = await run_idempotent(db, ctx, request, {"period_id": period_id, "op": "soft-close"}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/accounting-periods/{period_id}/open")
async def reopen_soft_closed_period(
    period_id: str,
    request: Request,
    ctx: RequestContext = Depends(require_permission("cls.period.manage")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        period = await db.get(AccountingPeriodModel, period_id)
        if not period or period.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Period not found.")
        if period.status != "SOFT_CLOSED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Only soft-closed periods can be returned directly to OPEN.")
        period.status = "OPEN"
        period.history = [*(period.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "OPENED", "comment": None}]
        return 200, _serialize_period(period)

    st, payload = await run_idempotent(db, ctx, request, {"period_id": period_id, "op": "open"}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/accounting-periods/{period_id}/close")
async def close_period(
    period_id: str,
    request: Request,
    ctx: RequestContext = Depends(require_permission("cls.period.manage")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        period = await db.get(AccountingPeriodModel, period_id)
        if not period or period.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Period not found.")
        if period.status not in {"SOFT_CLOSED", "REOPENED"}:
            raise AppError(409, "INVALID_STATE_TRANSITION", "Period must be SOFT_CLOSED or REOPENED before closing.")

        # Earlier periods in same fiscal year must be closed first (DECISIONS D-P2-12)
        earlier_open = await db.scalar(
            select(AccountingPeriodModel).where(
                AccountingPeriodModel.fiscal_year_id == period.fiscal_year_id,
                AccountingPeriodModel.period_no < period.period_no,
                AccountingPeriodModel.status != "CLOSED",
            )
        )
        if earlier_open:
            raise AppError(
                409,
                "INVALID_STATE_TRANSITION",
                f"Earlier period {earlier_open.name} must be closed first.",
                [{"field": "period", "issue": "order", "message": f"Close {earlier_open.name} first."}],
            )

        if period.status == "SOFT_CLOSED":
            chk = await _build_checklist(db, ctx.company, period)
            if chk["blocking"]:
                raise AppError(
                    409,
                    "INVALID_STATE_TRANSITION",
                    chk["blocking"][0]["message"],
                    [{"field": "checklist", "issue": "blocking", "message": b["message"]} for b in chk["blocking"]],
                )

        period.status = "CLOSED"
        period.reopen_request = None
        period.history = [*(period.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CLOSED", "comment": None}]
        await record_audit_log(db, event_type="periods.close", entity_type="periods", entity_id=period.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)
        return 200, _serialize_period(period)

    st, payload = await run_idempotent(db, ctx, request, {"period_id": period_id, "op": "close"}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/accounting-periods/{period_id}/reopen-request")
async def request_period_reopen(
    period_id: str,
    body: ReopenRequestBody,
    request: Request,
    ctx: RequestContext = Depends(require_permission("cls.period.reopen.request")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        if not body.reason.strip():
            raise AppError(422, "REASON_REQUIRED", "A reason is required to request reopening a closed period.")
        period = await db.get(AccountingPeriodModel, period_id)
        if not period or period.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Period not found.")
        if period.status != "CLOSED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Only CLOSED periods can be requested for reopen.")
        period.reopen_request = {
            "requested_by_id": ctx.user.id,
            "requested_by_name": ctx.user.full_name,
            "requested_at": _now_iso(),
            "reason": body.reason.strip(),
            "status": "PENDING",
        }
        period.history = [*(period.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "REOPEN_REQUESTED", "comment": body.reason.strip()}]
        await record_audit_log(db, event_type="periods.reopen_request", entity_type="periods", entity_id=period.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.reason.strip())
        return 200, _serialize_period(period)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/accounting-periods/{period_id}/reopen")
async def decide_period_reopen(
    period_id: str,
    body: ReopenDecisionBody,
    request: Request,
    ctx: RequestContext = Depends(require_permission("cls.period.reopen.approve")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        period = await db.get(AccountingPeriodModel, period_id)
        if not period or period.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Period not found.")
        req = period.reopen_request
        if not req or req.get("status") != "PENDING":
            raise AppError(409, "INVALID_STATE_TRANSITION", "No pending reopen request exists for this period.")
        if req.get("requested_by_id") == ctx.user.id and not ctx.company.reduced_sod:
            raise AppError(403, "SOD_VIOLATION", "You requested this period reopen and cannot approve it.")

        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "A comment is required when rejecting.")
            period.reopen_request = None
            period.history = [*(period.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "REOPEN_REJECTED", "comment": body.comment}]
        else:
            period.status = "REOPENED"
            period.was_reopened = True
            period.reopen_request = {**req, "status": "APPROVED"}
            period.history = [*(period.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "REOPENED", "comment": body.comment}]
        await record_audit_log(db, event_type=f"periods.reopen_{body.action}", entity_type="periods", entity_id=period.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.comment)
        return 200, _serialize_period(period)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/fiscal-years/{fy_id}/close")
async def close_fiscal_year(
    fy_id: str,
    request: Request,
    ctx: RequestContext = Depends(require_permission("cls.year.close")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        fy = await db.get(FiscalYearModel, fy_id)
        if not fy or fy.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Fiscal year not found.")
        periods = list((await db.scalars(select(AccountingPeriodModel).where(AccountingPeriodModel.fiscal_year_id == fy.id).order_by(AccountingPeriodModel.period_no.asc()))).all())
        open_periods = [p for p in periods if p.status != "CLOSED"]
        if open_periods:
            raise AppError(
                409,
                "INVALID_STATE_TRANSITION",
                "All accounting periods must be CLOSED before closing the fiscal year.",
                [{"field": "periods", "issue": "open", "message": f"{p.name} is {p.status}"} for p in open_periods],
            )
        if fy.status == "CLOSED" and fy.closing_journal_id:
            existing_j = await db.get(JournalEntryModel, fy.closing_journal_id)
            if existing_j:
                return 200, {
                    "fiscal_year": {"id": fy.id, "company_id": fy.company_id, "name": fy.name, "start_date": fy.start_date, "end_date": fy.end_date, "status": fy.status, "periods": [_serialize_period(p) for p in periods]},
                    "closing_journal": await serialize_journal(db, existing_j),
                }

        # Calculate net balance of all Revenue and Expense accounts for the fiscal year (AT-CLS-04 / TC-026)
        accounts = list((await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id, AccountModel.is_posting.is_(True)))).all())
        acct_map = {a.id: a for a in accounts}
        journals = list(
            (
                await db.scalars(
                    select(JournalEntryModel).where(
                        JournalEntryModel.company_id == ctx.company.id,
                        JournalEntryModel.status == "POSTED",
                        JournalEntryModel.posting_date >= fy.start_date,
                        JournalEntryModel.posting_date <= fy.end_date,
                    )
                )
            ).all()
        )
        net_by_pl: dict[str, Decimal] = {}
        for j in journals:
            if j.type == "OPENING":
                continue
            for ln in j.lines:
                acc = acct_map.get(ln.account_id)
                if acc and acc.type in {"REVENUE", "EXPENSE"}:
                    net_by_pl[acc.id] = net_by_pl.get(acc.id, Decimal("0")) + (Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base)))

        lines_spec: list[dict[str, Any]] = []
        retained_delta = Decimal("0")  # positive = net credit to retained earnings (profit)
        for aid, dr_minus_cr in net_by_pl.items():
            if dr_minus_cr == Decimal("0"):
                continue
            if dr_minus_cr > Decimal("0"):
                # Net debit balance (expense) -> Credit it to zero
                lines_spec.append({"account_id": aid, "debit": "0", "credit": fmt_money(dr_minus_cr), "debit_base": Decimal("0"), "credit_base": dr_minus_cr})
                retained_delta -= dr_minus_cr
            else:
                # Net credit balance (revenue) -> Debit it to zero
                amt = abs(dr_minus_cr)
                lines_spec.append({"account_id": aid, "debit": fmt_money(amt), "credit": "0", "debit_base": amt, "credit_base": Decimal("0")})
                retained_delta += amt

        re_acc_id = ctx.company.retained_earnings_account_id or "acc-3200"
        if retained_delta > Decimal("0"):
            lines_spec.append({"account_id": re_acc_id, "debit": "0", "credit": fmt_money(retained_delta), "debit_base": Decimal("0"), "credit_base": retained_delta})
        elif retained_delta < Decimal("0"):
            amt = abs(retained_delta)
            lines_spec.append({"account_id": re_acc_id, "debit": fmt_money(amt), "credit": "0", "debit_base": amt, "credit_base": Decimal("0")})

        # Temporarily reopen period 12 in-memory to record the system YEAR_END journal cleanly, then keep CLOSED
        last_period = periods[-1]
        last_period.status = "OPEN"
        closing_j = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=fy.end_date,
            document_date=fy.end_date,
            description=f"Year-end closing transfer to Retained Earnings ({fy.name})",
            reference=f"YEC-{fy.name}",
            currency=ctx.company.base_currency,
            lines_spec=lines_spec,
            source_type="YEAR_END",
            source_id=fy.id,
            source_no=f"YEC-{fy.name}",
            journal_type="SYSTEM",
        )
        last_period.status = "CLOSED"
        fy.status = "CLOSED"
        fy.closing_journal_id = closing_j.id
        await record_audit_log(db, event_type="fiscal-years.close", entity_type="fiscal-years", entity_id=fy.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)

        return 200, {
            "fiscal_year": {"id": fy.id, "company_id": fy.company_id, "name": fy.name, "start_date": fy.start_date, "end_date": fy.end_date, "status": fy.status, "periods": [_serialize_period(p) for p in periods]},
            "closing_journal": await serialize_journal(db, closing_j),
        }

    st, payload = await run_idempotent(db, ctx, request, {"fy_id": fy_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


# --- Notifications & Global Search (`SRS §14.1`) ---

@router.get("/notifications")
async def list_notifications(limit: int = 20, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list(
        (
            await db.scalars(
                select(NotificationModel)
                .where(NotificationModel.user_id == ctx.user.id)
                .order_by(NotificationModel.created_at.desc())
                .limit(min(limit, 100))
            )
        ).all()
    )
    items = [
        {
            "id": n.id,
            "title": n.title,
            "title_km": n.title_km or n.title,
            "body": n.body,
            "body_km": n.body_km or n.body,
            "created_at": n.created_at.isoformat(),
            "read": n.read,
            "link": n.link,
        }
        for n in rows
    ]
    return paginate_items(items, limit=limit)


@router.post("/notifications/{ntf_id}/read", status_code=204)
async def mark_notification_read(ntf_id: str, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> Response:
    ntf = await db.get(NotificationModel, ntf_id)
    if ntf and ntf.user_id == ctx.user.id:
        ntf.read = True
        await db.commit()
    return Response(status_code=204)


@router.post("/notifications/read-all", status_code=204)
async def mark_all_notifications_read(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> Response:
    rows = list((await db.scalars(select(NotificationModel).where(NotificationModel.user_id == ctx.user.id, NotificationModel.read.is_(False)))).all())
    for r in rows:
        r.read = True
    await db.commit()
    return Response(status_code=204)


@router.get("/search")
async def global_search(q: str = "", limit: int = 12, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    term = q.strip().lower()
    if len(term) < 2:
        return paginate_items([], limit=limit)

    results: list[dict[str, Any]] = []
    can_sensitive = has_permission(ctx.user.permissions, "coa.sensitive.view")
    if has_permission(ctx.user.permissions, "coa.view"):
        accts = list((await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all())
        for a in accts:
            if a.is_sensitive and not can_sensitive:
                continue
            if term in f"{a.code} {a.name} {a.name_km}".lower():
                results.append({"type": "account", "id": a.id, "label": f"{a.code} — {a.name}", "sublabel": a.type, "href": f"/accounting/accounts?account={a.id}"})

    parties = list((await db.scalars(select(PartyModel).where(PartyModel.company_id == ctx.company.id))).all())
    for p in parties:
        if p.kind == "CUSTOMER" and not has_permission(ctx.user.permissions, "ar.customer.view"):
            continue
        if p.kind == "SUPPLIER" and not has_permission(ctx.user.permissions, "ap.supplier.view"):
            continue
        if term in f"{p.code} {p.name} {p.name_km}".lower():
            href = f"/sales/customers/{p.id}" if p.kind == "CUSTOMER" else f"/purchases/suppliers/{p.id}"
            results.append({"type": p.kind.lower(), "id": p.id, "label": f"{p.code} — {p.name}", "sublabel": p.kind, "href": href})

    if has_permission(ctx.user.permissions, "gl.journal.view"):
        jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id))).all())
        for j in jnls:
            if term in f"{j.journal_no or ''} {j.description} {j.reference or ''}".lower():
                results.append({"type": "document", "id": j.id, "label": j.journal_no or j.id, "sublabel": j.description[:60], "href": f"/accounting/journals/{j.id}"})

    invs = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == ctx.company.id))).all())
    for inv in invs:
        if term in f"{inv.number or ''} {inv.supplier_invoice_no or ''} {inv.party_name}".lower():
            href = f"/sales/invoices/{inv.id}" if inv.side == "AR" else f"/purchases/invoices/{inv.id}"
            results.append({"type": "document", "id": inv.id, "label": inv.number or inv.supplier_invoice_no or inv.id, "sublabel": inv.party_name, "href": href})

    return paginate_items(results[:limit], limit=limit)
