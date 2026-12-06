"""Idempotent operational seeder for AMS (`Demo Trading Co., Ltd.`, 56 COA accounts, 10 roles/users, Q1–Q2 2027 books)."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.decimal_math import fmt_money, quantize_rate
from app.core.rbac import DEFAULT_ROLE_PERMISSIONS, ROLES, ROLE_METADATA
from app.core.security import DEMO_TOTP_SECRET, hash_password
from app.models.accounting import (
    AccountModel,
    CompanySettingModel,
    DocumentSequenceModel,
    JournalEntryModel,
    JournalLineModel,
)
from app.models.auth import RoleModel, UserModel
from app.models.operations import (
    AssetCategoryModel,
    BankReconciliationModel,
    BankStatementLineModel,
    BudgetModel,
    CashBankAccountModel,
    CashTransactionModel,
    DepreciationRunModel,
    ExpenseCategoryModel,
    ExpenseModel,
    FixedAssetModel,
    InventoryValuationModel,
    InvoiceModel,
    PartyModel,
    PartyPaymentModel,
    TaxCodeModel,
)
from app.models.org import (
    AccountingPeriodModel,
    BranchModel,
    CompanyModel,
    CurrencyModel,
    DepartmentModel,
    DimensionModel,
    ExchangeRateModel,
    FiscalYearModel,
    NotificationModel,
)
from app.services.audit_service import record_audit_log

COMPANY_ID = "cmp-demo"
DEMO_PASSWORD = "Demo@1234"

COA_ROWS: list[tuple] = [
    ("1000", None, "Assets", "ទ្រព្យសកម្ម", "ASSET", False, {}),
    ("1100", "1000", "Cash and cash equivalents", "សាច់ប្រាក់ និងសាច់ប្រាក់សមមូល", "ASSET", False, {}),
    ("1101", "1100", "Cash on hand – USD", "សាច់ប្រាក់ក្នុងដៃ – ដុល្លារ", "ASSET", True, {"currency": "USD", "cash": True}),
    ("1102", "1100", "Cash on hand – KHR", "សាច់ប្រាក់ក្នុងដៃ – រៀល", "ASSET", True, {"currency": "KHR", "cash": True}),
    ("1103", "1100", "Petty cash", "សាច់ប្រាក់បន្តិចបន្តួច", "ASSET", True, {"cash": True}),
    ("1110", "1100", "Bank – current account USD", "ធនាគារ – គណនីចរន្ត ដុល្លារ", "ASSET", True, {"control": "BANK", "currency": "USD", "cash": True}),
    ("1111", "1100", "Bank – current account KHR", "ធនាគារ – គណនីចរន្ត រៀល", "ASSET", True, {"control": "BANK", "currency": "KHR", "cash": True}),
    ("1200", "1000", "Accounts receivable – trade", "គណនីត្រូវទទួល – ពាណិជ្ជកម្ម", "ASSET", True, {"control": "AR"}),
    ("1210", "1000", "Allowance for doubtful debts", "សំវិធានធនបំណុលសង្ស័យ", "ASSET", True, {"contra": True}),
    ("1300", "1000", "Inventory", "សន្និធិ", "ASSET", True, {"control": "INVENTORY"}),
    ("1400", "1000", "Prepayments", "បុរេប្រទាន", "ASSET", True, {}),
    ("1410", "1000", "Input tax recoverable", "ពន្ធធាតុចូលអាចទាមទារបាន", "ASSET", True, {"control": "TAX"}),
    ("1420", "1000", "Supplier advances", "បុរេប្រទានដល់អ្នកផ្គត់ផ្គង់", "ASSET", True, {}),
    ("1500", "1000", "Property, plant and equipment – cost", "ទ្រព្យ រោងចក្រ និងបរិក្ខារ – ថ្លៃដើម", "ASSET", False, {}),
    ("1510", "1500", "Office equipment – cost", "បរិក្ខារការិយាល័យ – ថ្លៃដើម", "ASSET", True, {"control": "FIXED_ASSETS"}),
    ("1520", "1500", "Vehicles – cost", "យានយន្ត – ថ្លៃដើម", "ASSET", True, {"control": "FIXED_ASSETS"}),
    ("1590", "1500", "Accumulated depreciation", "រំលស់បង្គរ", "ASSET", True, {"contra": True}),
    ("2000", None, "Liabilities", "បំណុល", "LIABILITY", False, {}),
    ("2100", "2000", "Accounts payable – trade", "គណនីត្រូវសង – ពាណិជ្ជកម្ម", "LIABILITY", True, {"control": "AP"}),
    ("2150", "2000", "Accrued liabilities", "បំណុលបង្គរ", "LIABILITY", True, {}),
    ("2160", "2000", "Employee claims payable", "សំណងបុគ្គលិកត្រូវសង", "LIABILITY", True, {}),
    ("2170", "2000", "Salaries payable", "ប្រាក់បៀវត្សត្រូវសង", "LIABILITY", True, {"sensitive": True}),
    ("2200", "2000", "Output tax payable", "ពន្ធធាតុចេញត្រូវបង់", "LIABILITY", True, {"control": "TAX"}),
    ("2300", "2000", "Customer advances / unapplied receipts", "បុរេប្រទានពីអតិថិជន / បង្កាន់ដៃមិនទាន់កាត់កង", "LIABILITY", True, {}),
    ("2500", "2000", "Loans payable", "ប្រាក់កម្ចីត្រូវសង", "LIABILITY", True, {}),
    ("3000", None, "Equity", "មូលធន", "EQUITY", False, {}),
    ("3100", "3000", "Owner’s capital", "ដើមទុនម្ចាស់", "EQUITY", True, {}),
    ("3200", "3000", "Retained earnings", "ចំណេញរក្សាទុក", "EQUITY", True, {}),
    ("3300", "3000", "Owner’s drawings", "ការដកប្រាក់របស់ម្ចាស់", "EQUITY", True, {"sensitive": True, "contra": True}),
    ("4000", None, "Revenue", "ចំណូល", "REVENUE", False, {}),
    ("4100", "4000", "Sales revenue", "ចំណូលពីការលក់", "REVENUE", True, {}),
    ("4200", "4000", "Service revenue", "ចំណូលពីសេវាកម្ម", "REVENUE", True, {}),
    ("4900", "4000", "Sales returns and allowances", "ការបង្វិលទំនិញលក់ និងការបញ្ចុះតម្លៃ", "REVENUE", True, {"contra": True}),
    ("5000", None, "Cost of sales", "ថ្លៃដើមលក់", "EXPENSE", False, {}),
    ("5100", "5000", "Cost of goods sold", "ថ្លៃដើមទំនិញបានលក់", "EXPENSE", True, {}),
    ("6000", None, "Operating expenses", "ចំណាយប្រតិបត្តិការ", "EXPENSE", False, {}),
    ("6100", "6000", "Rent expense", "ចំណាយជួល", "EXPENSE", True, {}),
    ("6200", "6000", "Utilities expense", "ចំណាយទឹកភ្លើង", "EXPENSE", True, {}),
    ("6300", "6000", "Salaries and wages", "ប្រាក់បៀវត្ស និងប្រាក់ឈ្នួល", "EXPENSE", True, {"sensitive": True}),
    ("6400", "6000", "Travel expense", "ចំណាយធ្វើដំណើរ", "EXPENSE", True, {}),
    ("6500", "6000", "Repairs and maintenance", "ចំណាយជួសជុល និងថែទាំ", "EXPENSE", True, {}),
    ("6600", "6000", "Depreciation expense", "ចំណាយរំលស់", "EXPENSE", True, {}),
    ("6700", "6000", "Bad debt expense", "ចំណាយបំណុលអាក្រក់", "EXPENSE", True, {}),
    ("6800", "6000", "Bank charges", "កម្រៃសេវាធនាគារ", "EXPENSE", True, {}),
    ("7000", None, "Other income", "ចំណូលផ្សេងៗ", "REVENUE", False, {}),
    ("7100", "7000", "Interest income", "ចំណូលការប្រាក់", "REVENUE", True, {}),
    ("7300", "7000", "Realised FX gain", "ចំណេញពីអត្រាប្តូរប្រាក់ដែលបានសម្រេច", "REVENUE", True, {}),
    ("7400", "7000", "Unrealised FX gain", "ចំណេញពីអត្រាប្តូរប្រាក់មិនទាន់សម្រេច", "REVENUE", True, {}),
    ("7500", "7000", "Gain on disposal of assets", "ចំណេញពីការលក់ទ្រព្យសកម្ម", "REVENUE", True, {}),
    ("8000", None, "Other expenses", "ចំណាយផ្សេងៗ", "EXPENSE", False, {}),
    ("8200", "8000", "Interest expense", "ចំណាយការប្រាក់", "EXPENSE", True, {}),
    ("8310", "8000", "Realised FX loss", "ខាតពីអត្រាប្តូរប្រាក់ដែលបានសម្រេច", "EXPENSE", True, {}),
    ("8410", "8000", "Unrealised FX loss", "ខាតពីអត្រាប្តូរប្រាក់មិនទាន់សម្រេច", "EXPENSE", True, {}),
    ("8500", "8000", "Loss on disposal of assets", "ខាតពីការលក់ទ្រព្យសកម្ម", "EXPENSE", True, {}),
    ("8900", "8000", "Rounding differences", "លម្អៀងពីការបង្គត់", "EXPENSE", True, {}),
    ("9999", None, "Suspense", "គណនីបណ្តោះអាសន្ន", "ASSET", True, {}),
]

USER_ROWS: list[tuple[str, str, str, str, Decimal | None]] = [
    ("SYSADMIN", "sysadmin", "Sok Dara", "សុខ ដារ៉ា", Decimal("0")),
    ("OWNER", "owner", "Chan Sopheap", "ចាន់ សុភាព", None),
    ("FINMGR", "finmgr", "Keo Vannak", "កែវ វណ្ណៈ", Decimal("50000")),
    ("ACCT", "acct", "Ly Sreymom", "លី ស្រីមុំ", Decimal("5000")),
    ("APO", "apo", "Heng Pisey", "ហេង ពិសី", Decimal("0")),
    ("ARO", "aro", "Chea Sokha", "ជា សុខា", Decimal("0")),
    ("CASHIER", "cashier", "Nhem Bopha", "ញ៉ែម បុប្ផា", Decimal("0")),
    ("AUDITOR", "auditor", "Tep Rithy", "ទេព រិទ្ធី", Decimal("0")),
    ("DEPTMGR", "deptmgr", "Pich Samnang", "ពេជ្រ សំណាង", Decimal("2000")),
    ("READONLY", "readonly", "Ouk Chenda", "អ៊ុក ចិន្តា", Decimal("0")),
]

MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
MONTHS_KM = ["មករា", "កុម្ភៈ", "មីនា", "មេសា", "ឧសភា", "មិថុនា", "កក្កដា", "សីហា", "កញ្ញា", "តុលា", "វិច្ឆិកា", "ធ្នូ"]


def _category(code: str, acc_type: str) -> str:
    n = int(code)
    if acc_type == "ASSET":
        return "Current assets" if n < 1500 else ("Non-current assets" if n < 2000 else "Suspense")
    if acc_type == "LIABILITY":
        return "Current liabilities" if n < 2500 else "Non-current liabilities"
    if acc_type == "EQUITY":
        return "Equity"
    if acc_type == "REVENUE":
        return "Operating revenue" if n < 7000 else "Other income"
    return "Cost of sales" if n < 6000 else ("Operating expenses" if n < 8000 else "Other expenses")


def _inverse_rate(khr_per_usd: int) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 36
        ctx.rounding = ROUND_HALF_UP
        return (Decimal("1") / Decimal(khr_per_usd)).quantize(Decimal("0.000000000001"), rounding=ROUND_HALF_UP)


async def seed_database(db: AsyncSession) -> None:
    existing = await db.scalar(select(CompanyModel).where(CompanyModel.id == COMPANY_ID))
    if existing is not None:
        return

    # 1. Currencies
    db.add_all(
        [
            CurrencyModel(code="USD", name="US dollar", name_km="ដុល្លារអាមេរិក", symbol="$", decimals=2, is_active=True),
            CurrencyModel(code="KHR", name="Cambodian riel", name_km="រៀល", symbol="៛", decimals=0, is_active=True),
            CurrencyModel(code="THB", name="Thai baht", name_km="បាតថៃ", symbol="฿", decimals=2, is_active=True),
        ]
    )
    await db.flush()

    # 2. Company, Branches, Departments
    company = CompanyModel(
        id=COMPANY_ID,
        code="DEMO",
        name="Demo Trading Co., Ltd.",
        name_km="ក្រុមហ៊ុន ដេម៉ូ ត្រេឌីង ឯ.ក",
        tax_id="L001-100000001",
        address="No. 12, Street 214, Phnom Penh",
        base_currency="USD",
        accounting_basis="ACCRUAL",
        status="ACTIVE",
        retained_earnings_account_id="acc-3200",
        rounding_account_id="acc-8900",
        fx_gain_account_id="acc-7300",
        fx_loss_account_id="acc-8310",
        fx_unrealised_gain_account_id="acc-7400",
        fx_unrealised_loss_account_id="acc-8410",
        reduced_sod=False,
        block_unverified_tax=True,
        opening_signed_off=True,
    )
    db.add(company)
    await db.flush()

    db.add_all(
        [
            BranchModel(id="br-pp", company_id=COMPANY_ID, code="PP", name="Phnom Penh HQ", name_km="ការិយាល័យកណ្តាល ភ្នំពេញ"),
            BranchModel(id="br-sr", company_id=COMPANY_ID, code="SR", name="Siem Reap", name_km="សាខាសៀមរាប"),
            BranchModel(id="br-bb", company_id=COMPANY_ID, code="BB", name="Battambang", name_km="សាខាបាត់ដំបង"),
        ]
    )
    for d_code, d_en, d_km in [
        ("ADMIN", "Admin", "រដ្ឋបាល"),
        ("SALES", "Sales", "ផ្នែកលក់"),
        ("OPS", "Operations", "ប្រតិបត្តិការ"),
        ("FIN", "Finance", "ហិរញ្ញវត្ថុ"),
    ]:
        db.add(DepartmentModel(id=f"dep-{d_code}", company_id=COMPANY_ID, code=d_code, name=d_en, name_km=d_km, is_active=True))

    # 3. Roles & Users
    pwd_hash = hash_password(DEMO_PASSWORD)
    created_hist = [{"id": "h-init", "at": "2026-12-01T02:00:00Z", "user_name": "Sok Dara", "action": "CREATED", "comment": None}]
    for r_code in ROLES:
        en_name, km_name, desc = ROLE_METADATA[r_code]
        db.add(
            RoleModel(
                code=r_code,
                name=en_name,
                name_km=km_name,
                description=desc,
                is_default=True,
                base_role=r_code,
                permissions=list(DEFAULT_ROLE_PERMISSIONS[r_code]),
                is_active=True,
                pending=None,
                history=created_hist,
                version=1,
            )
        )

    mfa_roles = {"OWNER", "FINMGR", "SYSADMIN"}
    for role_code, username, full_en, full_km, limit_val in USER_ROWS:
        has_mfa = role_code in mfa_roles
        db.add(
            UserModel(
                id=f"usr-{username}",
                username=username,
                email=f"{username}@demo.ams.test",
                password_hash=pwd_hash,
                full_name=full_en,
                full_name_km=full_km,
                phone="+855 12 345 678",
                locale="en",
                date_format="DD/MM/YYYY",
                negative_style="brackets",
                mfa_enabled=has_mfa,
                totp_secret=DEMO_TOTP_SECRET if has_mfa else None,
                status="ACTIVE",
                default_company_id=COMPANY_ID,
                assigned_roles=[role_code],
                base_roles=[role_code],
                permissions=list(DEFAULT_ROLE_PERMISSIONS[role_code]),
                company_ids=[COMPANY_ID],
                branch_ids=[],
                department_ids=["dep-OPS"] if role_code == "DEPTMGR" else [],
                cash_account_ids=["cba-cash-usd", "cba-petty"] if role_code == "CASHIER" else [],
                approval_limit=limit_val,
                access_history=created_hist,
                version=1,
            )
        )
    await db.flush()

    # 4. Fiscal Year 2027 & 12 Periods
    fy = FiscalYearModel(id="fy-2027", company_id=COMPANY_ID, name="FY 2027", start_date="2027-01-01", end_date="2027-12-31", status="OPEN")
    db.add(fy)
    await db.flush()

    for idx, (m_en, m_km) in enumerate(zip(MONTHS_EN, MONTHS_KM), start=1):
        m_pad = f"{idx:02d}"
        next_m = date(2027, idx + 1, 1) if idx < 12 else date(2028, 1, 1)
        last_day = (next_m - timedelta(days=1)).day
        st = "CLOSED" if idx <= 2 else ("SOFT_CLOSED" if idx == 3 else "OPEN")
        db.add(
            AccountingPeriodModel(
                id=f"per-2027-{m_pad}",
                company_id=COMPANY_ID,
                fiscal_year_id="fy-2027",
                code=f"2027-{m_pad}",
                period_no=idx,
                name=f"{m_en} 2027",
                name_km=f"{m_km} 2027",
                start_date=f"2027-{m_pad}-01",
                end_date=f"2027-{m_pad}-{last_day:02d}",
                status=st,
                checklist_ticks={},
                history=created_hist,
            )
        )

    # 5. Chart of Accounts (56 accounts)
    for code, parent_code, name_en, name_km, acc_type, is_posting, flags in COA_ROWS:
        debit_normal = acc_type in {"ASSET", "EXPENSE"}
        normal = "DEBIT" if (debit_normal != bool(flags.get("contra"))) else "CREDIT"
        db.add(
            AccountModel(
                id=f"acc-{code}",
                company_id=COMPANY_ID,
                code=code,
                name=name_en,
                name_km=name_km,
                type=acc_type,
                category=_category(code, acc_type),
                parent_id=f"acc-{parent_code}" if parent_code else None,
                normal_balance=normal,
                is_posting=is_posting,
                is_control=bool(flags.get("control")),
                control_module=flags.get("control"),
                is_contra=bool(flags.get("contra")),
                is_sensitive=bool(flags.get("sensitive")),
                currency=flags.get("currency"),
                cash_flow_class="CASH" if flags.get("cash") else None,
                is_active=True,
                history=created_hist,
                version=1,
            )
        )
    await db.flush()

    # 6. Dimensions & Daily 12-Decimal Exchange Rates (2027-01-01 .. 2027-12-31)
    db.add(
        DimensionModel(
            id="dim-project",
            company_id=COMPANY_ID,
            code="PROJECT",
            name="Project",
            name_km="គម្រោង",
            values=[
                {"id": "prj-001", "code": "P-001", "name": "Retail expansion", "name_km": "ការពង្រីកលក់រាយ"},
                {"id": "prj-002", "code": "P-002", "name": "Warehouse upgrade", "name_km": "ការកែលម្អឃ្លាំង"},
                {"id": "prj-003", "code": "P-003", "name": "Website relaunch", "name_km": "ការបើកគេហទំព័រឡើងវិញ"},
            ],
        )
    )

    cur_d = date(2027, 1, 1)
    end_d = date(2027, 12, 31)
    day_idx = 0
    rate_batch: list[ExchangeRateModel] = []
    while cur_d <= end_d:
        ds = cur_d.isoformat()
        khr_per_usd = 4100 if ds in {"2027-01-01", "2027-03-31", "2027-04-05"} else (4100 + ((day_idx * 7) % 21) - 10)
        rate_batch.append(
            ExchangeRateModel(
                id=f"rate-{ds}",
                company_id=COMPANY_ID,
                rate_date=ds,
                from_currency="KHR",
                to_currency="USD",
                rate_type="TRANSACTION",
                rate=_inverse_rate(khr_per_usd),
                source="Illustrative — manual entry",
                entered_by="usr-finmgr",
            )
        )
        cur_d += timedelta(days=1)
        day_idx += 1
    db.add_all(rate_batch)

    # 7. Tax Codes (Verified + 1 Unverified per V-01 / AT-TAX-03)
    db.add_all(
        [
            TaxCodeModel(
                id="tax-vat-out",
                company_id=COMPANY_ID,
                code="VAT10",
                name="Output VAT 10% (Illustrative)",
                name_km="អាករលើតម្លៃបន្ថែមលក់ 10%",
                kind="OUTPUT",
                method="EXCLUSIVE",
                account_id="acc-2200",
                rates=[{"rate": "10.00", "effective_from": "2027-01-01", "effective_to": None}],
                verification="VERIFIED",
                verified_by="Chan Sopheap",
                verified_at="2027-01-01T01:00:00Z",
                verification_note="Illustrative demo confirmation",
                history=created_hist,
            ),
            TaxCodeModel(
                id="tax-vat-incl",
                company_id=COMPANY_ID,
                code="VAT10-INC",
                name="Output VAT 10% Inclusive",
                name_km="អាករលើតម្លៃបន្ថែមរួមបញ្ចូល 10%",
                kind="OUTPUT",
                method="INCLUSIVE",
                account_id="acc-2200",
                rates=[{"rate": "10.00", "effective_from": "2027-01-01", "effective_to": None}],
                verification="VERIFIED",
                verified_by="Chan Sopheap",
                verified_at="2027-01-01T01:00:00Z",
                verification_note="Illustrative demo confirmation",
                history=created_hist,
            ),
            TaxCodeModel(
                id="tax-vat-in",
                company_id=COMPANY_ID,
                code="IVAT10",
                name="Input VAT 10% (Illustrative)",
                name_km="អាករលើតម្លៃបន្ថែមទិញ 10%",
                kind="INPUT",
                method="EXCLUSIVE",
                account_id="acc-1410",
                rates=[{"rate": "10.00", "effective_from": "2027-01-01", "effective_to": None}],
                verification="VERIFIED",
                verified_by="Chan Sopheap",
                verified_at="2027-01-01T01:00:00Z",
                verification_note="Illustrative demo confirmation",
                history=created_hist,
            ),
            TaxCodeModel(
                id="tax-exempt",
                company_id=COMPANY_ID,
                code="EXEMPT",
                name="Tax Exempt (0%)",
                name_km="លើកលែងពន្ធ (0%)",
                kind="EXEMPT",
                method="EXCLUSIVE",
                account_id="acc-2200",
                rates=[{"rate": "0.00", "effective_from": "2027-01-01", "effective_to": None}],
                verification="VERIFIED",
                verified_by="Chan Sopheap",
                verified_at="2027-01-01T01:00:00Z",
                verification_note="Exempt",
                history=created_hist,
            ),
            TaxCodeModel(
                id="tax-unverified",
                company_id=COMPANY_ID,
                code="TX9-UNV",
                name="Unverified Draft Tax 15%",
                name_km="ពន្ធមិនទាន់ផ្ទៀងផ្ទាត់ 15%",
                kind="OUTPUT",
                method="EXCLUSIVE",
                account_id="acc-2200",
                rates=[{"rate": "15.00", "effective_from": "2027-01-01", "effective_to": None}],
                verification="UNVERIFIED",
                verified_by=None,
                verified_at=None,
                verification_note="",
                history=created_hist,
            ),
        ]
    )

    # 8. Cash & Bank Accounts
    db.add_all(
        [
            CashBankAccountModel(
                id="cba-bank-usd",
                company_id=COMPANY_ID,
                kind="BANK",
                code="ABA-USD",
                name="ABA Bank — Operating USD",
                name_km="ធនាគារ ABA — គណនីចរន្ត USD",
                bank_name="ABA Bank",
                account_number="0001234417",
                currency="USD",
                gl_account_id="acc-1110",
                gl_account_code="1110",
                branch_id="br-pp",
                min_balance=Decimal("5000"),
                statement_mapping={"date": "Date", "description": "Description", "reference": "Reference", "amount": "Amount", "debit": None, "credit": None, "balance": "Balance", "date_format": "YYYY-MM-DD"},
            ),
            CashBankAccountModel(
                id="cba-bank-khr",
                company_id=COMPANY_ID,
                kind="BANK",
                code="ACL-KHR",
                name="ACLEDA Bank — Operating KHR",
                name_km="ធនាគារ អេស៊ីលីដា — គណនីចរន្ត KHR",
                bank_name="ACLEDA Bank",
                account_number="3400998821",
                currency="KHR",
                gl_account_id="acc-1111",
                gl_account_code="1111",
                branch_id="br-pp",
                min_balance=Decimal("10000000"),
            ),
            CashBankAccountModel(
                id="cba-cash-usd",
                company_id=COMPANY_ID,
                kind="CASH",
                code="CASH-USD",
                name="Main Cash Box — USD",
                name_km="បេឡាសាច់ប្រាក់ធំ — USD",
                currency="USD",
                gl_account_id="acc-1101",
                gl_account_code="1101",
                branch_id="br-pp",
                custodian="Nhem Bopha",
                min_balance=Decimal("500"),
            ),
            CashBankAccountModel(
                id="cba-petty",
                company_id=COMPANY_ID,
                kind="CASH",
                code="PETTY-PP",
                name="Petty Cash Float — Phnom Penh",
                name_km="បេឡាសាច់ប្រាក់បន្តិចបន្តួច — ភ្នំពេញ",
                currency="USD",
                gl_account_id="acc-1103",
                gl_account_code="1103",
                branch_id="br-pp",
                custodian="Nhem Bopha",
                min_balance=Decimal("100"),
            ),
        ]
    )

    # 9. Expense Categories & Asset Categories
    db.add_all(
        [
            ExpenseCategoryModel(id="ec-rent", company_id=COMPANY_ID, code="RENT", name="Office & Warehouse Rent", name_km="ចំណាយជួលការិយាល័យ និងឃ្លាំង", account_id="acc-6100", account_code="6100", attachment_above=Decimal("200")),
            ExpenseCategoryModel(id="ec-util", company_id=COMPANY_ID, code="UTIL", name="Electricity, Water & Internet", name_km="ទឹក ភ្លើង និងអ៊ីនធឺណិត", account_id="acc-6200", account_code="6200", attachment_above=Decimal("200")),
            ExpenseCategoryModel(id="ec-travel", company_id=COMPANY_ID, code="TRAVEL", name="Business Travel", name_km="ចំណាយធ្វើដំណើរការងារ", account_id="acc-6400", account_code="6400", attachment_always=True),
            ExpenseCategoryModel(id="ec-maint", company_id=COMPANY_ID, code="MAINT", name="Repairs & Maintenance", name_km="ជួសជុល និងថែទាំ", account_id="acc-6500", account_code="6500", attachment_above=Decimal("200")),
        ]
    )
    db.add_all(
        [
            AssetCategoryModel(id="ac-equip", company_id=COMPANY_ID, code="EQUIP", name="Office & IT Equipment", name_km="បរិក្ខារការិយាល័យ និងព័ត៌មានវិទ្យា", cost_account_id="acc-1510", accumulated_account_id="acc-1590", expense_account_id="acc-6600", method="STRAIGHT_LINE", useful_life_months=36, convention="NEXT_MONTH"),
            AssetCategoryModel(id="ac-veh", company_id=COMPANY_ID, code="VEH", name="Delivery Vehicles", name_km="យានយន្តដឹកជញ្ជូន", cost_account_id="acc-1520", accumulated_account_id="acc-1590", expense_account_id="acc-6600", method="STRAIGHT_LINE", useful_life_months=60, convention="NEXT_MONTH"),
        ]
    )

    # 10. Customers & Suppliers
    db.add_all(
        [
            PartyModel(
                id="cus-001",
                company_id=COMPANY_ID,
                kind="CUSTOMER",
                code="CUS-001",
                name="Mekong Retail Group Co., Ltd.",
                name_km="ក្រុមហ៊ុន មេគង្គ រីថេល គ្រុប ឯ.ក",
                tax_id="K001-900112233",
                currency="USD",
                payment_terms_days=30,
                credit_limit=Decimal("25000"),
                status="ACTIVE",
                contact_name="Sokha Lim",
                email="ap@mekongretail.kh",
                phone="+855 23 990 111",
                address="Preah Monivong Blvd, Phnom Penh",
                history=created_hist,
            ),
            PartyModel(
                id="cus-002",
                company_id=COMPANY_ID,
                kind="CUSTOMER",
                code="CUS-002",
                name="Angkor Hospitality Mart",
                name_km="អង្គរ ហូស្ពីថាលីធី ម៉ាត",
                tax_id="K002-900445566",
                currency="USD",
                payment_terms_days=15,
                credit_limit=Decimal("10000"),
                status="ACTIVE",
                contact_name="Dara Meas",
                email="finance@angkormart.kh",
                phone="+855 63 760 222",
                address="Sivatha Blvd, Siem Reap",
                history=created_hist,
            ),
            PartyModel(
                id="sup-001",
                company_id=COMPANY_ID,
                kind="SUPPLIER",
                code="SUP-001",
                name="Phnom Penh Wholesale Supply Co.",
                name_km="ក្រុមហ៊ុន ភ្នំពេញ ហូលសេល សাপ្លាយ",
                tax_id="L001-800221100",
                currency="USD",
                payment_terms_days=30,
                status="VERIFIED",
                contact_name="Vannary Heng",
                email="billing@ppwholesale.kh",
                phone="+855 23 880 333",
                address="Veng Sreng Blvd, Phnom Penh",
                bank={"bank_name": "ABA Bank", "account_name": "Phnom Penh Wholesale Supply", "account_number": "0008877665", "pending": None},
                history=created_hist,
            ),
            PartyModel(
                id="sup-002",
                company_id=COMPANY_ID,
                kind="SUPPLIER",
                code="SUP-002",
                name="Tonle Sap Logistics Services",
                name_km="សេវាកម្មដឹកជញ្ជូន ទន្លេសាប",
                tax_id="L001-800334455",
                currency="USD",
                payment_terms_days=30,
                status="DRAFT",
                contact_name="Rithy Kim",
                email="accounts@tonlesaplog.kh",
                phone="+855 12 444 555",
                address="Russey Keo, Phnom Penh",
                bank=None,
                history=created_hist,
            ),
        ]
    )
    await db.flush()

    # 11. Opening Balance Journal (2027-01-01) — 100% balanced & reconciled with subledgers!
    # Cash USD 3,000 + Petty 500 + Bank USD 48,000 + Bank KHR (41,000,000 KHR = 10,000 USD) + Inventory 25,000
    # + Office Equip 7,200 + Vehicles 18,000 - Accum Dep 2,700 = Net Assets 109,000
    # Liabilities: Loans 20,000 | Equity: Capital 75,000 + Retained Earnings 14,000 = 109,000
    khr_rate_jan1 = _inverse_rate(4100)
    opening_j = JournalEntryModel(
        id="jnl-opening-2027",
        company_id=COMPANY_ID,
        branch_id="br-pp",
        journal_no="JV-2027-000001",
        type="OPENING",
        status="POSTED",
        posting_date="2027-01-01",
        document_date="2027-01-01",
        period_id="per-2027-01",
        description="Go-live opening balances at 1 January 2027",
        reference="OB-2027",
        currency="USD",
        total_debit_base=Decimal("111700.00"),
        total_credit_base=Decimal("111700.00"),
        difference_base=Decimal("0.00"),
        preparer_id="usr-finmgr",
        preparer_name="Keo Vannak",
        posted_by_id="usr-owner",
        posted_at=datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc),
        history=[{"id": "h-ob", "at": "2027-01-01T02:00:00Z", "user_name": "Chan Sopheap", "action": "POSTED", "comment": "Opening balances"}],
        lines=[
            JournalLineModel(company_id=COMPANY_ID, line_no=1, account_id="acc-1101", description="Opening Cash USD", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("3000"), credit_txn=Decimal("0"), debit_base=Decimal("3000"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=2, account_id="acc-1103", description="Opening Petty Cash", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("500"), credit_txn=Decimal("0"), debit_base=Decimal("500"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=3, account_id="acc-1110", description="Opening ABA Bank USD", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("48000"), credit_txn=Decimal("0"), debit_base=Decimal("48000"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=4, account_id="acc-1111", description="Opening ACLEDA Bank KHR", currency="KHR", exchange_rate=khr_rate_jan1, debit_txn=Decimal("41000000"), credit_txn=Decimal("0"), debit_base=Decimal("10000"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=5, account_id="acc-1300", description="Opening Inventory", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("25000"), credit_txn=Decimal("0"), debit_base=Decimal("25000"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=6, account_id="acc-1510", description="Opening Office Equipment", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("7200"), credit_txn=Decimal("0"), debit_base=Decimal("7200"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=7, account_id="acc-1520", description="Opening Delivery Vehicle", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("18000"), credit_txn=Decimal("0"), debit_base=Decimal("18000"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=8, account_id="acc-1590", description="Opening Accumulated Depreciation", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("2700"), debit_base=Decimal("0"), credit_base=Decimal("2700"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=9, account_id="acc-2500", description="Opening Term Loan", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("20000"), debit_base=Decimal("0"), credit_base=Decimal("20000"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=10, account_id="acc-3100", description="Owner Capital", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("75000"), debit_base=Decimal("0"), credit_base=Decimal("75000"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=11, account_id="acc-3200", description="Retained Earnings b/f", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("14000"), debit_base=Decimal("0"), credit_base=Decimal("14000"), branch_id="br-pp"),
        ],
    )
    db.add(opening_j)

    # 12. Q1 Posted Operational Journals + Subledger Documents (100% reconciled!)
    # J2: Sales Invoice INV-2027-000001 ($4,400 = $4,000 rev + $400 VAT, partially paid $2,000 -> $2,400 open)
    j_inv1 = JournalEntryModel(
        id="jnl-inv-001",
        company_id=COMPANY_ID,
        branch_id="br-pp",
        journal_no="JV-2027-000002",
        type="SYSTEM",
        status="POSTED",
        posting_date="2027-02-10",
        document_date="2027-02-10",
        period_id="per-2027-02",
        description="Customer invoice INV-2027-000001 — Mekong Retail Group",
        reference="INV-2027-000001",
        currency="USD",
        source_type="CUSTOMER_INVOICE",
        source_id="inv-ar-001",
        source_no="INV-2027-000001",
        total_debit_base=Decimal("4400.00"),
        total_credit_base=Decimal("4400.00"),
        difference_base=Decimal("0.00"),
        preparer_id="usr-aro",
        preparer_name="Chea Sokha",
        posted_by_id="usr-aro",
        posted_at=datetime(2027, 2, 10, 4, 0, tzinfo=timezone.utc),
        history=[{"id": "h-j2", "at": "2027-02-10T04:00:00Z", "user_name": "Chea Sokha", "action": "POSTED", "comment": None}],
        lines=[
            JournalLineModel(company_id=COMPANY_ID, line_no=1, account_id="acc-1200", description="AR Mekong Retail", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("4400"), credit_txn=Decimal("0"), debit_base=Decimal("4400"), credit_base=Decimal("0"), branch_id="br-pp", party_type="CUSTOMER", party_id="cus-001"),
            JournalLineModel(company_id=COMPANY_ID, line_no=2, account_id="acc-4100", description="Wholesale merchandise", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("4000"), debit_base=Decimal("0"), credit_base=Decimal("4000"), branch_id="br-pp", department_id="dep-SALES"),
            JournalLineModel(company_id=COMPANY_ID, line_no=3, account_id="acc-2200", description="Output VAT 10%", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("400"), debit_base=Decimal("0"), credit_base=Decimal("400"), branch_id="br-pp"),
        ],
    )
    # J3: Receipt RV-2027-000001 ($2,000 into ABA USD)
    j_rv1 = JournalEntryModel(
        id="jnl-rv-001",
        company_id=COMPANY_ID,
        branch_id="br-pp",
        journal_no="JV-2027-000003",
        type="SYSTEM",
        status="POSTED",
        posting_date="2027-03-05",
        document_date="2027-03-05",
        period_id="per-2027-03",
        description="Customer receipt RV-2027-000001 — Mekong Retail Group",
        reference="TT-99012",
        currency="USD",
        source_type="CUSTOMER_RECEIPT",
        source_id="pmt-ar-001",
        source_no="RV-2027-000001",
        total_debit_base=Decimal("2000.00"),
        total_credit_base=Decimal("2000.00"),
        difference_base=Decimal("0.00"),
        preparer_id="usr-aro",
        preparer_name="Chea Sokha",
        posted_by_id="usr-aro",
        posted_at=datetime(2027, 3, 5, 6, 0, tzinfo=timezone.utc),
        history=[{"id": "h-j3", "at": "2027-03-05T06:00:00Z", "user_name": "Chea Sokha", "action": "POSTED", "comment": None}],
        lines=[
            JournalLineModel(company_id=COMPANY_ID, line_no=1, account_id="acc-1110", description="TT-99012 Mekong Retail", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("2000"), credit_txn=Decimal("0"), debit_base=Decimal("2000"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=2, account_id="acc-1200", description="Clear INV-2027-000001", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("2000"), debit_base=Decimal("0"), credit_base=Decimal("2000"), branch_id="br-pp", party_type="CUSTOMER", party_id="cus-001"),
        ],
    )
    # J4: Supplier Bill BILL-2027-000001 ($1,650 = $1,500 COGS + $150 Input VAT)
    j_bill1 = JournalEntryModel(
        id="jnl-bill-001",
        company_id=COMPANY_ID,
        branch_id="br-pp",
        journal_no="JV-2027-000004",
        type="SYSTEM",
        status="POSTED",
        posting_date="2027-03-12",
        document_date="2027-03-12",
        period_id="per-2027-03",
        description="Supplier bill BILL-2027-000001 — Phnom Penh Wholesale Supply",
        reference="SUP-INV-101",
        currency="USD",
        source_type="SUPPLIER_INVOICE",
        source_id="inv-ap-001",
        source_no="BILL-2027-000001",
        total_debit_base=Decimal("1650.00"),
        total_credit_base=Decimal("1650.00"),
        difference_base=Decimal("0.00"),
        preparer_id="usr-apo",
        preparer_name="Heng Pisey",
        posted_by_id="usr-acct",
        posted_at=datetime(2027, 3, 12, 7, 0, tzinfo=timezone.utc),
        history=[{"id": "h-j4", "at": "2027-03-12T07:00:00Z", "user_name": "Ly Sreymom", "action": "POSTED", "comment": None}],
        lines=[
            JournalLineModel(company_id=COMPANY_ID, line_no=1, account_id="acc-5100", description="Stock replenishment", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("1500"), credit_txn=Decimal("0"), debit_base=Decimal("1500"), credit_base=Decimal("0"), branch_id="br-pp", department_id="dep-OPS"),
            JournalLineModel(company_id=COMPANY_ID, line_no=2, account_id="acc-1410", description="Input VAT 10%", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("150"), credit_txn=Decimal("0"), debit_base=Decimal("150"), credit_base=Decimal("0"), branch_id="br-pp"),
            JournalLineModel(company_id=COMPANY_ID, line_no=3, account_id="acc-2100", description="AP Phnom Penh Wholesale", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("1650"), debit_base=Decimal("0"), credit_base=Decimal("1650"), branch_id="br-pp", party_type="SUPPLIER", party_id="sup-001"),
        ],
    )
    # J5: March Office Rent Expense EXP-2027-000001 ($1,200 paid from ABA USD) + Sensitive Payroll Journal ($1,800)
    j_exp1 = JournalEntryModel(
        id="jnl-exp-001",
        company_id=COMPANY_ID,
        branch_id="br-pp",
        journal_no="JV-2027-000005",
        type="SYSTEM",
        status="POSTED",
        posting_date="2027-03-20",
        document_date="2027-03-20",
        period_id="per-2027-03",
        description="March 2027 HQ Office Rent",
        reference="EXP-2027-000001",
        currency="USD",
        source_type="EXPENSE",
        source_id="exp-001",
        source_no="EXP-2027-000001",
        total_debit_base=Decimal("1200.00"),
        total_credit_base=Decimal("1200.00"),
        difference_base=Decimal("0.00"),
        preparer_id="usr-acct",
        preparer_name="Ly Sreymom",
        posted_by_id="usr-finmgr",
        posted_at=datetime(2027, 3, 20, 8, 0, tzinfo=timezone.utc),
        history=[{"id": "h-j5", "at": "2027-03-20T08:00:00Z", "user_name": "Keo Vannak", "action": "POSTED", "comment": None}],
        lines=[
            JournalLineModel(company_id=COMPANY_ID, line_no=1, account_id="acc-6100", description="March HQ Rent", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("1200"), credit_txn=Decimal("0"), debit_base=Decimal("1200"), credit_base=Decimal("0"), branch_id="br-pp", department_id="dep-ADMIN"),
            JournalLineModel(company_id=COMPANY_ID, line_no=2, account_id="acc-1110", description="Paid via ABA Bank USD", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("1200"), debit_base=Decimal("0"), credit_base=Decimal("1200"), branch_id="br-pp"),
        ],
    )
    j_payroll = JournalEntryModel(
        id="jnl-sal-001",
        company_id=COMPANY_ID,
        branch_id="br-pp",
        journal_no="JV-2027-000006",
        type="MANUAL",
        status="POSTED",
        posting_date="2027-03-28",
        document_date="2027-03-28",
        period_id="per-2027-03",
        description="March 2027 Staff Salaries Accrual",
        reference="PAY-2027-03",
        currency="USD",
        total_debit_base=Decimal("1800.00"),
        total_credit_base=Decimal("1800.00"),
        difference_base=Decimal("0.00"),
        preparer_id="usr-acct",
        preparer_name="Ly Sreymom",
        posted_by_id="usr-finmgr",
        posted_at=datetime(2027, 3, 28, 9, 0, tzinfo=timezone.utc),
        history=[{"id": "h-j6", "at": "2027-03-28T09:00:00Z", "user_name": "Keo Vannak", "action": "POSTED", "comment": None}],
        lines=[
            JournalLineModel(company_id=COMPANY_ID, line_no=1, account_id="acc-6300", description="March salaries", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("1800"), credit_txn=Decimal("0"), debit_base=Decimal("1800"), credit_base=Decimal("0"), branch_id="br-pp", department_id="dep-OPS"),
            JournalLineModel(company_id=COMPANY_ID, line_no=2, account_id="acc-2170", description="Salaries payable", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("1800"), debit_base=Decimal("0"), credit_base=Decimal("1800"), branch_id="br-pp"),
        ],
    )
    # J7: Submitted journal awaiting FINMGR approval in April 2027
    j_sub = JournalEntryModel(
        id="jnl-sub-001",
        company_id=COMPANY_ID,
        branch_id="br-pp",
        journal_no=None,
        type="MANUAL",
        status="SUBMITTED",
        posting_date="2027-04-04",
        document_date="2027-04-04",
        period_id="per-2027-04",
        description="Accrued warehouse electricity — early April",
        reference="ACCR-APR-01",
        currency="USD",
        total_debit_base=Decimal("320.00"),
        total_credit_base=Decimal("320.00"),
        difference_base=Decimal("0.00"),
        preparer_id="usr-acct",
        preparer_name="Ly Sreymom",
        approval_steps=[{"step": 1, "role": "FINMGR", "approver_name": None, "status": "PENDING", "acted_at": None, "comment": None}],
        history=[
            {"id": "h-s1", "at": "2027-04-04T03:00:00Z", "user_name": "Ly Sreymom", "action": "CREATED", "comment": None},
            {"id": "h-s2", "at": "2027-04-04T03:10:00Z", "user_name": "Ly Sreymom", "action": "SUBMITTED", "comment": None},
        ],
        lines=[
            JournalLineModel(company_id=COMPANY_ID, line_no=1, account_id="acc-6200", description="Warehouse electricity", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("320"), credit_txn=Decimal("0"), debit_base=Decimal("320"), credit_base=Decimal("0"), branch_id="br-pp", department_id="dep-OPS"),
            JournalLineModel(company_id=COMPANY_ID, line_no=2, account_id="acc-2150", description="Accrued utilities", currency="USD", exchange_rate=Decimal("1"), debit_txn=Decimal("0"), credit_txn=Decimal("320"), debit_base=Decimal("0"), credit_base=Decimal("320"), branch_id="br-pp"),
        ],
    )
    db.add_all([j_inv1, j_rv1, j_bill1, j_exp1, j_payroll, j_sub])

    # Subledger records matching J2, J3, J4, J5
    db.add_all(
        [
            InvoiceModel(
                id="inv-ar-001",
                company_id=COMPANY_ID,
                side="AR",
                number="INV-2027-000001",
                party_id="cus-001",
                party_name="Mekong Retail Group Co., Ltd.",
                party_name_km="ក្រុមហ៊ុន មេគង្គ រីថេល គ្រុប ឯ.ក",
                date="2027-02-10",
                due_date="2027-03-12",
                terms_days=30,
                currency="USD",
                exchange_rate=Decimal("1"),
                branch_id="br-pp",
                department_id="dep-SALES",
                reference="PO-MRG-88",
                status="PARTIALLY_PAID",
                lines=[
                    {"id": "il-1", "description": "Retail display shelves & fixtures", "quantity": "10", "unit_price": "400.00", "discount": "0.00", "tax_code_id": "tax-vat-out", "account_id": "acc-4100", "department_id": "dep-SALES", "branch_id": "br-pp", "tax_rate": "10.00", "net": "4000.00", "tax": "400.00", "total": "4400.00"}
                ],
                subtotal=Decimal("4000.00"),
                discount_total=Decimal("0.00"),
                tax_total=Decimal("400.00"),
                total=Decimal("4400.00"),
                total_base=Decimal("4400.00"),
                amount_settled=Decimal("2000.00"),
                outstanding=Decimal("2400.00"),
                settlements=[{"doc_type": "RECEIPT", "doc_id": "pmt-ar-001", "number": "RV-2027-000001", "date": "2027-03-05", "amount": "2000.00"}],
                journal_id="jnl-inv-001",
                journal_no="JV-2027-000002",
                preparer_id="usr-aro",
                preparer_name="Chea Sokha",
                history=[{"id": "h-inv1", "at": "2027-02-10T04:00:00Z", "user_name": "Chea Sokha", "action": "POSTED", "comment": None}],
            ),
            InvoiceModel(
                id="inv-ap-001",
                company_id=COMPANY_ID,
                side="AP",
                number="BILL-2027-000001",
                party_id="sup-001",
                party_name="Phnom Penh Wholesale Supply Co.",
                party_name_km="ក្រុមហ៊ុន ភ្នំពេញ ហូលសេល សাপ្លាយ",
                supplier_invoice_no="SUP-INV-101",
                supplier_invoice_no_norm="SUPINV101",
                date="2027-03-12",
                due_date="2027-04-11",
                terms_days=30,
                currency="USD",
                exchange_rate=Decimal("1"),
                branch_id="br-pp",
                department_id="dep-OPS",
                reference="GRN-2027-19",
                status="OPEN",
                lines=[
                    {"id": "bl-1", "description": "Wholesale merchandise batch #19", "quantity": "15", "unit_price": "100.00", "discount": "0.00", "tax_code_id": "tax-vat-in", "account_id": "acc-5100", "department_id": "dep-OPS", "branch_id": "br-pp", "tax_rate": "10.00", "net": "1500.00", "tax": "150.00", "total": "1650.00"}
                ],
                subtotal=Decimal("1500.00"),
                discount_total=Decimal("0.00"),
                tax_total=Decimal("150.00"),
                total=Decimal("1650.00"),
                total_base=Decimal("1650.00"),
                amount_settled=Decimal("0.00"),
                outstanding=Decimal("1650.00"),
                settlements=[],
                journal_id="jnl-bill-001",
                journal_no="JV-2027-000004",
                preparer_id="usr-apo",
                preparer_name="Heng Pisey",
                history=[{"id": "h-b1", "at": "2027-03-12T07:00:00Z", "user_name": "Ly Sreymom", "action": "POSTED", "comment": None}],
            ),
            PartyPaymentModel(
                id="pmt-ar-001",
                company_id=COMPANY_ID,
                side="AR",
                number="RV-2027-000001",
                party_id="cus-001",
                party_name="Mekong Retail Group Co., Ltd.",
                party_name_km="ក្រុមហ៊ុន មេគង្គ រីថេល គ្រុប ឯ.ក",
                date="2027-03-05",
                account_id="cba-bank-usd",
                method="BANK_TRANSFER",
                currency="USD",
                exchange_rate=Decimal("1"),
                amount=Decimal("2000.00"),
                amount_base=Decimal("2000.00"),
                allocated=Decimal("2000.00"),
                unapplied=Decimal("0.00"),
                reference="TT-99012",
                status="POSTED",
                allocations=[{"invoice_id": "inv-ar-001", "invoice_number": "INV-2027-000001", "amount": "2000.00"}],
                journal_id="jnl-rv-001",
                journal_no="JV-2027-000003",
                preparer_id="usr-aro",
                preparer_name="Chea Sokha",
                history=[{"id": "h-rv1", "at": "2027-03-05T06:00:00Z", "user_name": "Chea Sokha", "action": "POSTED", "comment": None}],
            ),
            ExpenseModel(
                id="exp-001",
                company_id=COMPANY_ID,
                number="EXP-2027-000001",
                status="POSTED",
                date="2027-03-20",
                category_id="ec-rent",
                payee="Phnom Penh Tower Management",
                description="March 2027 HQ Office Rent",
                reference="RENT-2027-03",
                payment_mode="PAID",
                payment_account_id="cba-bank-usd",
                currency="USD",
                exchange_rate=Decimal("1"),
                net_amount=Decimal("1200.00"),
                tax_amount=Decimal("0.00"),
                total=Decimal("1200.00"),
                total_base=Decimal("1200.00"),
                branch_id="br-pp",
                allocations=[{"department_id": "dep-ADMIN", "branch_id": "br-pp", "percent": "100", "amount": "1200.00"}],
                journal_id="jnl-exp-001",
                journal_no="JV-2027-000005",
                preparer_id="usr-acct",
                preparer_name="Ly Sreymom",
                attachments=[{"id": "att-seed-rent", "file_name": "rent-march-2027.pdf", "content_type": "application/pdf", "size": 12480, "uploaded_at": "2027-03-20T07:50:00Z", "uploaded_by": "Ly Sreymom"}],
                history=[{"id": "h-exp1", "at": "2027-03-20T08:00:00Z", "user_name": "Keo Vannak", "action": "POSTED", "comment": None}],
            ),
        ]
    )

    # 13. Bank Statement Lines & In-Progress Reconciliation (ABA USD at 2027-03-31)
    # ABA USD Book balance: 48,000 + 2,000 - 1,200 = 48,800.00. Statement has +2,000, -1,200, and -15 bank fee -> closing 48,785.00
    for idx_s, (s_date, s_desc, s_ref, s_amt) in enumerate(
        [
            ("2027-03-05", "Incoming wire Mekong Retail", "TT-99012", Decimal("2000.00")),
            ("2027-03-20", "Outgoing wire Phnom Penh Tower Rent", "RENT-2027-03", Decimal("-1200.00")),
            ("2027-03-31", "Monthly account maintenance charge", "FEE-MAR27", Decimal("-15.00")),
        ],
        start=1,
    ):
        rhash = hashlib.sha256(f"{s_date}|{s_amt}|{s_ref}|{s_desc}".encode()).hexdigest()
        db.add(
            BankStatementLineModel(
                id=f"bsl-seed-{idx_s}",
                company_id=COMPANY_ID,
                bank_account_id="cba-bank-usd",
                import_id="bsi-seed-1",
                date=s_date,
                description=s_desc,
                reference=s_ref,
                amount=s_amt,
                row_hash=rhash,
            )
        )
    db.add(
        BankReconciliationModel(
            id="rec-mar-2027",
            company_id=COMPANY_ID,
            bank_account_id="cba-bank-usd",
            statement_date="2027-03-31",
            statement_opening=Decimal("48000.00"),
            statement_closing=Decimal("48785.00"),
            status="IN_PROGRESS",
            matches=[],
            history=[{"id": "h-rec1", "at": "2027-04-01T02:00:00Z", "user_name": "Ly Sreymom", "action": "CREATED", "comment": None}],
        )
    )

    # 14. Fixed Assets (reconciles to 1510=$7,200, 1520=$18,000, 1590=$2,700)
    db.add_all(
        [
            FixedAssetModel(
                id="fa-001",
                company_id=COMPANY_ID,
                tag="FA-0001",
                name="Dell PowerEdge Server & Office Laptops",
                name_km="ម៉ាស៊ីនមេ និងកុំព្យូទ័រយួរដៃការិយាល័យ",
                category_id="ac-equip",
                status="ACTIVE",
                source="OPENING",
                acquisition_date="2026-06-15",
                in_service_date="2026-06-15",
                cost=Decimal("7200.00"),
                residual_value=Decimal("0.00"),
                useful_life_months=36,
                method="STRAIGHT_LINE",
                convention="NEXT_MONTH",
                brought_forward=Decimal("1200.00"),
                posted_depreciation={},
                branch_id="br-pp",
                department_id="dep-ADMIN",
                location="Phnom Penh HQ Server Room",
                custodian="Sok Dara",
                history=created_hist,
            ),
            FixedAssetModel(
                id="fa-002",
                company_id=COMPANY_ID,
                tag="FA-0002",
                name="Hyundai H-100 Delivery Van",
                name_km="រថយន្តដឹកទំនិញ Hyundai H-100",
                category_id="ac-veh",
                status="ACTIVE",
                source="OPENING",
                acquisition_date="2026-07-10",
                in_service_date="2026-07-10",
                cost=Decimal("18000.00"),
                residual_value=Decimal("0.00"),
                useful_life_months=60,
                method="STRAIGHT_LINE",
                convention="NEXT_MONTH",
                brought_forward=Decimal("1500.00"),
                posted_depreciation={},
                branch_id="br-pp",
                department_id="dep-OPS",
                location="Phnom Penh Warehouse",
                custodian="Pich Samnang",
                history=created_hist,
            ),
        ]
    )

    # 15. Approved FY 2027 Budget & Inventory Valuation Snapshot
    db.add(
        BudgetModel(
            id="bud-2027-v1",
            company_id=COMPANY_ID,
            fiscal_year_id="fy-2027",
            version_no=1,
            name="FY 2027 Operating Budget",
            reason="Initial annual budget",
            status="APPROVED",
            preparer_id="usr-finmgr",
            preparer_name="Keo Vannak",
            approved_by_name="Chan Sopheap",
            lines=[
                {"id": "bl-rev", "account_id": "acc-4100", "department_id": "dep-SALES", "branch_id": "br-pp", "months": ["8000.00"] * 12, "comment": "Monthly sales target"},
                {"id": "bl-rent", "account_id": "acc-6100", "department_id": "dep-ADMIN", "branch_id": "br-pp", "months": ["1200.00"] * 12, "comment": "HQ office rent"},
                {"id": "bl-ops", "account_id": "acc-6200", "department_id": "dep-OPS", "branch_id": "br-pp", "months": ["500.00"] * 12, "comment": "Warehouse utilities"},
                {"id": "bl-sal", "account_id": "acc-6300", "department_id": "dep-OPS", "branch_id": "br-pp", "months": ["2000.00"] * 12, "comment": "Operations staff"},
            ],
            history=[{"id": "h-bud1", "at": "2026-12-20T08:00:00Z", "user_name": "Chan Sopheap", "action": "APPROVED", "comment": "Approved for FY 2027"}],
            version=1,
        )
    )
    db.add(
        InventoryValuationModel(
            id="inv-val-2027-03",
            company_id=COMPANY_ID,
            date="2027-03-31",
            total=Decimal("25000.00"),
            method="WEIGHTED_AVERAGE",
            source="WMS Snapshot",
        )
    )

    # 16. Document Sequences
    for doc_type, prefix, next_val in [
        ("journal", "JV", 7),
        ("INV", "INV", 2),
        ("BILL", "BILL", 2),
        ("RV", "RV", 2),
        ("SPV", "SPV", 1),
        ("CN", "CN", 1),
        ("EXP", "EXP", 2),
        ("CR", "CR", 1),
        ("PV", "PV", 1),
        ("TR", "TR", 1),
        ("DR", "DR", 1),
        ("FXR", "FXR", 1),
    ]:
        db.add(DocumentSequenceModel(company_id=COMPANY_ID, doc_type=doc_type, year=2027, prefix=prefix, padding=6, next_value=next_val))

    # 17. All 12 Settings Groups
    settings_seed: list[tuple[str, object, list[str], bool]] = [
        (
            "company",
            {
                "name": "Demo Trading Co., Ltd.",
                "name_km": "ក្រុមហ៊ុន ដេម៉ូ ត្រេឌីង ឯ.ក",
                "tax_id": "L001-100000001",
                "address": "No. 12, Street 214, Phnom Penh",
                "base_currency": "USD",
                "basis": "ACCRUAL",
                "retained_earnings_account_id": "acc-3200",
                "rounding_account_id": "acc-8900",
                "fx_gain_account_id": "acc-7300",
                "fx_loss_account_id": "acc-8310",
                "block_unverified_tax": True,
                "reduced_sod": False,
            },
            ["retained_earnings_account_id", "rounding_account_id", "fx_gain_account_id", "fx_loss_account_id", "block_unverified_tax", "reduced_sod"],
            False,
        ),
        ("branches", [], [], False),
        ("departments", [], [], False),
        ("fiscal-years", {}, [], True),
        ("currencies", [], ["decimals"], False),
        (
            "numbering",
            [
                {"document_type": "JOURNAL", "prefix": "JV", "pattern": "JV-{YYYY}-{NNNNNN}", "sequence_key": "journal"},
                {"document_type": "CUSTOMER_INVOICE", "prefix": "INV", "pattern": "INV-{YYYY}-{NNNNNN}", "sequence_key": "INV"},
                {"document_type": "SUPPLIER_INVOICE", "prefix": "BILL", "pattern": "BILL-{YYYY}-{NNNNNN}", "sequence_key": "BILL"},
                {"document_type": "RECEIPT", "prefix": "RV", "pattern": "RV-{YYYY}-{NNNNNN}", "sequence_key": "RV"},
                {"document_type": "SUPPLIER_PAYMENT", "prefix": "SPV", "pattern": "SPV-{YYYY}-{NNNNNN}", "sequence_key": "SPV"},
                {"document_type": "CREDIT_NOTE", "prefix": "CN", "pattern": "CN-{YYYY}-{NNNNNN}", "sequence_key": "CN"},
                {"document_type": "PAYMENT_VOUCHER", "prefix": "PV", "pattern": "PV-{YYYY}-{NNNNNN}", "sequence_key": "PV"},
                {"document_type": "EXPENSE", "prefix": "EXP", "pattern": "EXP-{YYYY}-{NNNNNN}", "sequence_key": "EXP"},
            ],
            ["pattern", "next_number"],
            False,
        ),
        (
            "approval-rules",
            [
                {"document_type": "JOURNAL", "above": "0", "steps": ["FINMGR"]},
                {"document_type": "JOURNAL", "above": "10000", "steps": ["FINMGR", "OWNER"]},
                {"document_type": "EXPENSE", "above": "0", "steps": ["DEPTMGR"]},
                {"document_type": "EXPENSE", "above": "2000", "steps": ["DEPTMGR", "FINMGR"]},
                {"document_type": "SUPPLIER_INVOICE", "above": "0", "steps": ["ACCT"]},
                {"document_type": "SUPPLIER_INVOICE", "above": "5000", "steps": ["ACCT", "FINMGR"]},
                {"document_type": "SUPPLIER_PAYMENT", "above": "0", "steps": ["FINMGR"]},
                {"document_type": "CREDIT_NOTE", "above": "0", "steps": ["FINMGR"]},
            ],
            ["rules"],
            False,
        ),
        (
            "notifications",
            {
                "escalation_hours": 48,
                "upcoming_payables_days": 14,
                "budget_thresholds": [80, 100],
                "events": [
                    {"event": "APPROVAL_PENDING", "in_app": True, "email": False},
                    {"event": "APPROVAL_DECIDED", "in_app": True, "email": False},
                    {"event": "INVOICE_OVERDUE", "in_app": True, "email": False},
                    {"event": "PAYABLE_DUE", "in_app": True, "email": False},
                    {"event": "BUDGET_THRESHOLD", "in_app": True, "email": True},
                    {"event": "RECONCILIATION_DUE", "in_app": True, "email": False},
                    {"event": "PERIOD_CLOSE", "in_app": True, "email": True},
                    {"event": "TASK_FAILED", "in_app": True, "email": True},
                ],
            },
            [],
            False,
        ),
        (
            "statement-mapping",
            {
                "version": 1,
                "approved_by": "Chan Sopheap",
                "lines": [
                    {"section": "Current assets", "section_km": "ទ្រព្យសកម្មរយៈពេលខ្លី", "from": "1000", "to": "1499"},
                    {"section": "Non-current assets", "section_km": "ទ្រព្យសកម្មរយៈពេលវែង", "from": "1500", "to": "1999"},
                    {"section": "Current liabilities", "section_km": "បំណុលរយៈពេលខ្លី", "from": "2000", "to": "2499"},
                    {"section": "Non-current liabilities", "section_km": "បំណុលរយៈពេលវែង", "from": "2500", "to": "2999"},
                    {"section": "Equity", "section_km": "មូលធន", "from": "3000", "to": "3999"},
                    {"section": "Revenue", "section_km": "ចំណូល", "from": "4000", "to": "4999"},
                    {"section": "Cost of sales", "section_km": "ថ្លៃដើមលក់", "from": "5000", "to": "5999"},
                    {"section": "Operating expenses", "section_km": "ចំណាយប្រតិបត្តិការ", "from": "6000", "to": "6999"},
                    {"section": "Other income", "section_km": "ចំណូលផ្សេងៗ", "from": "7000", "to": "7999"},
                    {"section": "Other expenses", "section_km": "ចំណាយផ្សេងៗ", "from": "8000", "to": "8999"},
                ],
            },
            ["lines"],
            False,
        ),
        (
            "templates",
            {
                "invoice_header": "Demo Trading Co., Ltd. — VAT TIN L001-100000001",
                "invoice_footer": "Thank you for your business. Bank: ABA 000 123 4417.",
                "receipt_footer": "This receipt is valid only with an authorised signature.",
                "show_khmer": True,
                "logo_text": "DEMO",
            },
            [],
            False,
        ),
        ("dimensions", [], [], False),
        (
            "backup-status",
            {
                "schedule": "Daily at 01:00 (Asia/Phnom_Penh); 14-day compressed pg_dump retention",
                "last_success_at": datetime.now(timezone.utc).isoformat(),
                "last_status": "SUCCESS",
                "retention": "14 daily compressed archives + monthly/yearly per NFR-BKP-002",
                "last_restore_test": "2027-03-15",
            },
            [],
            True,
        ),
    ]
    for grp_id, val, crit, ro in settings_seed:
        db.add(
            CompanySettingModel(
                company_id=COMPANY_ID,
                group_id=grp_id,
                value=val,  # type: ignore[arg-type]
                critical_fields=crit,
                read_only=ro,
                pending=None,
                history=[{"id": f"{grp_id}-h1", "at": "2026-12-01T02:00:00Z", "user_name": "Sok Dara", "action": "CREATED", "changes": []}],
                version=1,
            )
        )

    # 18. Notifications
    for _, username, _, _, _ in USER_ROWS:
        db.add_all(
            [
                NotificationModel(
                    id=f"ntf-{username}-1",
                    company_id=COMPANY_ID,
                    user_id=f"usr-{username}",
                    title="March 2027 is soft-closed",
                    title_km="ខែមីនា 2027 ត្រូវបានបិទបណ្តោះអាសន្ន",
                    body="Only authorised adjusting journals can post into March 2027.",
                    body_km="មានតែទិនានុប្បវត្តិកែតម្រូវដែលមានសិទ្ធិប៉ុណ្ណោះ អាចកត់ត្រាចូលខែមីនា 2027។",
                    read=False,
                    link="/accounting/periods",
                ),
                NotificationModel(
                    id=f"ntf-{username}-2",
                    company_id=COMPANY_ID,
                    user_id=f"usr-{username}",
                    title="Journal awaiting approval",
                    title_km="ទិនានុប្បវត្តិកំពុងរង់ចាំការអនុម័ត",
                    body="ACCR-APR-01 ($320.00) is ready for review.",
                    body_km="ACCR-APR-01 ($320.00) កំពុងរង់ចាំការពិនិត្យ។",
                    read=False,
                    link="/approvals",
                ),
            ]
        )

    await db.flush()

    # 19. Initial Hash-Chained Audit Log Entries
    await record_audit_log(
        db,
        event_type="system.seed",
        entity_type="companies",
        entity_id=COMPANY_ID,
        user_id="usr-sysadmin",
        user_name="Sok Dara",
        company_id=COMPANY_ID,
        changes=[{"field": "status", "before": "SETUP", "after": "ACTIVE"}],
    )
    await record_audit_log(
        db,
        event_type="journal-entries.post",
        entity_type="journal-entries",
        entity_id="jnl-opening-2027",
        user_id="usr-owner",
        user_name="Chan Sopheap",
        company_id=COMPANY_ID,
        changes=[{"field": "journal_no", "before": None, "after": "JV-2027-000001"}],
    )
    await db.commit()
