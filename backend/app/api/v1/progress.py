"""
GET /api/v1/progress   every trading method's record in one place (accounts, shadow strategies,
                       SPY benchmark, expected results, add-ons, rejected ideas). Read-only.
                       Cached for 60 seconds; ?refresh=true rebuilds it now.
"""
from fastapi import APIRouter

from app.services import progress as svc

router = APIRouter(prefix="/progress", tags=["progress"])


@router.get("")
async def get_progress(refresh: bool = False):
    return await svc.progress(force=refresh)
