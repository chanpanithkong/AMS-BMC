"""Fixed Assets, Depreciation Runs, Budgets, FX Revaluation, Inventory Integration & Data Imports (`SCR-14`, `SCR-23`, `SCR-25`, `AT-FA-01..03`, `AT-BUD-01..03`, `AT-FX-03`, `AT-INV-01..02`, `AT-IMP-01..02`)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.decimal_math import build_depreciation_schedule, convert_to_base, fmt_money, fmt_rate, quantize_money, to_decimal
from app.core.deps import RequestContext, check_version, paginate_items, require_permission, run_idempotent
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, JournalEntryModel, JournalLineModel
from app.models.auth import UserModel
from app.models.operations import (
    AssetCategoryModel,
    BudgetModel,
    CashBankAccountModel,
    DepreciationRunModel,
    FixedAssetModel,
    FxRevaluationModel,
    ImportBatchModel,
    InventoryEventModel,
    InventoryValuationModel,
    PartyModel,
)
from app.models.org import AccountingPeriodModel, DepartmentModel, FiscalYearModel, NotificationModel
from app.services.audit_service import record_audit_log
from app.services.posting_service import check_sod_and_limit, create_and_post_system_journal, lookup_rate
from app.services.sequence_service import next_document_number

router = APIRouter(tags=["Fixed Assets, Budgets, FXR, Inventory & Imports"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Fixed Assets & Depreciation Runs (`SCR-14`, `AT-FA-01..03`) ---

class AssetIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    name_km: str = ""
    category_id: str
    cost: str
    residual_value: str = "0"
    useful_life_months: int = 60
    method: str = "STRAIGHT_LINE"
    declining_rate: str | None = None
    convention: str = "NEXT_MONTH"
    acquisition_date: str
    in_service_date: str
    supplier_name: str = ""
    location: str = ""
    branch_id: str | None = None
    department_id: str | None = None
    custodian: str = ""
    funding: str = "ALREADY_POSTED"  # POST | ALREADY_POSTED
    funding_account_id: str | None = None
    accumulated_brought_forward: str = "0"


class TransferBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date: str
    branch_id: str | None = None
    department_id: str | None = None
    location: str = ""
    custodian: str = ""
    reason: str = ""


class DisposeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date: str
    proceeds: str = "0"
    account_id: str | None = None
    reason: str = ""


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str
    comment: str | None = None


class PeriodRunBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    period_id: str


def _serialize_asset(fa: FixedAssetModel, cat_map: dict[str, AssetCategoryModel]) -> dict[str, Any]:
    cat = cat_map.get(fa.category_id)
    posted_map = fa.posted_depreciation or {}
    posted_sum = sum((to_decimal(str(v)) for v in posted_map.values()), Decimal("0"))
    accum = Decimal(str(fa.brought_forward)) + posted_sum
    nbv = Decimal(str(fa.cost)) - accum if fa.status != "DISPOSED" else Decimal("0")
    last_per = max(posted_map.keys()) if posted_map else None
    return {
        "id": fa.id,
        "tag": fa.tag,
        "name": fa.name,
        "name_km": fa.name_km or fa.name,
        "category_id": fa.category_id,
        "category_name": cat.name if cat else "",
        "category_name_km": (cat.name_km or cat.name) if cat else "",
        "cost": fmt_money(fa.cost, "USD"),
        "residual_value": fmt_money(fa.residual_value, "USD"),
        "useful_life_months": fa.useful_life_months,
        "method": fa.method,
        "declining_rate": fmt_money(fa.annual_rate, "USD") if fa.annual_rate is not None else None,
        "convention": fa.convention,
        "acquisition_date": fa.acquisition_date,
        "in_service_date": fa.in_service_date,
        "supplier_name": "",
        "source": {"type": fa.source, "id": fa.source_invoice_id or fa.acquisition_journal_id, "number": fa.acquisition_journal_no},
        "location": fa.location,
        "branch_id": fa.branch_id,
        "department_id": fa.department_id,
        "custodian": fa.custodian,
        "status": fa.status,
        "accumulated_brought_forward": fmt_money(fa.brought_forward, "USD"),
        "accumulated": fmt_money(accum if fa.status != "DISPOSED" else Decimal("0"), "USD"),
        "net_book_value": fmt_money(nbv, "USD"),
        "last_depreciated_period": last_per,
        "disposal": fa.disposal,
        "history": fa.history or [],
        "version": fa.version,
    }


@router.get("/asset-categories")
async def list_asset_categories(ctx: RequestContext = Depends(require_permission("fa.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all())
    items = [
        {
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "name_km": c.name_km or c.name,
            "cost_account_id": c.cost_account_id,
            "accumulated_account_id": c.accumulated_account_id,
            "expense_account_id": c.expense_account_id,
            "gain_account_id": "acc-7500",
            "loss_account_id": "acc-8500",
            "method": c.method,
            "declining_rate": "20.00",
            "useful_life_months": c.useful_life_months,
            "convention": c.convention,
        }
        for c in rows
    ]
    return paginate_items(items, limit=200)


@router.get("/fixed-assets")
async def list_assets(status: str | None = None, category_id: str | None = None, search: str | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("fa.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(FixedAssetModel).where(FixedAssetModel.company_id == ctx.company.id).order_by(FixedAssetModel.tag.asc()))).all())
    cat_map = {c.id: c for c in (await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all()}
    q = (search or "").strip().lower()
    out = [
        _serialize_asset(a, cat_map)
        for a in rows
        if (not status or a.status == status.upper()) and (not category_id or a.category_id == category_id) and (not q or q in f"{a.tag} {a.name} {a.location} {a.custodian}".lower())
    ]
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/fixed-assets/{asset_id}")
async def get_asset(asset_id: str, ctx: RequestContext = Depends(require_permission("fa.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fa = await db.get(FixedAssetModel, asset_id)
    if not fa or fa.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Fixed asset not found.")
    cat_map = {c.id: c for c in (await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_asset(fa, cat_map)


@router.get("/fixed-assets/{asset_id}/schedule")
async def get_asset_schedule(asset_id: str, ctx: RequestContext = Depends(require_permission("fa.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fa = await db.get(FixedAssetModel, asset_id)
    if not fa or fa.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Fixed asset not found.")
    sched = build_depreciation_schedule(fa.cost, fa.residual_value, fa.useful_life_months, fa.method, fa.annual_rate, fa.in_service_date, fa.convention, fa.brought_forward, fa.posted_depreciation)
    return {
        "data": [
            {
                "period": r["period"],
                "opening_nbv": r["opening"],
                "depreciation": r["depreciation"],
                "accumulated": r["accumulated"],
                "closing_nbv": r["closing"],
                "state": r["state"],
                "run_id": None,
            }
            for r in sched
        ]
    }


@router.post("/fixed-assets", status_code=201)
async def create_asset(body: AssetIn, ctx: RequestContext = Depends(require_permission("fa.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cost = quantize_money(body.cost, "USD")
    res = quantize_money(body.residual_value or "0", "USD")
    if res >= cost:
        raise AppError(422, "VALIDATION_ERROR", "Residual value must be less than cost.")
    cat = await db.get(AssetCategoryModel, body.category_id)
    if not cat:
        raise AppError(422, "VALIDATION_ERROR", "Asset category not found.")

    count = len(list((await db.scalars(select(FixedAssetModel).where(FixedAssetModel.company_id == ctx.company.id))).all()))
    tag = f"FA-{count + 1:04d}"
    acq_jid = acq_jno = None
    if body.funding == "POST":
        if not body.funding_account_id:
            raise AppError(422, "VALIDATION_ERROR", "Choose funding account when posting cost.")
        j = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=body.acquisition_date,
            document_date=body.acquisition_date,
            description=f"Asset acquisition {tag} — {body.name}",
            reference=tag,
            currency="USD",
            lines_spec=[
                {"account_id": cat.cost_account_id, "debit": fmt_money(cost), "credit": "0", "debit_base": cost, "credit_base": Decimal("0"), "branch_id": body.branch_id, "department_id": body.department_id},
                {"account_id": body.funding_account_id, "debit": "0", "credit": fmt_money(cost), "debit_base": Decimal("0"), "credit_base": cost},
            ],
            source_type="ASSET_ACQUISITION",
            source_id=tag,
            source_no=tag,
        )
        acq_jid, acq_jno = j.id, j.journal_no

    fa = FixedAssetModel(
        id=f"fa-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        tag=tag,
        name=body.name.strip(),
        name_km=body.name_km.strip(),
        category_id=cat.id,
        status="ACTIVE",
        source="MANUAL" if body.funding == "POST" else "OPENING",
        acquisition_date=body.acquisition_date,
        in_service_date=body.in_service_date,
        cost=cost,
        residual_value=res,
        useful_life_months=body.useful_life_months,
        method=body.method.upper(),
        annual_rate=quantize_money(body.declining_rate, "USD") if body.declining_rate else None,
        convention=body.convention.upper(),
        brought_forward=quantize_money(body.accumulated_brought_forward or "0", "USD"),
        posted_depreciation={},
        branch_id=body.branch_id,
        department_id=body.department_id,
        location=body.location.strip(),
        custodian=body.custodian.strip(),
        acquisition_journal_id=acq_jid,
        acquisition_journal_no=acq_jno,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": acq_jno}],
        version=1,
    )
    db.add(fa)
    await db.commit()
    return _serialize_asset(fa, {cat.id: cat})


@router.patch("/fixed-assets/{asset_id}")
async def update_asset(asset_id: str, body: AssetIn, request: Request, ctx: RequestContext = Depends(require_permission("fa.edit", "fa.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fa = await db.get(FixedAssetModel, asset_id)
    if not fa or fa.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Asset not found.")
    if fa.posted_depreciation:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Asset terms cannot be edited after depreciation has been posted.")
    check_version(request, fa.version)
    fa.name = body.name.strip()
    fa.name_km = body.name_km.strip()
    fa.useful_life_months = body.useful_life_months
    fa.residual_value = quantize_money(body.residual_value or "0", "USD")
    fa.location = body.location.strip()
    fa.custodian = body.custodian.strip()
    fa.branch_id = body.branch_id
    fa.department_id = body.department_id
    fa.version += 1
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_asset(fa, cat_map)


@router.post("/fixed-assets/{asset_id}/activate")
async def activate_draft_asset(asset_id: str, ctx: RequestContext = Depends(require_permission("fa.create", "fa.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fa = await db.get(FixedAssetModel, asset_id)
    if not fa or fa.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Asset not found.")
    fa.status = "ACTIVE"
    fa.version += 1
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_asset(fa, cat_map)


@router.post("/fixed-assets/{asset_id}/transfer")
async def transfer_asset(asset_id: str, body: TransferBody, request: Request, ctx: RequestContext = Depends(require_permission("fa.edit")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        fa = await db.get(FixedAssetModel, asset_id)
        if not fa or fa.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Asset not found.")
        fa.branch_id = body.branch_id
        fa.department_id = body.department_id
        fa.location = body.location.strip()
        fa.custodian = body.custodian.strip()
        fa.version += 1
        fa.history = [*(fa.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "TRANSFERRED", "comment": body.reason.strip()}]
        cat_map = {c.id: c for c in (await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all()}
        return 200, _serialize_asset(fa, cat_map)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/fixed-assets/{asset_id}/dispose")
async def request_asset_disposal(asset_id: str, body: DisposeBody, ctx: RequestContext = Depends(require_permission("fa.edit", "fa.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fa = await db.get(FixedAssetModel, asset_id)
    if not fa or fa.company_id != ctx.company.id or fa.status not in {"ACTIVE", "FULLY_DEPRECIATED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Asset cannot be disposed.")
    fa.status = "DISPOSAL_PENDING"
    fa.disposal = {
        "date": body.date,
        "proceeds": fmt_money(body.proceeds or "0", "USD"),
        "account_id": body.account_id,
        "reason": body.reason.strip(),
        "requested_by": ctx.user.full_name,
        "requested_by_id": ctx.user.id,
        "requested_at": _now_iso(),
        "gain_loss": None,
        "journal_id": None,
        "journal_no": None,
    }
    fa.version += 1
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_asset(fa, cat_map)


@router.post("/fixed-assets/{asset_id}/disposal/decision")
async def decide_asset_disposal(asset_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("fa.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        fa = await db.scalar(select(FixedAssetModel).where(FixedAssetModel.id == asset_id).with_for_update())
        if not fa or fa.company_id != ctx.company.id or fa.status != "DISPOSAL_PENDING" or not fa.disposal:
            raise AppError(409, "INVALID_STATE_TRANSITION", "No disposal awaiting decision.")
        disp = dict(fa.disposal)
        if disp.get("requested_by_id") == ctx.user.id and not ctx.company.reduced_sod:
            raise AppError(403, "SOD_VIOLATION", "You requested this disposal and cannot approve it.")

        cat = await db.get(AssetCategoryModel, fa.category_id)
        if body.action == "reject":
            fa.status = "ACTIVE"
            fa.disposal = None
        else:
            # AT-FA-03: Proceeds - NBV -> Gain (7500) or Loss (8500); remove cost & accumulated depreciation
            posted_sum = sum((to_decimal(str(v)) for v in (fa.posted_depreciation or {}).values()), Decimal("0"))
            accum = Decimal(str(fa.brought_forward)) + posted_sum
            cost = Decimal(str(fa.cost))
            nbv = cost - accum
            proceeds = quantize_money(disp.get("proceeds") or "0", "USD")
            gain_loss = proceeds - nbv

            lines_spec: list[dict[str, Any]] = []
            if proceeds > Decimal("0"):
                cb_or_acc = disp.get("account_id") or "acc-1110"
                cb = await db.get(CashBankAccountModel, cb_or_acc)
                gl_proceeds = cb.gl_account_id if cb else cb_or_acc
                lines_spec.append({"account_id": gl_proceeds, "debit": fmt_money(proceeds), "credit": "0", "debit_base": proceeds, "credit_base": Decimal("0")})
            if accum > Decimal("0"):
                lines_spec.append({"account_id": cat.accumulated_account_id if cat else "acc-1590", "debit": fmt_money(accum), "credit": "0", "debit_base": accum, "credit_base": Decimal("0")})
            if gain_loss < Decimal("0"):
                loss = abs(gain_loss)
                lines_spec.append({"account_id": "acc-8500", "debit": fmt_money(loss), "credit": "0", "debit_base": loss, "credit_base": Decimal("0")})
            elif gain_loss > Decimal("0"):
                lines_spec.append({"account_id": "acc-7500", "debit": "0", "credit": fmt_money(gain_loss), "debit_base": Decimal("0"), "credit_base": gain_loss})
            lines_spec.append({"account_id": cat.cost_account_id if cat else "acc-1510", "debit": "0", "credit": fmt_money(cost), "debit_base": Decimal("0"), "credit_base": cost})

            j = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=disp["date"], document_date=disp["date"], description=f"Disposal of {fa.tag} — {fa.name}", reference=fa.tag, currency="USD", lines_spec=lines_spec, source_type="ASSET_DISPOSAL", source_id=fa.id, source_no=fa.tag)
            disp.update({"gain_loss": fmt_money(gain_loss, "USD"), "journal_id": j.id, "journal_no": j.journal_no})
            fa.disposal = disp
            fa.status = "DISPOSED"

        fa.version += 1
        cat_map = {c.id: c for c in (await db.scalars(select(AssetCategoryModel).where(AssetCategoryModel.company_id == ctx.company.id))).all()}
        return 200, _serialize_asset(fa, cat_map)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


def _serialize_dep_run(dr: DepreciationRunModel) -> dict[str, Any]:
    return {
        "id": dr.id,
        "number": dr.number,
        "period_id": dr.period_id,
        "period_code": dr.period_code,
        "period_end": dr.date,
        "status": dr.status,
        "lines": dr.lines or [],
        "total": fmt_money(dr.total, "USD"),
        "skipped": dr.skipped_tags or [],
        "approval_steps": dr.approval_steps or [],
        "journal_id": dr.journal_id,
        "journal_no": dr.journal_no,
        "preparer_id": dr.preparer_id,
        "preparer_name": dr.preparer_name,
        "history": dr.history or [],
        "version": 1,
    }


@router.get("/depreciation-runs")
async def list_depreciation_runs(ctx: RequestContext = Depends(require_permission("fa.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(DepreciationRunModel).where(DepreciationRunModel.company_id == ctx.company.id).order_by(DepreciationRunModel.period_code.desc()))).all())
    return paginate_items([_serialize_dep_run(r) for r in rows], limit=200)


@router.get("/depreciation-runs/{run_id}")
async def get_depreciation_run(run_id: str, ctx: RequestContext = Depends(require_permission("fa.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    dr = await db.get(DepreciationRunModel, run_id)
    if not dr or dr.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Depreciation run not found.")
    return _serialize_dep_run(dr)


@router.post("/depreciation-runs", status_code=201)
async def preview_depreciation_run(body: PeriodRunBody, ctx: RequestContext = Depends(require_permission("fa.create", "fa.post")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    period = await db.get(AccountingPeriodModel, body.period_id)
    if not period or period.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Period not found.")
    existing_open = await db.scalar(select(DepreciationRunModel).where(DepreciationRunModel.company_id == ctx.company.id, DepreciationRunModel.period_id == period.id, DepreciationRunModel.status.in_(["DRAFT", "APPROVED"])))
    if existing_open:
        raise AppError(409, "DUPLICATE_RECORD", f"A depreciation run for {period.name} is already in progress.")

    assets = list((await db.scalars(select(FixedAssetModel).where(FixedAssetModel.company_id == ctx.company.id, FixedAssetModel.status == "ACTIVE"))).all())
    lines = []
    skipped = []
    tot = Decimal("0")
    for fa in assets:
        if period.code in (fa.posted_depreciation or {}):
            skipped.append({"asset_id": fa.id, "tag": fa.tag, "reason": "already_posted"})
            continue
        sched = build_depreciation_schedule(fa.cost, fa.residual_value, fa.useful_life_months, fa.method, fa.annual_rate, fa.in_service_date, fa.convention, fa.brought_forward, fa.posted_depreciation)
        row = next((r for r in sched if r["period"] == period.code and r["state"] == "PLANNED"), None)
        if not row:
            continue
        amt = to_decimal(row["depreciation"])
        if amt <= Decimal("0"):
            continue
        tot += amt
        lines.append({"asset_id": fa.id, "tag": fa.tag, "name": fa.name, "category_id": fa.category_id, "amount": fmt_money(amt), "accumulated_after": row["accumulated"], "nbv_after": row["closing"], "department_id": fa.department_id, "branch_id": fa.branch_id})

    if not lines:
        raise AppError(409, "ALREADY_POSTED", f"Depreciation for {period.name} already posted (AT-FA-02).")

    dr = DepreciationRunModel(
        id=f"dr-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        period_id=period.id,
        period_code=period.code,
        date=period.end_date,
        status="DRAFT",
        lines=lines,
        skipped_tags=skipped,
        total=tot,
        preparer_id=ctx.user.id,
        preparer_name=ctx.user.full_name,
        approval_steps=[{"step": 1, "role": "FINMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None}],
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
    )
    db.add(dr)
    await db.commit()
    return _serialize_dep_run(dr)


@router.post("/depreciation-runs/{run_id}/approve")
async def decide_depreciation_run(run_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("fa.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        dr = await db.get(DepreciationRunModel, run_id)
        if not dr or dr.company_id != ctx.company.id or dr.status != "DRAFT":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Run is not awaiting approval.")
        check_sod_and_limit(actor=ctx.user, preparer_id=dr.preparer_id, amount_base=Decimal(str(dr.total)), reduced_sod=ctx.company.reduced_sod)
        if body.action == "reject":
            dr.status = "CANCELLED"
        else:
            dr.status = "APPROVED"
            dr.approval_steps = [{"step": 1, "role": "FINMGR", "approver_name": ctx.user.full_name, "status": "APPROVED", "acted_at": _now_iso(), "comment": body.comment}]
        return 200, _serialize_dep_run(dr)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/depreciation-runs/{run_id}/post")
async def post_depreciation_run(run_id: str, request: Request, ctx: RequestContext = Depends(require_permission("fa.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        dr = await db.scalar(select(DepreciationRunModel).where(DepreciationRunModel.id == run_id).with_for_update())
        if not dr or dr.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Run not found.")
        if dr.status == "POSTED":
            raise AppError(409, "ALREADY_POSTED", "Depreciation run already posted.")
        if dr.status != "APPROVED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Depreciation run must be APPROVED before posting.")

        lines_spec = []
        tot = Decimal("0")
        for ln in dr.lines or []:
            amt = to_decimal(ln["amount"])
            tot += amt
            lines_spec.append({"account_id": "acc-6600", "debit": fmt_money(amt), "credit": "0", "debit_base": amt, "credit_base": Decimal("0"), "department_id": ln.get("department_id"), "branch_id": ln.get("branch_id")})
            fa = await db.get(FixedAssetModel, ln["asset_id"])
            if fa:
                pmap = dict(fa.posted_depreciation or {})
                pmap[dr.period_code] = fmt_money(amt)
                fa.posted_depreciation = pmap
                if to_decimal(ln.get("nbv_after", "1")) <= Decimal(str(fa.residual_value)):
                    fa.status = "FULLY_DEPRECIATED"
        lines_spec.append({"account_id": "acc-1590", "debit": "0", "credit": fmt_money(tot), "debit_base": Decimal("0"), "credit_base": tot})

        dr_no = await next_document_number(db, ctx.company.id, "DR", dr.date)
        j = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=dr.date, document_date=dr.date, description=f"Monthly depreciation {dr.period_code}", reference=dr_no, currency="USD", lines_spec=lines_spec, source_type="DEPRECIATION_RUN", source_id=dr.id, source_no=dr_no, journal_type="ADJUSTING", is_adjusting=True)
        dr.number = dr_no
        dr.status = "POSTED"
        dr.journal_id = j.id
        dr.journal_no = j.journal_no
        return 200, _serialize_dep_run(dr)

    st, payload = await run_idempotent(db, ctx, request, {"run_id": run_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/depreciation-runs/{run_id}/cancel")
async def cancel_depreciation_run(run_id: str, ctx: RequestContext = Depends(require_permission("fa.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    dr = await db.get(DepreciationRunModel, run_id)
    if not dr or dr.company_id != ctx.company.id or dr.status == "POSTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot cancel posted run.")
    dr.status = "CANCELLED"
    await db.commit()
    return _serialize_dep_run(dr)


# --- Budgets (`SCR-23`, `AT-BUD-01..03`) ---

class BudgetCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fiscal_year_id: str
    name: str
    reason: str = ""
    copy_from: str | None = None
    percent_change: str | None = None


class BudgetLinesBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    lines: list[dict[str, Any]]


def _serialize_budget(b: BudgetModel, fy_name: str, acct_map: dict[str, AccountModel]) -> dict[str, Any]:
    tot_rev = tot_exp = Decimal("0")
    lines_out = []
    for idx, ln in enumerate(b.lines or [], start=1):
        acc = acct_map.get(ln["account_id"])
        months = [fmt_money(m, "USD") for m in (ln.get("months") or ["0.00"] * 12)]
        line_tot = sum((to_decimal(m) for m in months), Decimal("0"))
        if acc and acc.type == "REVENUE":
            tot_rev += line_tot
        else:
            tot_exp += line_tot
        lines_out.append({"id": ln.get("id") or f"bl-{idx}", "account_id": ln["account_id"], "account_code": acc.code if acc else "", "account_name": acc.name if acc else "", "account_name_km": acc.name_km if acc else "", "department_id": ln.get("department_id"), "branch_id": ln.get("branch_id"), "months": months, "total": fmt_money(line_tot, "USD"), "comment": ln.get("comment") or ""})

    return {
        "id": b.id,
        "fiscal_year_id": b.fiscal_year_id,
        "fiscal_year_name": fy_name,
        "version": b.version_no,
        "name": b.name,
        "status": b.status,
        "reason": b.reason,
        "lines": lines_out,
        "total_revenue": fmt_money(tot_rev, "USD"),
        "total_expense": fmt_money(tot_exp, "USD"),
        "approval_steps": [],
        "rejection_comment": None,
        "preparer_id": b.preparer_id,
        "preparer_name": b.preparer_name,
        "approved_by": b.approved_by_name,
        "approved_at": _now_iso() if b.approved_by_name else None,
        "history": b.history or [],
        "row_version": b.version,
    }


@router.get("/budgets/use")
async def get_budget_use(date: str = "2027-04-05", ctx: RequestContext = Depends(require_permission("bud.view", "dash.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    bud = await db.scalar(select(BudgetModel).where(BudgetModel.company_id == ctx.company.id, BudgetModel.status == "APPROVED"))
    depts = list((await db.scalars(select(DepartmentModel).where(DepartmentModel.company_id == ctx.company.id))).all())
    accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED"))).all())
    if not bud:
        return {"data": []}

    month_idx = int(date[5:7])
    out = []
    for d in depts:
        if "DEPTMGR" in (ctx.user.base_roles or []) and ctx.user.department_ids and d.id not in ctx.user.department_ids:
            continue
        b_yr = b_ytd = act = Decimal("0")
        for bl in bud.lines or []:
            acc = accts.get(bl["account_id"])
            if bl.get("department_id") == d.id and acc and acc.type == "EXPENSE":
                ms = [to_decimal(m) for m in bl.get("months", [])]
                b_yr += sum(ms, Decimal("0"))
                b_ytd += sum(ms[:month_idx], Decimal("0"))
        for j in jnls:
            if j.type == "OPENING" or j.posting_date > date or not j.posting_date.startswith(date[:4]):
                continue
            for ln in j.lines:
                acc = accts.get(ln.account_id)
                if ln.department_id == d.id and acc and acc.type == "EXPENSE":
                    act += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
        pct = fmt_money(act * Decimal("100") / b_yr, "USD") if b_yr > Decimal("0") else None
        out.append({"department_id": d.id, "name": d.name, "name_km": d.name_km or d.name, "budget_ytd": fmt_money(b_ytd, "USD"), "budget_year": fmt_money(b_yr, "USD"), "actual": fmt_money(act, "USD"), "percent": pct})
    return {"data": out}


@router.get("/budgets")
async def list_budgets(fiscal_year_id: str | None = None, ctx: RequestContext = Depends(require_permission("bud.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    stmt = select(BudgetModel).where(BudgetModel.company_id == ctx.company.id)
    if fiscal_year_id:
        stmt = stmt.where(BudgetModel.fiscal_year_id == fiscal_year_id)
    rows = list((await db.scalars(stmt.order_by(BudgetModel.version_no.desc()))).all())
    fy_map = {f.id: f.name for f in (await db.scalars(select(FiscalYearModel).where(FiscalYearModel.company_id == ctx.company.id))).all()}
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return paginate_items([_serialize_budget(b, fy_map.get(b.fiscal_year_id, "FY 2027"), acct_map) for b in rows], limit=200)


@router.get("/budgets/{bud_id}")
async def get_budget(bud_id: str, ctx: RequestContext = Depends(require_permission("bud.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    b = await db.get(BudgetModel, bud_id)
    if not b or b.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Budget not found.")
    fy = await db.get(FiscalYearModel, b.fiscal_year_id)
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_budget(b, fy.name if fy else "FY 2027", acct_map)


@router.post("/budgets", status_code=201)
async def create_budget_version(body: BudgetCreateBody, ctx: RequestContext = Depends(require_permission("bud.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    existing_prep = await db.scalar(select(BudgetModel).where(BudgetModel.company_id == ctx.company.id, BudgetModel.fiscal_year_id == body.fiscal_year_id, BudgetModel.status.in_(["DRAFT", "SUBMITTED"])))
    if existing_prep:
        raise AppError(409, "DUPLICATE_RECORD", "A budget version is already in preparation.")
    all_v = list((await db.scalars(select(BudgetModel).where(BudgetModel.company_id == ctx.company.id, BudgetModel.fiscal_year_id == body.fiscal_year_id))).all())
    next_v = max((x.version_no for x in all_v), default=0) + 1

    lines: list[dict[str, Any]] = []
    if body.copy_from:
        src = await db.get(BudgetModel, body.copy_from)
        factor = Decimal("1") + (to_decimal(body.percent_change or "0") / Decimal("100"))
        if src:
            for ln in src.lines or []:
                lines.append({**ln, "months": [fmt_money(to_decimal(m) * factor, "USD") for m in ln.get("months", [])]})

    b = BudgetModel(id=f"bud-2027-v{next_v}", company_id=ctx.company.id, fiscal_year_id=body.fiscal_year_id, version_no=next_v, name=body.name.strip(), reason=body.reason.strip(), status="DRAFT", lines=lines, preparer_id=ctx.user.id, preparer_name=ctx.user.full_name, history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": body.reason}], version=1)
    db.add(b)
    await db.commit()
    fy = await db.get(FiscalYearModel, b.fiscal_year_id)
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_budget(b, fy.name if fy else "FY 2027", acct_map)


@router.put("/budgets/{bud_id}/lines")
async def save_budget_lines(bud_id: str, body: BudgetLinesBody, request: Request, ctx: RequestContext = Depends(require_permission("bud.edit", "bud.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    b = await db.get(BudgetModel, bud_id)
    if not b or b.company_id != ctx.company.id or b.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Approved or superseded budgets are locked.")
    check_version(request, b.version)
    b.lines = body.lines
    b.version += 1
    await db.commit()
    fy = await db.get(FiscalYearModel, b.fiscal_year_id)
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_budget(b, fy.name if fy else "FY 2027", acct_map)


@router.post("/budgets/{bud_id}/submit")
async def submit_budget(bud_id: str, ctx: RequestContext = Depends(require_permission("bud.submit", "bud.create", "bud.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    b = await db.get(BudgetModel, bud_id)
    if not b or b.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Budget not found.")
    b.status = "SUBMITTED"
    b.version += 1
    await db.commit()
    fy = await db.get(FiscalYearModel, b.fiscal_year_id)
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_budget(b, fy.name if fy else "FY 2027", acct_map)


@router.post("/budgets/{bud_id}/approve")
async def decide_budget(bud_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("bud.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        b = await db.get(BudgetModel, bud_id)
        if not b or b.company_id != ctx.company.id or b.status != "SUBMITTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Budget is not awaiting approval.")
        if b.preparer_id == ctx.user.id and not ctx.company.reduced_sod:
            raise AppError(403, "SOD_VIOLATION", "You prepared this budget and cannot approve it.")
        if body.action == "reject":
            b.status = "REJECTED"
        else:
            # AT-BUD-02: Previous approved version becomes SUPERSEDED and remains viewable
            prev_approved = list((await db.scalars(select(BudgetModel).where(BudgetModel.company_id == ctx.company.id, BudgetModel.fiscal_year_id == b.fiscal_year_id, BudgetModel.status == "APPROVED"))).all())
            for pa in prev_approved:
                pa.status = "SUPERSEDED"
            b.status = "APPROVED"
            b.approved_by_name = ctx.user.full_name

            # AT-BUD-03: Notify department managers if actuals already >= 80%
            use_res = await get_budget_use("2027-12-31", ctx, db)
            for row in use_res["data"]:
                if row["percent"] and to_decimal(row["percent"]) >= Decimal("80"):
                    mgrs = list((await db.scalars(select(UserModel))).all())
                    for m in mgrs:
                        if "DEPTMGR" in (m.base_roles or []) or "FINMGR" in (m.base_roles or []):
                            db.add(NotificationModel(id=f"ntf-bud-{uuid.uuid4().hex[:8]}", company_id=ctx.company.id, user_id=m.id, title=f"Budget threshold reached ({row['name']})", title_km=f"ថវិកាដល់កម្រិតកំណត់ ({row['name_km']})", body=f"{row['percent']}% used.", body_km=f"បានប្រើប្រាស់ {row['percent']}%។", read=False, link="/budgets"))
        b.version += 1
        fy = await db.get(FiscalYearModel, b.fiscal_year_id)
        acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
        return 200, _serialize_budget(b, fy.name if fy else "FY 2027", acct_map)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


# --- FX Revaluation (`AT-FX-03`) ---

def _serialize_fxr(r: FxRevaluationModel) -> dict[str, Any]:
    return {
        "id": r.id,
        "number": r.journal_no,
        "period_id": r.period_id,
        "period_code": r.period_code,
        "period_end": r.date,
        "status": r.status,
        "lines": r.lines or [],
        "net_difference": fmt_money(r.net_difference, "USD"),
        "journal_id": r.journal_id,
        "journal_no": r.journal_no,
        "reversal_journal_id": r.reversal_journal_id,
        "reversal_journal_no": r.reversal_journal_no,
        "reversal_date": r.reversal_date,
        "not_revalued": r.not_revalued or [],
        "preparer_name": r.preparer_name,
        "posted_by": r.preparer_name if r.status == "POSTED" else None,
        "history": [],
    }


@router.get("/fx-revaluations")
async def list_fx_revaluations(ctx: RequestContext = Depends(require_permission("fx.revalue", "fx.rate.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(FxRevaluationModel).where(FxRevaluationModel.company_id == ctx.company.id).order_by(FxRevaluationModel.period_code.desc()))).all())
    return paginate_items([_serialize_fxr(r) for r in rows], limit=200)


@router.get("/fx-revaluations/{fxr_id}")
async def get_fx_revaluation(fxr_id: str, ctx: RequestContext = Depends(require_permission("fx.revalue", "fx.rate.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    r = await db.get(FxRevaluationModel, fxr_id)
    if not r or r.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Revaluation not found.")
    return _serialize_fxr(r)


@router.post("/fx-revaluations", status_code=201)
async def preview_fx_revaluation(body: PeriodRunBody, ctx: RequestContext = Depends(require_permission("fx.revalue")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    period = await db.get(AccountingPeriodModel, body.period_id)
    if not period or period.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Period not found.")
    already = await db.scalar(select(FxRevaluationModel).where(FxRevaluationModel.company_id == ctx.company.id, FxRevaluationModel.period_id == period.id, FxRevaluationModel.status == "POSTED"))
    if already:
        raise AppError(409, "ALREADY_POSTED", f"Revaluation for {period.name} already posted (AT-FX-03).")

    cbs = list((await db.scalars(select(CashBankAccountModel).where(CashBankAccountModel.company_id == ctx.company.id))).all())
    accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED", JournalEntryModel.posting_date <= period.end_date))).all())

    lines = []
    net_diff = Decimal("0")
    for cb in cbs:
        if cb.currency == ctx.company.base_currency:
            continue
        closing_rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, period.end_date)
        f_bal = booked_b = Decimal("0")
        for j in jnls:
            for ln in j.lines:
                if ln.account_id == cb.gl_account_id:
                    f_bal += Decimal(str(ln.debit_txn)) - Decimal(str(ln.credit_txn))
                    booked_b += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
        reval_b = convert_to_base(f_bal, closing_rate, ctx.company.base_currency)
        diff = reval_b - booked_b
        net_diff += diff
        acc = accts.get(cb.gl_account_id)
        lines.append({"account_id": cb.gl_account_id, "account_code": cb.gl_account_code, "account_name": acc.name if acc else cb.name, "account_name_km": acc.name_km if acc else cb.name_km, "currency": cb.currency, "foreign_balance": fmt_money(f_bal, cb.currency), "closing_rate": fmt_rate(closing_rate), "booked_base": fmt_money(booked_b, "USD"), "revalued_base": fmt_money(reval_b, "USD"), "difference": fmt_money(diff, "USD")})

    rev_date = (date.fromisoformat(period.end_date) + timedelta(days=1)).isoformat()
    fxr = FxRevaluationModel(id=f"fxr-{uuid.uuid4().hex[:10]}", company_id=ctx.company.id, period_id=period.id, period_code=period.code, date=period.end_date, reversal_date=rev_date, status="DRAFT", lines=lines, not_revalued=[], net_difference=net_diff, preparer_id=ctx.user.id, preparer_name=ctx.user.full_name)
    db.add(fxr)
    await db.commit()
    return _serialize_fxr(fxr)


@router.post("/fx-revaluations/{fxr_id}/post")
async def post_fx_revaluation(fxr_id: str, request: Request, ctx: RequestContext = Depends(require_permission("fx.revalue")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        fxr = await db.scalar(select(FxRevaluationModel).where(FxRevaluationModel.id == fxr_id).with_for_update())
        if not fxr or fxr.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Revaluation not found.")
        if fxr.status == "POSTED":
            raise AppError(409, "ALREADY_POSTED", "Revaluation already posted.")

        fxr_no = await next_document_number(db, ctx.company.id, "FXR", fxr.date)
        diff = Decimal(str(fxr.net_difference))
        if diff != Decimal("0"):
            acc_id = fxr.lines[0]["account_id"]
            if diff > Decimal("0"):
                l1 = [{"account_id": acc_id, "debit": fmt_money(diff), "credit": "0", "debit_base": diff, "credit_base": Decimal("0")}, {"account_id": "acc-7400", "debit": "0", "credit": fmt_money(diff), "debit_base": Decimal("0"), "credit_base": diff}]
                l2 = [{"account_id": "acc-7400", "debit": fmt_money(diff), "credit": "0", "debit_base": diff, "credit_base": Decimal("0")}, {"account_id": acc_id, "debit": "0", "credit": fmt_money(diff), "debit_base": Decimal("0"), "credit_base": diff}]
            else:
                amt = abs(diff)
                l1 = [{"account_id": "acc-8410", "debit": fmt_money(amt), "credit": "0", "debit_base": amt, "credit_base": Decimal("0")}, {"account_id": acc_id, "debit": "0", "credit": fmt_money(amt), "debit_base": Decimal("0"), "credit_base": amt}]
                l2 = [{"account_id": acc_id, "debit": fmt_money(amt), "credit": "0", "debit_base": amt, "credit_base": Decimal("0")}, {"account_id": "acc-8410", "debit": "0", "credit": fmt_money(amt), "debit_base": Decimal("0"), "credit_base": amt}]
            j1 = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=fxr.date, document_date=fxr.date, description=f"Period-end FX revaluation {fxr.period_code}", reference=fxr_no, currency="USD", lines_spec=l1, source_type="FX_REVALUATION", source_id=fxr.id, source_no=fxr_no, journal_type="ADJUSTING", is_adjusting=True)
            j2 = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=fxr.reversal_date, document_date=fxr.reversal_date, description=f"Auto-reversal of FX revaluation {fxr.period_code}", reference=fxr_no, currency="USD", lines_spec=l2, source_type="FX_REVALUATION_REV", source_id=fxr.id, source_no=fxr_no, journal_type="REVERSAL", is_adjusting=True)
            fxr.journal_id, fxr.journal_no = j1.id, j1.journal_no
            fxr.reversal_journal_id, fxr.reversal_journal_no = j2.id, j2.journal_no
        fxr.status = "POSTED"
        return 200, _serialize_fxr(fxr)

    st, payload = await run_idempotent(db, ctx, request, {"fxr_id": fxr_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/fx-revaluations/{fxr_id}/cancel")
async def cancel_fxr(fxr_id: str, ctx: RequestContext = Depends(require_permission("fx.revalue")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fxr = await db.get(FxRevaluationModel, fxr_id)
    if not fxr or fxr.company_id != ctx.company.id or fxr.status == "POSTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot cancel posted revaluation.")
    fxr.status = "CANCELLED"
    await db.commit()
    return _serialize_fxr(fxr)


# --- Inventory Accounting Integration (`AT-INV-01..02`) ---

class InvEventIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source_event_id: str
    type: str  # RECEIPT | ISSUE | ADJUSTMENT | WRITE_OFF | RETURN
    date: str
    item: str
    quantity: str = "1"
    value: str
    reason: str = ""


@router.get("/inventory-events")
async def list_inventory_events(ctx: RequestContext = Depends(require_permission("inv.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(InventoryEventModel).where(InventoryEventModel.company_id == ctx.company.id).order_by(InventoryEventModel.received_at.desc()))).all())
    items = [{"id": r.id, "source_event_id": r.source_event_id, "type": r.type, "date": r.date, "item": r.item, "quantity": fmt_money(r.quantity, "USD"), "value": fmt_money(r.value, "USD"), "reason": r.reason, "journal_id": r.journal_id, "journal_no": r.journal_no, "received_at": r.received_at.isoformat()} for r in rows]
    return paginate_items(items, limit=200)


@router.post("/inventory-events")
async def post_inventory_event(body: InvEventIn, ctx: RequestContext = Depends(require_permission("gl.journal.post", "inv.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    # AT-INV-01: Repeated source_event_id returns original posting without duplicating journal
    existing = await db.scalar(select(InventoryEventModel).where(InventoryEventModel.company_id == ctx.company.id, InventoryEventModel.source_event_id == body.source_event_id.strip()))
    if existing:
        return {
            "duplicate": True,
            "event": {"id": existing.id, "source_event_id": existing.source_event_id, "type": existing.type, "date": existing.date, "item": existing.item, "quantity": fmt_money(existing.quantity), "value": fmt_money(existing.value), "reason": existing.reason, "journal_id": existing.journal_id, "journal_no": existing.journal_no, "received_at": existing.received_at.isoformat()},
        }
    val = quantize_money(body.value, "USD")
    tp = body.type.upper()
    if tp in {"RECEIPT", "ADJUSTMENT"}:
        lines_spec = [{"account_id": "acc-1300", "debit": fmt_money(val), "credit": "0", "debit_base": val, "credit_base": Decimal("0")}, {"account_id": "acc-2150", "debit": "0", "credit": fmt_money(val), "debit_base": Decimal("0"), "credit_base": val}]
    elif tp == "RETURN":
        lines_spec = [{"account_id": "acc-2150", "debit": fmt_money(val), "credit": "0", "debit_base": val, "credit_base": Decimal("0")}, {"account_id": "acc-1300", "debit": "0", "credit": fmt_money(val), "debit_base": Decimal("0"), "credit_base": val}]
    else:
        lines_spec = [{"account_id": "acc-5100", "debit": fmt_money(val), "credit": "0", "debit_base": val, "credit_base": Decimal("0")}, {"account_id": "acc-1300", "debit": "0", "credit": fmt_money(val), "debit_base": Decimal("0"), "credit_base": val}]

    j = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=body.date, document_date=body.date, description=f"Inventory {tp}: {body.item}", reference=body.source_event_id, currency="USD", lines_spec=lines_spec, source_type="INVENTORY_EVENT", source_id=body.source_event_id, source_no=body.source_event_id)
    ev = InventoryEventModel(id=f"iev-{uuid.uuid4().hex[:10]}", company_id=ctx.company.id, source_event_id=body.source_event_id.strip(), type=tp, date=body.date, item=body.item.strip(), quantity=to_decimal(body.quantity), value=val, reason=body.reason.strip(), journal_id=j.id, journal_no=j.journal_no)
    db.add(ev)
    await db.commit()
    return {"duplicate": False, "event": {"id": ev.id, "source_event_id": ev.source_event_id, "type": ev.type, "date": ev.date, "item": ev.item, "quantity": fmt_money(ev.quantity), "value": fmt_money(ev.value), "reason": ev.reason, "journal_id": ev.journal_id, "journal_no": ev.journal_no, "received_at": ev.received_at.isoformat()}}


@router.get("/inventory/valuations")
async def list_inventory_valuations(ctx: RequestContext = Depends(require_permission("inv.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(InventoryValuationModel).where(InventoryValuationModel.company_id == ctx.company.id))).all())
    items = [{"id": r.id, "date": r.date, "method": r.method, "source": r.source, "categories": [{"name": "Merchandise Stock", "name_km": "សន្និធិទំនិញ", "value": fmt_money(r.total)}], "total": fmt_money(r.total)} for r in rows]
    return paginate_items(items, limit=200)


# --- Data Import Wizard (`SCR-25`, `AT-IMP-01..02`) ---

class ValidateImportBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: str  # CUSTOMERS | SUPPLIERS | ACCOUNTS | OPENING_BALANCES | JOURNALS | BUDGETS
    file_name: str
    file_hash: str
    rows: list[dict[str, str]]
    target_id: str | None = None


def _serialize_import(b: ImportBatchModel) -> dict[str, Any]:
    return {
        "id": b.id,
        "type": b.type,
        "file_name": b.file_name,
        "file_hash": b.file_hash,
        "status": b.status,
        "total_rows": len(b.rows or []),
        "valid_rows": len(b.rows or []) - len({e["row"] for e in (b.errors or [])}),
        "errors": b.errors or [],
        "warnings": [],
        "preview": (b.rows or [])[:15],
        "created": b.created_ids or [],
        "target_id": b.target_id,
        "can_rollback": b.status == "COMMITTED" and b.type in {"CUSTOMERS", "SUPPLIERS", "ACCOUNTS"},
        "created_by": b.created_by,
        "created_at": b.created_at.isoformat(),
        "committed_at": b.created_at.isoformat() if b.status == "COMMITTED" else None,
    }


@router.get("/imports/status")
async def get_import_status(ctx: RequestContext = Depends(require_permission("imp.view", "dash.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return {"opening_signed_off": bool(ctx.company.opening_signed_off)}


@router.post("/imports/opening-signoff")
async def sign_off_opening_balances(ctx: RequestContext = Depends(require_permission("imp.approve", "gl.journal.approve")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.company.opening_signed_off = True
    await db.commit()
    return {"opening_signed_off": True}


@router.get("/imports")
async def list_imports(ctx: RequestContext = Depends(require_permission("imp.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(ImportBatchModel).where(ImportBatchModel.company_id == ctx.company.id).order_by(ImportBatchModel.created_at.desc()))).all())
    return paginate_items([_serialize_import(r) for r in rows], limit=200)


@router.get("/imports/{imp_id}")
async def get_import(imp_id: str, ctx: RequestContext = Depends(require_permission("imp.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    b = await db.get(ImportBatchModel, imp_id)
    if not b or b.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Import batch not found.")
    return _serialize_import(b)


@router.post("/imports", status_code=201)
async def validate_import_batch(body: ValidateImportBody, ctx: RequestContext = Depends(require_permission("imp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tp = body.type.upper()
    errors: list[dict[str, Any]] = []
    accts_by_code = {a.code: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}

    if tp in {"JOURNALS", "OPENING_BALANCES"}:
        # AT-IMP-01: Every journal group must balance; one unbalanced journal fails the entire batch!
        groups: dict[str, tuple[Decimal, Decimal, int]] = {}
        for idx, r in enumerate(body.rows, start=1):
            ref = (r.get("reference") or "OB").strip()
            code = (r.get("account_code") or "").strip()
            if code not in accts_by_code or not accts_by_code[code].is_posting:
                errors.append({"row": idx, "column": "account_code", "value": code, "message": f"Invalid or non-posting account '{code}'"})
            try:
                dr = quantize_money(r.get("debit") or "0", "USD")
                cr = quantize_money(r.get("credit") or "0", "USD")
            except Exception:
                errors.append({"row": idx, "column": "debit", "value": str(r.get("debit")), "message": "Invalid decimal amount"})
                continue
            cur_dr, cur_cr, first_row = groups.get(ref, (Decimal("0"), Decimal("0"), idx))
            groups[ref] = (cur_dr + dr, cur_cr + cr, first_row)

        for ref, (g_dr, g_cr, first_row) in groups.items():
            if g_dr != g_cr:
                errors.append({"row": first_row, "column": "debit", "value": fmt_money(abs(g_dr - g_cr)), "message": f"Journal '{ref}' is unbalanced by {fmt_money(abs(g_dr - g_cr))} (AT-IMP-01)"})
    else:
        for idx, r in enumerate(body.rows, start=1):
            if not (r.get("code") or r.get("account_code") or "").strip():
                errors.append({"row": idx, "column": "code", "value": "", "message": "Code is required"})

    batch = ImportBatchModel(
        id=f"imp-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        type=tp,
        file_name=body.file_name,
        file_hash=body.file_hash,
        target_id=body.target_id,
        status="FAILED" if errors else "VALIDATED",
        rows=body.rows,
        errors=errors,
        created_ids=[],
        created_by=ctx.user.full_name,
    )
    db.add(batch)
    await db.commit()
    return _serialize_import(batch)


@router.post("/imports/{imp_id}/commit")
async def commit_import_batch(imp_id: str, request: Request, ctx: RequestContext = Depends(require_permission("imp.create")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        b = await db.get(ImportBatchModel, imp_id)
        if not b or b.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Import batch not found.")
        if b.status == "COMMITTED":
            raise AppError(409, "ALREADY_POSTED", "Import batch already committed.")
        if b.status == "FAILED" or (b.errors or []):
            raise AppError(422, "VALIDATION_ERROR", "Failed import batches cannot be committed (AT-IMP-01).")

        accts_by_code = {a.code: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
        created: list[dict[str, str]] = []

        if b.type in {"CUSTOMERS", "SUPPLIERS"}:
            kind = "CUSTOMER" if b.type == "CUSTOMERS" else "SUPPLIER"
            for r in b.rows or []:
                pid = f"{'cus' if kind == 'CUSTOMER' else 'sup'}-{uuid.uuid4().hex[:8]}"
                db.add(PartyModel(id=pid, company_id=ctx.company.id, kind=kind, code=r["code"].strip().upper(), name=r.get("name", r["code"]).strip(), name_km=r.get("name_km", "").strip(), currency=(r.get("currency") or "USD").upper(), payment_terms_days=int(r.get("payment_terms_days") or 30), status="ACTIVE" if kind == "CUSTOMER" else "DRAFT"))
                created.append({"type": kind.lower(), "id": pid, "label": r["code"]})
        elif b.type in {"JOURNALS", "OPENING_BALANCES"}:
            # AT-IMP-02: Create DRAFT journals; opening balance sets opening_signed_off = False
            by_ref: dict[str, list[dict[str, str]]] = {}
            for r in b.rows or []:
                by_ref.setdefault((r.get("reference") or "OB-IMP").strip(), []).append(r)
            for ref, rlist in by_ref.items():
                jid = f"jnl-imp-{uuid.uuid4().hex[:8]}"
                p_date = rlist[0].get("date") or "2027-04-01"
                lines = []
                tot = Decimal("0")
                for lno, lr in enumerate(rlist, start=1):
                    acc = accts_by_code[lr["account_code"].strip()]
                    dr = quantize_money(lr.get("debit") or "0", "USD")
                    cr = quantize_money(lr.get("credit") or "0", "USD")
                    tot += dr
                    lines.append(JournalLineModel(company_id=ctx.company.id, line_no=lno, account_id=acc.id, description=lr.get("description", ""), currency="USD", exchange_rate=Decimal("1"), debit_txn=dr, credit_txn=cr, debit_base=dr, credit_base=cr))
                db.add(JournalEntryModel(id=jid, company_id=ctx.company.id, type="OPENING" if b.type == "OPENING_BALANCES" else "MANUAL", status="DRAFT", posting_date=p_date, document_date=p_date, description=rlist[0].get("description") or f"Imported {ref}", reference=ref, currency="USD", total_debit_base=tot, total_credit_base=tot, difference_base=Decimal("0"), preparer_id=ctx.user.id, preparer_name=ctx.user.full_name, lines=lines))
                created.append({"type": "journal", "id": jid, "label": ref})
            if b.type == "OPENING_BALANCES":
                ctx.company.opening_signed_off = False

        b.status = "COMMITTED"
        b.created_ids = created
        return 200, _serialize_import(b)

    st, payload = await run_idempotent(db, ctx, request, {"imp_id": imp_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/imports/{imp_id}/rollback")
async def rollback_import_batch(imp_id: str, ctx: RequestContext = Depends(require_permission("imp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    b = await db.get(ImportBatchModel, imp_id)
    if not b or b.company_id != ctx.company.id or b.status != "COMMITTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only committed master-data imports can be rolled back.")
    for item in b.created_ids or []:
        if item.get("type") in {"customer", "supplier"}:
            p = await db.get(PartyModel, item["id"])
            if p:
                await db.delete(p)
    b.status = "ROLLED_BACK"
    await db.commit()
    return _serialize_import(b)
