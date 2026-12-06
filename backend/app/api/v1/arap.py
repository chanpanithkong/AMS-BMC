"""Accounts Receivable, Accounts Payable & Tax Configuration APIs (`SCR-09..12`, `SCR-20`, `SCR-22`, `AT-AR-01..05`, `AT-AP-01..04`, `AT-TAX-01..03`)."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.decimal_math import calc_tax_line, convert_to_base, fmt_money, fmt_rate, quantize_money, to_decimal
from app.core.deps import RequestContext, check_version, paginate_items, require_permission, run_idempotent
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, AttachmentModel
from app.models.operations import (
    CashBankAccountModel,
    CreditNoteModel,
    FixedAssetModel,
    InvoiceModel,
    PartyModel,
    PartyPaymentModel,
    TaxCodeModel,
)
from app.services.audit_service import record_audit_log
from app.services.posting_service import (
    assert_period_open_for_posting,
    check_sod_and_limit,
    create_and_post_system_journal,
    lookup_rate,
)
from app.services.report_service import build_aging_report
from app.services.sequence_service import next_document_number
from app.services.storage_service import put_bytes, validate_attachment_upload

router = APIRouter(tags=["Receivables, Payables & Tax"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_supplier_inv_no(raw: str | None) -> str:
    """BR-AP-001 / AT-AP-01: Normalize ignoring case, spaces, punctuation, and leading zeros."""
    if not raw:
        return ""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    m = re.match(r"^([A-Z]*?)0*(\d+[A-Z0-9]*)$", cleaned)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return cleaned


def _mask_bank_details(bank: dict | None, can_view: bool) -> dict | None:
    if not bank:
        return None
    out = dict(bank)
    num = str(out.get("account_number") or "")
    if not can_view and num:
        out["account_number"] = f"•••• {num[-4:]}" if len(num) >= 4 else "••••"
    if out.get("pending") and not can_view:
        pend = dict(out["pending"])
        pnum = str(pend.get("account_number") or "")
        pend["account_number"] = f"•••• {pnum[-4:]}" if len(pnum) >= 4 else "••••"
        out["pending"] = pend
    return out


# --- Tax Codes (`SCR-22`, `AT-TAX-01..03`) ---

class TaxCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str
    name: str
    name_km: str = ""
    kind: str  # OUTPUT | INPUT | EXEMPT
    method: str = "EXCLUSIVE"
    account_id: str | None = None
    rate: str = "0"
    effective_from: str = "2027-01-01"


class TaxPatchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str | None = None
    name: str | None = None
    name_km: str | None = None
    kind: str | None = None
    method: str | None = None
    account_id: str | None = None
    is_active: bool | None = None


class AddTaxRateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rate: str
    effective_from: str


class VerifyTaxBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    note: str


def _rate_for_tax_on_date(tc: TaxCodeModel, d: str) -> Decimal:
    rates = sorted(tc.rates or [], key=lambda r: r.get("effective_from", ""), reverse=True)
    for r in rates:
        ef = r.get("effective_from", "0000-01-01")
        et = r.get("effective_to")
        if ef <= d and (not et or d <= et):
            return to_decimal(str(r.get("rate", "0")))
    return to_decimal(str(rates[0].get("rate", "0"))) if rates else Decimal("0")


def _serialize_tax(tc: TaxCodeModel, acct_map: dict[str, AccountModel], today: str = "2027-04-05") -> dict[str, Any]:
    acc = acct_map.get(tc.account_id)
    cur_rate = _rate_for_tax_on_date(tc, today)
    return {
        "id": tc.id,
        "code": tc.code,
        "name": tc.name,
        "name_km": tc.name_km or tc.name,
        "kind": tc.kind,
        "method": tc.method,
        "account_id": tc.account_id,
        "account_code": acc.code if acc else None,
        "verification": tc.verification,
        "verified_by": tc.verified_by,
        "verified_at": tc.verified_at,
        "verification_note": tc.verification_note or "",
        "is_active": tc.is_active,
        "rates": tc.rates or [],
        "current_rate": fmt_money(cur_rate, "USD"),
        "history": tc.history or [],
        "version": tc.version,
    }


@router.get("/tax-codes")
async def list_tax_codes(kind: str | None = None, active: bool | None = None, ctx: RequestContext = Depends(require_permission()), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(TaxCodeModel).where(TaxCodeModel.company_id == ctx.company.id).order_by(TaxCodeModel.code.asc()))).all())
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    out = []
    for tc in rows:
        if kind and tc.kind != kind.upper():
            continue
        if active is not None and tc.is_active != active:
            continue
        out.append(_serialize_tax(tc, acct_map))
    return paginate_items(out, limit=200)


@router.get("/tax-codes/{tax_id}")
async def get_tax_code(tax_id: str, ctx: RequestContext = Depends(require_permission()), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tc = await db.get(TaxCodeModel, tax_id)
    if not tc or tc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Tax code not found.")
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_tax(tc, acct_map)


@router.post("/tax-codes", status_code=201)
async def create_tax_code(body: TaxCreateBody, ctx: RequestContext = Depends(require_permission("tax.create", "tax.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    code = body.code.strip().upper()
    dup = await db.scalar(select(TaxCodeModel).where(TaxCodeModel.company_id == ctx.company.id, TaxCodeModel.code == code))
    if dup:
        raise AppError(409, "DUPLICATE_CODE", f"Tax code {code} already exists.")
    acc_id = body.account_id or ("acc-2200" if body.kind.upper() != "INPUT" else "acc-1410")
    tc = TaxCodeModel(
        id=f"tax-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        code=code,
        name=body.name.strip(),
        name_km=body.name_km.strip(),
        kind=body.kind.upper(),
        method=body.method.upper(),
        account_id=acc_id,
        rates=[{"rate": fmt_money(body.rate, "USD"), "effective_from": body.effective_from, "effective_to": None}],
        verification="UNVERIFIED",
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(tc)
    await db.commit()
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_tax(tc, acct_map)


@router.patch("/tax-codes/{tax_id}")
async def update_tax_code(tax_id: str, body: TaxPatchBody, request: Request, ctx: RequestContext = Depends(require_permission("tax.manage", "tax.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tc = await db.get(TaxCodeModel, tax_id)
    if not tc or tc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Tax code not found.")
    check_version(request, tc.version)
    reverify = False
    if body.name is not None:
        tc.name = body.name.strip()
    if body.name_km is not None:
        tc.name_km = body.name_km.strip()
    if body.kind is not None and body.kind.upper() != tc.kind:
        tc.kind = body.kind.upper()
        reverify = True
    if body.method is not None and body.method.upper() != tc.method:
        tc.method = body.method.upper()
        reverify = True
    if body.account_id is not None and body.account_id != tc.account_id:
        tc.account_id = body.account_id
        reverify = True
    if body.is_active is not None:
        tc.is_active = body.is_active
    if reverify:
        tc.verification = "UNVERIFIED"
        tc.verified_by = None
        tc.verified_at = None
    tc.version += 1
    await db.commit()
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_tax(tc, acct_map)


@router.post("/tax-codes/{tax_id}/rates")
async def add_tax_rate(tax_id: str, body: AddTaxRateBody, ctx: RequestContext = Depends(require_permission("tax.manage", "tax.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tc = await db.get(TaxCodeModel, tax_id)
    if not tc or tc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Tax code not found.")
    rates = sorted(list(tc.rates or []), key=lambda r: r["effective_from"])
    if rates and body.effective_from <= rates[-1]["effective_from"]:
        raise AppError(409, "DUPLICATE_RECORD", "New tax rate must start after the latest rate's effective_from date.")
    if rates:
        prev_end = (date.fromisoformat(body.effective_from) - timedelta(days=1)).isoformat()
        rates[-1] = {**rates[-1], "effective_to": prev_end}
    rates.append({"rate": fmt_money(body.rate, "USD"), "effective_from": body.effective_from, "effective_to": None})
    tc.rates = rates
    tc.verification = "UNVERIFIED"
    tc.verified_by = None
    tc.verified_at = None
    tc.version += 1
    tc.history = [*(tc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "RATE_ADDED", "comment": f"{body.rate}% from {body.effective_from}"}]
    await db.commit()
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_tax(tc, acct_map)


@router.post("/tax-codes/{tax_id}/verify")
async def verify_tax_code(tax_id: str, body: VerifyTaxBody, ctx: RequestContext = Depends(require_permission("tax.approve")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if not body.note.strip():
        raise AppError(422, "VALIDATION_ERROR", "Verification note is required.")
    tc = await db.get(TaxCodeModel, tax_id)
    if not tc or tc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Tax code not found.")
    tc.verification = "VERIFIED"
    tc.verified_by = ctx.user.full_name
    tc.verified_at = _now_iso()
    tc.verification_note = body.note.strip()
    tc.version += 1
    tc.history = [*(tc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "VERIFIED", "comment": body.note.strip()}]
    await db.commit()
    acct_map = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
    return _serialize_tax(tc, acct_map)


# --- Customers & Suppliers (`SCR-20`, `BR-AP-005`) ---

class PartyIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str
    name: str
    name_km: str = ""
    tax_id: str = ""
    email: str = ""
    phone: str = ""
    address: str = ""
    currency: str = "USD"
    payment_terms_days: int = 30
    credit_limit: str | None = None
    default_account_id: str | None = None
    notes: str = ""
    contacts: list[dict[str, str]] = []
    bank: dict[str, str] | None = None


class PartyStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str
    reason: str | None = None


class BankChangeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    bank_name: str
    account_name: str
    account_number: str


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str
    comment: str | None = None


async def _party_balances(db: AsyncSession, company_id: str, today: str = "2027-04-05") -> tuple[dict[str, tuple[Decimal, Decimal]], dict[str, Decimal]]:
    invs = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == company_id, InvoiceModel.status.in_(["OPEN", "PARTIALLY_PAID"])))).all())
    bal_overdue: dict[str, tuple[Decimal, Decimal]] = {}
    for inv in invs:
        rem_b = quantize_money(Decimal(str(inv.outstanding)) * Decimal(str(inv.exchange_rate)), "USD")
        cur_b, cur_o = bal_overdue.get(inv.party_id, (Decimal("0"), Decimal("0")))
        bal_overdue[inv.party_id] = (cur_b + rem_b, cur_o + (rem_b if inv.due_date < today else Decimal("0")))

    pmts = list((await db.scalars(select(PartyPaymentModel).where(PartyPaymentModel.company_id == company_id, PartyPaymentModel.side == "AR", PartyPaymentModel.status == "POSTED"))).all())
    unapplied_map: dict[str, Decimal] = {}
    for p in pmts:
        if Decimal(str(p.unapplied)) > Decimal("0"):
            unapplied_map[p.party_id] = unapplied_map.get(p.party_id, Decimal("0")) + quantize_money(Decimal(str(p.unapplied)) * Decimal(str(p.exchange_rate)), "USD")
    return bal_overdue, unapplied_map


def _serialize_party(p: PartyModel, can_bank_view: bool, bal_overdue: dict[str, tuple[Decimal, Decimal]], unapplied_map: dict[str, Decimal]) -> dict[str, Any]:
    bal, ovd = bal_overdue.get(p.id, (Decimal("0"), Decimal("0")))
    unapp = unapplied_map.get(p.id, Decimal("0"))
    contacts = [{"name": p.contact_name, "role": "Primary", "phone": p.phone, "email": p.email}] if p.contact_name else []
    return {
        "id": p.id,
        "kind": p.kind,
        "code": p.code,
        "name": p.name,
        "name_km": p.name_km or p.name,
        "tax_id": p.tax_id,
        "email": p.email,
        "phone": p.phone,
        "address": p.address,
        "currency": p.currency,
        "payment_terms_days": p.payment_terms_days,
        "credit_limit": fmt_money(p.credit_limit, "USD") if p.credit_limit is not None else None,
        "status": p.status,
        "contacts": contacts,
        "bank": _mask_bank_details(p.bank, can_bank_view),
        "default_account_id": None,
        "notes": "",
        "balance": fmt_money(bal, "USD"),
        "overdue": fmt_money(ovd, "USD"),
        "unapplied": fmt_money(unapp, "USD"),
        "version": p.version,
    }


async def _list_parties_impl(kind: str, status: str | None, search: str | None, with_balance: bool | None, cursor: str | None, limit: int, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    rows = list((await db.scalars(select(PartyModel).where(PartyModel.company_id == ctx.company.id, PartyModel.kind == kind).order_by(PartyModel.code.asc()))).all())
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    can_bank = has_permission(ctx.user.permissions, "ap.supplier.bank.view")
    q = (search or "").strip().lower()
    out = []
    for p in rows:
        if status and p.status != status.upper():
            continue
        if with_balance and bal_ovd.get(p.id, (Decimal("0"), Decimal("0")))[0] <= Decimal("0"):
            continue
        if q and q not in f"{p.code} {p.name} {p.name_km} {p.email}".lower():
            continue
        out.append(_serialize_party(p, can_bank, bal_ovd, unapp))
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/customers")
async def list_customers(status: str | None = None, search: str | None = None, with_balance: bool | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("ar.customer.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _list_parties_impl("CUSTOMER", status, search, with_balance, cursor, limit, ctx, db)


@router.get("/suppliers")
async def list_suppliers(status: str | None = None, search: str | None = None, with_balance: bool | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("ap.supplier.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _list_parties_impl("SUPPLIER", status, search, with_balance, cursor, limit, ctx, db)


@router.get("/customers/{party_id}")
async def get_customer(party_id: str, ctx: RequestContext = Depends(require_permission("ar.customer.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != "CUSTOMER":
        raise AppError(404, "NOT_FOUND", "Customer not found.")
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return _serialize_party(p, True, bal_ovd, unapp)


@router.get("/suppliers/{party_id}")
async def get_supplier(party_id: str, ctx: RequestContext = Depends(require_permission("ap.supplier.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != "SUPPLIER":
        raise AppError(404, "NOT_FOUND", "Supplier not found.")
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return _serialize_party(p, has_permission(ctx.user.permissions, "ap.supplier.bank.view"), bal_ovd, unapp)


async def _create_party_impl(kind: str, body: PartyIn, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    code = body.code.strip().upper()
    dup = await db.scalar(select(PartyModel).where(PartyModel.company_id == ctx.company.id, PartyModel.kind == kind, PartyModel.code == code))
    if dup:
        raise AppError(409, "DUPLICATE_CODE", f"{kind.title()} code {code} already exists.")
    first_contact = body.contacts[0] if body.contacts else {}
    bank_val = None
    if kind == "SUPPLIER" and body.bank and body.bank.get("account_number"):
        bank_val = {"bank_name": body.bank.get("bank_name", ""), "account_name": body.bank.get("account_name", ""), "account_number": body.bank.get("account_number", ""), "pending": None}
    p = PartyModel(
        id=f"{'cus' if kind == 'CUSTOMER' else 'sup'}-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        kind=kind,
        code=code,
        name=body.name.strip(),
        name_km=body.name_km.strip(),
        tax_id=body.tax_id.strip(),
        currency=body.currency.upper(),
        payment_terms_days=body.payment_terms_days,
        credit_limit=quantize_money(body.credit_limit, "USD") if (kind == "CUSTOMER" and body.credit_limit) else None,
        status="ACTIVE" if kind == "CUSTOMER" else "DRAFT",
        contact_name=first_contact.get("name", ""),
        email=body.email.strip() or first_contact.get("email", ""),
        phone=body.phone.strip() or first_contact.get("phone", ""),
        address=body.address.strip(),
        bank=bank_val,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(p)
    await db.commit()
    return _serialize_party(p, True, {}, {})


@router.post("/customers", status_code=201)
async def create_customer(body: PartyIn, ctx: RequestContext = Depends(require_permission("ar.customer.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _create_party_impl("CUSTOMER", body, ctx, db)


@router.post("/suppliers", status_code=201)
async def create_supplier(body: PartyIn, ctx: RequestContext = Depends(require_permission("ap.supplier.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _create_party_impl("SUPPLIER", body, ctx, db)


@router.patch("/customers/{party_id}")
async def update_customer(party_id: str, body: PartyIn, request: Request, ctx: RequestContext = Depends(require_permission("ar.customer.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != "CUSTOMER":
        raise AppError(404, "NOT_FOUND", "Customer not found.")
    check_version(request, p.version)
    p.name = body.name.strip()
    p.name_km = body.name_km.strip()
    p.tax_id = body.tax_id.strip()
    p.email = body.email.strip()
    p.phone = body.phone.strip()
    p.address = body.address.strip()
    p.payment_terms_days = body.payment_terms_days
    p.credit_limit = quantize_money(body.credit_limit, "USD") if body.credit_limit else None
    p.version += 1
    await db.commit()
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return _serialize_party(p, True, bal_ovd, unapp)


@router.patch("/suppliers/{party_id}")
async def update_supplier(party_id: str, body: PartyIn, request: Request, ctx: RequestContext = Depends(require_permission("ap.supplier.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != "SUPPLIER":
        raise AppError(404, "NOT_FOUND", "Supplier not found.")
    check_version(request, p.version)
    p.name = body.name.strip()
    p.name_km = body.name_km.strip()
    p.tax_id = body.tax_id.strip()
    p.email = body.email.strip()
    p.phone = body.phone.strip()
    p.address = body.address.strip()
    p.payment_terms_days = body.payment_terms_days
    p.version += 1
    await db.commit()
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return _serialize_party(p, has_permission(ctx.user.permissions, "ap.supplier.bank.view"), bal_ovd, unapp)


@router.post("/customers/{party_id}/status")
async def set_customer_status(party_id: str, body: PartyStatusBody, ctx: RequestContext = Depends(require_permission("ar.customer.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != "CUSTOMER":
        raise AppError(404, "NOT_FOUND", "Customer not found.")
    p.status = body.status.upper()
    p.version += 1
    await db.commit()
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return _serialize_party(p, True, bal_ovd, unapp)


@router.post("/suppliers/{party_id}/status")
async def set_supplier_status(party_id: str, body: PartyStatusBody, ctx: RequestContext = Depends(require_permission("ap.supplier.approve", "ap.supplier.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != "SUPPLIER":
        raise AppError(404, "NOT_FOUND", "Supplier not found.")
    if body.status.upper() in {"VERIFIED", "BLOCKED"} and not has_permission(ctx.user.permissions, "ap.supplier.approve"):
        raise AppError(403, "FORBIDDEN", "Requires ap.supplier.approve permission.")
    p.status = body.status.upper()
    p.version += 1
    await db.commit()
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return _serialize_party(p, has_permission(ctx.user.permissions, "ap.supplier.bank.view"), bal_ovd, unapp)


@router.post("/suppliers/{party_id}/bank-details")
async def request_supplier_bank_change(party_id: str, body: BankChangeBody, ctx: RequestContext = Depends(require_permission("ap.supplier.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != "SUPPLIER":
        raise AppError(404, "NOT_FOUND", "Supplier not found.")
    cur = dict(p.bank or {"bank_name": "", "account_name": "", "account_number": ""})
    cur["pending"] = {
        "bank_name": body.bank_name.strip(),
        "account_name": body.account_name.strip(),
        "account_number": body.account_number.strip(),
        "requested_by": ctx.user.full_name,
        "requested_by_id": ctx.user.id,
        "requested_at": _now_iso(),
    }
    p.bank = cur
    p.version += 1
    await db.commit()
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return _serialize_party(p, True, bal_ovd, unapp)


@router.post("/suppliers/{party_id}/bank-details/decision")
async def decide_supplier_bank_change(party_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("ap.supplier.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        p = await db.get(PartyModel, party_id)
        if not p or p.company_id != ctx.company.id or p.kind != "SUPPLIER" or not (p.bank and p.bank.get("pending")):
            raise AppError(404, "NOT_FOUND", "No pending bank-details change.")
        pend = p.bank["pending"]
        if pend.get("requested_by_id") == ctx.user.id and not ctx.company.reduced_sod:
            raise AppError(403, "SOD_VIOLATION", "You requested this bank-detail change and cannot approve it (BR-AP-005).")
        if body.action == "approve":
            p.bank = {"bank_name": pend["bank_name"], "account_name": pend["account_name"], "account_number": pend["account_number"], "pending": None}
        else:
            cur = dict(p.bank)
            cur["pending"] = None
            p.bank = cur
        p.version += 1
        bal_ovd, unapp = await _party_balances(db, ctx.company.id)
        return 200, _serialize_party(p, True, bal_ovd, unapp)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


async def _party_statement(kind: str, party_id: str, date_from: str, date_to: str, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    p = await db.get(PartyModel, party_id)
    if not p or p.company_id != ctx.company.id or p.kind != kind:
        raise AppError(404, "NOT_FOUND", "Party not found.")
    side = "AR" if kind == "CUSTOMER" else "AP"
    invs = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == ctx.company.id, InvoiceModel.party_id == p.id, InvoiceModel.status.in_(["OPEN", "PARTIALLY_PAID", "PAID", "CREDITED"])))).all())
    pmts = list((await db.scalars(select(PartyPaymentModel).where(PartyPaymentModel.company_id == ctx.company.id, PartyPaymentModel.party_id == p.id, PartyPaymentModel.status.in_(["POSTED", "PAID"])))).all())
    cns = list((await db.scalars(select(CreditNoteModel).where(CreditNoteModel.company_id == ctx.company.id, CreditNoteModel.party_id == p.id, CreditNoteModel.status == "POSTED"))).all()) if side == "AR" else []

    events: list[tuple[str, str, str, str, Decimal, Decimal, str]] = []
    for inv in invs:
        events.append((inv.date, "INVOICE", inv.number or inv.id, inv.reference or "Invoice", Decimal(str(inv.total_base)), Decimal("0"), inv.id))
    for pm in pmts:
        events.append((pm.date, "RECEIPT" if side == "AR" else "PAYMENT", pm.number or pm.id, pm.reference or "Settlement", Decimal("0"), Decimal(str(pm.amount_base)), pm.id))
    for cn in cns:
        events.append((cn.date, "CREDIT_NOTE", cn.number or cn.id, cn.reason, Decimal("0"), Decimal(str(cn.total_base)), cn.id))
    events.sort(key=lambda e: (e[0], e[2]))

    opening = Decimal("0")
    running = Decimal("0")
    lines_out = []
    for d_s, tp, num, desc, dr, cr, did in events:
        if d_s > date_to:
            continue
        if d_s < date_from:
            opening += dr - cr
            running = opening
        else:
            if not lines_out:
                running = opening
            running += dr - cr
            lines_out.append({"date": d_s, "type": tp, "number": num, "description": desc, "debit": fmt_money(dr, "USD"), "credit": fmt_money(cr, "USD"), "balance": fmt_money(running, "USD"), "doc_id": did, "doc_kind": tp})

    ag = await build_aging_report(db, ctx.company, side, date_to)
    party_ag = next((r for r in ag["rows"] if r["party_id"] == p.id), {"current": "0.00", "d1_30": "0.00", "d31_60": "0.00", "d61_90": "0.00", "over_90": "0.00", "total": "0.00"})
    bal_ovd, unapp = await _party_balances(db, ctx.company.id)
    return {
        "party": _serialize_party(p, has_permission(ctx.user.permissions, "ap.supplier.bank.view"), bal_ovd, unapp),
        "date_from": date_from,
        "date_to": date_to,
        "currency": "USD",
        "opening": fmt_money(opening, "USD"),
        "lines": lines_out,
        "closing": fmt_money(running if lines_out else opening, "USD"),
        "aging": {k: party_ag[k] for k in ("current", "d1_30", "d31_60", "d61_90", "over_90", "total")},
    }


@router.get("/customers/{party_id}/statement")
async def customer_statement(party_id: str, date_from: str = "2027-01-01", date_to: str = "2027-12-31", ctx: RequestContext = Depends(require_permission("ar.customer.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _party_statement("CUSTOMER", party_id, date_from, date_to, ctx, db)


@router.get("/suppliers/{party_id}/statement")
async def supplier_statement(party_id: str, date_from: str = "2027-01-01", date_to: str = "2027-12-31", ctx: RequestContext = Depends(require_permission("ap.supplier.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _party_statement("SUPPLIER", party_id, date_from, date_to, ctx, db)


# --- Customer & Supplier Invoices (`SCR-09`, `SCR-11`, `AT-AR-04`, `AT-AP-01`, `AT-TAX-02..03`) ---

class InvoiceLineIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | None = None
    description: str
    quantity: str = "1"
    unit_price: str = "0"
    discount: str = "0"
    tax_code_id: str | None = None
    account_id: str | None = None
    department_id: str | None = None
    branch_id: str | None = None
    is_asset: bool = False


class InvoiceIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    party_id: str
    supplier_invoice_no: str | None = None
    date: str
    received_date: str | None = None
    terms_days: int = 30
    due_date: str | None = None
    currency: str = "USD"
    reference: str = ""
    notes: str = ""
    lines: list[InvoiceLineIn] = []
    duplicate_reason: str | None = None


def _serialize_invoice(inv: InvoiceModel, party_code: str = "", today: str = "2027-04-05") -> dict[str, Any]:
    posted = inv.status in {"OPEN", "PARTIALLY_PAID", "PAID", "CREDITED"}
    eff_status = inv.status
    if inv.status in {"OPEN", "PARTIALLY_PAID"} and Decimal(str(inv.outstanding)) > Decimal("0") and inv.due_date < today:
        eff_status = "OVERDUE"
    rej = next((s for s in reversed(inv.approval_steps or []) if s.get("status") == "REJECTED"), None)
    return {
        "id": inv.id,
        "kind": inv.side,
        "number": inv.number,
        "supplier_invoice_no": inv.supplier_invoice_no,
        "party_id": inv.party_id,
        "party_code": party_code,
        "party_name": inv.party_name,
        "party_name_km": inv.party_name_km or inv.party_name,
        "status": eff_status,
        "posted": posted,
        "date": inv.date,
        "received_date": inv.date if inv.side == "AP" else None,
        "due_date": inv.due_date,
        "terms_days": inv.terms_days,
        "currency": inv.currency,
        "rate": "1" if inv.currency == "USD" else fmt_rate(inv.exchange_rate),
        "lines": inv.lines or [],
        "subtotal": fmt_money(inv.subtotal, inv.currency),
        "discount": fmt_money(inv.discount_total, inv.currency),
        "tax": fmt_money(inv.tax_total, inv.currency),
        "total": fmt_money(inv.total, inv.currency),
        "total_base": fmt_money(inv.total_base, "USD"),
        "outstanding": fmt_money(inv.outstanding, inv.currency),
        "settlements": inv.settlements or [],
        "reference": inv.reference,
        "notes": inv.notes,
        "attachments": inv.attachments or [],
        "approval_steps": inv.approval_steps or [],
        "rejection_comment": rej.get("comment") if rej else None,
        "duplicate_reason": inv.duplicate_reason,
        "is_opening": inv.is_opening,
        "credit_limit_exceeded": inv.credit_limit_exceeded,
        "journal_id": inv.journal_id,
        "journal_no": inv.journal_no,
        "preparer_id": inv.preparer_id,
        "preparer_name": inv.preparer_name,
        "history": inv.history or [],
        "version": inv.version,
    }


async def _compute_invoice_lines(db: AsyncSession, company_id: str, side: str, inv_date: str, ccy: str, lines_in: list[InvoiceLineIn]) -> tuple[list[dict], Decimal, Decimal, Decimal, Decimal]:
    if not lines_in:
        raise AppError(422, "VALIDATION_ERROR", "At least one invoice line is required.")
    tax_map = {t.id: t for t in (await db.scalars(select(TaxCodeModel).where(TaxCodeModel.company_id == company_id))).all()}
    default_acc = "acc-4100" if side == "AR" else "acc-5100"

    built = []
    sub = disc_tot = tax_tot = grand_tot = Decimal("0")
    for idx, ln in enumerate(lines_in, start=1):
        tc = tax_map.get(ln.tax_code_id or "") if ln.tax_code_id else None
        rate_pct = _rate_for_tax_on_date(tc, inv_date) if tc else Decimal("0")
        method = tc.method if tc else "EXCLUSIVE"
        res = calc_tax_line(ln.quantity, ln.unit_price, ln.discount, rate_pct, method, ccy)
        sub += res["net"]
        disc_tot += res["discount"]
        tax_tot += res["tax"]
        grand_tot += res["total"]
        built.append(
            {
                "id": ln.id or f"ln-{idx}",
                "description": ln.description,
                "quantity": str(ln.quantity),
                "unit_price": fmt_money(ln.unit_price, ccy),
                "discount": fmt_money(res["discount"], ccy),
                "tax_code_id": ln.tax_code_id,
                "account_id": ln.account_id or ("acc-1510" if ln.is_asset else default_acc),
                "department_id": ln.department_id,
                "branch_id": ln.branch_id,
                "is_asset": ln.is_asset,
                "tax_rate": fmt_money(rate_pct, "USD"),
                "net": fmt_money(res["net"], ccy),
                "tax": fmt_money(res["tax"], ccy),
                "total": fmt_money(res["total"], ccy),
            }
        )
    return built, sub, disc_tot, tax_tot, grand_tot


async def _find_ap_duplicates(db: AsyncSession, company_id: str, party_id: str, sup_no: str | None, inv_date: str | None, total_str: str | None, exclude_id: str | None = None) -> dict[str, Any]:
    norm = normalize_supplier_inv_no(sup_no)
    rows = list(
        (
            await db.scalars(
                select(InvoiceModel).where(
                    InvoiceModel.company_id == company_id,
                    InvoiceModel.side == "AP",
                    InvoiceModel.party_id == party_id,
                    InvoiceModel.status != "CANCELLED",
                )
            )
        ).all()
    )
    exact = None
    similar = []
    for r in rows:
        if exclude_id and r.id == exclude_id:
            continue
        if norm and r.supplier_invoice_no_norm == norm:
            exact = {"id": r.id, "number": r.number, "supplier_invoice_no": r.supplier_invoice_no or "", "date": r.date, "status": r.status, "posted_at": r.date if r.number else None}
        elif inv_date and total_str and r.date == inv_date and fmt_money(r.total, r.currency) == fmt_money(total_str, r.currency):
            similar.append({"id": r.id, "number": r.number, "supplier_invoice_no": r.supplier_invoice_no or "", "date": r.date, "total": fmt_money(r.total, r.currency)})
    return {"exact": exact, "similar": similar}


@router.get("/supplier-invoices/duplicate-check")
async def check_supplier_duplicate(
    party_id: str,
    supplier_invoice_no: str,
    date: str | None = None,
    total: str | None = None,
    exclude_id: str | None = None,
    ctx: RequestContext = Depends(require_permission("ap.invoice.view", "ap.invoice.create")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _find_ap_duplicates(db, ctx.company.id, party_id, supplier_invoice_no, date, total, exclude_id)


async def _list_invoices_impl(side: str, status: str | None, party_id: str | None, open_only: bool | None, date_from: str | None, date_to: str | None, search: str | None, cursor: str | None, limit: int, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    rows = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == ctx.company.id, InvoiceModel.side == side).order_by(InvoiceModel.date.desc()))).all())
    parties = {p.id: p.code for p in (await db.scalars(select(PartyModel).where(PartyModel.company_id == ctx.company.id))).all()}
    q = (search or "").strip().lower()
    out = []
    for inv in rows:
        dto = _serialize_invoice(inv, parties.get(inv.party_id, ""))
        if open_only and Decimal(str(inv.outstanding)) <= Decimal("0") or (open_only and inv.status not in {"OPEN", "PARTIALLY_PAID"}):
            continue
        if status and dto["status"] != status.upper() and inv.status != status.upper():
            continue
        if party_id and inv.party_id != party_id:
            continue
        if date_from and inv.date < date_from:
            continue
        if date_to and inv.date > date_to:
            continue
        if q and q not in f"{inv.number or ''} {inv.supplier_invoice_no or ''} {inv.party_name} {inv.reference}".lower():
            continue
        out.append(dto)
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/customer-invoices")
async def list_customer_invoices(status: str | None = None, party_id: str | None = None, open: bool | None = None, date_from: str | None = None, date_to: str | None = None, search: str | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("ar.invoice.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _list_invoices_impl("AR", status, party_id, open, date_from, date_to, search, cursor, limit, ctx, db)


@router.get("/supplier-invoices")
async def list_supplier_invoices(status: str | None = None, party_id: str | None = None, open: bool | None = None, date_from: str | None = None, date_to: str | None = None, search: str | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("ap.invoice.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _list_invoices_impl("AP", status, party_id, open, date_from, date_to, search, cursor, limit, ctx, db)


async def _create_invoice_impl(side: str, body: InvoiceIn, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    party = await db.get(PartyModel, body.party_id)
    if not party or party.company_id != ctx.company.id or party.kind != ("CUSTOMER" if side == "AR" else "SUPPLIER"):
        raise AppError(422, "VALIDATION_ERROR", "Party not found.")
    if party.status in {"INACTIVE", "BLOCKED"}:
        raise AppError(422, "VALIDATION_ERROR", f"{party.kind.title()} is {party.status}.")

    if side == "AP":
        if not (body.supplier_invoice_no or "").strip():
            raise AppError(422, "VALIDATION_ERROR", "Supplier invoice number is required.", [{"field": "supplier_invoice_no", "issue": "required", "message": "Enter supplier invoice number."}])
        dups = await _find_ap_duplicates(db, ctx.company.id, party.id, body.supplier_invoice_no, body.date, None)
        if dups["exact"]:
            raise AppError(409, "DUPLICATE_SUPPLIER_INVOICE", f"Duplicate supplier invoice number '{body.supplier_invoice_no}' (AT-AP-01).")

    ccy = body.currency.upper()
    rate = await lookup_rate(db, ctx.company.id, ccy, ctx.company.base_currency, body.date) if ccy != ctx.company.base_currency else Decimal("1")
    lines, sub, disc, tax, tot = await _compute_invoice_lines(db, ctx.company.id, side, body.date, ccy, body.lines)
    tot_base = convert_to_base(tot, rate, ctx.company.base_currency)
    due = body.due_date or (date.fromisoformat(body.date) + timedelta(days=body.terms_days)).isoformat()

    inv = InvoiceModel(
        id=f"inv-{side.lower()}-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        side=side,
        party_id=party.id,
        party_name=party.name,
        party_name_km=party.name_km or party.name,
        supplier_invoice_no=(body.supplier_invoice_no or "").strip() if side == "AP" else None,
        supplier_invoice_no_norm=normalize_supplier_inv_no(body.supplier_invoice_no) if side == "AP" else None,
        duplicate_reason=body.duplicate_reason,
        date=body.date,
        due_date=due,
        terms_days=body.terms_days,
        currency=ccy,
        exchange_rate=rate,
        reference=body.reference.strip(),
        notes=body.notes.strip(),
        status="DRAFT",
        lines=lines,
        subtotal=sub,
        discount_total=disc,
        tax_total=tax,
        total=tot,
        total_base=tot_base,
        outstanding=tot,
        preparer_id=ctx.user.id,
        preparer_name=ctx.user.full_name,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(inv)
    await db.commit()
    return _serialize_invoice(inv, party.code)


@router.post("/customer-invoices", status_code=201)
async def create_customer_invoice(body: InvoiceIn, ctx: RequestContext = Depends(require_permission("ar.invoice.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _create_invoice_impl("AR", body, ctx, db)


@router.post("/supplier-invoices", status_code=201)
async def create_supplier_invoice(body: InvoiceIn, ctx: RequestContext = Depends(require_permission("ap.invoice.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _create_invoice_impl("AP", body, ctx, db)


async def _get_inv(db: AsyncSession, company_id: str, side: str, inv_id: str) -> InvoiceModel:
    inv = await db.get(InvoiceModel, inv_id)
    if not inv or inv.company_id != company_id or inv.side != side:
        raise AppError(404, "NOT_FOUND", "Invoice not found.")
    return inv


@router.get("/customer-invoices/{inv_id}")
async def get_customer_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ar.invoice.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AR", inv_id)
    p = await db.get(PartyModel, inv.party_id)
    return _serialize_invoice(inv, p.code if p else "")


@router.get("/supplier-invoices/{inv_id}")
async def get_supplier_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ap.invoice.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AP", inv_id)
    p = await db.get(PartyModel, inv.party_id)
    return _serialize_invoice(inv, p.code if p else "")


async def _update_invoice_impl(side: str, inv_id: str, body: InvoiceIn, request: Request, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, side, inv_id)
    if inv.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Posted or submitted invoices cannot be edited.")
    check_version(request, inv.version)
    party = await db.get(PartyModel, body.party_id)
    if not party:
        raise AppError(422, "VALIDATION_ERROR", "Party not found.")
    if side == "AP":
        dups = await _find_ap_duplicates(db, ctx.company.id, party.id, body.supplier_invoice_no, body.date, None, exclude_id=inv.id)
        if dups["exact"]:
            raise AppError(409, "DUPLICATE_SUPPLIER_INVOICE", "Duplicate supplier invoice number.")
        inv.supplier_invoice_no = (body.supplier_invoice_no or "").strip()
        inv.supplier_invoice_no_norm = normalize_supplier_inv_no(body.supplier_invoice_no)

    ccy = body.currency.upper()
    rate = await lookup_rate(db, ctx.company.id, ccy, ctx.company.base_currency, body.date) if ccy != ctx.company.base_currency else Decimal("1")
    lines, sub, disc, tax, tot = await _compute_invoice_lines(db, ctx.company.id, side, body.date, ccy, body.lines)
    inv.party_id = party.id
    inv.party_name = party.name
    inv.party_name_km = party.name_km or party.name
    inv.date = body.date
    inv.terms_days = body.terms_days
    inv.due_date = body.due_date or (date.fromisoformat(body.date) + timedelta(days=body.terms_days)).isoformat()
    inv.currency = ccy
    inv.exchange_rate = rate
    inv.reference = body.reference.strip()
    inv.notes = body.notes.strip()
    inv.duplicate_reason = body.duplicate_reason
    inv.lines = lines
    inv.subtotal = sub
    inv.discount_total = disc
    inv.tax_total = tax
    inv.total = tot
    inv.total_base = convert_to_base(tot, rate, ctx.company.base_currency)
    inv.outstanding = tot
    inv.status = "DRAFT"
    inv.version += 1
    await db.commit()
    return _serialize_invoice(inv, party.code)


@router.patch("/customer-invoices/{inv_id}")
async def update_customer_invoice(inv_id: str, body: InvoiceIn, request: Request, ctx: RequestContext = Depends(require_permission("ar.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _update_invoice_impl("AR", inv_id, body, request, ctx, db)


@router.patch("/supplier-invoices/{inv_id}")
async def update_supplier_invoice(inv_id: str, body: InvoiceIn, request: Request, ctx: RequestContext = Depends(require_permission("ap.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _update_invoice_impl("AP", inv_id, body, request, ctx, db)


async def _submit_invoice_impl(side: str, inv_id: str, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, side, inv_id)
    if inv.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only draft or rejected invoices can be submitted.")
    await assert_period_open_for_posting(db, ctx.company.id, inv.date, ctx.user)
    if inv.currency != ctx.company.base_currency:
        inv.exchange_rate = await lookup_rate(db, ctx.company.id, inv.currency, ctx.company.base_currency, inv.date)

    party = await db.get(PartyModel, inv.party_id)
    steps = [{"step": 1, "role": "ACCT", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None}]
    if side == "AR" and party and party.credit_limit is not None:
        bal_ovd, _ = await _party_balances(db, ctx.company.id)
        cur_bal = bal_ovd.get(party.id, (Decimal("0"), Decimal("0")))[0]
        if cur_bal + Decimal(str(inv.total_base)) > Decimal(str(party.credit_limit)):
            inv.credit_limit_exceeded = True
            steps.append({"step": 2, "role": "FINMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None})
    elif side == "AP":
        dups = await _find_ap_duplicates(db, ctx.company.id, inv.party_id, inv.supplier_invoice_no, inv.date, fmt_money(inv.total, inv.currency), exclude_id=inv.id)
        if dups["exact"]:
            raise AppError(409, "DUPLICATE_SUPPLIER_INVOICE", "Exact duplicate supplier invoice exists.")
        if dups["similar"] and not (inv.duplicate_reason or "").strip():
            raise AppError(422, "VALIDATION_ERROR", "Possible duplicate supplier invoice detected; provide duplicate_reason.", [{"field": "duplicate_reason", "issue": "possible_duplicate", "message": "Confirm reason for similar supplier invoice."}])
        if Decimal(str(inv.total_base)) > Decimal("5000"):
            steps.append({"step": 2, "role": "FINMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None})

    inv.approval_steps = steps
    inv.status = "SUBMITTED"
    inv.version += 1
    inv.history = [*(inv.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "SUBMITTED", "comment": None}]
    await db.commit()
    return _serialize_invoice(inv, party.code if party else "")


@router.post("/customer-invoices/{inv_id}/submit")
async def submit_customer_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ar.invoice.submit", "ar.invoice.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _submit_invoice_impl("AR", inv_id, ctx, db)


@router.post("/supplier-invoices/{inv_id}/submit")
async def submit_supplier_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ap.invoice.submit", "ap.invoice.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _submit_invoice_impl("AP", inv_id, ctx, db)


@router.post("/customer-invoices/{inv_id}/recall")
async def recall_customer_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ar.invoice.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AR", inv_id)
    inv.status = "DRAFT"
    inv.approval_steps = []
    inv.version += 1
    await db.commit()
    return _serialize_invoice(inv)


@router.post("/supplier-invoices/{inv_id}/recall")
async def recall_supplier_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ap.invoice.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AP", inv_id)
    inv.status = "DRAFT"
    inv.approval_steps = []
    inv.version += 1
    await db.commit()
    return _serialize_invoice(inv)


@router.post("/customer-invoices/{inv_id}/cancel")
async def cancel_customer_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ar.invoice.create", "ar.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AR", inv_id)
    if inv.number:
        raise AppError(409, "ALREADY_POSTED", "Posted invoices cannot be cancelled; issue a credit note instead.")
    inv.status = "CANCELLED"
    inv.version += 1
    await db.commit()
    return _serialize_invoice(inv)


@router.post("/supplier-invoices/{inv_id}/cancel")
async def cancel_supplier_invoice(inv_id: str, ctx: RequestContext = Depends(require_permission("ap.invoice.create", "ap.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AP", inv_id)
    if inv.number:
        raise AppError(409, "ALREADY_POSTED", "Posted supplier bills cannot be cancelled.")
    inv.status = "CANCELLED"
    inv.version += 1
    await db.commit()
    return _serialize_invoice(inv)


async def _approve_invoice_impl(side: str, inv_id: str, body: DecisionBody, request: Request, ctx: RequestContext, db: AsyncSession) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        inv = await _get_inv(db, ctx.company.id, side, inv_id)
        if inv.status != "SUBMITTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Invoice is not awaiting approval.")
        check_sod_and_limit(actor=ctx.user, preparer_id=inv.preparer_id, amount_base=Decimal(str(inv.total_base)), reduced_sod=ctx.company.reduced_sod)

        steps = list(inv.approval_steps or [])
        idx = next((i for i, s in enumerate(steps) if s.get("status") == "PENDING"), None)
        if idx is None:
            raise AppError(409, "INVALID_STATE_TRANSITION", "No pending approval step.")
        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "Comment required when rejecting.")
            steps[idx] = {**steps[idx], "status": "REJECTED", "approver_name": ctx.user.full_name, "acted_at": _now_iso(), "comment": body.comment}
            inv.approval_steps = steps
            inv.status = "REJECTED"
        else:
            steps[idx] = {**steps[idx], "status": "APPROVED", "approver_name": ctx.user.full_name, "acted_at": _now_iso(), "comment": body.comment}
            inv.approval_steps = steps
            if all(s.get("status") == "APPROVED" for s in steps):
                inv.status = "APPROVED"
        inv.version += 1
        p = await db.get(PartyModel, inv.party_id)
        return 200, _serialize_invoice(inv, p.code if p else "")

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/customer-invoices/{inv_id}/approve")
async def approve_customer_invoice(inv_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("ar.invoice.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    return await _approve_invoice_impl("AR", inv_id, body, request, ctx, db)


@router.post("/supplier-invoices/{inv_id}/approve")
async def approve_supplier_invoice(inv_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("ap.invoice.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    return await _approve_invoice_impl("AP", inv_id, body, request, ctx, db)


async def _post_invoice_impl(side: str, inv_id: str, request: Request, ctx: RequestContext, db: AsyncSession) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        inv = await db.scalar(select(InvoiceModel).where(InvoiceModel.id == inv_id, InvoiceModel.side == side).with_for_update())
        if not inv or inv.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Invoice not found.")
        if inv.number:
            raise AppError(409, "ALREADY_POSTED", f"Invoice {inv.number} is already posted.")
        if inv.status != "APPROVED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Invoice must be APPROVED before posting.")

        tax_map = {t.id: t for t in (await db.scalars(select(TaxCodeModel).where(TaxCodeModel.company_id == ctx.company.id))).all()}
        for ln in inv.lines or []:
            tc = tax_map.get(ln.get("tax_code_id") or "")
            if tc and tc.verification != "VERIFIED" and ctx.company.block_unverified_tax:
                raise AppError(422, "TAX_CODE_UNVERIFIED", f"Tax code {tc.code} is Unverified and cannot be posted (AT-TAX-03).")

        rate = await lookup_rate(db, ctx.company.id, inv.currency, ctx.company.base_currency, inv.date) if inv.currency != ctx.company.base_currency else Decimal("1")
        tot_base = convert_to_base(Decimal(str(inv.total)), rate, ctx.company.base_currency)
        doc_no = await next_document_number(db, ctx.company.id, "INV" if side == "AR" else "BILL", inv.date)

        lines_spec: list[dict[str, Any]] = []
        running_base = Decimal("0")
        tax_by_acc: dict[str, tuple[Decimal, Decimal]] = {}

        for ln in inv.lines or []:
            net_t = quantize_money(ln["net"], inv.currency)
            net_b = convert_to_base(net_t, rate, ctx.company.base_currency)
            running_base += net_b
            acc_id = ln.get("account_id") or ("acc-4100" if side == "AR" else "acc-5100")
            if side == "AR":
                lines_spec.append({"account_id": acc_id, "description": ln.get("description") or doc_no, "currency": inv.currency, "rate": rate, "debit": "0", "credit": fmt_money(net_t, inv.currency), "debit_base": Decimal("0"), "credit_base": net_b, "department_id": ln.get("department_id"), "branch_id": ln.get("branch_id")})
            else:
                lines_spec.append({"account_id": acc_id, "description": ln.get("description") or doc_no, "currency": inv.currency, "rate": rate, "debit": fmt_money(net_t, inv.currency), "credit": "0", "debit_base": net_b, "credit_base": Decimal("0"), "department_id": ln.get("department_id"), "branch_id": ln.get("branch_id")})

            tax_t = quantize_money(ln.get("tax", "0"), inv.currency)
            if tax_t > Decimal("0"):
                tc = tax_map.get(ln.get("tax_code_id") or "")
                t_acc = tc.account_id if tc else ("acc-2200" if side == "AR" else "acc-1410")
                t_b = convert_to_base(tax_t, rate, ctx.company.base_currency)
                running_base += t_b
                cur_t, cur_b = tax_by_acc.get(t_acc, (Decimal("0"), Decimal("0")))
                tax_by_acc[t_acc] = (cur_t + tax_t, cur_b + t_b)

        for t_acc, (t_txn, t_base) in tax_by_acc.items():
            if side == "AR":
                lines_spec.append({"account_id": t_acc, "currency": inv.currency, "rate": rate, "debit": "0", "credit": fmt_money(t_txn, inv.currency), "debit_base": Decimal("0"), "credit_base": t_base})
            else:
                lines_spec.append({"account_id": t_acc, "currency": inv.currency, "rate": rate, "debit": fmt_money(t_txn, inv.currency), "credit": "0", "debit_base": t_base, "credit_base": Decimal("0")})

        # Control account line absorbs any 0.01 rounding difference so journal balances to the cent
        ctrl_base = running_base
        if side == "AR":
            lines_spec.insert(0, {"account_id": "acc-1200", "currency": inv.currency, "rate": rate, "debit": fmt_money(inv.total, inv.currency), "credit": "0", "debit_base": ctrl_base, "credit_base": Decimal("0"), "party_type": "CUSTOMER", "party_id": inv.party_id})
        else:
            lines_spec.append({"account_id": "acc-2100", "currency": inv.currency, "rate": rate, "debit": "0", "credit": fmt_money(inv.total, inv.currency), "debit_base": Decimal("0"), "credit_base": ctrl_base, "party_type": "SUPPLIER", "party_id": inv.party_id})

        j = await create_and_post_system_journal(
            db,
            company=ctx.company,
            actor=ctx.user,
            posting_date=inv.date,
            document_date=inv.date,
            description=f"{'Customer invoice' if side == 'AR' else 'Supplier bill'} {doc_no} — {inv.party_name}",
            reference=doc_no,
            currency=inv.currency,
            lines_spec=lines_spec,
            source_type="CUSTOMER_INVOICE" if side == "AR" else "SUPPLIER_INVOICE",
            source_id=inv.id,
            source_no=doc_no,
        )

        # FR-AP-005: Supplier invoice lines flagged `is_asset` automatically spawn DRAFT fixed assets
        if side == "AP":
            for idx_a, ln in enumerate(inv.lines or [], start=1):
                if ln.get("is_asset"):
                    db.add(
                        FixedAssetModel(
                            id=f"fa-{uuid.uuid4().hex[:10]}",
                            company_id=ctx.company.id,
                            tag=f"FA-AP-{doc_no[-4:]}-{idx_a}",
                            name=ln.get("description") or "Supplier Invoice Asset",
                            name_km=ln.get("description") or "",
                            category_id="ac-equip",
                            status="DRAFT",
                            source="AP_INVOICE",
                            source_invoice_id=inv.id,
                            acquisition_date=inv.date,
                            in_service_date=inv.date,
                            cost=convert_to_base(quantize_money(ln["net"], inv.currency), rate, ctx.company.base_currency),
                            residual_value=Decimal("0"),
                            useful_life_months=36,
                            method="STRAIGHT_LINE",
                            convention="NEXT_MONTH",
                            supplier_id=inv.party_id,
                            history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": doc_no}],
                        )
                    )

        inv.number = doc_no
        inv.status = "OPEN"
        inv.exchange_rate = rate
        inv.total_base = ctrl_base
        inv.journal_id = j.id
        inv.journal_no = j.journal_no
        inv.version += 1
        inv.history = [*(inv.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "POSTED", "comment": j.journal_no}]
        p = await db.get(PartyModel, inv.party_id)
        return 200, _serialize_invoice(inv, p.code if p else "")

    st, payload = await run_idempotent(db, ctx, request, {"inv_id": inv_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/customer-invoices/{inv_id}/post")
async def post_customer_invoice(inv_id: str, request: Request, ctx: RequestContext = Depends(require_permission("ar.invoice.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    return await _post_invoice_impl("AR", inv_id, request, ctx, db)


@router.post("/supplier-invoices/{inv_id}/post")
async def post_supplier_invoice(inv_id: str, request: Request, ctx: RequestContext = Depends(require_permission("ap.invoice.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    return await _post_invoice_impl("AP", inv_id, request, ctx, db)


async def _upload_inv_attachment(side: str, inv_id: str, file: UploadFile, ctx: RequestContext, db: AsyncSession) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, side, inv_id)
    data = await file.read()
    ctype, sha = validate_attachment_upload(file.filename or "", data)
    att_id = f"att-{uuid.uuid4().hex[:12]}"
    obj_key = f"invoices/{inv.id}/{att_id}_{file.filename}"
    await put_bytes(obj_key, data, ctype)
    db.add(AttachmentModel(id=att_id, company_id=ctx.company.id, entity_type=f"{'customer' if side == 'AR' else 'supplier'}-invoices", entity_id=inv.id, file_name=file.filename or "invoice", content_type=ctype, size=len(data), object_key=obj_key, sha256=sha, uploaded_by=ctx.user.full_name))
    inv.attachments = [*(inv.attachments or []), {"id": att_id, "file_name": file.filename or "invoice", "content_type": ctype, "size": len(data), "uploaded_at": _now_iso(), "uploaded_by": ctx.user.full_name, "url": f"/api/v1/attachments/{att_id}/download"}]
    await db.commit()
    return _serialize_invoice(inv)


@router.post("/customer-invoices/{inv_id}/attachments")
async def add_ar_attachment(inv_id: str, file: UploadFile = File(...), ctx: RequestContext = Depends(require_permission("ar.invoice.create", "ar.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _upload_inv_attachment("AR", inv_id, file, ctx, db)


@router.post("/supplier-invoices/{inv_id}/attachments")
async def add_ap_attachment(inv_id: str, file: UploadFile = File(...), ctx: RequestContext = Depends(require_permission("ap.invoice.create", "ap.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _upload_inv_attachment("AP", inv_id, file, ctx, db)


@router.delete("/customer-invoices/{inv_id}/attachments/{att_id}")
async def del_ar_attachment(inv_id: str, att_id: str, ctx: RequestContext = Depends(require_permission("ar.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AR", inv_id)
    inv.attachments = [a for a in (inv.attachments or []) if a.get("id") != att_id]
    await db.commit()
    return _serialize_invoice(inv)


@router.delete("/supplier-invoices/{inv_id}/attachments/{att_id}")
async def del_ap_attachment(inv_id: str, att_id: str, ctx: RequestContext = Depends(require_permission("ap.invoice.edit")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AP", inv_id)
    inv.attachments = [a for a in (inv.attachments or []) if a.get("id") != att_id]
    await db.commit()
    return _serialize_invoice(inv)


# --- Customer Credit Notes (`BR-AR-005`, `AT-AR-01`) ---

class CreditNoteIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    invoice_id: str | None = None
    date: str
    reason: str
    lines: list[InvoiceLineIn]


def _serialize_cn(cn: CreditNoteModel) -> dict[str, Any]:
    rej = next((s for s in reversed(cn.approval_steps or []) if s.get("status") == "REJECTED"), None)
    return {
        "id": cn.id,
        "number": cn.number,
        "invoice_id": cn.invoice_id,
        "invoice_number": cn.invoice_no,
        "party_id": cn.party_id,
        "party_name": cn.party_name,
        "date": cn.date,
        "reason": cn.reason,
        "currency": cn.currency,
        "lines": cn.lines or [],
        "subtotal": fmt_money(cn.subtotal, cn.currency),
        "tax": fmt_money(cn.tax_total, cn.currency),
        "total": fmt_money(cn.total, cn.currency),
        "status": cn.status,
        "approval_steps": cn.approval_steps or [],
        "rejection_comment": rej.get("comment") if rej else None,
        "journal_id": cn.journal_id,
        "journal_no": cn.journal_no,
        "preparer_id": cn.preparer_id,
        "preparer_name": cn.preparer_name,
        "history": cn.history or [],
        "version": cn.version,
    }


@router.get("/customer-credit-notes")
async def list_credit_notes(status: str | None = None, invoice_id: str | None = None, party_id: str | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("ar.credit_note.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(CreditNoteModel).where(CreditNoteModel.company_id == ctx.company.id).order_by(CreditNoteModel.date.desc()))).all())
    out = [
        _serialize_cn(r)
        for r in rows
        if (not status or r.status == status.upper()) and (not invoice_id or r.invoice_id == invoice_id) and (not party_id or r.party_id == party_id)
    ]
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/customer-credit-notes/{cn_id}")
async def get_credit_note(cn_id: str, ctx: RequestContext = Depends(require_permission("ar.credit_note.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cn = await db.get(CreditNoteModel, cn_id)
    if not cn or cn.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Credit note not found.")
    return _serialize_cn(cn)


@router.post("/customer-credit-notes", status_code=201)
async def create_credit_note(body: CreditNoteIn, ctx: RequestContext = Depends(require_permission("ar.credit_note.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    inv = await _get_inv(db, ctx.company.id, "AR", body.invoice_id or "")
    lines, sub, _, tax, tot = await _compute_invoice_lines(db, ctx.company.id, "AR", body.date, inv.currency, body.lines)
    if tot > Decimal(str(inv.outstanding)):
        raise AppError(422, "ALLOCATION_EXCEEDS_BALANCE", "Credit note total exceeds invoice outstanding balance.")
    for ln in lines:
        ln["account_id"] = ln.get("account_id") or "acc-4900"
    cn = CreditNoteModel(
        id=f"cn-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        invoice_id=inv.id,
        invoice_no=inv.number or inv.id,
        party_id=inv.party_id,
        party_name=inv.party_name,
        date=body.date,
        currency=inv.currency,
        exchange_rate=inv.exchange_rate,
        reason=body.reason.strip(),
        status="DRAFT",
        lines=lines,
        subtotal=sub,
        tax_total=tax,
        total=tot,
        total_base=convert_to_base(tot, inv.exchange_rate, ctx.company.base_currency),
        preparer_id=ctx.user.id,
        preparer_name=ctx.user.full_name,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(cn)
    await db.commit()
    return _serialize_cn(cn)


@router.patch("/customer-credit-notes/{cn_id}")
async def update_credit_note(cn_id: str, body: CreditNoteIn, request: Request, ctx: RequestContext = Depends(require_permission("ar.credit_note.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cn = await db.get(CreditNoteModel, cn_id)
    if not cn or cn.company_id != ctx.company.id or cn.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Credit note cannot be edited.")
    check_version(request, cn.version)
    lines, sub, _, tax, tot = await _compute_invoice_lines(db, ctx.company.id, "AR", body.date, cn.currency, body.lines)
    cn.date = body.date
    cn.reason = body.reason.strip()
    cn.lines = lines
    cn.subtotal = sub
    cn.tax_total = tax
    cn.total = tot
    cn.total_base = convert_to_base(tot, cn.exchange_rate, ctx.company.base_currency)
    cn.status = "DRAFT"
    cn.version += 1
    await db.commit()
    return _serialize_cn(cn)


@router.post("/customer-credit-notes/{cn_id}/submit")
async def submit_credit_note(cn_id: str, ctx: RequestContext = Depends(require_permission("ar.credit_note.submit", "ar.credit_note.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cn = await db.get(CreditNoteModel, cn_id)
    if not cn or cn.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Credit note not found.")
    cn.approval_steps = [{"step": 1, "role": "FINMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None}]
    cn.status = "SUBMITTED"
    cn.version += 1
    await db.commit()
    return _serialize_cn(cn)


@router.post("/customer-credit-notes/{cn_id}/cancel")
async def cancel_credit_note(cn_id: str, ctx: RequestContext = Depends(require_permission("ar.credit_note.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cn = await db.get(CreditNoteModel, cn_id)
    if not cn or cn.company_id != ctx.company.id or cn.status == "POSTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot cancel posted credit note.")
    cn.status = "CANCELLED"
    cn.version += 1
    await db.commit()
    return _serialize_cn(cn)


@router.post("/customer-credit-notes/{cn_id}/approve")
async def approve_credit_note(cn_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("ar.credit_note.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        cn = await db.get(CreditNoteModel, cn_id)
        if not cn or cn.company_id != ctx.company.id or cn.status != "SUBMITTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Credit note is not awaiting approval.")
        check_sod_and_limit(actor=ctx.user, preparer_id=cn.preparer_id, amount_base=Decimal(str(cn.total_base)), reduced_sod=ctx.company.reduced_sod)
        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "Comment required.")
            cn.status = "REJECTED"
            cn.approval_steps = [{"step": 1, "role": "FINMGR", "approver_name": ctx.user.full_name, "status": "REJECTED", "acted_at": _now_iso(), "comment": body.comment}]
        else:
            cn.status = "APPROVED"
            cn.approval_steps = [{"step": 1, "role": "FINMGR", "approver_name": ctx.user.full_name, "status": "APPROVED", "acted_at": _now_iso(), "comment": body.comment}]
        cn.version += 1
        return 200, _serialize_cn(cn)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/customer-credit-notes/{cn_id}/post")
async def post_credit_note(cn_id: str, request: Request, ctx: RequestContext = Depends(require_permission("ar.credit_note.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        cn = await db.scalar(select(CreditNoteModel).where(CreditNoteModel.id == cn_id).with_for_update())
        if not cn or cn.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Credit note not found.")
        if cn.status == "POSTED":
            raise AppError(409, "ALREADY_POSTED", "Credit note already posted.")
        if cn.status != "APPROVED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Credit note must be APPROVED first.")

        inv = await db.scalar(select(InvoiceModel).where(InvoiceModel.id == cn.invoice_id).with_for_update())
        if not inv or Decimal(str(cn.total)) > Decimal(str(inv.outstanding)):
            raise AppError(422, "ALLOCATION_EXCEEDS_BALANCE", "Credit note exceeds invoice outstanding balance.")

        rate = Decimal(str(inv.exchange_rate))
        sub_b = convert_to_base(Decimal(str(cn.subtotal)), rate, ctx.company.base_currency)
        tax_b = convert_to_base(Decimal(str(cn.tax_total)), rate, ctx.company.base_currency)
        tot_b = sub_b + tax_b
        cn_no = await next_document_number(db, ctx.company.id, "CN", cn.date)

        lines_spec = [{"account_id": "acc-4900", "currency": cn.currency, "rate": rate, "debit": fmt_money(cn.subtotal, cn.currency), "credit": "0", "debit_base": sub_b, "credit_base": Decimal("0")}]
        if tax_b > Decimal("0"):
            lines_spec.append({"account_id": "acc-2200", "currency": cn.currency, "rate": rate, "debit": fmt_money(cn.tax_total, cn.currency), "credit": "0", "debit_base": tax_b, "credit_base": Decimal("0")})
        lines_spec.append({"account_id": "acc-1200", "currency": cn.currency, "rate": rate, "debit": "0", "credit": fmt_money(cn.total, cn.currency), "debit_base": Decimal("0"), "credit_base": tot_b, "party_type": "CUSTOMER", "party_id": cn.party_id})

        j = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=cn.date, document_date=cn.date, description=f"Credit note {cn_no} against {inv.number}", reference=cn_no, currency=cn.currency, lines_spec=lines_spec, source_type="CREDIT_NOTE", source_id=cn.id, source_no=cn_no)
        cn.number = cn_no
        cn.status = "POSTED"
        cn.journal_id = j.id
        cn.journal_no = j.journal_no
        cn.version += 1

        inv.amount_settled = Decimal(str(inv.amount_settled)) + Decimal(str(cn.total))
        inv.outstanding = Decimal(str(inv.total)) - Decimal(str(inv.amount_settled))
        inv.settlements = [*(inv.settlements or []), {"doc_type": "CREDIT_NOTE", "doc_id": cn.id, "number": cn_no, "date": cn.date, "amount": fmt_money(cn.total, inv.currency)}]
        inv.status = "CREDITED" if inv.outstanding <= Decimal("0") else "PARTIALLY_PAID"
        return 200, _serialize_cn(cn)

    st, payload = await run_idempotent(db, ctx, request, {"cn_id": cn_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


# --- Customer Receipts & Supplier Payments (`SCR-10`, `SCR-12`, `AT-AR-01..03`, `AT-AP-02..04`, `AT-FX-02`) ---

class AllocationIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    invoice_id: str
    amount: str


class PartyPaymentIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    party_id: str
    date: str
    account_id: str
    method: str = "BANK_TRANSFER"
    amount: str
    reference: str = ""
    allocations: list[AllocationIn] = []
    post: bool = False


class AllocateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    allocations: list[AllocationIn]
    date: str | None = None


class ReleaseBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    bank_reference: str


def _serialize_payment(pm: PartyPaymentModel, sup_bank: dict | None = None) -> dict[str, Any]:
    rej = next((s for s in reversed(pm.approval_steps or []) if s.get("status") == "REJECTED"), None)
    rel_ev = next((h for h in reversed(pm.history or []) if h.get("action") == "RELEASED"), None)
    pay_to = None
    if pm.side == "AP" and sup_bank:
        num = str(sup_bank.get("account_number") or "")
        pay_to = {"bank_name": sup_bank.get("bank_name", ""), "account_number": f"•••• {num[-4:]}" if len(num) >= 4 else num}
    return {
        "id": pm.id,
        "kind": "RECEIPT" if pm.side == "AR" else "PAYMENT",
        "number": pm.number,
        "party_id": pm.party_id,
        "party_name": pm.party_name,
        "party_name_km": pm.party_name_km or pm.party_name,
        "date": pm.date,
        "account_id": pm.account_id,
        "method": pm.method,
        "currency": pm.currency,
        "amount": fmt_money(pm.amount, pm.currency),
        "rate": "1" if pm.currency == "USD" else fmt_rate(pm.exchange_rate),
        "reference": pm.reference,
        "allocations": pm.allocations or [],
        "unapplied": fmt_money(pm.unapplied, pm.currency),
        "status": pm.status,
        "bank_reference": pm.bank_reference,
        "released_by": rel_ev.get("user_name") if rel_ev else None,
        "released_at": rel_ev.get("at") if rel_ev else None,
        "pay_to": pay_to,
        "approval_steps": pm.approval_steps or [],
        "rejection_comment": rej.get("comment") if rej else None,
        "journal_id": pm.journal_id,
        "journal_no": pm.journal_no,
        "preparer_id": pm.preparer_id,
        "preparer_name": pm.preparer_name,
        "history": pm.history or [],
        "version": pm.version,
    }


async def _validate_and_apply_allocations(
    db: AsyncSession,
    company_id: str,
    side: str,
    pmt_id: str,
    pmt_no: str,
    pmt_date: str,
    max_amount: Decimal,
    allocs_in: list[AllocationIn],
    apply_to_invoices: bool,
) -> tuple[list[dict], Decimal, Decimal]:
    """Validate allocation limits under `SELECT ... FOR UPDATE` (`AT-AR-03`, `TC-030`) and return `(alloc_dtos, sum_txn, sum_base_at_inv_rate)`."""
    sum_alloc = Decimal("0")
    sum_inv_base = Decimal("0")
    dtos = []
    for i, al in enumerate(allocs_in):
        amt = to_decimal(al.amount)
        if amt <= Decimal("0"):
            continue
        inv = await db.scalar(select(InvoiceModel).where(InvoiceModel.id == al.invoice_id, InvoiceModel.side == side).with_for_update())
        if not inv or inv.company_id != company_id:
            raise AppError(422, "VALIDATION_ERROR", f"Invoice {al.invoice_id} not found.")
        amt = quantize_money(amt, inv.currency)
        if amt > Decimal(str(inv.outstanding)):
            raise AppError(
                422,
                "ALLOCATION_EXCEEDS_BALANCE",
                f"Allocation {fmt_money(amt, inv.currency)} exceeds invoice outstanding {fmt_money(inv.outstanding, inv.currency)} (AT-AR-03).",
                [{"field": f"allocations.{i}.amount", "issue": "exceeds_outstanding", "value": fmt_money(inv.outstanding, inv.currency)}],
            )
        sum_alloc += amt
        sum_inv_base += convert_to_base(amt, Decimal(str(inv.exchange_rate)), "USD")
        dtos.append({"invoice_id": inv.id, "invoice_number": inv.number or inv.id, "amount": fmt_money(amt, inv.currency)})
        if apply_to_invoices:
            inv.amount_settled = Decimal(str(inv.amount_settled)) + amt
            inv.outstanding = Decimal(str(inv.total)) - Decimal(str(inv.amount_settled))
            inv.settlements = [*(inv.settlements or []), {"doc_type": "RECEIPT" if side == "AR" else "PAYMENT", "doc_id": pmt_id, "number": pmt_no, "date": pmt_date, "amount": fmt_money(amt, inv.currency)}]
            inv.status = "PAID" if inv.outstanding <= Decimal("0") else "PARTIALLY_PAID"

    if sum_alloc > max_amount:
        raise AppError(
            422,
            "ALLOCATION_EXCEEDS_BALANCE",
            f"Total allocations ({fmt_money(sum_alloc)}) exceed payment amount ({fmt_money(max_amount)}).",
            [{"field": "allocations.0.amount", "issue": "exceeds_payment", "value": fmt_money(max_amount)}],
        )
    return dtos, sum_alloc, sum_inv_base


@router.get("/customer-receipts")
async def list_receipts(status: str | None = None, party_id: str | None = None, date_from: str | None = None, date_to: str | None = None, search: str | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("ar.receipt.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(PartyPaymentModel).where(PartyPaymentModel.company_id == ctx.company.id, PartyPaymentModel.side == "AR").order_by(PartyPaymentModel.date.desc()))).all())
    q = (search or "").strip().lower()
    out = [
        _serialize_payment(r)
        for r in rows
        if (not status or r.status == status.upper()) and (not party_id or r.party_id == party_id) and (not date_from or r.date >= date_from) and (not date_to or r.date <= date_to) and (not q or q in f"{r.number or ''} {r.party_name} {r.reference}".lower())
    ]
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/customer-receipts/{pmt_id}")
async def get_receipt(pmt_id: str, ctx: RequestContext = Depends(require_permission("ar.receipt.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    pm = await db.get(PartyPaymentModel, pmt_id)
    if not pm or pm.company_id != ctx.company.id or pm.side != "AR":
        raise AppError(404, "NOT_FOUND", "Receipt not found.")
    return _serialize_payment(pm)


async def _post_receipt_tx(db: AsyncSession, ctx: RequestContext, pm: PartyPaymentModel, allocs_in: list[AllocationIn]) -> PartyPaymentModel:
    cb = await db.get(CashBankAccountModel, pm.account_id)
    if not cb:
        raise AppError(422, "VALIDATION_ERROR", "Cash/bank account not found.")
    rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, pm.date) if cb.currency != ctx.company.base_currency else Decimal("1")
    amt = Decimal(str(pm.amount))
    amt_base = convert_to_base(amt, rate, ctx.company.base_currency)

    rv_no = await next_document_number(db, ctx.company.id, "RV", pm.date)
    dtos, sum_alloc, ar_clear_base = await _validate_and_apply_allocations(db, ctx.company.id, "AR", pm.id, rv_no, pm.date, amt, allocs_in, apply_to_invoices=True)
    unapplied = amt - sum_alloc
    unapplied_base = convert_to_base(unapplied, rate, ctx.company.base_currency)

    lines_spec: list[dict[str, Any]] = [
        {"account_id": cb.gl_account_id, "currency": cb.currency, "rate": rate, "debit": fmt_money(amt, cb.currency), "credit": "0", "debit_base": amt_base, "credit_base": Decimal("0"), "branch_id": cb.branch_id}
    ]
    if ar_clear_base > Decimal("0"):
        lines_spec.append({"account_id": "acc-1200", "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(sum_alloc, cb.currency), "debit_base": Decimal("0"), "credit_base": ar_clear_base, "party_type": "CUSTOMER", "party_id": pm.party_id})
    if unapplied_base > Decimal("0"):
        # BR-AR-006: Overpayment held in 2300 Customer advances
        lines_spec.append({"account_id": "acc-2300", "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(unapplied, cb.currency), "debit_base": Decimal("0"), "credit_base": unapplied_base, "party_type": "CUSTOMER", "party_id": pm.party_id})

    # BR-FX-003 / AT-FX-02: Realised FX difference between settlement cash base and invoice-rate AR base
    fx_diff = amt_base - (ar_clear_base + unapplied_base)
    if fx_diff > Decimal("0"):
        lines_spec.append({"account_id": ctx.company.fx_gain_account_id or "acc-7300", "debit": "0", "credit": fmt_money(fx_diff), "debit_base": Decimal("0"), "credit_base": fx_diff})
    elif fx_diff < Decimal("0"):
        loss = abs(fx_diff)
        lines_spec.append({"account_id": ctx.company.fx_loss_account_id or "acc-8310", "debit": fmt_money(loss), "credit": "0", "debit_base": loss, "credit_base": Decimal("0")})

    j = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=pm.date, document_date=pm.date, description=f"Customer receipt {rv_no} — {pm.party_name}", reference=pm.reference or rv_no, currency=cb.currency, lines_spec=lines_spec, source_type="CUSTOMER_RECEIPT", source_id=pm.id, source_no=rv_no)
    pm.number = rv_no
    pm.status = "POSTED"
    pm.exchange_rate = rate
    pm.amount_base = amt_base
    pm.allocated = sum_alloc
    pm.unapplied = unapplied
    pm.allocations = dtos
    pm.journal_id = j.id
    pm.journal_no = j.journal_no
    pm.version += 1
    pm.history = [*(pm.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "POSTED", "comment": j.journal_no}]
    return pm


@router.post("/customer-receipts", status_code=201)
async def create_receipt(body: PartyPaymentIn, request: Request, ctx: RequestContext = Depends(require_permission("ar.receipt.create")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        party = await db.get(PartyModel, body.party_id)
        cb = await db.get(CashBankAccountModel, body.account_id)
        if not party or not cb:
            raise AppError(422, "VALIDATION_ERROR", "Customer or cash/bank account not found.")
        amt = quantize_money(body.amount, cb.currency)
        rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, body.date) if cb.currency != ctx.company.base_currency else Decimal("1")
        dtos, sum_alloc, _ = await _validate_and_apply_allocations(db, ctx.company.id, "AR", "", "", body.date, amt, body.allocations, apply_to_invoices=False)

        pm = PartyPaymentModel(
            id=f"pmt-ar-{uuid.uuid4().hex[:10]}",
            company_id=ctx.company.id,
            side="AR",
            party_id=party.id,
            party_name=party.name,
            party_name_km=party.name_km or party.name,
            date=body.date,
            account_id=cb.id,
            method=body.method.upper(),
            currency=cb.currency,
            exchange_rate=rate,
            amount=amt,
            amount_base=convert_to_base(amt, rate, ctx.company.base_currency),
            allocated=sum_alloc,
            unapplied=amt - sum_alloc,
            reference=body.reference.strip(),
            status="DRAFT",
            allocations=dtos,
            preparer_id=ctx.user.id,
            preparer_name=ctx.user.full_name,
            history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
            version=1,
        )
        db.add(pm)
        await db.flush()
        if body.post:
            if not has_permission(ctx.user.permissions, "ar.receipt.post"):
                raise AppError(403, "FORBIDDEN", "Missing ar.receipt.post permission.")
            await _post_receipt_tx(db, ctx, pm, body.allocations)
        return 201, _serialize_payment(pm)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.patch("/customer-receipts/{pmt_id}")
async def update_receipt(pmt_id: str, body: PartyPaymentIn, request: Request, ctx: RequestContext = Depends(require_permission("ar.receipt.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    pm = await db.get(PartyPaymentModel, pmt_id)
    if not pm or pm.company_id != ctx.company.id or pm.status != "DRAFT":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only draft receipts can be edited.")
    check_version(request, pm.version)
    amt = quantize_money(body.amount, pm.currency)
    dtos, sum_alloc, _ = await _validate_and_apply_allocations(db, ctx.company.id, "AR", pm.id, "", body.date, amt, body.allocations, apply_to_invoices=False)
    pm.date = body.date
    pm.account_id = body.account_id
    pm.method = body.method.upper()
    pm.amount = amt
    pm.allocated = sum_alloc
    pm.unapplied = amt - sum_alloc
    pm.reference = body.reference.strip()
    pm.allocations = dtos
    pm.version += 1
    await db.commit()
    return _serialize_payment(pm)


@router.post("/customer-receipts/{pmt_id}/post")
async def post_existing_receipt(pmt_id: str, request: Request, ctx: RequestContext = Depends(require_permission("ar.receipt.post")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        pm = await db.scalar(select(PartyPaymentModel).where(PartyPaymentModel.id == pmt_id, PartyPaymentModel.side == "AR").with_for_update())
        if not pm or pm.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Receipt not found.")
        if pm.status == "POSTED":
            raise AppError(409, "ALREADY_POSTED", "Receipt already posted.")
        allocs_in = [AllocationIn(invoice_id=a["invoice_id"], amount=a["amount"]) for a in (pm.allocations or [])]
        await _post_receipt_tx(db, ctx, pm, allocs_in)
        return 200, _serialize_payment(pm)

    st, payload = await run_idempotent(db, ctx, request, {"pmt_id": pmt_id}, _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/customer-receipts/{pmt_id}/cancel")
async def cancel_receipt(pmt_id: str, ctx: RequestContext = Depends(require_permission("ar.receipt.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    pm = await db.get(PartyPaymentModel, pmt_id)
    if not pm or pm.company_id != ctx.company.id or pm.status == "POSTED":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot cancel posted receipt.")
    pm.status = "CANCELLED"
    pm.version += 1
    await db.commit()
    return _serialize_payment(pm)


@router.post("/customer-receipts/{pmt_id}/allocate")
async def allocate_unapplied_receipt(pmt_id: str, body: AllocateBody, request: Request, ctx: RequestContext = Depends(require_permission("ar.receipt.allocate")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        pm = await db.scalar(select(PartyPaymentModel).where(PartyPaymentModel.id == pmt_id, PartyPaymentModel.side == "AR").with_for_update())
        if not pm or pm.company_id != ctx.company.id or pm.status != "POSTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Only posted receipts with unapplied credit can be allocated.")
        unapp = Decimal(str(pm.unapplied))
        alloc_date = body.date or pm.date
        dtos, sum_alloc, ar_clear_base = await _validate_and_apply_allocations(db, ctx.company.id, "AR", pm.id, pm.number or pm.id, alloc_date, unapp, body.allocations, apply_to_invoices=True)
        if sum_alloc > Decimal("0"):
            adv_base = convert_to_base(sum_alloc, Decimal(str(pm.exchange_rate)), ctx.company.base_currency)
            lines_spec = [
                {"account_id": "acc-2300", "debit": fmt_money(adv_base), "credit": "0", "debit_base": adv_base, "credit_base": Decimal("0"), "party_type": "CUSTOMER", "party_id": pm.party_id},
                {"account_id": "acc-1200", "debit": "0", "credit": fmt_money(ar_clear_base), "debit_base": Decimal("0"), "credit_base": ar_clear_base, "party_type": "CUSTOMER", "party_id": pm.party_id},
            ]
            fx_diff = adv_base - ar_clear_base
            if fx_diff > Decimal("0"):
                lines_spec.append({"account_id": "acc-7300", "debit": "0", "credit": fmt_money(fx_diff), "debit_base": Decimal("0"), "credit_base": fx_diff})
            elif fx_diff < Decimal("0"):
                lines_spec.append({"account_id": "acc-8310", "debit": fmt_money(abs(fx_diff)), "credit": "0", "debit_base": abs(fx_diff), "credit_base": Decimal("0")})
            await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=alloc_date, document_date=alloc_date, description=f"Apply customer credit {pm.number}", reference=pm.number or pm.id, currency="USD", lines_spec=lines_spec, source_type="RECEIPT_ALLOC", source_id=f"{pm.id}-{uuid.uuid4().hex[:6]}", source_no=pm.number or pm.id)
            pm.allocated = Decimal(str(pm.allocated)) + sum_alloc
            pm.unapplied = unapp - sum_alloc
            pm.allocations = [*(pm.allocations or []), *dtos]
            pm.version += 1
        return 200, _serialize_payment(pm)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


# --- Supplier Payments (`SCR-12`, `AT-AP-02..04`) ---

@router.get("/supplier-payments")
async def list_supplier_payments(status: str | None = None, party_id: str | None = None, date_from: str | None = None, date_to: str | None = None, search: str | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("ap.payment.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(PartyPaymentModel).where(PartyPaymentModel.company_id == ctx.company.id, PartyPaymentModel.side == "AP").order_by(PartyPaymentModel.date.desc()))).all())
    sups = {s.id: s.bank for s in (await db.scalars(select(PartyModel).where(PartyModel.company_id == ctx.company.id, PartyModel.kind == "SUPPLIER"))).all()}
    q = (search or "").strip().lower()
    out = [
        _serialize_payment(r, sups.get(r.party_id))
        for r in rows
        if (not status or r.status == status.upper()) and (not party_id or r.party_id == party_id) and (not date_from or r.date >= date_from) and (not date_to or r.date <= date_to) and (not q or q in f"{r.number or ''} {r.party_name} {r.reference}".lower())
    ]
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/supplier-payments/{pmt_id}")
async def get_supplier_payment(pmt_id: str, ctx: RequestContext = Depends(require_permission("ap.payment.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    pm = await db.get(PartyPaymentModel, pmt_id)
    if not pm or pm.company_id != ctx.company.id or pm.side != "AP":
        raise AppError(404, "NOT_FOUND", "Supplier payment not found.")
    sup = await db.get(PartyModel, pm.party_id)
    return _serialize_payment(pm, sup.bank if sup else None)


@router.post("/supplier-payments", status_code=201)
async def create_supplier_payment(body: PartyPaymentIn, ctx: RequestContext = Depends(require_permission("ap.payment.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    sup = await db.get(PartyModel, body.party_id)
    cb = await db.get(CashBankAccountModel, body.account_id)
    if not sup or sup.kind != "SUPPLIER" or not cb:
        raise AppError(422, "VALIDATION_ERROR", "Supplier or account not found.")
    if sup.status != "VERIFIED" or (sup.bank and sup.bank.get("pending")):
        raise AppError(422, "SUPPLIER_NOT_VERIFIED", "Supplier is not verified or has a pending bank-details change (BR-AP-004/005).")

    amt = quantize_money(body.amount, cb.currency)
    rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, body.date) if cb.currency != ctx.company.base_currency else Decimal("1")
    dtos, sum_alloc, _ = await _validate_and_apply_allocations(db, ctx.company.id, "AP", "", "", body.date, amt, body.allocations, apply_to_invoices=False)
    if sum_alloc != amt:
        raise AppError(422, "VALIDATION_ERROR", "Supplier payments must be fully allocated to open bills.")

    pm = PartyPaymentModel(
        id=f"pmt-ap-{uuid.uuid4().hex[:10]}",
        company_id=ctx.company.id,
        side="AP",
        party_id=sup.id,
        party_name=sup.name,
        party_name_km=sup.name_km or sup.name,
        date=body.date,
        account_id=cb.id,
        method=body.method.upper(),
        currency=cb.currency,
        exchange_rate=rate,
        amount=amt,
        amount_base=convert_to_base(amt, rate, ctx.company.base_currency),
        allocated=sum_alloc,
        unapplied=Decimal("0"),
        reference=body.reference.strip(),
        status="DRAFT",
        allocations=dtos,
        preparer_id=ctx.user.id,
        preparer_name=ctx.user.full_name,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(pm)
    await db.commit()
    return _serialize_payment(pm, sup.bank)


@router.patch("/supplier-payments/{pmt_id}")
async def update_supplier_payment(pmt_id: str, body: PartyPaymentIn, request: Request, ctx: RequestContext = Depends(require_permission("ap.payment.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    pm = await db.get(PartyPaymentModel, pmt_id)
    if not pm or pm.company_id != ctx.company.id or pm.status not in {"DRAFT", "REJECTED"}:
        raise AppError(409, "INVALID_STATE_TRANSITION", "Only draft supplier payments can be edited.")
    check_version(request, pm.version)
    amt = quantize_money(body.amount, pm.currency)
    dtos, sum_alloc, _ = await _validate_and_apply_allocations(db, ctx.company.id, "AP", pm.id, "", body.date, amt, body.allocations, apply_to_invoices=False)
    pm.date = body.date
    pm.account_id = body.account_id
    pm.method = body.method.upper()
    pm.amount = amt
    pm.allocated = sum_alloc
    pm.allocations = dtos
    pm.reference = body.reference.strip()
    pm.status = "DRAFT"
    pm.version += 1
    await db.commit()
    sup = await db.get(PartyModel, pm.party_id)
    return _serialize_payment(pm, sup.bank if sup else None)


@router.post("/supplier-payments/{pmt_id}/submit")
async def submit_supplier_payment(pmt_id: str, ctx: RequestContext = Depends(require_permission("ap.payment.submit", "ap.payment.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    pm = await db.get(PartyPaymentModel, pmt_id)
    if not pm or pm.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Payment not found.")
    sup = await db.get(PartyModel, pm.party_id)
    if not sup or sup.status != "VERIFIED" or (sup.bank and sup.bank.get("pending")):
        raise AppError(422, "SUPPLIER_NOT_VERIFIED", "Supplier is unverified or has a pending bank-details change.")
    pm.approval_steps = [{"step": 1, "role": "FINMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None}]
    pm.status = "SUBMITTED"
    pm.version += 1
    await db.commit()
    return _serialize_payment(pm, sup.bank)


@router.post("/supplier-payments/{pmt_id}/cancel")
async def cancel_supplier_payment(pmt_id: str, ctx: RequestContext = Depends(require_permission("ap.payment.create")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    pm = await db.get(PartyPaymentModel, pmt_id)
    if not pm or pm.company_id != ctx.company.id or pm.status == "PAID":
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot cancel released payment.")
    pm.status = "CANCELLED"
    pm.version += 1
    await db.commit()
    return _serialize_payment(pm)


@router.post("/supplier-payments/{pmt_id}/approve")
async def approve_supplier_payment(pmt_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("ap.payment.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        pm = await db.get(PartyPaymentModel, pmt_id)
        if not pm or pm.company_id != ctx.company.id or pm.status != "SUBMITTED":
            raise AppError(409, "INVALID_STATE_TRANSITION", "Payment is not awaiting approval.")
        check_sod_and_limit(actor=ctx.user, preparer_id=pm.preparer_id, amount_base=Decimal(str(pm.amount_base)), reduced_sod=ctx.company.reduced_sod)
        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "Comment required.")
            pm.status = "REJECTED"
            pm.approval_steps = [{"step": 1, "role": "FINMGR", "approver_name": ctx.user.full_name, "status": "REJECTED", "acted_at": _now_iso(), "comment": body.comment}]
        else:
            pm.status = "APPROVED"
            pm.approval_steps = [{"step": 1, "role": "FINMGR", "approver_name": ctx.user.full_name, "status": "APPROVED", "acted_at": _now_iso(), "comment": body.comment}]
        pm.version += 1
        sup = await db.get(PartyModel, pm.party_id)
        return 200, _serialize_payment(pm, sup.bank if sup else None)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/supplier-payments/{pmt_id}/release")
async def release_supplier_payment(pmt_id: str, body: ReleaseBody, request: Request, ctx: RequestContext = Depends(require_permission("ap.payment.release")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        pm = await db.scalar(select(PartyPaymentModel).where(PartyPaymentModel.id == pmt_id, PartyPaymentModel.side == "AP").with_for_update())
        if not pm or pm.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Payment not found.")
        if pm.status == "PAID":
            raise AppError(409, "ALREADY_RELEASED", f"Payment {pm.number} has already been released.")
        if pm.status != "APPROVED":
            # AT-AP-02: Unapproved payment release rejected with PAYMENT_NOT_APPROVED
            raise AppError(409, "PAYMENT_NOT_APPROVED", "Supplier payment must be APPROVED before release (AT-AP-02).")
        check_sod_and_limit(actor=ctx.user, preparer_id=pm.preparer_id, amount_base=Decimal(str(pm.amount_base)), reduced_sod=ctx.company.reduced_sod)

        sup = await db.get(PartyModel, pm.party_id)
        cb = await db.get(CashBankAccountModel, pm.account_id)
        if not sup or sup.status != "VERIFIED" or (sup.bank and sup.bank.get("pending")) or not cb:
            raise AppError(422, "SUPPLIER_NOT_VERIFIED", "Supplier or bank details are not verified.")

        rate = await lookup_rate(db, ctx.company.id, cb.currency, ctx.company.base_currency, pm.date) if cb.currency != ctx.company.base_currency else Decimal("1")
        amt = Decimal(str(pm.amount))
        amt_base = convert_to_base(amt, rate, ctx.company.base_currency)
        spv_no = await next_document_number(db, ctx.company.id, "SPV", pm.date)

        allocs_in = [AllocationIn(invoice_id=a["invoice_id"], amount=a["amount"]) for a in (pm.allocations or [])]
        dtos, _, ap_clear_base = await _validate_and_apply_allocations(db, ctx.company.id, "AP", pm.id, spv_no, pm.date, amt, allocs_in, apply_to_invoices=True)

        lines_spec: list[dict[str, Any]] = [
            {"account_id": "acc-2100", "currency": cb.currency, "rate": rate, "debit": fmt_money(amt, cb.currency), "credit": "0", "debit_base": ap_clear_base, "credit_base": Decimal("0"), "party_type": "SUPPLIER", "party_id": sup.id},
            {"account_id": cb.gl_account_id, "currency": cb.currency, "rate": rate, "debit": "0", "credit": fmt_money(amt, cb.currency), "debit_base": Decimal("0"), "credit_base": amt_base, "branch_id": cb.branch_id},
        ]
        fx_diff = ap_clear_base - amt_base
        if fx_diff > Decimal("0"):
            lines_spec.append({"account_id": "acc-7300", "debit": "0", "credit": fmt_money(fx_diff), "debit_base": Decimal("0"), "credit_base": fx_diff})
        elif fx_diff < Decimal("0"):
            lines_spec.append({"account_id": "acc-8310", "debit": fmt_money(abs(fx_diff)), "credit": "0", "debit_base": abs(fx_diff), "credit_base": Decimal("0")})

        j = await create_and_post_system_journal(db, company=ctx.company, actor=ctx.user, posting_date=pm.date, document_date=pm.date, description=f"Supplier payment {spv_no} — {sup.name}", reference=body.bank_reference.strip() or spv_no, currency=cb.currency, lines_spec=lines_spec, source_type="SUPPLIER_PAYMENT", source_id=pm.id, source_no=spv_no)
        pm.number = spv_no
        pm.status = "PAID"
        pm.bank_reference = body.bank_reference.strip()
        pm.allocations = dtos
        pm.journal_id = j.id
        pm.journal_no = j.journal_no
        pm.version += 1
        pm.history = [*(pm.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "RELEASED", "comment": body.bank_reference.strip()}]
        return 200, _serialize_payment(pm, sup.bank)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)
