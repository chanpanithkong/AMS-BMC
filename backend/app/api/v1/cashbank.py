"""Cash & Bank Accounts, Cash/Bankbooks, Cash Transactions, Statement Import, Bank Reconciliation & Expenses (`SCR-13`, `SCR-21`, `SCR-27`)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.decimal_math import convert_to_base, fmt_money, fmt_rate, quantize_money, split_allocations, to_decimal
from app.core.deps import RequestContext, check_version, paginate_items, require_permission, run_idempotent
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, AttachmentModel, JournalEntryModel
from app.models.operations import (
    BankReconciliationModel,
    BankStatementImportModel,
    BankStatementLineModel,
    BudgetModel,
    CashBankAccountModel,
    CashTransactionModel,
    ExpenseCategoryModel,
    ExpenseModel,
)
from app.services.audit_service import record_audit_log
from app.services.posting_service import (
    assert_period_open_for_posting,
    check_sod_and_limit,
    create_and_post_system_journal,
    lookup_rate,
)
from app.services.sequence_service import next_document_number
from app.services.storage_service import put_bytes, validate_attachment_upload

router = APIRouter(tags=["Cash, Bank & Expenses"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mask_account_no(num: str | None, unmask: bool) -> str | None:
    if not num:
        return None
    if unmask:
        return num
    return f"•••• {num[-4:]}" if len(num) >= 4 else "••••"


async def _cb_balances(db: AsyncSession, company_id: str, as_of: str | None = None) -> dict[str, tuple[Decimal, Decimal]]:
    """Compute `(txn_balance, base_balance)` per `CashBankAccountModel.gl_account_id` from posted journals."""
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == company_id, JournalEntryModel.status == "POSTED"))).all())
    res: dict[str, tuple[Decimal, Decimal]] = {}
    for j in jnls:
        if as_of and j.posting_date > as_of:
            continue
        for ln in j.lines:
            cur_t, cur_b = res.get(ln.account_id, (Decimal("0"), Decimal("0")))
            res[ln.account_id] = (
                cur_t + Decimal(str(ln.debit_txn)) - Decimal(str(ln.credit_txn)),
                cur_b + Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base)),
            )
    return res


async def _serialize_cb_account(
    db: AsyncSession,
    cb: CashBankAccountModel,
    unmask: bool,
    bals: dict[str, tuple[Decimal, Decimal]],
) -> dict[str, Any]:
    bal_t, bal_b = bals.get(cb.gl_account_id, (Decimal("0"), Decimal("0")))
    last_rec = None
    if cb.kind == "BANK":
        rec = await db.scalar(
            select(BankReconciliationModel)
            .where(BankReconciliationModel.bank_account_id == cb.id, BankReconciliationModel.status == "COMPLETED")
            .order_by(BankReconciliationModel.statement_date.desc())
            .limit(1)
        )
        last_rec = rec.statement_date if rec else None
    return {
        "id": cb.id,
        "kind": cb.kind,
        "code": cb.code,
        "name": cb.name,
        "name_km": cb.name_km or cb.name,
        "bank_name": cb.bank_name,
        "account_number": _mask_account_no(cb.account_number, unmask),
        "currency": cb.currency,
        "gl_account_id": cb.gl_account_id,
        "gl_account_code": cb.gl_account_code,
        "branch_id": cb.branch_id or "br-pp",
        "custodian_name": cb.custodian,
        "min_balance": fmt_money(cb.min_balance or Decimal("0"), cb.currency),
        "allow_negative": cb.kind == "BANK",
        "status": "ACTIVE" if cb.is_active else "INACTIVE",
        "balance": fmt_money(bal_t, cb.currency),
        "balance_base": fmt_money(bal_b, "USD"),
        "last_reconciled": last_rec,
    }


@router.get("/bank-accounts")
async def list_bank_accounts(ctx: RequestContext = Depends(require_permission("cb.bank.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(CashBankAccountModel).where(CashBankAccountModel.company_id == ctx.company.id, CashBankAccountModel.kind == "BANK"))).all())
    unmask = has_permission(ctx.user.permissions, "cb.bank.unmask")
    bals = await _cb_balances(db, ctx.company.id)
    items = [await _serialize_cb_account(db, r, unmask, bals) for r in rows]
    return paginate_items(items, limit=200)


@router.get("/cash-accounts")
async def list_cash_accounts(ctx: RequestContext = Depends(require_permission("cb.cash.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(CashBankAccountModel).where(CashBankAccountModel.company_id == ctx.company.id, CashBankAccountModel.kind == "CASH"))).all())
    if "CASHIER" in (ctx.user.base_roles or []) and ctx.user.cash_account_ids:
        rows = [r for r in rows if r.id in ctx.user.cash_account_ids]
    bals = await _cb_balances(db, ctx.company.id)
    items = [await _serialize_cb_account(db, r, True, bals) for r in rows]
    return paginate_items(items, limit=200)


async def _get_cb_checked(db: AsyncSession, ctx: RequestContext, kind: str, account_id: str) -> CashBankAccountModel:
    cb = await db.get(CashBankAccountModel, account_id)
    if not cb or cb.company_id != ctx.company.id or cb.kind != kind:
        raise AppError(404, "NOT_FOUND", "Account not found.")
    if kind == "CASH" and "CASHIER" in (ctx.user.base_roles or []) and ctx.user.cash_account_ids and cb.id not in ctx.user.cash_account_ids:
        raise AppError(404, "NOT_FOUND", "Cash account not in your custody.")
    return cb


@router.get("/bank-accounts/{account_id}")
async def get_bank_account(account_id: str, ctx: RequestContext = Depends(require_permission("cb.bank.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "BANK", account_id)
    bals = await _cb_balances(db, ctx.company.id)
    return await _serialize_cb_account(db, cb, has_permission(ctx.user.permissions, "cb.bank.unmask"), bals)


@router.get("/cash-accounts/{account_id}")
async def get_cash_account(account_id: str, ctx: RequestContext = Depends(require_permission("cb.cash.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "CASH", account_id)
    bals = await _cb_balances(db, ctx.company.id)
    return await _serialize_cb_account(db, cb, True, bals)


async def _account_book(db: AsyncSession, ctx: RequestContext, cb: CashBankAccountModel, date_from: str, date_to: str) -> dict[str, Any]:
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED"))).all())
    jnls.sort(key=lambda j: (j.posting_date, j.journal_no or "", j.id))

    op_t = op_b = rec_t = pay_t = Decimal("0")
    run_t = run_b = Decimal("0")
    lines_out = []

    for j in jnls:
        if j.posting_date > date_to:
            continue
        for ln in j.lines:
            if ln.account_id != cb.gl_account_id:
                continue
            dr_t, cr_t = Decimal(str(ln.debit_txn)), Decimal(str(ln.credit_txn))
            dr_b, cr_b = Decimal(str(ln.debit_base)), Decimal(str(ln.credit_base))
            if j.posting_date < date_from:
                op_t += dr_t - cr_t
                op_b += dr_b - cr_b
                run_t, run_b = op_t, op_b
            else:
                if not lines_out:
                    run_t, run_b = op_t, op_b
                rec_t += dr_t
                pay_t += cr_t
                run_t += dr_t - cr_t
                run_b += dr_b - cr_b
                lines_out.append(
                    {
                        "id": f"{j.id}-{ln.line_no}",
                        "date": j.posting_date,
                        "journal_id": j.id,
                        "journal_no": j.journal_no or j.id,
                        "source": j.source_type or j.type,
                        "reference": j.reference or j.source_no or "",
                        "description": ln.description or j.description,
                        "receipt": fmt_money(dr_t, cb.currency),
                        "payment": fmt_money(cr_t, cb.currency),
                        "balance": fmt_money(run_t, cb.currency),
                        "balance_base": fmt_money(run_b, "USD"),
                    }
                )

    bals = await _cb_balances(db, ctx.company.id)
    return {
        "account": await _serialize_cb_account(db, cb, has_permission(ctx.user.permissions, "cb.bank.unmask"), bals),
        "date_from": date_from,
        "date_to": date_to,
        "opening": fmt_money(op_t, cb.currency),
        "opening_base": fmt_money(op_b, "USD"),
        "lines": lines_out,
        "total_receipts": fmt_money(rec_t, cb.currency),
        "total_payments": fmt_money(pay_t, cb.currency),
        "closing": fmt_money(op_t + rec_t - pay_t, cb.currency),
        "closing_base": fmt_money(run_b if lines_out else op_b, "USD"),
    }


@router.get("/bank-accounts/{account_id}/book")
async def get_bankbook(account_id: str, date_from: str = "2027-01-01", date_to: str = "2027-12-31", ctx: RequestContext = Depends(require_permission("cb.bank.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "BANK", account_id)
    return await _account_book(db, ctx, cb, date_from, date_to)


@router.get("/cash-accounts/{account_id}/book")
async def get_cashbook(account_id: str, date_from: str = "2027-01-01", date_to: str = "2027-12-31", ctx: RequestContext = Depends(require_permission("cb.cash.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "CASH", account_id)
    return await _account_book(db, ctx, cb, date_from, date_to)


# --- Cash & Bank Transactions (`SCR-27`, `BR-CB-003..004`, `AT-CB-04`) ---

class CashLineIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account_id: str
    description: str = ""
    amount: str = "0"
    department_id: str | None = None
    branch_id: str | None = None


class CashTxnIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: str
    date: str
    account_id: str
    to_account_id: str | None = None
    amount: str
    to_amount: str | None = None
    reference: str = ""
    description: str = ""
    payee: str = ""
    lines: list[CashLineIn] = []


def _serialize_cash_txn(tx: CashTransactionModel, acct_map: dict[str, AccountModel]) -> dict[str, Any]:
    lines_out = []
    for ln in tx.lines or []:
        acc = acct_map.get(ln.get("account_id", ""))
        lines_out.append(
            {
                "account_id": ln.get("account_id", ""),
                "account_code": acc.code if acc else "",
                "account_name": acc.name if acc else "",
                "account_name_km": acc.name_km if acc else "",
                "description": ln.get("description", ""),
                "amount": str(ln.get("amount", "0.00")),
                "department_id": ln.get("department_id"),
                "branch_id": ln.get("branch_id"),
            }
        )
    posted_ev = next((h for h in reversed(tx.history or []) if h.get("action") == "POSTED"), None)
    return {
        "id": tx.id,
        "number": tx.number,
        "type": "CHARGE" if tx.type == "BANK_CHARGE" else tx.type,
        "status": tx.status,
        "date": tx.date,
        "account_id": tx.account_id,
        "to_account_id": tx.to_account_id,
        "currency": tx.currency,
        "amount": fmt_money(tx.amount, tx.currency),
        "to_amount": fmt_money(tx.to_amount, "USD") if tx.to_amount is not None else None,
        "rate": "1" if tx.currency == "USD" else fmt_rate(tx.exchange_rate),
        "reference": tx.reference,
        "description": tx.description,
        "payee": tx.payee_payer,
        "lines": lines_out,
        "journal_id": tx.journal_id,
        "journal_no": tx.journal_no,
        "expense_id": None,
        "preparer_id": tx.preparer_id,
        "preparer_name": tx.preparer_name,
        "posted_by": posted_ev.get("user_name") if posted_ev else None,
        "posted_at": posted_ev.get("at") if posted_ev else None,
        "history": tx.history or [],
        "attachments": [],
        "version": tx.version,
    }


@router.get("/cash-transactions")
async def list_cash_transactions(
    type: str | None = None,
    status: str | None = None,
    account_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    ctx: RequestContext = Depends(require_permission("cb.cash.view", "cb.bank.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    rows = list((await db.scalars(select(CashTransactionModel).where(CashTransactionModel.company_id == ctx.company.id).order_by(CashTransactionModel.date.desc()))).all())
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    q = (search or "").strip().lower()
    out = []
    for r in rows:
        if "CASHIER" in (ctx.user.base_roles or []) and ctx.user.cash_account_ids and r.account_id not in ctx.user.cash_account_ids:
            continue
        if type and r.type != type.upper():
            continue
        if status and r.status != status.upper():
            continue
        if account_id and r.account_id != account_id and r.to_account_id != account_id:
            continue
        if date_from and r.date < date_from:
            continue
        if date_to and r.date > date_to:
            continue
        if q and q not in f"{r.number or ''} {r.description} {r.payee_payer} {r.reference}".lower():
            continue
        out.append(_serialize_cash_txn(r, acct_map))
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/cash-transactions/{tx_id}")
async def get_cash_transaction(tx_id: str, ctx: RequestContext = Depends(require_permission("cb.cash.view", "cb.bank.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tx = await db.get(CashTransactionModel, tx_id)
    if not tx or tx.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Cash transaction not found.")
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_cash_txn(tx, acct_map)


@router.post("/cash-transactions", status_code=201)
async def create_cash_transaction(body: CashTxnIn, ctx: RequestContext = Depends(require_permission("cb.cash.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cb = await db.get(CashBankAccountModel, body.account_id)
    if not cb or cb.company_id != ctx.company.id:
        raise AppError(422, "VALIDATION_ERROR", "Source cash/bank account not found.")
    amt = quantize_money(body.amount, cb.currency)
    rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, body.date) if cb.currency != ctx.company.base_currency else Decimal("1")
    to_amt = quantize_money(body.to_amount, "USD") if body.to_amount else None

    tx = CashTransactionModel(
        id=f"ctx-{uuid.uuid4().hex[:12]}",
        company_id=ctx.company.id,
        type=body.type.upper(),
        status="DRAFT",
        date=body.date,
        account_id=cb.id,
        to_account_id=body.to_account_id,
        currency=cb.currency,
        exchange_rate=rate,
        amount=amt,
        to_amount=to_amt,
        amount_base=convert_to_base(amt, rate, ctx.company.base_currency),
        payee_payer=body.payee.strip(),
        reference=body.reference.strip(),
        description=body.description.strip(),
        lines=[ln.model_dump() for ln in body.lines],
        preparer_id=ctx.user.id,
        preparer_name=ctx.user.full_name,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(tx)
    await db.commit()
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_cash_txn(tx, acct_map)


@router.patch("/cash-transactions/{tx_id}")
async def update_cash_transaction(tx_id: str, body: CashTxnIn, request: Request, ctx: RequestContext = Depends(require_permission("cb.cash.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tx = await db.get(CashTransactionModel, tx_id)
    if not tx or tx.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Cash transaction not found.")
    if tx.status != "DRAFT":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only draft cash transactions can be edited.")
    check_version(request, tx.version)
    cb = await db.get(CashBankAccountModel, body.account_id)
    if not cb:
        raise AppError(422, "VALIDATION_ERROR", "Account not found.")
    tx.type = body.type.upper()
    tx.date = body.date
    tx.account_id = cb.id
    tx.to_account_id = body.to_account_id
    tx.currency = cb.currency
    tx.amount = quantize_money(body.amount, cb.currency)
    tx.to_amount = quantize_money(body.to_amount, "USD") if body.to_amount else None
    tx.payee_payer = body.payee.strip()
    tx.reference = body.reference.strip()
    tx.description = body.description.strip()
    tx.lines = [ln.model_dump() for ln in body.lines]
    tx.version += 1
    await db.commit()
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_cash_txn(tx, acct_map)


@router.post("/cash-transactions/{tx_id}/submit")
async def submit_cash_transaction(tx_id: str, ctx: RequestContext = Depends(require_permission("cb.cash.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tx = await db.get(CashTransactionModel, tx_id)
    if not tx or tx.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Transaction not found.")
    if tx.status != "DRAFT":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only DRAFT transactions can be submitted.")
    await assert_period_open_for_posting(db, ctx.company.id, tx.date, ctx.user)

    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    if tx.type in {"RECEIPT", "PAYMENT", "CHARGE"}:
        if not tx.lines:
            raise AppError(422, "VALIDATION_ERROR", "At least one counter-account line is required.")
        sum_lines = Decimal("0")
        for i, ln in enumerate(tx.lines):
            acc = acct_map.get(ln.get("account_id", ""))
            if not acc or not acc.is_posting or acc.is_control or acc.cash_flow_class == "CASH":
                raise AppError(422, "VALIDATION_ERROR", "Counter-lines cannot use header, control, or cash/bank accounts (D-P3-02).", [{"field": f"lines.{i}.account_id", "issue": "invalid_account", "message": "Choose a non-control, non-cash posting account."}])
            sum_lines += quantize_money(ln.get("amount", "0"), tx.currency)
        if sum_lines != Decimal(str(tx.amount)):
            raise AppError(422, "VALIDATION_ERROR", "Counter-account lines must equal the transaction total.")
    else:
        if not tx.to_account_id or tx.to_account_id == tx.account_id:
            raise AppError(422, "VALIDATION_ERROR", "Choose a different destination cash/bank account.")

    tx.status = "SUBMITTED"
    tx.version += 1
    tx.history = [*(tx.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "SUBMITTED", "comment": None}]
    await db.commit()
    return _serialize_cash_txn(tx, acct_map)


@router.post("/cash-transactions/{tx_id}/cancel")
async def cancel_cash_transaction(tx_id: str, ctx: RequestContext = Depends(require_permission("cb.cash.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tx = await db.get(CashTransactionModel, tx_id)
    if not tx or tx.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Transaction not found.")
    if tx.status == "POSTED":
        raise AppError(409, "ALREADY_POSTED", "Posted cash transactions cannot be cancelled.")
    tx.status = "CANCELLED"
    tx.version += 1
    await db.commit()
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_cash_txn(tx, acct_map)


@router.post("/cash-transactions/{tx_id}/post")
async def post_cash_transaction(tx_id: str, request: Request, ctx: RequestContext = Depends(require_permission("cb.cash.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        tx = await db.scalar(select(CashTransactionModel).where(CashTransactionModel.id == tx_id).with_for_update())
        if not tx or tx.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Transaction not found.")
        if tx.status == "POSTED":
            raise AppError(409, "ALREADY_POSTED", f"Transaction {tx.number} is already posted.")
        if tx.status not in {"SUBMITTED", "DRAFT"}:
            raise AppError(409, "INVALID_STATE_TRANSITION", f"Cannot post transaction in status {tx.status}.")

        cb = await db.get(CashBankAccountModel, tx.account_id)
        if not cb:
            raise AppError(422, "VALIDATION_ERROR", "Account not found.")
        rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, tx.date)
        amt = Decimal(str(tx.amount))
        amt_base = convert_to_base(amt, rate, ctx.company.base_currency)

        # BR-CB-004: Cash accounts cannot go negative
        if cb.kind == "CASH" and tx.type in {"PAYMENT", "TRANSFER", "DEPOSIT", "WITHDRAWAL"}:
            bals = await _cb_balances(db, ctx.company.id)
            cur_bal_t, _ = bals.get(cb.gl_account_id, (Decimal("0"), Decimal("0")))
            if cur_bal_t < amt:
                raise AppError(
                    422,
                    "INSUFFICIENT_BALANCE",
                    f"Cash account {cb.code} has insufficient balance ({fmt_money(cur_bal_t, cb.currency)}).",
                    [{"field": "amount", "issue": "insufficient_balance", "value": fmt_money(cur_bal_t, cb.currency)}],
                )

        prefix_map = {"RECEIPT": "CR", "PAYMENT": "PV", "TRANSFER": "TR", "DEPOSIT": "DP", "WITHDRAWAL": "WD", "CHARGE": "BC"}
        doc_no = await next_document_number(db, ctx.company.id, prefix_map.get(tx.type, "CR"), tx.date)
        lines_spec: list[dict[str, Any]] = []

        if tx.type == "RECEIPT":
            lines_spec.append({"account_id": cb.gl_account_id, "currency": cb.currency, "rate": rate, "debit": fmt_money(amt, cb.currency), "credit": "0", "debit_base": amt_base, "credit_base": Decimal("0"), "branch_id": cb.branch_id})
            for ln in tx.lines:
                la = quantize_money(ln["amount"], cb.currency)
                lb = convert_to_base(la, rate, ctx.company.base_currency)
                lines_spec.append({"account_id": ln["account_id"], "description": ln.get("description") or tx.description, "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(la, cb.currency), "debit_base": Decimal("0"), "credit_base": lb, "branch_id": ln.get("branch_id") or cb.branch_id, "department_id": ln.get("department_id")})
        elif tx.type in {"PAYMENT", "CHARGE"}:
            for ln in tx.lines:
                la = quantize_money(ln["amount"], cb.currency)
                lb = convert_to_base(la, rate, ctx.company.base_currency)
                lines_spec.append({"account_id": ln["account_id"], "description": ln.get("description") or tx.description, "currency": cb.currency, "rate": rate, "debit": fmt_money(la, cb.currency), "credit": "0", "debit_base": lb, "credit_base": Decimal("0"), "branch_id": ln.get("branch_id") or cb.branch_id, "department_id": ln.get("department_id")})
            lines_spec.append({"account_id": cb.gl_account_id, "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(amt, cb.currency), "debit_base": Decimal("0"), "credit_base": amt_base, "branch_id": cb.branch_id})
        else:
            # TRANSFER / DEPOSIT / WITHDRAWAL (AT-CB-04 & D-P3-03 cross-currency realised FX)
            to_cb = await db.get(CashBankAccountModel, tx.to_account_id or "")
            if not to_cb:
                raise AppError(422, "VALIDATION_ERROR", "Destination account not found.")
            to_rate = await lookup_rate(db, ctx.company.id, to_cb.currency, ctx.company.base_currency, tx.date)
            recv_amt = quantize_money(tx.to_amount if (tx.to_amount and to_cb.currency != cb.currency) else amt, to_cb.currency)
            recv_base = convert_to_base(recv_amt, to_rate, ctx.company.base_currency)

            lines_spec.append({"account_id": to_cb.gl_account_id, "currency": to_cb.currency, "rate": to_rate, "debit": fmt_money(recv_amt, to_cb.currency), "credit": "0", "debit_base": recv_base, "credit_base": Decimal("0"), "branch_id": to_cb.branch_id})
            lines_spec.append({"account_id": cb.gl_account_id, "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(amt, cb.currency), "debit_base": Decimal("0"), "credit_base": amt_base, "branch_id": cb.branch_id})
            fx_diff = recv_base - amt_base
            if fx_diff > Decimal("0"):
                lines_spec.append({"account_id": ctx.company.fx_gain_account_id or "acc-7300", "debit": "0", "credit": fmt_money(fx_diff), "debit_base": Decimal("0"), "credit_base": fx_diff})
            elif fx_diff < Decimal("0"):
                loss = abs(fx_diff)
                lines_spec.append({"account_id": ctx.company.fx_loss_account_id or "acc-8310", "debit": fmt_money(loss), "credit": "0", "debit_base": loss, "credit_base": Decimal("0")})

        j = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=tx.date,
            document_date=tx.date,
            description=tx.description or f"{tx.type} {doc_no}",
            reference=tx.reference or doc_no,
            currency=cb.currency,
            lines_spec=lines_spec,
            source_type="CASH_TXN",
            source_id=tx.id,
            source_no=doc_no,
            branch_id=cb.branch_id,
        )
        tx.number = doc_no
        tx.status = "POSTED"
        tx.exchange_rate = rate
        tx.amount_base = amt_base
        tx.journal_id = j.id
        tx.journal_no = j.journal_no
        tx.version += 1
        tx.history = [*(tx.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "POSTED", "comment": j.journal_no}]
        acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
        return 200, _serialize_cash_txn(tx, acct_map)

    st, payload = await run_idempotent(db, ctx, request, {"tx_id": tx_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


# --- Bank Statement Import & Reconciliation (`SCR-13`, `AT-CB-01..03`) ---

def _parse_stmt_date(raw: str, fmt: str) -> str | None:
    s = raw.strip()
    if not s:
        return None
    try:
        if fmt == "DD/MM/YYYY" and "/" in s:
            d, m, y = s.split("/")
            return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"
        if fmt == "MM/DD/YYYY" and "/" in s:
            m, d, y = s.split("/")
            return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"
        return date.fromisoformat(s[:10]).isoformat()
    except Exception:
        return None


@router.get("/bank-accounts/{bank_account_id}/statement-mapping")
async def get_saved_statement_mapping(bank_account_id: str, ctx: RequestContext = Depends(require_permission("cb.bank.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "BANK", bank_account_id)
    return {"mapping": cb.statement_mapping}


@router.post("/bank-statements/import")
async def import_bank_statement(
    bank_account_id: str = Form(...),
    mapping: str = Form(...),
    file: UploadFile = File(...),
    ctx: RequestContext = Depends(require_permission("cb.statement.import", "cb.reconcile")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "BANK", bank_account_id)
    map_obj = json.loads(mapping)
    cb.statement_mapping = map_obj
    raw_bytes = await file.read()
    fname = file.filename or "statement.csv"

    raw_rows: list[dict[str, str]] = []
    if fname.lower().endswith(".xlsx"):
        wb = load_workbook(io.BytesIO(raw_bytes), data_only=True)
        ws = wb.active
        sheet_rows = list(ws.iter_rows(values_only=True))
        if len(sheet_rows) < 2:
            raise AppError(422, "VALIDATION_ERROR", "Statement workbook has no data rows.")
        headers = [str(h or "").strip() for h in sheet_rows[0]]
        for sr in sheet_rows[1:]:
            raw_rows.append({headers[i]: "" if sr[i] is None else str(sr[i]) for i in range(min(len(headers), len(sr)))})
    else:
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        raw_rows = list(reader)

    if not raw_rows:
        raise AppError(422, "VALIDATION_ERROR", "Statement file is empty.")

    existing_hashes = set(
        (await db.scalars(select(BankStatementLineModel.row_hash).where(BankStatementLineModel.bank_account_id == cb.id))).all()
    )
    seen_in_file: set[str] = set()
    preview_rows = []
    valid_c = dup_c = err_c = 0

    for idx, r in enumerate(raw_rows, start=1):
        d_iso = _parse_stmt_date(r.get(map_obj.get("date", "Date"), ""), map_obj.get("date_format", "YYYY-MM-DD"))
        desc = (r.get(map_obj.get("description", "Description")) or "").strip()
        ref = (r.get(map_obj.get("reference") or "") or "").strip() if map_obj.get("reference") else ""
        errs: list[str] = []
        if not d_iso:
            errs.append("Invalid date")
        amt_dec: Decimal | None = None
        try:
            if map_obj.get("amount"):
                amt_dec = quantize_money(r.get(map_obj["amount"], ""), cb.currency)
            else:
                dr = quantize_money(r.get(map_obj.get("debit") or "", "0") or "0", cb.currency)
                cr = quantize_money(r.get(map_obj.get("credit") or "", "0") or "0", cb.currency)
                amt_dec = cr - dr
            if amt_dec == Decimal("0"):
                errs.append("Zero amount")
        except Exception:
            errs.append("Invalid amount")

        if errs or amt_dec is None or not d_iso:
            err_c += 1
            preview_rows.append({"row_no": idx, "date": d_iso, "description": desc, "reference": ref, "amount": None, "balance": None, "status": "ERROR", "errors": errs})
            continue

        rhash = hashlib.sha256(f"{d_iso}|{amt_dec}|{ref}|{desc}".encode()).hexdigest()
        if rhash in existing_hashes or rhash in seen_in_file:
            dup_c += 1
            preview_rows.append({"row_no": idx, "date": d_iso, "description": desc, "reference": ref, "amount": fmt_money(amt_dec, cb.currency), "balance": None, "status": "DUPLICATE", "errors": []})
        else:
            seen_in_file.add(rhash)
            valid_c += 1
            preview_rows.append({"row_no": idx, "date": d_iso, "description": desc, "reference": ref, "amount": fmt_money(amt_dec, cb.currency), "balance": None, "status": "VALID", "errors": []})

    imp = BankStatementImportModel(
        id=f"bsi-{uuid.uuid4().hex[:12]}",
        company_id=ctx.company.id,
        bank_account_id=cb.id,
        file_name=fname,
        status="PREVIEW",
        mapping=map_obj,
        rows=preview_rows,
        valid_count=valid_c,
        duplicate_count=dup_c,
        error_count=err_c,
        created_lines=0,
        imported_by=ctx.user.full_name,
    )
    db.add(imp)
    await db.commit()
    return {
        "id": imp.id,
        "bank_account_id": imp.bank_account_id,
        "file_name": imp.file_name,
        "status": imp.status,
        "rows": imp.rows,
        "counts": {"valid": valid_c, "errors": err_c, "duplicates": dup_c},
        "imported_by": imp.imported_by,
        "created_at": imp.imported_at.isoformat(),
        "committed_at": None,
        "created_lines": 0,
    }


@router.post("/bank-statements/imports/{import_id}/commit")
async def commit_statement_import(import_id: str, request: Request, ctx: RequestContext = Depends(require_permission("cb.statement.import", "cb.reconcile")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        imp = await db.get(BankStatementImportModel, import_id)
        if not imp or imp.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Statement import not found.")
        if imp.status == "COMMITTED":
            raise AppError(409, "ALREADY_POSTED", "Statement import already committed.")
        cb = await _get_cb_checked(db, ctx, "BANK", imp.bank_account_id)
        existing_hashes = set((await db.scalars(select(BankStatementLineModel.row_hash).where(BankStatementLineModel.bank_account_id == cb.id))).all())
        created = 0
        for r in imp.rows or []:
            if r.get("status") != "VALID":
                continue
            amt = quantize_money(r["amount"], cb.currency)
            rhash = hashlib.sha256(f"{r['date']}|{amt}|{r['reference']}|{r['description']}".encode()).hexdigest()
            if rhash in existing_hashes:
                continue
            existing_hashes.add(rhash)
            db.add(
                BankStatementLineModel(
                    id=f"bsl-{uuid.uuid4().hex[:12]}",
                    company_id=ctx.company.id,
                    bank_account_id=cb.id,
                    import_id=imp.id,
                    date=r["date"],
                    description=r["description"],
                    reference=r["reference"],
                    amount=amt,
                    row_hash=rhash,
                )
            )
            created += 1
        imp.status = "COMMITTED"
        imp.created_lines = created
        return 200, {
            "id": imp.id,
            "bank_account_id": imp.bank_account_id,
            "file_name": imp.file_name,
            "status": imp.status,
            "rows": imp.rows,
            "counts": {"valid": imp.valid_count, "errors": imp.error_count, "duplicates": imp.duplicate_count},
            "imported_by": imp.imported_by,
            "created_at": imp.imported_at.isoformat(),
            "committed_at": _now_iso(),
            "created_lines": created,
        }

    st, payload = await run_idempotent(db, ctx, request, {"import_id": import_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.get("/bank-statements/imports")
async def list_statement_imports(bank_account_id: str | None = None, ctx: RequestContext = Depends(require_permission("cb.bank.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    stmt = select(BankStatementImportModel).where(BankStatementImportModel.company_id == ctx.company.id)
    if bank_account_id:
        stmt = stmt.where(BankStatementImportModel.bank_account_id == bank_account_id)
    rows = list((await db.scalars(stmt.order_by(BankStatementImportModel.imported_at.desc()))).all())
    items = [
        {
            "id": r.id,
            "bank_account_id": r.bank_account_id,
            "file_name": r.file_name,
            "status": r.status,
            "rows": r.rows,
            "counts": {"valid": r.valid_count, "errors": r.error_count, "duplicates": r.duplicate_count},
            "imported_by": r.imported_by,
            "created_at": r.imported_at.isoformat(),
            "committed_at": r.imported_at.isoformat() if r.status == "COMMITTED" else None,
            "created_lines": r.created_lines,
        }
        for r in rows
    ]
    return paginate_items(items, limit=200)


class StartRecBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    bank_account_id: str
    statement_date: str
    statement_closing: str


class MatchChangeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    add: list[dict[str, list[str]]] | None = None
    remove: list[str] | None = None


class AdjustRecBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    statement_line_id: str
    account_id: str
    description: str
    date: str | None = None


class CompleteRecBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    explanation: str | None = None


class ReopenRecBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: str


async def _build_reconciliation_view(db: AsyncSession, ctx: RequestContext, rec: BankReconciliationModel) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "BANK", rec.bank_account_id)
    stmt_lines = list(
        (
            await db.scalars(
                select(BankStatementLineModel)
                .where(BankStatementLineModel.bank_account_id == cb.id, BankStatementLineModel.date <= rec.statement_date)
                .order_by(BankStatementLineModel.date.asc())
            )
        ).all()
    )
    jnls = list(
        (
            await db.scalars(
                select(JournalEntryModel).where(
                    JournalEntryModel.company_id == ctx.company.id,
                    JournalEntryModel.status == "POSTED",
                    JournalEntryModel.posting_date <= rec.statement_date,
                )
            )
        ).all()
    )

    matches = list(rec.matches or [])
    matched_stmt: dict[str, str] = {}
    matched_book: dict[str, str] = {}
    for m in matches:
        for sid in m.get("statement_line_ids", []):
            matched_stmt[sid] = m["id"]
        for bid in m.get("book_line_ids", []):
            matched_book[bid] = m["id"]

    book_lines: list[dict[str, Any]] = []
    book_bal = Decimal("0")
    for j in sorted(jnls, key=lambda x: (x.posting_date, x.journal_no or "")):
        for ln in j.lines:
            if ln.account_id != cb.gl_account_id:
                continue
            signed = Decimal(str(ln.debit_txn)) - Decimal(str(ln.credit_txn))
            book_bal += signed
            if j.type == "OPENING":
                continue
            bid = f"{j.id}-{ln.line_no}"
            book_lines.append(
                {
                    "id": bid,
                    "date": j.posting_date,
                    "journal_id": j.id,
                    "journal_no": j.journal_no or j.id,
                    "description": ln.description or j.description,
                    "reference": j.reference or j.source_no or "",
                    "amount": fmt_money(signed, cb.currency),
                    "match_id": matched_book.get(bid),
                }
            )

    stmt_out = [
        {
            "id": sl.id,
            "bank_account_id": sl.bank_account_id,
            "import_id": sl.import_id or "",
            "date": sl.date,
            "description": sl.description,
            "reference": sl.reference,
            "amount": fmt_money(sl.amount, cb.currency),
            "balance": None,
            "match_id": matched_stmt.get(sl.id),
        }
        for sl in stmt_lines
    ]

    # Auto-match suggestions (±3 days, exact amount, reference priority)
    suggestions = []
    used_b: set[str] = set()
    for sl in stmt_lines:
        if sl.id in matched_stmt:
            continue
        sl_d = date.fromisoformat(sl.date)
        sl_amt = fmt_money(sl.amount, cb.currency)
        cand = [
            bl
            for bl in book_lines
            if not bl["match_id"] and bl["id"] not in used_b and bl["amount"] == sl_amt and abs((date.fromisoformat(bl["date"]) - sl_d).days) <= 3
        ]
        if cand:
            ref_match = next((b for b in cand if sl.reference and sl.reference.lower() in b["reference"].lower()), None)
            chosen = ref_match or cand[0]
            used_b.add(chosen["id"])
            suggestions.append(
                {
                    "statement_line_ids": [sl.id],
                    "book_line_ids": [chosen["id"]],
                    "reason": "amount_date_reference" if ref_match else "amount_date",
                }
            )

    out_deposits = sum((to_decimal(bl["amount"]) for bl in book_lines if not bl["match_id"] and to_decimal(bl["amount"]) > Decimal("0")), Decimal("0"))
    unpres_pmts = sum((abs(to_decimal(bl["amount"])) for bl in book_lines if not bl["match_id"] and to_decimal(bl["amount"]) < Decimal("0")), Decimal("0"))
    unrecorded = sum((Decimal(str(sl.amount)) for sl in stmt_lines if sl.id not in matched_stmt), Decimal("0"))

    stmt_open = Decimal(str(rec.statement_opening))
    stmt_close = Decimal(str(rec.statement_closing))
    stmt_sum = stmt_open + sum((Decimal(str(sl.amount)) for sl in stmt_lines), Decimal("0"))
    adj_bank = stmt_close + out_deposits - unpres_pmts
    diff = quantize_money(adj_bank - book_bal, cb.currency)

    return {
        "id": rec.id,
        "bank_account_id": cb.id,
        "bank_account_name": cb.name,
        "currency": cb.currency,
        "statement_date": rec.statement_date,
        "previous_date": None,
        "status": rec.status,
        "statement_lines": stmt_out,
        "book_lines": book_lines,
        "matches": matches,
        "suggestions": suggestions,
        "summary": {
            "statement_opening": fmt_money(stmt_open, cb.currency),
            "statement_closing": fmt_money(stmt_close, cb.currency),
            "statement_lines_total": fmt_money(stmt_sum, cb.currency),
            "statement_consistent": quantize_money(stmt_sum, cb.currency) == quantize_money(stmt_close, cb.currency),
            "book_balance": fmt_money(book_bal, cb.currency),
            "outstanding_deposits": fmt_money(out_deposits, cb.currency),
            "unpresented_payments": fmt_money(unpres_pmts, cb.currency),
            "adjusted_bank_balance": fmt_money(adj_bank, cb.currency),
            "unrecorded_items": fmt_money(unrecorded, cb.currency),
            "difference": fmt_money(diff, cb.currency),
        },
        "explanation": {"reason": rec.explanation, "amount": fmt_money(diff, cb.currency), "approved_by": rec.completed_by or ""} if rec.explanation else None,
        "prepared_by": (rec.history[0].get("user_name") if rec.history else "Accountant"),
        "completed_by": rec.completed_by,
        "completed_at": rec.completed_at.isoformat() if rec.completed_at else None,
        "history": rec.history or [],
        "version": 1,
    }


@router.get("/bank-reconciliations")
async def list_reconciliations(bank_account_id: str | None = None, ctx: RequestContext = Depends(require_permission("cb.bank.view", "cb.reconcile")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    stmt = select(BankReconciliationModel).where(BankReconciliationModel.company_id == ctx.company.id)
    if bank_account_id:
        stmt = stmt.where(BankReconciliationModel.bank_account_id == bank_account_id)
    rows = list((await db.scalars(stmt.order_by(BankReconciliationModel.statement_date.desc()))).all())
    items = []
    for r in rows:
        v = await _build_reconciliation_view(db, ctx, r)
        items.append(
            {
                "id": r.id,
                "bank_account_id": r.bank_account_id,
                "bank_account_name": v["bank_account_name"],
                "currency": v["currency"],
                "statement_date": r.statement_date,
                "statement_closing": v["summary"]["statement_closing"],
                "difference": v["summary"]["difference"],
                "status": r.status,
                "completed_by": r.completed_by,
                "completed_at": v["completed_at"],
            }
        )
    return paginate_items(items, limit=200)


@router.post("/bank-reconciliations", status_code=201)
async def start_reconciliation(body: StartRecBody, ctx: RequestContext = Depends(require_permission("cb.reconcile")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cb = await _get_cb_checked(db, ctx, "BANK", body.bank_account_id)
    in_prog = await db.scalar(select(BankReconciliationModel).where(BankReconciliationModel.bank_account_id == cb.id, BankReconciliationModel.status == "IN_PROGRESS"))
    if in_prog:
        raise AppError(409, "INVALID_STATE_TRANSITION", "A reconciliation is already in progress for this bank account.")
    prev = await db.scalar(select(BankReconciliationModel).where(BankReconciliationModel.bank_account_id == cb.id).order_by(BankReconciliationModel.statement_date.desc()).limit(1))
    opening = Decimal(str(prev.statement_closing)) if prev else Decimal("48000.00")
    rec = BankReconciliationModel(
        id=f"rec-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        bank_account_id=cb.id,
        statement_date=body.statement_date,
        statement_opening=opening,
        statement_closing=quantize_money(body.statement_closing, cb.currency),
        status="IN_PROGRESS",
        matches=[],
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
    )
    db.add(rec)
    await db.commit()
    return await _build_reconciliation_view(db, ctx, rec)


@router.get("/bank-reconciliations/{rec_id}")
async def get_reconciliation(rec_id: str, ctx: RequestContext = Depends(require_permission("cb.reconcile", "cb.bank.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rec = await db.get(BankReconciliationModel, rec_id)
    if not rec or rec.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Reconciliation not found.")
    return await _build_reconciliation_view(db, ctx, rec)


@router.post("/bank-reconciliations/{rec_id}/matches")
async def update_reconciliation_matches(rec_id: str, body: MatchChangeBody, ctx: RequestContext = Depends(require_permission("cb.reconcile")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rec = await db.get(BankReconciliationModel, rec_id)
    if not rec or rec.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Reconciliation not found.")
    if rec.status == "COMPLETED":
        raise AppError(409, "RECONCILIATION_COMPLETED", "Completed bank reconciliations are locked (AT-CB-02).")

    view = await _build_reconciliation_view(db, ctx, rec)
    s_map = {s["id"]: to_decimal(s["amount"]) for s in view["statement_lines"]}
    b_map = {b["id"]: to_decimal(b["amount"]) for b in view["book_lines"]}

    matches = [m for m in (rec.matches or []) if m["id"] not in set(body.remove or [])]
    for item in body.add or []:
        sids = item.get("statement_line_ids", [])
        bids = item.get("book_line_ids", [])
        s_tot = sum((s_map.get(sid, Decimal("0")) for sid in sids), Decimal("0"))
        b_tot = sum((b_map.get(bid, Decimal("0")) for bid in bids), Decimal("0"))
        if s_tot != b_tot:
            raise AppError(422, "VALIDATION_ERROR", "Selected statement lines and book lines do not sum to the same amount.", [{"field": "matches", "issue": "amounts_differ", "message": "Totals must match."}])
        matches.append({"id": f"m-{uuid.uuid4().hex[:8]}", "statement_line_ids": sids, "book_line_ids": bids, "auto": False, "matched_by": ctx.user.full_name, "matched_at": _now_iso()})

    rec.matches = matches
    await db.commit()
    return await _build_reconciliation_view(db, ctx, rec)


@router.post("/bank-reconciliations/{rec_id}/auto-match")
async def auto_match_reconciliation(rec_id: str, ctx: RequestContext = Depends(require_permission("cb.reconcile")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rec = await db.get(BankReconciliationModel, rec_id)
    if not rec or rec.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Reconciliation not found.")
    if rec.status == "COMPLETED":
        raise AppError(409, "RECONCILIATION_COMPLETED", "Completed reconciliation is locked.")
    view = await _build_reconciliation_view(db, ctx, rec)
    matches = list(rec.matches or [])
    for sug in view["suggestions"]:
        matches.append({"id": f"m-{uuid.uuid4().hex[:8]}", "statement_line_ids": sug["statement_line_ids"], "book_line_ids": sug["book_line_ids"], "auto": True, "matched_by": ctx.user.full_name, "matched_at": _now_iso()})
    rec.matches = matches
    await db.commit()
    return await _build_reconciliation_view(db, ctx, rec)


@router.post("/bank-reconciliations/{rec_id}/adjustments", status_code=201)
async def create_reconciliation_adjustment(rec_id: str, body: AdjustRecBody, request: Request, ctx: RequestContext = Depends(require_permission("cb.reconcile")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        rec = await db.get(BankReconciliationModel, rec_id)
        if not rec or rec.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Reconciliation not found.")
        if rec.status == "COMPLETED":
            raise AppError(409, "RECONCILIATION_COMPLETED", "Completed reconciliation is locked.")
        cb = await _get_cb_checked(db, ctx, "BANK", rec.bank_account_id)
        sl = await db.get(BankStatementLineModel, body.statement_line_id)
        if not sl or sl.bank_account_id != cb.id:
            raise AppError(404, "NOT_FOUND", "Statement line not found.")

        post_date = body.date or sl.date
        amt = abs(Decimal(str(sl.amount)))
        rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, post_date)
        amt_base = convert_to_base(amt, rate, ctx.company.base_currency)

        if Decimal(str(sl.amount)) < Decimal("0"):
            # Bank charge / fee: Dr Expense, Cr Bank
            lines_spec = [
                {"account_id": body.account_id, "currency": cb.currency, "rate": rate, "debit": fmt_money(amt, cb.currency), "credit": "0", "debit_base": amt_base, "credit_base": Decimal("0"), "branch_id": cb.branch_id},
                {"account_id": cb.gl_account_id, "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(amt, cb.currency), "debit_base": Decimal("0"), "credit_base": amt_base, "branch_id": cb.branch_id},
            ]
            bank_line_no = 2
        else:
            # Interest income: Dr Bank, Cr Income
            lines_spec = [
                {"account_id": cb.gl_account_id, "currency": cb.currency, "rate": rate, "debit": fmt_money(amt, cb.currency), "credit": "0", "debit_base": amt_base, "credit_base": Decimal("0"), "branch_id": cb.branch_id},
                {"account_id": body.account_id, "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(amt, cb.currency), "debit_base": Decimal("0"), "credit_base": amt_base, "branch_id": cb.branch_id},
            ]
            bank_line_no = 1

        j = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=post_date,
            document_date=post_date,
            description=body.description.strip() or sl.description,
            reference=sl.reference or rec.id,
            currency=cb.currency,
            lines_spec=lines_spec,
            source_type="BANK_RECON_ADJ",
            source_id=sl.id,
            source_no=rec.id,
            journal_type="ADJUSTING",
            branch_id=cb.branch_id,
            is_adjusting=True,
        )
        rec.matches = [*(rec.matches or []), {"id": f"m-{uuid.uuid4().hex[:8]}", "statement_line_ids": [sl.id], "book_line_ids": [f"{j.id}-{bank_line_no}"], "auto": False, "matched_by": ctx.user.full_name, "matched_at": _now_iso()}]
        return 201, await _build_reconciliation_view(db, ctx, rec)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/bank-reconciliations/{rec_id}/complete")
async def complete_reconciliation(rec_id: str, body: CompleteRecBody, request: Request, ctx: RequestContext = Depends(require_permission("cb.reconcile.complete")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        rec = await db.get(BankReconciliationModel, rec_id)
        if not rec or rec.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Reconciliation not found.")
        if rec.status == "COMPLETED":
            return 200, await _build_reconciliation_view(db, ctx, rec)

        view = await _build_reconciliation_view(db, ctx, rec)
        diff = to_decimal(view["summary"]["difference"])
        unrec = to_decimal(view["summary"]["unrecorded_items"])
        expl = (body.explanation or "").strip()
        if (diff != Decimal("0") or unrec != Decimal("0")) and not expl:
            val_str = view["summary"]["difference"] if diff != Decimal("0") else view["summary"]["unrecorded_items"]
            raise AppError(
                422,
                "DIFFERENCE_UNRESOLVED",
                f"Reconciliation has an unexplained difference of {val_str} (AT-CB-01).",
                [{"field": "explanation", "issue": "unresolved", "value": val_str}],
            )
        rec.status = "COMPLETED"
        rec.explanation = expl or None
        rec.completed_by = ctx.user.full_name
        rec.completed_at = datetime.now(timezone.utc)
        rec.history = [*(rec.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "COMPLETED", "comment": expl or None}]
        await record_audit_log(db, event_type="reconciliations.complete", entity_type="reconciliations", entity_id=rec.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=expl or None)
        return 200, await _build_reconciliation_view(db, ctx, rec)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/bank-reconciliations/{rec_id}/reopen")
async def reopen_reconciliation(rec_id: str, body: ReopenRecBody, ctx: RequestContext = Depends(require_permission("cb.reconcile.reopen")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if not body.reason.strip():
        raise AppError(422, "REASON_REQUIRED", "A reason is required to reopen a completed reconciliation.")
    rec = await db.get(BankReconciliationModel, rec_id)
    if not rec or rec.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Reconciliation not found.")
    later = await db.scalar(
        select(BankReconciliationModel).where(
            BankReconciliationModel.bank_account_id == rec.bank_account_id,
            BankReconciliationModel.statement_date > rec.statement_date,
            BankReconciliationModel.status == "COMPLETED",
        )
    )
    if later:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Later completed reconciliations must be reopened first (BR-CB-001).")
    rec.status = "IN_PROGRESS"
    rec.completed_by = None
    rec.completed_at = None
    rec.history = [*(rec.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "REOPENED", "comment": body.reason.strip()}]
    await record_audit_log(db, event_type="reconciliations.reopen", entity_type="reconciliations", entity_id=rec.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.reason.strip())
    await db.commit()
    return await _build_reconciliation_view(db, ctx, rec)


# --- Expenses (`SCR-21`, `AT-EXP-01..03`) ---

class ExpenseIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date: str
    category_id: str
    description: str = ""
    payee: str = ""
    payment_mode: str = "PAID"  # PAID | UNPAID | CLAIM
    paid_from_id: str | None = None
    currency: str = "USD"
    amount: str
    allocation_mode: str = "PERCENT"
    allocations: list[dict[str, Any]] = []


class ExpenseDecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str
    comment: str | None = None


class ExpenseSettleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account_id: str
    date: str


def _serialize_expense(e: ExpenseModel, cat_map: dict[str, ExpenseCategoryModel]) -> dict[str, Any]:
    cat = cat_map.get(e.category_id)
    rej = next((s for s in reversed(e.approval_steps or []) if s.get("status") == "REJECTED"), None)
    has_pct = any(a.get("percent") not in (None, "") for a in (e.allocations or []))
    return {
        "id": e.id,
        "number": e.number,
        "status": e.status,
        "date": e.date,
        "category_id": e.category_id,
        "category_name": cat.name if cat else "",
        "category_name_km": (cat.name_km or cat.name) if cat else "",
        "description": e.description,
        "payee": e.payee,
        "payment_mode": e.payment_mode if e.payment_mode in {"PAID", "UNPAID", "CLAIM"} else "PAID",
        "paid_from_id": e.payment_account_id,
        "currency": e.currency,
        "rate": "1" if e.currency == "USD" else fmt_rate(e.exchange_rate),
        "amount": fmt_money(e.total, e.currency),
        "amount_base": fmt_money(e.total_base, "USD"),
        "allocation_mode": "PERCENT" if has_pct else "AMOUNT",
        "allocations": e.allocations or [],
        "attachments": e.attachments or [],
        "preparer_id": e.preparer_id,
        "preparer_name": e.preparer_name,
        "approval_steps": e.approval_steps or [],
        "rejection_comment": rej.get("comment") if rej else None,
        "journal_id": e.journal_id,
        "journal_no": e.journal_no,
        "settlement": e.settlement,
        "history": e.history or [],
        "version": e.version,
    }


@router.get("/expense-categories")
async def list_expense_categories(ctx: RequestContext = Depends(require_permission("exp.view", "exp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all())
    items = [
        {
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "name_km": c.name_km or c.name,
            "account_id": c.account_id,
            "requires_attachment": c.attachment_always,
            "attachment_threshold": fmt_money(c.attachment_above, "USD") if c.attachment_above is not None else None,
        }
        for c in rows
    ]
    return paginate_items(items, limit=200)


@router.get("/expenses/spending")
async def check_expense_spending(
    account_id: str,
    department_id: str | None = None,
    date: str = "2027-04-05",
    ctx: RequestContext = Depends(require_permission("exp.view", "exp.create")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = await db.get(AccountModel, account_id)
    yr = date[:4]
    jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id, JournalEntryModel.status == "POSTED"))).all())
    ytd = Decimal("0")
    for j in jnls:
        if j.type == "OPENING" or not j.posting_date.startswith(yr) or j.posting_date > date:
            continue
        for ln in j.lines:
            if ln.account_id == account_id and (not department_id or ln.department_id == department_id):
                ytd += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))

    bud = await db.scalar(select(BudgetModel).where(BudgetModel.company_id == ctx.company.id, BudgetModel.status == "APPROVED"))
    bud_amt: Decimal | None = None
    if bud:
        matched_lines = [bl for bl in (bud.lines or []) if bl.get("account_id") == account_id and (not department_id or bl.get("department_id") == department_id)]
        if matched_lines:
            bud_amt = sum((sum((to_decimal(str(m)) for m in bl.get("months", [])), Decimal("0")) for bl in matched_lines), Decimal("0"))

    return {
        "account_code": acc.code if acc else "",
        "department_id": department_id,
        "year_to_date": fmt_money(ytd, "USD"),
        "budget": fmt_money(bud_amt, "USD") if bud_amt is not None else None,
        "remaining": fmt_money(bud_amt - ytd, "USD") if bud_amt is not None else None,
    }


@router.get("/expenses")
async def list_expenses(
    status: str | None = None,
    category_id: str | None = None,
    payment_mode: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    preparer_id: str | None = None,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    ctx: RequestContext = Depends(require_permission("exp.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    rows = list((await db.scalars(select(ExpenseModel).where(ExpenseModel.company_id == ctx.company.id).order_by(ExpenseModel.date.desc()))).all())
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    q = (search or "").strip().lower()
    out = []
    for e in rows:
        if "DEPTMGR" in (ctx.user.base_roles or []) and ctx.user.department_ids:
            alloc_depts = {a.get("department_id") for a in (e.allocations or [])}
            if not (alloc_depts & set(ctx.user.department_ids)):
                continue
        if status and e.status != status.upper():
            continue
        if category_id and e.category_id != category_id:
            continue
        if payment_mode and e.payment_mode != payment_mode.upper():
            continue
        if date_from and e.date < date_from:
            continue
        if date_to and e.date > date_to:
            continue
        if preparer_id and e.preparer_id != preparer_id:
            continue
        if q and q not in f"{e.number or ''} {e.description} {e.payee}".lower():
            continue
        out.append(_serialize_expense(e, cat_map))
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/expenses/{exp_id}")
async def get_expense(exp_id: str, ctx: RequestContext = Depends(require_permission("exp.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    e = await db.get(ExpenseModel, exp_id)
    if not e or e.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Expense not found.")
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_expense(e, cat_map)


@router.post("/expenses", status_code=201)
async def create_expense(body: ExpenseIn, ctx: RequestContext = Depends(require_permission("exp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ccy = body.currency.upper()
    amt = quantize_money(body.amount, ccy)
    rate = await lookup_rate(db, ctx.company.id, ccy, ctx.company.base_currency, body.date) if ccy != ctx.company.base_currency else Decimal("1")
    allocs = split_allocations(amt, body.allocations or [{"department_id": "dep-ADMIN", "branch_id": "br-pp", "percent": "100"}], ccy)

    e = ExpenseModel(
        id=f"exp-{uuid.uuid4().hex[:12]}",
        company_id=ctx.company.id,
        status="DRAFT",
        date=body.date,
        category_id=body.category_id,
        payee=body.payee.strip(),
        description=body.description.strip(),
        payment_mode=body.payment_mode.upper(),
        payment_account_id=body.paid_from_id,
        currency=ccy,
        exchange_rate=rate,
        net_amount=amt,
        total=amt,
        total_base=convert_to_base(amt, rate, ctx.company.base_currency),
        allocations=allocs,
        preparer_id=ctx.user.id,
        preparer_name=ctx.user.full_name,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(e)
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_expense(e, cat_map)


@router.patch("/expenses/{exp_id}")
async def update_expense(exp_id: str, body: ExpenseIn, request: Request, ctx: RequestContext = Depends(require_permission("exp.edit", "exp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    e = await db.get(ExpenseModel, exp_id)
    if not e or e.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Expense not found.")
    if e.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only draft or rejected expenses can be edited.")
    check_version(request, e.version)
    ccy = body.currency.upper()
    amt = quantize_money(body.amount, ccy)
    rate = await lookup_rate(db, ctx.company.id, ccy, ctx.company.base_currency, body.date) if ccy != ctx.company.base_currency else Decimal("1")
    e.date = body.date
    e.category_id = body.category_id
    e.payee = body.payee.strip()
    e.description = body.description.strip()
    e.payment_mode = body.payment_mode.upper()
    e.payment_account_id = body.paid_from_id
    e.currency = ccy
    e.exchange_rate = rate
    e.net_amount = amt
    e.total = amt
    e.total_base = convert_to_base(amt, rate, ctx.company.base_currency)
    e.allocations = split_allocations(amt, body.allocations, ccy)
    e.status = "DRAFT"
    e.version += 1
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_expense(e, cat_map)


@router.post("/expenses/{exp_id}/submit")
async def submit_expense(exp_id: str, ctx: RequestContext = Depends(require_permission("exp.submit", "exp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    e = await db.get(ExpenseModel, exp_id)
    if not e or e.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Expense not found.")
    await assert_period_open_for_posting(db, ctx.company.id, e.date, ctx.user)
    cat = await db.get(ExpenseCategoryModel, e.category_id)
    if not cat:
        raise AppError(422, "VALIDATION_ERROR", "Category not found.")

    # AT-EXP-03: Travel or above threshold requires attachment
    needs_att = cat.attachment_always or (cat.attachment_above is not None and Decimal(str(e.total_base)) > Decimal(str(cat.attachment_above)))
    if needs_att and not (e.attachments or []):
        raise AppError(422, "ATTACHMENT_REQUIRED", f"Category {cat.name} requires a supporting receipt/invoice attachment (AT-EXP-03).")

    steps = [{"step": 1, "role": "DEPTMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None}]
    if Decimal(str(e.total_base)) > Decimal("2000"):
        steps.append({"step": 2, "role": "FINMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None})
    e.approval_steps = steps
    e.status = "SUBMITTED"
    e.version += 1
    e.history = [*(e.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "SUBMITTED", "comment": None}]
    await db.commit()
    cat_map = {cat.id: cat}
    return _serialize_expense(e, cat_map)


@router.post("/expenses/{exp_id}/recall")
async def recall_expense(exp_id: str, ctx: RequestContext = Depends(require_permission("exp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    e = await db.get(ExpenseModel, exp_id)
    if not e or e.company_id != ctx.company.id or e.status != "SUBMITTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot recall expense.")
    e.status = "DRAFT"
    e.approval_steps = []
    e.version += 1
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_expense(e, cat_map)


@router.post("/expenses/{exp_id}/cancel")
async def cancel_expense(exp_id: str, ctx: RequestContext = Depends(require_permission("exp.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    e = await db.get(ExpenseModel, exp_id)
    if not e or e.company_id != ctx.company.id or e.status == "POSTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot cancel posted expense.")
    e.status = "CANCELLED"
    e.version += 1
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_expense(e, cat_map)


@router.post("/expenses/{exp_id}/approve")
async def decide_expense(exp_id: str, body: ExpenseDecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("exp.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        e = await db.get(ExpenseModel, exp_id)
        if not e or e.company_id != ctx.company.id or e.status != "SUBMITTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Expense is not awaiting approval.")
        check_sod_and_limit(actor=ctx.user, preparer_id=e.preparer_id, amount_base=Decimal(str(e.total_base)), reduced_sod=ctx.company.reduced_sod)

        steps = list(e.approval_steps or [])
        idx = next((i for i, s in enumerate(steps) if s.get("status") == "PENDING"), None)
        if idx is None:
            raise AppError(409, "INVALID_STATE_TRANSITION", "No pending step.")
        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "Comment required to reject.")
            steps[idx] = {**steps[idx], "status": "REJECTED", "approver_name": ctx.user.full_name, "acted_at": _now_iso(), "comment": body.comment}
            e.approval_steps = steps
            e.status = "REJECTED"
        else:
            steps[idx] = {**steps[idx], "status": "APPROVED", "approver_name": ctx.user.full_name, "acted_at": _now_iso(), "comment": body.comment}
            e.approval_steps = steps
            if all(s.get("status") == "APPROVED" for s in steps):
                e.status = "APPROVED"
        e.version += 1
        cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
        return 200, _serialize_expense(e, cat_map)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/expenses/{exp_id}/post")
async def post_expense(exp_id: str, request: Request, ctx: RequestContext = Depends(require_permission("exp.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        e = await db.scalar(select(ExpenseModel).where(ExpenseModel.id == exp_id).with_for_update())
        if not e or e.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Expense not found.")
        if e.status == "POSTED":
            raise AppError(409, "ALREADY_POSTED", "Expense already posted.")
        if e.status != "APPROVED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Expense must be APPROVED before posting.")
        check_sod_and_limit(actor=ctx.user, preparer_id=e.preparer_id, amount_base=Decimal(str(e.total_base)), reduced_sod=ctx.company.reduced_sod)

        cat = await db.get(ExpenseCategoryModel, e.category_id)
        if not cat:
            raise AppError(422, "VALIDATION_ERROR", "Category not found.")
        rate = await lookup_rate(db, ctx.company.id, e.currency, ctx.company.base_currency, e.date)
        allocs = e.allocations or [{"department_id": "dep-ADMIN", "branch_id": "br-pp", "amount": fmt_money(e.total, e.currency)}]

        lines_spec: list[dict[str, Any]] = []
        sum_base = Decimal("0")
        for i, al in enumerate(allocs):
            a_txn = quantize_money(al["amount"], e.currency)
            a_base = convert_to_base(a_txn, rate, ctx.company.base_currency) if i < len(allocs) - 1 else (convert_to_base(Decimal(str(e.total)), rate, ctx.company.base_currency) - sum_base)
            sum_base += a_base
            lines_spec.append({"account_id": cat.account_id, "currency": e.currency, "rate": rate, "debit": fmt_money(a_txn, e.currency), "credit": "0", "debit_base": a_base, "credit_base": Decimal("0"), "department_id": al.get("department_id"), "branch_id": al.get("branch_id")})

        if e.payment_mode == "PAID":
            cb = await db.get(CashBankAccountModel, e.payment_account_id or "cba-bank-usd")
            if not cb:
                raise AppError(422, "VALIDATION_ERROR", "Payment account required.")
            if cb.kind == "CASH":
                bals = await _cb_balances(db, ctx.company.id)
                if bals.get(cb.gl_account_id, (Decimal("0"), Decimal("0")))[0] < Decimal(str(e.total)):
                    raise AppError(422, "INSUFFICIENT_BALANCE", "Cash balance insufficient.")
            cr_acc = cb.gl_account_id
        elif e.payment_mode == "CLAIM":
            cr_acc = "acc-2160"  # Employee claims payable
        else:
            cr_acc = "acc-2150"  # Accrued liabilities (AT-EXP-01)

        lines_spec.append({"account_id": cr_acc, "currency": e.currency, "rate": rate, "debit": "0", "credit": fmt_money(e.total, e.currency), "debit_base": Decimal("0"), "credit_base": sum_base})

        exp_no = await next_document_number(db, ctx.company.id, "EXP", e.date)
        j = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=e.date,
            document_date=e.date,
            description=e.description or f"Expense {exp_no}",
            reference=exp_no,
            currency=e.currency,
            lines_spec=lines_spec,
            source_type="EXPENSE",
            source_id=e.id,
            source_no=exp_no,
        )
        e.number = exp_no
        e.status = "POSTED"
        e.journal_id = j.id
        e.journal_no = j.journal_no
        e.version += 1
        e.history = [*(e.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "POSTED", "comment": j.journal_no}]
        cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
        return 200, _serialize_expense(e, cat_map)

    st, payload = await run_idempotent(db, ctx, request, {"exp_id": exp_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/expenses/{exp_id}/settle")
async def settle_unpaid_expense(exp_id: str, body: ExpenseSettleBody, request: Request, ctx: RequestContext = Depends(require_permission("exp.post", "cb.cash.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        e = await db.get(ExpenseModel, exp_id)
        if not e or e.company_id != ctx.company.id or e.status != "POSTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Only posted unpaid/claim expenses can be settled.")
        if e.settlement or e.payment_mode == "PAID":
            raise AppError(409, "ALREADY_POSTED", "Expense is already settled.")
        cb = await db.get(CashBankAccountModel, body.account_id)
        if not cb:
            raise AppError(422, "VALIDATION_ERROR", "Settlement cash/bank account not found.")

        liab_acc = "acc-2160" if e.payment_mode == "CLAIM" else "acc-2150"
        amt_b = Decimal(str(e.total_base))
        pv_no = await next_document_number(db, ctx.company.id, "PV", body.date)
        j = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=body.date,
            document_date=body.date,
            description=f"Settlement of {e.number} ({e.payee})",
            reference=pv_no,
            currency="USD",
            lines_spec=[
                {"account_id": liab_acc, "debit": fmt_money(amt_b), "credit": "0", "debit_base": amt_b, "credit_base": Decimal("0")},
                {"account_id": cb.gl_account_id, "debit": "0", "credit": fmt_money(amt_b), "debit_base": Decimal("0"), "credit_base": amt_b},
            ],
            source_type="EXPENSE_SETTLEMENT",
            source_id=e.id,
            source_no=pv_no,
        )
        e.settlement = {"transaction_id": j.id, "number": pv_no, "date": body.date}
        e.version += 1
        cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
        return 200, _serialize_expense(e, cat_map)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/expenses/{exp_id}/attachments")
async def upload_expense_attachment(exp_id: str, file: UploadFile = File(...), ctx: RequestContext = Depends(require_permission("exp.create", "exp.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    e = await db.get(ExpenseModel, exp_id)
    if not e or e.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Expense not found.")
    data = await file.read()
    ctype, sha = validate_attachment_upload(file.filename or "", data)
    att_id = f"att-{uuid.uuid4().hex[:12]}"
    obj_key = f"expenses/{e.id}/{att_id}_{file.filename}"
    await put_bytes(obj_key, data, ctype)
    db.add(AttachmentModel(id=att_id, company_id=ctx.company.id, entity_type="expenses", entity_id=e.id, file_name=file.filename or "receipt", content_type=ctype, size=len(data), object_key=obj_key, sha256=sha, uploaded_by=ctx.user.full_name))
    e.attachments = [*(e.attachments or []), {"id": att_id, "file_name": file.filename or "receipt", "content_type": ctype, "size": len(data), "uploaded_at": _now_iso(), "uploaded_by": ctx.user.full_name, "url": f"/api/v1/attachments/{att_id}/download"}]
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_expense(e, cat_map)


@router.delete("/expenses/{exp_id}/attachments/{att_id}")
async def remove_expense_attachment(exp_id: str, att_id: str, ctx: RequestContext = Depends(require_permission("exp.create", "exp.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    e = await db.get(ExpenseModel, exp_id)
    if not e or e.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Expense not found.")
    e.attachments = [a for a in (e.attachments or []) if a.get("id") != att_id]
    await db.commit()
    cat_map = {c.id: c for c in (await db.scalars(select(ExpenseCategoryModel).where(ExpenseCategoryModel.company_id == ctx.company.id))).all()}
    return _serialize_expense(e, cat_map)
