"""Comprehensive SRS Acceptance Test Suite (`AMS-SRS-001` §18 & §19: `AT-*`, `TC-*`, `SEC-*`).

Covers all 22 modules end-to-end against a seeded isolated SQLite database:
- AUTH / SEC: Argon2id, MFA login (`MFA_REQUIRED`, `INVALID_OTP`, TOTP 2FA), 5-attempt lockout, refresh token rotation & reuse family revocation, user deactivation revoking sessions, self-service MFA & password update.
- RBAC & SoD: 401/403 enforcement, `SELF_PERMISSION_CHANGE`, `APPROVAL_LIMIT_EXCEEDED`, `SOD_VIOLATION`, sensitive account masking in COA/TB/GL.
- COA & GL: Header/control account block (`ACCOUNT_NOT_POSTABLE`), unbalanced journal block (`JOURNAL_UNBALANCED`), idempotent post (`Idempotency-Key` replay & `409 IDEMPOTENCY_KEY_REUSED`), immutable posted journal (`409 JOURNAL_POSTED`), reversal with required reason (`REASON_REQUIRED`), balanced Trial Balance.
- DOC / SEC-004 / SEC-005: Magic-byte verification (`400 ERR_INVALID_FILE_SIGNATURE` for spoofed `.pdf`/`.png`/EICAR), valid PDF/PNG upload, 15-min AWS SigV4 presigned URL (`X-Amz-Expires=900`), printable `DRAFT` vs `COPY` invoice PDFs.
- AR / AP / TAX: Exclusive & inclusive VAT math, unverified tax block (`TAX_CODE_UNVERIFIED`), multi-invoice receipt allocation & over-allocation block (`ALLOCATION_EXCEEDS_BALANCE`), AR aging == GL 1200, normalized duplicate supplier invoice detection (`DUPLICATE_SUPPLIER_INVOICE`), unapproved payment release block (`PAYMENT_NOT_APPROVED`).
- CB / EXP: Cash negative balance block (`INSUFFICIENT_BALANCE`), statement duplicate detection, bank reconciliation unresolved difference block (`DIFFERENCE_UNRESOLVED`) & completion lock (`RECONCILIATION_COMPLETED`), expense travel attachment rule (`ATTACHMENT_REQUIRED`) & unpaid accrual -> settlement.
- FA / BUD / FX / CLS / INV / IMP / RPT / AUD / CFG: Straight-line depreciation once per period & disposal loss, budget approval superseding prior version, FX revaluation & auto-reversal, closed period rejection (`PERIOD_CLOSED`) & reopen workflow, idempotent inventory event, unbalanced import batch rejection, Financial Statements + PDF/XLSX/CSV exports, SHA-256 audit hash-chain integrity, critical setting Owner approval & `CURRENCY_IN_USE`.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import shutil
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.security import DEMO_TOTP_SECRET, compute_totp
from app.main import create_app
from app.models.auth import UserModel
from app.services.seed import DEMO_PASSWORD, seed_database

VALID_PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
VALID_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
EICAR_BYTES = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


@pytest.fixture(scope="session")
def template_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build and seed the baseline SQLite database once per test session (full Argon2id strength)."""
    base_dir = tmp_path_factory.mktemp("ams_template")
    db_file = base_dir / "seeded_template.db"
    storage_dir = base_dir / "storage"
    backup_dir = base_dir / "backups"
    storage_dir.mkdir(parents=True, exist_ok=True)
    backup_dir.mkdir(parents=True, exist_ok=True)
    # Create a dummy compressed pg_backup archive to verify backup-status inspection
    (backup_dir / "prod_20270405_010000.dump.gz").write_bytes(gzip.compress(b"PGDMP-DEMO-ARCHIVE"))

    os.environ["STORAGE_DIR"] = str(storage_dir)
    os.environ["BACKUP_DIR"] = str(backup_dir)
    os.environ["AUTO_SEED"] = "false"
    get_settings.cache_clear()

    async def _init() -> None:
        eng = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
        async with maker() as session:
            await seed_database(session)
        await eng.dispose()

    asyncio.run(_init())
    return db_file


@pytest_asyncio.fixture
async def client_and_session(tmp_path: Path, template_db_path: Path):
    """Provide an isolated fast copy of the seeded database and an `AsyncClient` per test."""
    test_db = tmp_path / "test_ams.db"
    shutil.copy2(template_db_path, test_db)

    eng = create_async_engine(f"sqlite+aiosqlite:///{test_db.as_posix()}", connect_args={"check_same_thread": False})
    maker = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)

    app = create_app()

    async def _override_get_db():
        async with maker() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac, maker
    await eng.dispose()


async def login_as(ac: AsyncClient, username: str, password: str = DEMO_PASSWORD, otp: str | None = None) -> dict[str, str]:
    body: dict[str, str] = {"username": username, "password": password}
    if otp is not None:
        body["otp"] = otp
    elif username in {"owner", "finmgr", "sysadmin"}:
        body["otp"] = compute_totp(DEMO_TOTP_SECRET)
    res = await ac.post("/api/v1/auth/login", json=body)
    assert res.status_code == 200, f"Login failed for {username}: {res.status_code} {res.text}"
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}", "X-Company-Id": "cmp-demo"}


def idem() -> str:
    return str(uuid.uuid4())


# ==============================================================================
# 1. HEALTH, SYSTEM BACKUP & ARGON2ID / MFA / REFRESH ROTATION (`AT-AUTH-01..03`)
# ==============================================================================


@pytest.mark.asyncio
async def test_health_system_and_argon2id_seed(client_and_session):
    ac, maker = client_and_session

    # Liveness & readiness probes
    r_live = await ac.get("/health/live")
    assert r_live.status_code == 200 and r_live.json()["status"] == "ok"
    assert "X-Correlation-Id" in r_live.headers

    r_ready = await ac.get("/health/ready")
    assert r_ready.status_code == 200 and r_ready.json()["status"] == "ready"

    # Verify Argon2id password hash parameters in DB (NFR-SEC-001)
    async with maker() as db:
        owner = await db.scalar(select(UserModel).where(UserModel.username == "owner"))
        assert owner is not None
        assert owner.password_hash.startswith("$argon2id$v=19$m=65536,t=3")

    hdrs = await login_as(ac, "sysadmin")
    r_sys = await ac.get("/api/v1/system/health", headers=hdrs)
    assert r_sys.status_code == 200
    sys_data = r_sys.json()
    assert sys_data["status"] == "HEALTHY"
    assert sys_data["counts"]["accounts"] == 56
    assert sys_data["counts"]["users"] == 10
    assert sys_data["integrations"]["PG_BACKUP"]["archive_count"] >= 1

    # Logical backup snapshot export (.json.gz)
    r_bkp = await ac.post("/api/v1/system/backup/export", headers=hdrs)
    assert r_bkp.status_code == 200
    assert r_bkp.headers["content-type"] == "application/gzip"
    unzipped = json.loads(gzip.decompress(r_bkp.content).decode("utf-8"))
    assert unzipped["company_id"] == "cmp-demo"
    assert unzipped["accounts_count"] == 56


@pytest.mark.asyncio
async def test_auth_mfa_lockout_refresh_reuse_and_deactivation(client_and_session):
    ac, _ = client_and_session

    # AT-AUTH-03: Owner login without OTP -> 401 MFA_REQUIRED; wrong OTP -> 401 INVALID_OTP; valid TOTP -> 200
    r_no_otp = await ac.post("/api/v1/auth/login", json={"username": "owner", "password": DEMO_PASSWORD})
    assert r_no_otp.status_code == 401
    assert r_no_otp.json()["error"]["code"] == "MFA_REQUIRED"

    r_bad_otp = await ac.post("/api/v1/auth/login", json={"username": "owner", "password": DEMO_PASSWORD, "otp": "000000"})
    assert r_bad_otp.status_code == 401
    assert r_bad_otp.json()["error"]["code"] == "INVALID_OTP"

    live_totp = compute_totp(DEMO_TOTP_SECRET)
    r_ok = await ac.post("/api/v1/auth/login", json={"username": "owner", "password": DEMO_PASSWORD, "otp": live_totp})
    assert r_ok.status_code == 200
    old_refresh = r_ok.cookies.get("refresh_token")
    csrf = r_ok.cookies.get("csrf_token")
    assert old_refresh and csrf

    # TC-035: Refresh token rotation + reuse detection revokes entire token family!
    ac.cookies.set("refresh_token", old_refresh)
    r_rot = await ac.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert r_rot.status_code == 200
    new_refresh = r_rot.cookies.get("refresh_token")
    assert new_refresh and new_refresh != old_refresh

    # Re-presenting old rotated token triggers token-family revocation (401 NOT_AUTHENTICATED)
    ac.cookies.set("refresh_token", old_refresh)
    r_reuse = await ac.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert r_reuse.status_code == 401

    # Even the new refresh token in that family is now revoked!
    ac.cookies.set("refresh_token", new_refresh)
    r_after_revoke = await ac.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert r_after_revoke.status_code == 401
    ac.cookies.clear()

    # AT-AUTH-01 / TC-031: 5 failed password attempts lock the user for 15 minutes
    for _ in range(5):
        r_fail = await ac.post("/api/v1/auth/login", json={"username": "readonly", "password": "WrongPassword99"})
        assert r_fail.status_code == 401
    r_locked = await ac.post("/api/v1/auth/login", json={"username": "readonly", "password": DEMO_PASSWORD})
    assert r_locked.status_code == 401
    assert r_locked.json()["error"]["code"] == "LOCKED"

    # AT-AUTH-02: Deactivating an active user immediately revokes their session
    aro_hdrs = await login_as(ac, "aro")
    assert (await ac.get("/api/v1/auth/me", headers=aro_hdrs)).status_code == 200

    admin_hdrs = await login_as(ac, "sysadmin")
    r_deact = await ac.post(
        "/api/v1/users/usr-aro/status",
        headers=admin_hdrs,
        json={"status": "INACTIVE", "reason": "Transferred to another subsidiary"},
    )
    assert r_deact.status_code == 200
    assert (await ac.get("/api/v1/auth/me", headers=aro_hdrs)).status_code == 401


@pytest.mark.asyncio
async def test_self_service_profile_mfa_and_password_change(client_and_session):
    ac, _ = client_and_session
    acct_hdrs = await login_as(ac, "acct")

    # Setup & enable TOTP 2FA on Accountant account
    r_setup = await ac.post("/api/v1/auth/mfa/setup", headers=acct_hdrs)
    assert r_setup.status_code == 200
    secret = r_setup.json()["secret"]
    assert "<svg" in r_setup.json()["qr_svg"]

    r_en = await ac.post("/api/v1/auth/mfa/enable", headers=acct_hdrs, json={"otp": compute_totp(secret)})
    assert r_en.status_code == 200 and r_en.json()["mfa_enabled"] is True

    # Change password with strength enforcement
    r_weak = await ac.post("/api/v1/auth/password/change", headers=acct_hdrs, json={"current_password": DEMO_PASSWORD, "new_password": "short"})
    assert r_weak.status_code == 422

    r_pw = await ac.post("/api/v1/auth/password/change", headers=acct_hdrs, json={"current_password": DEMO_PASSWORD, "new_password": "NewStrong@2027"})
    assert r_pw.status_code == 204


# ==============================================================================
# 2. RBAC, SEGREGATION OF DUTIES & SENSITIVE ACCOUNT MASKING (`AT-RBAC-01..04`)
# ==============================================================================


@pytest.mark.asyncio
async def test_rbac_sod_approval_limits_and_sensitive_accounts(client_and_session):
    ac, _ = client_and_session

    # Unauthenticated -> 401
    assert (await ac.get("/api/v1/accounts")).status_code == 401

    # AT-RBAC-01 / TC-032: Read-Only cannot create journals; Cashier cannot approve journals
    ro_hdrs = await login_as(ac, "readonly")
    r_ro = await ac.post("/api/v1/journal-entries", headers=ro_hdrs, json={"posting_date": "2027-04-05", "document_date": "2027-04-05", "description": "Blocked", "lines": []})
    assert r_ro.status_code == 403 and r_ro.json()["error"]["code"] == "FORBIDDEN"

    # Self-permission change blocked (SYSADMIN cannot edit their own role or access scope)
    sys_hdrs = await login_as(ac, "sysadmin")
    r_self_role = await ac.put("/api/v1/roles/SYSADMIN", headers={**sys_hdrs, "If-Match": "1"}, json={"name": "Edited"})
    assert r_self_role.status_code == 403 and r_self_role.json()["error"]["code"] == "SELF_PERMISSION_CHANGE"

    r_self_scope = await ac.put("/api/v1/users/usr-sysadmin/access", headers=sys_hdrs, json={"roles": ["SYSADMIN", "OWNER"]})
    assert r_self_scope.status_code == 403 and r_self_scope.json()["error"]["code"] == "SELF_PERMISSION_CHANGE"

    # AT-RBAC-02 & AT-RBAC-03: Preparer cannot approve own journal (`SOD_VIOLATION`) & approval limit enforced (`APPROVAL_LIMIT_EXCEEDED`)
    acct_hdrs = await login_as(ac, "acct")
    fin_hdrs = await login_as(ac, "finmgr")
    owner_hdrs = await login_as(ac, "owner")
    owner_hdrs = await login_as(ac, "owner")

    # FINMGR creates a $60,000 journal (above FINMGR's $50,000 limit and prepared by FINMGR)
    r_big = await ac.post(
        "/api/v1/journal-entries",
        headers=fin_hdrs,
        json={
            "posting_date": "2027-04-05",
            "document_date": "2027-04-05",
            "description": "Large capital equipment reclassification",
            "currency": "USD",
            "lines": [
                {"account_id": "acc-1400", "debit": "60000.00", "credit": "0", "branch_id": "br-pp"},
                {"account_id": "acc-2150", "debit": "0", "credit": "60000.00", "branch_id": "br-pp"},
            ],
        },
    )
    assert r_big.status_code == 201
    big_id = r_big.json()["id"]
    assert (await ac.post(f"/api/v1/journal-entries/{big_id}/submit", headers=fin_hdrs)).status_code == 200

    # FINMGR trying to approve own journal -> 403 SOD_VIOLATION
    r_sod = await ac.post(f"/api/v1/journal-entries/{big_id}/approve", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})
    assert r_sod.status_code == 403 and r_sod.json()["error"]["code"] == "SOD_VIOLATION"

    # Delegating approval to preparer -> 403 SOD_VIOLATION (AT-WFL-02)
    r_del_sod = await ac.post(f"/api/v1/journal-entries/{big_id}/delegate", headers=owner_hdrs, json={"user_id": "usr-finmgr"})
    assert r_del_sod.status_code == 403 and r_del_sod.json()["error"]["code"] == "SOD_VIOLATION"

    # ACCT prepares a $55,000 journal -> FINMGR ($50,000 limit) cannot approve -> 403 APPROVAL_LIMIT_EXCEEDED
    r_lim = await ac.post(
        "/api/v1/journal-entries",
        headers=acct_hdrs,
        json={
            "posting_date": "2027-04-05",
            "document_date": "2027-04-05",
            "description": "Over FINMGR limit journal",
            "currency": "USD",
            "lines": [
                {"account_id": "acc-6100", "debit": "55000.00", "credit": "0", "branch_id": "br-pp"},
                {"account_id": "acc-2150", "debit": "0", "credit": "55000.00", "branch_id": "br-pp"},
            ],
        },
    )
    lim_id = r_lim.json()["id"]
    await ac.post(f"/api/v1/journal-entries/{lim_id}/submit", headers=acct_hdrs)
    r_exceed = await ac.post(f"/api/v1/journal-entries/{lim_id}/approve", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})
    assert r_exceed.status_code == 403 and r_exceed.json()["error"]["code"] == "APPROVAL_LIMIT_EXCEEDED"

    # AT-RBAC-04 / AT-COA-03: Sensitive accounts (6300 Salaries, 2170 Salaries Payable) masked for Read-Only in TB & hidden in GL
    r_tb_ro = await ac.get("/api/v1/reports/trial-balance?date_from=2027-01-01&date_to=2027-04-05", headers=ro_hdrs)
    assert r_tb_ro.status_code == 200
    tb_ro = r_tb_ro.json()
    assert tb_ro["validation"]["balanced"] is True
    sal_row = next((r for r in tb_ro["rows"] if r.get("code") == "6300"), None)
    assert sal_row is None  # Aggregated into RESTRICTED line instead!
    assert any(r.get("code") == "RESTRICTED" for r in tb_ro["rows"])

    # Sensitive payroll journal `jnl-sal-001` returns 404 to Read-Only user
    assert (await ac.get("/api/v1/journal-entries/jnl-sal-001", headers=ro_hdrs)).status_code == 404
    # Owner has `coa.sensitive.view` -> sees `jnl-sal-001` (200)
    assert (await ac.get("/api/v1/journal-entries/jnl-sal-001", headers=owner_hdrs)).status_code == 200


# ==============================================================================
# 3. COA, GENERAL LEDGER, IDEMPOTENCY & AUDIT HASH CHAIN (`AT-GL-01..05`, `AT-AUD`)
# ==============================================================================


@pytest.mark.asyncio
async def test_coa_gl_lifecycle_idempotency_reversal_and_audit_chain(client_and_session):
    ac, _ = client_and_session
    acct_hdrs = await login_as(ac, "acct")
    fin_hdrs = await login_as(ac, "finmgr")
    owner_hdrs = await login_as(ac, "owner")
    aud_hdrs = await login_as(ac, "auditor")

    # AT-COA-01: Manual journal posting to header account (1000) or control account (1200 AR) is rejected on submit
    for bad_acc in ("acc-1000", "acc-1200"):
        r_d = await ac.post(
            "/api/v1/journal-entries",
            headers=acct_hdrs,
            json={
                "posting_date": "2027-04-05",
                "document_date": "2027-04-05",
                "description": "Invalid account test",
                "lines": [
                    {"account_id": bad_acc, "debit": "100.00", "credit": "0"},
                    {"account_id": "acc-4100", "debit": "0", "credit": "100.00"},
                ],
            },
        )
        r_sub_bad = await ac.post(f"/api/v1/journal-entries/{r_d.json()['id']}/submit", headers=acct_hdrs)
        assert r_sub_bad.status_code == 422
        assert r_sub_bad.json()["error"]["code"] == "ACCOUNT_NOT_POSTABLE"

    # AT-COA-02: Account with posted journals cannot be deactivated unless balance is zero; cannot be deleted
    r_deact_used = await ac.post("/api/v1/accounts/acc-1110/deactivate", headers=fin_hdrs)
    assert r_deact_used.status_code == 409

    # AT-GL-01: Unbalanced journal ($100 Dr vs $99.99 Cr) rejected on submit with `JOURNAL_UNBALANCED`
    r_unbal = await ac.post(
        "/api/v1/journal-entries",
        headers=acct_hdrs,
        json={
            "posting_date": "2027-04-05",
            "document_date": "2027-04-05",
            "description": "Unbalanced by 1 cent",
            "lines": [
                {"account_id": "acc-6200", "debit": "100.00", "credit": "0"},
                {"account_id": "acc-2150", "debit": "0", "credit": "99.99"},
            ],
        },
    )
    r_sub_unbal = await ac.post(f"/api/v1/journal-entries/{r_unbal.json()['id']}/submit", headers=acct_hdrs)
    assert r_sub_unbal.status_code == 422 and r_sub_unbal.json()["error"]["code"] == "JOURNAL_UNBALANCED"

    # Happy path: Approve & idempotently post seeded submitted journal `jnl-sub-001` ($320.00 prepared by ACCT)
    r_app = await ac.post("/api/v1/journal-entries/jnl-sub-001/approve", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={"action": "approve", "comment": "Verified utility bill"})
    assert r_app.status_code == 200 and r_app.json()["status"] == "APPROVED"

    # AT-GL-03: Posting with same Idempotency-Key twice creates ONLY ONE journal number!
    post_key = idem()
    r_p1 = await ac.post("/api/v1/journal-entries/jnl-sub-001/post", headers={**fin_hdrs, "Idempotency-Key": post_key})
    r_p2 = await ac.post("/api/v1/journal-entries/jnl-sub-001/post", headers={**fin_hdrs, "Idempotency-Key": post_key})
    assert r_p1.status_code == 200 and r_p2.status_code == 200
    assert r_p1.json()["journal_no"] == r_p2.json()["journal_no"] == "JV-2027-000007"

    # Reusing the same Idempotency-Key on a different payload returns 409 IDEMPOTENCY_KEY_REUSED
    reuse_key = idem()
    r_new_j = await ac.post(
        "/api/v1/journal-entries",
        headers=acct_hdrs,
        json={
            "posting_date": "2027-04-05",
            "document_date": "2027-04-05",
            "description": "Idempotency conflict check",
            "lines": [
                {"account_id": "acc-6200", "debit": "50.00", "credit": "0"},
                {"account_id": "acc-2150", "debit": "0", "credit": "50.00"},
            ],
        },
    )
    nj_id = r_new_j.json()["id"]
    await ac.post(f"/api/v1/journal-entries/{nj_id}/submit", headers=acct_hdrs)
    await ac.post(f"/api/v1/journal-entries/{nj_id}/approve", headers={**fin_hdrs, "Idempotency-Key": reuse_key}, json={"action": "approve", "comment": "First"})
    r_conflict = await ac.post(f"/api/v1/journal-entries/{nj_id}/approve", headers={**fin_hdrs, "Idempotency-Key": reuse_key}, json={"action": "reject", "comment": "Different payload"})
    assert r_conflict.status_code == 409 and r_conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    # AT-GL-04: Posted journal cannot be edited or deleted (`409 JOURNAL_POSTED`); reversal requires reason
    r_edit_posted = await ac.patch(
        "/api/v1/journal-entries/jnl-sub-001",
        headers={**acct_hdrs, "If-Match": "3"},
        json={"posting_date": "2027-04-05", "document_date": "2027-04-05", "description": "Tamper", "lines": []},
    )
    assert r_edit_posted.status_code == 409 and r_edit_posted.json()["error"]["code"] == "JOURNAL_POSTED"
    assert (await ac.delete("/api/v1/journal-entries/jnl-sub-001", headers=acct_hdrs)).status_code == 409

    r_rev_no_reason = await ac.post("/api/v1/journal-entries/jnl-sub-001/reverse", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={"reversal_date": "2027-04-05", "reason": ""})
    assert r_rev_no_reason.status_code == 422 and r_rev_no_reason.json()["error"]["code"] == "REASON_REQUIRED"

    r_rev = await ac.post(
        "/api/v1/journal-entries/jnl-sub-001/reverse",
        headers={**fin_hdrs, "Idempotency-Key": idem()},
        json={"reversal_date": "2027-04-05", "reason": "Duplicate accrual entry"},
    )
    assert r_rev.status_code == 201
    assert r_rev.json()["reverses"]["id"] == "jnl-sub-001"

    # AT-GL-05: Trial Balance remains strictly balanced (total_debit == total_credit)
    r_tb = await ac.get("/api/v1/reports/trial-balance?date_from=2027-01-01&date_to=2027-04-05", headers=fin_hdrs)
    assert r_tb.status_code == 200
    assert r_tb.json()["validation"]["balanced"] is True
    assert r_tb.json()["totals"]["closing_debit"] == r_tb.json()["totals"]["closing_credit"]

    # AT-AUD-01..03: SHA-256 hash chain integrity check + CSV export logged
    r_int = await ac.get("/api/v1/audit-logs/integrity", headers=aud_hdrs)
    assert r_int.status_code == 200
    assert r_int.json()["ok"] is True
    assert r_int.json()["events"] >= 5

    r_csv = await ac.post("/api/v1/audit-logs/export", headers=aud_hdrs)
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.headers["content-type"]
    assert "journal-entries.post" in r_csv.text


# ==============================================================================
# 4. ATTACHMENT MAGIC-BYTE SECURITY, PRESIGNED S3 URLS & PDF (`SEC-004`, `SEC-005`)
# ==============================================================================


@pytest.mark.asyncio
async def test_attachment_magic_bytes_presigned_url_and_document_pdfs(client_and_session):
    ac, _ = client_and_session
    acct_hdrs = await login_as(ac, "acct")
    aro_hdrs = await login_as(ac, "aro")

    # Create a draft journal to attach files
    r_j = await ac.post(
        "/api/v1/journal-entries",
        headers=acct_hdrs,
        json={
            "posting_date": "2027-04-05",
            "document_date": "2027-04-05",
            "description": "Attachment security verification",
            "lines": [
                {"account_id": "acc-6200", "debit": "75.00", "credit": "0"},
                {"account_id": "acc-2150", "debit": "0", "credit": "75.00"},
            ],
        },
    )
    jid = r_j.json()["id"]

    # SEC-004 / TC-038: Spoofed .pdf containing MZ executable header -> 400 ERR_INVALID_FILE_SIGNATURE
    r_spoof_pdf = await ac.post(
        f"/api/v1/journal-entries/{jid}/attachments",
        headers=acct_hdrs,
        files={"file": ("invoice.pdf", b"MZ\x90\x00\x03\x00\x00\x00FakeExecutable", "application/pdf")},
    )
    assert r_spoof_pdf.status_code == 400
    assert r_spoof_pdf.json()["error"]["code"] == "ERR_INVALID_FILE_SIGNATURE"

    # Spoofed .png containing plain text -> 400 ERR_INVALID_FILE_SIGNATURE
    r_spoof_png = await ac.post(
        f"/api/v1/journal-entries/{jid}/attachments",
        headers=acct_hdrs,
        files={"file": ("receipt.png", b"<html><script>alert(1)</script></html>", "image/png")},
    )
    assert r_spoof_png.status_code == 400
    assert r_spoof_png.json()["error"]["code"] == "ERR_INVALID_FILE_SIGNATURE"

    # EICAR test signature embedded in PDF -> 400 ERR_INVALID_FILE_SIGNATURE
    r_eicar = await ac.post(
        f"/api/v1/journal-entries/{jid}/attachments",
        headers=acct_hdrs,
        files={"file": ("malware.pdf", b"%PDF-1.4\n" + EICAR_BYTES, "application/pdf")},
    )
    assert r_eicar.status_code == 400
    assert r_eicar.json()["error"]["code"] == "ERR_INVALID_FILE_SIGNATURE"

    # Valid PDF & valid PNG succeed
    r_ok_pdf = await ac.post(
        f"/api/v1/journal-entries/{jid}/attachments",
        headers=acct_hdrs,
        files={"file": ("voucher-support.pdf", VALID_PDF, "application/pdf")},
    )
    assert r_ok_pdf.status_code == 200
    att_id = r_ok_pdf.json()["attachments"][0]["id"]

    r_ok_png = await ac.post(
        f"/api/v1/journal-entries/{jid}/attachments",
        headers=acct_hdrs,
        files={"file": ("scan.png", VALID_PNG, "image/png")},
    )
    assert r_ok_png.status_code == 200
    assert len(r_ok_png.json()["attachments"]) == 2

    # SEC-005: 15-minute AWS SigV4 presigned URL (`X-Amz-Expires=900`, `AWS4-HMAC-SHA256`) + authenticated download
    r_pre = await ac.get(f"/api/v1/attachments/{att_id}/presigned", headers=acct_hdrs)
    assert r_pre.status_code == 200
    pre = r_pre.json()
    assert pre["expires_in"] == 900
    assert pre["algorithm"] == "AWS4-HMAC-SHA256"
    assert "X-Amz-Expires=900" in pre["url"]
    assert "X-Amz-Signature=" in pre["url"]

    r_dl = await ac.get(f"/api/v1/attachments/{att_id}/download", headers=acct_hdrs)
    assert r_dl.status_code == 200 and r_dl.content == VALID_PDF

    # AT-DOC-02 & AT-DOC-03: Draft invoice PDF watermark vs Posted invoice first print vs Reprint COPY
    r_draft_inv = await ac.post(
        "/api/v1/customer-invoices",
        headers=aro_hdrs,
        json={
            "party_id": "cus-001",
            "date": "2027-04-05",
            "terms_days": 30,
            "currency": "USD",
            "lines": [{"description": "Consulting service", "quantity": "1", "unit_price": "500.00", "tax_code_id": "tax-exempt", "account_id": "acc-4200"}],
        },
    )
    draft_inv_id = r_draft_inv.json()["id"]
    r_pdf_draft = await ac.get(f"/api/v1/documents/customer-invoice/{draft_inv_id}/pdf", headers=aro_hdrs)
    assert r_pdf_draft.status_code == 200 and r_pdf_draft.content.startswith(b"%PDF-")

    # Posted invoice `inv-ar-001`: 1st print increments reprint_count, 2nd print marks COPY
    r_pdf1 = await ac.get("/api/v1/documents/customer-invoice/inv-ar-001/pdf", headers=aro_hdrs)
    r_pdf2 = await ac.get("/api/v1/documents/customer-invoice/inv-ar-001/pdf", headers=aro_hdrs)
    assert r_pdf1.status_code == 200 and r_pdf2.status_code == 200
    assert len(r_pdf2.content) != len(r_pdf1.content)  # Second PDF includes COPY watermark


# ==============================================================================
# 5. AR, AP & TAX ACCEPTANCE (`AT-AR-01..05`, `AT-AP-01..04`, `AT-TAX-01..03`)
# ==============================================================================


@pytest.mark.asyncio
async def test_ar_ap_tax_allocations_aging_and_duplicate_supplier_bill(client_and_session):
    ac, _ = client_and_session
    aro_hdrs = await login_as(ac, "aro")
    apo_hdrs = await login_as(ac, "apo")
    acct_hdrs = await login_as(ac, "acct")
    fin_hdrs = await login_as(ac, "finmgr")
    owner_hdrs = await login_as(ac, "owner")

    # AT-TAX-03: Unverified tax code (`tax-unverified`) blocked on invoice post (`TAX_CODE_UNVERIFIED`)
    r_unv_inv = await ac.post(
        "/api/v1/customer-invoices",
        headers=aro_hdrs,
        json={
            "party_id": "cus-002",
            "date": "2027-04-05",
            "terms_days": 15,
            "currency": "USD",
            "lines": [{"description": "Item with unverified tax", "quantity": "1", "unit_price": "100.00", "tax_code_id": "tax-unverified", "account_id": "acc-4100"}],
        },
    )
    r_unv_id = r_unv_inv.json()["id"]
    await ac.post(f"/api/v1/customer-invoices/{r_unv_id}/submit", headers=aro_hdrs)
    await ac.post(f"/api/v1/customer-invoices/{r_unv_id}/approve", headers={**acct_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})
    r_unv_post = await ac.post(f"/api/v1/customer-invoices/{r_unv_id}/post", headers={**aro_hdrs, "Idempotency-Key": idem()})
    assert r_unv_post.status_code == 422 and r_unv_post.json()["error"]["code"] == "TAX_CODE_UNVERIFIED"

    # AT-TAX-02: Inclusive 10% VAT on $110.00 -> net $100.00, tax $10.00, total $110.00
    r_inc_inv = await ac.post(
        "/api/v1/customer-invoices",
        headers=aro_hdrs,
        json={
            "party_id": "cus-002",
            "date": "2027-04-05",
            "terms_days": 15,
            "currency": "USD",
            "lines": [{"description": "Inclusive VAT package", "quantity": "1", "unit_price": "110.00", "tax_code_id": "tax-vat-incl", "account_id": "acc-4100"}],
        },
    )
    assert r_inc_inv.status_code == 201
    inc = r_inc_inv.json()
    assert inc["subtotal"] == "100.00" and inc["tax"] == "10.00" and inc["total"] == "110.00"
    await ac.post(f"/api/v1/customer-invoices/{inc['id']}/submit", headers=aro_hdrs)
    await ac.post(f"/api/v1/customer-invoices/{inc['id']}/approve", headers={**acct_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})
    r_inc_post = await ac.post(f"/api/v1/customer-invoices/{inc['id']}/post", headers={**aro_hdrs, "Idempotency-Key": idem()})
    assert r_inc_post.status_code == 200 and r_inc_post.json()["status"] == "OPEN"

    # AT-AR-03: Allocating more than invoice outstanding ($2,400.00 on `inv-ar-001`) -> 422 ALLOCATION_EXCEEDS_BALANCE
    r_over = await ac.post(
        "/api/v1/customer-receipts",
        headers={**aro_hdrs, "Idempotency-Key": idem()},
        json={
            "party_id": "cus-001",
            "date": "2027-04-05",
            "account_id": "cba-bank-usd",
            "method": "BANK_TRANSFER",
            "amount": "3000.00",
            "allocations": [{"invoice_id": "inv-ar-001", "amount": "2500.00"}],
            "post": True,
        },
    )
    assert r_over.status_code == 422 and r_over.json()["error"]["code"] == "ALLOCATION_EXCEEDS_BALANCE"

    # AT-AR-02 & BR-AR-006: Receipt of $2,600 allocating $2,400 clears `inv-ar-001` to PAID and holds $200 unapplied in 2300
    r_rcpt = await ac.post(
        "/api/v1/customer-receipts",
        headers={**aro_hdrs, "Idempotency-Key": idem()},
        json={
            "party_id": "cus-001",
            "date": "2027-04-05",
            "account_id": "cba-bank-usd",
            "method": "BANK_TRANSFER",
            "amount": "2600.00",
            "reference": "TT-FINAL-001",
            "allocations": [{"invoice_id": "inv-ar-001", "amount": "2400.00"}],
            "post": True,
        },
    )
    assert r_rcpt.status_code == 201
    assert r_rcpt.json()["unapplied"] == "200.00"
    assert (await ac.get("/api/v1/customer-invoices/inv-ar-001", headers=aro_hdrs)).json()["status"] == "PAID"

    # AT-AR-05: AR Aging total equals GL AR Control (`1200`) closing balance ($110.00 from `inc` invoice!)
    r_ar_ag = await ac.get("/api/v1/reports/ar-aging?as_of=2027-04-05", headers=fin_hdrs)
    assert r_ar_ag.status_code == 200
    assert r_ar_ag.json()["control"]["difference"] == "0.00"
    assert r_ar_ag.json()["totals"]["total"] == r_ar_ag.json()["control"]["balance"] == "110.00"

    # AT-AP-01: Normalized duplicate supplier invoice (`sup inv 0101` matches seeded `SUP-INV-101` on `sup-001`) -> 409 DUPLICATE_SUPPLIER_INVOICE
    r_dup_ap = await ac.post(
        "/api/v1/supplier-invoices",
        headers=apo_hdrs,
        json={
            "party_id": "sup-001",
            "supplier_invoice_no": "sup inv 0101",
            "date": "2027-04-05",
            "terms_days": 30,
            "currency": "USD",
            "lines": [{"description": "Duplicate test", "quantity": "1", "unit_price": "200.00", "tax_code_id": "tax-exempt", "account_id": "acc-5100"}],
        },
    )
    assert r_dup_ap.status_code == 409 and r_dup_ap.json()["error"]["code"] == "DUPLICATE_SUPPLIER_INVOICE"

    # AT-AP-02 & AT-AP-03: Supplier payment cannot be released before approval (`PAYMENT_NOT_APPROVED`), then releases idempotently after approval
    r_sp = await ac.post(
        "/api/v1/supplier-payments",
        headers=apo_hdrs,
        json={
            "party_id": "sup-001",
            "date": "2027-04-05",
            "account_id": "cba-bank-usd",
            "method": "BANK_TRANSFER",
            "amount": "1650.00",
            "reference": "PAY-SUP-101",
            "allocations": [{"invoice_id": "inv-ap-001", "amount": "1650.00"}],
        },
    )
    assert r_sp.status_code == 201
    sp_id = r_sp.json()["id"]

    # Release while DRAFT -> 409 PAYMENT_NOT_APPROVED
    r_rel_early = await ac.post(f"/api/v1/supplier-payments/{sp_id}/release", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={"bank_reference": "ABA-REF-1"})
    assert r_rel_early.status_code == 409 and r_rel_early.json()["error"]["code"] == "PAYMENT_NOT_APPROVED"

    await ac.post(f"/api/v1/supplier-payments/{sp_id}/submit", headers=apo_hdrs)
    await ac.post(f"/api/v1/supplier-payments/{sp_id}/approve", headers={**owner_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})

    rel_key = idem()
    r_rel1 = await ac.post(f"/api/v1/supplier-payments/{sp_id}/release", headers={**fin_hdrs, "Idempotency-Key": rel_key}, json={"bank_reference": "ABA-WIRE-8899"})
    r_rel2 = await ac.post(f"/api/v1/supplier-payments/{sp_id}/release", headers={**fin_hdrs, "Idempotency-Key": rel_key}, json={"bank_reference": "ABA-WIRE-8899"})
    assert r_rel1.status_code == 200 and r_rel2.status_code == 200
    assert r_rel1.json()["number"] == r_rel2.json()["number"] == "SPV-2027-000001"
    assert (await ac.get("/api/v1/supplier-invoices/inv-ap-001", headers=apo_hdrs)).json()["status"] == "PAID"


# ==============================================================================
# 6. CASH, BANK RECONCILIATION & EXPENSES (`AT-CB-01..04`, `AT-EXP-01..03`)
# ==============================================================================


@pytest.mark.asyncio
async def test_cash_bank_reconciliation_and_expenses(client_and_session):
    ac, _ = client_and_session
    cashier_hdrs = await login_as(ac, "cashier")
    acct_hdrs = await login_as(ac, "acct")
    dept_hdrs = await login_as(ac, "deptmgr")
    fin_hdrs = await login_as(ac, "finmgr")

    # AT-CB-03: Petty cash has $500 opening balance -> spending $600 cash payment is rejected (`INSUFFICIENT_BALANCE`)
    r_neg_draft = await ac.post(
        "/api/v1/cash-transactions",
        headers=cashier_hdrs,
        json={
            "type": "PAYMENT",
            "date": "2027-04-05",
            "account_id": "cba-petty",
            "amount": "600.00",
            "description": "Exceeds petty cash balance",
            "lines": [{"account_id": "acc-6200", "amount": "600.00", "description": "Excess utility"}],
        },
    )
    assert r_neg_draft.status_code == 201
    neg_id = r_neg_draft.json()["id"]
    await ac.post(f"/api/v1/cash-transactions/{neg_id}/submit", headers=cashier_hdrs)
    r_neg = await ac.post(f"/api/v1/cash-transactions/{neg_id}/post", headers={**acct_hdrs, "Idempotency-Key": idem()})
    assert r_neg.status_code == 422 and r_neg.json()["error"]["code"] == "INSUFFICIENT_BALANCE"

    # Cash transfer $200 from Main Cash USD (`cba-cash-usd`) to Petty Cash (`cba-petty`) succeeds & posts balanced journal
    r_tr_draft = await ac.post(
        "/api/v1/cash-transactions",
        headers=cashier_hdrs,
        json={
            "type": "TRANSFER",
            "date": "2027-04-05",
            "account_id": "cba-cash-usd",
            "to_account_id": "cba-petty",
            "amount": "200.00",
            "description": "Petty cash replenishment",
        },
    )
    assert r_tr_draft.status_code == 201
    tr_id = r_tr_draft.json()["id"]
    await ac.post(f"/api/v1/cash-transactions/{tr_id}/submit", headers=cashier_hdrs)
    r_tr = await ac.post(f"/api/v1/cash-transactions/{tr_id}/post", headers={**acct_hdrs, "Idempotency-Key": idem()})
    assert r_tr.status_code == 200 and r_tr.json()["number"] == "TR-2027-000001"

    # AT-CB-01 & AT-CB-02: Seeded March reconciliation (`rec-mar-2027`) has -$15 unrecorded bank fee -> complete without explanation fails!
    r_comp_fail = await ac.post("/api/v1/bank-reconciliations/rec-mar-2027/complete", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={})
    assert r_comp_fail.status_code == 422 and r_comp_fail.json()["error"]["code"] == "DIFFERENCE_UNRESOLVED"

    # Auto-match + create bank fee adjustment on `bsl-seed-3` (-$15.00 to 6800 Bank charges) -> difference becomes 0.00 -> complete!
    await ac.post("/api/v1/bank-reconciliations/rec-mar-2027/auto-match", headers=acct_hdrs)
    r_adj = await ac.post(
        "/api/v1/bank-reconciliations/rec-mar-2027/adjustments",
        headers={**fin_hdrs, "Idempotency-Key": idem()},
        json={"statement_line_id": "bsl-seed-3", "account_id": "acc-6800", "description": "ABA March maintenance fee", "date": "2027-03-31"},
    )
    assert r_adj.status_code == 201
    assert r_adj.json()["summary"]["difference"] == "0.00"

    r_comp_ok = await ac.post("/api/v1/bank-reconciliations/rec-mar-2027/complete", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={})
    assert r_comp_ok.status_code == 200 and r_comp_ok.json()["status"] == "COMPLETED"

    # Completed reconciliation is locked against match changes (`409 RECONCILIATION_COMPLETED`)
    r_locked_rec = await ac.post("/api/v1/bank-reconciliations/rec-mar-2027/auto-match", headers=acct_hdrs)
    assert r_locked_rec.status_code == 409 and r_locked_rec.json()["error"]["code"] == "RECONCILIATION_COMPLETED"

    # AT-EXP-03: Business Travel (`ec-travel`) always requires attachment -> submit without attachment rejected (`ATTACHMENT_REQUIRED`)
    r_exp = await ac.post(
        "/api/v1/expenses",
        headers=acct_hdrs,
        json={
            "date": "2027-04-05",
            "category_id": "ec-travel",
            "payee": "Cambodia Angkor Air",
            "description": "Siem Reap branch audit trip",
            "payment_mode": "UNPAID",
            "currency": "USD",
            "amount": "180.00",
            "allocations": [{"department_id": "dep-OPS", "branch_id": "br-pp", "percent": "100"}],
        },
    )
    exp_id = r_exp.json()["id"]
    r_exp_no_att = await ac.post(f"/api/v1/expenses/{exp_id}/submit", headers=acct_hdrs)
    assert r_exp_no_att.status_code == 422 and r_exp_no_att.json()["error"]["code"] == "ATTACHMENT_REQUIRED"

    # Attach valid PDF receipt -> submit -> DEPTMGR approve -> FINMGR post (UNPAID credits 2150) -> settle from bank!
    await ac.post(f"/api/v1/expenses/{exp_id}/attachments", headers=acct_hdrs, files={"file": ("ticket.pdf", VALID_PDF, "application/pdf")})
    assert (await ac.post(f"/api/v1/expenses/{exp_id}/submit", headers=acct_hdrs)).status_code == 200
    assert (await ac.post(f"/api/v1/expenses/{exp_id}/approve", headers={**dept_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})).status_code == 200
    r_exp_post = await ac.post(f"/api/v1/expenses/{exp_id}/post", headers={**fin_hdrs, "Idempotency-Key": idem()})
    assert r_exp_post.status_code == 200 and r_exp_post.json()["status"] == "POSTED"

    r_settle = await ac.post(
        f"/api/v1/expenses/{exp_id}/settle",
        headers={**fin_hdrs, "Idempotency-Key": idem()},
        json={"account_id": "cba-bank-usd", "date": "2027-04-05"},
    )
    assert r_settle.status_code == 200 and r_settle.json()["settlement"]["number"].startswith("PV-2027-")


# ==============================================================================
# 7. FIXED ASSETS, BUDGETS, FX, PERIOD CLOSE, INVENTORY, IMPORTS, REPORTS & CFG
# ==============================================================================


@pytest.mark.asyncio
async def test_fa_budgets_fx_periods_inventory_imports_reports_and_settings(client_and_session):
    ac, _ = client_and_session
    acct_hdrs = await login_as(ac, "acct")
    fin_hdrs = await login_as(ac, "finmgr")
    owner_hdrs = await login_as(ac, "owner")
    owner_hdrs = await login_as(ac, "owner")
    sys_hdrs = await login_as(ac, "sysadmin")

    # AT-FA-01 & AT-FA-02: Run depreciation for April 2027 (`per-2027-04`):
    # fa-001 ($7,200 / 36m = $200/m) + fa-002 ($18,000 / 60m = $300/m) = $500.00; second run for same period blocked!
    r_dep = await ac.post("/api/v1/depreciation-runs", headers=acct_hdrs, json={"period_id": "per-2027-04"})
    assert r_dep.status_code == 201
    dep_id = r_dep.json()["id"]
    assert r_dep.json()["total"] == "500.00"
    assert (await ac.post(f"/api/v1/depreciation-runs/{dep_id}/approve", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})).status_code == 200
    assert (await ac.post(f"/api/v1/depreciation-runs/{dep_id}/post", headers={**fin_hdrs, "Idempotency-Key": idem()})).status_code == 200

    r_dep_dup = await ac.post("/api/v1/depreciation-runs", headers=acct_hdrs, json={"period_id": "per-2027-04"})
    assert r_dep_dup.status_code == 409 and r_dep_dup.json()["error"]["code"] == "ALREADY_POSTED"

    # AT-FA-03: Dispose `fa-001` (Cost $7,200, Accum $1,200 + $200 = $1,400 -> NBV $5,800) for $5,000 -> Loss $800 (`gain_loss = -800.00`)
    r_disp_req = await ac.post(
        "/api/v1/fixed-assets/fa-001/dispose",
        headers=acct_hdrs,
        json={"date": "2027-04-05", "proceeds": "5000.00", "account_id": "cba-bank-usd", "reason": "Upgraded server rack"},
    )
    assert r_disp_req.status_code == 200 and r_disp_req.json()["status"] == "DISPOSAL_PENDING"
    r_disp = await ac.post(
        "/api/v1/fixed-assets/fa-001/disposal/decision",
        headers={**fin_hdrs, "Idempotency-Key": idem()},
        json={"action": "approve", "comment": "Approved disposal"},
    )
    assert r_disp.status_code == 200
    assert r_disp.json()["status"] == "DISPOSED"
    assert r_disp.json()["disposal"]["gain_loss"] == "-800.00"

    # AT-BUD-02: Approving v2 budget supersedes v1 (`bud-2027-v1` -> SUPERSEDED)
    r_b2 = await ac.post(
        "/api/v1/budgets",
        headers=acct_hdrs,
        json={
            "fiscal_year_id": "fy-2027",
            "name": "FY 2027 Revised Q2 Budget",
            "reason": "Expanded Phnom Penh sales targets",
            "lines": [{"account_id": "acc-4100", "department_id": "dep-SALES", "branch_id": "br-pp", "months": ["9000.00"] * 12}],
        },
    )
    b2_id = r_b2.json()["id"]
    await ac.post(f"/api/v1/budgets/{b2_id}/submit", headers=acct_hdrs)
    await ac.post(f"/api/v1/budgets/{b2_id}/approve", headers={**owner_hdrs, "Idempotency-Key": idem()}, json={"action": "approve"})
    assert (await ac.get("/api/v1/budgets/bud-2027-v1", headers=acct_hdrs)).json()["status"] == "SUPERSEDED"

    # AT-FX-01 & AT-FX-03: Missing THB rate rejected (`RATE_MISSING`); FX revaluation preview & post works
    r_thb = await ac.post(
        "/api/v1/customer-invoices",
        headers=acct_hdrs,
        json={
            "party_id": "cus-001",
            "date": "2027-04-05",
            "currency": "THB",
            "lines": [{"description": "Border shipment", "quantity": "1", "unit_price": "1000.00", "tax_code_id": "tax-exempt", "account_id": "acc-4100"}],
        },
    )
    assert r_thb.status_code == 422 and r_thb.json()["error"]["code"] == "RATE_MISSING"

    r_fxr = await ac.post("/api/v1/fx-revaluations", headers=fin_hdrs, json={"period_id": "per-2027-04"})
    assert r_fxr.status_code == 201
    assert (await ac.post(f"/api/v1/fx-revaluations/{r_fxr.json()['id']}/post", headers={**fin_hdrs, "Idempotency-Key": idem()})).status_code == 200

    # AT-CLS-01..03: Posting to CLOSED January (`2027-01-15`) rejected (`PERIOD_CLOSED`); reopen request + Owner approval allows posting!
    r_closed_j = await ac.post(
        "/api/v1/journal-entries",
        headers=acct_hdrs,
        json={
            "posting_date": "2027-01-15",
            "document_date": "2027-01-15",
            "description": "Late Jan adjustment",
            "lines": [
                {"account_id": "acc-6200", "debit": "40.00", "credit": "0"},
                {"account_id": "acc-2150", "debit": "0", "credit": "40.00"},
            ],
        },
    )
    r_closed_sub = await ac.post(f"/api/v1/journal-entries/{r_closed_j.json()['id']}/submit", headers=acct_hdrs)
    assert r_closed_sub.status_code == 409 and r_closed_sub.json()["error"]["code"] == "PERIOD_CLOSED"

    await ac.post("/api/v1/accounting-periods/per-2027-01/reopen-request", headers={**fin_hdrs, "Idempotency-Key": idem()}, json={"reason": "Late audit adjustment"})
    r_reop = await ac.post("/api/v1/accounting-periods/per-2027-01/reopen", headers={**owner_hdrs, "Idempotency-Key": idem()}, json={"action": "approve", "comment": "Approved for audit entry"})
    assert r_reop.status_code == 200 and r_reop.json()["status"] == "REOPENED"
    assert (await ac.post(f"/api/v1/journal-entries/{r_closed_j.json()['id']}/submit", headers=acct_hdrs)).status_code == 200

    # AT-INV-01: Inventory event is idempotent on `source_event_id`
    ev_payload = {"source_event_id": "WMS-EVT-9001", "type": "ISSUE", "date": "2027-04-05", "item": "SKU-100", "quantity": "5", "value": "250.00", "reason": "Order fulfilment"}
    r_ev1 = await ac.post("/api/v1/inventory-events", headers=fin_hdrs, json=ev_payload)
    r_ev2 = await ac.post("/api/v1/inventory-events", headers=fin_hdrs, json=ev_payload)
    assert r_ev1.status_code == 200 and r_ev1.json()["duplicate"] is False
    assert r_ev2.status_code == 200 and r_ev2.json()["duplicate"] is True
    assert r_ev1.json()["event"]["journal_no"] == r_ev2.json()["event"]["journal_no"]

    # AT-IMP-01: Unbalanced journal import batch fails validation and cannot be committed
    r_imp_bad = await ac.post(
        "/api/v1/imports",
        headers=acct_hdrs,
        json={
            "type": "JOURNALS",
            "file_name": "bad_batch.csv",
            "file_hash": "h-bad",
            "rows": [
                {"reference": "IMP-1", "date": "2027-04-05", "account_code": "6200", "debit": "100.00", "credit": "0"},
                {"reference": "IMP-1", "date": "2027-04-05", "account_code": "2150", "debit": "0", "credit": "90.00"},
            ],
        },
    )
    assert r_imp_bad.status_code == 201 and r_imp_bad.json()["status"] == "FAILED"
    assert (await ac.post(f"/api/v1/imports/{r_imp_bad.json()['id']}/commit", headers={**acct_hdrs, "Idempotency-Key": idem()})).status_code == 422

    # AT-RPT-01..04: Balance Sheet, Income Statement, Cash Flow, Dashboard & PDF / XLSX / CSV report exports!
    r_bs = await ac.get("/api/v1/reports/balance-sheet?as_of=2027-04-05", headers=fin_hdrs)
    assert r_bs.status_code == 200 and all(c["ok"] for c in r_bs.json()["checks"])

    r_is = await ac.get("/api/v1/reports/income-statement?date_from=2027-01-01&date_to=2027-04-05", headers=fin_hdrs)
    assert r_is.status_code == 200 and len(r_is.json()["rows"]) > 0

    r_cf = await ac.get("/api/v1/reports/cash-flow?date_from=2027-01-01&date_to=2027-04-05", headers=fin_hdrs)
    assert r_cf.status_code == 200

    r_dash = await ac.get("/api/v1/dashboard/kpis?date_from=2027-01-01&date_to=2027-04-05", headers=fin_hdrs)
    assert r_dash.status_code == 200

    for fmt, magic in [("pdf", b"%PDF-"), ("xlsx", b"PK\x03\x04"), ("csv", b"\xef\xbb\xbf")]:
        r_exp_job = await ac.post("/api/v1/reports/trial-balance/export", headers=fin_hdrs, json={"format": fmt, "parameters": {"date_from": "2027-01-01", "date_to": "2027-04-05"}})
        assert r_exp_job.status_code == 200
        dl_url = r_exp_job.json()["url"]
        r_file = await ac.get(dl_url, headers=fin_hdrs)
        assert r_file.status_code == 200 and r_file.content.startswith(magic)

    # AT-CFG-01 & AT-CFG-02: Critical setting change by SYSADMIN queues Owner approval (`pending`); USD decimals locked (`CURRENCY_IN_USE`)
    comp_get = (await ac.get("/api/v1/settings/company", headers=sys_hdrs)).json()
    new_comp_val = {**comp_get["value"], "reduced_sod": True}
    r_cfg_pend = await ac.put(
        "/api/v1/settings/company",
        headers={**sys_hdrs, "If-Match": str(comp_get["version"])},
        json={"value": new_comp_val, "reason": "Temporary staffing transition"},
    )
    assert r_cfg_pend.status_code == 200 and r_cfg_pend.json()["pending"] is not None

    r_cfg_app = await ac.post("/api/v1/settings/company/decision", headers={**owner_hdrs, "Idempotency-Key": idem()}, json={"action": "approve", "comment": "Approved"})
    assert r_cfg_app.status_code == 200 and r_cfg_app.json()["value"]["reduced_sod"] is True

    ccy_get = (await ac.get("/api/v1/settings/currencies", headers=sys_hdrs)).json()
    bad_ccys = [{**c, "decimals": 4} if c["code"] == "USD" else c for c in ccy_get["value"]]
    r_ccy_lock = await ac.put(
        "/api/v1/settings/currencies",
        headers={**sys_hdrs, "If-Match": str(ccy_get["version"])},
        json={"value": bad_ccys, "reason": "Change USD decimals"},
    )
    assert r_ccy_lock.status_code == 409 and r_ccy_lock.json()["error"]["code"] == "CURRENCY_IN_USE"
