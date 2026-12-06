"""SQLAlchemy 2.0 Organisation, Calendar, Currency, FX Rate, Dimension & Notification models (ORG, FX, CLS, WFL)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CurrencyModel(Base):
    __tablename__ = "currencies"

    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    name_km: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    symbol: Mapped[str] = mapped_column(String(12), default="$", nullable=False)
    decimals: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class CompanyModel(Base):
    __tablename__ = "companies"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_km: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    tax_id: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    address: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    base_currency: Mapped[str] = mapped_column(String(10), ForeignKey("currencies.code"), default="USD", nullable=False)
    accounting_basis: Mapped[str] = mapped_column(String(20), default="ACCRUAL", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False)  # SETUP | ACTIVE | INACTIVE

    retained_earnings_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rounding_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fx_gain_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fx_loss_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fx_unrealised_gain_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fx_unrealised_loss_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    reduced_sod: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    block_unverified_tax: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    opening_signed_off: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BranchModel(Base):
    __tablename__ = "branches"
    __table_args__ = (UniqueConstraint("company_id", "code", name="uq_branch_company_code"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_km: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class DepartmentModel(Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("company_id", "code", name="uq_department_company_code"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_km: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class FiscalYearModel(Base):
    __tablename__ = "fiscal_years"
    __table_args__ = (UniqueConstraint("company_id", "name", name="uq_fy_company_name"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    start_date: Mapped[str] = mapped_column(String(10), nullable=False)
    end_date: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="OPEN", nullable=False)  # OPEN | CLOSED
    closing_journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AccountingPeriodModel(Base):
    __tablename__ = "accounting_periods"
    __table_args__ = (UniqueConstraint("fiscal_year_id", "period_no", name="uq_period_fy_no"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    fiscal_year_id: Mapped[str] = mapped_column(String(64), ForeignKey("fiscal_years.id"), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    period_no: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    name_km: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    start_date: Mapped[str] = mapped_column(String(10), nullable=False)
    end_date: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="OPEN", nullable=False)  # OPEN | SOFT_CLOSED | CLOSED | REOPENED
    reopen_request: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    was_reopened: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    checklist_ticks: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class ExchangeRateModel(Base):
    __tablename__ = "exchange_rates"
    __table_args__ = (
        UniqueConstraint("company_id", "from_currency", "to_currency", "rate_type", "rate_date", name="uq_exchange_rate"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    rate_date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    from_currency: Mapped[str] = mapped_column(String(10), ForeignKey("currencies.code"), nullable=False)
    to_currency: Mapped[str] = mapped_column(String(10), ForeignKey("currencies.code"), nullable=False)
    rate_type: Mapped[str] = mapped_column(String(20), default="TRANSACTION", nullable=False)
    # DECISIONS D-P2-07: store 12 decimal places exact (`Numeric(24, 12)`)
    rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    source: Mapped[str] = mapped_column(String(120), default="Manual entry", nullable=False)
    entered_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class DimensionModel(Base):
    __tablename__ = "dimensions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    name_km: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    values: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class NotificationModel(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    title_km: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    body_km: Mapped[str] = mapped_column(Text, default="", nullable=False)
    read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    link: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
