"""API v1 Router Aggregation."""

from fastapi import APIRouter

from app.api.v1 import accounts, admin, advanced, arap, auth, cashbank, journals, org, reports

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(org.router)
api_router.include_router(accounts.router)
api_router.include_router(journals.router)
api_router.include_router(cashbank.router)
api_router.include_router(arap.router)
api_router.include_router(advanced.router)
api_router.include_router(reports.router)
api_router.include_router(admin.router)
