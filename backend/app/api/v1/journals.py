"""General Ledger Journals & Unified Approvals Inbox APIs (`SCR-04..06`, `SCR-26`, `BR-GL-001..009`, `AT-GL-01..05`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.decimal_math import convert_to_base, fmt_money, quantize_money, quantize_rate, to_decimal
from app.core.deps import RequestContext, check_version, paginate_items, require_permission, run_idempotent
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import (
    AccountModel,
    AttachmentModel,
    CompanySettingModel,
    JournalEntryModel,
    JournalLineModel,
)
from app.models.auth import RoleModel, UserModel
from app.models.operations import (
    BudgetModel,
    CreditNoteModel,
    DepreciationRunModel,
    ExpenseModel,
    FixedAssetModel,
    InvoiceModel,
    PartyModel,
    PartyPaymentModel,
)
from app.models.org import AccountingPeriodModel
from app.services.audit_service import record_audit_log
from app.services.posting_service import (
    assert_period_open_for_posting,
    check_sod_and_limit,
    create_and_post_system_journal,
    find_period_for_date,
    journal_approval_roles,
    lookup_rate,
    serialize_journal,
)
from app.services.sequence_service import next_document_number
from app.services.storage_service import put_bytes, validate_attachment_upload

router = APIRouter(tags=["General Ledger & Approvals"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JournalLineIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account_id: str | None = None
    description: str = ""
    debit: str = "0"
    credit: str = "0"
    currency: str = "USD"
    rate: str = "1"
    branch_id: str | None = None
    department_id: str | None = None
    dimensions: dict[str, str | None] = {}


class JournalIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    posting_date: str
    document_date: str
    description: str = ""
    reference: str = ""
    currency: str = "USD"
    type: str = "MANUAL"
    lines: list[JournalLineIn] = []


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str  # "approve" | "reject"
    comment: str | None = None


class DelegateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: str


class ReverseBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reversal_date: str
    reason: str = ""


def _journal_in_user_scope(j: JournalEntryModel, user: UserModel) -> bool:
    if user.branch_ids:
        line_branches = {ln.branch_id for ln in j.lines if ln.branch_id}
        if j.branch_id:
            line_branches.add(j.branch_id)
        if line_branches and not (line_branches & set(user.branch_ids)):
            return False
    if user.department_ids and "DEPTMGR" in (user.base_roles or []):
        line_depts = {ln.department_id for ln in j.lines if ln.department_id}
        if line_depts and not (line_depts & set(user.department_ids)):
            return False
    return True


async def _build_draft_lines(
    db: AsyncSession,
    company_id: str,
    base_ccy: str,
    header_ccy: str,
    posting_date: str,
    lines_in: list[JournalLineIn],
) -> tuple[list[JournalLineModel], Decimal, Decimal, Decimal]:
    total_dr = Decimal("0")
    total_cr = Decimal("0")
    built: list[JournalLineModel] = []
    for idx, ln in enumerate(lines_in, start=1):
        if not ln.account_id:
            continue
        acc = await db.get(AccountModel, ln.account_id)
        if not acc or acc.company_id != company_id:
            raise AppError(422, "VALIDATION_ERROR", f"Account {ln.account_id} not found.", [{"field": f"lines.{idx - 1}.account_id", "issue": "not_found", "message": "Account not found."}])
        ccy = (ln.currency or header_ccy or base_ccy).upper()
        dr_txn = quantize_money(ln.debit or "0", ccy)
        cr_txn = quantize_money(ln.credit or "0", ccy)
        if dr_txn < Decimal("0") or cr_txn < Decimal("0"):
            raise AppError(422, "VALIDATION_ERROR", "Amounts cannot be negative.", [{"field": f"lines.{idx - 1}.debit", "issue": "negative", "message": "Amounts must be >= 0."}])

        if ccy == base_ccy:
            rate = Decimal("1")
        else:
            r_raw = to_decimal(ln.rate or "0", "rate")
            if r_raw > Decimal("0") and r_raw != Decimal("1"):
                rate = quantize_rate(r_raw)
            else:
                try:
                    rate = await lookup_rate(db, company_id, ccy, base_ccy, posting_date)
                except AppError:
                    rate = Decimal("0")

        dr_base = quantize_money(convert_to_base(dr_txn, rate, base_ccy), base_ccy) if rate > Decimal("0") else dr_txn
        cr_base = quantize_money(convert_to_base(cr_txn, rate, base_ccy), base_ccy) if rate > Decimal("0") else cr_txn
        total_dr += dr_base
        total_cr += cr_base
        built.append(
            JournalLineModel(
                company_id=company_id,
                line_no=len(built) + 1,
                account_id=acc.id,
                description=ln.description or "",
                currency=ccy,
                exchange_rate=rate if rate > Decimal("0") else Decimal("1"),
                debit_txn=dr_txn,
                credit_txn=cr_txn,
                debit_base=dr_base,
                credit_base=cr_base,
                branch_id=ln.branch_id,
                department_id=ln.department_id,
                dimensions=ln.dimensions or {},
            )
        )
    diff = quantize_money(abs(total_dr - total_cr), base_ccy)
    return built, total_dr, total_cr, diff


async def _validate_journal_for_submit_or_post(
    db: AsyncSession,
    ctx: RequestContext,
    journal: JournalEntryModel,
) -> AccountingPeriodModel:
    if ctx.company.status != "ACTIVE":
        raise AppError(409, "COMPANY_NOT_ACTIVE", "Company is not active for posting.")

    is_adj = journal.type == "ADJUSTING"
    period = await assert_period_open_for_posting(db, ctx.company.id, journal.posting_date, ctx.user, is_adjusting=is_adj)
    if not journal.description.strip():
        raise AppError(422, "VALIDATION_ERROR", "Journal description is required.", [{"field": "description", "issue": "required", "message": "Enter description."}])
    if len(journal.lines) < 2:
        raise AppError(422, "VALIDATION_ERROR", "At least two journal lines are required.", [{"field": "lines", "issue": "min_lines", "message": "Enter at least 2 lines."}])

    can_override_ctrl = has_permission(ctx.user.permissions, "coa.control.override")
    accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}

    tot_dr = Decimal("0")
    tot_cr = Decimal("0")
    for i, ln in enumerate(sorted(journal.lines, key=lambda x: x.line_no)):
        acc = accts.get(ln.account_id)
        if not acc:
            raise AppError(422, "VALIDATION_ERROR", "Account not found.")
        if not acc.is_posting:
            raise AppError(
                422,
                "ACCOUNT_NOT_POSTABLE",
                f"Header account {acc.code} cannot be posted to.",
                [{"field": f"lines.{i}.account_id", "issue": "header", "value": acc.code}],
            )
        if not acc.is_active:
            raise AppError(
                422,
                "ACCOUNT_NOT_POSTABLE",
                f"Inactive account {acc.code} cannot be posted to.",
                [{"field": f"lines.{i}.account_id", "issue": "inactive", "value": acc.code}],
            )
        if acc.is_control and journal.type in {"MANUAL", "ADJUSTING"} and not can_override_ctrl:
            raise AppError(
                422,
                "ACCOUNT_NOT_POSTABLE",
                f"Control account {acc.code} cannot be posted to by manual journals (BR-COA-002).",
                [{"field": f"lines.{i}.account_id", "issue": "control_account", "value": acc.code}],
            )

        dr_t = Decimal(str(ln.debit_txn))
        cr_t = Decimal(str(ln.credit_txn))
        if (dr_t <= Decimal("0") and cr_t <= Decimal("0")) or (dr_t > Decimal("0") and cr_t > Decimal("0")):
            raise AppError(422, "VALIDATION_ERROR", f"Line {i + 1} must have either debit > 0 or credit > 0.", [{"field": f"lines.{i}.debit", "issue": "one_sided", "message": "Provide either debit or credit > 0."}])

        if ln.currency != ctx.company.base_currency:
            rate = await lookup_rate(db, ctx.company.id, ln.currency, ctx.company.base_currency, journal.posting_date, ln.exchange_rate if Decimal(str(ln.exchange_rate)) != Decimal("1") else None)
            ln.exchange_rate = rate
            ln.debit_base = convert_to_base(dr_t, rate, ctx.company.base_currency) if dr_t > Decimal("0") else Decimal("0")
            ln.credit_base = convert_to_base(cr_t, rate, ctx.company.base_currency) if cr_t > Decimal("0") else Decimal("0")

        tot_dr += Decimal(str(ln.debit_base))
        tot_cr += Decimal(str(ln.credit_base))

    journal.total_debit_base = tot_dr
    journal.total_credit_base = tot_cr
    journal.difference_base = abs(tot_dr - tot_cr)
    if tot_dr != tot_cr:
        raise AppError(
            422,
            "JOURNAL_UNBALANCED",
            f"Total debits ({fmt_money(tot_dr)}) do not equal total credits ({fmt_money(tot_cr)}).",
            [{"field": "lines", "issue": "difference", "value": fmt_money(journal.difference_base)}],
        )
    return period


@router.get("/journal-entries")
async def list_journals(
    status: str | None = None,
    type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
    amount_min: str | None = None,
    amount_max: str | None = None,
    preparer_id: str | None = None,
    source: str | None = None,
    search: str | None = None,
    sort: str = "-posting_date",
    cursor: str | None = None,
    limit: int = 50,
    ctx: RequestContext = Depends(require_permission("gl.journal.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    rows = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id))).all())
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    period_map = {p.id: p.code for p in (await db.scalars(select(AccountingPeriodModel).where(AccountingPeriodModel.company_id == ctx.company.id))).all()}
    can_sensitive = has_permission(ctx.user.permissions, "coa.sensitive.view")

    statuses = {s.strip().upper() for s in status.split(",") if s.strip()} if status else None
    q = (search or "").strip().lower()
    min_d = to_decimal(amount_min) if amount_min else None
    max_d = to_decimal(amount_max) if amount_max else None

    filtered: list[JournalEntryModel] = []
    for j in rows:
        if not _journal_in_user_scope(j, ctx.user):
            continue
        if not can_sensitive and any(acct_map.get(ln.account_id) and acct_map[ln.account_id].is_sensitive for ln in j.lines):
            continue
        eff_st = "REVERSED" if j.reversed_by_id and j.status == "POSTED" else j.status
        if statuses and eff_st not in statuses and j.status not in statuses:
            continue
        if type and j.type != type.upper():
            continue
        if date_from and j.posting_date < date_from:
            continue
        if date_to and j.posting_date > date_to:
            continue
        if account_id and not any(ln.account_id == account_id for ln in j.lines):
            continue
        if preparer_id and j.preparer_id != preparer_id:
            continue
        if source and (j.source_type or "") != source:
            continue
        if min_d is not None and Decimal(str(j.total_debit_base)) < min_d:
            continue
        if max_d is not None and Decimal(str(j.total_debit_base)) > max_d:
            continue
        if q and q not in f"{j.journal_no or ''} {j.description} {j.reference or ''} {j.preparer_name}".lower():
            continue
        filtered.append(j)

    desc_sort = sort.startswith("-")
    field = sort.lstrip("-")
    if field == "journal_no":
        filtered.sort(key=lambda x: x.journal_no or "", reverse=desc_sort)
    elif field == "total":
        filtered.sort(key=lambda x: Decimal(str(x.total_debit_base)), reverse=desc_sort)
    else:
        filtered.sort(key=lambda x: (x.posting_date, x.journal_no or x.id), reverse=desc_sort)

    items = [await serialize_journal(db, j, acct_map=acct_map, period_map=period_map, summary_only=True) for j in filtered]
    return paginate_items(items, cursor=cursor, limit=limit)


@router.get("/journal-entries/{journal_id}")
async def get_journal(
    journal_id: str,
    ctx: RequestContext = Depends(require_permission("gl.journal.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal entry not found.")
    if not _journal_in_user_scope(j, ctx.user):
        await record_audit_log(db, event_type="journals.scope_denied", entity_type="journal-entries", entity_id=j.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, outcome="DENIED")
        await db.commit()
        raise AppError(404, "NOT_FOUND", "Journal entry not found.")
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    if not has_permission(ctx.user.permissions, "coa.sensitive.view"):
        if any(acct_map.get(ln.account_id) and acct_map[ln.account_id].is_sensitive for ln in j.lines):
            raise AppError(404, "NOT_FOUND", "Journal entry not found.")
    return await serialize_journal(db, j, acct_map=acct_map)


@router.post("/journal-entries", status_code=201)
async def create_journal(
    body: JournalIn,
    ctx: RequestContext = Depends(require_permission("gl.journal.create")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j_type = body.type.upper() if body.type.upper() in {"MANUAL", "ADJUSTING"} else "MANUAL"
    try:
        period = await find_period_for_date(db, ctx.company.id, body.posting_date)
        period_id = period.id
    except AppError:
        period_id = None

    lines, tot_dr, tot_cr, diff = await _build_draft_lines(db, ctx.company.id, ctx.company.base_currency, body.currency, body.posting_date, body.lines)
    br_id = next((ln.branch_id for ln in lines if ln.branch_id), ctx.user.branch_ids[0] if ctx.user.branch_ids else None)

    j = JournalEntryModel(
        id=f"jnl-{uuid.uuid4().hex[:12]}",
        company_id=ctx.company.id,
        branch_id=br_id,
        journal_no=None,
        type=j_type,
        status="DRAFT",
        posting_date=body.posting_date,
        document_date=body.document_date or body.posting_date,
        period_id=period_id,
        description=body.description.strip(),
        reference=body.reference.strip(),
        currency=body.currency.upper(),
        total_debit_base=tot_dr,
        total_credit_base=tot_cr,
        difference_base=diff,
        preparer_id=ctx.user.id,
        preparer_name=ctx.user.full_name,
        approval_steps=[],
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        attachments=[],
        version=1,
        lines=lines,
    )
    db.add(j)
    await db.commit()
    await db.refresh(j)
    return await serialize_journal(db, j)


@router.patch("/journal-entries/{journal_id}")
async def update_journal(
    journal_id: str,
    body: JournalIn,
    request: Request,
    ctx: RequestContext = Depends(require_permission("gl.journal.edit")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    if j.status == "POSTED":
        raise AppError(409, "JOURNAL_POSTED", "Posted journal entries are immutable and cannot be edited (BR-GL-003).")
    if j.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", f"Cannot edit journal in status {j.status}.")
    check_version(request, j.version)

    await db.execute(delete(JournalLineModel).where(JournalLineModel.journal_entry_id == j.id))
    lines, tot_dr, tot_cr, diff = await _build_draft_lines(db, ctx.company.id, ctx.company.base_currency, body.currency, body.posting_date, body.lines)
    try:
        period = await find_period_for_date(db, ctx.company.id, body.posting_date)
        j.period_id = period.id
    except AppError:
        j.period_id = None

    j.posting_date = body.posting_date
    j.document_date = body.document_date or body.posting_date
    j.description = body.description.strip()
    j.reference = body.reference.strip()
    j.currency = body.currency.upper()
    j.type = body.type.upper() if body.type.upper() in {"MANUAL", "ADJUSTING"} else j.type
    j.total_debit_base = tot_dr
    j.total_credit_base = tot_cr
    j.difference_base = diff
    j.status = "DRAFT"
    j.preparer_id = ctx.user.id
    j.preparer_name = ctx.user.full_name
    j.lines = lines
    j.version += 1
    j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "EDITED", "comment": None}]
    await db.commit()
    await db.refresh(j)
    return await serialize_journal(db, j)


@router.delete("/journal-entries/{journal_id}", status_code=204)
async def delete_journal(
    journal_id: str,
    ctx: RequestContext = Depends(require_permission("gl.journal.delete")),
    db: AsyncSession = Depends(get_db),
) -> Response:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    if j.status == "POSTED":
        raise AppError(409, "JOURNAL_POSTED", "Posted journals cannot be deleted.")
    if j.status != "DRAFT":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only draft journals can be deleted.")
    await db.delete(j)
    await db.commit()
    return Response(status_code=204)


@router.post("/journal-entries/{journal_id}/submit")
async def submit_journal(
    journal_id: str,
    ctx: RequestContext = Depends(require_permission("gl.journal.submit")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    if j.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", f"Cannot submit journal in status {j.status}.")

    period = await _validate_journal_for_submit_or_post(db, ctx, j)
    j.period_id = period.id
    roles = await journal_approval_roles(db, ctx.company.id, Decimal(str(j.total_debit_base)))
    j.approval_steps = [{"step": idx, "role": r, "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None} for idx, r in enumerate(roles, start=1)]
    j.status = "SUBMITTED"
    j.version += 1
    j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "SUBMITTED", "comment": None}]
    await record_audit_log(db, event_type="journal-entries.submit", entity_type="journal-entries", entity_id=j.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)
    await db.commit()
    return await serialize_journal(db, j)


@router.post("/journal-entries/{journal_id}/recall")
async def recall_journal(
    journal_id: str,
    ctx: RequestContext = Depends(require_permission("gl.journal.submit", "gl.journal.edit")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    if j.status != "SUBMITTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only submitted journals can be recalled.")
    j.status = "DRAFT"
    j.approval_steps = []
    j.version += 1
    j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "RECALLED", "comment": None}]
    await db.commit()
    return await serialize_journal(db, j)


@router.post("/journal-entries/{journal_id}/cancel")
async def cancel_journal(
    journal_id: str,
    ctx: RequestContext = Depends(require_permission("gl.journal.edit", "gl.journal.create")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    if j.status == "POSTED":
        raise AppError(409, "JOURNAL_POSTED", "Posted journals must be reversed, not cancelled.")
    j.status = "CANCELLED"
    j.version += 1
    j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CANCELLED", "comment": None}]
    await db.commit()
    return await serialize_journal(db, j)


@router.post("/journal-entries/{journal_id}/delegate")
async def delegate_journal_approval(
    journal_id: str,
    body: DelegateBody,
    ctx: RequestContext = Depends(require_permission("gl.journal.approve")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    target = await db.get(UserModel, body.user_id)
    if not target or target.status != "ACTIVE":
        raise AppError(422, "VALIDATION_ERROR", "Delegate user not found or inactive.")
    if target.id == j.preparer_id and not ctx.company.reduced_sod:
        raise AppError(403, "SOD_VIOLATION", "Cannot delegate approval to the preparer of this journal (AT-WFL-02).")
    j.delegated_to_id = target.id
    j.delegated_to_name = target.full_name
    j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "DELEGATED", "comment": target.full_name}]
    await db.commit()
    return await serialize_journal(db, j)


@router.post("/journal-entries/{journal_id}/approve")
async def decide_journal(
    journal_id: str,
    body: DecisionBody,
    request: Request,
    ctx: RequestContext = Depends(require_permission("gl.journal.approve")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        j = await db.scalar(select(JournalEntryModel).where(JournalEntryModel.id == journal_id).with_for_update())
        if not j or j.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Journal not found.")
        if j.status != "SUBMITTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", f"Journal is in status {j.status}, not SUBMITTED.")

        self_acted = check_sod_and_limit(
            actor=ctx.user,
            preparer_id=j.preparer_id,
            amount_base=Decimal(str(j.total_debit_base)),
            reduced_sod=ctx.company.reduced_sod,
        )

        steps = list(j.approval_steps or [])
        pending_idx = next((idx for idx, s in enumerate(steps) if s.get("status") == "PENDING"), None)
        if pending_idx is None:
            raise AppError(409, "INVALID_STATE_TRANSITION", "No pending approval step.")

        step = dict(steps[pending_idx])
        req_role = step.get("role")
        user_roles = set(ctx.user.base_roles or [])
        # Allow FINMGR step by users holding gl.journal.approve within limit (SRS §4.2 / D-P2-02) unless OWNER step
        if req_role == "OWNER" and "OWNER" not in user_roles:
            raise AppError(403, "FORBIDDEN", "This approval step requires Business Owner authority.")

        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "A comment is required when rejecting.", [{"field": "comment", "issue": "required", "message": "Enter rejection comment."}])
            step.update({"status": "REJECTED", "approver_name": ctx.user.full_name, "acted_at": _now_iso(), "comment": body.comment.strip()})
            steps[pending_idx] = step
            j.approval_steps = steps
            j.status = "REJECTED"
            j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "REJECTED", "comment": body.comment.strip()}]
        else:
            step.update({"status": "APPROVED", "approver_name": ctx.user.full_name, "acted_at": _now_iso(), "comment": (body.comment or "").strip() or None})
            steps[pending_idx] = step
            j.approval_steps = steps
            if self_acted:
                j.self_approved = True
            if all(s.get("status") == "APPROVED" for s in steps):
                j.status = "APPROVED"
            j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "APPROVED", "comment": (body.comment or "").strip() or None}]

        j.version += 1
        await record_audit_log(db, event_type=f"journal-entries.{body.action}", entity_type="journal-entries", entity_id=j.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.comment)
        return 200, await serialize_journal(db, j)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/journal-entries/{journal_id}/post")
async def post_journal(
    journal_id: str,
    request: Request,
    ctx: RequestContext = Depends(require_permission("gl.journal.post")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        j = await db.scalar(select(JournalEntryModel).where(JournalEntryModel.id == journal_id).with_for_update())
        if not j or j.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Journal not found.")
        if j.status == "POSTED":
            raise AppError(409, "ALREADY_POSTED", f"Journal {j.journal_no} is already posted.")
        if j.status != "APPROVED":
            raise AppError(409, "INVALID_STATE_TRANSITION", f"Journal must be APPROVED before posting (current: {j.status}).")

        self_acted = check_sod_and_limit(
            actor=ctx.user,
            preparer_id=j.preparer_id,
            amount_base=Decimal(str(j.total_debit_base)),
            reduced_sod=ctx.company.reduced_sod,
        )
        period = await _validate_journal_for_submit_or_post(db, ctx, j)
        j_no = await next_document_number(db, ctx.company.id, "journal", j.posting_date)
        now = datetime.now(timezone.utc)

        j.journal_no = j_no
        j.status = "POSTED"
        j.period_id = period.id
        j.posted_in_reopened = period.status == "REOPENED"
        if self_acted:
            j.self_approved = True
        j.posted_by_id = ctx.user.id
        j.posted_at = now
        j.version += 1
        j.history = [*(j.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": now.isoformat(), "user_name": ctx.user.full_name, "action": "POSTED", "comment": j_no}]

        # AT-AUD-01: Audit record with user, timestamp, journal ID, status Approved -> Posted and journal_no
        await record_audit_log(
            db,
            event_type="journal-entries.post",
            entity_type="journal-entries",
            entity_id=j.id,
            user_id=ctx.user.id,
            user_name=ctx.user.full_name,
            company_id=ctx.company.id,
            branch_id=j.branch_id,
            changes=[
                {"field": "status", "before": "APPROVED", "after": "POSTED"},
                {"field": "journal_no", "before": None, "after": j_no},
            ],
        )
        return 200, await serialize_journal(db, j)

    st, payload = await run_idempotent(db, ctx, request, {"journal_id": journal_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/journal-entries/{journal_id}/reverse", status_code=201)
async def reverse_journal(
    journal_id: str,
    body: ReverseBody,
    request: Request,
    ctx: RequestContext = Depends(require_permission("gl.journal.reverse")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        if not body.reason.strip():
            raise AppError(422, "REASON_REQUIRED", "A reason is required to reverse a posted journal (AT-AUD-03).", [{"field": "reason", "issue": "required", "message": "Enter reversal reason."}])
        orig = await db.scalar(select(JournalEntryModel).where(JournalEntryModel.id == journal_id).with_for_update())
        if not orig or orig.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Journal not found.")
        if orig.status != "POSTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Only POSTED journals can be reversed.")
        if orig.reversed_by_id:
            raise AppError(409, "INVALID_STATE_TRANSITION", f"Journal {orig.journal_no} has already been reversed.")
        if orig.type not in {"MANUAL", "ADJUSTING"}:
            raise AppError(409, "INVALID_STATE_TRANSITION", "System and opening journals must be reversed from their source document.")

        lines_spec = [
            {
                "account_id": ln.account_id,
                "description": f"Reversal of {orig.journal_no}: {ln.description}",
                "currency": ln.currency,
                "rate": ln.exchange_rate,
                "debit": fmt_money(ln.credit_txn, ln.currency),
                "credit": fmt_money(ln.debit_txn, ln.currency),
                "debit_base": Decimal(str(ln.credit_base)),
                "credit_base": Decimal(str(ln.debit_base)),
                "branch_id": ln.branch_id,
                "department_id": ln.department_id,
                "dimensions": ln.dimensions,
            }
            for ln in sorted(orig.lines, key=lambda x: x.line_no)
        ]

        rev = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=body.reversal_date,
            document_date=body.reversal_date,
            description=f"Reversal of {orig.journal_no} — {body.reason.strip()}",
            reference=orig.journal_no or orig.id,
            currency=orig.currency,
            lines_spec=lines_spec,
            source_type="REVERSAL",
            source_id=orig.id,
            source_no=orig.journal_no or orig.id,
            journal_type="REVERSAL",
            branch_id=orig.branch_id,
            is_adjusting=(orig.type == "ADJUSTING"),
        )
        rev.reverses_id = orig.id
        rev.reverses_no = orig.journal_no
        orig.reversed_by_id = rev.id
        orig.reversed_by_no = rev.journal_no
        orig.history = [*(orig.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "REVERSED", "comment": body.reason.strip()}]

        await record_audit_log(
            db,
            event_type="journal-entries.reverse",
            entity_type="journal-entries",
            entity_id=orig.id,
            user_id=ctx.user.id,
            user_name=ctx.user.full_name,
            company_id=ctx.company.id,
            reason=body.reason.strip(),
            changes=[{"field": "reversed_by", "before": None, "after": rev.journal_no}],
        )
        return 201, await serialize_journal(db, rev)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/journal-entries/{journal_id}/attachments")
async def upload_journal_attachment(
    journal_id: str,
    file: UploadFile = File(...),
    ctx: RequestContext = Depends(require_permission("gl.journal.edit", "gl.journal.create")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    data = await file.read()
    ctype, sha = validate_attachment_upload(file.filename or "", data)

    att_id = f"att-{uuid.uuid4().hex[:12]}"
    obj_key = f"journals/{j.id}/{att_id}_{file.filename}"
    await put_bytes(obj_key, data, ctype)

    att_model = AttachmentModel(
        id=att_id,
        company_id=ctx.company.id,
        entity_type="journal-entries",
        entity_id=j.id,
        file_name=file.filename or "attachment",
        content_type=ctype,
        size=len(data),
        object_key=obj_key,
        sha256=sha,
        uploaded_by=ctx.user.full_name,
    )
    db.add(att_model)

    att_dto = {
        "id": att_id,
        "file_name": att_model.file_name,
        "content_type": ctype,
        "size": len(data),
        "uploaded_at": _now_iso(),
        "uploaded_by": ctx.user.full_name,
        "url": f"/api/v1/attachments/{att_id}/download",
    }
    j.attachments = [*(j.attachments or []), att_dto]
    await db.commit()
    return await serialize_journal(db, j)


@router.delete("/journal-entries/{journal_id}/attachments/{attachment_id}")
async def remove_journal_attachment(
    journal_id: str,
    attachment_id: str,
    ctx: RequestContext = Depends(require_permission("gl.journal.edit")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    j = await db.get(JournalEntryModel, journal_id)
    if not j or j.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Journal not found.")
    if j.status == "POSTED":
        raise AppError(409, "JOURNAL_POSTED", "Cannot delete attachments from a posted journal.")
    j.attachments = [a for a in (j.attachments or []) if a.get("id") != attachment_id]
    await db.commit()
    return await serialize_journal(db, j)


# --- Unified Approvals Inbox (`SCR-05`, `SCR-26`) & Approvers Lookup ---

@router.get("/users/approvers")
async def list_approvers(
    permission: str = "gl.journal.approve",
    ctx: RequestContext = Depends(require_permission("gl.journal.view", "wfl.approval.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    users = list((await db.scalars(select(UserModel).where(UserModel.status == "ACTIVE"))).all())
    items = [
        {"id": u.id, "full_name": u.full_name, "full_name_km": u.full_name_km or u.full_name, "roles": u.base_roles or u.assigned_roles}
        for u in users
        if has_permission(u.permissions, permission) and (not u.company_ids or ctx.company.id in u.company_ids)
    ]
    return paginate_items(items, limit=200)


@router.get("/approvals")
async def approvals_inbox(
    cursor: str | None = None,
    limit: int = 50,
    ctx: RequestContext = Depends(require_permission("wfl.approval.view", "gl.journal.approve")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    u = ctx.user
    perms = u.permissions
    cid = ctx.company.id
    items: list[dict[str, Any]] = []

    def next_step(steps: list[dict]) -> tuple[int, str]:
        for s in steps or []:
            if s.get("status") == "PENDING":
                return int(s.get("step", 1)), str(s.get("role", "FINMGR"))
        return 1, "FINMGR"

    # 1. Journals
    if has_permission(perms, "gl.journal.approve"):
        jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == cid, JournalEntryModel.status == "SUBMITTED"))).all())
        for j in jnls:
            st_no, st_role = next_step(j.approval_steps)
            if st_role == "OWNER" and "OWNER" not in (u.base_roles or []):
                continue
            items.append({"id": f"apr-jnl-{j.id}", "document_type": "JOURNAL", "document_id": j.id, "number": j.reference or j.id, "date": j.posting_date, "description": j.description, "total": fmt_money(j.total_debit_base), "currency": j.currency, "preparer_id": j.preparer_id, "preparer_name": j.preparer_name, "submitted_at": j.created_at.isoformat(), "step": st_no, "step_role": st_role})

    # 2. Expenses
    if has_permission(perms, "exp.approve"):
        exps = list((await db.scalars(select(ExpenseModel).where(ExpenseModel.company_id == cid, ExpenseModel.status == "SUBMITTED"))).all())
        for e in exps:
            st_no, st_role = next_step(e.approval_steps)
            items.append({"id": f"apr-exp-{e.id}", "document_type": "EXPENSE", "document_id": e.id, "number": e.number or e.id, "date": e.date, "description": e.description, "total": fmt_money(e.total, e.currency), "currency": e.currency, "preparer_id": e.preparer_id, "preparer_name": e.preparer_name, "submitted_at": _now_iso(), "step": st_no, "step_role": st_role})

    # 3. AR & AP Invoices
    invs = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == cid, InvoiceModel.status == "SUBMITTED"))).all())
    for inv in invs:
        if inv.side == "AR" and not has_permission(perms, "ar.invoice.approve"):
            continue
        if inv.side == "AP" and not has_permission(perms, "ap.invoice.approve"):
            continue
        st_no, st_role = next_step(inv.approval_steps)
        items.append({"id": f"apr-inv-{inv.id}", "document_type": "AR_INVOICE" if inv.side == "AR" else "AP_INVOICE", "document_id": inv.id, "number": inv.supplier_invoice_no or inv.id, "date": inv.date, "description": inv.party_name, "total": fmt_money(inv.total, inv.currency), "currency": inv.currency, "preparer_id": inv.preparer_id, "preparer_name": inv.preparer_name, "submitted_at": inv.created_at.isoformat(), "step": st_no, "step_role": st_role})

    # 4. Credit Notes
    if has_permission(perms, "ar.credit_note.approve"):
        cns = list((await db.scalars(select(CreditNoteModel).where(CreditNoteModel.company_id == cid, CreditNoteModel.status == "SUBMITTED"))).all())
        for cn in cns:
            st_no, st_role = next_step(cn.approval_steps)
            items.append({"id": f"apr-cn-{cn.id}", "document_type": "CREDIT_NOTE", "document_id": cn.id, "number": cn.invoice_no, "date": cn.date, "description": cn.reason, "total": fmt_money(cn.total, cn.currency), "currency": cn.currency, "preparer_id": cn.preparer_id, "preparer_name": cn.preparer_name, "submitted_at": _now_iso(), "step": st_no, "step_role": st_role})

    # 5. Supplier Payments & Bank Changes
    if has_permission(perms, "ap.payment.approve"):
        pmts = list((await db.scalars(select(PartyPaymentModel).where(PartyPaymentModel.company_id == cid, PartyPaymentModel.side == "AP", PartyPaymentModel.status == "SUBMITTED"))).all())
        for p in pmts:
            st_no, st_role = next_step(p.approval_steps)
            items.append({"id": f"apr-spv-{p.id}", "document_type": "SUPPLIER_PAYMENT", "document_id": p.id, "number": p.reference or p.id, "date": p.date, "description": p.party_name, "total": fmt_money(p.amount, p.currency), "currency": p.currency, "preparer_id": p.preparer_id, "preparer_name": p.preparer_name, "submitted_at": _now_iso(), "step": st_no, "step_role": st_role})

    if has_permission(perms, "ap.supplier.approve"):
        sups = list((await db.scalars(select(PartyModel).where(PartyModel.company_id == cid, PartyModel.kind == "SUPPLIER"))).all())
        for s in sups:
            if s.bank and s.bank.get("pending"):
                pend = s.bank["pending"]
                items.append({"id": f"apr-sbank-{s.id}", "document_type": "SUPPLIER_BANK", "document_id": s.id, "number": s.code, "date": pend.get("requested_at", "")[:10], "description": f"{s.name} bank details", "total": "0.00", "currency": "USD", "preparer_id": "", "preparer_name": pend.get("requested_by", ""), "submitted_at": pend.get("requested_at", _now_iso()), "step": 1, "step_role": "FINMGR"})

    # 6. Depreciation Runs & Asset Disposals
    if has_permission(perms, "fa.approve"):
        runs = list((await db.scalars(select(DepreciationRunModel).where(DepreciationRunModel.company_id == cid, DepreciationRunModel.status == "DRAFT"))).all())
        for dr in runs:
            items.append({"id": f"apr-dr-{dr.id}", "document_type": "DEPRECIATION_RUN", "document_id": dr.id, "number": dr.period_code, "date": dr.date, "description": f"Depreciation {dr.period_code}", "total": fmt_money(dr.total), "currency": "USD", "preparer_id": dr.preparer_id, "preparer_name": dr.preparer_name, "submitted_at": _now_iso(), "step": 1, "step_role": "FINMGR"})
        assets = list((await db.scalars(select(FixedAssetModel).where(FixedAssetModel.company_id == cid, FixedAssetModel.status == "DISPOSAL_PENDING"))).all())
        for fa in assets:
            disp = fa.disposal or {}
            items.append({"id": f"apr-disp-{fa.id}", "document_type": "ASSET_DISPOSAL", "document_id": fa.id, "number": fa.tag, "date": disp.get("date", ""), "description": f"Dispose {fa.name}", "total": str(disp.get("proceeds", "0.00")), "currency": "USD", "preparer_id": disp.get("requested_by_id", ""), "preparer_name": disp.get("requested_by", ""), "submitted_at": disp.get("requested_at", _now_iso()), "step": 1, "step_role": "FINMGR"})

    # 7. Budgets
    if has_permission(perms, "bud.approve"):
        buds = list((await db.scalars(select(BudgetModel).where(BudgetModel.company_id == cid, BudgetModel.status == "SUBMITTED"))).all())
        for b in buds:
            items.append({"id": f"apr-bud-{b.id}", "document_type": "BUDGET", "document_id": b.id, "number": f"v{b.version_no}", "date": "2027-01-01", "description": b.name, "total": "0.00", "currency": "USD", "preparer_id": b.preparer_id, "preparer_name": b.preparer_name, "submitted_at": _now_iso(), "step": 1, "step_role": "FINMGR"})

    # 8. Admin & Settings Pending Approvals
    if has_permission(perms, "roles.approve"):
        for usr in (await db.scalars(select(UserModel))).all():
            if usr.pending_access:
                pa = usr.pending_access
                items.append({"id": f"apr-acc-{usr.id}", "document_type": "USER_ACCESS", "document_id": usr.id, "number": usr.username, "date": pa.get("requested_at", "")[:10], "description": f"{usr.full_name}: {', '.join(pa.get('roles', []))}", "total": str(pa.get("approval_limit") or "0"), "currency": "USD", "preparer_id": pa.get("requested_by_id", ""), "preparer_name": pa.get("requested_by", ""), "submitted_at": pa.get("requested_at", _now_iso()), "step": 1, "step_role": "OWNER"})
        for r in (await db.scalars(select(RoleModel))).all():
            if r.pending:
                rp = r.pending
                items.append({"id": f"apr-role-{r.code}", "document_type": "ROLE_CHANGE", "document_id": r.code, "number": r.code, "date": rp.get("requested_at", "")[:10], "description": f"Role {r.name} permission update", "total": "0", "currency": "USD", "preparer_id": rp.get("requested_by_id", ""), "preparer_name": rp.get("requested_by", ""), "submitted_at": rp.get("requested_at", _now_iso()), "step": 1, "step_role": "OWNER"})

    if has_permission(perms, "cfg.approve"):
        for s in (await db.scalars(select(CompanySettingModel).where(CompanySettingModel.company_id == cid))).all():
            if s.pending:
                sp = s.pending
                items.append({"id": f"apr-cfg-{s.group_id}", "document_type": "SETTING_CHANGE", "document_id": s.group_id, "number": s.group_id, "date": sp.get("requested_at", "")[:10], "description": f"{', '.join(sp.get('fields', []))}: {sp.get('reason', '')}", "total": "0", "currency": "USD", "preparer_id": sp.get("requested_by_id", ""), "preparer_name": sp.get("requested_by", ""), "submitted_at": sp.get("requested_at", _now_iso()), "step": 1, "step_role": "OWNER"})

    return paginate_items(items, cursor=cursor, limit=limit)
