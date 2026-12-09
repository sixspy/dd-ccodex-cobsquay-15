from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from cobsquay.lineperf.service import LinePerfService
from cobsquay.mixread.sample15 import MixReadService
from cobsquay.routes_auth import require_user

router = APIRouter(prefix="/api/lineperf", tags=["lineperf"])
_svc = LinePerfService()
_mix = MixReadService()


class SampleBody(BaseModel):
    berth_id: int
    bps: float
    budget_bps: float | None = None


@router.get("/board")
def board(berth_id: int | None = None, _user=Depends(require_user)):
    result = _svc.board(berth_id)
    # 刀15 稳定板误灯面：齐套灯口径与廊册分读对账同源，混读结果不得点灯。
    result["mixread"] = _mix.surface_summary()
    return result


@router.post("/sample")
def sample(body: SampleBody, _user=Depends(require_user)):
    return _svc.record_sample(
        berth_id=body.berth_id,
        bps=body.bps,
        budget_bps=body.budget_bps,
    )