"""Authentication, Refresh Rotation, TOTP 2FA, Password & Self-Service Session APIs (`AUTH`, `NFR-SEC-001..008`)."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.deps import RequestContext, get_request_context
from app.core.exceptions import AppError
from app.core.security import (
    build_totp_Provisioning_uri,
    create_access_token,
    generate_csrf_token,
    generate_refresh_token,
    generate_totp_secret,
    hash_password,
    hash_token,
    render_totp_qr_svg,
    validate_password_strength,
    verify_password,
    verify_totp,
)
from app.models.accounting import AuditLogModel
from app.models.auth import PasswordResetTokenModel, UserModel, UserSessionModel
from app.models.org import BranchModel, CompanyModel
from app.services.audit_service import record_audit_log, serialize_audit_event

router = APIRouter(prefix="/auth", tags=["Authentication"])

MANDATORY_MFA_ROLES = {"OWNER", "FINMGR", "SYSADMIN"}


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str
    otp: str | None = None


class ForgotPasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str


class ResetPasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str
    new_password: str


class ChangePasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str
    new_password: str


class ProfileUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str | None = None
    full_name_km: str | None = None
    phone: str | None = None
    locale: str | None = None
    date_format: str | None = None
    negative_style: str | None = None


class MfaVerifyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    otp: str
    password: str | None = None


async def _build_session_payload(db: AsyncSession, user: UserModel, access_token: str, expires_in: int) -> dict[str, Any]:
    comp_stmt = select(CompanyModel)
    if user.company_ids:
        comp_stmt = comp_stmt.where(CompanyModel.id.in_(user.company_ids))
    companies = list((await db.scalars(comp_stmt)).all())

    companies_out = []
    for c in companies:
        br_stmt = select(BranchModel).where(BranchModel.company_id == c.id, BranchModel.is_active.is_(True))
        branches = list((await db.scalars(br_stmt)).all())
        if user.branch_ids:
            branches = [b for b in branches if b.id in user.branch_ids]
        companies_out.append(
            {
                "id": c.id,
                "code": c.code,
                "name": c.name,
                "name_km": c.name_km or c.name,
                "base_currency": c.base_currency,
                "branches": [{"id": b.id, "code": b.code, "name": b.name, "name_km": b.name_km or b.name} for b in branches],
            }
        )

    return {
        "access_token": access_token,
        "expires_in": expires_in,
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "full_name": user.full_name,
            "full_name_km": user.full_name_km or user.full_name,
            "roles": user.base_roles or user.assigned_roles,
            "permissions": user.permissions or [],
            "locale": user.locale or "en",
            "date_format": user.date_format or "DD/MM/YYYY",
            "negative_style": user.negative_style or "brackets",
            "mfa_enabled": bool(user.mfa_enabled),
            "default_company_id": user.default_company_id or (companies_out[0]["id"] if companies_out else "cmp-demo"),
            "department_ids": user.department_ids or [],
            "cash_account_ids": user.cash_account_ids or [],
        },
        "companies": companies_out,
    }


def _set_auth_cookies(response: Response, refresh_token: str, csrf_token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        max_age=settings.REFRESH_TOKEN_EXPIRE_SECONDS,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        path="/api/v1/auth",
    )
    response.set_cookie(
        key="csrf_token",
        value=csrf_token,
        max_age=settings.REFRESH_TOKEN_EXPIRE_SECONDS,
        httponly=False,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        path="/",
    )


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    settings = get_settings()
    ident = body.username.strip().lower()
    user = await db.scalar(select(UserModel).where(or_(UserModel.username == ident, UserModel.email == ident)))

    ip = request.client.host if request.client else "127.0.0.1"
    ua = (request.headers.get("User-Agent") or "Browser")[:250]
    now = datetime.now(timezone.utc)

    if not user or user.status != "ACTIVE":
        await record_audit_log(
            db,
            event_type="auth.login_failed",
            entity_type="auth",
            entity_id=ident,
            user_name=ident,
            ip=ip,
            user_agent=ua,
            outcome="FAILED",
        )
        await db.commit()
        raise AppError(401, "INVALID_CREDENTIALS", "Incorrect sign-in details.")

    if user.locked_until:
        lu = user.locked_until if user.locked_until.tzinfo else user.locked_until.replace(tzinfo=timezone.utc)
        if lu > now:
            await record_audit_log(
                db,
                event_type="auth.login_locked",
                entity_type="auth",
                entity_id=user.id,
                user_id=user.id,
                user_name=user.full_name,
                company_id=user.default_company_id,
                ip=ip,
                user_agent=ua,
                outcome="DENIED",
            )
            await db.commit()
            raise AppError(
                401,
                "LOCKED",
                f"Account locked until {lu.isoformat()}",
                [{"field": "locked_until", "issue": "locked", "value": lu.isoformat()}],
            )
        user.locked_until = None
        user.failed_attempts = 0

    if not verify_password(body.password, user.password_hash):
        user.failed_attempts = (user.failed_attempts or 0) + 1
        if user.failed_attempts >= settings.MAX_FAILED_LOGINS:
            lu = now + timedelta(minutes=settings.LOCKOUT_MINUTES)
            user.locked_until = lu
            await record_audit_log(
                db,
                event_type="auth.account_locked",
                entity_type="users",
                entity_id=user.id,
                user_id=user.id,
                user_name=user.full_name,
                company_id=user.default_company_id,
                ip=ip,
                user_agent=ua,
                outcome="FAILED",
                reason=f"Locked after {user.failed_attempts} failed attempts",
            )
            await db.commit()
            raise AppError(
                401,
                "LOCKED",
                f"Account locked until {lu.isoformat()}",
                [{"field": "locked_until", "issue": "locked", "value": lu.isoformat()}],
            )
        await record_audit_log(
            db,
            event_type="auth.login_failed",
            entity_type="auth",
            entity_id=user.id,
            user_id=user.id,
            user_name=user.full_name,
            company_id=user.default_company_id,
            ip=ip,
            user_agent=ua,
            outcome="FAILED",
        )
        await db.commit()
        raise AppError(401, "INVALID_CREDENTIALS", "Incorrect sign-in details.")

    requires_mfa = bool(user.mfa_enabled) or bool(set(user.base_roles or []) & MANDATORY_MFA_ROLES)
    if requires_mfa:
        if not body.otp:
            raise AppError(401, "MFA_REQUIRED", "Multi-factor authentication code required.")
        if not verify_totp(user.totp_secret, body.otp):
            await record_audit_log(
                db,
                event_type="auth.mfa_failed",
                entity_type="auth",
                entity_id=user.id,
                user_id=user.id,
                user_name=user.full_name,
                company_id=user.default_company_id,
                ip=ip,
                user_agent=ua,
                outcome="FAILED",
            )
            await db.commit()
            raise AppError(401, "INVALID_OTP", "Invalid verification code.")

    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = now

    raw_refresh = generate_refresh_token()
    csrf = generate_csrf_token()
    sess_id = f"ses-{uuid.uuid4().hex[:14]}"
    fam_id = f"fam-{uuid.uuid4().hex[:12]}"
    sess = UserSessionModel(
        id=sess_id,
        user_id=user.id,
        family_id=fam_id,
        refresh_token_hash=hash_token(raw_refresh),
        csrf_token=csrf,
        device=ua,
        ip=ip,
        is_revoked=False,
        created_at=now,
        last_activity_at=now,
        expires_at=now + timedelta(seconds=settings.REFRESH_TOKEN_EXPIRE_SECONDS),
    )
    db.add(sess)

    access_token, ttl = create_access_token(user.id, sess_id, user.base_roles or user.assigned_roles)
    await record_audit_log(
        db,
        event_type="auth.login",
        entity_type="auth",
        entity_id=user.id,
        user_id=user.id,
        user_name=user.full_name,
        company_id=user.default_company_id,
        ip=ip,
        user_agent=ua,
    )
    payload = await _build_session_payload(db, user, access_token, ttl)
    await db.commit()

    _set_auth_cookies(response, raw_refresh, csrf)
    return payload


@router.post("/refresh")
async def refresh_token_endpoint(request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    settings = get_settings()
    raw_refresh = request.cookies.get("refresh_token")
    if not raw_refresh:
        raise AppError(401, "NOT_AUTHENTICATED", "No refresh session cookie present.")

    token_h = hash_token(raw_refresh)
    sess = await db.scalar(select(UserSessionModel).where(UserSessionModel.refresh_token_hash == token_h))
    if not sess:
        raise AppError(401, "NOT_AUTHENTICATED", "Invalid refresh token.")

    # TC-035: Refresh token reuse detection — if an already-rotated token is replayed, revoke entire session family!
    if sess.is_revoked:
        if sess.rotated_to_id:
            await db.execute(
                update(UserSessionModel)
                .where(UserSessionModel.family_id == sess.family_id)
                .values(is_revoked=True)
            )
            await record_audit_log(
                db,
                event_type="auth.refresh_reuse_detected",
                entity_type="auth",
                entity_id=sess.user_id,
                user_id=sess.user_id,
                outcome="DENIED",
                reason="Stolen/replayed refresh token detected; entire session family revoked.",
            )
            await db.commit()
        raise AppError(401, "NOT_AUTHENTICATED", "Session has been revoked.")

    csrf_header = request.headers.get("X-CSRF-Token") or ""
    if sess.csrf_token and csrf_header and csrf_header != sess.csrf_token:
        raise AppError(401, "NOT_AUTHENTICATED", "Invalid CSRF token.")

    now = datetime.now(timezone.utc)
    exp = sess.expires_at if sess.expires_at.tzinfo else sess.expires_at.replace(tzinfo=timezone.utc)
    if exp < now:
        sess.is_revoked = True
        await db.commit()
        raise AppError(401, "SESSION_EXPIRED", "Refresh session has expired.")

    user = await db.get(UserModel, sess.user_id)
    if not user or user.status != "ACTIVE":
        sess.is_revoked = True
        await db.commit()
        raise AppError(401, "NOT_AUTHENTICATED", "User is inactive.")

    new_refresh = generate_refresh_token()
    new_csrf = generate_csrf_token()
    new_sess_id = f"ses-{uuid.uuid4().hex[:14]}"
    sess.is_revoked = True
    sess.rotated_to_id = new_sess_id

    new_sess = UserSessionModel(
        id=new_sess_id,
        user_id=user.id,
        family_id=sess.family_id,
        refresh_token_hash=hash_token(new_refresh),
        csrf_token=new_csrf,
        device=sess.device,
        ip=request.client.host if request.client else sess.ip,
        is_revoked=False,
        created_at=now,
        last_activity_at=now,
        expires_at=exp,
    )
    db.add(new_sess)

    access_token, ttl = create_access_token(user.id, new_sess_id, user.base_roles or user.assigned_roles)
    payload = await _build_session_payload(db, user, access_token, ttl)
    await db.commit()

    _set_auth_cookies(response, new_refresh, new_csrf)
    return payload


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> Response:
    raw_refresh = request.cookies.get("refresh_token")
    if raw_refresh:
        sess = await db.scalar(select(UserSessionModel).where(UserSessionModel.refresh_token_hash == hash_token(raw_refresh)))
        if sess:
            await db.execute(
                update(UserSessionModel).where(UserSessionModel.family_id == sess.family_id).values(is_revoked=True)
            )
            await db.commit()
    response.delete_cookie("refresh_token", path="/api/v1/auth")
    response.delete_cookie("csrf_token", path="/")
    return Response(status_code=204)


@router.post("/password/forgot", status_code=204)
async def forgot_password(body: ForgotPasswordBody, db: AsyncSession = Depends(get_db)) -> Response:
    user = await db.scalar(select(UserModel).where(UserModel.email == body.email.strip().lower()))
    if user:
        raw_tok = secrets.token_urlsafe(32)
        db.add(
            PasswordResetTokenModel(
                token_hash=hash_token(raw_tok),
                user_id=user.id,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
                used=False,
            )
        )
        await db.commit()
    return Response(status_code=204)


@router.post("/password/reset", status_code=204)
async def reset_password(body: ResetPasswordBody, db: AsyncSession = Depends(get_db)) -> Response:
    issues = validate_password_strength(body.new_password)
    if issues:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            issues[0],
            [{"field": "new_password", "issue": "policy", "message": issues[0]}],
        )
    tok = await db.get(PasswordResetTokenModel, hash_token(body.token.strip()))
    now = datetime.now(timezone.utc)
    if not tok or tok.used:
        raise AppError(422, "INVALID_TOKEN", "Invalid or expired reset token.")
    exp = tok.expires_at if tok.expires_at.tzinfo else tok.expires_at.replace(tzinfo=timezone.utc)
    if exp < now:
        raise AppError(422, "INVALID_TOKEN", "Invalid or expired reset token.")

    user = await db.get(UserModel, tok.user_id)
    if not user:
        raise AppError(422, "INVALID_TOKEN", "Invalid reset token.")
    user.password_hash = hash_password(body.new_password)
    tok.used = True
    await db.execute(update(UserSessionModel).where(UserSessionModel.user_id == user.id).values(is_revoked=True))
    await record_audit_log(db, event_type="auth.password_reset", entity_type="users", entity_id=user.id, user_id=user.id, user_name=user.full_name)
    await db.commit()
    return Response(status_code=204)


# --- Self-Service Profile, Password, TOTP 2FA & Active Sessions (`/profile/*`) ---

@router.get("/me")
async def get_me(ctx: RequestContext = Depends(get_request_context)) -> dict[str, Any]:
    u = ctx.user
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "full_name": u.full_name,
        "full_name_km": u.full_name_km,
        "phone": u.phone,
        "locale": u.locale,
        "date_format": u.date_format,
        "negative_style": u.negative_style,
        "mfa_enabled": u.mfa_enabled,
        "mfa_mandatory": bool(set(u.base_roles or []) & MANDATORY_MFA_ROLES),
        "roles": u.base_roles or u.assigned_roles,
        "permissions": u.permissions,
        "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
    }


@router.patch("/me")
async def update_me(body: ProfileUpdateBody, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    u = ctx.user
    if body.full_name is not None and body.full_name.strip():
        u.full_name = body.full_name.strip()
    if body.full_name_km is not None:
        u.full_name_km = body.full_name_km.strip()
    if body.phone is not None:
        u.phone = body.phone.strip()
    if body.locale in {"en", "km"}:
        u.locale = body.locale
    if body.date_format in {"DD/MM/YYYY", "YYYY-MM-DD", "MM/DD/YYYY", "DD-MMM-YYYY"}:
        u.date_format = body.date_format
    if body.negative_style in {"brackets", "minus"}:
        u.negative_style = body.negative_style
    await record_audit_log(db, event_type="auth.profile_updated", entity_type="users", entity_id=u.id, user_id=u.id, user_name=u.full_name, company_id=ctx.company.id)
    await db.commit()
    return await get_me(ctx)


@router.post("/password/change", status_code=204)
async def change_password(body: ChangePasswordBody, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> Response:
    u = ctx.user
    if not verify_password(body.current_password, u.password_hash):
        raise AppError(401, "INVALID_CREDENTIALS", "Current password is incorrect.")
    issues = validate_password_strength(body.new_password)
    if issues:
        raise AppError(422, "VALIDATION_ERROR", issues[0], [{"field": "new_password", "issue": "policy", "message": issues[0]}])
    u.password_hash = hash_password(body.new_password)
    # Revoke all other active sessions on password change (NFR-SEC-007)
    await db.execute(
        update(UserSessionModel)
        .where(UserSessionModel.user_id == u.id, UserSessionModel.id != ctx.session_id)
        .values(is_revoked=True)
    )
    await record_audit_log(db, event_type="auth.password_changed", entity_type="users", entity_id=u.id, user_id=u.id, user_name=u.full_name, company_id=ctx.company.id)
    await db.commit()
    return Response(status_code=204)


@router.post("/mfa/setup")
async def setup_mfa(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    secret = generate_totp_secret()
    ctx.user.pending_totp_secret = secret
    uri = build_totp_Provisioning_uri(ctx.user.username, secret)
    svg = render_totp_qr_svg(uri)
    await db.commit()
    return {"secret": secret, "otpauth_uri": uri, "qr_svg": svg}


@router.post("/mfa/enable")
async def enable_mfa(body: MfaVerifyBody, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    secret = ctx.user.pending_totp_secret or ctx.user.totp_secret
    if not secret or not verify_totp(secret, body.otp):
        raise AppError(401, "INVALID_OTP", "Verification code does not match.")
    ctx.user.totp_secret = secret
    ctx.user.pending_totp_secret = None
    ctx.user.mfa_enabled = True
    await record_audit_log(db, event_type="auth.mfa_enabled", entity_type="users", entity_id=ctx.user.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)
    await db.commit()
    return {"mfa_enabled": True}


@router.post("/mfa/disable")
async def disable_mfa(body: MfaVerifyBody, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if set(ctx.user.base_roles or []) & MANDATORY_MFA_ROLES:
        raise AppError(409, "INVALID_STATE_TRANSITION", "MFA is mandatory for your role and cannot be disabled.")
    if not verify_totp(ctx.user.totp_secret, body.otp):
        raise AppError(401, "INVALID_OTP", "Invalid verification code.")
    ctx.user.mfa_enabled = False
    ctx.user.totp_secret = None
    ctx.user.pending_totp_secret = None
    await record_audit_log(db, event_type="auth.mfa_disabled", entity_type="users", entity_id=ctx.user.id, user_id=ctx.user.id, user_name=ctx.user.full_name, company_id=ctx.company.id)
    await db.commit()
    return {"mfa_enabled": False}


@router.get("/sessions")
async def my_sessions(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list(
        (
            await db.scalars(
                select(UserSessionModel)
                .where(UserSessionModel.user_id == ctx.user.id, UserSessionModel.is_revoked.is_(False))
                .order_by(UserSessionModel.last_activity_at.desc())
            )
        ).all()
    )
    return {
        "data": [
            {
                "id": s.id,
                "user_id": s.user_id,
                "created_at": s.created_at.isoformat(),
                "last_activity_at": s.last_activity_at.isoformat(),
                "device": s.device,
                "ip": s.ip,
                "current": s.id == ctx.session_id,
            }
            for s in rows
        ]
    }


@router.delete("/sessions/{session_id}")
async def revoke_my_session(session_id: str, ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    sess = await db.get(UserSessionModel, session_id)
    if sess and sess.user_id == ctx.user.id:
        sess.is_revoked = True
        await db.commit()
    return await my_sessions(ctx, db)


@router.get("/activity")
async def my_activity(ctx: RequestContext = Depends(get_request_context), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = list(
        (
            await db.scalars(
                select(AuditLogModel)
                .where(AuditLogModel.user_id == ctx.user.id)
                .order_by(AuditLogModel.sequence.desc())
                .limit(30)
            )
        ).all()
    )
    return {"data": [serialize_audit_event(r) for r in rows]}
