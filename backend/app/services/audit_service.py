"""Immutable SHA-256 Hash-Chained Audit Log Service (SRS §6.18, FR-AUD-001..007, BR-AUD-001)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from datetime import datetime, timezone
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import get_correlation_id
from app.models.accounting import AuditLogModel

GENESIS_HASH = "0" * 64


def compute_audit_hash(
    previous_hash: str,
    event_id: str,
    at_iso: str,
    user_id: str | None,
    event_type: str,
    entity_type: str,
    entity_id: str | None,
    company_id: str | None,
    outcome: str,
    changes: list[dict],
) -> str:
    payload = json.dumps(
        {
            "id": event_id,
            "at": at_iso,
            "user_id": user_id,
            "event_type": event_type,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "company_id": company_id,
            "outcome": outcome,
            "changes": changes,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(f"{previous_hash}|{payload}".encode("utf-8")).hexdigest()


async def record_audit_log(
    db: AsyncSession,
    *,
    event_type: str,
    entity_type: str,
    entity_id: str | None = None,
    user_id: str | None = None,
    user_name: str = "System",
    company_id: str | None = "cmp-demo",
    branch_id: str | None = None,
    ip: str = "127.0.0.1",
    user_agent: str = "API",
    reason: str | None = None,
    changes: list[dict] | None = None,
    outcome: str = "SUCCESS",
    at: datetime | None = None,
) -> AuditLogModel:
    last_stmt = select(AuditLogModel).order_by(desc(AuditLogModel.sequence)).limit(1).with_for_update()
    last_row = await db.scalar(last_stmt)
    prev_hash = last_row.hash if last_row else GENESIS_HASH

    occurred = at or datetime.now(timezone.utc)
    if occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=timezone.utc)
    at_iso = occurred.isoformat()
    event_id = f"aud-{uuid.uuid4().hex[:12]}"
    clean_changes = changes or []

    entry_hash = compute_audit_hash(
        previous_hash=prev_hash,
        event_id=event_id,
        at_iso=at_iso,
        user_id=user_id,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        company_id=company_id,
        outcome=outcome,
        changes=clean_changes,
    )

    row = AuditLogModel(
        id=event_id,
        at=occurred,
        company_id=company_id,
        branch_id=branch_id,
        user_id=user_id,
        user_name=user_name,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        ip=ip,
        user_agent=user_agent[:250],
        correlation_id=get_correlation_id(),
        reason=reason,
        changes=clean_changes,
        outcome=outcome,
        previous_hash=prev_hash,
        hash=entry_hash,
    )
    db.add(row)
    await db.flush()
    return row


def serialize_audit_event(row: AuditLogModel) -> dict:
    at_dt = row.at if row.at.tzinfo else row.at.replace(tzinfo=timezone.utc)
    return {
        "id": row.id,
        "sequence": row.sequence,
        "at": at_dt.isoformat(),
        "user_id": row.user_id,
        "user_name": row.user_name,
        "event_type": row.event_type,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "company_id": row.company_id,
        "branch_id": row.branch_id,
        "ip": row.ip,
        "user_agent": row.user_agent,
        "correlation_id": row.correlation_id,
        "reason": row.reason,
        "changes": row.changes or [],
        "outcome": row.outcome,
        "hash": row.hash,
        "previous_hash": row.previous_hash,
    }


async def verify_audit_chain(db: AsyncSession, company_id: str | None = None) -> dict:
    stmt = select(AuditLogModel).order_by(AuditLogModel.sequence.asc())
    rows = list((await db.scalars(stmt)).all())
    broken_at: int | None = None
    expected_prev = GENESIS_HASH

    for row in rows:
        at_dt = row.at if row.at.tzinfo else row.at.replace(tzinfo=timezone.utc)
        recomputed = compute_audit_hash(
            previous_hash=row.previous_hash,
            event_id=row.id,
            at_iso=at_dt.isoformat(),
            user_id=row.user_id,
            event_type=row.event_type,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            company_id=row.company_id,
            outcome=row.outcome,
            changes=row.changes or [],
        )
        if row.previous_hash != expected_prev or row.hash != recomputed:
            broken_at = row.sequence
            break
        expected_prev = row.hash

    scoped_count = sum(1 for r in rows if not company_id or r.company_id in (company_id, None))
    return {
        "ok": broken_at is None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "events": scoped_count,
        "broken_at": broken_at,
    }


def export_audit_csv(rows: list[AuditLogModel]) -> bytes:
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Excel Khmer Unicode compatibility (NFR-CMP-003)
    writer = csv.writer(buf)
    writer.writerow(
        ["sequence", "at", "user_name", "event_type", "entity_type", "entity_id", "company_id", "branch_id", "ip", "outcome", "reason", "hash"]
    )
    for r in rows:
        at_dt = r.at if r.at.tzinfo else r.at.replace(tzinfo=timezone.utc)
        writer.writerow(
            [
                r.sequence,
                at_dt.isoformat(),
                r.user_name,
                r.event_type,
                r.entity_type,
                r.entity_id or "",
                r.company_id or "",
                r.branch_id or "",
                r.ip,
                r.outcome,
                r.reason or "",
                r.hash,
            ]
        )
    return buf.getvalue().encode("utf-8")
