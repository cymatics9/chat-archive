#!/usr/bin/env python3
"""Minimal Phase 2 pilot verification script (isolated temp DB & dirs only).

Strictly separates LIVE real-machine measurements from SIMULATED fault/export drills.
Outputs sanitized statistics/enums ONLY (no chat text, screenshots, or credentials)
to docs/phase2-pilot-report.json and docs/phase2-pilot-report.md.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))

import chat_archive.ingest as ingest_mod  # noqa: E402
from chat_archive.adapters.qce_api import QceApiClient, QceAuthError, QceOfflineError  # noqa: E402
from chat_archive.db import connect_db, init_db  # noqa: E402
from chat_archive.ingest import ingest_path  # noqa: E402
from chat_archive.media import recover_incomplete_media  # noqa: E402
from chat_archive.sync_health import get_conversation_sync_health  # noqa: E402
from chat_archive.sync_qce import (  # noqa: E402
    sync_qce_incremental,
    sync_qce_window,
    verify_qce_file_api_alignment,
)
from chat_archive.sync_weflow import consume_weflow_export_dir  # noqa: E402

PROJECT_ROOT = Path(r"D:\Geminitest\chat-archive")
SAMPLES = PROJECT_ROOT / "samples"
REAL_DB = PROJECT_ROOT / "data" / "archive.db"
OUT_JSON = PROJECT_ROOT / "docs" / "phase2-pilot-report.json"
OUT_MD = PROJECT_ROOT / "docs" / "phase2-pilot-report.md"


def _find_main_chatlab_json(folder: Path) -> Path:
    return next(
        p
        for p in folder.glob("*.json")
        if not p.name.endswith(".alpha-export.json")
        and not p.name.endswith(".media-manifest.json")
    )


def _sha256_or_none(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run_qq_live_pilot(client: QceApiClient) -> dict[str, Any]:
    """LIVE pilot against local QCE service at 127.0.0.1:40653 for authorized QQ DM."""
    health_live = client.health()
    sys_info = client.system_info()
    online = bool((sys_info.get("napcat") or {}).get("online"))
    if not online:
        raise RuntimeError("QCE NapCat is offline; cannot run LIVE QQ pilot")

    p1_json = next((SAMPLES / "qq-dm-part1").glob("*.json"))
    p2_json = next((SAMPLES / "qq-dm-part2").glob("*.json"))
    p1_raw = json.loads(p1_json.read_text(encoding="utf-8"))
    p2_raw = json.loads(p2_json.read_text(encoding="utf-8"))
    qq_peer_uid = str(p1_raw["chatInfo"]["peerUid"])

    p1_min = min(int(m["timestamp"]) for m in p1_raw["messages"])
    p1_max = max(int(m["timestamp"]) for m in p1_raw["messages"])
    p2_min = min(int(m["timestamp"]) for m in p2_raw["messages"])
    p2_max = max(int(m["timestamp"]) for m in p2_raw["messages"])

    # 1. LIVE Alignment check (QCE file vs live QCE API)
    align_p1 = verify_qce_file_api_alignment(client, p1_json, page_limit=50)
    align_p2 = verify_qce_file_api_alignment(client, p2_json, page_limit=50)

    # 2. LIVE File-first -> API reconciliation (0 inserts, 88 matched, 0 false edits)
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        conn = connect_db(tp / "qq_cross.db")
        init_db(conn)
        ingest_path(conn, SAMPLES / "qq-dm-part1", media_root=tp / "media")
        api_same_win = sync_qce_window(
            conn,
            client,
            chat_type=1,
            peer_uid=qq_peer_uid,
            window_start_ms=p1_min,
            window_end_ms=p1_max,
            page_limit=30,
            media_root=tp / "media",
        )
        cross_events = int(conn.execute("SELECT COUNT(*) FROM message_events").fetchone()[0])
        conn.close()

    # 3. LIVE Paginated initial sync (limit=30 across 3 pages) + overlap incremental backfill
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        conn = connect_db(tp / "qq_inc.db")
        init_db(conn)

        initial_sync = sync_qce_window(
            conn,
            client,
            chat_type=1,
            peer_uid=qq_peer_uid,
            window_start_ms=p1_min,
            window_end_ms=p1_max,
            page_limit=30,
            media_root=tp / "media",
        )
        conv_id = int(initial_sync["conversation_id"])
        overlap_ms = max(60_000, p1_max - p2_min + 60_000)
        overlap_sync = sync_qce_incremental(
            conn,
            client,
            chat_type=1,
            peer_uid=qq_peer_uid,
            window_end_ms=p2_max,
            overlap_ms=overlap_ms,
            page_limit=30,
            media_root=tp / "media",
        )
        total_msgs = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        health_ok = get_conversation_sync_health(conn, conv_id)
        conn.close()

    # 4. LIVE page-1 + simulated mid-pagination interrupt on page 2 -> watermark stays untouched -> LIVE recovery
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        conn = connect_db(tp / "qq_page_fail.db")
        init_db(conn)

        def fail_on_page_2(page_num: int) -> None:
            if page_num == 2:
                raise QceOfflineError("simulated disconnect before page 2")

        interrupted = sync_qce_window(
            conn,
            client,
            chat_type=1,
            peer_uid=qq_peer_uid,
            window_start_ms=p1_min,
            window_end_ms=p1_max,
            page_limit=30,
            media_root=tp / "media",
            on_before_page=fail_on_page_2,
        )
        msgs_during_fail = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        cursor_during_fail = conn.execute(
            "SELECT cursor_upper_bound_ms, sync_status, consecutive_failures FROM sync_cursors"
        ).fetchone()

        recovered = sync_qce_window(
            conn,
            client,
            chat_type=1,
            peer_uid=qq_peer_uid,
            window_start_ms=p1_min,
            window_end_ms=p1_max,
            page_limit=30,
            media_root=tp / "media",
        )
        msgs_after_recover = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        health_rec = get_conversation_sync_health(conn, int(recovered["conversation_id"]))
        conn.close()

    # 5. LIVE disjoint windows -> gap warning verification
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        conn = connect_db(tp / "qq_gap.db")
        init_db(conn)
        w1 = sync_qce_window(
            conn,
            client,
            chat_type=1,
            peer_uid=qq_peer_uid,
            window_start_ms=p1_min,
            window_end_ms=p1_min + 3_600_000,
            page_limit=50,
            media_root=tp / "media",
        )
        w2 = sync_qce_window(
            conn,
            client,
            chat_type=1,
            peer_uid=qq_peer_uid,
            window_start_ms=p2_max - 3_600_000,
            window_end_ms=p2_max,
            page_limit=50,
            media_root=tp / "media",
        )
        health_gap = get_conversation_sync_health(conn, int(w1["conversation_id"]))
        conn.close()

    return {
        "mode": "LIVE",
        "service_online": bool(health_live.get("online")) and online,
        "alignment": {
            "part1_aligned": align_p1["aligned"],
            "part1_counts": {
                "file": align_p1["file_count"],
                "api": align_p1["api_count"],
                "intersection": align_p1["intersection_count"],
                "pages_fetched": align_p1["pages_fetched"],
            },
            "part2_aligned": align_p2["aligned"],
            "part2_counts": {
                "file": align_p2["file_count"],
                "api": align_p2["api_count"],
                "intersection": align_p2["intersection_count"],
                "pages_fetched": align_p2["pages_fetched"],
            },
        },
        "file_then_api_reconcile": {
            "inserted_count": api_same_win["inserted_count"],
            "matched_existing_count": api_same_win["matched_existing_count"],
            "changed_existing_count": api_same_win["changed_existing_count"],
            "false_edit_events": cross_events,
            "pass": (
                api_same_win["inserted_count"] == 0
                and api_same_win["matched_existing_count"] == 88
                and cross_events == 0
            ),
        },
        "paginated_initial_and_overlap": {
            "initial_pages_fetched": initial_sync["pages_fetched"],
            "initial_inserted": initial_sync["inserted_count"],
            "overlap_pages_fetched": overlap_sync["pages_fetched"],
            "overlap_inserted": overlap_sync["inserted_count"],
            "overlap_matched": overlap_sync["matched_existing_count"],
            "final_union_messages": total_msgs,
            "gap_count": health_ok["gap_count"],
            "sync_status": health_ok["sync_status"],
            "pass": (
                initial_sync["pages_fetched"] == 3
                and initial_sync["inserted_count"] == 88
                and overlap_sync["inserted_count"] == 14
                and overlap_sync["matched_existing_count"] == 74
                and total_msgs == 102
                and health_ok["gap_count"] == 0
            ),
        },
        "pagination_interrupt_and_recovery": {
            "interrupted_ok": interrupted["ok"],
            "interrupted_pages_fetched": interrupted["pages_fetched"],
            "interrupted_pages_expected": interrupted["pages_expected"],
            "msgs_during_fail": msgs_during_fail,
            "cursor_ub_during_fail": cursor_during_fail["cursor_upper_bound_ms"],
            "cursor_status_during_fail": cursor_during_fail["sync_status"],
            "recovered_ok": recovered["ok"],
            "recovered_pages_fetched": recovered["pages_fetched"],
            "msgs_after_recover": msgs_after_recover,
            "warnings_after_recover": [w["code"] for w in health_rec["warnings"]],
            "pass": (
                interrupted["ok"] is False
                and interrupted["pages_fetched"] == 1
                and msgs_during_fail == 0
                and cursor_during_fail["cursor_upper_bound_ms"] is None
                and cursor_during_fail["sync_status"] == "failed"
                and recovered["ok"] is True
                and msgs_after_recover == 88
            ),
        },
        "gap_detection": {
            "gap_count": health_gap["gap_count"],
            "sync_status": health_gap["sync_status"],
            "warning_codes": [w["code"] for w in health_gap["warnings"]],
            "pass": health_gap["gap_count"] == 1 and health_gap["sync_status"] == "degraded",
        },
    }


def run_wechat_pilot() -> dict[str, Any]:
    """Pilot for WeChat: real WeFlow v1.4.1 packages + simulated scheduled directory staging & faults."""
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        watch = tp / "weflow_watch"
        watch.mkdir()
        media_root = tp / "media"
        conn = connect_db(tp / "wx_pilot.db")
        init_db(conn)

        wx_p1_dir = next(p for p in (SAMPLES / "wx-dm-part1").iterdir() if p.is_dir())
        wx_p2_dir = next(p for p in (SAMPLES / "wx-dm-part2").iterdir() if p.is_dir())
        p1_raw = json.loads(_find_main_chatlab_json(wx_p1_dir).read_text(encoding="utf-8"))
        meta = dict(p1_raw["meta"])
        members = list(p1_raw["members"])
        owner_id = str(meta["ownerId"])
        wx_chat_id = next(str(m["platformId"]) for m in members if str(m["platformId"]) != owner_id)
        peer_member = next(m for m in members if str(m["platformId"]) == wx_chat_id)

        # 1. Stage real wx-dm-part1 + simulated in-progress .tmp package
        shutil.copytree(wx_p1_dir, watch / "drop_1")
        in_prog = watch / "drop_writing"
        in_prog.mkdir()
        (in_prog / "incomplete.chatlab.json").write_text('{"chatlab":{"version":"0.0.2"}', encoding="utf-8")
        (in_prog / "incomplete.chatlab.json.tmp").write_text("writing", encoding="utf-8")

        c1 = consume_weflow_export_dir(
            conn, watch, media_root=media_root, allowed_chat_ids={wx_chat_id}
        )
        c_repeat = consume_weflow_export_dir(
            conn, watch, media_root=media_root, allowed_chat_ids={wx_chat_id}
        )

        # 2. Simulate media interruption on real wx-dm-part2, then recover on restart
        shutil.copytree(wx_p2_dir, watch / "drop_2")
        orig_proc = ingest_mod.process_pending_media

        def crash_once(*args, **kwargs):
            raise RuntimeError("simulated media copy failure during scheduled consumption")

        ingest_mod.process_pending_media = crash_once
        try:
            c2_err = consume_weflow_export_dir(
                conn, watch, media_root=media_root, allowed_chat_ids={wx_chat_id}
            )
        finally:
            ingest_mod.process_pending_media = orig_proc

        conv_id = int(conn.execute("SELECT id FROM conversations").fetchone()[0])
        msgs_after_p2 = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        b2_before_rec = dict(
            conn.execute(
                "SELECT id, status, text_status, media_status, media_pending FROM import_batches ORDER BY id DESC LIMIT 1"
            ).fetchone()
        )
        rec = recover_incomplete_media(conn, media_root=media_root)
        b2_after_rec = dict(
            conn.execute(
                "SELECT id, status, text_status, media_status, media_ready, media_pending, media_missing FROM import_batches WHERE id = ?",
                (b2_before_rec["id"],),
            ).fetchone()
        )
        health_ok = get_conversation_sync_health(conn, conv_id)

        # 3. Stage simulated future disjoint WeFlow export -> gap warning
        future_dir = watch / "drop_3_future"
        future_dir.mkdir()
        (future_dir / "future.chatlab.json").write_text(
            json.dumps(
                {
                    "chatlab": {"exportedAt": 1800000000, "generator": "alpha-engine", "version": "0.0.2"},
                    "meta": meta,
                    "members": members,
                    "messages": [
                        {
                            "accountName": peer_member.get("accountName") or meta.get("name") or "Peer",
                            "content": "SYNTH_FUTURE",
                            "platformMessageId": "999999999998",
                            "sender": wx_chat_id,
                            "timestamp": 1797500000,
                            "type": 0,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        c3 = consume_weflow_export_dir(
            conn, watch, media_root=media_root, allowed_chat_ids={wx_chat_id}
        )
        health_gap = get_conversation_sync_health(conn, conv_id)
        conn.close()

    return {
        "mode": "REAL_WEFLOW_PACKAGES_WITH_SIMULATED_STAGING",
        "initial_consume": {
            "consumed_count": c1["consumed_count"],
            "inserted": c1["consumed_batches"][0]["inserted_count"],
            "deferred_incomplete_count": len(c1["deferred_incomplete"]),
        },
        "idempotent_rescan": {
            "consumed_count": c_repeat["consumed_count"],
            "skipped_count": len(c_repeat["skipped_already_consumed"]),
        },
        "overlap_consume_and_media_recovery": {
            "c2_errors": len(c2_err["errors"]),
            "msgs_after_p2": msgs_after_p2,
            "batch_before_recover": b2_before_rec,
            "recovered_batches": rec["recovered_batches"],
            "batch_after_recover": b2_after_rec,
            "gap_count_before_future": health_ok["gap_count"],
        },
        "disjoint_window_gap": {
            "c3_consumed": c3["consumed_count"],
            "gap_count": health_gap["gap_count"],
            "sync_status": health_gap["sync_status"],
            "warning_codes": [w["code"] for w in health_gap["warnings"]],
        },
        "pass": (
            c1["consumed_count"] == 1
            and c1["consumed_batches"][0]["inserted_count"] == 146
            and len(c1["deferred_incomplete"]) >= 1
            and len(c_repeat["skipped_already_consumed"]) == 1
            and msgs_after_p2 == 197
            and b2_before_rec["text_status"] == "committed"
            and b2_before_rec["media_status"] == "pending"
            and b2_after_rec["media_status"] == "partial_failed"
            and b2_after_rec["media_ready"] == 25
            and b2_after_rec["media_pending"] == 0
            and b2_after_rec["media_missing"] == 1
            and health_ok["gap_count"] == 0
            and health_gap["gap_count"] == 1
        ),
    }


def run_simulated_anomalies() -> dict[str, Any]:
    """Pure SIMULATED anomaly tests: QCE auth expiration (403) and offline failure."""
    class _SimAuthFailClient:
        def system_info(self):
            raise QceAuthError("TOKEN_EXPIRED (simulated 403)")

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        conn = connect_db(tp / "sim_anom.db")
        init_db(conn)
        res = sync_qce_window(
            conn,
            _SimAuthFailClient(),  # type: ignore[arg-type]
            chat_type=1,
            peer_uid="u_sim_peer",
            window_start_ms=1760000000000,
            window_end_ms=1760003600000,
            fallback_self_uin="10000001",
            media_root=tp / "media",
        )
        health = get_conversation_sync_health(conn, int(res["conversation_id"]))
        conn.close()

    return {
        "mode": "SIMULATED",
        "auth_expired_flag": res["auth_expired"],
        "watermark_advanced": res["watermark_advanced"],
        "sync_status": health["sync_status"],
        "warning_codes": [w["code"] for w in health["warnings"]],
        "pass": (
            res["ok"] is False
            and res["auth_expired"] is True
            and res["watermark_advanced"] is False
            and health["sync_status"] == "auth_expired"
            and "AUTH_EXPIRED" in [w["code"] for w in health["warnings"]]
        ),
    }


def main() -> int:
    real_db_before = _sha256_or_none(REAL_DB)
    client = QceApiClient()

    qq_live = run_qq_live_pilot(client)
    wx_pilot = run_wechat_pilot()
    sim_anom = run_simulated_anomalies()

    real_db_after = _sha256_or_none(REAL_DB)
    real_db_untouched = real_db_before == real_db_after

    all_pass = (
        qq_live["alignment"]["part1_aligned"]
        and qq_live["alignment"]["part2_aligned"]
        and qq_live["file_then_api_reconcile"]["pass"]
        and qq_live["paginated_initial_and_overlap"]["pass"]
        and qq_live["pagination_interrupt_and_recovery"]["pass"]
        and qq_live["gap_detection"]["pass"]
        and wx_pilot["pass"]
        and sim_anom["pass"]
        and real_db_untouched
    )

    report = {
        "all_pass": all_pass,
        "real_archive_db_untouched": real_db_untouched,
        "qq_live_pilot": qq_live,
        "wechat_pilot": wx_pilot,
        "simulated_anomalies": sim_anom,
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# Phase 2 最小试点验收报告（脱敏统计版）",
        "",
        f"总结论：**{'PASS' if all_pass else 'FAIL'}** · 真实归档库未修改校验：`{real_db_untouched}`",
        "",
        "> **声明**：本报告仅记录统计计数、时间窗与状态枚举，不包含任何聊天正文、截图或访问令牌。",
        "",
        "## 1. 实测部分（LIVE — 对接本机在线 QCE `127.0.0.1:40653`，仅授权会话 `qq-dm`）",
        f"- **QCE 服务在线**：`{qq_live['service_online']}`",
        f"- **文件与 API 对齐（Part 1 / Part 2）**：Part 1 `{qq_live['alignment']['part1_counts']}` aligned=`{qq_live['alignment']['part1_aligned']}`；Part 2 `{qq_live['alignment']['part2_counts']}` aligned=`{qq_live['alignment']['part2_aligned']}`",
        f"- **文件先导 → 同窗 API 复核**：`inserted={qq_live['file_then_api_reconcile']['inserted_count']}`, `matched={qq_live['file_then_api_reconcile']['matched_existing_count']}`, `false_edit_events={qq_live['file_then_api_reconcile']['false_edit_events']}` -> **{'PASS' if qq_live['file_then_api_reconcile']['pass'] else 'FAIL'}**",
        f"- **固定时间窗分页首次 + 重叠补拉**（`limit=30`）：首次 `{qq_live['paginated_initial_and_overlap']['initial_pages_fetched']}` 页入库 `{qq_live['paginated_initial_and_overlap']['initial_inserted']}` 条；重叠补拉 `{qq_live['paginated_initial_and_overlap']['overlap_pages_fetched']}` 页新增 `{qq_live['paginated_initial_and_overlap']['overlap_inserted']}` / 匹配 `{qq_live['paginated_initial_and_overlap']['overlap_matched']}`；并集 `{qq_live['paginated_initial_and_overlap']['final_union_messages']}`，缺口 `{qq_live['paginated_initial_and_overlap']['gap_count']}` -> **{'PASS' if qq_live['paginated_initial_and_overlap']['pass'] else 'FAIL'}**",
        f"- **分页中断不推进水位 + 实测恢复**（第1页实测、第2页前注入中断）：中断时入库 `{qq_live['pagination_interrupt_and_recovery']['msgs_during_fail']}`，水位 `{qq_live['pagination_interrupt_and_recovery']['cursor_ub_during_fail']}`，状态 `{qq_live['pagination_interrupt_and_recovery']['cursor_status_during_fail']}`；恢复拉取 `{qq_live['pagination_interrupt_and_recovery']['recovered_pages_fetched']}` 页后入库 `{qq_live['pagination_interrupt_and_recovery']['msgs_after_recover']}` 条 -> **{'PASS' if qq_live['pagination_interrupt_and_recovery']['pass'] else 'FAIL'}**",
        f"- **不连续窗口缺口检测**：`gap_count={qq_live['gap_detection']['gap_count']}`, `sync_status={qq_live['gap_detection']['sync_status']}`, `warnings={qq_live['gap_detection']['warning_codes']}` -> **{'PASS' if qq_live['gap_detection']['pass'] else 'FAIL'}**",
        "",
        "## 2. 微信试点部分（真实 WeFlow v1.4.1 导出包 + 模拟定时目录投放，仅授权会话 `wx-dm`）",
        f"- **首次消费 + 半成品 `.tmp`/截断 JSON 跳过**：消费 `{wx_pilot['initial_consume']['consumed_count']}` 包（`inserted={wx_pilot['initial_consume']['inserted']}`），延迟跳过 `{wx_pilot['initial_consume']['deferred_incomplete_count']}` 项；无变更重扫跳过 `{wx_pilot['idempotent_rescan']['skipped_count']}` 包",
        f"- **重叠包消费 + 媒体中断恢复**：重叠后并集 `{wx_pilot['overlap_consume_and_media_recovery']['msgs_after_p2']}` 条；中断后 `text_status={wx_pilot['overlap_consume_and_media_recovery']['batch_before_recover']['text_status']}`, `media_status={wx_pilot['overlap_consume_and_media_recovery']['batch_before_recover']['media_status']}`；恢复后 `media_status={wx_pilot['overlap_consume_and_media_recovery']['batch_after_recover']['media_status']}` (`ready={wx_pilot['overlap_consume_and_media_recovery']['batch_after_recover']['media_ready']}`)",
        f"- **模拟未来不连续窗口缺口**：`gap_count={wx_pilot['disjoint_window_gap']['gap_count']}`, `sync_status={wx_pilot['disjoint_window_gap']['sync_status']}`, `warnings={wx_pilot['disjoint_window_gap']['warning_codes']}` -> **{'PASS' if wx_pilot['pass'] else 'FAIL'}**",
        "",
        "## 3. 纯模拟异常部分（SIMULATED）",
        f"- **QCE 403 登录态/令牌过期模拟**：`auth_expired={sim_anom['auth_expired_flag']}`, `watermark_advanced={sim_anom['watermark_advanced']}`, `sync_status={sim_anom['sync_status']}`, `warnings={sim_anom['warning_codes']}` -> **{'PASS' if sim_anom['pass'] else 'FAIL'}**",
        "",
        "## 4. 需用户动手配合的实机验证步骤",
        "1. **WeFlow-Lite 真实定时导出**：在 WeFlow-Lite 界面为目标微信会话开启一条「上次成功以来」定时导出任务并指向指定目录，确认产出新包后运行 `consume-weflow <目录>` 验证消费。",
        "2. **真实 Windows 休眠/唤醒与系统重启补跑**：在宿主机执行真实休眠/重启，待唤醒与微信/QQ 恢复在线后确认补跑不漏消息。",
        "3. **真实登录态过期重登**：在微信或 QQ 主动退出登录后触发同步确认 `auth_expired`/告警提示，再重新扫码登录恢复补跑。",
    ]
    OUT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"PHASE2_PILOT ALL_PASS={all_pass} REAL_DB_UNTOUCHED={real_db_untouched}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
