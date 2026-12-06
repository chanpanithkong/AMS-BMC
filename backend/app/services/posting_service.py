"""Central Double-Entry Accounting & Posting Service (`BR-GL-001..009`, `BR-COA-001..002`, `BR-CLS-001`, `BR-FX-002`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.decimal_math import convert_to_base, fmt_money, fmt_rate, quantize_money, quantize_rate, to_decimal
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, CompanySettingModel, JournalEntryModel, JournalLineModel
from app.models.auth import UserModel
from app.models.org import AccountingPeriodModel, CompanyModel, ExchangeRateModel
from app.services.audit_service import record_audit_log
from app.services.sequence_service import next_document_number


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def find_period_for_date(db: AsyncSession, company_id: str, date_str: str) -> AccountingPeriodModel:
    stmt = select(AccountingPeriodModel).where(
        AccountingPeriodModel.company_id == company_id,
        AccountingPeriodModel.start_date <= date_str,
        AccountingPeriodModel.end_date >= date_str,
    )
    period = await db.scalar(stmt)
    if not period:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"Date {date_str} does not fall within any defined accounting period.",
            [{"field": "posting_date", "issue": "no_period", "value": date_str, "message": f"No accounting period covers {date_str}."}],
        )
    return period


async def assert_period_open_for_posting(
    db: AsyncSession,
    company_id: str,
    date_str: str,
    user: UserModel,
    is_adjusting: bool = False,
) -> AccountingPeriodModel:
    period = await find_period_for_date(db, company_id, date_str)
    if period.status == "CLOSED":
        await record_audit_log(
            db,
            event_type="period.closed_post_rejected",
            entity_type="periods",
            entity_id=period.id,
            user_id=user.id,
            user_name=user.full_name,
            company_id=company_id,
            outcome="DENIED",
            reason=f"Attempted posting on {date_str} into CLOSED period {period.code}",
        )
        raise AppError(
            409,
            "PERIOD_CLOSED",
            f"Accounting period {period.name} is closed.",
            [{"field": "posting_date", "issue": "closed", "value": period.name}],
        )
    if period.status == "SOFT_CLOSED":
        if not (is_adjusting and has_permission(user.permissions, "gl.journal.adjust")):
            raise AppError(
                409,
                "PERIOD_CLOSED",
                f"Period {period.name} is soft-closed; only authorised adjusting entries may post.",
                [{"field": "posting_date", "issue": "soft_closed", "value": period.name}],
            )
    return period


async def lookup_rate(
    db: AsyncSession,
    company_id: str,
    currency: str,
    base_currency: str,
    date_str: str,
    explicit_rate: str | Decimal | None = None,
) -> Decimal:
    if currency.upper() == base_currency.upper():
        return Decimal("1")
    if explicit_rate is not None and str(explicit_rate).strip() not in ("", "0", "1"):
        r = quantize_rate(explicit_rate)
        if r > Decimal("0"):
            return r

    stmt = (
        select(ExchangeRateModel)
        .where(
            ExchangeRateModel.company_id == company_id,
            ExchangeRateModel.from_currency == currency.upper(),
            ExchangeRateModel.to_currency == base_currency.upper(),
            ExchangeRateModel.rate_date <= date_str,
        )
        .order_by(ExchangeRateModel.rate_date.desc())
        .limit(1)
    )
    rate_row = await db.scalar(stmt)
    if not rate_row or rate_row.rate_date != date_str:
        # Check exact date first per BR-FX-002 / AT-FX-04
        exact_stmt = select(ExchangeRateModel).where(
            ExchangeRateModel.company_id == company_id,
            ExchangeRateModel.from_currency == currency.upper(),
            ExchangeRateModel.to_currency == base_currency.upper(),
            ExchangeRateModel.rate_date == date_str,
        )
        exact = await db.scalar(exact_stmt)
        if not exact:
            raise AppError(
                422,
                "RATE_MISSING",
                f"No exchange rate found for {currency}->{base_currency} on {date_str}.",
                [{"field": "currency", "issue": "rate_missing", "value": f"{currency}@{date_str}"}],
            )
        return quantize_rate(exact.rate)
    return quantize_rate(rate_row.rate)


async def journal_approval_roles(db: AsyncSession, company_id: str, total_base: Decimal) -> list[str]:
    stmt = select(CompanySettingModel).where(
        CompanySettingModel.company_id == company_id,
        CompanySettingModel.group_id == "approval-rules",
    )
    setting = await db.scalar(stmt)
    if setting and isinstance(setting.value, list):
        matching = [
            r
            for r in setting.value
            if r.get("document_type") == "JOURNAL" and total_base > to_decimal(str(r.get("above", "0")))
        ]
        if matching:
            matching.sort(key=lambda x: to_decimal(str(x.get("above", "0"))), reverse=True)
            steps = matching[0].get("steps") or ["FINMGR"]
            return list(steps)
    if total_base > Decimal("10000"):
        return ["FINMGR", "OWNER"]
    return ["FINMGR"]


def check_sod_and_limit(
    *,
    actor: UserModel,
    preparer_id: str,
    amount_base: Decimal,
    reduced_sod: bool = False,
) -> bool:
    """Enforce Separation of Duties (`BR-SEC-002`) and value approval limits (`BR-SEC-001`).
    Returns True if self-approved under `reduced_sod`.
    """
    self_acted = actor.id == preparer_id
    if self_acted and not reduced_sod:
        raise AppError(403, "SOD_VIOLATION", "Separation of duties: you prepared this document and cannot approve or post it.")
    if actor.approval_limit is not None and amount_base > Decimal(str(actor.approval_limit)):
        raise AppError(
            403,
            "APPROVAL_LIMIT_EXCEEDED",
            f"Amount {fmt_money(amount_base)} exceeds your approval limit of {fmt_money(actor.approval_limit)}.",
            [{"field": "amount", "issue": "limit_exceeded", "value": fmt_money(actor.approval_limit)}],
        )
    return self_acted


async def create_and_post_system_journal(
    db: AsyncSession,
    *,
    company: CompanyModel,
    actor: UserModel,
    posting_date: str,
    document_date: str,
    description: str,
    reference: str,
    currency: str,
    lines_spec: list[dict[str, Any]],
    source_type: str,
    source_id: str,
    source_no: str,
    journal_type: str = "SYSTEM",
    branch_id: str | None = None,
    is_adjusting: bool = False,
    self_approved: bool = False,
) -> JournalEntryModel:
    """Single atomic ledger entry point for all subledger modules (AR, AP, CB, EXP, FA, FXR, CLS, INV)."""
    if company.status != "ACTIVE":
        raise AppError(409, "COMPANY_NOT_ACTIVE", "Company is in Setup or Inactive status and cannot post journals.")

    period = await assert_period_open_for_posting(db, company.id, posting_date, actor, is_adjusting=is_adjusting or journal_type == "ADJUSTING")

    if len(lines_spec) < 2:
        raise AppError(422, "VALIDATION_ERROR", "A journal entry requires at least two lines.")

    acct_ids = {ln["account_id"] for ln in lines_spec}
    accts_rows = list((await db.scalars(select(AccountModel).where(AccountModel.id.in_(acct_ids)))).all())
    acct_map = {a.id: a for a in accts_rows}

    total_dr = Decimal("0")
    total_cr = Decimal("0")
    built_lines: list[JournalLineModel] = []

    for idx, spec in enumerate(lines_spec, start=1):
        acct = acct_map.get(spec["account_id"])
        if not acct or acct.company_id != company.id:
            raise AppError(422, "VALIDATION_ERROR", f"Account {spec['account_id']} not found.")
        if not acct.is_posting or not acct.is_active:
            raise AppError(
                422,
                "ACCOUNT_NOT_POSTABLE",
                f"Account {acct.code} is not an active posting account.",
                [{"field": f"lines.{idx - 1}.account_id", "issue": "header" if not acct.is_posting else "inactive", "value": acct.code}],
            )

        line_ccy = (spec.get("currency") or currency or company.base_currency).upper()
        rate = quantize_rate(spec.get("rate") or Decimal("1"))
        dr_txn = quantize_money(spec.get("debit") or "0", line_ccy)
        cr_txn = quantize_money(spec.get("credit") or "0", line_ccy)
        dr_base = quantize_money(spec.get("debit_base") if spec.get("debit_base") is not None else convert_to_base(dr_txn, rate, company.base_currency), company.base_currency)
        cr_base = quantize_money(spec.get("credit_base") if spec.get("credit_base") is not None else convert_to_base(cr_txn, rate, company.base_currency), company.base_currency)

        if (dr_base <= Decimal("0") and cr_base <= Decimal("0")) or (dr_base > Decimal("0") and cr_base > Decimal("0")):
            raise AppError(422, "VALIDATION_ERROR", f"Line {idx} must have either a positive debit or credit.")

        total_dr += dr_base
        total_cr += cr_base
        built_lines.append(
            JournalLineModel(
                company_id=company.id,
                line_no=idx,
                account_id=acct.id,
                description=spec.get("description") or description,
                currency=line_ccy,
                exchange_rate=rate,
                debit_txn=dr_txn if dr_txn > Decimal("0") else dr_base,
                credit_txn=cr_txn if cr_txn > Decimal("0") else cr_base,
                debit_base=dr_base,
                credit_base=cr_base,
                branch_id=spec.get("branch_id") or branch_id,
                department_id=spec.get("department_id"),
                dimensions=spec.get("dimensions") or {},
                party_type=spec.get("party_type"),
                party_id=spec.get("party_id"),
            )
        )

    diff = quantize_money(abs(total_dr - total_cr), company.base_currency)
    if total_dr != total_cr:
        raise AppError(
            422,
            "JOURNAL_UNBALANCED",
            f"Debits ({fmt_money(total_dr)}) do not equal credits ({fmt_money(total_cr)}).",
            [{"field": "lines", "issue": "difference", "value": fmt_money(diff)}],
        )

    j_no = await next_document_number(db, company.id, "journal", posting_date)
    j_id = f"jnl-{uuid.uuid4().hex[:12]}"
    posted_time = datetime.now(timezone.utc)

    journal = JournalEntryModel(
        id=j_id,
        company_id=company.id,
        branch_id=branch_id,
        journal_no=j_no,
        type=journal_type,
        status="POSTED",
        posting_date=posting_date,
        document_date=document_date,
        period_id=period.id,
        description=description,
        reference=reference,
        currency=currency.upper(),
        source_type=source_type,
        source_id=source_id,
        source_no=source_no,
        posted_in_reopened=(period.status == "REOPENED"),
        self_approved=self_approved,
        total_debit_base=total_dr,
        total_credit_base=total_cr,
        difference_base=Decimal("0"),
        preparer_id=actor.id,
        preparer_name=actor.full_name,
        posted_by_id=actor.id,
        posted_at=posted_time,
        approval_steps=[],
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": posted_time.isoformat(), "user_name": actor.full_name, "action": "POSTED", "comment": source_no}],
        attachments=[],
        version=1,
        lines=built_lines,
    )
    db.add(journal)
    await db.flush()

    await record_audit_log(
        db,
        event_type=f"{source_type.lower()}.post",
        entity_type="journal-entries",
        entity_id=journal.id,
        user_id=actor.id,
        user_name=actor.full_name,
        company_id=company.id,
        branch_id=branch_id,
        changes=[
            {"field": "status", "before": "APPROVED", "after": "POSTED"},
            {"field": "journal_no", "before": None, "after": j_no},
        ],
    )
    return journal


async def serialize_journal(
    db: AsyncSession,
    journal: JournalEntryModel,
    acct_map: dict[str, AccountModel] | None = None,
    period_map: dict[str, str] | None = None,
    summary_only: bool = False,
) -> dict[str, Any]:
    if acct_map is None:
        a_rows = list((await db.scalars(select(AccountModel).where(AccountModel.company_id == journal.company_id))).all())
        acct_map = {a.id: a for a in a_rows}
    if period_map is None:
        p_rows = list((await db.scalars(select(AccountingPeriodModel).where(AccountingPeriodModel.company_id == journal.company_id))).all())
        period_map = {p.id: p.code for p in p_rows}

    submitted_ev = next((h for h in reversed(journal.history or []) if h.get("action") == "SUBMITTED"), None)
    approved_step = next((s for s in reversed(journal.approval_steps or []) if s.get("status") == "APPROVED"), None)
    rejected_step = next((s for s in reversed(journal.approval_steps or []) if s.get("status") == "REJECTED"), None)
    rev_ev = next((h for h in (journal.history or []) if h.get("action") == "REVERSED"), None)

    posted_iso = None
    if journal.posted_at:
        dt = journal.posted_at if journal.posted_at.tzinfo else journal.posted_at.replace(tzinfo=timezone.utc)
        posted_iso = dt.isoformat()

    status_out = "REVERSED" if journal.reversed_by_id and journal.status == "POSTED" else journal.status
    base_summary = {
        "id": journal.id,
        "journal_no": journal.journal_no,
        "status": status_out,
        "type": journal.type if journal.type in {"MANUAL", "ADJUSTING", "SYSTEM", "REVERSAL", "OPENING"} else "SYSTEM",
        "posting_date": journal.posting_date,
        "document_date": journal.document_date,
        "description": journal.description,
        "reference": journal.reference or "",
        "currency": journal.currency,
        "period": period_map.get(journal.period_id or "") if journal.period_id else journal.posting_date[:7],
        "totals": {
            "debit_base": fmt_money(journal.total_debit_base, "USD"),
            "credit_base": fmt_money(journal.total_credit_base, "USD"),
            "difference": fmt_money(journal.difference_base, "USD"),
        },
        "preparer_id": journal.preparer_id,
        "preparer_name": journal.preparer_name,
        "approver_name": approved_step.get("approver_name") if approved_step else None,
        "submitted_at": submitted_ev.get("at") if submitted_ev else None,
        "posted_at": posted_iso,
        "source_type": journal.source_type,
        "source_no": journal.source_no,
        "version": journal.version,
    }
    if summary_only:
        return base_summary

    lines_out = []
    for ln in sorted(journal.lines, key=lambda x: x.line_no):
        acct = acct_map.get(ln.account_id)
        lines_out.append(
            {
                "id": f"{journal.id}-L{ln.line_no}",
                "line_no": ln.line_no,
                "account_id": ln.account_id,
                "account_code": acct.code if acct else "",
                "account_name": acct.name if acct else "",
                "account_name_km": acct.name_km if acct else "",
                "description": ln.description or "",
                "debit": fmt_money(ln.debit_txn, ln.currency),
                "credit": fmt_money(ln.credit_txn, ln.currency),
                "currency": ln.currency,
                "rate": "1" if ln.currency == "USD" else fmt_rate(ln.exchange_rate),
                "debit_base": fmt_money(ln.debit_base, "USD"),
                "credit_base": fmt_money(ln.credit_base, "USD"),
                "branch_id": ln.branch_id,
                "department_id": ln.department_id,
                "dimensions": ln.dimensions or {},
            }
        )

    return {
        **base_summary,
        "lines": lines_out,
        "history": journal.history or [],
        "approval_steps": journal.approval_steps or [],
        "attachments": journal.attachments or [],
        "reversed_by": {"id": journal.reversed_by_id, "journal_no": journal.reversed_by_no or ""} if journal.reversed_by_id else None,
        "reverses": {"id": journal.reverses_id, "journal_no": journal.reverses_no or ""} if journal.reverses_id else None,
        "reversal_reason": rev_ev.get("comment") if rev_ev else None,
        "rejection_comment": rejected_step.get("comment") if rejected_step else None,
    }
