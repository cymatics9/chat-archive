"""Milestone 2 tests: >33k SQLite variable limit, WAL snapshot consistency, multi-format exports, and backup/restore."""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path

import pytest
from openpyxl import load_workbook

from chat_archive.backup import create_backup, restore_backup, verify_backup
from chat_archive.db import DEFAULT_PROJECT_ROOT, connect_db, init_db
from chat_archive.export_formats import export_conversation, export_excel_bundle, export_json_bundle, export_markdown_bundle
from chat_archive.export_html import export_portable_html, verify_portable_bundle
from chat_archive.ingest import ingest_path
from chat_archive.reports import generate_conversation_report
from chat_archive.scheduler import create_sync_job, list_sync_jobs
from chat_archive.search import search_messages
from chat_archive.time_range import LOCAL_TZ

SAMPLES = DEFAULT_PROJECT_ROOT / "samples"


def _seed_large_group_db(db_path: Path, media_root: Path, count_2025: int = 33_500) -> int:
    """Populate a large group conversation (>33k messages) with cross-year boundary items and media."""
    conn = connect_db(db_path)
    init_db(conn)

    cur = conn.execute(
        "INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', 'owner_large', 'Owner')"
    )
    acc_id = int(cur.lastrowid)
    cur = conn.execute(
        """
        INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count)
        VALUES (?, 'qq', 'large_grp_1', 'group', 'LargeGroupTest', 20)
        """,
        (acc_id,),
    )
    conv_id = int(cur.lastrowid)
    cur = conn.execute(
        """
        INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status)
        VALUES (?, ?, 'qce_file', 'synth_large.json', 'sha_large_1', 'success', 'committed', 'completed')
        """,
        (acc_id, conv_id),
    )
    batch_id = int(cur.lastrowid)

    # 2025 start & boundary messages
    ts_2024_end = int(datetime.datetime(2024, 12, 31, 23, 59, 59, tzinfo=LOCAL_TZ).timestamp() * 1000)
    ts_2025_start = int(datetime.datetime(2025, 1, 1, 0, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
    ts_2026_start = int(datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)

    # Create a real media file on disk and attach to several 2025 messages
    m_rel = "aa/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png"
    m_path = media_root / m_rel
    m_path.parent.mkdir(parents=True, exist_ok=True)
    m_bytes = b"PNG_SYNTH_LARGE_TEST_BYTES"
    m_path.write_bytes(m_bytes)
    ma_cur = conn.execute(
        """
        INSERT INTO media_assets (sha256, source_url_or_path, media_type, file_size, local_path, download_status)
        VALUES ('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'synth://img.png', 'image', ?, ?, 'ready')
        """,
        (len(m_bytes), m_rel),
    )
    asset_id = int(ma_cur.lastrowid)

    rows_to_insert = [
        (acc_id, "qq", conv_id, "b_prev", "stable", batch_id, "sha_large_1", 0, "u_1", "Alice", ts_2024_end, "text", "跨年之前", "h0", "{}"),
        (acc_id, "qq", conv_id, "b_next", "stable", batch_id, "sha_large_1", 1, "u_1", "Alice", ts_2026_start, "text", "跨年之后", "h1", "{}"),
    ]
    for i in range(count_2025):
        ts = ts_2025_start + (i * 900)  # spreads smoothly across early 2025 (well under 365 days)
        txt = "=HYPERLINK(\"http://bad\") 常规消息" if i == 0 else f"大群归档测试消息 序号 {i}"
        rows_to_insert.append(
            (acc_id, "qq", conv_id, f"m_{i}", "stable", batch_id, "sha_large_1", i + 2, f"u_{i % 8}", f"Member{i % 8}", ts, "text", txt, f"hm_{i}", "{}")
        )

    conn.executemany(
        """
        INSERT INTO messages (
            account_id, platform, conversation_id, external_msg_id, id_stability,
            source_batch_id, source_package_sha256, source_record_index,
            sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
            content_text, content_hash, raw_payload_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows_to_insert,
    )
    # Attach image to 3 messages in 2025
    target_mids = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM messages WHERE conversation_id = ? AND timestamp_ms >= ? AND timestamp_ms < ? LIMIT 3",
            (conv_id, ts_2025_start, ts_2026_start),
        ).fetchall()
    ]
    for mid in target_mids:
        conn.execute(
            "INSERT INTO message_media (message_id, media_asset_id, resource_index) VALUES (?, ?, 0)",
            (mid, asset_id),
        )
    conn.commit()
    conn.close()
    return conv_id


def test_large_group_33500_messages_all_formats_succeed_without_sqlite_limit(tmp_path: Path) -> None:
    """Exports >32,766 messages in one year cleanly across HTML, JSON, Markdown, and Excel."""
    db_path = tmp_path / "large.db"
    media_root = tmp_path / "media"
    conv_id = _seed_large_group_db(db_path, media_root, count_2025=33_500)

    conn = connect_db(db_path)
    try:
        html_out = tmp_path / "exp_html"
        r_html = export_portable_html(conn, conv_id, html_out, media_root=media_root, year=2025)
        assert r_html["message_count"] == 33_500
        assert r_html["copied_media_files"] == 1
        assert verify_portable_bundle(html_out)["ok"] is True
        assert "PAGE_SIZE" in (html_out / "assets" / "app.js").read_text(encoding="utf-8")

        json_out = tmp_path / "exp_json"
        r_json = export_json_bundle(conn, conv_id, json_out, media_root=media_root, year=2025)
        assert r_json["message_count"] == 33_500
        parsed = json.loads((json_out / "archive.json").read_text(encoding="utf-8"))
        assert len(parsed["messages"]) == 33_500
        assert parsed["report"]["summary"]["total_messages"] == 33_500

        md_out = tmp_path / "exp_md"
        r_md = export_markdown_bundle(conn, conv_id, md_out, media_root=media_root, year=2025)
        assert r_md["message_count"] == 33_500
        md_txt = (md_out / "archive.md").read_text(encoding="utf-8")
        assert "# LargeGroupTest" in md_txt
        assert "media/" in md_txt

        xlsx_out = tmp_path / "exp_xlsx"
        r_xlsx = export_excel_bundle(conn, conv_id, xlsx_out, media_root=media_root, year=2025)
        assert r_xlsx["message_count"] == 33_500
        wb = load_workbook(xlsx_out / "archive.xlsx", read_only=True)
        msg_rows = list(wb["Messages"].iter_rows(values_only=True))
        assert len(msg_rows) == 33_501  # header + 33,500 rows
        # Leading formula injection neutralized
        assert str(msg_rows[1][7]).startswith("'=")
        wb.close()
    finally:
        conn.close()


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="private local samples/ directory not present")
def test_snapshot_consistency_during_concurrent_writes(tmp_path: Path) -> None:
    """Concurrent commits mid-export must NOT create report/message count mismatch."""
    db_path = tmp_path / "snap.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)
    ingest_path(conn, SAMPLES / "wx-dm-part1", media_root=media_root)
    conv_id = int(conn.execute("SELECT id FROM conversations").fetchone()[0])
    initial_cnt = int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (conv_id,)).fetchone()[0])
    assert initial_cnt == 146

    for idx_fmt, (fmt_name, out_sub) in enumerate((("html", "h"), ("json", "j"), ("markdown", "m"), ("excel", "e"))):
        before_cnt = int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (conv_id,)).fetchone()[0])

        def inject_concurrent_write(tag: str = fmt_name, base_off: int = idx_fmt * 100) -> None:
            conn2 = connect_db(db_path)
            try:
                acc_id = int(conn2.execute("SELECT account_id FROM conversations WHERE id = ?", (conv_id,)).fetchone()[0])
                batch_id = int(conn2.execute("SELECT id FROM import_batches LIMIT 1").fetchone()[0])
                ts = int(conn2.execute("SELECT MAX(timestamp_ms) FROM messages").fetchone()[0]) + 1000
                for k in range(25):
                    conn2.execute(
                        """
                        INSERT INTO messages (
                            account_id, platform, conversation_id, external_msg_id, id_stability,
                            source_batch_id, source_package_sha256, source_record_index,
                            sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                            content_text, content_hash, raw_payload_json
                        )
                        VALUES (?, 'wechat', ?, ?, 'stable', ?, 'conc_sha', ?, 'peer', 'Peer', ?, 'text', '并发新消息', ?, '{}')
                        """,
                        (acc_id, conv_id, f"conc_{tag}_{k}", batch_id, 9000 + base_off + k, ts + k, f"h_conc_{tag}_{k}"),
                    )
                conn2.commit()
            finally:
                conn2.close()

        res = export_conversation(
            conn,
            conv_id,
            tmp_path / f"out_{out_sub}",
            fmt=fmt_name,
            media_root=media_root,
            after_report_hook=inject_concurrent_write,
        )
        assert res["message_count"] == before_cnt
        if fmt_name == "json":
            payload = json.loads((tmp_path / f"out_{out_sub}" / "archive.json").read_text(encoding="utf-8"))
            assert payload["report"]["summary"]["total_messages"] == len(payload["messages"]) == before_cnt
        elif fmt_name == "html":
            raw_js = (tmp_path / f"out_{out_sub}" / "data.js").read_text(encoding="utf-8")
            payload = json.loads(raw_js[len("window.ARCHIVE_DATA = ") :].rstrip().rstrip(";"))
            assert payload["report"]["summary"]["total_messages"] == len(payload["messages"]) == before_cnt

    # DB itself now holds all concurrent batches (146 + 4 * 25 = 246)
    final_cnt = int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (conv_id,)).fetchone()[0])
    assert final_cnt == initial_cnt + 100
    conn.close()


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="private local samples/ directory not present")
def test_consistent_backup_verify_tamper_detection_and_restore_to_new_dir(tmp_path: Path) -> None:
    """Backup while WAL active -> tamper check -> restore to new data dir -> verify FTS5, media, reports, jobs."""
    data1 = tmp_path / "data_orig"
    db1 = data1 / "archive.db"
    media1 = data1 / "media"
    conn1 = connect_db(db1)
    init_db(conn1)
    ingest_path(conn1, SAMPLES / "wx-dm-part1", media_root=media1)
    ingest_path(conn1, SAMPLES / "qq-dm-part1", media_root=media1)
    create_sync_job(
        conn1,
        {
            "name": "Saved Job",
            "job_type": "weflow_dir",
            "watch_dir": str(tmp_path / "w"),
            "config": {"allow_all_chats": True},
        },
    )
    orig_msgs = int(conn1.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
    assert orig_msgs == 146 + 88
    # Keep conn1 open (active WAL) during backup to prove hot WAL safety!
    backup_dir = tmp_path / "my_backup"
    b_res = create_backup(db1, media1, backup_dir)
    assert b_res["integrity_ok"] is True
    assert b_res["counts"]["messages"] == orig_msgs
    conn1.close()

    v_ok = verify_backup(backup_dir)
    assert v_ok["ok"] is True
    assert v_ok["media_count"] > 0

    # Tamper detection on a copied backup must fail verify_backup & refuse restore
    tampered_dir = tmp_path / "tampered_backup"
    import shutil
    shutil.copytree(backup_dir, tampered_dir)
    first_media = next((tampered_dir / "media").rglob("*.*"))
    first_media.write_bytes(b"CORRUPTED_BYTES")
    v_bad = verify_backup(tampered_dir)
    assert v_bad["ok"] is False
    with pytest.raises(ValueError, match="Backup verification failed"):
        restore_backup(tampered_dir, tmp_path / "should_fail")

    # Restore valid backup to brand-new directory
    data2 = tmp_path / "data_restored"
    r_res = restore_backup(backup_dir, data2)
    assert r_res["ok"] is True
    assert r_res["counts"]["messages"] == orig_msgs

    conn2 = connect_db(data2 / "archive.db")
    try:
        assert int(conn2.execute("SELECT COUNT(*) FROM messages").fetchone()[0]) == orig_msgs
        assert len(list_sync_jobs(conn2)) == 1
        # FTS5 search & annual report still work identically on restored directory
        hits = search_messages(conn2, "哈哈")
        assert "elapsed_ms" in hits
        rep = generate_conversation_report(conn2, 1)
        assert rep["summary"]["total_messages"] > 0
        # Export HTML from restored directory copies media cleanly from data2/media
        exp = export_portable_html(conn2, 1, tmp_path / "restored_html", media_root=data2 / "media")
        assert exp["copied_media_files"] > 0
        assert verify_portable_bundle(tmp_path / "restored_html")["ok"] is True
    finally:
        conn2.close()
