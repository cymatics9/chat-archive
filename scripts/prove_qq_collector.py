#!/usr/bin/env python3
"""Proof script for the read-only standalone QQNT collector against live QQ.exe 9.9.38.

Runs in an isolated TemporaryDirectory, prints ZERO PII/keys/chat text,
and verifies data/archive.db SHA256 stays untouched.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from chat_archive.collectors.qq_collector import QQCollectorService, detect_qq_runtime

REAL_DB = Path(r"D:\Geminitest\chat-archive\data\archive.db")
SAMPLES_DIR = Path(r"D:\Geminitest\chat-archive\samples")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    before_sha = sha256_file(REAL_DB) if REAL_DB.is_file() else ""
    rt = detect_qq_runtime()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        svc = QQCollectorService(Path(tmp))
        conn_info = svc.connect()
        priv_sessions = svc.list_sessions(chat_type="private")
        grp_sessions = svc.list_sessions(chat_type="group")

        dm_target = max(priv_sessions, key=lambda x: x["message_count"]) if priv_sessions else None
        grp_target = max(grp_sessions, key=lambda x: x["message_count"]) if grp_sessions else None

        dm_pkg = (
            svc.build_normalized_package(
                dm_target["external_chat_id"],
                "private",
                include_media=True,
                limit=80,
            )
            if dm_target
            else None
        )
        grp_pkg = (
            svc.build_normalized_package(
                grp_target["external_chat_id"],
                "group",
                include_media=True,
                limit=80,
            )
            if grp_target
            else None
        )

        # Verify exact alignment with QCE sample DM & Group
        dm_sample_json = sorted((SAMPLES_DIR / "qq-dm-part1").glob("*.json"))[0]
        dm_sample = json.loads(dm_sample_json.read_text(encoding="utf-8"))
        grp_sample_json = sorted((SAMPLES_DIR / "qq-group-part1").glob("*.json"))[0]
        grp_sample = json.loads(grp_sample_json.read_text(encoding="utf-8"))

        dm_align_pkg = svc.build_normalized_package(
            str(dm_sample["chatInfo"]["peerUid"]),
            "private",
            include_media=False,
        )
        grp_align_pkg = svc.build_normalized_package(
            str(grp_sample["chatInfo"]["peerUid"]),
            "group",
            include_media=False,
        )

        dm_sample_ids = {str(m["id"]) for m in dm_sample["messages"]}
        dm_collected_ids = {m.external_msg_id for m in dm_align_pkg.messages}
        grp_sample_ids = {str(m["id"]) for m in grp_sample["messages"]}
        grp_collected_ids = {m.external_msg_id for m in grp_align_pkg.messages}

        dm_media_refs = [r for m in (dm_pkg.messages if dm_pkg else []) for r in m.media_refs]
        grp_media_refs = [r for m in (grp_pkg.messages if grp_pkg else []) for r in m.media_refs]

    after_sha = sha256_file(REAL_DB) if REAL_DB.is_file() else ""
    report = {
        "qq_running": rt["qq_running"],
        "qq_version": rt["qq_version"],
        "nt_db_detected": rt["nt_db_detected"],
        "connected": conn_info["connected"],
        "self_uin_masked": conn_info["self_uin_masked"],
        "private_chats_count": len(priv_sessions),
        "group_chats_count": len(grp_sessions),
        "sample_dm_msgs_extracted": len(dm_pkg.messages) if dm_pkg else 0,
        "sample_dm_sender_names_resolved": sum(1 for m in dm_pkg.messages if m.sender_name_snapshot) if dm_pkg else 0,
        "sample_dm_media_refs": len(dm_media_refs),
        "sample_dm_media_present": sum(1 for r in dm_media_refs if r.expected_present),
        "sample_grp_msgs_extracted": len(grp_pkg.messages) if grp_pkg else 0,
        "sample_grp_sender_names_resolved": sum(1 for m in grp_pkg.messages if m.sender_name_snapshot) if grp_pkg else 0,
        "sample_grp_media_refs": len(grp_media_refs),
        "sample_grp_media_present": sum(1 for r in grp_media_refs if r.expected_present),
        "qce_dm_sample_id_overlap": f"{len(dm_sample_ids & dm_collected_ids)}/{len(dm_sample_ids)}",
        "qce_grp_sample_id_overlap": f"{len(grp_sample_ids & grp_collected_ids)}/{len(grp_sample_ids)}",
        "real_archive_db_untouched": before_sha == after_sha,
    }
    passed = (
        report["qq_running"]
        and report["connected"]
        and report["private_chats_count"] > 0
        and report["group_chats_count"] > 0
        and report["sample_dm_msgs_extracted"] > 0
        and report["sample_grp_msgs_extracted"] > 0
        and len(dm_sample_ids & dm_collected_ids) == len(dm_sample_ids)
        and len(grp_sample_ids & grp_collected_ids) == len(grp_sample_ids)
        and report["real_archive_db_untouched"]
    )
    report["QQ_COLLECTOR_PROOF_PASS"] = passed
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
