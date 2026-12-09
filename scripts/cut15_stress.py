#!/usr/bin/env python3
"""刀15 · QY-MIX-READ-15 廊册对读压测入口（第二目标：零失败 + 耗时不越预算）。

用法（在仓库根目录）：

    PYTHONPATH=backend python scripts/cut15_stress.py [rounds_per_worker] [workers] [budget_ms]

示例：

    PYTHONPATH=backend python scripts/cut15_stress.py 200 8 10000

会先迁移并幂等播种 QY-MIX-READ-15 样本，再执行多线程廊册对读与同一废帧
争用专项，输出 JSON 报告；全部零失败且耗时在预算内时退出码 0。
"""

from __future__ import annotations

import json
import sys

from cobsquay import db, seed
from cobsquay.mixread.sample15 import SAMPLE_ID, MixReadService


def main(argv: list[str]) -> int:
    # argv 为完整 sys.argv（含脚本名）：python cut15_stress.py [rounds] [workers] [budget_ms]
    rounds = int(argv[1]) if len(argv) > 1 else 200
    workers = int(argv[2]) if len(argv) > 2 else 8
    budget_ms = float(argv[3]) if len(argv) > 3 else 10_000.0

    db.migrate()
    seed.run_seed(force=False)
    svc = MixReadService()
    ensured = svc.ensure_sample()
    report = svc.stress_cross_read(rounds=rounds, workers=workers, budget_ms=budget_ms)
    report["sample_id"] = SAMPLE_ID
    report["ensure_new_gallery"] = ensured.get("new_gallery_rows")
    report["ensure_new_ledger"] = ensured.get("new_ledger_rows")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    gate = "PASS" if report["pass"] else "FAIL"
    print(f"GATE_CUT15_STRESS={gate} (failures={report['failures']}, "
          f"elapsed_ms={report['elapsed_ms']}, budget_ms={report['budget_ms']})")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
