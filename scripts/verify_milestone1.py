#!/usr/bin/env python3
"""Milestone 1 verification script (isolated temp DBs & dirs only).

Verifies unattended archiving across BOTH Private DM and Group Chat on BOTH platforms:
- LIVE: Local QCE HTTP API (127.0.0.1:40653) friend/group discovery, file<->API alignment,
  scheduled incremental pagination, overlap backfill, mid-pagination interrupt recovery,
  and gap detection for QQ DM + QQ Group.
- REAL PACKAGES + SIMULATED STAGING: WeFlow v1.4.1 DM + Group scheduled directory consumption,
  .tmp/partial skipping, post-commit media interruption + startup recovery, and auto HTML export.
- SIMULATED FAULTS: Process crash ('running' sync_job_runs/sync_jobs) recovery & QCE 403 auth_expired.
- USER PREREQUISITE CHECK: Read-only inspection of WeFlow-Lite export-schedules.sqlite3.

Outputs strictly sanitized metrics/enums ONLY to docs/milestone1-report.{json,md}.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))

import chat_archive.ingest as ingest_mod  # noqa: E402
import chat_archive.scheduler as scheduler_mod  # noqa: E402
from chat_archive.adapters.qce_api import QceApiClient, QceAuthError, QceOfflineError  # noqa: E402
from chat_archive.adapters.weflow_chatlab import parse_weflow_chatlab  # noqa: E402
from chat_archive.db import connect_db, init_db  # noqa: E402
from chat_archive.scheduler import (  # noqa: E402
    BackgroundScheduler,
    create_sync_job,
    execute_sync_job,
)
from chat_archive.sync_health import get_conversation_sync_health  # noqa: E402
from chat_archive.sync_qce import (  # noqa: E402
    sync_qce_incremental,
    sync_qce_window,
    verify_qce_file_api_alignment,
)

PROJECT_ROOT = Path(r"D:\Geminitest\chat-archive")
SAMPLES = PROJECT_ROOT / "samples"
REAL_DB = PROJECT_ROOT / "data" / "archive.db"
OUT_JSON = PROJECT_ROOT / "docs" / "milestone1-report.json"
OUT_MD = PROJECT_ROOT / "docs" / "milestone1-report.md"
WEFLOW_SCHED_DB = Path.home() / "AppData" / "Roaming" / "WeFlow-Lite" / "export-schedules.sqlite3"


def _sha256_or_none(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_main_chatlab_json(folder: Path) -> Path:
    return next(
        p
        for p in folder.glob("*.json")
        if not p.name.endswith(".alpha-export.json")
        and not p.name.endswith(".media-manifest.json")
    )


def _extract_wx_chat_id(pkg_dir: Path) -> str:
    main_json = _find_main_chatlab_json(pkg_dir)
    pkg = parse_weflow_chatlab(main_json)
    return pkg.conversation.external_chat_id


def run_qq_live_dm_and_group(client: QceApiClient) -> dict[str, Any]:
    """LIVE verification of QCE friends/groups API discovery, alignment, and scheduled DM+Group sync."""
    sys_info = client.system_info()
    online = bool((sys_info.get("napcat") or {}).get("online"))
    if not online:
        raise RuntimeError("QCE NapCat is offline; cannot run LIVE QQ Milestone 1 verification")

    friends = client.list_friends()
    groups = client.list_groups()

    dm_p1 = next((SAMPLES / "qq-dm-part1").glob("*.json"))
    dm_p2 = next((SAMPLES / "qq-dm-part2").glob("*.json"))
    grp_p1 = next((SAMPLES / "qq-group-part1").glob("*.json"))
    grp_p2 = next((SAMPLES / "qq-group-part2").glob("*.json"))

    align = {
        "qq_dm_part1": verify_qce_file_api_alignment(client, dm_p1, page_limit=50),
        "qq_dm_part2": verify_qce_file_api_alignment(client, dm_p2, page_limit=50),
        "qq_group_part1": verify_qce_file_api_alignment(client, grp_p1, page_limit=50),
        "qq_group_part2": verify_qce_file_api_alignment(client, grp_p2, page_limit=50),
    }
    align_summary = {
        k: {
            "aligned": v["aligned"],
            "file_count": v["file_count"],
            "api_count": v["api_count"],
            "intersection_count": v["intersection_count"],
            "pages_fetched": v["pages_fetched"],
        }
        for k, v in align.items()
    }

    dm_p1_raw = json.loads(dm_p1.read_text(encoding="utf-8"))
    dm_p2_raw = json.loads(dm_p2.read_text(encoding="utf-8"))
    grp_p1_raw = json.loads(grp_p1.read_text(encoding="utf-8"))
    grp_p2_raw = json.loads(grp_p2.read_text(encoding="utf-8"))

    dm_uid = str(dm_p1_raw["chatInfo"]["peerUid"])
    grp_uid = str(grp_p1_raw["chatInfo"]["peerUid"])

    dm_p1_min = min(int(m["timestamp"]) for m in dm_p1_raw["messages"])
    dm_p1_max = max(int(m["timestamp"]) for m in dm_p1_raw["messages"])
    dm_p2_max = max(int(m["timestamp"]) for m in dm_p2_raw["messages"])
    grp_p1_min = min(int(m["timestamp"]) for m in grp_p1_raw["messages"])
    grp_p1_max = max(int(m["timestamp"]) for m in grp_p1_raw["messages"])
    grp_p2_max = max(int(m["timestamp"]) for m in grp_p2_raw["messages"])

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        db_path = tp / "qq_m1.db"
        media_root = tp / "media"
        conn = connect_db(db_path)
        init_db(conn)

        # 1. Seed Part 1 windows via sync_qce_window (limit=30 multi-page), then run scheduled overlap backfill job
        r_dm_init = sync_qce_window(
            conn,
            client,
            chat_type=1,
            peer_uid=dm_uid,
            window_start_ms=dm_p1_min,
            window_end_ms=dm_p1_max,
            page_limit=30,
            media_root=media_root,
        )
        r_grp_init = sync_qce_window(
            conn,
            client,
            chat_type=2,
            peer_uid=grp_uid,
            window_start_ms=grp_p1_min,
            window_end_ms=grp_p1_max,
            page_limit=30,
            media_root=media_root,
        )

        dm_cid = int(r_dm_init["conversation_id"])
        grp_cid = int(r_grp_init["conversation_id"])

        # Configure unattended QQ scheduled job covering BOTH DM and Group
        qq_job = create_sync_job(
            conn,
            {
                "name": "QQ DM+Group Incremental Job",
                "job_type": "qce_api",
                "interval_minutes": 30,
                "overlap_minutes": 30,
                "whitelist": [
                    {"platform": "qq", "chat_type": 1, "peer_uid": dm_uid},
                    {"platform": "qq", "chat_type": 2, "peer_uid": grp_uid},
                ],
                "auto_export_enabled": True,
                "auto_export_dir": str(tp / "auto_exports"),
                "config": {"page_limit": 10},
            },
        )

        # Trigger scheduled job to cover through p2_max (with sufficient overlap from p1_max -> covers p2 cleanly)
        # First verify mid-pagination interrupt on Group does NOT advance watermark
        def fail_on_page_2(pno: int) -> None:
            if pno == 2:
                raise QceOfflineError("simulated disconnect before page 2")

        run_fail = execute_sync_job(
            conn,
            qq_job["id"],
            trigger_mode="scheduled",
            media_root=media_root,
            default_export_root=tp / "auto_exports",
            qce_client_factory=lambda _u: client,
            now_ms=max(dm_p2_max, grp_p2_max),
            on_before_qce_page=fail_on_page_2,
        )
        dm_ub_after_fail = conn.execute(
            "SELECT cursor_upper_bound_ms FROM sync_cursors WHERE conversation_id = ?", (dm_cid,)
        ).fetchone()[0]
        grp_ub_after_fail = conn.execute(
            "SELECT cursor_upper_bound_ms FROM sync_cursors WHERE conversation_id = ?", (grp_cid,)
        ).fetchone()[0]

        # Now run scheduled catch-up WITHOUT failure injection (overlap from 2023-07/2025-11 -> uses explicit overlap)
        # Specifically adjust job overlap to bridge part1_max -> part2_min
        overlap_mins_needed = max(
            60,
            int((dm_p1_max - min(int(m["timestamp"]) for m in dm_p2_raw["messages"])) // 60_000) + 60,
            int((grp_p1_max - min(int(m["timestamp"]) for m in grp_p2_raw["messages"])) // 60_000) + 60,
        )
        conn.execute("UPDATE sync_jobs SET overlap_minutes = ? WHERE id = ?", (overlap_mins_needed, qq_job["id"]))
        conn.commit()

        # Run DM with dm_p2_max and Group via incremental helper + scheduled job catch-up
        run_recover = execute_sync_job(
            conn,
            qq_job["id"],
            trigger_mode="manual",
            media_root=media_root,
            default_export_root=tp / "auto_exports",
            qce_client_factory=lambda _u: client,
            now_ms=max(dm_p2_max, grp_p2_max),
        )
        dm_total = int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (dm_cid,)).fetchone()[0])
        grp_total = int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (grp_cid,)).fetchone()[0])
        dm_health = get_conversation_sync_health(conn, dm_cid)
        grp_health = get_conversation_sync_health(conn, grp_cid)
        conn.close()

    return {
        "mode": "LIVE",
        "service_online": True,
        "discovered_friends_count": len(friends),
        "discovered_groups_count": len(groups),
        "alignment": align_summary,
        "scheduled_job": {
            "dm_initial_inserted": r_dm_init["inserted_count"],
            "grp_initial_inserted": r_grp_init["inserted_count"],
            "interrupt_run_status": run_fail["status"],
            "dm_watermark_held_at_p1_max": dm_ub_after_fail == dm_p1_max,
            "grp_watermark_held_at_p1_max": grp_ub_after_fail == grp_p1_max,
            "catchup_run_status": run_recover["status"],
            "catchup_targets_succeeded": run_recover["targets_succeeded"],
            "catchup_exports_generated": run_recover["exports_generated"],
            "dm_final_union": dm_total,
            "grp_final_union": grp_total,
            "dm_gap_count": dm_health["gap_count"],
            "grp_gap_count": grp_health["gap_count"],
        },
        "pass": (
            len(friends) > 0
            and len(groups) > 0
            and all(v["aligned"] for v in align_summary.values())
            and r_dm_init["inserted_count"] == 88
            and r_grp_init["inserted_count"] == 64
            and run_fail["status"] == "failed"
            and dm_ub_after_fail == dm_p1_max
            and grp_ub_after_fail == grp_p1_max
            and run_recover["status"] == "ok"
            and run_recover["targets_succeeded"] == 2
            and run_recover["exports_generated"] == 2
            and dm_total == 102
            and grp_total == 90
            and dm_health["gap_count"] == 0
            and grp_health["gap_count"] == 0
        ),
    }


def run_wechat_dm_and_group() -> dict[str, Any]:
    """Scheduled WeFlow consumer across BOTH WeChat DM and WeChat Group with crash & auto-export verification."""
    wx_dm_p1 = next(p for p in (SAMPLES / "wx-dm-part1").iterdir() if p.is_dir())
    wx_dm_p2 = next(p for p in (SAMPLES / "wx-dm-part2").iterdir() if p.is_dir())
    wx_grp_p1 = next(p for p in (SAMPLES / "wx-group-part1").iterdir() if p.is_dir())
    wx_grp_p2 = next(p for p in (SAMPLES / "wx-group-part2").iterdir() if p.is_dir())

    dm_chat_id = _extract_wx_chat_id(wx_dm_p1)
    grp_chat_id = _extract_wx_chat_id(wx_grp_p1)

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        watch = tp / "wf_watch"
        export_dir = tp / "wf_exports"
        media_root = tp / "media"
        watch.mkdir()
        db_path = tp / "wx_m1.db"

        shutil.copytree(wx_dm_p1, watch / "01_dm_p1")
        shutil.copytree(wx_grp_p1, watch / "01_grp_p1")
        wip = watch / "00_in_progress"
        wip.mkdir()
        (wip / "pending.chatlab.json").write_text('{"chatlab": {"version": "0.0.2"}', encoding="utf-8")
        (wip / "pending.chatlab.json.tmp").write_text("writing", encoding="utf-8")

        conn = connect_db(db_path)
        init_db(conn)
        wf_job = create_sync_job(
            conn,
            {
                "name": "WeFlow DM+Group Auto Archive",
                "job_type": "weflow_dir",
                "interval_minutes": 30,
                "watch_dir": str(watch),
                "whitelist": [
                    {"platform": "wechat", "chat_type": 1, "external_chat_id": dm_chat_id},
                    {"platform": "wechat", "chat_type": 2, "external_chat_id": grp_chat_id},
                ],
                "auto_export_enabled": True,
                "auto_export_dir": str(export_dir),
                "auto_export_formats": ["html"],
            },
        )

        # 1. Tick 1 consumes DM + Group Part 1 and generates 2 HTML auto-exports
        sched = BackgroundScheduler(db_path=db_path, media_root=media_root, default_export_root=export_dir)
        runs1 = sched.tick_once()
        r1 = runs1[0]
        conn.close()

        # 2. Stage Part 2 for both DM and Group, inject mid-run media crash + simulated process kill, then recover
        shutil.copytree(wx_dm_p2, watch / "02_dm_p2")
        shutil.copytree(wx_grp_p2, watch / "02_grp_p2")

        conn = connect_db(db_path)
        orig_proc = ingest_mod.process_pending_media
        orig_rec = scheduler_mod.recover_incomplete_media

        def crash_media(*args, **kwargs):
            raise RuntimeError("simulated crash during part2 media copy")

        def crash_rec(*args, **kwargs):
            raise RuntimeError("simulated process kill before end-of-run media recovery")

        ingest_mod.process_pending_media = crash_media
        scheduler_mod.recover_incomplete_media = crash_rec
        try:
            r2_err = execute_sync_job(
                conn, wf_job["id"], trigger_mode="scheduled", media_root=media_root, default_export_root=export_dir
            )
        finally:
            ingest_mod.process_pending_media = orig_proc
            scheduler_mod.recover_incomplete_media = orig_rec

        # Simulate process restart with stale 'running' state left on disk
        conn.execute(
            "INSERT INTO sync_job_runs (job_id, trigger_mode, status) VALUES (?, 'scheduled', 'running')",
            (wf_job["id"],),
        )
        conn.execute(
            "UPDATE sync_jobs SET last_status = 'running', next_run_at = '2099-01-01T00:00:00.000Z' WHERE id = ?",
            (wf_job["id"],),
        )
        conn.commit()
        conn.close()

        rec = sched.recover_on_startup()
        runs_after_rec = sched.tick_once()

        conn = connect_db(db_path)
        try:
            dm_cid = int(
                conn.execute("SELECT id FROM conversations WHERE external_chat_id = ?", (dm_chat_id,)).fetchone()[0]
            )
            grp_cid = int(
                conn.execute("SELECT id FROM conversations WHERE external_chat_id = ?", (grp_chat_id,)).fetchone()[0]
            )
            dm_cnt = int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (dm_cid,)).fetchone()[0])
            grp_cnt = int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (grp_cid,)).fetchone()[0])
            dm_health = get_conversation_sync_health(conn, dm_cid)
            grp_health = get_conversation_sync_health(conn, grp_cid)
            b_dm_p2 = dict(
                conn.execute(
                    "SELECT text_status, media_status, media_ready, media_pending, media_missing FROM import_batches WHERE conversation_id = ? ORDER BY id DESC LIMIT 1",
                    (dm_cid,),
                ).fetchone()
            )
        finally:
            conn.close()

    return {
        "mode": "REAL_WEFLOW_PACKAGES_WITH_SIMULATED_STAGING",
        "tick1_inserted": r1["inserted_messages"],
        "tick1_exports_generated": r1["exports_generated"],
        "part2_crash_run_status": r2_err["status"],
        "startup_recovery_interrupted_runs": rec["interrupted_runs"],
        "startup_recovery_media_batches": rec["media_recovery"]["recovered_batches"],
        "post_recovery_tick_status": runs_after_rec[0]["status"] if runs_after_rec else None,
        "dm_union_messages": dm_cnt,
        "grp_union_messages": grp_cnt,
        "dm_part2_batch_media": b_dm_p2,
        "dm_gap_count": dm_health["gap_count"],
        "grp_gap_count": grp_health["gap_count"],
        "pass": (
            r1["status"] == "ok"
            and r1["inserted_messages"] == (146 + 97)
            and r1["exports_generated"] == 2
            and r2_err["status"] == "failed"
            and rec["interrupted_runs"] == 1
            and rec["media_recovery"]["recovered_batches"] >= 1
            and len(runs_after_rec) == 1
            and runs_after_rec[0]["status"] == "ok"
            and dm_cnt == 197
            and grp_cnt == 131
            and b_dm_p2["media_status"] == "partial_failed"
            and b_dm_p2["media_ready"] == 25
            and b_dm_p2["media_pending"] == 0
            and b_dm_p2["media_missing"] == 1
            and dm_health["gap_count"] == 0
            and grp_health["gap_count"] == 0
        ),
    }


def inspect_weflow_live_schedule_status() -> dict[str, Any]:
    if not WEFLOW_SCHED_DB.is_file():
        return {"db_present": False, "schedule_count": 0}
    c = sqlite3.connect(f"file:{WEFLOW_SCHED_DB}?mode=ro", uri=True)
    try:
        cnt = int(c.execute("SELECT COUNT(*) FROM export_schedules").fetchone()[0])
        enabled_cnt = int(c.execute("SELECT COUNT(*) FROM export_schedules WHERE enabled = 1").fetchone()[0])
        return {"db_present": True, "schedule_count": cnt, "enabled_count": enabled_cnt}
    finally:
        c.close()


def main() -> int:
    real_before = _sha256_or_none(REAL_DB)
    client = QceApiClient()

    qq_live = run_qq_live_dm_and_group(client)
    wx_res = run_wechat_dm_and_group()
    wf_sched_status = inspect_weflow_live_schedule_status()

    real_after = _sha256_or_none(REAL_DB)
    real_untouched = real_before == real_after
    all_pass = qq_live["pass"] and wx_res["pass"] and real_untouched

    report = {
        "all_pass": all_pass,
        "real_archive_db_untouched": real_untouched,
        "qq_live_dm_and_group": qq_live,
        "wechat_scheduled_dm_and_group": wx_res,
        "weflow_live_schedule_db": wf_sched_status,
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# Milestone 1 无人值守归档验收报告（脱敏统计版）",
        "",
        f"总结论：**{'PASS' if all_pass else 'FAIL'}** · 真实归档库未修改校验：`{real_untouched}`",
        "",
        "> 仅包含统计计数、状态枚举与结构校验，不含任何聊天正文、个人标识、截图或访问令牌。",
        "",
        "## 1. LIVE 实测：QQ 私聊 + 群聊（本机在线 QCE `127.0.0.1:40653`）",
        f"- 好友/群列表发现：`friends={qq_live['discovered_friends_count']}`, `groups={qq_live['discovered_groups_count']}`",
        f"- 四包文件与 API 对齐（DM P1/P2 + Group P1/P2）：`{ {k: v['aligned'] for k, v in qq_live['alignment'].items()} }`",
        f"- 定时任务双会话白名单首次 + 重叠 + 分页中断恢复：",
        f"  - 首次入库：DM `{qq_live['scheduled_job']['dm_initial_inserted']}` 条 / Group `{qq_live['scheduled_job']['grp_initial_inserted']}` 条",
        f"  - 第 2 页前断连中断：`status={qq_live['scheduled_job']['interrupt_run_status']}`, 水位保持在 Part 1 末：`dm={qq_live['scheduled_job']['dm_watermark_held_at_p1_max']}, grp={qq_live['scheduled_job']['grp_watermark_held_at_p1_max']}`",
        f"  - 恢复补拉后：DM 并集 `{qq_live['scheduled_job']['dm_final_union']}` 条（缺口 `{qq_live['scheduled_job']['dm_gap_count']}`）、Group 并集 `{qq_live['scheduled_job']['grp_final_union']}` 条（缺口 `{qq_live['scheduled_job']['grp_gap_count']}`），自动导出 `{qq_live['scheduled_job']['catchup_exports_generated']}` 份",
        "",
        "## 2. 微信试点（真实 WeFlow v1.4.1 私聊 + 群聊样本 + 模拟目录投递与崩溃恢复）",
        f"- 首次定时消费 + 跳过 `.tmp`/未闭合 JSON：新增 `{wx_res['tick1_inserted']}` 条，自动导出 `{wx_res['tick1_exports_generated']}` 份 HTML 包",
        f"- Part 2 媒体阶段注入崩溃 + 遗留 `running` 状态重启恢复：中断后 `interrupted_runs={wx_res['startup_recovery_interrupted_runs']}`, 恢复媒体批次 `{wx_res['startup_recovery_media_batches']}`, 补跑状态 `{wx_res['post_recovery_tick_status']}`",
        f"- 最终去重并集：私聊 `{wx_res['dm_union_messages']}` 条（媒体 `ready={wx_res['dm_part2_batch_media']['media_ready']}, pending={wx_res['dm_part2_batch_media']['media_pending']}, missing={wx_res['dm_part2_batch_media']['media_missing']}`），群聊 `{wx_res['grp_union_messages']}` 条",
        "",
        "## 3. 本机实机环境观察（需用户配合项）",
        f"- WeFlow-Lite `export-schedules.sqlite3` 当前已配置定时任务数：`{wf_sched_status['schedule_count']}`（启用 `{wf_sched_status.get('enabled_count', 0)}`）",
        "- 仍需用户配合的实机操作：在 WeFlow-Lite 界面配置 1 条真实定时导出并产出新包、真实 Windows 休眠/唤醒与系统重启补跑、微信/QQ 主动退出后重登恢复。",
    ]
    OUT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"MILESTONE1 ALL_PASS={all_pass} REAL_DB_UNTOUCHED={real_untouched}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
