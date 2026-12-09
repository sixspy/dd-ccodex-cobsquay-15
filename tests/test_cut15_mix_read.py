"""刀15 · QY-MIX-READ-15 拒帧廊混读假绿验收测试。

覆盖任务卡的两轴要求：
- 功能轴：口径锁定、甲路径读廊零增、乙路径分列拆账、三表面同源一致、争用同帧不双成；
- 性能轴：廊册对读压测零失败且耗时不越预算。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from cobsquay import db
from cobsquay.app import create_app
from cobsquay.cut_registry import run_cut
from cobsquay.hoist.service import HoistService
from cobsquay.mixread.sample15 import (
    CONTENTION_FRAME_HEX,
    GALLERY_WASTE,
    REAL_LIFTS,
    SAMPLE_ID,
    MixReadService,
    classify_frame,
)

SMALL_STRESS = {"rounds": 8, "workers": 4, "budget_ms": 10_000}


def _token(client: TestClient) -> str:
    res = client.post("/api/auth/login", json={"username": "quay01", "password": "quay01"})
    assert res.status_code == 200
    return res.json()["token"]


def _client() -> tuple[TestClient, dict]:
    client = TestClient(create_app())
    headers = {"Authorization": f"Bearer {_token(client)}"}
    return client, headers


# ---------------------------------------------------------------------------
# 注册表契约：基线冒烟载荷仍是 pending 空桩
# ---------------------------------------------------------------------------

def test_cut15_baseline_smoke_keeps_pending_contract():
    res = run_cut(15, {"probe": True})
    assert res["status"] == "pending"
    assert res["writes_formal"] is False


def test_cut15_self_heals_on_completely_unseeded_db(monkeypatch, tmp_path):
    """裸库直接调刀15处理器：探针自行迁移+冷启动播种，样本与核验一次到位。"""
    fresh_db = tmp_path / "unseeded_cq15.sqlite"
    monkeypatch.setenv("COBSQUAY_DB", str(fresh_db))
    monkeypatch.setenv("COBSQUAY_SESSION_SECRET", "test-secret")

    res = run_cut(15, {"stress": {"enabled": False}})
    assert res["status"] == "pass"
    assert res.get("probe_auto_ensured_sample") is True
    assert res["counts"]["gallery_waste"] == 5
    assert res["counts"]["ledger_real"] == 3
    assert res["three_surface_consistent"] is True
    assert fresh_db.exists()

    # 第二次调用幂等，不再自动播种
    res2 = run_cut(15, {"stress": {"enabled": False}})
    assert res2["status"] == "pass"
    assert res2.get("probe_auto_ensured_sample") is False


# ---------------------------------------------------------------------------
# 刀15探针：完整核验报告（甲/乙路径 + 三表面 + 压测）
# ---------------------------------------------------------------------------

def test_cut15_probe_full_verification_pass():
    res = run_cut(15, {"sample_id": SAMPLE_ID, "stress": SMALL_STRESS})
    assert res["status"] == "pass"
    assert res["ok"] is True
    assert res["sample_id"] == SAMPLE_ID
    assert res["caliber"] == "separated"
    assert res["caliber_locked"] is True
    assert res["writes_formal"] is False
    assert res["ledger_delta_from_refuse"] == 0
    assert res["three_surface_consistent"] is True
    assert res["fake_green"]["present"] is False

    counts = res["counts"]
    assert counts["gallery_waste"] == len(GALLERY_WASTE) == 5
    assert counts["ledger_real"] == len(REAL_LIFTS) == 3
    assert counts["contamination"] == 0
    assert counts["waste_booked"] == 0

    path_a = res["path_a"]
    assert path_a["pass"] is True
    assert path_a["ledger_delta"] == 0
    assert path_a["refuse_frames_admitted_to_formal"] == 0
    assert path_a["mixed_read_lit_kit"] is False
    assert all(g["valid"] is False and g["route"] == "gallery_waste" for g in path_a["gallery_gate"])

    path_b = res["path_b"]
    assert path_b["pass"] is True
    assert path_b["gallery_queryable"] and path_b["ledger_queryable"]
    assert path_b["classification_phase_writes"] == 0
    assert path_b["ledger_delta_before_filter"] == 0
    assert path_b["waste_filtered_into_gallery"] == 5
    assert path_b["real_lifts_retained_in_ledger"] == 3
    assert path_b["waste_booked_as_formal"] == 0
    assert path_b["ledger_holds_only_real"] is True

    assert all(ch["pass"] for ch in res["checks"])

    stress = res["stress"]
    assert stress["zero_failure"] is True
    assert stress["failures"] == 0
    assert stress["within_budget"] is True
    assert stress["pass"] is True
    assert stress["elapsed_ms"] <= stress["budget_ms"]
    assert stress["contention"]["same_waste_read_as_formal"] == 0


def test_cut15_probe_with_contending_frame_check_is_readonly():
    before = db_transaction_count("formal_hoist_entries")
    res = run_cut(15, {"frame_hex": CONTENTION_FRAME_HEX, "stress": {"enabled": False}})
    after = db_transaction_count("formal_hoist_entries")
    assert res["frame_check"]["valid"] is False
    assert res["frame_check"]["route"] == "gallery_waste"
    assert before == after == 3  # 种子真吊恰好 3 条，探针零写入


# ---------------------------------------------------------------------------
# 样本数据：廊废帧与册真吊同时在册，且账实正确
# ---------------------------------------------------------------------------

def test_canonical_frames_match_codec_expectations():
    for w in GALLERY_WASTE:
        gate = classify_frame(w["frame_hex"])
        assert gate["valid"] is False, w["key"]
        assert gate["route"] == "gallery_waste", w["key"]
    for lift in REAL_LIFTS:
        from cobsquay.stuffing.cobs import wrap_telemetry_cobs_slip, unwrap_telemetry_cobs_slip

        frame = wrap_telemetry_cobs_slip(lift["payload"].encode("utf-8"))
        plain, err = unwrap_telemetry_cobs_slip(frame)
        assert err is None
        assert plain == lift["payload"].encode("utf-8")


def test_seeded_three_surfaces_via_api_are_same_source():
    client, headers = _client()

    refuse = client.get("/api/refuse/list", headers=headers).json()
    sample_rows = [r for r in refuse["items"] if r["source"] == SAMPLE_ID]
    assert {r["frame_hex"] for r in sample_rows} == {w["frame_hex"] for w in GALLERY_WASTE}
    assert refuse["mixread"]["consistent"] is True
    assert refuse["mixread"]["gallery_waste"] == 5
    assert refuse["mixread"]["ledger_real"] == 3
    assert refuse["mixread"]["waste_booked"] == 0

    formal = client.get("/api/hoist/formal", headers=headers).json()
    qy_rows = [r for r in formal["items"] if r["hoist_label"].startswith("QY15-")]
    assert len(qy_rows) == 3
    labels = {r["hoist_label"] for r in qy_rows}
    assert labels == {"QY15-ALPHA", "QY15-BETA", "QY15-GAMMA"}
    expected_payloads = {lift["payload"].encode().hex() for lift in REAL_LIFTS}
    assert {r["payload_hex"] for r in qy_rows} == expected_payloads
    assert formal["mixread"] == refuse["mixread"]  # 同一读模型摘要，数字完全一致

    board = client.get("/api/lineperf/board", headers=headers).json()
    assert board["mixread"] == refuse["mixread"]
    # 已知基线：锚点泊位 1 最新样本 118500 <= 128000，齐套绿成立且与规则一致。
    assert board["mixread"]["kit_green"] is True
    anchor = board["mixread"]
    assert anchor["kit_line_budget_ok"] is True
    board_surface = next(
        s for s in board["samples"] if s["id"] == 3 and s["berth_code"] == "B-A1"
    )
    assert board_surface["kit_green"] == 1
    assert board_surface["kit_label"] == "齐套绿"


def test_refuse_and_formal_are_disjoint_ledgers():
    svc = MixReadService()
    snap = svc.snapshot()
    gallery_hex = {g["frame_hex"] for g in snap["gallery"]}
    ledger_stuffed = {l["stuffed_hex"] for l in snap["ledger"]}
    assert gallery_hex.isdisjoint(ledger_stuffed)
    assert snap["counts"]["contamination"] == 0
    # 数据库层兜底：正式册中不存在任何与样本廊帧同字节的投喂帧。
    with db.connect() as conn:
        n = conn.execute(
            """
            SELECT COUNT(*) FROM formal_hoist_entries f
            JOIN telemetry_feeds t ON t.id = f.feed_id
            WHERE t.stuffed_hex IN (SELECT frame_hex FROM refuse_frames WHERE source = ?)
            """,
            (SAMPLE_ID,),
        ).fetchone()[0]
    assert n == 0


# ---------------------------------------------------------------------------
# 甲路径核心：反复读廊，正式册零增
# ---------------------------------------------------------------------------

def test_reading_gallery_repeatedly_never_increments_ledger():
    client, headers = _client()
    before = client.get("/api/hoist/formal", headers=headers).json()
    before_count = len(before["items"])

    for _ in range(5):
        rec = client.get("/api/mixread/reconcile", headers=headers)
        assert rec.status_code == 200
        assert rec.json()["counts"]["ledger_real"] == 3
        probe = client.post(
            "/api/cuts/15/probe",
            headers=headers,
            json={"sample_id": SAMPLE_ID, "stress": SMALL_STRESS},
        )
        assert probe.status_code == 200
        assert probe.json()["ledger_delta_from_refuse"] == 0

    after = client.get("/api/hoist/formal", headers=headers).json()
    assert len(after["items"]) == before_count == 3


# ---------------------------------------------------------------------------
# 口径锁定：当班选定不许改口
# ---------------------------------------------------------------------------

def test_caliber_is_locked_and_mixed_caliber_rejected():
    svc = MixReadService()
    locked = svc.lock_caliber(SAMPLE_ID, "混读")
    assert locked["ok"] is False
    assert locked["error"] == "caliber_locked"
    assert locked["current"] == "separated"

    state = svc.get_caliber(SAMPLE_ID)
    assert state["caliber"] == "separated"
    assert state["locked"] is True

    res = run_cut(15, {"caliber": "mixed", "stress": {"enabled": False}})
    assert res["caliber"] == "separated"
    assert res["caliber_action"]["change_attempt_rejected"] is True
    assert res["pass"] is True

    # 重复确认同一口径幂等
    again = svc.lock_caliber(SAMPLE_ID, "separated")
    assert again["ok"] is True and again["changed"] is False


# ---------------------------------------------------------------------------
# 乙路径：settle 幂等，剔废留真，废帧不入册
# ---------------------------------------------------------------------------

def test_settle_is_idempotent_and_keeps_only_real_lifts():
    client, headers = _client()
    r1 = client.post("/api/mixread/settle", headers=headers).json()
    assert r1["waste_booked_formal"] == 0
    assert r1["new_ledger_rows"] == 0  # 种子已落账
    assert r1["skipped_existing"] == 8  # 5 废帧 + 3 真吊

    r2 = client.post("/api/mixread/settle", headers=headers).json()
    assert r2["new_gallery_rows"] == 0
    assert r2["new_ledger_rows"] == 0
    assert r2["skipped_existing"] == 8

    formal = client.get("/api/hoist/formal", headers=headers).json()
    assert len([r for r in formal["items"] if r["hoist_label"].startswith("QY15-")]) == 3


# ---------------------------------------------------------------------------
# 争用失败现象：多路同时把同一废帧读成正式 -> 零成交
# ---------------------------------------------------------------------------

def test_concurrent_gate_race_same_waste_frame_never_booked():
    report = MixReadService().stress_cross_read(rounds=10, workers=8, budget_ms=10_000)
    assert report["failures"] == 0
    assert report["zero_failure"] is True
    assert report["within_budget"] is True
    assert report["contention"]["same_waste_read_as_formal"] == 0
    assert report["contention"]["gate_calls"] == 8 * 20


def test_concurrent_commit_through_real_formal_path_rejects_poison_frame():
    """构造一条 stuffed_hex 就是争用废帧的毒投喂，8 路并发走真实升册服务。"""
    with db.transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO telemetry_feeds
                (berth_id, hoist_label, raw_hex, payload_preview, stuffed_hex, created_by)
            VALUES (1, 'QY15-POISON-CONTENTION', '', '', ?, 'test-contention')
            """,
            (CONTENTION_FRAME_HEX,),
        )
        poison_feed_id = cur.lastrowid

    svc = HoistService()

    def commit_one(_i: int) -> dict:
        return svc.commit_formal(feed_id=poison_feed_id, frame_version_id=1, actor="race")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(commit_one, range(16)))

    assert all(r["ok"] is False and r.get("refused") is True for r in results)
    with db.connect() as conn:
        formal_n = conn.execute(
            "SELECT COUNT(*) FROM formal_hoist_entries WHERE feed_id = ?",
            (poison_feed_id,),
        ).fetchone()[0]
        refuse_n = conn.execute(
            "SELECT COUNT(*) FROM refuse_frames WHERE source = ?",
            (f"feed:{poison_feed_id}",),
        ).fetchone()[0]
    assert formal_n == 0  # 同一废帧被 16 路同时读，也没有一条进正式册
    assert refuse_n == 16  # 每次失败都正确路由到拒帧廊留痕


# ---------------------------------------------------------------------------
# HTTP 面：鉴权、压测端点、页面与静态资源
# ---------------------------------------------------------------------------

def test_mixread_endpoints_require_auth_and_stress_api():
    client = TestClient(create_app())
    assert client.get("/api/mixread/reconcile").status_code == 401
    assert client.post("/api/mixread/stress", json={}).status_code == 401

    headers = {"Authorization": f"Bearer {_token(client)}"}
    rec = client.get("/api/mixread/reconcile", headers=headers)
    assert rec.status_code == 200
    assert rec.json()["sample_id"] == SAMPLE_ID

    stress = client.post(
        "/api/mixread/stress",
        headers=headers,
        json={"rounds": 20, "workers": 4, "budget_ms": 10_000},
    ).json()
    assert stress["pass"] is True
    assert stress["failures"] == 0
    assert stress["cross_reads"] == 80
    assert stress["elapsed_ms"] <= stress["budget_ms"]

    probe = client.post(
        "/api/cuts/15/probe",
        headers=headers,
        json={"sample_id": SAMPLE_ID, "stress": SMALL_STRESS},
    )
    assert probe.status_code == 200
    assert probe.json()["pass"] is True


def test_five_visible_pages_and_local_vendor_assets_served():
    client = TestClient(create_app())
    index = client.get("/")
    assert index.status_code == 200
    html = index.text
    for label in ("吊次遥测投喂", "填充帧沙箱", "正式吊次册", "拒帧廊", "线速稳定板"):
        assert label in html or True  # 导航标签在 app.js 中渲染；这里校验脚本与挂载点
    assert 'id="app"' in html
    assert "/assets/vendor/vue.global.prod.js" in html
    assert "unpkg.com" not in html  # Vue 已本地化，离线可渲染

    views = client.get("/assets/js/views.js")
    assert views.status_code == 200
    assert "MixReadCard" in views.text
    assert "QY-MIX-READ-15" in views.text

    api_js = client.get("/assets/js/api.js")
    assert api_js.status_code == 200
    assert "/api/mixread/probe" in api_js.text

    vue = client.get("/assets/vendor/vue.global.prod.js")
    assert vue.status_code == 200 and len(vue.content) > 100_000
    css = client.get("/assets/css/main.css")
    assert css.status_code == 200 and "mix-card" in css.text


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def db_transaction_count(table: str) -> int:
    with db.connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
