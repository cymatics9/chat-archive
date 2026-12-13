"""Stage 1 tests: crash recovery, text/media state decoupling, watermark safety, and DB migration."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

import chat_archive.ingest as ingest_mod
from chat_archive.adapters import parse_export_file
from chat_archive.db import DEFAULT_PROJECT_ROOT, connect_db, init_db
from chat_archive.ingest import ingest_package, ingest_path
from chat_archive.media import count_media_files_on_disk, recover_incomplete_media
from chat_archive.sync_health import get_conversation_sync_health


def _make_synth_weflow_pkg(pkg_dir: Path, include_images: bool = True, create_files: bool = True) -> Path:
    pkg_dir.mkdir(parents=True, exist_ok=True)
    img1_rel = "media/image/2026-01/img1.png"
    img2_rel = "media/image/2026-01/img2.png"
    if create_files:
        for rel, data in [(img1_rel, b"PNG_DATA_ONE"), (img2_rel, b"PNG_DATA_TWO")]:
            p = pkg_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    main_json = pkg_dir / "synth.chatlab.json"
    payload = {
        "chatlab": {"exportedAt": 1796960000, "generator": "alpha-engine", "version": "0.0.2"},
        "meta": {"name": "恢复测试会话", "ownerId": "owner-rec-1", "platform": "weixin", "type": "private"},
        "members": [
            {"accountName": "我", "platformId": "owner-rec-1"},
            {"accountName": "好友A", "platformId": "peer-rec-1"},
        ],
        "messages": [
            {
                "accountName": "好友A",
                "content": "第一条文本消息",
                "platformMessageId": "90001",
                "sender": "peer-rec-1",
                "timestamp": 1767225600,
                "type": 0,
            },
            {
                "accountName": "好友A",
                "content": None,
                "platformMessageId": "90002",
                "sender": "peer-rec-1",
                "timestamp": 1767225660,
                "type": 1,
            },
            {
                "accountName": "我",
                "content": None,
                "platformMessageId": "90003",
                "sender": "owner-rec-1",
                "timestamp": 1767225720,
                "type": 1,
            },
        ],
    }
    main_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    if include_images:
        manifest = {
            "version": 1,
            "include_media": True,
            "total_items": 2,
            "items": [
                {
                    "message_id": "msg-2",
                    "message_index_1based": 2,
                    "resource_index": 0,
                    "media_kind": "image",
                    "status": "included",
                    "relative_path": img1_rel,
                    "size_bytes": 12,
                },
                {
                    "message_id": "msg-3",
                    "message_index_1based": 3,
                    "resource_index": 0,
                    "media_kind": "image",
                    "status": "included",
                    "relative_path": img2_rel,
                    "size_bytes": 12,
                },
            ],
        }
        (pkg_dir / "synth.chatlab.json.media-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
    return main_json


def test_pre_commit_failure_leaves_zero_messages_and_zero_watermark(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "pkg"
    json_path = _make_synth_weflow_pkg(pkg_dir)
    pkg = parse_export_file(json_path)

    db_path = tmp_path / "precommit.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)

    def boom() -> None:
        raise RuntimeError("simulated crash before commit")

    with pytest.raises(RuntimeError, match="simulated crash before commit"):
        ingest_package(conn, pkg, media_root=media_root, pre_commit_hook=boom)

    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM messages_fts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sync_cursors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sync_windows").fetchone()[0] == 0
    conv = conn.execute("SELECT coverage_start_ms, coverage_end_ms, last_success_sync_at FROM conversations").fetchone()
    assert conv["coverage_start_ms"] is None
    assert conv["coverage_end_ms"] is None
    assert conv["last_success_sync_at"] is None
    batch = conn.execute("SELECT status, text_status, media_status, scan_complete, error_message FROM import_batches").fetchone()
    assert batch["status"] == "failed"
    assert batch["text_status"] == "failed"
    assert batch["media_status"] == "failed"
    assert batch["scan_complete"] == 0
    assert "simulated crash before commit" in batch["error_message"]

    # Retry normally -> all 3 messages enter and watermark advances cleanly
    rep = ingest_package(conn, pkg, media_root=media_root)
    assert rep["inserted_count"] == 3
    assert rep["text_status"] == "committed"
    assert rep["media_status"] == "completed"
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM sync_windows WHERE scan_complete = 1").fetchone()[0] == 1
    conn.close()


def test_post_commit_media_crash_and_restart_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg_dir = tmp_path / "pkg"
    _make_synth_weflow_pkg(pkg_dir)

    db_path = tmp_path / "recover.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)

    def crash_media(*args, **kwargs):
        raise RuntimeError("simulated crash during process_pending_media")

    monkeypatch.setattr(ingest_mod, "process_pending_media", crash_media)
    with pytest.raises(RuntimeError, match="simulated crash during process_pending_media"):
        ingest_path(conn, pkg_dir, media_root=media_root)

    # Text transaction committed, watermark written, batch NOT stuck in 'running'
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
    cur = conn.execute("SELECT cursor_upper_bound_ms, sync_status FROM sync_cursors").fetchone()
    assert cur["cursor_upper_bound_ms"] == 1767225720 * 1000
    assert cur["sync_status"] == "ok"

    b = conn.execute(
        "SELECT id, status, text_status, media_status, media_referenced, media_ready, media_pending, media_missing, media_retry_count, media_last_error FROM import_batches"
    ).fetchone()
    assert b["status"] == "success"
    assert b["text_status"] == "committed"
    assert b["media_status"] == "pending"
    assert b["media_referenced"] == 2
    assert b["media_ready"] == 0
    assert b["media_pending"] == 2
    assert b["media_missing"] == 0
    assert b["media_retry_count"] == 1
    assert "simulated crash during process_pending_media" in b["media_last_error"]
    conn.close()

    # Simulate process restart with fresh DB connection and normal media handler
    monkeypatch.undo()
    conn2 = connect_db(db_path)
    init_db(conn2)
    rec = recover_incomplete_media(conn2, media_root=media_root)
    assert rec["recovered_batches"] == 1
    assert rec["batches"][0]["media_status"] == "completed"
    assert rec["batches"][0]["media_ready"] == 2
    assert rec["batches"][0]["media_pending"] == 0
    assert rec["batches"][0]["media_missing"] == 0
    assert conn2.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
    assert count_media_files_on_disk(media_root) == 2
    conn2.close()


def test_post_commit_media_crash_then_repeat_ingest_recovers_without_duplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg_dir = tmp_path / "pkg"
    _make_synth_weflow_pkg(pkg_dir)

    db_path = tmp_path / "repeat_recover.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)

    def crash_media(*args, **kwargs):
        raise RuntimeError("disk hiccup")

    monkeypatch.setattr(ingest_mod, "process_pending_media", crash_media)
    with pytest.raises(RuntimeError, match="disk hiccup"):
        ingest_path(conn, pkg_dir, media_root=media_root)
    monkeypatch.undo()

    # Re-ingest same package directly (without calling recover_incomplete_media manually)
    rep = ingest_path(conn, pkg_dir, media_root=media_root)[0]
    assert rep["is_repeat_package"] is True
    assert rep["inserted_count"] == 0
    assert rep["matched_existing_count"] == 3
    assert rep["media_status"] == "completed"
    assert rep["media_ready"] == 2
    assert rep["media_pending"] == 0

    batches = conn.execute("SELECT id, media_status, media_ready, media_pending FROM import_batches ORDER BY id").fetchall()
    assert len(batches) == 2
    assert all(b["media_status"] == "completed" and b["media_ready"] == 2 and b["media_pending"] == 0 for b in batches)
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
    assert count_media_files_on_disk(media_root) == 2
    conn.close()


def test_missing_media_can_be_retried_after_source_restored(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "pkg"
    _make_synth_weflow_pkg(pkg_dir, create_files=False)

    db_path = tmp_path / "missing_retry.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)

    rep = ingest_path(conn, pkg_dir, media_root=media_root)[0]
    assert rep["text_status"] == "committed"
    assert rep["inserted_count"] == 3
    assert rep["media_status"] == "failed"
    assert rep["media_missing"] == 2
    assert rep["media_ready"] == 0

    # Restore files on disk and run recover_incomplete_media
    for rel, data in [("media/image/2026-01/img1.png", b"PNG1"), ("media/image/2026-01/img2.png", b"PNG2")]:
        p = pkg_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    rec = recover_incomplete_media(conn, media_root=media_root)
    assert rec["recovered_batches"] == 1
    assert rec["batches"][0]["media_status"] == "completed"
    assert rec["batches"][0]["media_ready"] == 2
    assert rec["batches"][0]["media_missing"] == 0
    assert conn.execute("SELECT MIN(retry_count) FROM media_assets").fetchone()[0] >= 1
    conn.close()


def test_partial_scan_does_not_advance_watermark(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "pkg"
    json_path = _make_synth_weflow_pkg(pkg_dir, include_images=False, create_files=False)
    pkg = parse_export_file(json_path)

    db_path = tmp_path / "partial.db"
    conn = connect_db(db_path)
    init_db(conn)

    rep = ingest_package(conn, pkg, media_root=tmp_path / "media", advance_watermark=False)
    assert rep["scan_complete"] is False
    assert conn.execute("SELECT COUNT(*) FROM sync_cursors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sync_windows WHERE scan_complete = 1").fetchone()[0] == 0
    conv = conn.execute("SELECT coverage_end_ms FROM conversations").fetchone()
    assert conv["coverage_end_ms"] is None
    conn.close()


def test_legacy_phase1_db_upgrade_and_stuck_running_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    # Minimal Phase 1 schema (without Stage 1 columns/tables)
    conn.executescript(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            external_uid TEXT NOT NULL,
            nickname TEXT NOT NULL DEFAULT '',
            avatar_path TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            UNIQUE(platform, external_uid)
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            external_chat_id TEXT NOT NULL,
            chat_type TEXT NOT NULL,
            title TEXT NOT NULL,
            member_count INTEGER NOT NULL DEFAULT 0,
            coverage_start_ms INTEGER,
            coverage_end_ms INTEGER,
            last_success_sync_at TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE conversation_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            external_uid TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            remark_name TEXT,
            role TEXT NOT NULL DEFAULT 'member',
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE import_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            conversation_id INTEGER,
            source_type TEXT NOT NULL,
            source_uri TEXT NOT NULL,
            package_sha256 TEXT NOT NULL,
            is_repeat_package INTEGER NOT NULL DEFAULT 0,
            window_start_ms INTEGER,
            window_end_ms INTEGER,
            total_records INTEGER NOT NULL DEFAULT 0,
            inserted_count INTEGER NOT NULL DEFAULT 0,
            matched_existing_count INTEGER NOT NULL DEFAULT 0,
            changed_existing_count INTEGER NOT NULL DEFAULT 0,
            ambiguous_count INTEGER NOT NULL DEFAULT 0,
            media_referenced INTEGER NOT NULL DEFAULT 0,
            media_ready INTEGER NOT NULL DEFAULT 0,
            media_missing INTEGER NOT NULL DEFAULT 0,
            media_orphan_files INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            error_message TEXT,
            report_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            conversation_id INTEGER NOT NULL,
            external_msg_id TEXT,
            id_stability TEXT NOT NULL,
            source_batch_id INTEGER NOT NULL,
            source_package_sha256 TEXT NOT NULL,
            source_record_index INTEGER NOT NULL,
            sender_uid TEXT NOT NULL,
            sender_name_snapshot TEXT NOT NULL DEFAULT '',
            timestamp_ms INTEGER NOT NULL,
            msg_type TEXT NOT NULL,
            content_text TEXT NOT NULL DEFAULT '',
            reply_to_external_id TEXT,
            mentions_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            content_hash TEXT NOT NULL,
            raw_payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE message_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL,
            batch_id INTEGER,
            event_type TEXT NOT NULL,
            event_timestamp_ms INTEGER NOT NULL,
            operator_uid TEXT,
            before_content TEXT,
            after_content TEXT,
            raw_event_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE media_assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sha256 TEXT UNIQUE,
            source_url_or_path TEXT NOT NULL,
            media_type TEXT NOT NULL,
            file_size INTEGER NOT NULL DEFAULT 0,
            local_path TEXT,
            download_status TEXT NOT NULL DEFAULT 'pending',
            retry_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE message_media (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL,
            media_asset_id INTEGER NOT NULL,
            resource_index INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE sync_cursors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            adapter_name TEXT NOT NULL,
            conversation_id INTEGER NOT NULL,
            cursor_upper_bound_ms INTEGER,
            cursor_external_msg_id TEXT,
            last_batch_id INTEGER,
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        INSERT INTO accounts (platform, external_uid, nickname) VALUES ('weixin', 'acc1', 'Me');
        INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, coverage_start_ms, coverage_end_ms)
        VALUES (1, 'weixin', 'peer1', 'private', 'Legacy', 1760000000000, 1760001000000);
        -- Batch 1: normal Phase 1 success
        INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, window_start_ms, window_end_ms, total_records, inserted_count, status)
        VALUES (1, 1, 'weflow_file', 'b1.json', 'sha1', 1760000000000, 1760000500000, 1, 1, 'success');
        -- Batch 2: interrupted post-commit running batch with 1 message already inserted
        INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, window_start_ms, window_end_ms, total_records, inserted_count, media_referenced, status)
        VALUES (1, 1, 'weflow_file', 'b2.json', 'sha2', 1760000500000, 1760001000000, 1, 0, 0, 'running');
        INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, timestamp_ms, msg_type, content_text, content_hash, raw_payload_json)
        VALUES (1, 'weixin', 1, 'm1', 'stable', 1, 'sha1', 0, 'peer1', 1760000000000, 'text', 'hi', 'h1', '{}');
        INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, timestamp_ms, msg_type, content_text, content_hash, raw_payload_json)
        VALUES (1, 'weixin', 1, 'm2', 'stable', 2, 'sha2', 0, 'peer1', 1760001000000, 'text', 'hello', 'h2', '{}');
        INSERT INTO sync_cursors (account_id, adapter_name, conversation_id, cursor_upper_bound_ms, last_batch_id)
        VALUES (1, 'weflow_file', 1, 1760001000000, 2);
        """
    )
    conn.commit()
    conn.close()

    conn2 = connect_db(db_path)
    init_db(conn2)
    b1 = conn2.execute("SELECT status, text_status, media_status FROM import_batches WHERE id = 1").fetchone()
    b2 = conn2.execute("SELECT status, text_status, media_status, inserted_count FROM import_batches WHERE id = 2").fetchone()
    assert b1["status"] == "success" and b1["text_status"] == "committed" and b1["media_status"] == "not_needed"
    assert b2["status"] == "success" and b2["text_status"] == "committed" and b2["media_status"] == "not_needed" and b2["inserted_count"] == 1
    assert conn2.execute("SELECT COUNT(*) FROM sync_windows WHERE scan_complete = 1").fetchone()[0] == 2
    assert conn2.execute("SELECT sync_status FROM sync_cursors WHERE id = 1").fetchone()[0] == "ok"
    conn2.close()


def test_real_archive_copy_upgrades_cleanly_without_touching_original(tmp_path: Path) -> None:
    real_db = DEFAULT_PROJECT_ROOT / "data" / "archive.db"
    if not real_db.is_file():
        pytest.skip("Real archive.db not present")

    before_sha = hashlib.sha256(real_db.read_bytes()).hexdigest()
    copy_db = tmp_path / "archive_copy.db"
    shutil.copy2(real_db, copy_db)

    conn = connect_db(copy_db)
    init_db(conn)
    assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 520
    batches = conn.execute("SELECT text_status, media_status FROM import_batches").fetchall()
    assert len(batches) == 8
    assert all(b["text_status"] == "committed" for b in batches)
    assert conn.execute("SELECT COUNT(*) FROM sync_windows WHERE scan_complete = 1").fetchone()[0] == 8
    conn.close()

    after_sha = hashlib.sha256(real_db.read_bytes()).hexdigest()
    assert before_sha == after_sha


LEGACY_5B30577_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    external_uid TEXT NOT NULL,
    nickname TEXT NOT NULL DEFAULT '',
    avatar_path TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(platform, external_uid)
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    external_chat_id TEXT NOT NULL,
    chat_type TEXT NOT NULL CHECK (chat_type IN ('private', 'group')),
    title TEXT NOT NULL,
    member_count INTEGER NOT NULL DEFAULT 0,
    coverage_start_ms INTEGER,
    coverage_end_ms INTEGER,
    last_success_sync_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(account_id, platform, external_chat_id)
);
CREATE TABLE IF NOT EXISTS conversation_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    external_uid TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    remark_name TEXT,
    role TEXT NOT NULL DEFAULT 'member',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(conversation_id, platform, external_uid)
);
CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('weflow_file', 'qce_file', 'qce_api', 'weflow_api')),
    source_uri TEXT NOT NULL,
    package_sha256 TEXT NOT NULL,
    is_repeat_package INTEGER NOT NULL DEFAULT 0 CHECK (is_repeat_package IN (0, 1)),
    window_start_ms INTEGER,
    window_end_ms INTEGER,
    total_records INTEGER NOT NULL DEFAULT 0,
    inserted_count INTEGER NOT NULL DEFAULT 0,
    matched_existing_count INTEGER NOT NULL DEFAULT 0,
    changed_existing_count INTEGER NOT NULL DEFAULT 0,
    ambiguous_count INTEGER NOT NULL DEFAULT 0,
    media_referenced INTEGER NOT NULL DEFAULT 0,
    media_ready INTEGER NOT NULL DEFAULT 0,
    media_missing INTEGER NOT NULL DEFAULT 0,
    media_orphan_files INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    error_message TEXT,
    report_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_import_batches_sha ON import_batches(package_sha256, status);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    external_msg_id TEXT,
    id_stability TEXT NOT NULL CHECK (id_stability IN ('stable', 'derived', 'fallback')),
    source_batch_id INTEGER NOT NULL REFERENCES import_batches(id),
    source_package_sha256 TEXT NOT NULL,
    source_record_index INTEGER NOT NULL,
    sender_uid TEXT NOT NULL,
    sender_name_snapshot TEXT NOT NULL DEFAULT '',
    timestamp_ms INTEGER NOT NULL,
    msg_type TEXT NOT NULL CHECK (msg_type IN (
        'text', 'image', 'video', 'voice', 'sticker', 'file', 'system', 'link', 'forward', 'other'
    )),
    content_text TEXT NOT NULL DEFAULT '',
    reply_to_external_id TEXT,
    mentions_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'recalled', 'edited')),
    content_hash TEXT NOT NULL,
    raw_payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_stable_id
    ON messages(account_id, conversation_id, external_msg_id)
    WHERE external_msg_id IS NOT NULL AND id_stability IN ('stable', 'derived');
CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_fallback_id
    ON messages(source_package_sha256, source_record_index)
    WHERE id_stability = 'fallback';
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    message_id UNINDEXED,
    conversation_id UNINDEXED,
    segmented_text,
    tokenize = 'unicode61'
);
CREATE TABLE IF NOT EXISTS message_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES import_batches(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('recalled', 'edited')),
    event_timestamp_ms INTEGER NOT NULL,
    operator_uid TEXT,
    before_content TEXT,
    after_content TEXT,
    raw_event_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS media_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT UNIQUE,
    source_url_or_path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    local_path TEXT,
    download_status TEXT NOT NULL DEFAULT 'pending' CHECK (download_status IN ('pending', 'ready', 'failed', 'skipped_by_policy')),
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS message_media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    media_asset_id INTEGER NOT NULL REFERENCES media_assets(id) ON DELETE CASCADE,
    resource_index INTEGER NOT NULL DEFAULT 0,
    UNIQUE(message_id, media_asset_id, resource_index)
);
CREATE TABLE IF NOT EXISTS sync_cursors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    adapter_name TEXT NOT NULL,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    cursor_upper_bound_ms INTEGER,
    cursor_external_msg_id TEXT,
    last_batch_id INTEGER REFERENCES import_batches(id) ON DELETE SET NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(account_id, adapter_name, conversation_id)
);
"""


def test_legacy_5b30577_running_batch_with_pending_media_and_zero_counts_recovers(tmp_path: Path) -> None:
    """Regression 1: 5b30577 running batch had committed text + pending media while legacy media_referenced=0."""
    img1 = tmp_path / "src_media" / "a.png"
    img2 = tmp_path / "src_media" / "b.png"
    img1.parent.mkdir(parents=True, exist_ok=True)
    img1.write_bytes(b"LEGACY_PNG_1")
    img2.write_bytes(b"LEGACY_PNG_2")

    db_path = tmp_path / "legacy_5b30577_r1.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(LEGACY_5B30577_SCHEMA)
    conn.executescript(
        f"""
        INSERT INTO accounts (platform, external_uid, nickname) VALUES ('wechat', 'acc1', 'Me');
        INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, coverage_start_ms, coverage_end_ms)
        VALUES (1, 'wechat', 'peer1', 'private', 'LegacyR1', 1760000000000, 1760000200000);
        INSERT INTO import_batches (
            account_id, conversation_id, source_type, source_uri, package_sha256,
            window_start_ms, window_end_ms, total_records,
            inserted_count, media_referenced, media_ready, media_missing, status
        ) VALUES (
            1, 1, 'weflow_file', 'pkg.json', 'sha_r1',
            1760000000000, 1760000200000, 3,
            0, 0, 0, 0, 'running'
        );
        INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, timestamp_ms, msg_type, content_text, content_hash, raw_payload_json)
        VALUES
            (1, 'wechat', 1, '101', 'stable', 1, 'sha_r1', 0, 'peer1', 1760000000000, 'text', 'hi', 'h1', '{{}}'),
            (1, 'wechat', 1, '102', 'stable', 1, 'sha_r1', 1, 'peer1', 1760000100000, 'image', '[图片]', 'h2', '{{}}'),
            (1, 'wechat', 1, '103', 'stable', 1, 'sha_r1', 2, 'acc1', 1760000200000, 'image', '[图片]', 'h3', '{{}}');
        INSERT INTO media_assets (source_url_or_path, media_type, file_size, download_status)
        VALUES ('{img1.as_posix()}', 'image', 12, 'pending'),
               ('{img2.as_posix()}', 'image', 12, 'pending');
        INSERT INTO message_media (message_id, media_asset_id, resource_index) VALUES (2, 1, 0), (3, 2, 0);
        INSERT INTO sync_cursors (account_id, adapter_name, conversation_id, cursor_upper_bound_ms, last_batch_id)
        VALUES (1, 'weflow_file', 1, 1760000200000, 1);
        """
    )
    conn.commit()
    conn.close()

    conn2 = connect_db(db_path)
    init_db(conn2)
    b = conn2.execute(
        "SELECT status, text_status, media_status, inserted_count, media_referenced, media_pending, media_ready, media_missing FROM import_batches WHERE id = 1"
    ).fetchone()
    assert b["status"] == "success"
    assert b["text_status"] == "committed"
    assert b["inserted_count"] == 3
    assert b["media_referenced"] == 2
    assert b["media_pending"] == 2
    assert b["media_ready"] == 0
    assert b["media_status"] == "pending"  # Must NOT be 'not_needed'!
    assert conn2.execute("SELECT COUNT(*) FROM batch_media_refs WHERE batch_id = 1").fetchone()[0] == 2

    media_root = tmp_path / "media_out"
    rec = recover_incomplete_media(conn2, media_root=media_root)
    assert rec["recovered_batches"] == 1
    b_after = conn2.execute(
        "SELECT media_status, media_ready, media_pending, media_missing FROM import_batches WHERE id = 1"
    ).fetchone()
    assert b_after["media_status"] == "completed"
    assert b_after["media_ready"] == 2
    assert b_after["media_pending"] == 0
    assert b_after["media_missing"] == 0
    assert count_media_files_on_disk(media_root) == 2
    conn2.close()


def test_legacy_5b30577_running_batch_overlap_only_reconciled_by_cursor_evidence(tmp_path: Path) -> None:
    """Regression 2: 5b30577 overlap-only running batch (0 new messages) has sync_cursor watermark evidence."""
    img = tmp_path / "src_media" / "ov.png"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"OVERLAP_PNG")

    db_path = tmp_path / "legacy_5b30577_r2.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(LEGACY_5B30577_SCHEMA)
    conn.executescript(
        f"""
        INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', '100001', 'Me');
        INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, coverage_start_ms, coverage_end_ms)
        VALUES (1, 'qq', 'peer_ov', 'private', 'OverlapR2', 1760000000000, 1760000500000);
        -- Batch 1 inserted 2 messages
        INSERT INTO import_batches (
            account_id, conversation_id, source_type, source_uri, package_sha256,
            window_start_ms, window_end_ms, total_records, inserted_count, status
        ) VALUES (1, 1, 'qce_file', 'p1.json', 'sha_p1', 1760000000000, 1760000300000, 2, 2, 'success');
        INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, timestamp_ms, msg_type, content_text, content_hash, raw_payload_json)
        VALUES
            (1, 'qq', 1, '201', 'stable', 1, 'sha_p1', 0, 'peer_ov', 1760000100000, 'text', 'one', 'h1', '{{}}'),
            (1, 'qq', 1, '202', 'stable', 1, 'sha_p1', 1, 'peer_ov', 1760000250000, 'image', '[图片]', 'h2', '{{}}');
        -- Batch 2 was pure overlap (0 new messages inserted, so messages.source_batch_id has 0 rows for batch 2),
        -- yet text tx committed (sync_cursors points to last_batch_id=2 and window_end=1760000500000) and media is still pending
        INSERT INTO import_batches (
            account_id, conversation_id, source_type, source_uri, package_sha256,
            window_start_ms, window_end_ms, total_records, inserted_count, matched_existing_count, media_referenced, status
        ) VALUES (1, 1, 'qce_file', 'p2.json', 'sha_p2', 1760000200000, 1760000500000, 2, 0, 0, 0, 'running');
        INSERT INTO media_assets (source_url_or_path, media_type, file_size, download_status)
        VALUES ('{img.as_posix()}', 'image', 11, 'pending');
        INSERT INTO message_media (message_id, media_asset_id, resource_index) VALUES (2, 1, 0);
        INSERT INTO sync_cursors (account_id, adapter_name, conversation_id, cursor_upper_bound_ms, last_batch_id)
        VALUES (1, 'qce_file', 1, 1760000500000, 2);
        """
    )
    conn.commit()
    conn.close()

    conn2 = connect_db(db_path)
    init_db(conn2)
    b2 = conn2.execute(
        "SELECT status, text_status, media_status, inserted_count, matched_existing_count, media_referenced, media_pending, report_json FROM import_batches WHERE id = 2"
    ).fetchone()
    assert b2["status"] == "success"  # Must NOT be 'failed'!
    assert b2["text_status"] == "committed"
    assert b2["inserted_count"] == 0
    assert b2["matched_existing_count"] == 2
    assert b2["media_referenced"] >= 1
    assert b2["media_pending"] >= 1
    assert b2["media_status"] == "pending"
    rep = json.loads(b2["report_json"])
    assert "sync_cursor" in rep["reconcile_evidence"]
    assert conn2.execute("SELECT COUNT(*) FROM sync_windows WHERE batch_id = 2 AND scan_complete = 1").fetchone()[0] == 1

    rec = recover_incomplete_media(conn2, media_root=tmp_path / "media_out")
    assert rec["recovered_batches"] >= 1
    assert conn2.execute("SELECT download_status FROM media_assets WHERE id = 1").fetchone()[0] == "ready"
    conn2.close()


def test_legacy_5b30577_running_batch_insufficient_evidence_kept_for_review(tmp_path: Path) -> None:
    """Running batch with 0 messages, 0 events, and no sync_cursor reference is held as needs_review."""
    db_path = tmp_path / "legacy_5b30577_review.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(LEGACY_5B30577_SCHEMA)
    conn.executescript(
        """
        INSERT INTO accounts (platform, external_uid, nickname) VALUES ('wechat', 'acc1', 'Me');
        INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title)
        VALUES (1, 'wechat', 'peer_amb', 'private', 'AmbiguousLegacy');
        INSERT INTO import_batches (
            account_id, conversation_id, source_type, source_uri, package_sha256,
            window_start_ms, window_end_ms, total_records, status
        ) VALUES (1, 1, 'weflow_file', 'unknown.json', 'sha_unk', 1760000000000, 1760000100000, 5, 'running');
        """
    )
    conn.commit()
    conn.close()

    conn2 = connect_db(db_path)
    init_db(conn2)
    b = conn2.execute(
        "SELECT status, text_status, review_state, scan_complete FROM import_batches WHERE id = 1"
    ).fetchone()
    assert b["status"] == "running"
    assert b["text_status"] == "needs_review"
    assert b["review_state"] == "needs_review"
    assert b["scan_complete"] == 0
    assert conn2.execute("SELECT COUNT(*) FROM sync_windows WHERE scan_complete = 1").fetchone()[0] == 0
    assert conn2.execute("SELECT COUNT(*) FROM sync_cursors").fetchone()[0] == 0

    health = get_conversation_sync_health(conn2, 1)
    assert health["sync_status"] == "degraded"
    assert any(w["code"] == "BATCH_NEEDS_REVIEW" for w in health["warnings"])
    conn2.close()


def test_overlapping_package_from_new_path_media_crash_recovery_no_ghost_pending(tmp_path: Path) -> None:
    """Overlapping export staged under a new folder path must not double-count refs or leave ghost pending rows."""
    drop1 = _make_synth_weflow_pkg(tmp_path / "drop_1", include_images=True, create_files=True)
    # Build a second overlapping package from a different folder with 1 extra message + 1 extra image
    drop2_dir = tmp_path / "drop_2"
    shutil.copytree(tmp_path / "drop_1", drop2_dir)
    img3_rel = "media/image/2026-01/img3.png"
    (drop2_dir / img3_rel).write_bytes(b"PNG_DATA_THREE")
    drop2_json = drop2_dir / "synth.chatlab.json"
    p2_payload = json.loads(drop2_json.read_text(encoding="utf-8"))
    p2_payload["messages"].append(
        {
            "accountName": "好友A",
            "content": None,
            "platformMessageId": "90099",
            "sender": "peer-rec-1",
            "timestamp": 1767225900,
            "type": 1,
        }
    )
    drop2_json.write_text(json.dumps(p2_payload, ensure_ascii=False), encoding="utf-8")
    manifest_path = drop2_dir / "synth.chatlab.json.media-manifest.json"
    m2 = json.loads(manifest_path.read_text(encoding="utf-8"))
    m2["total_items"] = 3
    m2["items"].append(
        {
            "message_id": "msg-4",
            "message_index_1based": 4,
            "resource_index": 0,
            "media_kind": "image",
            "status": "included",
            "relative_path": img3_rel,
            "size_bytes": 14,
        }
    )
    manifest_path.write_text(json.dumps(m2, ensure_ascii=False), encoding="utf-8")

    db_path = tmp_path / "overlap_rec.db"
    media_root = tmp_path / "media_out"
    conn = connect_db(db_path)
    init_db(conn)

    # First drop succeeds cleanly (2 images ready)
    pkg1 = parse_export_file(drop1)
    r1 = ingest_package(conn, pkg1, media_root=media_root)
    assert r1["media_referenced"] == 2
    assert r1["media_ready"] == 2

    # Second overlapping drop crashes post-commit during media copy
    pkg2 = parse_export_file(drop2_json)
    orig_proc = ingest_mod.process_pending_media

    def fail_media(*args, **kwargs):
        raise RuntimeError("simulated post-commit media crash")

    ingest_mod.process_pending_media = fail_media
    try:
        with pytest.raises(RuntimeError, match="simulated post-commit media crash"):
            ingest_package(conn, pkg2, media_root=media_root)
    finally:
        ingest_mod.process_pending_media = orig_proc

    b2_mid = conn.execute(
        "SELECT id, text_status, media_status, media_referenced, media_ready, media_pending FROM import_batches ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert b2_mid["text_status"] == "committed"
    assert b2_mid["media_status"] == "pending"
    assert b2_mid["media_referenced"] == 3
    assert b2_mid["media_ready"] == 2  # overlapping already-ready refs reused cleanly
    assert b2_mid["media_pending"] == 1

    rec = recover_incomplete_media(conn, media_root=media_root)
    assert rec["recovered_batches"] == 1
    b2_end = conn.execute(
        "SELECT text_status, media_status, media_referenced, media_ready, media_pending, media_missing FROM import_batches WHERE id = ?",
        (b2_mid["id"],),
    ).fetchone()
    assert b2_end["text_status"] == "committed"
    assert b2_end["media_status"] == "completed"
    assert b2_end["media_referenced"] == 3
    assert b2_end["media_ready"] == 3
    assert b2_end["media_pending"] == 0
    assert b2_end["media_missing"] == 0
    conn.close()
