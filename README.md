# AMS-BMC — Accounting Management System (`AMS-SRS-001` v1.0)

Enterprise bilingual (`EN / KM`) full-stack Accounting Management System for Cambodian SMEs built end-to-end from `docs/AMS-SRS-001.docx`.

## Architecture

- **Backend (`backend/`)**: Python 3.12 + FastAPI + SQLAlchemy 2.0 (async) + PostgreSQL 16 + Alembic + Argon2id + JWT/HttpOnly Refresh Rotation + RFC 6238 TOTP 2FA + MinIO S3 (15-min AWS SigV4 presigned URLs + binary magic-byte verification) + `fpdf2` / `openpyxl` PDF/Excel/CSV report exports + SHA-256 hash-chained immutable `AuditLog`.
- **Frontend (`frontend/`)**: Next.js 16 App Router (standalone output) + React 19 + Tailwind CSS v4 + `shadcn/ui` + `next-intl` (`en` & `km` Khmer Unicode, 2,326 keys) + `decimal.js` + TanStack Query/Table.
- **Infrastructure (`docker-compose.yml`, `nginx/`)**: 6-container stack (`postgres`, `pg_backup` daily compressed `pg_dump` sidecar with 14-day retention, `minio`, `backend`, `frontend`, `nginx` on `:8088` with TLS 1.3 + HSTS blueprint in `nginx/nginx.tls.conf`).

## Quick Start (Docker Compose)

```powershell
docker compose up -d --build
```

- **Web Application (Nginx Reverse Proxy)**: `http://localhost:8088/en/login` (Khmer: `http://localhost:8088/km/login`)
- **Readiness Health Probe**: `http://localhost:8088/health/ready`
- **OpenAPI Schema**: `http://localhost:8088/api/v1/openapi.json`
- **MinIO Console**: `http://localhost:9091`

## Seeded Demo Accounts

All seeded accounts use password `Demo@1234`. Roles with mandatory 2FA (`owner`, `finmgr`, `sysadmin`) accept live TOTP from secret `JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP` (or `123456` in non-production environments):

| Role | Username | MFA | Approval Limit (USD) |
|---|---|---|---|
| Business Owner | `owner` | Required | Unlimited |
| Finance Manager | `finmgr` | Required | $50,000.00 |
| System Administrator | `sysadmin` | Required | $0.00 |
| Accountant | `acct` | Optional | $5,000.00 |
| AP Officer | `apo` | Optional | $0.00 |
| AR Officer | `aro` | Optional | $0.00 |
| Cashier | `cashier` | Optional | $0.00 |
| Auditor | `auditor` | Optional | $0.00 |
| Department Manager | `deptmgr` | Optional | $2,000.00 |
| Read-Only User | `readonly` | Optional | $0.00 |

## Verification Suites

```powershell
# Backend Alembic & SRS Acceptance Suite
Set-Location backend; python -m alembic history
Set-Location backend; python -m pytest -v

# Frontend TypeScript, Vitest & Bilingual Localization Checks
pnpm --dir frontend typecheck
pnpm --dir frontend test
pnpm --dir frontend i18n:check
```
