from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool

from cobsquay import cut_registry
from cobsquay.routes_auth import require_user

router = APIRouter(prefix="/api/cuts", tags=["cuts"])


@router.get("/")
def list_all(_user=Depends(require_user)):
    return {"items": cut_registry.list_cuts()}


@router.post("/{cut_id}/probe")
async def probe_cut(cut_id: int, request: Request, _user=Depends(require_user)):
    # 原样转发探针载荷：刀15需要 sample_id/caliber/stress/frame_hex 等场景字段，
    # 不能用只声明 note/frame_hex 的 Pydantic 模型把扩展字段丢弃。
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        payload = None
    # 刀15核验内含多线程对读压测（同步 CPU/SQLite 工作），放到线程池，
    # 避免阻塞事件循环，保证并发探针请求真正并行。
    return await run_in_threadpool(cut_registry.run_cut, cut_id, payload)
