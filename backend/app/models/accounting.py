"""SQLAlchemy 2.0 Accounting Core, Sequences, Idempotency, Attachments, Settings & Hash-Chained AuditLog models."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AccountModel(Base):
    __tablename__ = "chart_of_accounts"
    __table_args__ = (UniqueConstraint("company_id", "code", name="uq_coa_company_code"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_km: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)  # ASSET | LIABILITY | EQUITY | REVENUE | EXPENSE
    category: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    parent_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("chart_of_accounts.id"), nullable=True)
    normal_balance: Mapped[str] = mapped_column(String(10), nullable=False)  # DEBIT | CREDIT
    is_posting: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_control: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    control_module: Mapped[str | None] = mapped_column(String(30), nullable=True)
    is_contra: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    currency: Mapped[str | None] = mapped_column(String(10), nullable=True)
    cash_flow_class: Mapped[str | None] = mapped_column(String(20), nullable=True)
    statement_line: Mapped[str | None] = mapped_column(String(80), nullable=True)
    effective_from: Mapped[str | None] = mapped_column(String(10), nullable=True)
    effective_to: Mapped[str | None] = mapped_column(String(10), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    pending_change: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class JournalEntryModel(Base):
    __tablename__ = "journal_entries"
    __table_args__ = (UniqueConstraint("company_id", "journal_no", name="uq_journal_company_no"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    type: Mapped[str] = mapped_column(String(24), default="MANUAL", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="DRAFT", index=True, nullable=False)
    posting_date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    document_date: Mapped[str] = mapped_column(String(10), nullable=False)
    period_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)

    source_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    source_href: Mapped[str | None] = mapped_column(String(255), nullable=True)

    reverses_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reverses_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reversed_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reversed_by_no: Mapped[str | None] = mapped_column(String(40), nullable=True)

    posted_in_reopened: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    self_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    total_debit_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    total_credit_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    difference_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)

    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    delegated_to_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delegated_to_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    posted_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    approval_steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    attachments: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    lines: Mapped[list["JournalLineModel"]] = relationship(
        "JournalLineModel",
        back_populates="journal",
        cascade="all, delete-orphan",
        order_by="JournalLineModel.line_no",
        lazy="selectin",
    )


class JournalLineModel(Base):
    __tablename__ = "journal_entry_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    journal_entry_id: Mapped[str] = mapped_column(String(64), ForeignKey("journal_entries.id", ondelete="CASCADE"), index=True, nullable=False)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("chart_of_accounts.id"), index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal("1"), nullable=False)
    debit_txn: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    credit_txn: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    debit_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    credit_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    department_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dimensions: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    party_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    party_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reconciliation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    journal: Mapped["JournalEntryModel"] = relationship("JournalEntryModel", back_populates="lines")


class DocumentSequenceModel(Base):
    __tablename__ = "document_sequences"
    __table_args__ = (UniqueConstraint("company_id", "doc_type", "year", name="uq_doc_sequence"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    doc_type: Mapped[str] = mapped_column(String(40), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    prefix: Mapped[str] = mapped_column(String(20), nullable=False)
    padding: Mapped[int] = mapped_column(Integer, default=6, nullable=False)
    next_value: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class IdempotencyRecordModel(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("scope", "key", name="uq_idempotency_scope_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(200), nullable=False)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AuditLogModel(Base):
    __tablename__ = "audit_logs"

    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)
    company_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    user_name: Mapped[str] = mapped_column(String(160), default="System", nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(60), index=True, nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ip: Mapped[str] = mapped_column(String(64), default="127.0.0.1", nullable=False)
    user_agent: Mapped[str] = mapped_column(String(255), default="API", nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    changes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), default="SUCCESS", nullable=False)  # SUCCESS | DENIED | FAILED
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)


class CompanySettingModel(Base):
    __tablename__ = "company_settings"
    __table_args__ = (UniqueConstraint("company_id", "group_id", name="uq_company_setting_group"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    group_id: Mapped[str] = mapped_column(String(40), nullable=False)
    value: Mapped[dict | list] = mapped_column(JSON, nullable=False)
    critical_fields: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    read_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pending: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class AttachmentModel(Base):
    __tablename__ = "attachments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    object_key: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by: Mapped[str] = mapped_column(String(160), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
