#!/usr/bin/env python3
"""Read-only proof of bundled WeChat 4.2.0.53 collector (wechatauto-replica, Apache-2.0).

Strictly isolated:
- Caches decrypted DB copies & keys ONLY inside a TemporaryDirectory (wiped on exit).
- Never prints or writes wxids, contact names, keys, or message content.
- Never modifies data/archive.db or xwechat_files.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import psutil

from wechatauto.db import WeChatDB, auto_detect_db_dir
from wechatauto.media import MediaDownloader, _jpeg_like

REAL_DB = Path(r"D:\Geminitest\chat-archive\data\archive.db")


def _sha256_or_none(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_weixin_process() -> tuple[bool, str | None]:
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            if (proc.info.get("name") or "").lower() == "weixin.exe":
                exe = proc.info.get("exe")
                if exe and Path(exe).is_file():
                    try:
                        import win32api  # type: ignore

                        info = win32api.GetFileVersionInfo(exe, "\\")
                        ms = info["FileVersionMS"]
                        ls = info["FileVersionLS"]
                        ver = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
                        return True, ver
                    except Exception:
                        return True, None
                return True, None
        except Exception:
            continue
    return False, None


def main() -> int:
    real_before = _sha256_or_none(REAL_DB)
    wx_running, wx_ver = _detect_weixin_process()
    db_dir = auto_detect_db_dir()

    result: dict[str, Any] = {
        "weixin_running": wx_running,
        "weixin_version": wx_ver,
        "db_storage_detected": bool(db_dir and os.path.isdir(db_dir)),
        "db_key_extracted": False,
        "decrypted_db_count": 0,
        "image_key_seed_extracted": False,
        "private_chats_count": 0,
        "group_chats_count": 0,
        "sample_private_msg_count": 0,
        "sample_group_msg_count": 0,
        "sample_group_sender_resolved_count": 0,
        "image_dat_found": False,
        "image_dat_decrypted_valid_header": False,
        "real_archive_db_untouched": True,
        "pass": False,
    }

    if not result["db_storage_detected"]:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        workdir = tp / "workdir"
        media_out = tp / "media_out"
        workdir.mkdir(parents=True, exist_ok=True)
        media_out.mkdir(parents=True, exist_ok=True)

        db = WeChatDB(db_dir=db_dir, keys_file=str(workdir / "keys.json"), workdir=str(workdir))
        result["db_key_extracted"] = bool(getattr(db, "_keys", None))
        result["decrypted_db_count"] = len(getattr(db, "_keys", {}) or {})
        result["image_key_seed_extracted"] = getattr(db, "cfg_dword", None) is not None

        chats = db.list_message_chats()
        dm_chats = [
            c
            for c in chats
            if not str(c.get("username", "")).endswith("@chatroom")
            and not str(c.get("username", "")).startswith(("gh_", "newsapp", "fmessage", "floatbottle", "medianote", "qqmail", "qmessage", "weixin"))
            and int(c.get("message_count") or 0) > 0
        ]
        grp_chats = [
            c
            for c in chats
            if str(c.get("username", "")).endswith("@chatroom")
            and int(c.get("message_count") or 0) > 0
        ]
        result["private_chats_count"] = len(dm_chats)
        result["group_chats_count"] = len(grp_chats)

        if dm_chats:
            dm_target = str(dm_chats[0]["username"])
            dm_msgs = db.get_messages(dm_target, limit=30)
            result["sample_private_msg_count"] = len(dm_msgs)

        if grp_chats:
            grp_target = str(grp_chats[0]["username"])
            grp_msgs = db.get_messages(grp_target, limit=30)
            result["sample_group_msg_count"] = len(grp_msgs)
            result["sample_group_sender_resolved_count"] = sum(
                1 for m in grp_msgs if m.get("sender_username") or m.get("sender_id")
            )

        # Find at least one .dat image under db.account_dir/msg/attach and decrypt into temp buffer
        attach_dir = Path(db.account_dir) / "msg" / "attach"
        dat_files = list(attach_dir.rglob("Img/*.dat")) if attach_dir.is_dir() else []
        if not dat_files and attach_dir.is_dir():
            dat_files = list(attach_dir.rglob("*.dat"))
        if dat_files:
            result["image_dat_found"] = True
            md = MediaDownloader(db, save_dir=str(media_out), cfg_dword=db.cfg_dword)
            for candidate in dat_files[:10]:
                try:
                    raw = md.decrypt_image(str(candidate))
                    if raw and _jpeg_like(raw[:16]):
                        result["image_dat_decrypted_valid_header"] = True
                        break
                except Exception:
                    continue

    real_after = _sha256_or_none(REAL_DB)
    result["real_archive_db_untouched"] = real_before == real_after
    result["pass"] = (
        result["weixin_running"]
        and result["db_storage_detected"]
        and result["db_key_extracted"]
        and result["private_chats_count"] > 0
        and result["group_chats_count"] > 0
        and result["sample_private_msg_count"] > 0
        and result["sample_group_msg_count"] > 0
        and result["real_archive_db_untouched"]
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"WECHAT_COLLECTOR_PROOF_PASS={result['pass']}")
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
