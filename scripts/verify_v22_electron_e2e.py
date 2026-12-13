#!/usr/bin/env python3
"""Packaged Electron v2.2.0 E2E acceptance + 2.1.0->2.2.0 upgrade + theme persistence + .webm demo."""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))

from chat_archive.db import connect_db, init_db, segment_for_index  # noqa: E402
from chat_archive.time_range import LOCAL_TZ  # noqa: E402

PROJECT_ROOT = Path(r"D:\Geminitest\chat-archive")
INSTALLER_210 = PROJECT_ROOT / "desktop" / "dist" / "ChatArchive-Setup-2.1.0.exe"
INSTALLER_220 = PROJECT_ROOT / "desktop" / "dist" / "ChatArchive-Setup-2.2.0.exe"
REAL_DB = PROJECT_ROOT / "data" / "archive.db"
SCREENSHOT_DIR = PROJECT_ROOT / "docs" / "screenshots"
RECORDING_PATH = PROJECT_ROOT / "docs" / "recordings" / "v2.2.0-desktop-demo.webm"
OUT_JSON = PROJECT_ROOT / "docs" / "v2.2-electron-e2e-acceptance.json"


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_synth_png(label: str = "SYNTHETIC SAMPLE IMAGE") -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", (280, 140), (235, 244, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([14, 14, 266, 126], outline=(37, 99, 235), width=3)
    draw.text((34, 58), label, fill=(30, 58, 138))
    im.save(buf, format="PNG")
    return buf.getvalue()


def _seed_v22_ui_db(data_dir: Path) -> dict[str, int]:
    """Seed 100% synthetic data covering Light/Dark/Compression/Menus/125+ Drawer/Race."""
    db_path = data_dir / "archive.db"
    media_root = data_dir / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    conn = connect_db(db_path)
    init_db(conn)

    img_bytes = _make_synth_png("SYNTHETIC SAMPLE IMAGE")
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    img_rel = f"{img_sha[:2]}/{img_sha}.png"
    img_dest = media_root / img_rel
    img_dest.parent.mkdir(parents=True, exist_ok=True)
    img_dest.write_bytes(img_bytes)

    wx_acc = int(
        conn.execute(
            "INSERT INTO accounts (platform, external_uid, nickname) VALUES ('wechat', 'wxid_owner_synth', '我')"
        ).lastrowid
    )
    qq_acc = int(
        conn.execute(
            "INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', '10000001', '我')"
        ).lastrowid
    )

    c1 = int(
        conn.execute(
            """
            INSERT INTO conversations (
                account_id, platform, external_chat_id, chat_type, title,
                contact_remark, contact_nickname, peer_uin, title_source,
                member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at
            )
            VALUES (?, 'wechat', 'wxid_linxi_001', 'private', '林溪', '林溪', '林同学', '', 'remark', 2, ?, ?, '2025-12-20T09:00:00Z')
            """,
            (
                wx_acc,
                int(datetime.datetime(2024, 3, 10, 9, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                int(datetime.datetime(2025, 12, 20, 21, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
            ),
        ).lastrowid
    )
    c2 = int(
        conn.execute(
            """
            INSERT INTO conversations (
                account_id, platform, external_chat_id, chat_type, title,
                contact_remark, contact_nickname, peer_uin, title_source,
                member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at
            )
            VALUES (?, 'qq', 'u_chenxu_002', 'private', '陈序', '', '陈序', '55667788', 'nickname', 2, ?, ?, '2025-12-19T18:00:00Z')
            """,
            (
                qq_acc,
                int(datetime.datetime(2025, 1, 5, 10, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                int(datetime.datetime(2025, 12, 19, 18, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
            ),
        ).lastrowid
    )
    c3 = int(
        conn.execute(
            """
            INSERT INTO conversations (
                account_id, platform, external_chat_id, chat_type, title,
                contact_remark, contact_nickname, peer_uin, title_source,
                member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at
            )
            VALUES (?, 'wechat', '100001@chatroom', 'group', '周末徒步小队', '', '周末徒步小队', '', 'title', 8, ?, ?, '2025-12-18T20:00:00Z')
            """,
            (
                wx_acc,
                int(datetime.datetime(2024, 5, 1, 8, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                int(datetime.datetime(2025, 12, 18, 20, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
            ),
        ).lastrowid
    )

    b_wx = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'weflow_file', 'synth://wx', 'sha_wx', 'success', 'committed', 'completed')",
            (wx_acc, c1),
        ).lastrowid
    )
    b_qq = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'qq_direct', 'synth://qq', 'sha_qq', 'success', 'committed', 'partial_failed')",
            (qq_acc, c2),
        ).lastrowid
    )

    ready_asset = int(
        conn.execute(
            "INSERT INTO media_assets (sha256, source_url_or_path, media_type, file_size, local_path, download_status) VALUES (?, 'synth://img1', 'image', ?, ?, 'ready')",
            (img_sha, len(img_bytes), img_rel),
        ).lastrowid
    )
    missing_asset = int(
        conn.execute(
            "INSERT INTO media_assets (source_url_or_path, media_type, file_size, download_status, last_error) VALUES ('qq://10000001/uncached/0/img', 'image', 0, 'failed', 'QQ_LOCAL_MEDIA_NOT_CACHED')"
        ).lastrowid
    )

    def _add_msg(
        acc: int,
        plat: str,
        cid: int,
        batch: int,
        idx: int,
        sender_uid: str,
        sender_name: str,
        ts_ms: int,
        mtype: str,
        text: str,
        is_self: bool,
        asset_id: int | None = None,
    ) -> None:
        raw = json.dumps({"is_self": is_self, "synthetic": True}, ensure_ascii=False)
        mid = int(
            conn.execute(
                """
                INSERT INTO messages (
                    account_id, platform, conversation_id, external_msg_id, id_stability,
                    source_batch_id, source_package_sha256, source_record_index,
                    sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                    content_text, status, content_hash, raw_payload_json
                )
                VALUES (?, ?, ?, ?, 'stable', ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    acc,
                    plat,
                    cid,
                    f"synth-{cid}-{idx}",
                    batch,
                    f"sha-{cid}",
                    idx,
                    sender_uid,
                    sender_name,
                    ts_ms,
                    mtype,
                    text,
                    hashlib.sha256(f"{cid}-{idx}-{text}".encode()).hexdigest(),
                    raw,
                ),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO messages_fts (message_id, conversation_id, segmented_text) VALUES (?, ?, ?)",
            (mid, cid, segment_for_index(text)),
        )
        if asset_id is not None:
            conn.execute(
                "INSERT INTO message_media (message_id, media_asset_id, resource_index) VALUES (?, ?, 0)",
                (mid, asset_id),
            )

    idx_c1 = 1
    # Row 0 (timestamp_ms=0 -> 时间未知)
    _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_linxi_001", "林溪", 0, "text", "这是一条缺少原始时间戳的历史同步消息", False)
    idx_c1 += 1
    # Row 1 (2024-03-10 09:15:00) -> used for copy & jump-day check
    _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_owner_synth", "我", int(datetime.datetime(2024, 3, 10, 9, 15, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "今年准备把周末徒步路线整理一遍。", True)
    idx_c1 += 1
    # Consecutive same-author bursts within 30s -> triggers data-compressed="true"
    _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_owner_synth", "我", int(datetime.datetime(2024, 3, 10, 9, 15, 25, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "我先把去年走过的三条轻装路线列个目录，等会儿发你图。", True)
    idx_c1 += 1
    _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_owner_synth", "我", int(datetime.datetime(2024, 3, 10, 9, 15, 50, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "周末如果天气好可以直接去青城后山那一圈。", True)
    idx_c1 += 1
    # Peer consecutive burst with synthetic PNG image
    _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_linxi_001", "林溪", int(datetime.datetime(2024, 3, 10, 9, 18, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "好呀，我刚好整理了半天的补给站标注图。", False)
    idx_c1 += 1
    _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_linxi_001", "林溪", int(datetime.datetime(2024, 3, 10, 9, 18, 20, tzinfo=LOCAL_TZ).timestamp() * 1000), "image", "[图片] 路线草图先发给你参考", False, asset_id=ready_asset)
    idx_c1 += 1
    _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_linxi_001", "林溪", int(datetime.datetime(2024, 3, 10, 9, 18, 45, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "中间蓝色框里标出来的那段缓坡很适合热身。", False)
    idx_c1 += 1

    # 2025-06-15 is Sunday (weekday == 6), 20:00..20:31 -> exactly 125 msgs for heatmap drawer 125+ test
    base_june = datetime.datetime(2025, 6, 15, 20, 0, tzinfo=LOCAL_TZ)
    for j in range(125):
        ts = int((base_june + datetime.timedelta(seconds=j * 15)).timestamp() * 1000)
        is_me = j % 2 == 0
        _add_msg(
            wx_acc,
            "wechat",
            c1,
            b_wx,
            idx_c1,
            "wxid_owner_synth" if is_me else "wxid_linxi_001",
            "我" if is_me else "林溪",
            ts,
            "text",
            f"合成验证对话片段 #{j + 1:03d}：路线装备清单与天气复盘",
            is_me,
        )
        idx_c1 += 1

    for m_off in range(2, 11):
        ts = int(datetime.datetime(2025, m_off, 12, 19, 30, tzinfo=LOCAL_TZ).timestamp() * 1000)
        _add_msg(wx_acc, "wechat", c1, b_wx, idx_c1, "wxid_linxi_001", "林溪", ts, "text", f"2025年{m_off}月按月活跃测试记录", False)
        idx_c1 += 1

    _add_msg(qq_acc, "qq", c2, b_qq, 1, "10000001", "我", int(datetime.datetime(2025, 7, 1, 10, 0, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "QQ 这边的原图附件缓存校验一下", True)
    _add_msg(qq_acc, "qq", c2, b_qq, 2, "u_chenxu_002", "陈序", int(datetime.datetime(2025, 7, 1, 10, 2, tzinfo=LOCAL_TZ).timestamp() * 1000), "image", "[图片]", False, asset_id=missing_asset)

    _add_msg(wx_acc, "wechat", c3, b_wx, 1, "wxid_owner_synth", "我", int(datetime.datetime(2025, 8, 2, 8, 30, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "周六早上八点集合出发", True)
    _add_msg(wx_acc, "wechat", c3, b_wx, 2, "wxid_chenyuan", "陈远", int(datetime.datetime(2025, 8, 2, 8, 31, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "收到，已带好登山杖", False)

    person_id = int(
        conn.execute(
            "INSERT INTO persons (display_name, notes) VALUES ('林溪与陈序合集', 'Synthetic E2E Person')"
        ).lastrowid
    )
    conn.execute(
        "INSERT INTO person_identities (person_id, platform, external_uid) VALUES (?, 'wechat', 'wxid_linxi_001')",
        (person_id,),
    )
    conn.execute(
        "INSERT INTO person_identities (person_id, platform, external_uid) VALUES (?, 'qq', 'u_chenxu_002')",
        (person_id,),
    )
    conn.commit()
    conn.close()
    return {"slow_conv_id": c1, "mid_conv_id": c2, "fast_conv_id": c3}


def main() -> int:
    if not INSTALLER_220.is_file():
        raise FileNotFoundError(f"Missing v2.2.0 installer: {INSTALLER_220}")

    real_before = _sha256(REAL_DB)
    report: dict[str, Any] = {
        "installer_220": str(INSTALLER_220),
        "installer_220_sha256": _sha256(INSTALLER_220),
        "installer_210_present": INSTALLER_210.is_file(),
    }

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tp = Path(tmp)

        # Phase A: Real v2.1.0 -> v2.2.0 Upgrade Retention
        if INSTALLER_210.is_file():
            upg_install = tp / "upg_app"
            upg_data = tp / "upg_data"
            upg_cfg = tp / "upg_cfg"
            upg_data.mkdir(parents=True, exist_ok=True)
            env_upg = os.environ.copy()
            env_upg["CHAT_ARCHIVE_DATA_DIR"] = str(upg_data)
            env_upg["CHAT_ARCHIVE_CONFIG_DIR"] = str(upg_cfg)
            subprocess.run([str(INSTALLER_210), "/S", f"/D={upg_install}"], check=True, timeout=120)
            app_upg_exe = upg_install / "Chat Archive.exe"
            uninst_upg = upg_install / "Uninstall Chat Archive.exe"
            try:
                _seed_v22_ui_db(upg_data)
                smoke_210 = tp / "smoke_210.json"
                subprocess.run([str(app_upg_exe), "--smoke-test", str(smoke_210)], env=env_upg, check=True, timeout=60)
                s210 = json.loads(smoke_210.read_text(encoding="utf-8"))
                assert s210.get("ok") is True and s210.get("version") == "2.1.0"

                subprocess.run([str(INSTALLER_220), "/S", f"/D={upg_install}"], check=True, timeout=120)
                smoke_220 = tp / "smoke_220.json"
                subprocess.run([str(app_upg_exe), "--smoke-test", str(smoke_220)], env=env_upg, check=True, timeout=60)
                s220 = json.loads(smoke_220.read_text(encoding="utf-8"))
                report["upgrade_210_to_220"] = {
                    "ok": (
                        s220.get("ok") is True
                        and s220.get("version") == "2.2.0"
                        and (s220.get("system_info") or {}).get("version") == "2.2.0"
                        and int(s220.get("conversations_count") or 0) == 3
                    ),
                    "version_after": s220.get("version"),
                    "conversations_count": s220.get("conversations_count"),
                }
                assert report["upgrade_210_to_220"]["ok"], f"Upgrade 2.1.0->2.2.0 failed: {s220}"
            finally:
                if uninst_upg.is_file():
                    subprocess.run([str(uninst_upg), "/S"], check=False, timeout=90)
                    time.sleep(1.5)

        # Phase B, C, D: Clean install v2.2.0
        clean_install = tp / "clean_app"
        empty_data = tp / "empty_data"
        ui_data = tp / "ui_data"
        ui_cfg = tp / "ui_cfg"
        empty_data.mkdir(parents=True, exist_ok=True)
        ui_data.mkdir(parents=True, exist_ok=True)
        ui_cfg.mkdir(parents=True, exist_ok=True)

        subprocess.run([str(INSTALLER_220), "/S", f"/D={clean_install}"], check=True, timeout=120)
        app_exe = clean_install / "Chat Archive.exe"
        uninst_clean = clean_install / "Uninstall Chat Archive.exe"
        try:
            # Phase B: Empty-DB Onboarding Smoke
            empty_smoke_json = tp / "empty_smoke.json"
            env_empty = os.environ.copy()
            env_empty["CHAT_ARCHIVE_DATA_DIR"] = str(empty_data)
            env_empty["CHAT_ARCHIVE_CONFIG_DIR"] = str(tp / "empty_cfg")
            subprocess.run([str(app_exe), "--smoke-test", str(empty_smoke_json)], env=env_empty, check=True, timeout=60)
            empty_res = json.loads(empty_smoke_json.read_text(encoding="utf-8"))
            report["empty_db_onboarding_smoke"] = {
                "ok": (
                    empty_res.get("ok") is True
                    and empty_res.get("version") == "2.2.0"
                    and empty_res.get("conversations_count") == 0
                    and empty_res.get("dom_has_onboarding") is True
                    and len(empty_res.get("console_errors") or []) == 0
                ),
                "raw": empty_res,
            }
            assert report["empty_db_onboarding_smoke"]["ok"], f"Empty smoke failed: {empty_res}"

            # Phase C: Full v2.2.0 Interactive UI + Recording (ends in Dark theme!)
            ids = _seed_v22_ui_db(ui_data)
            ui_out_json = tp / "ui_verify_out.json"
            ui_spec_json = tp / "ui_verify_spec.json"
            SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
            RECORDING_PATH.parent.mkdir(parents=True, exist_ok=True)
            spec_payload = {
                "mode": "full_v22",
                "slowConvId": ids["slow_conv_id"],
                "midConvId": ids["mid_conv_id"],
                "fastConvId": ids["fast_conv_id"],
                "captureDir": str(SCREENSHOT_DIR),
                "recordDemoPath": str(RECORDING_PATH),
                "outJson": str(ui_out_json),
            }
            ui_spec_json.write_text(json.dumps(spec_payload, ensure_ascii=False, indent=2), encoding="utf-8")

            env_ui = os.environ.copy()
            env_ui["CHAT_ARCHIVE_DATA_DIR"] = str(ui_data)
            env_ui["CHAT_ARCHIVE_CONFIG_DIR"] = str(ui_cfg)
            cp_ui = subprocess.run([str(app_exe), "--ui-verify", str(ui_spec_json)], env=env_ui, check=False, timeout=180)
            ui_res = (
                json.loads(ui_out_json.read_text(encoding="utf-8"))
                if ui_out_json.is_file()
                else {"ok": False, "error": f"No outJson written (exit {cp_ui.returncode})"}
            )
            if not (ui_res.get("ok") is True and cp_ui.returncode == 0):
                report["interactive_ui_verify"] = ui_res
                OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
                OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                raise AssertionError(
                    f"UI verify failed (rc={cp_ui.returncode}): {json.dumps(ui_res, ensure_ascii=False, indent=2)}"
                )
            report["interactive_ui_verify"] = ui_res

            # Verify exported JSON for cidMid (陈序) actually landed in exports/
            exports_root = ui_data / "exports"
            exported_json_files = list(exports_root.rglob("*.json")) if exports_root.is_dir() else []
            report["context_export_file_count"] = len(exported_json_files)
            assert len(exported_json_files) >= 1, "Context menu export JSON file missing on disk"

            # Phase D: Cold-Restart Theme Persistence (Dark preserved across restart, then Light persisted!)
            t_dark_spec = tp / "theme_dark_spec.json"
            t_dark_out = tp / "theme_dark_out.json"
            t_dark_spec.write_text(
                json.dumps({"mode": "theme_check", "clickTheme": "light", "outJson": str(t_dark_out)}),
                encoding="utf-8",
            )
            # First read current persisted config BEFORE click (or check mainConfigTheme === "dark")!
            # Wait: check pure cold restart FIRST without click, then set light, then pure cold restart again!
            t_dark_only_spec = tp / "theme_dark_only_spec.json"
            t_dark_only_out = tp / "theme_dark_only_out.json"
            t_dark_only_spec.write_text(json.dumps({"mode": "theme_check", "outJson": str(t_dark_only_out)}), encoding="utf-8")
            subprocess.run([str(app_exe), "--ui-verify", str(t_dark_only_spec)], env=env_ui, check=True, timeout=60)
            dark_restart = json.loads(t_dark_only_out.read_text(encoding="utf-8"))["checks"]["theme_check"]
            assert dark_restart["mainConfigTheme"] == "dark" and dark_restart["hasDarkClass"] is True, f"Dark theme not persisted: {dark_restart}"

            # Now click Light theme via UI and restart to verify Light persists!
            t_set_light_spec = tp / "theme_set_light_spec.json"
            t_set_light_out = tp / "theme_set_light_out.json"
            t_set_light_spec.write_text(json.dumps({"mode": "theme_check", "clickTheme": "light", "outJson": str(t_set_light_out)}), encoding="utf-8")
            subprocess.run([str(app_exe), "--ui-verify", str(t_set_light_spec)], env=env_ui, check=True, timeout=60)

            t_light_only_spec = tp / "theme_light_only_spec.json"
            t_light_only_out = tp / "theme_light_only_out.json"
            t_light_only_spec.write_text(json.dumps({"mode": "theme_check", "outJson": str(t_light_only_out)}), encoding="utf-8")
            subprocess.run([str(app_exe), "--ui-verify", str(t_light_only_spec)], env=env_ui, check=True, timeout=60)
            light_restart = json.loads(t_light_only_out.read_text(encoding="utf-8"))["checks"]["theme_check"]
            assert light_restart["mainConfigTheme"] == "light" and light_restart["hasDarkClass"] is False, f"Light theme not persisted: {light_restart}"

            report["theme_restart_persistence"] = {
                "ok": True,
                "dark_restart": dark_restart,
                "light_restart": light_restart,
            }
            report["screenshots"] = [
                str(SCREENSHOT_DIR / "v2.2.0-messages-light.png"),
                str(SCREENSHOT_DIR / "v2.2.0-messages-dark.png"),
                str(SCREENSHOT_DIR / "v2.2.0-report-light.png"),
                str(SCREENSHOT_DIR / "v2.2.0-report-dark.png"),
                str(SCREENSHOT_DIR / "v2.2.0-context-submenu.png"),
                str(SCREENSHOT_DIR / "v2.2.0-narrow-960.png"),
            ]
            report["demo_recording_path"] = str(RECORDING_PATH)
        finally:
            if uninst_clean.is_file():
                subprocess.run([str(uninst_clean), "/S"], check=False, timeout=90)
                time.sleep(1.5)

    real_after = _sha256(REAL_DB)
    report["real_archive_db_untouched"] = real_before == real_after
    report["ALL_PASS"] = bool(
        report.get("real_archive_db_untouched")
        and report.get("empty_db_onboarding_smoke", {}).get("ok")
        and report.get("interactive_ui_verify", {}).get("ok")
        and report.get("theme_restart_persistence", {}).get("ok")
        and (not INSTALLER_210.is_file() or report.get("upgrade_210_to_220", {}).get("ok"))
    )

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"V22_ELECTRON_E2E ALL_PASS={report['ALL_PASS']} REAL_DB_UNTOUCHED={report['real_archive_db_untouched']}")
    return 0 if report["ALL_PASS"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
