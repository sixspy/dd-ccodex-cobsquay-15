from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from cobsquay.mixread.sample15 import MixReadService
from cobsquay.refuse.service import RefuseService
from cobsquay.routes_auth import require_user

router = APIRouter(prefix="/api/refuse", tags=["refuse"])
_svc = RefuseService()
_mix = MixReadService()


class RefuseProbeBody(BaseModel):
    frame_hex: str
    source: str = "ui"


@router.get("/list")
def list_refuse(_user=Depends(require_user)):
    return {
        "items": _svc.list_entries(),
        "summary": _svc.summary(),
        # 刀15 三表面同源摘要：与正式册/稳定板接口内嵌的是同一个读模型。
        "mixread": _mix.surface_summary(),
    }


@router.post("/probe")
def probe(body: RefuseProbeBody, _user=Depends(require_user)):
    return _svc.ingest_probe(body.frame_hex, source=body.source)