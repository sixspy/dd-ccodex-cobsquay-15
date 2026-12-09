"""刀15 · 廊册分读对账、口径锁、拆账与对读压测 HTTP 面。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from cobsquay.mixread.sample15 import SAMPLE_ID, MixReadService, canonical_batch
from cobsquay.routes_auth import require_user

router = APIRouter(prefix="/api/mixread", tags=["mixread"])
_svc = MixReadService()


class ProbeBody(BaseModel):
    sample_id: str | None = None
    caliber: str | None = None
    mode: str | None = None
    action: str | None = None
    frame_hex: str | None = None
    stress: dict[str, Any] | bool | None = None
    actor: str | None = None


class StressBody(BaseModel):
    rounds: int = 200
    workers: int = 8
    budget_ms: float = 10_000.0


@router.get("/reconcile")
def reconcile(sample_id: str = SAMPLE_ID, _user=Depends(require_user)):
    """廊册分列同源对账快照（三表面共用读模型）。"""
    return _svc.snapshot(sample_id)


@router.get("/summary")
def summary(_user=Depends(require_user)):
    """供拒帧廊/正式册/稳定板页面内嵌的同源摘要。"""
    return _svc.surface_summary()


@router.get("/caliber")
def caliber(sample_id: str = SAMPLE_ID, _user=Depends(require_user)):
    return _svc.get_caliber(sample_id)


@router.post("/probe")
def probe(body: ProbeBody, user=Depends(require_user)):
    payload = body.model_dump(exclude_none=True)
    payload.setdefault("actor", user["username"])
    return _svc.run_verification(payload)


@router.post("/ensure")
def ensure(user=Depends(require_user)):
    """幂等确保 QY-MIX-READ-15 样本在册（冷启动种子之外的手动补样）。"""
    return _svc.ensure_sample(actor=user["username"])


@router.post("/settle")
def settle(user=Depends(require_user)):
    """乙路径：把 canonical 混批按口径拆开落账（幂等；废帧入廊、真吊入册）。"""
    return _svc.process_batch(canonical_batch(), actor=user["username"])


@router.post("/stress")
def stress(body: StressBody, _user=Depends(require_user)):
    """廊册对读压测：多线程对读 + 同一废帧争用专项，返回零失败与耗时预算闸。"""
    return _svc.stress_cross_read(
        rounds=body.rounds,
        workers=body.workers,
        budget_ms=body.budget_ms,
    )
