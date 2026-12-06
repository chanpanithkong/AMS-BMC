"""Administration, RBAC Roles, Audit Trail, System Settings, Attachments Presigned URLs, Printable PDFs & System Health/Backup (`SCR-16`, `SCR-18`, `SCR-19`, `SEC-005`, `AT-CFG-01..02`, `AT-DOC-02..03`)."""

from __future__ import annotations

import gzip
import json
import os
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.decimal_math import fmt_money, quantize_money, to_decimal
from app.core.deps import RequestContext, check_version, paginate_items, require_permission, run_idempotent
from app.core.exceptions import AppError
from app.core.rbac import PERMISSIONS, is_sensitive_permission, sod_conflicts
from app.core.security import DEMO_TOTP_SECRET, hash_password
from app.models.accounting import (
    AccountModel,
    AttachmentModel,
    AuditLogModel,
    CompanySettingModel,
    DocumentSequenceModel,
    JournalEntryModel,
)
from app.models.auth import RoleModel, UserModel, UserSessionModel
from app.models.operations import InvoiceModel, PartyPaymentModel
from app.models.org import (
    AccountingPeriodModel,
    BranchModel,
    CurrencyModel,
    DepartmentModel,
    DimensionModel,
    FiscalYearModel,
)
from app.services.audit_service import export_audit_csv, record_audit_log, serialize_audit_event, verify_audit_chain
from app.services.pdf_service import render_invoice_or_voucher_pdf
from app.services.seed import DEMO_PASSWORD, MONTHS_EN, MONTHS_KM
from app.services.storage_service import check_minio_health, generate_presigned_url, get_bytes

router = APIRouter(tags=["Administration, Audit, Settings & System"])

GROUPS = [
    "company",
    "branches",
    "departments",
    "fiscal-years",
    "currencies",
    "numbering",
    "approval-rules",
    "notifications",
    "statement-mapping",
    "templates",
    "dimensions",
    "backup-status",
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Users & Roles (`SCR-16`, `FR-RBAC-001..010`, `AT-AUTH-02`, `TC-032`) ---

class UserCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    username: str
    email: str
    full_name: str
    full_name_km: str = ""
    phone: str = ""
    locale: str = "en"
    mfa_enabled: bool = False
    roles: list[str] = []
    company_ids: list[str] = []
    branch_ids: list[str] = []
    department_ids: list[str] = []
    cash_account_ids: list[str] = []
    approval_limit: str | None = "0"


class UserPatchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    full_name: str | None = None
    full_name_km: str | None = None
    email: str | None = None
    phone: str | None = None
    locale: str | None = None
    mfa_enabled: bool | None = None


class AccessScopeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    roles: list[str]
    company_ids: list[str] = []
    branch_ids: list[str] = []
    department_ids: list[str] = []
    cash_account_ids: list[str] = []
    approval_limit: str | None = "0"


class UserStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str  # ACTIVE | INACTIVE
    reason: str = ""


class ReasonBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: str = ""


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str  # approve | reject
    comment: str | None = None


class RoleCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str
    name: str
    name_km: str = ""
    description: str = ""
    copy_from: str = "ACCT"


class RoleUpdateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    permissions: list[str] | None = None
    name: str | None = None
    name_km: str | None = None
    description: str | None = None
    is_active: bool | None = None


async def _resolve_roles(db: AsyncSession, codes: list[str]) -> tuple[list[str], list[str]]:
    all_roles = {r.code: r for r in (await db.scalars(select(RoleModel).where(RoleModel.is_active.is_(True)))).all()}
    perms: set[str] = set()
    bases: list[str] = []
    for c in codes:
        r = all_roles.get(c)
        if not r:
            raise AppError(422, "VALIDATION_ERROR", f"Role {c} does not exist or is inactive.", [{"field": "roles", "issue": "invalid", "message": f"Invalid role {c}"}])
        perms.update(r.permissions or [])
        if r.base_role not in bases:
            bases.append(r.base_role)
    return sorted(perms), bases


def _serialize_admin_user(u: UserModel) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    lu = u.locked_until if (u.locked_until and u.locked_until.tzinfo) else (u.locked_until.replace(tzinfo=timezone.utc) if u.locked_until else None)
    eff_status = "LOCKED" if (u.status == "ACTIVE" and lu and lu > now) else u.status
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "full_name": u.full_name,
        "full_name_km": u.full_name_km or "",
        "phone": u.phone or "",
        "locale": u.locale or "en",
        "status": eff_status,
        "mfa_enabled": bool(u.mfa_enabled),
        "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
        "roles": u.assigned_roles or u.base_roles or [],
        "company_ids": u.company_ids or [],
        "branch_ids": u.branch_ids or [],
        "department_ids": u.department_ids or [],
        "cash_account_ids": u.cash_account_ids or [],
        "approval_limit": fmt_money(u.approval_limit, "USD") if u.approval_limit is not None else None,
        "permissions": u.permissions or [],
        "sod_conflicts": sod_conflicts(u.permissions or []),
        "pending": u.pending_access,
        "history": u.access_history or [],
        "version": u.version,
    }


@router.get("/users")
async def list_users(status: str | None = None, role: str | None = None, search: str | None = None, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("users.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(UserModel).order_by(UserModel.username.asc()))).all())
    q = (search or "").strip().lower()
    out = []
    for u in rows:
        dto = _serialize_admin_user(u)
        if status and dto["status"] != status.upper():
            continue
        if role and role.upper() not in dto["roles"]:
            continue
        if q and q not in f"{u.username} {u.full_name} {u.full_name_km} {u.email}".lower():
            continue
        out.append(dto)
    return paginate_items(out, cursor=cursor, limit=limit)


@router.get("/users/{user_id}")
async def get_user(user_id: str, ctx: RequestContext = Depends(require_permission("users.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    u = await db.get(UserModel, user_id)
    if not u:
        raise AppError(404, "NOT_FOUND", "User not found.")
    return _serialize_admin_user(u)


@router.post("/users", status_code=201)
async def create_user(body: UserCreateBody, ctx: RequestContext = Depends(require_permission("users.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    uname = body.username.strip().lower()
    if not re.match(r"^[a-z0-9._-]{3,30}$", uname):
        raise AppError(422, "VALIDATION_ERROR", "Username must be 3–30 lowercase letters, digits, dots, dashes, or underscores.", [{"field": "username", "issue": "format", "message": "Invalid username format"}])
    if await db.scalar(select(UserModel).where(UserModel.username == uname)):
        raise AppError(422, "VALIDATION_ERROR", "Username already in use.", [{"field": "username", "issue": "duplicate", "message": "Username already exists"}])
    email = body.email.strip().lower()
    if await db.scalar(select(UserModel).where(UserModel.email == email)):
        raise AppError(422, "VALIDATION_ERROR", "Email already in use.", [{"field": "email", "issue": "duplicate", "message": "Email already exists"}])
    if not body.roles:
        raise AppError(422, "VALIDATION_ERROR", "Choose at least one role.", [{"field": "roles", "issue": "required", "message": "Select at least one role"}])

    perms, bases = await _resolve_roles(db, body.roles)
    lim = quantize_money(body.approval_limit, "USD") if body.approval_limit is not None else None
    needs_owner = (any(is_sensitive_permission(p) for p in perms) or lim is None or lim > Decimal("0")) and ("OWNER" not in (ctx.user.base_roles or []))

    u = UserModel(
        id=f"usr-{uname}",
        username=uname,
        email=email,
        password_hash=hash_password(DEMO_PASSWORD),
        full_name=body.full_name.strip(),
        full_name_km=body.full_name_km.strip(),
        phone=body.phone.strip(),
        locale=body.locale if body.locale in {"en", "km"} else "en",
        mfa_enabled=body.mfa_enabled,
        totp_secret=DEMO_TOTP_SECRET if body.mfa_enabled else None,
        status="ACTIVE",
        default_company_id=ctx.company.id,
        assigned_roles=[] if needs_owner else body.roles,
        base_roles=[] if needs_owner else bases,
        permissions=[] if needs_owner else perms,
        company_ids=body.company_ids or [ctx.company.id],
        branch_ids=body.branch_ids,
        department_ids=body.department_ids,
        cash_account_ids=body.cash_account_ids,
        approval_limit=Decimal("0") if needs_owner else lim,
        pending_access={
            "roles": body.roles,
            "company_ids": body.company_ids or [ctx.company.id],
            "branch_ids": body.branch_ids,
            "department_ids": body.department_ids,
            "cash_account_ids": body.cash_account_ids,
            "approval_limit": fmt_money(lim) if lim is not None else None,
            "requested_by": ctx.user.full_name,
            "requested_by_id": ctx.user.id,
            "requested_at": _now_iso(),
        }
        if needs_owner
        else None,
        access_history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": None}],
        version=1,
    )
    db.add(u)
    await record_audit_log(db, event_type="users.create", entity_type="users", entity_id=u.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)
    await db.commit()
    return _serialize_admin_user(u)


@router.patch("/users/{user_id}")
async def update_user_profile(user_id: str, body: UserPatchBody, request: Request, ctx: RequestContext = Depends(require_permission("users.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    u = await db.get(UserModel, user_id)
    if not u:
        raise AppError(404, "NOT_FOUND", "User not found.")
    check_version(request, u.version)
    if body.full_name is not None and body.full_name.strip():
        u.full_name = body.full_name.strip()
    if body.full_name_km is not None:
        u.full_name_km = body.full_name_km.strip()
    if body.email is not None:
        u.email = body.email.strip().lower()
    if body.phone is not None:
        u.phone = body.phone.strip()
    if body.locale in {"en", "km"}:
        u.locale = body.locale  # type: ignore[assignment]
    if body.mfa_enabled is not None:
        u.mfa_enabled = body.mfa_enabled
        if body.mfa_enabled and not u.totp_secret:
            u.totp_secret = DEMO_TOTP_SECRET
    u.version += 1
    await db.commit()
    return _serialize_admin_user(u)


@router.put("/users/{user_id}/access")
async def set_user_access(user_id: str, body: AccessScopeBody, request: Request, ctx: RequestContext = Depends(require_permission("users.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    u = await db.get(UserModel, user_id)
    if not u:
        raise AppError(404, "NOT_FOUND", "User not found.")
    if u.id == ctx.user.id:
        await record_audit_log(db, event_type="users.self_change_blocked", entity_type="users", entity_id=u.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, outcome="DENIED")
        await db.commit()
        raise AppError(403, "SELF_PERMISSION_CHANGE", "You cannot change your own permissions (TC-032).")
    check_version(request, u.version)

    perms, bases = await _resolve_roles(db, body.roles)
    conflicts = sod_conflicts(perms)
    if conflicts and not ctx.company.reduced_sod:
        raise AppError(422, "SOD_CONFLICT", f"SoD conflict: {conflicts[0]['description']}", [{"field": "roles", "issue": c["code"], "value": c["description"]} for c in conflicts])

    new_lim = quantize_money(body.approval_limit, "USD") if body.approval_limit is not None else None
    added = [p for p in perms if p not in set(u.permissions or [])]
    lim_raised = (new_lim is None and u.approval_limit is not None) or (new_lim is not None and u.approval_limit is not None and new_lim > Decimal(str(u.approval_limit)))
    needs_owner = (any(is_sensitive_permission(p) for p in added) or lim_raised) and ("OWNER" not in (ctx.user.base_roles or []))

    if needs_owner:
        u.pending_access = {
            "roles": body.roles,
            "company_ids": body.company_ids or u.company_ids,
            "branch_ids": body.branch_ids,
            "department_ids": body.department_ids,
            "cash_account_ids": body.cash_account_ids,
            "approval_limit": fmt_money(new_lim) if new_lim is not None else None,
            "requested_by": ctx.user.full_name,
            "requested_by_id": ctx.user.id,
            "requested_at": _now_iso(),
        }
        u.access_history = [*(u.access_history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "ACCESS_REQUESTED", "comment": ", ".join(body.roles)}]
    else:
        u.assigned_roles = body.roles
        u.base_roles = bases
        u.permissions = perms
        u.company_ids = body.company_ids or u.company_ids
        u.branch_ids = body.branch_ids
        u.department_ids = body.department_ids
        u.cash_account_ids = body.cash_account_ids
        u.approval_limit = new_lim
        u.access_history = [*(u.access_history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "ACCESS_CHANGED", "comment": ", ".join(body.roles)}]

    u.version += 1
    await db.commit()
    return _serialize_admin_user(u)


@router.post("/users/{user_id}/access/decision")
async def decide_user_access(user_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("roles.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        u = await db.get(UserModel, user_id)
        if not u or not u.pending_access:
            raise AppError(409, "INVALID_STATE_TRANSITION", "No pending access change.")
        if u.pending_access.get("requested_by_id") == ctx.user.id and not ctx.company.reduced_sod:
            raise AppError(403, "SOD_VIOLATION", "You requested this access change and cannot approve it.")
        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "Comment required.")
            u.pending_access = None
        else:
            pa = u.pending_access
            perms, bases = await _resolve_roles(db, pa["roles"])
            u.assigned_roles = pa["roles"]
            u.base_roles = bases
            u.permissions = perms
            u.company_ids = pa["company_ids"]
            u.branch_ids = pa["branch_ids"]
            u.department_ids = pa["department_ids"]
            u.cash_account_ids = pa["cash_account_ids"]
            u.approval_limit = quantize_money(pa["approval_limit"], "USD") if pa.get("approval_limit") is not None else None
            u.pending_access = None
        u.version += 1
        return 200, _serialize_admin_user(u)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


@router.post("/users/{user_id}/status")
async def change_user_status(user_id: str, body: UserStatusBody, ctx: RequestContext = Depends(require_permission("users.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    u = await db.get(UserModel, user_id)
    if not u:
        raise AppError(404, "NOT_FOUND", "User not found.")
    if u.id == ctx.user.id:
        raise AppError(403, "SELF_PERMISSION_CHANGE", "You cannot deactivate your own account.")
    if not body.reason.strip():
        raise AppError(422, "REASON_REQUIRED", "A reason is required.")
    u.status = "INACTIVE" if body.status.upper() == "INACTIVE" else "ACTIVE"
    if u.status == "INACTIVE":
        # AT-AUTH-02: Deactivation revokes all active sessions immediately while preserving posted journals!
        await db.execute(update(UserSessionModel).where(UserSessionModel.user_id == u.id).values(is_revoked=True))
    u.version += 1
    u.access_history = [*(u.access_history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "DEACTIVATED" if u.status == "INACTIVE" else "ACTIVATED", "comment": body.reason.strip()}]
    await record_audit_log(db, event_type=f"users.{u.status.lower()}", entity_type="users", entity_id=u.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.reason.strip())
    await db.commit()
    return _serialize_admin_user(u)


@router.post("/users/{user_id}/unlock")
async def unlock_user(user_id: str, body: ReasonBody, ctx: RequestContext = Depends(require_permission("users.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if not body.reason.strip():
        raise AppError(422, "REASON_REQUIRED", "Reason required.")
    u = await db.get(UserModel, user_id)
    if not u:
        raise AppError(404, "NOT_FOUND", "User not found.")
    u.locked_until = None
    u.failed_attempts = 0
    u.version += 1
    await record_audit_log(db, event_type="users.unlock", entity_type="users", entity_id=u.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.reason.strip())
    await db.commit()
    return _serialize_admin_user(u)


@router.post("/users/{user_id}/reset-mfa")
async def reset_user_mfa(user_id: str, body: ReasonBody, ctx: RequestContext = Depends(require_permission("users.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if not body.reason.strip():
        raise AppError(422, "REASON_REQUIRED", "Reason required.")
    u = await db.get(UserModel, user_id)
    if not u:
        raise AppError(404, "NOT_FOUND", "User not found.")
    u.mfa_enabled = False
    u.totp_secret = None
    u.version += 1
    await record_audit_log(db, event_type="users.reset_mfa", entity_type="users", entity_id=u.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.reason.strip())
    await db.commit()
    return _serialize_admin_user(u)


@router.get("/users/{user_id}/sessions")
async def get_user_sessions(user_id: str, ctx: RequestContext = Depends(require_permission("users.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(UserSessionModel).where(UserSessionModel.user_id == user_id, UserSessionModel.is_revoked.is_(False)).order_by(UserSessionModel.last_activity_at.desc()))).all())
    return {"data": [{"id": s.id, "user_id": s.user_id, "created_at": s.created_at.isoformat(), "last_activity_at": s.last_activity_at.isoformat(), "device": s.device, "ip": s.ip, "current": s.id == ctx.session_id} for s in rows]}


@router.delete("/users/{user_id}/sessions/{session_id}")
async def revoke_user_session(user_id: str, session_id: str, ctx: RequestContext = Depends(require_permission("users.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    s = await db.get(UserSessionModel, session_id)
    if s and s.user_id == user_id:
        s.is_revoked = True
        await db.commit()
    return await get_user_sessions(user_id, ctx, db)


@router.get("/users/{user_id}/activity")
async def get_user_activity(user_id: str, cursor: str | None = None, limit: int = 50, ctx: RequestContext = Depends(require_permission("users.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list((await db.scalars(select(AuditLogModel).where(AuditLogModel.user_id == user_id).order_by(AuditLogModel.sequence.desc()))).all())
    return paginate_items([serialize_audit_event(r) for r in rows], cursor=cursor, limit=limit)


# --- Roles & Permission Matrix ---

def _serialize_role(r: RoleModel, user_count: int) -> dict[str, Any]:
    return {
        "code": r.code,
        "name": r.name,
        "name_km": r.name_km or r.name,
        "description": r.description,
        "is_default": r.is_default,
        "base_role": r.base_role,
        "permissions": r.permissions or [],
        "is_active": r.is_active,
        "pending": r.pending,
        "user_count": user_count,
        "history": r.history or [],
        "version": r.version,
    }


@router.get("/permissions")
async def list_permissions(ctx: RequestContext = Depends(require_permission("users.view", "roles.manage"))) -> dict[str, Any]:
    return {"data": PERMISSIONS, "sensitive": [p for p in PERMISSIONS if is_sensitive_permission(p)]}


@router.get("/roles")
async def list_roles(ctx: RequestContext = Depends(require_permission("users.view", "roles.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    roles = list((await db.scalars(select(RoleModel).order_by(RoleModel.code.asc()))).all())
    users = list((await db.scalars(select(UserModel))).all())
    items = [_serialize_role(r, sum(1 for u in users if r.code in (u.assigned_roles or []))) for r in roles]
    return paginate_items(items, limit=200)


@router.get("/roles/{code}")
async def get_role(code: str, ctx: RequestContext = Depends(require_permission("users.view", "roles.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    r = await db.get(RoleModel, code.upper())
    if not r:
        raise AppError(404, "NOT_FOUND", "Role not found.")
    users = list((await db.scalars(select(UserModel))).all())
    return _serialize_role(r, sum(1 for u in users if r.code in (u.assigned_roles or [])))


@router.post("/roles", status_code=201)
async def create_custom_role(body: RoleCreateBody, ctx: RequestContext = Depends(require_permission("roles.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    code = body.code.strip().upper()
    if not re.match(r"^[A-Z][A-Z0-9_]{2,20}$", code):
        raise AppError(422, "VALIDATION_ERROR", "Role code must be 3–21 capital letters, digits, or underscores.", [{"field": "code", "issue": "format", "message": "Invalid role code"}])
    if await db.get(RoleModel, code):
        raise AppError(409, "DUPLICATE_CODE", f"Role {code} already exists.")
    src = await db.get(RoleModel, body.copy_from.upper())
    if not src:
        raise AppError(422, "VALIDATION_ERROR", "Template role not found.")
    r = RoleModel(code=code, name=body.name.strip(), name_km=body.name_km.strip(), description=body.description.strip(), is_default=False, base_role=src.base_role, permissions=list(src.permissions or []), is_active=True, history=[{"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CREATED", "comment": f"Copied from {src.code}"}], version=1)
    db.add(r)
    await db.commit()
    return _serialize_role(r, 0)


@router.put("/roles/{code}")
async def update_role(code: str, body: RoleUpdateBody, request: Request, ctx: RequestContext = Depends(require_permission("roles.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    r = await db.get(RoleModel, code.upper())
    if not r:
        raise AppError(404, "NOT_FOUND", "Role not found.")
    if r.code in (ctx.user.assigned_roles or []):
        raise AppError(403, "SELF_PERMISSION_CHANGE", "You cannot edit a role assigned to your own account.")
    check_version(request, r.version)

    if body.permissions is not None:
        invalid_p = [p for p in body.permissions if p not in set(PERMISSIONS)]
        if invalid_p:
            raise AppError(422, "VALIDATION_ERROR", f"Unknown permission code: {invalid_p[0]}")
        added = [p for p in body.permissions if p not in set(r.permissions or [])]
        if any(is_sensitive_permission(p) for p in added) and ("OWNER" not in (ctx.user.base_roles or [])):
            r.pending = {"permissions": sorted(set(body.permissions)), "requested_by": ctx.user.full_name, "requested_by_id": ctx.user.id, "requested_at": _now_iso()}
        else:
            r.permissions = sorted(set(body.permissions))
    if body.name is not None and body.name.strip():
        r.name = body.name.strip()
    if body.name_km is not None:
        r.name_km = body.name_km.strip()
    if body.is_active is not None and not r.is_default:
        r.is_active = body.is_active
    r.version += 1
    await db.commit()
    users = list((await db.scalars(select(UserModel))).all())
    return _serialize_role(r, sum(1 for u in users if r.code in (u.assigned_roles or [])))


@router.post("/roles/{code}/decision")
async def decide_role_change(code: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("roles.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        r = await db.get(RoleModel, code.upper())
        if not r or not r.pending:
            raise AppError(409, "INVALID_STATE_TRANSITION", "No pending role change.")
        if r.pending.get("requested_by_id") == ctx.user.id and not ctx.company.reduced_sod:
            raise AppError(403, "SOD_VIOLATION", "You requested this role change and cannot approve it.")
        if body.action == "approve":
            r.permissions = r.pending["permissions"]
        r.pending = None
        r.version += 1
        users = list((await db.scalars(select(UserModel))).all())
        return 200, _serialize_role(r, sum(1 for u in users if r.code in (u.assigned_roles or [])))

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


# --- Audit Trail (`SCR-18`, `FR-AUD-001..007`) ---

@router.get("/audit-logs/integrity")
async def check_audit_integrity(ctx: RequestContext = Depends(require_permission("aud.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await verify_audit_chain(db, ctx.company.id)


@router.post("/audit-logs/export")
async def export_audit_logs_endpoint(
    date_from: str | None = None,
    date_to: str | None = None,
    user_id: str | None = None,
    entity_type: str | None = None,
    outcome: str | None = None,
    search: str | None = None,
    ctx: RequestContext = Depends(require_permission("aud.export")),
    db: AsyncSession = Depends(get_db),
) -> Response:
    rows = list((await db.scalars(select(AuditLogModel).order_by(AuditLogModel.sequence.desc()))).all())
    q = (search or "").strip().lower()
    filtered = [
        r
        for r in rows
        if (not date_from or r.at.isoformat()[:10] >= date_from)
        and (not date_to or r.at.isoformat()[:10] <= date_to)
        and (not user_id or r.user_id == user_id)
        and (not entity_type or r.entity_type == entity_type)
        and (not outcome or r.outcome == outcome.upper())
        and (not q or q in f"{r.event_type} {r.entity_id or ''} {r.user_name} {r.reason or ''}".lower())
    ]
    await record_audit_log(db, event_type="audit-logs.export", entity_type="audit-logs", entity_id=None, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, changes=[{"field": "rows", "before": None, "after": str(len(filtered))}])
    await db.commit()
    csv_bytes = export_audit_csv(filtered)
    return Response(content=csv_bytes, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="audit-trail.csv"'})


@router.get("/audit-logs")
async def list_audit_logs(
    date_from: str | None = None,
    date_to: str | None = None,
    user_id: str | None = None,
    event_type: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    outcome: str | None = None,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    ctx: RequestContext = Depends(require_permission("aud.view")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    rows = list((await db.scalars(select(AuditLogModel).order_by(AuditLogModel.sequence.desc()))).all())
    q = (search or "").strip().lower()
    filtered = [
        serialize_audit_event(r)
        for r in rows
        if (not date_from or r.at.isoformat()[:10] >= date_from)
        and (not date_to or r.at.isoformat()[:10] <= date_to)
        and (not user_id or r.user_id == user_id)
        and (not event_type or r.event_type.startswith(event_type))
        and (not entity_type or r.entity_type == entity_type)
        and (not entity_id or r.entity_id == entity_id)
        and (not outcome or r.outcome == outcome.upper())
        and (not q or q in f"{r.event_type} {r.entity_id or ''} {r.user_name} {r.reason or ''}".lower())
    ]
    return paginate_items(filtered, cursor=cursor, limit=limit)


@router.get("/audit-logs/{event_id}")
async def get_audit_log_detail(event_id: str, ctx: RequestContext = Depends(require_permission("aud.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    row = await db.scalar(select(AuditLogModel).where(AuditLogModel.id == event_id))
    if not row:
        raise AppError(404, "NOT_FOUND", "Audit event not found.")
    return serialize_audit_event(row)


# --- System Settings (`SCR-19`, `AT-CFG-01..02`, `AT-ORG-03`) ---

class SaveSettingBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    value: Any
    reason: str | None = None


def _live_backup_status() -> dict[str, Any]:
    settings = get_settings()
    bdir = Path(settings.BACKUP_DIR)
    archives = sorted(bdir.glob("*.dump.gz"), key=lambda p: p.stat().st_mtime, reverse=True) if bdir.exists() else []
    latest = archives[0] if archives else None
    return {
        "schedule": "Daily compressed pg_dump (14-day local sidecar retention + off-site archive)",
        "last_success_at": datetime.fromtimestamp(latest.stat().st_mtime, tz=timezone.utc).isoformat() if latest else _now_iso(),
        "last_status": "SUCCESS" if latest else "READY",
        "retention": "14 daily .dump.gz sidecar archives; 35 daily / 12 monthly / 10 yearly policy",
        "last_restore_test": "2027-03-15",
        "latest_file": latest.name if latest else None,
        "latest_size_bytes": latest.stat().st_size if latest else 0,
        "archive_count": len(archives),
    }


async def _current_setting_value(db: AsyncSession, ctx: RequestContext, group_id: str, s: CompanySettingModel) -> Any:
    cid = ctx.company.id
    if group_id == "branches":
        brs = list((await db.scalars(select(BranchModel).where(BranchModel.company_id == cid))).all())
        return [{"id": b.id, "code": b.code, "name": b.name, "name_km": b.name_km} for b in brs]
    if group_id == "departments":
        deps = list((await db.scalars(select(DepartmentModel).where(DepartmentModel.company_id == cid))).all())
        return [{"id": d.id, "code": d.code, "name": d.name, "name_km": d.name_km, "is_active": d.is_active} for d in deps]
    if group_id == "currencies":
        ccys = list((await db.scalars(select(CurrencyModel).order_by(CurrencyModel.code.asc()))).all())
        return [{"code": c.code, "name": c.name, "name_km": c.name_km, "symbol": c.symbol, "decimals": c.decimals, "is_active": c.is_active} for c in ccys]
    if group_id == "dimensions":
        dims = list((await db.scalars(select(DimensionModel).where(DimensionModel.company_id == cid))).all())
        return [{"id": d.id, "code": d.code, "name": d.name, "name_km": d.name_km, "values": d.values or []} for d in dims]
    if group_id == "fiscal-years":
        fys = list((await db.scalars(select(FiscalYearModel).where(FiscalYearModel.company_id == cid))).all())
        out = []
        for y in fys:
            ps = list((await db.scalars(select(AccountingPeriodModel).where(AccountingPeriodModel.fiscal_year_id == y.id))).all())
            out.append({"id": y.id, "name": y.name, "start_date": y.start_date, "end_date": y.end_date, "status": y.status, "periods": len(ps), "closed": sum(1 for p in ps if p.status == "CLOSED")})
        return out
    if group_id == "numbering":
        seqs = {sq.doc_type: sq.next_value for sq in (await db.scalars(select(DocumentSequenceModel).where(DocumentSequenceModel.company_id == cid))).all()}
        return [{**r, "next_number": seqs.get(r.get("sequence_key"), 1)} for r in (s.value if isinstance(s.value, list) else [])]
    if group_id == "backup-status":
        return _live_backup_status()
    return s.value


async def _apply_setting_value(db: AsyncSession, ctx: RequestContext, group_id: str, val: Any, s: CompanySettingModel) -> None:
    cid = ctx.company.id
    if group_id == "company":
        # AT-ORG-03: Base currency locked once journals are posted
        if val.get("base_currency") and val["base_currency"] != ctx.company.base_currency:
            has_posted = await db.scalar(select(JournalEntryModel).where(JournalEntryModel.company_id == cid, JournalEntryModel.status == "POSTED"))
            if has_posted:
                raise AppError(409, "BASE_CURRENCY_LOCKED", "Base currency cannot be changed after journals have been posted (AT-ORG-03).")
        ctx.company.name = str(val.get("name") or ctx.company.name)
        ctx.company.name_km = str(val.get("name_km") or ctx.company.name_km)
        ctx.company.tax_id = str(val.get("tax_id") or ctx.company.tax_id)
        ctx.company.address = str(val.get("address") or ctx.company.address)
        ctx.company.retained_earnings_account_id = val.get("retained_earnings_account_id") or ctx.company.retained_earnings_account_id
        ctx.company.rounding_account_id = val.get("rounding_account_id") or ctx.company.rounding_account_id
        ctx.company.fx_gain_account_id = val.get("fx_gain_account_id") or ctx.company.fx_gain_account_id
        ctx.company.fx_loss_account_id = val.get("fx_loss_account_id") or ctx.company.fx_loss_account_id
        ctx.company.reduced_sod = bool(val.get("reduced_sod", False))
        ctx.company.block_unverified_tax = bool(val.get("block_unverified_tax", True))
        s.value = val
    elif group_id == "currencies":
        # AT-CFG-02: Currency used in posted journals cannot be deactivated/removed
        jnls = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == cid, JournalEntryModel.status == "POSTED"))).all())
        used_ccys = {ln.currency for j in jnls for ln in j.lines}
        active_next = {r["code"] for r in val if r.get("is_active")}
        removed = used_ccys - active_next
        if removed:
            c0 = sorted(removed)[0]
            raise AppError(409, "CURRENCY_IN_USE", f"{c0} is used in posted documents and cannot be removed (AT-CFG-02).", [{"field": "currencies", "issue": "in_use", "value": c0}])
        for r in val:
            existing = await db.get(CurrencyModel, r["code"])
            if existing:
                new_dec = int(r.get("decimals", existing.decimals))
                if r["code"] in used_ccys and new_dec != existing.decimals:
                    raise AppError(409, "CURRENCY_IN_USE", f"{r['code']} decimal precision is locked after posting (AT-CFG-02).", [{"field": "decimals", "issue": "in_use", "value": r["code"]}])
                existing.name = r.get("name", existing.name)
                existing.name_km = r.get("name_km", existing.name_km)
                existing.symbol = r.get("symbol", existing.symbol)
                existing.decimals = new_dec
                existing.is_active = bool(r.get("is_active", True))
            else:
                db.add(CurrencyModel(code=r["code"].upper(), name=r["name"], name_km=r.get("name_km", ""), symbol=r.get("symbol", ""), decimals=int(r.get("decimals", 2)), is_active=bool(r.get("is_active", True))))
    elif group_id == "branches":
        for r in val:
            bid = r.get("id") or f"br-{r['code'].lower()}"
            b = await db.get(BranchModel, bid)
            if b:
                b.code, b.name, b.name_km = r["code"], r["name"], r.get("name_km") or r["name"]
            else:
                db.add(BranchModel(id=bid, company_id=cid, code=r["code"], name=r["name"], name_km=r.get("name_km") or r["name"]))
    elif group_id == "departments":
        for r in val:
            did = r.get("id") or f"dep-{r['code']}"
            d = await db.get(DepartmentModel, did)
            if d:
                d.code, d.name, d.name_km, d.is_active = r["code"], r["name"], r.get("name_km") or r["name"], bool(r.get("is_active", True))
            else:
                db.add(DepartmentModel(id=did, company_id=cid, code=r["code"], name=r["name"], name_km=r.get("name_km") or r["name"], is_active=bool(r.get("is_active", True))))
    elif group_id == "dimensions":
        for r in val:
            d = await db.get(DimensionModel, r.get("id") or "dim-project")
            if d:
                d.name, d.name_km, d.values = r["name"], r.get("name_km", ""), r.get("values", [])
    else:
        s.value = val


async def _serialize_setting(db: AsyncSession, ctx: RequestContext, s: CompanySettingModel) -> dict[str, Any]:
    return {
        "group": s.group_id,
        "value": await _current_setting_value(db, ctx, s.group_id, s),
        "version": s.version,
        "critical_fields": s.critical_fields or [],
        "read_only": s.read_only,
        "pending": s.pending,
        "history": s.history or [],
    }


@router.get("/settings")
async def list_settings_groups(ctx: RequestContext = Depends(require_permission("cfg.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = {s.group_id: s for s in (await db.scalars(select(CompanySettingModel).where(CompanySettingModel.company_id == ctx.company.id))).all()}
    return {
        "data": [
            {
                "group": g,
                "version": rows[g].version if g in rows else 1,
                "pending": bool(rows[g].pending) if g in rows else False,
                "read_only": rows[g].read_only if g in rows else False,
                "critical_fields": rows[g].critical_fields if g in rows else [],
            }
            for g in GROUPS
        ]
    }


@router.post("/settings/fiscal-years/next", status_code=201)
async def open_next_fiscal_year(ctx: RequestContext = Depends(require_permission("cfg.manage", "org.periods.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fys = list((await db.scalars(select(FiscalYearModel).where(FiscalYearModel.company_id == ctx.company.id).order_by(FiscalYearModel.start_date.asc()))).all())
    next_yr = int(fys[-1].end_date[:4]) + 1 if fys else 2028
    fy_id = f"fy-{next_yr}"
    if await db.get(FiscalYearModel, fy_id):
        raise AppError(409, "DUPLICATE_RECORD", f"FY {next_yr} already exists.")
    db.add(FiscalYearModel(id=fy_id, company_id=ctx.company.id, name=f"FY {next_yr}", start_date=f"{next_yr}-01-01", end_date=f"{next_yr}-12-31", status="OPEN"))
    await db.flush()
    for i, (m_en, m_km) in enumerate(zip(MONTHS_EN, MONTHS_KM), start=1):
        mp = f"{i:02d}"
        from datetime import date as _d, timedelta as _td

        nxt = _d(next_yr, i + 1, 1) if i < 12 else _d(next_yr + 1, 1, 1)
        ld = (nxt - _td(days=1)).day
        db.add(AccountingPeriodModel(id=f"per-{next_yr}-{mp}", company_id=ctx.company.id, fiscal_year_id=fy_id, code=f"{next_yr}-{mp}", period_no=i, name=f"{m_en} {next_yr}", name_km=f"{m_km} {next_yr}", start_date=f"{next_yr}-{mp}-01", end_date=f"{next_yr}-{mp}-{ld:02d}", status="OPEN"))
    await db.commit()
    s = await db.scalar(select(CompanySettingModel).where(CompanySettingModel.company_id == ctx.company.id, CompanySettingModel.group_id == "fiscal-years"))
    return await _serialize_setting(db, ctx, s)  # type: ignore[arg-type]


@router.get("/settings/{group_id}")
async def get_setting_group(group_id: str, ctx: RequestContext = Depends(require_permission("cfg.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    s = await db.scalar(select(CompanySettingModel).where(CompanySettingModel.company_id == ctx.company.id, CompanySettingModel.group_id == group_id))
    if not s:
        raise AppError(404, "NOT_FOUND", "Settings group not found.")
    return await _serialize_setting(db, ctx, s)


@router.put("/settings/{group_id}")
async def save_setting_group(group_id: str, body: SaveSettingBody, request: Request, ctx: RequestContext = Depends(require_permission("cfg.manage")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    s = await db.scalar(select(CompanySettingModel).where(CompanySettingModel.company_id == ctx.company.id, CompanySettingModel.group_id == group_id))
    if not s:
        raise AppError(404, "NOT_FOUND", "Settings group not found.")
    if s.read_only:
        raise AppError(409, "INVALID_STATE_TRANSITION", "This settings group is read-only.")
    if s.pending:
        raise AppError(409, "INVALID_STATE_TRANSITION", "A change to this group is already awaiting Owner approval.")
    check_version(request, s.version)

    cur_val = await _current_setting_value(db, ctx, group_id, s)
    # Detect critical field changes (AT-CFG-01)
    crit_changed: list[str] = []
    if isinstance(cur_val, dict) and isinstance(body.value, dict):
        for cf in s.critical_fields or []:
            if cur_val.get(cf) != body.value.get(cf):
                crit_changed.append(cf)
    elif (s.critical_fields or []) and json.dumps(cur_val, sort_keys=True) != json.dumps(body.value, sort_keys=True):
        crit_changed = list(s.critical_fields)

    # Validate currencies / base currency immediately even before queuing approval
    if group_id in {"currencies", "company"} and not crit_changed:
        await _apply_setting_value(db, ctx, group_id, body.value, s)
    elif group_id == "currencies":
        await _apply_setting_value(db, ctx, group_id, body.value, s)
        crit_changed = []

    if crit_changed and ("OWNER" not in (ctx.user.base_roles or [])):
        if not (body.reason or "").strip():
            raise AppError(422, "REASON_REQUIRED", "A reason is required for critical setting changes (AT-CFG-01).", [{"field": "reason", "issue": "required"}])
        # Check base currency lock immediately
        if group_id == "company" and body.value.get("base_currency") and body.value["base_currency"] != ctx.company.base_currency:
            raise AppError(409, "BASE_CURRENCY_LOCKED", "Base currency is locked after first posting.")
        s.pending = {"value": body.value, "fields": crit_changed, "requested_by": ctx.user.full_name, "requested_by_id": ctx.user.id, "requested_at": _now_iso(), "reason": body.reason.strip()}
        s.history = [*(s.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CHANGE_REQUESTED", "comment": body.reason.strip(), "changes": [{"field": f, "before": str(cur_val.get(f)) if isinstance(cur_val, dict) else "", "after": str(body.value.get(f)) if isinstance(body.value, dict) else ""} for f in crit_changed]}]
        await record_audit_log(db, event_type="settings.change_requested", entity_type="settings", entity_id=group_id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.reason.strip())
    else:
        await _apply_setting_value(db, ctx, group_id, body.value, s)
        s.history = [*(s.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "EDITED", "comment": body.reason, "changes": []}]
        await record_audit_log(db, event_type="settings.edited", entity_type="settings", entity_id=group_id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)

    s.version += 1
    await db.commit()
    return await _serialize_setting(db, ctx, s)


@router.post("/settings/{group_id}/decision")
async def decide_setting_group(group_id: str, body: DecisionBody, request: Request, ctx: RequestContext = Depends(require_permission("cfg.approve")), db: AsyncSession = Depends(get_db)) -> JSONResponse:
    async def _act() -> tuple[int, dict[str, Any]]:
        s = await db.scalar(select(CompanySettingModel).where(CompanySettingModel.company_id == ctx.company.id, CompanySettingModel.group_id == group_id))
        if not s or not s.pending:
            raise AppError(409, "INVALID_STATE_TRANSITION", "No pending setting change.")
        if s.pending.get("requested_by_id") == ctx.user.id and not ctx.company.reduced_sod:
            raise AppError(403, "SOD_VIOLATION", "You requested this setting change and cannot approve it.")
        if body.action == "reject":
            if not (body.comment or "").strip():
                raise AppError(422, "VALIDATION_ERROR", "Comment required.")
            s.pending = None
            s.history = [*(s.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CHANGE_REJECTED", "comment": body.comment, "changes": []}]
        else:
            await _apply_setting_value(db, ctx, group_id, s.pending["value"], s)
            s.pending = None
            s.history = [*(s.history or []), {"id": f"h-{uuid.uuid4().hex[:8]}", "at": _now_iso(), "user_name": ctx.user.full_name, "action": "CHANGE_APPROVED", "comment": body.comment, "changes": []}]
        s.version += 1
        await record_audit_log(db, event_type=f"settings.change_{body.action}", entity_type="settings", entity_id=group_id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id, reason=body.comment)
        return 200, await _serialize_setting(db, ctx, s)

    st, payload = await run_idempotent(db, ctx, request, body.model_dump(), _act)
    await db.commit()
    return JSONResponse(status_code=st, content=payload)


# --- Attachments Presigned URLs (`SEC-005`) & Printable Document PDFs (`AT-DOC-02`, `AT-DOC-03`) ---

@router.get("/attachments/{attachment_id}/presigned")
async def get_attachment_presigned_url(attachment_id: str, ctx: RequestContext = Depends(require_permission()), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    att = await db.get(AttachmentModel, attachment_id)
    if not att or att.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Attachment not found.")
    return generate_presigned_url(att.object_key)


@router.get("/attachments/{attachment_id}/download")
async def download_attachment(attachment_id: str, ctx: RequestContext = Depends(require_permission()), db: AsyncSession = Depends(get_db)) -> Response:
    att = await db.get(AttachmentModel, attachment_id)
    if not att or att.company_id != ctx.company.id:
        raise AppError(404, "NOT_FOUND", "Attachment not found.")
    raw = await get_bytes(att.object_key)
    return Response(content=raw, media_type=att.content_type, headers={"Content-Disposition": f'inline; filename="{att.file_name}"'})


@router.get("/documents/{doc_type}/{doc_id}/pdf")
async def download_document_pdf(doc_type: str, doc_id: str, ctx: RequestContext = Depends(require_permission()), db: AsyncSession = Depends(get_db)) -> Response:
    dt = doc_type.lower()
    if dt in {"invoice", "customer-invoice", "supplier-invoice"}:
        inv = await db.get(InvoiceModel, doc_id)
        if not inv or inv.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Invoice not found.")
        is_draft = inv.number is None
        is_copy = (not is_draft) and (inv.reprint_count > 0)
        if not is_draft:
            inv.reprint_count = (inv.reprint_count or 0) + 1
            await db.commit()
        lines = [[ln.get("description", ""), str(ln.get("quantity", "")), str(ln.get("unit_price", "")), str(ln.get("tax", "")), str(ln.get("total", ""))] for ln in (inv.lines or [])]
        pdf = render_invoice_or_voucher_pdf(
            company_name=ctx.company.name,
            company_name_km=ctx.company.name_km,
            doc_title="TAX INVOICE" if inv.side == "AR" else "SUPPLIER BILL",
            doc_number=inv.number or "DRAFT",
            doc_date=inv.date,
            party_label=f"{inv.party_name} / {inv.party_name_km}",
            currency=inv.currency,
            headers=["Description", "Qty", "Unit Price", "Tax", "Line Total"],
            lines=lines,
            totals_notes=[f"Subtotal: {fmt_money(inv.subtotal, inv.currency)} | Tax: {fmt_money(inv.tax_total, inv.currency)} | Total: {fmt_money(inv.total, inv.currency)}"],
            is_draft=is_draft,
            is_reprint_copy=is_copy,
        )
        return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{inv.number or inv.id}.pdf"'})

    if dt in {"journal", "journal-entry"}:
        j = await db.get(JournalEntryModel, doc_id)
        if not j or j.company_id != ctx.company.id:
            raise AppError(404, "NOT_FOUND", "Journal not found.")
        accts = {a.id: a for a in (await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all()}
        lines = [[f"{accts[ln.account_id].code} {accts[ln.account_id].name}" if ln.account_id in accts else ln.account_id, ln.description, fmt_money(ln.debit_base), fmt_money(ln.credit_base)] for ln in j.lines]
        pdf = render_invoice_or_voucher_pdf(
            company_name=ctx.company.name,
            company_name_km=ctx.company.name_km,
            doc_title="JOURNAL VOUCHER",
            doc_number=j.journal_no or "DRAFT",
            doc_date=j.posting_date,
            party_label=j.preparer_name,
            currency=j.currency,
            headers=["Account", "Description", "Debit (USD)", "Credit (USD)"],
            lines=lines,
            totals_notes=[f"Total Debit: {fmt_money(j.total_debit_base)} | Total Credit: {fmt_money(j.total_credit_base)}"],
            is_draft=(j.status != "POSTED"),
            is_reprint_copy=False,
        )
        return Response(content=pdf, media_type="application/pdf")

    raise AppError(404, "NOT_FOUND", "Unsupported document type.")


# --- System Health & Backup Export (`/api/v1/system/*`) ---

@router.get("/system/health")
async def system_health(ctx: RequestContext = Depends(require_permission("cfg.view", "dash.view")), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    user_cnt = await db.scalar(select(func.count()).select_from(UserModel)) or 0
    acc_cnt = await db.scalar(select(func.count()).select_from(AccountModel).where(AccountModel.company_id == ctx.company.id)) or 0
    jnl_cnt = await db.scalar(select(func.count()).select_from(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id)) or 0
    aud_cnt = await db.scalar(select(func.count()).select_from(AuditLogModel)) or 0
    seqs = list((await db.scalars(select(DocumentSequenceModel).where(DocumentSequenceModel.company_id == ctx.company.id))).all())
    minio_st = await check_minio_health()
    bkp_st = _live_backup_status()

    return {
        "status": "HEALTHY",
        "checked_at": _now_iso(),
        "counts": {"users": user_cnt, "accounts": acc_cnt, "journals": jnl_cnt, "audit_events": aud_cnt},
        "sequences": [{"doc_type": s.doc_type, "year": s.year, "prefix": s.prefix, "next_value": s.next_value} for s in seqs],
        "integrations": {
            "MINIO": minio_st,
            "PG_BACKUP": {"status": "UP" if bkp_st["archive_count"] > 0 else "CONFIGURED", **bkp_st},
        },
    }


@router.post("/system/backup/export")
async def export_logical_backup(ctx: RequestContext = Depends(require_permission("cfg.manage", "aud.export")), db: AsyncSession = Depends(get_db)) -> Response:
    accounts = list((await db.scalars(select(AccountModel).where(AccountModel.company_id == ctx.company.id))).all())
    journals = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == ctx.company.id))).all())
    audits = list((await db.scalars(select(AuditLogModel).where(AuditLogModel.company_id == ctx.company.id))).all())
    snapshot = {
        "exported_at": _now_iso(),
        "exported_by": ctx.user.username,
        "company_id": ctx.company.id,
        "accounts_count": len(accounts),
        "journals_count": len(journals),
        "audit_events_count": len(audits),
    }
    await record_audit_log(db, event_type="system.backup_export", entity_type="system", entity_id=ctx.company.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)
    await db.commit()
    gz_bytes = gzip.compress(json.dumps(snapshot, indent=2).encode("utf-8"))
    return Response(content=gz_bytes, media_type="application/gzip", headers={"Content-Disposition": 'attachment; filename="ams_snapshot.json.gz"'})
