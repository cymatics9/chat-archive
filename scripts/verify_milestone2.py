#!/usr/bin/env python3
"""Milestone 2 verification script: desktop installers (.exe), clean install & upgrade,
hot backup & restore into new data dir, >33k snapshot exports across HTML/JSON/Markdown/Excel.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))

from chat_archive.backup import create_backup, restore_backup, verify_backup  # noqa: E402
from chat_archive.db import connect_db, init_db  # noqa: E402
from chat_archive.export_formats import export_conversation  # noqa: E402
from chat_archive.export_html import verify_portable_bundle  # noqa: E402
from chat_archive.ingest import ingest_path  # noqa: E402
from chat_archive.scheduler import create_sync_job  # noqa: E402
from chat_archive.time_range import LOCAL_TZ  # noqa: E402

PROJECT_ROOT = Path(r"D:\Geminitest\chat-archive")
SAMPLES = PROJECT_ROOT / "samples"
REAL_DB = PROJECT_ROOT / "data" / "archive.db"
INSTALLER_020 = PROJECT_ROOT / "desktop" / "dist" / "ChatArchive-Setup-0.2.0.exe"
INSTALLER_021 = PROJECT_ROOT / "desktop" / "dist" / "ChatArchive-Setup-0.2.1.exe"
SERVER_EXE = PROJECT_ROOT / "dist-backend" / "chat-archive-server" / "chat-archive-server.exe"
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
OUT_JSON = PROJECT_ROOT / "docs" / "milestone2-report.json"
OUT_MD = PROJECT_ROOT / "docs" / "milestone2-report.md"


def _sha256_or_none(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _http_req(url: str, token: str, method: str = "GET", body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def verify_large_33k_snapshot_exports() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tp = Path(tmp)
        db_path = tp / "large33k.db"
        media_root = tp / "media"
        conn = connect_db(db_path)
        init_db(conn)

        acc_id = int(
            conn.execute(
                "INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', 'm2_owner', 'Owner')"
            ).lastrowid
        )
        conv_id = int(
            conn.execute(
                "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count) VALUES (?, 'qq', 'm2_large_grp', 'group', 'Large33kVerify', 15)",
                (acc_id,),
            ).lastrowid
        )
        batch_id = int(
            conn.execute(
                "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'qce_file', 'synth', 'sha_m2', 'success', 'committed', 'completed')",
                (acc_id, conv_id),
            ).lastrowid
        )

        m_rel = "bb/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.png"
        m_file = media_root / m_rel
        m_file.parent.mkdir(parents=True, exist_ok=True)
        m_bytes = b"SYNTH_LARGE_33K_PNG"
        m_file.write_bytes(m_bytes)
        asset_id = int(
            conn.execute(
                "INSERT INTO media_assets (sha256, source_url_or_path, media_type, file_size, local_path, download_status) VALUES ('bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 'synth://m2.png', 'image', ?, ?, 'ready')",
                (len(m_bytes), m_rel),
            ).lastrowid
        )

        ts_2025_s = int(datetime.datetime(2025, 1, 1, 0, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
        ts_2024_e = int(datetime.datetime(2024, 12, 31, 23, 59, 59, tzinfo=LOCAL_TZ).timestamp() * 1000)
        ts_2026_s = int(datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)

        rows = [
            (acc_id, "qq", conv_id, "b0", "stable", batch_id, "sha_m2", 0, "u_0", "M0", ts_2024_e, "text", "跨年前 boundary", "hb0", "{}"),
            (acc_id, "qq", conv_id, "b1", "stable", batch_id, "sha_m2", 1, "u_0", "M0", ts_2026_s, "text", "跨年后 boundary", "hb1", "{}"),
        ]
        for i in range(33_500):
            rows.append(
                (acc_id, "qq", conv_id, f"m_{i}", "stable", batch_id, "sha_m2", i + 2, f"u_{i % 6}", f"User{i % 6}", ts_2025_s + i * 800, "text", f"2025大群导出测试 {i}", f"h_{i}", "{}")
            )
        conn.executemany(
            "INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, sender_name_snapshot, timestamp_ms, msg_type, content_text, content_hash, raw_payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        mid1 = conn.execute("SELECT id FROM messages WHERE external_msg_id = 'm_10'").fetchone()[0]
        conn.execute("INSERT INTO message_media (message_id, media_asset_id, resource_index) VALUES (?, ?, 0)", (mid1, asset_id))
        conn.commit()

        # Export all 4 formats for year=2025 with concurrent write hook verifying WAL snapshot consistency on HTML
        def concurrent_insert() -> None:
            c2 = connect_db(db_path)
            try:
                c2.execute(
                    "INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, sender_name_snapshot, timestamp_ms, msg_type, content_text, content_hash, raw_payload_json) VALUES (?, 'qq', ?, 'conc_extra', 'stable', ?, 'sha_m2', 999999, 'u_0', 'M0', ?, 'text', '并发新消息不应混入当前快照', 'h_conc', '{}')",
                    (acc_id, conv_id, batch_id, ts_2025_s + 50_000),
                )
                c2.commit()
            finally:
                c2.close()

        r_html = export_conversation(conn, conv_id, tp / "out_html", fmt="html", media_root=media_root, year=2025, after_report_hook=concurrent_insert)
        r_json = export_conversation(conn, conv_id, tp / "out_json", fmt="json", media_root=media_root, year=2025)
        r_md = export_conversation(conn, conv_id, tp / "out_md", fmt="markdown", media_root=media_root, year=2025)
        r_xlsx = export_conversation(conn, conv_id, tp / "out_xlsx", fmt="excel", media_root=media_root, year=2025)
        conn.close()

        html_check = verify_portable_bundle(tp / "out_html")
        wb = load_workbook(tp / "out_xlsx" / "archive.xlsx", read_only=True)
        xlsx_rows = sum(1 for _ in wb["Messages"].iter_rows())
        wb.close()

        return {
            "html_count": r_html["message_count"],
            "html_snapshot_consistent": r_html["message_count"] == 33_500,
            "html_offline_ok": html_check["ok"],
            "json_count": r_json["message_count"],
            "markdown_count": r_md["message_count"],
            "excel_count": r_xlsx["message_count"],
            "excel_sheet_rows": xlsx_rows,
            "pass": (
                r_html["message_count"] == 33_500
                and html_check["ok"] is True
                and r_json["message_count"] == 33_501
                and r_md["message_count"] == 33_501
                and r_xlsx["message_count"] == 33_501
                and xlsx_rows == 33_502
            ),
        }


def verify_backup_restore_and_server_boot() -> dict[str, Any]:
    """Verify WAL backup + restore to a new directory + booting bundled chat-archive-server.exe on it."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tp = Path(tmp)
        d1 = tp / "data_src"
        d2 = tp / "data_restored"
        bk = tp / "backup_out"

        conn = connect_db(d1 / "archive.db")
        init_db(conn)
        ingest_path(conn, SAMPLES / "wx-dm-part1", media_root=d1 / "media")
        ingest_path(conn, SAMPLES / "qq-dm-part1", media_root=d1 / "media")
        create_sync_job(
            conn,
            {"name": "M2 Restore Job", "job_type": "weflow_dir", "watch_dir": str(tp / "wf"), "config": {"allow_all_chats": True}},
        )
        conn.close()

        bk_res = create_backup(d1 / "archive.db", d1 / "media", bk)
        vb_res = verify_backup(bk)
        rs_res = restore_backup(bk, d2)

        # Boot the compiled PyInstaller chat-archive-server.exe on the restored data_dir!
        proc = subprocess.Popen(
            [str(SERVER_EXE), "--data-dir", str(d2), "--static-dir", str(FRONTEND_DIST), "--port", "0", "--no-scheduler"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            port = 0
            deadline = time.time() + 20.0
            assert proc.stdout is not None
            while time.time() < deadline:
                line = proc.stdout.readline()
                if line.startswith("CHAT_ARCHIVE_READY "):
                    port = int(json.loads(line[len("CHAT_ARCHIVE_READY ") :])["port"])
                    break
            if port == 0:
                raise RuntimeError("Bundled chat-archive-server.exe did not emit CHAT_ARCHIVE_READY")

            tok = (d2 / "token.txt").read_text(encoding="utf-8").strip()
            s1, convs = _http_req(f"http://127.0.0.1:{port}/api/conversations", tok)
            s2, hits = _http_req(f"http://127.0.0.1:{port}/api/search?q=%E7%91%9E%E5%B9%B8", tok)
            s3, rep = _http_req(f"http://127.0.0.1:{port}/api/reports/1", tok)
            s4, jobs = _http_req(f"http://127.0.0.1:{port}/api/jobs", tok)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as html_resp:
                root_status = html_resp.status
        finally:
            proc.terminate()
            proc.wait(timeout=10)

        return {
            "backup_integrity_ok": bk_res["integrity_ok"],
            "verify_ok": vb_res["ok"],
            "restore_ok": rs_res["ok"],
            "restored_messages": rs_res["counts"]["messages"],
            "restored_media_files": rs_res["media_files_restored"],
            "server_http_root": root_status,
            "api_conversations_count": len(convs["items"]),
            "api_search_total": hits["total"],
            "api_report_total": rep["summary"]["total_messages"],
            "api_jobs_count": len(jobs["items"]),
            "pass": (
                bk_res["integrity_ok"]
                and vb_res["ok"]
                and rs_res["ok"]
                and rs_res["counts"]["messages"] == 234
                and root_status == 200
                and s1 == 200 and len(convs["items"]) == 2
                and s2 == 200 and "elapsed_ms" in hits
                and s3 == 200 and rep["summary"]["total_messages"] > 0
                and s4 == 200 and len(jobs["items"]) == 1
            ),
        }


def verify_clean_install_and_upgrade() -> dict[str, Any]:
    """Silent install ChatArchive-Setup-0.2.0.exe -> smoke launch & dual-platform import ->
    upgrade with ChatArchive-Setup-0.2.1.exe -> verify version bump & data preservation -> clean uninstall."""
    if not INSTALLER_020.is_file():
        raise FileNotFoundError(f"Missing installer: {INSTALLER_020}")
    if not INSTALLER_021.is_file():
        raise FileNotFoundError(f"Missing upgrade installer: {INSTALLER_021}")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tp = Path(tmp)
        install_dir = tp / "AppInstall"
        cfg_dir = tp / "Cfg"
        data_dir = tp / "UserData"
        smoke1_json = tp / "smoke1.json"
        smoke2_json = tp / "smoke2.json"

        env = os.environ.copy()
        env["CHAT_ARCHIVE_CONFIG_DIR"] = str(cfg_dir)
        env["CHAT_ARCHIVE_DATA_DIR"] = str(data_dir)

        # 1. Clean silent install v0.2.0
        subprocess.run([str(INSTALLER_020), "/S", f"/D={install_dir}"], check=True, timeout=120)
        app_exe = install_dir / "Chat Archive.exe"
        bundled_srv = install_dir / "resources" / "backend" / "chat-archive-server" / "chat-archive-server.exe"
        uninst_exe = install_dir / "Uninstall Chat Archive.exe"
        if not app_exe.is_file() or not bundled_srv.is_file():
            raise RuntimeError(f"Installed binaries missing in {install_dir}")

        programs_dir = (
            Path(os.environ.get("APPDATA", ""))
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
        )
        start_menu_lnks = list(programs_dir.rglob("*Chat Archive*.lnk")) if programs_dir.is_dir() else []
        start_menu_exists = len(start_menu_lnks) > 0
        print(f"Detected Start Menu shortcuts: {[str(p) for p in start_menu_lnks]}")

        try:
            # 2. Launch installed desktop app v0.2.0 in headless smoke verification
            subprocess.run([str(app_exe), "--smoke-test", str(smoke1_json)], env=env, check=True, timeout=60)
            s1 = json.loads(smoke1_json.read_text(encoding="utf-8"))

            # 3. Populate data_dir using installed backend CLI/modules (WeChat + QQ + sync_job + backup)
            conn = connect_db(data_dir / "archive.db")
            init_db(conn)
            ingest_path(conn, SAMPLES / "wx-dm-part1", media_root=data_dir / "media")
            ingest_path(conn, SAMPLES / "qq-dm-part1", media_root=data_dir / "media")
            create_sync_job(
                conn,
                {"name": "Pre-Upgrade Job", "job_type": "weflow_dir", "watch_dir": str(tp / "w"), "config": {"allow_all_chats": True}},
            )
            conn.close()

            # 4. Silent upgrade to v0.2.1 over same directory
            subprocess.run([str(INSTALLER_021), "/S", f"/D={install_dir}"], check=True, timeout=120)

            # 5. Launch upgraded desktop app v0.2.1 -> verify version=0.2.1 and ALL dual-platform data retained
            subprocess.run([str(app_exe), "--smoke-test", str(smoke2_json)], env=env, check=True, timeout=60)
            s2 = json.loads(smoke2_json.read_text(encoding="utf-8"))
        finally:
            if uninst_exe.is_file():
                subprocess.run([str(uninst_exe), "/S"], check=False, timeout=120)
                # NSIS uninstaller forks an async temp copy to remove the install dir
                time.sleep(2.0)

        return {
            "installer_020_path": str(INSTALLER_020),
            "installer_020_size_mb": round(INSTALLER_020.stat().st_size / (1024 * 1024), 2),
            "installer_020_sha256": _sha256_or_none(INSTALLER_020),
            "start_menu_shortcut_created": start_menu_exists,
            "v020_smoke": s1,
            "v021_upgrade_smoke": s2,
            "pass": (
                start_menu_exists
                and s1.get("ok") is True
                and s1.get("version") == "0.2.0"
                and s2.get("ok") is True
                and s2.get("version") == "0.2.1"
                and s2.get("conversations_count") == 2
                and (s2.get("system_info") or {}).get("counts", {}).get("messages") == 234
                and (s2.get("system_info") or {}).get("counts", {}).get("sync_jobs") == 1
            ),
        }


def main() -> int:
    real_before = _sha256_or_none(REAL_DB)

    large_res = verify_large_33k_snapshot_exports()
    backup_res = verify_backup_restore_and_server_boot()
    install_res = verify_clean_install_and_upgrade()

    real_after = _sha256_or_none(REAL_DB)
    real_untouched = real_before == real_after
    all_pass = large_res["pass"] and backup_res["pass"] and install_res["pass"] and real_untouched

    report = {
        "all_pass": all_pass,
        "real_archive_db_untouched": real_untouched,
        "large_33k_snapshot_exports": large_res,
        "backup_restore_and_server_boot": backup_res,
        "clean_install_and_upgrade": install_res,
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# Milestone 2 Windows 日用桌面版验收报告（脱敏统计版）",
        "",
        f"总结论：**{'PASS' if all_pass else 'FAIL'}** · 真实归档库未修改校验：`{real_untouched}`",
        "",
        "## 1. 可安装 Windows 桌面端（NSIS 安装包 + 独立窗口 + 托盘/启停）",
        f"- 安装包路径：`{install_res['installer_020_path']}`（`{install_res['installer_020_size_mb']} MB`, SHA256: `{install_res['installer_020_sha256']}`）",
        f"- 开始菜单快捷方式创建：`{install_res['start_menu_shortcut_created']}`",
        f"- 全新静默安装 `v0.2.0` 启动自检：`ok={install_res['v020_smoke'].get('ok')}`, `has_bridge={install_res['v020_smoke'].get('has_bridge')}`",
        f"- 覆盖升级 `v0.2.1` 后数据保留：`ok={install_res['v021_upgrade_smoke'].get('ok')}`, 保留会话 `{(install_res['v021_upgrade_smoke'].get('conversations_count'))}` 个 / 消息 `{(install_res['v021_upgrade_smoke'].get('system_info') or {}).get('counts', {}).get('messages')}` 条 / 定时任务 `{(install_res['v021_upgrade_smoke'].get('system_info') or {}).get('counts', {}).get('sync_jobs')}` 个",
        "",
        "## 2. >33,000 条大群整年导出与 WAL 快照一致性",
        f"- HTML 2025（含并发写入注入，33,500 条快照一致）：`count={large_res['html_count']}`, `snapshot_consistent={large_res['html_snapshot_consistent']}`, `offline_ok={large_res['html_offline_ok']}`",
        f"- JSON / Markdown / Excel 2025：`json={large_res['json_count']}`, `markdown={large_res['markdown_count']}`, `excel={large_res['excel_count']}` (`xlsx_rows={large_res['excel_sheet_rows']}`)",
        "",
        "## 3. 一致性备份与新目录恢复启服实测",
        f"- 备份/校验/还原状态：`integrity_ok={backup_res['backup_integrity_ok']}`, `verify_ok={backup_res['verify_ok']}`, `restore_ok={backup_res['restore_ok']}`",
        f"- 还原新目录启动 `chat-archive-server.exe`：首页 HTTP `{backup_res['server_http_root']}`，还原消息 `{backup_res['restored_messages']}` 条、媒体 `{backup_res['restored_media_files']}` 个、会话 `{backup_res['api_conversations_count']}` 个、定时任务 `{backup_res['api_jobs_count']}` 个",
    ]
    OUT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"MILESTONE2 ALL_PASS={all_pass} REAL_DB_UNTOUCHED={real_untouched}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
