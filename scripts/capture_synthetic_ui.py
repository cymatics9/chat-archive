#!/usr/bin/env python3
"""Capture redacted synthetic-data screenshots of the packaged/built UI via Electron.

Usage:
  python scripts/capture_synthetic_ui.py --out-prefix v2.0.0-before --mode before
  python scripts/capture_synthetic_ui.py --out-prefix v2.1.0-after --mode after
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))

from chat_archive.db import connect_db, init_db, segment_for_index  # noqa: E402
from chat_archive.time_range import LOCAL_TZ  # noqa: E402

PROJECT_ROOT = Path(r"D:\Geminitest\chat-archive")
DEFAULT_BACKEND_EXE = PROJECT_ROOT / "dist-backend" / "chat-archive-server" / "chat-archive-server.exe"
DEFAULT_STATIC_DIR = PROJECT_ROOT / "frontend" / "dist"
DEFAULT_ELECTRON_EXE = PROJECT_ROOT / "desktop" / "node_modules" / "electron" / "dist" / "electron.exe"
OUT_DIR = PROJECT_ROOT / "docs" / "screenshots"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(base_url: str, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=2.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def _seed_synthetic_db(data_dir: Path) -> None:
    db_path = data_dir / "archive.db"
    media_root = data_dir / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    conn = connect_db(db_path)
    init_db(conn)

    # Create synthetic PNG sample
    img_buf = io.BytesIO()
    im = Image.new("RGB", (260, 140), (232, 244, 252))
    draw = ImageDraw.Draw(im)
    draw.rectangle([16, 16, 244, 124], outline=(37, 99, 235), width=3)
    draw.text((34, 58), "SYNTHETIC SAMPLE IMAGE", fill=(30, 58, 138))
    im.save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    img_rel = f"{img_sha[:2]}/{img_sha}.png"
    img_dest = media_root / img_rel
    img_dest.parent.mkdir(parents=True, exist_ok=True)
    img_dest.write_bytes(img_bytes)

    wx_acc = int(
        conn.execute(
            "INSERT INTO accounts (platform, external_uid, nickname) VALUES ('wechat', 'wxid_owner_synth', '林溪')"
        ).lastrowid
    )
    qq_acc = int(
        conn.execute(
            "INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', '10000001', '林溪')"
        ).lastrowid
    )

    c_wx_dm = int(
        conn.execute(
            """
            INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at)
            VALUES (?, 'wechat', 'wxid_linxi_001', 'private', '林溪', 2, ?, ?, '2025-12-20T09:00:00Z')
            """,
            (
                wx_acc,
                int(datetime.datetime(2024, 3, 10, 9, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                int(datetime.datetime(2025, 12, 20, 21, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
            ),
        ).lastrowid
    )
    c_qq_dm = int(
        conn.execute(
            """
            INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at)
            VALUES (?, 'qq', 'u_qq_linxi_002', 'private', '林溪 (QQ)', 2, ?, ?, '2025-12-19T18:00:00Z')
            """,
            (
                qq_acc,
                int(datetime.datetime(2025, 1, 5, 10, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                int(datetime.datetime(2025, 12, 19, 18, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
            ),
        ).lastrowid
    )
    c_wx_grp = int(
        conn.execute(
            """
            INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at)
            VALUES (?, 'wechat', '100001@chatroom', 'group', '周末徒步小队', 8, ?, ?, '2025-12-18T20:00:00Z')
            """,
            (
                wx_acc,
                int(datetime.datetime(2024, 5, 1, 8, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                int(datetime.datetime(2025, 12, 18, 20, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
            ),
        ).lastrowid
    )
    c_qq_grp = int(
        conn.execute(
            """
            INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at)
            VALUES (?, 'qq', '900000123', 'group', '技术讨论群', 12, ?, ?, '2025-12-17T22:00:00Z')
            """,
            (
                qq_acc,
                int(datetime.datetime(2025, 2, 1, 14, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                int(datetime.datetime(2025, 12, 17, 22, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
            ),
        ).lastrowid
    )

    b_wx = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'weflow_file', 'synth://wx', 'sha_wx', 'success', 'committed', 'completed')",
            (wx_acc, c_wx_dm),
        ).lastrowid
    )
    b_qq = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'qq_direct', 'synth://qq', 'sha_qq', 'success', 'committed', 'partial_failed')",
            (qq_acc, c_qq_dm),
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

    # Populate 2024 + 2025 synthetic messages including 125 messages on 2025-06-15 and 1 zero-timestamp msg
    idx_counter = 1
    _add_msg(wx_acc, "wechat", c_wx_dm, b_wx, idx_counter, "wxid_owner_synth", "我", int(datetime.datetime(2024, 3, 10, 9, 15, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "今年准备把周末徒步路线整理一遍。", True)
    idx_counter += 1
    _add_msg(wx_acc, "wechat", c_wx_dm, b_wx, idx_counter, "wxid_linxi_001", "林溪", int(datetime.datetime(2024, 3, 10, 9, 18, tzinfo=LOCAL_TZ).timestamp() * 1000), "image", "[图片] 路线草图先发给你参考", False, asset_id=ready_asset)
    idx_counter += 1
    _add_msg(wx_acc, "wechat", c_wx_dm, b_wx, idx_counter, "wxid_linxi_001", "林溪", 0, "text", "这是一条缺少原始时间戳的历史同步消息", False)
    idx_counter += 1

    base_june = datetime.datetime(2025, 6, 15, 20, 0, tzinfo=LOCAL_TZ)
    for j in range(125):
        ts = int((base_june + datetime.timedelta(seconds=j * 15)).timestamp() * 1000)
        is_me = j % 2 == 0
        _add_msg(
            wx_acc,
            "wechat",
            c_wx_dm,
            b_wx,
            idx_counter,
            "wxid_owner_synth" if is_me else "wxid_linxi_001",
            "我" if is_me else "林溪",
            ts,
            "text",
            f"合成验证对话片段 #{j + 1:03d}：路线装备清单与天气复盘",
            is_me,
        )
        idx_counter += 1

    for d_off in range(1, 10):
        ts = int((datetime.datetime(2025, d_off + 1, 12, 19, 30, tzinfo=LOCAL_TZ)).timestamp() * 1000)
        _add_msg(wx_acc, "wechat", c_wx_dm, b_wx, idx_counter, "wxid_linxi_001", "林溪", ts, "text", f"2025年{d_off + 1}月按月活跃测试记录", False)
        idx_counter += 1

    _add_msg(qq_acc, "qq", c_qq_dm, b_qq, 1, "10000001", "我", int(datetime.datetime(2025, 7, 1, 10, 0, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "QQ 这边的原图附件缓存校验一下", True)
    _add_msg(qq_acc, "qq", c_qq_dm, b_qq, 2, "u_qq_linxi_002", "林溪 (QQ)", int(datetime.datetime(2025, 7, 1, 10, 2, tzinfo=LOCAL_TZ).timestamp() * 1000), "image", "[图片]", False, asset_id=missing_asset)

    _add_msg(wx_acc, "wechat", c_wx_grp, b_wx, 1, "wxid_owner_synth", "我", int(datetime.datetime(2025, 8, 2, 8, 30, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "周六早上八点集合出发", True)
    _add_msg(wx_acc, "wechat", c_wx_grp, b_wx, 2, "wxid_chen_003", "陈远", int(datetime.datetime(2025, 8, 2, 8, 31, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "收到，已带好登山杖", False)

    _add_msg(qq_acc, "qq", c_qq_grp, b_qq, 1, "u_qq_zhou", "周铭", int(datetime.datetime(2025, 9, 10, 21, 0, tzinfo=LOCAL_TZ).timestamp() * 1000), "text", "本地 SQLite WAL 快照导出测试全部通过", False)

    conn.commit()
    conn.close()


def _capture_with_electron(
    electron_exe: Path,
    base_url: str,
    token: str,
    out_prefix: str,
    mode: str,
    user_data_dir: Path,
    script_path: Path,
) -> list[Path]:
    msg_png = OUT_DIR / f"{out_prefix}-messages.png"
    rep_png = OUT_DIR / f"{out_prefix}-report.png"
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    err_file = script_path.with_suffix(".err.txt")
    capture_js = f"""
const {{ app, BrowserWindow }} = require("electron");
const fs = require("fs");
app.setPath("userData", {json.dumps(str(user_data_dir))});
app.whenReady().then(async () => {{
  try {{
    const win = new BrowserWindow({{
      width: 1280,
      height: 820,
      show: true,
      x: -2400,
      y: 0,
      webPreferences: {{ contextIsolation: true, nodeIntegration: false, backgroundThrottling: false }}
    }});
    await win.loadURL({json.dumps(base_url + "/")});
    await win.webContents.executeJavaScript(`(() => {{ localStorage.setItem("chat_archive_bearer_token", {json.dumps(token)}); }})();`);
    await win.loadURL({json.dumps(base_url + "/?auth=1")});
    for (let i = 0; i < 40; i += 1) {{
      await new Promise((r) => setTimeout(r, 250));
      const ready = await win.webContents.executeJavaScript("(() => document.body.innerText.includes('林溪'))()");
      if (ready) break;
    }}
    await win.webContents.executeJavaScript(`(() => {{
      const btns = Array.from(document.querySelectorAll('button'));
      const convBtn = btns.find(b => b.innerText.includes('林溪'));
      if (convBtn) convBtn.click();
    }})();`);
    await new Promise((r) => setTimeout(r, 1000));
    const imgMsg = await win.webContents.capturePage();
    fs.writeFileSync({json.dumps(str(msg_png))}, imgMsg.toPNG());

    await win.webContents.executeJavaScript(`(() => {{
      const btns = Array.from(document.querySelectorAll('button'));
      const repBtn = btns.find(b => b.innerText.includes('报告'));
      if (repBtn) repBtn.click();
    }})();`);
    await new Promise((r) => setTimeout(r, 1800));
    const imgRep = await win.webContents.capturePage();
    fs.writeFileSync({json.dumps(str(rep_png))}, imgRep.toPNG());

    app.exit(0);
  }} catch (err) {{
    fs.writeFileSync({json.dumps(str(err_file))}, String((err && err.stack) || err), "utf8");
    app.exit(3);
  }}
}});
setTimeout(() => app.exit(2), 45000);
"""
    script_path.write_text(capture_js, encoding="utf-8")
    cp = subprocess.run([str(electron_exe), str(script_path)], timeout=50, check=False)
    if cp.returncode != 0:
        err_msg = err_file.read_text(encoding="utf-8", errors="replace") if err_file.is_file() else ""
        raise RuntimeError(f"Electron capture failed rc={cp.returncode}: {err_msg}")
    return [msg_png, rep_png]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-prefix", required=True)
    parser.add_argument("--mode", choices=["before", "after"], default="before")
    parser.add_argument("--backend-exe", default=str(DEFAULT_BACKEND_EXE))
    parser.add_argument("--static-dir", default=str(DEFAULT_STATIC_DIR))
    parser.add_argument("--electron-exe", default=str(DEFAULT_ELECTRON_EXE))
    args = parser.parse_args()

    backend_exe = Path(args.backend_exe)
    static_dir = Path(args.static_dir)
    electron_exe = Path(args.electron_exe)
    if not backend_exe.is_file():
        raise FileNotFoundError(f"Missing backend exe: {backend_exe}")
    if not (static_dir / "index.html").is_file():
        raise FileNotFoundError(f"Missing static frontend: {static_dir}")
    if not electron_exe.is_file():
        raise FileNotFoundError(f"Missing electron exe: {electron_exe}")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tp = Path(tmp)
        data_dir = tp / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        _seed_synthetic_db(data_dir)

        port = _free_port()
        base_url = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [
                str(backend_exe),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--data-dir",
                str(data_dir),
                "--static-dir",
                str(static_dir),
                "--no-scheduler",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            assert _wait_health(base_url), "Backend healthcheck timeout"
            token = (data_dir / "token.txt").read_text(encoding="utf-8").strip()
            pngs = _capture_with_electron(
                electron_exe,
                base_url,
                token,
                args.out_prefix,
                args.mode,
                tp / "electron-ud",
                tp / "cap.js",
            )
            for p in pngs:
                sz = p.stat().st_size if p.is_file() else 0
                assert sz > 10_000, f"Screenshot too small ({sz} bytes): {p}"
                print(f"CAPTURED: {p} ({sz} bytes)")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
