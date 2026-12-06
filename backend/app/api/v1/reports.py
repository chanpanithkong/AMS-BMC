"""Reports, Exports (PDF / Excel / CSV), Inventory Reconciliation & Dashboard Widget APIs (`SCR-02`, `SCR-07..08`, `SCR-15`, `AT-RPT-01..04`, `AT-DASH-01..02`)."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.decimal_math import fmt_money, quantize_money, to_decimal
from app.core.deps import RequestContext, require_permission
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, JournalEntryModel
from app.models.operations import (
    BankReconciliationModel,
    BudgetModel,
    CashBankAccountModel,
    CreditNoteModel,
    DepreciationRunModel,
    ExpenseModel,
    ExportJobModel,
    InventoryValuationModel,
    InvoiceModel,
    PartyPaymentModel,
)
from app.models.org import DepartmentModel
from app.services.audit_service import record_audit_log
from app.services.excel_service import render_report_csv, render_report_xlsx
from app.services.pdf_service import render_report_pdf
from app.services.report_service import (
    build_aging_report,
    build_catalogue_report,
    build_general_ledger,
    build_trial_balance,
)
from app.services.seed import MONTHS_EN, MONTHS_KM
from app.services.storage_service import get_bytes, put_bytes

router = APIRouter(tags=["Reports & Dashboard"])


class ExportBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    format: str  # "pdf" | "xlsx" | "csv"
    parameters: dict[str, Any] = {}


@router.get("/reports/trial-balance")
async def get_trial_balance_endpoint(
    date_from: str = "2027-01-01",
    date_to: str = "2027-04-05",
    branch_id: str | None = None,
    include_zero: bool = False,
    level: int | None = None,
    ctx: RequestContext = Depends(require_permission("rpt.trial_balance")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await build_trial_balance(db, ctx.company, ctx.user, date_from, date_to, branch_id=branch_id, include_zero=include_zero, level=level)


@router.get("/reports/general-ledger")
async def get_general_ledger_endpoint(
    accounts: str = "",
    date_from: str = "2027-01-01",
    date_to: str = "2027-04-05",
    branch_id: str | None = None,
    department_id: str | None = None,
    currency_view: str = "base",
    ctx: RequestContext = Depends(require_permission("rpt.general_ledger")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc_list = [a.strip() for a in accounts.split(",") if a.strip()] if accounts else []
    return await build_general_ledger(db, ctx.company, ctx.user, acc_list, date_from, date_to, branch_id=branch_id, department_id=department_id, currency_view=currency_view)


@router.get("/reports/ar-aging")
async def get_ar_aging_endpoint(
    as_of: str = "2027-04-05",
    ctx: RequestContext = Depends(require_permission("rpt.ar_aging")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await build_aging_report(db, ctx.company, "AR", as_of)


@router.get("/reports/ap-aging")
async def get_ap_aging_endpoint(
    as_of: str = "2027-04-05",
    ctx: RequestContext = Depends(require_permission("rpt.ap_aging")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await build_aging_report(db, ctx.company, "AP", as_of)


@router.get("/reports/inventory-reconciliation")
async def get_inventory_reconciliation_endpoint(
    date: str = "2027-03-31",
    ctx: RequestContext = Depends(require_permission("inv.view", "rpt.controls")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    val_row = await db.scalar(
        select(InventoryValuationModel)
        .where(InventoryValuationModel.company_id == ctx.company.id, InventoryValuationModel.date <= date)
        .order_by(InventoryValuationModel.date.desc())
        .limit(1)
    )
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED", JournalEntryModel.posting_date <= date))).all())
    ctrl = Decimal("0")
    for j in jnls:
        for ln in j.lines:
            if ln.account_id == "acc-1300":
                ctrl += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
    val_tot = Decimal(str(val_row.total)) if val_row else None
    diff = (val_tot - ctrl) if val_tot is not None else None
    return {
        "date": date,
        "valuation_total": fmt_money(val_tot, "USD") if val_tot is not None else None,
        "control_balance": fmt_money(ctrl, "USD"),
        "difference": fmt_money(diff, "USD") if diff is not None else None,
        "valuation_id": val_row.id if val_row else None,
    }


@router.get("/reports/{slug}")
async def run_catalogue_report_endpoint(
    slug: str,
    request: Request,
    ctx: RequestContext = Depends(require_permission()),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    params = dict(request.query_params)
    return await build_catalogue_report(db, ctx.company, ctx.user, slug, params)


@router.post("/reports/{report_id}/export")
async def export_report_endpoint(
    report_id: str,
    body: ExportBody,
    ctx: RequestContext = Depends(require_permission("rpt.export", "gl.journal.export")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    fmt = body.format.lower()
    if fmt not in {"pdf", "xlsx", "csv"}:
        raise AppError(422, "VALIDATION_ERROR", "Export format must be pdf, xlsx, or csv.")

    p = body.parameters or {}
    slug = report_id.lower()
    if slug in {"trial-balance", "rpt-01"}:
        doc = await build_trial_balance(db, ctx.company, ctx.user, str(p.get("date_from") or "2027-01-01"), str(p.get("date_to") or "2027-04-05"), branch_id=p.get("branch_id"), include_zero=str(p.get("include_zero")).lower() == "true")
    elif slug in {"general-ledger", "rpt-02"}:
        accs = [a.strip() for a in str(p.get("accounts") or "").split(",") if a.strip()]
        doc = await build_general_ledger(db, ctx.company, ctx.user, accs, str(p.get("date_from") or "2027-01-01"), str(p.get("date_to") or "2027-04-05"), branch_id=p.get("branch_id"), department_id=p.get("department_id"), currency_view=str(p.get("currency_view") or "base"))
    else:
        doc = await build_catalogue_report(db, ctx.company, ctx.user, slug, p)

    if fmt == "pdf":
        data = render_report_pdf(doc, company_name=ctx.company.name, locale=ctx.locale)
        ctype = "application/pdf"
    elif fmt == "xlsx":
        data = render_report_xlsx(doc, company_name=ctx.company.name, locale=ctx.locale)
        ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        data = render_report_csv(doc, locale=ctx.locale)
        ctype = "text/csv; charset=utf-8"

    exp_id = f"expjob-{uuid.uuid4().hex[:12]}"
    fname = f"{slug}-{p.get('date_to') or p.get('as_of') or '2027'}.{fmt}"
    obj_key = f"exports/{exp_id}/{fname}"
    await put_bytes(obj_key, data, ctype)

    db.add(ExportJobModel(id=exp_id, company_id=ctx.company.id, user_id=ctx.user.id, report_id=slug, format=fmt, file_name=fname, content_type=ctype, object_key=obj_key))
    # AT-IMP-03 / NFR-PRIV-005: Every financial export is recorded in the immutable audit log
    await record_audit_log(
        db,
        event_type="reports.export",
        entity_type="reports",
        entity_id=slug,
        user_id=ctx.user.id,
        user_name=ctx.user.full_name,
        company_id=ctx.company.id,
        changes=[{"field": "format", "before": None, "after": fmt}, {"field": "file_name", "before": None, "after": fname}],
    )
    await db.commit()
    return {"status": "COMPLETED", "file_name": fname, "url": f"/api/v1/exports/{exp_id}"}


@router.get("/exports/{export_id}")
async def download_export_file(
    export_id: str,
    ctx: RequestContext = Depends(require_permission()),
    db: AsyncSession = Depends(get_db),
) -> Response:
    job = await db.get(ExportJobModel, export_id)
    if not job or job.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Export file not found.")
    raw = await get_bytes(job.object_key)
    return Response(
        content=raw,
        media_type=job.content_type,
        headers={"Content-Disposition": f'attachment; filename="{job.file_name}"'},
    )


# --- Dashboard Widgets (`SCR-02`, `AT-DASH-01..02`) ---

@router.get("/dashboard/kpis")
async def dashboard_kpis(
    date_from: str = "2027-01-01",
    date_to: str = "2027-04-05",
    branch_id: str | None = None,
    ctx: RequestContext = Depends(require_permission("dash.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    perms = ctx.user.permissions
    accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED"))).all())

    rev = exp = cash_b = bank_b = Decimal("0")
    for j in jnls:
        if j.posting_date > date_to:
            continue
        for ln in j.lines:
            acc = accts.get(ln.account_id)
            if not acc:
                continue
            eff_br = ln.branch_id or j.branch_id
            dr, cr = Decimal(str(ln.debit_base)), Decimal(str(ln.credit_base))
            if acc.code in {"1101", "1102", "1103"}:
                cash_b += dr - cr
            elif acc.code in {"1110", "1111"}:
                bank_b += dr - cr
            if j.type != "OPENING" and j.posting_date >= date_from and (not branch_id or eff_br == branch_id):
                if acc.type == "REVENUE":
                    rev += cr - dr
                elif acc.type == "EXPENSE":
                    exp += dr - cr

    invs = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == ctx.company.id, InvoiceModel.status.in_(["OPEN", "PARTIALLY_PAID"]), InvoiceModel.date <= date_to))).all())
    ar_tot = ovd_ar = ap_tot = upc_ap = Decimal("0")
    horizon = (date.fromisoformat(date_to) + timedelta(days=14)).isoformat()
    for inv in invs:
        rem_b = quantize_money(Decimal(str(inv.outstanding)) * Decimal(str(inv.exchange_rate)), "USD")
        if inv.side == "AR":
            ar_tot += rem_b
            if inv.due_date < date_to:
                ovd_ar += rem_b
        else:
            ap_tot += rem_b
            if inv.due_date <= horizon:
                upc_ap += rem_b

    can_pl = has_permission(perms, "rpt.income_statement") or has_permission(perms, "rpt.kpi")
    can_cash = has_permission(perms, "cb.cash.view")
    can_bank = has_permission(perms, "cb.bank.view")
    can_ar = has_permission(perms, "ar.invoice.view")
    can_ap = has_permission(perms, "ap.invoice.view")

    return {
        "date_from": date_from,
        "date_to": date_to,
        "revenue": fmt_money(rev, "USD") if can_pl else None,
        "expenses": fmt_money(exp, "USD") if can_pl else None,
        "net_profit": fmt_money(rev - exp, "USD") if can_pl else None,
        "cash": fmt_money(cash_b, "USD") if can_cash else None,
        "bank": fmt_money(bank_b, "USD") if can_bank else None,
        "ar": fmt_money(ar_tot, "USD") if can_ar else None,
        "ap": fmt_money(ap_tot, "USD") if can_ap else None,
        "overdue_ar": fmt_money(ovd_ar, "USD") if can_ar else None,
        "upcoming_ap": fmt_money(upc_ap, "USD") if can_ap else None,
        "upcoming_days": 14,
        "currency": ctx.company.base_currency,
    }


@router.get("/dashboard/trend")
async def dashboard_trend(
    date_to: str = "2027-04-05",
    branch_id: str | None = None,
    ctx: RequestContext = Depends(require_permission("rpt.income_statement", "rpt.kpi")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    yr = int(date_to[:4])
    accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED"))).all())

    points = []
    for m in range(1, 13):
        p_code = f"{yr}-{m:02d}"
        rev = exp = Decimal("0")
        for j in jnls:
            if j.type == "OPENING" or not j.posting_date.startswith(p_code) or j.posting_date > date_to:
                continue
            for ln in j.lines:
                if branch_id and (ln.branch_id or j.branch_id) != branch_id:
                    continue
                acc = accts.get(ln.account_id)
                if acc and acc.type == "REVENUE":
                    rev += Decimal(str(ln.credit_base)) - Decimal(str(ln.debit_base))
                elif acc and acc.type == "EXPENSE":
                    exp += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
        points.append(
            {
                "period": p_code,
                "label": MONTHS_EN[m - 1][:3],
                "label_km": MONTHS_KM[m - 1],
                "revenue": fmt_money(rev, "USD"),
                "expenses": fmt_money(exp, "USD"),
                "profit": fmt_money(rev - exp, "USD"),
            }
        )
    return {"data": points}


@router.get("/dashboard/cash")
async def dashboard_cash(
    date_to: str = "2027-04-05",
    ctx: RequestContext = Depends(require_permission("cb.cash.view", "cb.bank.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    cbs = list((await db.scalars(select(CashBankAccountModel).where(CashBankAccountModel.company_id == ctx.company.id))).all())
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED", JournalEntryModel.posting_date <= date_to))).all())
    out = []
    for cb in cbs:
        if cb.kind == "BANK" and not has_permission(ctx.user.permissions, "cb.bank.view"):
            continue
        if cb.kind == "CASH" and "CASHIER" in (ctx.user.base_roles or []) and ctx.user.cash_account_ids and cb.id not in ctx.user.cash_account_ids:
            continue
        bt = bb = Decimal("0")
        for j in jnls:
            for ln in j.lines:
                if ln.account_id == cb.gl_account_id:
                    bt += Decimal(str(ln.debit_txn)) - Decimal(str(ln.credit_txn))
                    bb += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
        out.append({"id": cb.id, "code": cb.code, "name": cb.name, "name_km": cb.name_km or cb.name, "kind": cb.kind, "currency": cb.currency, "balance": fmt_money(bt, cb.currency), "balance_base": fmt_money(bb, "USD")})
    return {"data": out}


@router.get("/dashboard/reconciliations")
async def dashboard_reconciliations(
    ctx: RequestContext = Depends(require_permission("cb.bank.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    banks = list((await db.scalars(select(CashBankAccountModel).where(CashBankAccountModel.company_id == ctx.company.id, CashBankAccountModel.kind == "BANK"))).all())
    recs = list((await db.scalars(select(BankReconciliationModel).where(BankReconciliationModel.company_id == ctx.company.id))).all())
    out = []
    for b in banks:
        b_recs = [r for r in recs if r.bank_account_id == b.id]
        comp = [r.statement_date for r in b_recs if r.status == "COMPLETED"]
        in_prog = next((r.id for r in b_recs if r.status == "IN_PROGRESS"), None)
        out.append({"bank_account_id": b.id, "code": b.code, "name": b.name, "name_km": b.name_km or b.name, "last_completed": max(comp) if comp else None, "in_progress_id": in_prog, "unreconciled_items": 1 if in_prog else 0})
    return {"data": out}


@router.get("/dashboard/recent")
async def dashboard_recent(
    ctx: RequestContext = Depends(require_permission("dash.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED").order_by(JournalEntryModel.posting_date.desc()).limit(10))).all())
    can_j = has_permission(ctx.user.permissions, "gl.journal.view")
    return {
        "data": [
            {
                "id": j.id,
                "date": j.posting_date,
                "number": j.journal_no or j.id,
                "type": j.source_type or j.type,
                "description": j.description,
                "amount": fmt_money(j.total_debit_base, "USD"),
                "currency": "USD",
                "status": j.status,
                "href": f"/accounting/journals/{j.id}" if can_j else None,
            }
            for j in jnls
        ]
    }


@router.get("/dashboard/pending")
async def dashboard_pending(
    ctx: RequestContext = Depends(require_permission("dash.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    # AT-DASH-02: Approved-but-unposted documents separated from posted KPIs
    cid = ctx.company.id
    sub_j = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == cid, JournalEntryModel.status == "SUBMITTED"))).all())
    app_j = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == cid, JournalEntryModel.status == "APPROVED"))).all())
    app_inv = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == cid, InvoiceModel.status == "APPROVED"))).all())
    app_exp = list((await db.scalars(select(ExpenseModel).where(ExpenseModel.company_id == cid, ExpenseModel.status == "APPROVED"))).all())
    app_pmt = list((await db.scalars(select(PartyPaymentModel).where(PartyPaymentModel.company_id == cid, PartyPaymentModel.side == "AP", PartyPaymentModel.status == "APPROVED"))).all())

    approved_unposted = []
    if app_j:
        approved_unposted.append({"type": "JOURNAL", "count": len(app_j), "total": fmt_money(sum((Decimal(str(x.total_debit_base)) for x in app_j), Decimal("0")))})
    if app_inv:
        approved_unposted.append({"type": "INVOICE", "count": len(app_inv), "total": fmt_money(sum((Decimal(str(x.total_base)) for x in app_inv), Decimal("0")))})
    if app_exp:
        approved_unposted.append({"type": "EXPENSE", "count": len(app_exp), "total": fmt_money(sum((Decimal(str(x.total_base)) for x in app_exp), Decimal("0")))})
    if app_pmt:
        approved_unposted.append({"type": "SUPPLIER_PAYMENT", "count": len(app_pmt), "total": fmt_money(sum((Decimal(str(x.amount_base)) for x in app_pmt), Decimal("0")))})

    return {"approvals": len(sub_j), "approved_unposted": approved_unposted}


@router.get("/dashboard/budget")
async def dashboard_budget_widget(
    ctx: RequestContext = Depends(require_permission("bud.view", "dash.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    bud = await db.scalar(select(BudgetModel).where(BudgetModel.company_id == ctx.company.id, BudgetModel.status == "APPROVED"))
    if not bud:
        return {"available": False, "rows": []}
    depts = list((await db.scalars(select(DepartmentModel).where(DepartmentModel.company_id == ctx.company.id))).all())
    accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED"))).all())

    rows = []
    for d in depts:
        b_yr = act = Decimal("0")
        for bl in bud.lines or []:
            acc = accts.get(bl["account_id"])
            if bl.get("department_id") == d.id and acc and acc.type == "EXPENSE":
                b_yr += sum((to_decimal(m) for m in bl.get("months", [])), Decimal("0"))
        for j in jnls:
            if j.type == "OPENING":
                continue
            for ln in j.lines:
                acc = accts.get(ln.account_id)
                if ln.department_id == d.id and acc and acc.type == "EXPENSE":
                    act += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
        if b_yr > Decimal("0") or act > Decimal("0"):
            pct = fmt_money(act * Decimal("100") / b_yr, "USD") if b_yr > Decimal("0") else "0.00"
            rows.append({"department_id": d.id, "name": d.name, "name_km": d.name_km or d.name, "actual": fmt_money(act, "USD"), "budget": fmt_money(b_yr, "USD"), "percent": pct})
    return {"available": True, "rows": rows}


@router.get("/dashboard")
async def dashboard_combined(ctx: RequestContext = Depends(require_permission("dash.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await dashboard_kpis("2027-01-01", "2027-04-05", None, ctx, db)
