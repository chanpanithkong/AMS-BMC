"""SQLAlchemy 2.0 Operational Subledger Models: AR, AP, TAX, CB, EXP, FA, BUD, FXR, INV, IMP & Exports."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TaxCodeModel(Base):
    __tablename__ = "tax_codes"
    __table_args__ = (UniqueConstraint("company_id", "code", name="uq_tax_company_code"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_km: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # OUTPUT | INPUT | EXEMPT
    method: Mapped[str] = mapped_column(String(20), default="EXCLUSIVE", nullable=False)  # EXCLUSIVE | INCLUSIVE
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("chart_of_accounts.id"), nullable=False)
    rates: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    verification: Mapped[str] = mapped_column(String(20), default="UNVERIFIED", nullable=False)  # VERIFIED | UNVERIFIED
    verified_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    verified_at: Mapped[str | None] = mapped_column(String(30), nullable=True)
    verification_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class PartyModel(Base):
    """Unified Customer (`kind='CUSTOMER'`) & Supplier (`kind='SUPPLIER'`) subledger master."""

    __tablename__ = "parties"
    __table_args__ = (UniqueConstraint("company_id", "kind", "code", name="uq_party_company_kind_code"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), index=True, nullable=False)  # CUSTOMER | SUPPLIER
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_km: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    tax_id: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    credit_limit: Mapped[Decimal | None] = mapped_column(Numeric(19, 4), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False)  # ACTIVE | INACTIVE | DRAFT | VERIFIED | BLOCKED
    contact_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    email: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    address: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    bank: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class InvoiceModel(Base):
    """Customer Invoice (`side='AR'`) and Supplier Invoice (`side='AP'`)."""

    __tablename__ = "invoices"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    side: Mapped[str] = mapped_column(String(10), index=True, nullable=False)  # AR | AP
    number: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    party_id: Mapped[str] = mapped_column(String(64), ForeignKey("parties.id"), index=True, nullable=False)
    party_name: Mapped[str] = mapped_column(String(200), nullable=False)
    party_name_km: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    supplier_invoice_no: Mapped[str | None] = mapped_column(String(80), nullable=True)
    supplier_invoice_no_norm: Mapped[str | None] = mapped_column(String(80), index=True, nullable=True)
    duplicate_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    due_date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    terms_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal("1"), nullable=False)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    department_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reference: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)

    status: Mapped[str] = mapped_column(String(24), default="DRAFT", index=True, nullable=False)
    is_opening: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    credit_limit_exceeded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    self_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    lines: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    discount_total: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    tax_total: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    total_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    amount_settled: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    outstanding: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)

    journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reprint_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    approval_steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    settlements: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    attachments: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CreditNoteModel(Base):
    __tablename__ = "customer_credit_notes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    invoice_id: Mapped[str] = mapped_column(String(64), ForeignKey("invoices.id"), index=True, nullable=False)
    invoice_no: Mapped[str] = mapped_column(String(40), nullable=False)
    party_id: Mapped[str] = mapped_column(String(64), ForeignKey("parties.id"), index=True, nullable=False)
    party_name: Mapped[str] = mapped_column(String(200), nullable=False)
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal("1"), nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="DRAFT", nullable=False)
    lines: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    tax_total: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    total_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    approval_steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class PartyPaymentModel(Base):
    """Customer Receipt (`side='AR'`) and Supplier Payment (`side='AP'`)."""

    __tablename__ = "party_payments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    side: Mapped[str] = mapped_column(String(10), index=True, nullable=False)  # AR | AP
    number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    party_id: Mapped[str] = mapped_column(String(64), ForeignKey("parties.id"), index=True, nullable=False)
    party_name: Mapped[str] = mapped_column(String(200), nullable=False)
    party_name_km: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False)  # CashBankAccountModel.id
    method: Mapped[str] = mapped_column(String(30), default="BANK_TRANSFER", nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal("1"), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    amount_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    allocated: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    unapplied: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    reference: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    bank_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="DRAFT", index=True, nullable=False)
    allocations: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    approval_steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class CashBankAccountModel(Base):
    __tablename__ = "cash_bank_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), index=True, nullable=False)  # BANK | CASH
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_km: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    bank_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    account_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    gl_account_id: Mapped[str] = mapped_column(String(64), ForeignKey("chart_of_accounts.id"), nullable=False)
    gl_account_code: Mapped[str] = mapped_column(String(20), nullable=False)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    custodian: Mapped[str | None] = mapped_column(String(160), nullable=True)
    min_balance: Mapped[Decimal | None] = mapped_column(Numeric(19, 4), nullable=True)
    statement_mapping: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class CashTransactionModel(Base):
    __tablename__ = "cash_transactions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), ForeignKey("companies.id"), index=True, nullable=False)
    number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    type: Mapped[str] = mapped_column(String(24), index=True, nullable=False)  # RECEIPT | PAYMENT | TRANSFER | DEPOSIT | WITHDRAWAL | BANK_CHARGE
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", index=True, nullable=False)
    date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("cash_bank_accounts.id"), index=True, nullable=False)
    to_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal("1"), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    to_amount: Mapped[Decimal | None] = mapped_column(Numeric(19, 4), nullable=True)
    to_exchange_rate: Mapped[Decimal | None] = mapped_column(Numeric(24, 12), nullable=True)
    amount_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    payee_payer: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    reference: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    department_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lines: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class BankStatementImportModel(Base):
    __tablename__ = "bank_statement_imports"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    bank_account_id: Mapped[str] = mapped_column(String(64), ForeignKey("cash_bank_accounts.id"), index=True, nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="PREVIEW", nullable=False)  # PREVIEW | COMMITTED
    mapping: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    rows: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    valid_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_lines: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    imported_by: Mapped[str] = mapped_column(String(160), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BankStatementLineModel(Base):
    __tablename__ = "bank_statement_lines"
    __table_args__ = (UniqueConstraint("bank_account_id", "row_hash", name="uq_stmt_line_hash"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    bank_account_id: Mapped[str] = mapped_column(String(64), ForeignKey("cash_bank_accounts.id"), index=True, nullable=False)
    import_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reference: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 4), nullable=False)  # positive deposit, negative payment
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reconciliation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class BankReconciliationModel(Base):
    __tablename__ = "bank_reconciliations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    bank_account_id: Mapped[str] = mapped_column(String(64), ForeignKey("cash_bank_accounts.id"), index=True, nullable=False)
    statement_date: Mapped[str] = mapped_column(String(10), nullable=False)
    statement_opening: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    statement_closing: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="IN_PROGRESS", nullable=False)  # IN_PROGRESS | COMPLETED
    matches: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class ExpenseCategoryModel(Base):
    __tablename__ = "expense_categories"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_km: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("chart_of_accounts.id"), nullable=False)
    account_code: Mapped[str] = mapped_column(String(20), nullable=False)
    attachment_always: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    attachment_above: Mapped[Decimal | None] = mapped_column(Numeric(19, 4), nullable=True)


class ExpenseModel(Base):
    __tablename__ = "expenses"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="DRAFT", index=True, nullable=False)
    date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    category_id: Mapped[str] = mapped_column(String(64), ForeignKey("expense_categories.id"), nullable=False)
    payee: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reference: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    payment_mode: Mapped[str] = mapped_column(String(24), default="PAID_NOW", nullable=False)  # PAID_NOW | UNPAID | EMPLOYEE_CLAIM
    payment_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal("1"), nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    tax_code_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    total_base: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    allocations: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    settlement: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    approval_steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    attachments: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class AssetCategoryModel(Base):
    __tablename__ = "asset_categories"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_km: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    cost_account_id: Mapped[str] = mapped_column(String(64), nullable=False)
    accumulated_account_id: Mapped[str] = mapped_column(String(64), nullable=False)
    expense_account_id: Mapped[str] = mapped_column(String(64), nullable=False)
    method: Mapped[str] = mapped_column(String(30), default="STRAIGHT_LINE", nullable=False)
    useful_life_months: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    convention: Mapped[str] = mapped_column(String(20), default="NEXT_MONTH", nullable=False)


class FixedAssetModel(Base):
    __tablename__ = "fixed_assets"
    __table_args__ = (UniqueConstraint("company_id", "tag", name="uq_asset_company_tag"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    tag: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_km: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    category_id: Mapped[str] = mapped_column(String(64), ForeignKey("asset_categories.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="ACTIVE", index=True, nullable=False)  # DRAFT | ACTIVE | FULLY_DEPRECIATED | DISPOSAL_PENDING | DISPOSED
    source: Mapped[str] = mapped_column(String(24), default="MANUAL", nullable=False)
    source_invoice_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acquisition_date: Mapped[str] = mapped_column(String(10), nullable=False)
    in_service_date: Mapped[str] = mapped_column(String(10), nullable=False)
    cost: Mapped[Decimal] = mapped_column(Numeric(19, 4), nullable=False)
    residual_value: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    useful_life_months: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    method: Mapped[str] = mapped_column(String(30), default="STRAIGHT_LINE", nullable=False)
    annual_rate: Mapped[Decimal | None] = mapped_column(Numeric(9, 4), nullable=True)
    convention: Mapped[str] = mapped_column(String(20), default="NEXT_MONTH", nullable=False)
    brought_forward: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    posted_depreciation: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)  # period_code -> amount
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    department_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    location: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    custodian: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    supplier_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acquisition_journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acquisition_journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    disposal: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class DepreciationRunModel(Base):
    __tablename__ = "depreciation_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    period_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    period_code: Mapped[str] = mapped_column(String(20), nullable=False)
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", nullable=False)
    lines: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    skipped_tags: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    approval_steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class BudgetModel(Base):
    __tablename__ = "budgets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    fiscal_year_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="DRAFT", nullable=False)  # DRAFT | SUBMITTED | APPROVED | REJECTED | SUPERSEDED
    lines: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    approved_by_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    notified_thresholds: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class FxRevaluationModel(Base):
    __tablename__ = "fx_revaluations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    period_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    period_code: Mapped[str] = mapped_column(String(20), nullable=False)
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    reversal_date: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", nullable=False)
    lines: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    not_revalued: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    net_difference: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"), nullable=False)
    journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reversal_journal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reversal_journal_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    preparer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    preparer_name: Mapped[str] = mapped_column(String(160), nullable=False)


class InventoryEventModel(Base):
    __tablename__ = "inventory_events"
    __table_args__ = (UniqueConstraint("company_id", "source_event_id", name="uq_inv_source_event"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(80), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False)  # RECEIPT | ISSUE | ADJUSTMENT | WRITE_OFF | RETURN
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    item: Mapped[str] = mapped_column(String(200), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(19, 6), default=Decimal("1"), nullable=False)
    value: Mapped[Decimal] = mapped_column(Numeric(19, 4), nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    journal_id: Mapped[str] = mapped_column(String(64), nullable=False)
    journal_no: Mapped[str] = mapped_column(String(40), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class InventoryValuationModel(Base):
    __tablename__ = "inventory_valuations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(19, 4), nullable=False)
    method: Mapped[str] = mapped_column(String(30), default="WEIGHTED_AVERAGE", nullable=False)
    source: Mapped[str] = mapped_column(String(160), default="Warehouse system", nullable=False)


class ImportBatchModel(Base):
    __tablename__ = "import_batches"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    type: Mapped[str] = mapped_column(String(30), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="VALIDATED", nullable=False)  # VALIDATED | FAILED | COMMITTED | ROLLED_BACK
    rows: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    errors: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_by: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ExportJobModel(Base):
    __tablename__ = "export_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    report_id: Mapped[str] = mapped_column(String(80), nullable=False)
    format: Mapped[str] = mapped_column(String(12), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    object_key: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
