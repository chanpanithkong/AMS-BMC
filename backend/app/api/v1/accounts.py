"""Chart of Accounts API (`SCR-03`, `BR-COA-001..004`, `AT-COA-01..03`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.decimal_math import fmt_money
from app.core.deps import RequestContext, check_version, paginate_items, require_permission
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, JournalEntryModel, JournalLineModel
from app.services.audit_service import record_audit_log

router = APIRouter(prefix="/accounts", tags=["Chart of Accounts"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AccountInputBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str | None = None
    name: str | None = None
    name_km: str | None = None
    description: str | None = None
    type: str | None = None
    category: str | None = None
    parent_id: str | None = None
    normal_balance: str | None = None
    is_posting: bool | None = None
    is_control: bool | None = None
    control_module: str | None = None
    is_sensitive: bool | None = None
    currency: str | None = None
    cash_flow_class: str | None = None
    statement_mapping: str | None = None
    effective_from: str | None = None
    effective_to: str | None = None


class ChangeDecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str  # "approve" | "reject"


async def _account_balances_and_usage(db: AsyncSession, company_id: str) -> tuple[dict[str, Decimal], set[str]]:
    all_j = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == company_id))).all())
    bals: dict[str, Decimal] = {}
    used: set[str] = set()
    accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == company_id))).all()}
    for j in all_j:
        for ln in j.lines:
            used.add(ln.account_id)
            if j.status == "POSTED":
                acc = accts.get(ln.account_id)
                sign = Decimal("1") if (acc and acc.normal_balance == "DEBIT") else Decimal("-1")
                bals[ln.account_id] = bals.get(ln.account_id, Decimal("0")) + (Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))) * sign
    return bals, used


def _serialize_account(
    acc: AccountModel,
    include_balance: bool = False,
    bals: dict[str, Decimal] | None = None,
    used: set[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": acc.id,
        "code": acc.code,
        "name": acc.name,
        "name_km": acc.name_km or "",
        "type": acc.type,
        "category": acc.category,
        "parent_id": acc.parent_id,
        "normal_balance": acc.normal_balance,
        "is_posting": acc.is_posting,
        "is_control": acc.is_control,
        "control_module": acc.control_module,
        "is_contra": acc.is_contra,
        "is_sensitive": acc.is_sensitive,
        "currency": acc.currency,
        "cash_flow_class": acc.cash_flow_class,
        "statement_mapping": acc.statement_line,
        "effective_from": acc.effective_from,
        "effective_to": acc.effective_to,
        "is_active": acc.is_active,
        "pending_change": acc.pending_change,
        "version": acc.version,
    }
    if used is not None:
        out["in_use"] = acc.id in used
    if include_balance and bals is not None:
        out["balance"] = fmt_money(bals.get(acc.id, Decimal("0")), "USD")
    return out


@router.get("")
async def list_accounts(
    type: str | None = None,
    category: str | None = None,
    active: bool | None = None,
    posting: bool | None = None,
    control: bool | None = None,
    include_balance: bool = False,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = 200,
    ctx: RequestContext = Depends(require_permission("coa.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    can_sensitive = has_permission(ctx.user.permissions, "coa.sensitive.view")
    rows = list((await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id).order_by(AccountModel.code.asc()))).all())

    bals, used = await _account_balances_and_usage(db, ctx.company.id) if include_balance else ({}, set())
    if not include_balance:
        used_rows = list((await db.scalars(select(JournalLineModel.account_id).where(JournalLineModel.company_id == ctx.company.id).distinct())).all())
        used = set(used_rows)

    q = (search or "").strip().lower()
    filtered = []
    for a in rows:
        if a.is_sensitive and not can_sensitive:
            continue
        if type and a.type != type.upper():
            continue
        if category and a.category != category:
            continue
        if active is not None and a.is_active != active:
            continue
        if posting is not None and a.is_posting != posting:
            continue
        if control is not None and a.is_control != control:
            continue
        if q and q not in f"{a.code} {a.name} {a.name_km}".lower():
            continue
        filtered.append(_serialize_account(a, include_balance=include_balance, bals=bals, used=used))

    return paginate_items(filtered, cursor=cursor, limit=limit)


@router.get("/{account_id}")
async def get_account(
    account_id: str,
    ctx: RequestContext = Depends(require_permission("coa.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = await db.get(AccountModel, account_id)
    if not acc or acc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Account not found.")
    if acc.is_sensitive and not has_permission(ctx.user.permissions, "coa.sensitive.view"):
        raise AppError(404, "NOT_FOUND", "Account not found.")
    bals, used = await _account_balances_and_usage(db, ctx.company.id)
    return _serialize_account(acc, include_balance=True, bals=bals, used=used)


@router.get("/{account_id}/history")
async def get_account_history(
    account_id: str,
    ctx: RequestContext = Depends(require_permission("coa.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = await db.get(AccountModel, account_id)
    if not acc or acc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Account not found.")
    return {"data": acc.history or []}


@router.post("", status_code=201)
async def create_account(
    body: AccountInputBody,
    ctx: RequestContext = Depends(require_permission("coa.create")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    code = (body.code or "").strip()
    if not code or not code.isdigit() or not (4 <= len(code) <= 8):
        raise AppError(422, "VALIDATION_ERROR", "Account code must be 4–8 digits.", [{"field": "code", "issue": "format", "message": "Account code must be 4–8 digits."}])
    if not (body.name or "").strip():
        raise AppError(422, "VALIDATION_ERROR", "Account name is required.", [{"field": "name", "issue": "required", "message": "Enter account name."}])

    dup = await db.scalar(select(AccountModel).where(AccountModel.company_id == ctx.company.id, AccountModel.code == code))
    if dup:
        raise AppError(409, "DUPLICATE_CODE", f"Account code {code} already exists.")

    acc_type = (body.type or "EXPENSE").upper()
    if body.parent_id:
        parent = await db.get(AccountModel, body.parent_id)
        if not parent or parent.company_id != ctx.company.id:
            raise AppError(422, "VALIDATION_ERROR", "Parent account not found.", [{"field": "parent_id", "issue": "not_found", "message": "Parent account not found."}])
        if parent.type != acc_type:
            raise AppError(422, "VALIDATION_ERROR", "Child account type must match parent account type (BR-COA-003).", [{"field": "parent_id", "issue": "type_mismatch", "message": "Account type must match parent."}])

    if body.is_control and not body.control_module:
        raise AppError(422, "VALIDATION_ERROR", "Control accounts must specify a control_module.", [{"field": "control_module", "issue": "required", "message": "Select control module."}])
    if body.effective_from and body.effective_to and body.effective_to < body.effective_from:
        raise AppError(422, "VALIDATION_ERROR", "effective_to cannot precede effective_from.", [{"field": "effective_to", "issue": "range", "message": "End date must be >= start date."}])

    normal = (body.normal_balance or ("DEBIT" if acc_type in {"ASSET", "EXPENSE"} else "CREDIT")).upper()
    acc = AccountModel(
        id=f"acc-{code}",
        company_id=ctx.company.id,
        code=code,
        name=body.name.strip(),
        name_km=(body.name_km or "").strip(),
        type=acc_type,
        category=(body.category or acc_type.title()).strip(),
        parent_id=body.parent_id,
        normal_balance=normal,
        is_posting=True if body.is_posting is None else body.is_posting,
        is_control=bool(body.is_control),
        control_module=body.control_module if body.is_control else None,
        is_contra=(normal != ("DEBIT" if acc_type in {"ASSET", "EXPENSE"} else "CREDIT")),
        is_sensitive=bool(body.is_sensitive),
        currency=body.currency or None,
        cash_flow_class=body.cash_flow_class or None,
        statement_line=body.statement_mapping or None,
        effective_from=body.effective_from,
        effective_to=body.effective_to,
        is_active=True,
        history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(acc)
    await record_audit_log(db, event_type="accounts.create", entity_type="accounts", entity_id=acc.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, changes=[{"field": "code", "before": None, "after": code}])
    await db.commit()
    return _serialize_account(acc, include_balance=True, bals={}, used=set())


@router.patch("/{account_id}")
async def update_account(
    account_id: str,
    body: AccountInputBody,
    request: Request,
    ctx: RequestContext = Depends(require_permission("coa.edit")),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    acc = await db.get(AccountModel, account_id)
    if not acc or acc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Account not found.")
    check_version(request, acc.version)

    bals, used = await _account_balances_and_usage(db, ctx.company.id)
    is_used = acc.id in used
    changes_dict = body.model_dump(exclude_unset=True)

    # Used account critical changes require approval unless user holds coa.approve and is Owner
    critical_changed = is_used and any(k in changes_dict for k in ("type", "normal_balance", "is_posting", "is_control", "control_module"))
    if critical_changed and not ("OWNER" in (ctx.user.base_roles or [])):
        acc.pending_change = {
            "requested_by_id": ctx.user.id,
            "requested_by_name": ctx.user.full_name,
            "requested_at": _now_iso(),
            "fields": changes_dict,
        }
        acc.history = [*(acc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CHANGE_REQUESTED", "comment": None}]
        acc.version += 1
        await db.commit()
        return JSONResponse(status_code=202, content=_serialize_account(acc, include_balance=True, bals=bals, used=used))

    old_name = acc.name
    if body.name is not None and body.name.strip():
        acc.name = body.name.strip()
    if body.name_km is not None:
        acc.name_km = body.name_km.strip()
    if body.category is not None:
        acc.category = body.category.strip()
    if body.is_sensitive is not None:
        acc.is_sensitive = body.is_sensitive
    if "statement_mapping" in changes_dict:
        acc.statement_line = body.statement_mapping
    if "currency" in changes_dict:
        acc.currency = body.currency
    if "cash_flow_class" in changes_dict:
        acc.cash_flow_class = body.cash_flow_class
    if "effective_from" in changes_dict:
        acc.effective_from = body.effective_from
    if "effective_to" in changes_dict:
        acc.effective_to = body.effective_to

    acc.version += 1
    comment = f"{old_name} → {acc.name}" if old_name != acc.name else None
    acc.history = [*(acc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "EDITED", "comment": comment}]
    await record_audit_log(
        db,
        event_type="accounts.edit",
        entity_type="accounts",
        entity_id=acc.id,
        user_id=ctx.user.id,
        user_name=ctx.user.full_name,
        company_id=ctx.company.id,
        changes=[{"field": "name", "before": old_name, "after": acc.name}] if old_name != acc.name else [],
    )
    await db.commit()
    return JSONResponse(status_code=200, content=_serialize_account(acc, include_balance=True, bals=bals, used=used))


@router.post("/{account_id}/change-decision")
async def decide_account_change(
    account_id: str,
    body: ChangeDecisionBody,
    ctx: RequestContext = Depends(require_permission("coa.approve")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = await db.get(AccountModel, account_id)
    if not acc or acc.company_id != ctx.company.id or not acc.pending_change:
        raise AppError(404, "NOT_FOUND", "No pending change found on account.")
    if acc.pending_change.get("requested_by_id") == ctx.user.id and not ctx.company.reduced_sod:
        raise AppError(403, "SOD_VIOLATION", "You requested this account change and cannot approve it.")

    if body.action == "approve":
        fields = acc.pending_change.get("fields") or {}
        for k, v in fields.items():
            if k == "statement_mapping":
                acc.statement_line = v
            elif hasattr(acc, k) and v is not None:
                setattr(acc, k, v)
        acc.history = [*(acc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "APPROVED", "comment": None}]
    else:
        acc.history = [*(acc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "REJECTED", "comment": None}]

    acc.pending_change = None
    acc.version += 1
    bals, used = await _account_balances_and_usage(db, ctx.company.id)
    await db.commit()
    return _serialize_account(acc, include_balance=True, bals=bals, used=used)


@router.post("/{account_id}/deactivate")
async def deactivate_account(
    account_id: str,
    ctx: RequestContext = Depends(require_permission("coa.edit")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = await db.get(AccountModel, account_id)
    if not acc or acc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Account not found.")
    bals, used = await _account_balances_and_usage(db, ctx.company.id)
    if bals.get(acc.id, Decimal("0")) != Decimal("0"):
        raise AppError(409, "INVALID_STATE_TRANSITION", "Cannot deactivate an account with a non-zero balance (BR-COA-004).")
    acc.is_active = False
    acc.version += 1
    acc.history = [*(acc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "DEACTIVATED", "comment": None}]
    await db.commit()
    return _serialize_account(acc, include_balance=True, bals=bals, used=used)


@router.post("/{account_id}/activate")
async def activate_account(
    account_id: str,
    ctx: RequestContext = Depends(require_permission("coa.edit")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = await db.get(AccountModel, account_id)
    if not acc or acc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Account not found.")
    acc.is_active = True
    acc.version += 1
    acc.history = [*(acc.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "ACTIVATED", "comment": None}]
    bals, used = await _account_balances_and_usage(db, ctx.company.id)
    await db.commit()
    return _serialize_account(acc, include_balance=True, bals=bals, used=used)


@router.delete("/{account_id}", status_code=204)
async def delete_account(
    account_id: str,
    ctx: RequestContext = Depends(require_permission("coa.edit")),
    db: AsyncSession = Depends(get_db),
) -> Response:
    acc = await db.get(AccountModel, account_id)
    if not acc or acc.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Account not found.")
    _, used = await _account_balances_and_usage(db, ctx.company.id)
    has_child = await db.scalar(select(AccountModel).where(AccountModel.parent_id == acc.id))
    if acc.id in used or has_child:
        raise AppError(409, "ACCOUNT_IN_USE", "Account has postings or child accounts and cannot be deleted (BR-COA-004).")
    await db.delete(acc)
    await db.commit()
    return Response(status_code=204)
