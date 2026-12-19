"""
Risk-managed blend (research notebook notebooks/risk_managed_blend.ipynb).

GET  /api/v1/blend/status   weights, pending rebalances, positions by sleeve, drawdown vs the stop
GET  /api/v1/blend/orders   recent orders with the price each was sized from (cost check)
POST /api/v1/blend/halt     close every blend position and stop trading
POST /api/v1/blend/resume   clear a halt; the next session's close re-opens the sleeves
"""
import asyncio

from fastapi import APIRouter

from app.services.blend import account, live

router = APIRouter(prefix="/blend", tags=["blend"])


@router.get("/status")
async def blend_status():
    return await asyncio.to_thread(live.status)


@router.get("/orders")
async def blend_orders(limit: int = 100):
    return account.journal_tail(min(max(limit, 1), 1000))


@router.post("/halt")
async def blend_halt():
    state = await asyncio.to_thread(live.halt, "halted from the API")
    return {"halted": state["halted"], "reason": state["halt_reason"]}


@router.post("/resume")
async def blend_resume():
    await asyncio.to_thread(live.resume)
    return {"halted": False}
