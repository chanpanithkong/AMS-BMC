"""FastAPI Dependencies: Auth, RBAC, Scopes, Optimistic Locking (`If-Match`), Cursor Pagination & Idempotency."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import jwt
from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.core.security import decode_access_token
from app.models.accounting import IdempotencyRecordModel
from app.models.auth import UserModel, UserSessionModel
from app.models.org import BranchModel, CompanyModel


@dataclass
class RequestContext:
    user: UserModel
    session_id: str
    company: CompanyModel
    branches: list[BranchModel]
    ip: str
    user_agent: str
    locale: str


async def get_current_user_and_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> tuple[UserModel, str]:
    auth_header = request.headers.get("Authorization") or ""
    if not auth_header.startswith("Bearer "):
        raise AppError(401, "NOT_AUTHENTICATED", "Sign in required.")
    token = auth_header[7:].strip()
    if not token:
        raise AppError(401, "NOT_AUTHENTICATED", "Sign in required.")
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError as exc:
        raise AppError(401, "SESSION_EXPIRED", "Access token has expired.") from exc
    except Exception as exc:
        raise AppError(401, "NOT_AUTHENTICATED", "Invalid access token.") from exc

    user_id = payload.get("sub")
    session_id = payload.get("sid") or ""
    if not user_id:
        raise AppError(401, "NOT_AUTHENTICATED", "Invalid token subject.")

    user = await db.get(UserModel, user_id)
    if not user or user.status != "ACTIVE":
        raise AppError(401, "NOT_AUTHENTICATED", "Account is inactive or not found.")

    if session_id:
        sess = await db.get(UserSessionModel, session_id)
        if not sess or sess.is_revoked:
            raise AppError(401, "NOT_AUTHENTICATED", "Session has been revoked.")
        now = datetime.now(timezone.utc)
        exp = sess.expires_at if sess.expires_at.tzinfo else sess.expires_at.replace(tzinfo=timezone.utc)
        if exp < now:
            raise AppError(401, "SESSION_EXPIRED", "Session has expired.")
        sess.last_activity_at = now

    return user, session_id


async def get_request_context(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user_sess: tuple[UserModel, str] = Depends(get_current_user_and_session),
) -> RequestContext:
    user, session_id = user_sess
    requested_company_id = request.headers.get("X-Company-Id") or user.default_company_id or "cmp-demo"
    if user.company_ids and requested_company_id not in user.company_ids:
        raise AppError(404, "NOT_FOUND", "Company not found in your scope.")
    company = await db.get(CompanyModel, requested_company_id)
    if not company:
        # Fallback to first accessible company if header is stale
        fallback_id = user.company_ids[0] if user.company_ids else "cmp-demo"
        company = await db.get(CompanyModel, fallback_id)
        if not company:
            raise AppError(404, "NOT_FOUND", "Company not found.")

    br_stmt = select(BranchModel).where(BranchModel.company_id == company.id, BranchModel.is_active.is_(True))
    branches = list((await db.scalars(br_stmt)).all())
    if user.branch_ids:
        branches = [b for b in branches if b.id in user.branch_ids]

    ip = request.client.host if request.client else "127.0.0.1"
    ua = (request.headers.get("User-Agent") or "API")[:250]
    locale = (request.headers.get("Accept-Language") or user.locale or "en").lower()
    return RequestContext(
        user=user,
        session_id=session_id,
        company=company,
        branches=branches,
        ip=ip,
        user_agent=ua,
        locale=locale,
    )


def require_permission(*permissions: str):
    """Dependency factory enforcing server-side RBAC permission checks (SRS NFR-SEC-003)."""

    async def _dep(ctx: RequestContext = Depends(get_request_context)) -> RequestContext:
        if not permissions:
            return ctx
        if any(has_permission(ctx.user.permissions, p) for p in permissions):
            return ctx
        raise AppError(403, "FORBIDDEN", f"Missing required permission: {' or '.join(permissions)}")

    return _dep


def check_version(request: Request, current_version: int, body_version: int | None = None) -> None:
    """Enforce optimistic concurrency control via `If-Match` or body `version` (SRS §13.1)."""
    if_match = request.headers.get("If-Match")
    expected: int | None = None
    if if_match is not None and if_match.strip() != "":
        cleaned = if_match.strip().strip('"')
        try:
            expected = int(cleaned)
        except ValueError as exc:
            raise AppError(400, "MALFORMED_REQUEST", "Invalid If-Match version header.") from exc
    elif body_version is not None:
        expected = body_version

    if expected is not None and expected != current_version:
        raise AppError(
            409,
            "VERSION_CONFLICT",
            "This record was changed by someone else — reload.",
            [{"field": "version", "issue": "conflict", "value": str(current_version)}],
        )


def paginate_items(items: list[Any], cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
    """Cursor-based pagination matching `{ data, page: { next_cursor, limit, total } }` (SRS §13.1)."""
    lim = max(1, min(int(limit or 50), 200))
    start = 0
    if cursor:
        try:
            start = max(0, int(cursor))
        except ValueError:
            for idx, item in enumerate(items):
                item_id = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
                if item_id == cursor:
                    start = idx + 1
                    break
    slice_items = items[start : start + lim]
    next_cursor = str(start + lim) if (start + lim) < len(items) else None
    return {
        "data": slice_items,
        "page": {
            "next_cursor": next_cursor,
            "limit": lim,
            "total": len(items),
        },
    }


async def run_idempotent(
    db: AsyncSession,
    ctx: RequestContext,
    request: Request,
    payload: Any,
    action_fn: Callable[[], Awaitable[tuple[int, dict[str, Any]]]],
    require_key: bool = True,
) -> tuple[int, dict[str, Any]]:
    """Enforce `Idempotency-Key` replay and payload-mismatch protection (SRS §13.1, AT-GL-03)."""
    idem_key = (request.headers.get("Idempotency-Key") or "").strip()
    if not idem_key:
        if require_key:
            raise AppError(
                400,
                "MALFORMED_REQUEST",
                "Idempotency-Key header is required for this state transition.",
                [{"field": "Idempotency-Key", "issue": "required"}],
            )
        return await action_fn()

    scope = f"{ctx.user.id}:{request.method}:{request.url.path}"
    serialized = json.dumps(payload or {}, sort_keys=True, default=str)
    req_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    stmt = (
        select(IdempotencyRecordModel)
        .where(IdempotencyRecordModel.scope == scope, IdempotencyRecordModel.key == idem_key)
        .with_for_update()
    )
    existing = await db.scalar(stmt)
    if existing is not None:
        if existing.request_hash != req_hash:
            raise AppError(
                409,
                "IDEMPOTENCY_KEY_REUSED",
                "This Idempotency-Key was already used with different request parameters.",
            )
        return existing.response_status, existing.response_body

    status_code, body = await action_fn()
    record = IdempotencyRecordModel(
        scope=scope,
        key=idem_key,
        request_hash=req_hash,
        response_status=status_code,
        response_body=body,
    )
    db.add(record)
    await db.flush()
    return status_code, body
