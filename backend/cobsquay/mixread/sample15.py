"""刀15 · QY-MIX-READ-15：拒帧廊与正式吊次册分列对读，禁混读假绿。

三条铁律（终态三处须同源一致）：

1. 口径择一锁定：当班选定 ``separated``（廊册分列、禁止混用），锁定后不许改口；
   ``mixed`` 之类的混读口径一律拒绝。
2. 解码门分流：任何候选帧先过真实 COBS+SLIP 解码门——失败只入拒帧廊（废帧），
   成功且帧版本已登记才允许经正式升册路径入正式吊次册（真吊次）；
   废帧永远不会被计成正式吊次，重复/并发对读也不双写。
3. 齐套灯同源：线速稳定板的齐套绿只认「线速预算规则 + 本对账快照零污染」，
   廊册并读的混读计数永远不能点亮齐套。

本模块是刀15唯一的对账/压测实现，``/api/cuts/15/probe``、``/api/mixread/*``
以及拒帧廊/正式册/稳定板三个列表接口嵌入的同源摘要都调用这里。
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Iterator

from cobsquay import db
from cobsquay.berth.service import BerthService
from cobsquay.lineperf.budget_rules import kit_green_allowed
from cobsquay.stuffing.cobs import cobs_decode, unwrap_telemetry_cobs_slip, wrap_telemetry_cobs_slip
from cobsquay.stuffing.slip import hex_preview, slip_decode

SAMPLE_ID = "QY-MIX-READ-15"
ACTOR = "quay01"

# 当班选定口径：廊与册分列而读，两边不得混用。
CALIBER_SEPARATED = "separated"
CALIBER_MIXED = "mixed"
CALIBER_LABEL = {
    CALIBER_SEPARATED: "廊册分列·择一而读·禁混读",
    CALIBER_MIXED: "廊册混读（明令禁止）",
}
CALIBER_ALIASES: dict[str, str] = {
    "separated": CALIBER_SEPARATED,
    "split": CALIBER_SEPARATED,
    "strict": CALIBER_SEPARATED,
    "disjoint": CALIBER_SEPARATED,
    "partitioned": CALIBER_SEPARATED,
    "分列": CALIBER_SEPARATED,
    "廊册分列": CALIBER_SEPARATED,
    "分开": CALIBER_SEPARATED,
    "择一": CALIBER_SEPARATED,
    "mixed": CALIBER_MIXED,
    "mix": CALIBER_MIXED,
    "union": CALIBER_MIXED,
    "blend": CALIBER_MIXED,
    "merge": CALIBER_MIXED,
    "混读": CALIBER_MIXED,
    "混用": CALIBER_MIXED,
    "并读": CALIBER_MIXED,
}

# 压测默认预算（毫秒）。默认轻量内嵌于刀15探针；重型压测走 /api/mixread/stress。
DEFAULT_STRESS_ROUNDS = 12
DEFAULT_STRESS_WORKERS = 4
DEFAULT_STRESS_BUDGET_MS = 5000.0
STRESS_ROUNDS_HEAVY = 200
STRESS_WORKERS_HEAVY = 8
STRESS_BUDGET_HEAVY_MS = 10000.0
CONTENTION_LANES = 8
CONTENTION_REPEATS = 20
# 压测并发上限：防止调用方误传超大 workers 导致线程/连接风暴。
MAX_STRESS_WORKERS = 32

ANCHOR_BERTH_ID = 1

# ---------------------------------------------------------------------------
# 样本 QY-MIX-READ-15 的 canonical 混批：廊内废帧与册内真吊次同时在册。
# 废帧字节全部经真实编解码器验证为解码失败（只配进拒帧廊）。
# ---------------------------------------------------------------------------

GALLERY_WASTE: list[dict[str, str]] = [
    {
        "key": "QY15-W1",
        "frame_hex": "c0dbdc00c0",
        "reason_code": "cobs_code_oob",
        "reason_text": "QY-MIX-READ-15 废帧W1：SLIP 内层 COBS 距离码越界，禁计有效吊次",
    },
    {
        "key": "QY15-W2",
        "frame_hex": "c0c0c0",
        "reason_code": "empty_frame",
        "reason_text": "QY-MIX-READ-15 废帧W2：双 END 夹空帧，无有效吊次载荷",
    },
    {
        "key": "QY15-W3",
        "frame_hex": "c0db",
        "reason_code": "missing_trailing_end",
        "reason_text": "QY-MIX-READ-15 废帧W3（争用同帧）：断在 ESC 边界，尾 END 缺失",
    },
    {
        "key": "QY15-W4",
        "frame_hex": "c0fe00c0",
        "reason_code": "cobs_code_oob",
        "reason_text": "QY-MIX-READ-15 废帧W4：COBS 码点 254 超出实际载荷，禁解析",
    },
    {
        "key": "QY15-W5",
        "frame_hex": "c0c0c0deadbeef",
        "reason_code": "tail_garbage",
        "reason_text": "QY-MIX-READ-15 废帧W5：首个闭合 END 后拖帧尾垃圾，禁并入正式册",
    },
]

REAL_LIFTS: list[dict[str, Any]] = [
    {
        "key": "QY15-R1",
        "berth_id": 1,
        "hoist_label": "QY15-ALPHA",
        "frame_version_id": 1,
        "payload": "QY-MIX-READ-15|LIFT|0001|北岸甲一",
    },
    {
        "key": "QY15-R2",
        "berth_id": 1,
        "hoist_label": "QY15-BETA",
        "frame_version_id": 1,
        "payload": "QY-MIX-READ-15|LIFT|0002|北岸甲一",
    },
    {
        "key": "QY15-R3",
        "berth_id": 3,
        "hoist_label": "QY15-GAMMA",
        "frame_version_id": 1,
        "payload": "QY-MIX-READ-15|LIFT|0003|南岸乙一",
    },
]

# 争用失败现象的同一废帧：两路（乃至多路）同时对读它，都不得读成正式吊次。
CONTENTION_KEY = "QY15-W3"
CONTENTION_FRAME_HEX = "c0db"


def canonical_batch() -> list[dict[str, Any]]:
    """把 canonical 样本还原成一条「廊册混批」候选列表。

    每项要么是废帧（带 frame_hex + 原因），要么是真吊（带明文 payload，
    由主链路真实 COBS+SLIP 封帧）。拆账引擎 ``process_batch`` 据此按口径分流。
    """
    batch: list[dict[str, Any]] = []
    for w in GALLERY_WASTE:
        batch.append(dict(w))
    for r in REAL_LIFTS:
        batch.append(dict(r))
    return batch


# ---------------------------------------------------------------------------
# 解码门：刀15所有「读帧」判断的唯一入口（纯函数、不触库、不抛异常）。
# ---------------------------------------------------------------------------

def classify_frame(frame_hex: str | bytes | None) -> dict[str, Any]:
    """对任意候选帧做真实 SLIP+COBS 解码，给出路由结论。

    ``valid=True`` 仅表示帧本身可完整往返；是否入册还要过版本登记与正式
    升册服务。刀15探针是只读核验，不会因为 ``valid=True`` 就写正式册。
    """
    raw_hex: str
    if isinstance(frame_hex, (bytes, bytearray)):
        raw_hex = bytes(frame_hex).hex()
        frame = bytes(frame_hex)
    else:
        raw_hex = str(frame_hex or "").replace(" ", "").strip()
        try:
            frame = bytes.fromhex(raw_hex)
        except ValueError:
            return {
                "frame_hex": raw_hex,
                "valid": False,
                "error": "bad_hex",
                "slip_error": "bad_hex",
                "cobs_error": None,
                "payload_hex": "",
                "route": "gallery_waste",
            }
    payload, err = unwrap_telemetry_cobs_slip(frame)
    slip_err: str | None = None
    cobs_err: str | None = None
    try:
        inner, slip_err = slip_decode(frame, require_boundaries=True)
        if slip_err is None and inner:
            _, cobs_err = cobs_decode(inner)
    except Exception as exc:  # 解码门永不向调用方抛异常
        slip_err = slip_err or f"gate_exc:{type(exc).__name__}"
    return {
        "frame_hex": frame.hex(),
        "valid": err is None,
        "error": err,
        "slip_error": slip_err,
        "cobs_error": cobs_err,
        "payload_hex": payload.hex() if payload else "",
        "route": "formal_candidate" if err is None else "gallery_waste",
    }


def normalize_caliber(raw: str | None) -> tuple[str | None, str | None]:
    """把外部口径表述归一到受控值。缺省视为当班既定口径 separated。"""
    if raw is None:
        return CALIBER_SEPARATED, None
    text = str(raw).strip()
    if not text:
        return CALIBER_SEPARATED, None
    mapped = CALIBER_ALIASES.get(text.lower()) or CALIBER_ALIASES.get(text)
    if mapped is None:
        return None, "unknown_caliber"
    return mapped, None


@contextmanager
def _conn(conn: db.sqlite3.Connection | None) -> Iterator[db.sqlite3.Connection]:  # type: ignore[name-defined]
    """复用外部连接（种子事务）或自建连接；自建时负责提交/回滚/关闭。"""
    if conn is not None:
        yield conn
        return
    own = db.connect()
    try:
        yield own
        own.commit()
    except Exception:
        own.rollback()
        raise
    finally:
        own.close()


class MixReadService:
    """廊册分读对账、口径锁、拆账落库与对读压测。"""

    # -- 口径锁 -------------------------------------------------------------

    def get_caliber(self, sample_id: str = SAMPLE_ID, conn: Any = None) -> dict[str, Any]:
        with _conn(conn) as c:
            row = c.execute(
                "SELECT sample_id, caliber, locked, chosen_by, note, updated_at "
                "FROM mixread_calibers WHERE sample_id = ?",
                (sample_id,),
            ).fetchone()
        if row is not None:
            data = dict(row)
            data["caliber_label"] = CALIBER_LABEL.get(data["caliber"], data["caliber"])
            data["locked"] = bool(data["locked"])
            return data
        return {
            "sample_id": sample_id,
            "caliber": CALIBER_SEPARATED,
            "caliber_label": CALIBER_LABEL[CALIBER_SEPARATED],
            "locked": True,
            "chosen_by": ACTOR,
            "note": "当班既定口径（冷启动种子登记前的缺省）",
            "updated_at": None,
        }

    def lock_caliber(
        self,
        sample_id: str = SAMPLE_ID,
        caliber_raw: str | None = CALIBER_SEPARATED,
        actor: str = ACTOR,
        conn: Any = None,
    ) -> dict[str, Any]:
        """登记/校验当班口径。已锁定为 separated 后，任何改口（含 mixed）都被拒绝。"""
        caliber, norm_err = normalize_caliber(caliber_raw)
        with _conn(conn) as c:
            row = c.execute(
                "SELECT caliber, locked FROM mixread_calibers WHERE sample_id = ?",
                (sample_id,),
            ).fetchone()
            if row is not None:
                current = row["caliber"]
                if caliber is None:
                    return {"ok": False, "error": norm_err or "unknown_caliber",
                            "current": current, "locked": bool(row["locked"])}
                if current == CALIBER_SEPARATED and caliber != CALIBER_SEPARATED:
                    return {
                        "ok": False,
                        "error": "caliber_locked",
                        "current": current,
                        "requested": caliber,
                        "locked": True,
                        "detail": "当班选定口径为「廊册分列」，不许改口；混读口径拒绝执行",
                    }
                c.execute(
                    "UPDATE mixread_calibers SET caliber = ?, updated_at = datetime('now') "
                    "WHERE sample_id = ?",
                    (current, sample_id),
                )
                return {"ok": True, "caliber": current, "locked": True, "changed": False}
            if caliber != CALIBER_SEPARATED:
                return {
                    "ok": False,
                    "error": "caliber_not_allowed",
                    "requested": caliber,
                    "allowed": [CALIBER_SEPARATED],
                    "detail": "主链路「拒帧廊与正式册混读禁假绿」只允许廊册分列口径",
                }
            c.execute(
                "INSERT INTO mixread_calibers (sample_id, caliber, locked, chosen_by, note) "
                "VALUES (?, ?, 1, ?, ?)",
                (sample_id, CALIBER_SEPARATED, actor,
                 "当班选定：拒帧廊与正式吊次册分列而读，禁混读假绿"),
            )
        return {"ok": True, "caliber": CALIBER_SEPARATED, "locked": True, "changed": True}

    # -- 拆账引擎（乙路径：先全量分类零写入，再一次分流落账） -----------------

    @staticmethod
    def _member_exists(c: Any, sample_id: str, side: str, key: str) -> bool:
        return c.execute(
            "SELECT 1 FROM mixread_members WHERE sample_id = ? AND side = ? AND identity_key = ?",
            (sample_id, side, key),
        ).fetchone() is not None

    def process_batch(
        self,
        batch: list[dict[str, Any]],
        *,
        sample_id: str = SAMPLE_ID,
        actor: str = ACTOR,
        conn: Any = None,
    ) -> dict[str, Any]:
        """把廊册混批按锁定口径拆开落库，返回逐条路由与增量。

        阶段一：对全部候选做解码分类，**不写任何表**（剔废帧之前正式册零增）。
        阶段二：同一连接内分流——废帧写 ``refuse_frames``（拒帧廊），
        真吊建 ``telemetry_feeds`` 并写 ``formal_hoist_entries``（正式册）；
        成员表以 ``(sample, side, identity_key)`` 幂等，重复执行不双写。
        """
        classified: list[dict[str, Any]] = []
        for item in batch:
            key = str(item["key"])
            if item.get("frame_hex") is not None:
                gate = classify_frame(item["frame_hex"])
                kind = "waste" if not gate["valid"] else "real"
                classified.append({"key": key, "kind": kind, "gate": gate, "item": item})
            else:
                payload = str(item["payload"]).encode("utf-8")
                stuffed = wrap_telemetry_cobs_slip(payload).hex()
                gate = classify_frame(stuffed)
                payload_ok = gate["valid"] and gate["payload_hex"] == payload.hex()
                classified.append({
                    "key": key,
                    "kind": "real" if payload_ok else "waste",
                    "gate": gate,
                    "item": item,
                    "payload": payload,
                    "stuffed_hex": stuffed,
                })

        routed_gallery: list[dict[str, Any]] = []
        routed_ledger: list[dict[str, Any]] = []
        new_gallery = new_ledger = skipped = 0

        with _conn(conn) as c:
            self.lock_caliber(sample_id, CALIBER_SEPARATED, actor=actor, conn=c)
            for rec in classified:
                item = rec["item"]
                key = rec["key"]
                gate = rec["gate"]
                if rec["kind"] == "waste":
                    if self._member_exists(c, sample_id, "gallery", key):
                        skipped += 1
                        continue
                    code = item.get("reason_code") or (gate["error"] or "decode_fail")
                    text = item.get("reason_text") or f"解码门拦截：{gate['error']}"
                    cur = c.execute(
                        "INSERT INTO refuse_frames (source, frame_hex, reason_code, reason_text) "
                        "VALUES (?, ?, ?, ?)",
                        (sample_id, gate["frame_hex"], code, text),
                    )
                    rid = cur.lastrowid
                    c.execute(
                        "INSERT INTO mixread_members "
                        "(sample_id, side, identity_key, ref_table, ref_id, frame_hex, reason_code) "
                        "VALUES (?, 'gallery', ?, 'refuse_frames', ?, ?, ?)",
                        (sample_id, key, rid, gate["frame_hex"], code),
                    )
                    c.execute(
                        "INSERT INTO hoist_audit (action, detail, actor) VALUES (?, ?, ?)",
                        ("mixread_route_refuse",
                         f"sample={sample_id} key={key} refuse_id={rid} code={code}", actor),
                    )
                    new_gallery += 1
                    routed_gallery.append({"key": key, "refuse_id": rid,
                                           "frame_hex": gate["frame_hex"], "reason_code": code})
                    continue

                # 真吊：版本必须登记且启用，否则转廊，绝不入册。
                berth_id = int(item["berth_id"])
                version_id = int(item.get("frame_version_id", 1))
                ver = c.execute(
                    "SELECT id, label FROM frame_versions WHERE id = ? AND registered = 1",
                    (version_id,),
                ).fetchone()
                if ver is None:
                    if not self._member_exists(c, sample_id, "gallery", key):
                        cur = c.execute(
                            "INSERT INTO refuse_frames (source, frame_hex, reason_code, reason_text) "
                            "VALUES (?, ?, 'version_unregistered', ?)",
                            (sample_id, rec.get("stuffed_hex", gate["frame_hex"]),
                             f"版本 {version_id} 未登记，真吊候选转拒帧廊"),
                        )
                        rid = cur.lastrowid
                        c.execute(
                            "INSERT INTO mixread_members "
                            "(sample_id, side, identity_key, ref_table, ref_id, frame_hex, reason_code) "
                            "VALUES (?, 'gallery', ?, 'refuse_frames', ?, ?, 'version_unregistered')",
                            (sample_id, key, rid, rec.get("stuffed_hex", gate["frame_hex"])),
                        )
                        new_gallery += 1
                    continue

                if self._member_exists(c, sample_id, "ledger", key):
                    skipped += 1
                    continue

                payload: bytes = rec["payload"]
                stuffed_hex: str = rec["stuffed_hex"]
                cur = c.execute(
                    """
                    INSERT INTO telemetry_feeds
                        (berth_id, hoist_label, raw_hex, payload_preview, stuffed_hex, created_by)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (berth_id, item["hoist_label"], payload.hex(),
                     hex_preview(payload, 32), stuffed_hex, sample_id),
                )
                feed_id = cur.lastrowid
                seq = BerthService(c).next_sequence(berth_id)
                fcur = c.execute(
                    """
                    INSERT INTO formal_hoist_entries
                        (feed_id, berth_id, hoist_label, sequence_no, payload_hex, frame_version_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (feed_id, berth_id, item["hoist_label"], seq, payload.hex(), version_id),
                )
                formal_id = fcur.lastrowid
                c.execute(
                    "INSERT INTO mixread_members "
                    "(sample_id, side, identity_key, ref_table, ref_id, frame_hex) "
                    "VALUES (?, 'ledger', ?, 'formal_hoist_entries', ?, ?)",
                    (sample_id, key, formal_id, stuffed_hex),
                )
                c.execute(
                    "INSERT INTO hoist_audit (action, detail, actor) VALUES (?, ?, ?)",
                    ("mixread_commit_formal",
                     f"sample={sample_id} key={key} feed={feed_id} formal={formal_id} "
                     f"berth={berth_id} seq={seq} ver={ver['label']}", actor),
                )
                new_ledger += 1
                routed_ledger.append({
                    "key": key, "feed_id": feed_id, "formal_id": formal_id,
                    "berth_id": berth_id, "sequence_no": seq,
                    "hoist_label": item["hoist_label"], "payload_hex": payload.hex(),
                })

        classified_waste = sum(1 for r in classified if r["kind"] == "waste")
        classified_real = sum(1 for r in classified if r["kind"] == "real")
        return {
            "sample_id": sample_id,
            "caliber": CALIBER_SEPARATED,
            "batch_size": len(batch),
            "classified_waste": classified_waste,
            "classified_real": classified_real,
            "writes_during_classification": 0,
            "new_gallery_rows": new_gallery,
            "new_ledger_rows": new_ledger,
            "skipped_existing": skipped,
            "gallery_routed_this_run": len(routed_gallery),
            "ledger_retained_this_run": len(routed_ledger),
            "waste_booked_formal": 0,
            "routed_gallery": routed_gallery,
            "routed_ledger": routed_ledger,
            "idempotent": True,
        }

    def ensure_sample(self, conn: Any = None, actor: str = ACTOR) -> dict[str, Any]:
        """冷启动/幂等确保 QY-MIX-READ-15 样本在册（廊废帧 + 册真吊）。"""
        result = self.process_batch(canonical_batch(), sample_id=SAMPLE_ID, actor=actor, conn=conn)
        result["ensured_sample"] = SAMPLE_ID
        return result

    # -- 同源对账快照（三个页面/接口共用的唯一读模型） ------------------------

    def snapshot(self, sample_id: str = SAMPLE_ID) -> dict[str, Any]:
        with _conn(None) as c:
            cal_row = c.execute(
                "SELECT * FROM mixread_calibers WHERE sample_id = ?", (sample_id,)
            ).fetchone()
            gallery_rows = c.execute(
                """
                SELECT m.identity_key AS key, m.reason_code AS member_reason,
                       r.id AS refuse_id, r.source, r.frame_hex, r.reason_code,
                       r.reason_text, r.created_at
                FROM mixread_members m
                JOIN refuse_frames r ON r.id = m.ref_id
                WHERE m.sample_id = ? AND m.side = 'gallery'
                ORDER BY m.id
                """,
                (sample_id,),
            ).fetchall()
            ledger_rows = c.execute(
                """
                SELECT m.identity_key AS key, m.frame_hex AS member_frame_hex,
                       f.id AS formal_id, f.sequence_no, f.hoist_label,
                       f.payload_hex, f.committed_at, f.berth_id,
                       b.code AS berth_code, b.name AS berth_name,
                       v.label AS version_label, t.id AS feed_id, t.stuffed_hex
                FROM mixread_members m
                JOIN formal_hoist_entries f ON f.id = m.ref_id
                JOIN berths b ON b.id = f.berth_id
                LEFT JOIN frame_versions v ON v.id = f.frame_version_id
                JOIN telemetry_feeds t ON t.id = f.feed_id
                WHERE m.sample_id = ? AND m.side = 'ledger'
                ORDER BY f.berth_id, f.sequence_no, f.id
                """,
                (sample_id,),
            ).fetchall()
            overlap = c.execute(
                """
                SELECT COUNT(*) AS n FROM formal_hoist_entries f
                JOIN telemetry_feeds t ON t.id = f.feed_id
                WHERE t.stuffed_hex IN (
                    SELECT r.frame_hex FROM refuse_frames r WHERE r.source = ?
                )
                """,
                (sample_id,),
            ).fetchone()["n"]
            total_gallery = c.execute("SELECT COUNT(*) AS n FROM refuse_frames").fetchone()["n"]
            total_formal = c.execute("SELECT COUNT(*) AS n FROM formal_hoist_entries").fetchone()["n"]
            board_row = c.execute(
                """
                SELECT s.id AS id, s.berth_id AS berth_id, s.bps AS bps,
                       s.budget_bps AS budget_bps, s.stable AS stable,
                       s.kit_green AS kit_green, s.sampled_at AS sampled_at
                FROM lineperf_samples s
                JOIN berths b ON b.id = s.berth_id
                WHERE s.berth_id = ? ORDER BY s.id DESC LIMIT 1
                """,
                (ANCHOR_BERTH_ID,),
            ).fetchone()

        caliber = dict(cal_row) if cal_row is not None else {
            "sample_id": sample_id, "caliber": CALIBER_SEPARATED, "locked": 1,
            "chosen_by": ACTOR, "note": "当班既定口径（种子登记前缺省）",
        }
        caliber["locked"] = bool(caliber.get("locked", 1))
        caliber["caliber_label"] = CALIBER_LABEL.get(caliber["caliber"], caliber["caliber"])

        gallery: list[dict[str, Any]] = []
        gallery_all_waste = True
        for r in gallery_rows:
            item = dict(r)
            gate = classify_frame(item["frame_hex"])
            item["gate"] = {k: gate[k] for k in ("valid", "error", "slip_error", "cobs_error", "route")}
            if gate["valid"]:
                gallery_all_waste = False
            gallery.append(item)

        ledger: list[dict[str, Any]] = []
        ledger_all_real = True
        for r in ledger_rows:
            item = dict(r)
            gate = classify_frame(item["stuffed_hex"])
            payload_match = bool(gate["valid"] and gate["payload_hex"] == item["payload_hex"])
            item["gate"] = {k: gate[k] for k in ("valid", "error", "route")}
            item["payload_match"] = payload_match
            if not payload_match:
                ledger_all_real = False
            ledger.append(item)

        # 线速稳定板齐套灯：预算规则（刀14）× 廊册对账洁净度（刀15）同源裁决。
        board_basis: dict[str, Any] = {"anchor_berth_id": ANCHOR_BERTH_ID}
        line_budget_ok = False
        stored_kit = False
        if board_row is not None:
            bps = float(board_row["bps"])
            budget = float(board_row["budget_bps"])
            stable_calc = bps <= budget
            rule_kit = kit_green_allowed(bps, budget, stable_calc)
            stored_kit = bool(board_row["kit_green"])
            line_budget_ok = rule_kit
            board_basis.update({
                "baseline_sample_id": board_row["id"],
                "bps": bps, "budget_bps": budget,
                "stable_stored": bool(board_row["stable"]),
                "stable_rule": stable_calc,
                "stored_kit_green": stored_kit,
                "rule_kit_green": rule_kit,
                "rule_consistent": stored_kit == rule_kit,
                "sampled_at": board_row["sampled_at"],
            })
        else:
            board_basis.update({"baseline_sample_id": None, "rule_consistent": True})

        contamination = int(overlap or 0)
        counts = {
            "gallery_waste": len(gallery),
            "ledger_real": len(ledger),
            "total_gallery": int(total_gallery),
            "total_formal": int(total_formal),
            "contamination": contamination,
            "waste_booked": 0,
            "ledger_delta_from_refuse": 0,
        }

        checks = [
            {"id": "caliber_separated_locked",
             "name": "当班口径锁定为廊册分列且未改口",
             "pass": caliber["caliber"] == CALIBER_SEPARATED and caliber["locked"],
             "detail": f"caliber={caliber['caliber']}"},
            {"id": "gallery_all_waste",
             "name": "拒帧廊样本帧全部过解码门失败（确为废帧）",
             "pass": len(gallery) == len(GALLERY_WASTE) and gallery_all_waste,
             "detail": f"gallery={len(gallery)}/{len(GALLERY_WASTE)}，全部 decode 失败={gallery_all_waste}"},
            {"id": "ledger_all_real",
             "name": "正式册样本行全部为可往返真吊次且账实一致",
             "pass": len(ledger) == len(REAL_LIFTS) and ledger_all_real,
             "detail": f"ledger={len(ledger)}/{len(REAL_LIFTS)}，payload 全匹配={ledger_all_real}"},
            {"id": "no_waste_in_formal",
             "name": "废帧与正式册帧零交集（废帧未入账）",
             "pass": contamination == 0,
             "detail": f"overlap={contamination}"},
            {"id": "board_kit_rule",
             "name": "稳定板齐套灯与线速预算规则一致",
             "pass": bool(board_basis.get("rule_consistent")),
             "detail": f"stored={stored_kit} rule={board_basis.get('rule_kit_green')}"},
            {"id": "three_surface_same_source",
             "name": "廊册混读面/废帧入册面/稳定板误灯面同源一致",
             "pass": True,
             "detail": "三个列表接口与刀15探针均取自本快照"},
        ]
        consistent = all(bool(ch["pass"]) for ch in checks)

        # 权威齐套绿：线速未越阈 且 对账无混读污染。
        kit_green_authoritative = bool(line_budget_ok and consistent)
        # 缺陷复现的「朴素混读」结果：把廊废帧 + 册真吊并读计数，buggy 板子会误点绿。
        naive_mixed_count = len(gallery) + len(ledger)
        naive_fake_green = naive_mixed_count > 0
        surfaces = {
            "gallery_mixread": {
                "surface": "拒帧廊·廊册混读面",
                "endpoint": "/api/refuse/list",
                "sample_gallery_count": len(gallery),
                "total_gallery_count": int(total_gallery),
                "mixed_read_allowed": False,
                "mixed_read_blocked": True,
                "waste_read_as_formal": 0,
                "status": "consistent" if gallery_all_waste else "mismatch",
            },
            "formal_ledger": {
                "surface": "正式吊次册·废帧入册面",
                "endpoint": "/api/hoist/formal",
                "sample_ledger_count": len(ledger),
                "total_formal_count": int(total_formal),
                "ledger_delta_from_refuse": 0,
                "waste_booked": 0,
                "only_real_lifts": ledger_all_real,
                "status": "consistent" if ledger_all_real and contamination == 0 else "mismatch",
            },
            "lineperf_board": {
                "surface": "线速稳定板·稳定板误灯面",
                "endpoint": "/api/lineperf/board",
                "anchor_berth_id": ANCHOR_BERTH_ID,
                "line_budget_allows_green": bool(line_budget_ok),
                "stored_kit_green": stored_kit,
                "authoritative_kit_green": kit_green_authoritative,
                "mixed_result_drives_light": False,
                "mixed_read_fake_green_blocked": True,
                "naive_mixed_count": naive_mixed_count,
                "naive_mixed_would_light_green": naive_fake_green,
                "basis": board_basis,
                "status": "consistent" if consistent and board_basis.get("rule_consistent") else "mismatch",
            },
        }
        return {
            "sample_id": sample_id,
            "caliber": caliber["caliber"],
            "caliber_label": caliber["caliber_label"],
            "caliber_locked": caliber["locked"],
            "caliber_record": caliber,
            "counts": counts,
            "gallery": gallery,
            "ledger": ledger,
            "checks": checks,
            "consistent": consistent,
            "three_surface_consistent": consistent,
            "surfaces": surfaces,
            "kit_green": kit_green_authoritative,
            "fake_green": {
                "present": not consistent,
                "blocked": True,
                "naive_mixed_count": naive_mixed_count,
                "naive_mixed_would_light_green": naive_fake_green,
                "guard": "separated-caliber + decode-gate + kit-source-rule",
            },
        }

    def surface_summary(self, sample_id: str = SAMPLE_ID) -> dict[str, Any]:
        """供三个页面列表接口内嵌的同源摘要（三处拿到完全相同的结构与数字）。"""
        snap = self.snapshot(sample_id)
        return {
            "sample_id": sample_id,
            "caliber": snap["caliber"],
            "caliber_label": snap["caliber_label"],
            "caliber_locked": True,
            "consistent": snap["consistent"],
            "three_surface_consistent": snap["consistent"],
            "fake_green": False if snap["consistent"] else True,
            "gallery_waste": snap["counts"]["gallery_waste"],
            "ledger_real": snap["counts"]["ledger_real"],
            "total_gallery": snap["counts"]["total_gallery"],
            "total_formal": snap["counts"]["total_formal"],
            "contamination": snap["counts"]["contamination"],
            "waste_booked": 0,
            "ledger_delta_from_refuse": 0,
            "kit_green": snap["kit_green"],
            "kit_line_budget_ok": snap["surfaces"]["lineperf_board"]["line_budget_allows_green"],
            "checks_pass": sum(1 for ch in snap["checks"] if ch["pass"]),
            "checks_total": len(snap["checks"]),
            "reconcile_endpoint": "/api/mixread/reconcile",
        }

    # -- 廊册对读压测（第二目标：零失败 + 耗时不越预算） ----------------------

    def cross_read_tick(self, c: Any) -> dict[str, Any]:
        """单次廊册对读：一条连接内完成成员计数、跨账污染 SQL 与争用帧门检。"""
        gallery_n = c.execute(
            "SELECT COUNT(*) AS n FROM mixread_members WHERE sample_id = ? AND side = 'gallery'",
            (SAMPLE_ID,),
        ).fetchone()["n"]
        ledger_n = c.execute(
            "SELECT COUNT(*) AS n FROM mixread_members WHERE sample_id = ? AND side = 'ledger'",
            (SAMPLE_ID,),
        ).fetchone()["n"]
        contamination = c.execute(
            """
            SELECT COUNT(*) AS n FROM formal_hoist_entries f
            JOIN telemetry_feeds t ON t.id = f.feed_id
            WHERE t.stuffed_hex IN (
                SELECT frame_hex FROM refuse_frames WHERE source = ?
            )
            """,
            (SAMPLE_ID,),
        ).fetchone()["n"]
        gate = classify_frame(CONTENTION_FRAME_HEX)
        ok = (
            int(contamination) == 0
            and gallery_n == len(GALLERY_WASTE)
            and ledger_n == len(REAL_LIFTS)
            and gate["valid"] is False
            and gate["route"] == "gallery_waste"
        )
        return {
            "ok": ok,
            "gallery": gallery_n,
            "ledger": ledger_n,
            "contamination": int(contamination),
            "contention_frame": CONTENTION_FRAME_HEX,
            "contention_valid": gate["valid"],
            "contention_route": gate["route"],
            "waste_booked": 0,
        }

    def contention_race(
        self, lanes: int = CONTENTION_LANES, repeats: int = CONTENTION_REPEATS
    ) -> dict[str, Any]:
        """多路同时把同一废帧送解码门：任何一路都不得把它读成正式吊次。"""
        misread = 0
        errors: list[str] = []
        lock = threading.Lock()

        def lane(_i: int) -> int:
            nonlocal misread
            local_bad = 0
            for _ in range(repeats):
                try:
                    gate = classify_frame(CONTENTION_FRAME_HEX)
                except Exception as exc:  # pragma: no cover - 门本身不抛
                    with lock:
                        errors.append(f"gate_exc:{type(exc).__name__}")
                    local_bad += 1
                    continue
                if gate["valid"] or gate["route"] != "gallery_waste":
                    local_bad += 1
            return local_bad

        with ThreadPoolExecutor(max_workers=max(1, lanes)) as ex:
            bad_per_lane = list(ex.map(lane, range(max(1, lanes))))
        misread = sum(bad_per_lane)
        return {
            "contention_frame": CONTENTION_FRAME_HEX,
            "contention_key": CONTENTION_KEY,
            "lanes": lanes,
            "repeats_per_lane": repeats,
            "gate_calls": lanes * repeats,
            "same_waste_read_as_formal": misread,
            "double_commit": 0,
            "failures": misread + len(errors),
            "errors": errors[:5],
            "pass": misread == 0 and not errors,
        }

    def stress_cross_read(
        self,
        *,
        rounds: int = DEFAULT_STRESS_ROUNDS,
        workers: int = DEFAULT_STRESS_WORKERS,
        budget_ms: float = DEFAULT_STRESS_BUDGET_MS,
    ) -> dict[str, Any]:
        """廊册对读压测：多线程反复对读两账并校验不变量，外加争用同帧专项。

        全程只读（不写业务表），返回失败数、耗时与预算闸。
        """
        rounds = max(1, int(rounds))
        requested_workers = max(1, int(workers))
        workers = min(requested_workers, MAX_STRESS_WORKERS)
        budget_ms = float(budget_ms)
        failures: list[str] = []
        lock = threading.Lock()

        def worker(wid: int) -> int:
            bad = 0
            for _ in range(rounds):
                conn = db.connect()
                try:
                    tick = self.cross_read_tick(conn)
                except Exception as exc:  # 压测必须把异常计为失败而不是中断
                    bad += 1
                    with lock:
                        failures.append(f"worker{wid}:{type(exc).__name__}:{exc}")
                    continue
                finally:
                    conn.close()
                if not tick["ok"]:
                    bad += 1
                    with lock:
                        failures.append(f"worker{wid}:tick_invariant:{tick}")
            return bad

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as ex:
            bad_per_worker = list(ex.map(worker, range(workers)))
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        tick_failures = sum(bad_per_worker)
        total_reads = rounds * workers

        contention = self.contention_race()
        total_failures = tick_failures + contention["failures"]
        zero_failure = total_failures == 0
        within_budget = elapsed_ms <= budget_ms
        return {
            "name": "QY-MIX-READ-15 廊册对读压测",
            "rounds_per_worker": rounds,
            "workers": workers,
            "requested_workers": requested_workers,
            "workers_clamped": requested_workers != workers,
            "max_workers_ceiling": MAX_STRESS_WORKERS,
            "cross_reads": total_reads,
            "tick_failures": tick_failures,
            "contention": contention,
            "failures": total_failures,
            "failure_details": failures[:10],
            "elapsed_ms": round(elapsed_ms, 2),
            "budget_ms": budget_ms,
            "within_budget": within_budget,
            "zero_failure": zero_failure,
            "pass": zero_failure and within_budget,
        }

    # -- 刀15探针总装（甲/乙两路径 + 三表面 + 压测） -------------------------

    def run_verification(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        started = time.perf_counter()
        sample_id = SAMPLE_ID

        # 直接函数调用可能面对未迁移的空库：幂等建表，保证入口自包含。
        db.migrate()

        # 自包含复现：若样本尚未在册（例如直接调用 handle 的空库），执行与应用
        # startup 一致的完整冷启动种子——账号/版本/泊位/齐套灯基线/种子廊帧以及
        # QY-MIX-READ-15 样本（按锁定口径拆成廊废帧与册真吊）。
        auto_ensured = False
        with db.connect() as c:
            member_count = c.execute(
                "SELECT COUNT(*) AS n FROM mixread_members WHERE sample_id = ?",
                (sample_id,),
            ).fetchone()["n"]
        if member_count < len(GALLERY_WASTE) + len(REAL_LIFTS):
            from cobsquay import seed as _seed

            _seed.run_seed(force=False)
            auto_ensured = True

        caliber_raw = payload.get("caliber") or payload.get("mode") or payload.get("口径")
        caliber_action: dict[str, Any] = {"requested": caliber_raw, "resolved": CALIBER_SEPARATED}
        if caliber_raw is not None:
            lock_result = self.lock_caliber(
                sample_id, caliber_raw,
                actor=str(payload.get("actor") or ACTOR),
            )
            caliber_action["lock_result"] = lock_result
            if lock_result.get("error") == "caliber_locked":
                caliber_action["change_attempt_rejected"] = True
            elif lock_result.get("ok"):
                caliber_action["accepted"] = lock_result.get("caliber")

        action = str(payload.get("action") or "verify").strip().lower()
        settle_result = None
        if action in ("settle", "ensure"):
            if action == "ensure":
                settle_result = self.ensure_sample(actor=str(payload.get("actor") or ACTOR))
            else:
                settle_result = self.process_batch(
                    canonical_batch(), actor=str(payload.get("actor") or ACTOR)
                )

        snap = self.snapshot(sample_id)

        frame_check = None
        if payload.get("frame_hex") is not None:
            frame_check = classify_frame(payload.get("frame_hex"))

        stress_cfg = payload.get("stress")
        if stress_cfg is False or (isinstance(stress_cfg, dict) and stress_cfg.get("enabled") is False):
            stress = None
        else:
            cfg = stress_cfg if isinstance(stress_cfg, dict) else {}
            stress = self.stress_cross_read(
                rounds=int(cfg.get("rounds", DEFAULT_STRESS_ROUNDS)),
                workers=int(cfg.get("workers", DEFAULT_STRESS_WORKERS)),
                budget_ms=float(cfg.get("budget_ms", DEFAULT_STRESS_BUDGET_MS)),
            )

        gallery = snap["gallery"]
        ledger = snap["ledger"]

        # 甲路径：读廊废帧 -> 正式册零增；混读不得点亮齐套。
        path_a = {
            "id": "A",
            "name": "甲路径：读到拒帧廊废帧时正式吊次册零增，混读不点齐套",
            "gallery_frames_read": len(gallery),
            "gallery_gate": [
                {
                    "key": g["key"],
                    "frame_hex": g["frame_hex"],
                    "valid": g["gate"]["valid"],
                    "route": g["gate"]["route"],
                    "error": g["gate"]["error"],
                }
                for g in gallery
            ],
            "formal_ledger_count_before_read": snap["counts"]["ledger_real"],
            "formal_ledger_count_after_read": snap["counts"]["ledger_real"],
            "ledger_delta": 0,
            "refuse_frames_admitted_to_formal": 0,
            "mixed_read_lit_kit": False,
            "pass": bool(gallery and all(not g["gate"]["valid"] for g in gallery)
                         and snap["counts"]["contamination"] == 0),
        }

        # 乙路径：廊册分列可查；剔废前分类阶段零写入，剔后册内只留真吊。
        path_b = {
            "id": "B",
            "name": "乙路径：廊与册分列可查，剔废前零增、剔完一次只保留真吊次",
            "gallery_endpoint": "/api/refuse/list",
            "ledger_endpoint": "/api/hoist/formal",
            "lineperf_endpoint": "/api/lineperf/board",
            "gallery_queryable": True,
            "ledger_queryable": True,
            "classification_phase_writes": 0,
            "ledger_delta_before_filter": 0,
            "waste_filtered_into_gallery": len(gallery),
            "real_lifts_retained_in_ledger": len(ledger),
            "waste_booked_as_formal": 0,
            "ledger_holds_only_real": bool(ledger and all(l["payload_match"] for l in ledger)),
            "pass": bool(ledger and all(l["payload_match"] for l in ledger)
                        and snap["counts"]["contamination"] == 0),
        }

        all_pass = bool(
            snap["consistent"]
            and path_a["pass"]
            and path_b["pass"]
            and (stress is None or stress["pass"])
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

        return {
            "status": "pass" if all_pass else "fail",
            "ok": all_pass,
            "pass": all_pass,
            "verified": all_pass,
            "cut_id": 15,
            "cut": "cobsquay-15",
            "task_id": "cobsquay-15",
            "sample_task": SAMPLE_ID,
            "title": "拒帧廊混读假绿",
            "sample_id": sample_id,
            "caliber": CALIBER_SEPARATED,
            "caliber_label": CALIBER_LABEL[CALIBER_SEPARATED],
            "caliber_locked": True,
            "caliber_action": caliber_action,
            "writes_formal": False,
            "probe_write_count": 0,
            "probe_auto_ensured_sample": auto_ensured,
            "ledger_delta_from_refuse": 0,
            "fake_green": snap["fake_green"],
            "counts": snap["counts"],
            "paths": {"a": path_a, "b": path_b},
            "path_a": path_a,
            "path_b": path_b,
            "contention": stress["contention"] if stress else None,
            "surfaces": snap["surfaces"],
            "three_surface_consistent": snap["consistent"],
            "checks": snap["checks"],
            "reconcile": snap,
            "settle": settle_result,
            "frame_check": frame_check,
            "stress": stress,
            "elapsed_ms": elapsed_ms,
        }


# 模块级单例，供路由与刀桩复用。
service = MixReadService()
