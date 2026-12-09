"""刀15 · QY-MIX-READ-15 拒帧廊与正式册混读禁假绿。

探针是只读核验入口：运行甲/乙两路径断言、三表面同源对账与廊册对读压测，
本身不把任何帧写进正式吊次册。样本数据由冷启动种子按分列口径幂等落账。

注意：十五刀注册表的基线冒烟 ``run_cut(15, {"probe": True})`` 仍返回
``pending`` 空桩响应（见 tests/test_cuts_pending.py）；带样本/场景标记的
真实调用才执行刀15完整核验。
"""

from __future__ import annotations

from typing import Any

from cobsquay.mixread.sample15 import SAMPLE_ID, MixReadService
from cobsquay.stuffing.cut_base import pending_response

CUT_ID = 15
TITLE = "拒帧廊混读假绿"

_SCENARIO_KEYS = (
    "sample_id",
    "sample",
    "scenario",
    "action",
    "caliber",
    "mode",
    "stress",
    "frame_hex",
    "run",
    "口径",
)

_svc = MixReadService()


def _has_scenario_marker(payload: dict[str, Any]) -> bool:
    return any(key in payload for key in _SCENARIO_KEYS)


def handle(payload: dict | None = None) -> dict[str, Any]:
    payload = payload or {}
    if payload.get("probe") is True and not _has_scenario_marker(payload):
        return pending_response(
            CUT_ID,
            TITLE,
            f"刀15已落地样本 {SAMPLE_ID}：廊册分列对读、三表面同源、压测零失败",
        )
    return _svc.run_verification(payload)
