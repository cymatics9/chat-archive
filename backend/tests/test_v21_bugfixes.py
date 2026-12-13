"""Regression tests for v2.1.0 bugfixes (Bugs #2-#6 + double-fault rollback preservation)."""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image
import pytest

from chat_archive.api import create_app
from chat_archive.backup import RestoreRollbackError, create_backup, restore_backup
from chat_archive.collectors.manager import CollectorManager
from chat_archive.contacts import backfill_conversation_contacts
from chat_archive.db import CURRENT_SCHEMA_VERSION, connect_db, init_db, sha256_file, sha256_text
from chat_archive.export_formats import export_conversation
from chat_archive.identity import merge_person_identities
from chat_archive.ingest import ingest_package
from chat_archive.models import (
    NormalizedAccount,
    NormalizedConversation,
    NormalizedMediaRef,
    NormalizedMember,
    NormalizedMessage,
    NormalizedPackage,
)
from chat_archive.reports import generate_conversation_report, generate_personal_report
from chat_archive.sync_health import get_conversation_sync_health
from chat_archive.time_range import LOCAL_TZ


def _make_png(path: Path, color: tuple[int, int, int] = (40, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (24, 24), color)
    im.save(path, format="PNG")
    return path


def _seed_sample_data_dir(
    data_dir: Path,
    *,
    conv_title: str,
    msg_text: str,
    png_color: tuple[int, int, int],
) -> tuple[str, int, Path]:
    db_path = data_dir / "archive.db"
    media_root = data_dir / "media"
    conn = connect_db(db_path)
    init_db(conn)
    src_img = _make_png(data_dir / "_src" / "sample.png", color=png_color)
    pkg = NormalizedPackage(
        source_type="weflow_file",
        source_uri=f"synth://{conv_title}",
        package_sha256=sha256_text(f"{conv_title}|{msg_text}"),
        account=NormalizedAccount(platform="wechat", external_uid="wx_me", nickname="Me"),
        conversation=NormalizedConversation(
            platform="wechat",
            external_chat_id="wx_peer_1",
            chat_type="private",
            title=conv_title,
            member_count=2,
            contact_nickname=conv_title,
        ),
        members=[
            NormalizedMember(platform="wechat", external_uid="wx_me", display_name="Me"),
            NormalizedMember(platform="wechat", external_uid="wx_peer_1", display_name=conv_title),
        ],
        messages=[
            NormalizedMessage(
                source_record_index=0,
                external_msg_id="m_1",
                id_stability="stable",
                sender_uid="wx_peer_1",
                sender_name_snapshot=conv_title,
                timestamp_ms=int(datetime.datetime(2025, 5, 1, 10, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
                msg_type="image",
                content_text=msg_text,
                reply_to_external_id=None,
                mentions=[],
                status="active",
                content_hash=sha256_text(msg_text),
                raw_payload_json=json.dumps({"is_self": False}),
                media_refs=[
                    NormalizedMediaRef(
                        source_record_index=0,
                        resource_index=0,
                        media_type="image",
                        source_path=str(src_img),
                        expected_present=True,
                        file_size=src_img.stat().st_size,
                        source_key=str(src_img),
                    )
                ],
            )
        ],
        window_start_ms=int(datetime.datetime(2025, 5, 1, 10, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
        window_end_ms=int(datetime.datetime(2025, 5, 1, 10, 0, tzinfo=LOCAL_TZ).timestamp() * 1000),
    )
    ingest_package(conn, pkg, media_root=media_root)
    rel_media = conn.execute("SELECT local_path FROM media_assets WHERE download_status = 'ready' LIMIT 1").fetchone()[0]
    cnt = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    media_file = media_root / str(rel_media)
    return sha256_file(db_path), cnt, media_file


# ---------------------------------------------------------------------------
# Bug #2: Staged overwrite restore & double-fault rollback preservation
# ---------------------------------------------------------------------------


def test_overwrite_restore_stages_and_preserves_original_on_copy_failure(tmp_path: Path) -> None:
    src_data = tmp_path / "backup_source"
    _seed_sample_data_dir(src_data, conv_title="BackupConv", msg_text="from_backup", png_color=(10, 200, 10))
    backup_dir = tmp_path / "backup_pkg"
    create_backup(src_data / "archive.db", src_data / "media", backup_dir)

    live_data = tmp_path / "live_data"
    orig_db_sha, orig_cnt, orig_media_file = _seed_sample_data_dir(
        live_data, conv_title="OriginalConv", msg_text="original_live", png_color=(200, 10, 10)
    )
    orig_media_sha = sha256_file(orig_media_file)

    import shutil

    def failing_copy(src: Path, dst: Path):
        if "media" in dst.parts:
            raise OSError("Simulated media copy failure during staging")
        return shutil.copy2(src, dst)

    with pytest.raises(OSError, match="Simulated media copy failure"):
        restore_backup(backup_dir, live_data, overwrite=True, _copy_file_fn=failing_copy)

    # Original DB and media must be 100% untouched & readable, and no staging dir left behind
    assert sha256_file(live_data / "archive.db") == orig_db_sha
    assert orig_media_file.is_file() and sha256_file(orig_media_file) == orig_media_sha
    conn = connect_db(live_data / "archive.db")
    try:
        assert int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]) == orig_cnt
        assert conn.execute("SELECT title FROM conversations LIMIT 1").fetchone()[0] == "OriginalConv"
    finally:
        conn.close()
    assert not any(p.name.startswith(".restore-") for p in live_data.iterdir())


def test_overwrite_restore_single_fault_swap_failure_rolls_back_and_cleans_dirs(tmp_path: Path) -> None:
    src_data = tmp_path / "backup_source"
    _seed_sample_data_dir(src_data, conv_title="BackupConv", msg_text="from_backup", png_color=(10, 200, 10))
    backup_dir = tmp_path / "backup_pkg"
    create_backup(src_data / "archive.db", src_data / "media", backup_dir)

    live_data = tmp_path / "live_data"
    orig_db_sha, _, orig_media_file = _seed_sample_data_dir(
        live_data, conv_title="OriginalConv", msg_text="original_live", png_color=(200, 10, 10)
    )
    orig_media_sha = sha256_file(orig_media_file)

    def fail_after_db(_tgt: Path) -> None:
        raise RuntimeError("Simulated attachment swap conflict after DB replacement")

    with pytest.raises(RuntimeError, match="Simulated attachment swap conflict"):
        restore_backup(backup_dir, live_data, overwrite=True, _post_db_swap_hook=fail_after_db)

    assert sha256_file(live_data / "archive.db") == orig_db_sha
    assert orig_media_file.is_file() and sha256_file(orig_media_file) == orig_media_sha
    assert not any(p.name.startswith(".restore-") for p in live_data.iterdir())


def test_overwrite_restore_double_fault_preserves_rollback_dir_and_reports_recovery_path(tmp_path: Path) -> None:
    src_data = tmp_path / "backup_source"
    _seed_sample_data_dir(src_data, conv_title="BackupConv", msg_text="from_backup", png_color=(10, 200, 10))
    backup_dir = tmp_path / "backup_pkg"
    create_backup(src_data / "archive.db", src_data / "media", backup_dir)

    live_data = tmp_path / "live_data"
    orig_db_sha, orig_cnt, orig_media_file = _seed_sample_data_dir(
        live_data, conv_title="OriginalConv", msg_text="original_live", png_color=(200, 10, 10)
    )
    orig_media_sha = sha256_file(orig_media_file)
    orig_media_rel = orig_media_file.relative_to(live_data / "media")

    import shutil

    def swap_and_rollback_move_fail(src: Path, dst: Path):
        # Allow moving live -> rollback_dir and staged_db -> tgt_db, then trigger double fault:
        # 1) swap fails on moving staged media; 2) rollback fails with PermissionError moving archive.db back!
        if ".restore-stage-" in str(src) and src.name == "media":
            raise RuntimeError("Simulated target media swap failure")
        if ".restore-rollback-" in str(src) and src.name == "archive.db":
            raise PermissionError("Simulated lock preventing rollback move of archive.db")
        dst.parent.mkdir(parents=True, exist_ok=True)
        return shutil.move(str(src), str(dst))

    with pytest.raises(RestoreRollbackError) as exc_info:
        restore_backup(backup_dir, live_data, overwrite=True, _move_fn=swap_and_rollback_move_fail)

    err = exc_info.value
    rec_dir = err.recovery_dir
    assert rec_dir.is_dir(), "rollback recovery_dir MUST be preserved when rollback fails!"
    assert str(rec_dir) in str(err), "Error message must include preserved recovery location"

    preserved_db = rec_dir / "archive.db"
    preserved_media = rec_dir / "media" / orig_media_rel
    assert preserved_db.is_file() and sha256_file(preserved_db) == orig_db_sha
    assert preserved_media.is_file() and sha256_file(preserved_media) == orig_media_sha

    pconn = sqlite3.connect(str(preserved_db))
    try:
        assert pconn.execute("PRAGMA integrity_check").fetchone()[0].lower() == "ok"
        assert int(pconn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]) == orig_cnt
        assert pconn.execute("SELECT title FROM conversations LIMIT 1").fetchone()[0] == "OriginalConv"
    finally:
        pconn.close()


def test_overwrite_restore_succeeds_and_cleans_temp_dirs(tmp_path: Path) -> None:
    src_data = tmp_path / "backup_source"
    _, bkp_cnt, bkp_media_file = _seed_sample_data_dir(
        src_data, conv_title="BackupConv", msg_text="from_backup", png_color=(10, 200, 10)
    )
    bkp_media_sha = sha256_file(bkp_media_file)
    bkp_media_rel = bkp_media_file.relative_to(src_data / "media")
    backup_dir = tmp_path / "backup_pkg"
    create_backup(src_data / "archive.db", src_data / "media", backup_dir)

    live_data = tmp_path / "live_data"
    _seed_sample_data_dir(live_data, conv_title="OriginalConv", msg_text="original_live", png_color=(200, 10, 10))

    res = restore_backup(backup_dir, live_data, overwrite=True)
    assert res["ok"] is True
    assert res["counts"]["messages"] == bkp_cnt
    assert (live_data / "media" / bkp_media_rel).is_file()
    assert sha256_file(live_data / "media" / bkp_media_rel) == bkp_media_sha
    rconn = connect_db(live_data / "archive.db")
    try:
        assert rconn.execute("SELECT title FROM conversations LIMIT 1").fetchone()[0] == "BackupConv"
        assert rconn.execute("SELECT content_text FROM messages LIMIT 1").fetchone()[0] == "from_backup"
    finally:
        rconn.close()
    assert not any(p.name.startswith(".restore-") for p in live_data.iterdir())


# ---------------------------------------------------------------------------
# Bug #3: Contact identity priority, numeric protection, backfill & same-nickname stats
# ---------------------------------------------------------------------------


def _dm_pkg(
    *,
    platform: str,
    acc_uid: str,
    acc_nick: str,
    peer_uid: str,
    title: str,
    remark: str = "",
    nickname: str = "",
    peer_uin: str = "",
    msg_id: str = "m1",
    is_self: bool = False,
    sender_name: str = "Alice",
    ts_ms: int = 1_750_000_000_000,
) -> NormalizedPackage:
    return NormalizedPackage(
        source_type="qq_direct" if platform == "qq" else "wechat_direct",
        source_uri=f"{platform}://direct/{acc_uid}/{peer_uid}",
        package_sha256=sha256_text(f"{platform}|{acc_uid}|{peer_uid}|{msg_id}|{title}|{remark}|{nickname}"),
        account=NormalizedAccount(platform=platform, external_uid=acc_uid, nickname=acc_nick),
        conversation=NormalizedConversation(
            platform=platform,  # type: ignore[arg-type]
            external_chat_id=peer_uid,
            chat_type="private",
            title=title,
            member_count=2,
            contact_remark=remark,
            contact_nickname=nickname,
            peer_uin=peer_uin,
        ),
        members=[
            NormalizedMember(platform=platform, external_uid=acc_uid, display_name=acc_nick),  # type: ignore[arg-type]
            NormalizedMember(
                platform=platform,  # type: ignore[arg-type]
                external_uid=peer_uid,
                display_name=nickname or title,
                remark_name=remark or None,
            ),
        ],
        messages=[
            NormalizedMessage(
                source_record_index=0,
                external_msg_id=msg_id,
                id_stability="stable",
                sender_uid=acc_uid if is_self else peer_uid,
                sender_name_snapshot=sender_name,
                timestamp_ms=ts_ms,
                msg_type="text",
                content_text=f"hi {msg_id}",
                reply_to_external_id=None,
                mentions=[],
                status="active",
                content_hash=sha256_text(msg_id),
                raw_payload_json=json.dumps({"is_self": is_self, "direction": 1 if is_self else 0}),
            )
        ],
        window_start_ms=ts_ms,
        window_end_ms=ts_ms,
    )


def test_dm_contact_name_priority_and_protection_against_numeric_overwrite(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "contacts.db")
    init_db(conn)
    # 1. Start with numeric/UIN fallback title
    ingest_package(
        conn,
        _dm_pkg(
            platform="qq",
            acc_uid="10001",
            acc_nick="Owner",
            peer_uid="u_friend_abc",
            peer_uin="88776655",
            title="88776655",
            msg_id="q1",
        ),
        media_root=tmp_path / "media",
    )
    row1 = conn.execute("SELECT id, title, title_source, peer_uin FROM conversations WHERE external_chat_id = 'u_friend_abc'").fetchone()
    assert row1["title"] == "88776655"
    assert row1["title_source"] == "fallback"

    # 2. Nickname arrives -> upgrades to nickname
    ingest_package(
        conn,
        _dm_pkg(
            platform="qq",
            acc_uid="10001",
            acc_nick="Owner",
            peer_uid="u_friend_abc",
            peer_uin="88776655",
            title="晨星",
            nickname="晨星",
            msg_id="q2",
        ),
        media_root=tmp_path / "media",
    )
    row2 = conn.execute("SELECT title, title_source FROM conversations WHERE id = ?", (row1["id"],)).fetchone()
    assert row2["title"] == "晨星" and row2["title_source"] == "nickname"

    # 3. Subsequent re-archive carrying raw numeric title MUST NOT overwrite "晨星"
    ingest_package(
        conn,
        _dm_pkg(
            platform="qq",
            acc_uid="10001",
            acc_nick="Owner",
            peer_uid="u_friend_abc",
            peer_uin="88776655",
            title="88776655",
            msg_id="q3",
        ),
        media_root=tmp_path / "media",
    )
    row3 = conn.execute("SELECT title, title_source FROM conversations WHERE id = ?", (row1["id"],)).fetchone()
    assert row3["title"] == "晨星" and row3["title_source"] == "nickname"

    # 4. Remark arrives -> remark beats nickname
    ingest_package(
        conn,
        _dm_pkg(
            platform="qq",
            acc_uid="10001",
            acc_nick="Owner",
            peer_uid="u_friend_abc",
            peer_uin="88776655",
            title="88776655",
            remark="实验室老张",
            nickname="晨星",
            msg_id="q4",
        ),
        media_root=tmp_path / "media",
    )
    row4 = conn.execute("SELECT title, contact_remark, contact_nickname, peer_uin, title_source FROM conversations WHERE id = ?", (row1["id"],)).fetchone()
    assert row4["title"] == "实验室老张"
    assert row4["contact_remark"] == "实验室老张"
    assert row4["contact_nickname"] == "晨星"
    assert row4["peer_uin"] == "88776655"
    assert row4["title_source"] == "remark"
    conn.close()


def test_dm_late_contact_profile_backfill_and_same_nickname_distinct_ids(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "backfill.db")
    init_db(conn)
    # Two distinct WeChat friends sharing identical nickname "小王"
    ingest_package(
        conn,
        _dm_pkg(platform="wechat", acc_uid="wx_me", acc_nick="Me", peer_uid="wxid_wang_001", title="wxid_wang_001", msg_id="w1"),
        media_root=tmp_path / "media",
    )
    ingest_package(
        conn,
        _dm_pkg(platform="wechat", acc_uid="wx_me", acc_nick="Me", peer_uid="wxid_wang_002", title="wxid_wang_002", msg_id="w2"),
        media_root=tmp_path / "media",
    )

    bf = backfill_conversation_contacts(
        conn,
        "wechat",
        [
            {"external_chat_id": "wxid_wang_001", "nickname": "小王", "remark": "小王-同事"},
            {"external_chat_id": "wxid_wang_002", "nickname": "小王", "remark": ""},
        ],
        account_external_uid="wx_me",
    )
    assert bf["updated_conversations"] == 2
    rows = conn.execute("SELECT external_chat_id, title, contact_remark, contact_nickname FROM conversations ORDER BY external_chat_id").fetchall()
    assert len(rows) == 2
    assert rows[0]["external_chat_id"] == "wxid_wang_001" and rows[0]["title"] == "小王-同事"
    assert rows[1]["external_chat_id"] == "wxid_wang_002" and rows[1]["title"] == "小王"
    conn.close()


def test_same_nickname_friend_never_counted_as_self_in_reports(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "same_nick_self.db")
    init_db(conn)
    # Owner's nickname is "Alex", AND peer ALSO has nickname "Alex" and even sender_name_snapshot="Alex"!
    p1 = _dm_pkg(
        platform="qq",
        acc_uid="10001",
        acc_nick="Alex",
        peer_uid="u_peer_alex",
        peer_uin="20002",
        title="Alex",
        nickname="Alex",
        msg_id="q_peer_1",
        is_self=False,
        sender_name="Alex",
        ts_ms=1_750_000_000_000,
    )
    p2 = _dm_pkg(
        platform="qq",
        acc_uid="10001",
        acc_nick="Alex",
        peer_uid="u_peer_alex",
        peer_uin="20002",
        title="Alex",
        nickname="Alex",
        msg_id="q_self_1",
        is_self=True,
        sender_name="Alex",
        ts_ms=1_750_000_060_000,
    )
    r1 = ingest_package(conn, p1, media_root=tmp_path / "media")
    ingest_package(conn, p2, media_root=tmp_path / "media")
    cid = int(r1["conversation_id"])

    conv_rep = generate_conversation_report(conn, cid)
    bs = conv_rep["bidirectional_stats"]
    assert bs["self_messages"] == 1
    assert bs["peer_messages"] == 1

    pers_rep = generate_personal_report(conn, platform="qq")
    assert pers_rep["summary"]["self_messages"] == 1
    assert pers_rep["summary"]["received_messages"] == 1
    conn.close()


# ---------------------------------------------------------------------------
# Bug #4 (API): Heatmap 125-message full pagination across conversation/personal/person
# ---------------------------------------------------------------------------


def test_heatmap_detail_125_messages_full_pagination_conv_personal_and_person(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data")
    token = (tmp_path / "data" / "token.txt").read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}"}

    conn = connect_db(tmp_path / "data" / "archive.db")
    base_dt = datetime.datetime(2025, 6, 15, 20, 0, 0, tzinfo=LOCAL_TZ)
    msgs = []
    for i in range(125):
        ts = int((base_dt + datetime.timedelta(seconds=i * 10)).timestamp() * 1000)
        msgs.append(
            NormalizedMessage(
                source_record_index=i,
                external_msg_id=f"hm_{i}",
                id_stability="stable",
                sender_uid="wx_peer_hm" if i % 2 else "wx_me",
                sender_name_snapshot="Friend" if i % 2 else "Me",
                timestamp_ms=ts,
                msg_type="image" if i % 5 == 0 else "text",
                content_text=f"heatmap msg {i}",
                reply_to_external_id=None,
                mentions=[],
                status="active",
                content_hash=sha256_text(f"hm_{i}"),
                raw_payload_json=json.dumps({"is_self": i % 2 == 0}),
            )
        )
    pkg = NormalizedPackage(
        source_type="wechat_direct",
        source_uri="wechat://direct/wx_me/wx_peer_hm",
        package_sha256=sha256_text("hm_125"),
        account=NormalizedAccount(platform="wechat", external_uid="wx_me", nickname="Me"),
        conversation=NormalizedConversation(
            platform="wechat",
            external_chat_id="wx_peer_hm",
            chat_type="private",
            title="Friend",
            member_count=2,
        ),
        members=[NormalizedMember(platform="wechat", external_uid="wx_peer_hm", display_name="Friend")],
        messages=msgs,
        window_start_ms=msgs[0].timestamp_ms,
        window_end_ms=msgs[-1].timestamp_ms,
    )
    ing = ingest_package(conn, pkg, media_root=tmp_path / "data" / "media")
    cid = int(ing["conversation_id"])
    person = merge_person_identities(conn, "FriendMerged", [{"platform": "wechat", "external_uid": "wx_peer_hm"}])
    pid = int(person["id"])
    conn.close()

    with TestClient(app) as client:
        # 1) Conversation messages endpoint: date=2025-06-15, paginate 50 + 50 + 25
        collected_conv: list[int] = []
        for off in (0, 50, 100):
            r = client.get(f"/api/conversations/{cid}/messages?date=2025-06-15&limit=50&offset={off}", headers=headers)
            assert r.status_code == 200
            d = r.json()
            assert d["total"] == 125
            collected_conv.extend(m["id"] for m in d["items"])
        assert len(collected_conv) == 125 and len(set(collected_conv)) == 125

        # 2) Global/Personal search endpoint: weekday=6 (Sunday 2025-06-15), hour=20
        collected_search: list[int] = []
        for off in (0, 50, 100):
            r = client.get(f"/api/search?weekday=6&hour=20&limit=50&offset={off}", headers=headers)
            assert r.status_code == 200
            d = r.json()
            assert d["total"] == 125
            collected_search.extend(m["id"] for m in d["items"])
        assert len(collected_search) == 125 and len(set(collected_search)) == 125

        # 3) Merged-person scoped search
        r_p = client.get(f"/api/search?person_id={pid}&date=2025-06-15&limit=200", headers=headers)
        assert r_p.status_code == 200 and r_p.json()["total"] == 125 and len(r_p.json()["items"]) == 125


# ---------------------------------------------------------------------------
# Bug #5: Zero-timestamp exclusion & legacy v5 upgrade cleanup
# ---------------------------------------------------------------------------


def test_zero_timestamp_excluded_from_heatmaps_coverage_exports_and_legacy_v5_upgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_zero_ts.db"
    conn = connect_db(db_path)
    init_db(conn)
    # Downgrade schema_migrations to v5 & inject a timestamp_ms=0 message + 0 coverage bound as legacy data would have
    conn.execute("DELETE FROM schema_migrations WHERE version > 5")
    valid_ts = int(datetime.datetime(2025, 4, 10, 14, 30, tzinfo=LOCAL_TZ).timestamp() * 1000)
    acc_id = int(conn.execute("INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', '100', 'Me')").lastrowid)
    cid = int(
        conn.execute(
            "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, coverage_start_ms, coverage_end_ms) VALUES (?, 'qq', 'u_z', 'private', 'ZeroPeer', 0, ?)",
            (acc_id, valid_ts),
        ).lastrowid
    )
    bid = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, window_start_ms, window_end_ms, status, text_status, media_status) VALUES (?, ?, 'qce_file', 's', 'sh', 0, ?, 'success', 'committed', 'not_needed')",
            (acc_id, cid, valid_ts),
        ).lastrowid
    )
    conn.execute(
        "INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, sender_name_snapshot, timestamp_ms, msg_type, content_text, status, content_hash, raw_payload_json) VALUES (?, 'qq', ?, 'z0', 'stable', ?, 'sh', 0, 'u_z', 'ZeroPeer', 0, 'text', 'missing ts msg', 'active', 'h0', '{\"is_self\": false}')",
        (acc_id, cid, bid),
    )
    conn.execute(
        "INSERT INTO messages (account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, sender_name_snapshot, timestamp_ms, msg_type, content_text, status, content_hash, raw_payload_json) VALUES (?, 'qq', ?, 'z1', 'stable', ?, 'sh', 1, 'u_z', 'ZeroPeer', ?, 'text', 'valid 2025 msg', 'active', 'h1', '{\"is_self\": false}')",
        (acc_id, cid, bid, valid_ts),
    )
    conn.commit()
    conn.close()

    # Re-open and run migration to v6
    conn2 = connect_db(db_path)
    init_db(conn2)
    assert conn2.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == CURRENT_SCHEMA_VERSION

    # Message with ts=0 preserved, but coverage_start_ms cleaned up to valid_ts!
    assert int(conn2.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (cid,)).fetchone()[0]) == 2
    crow = conn2.execute("SELECT coverage_start_ms, coverage_end_ms FROM conversations WHERE id = ?", (cid,)).fetchone()
    assert crow["coverage_start_ms"] == valid_ts and crow["coverage_end_ms"] == valid_ts

    # Reports exclude 1970 from available_years, daily_heatmap, monthly, and weekday_hour_matrix
    rep = generate_conversation_report(conn2, cid)
    assert rep["available_years"] == [2025]
    assert rep["summary"]["total_messages"] == 2
    assert rep["summary"]["unknown_time_messages"] == 1
    assert [d["date"] for d in rep["daily_heatmap"]] == ["2025-04-10"]
    assert all(not d["date"].startswith("1970") for d in rep["daily_heatmap"])
    assert sum(x[2] for x in rep["high_energy_analysis"]["weekday_hour_matrix"]) == 1

    pers = generate_personal_report(conn2)
    assert pers["available_years"] == [2025]
    assert [d["date"] for d in pers["daily_heatmap"]] == ["2025-04-10"]

    # Markdown, Excel, HTML format ts=0 as "时间未知" (never 1970-01-01)
    md_dir = tmp_path / "exp_md"
    export_conversation(conn2, cid, md_dir, fmt="markdown", media_root=tmp_path / "media")
    md_txt = (md_dir / "archive.md").read_text(encoding="utf-8")
    assert "时间未知" in md_txt and "1970-01-01" not in md_txt

    xlsx_dir = tmp_path / "exp_xlsx"
    export_conversation(conn2, cid, xlsx_dir, fmt="excel", media_root=tmp_path / "media")
    wb = load_workbook(xlsx_dir / "archive.xlsx")
    msg_rows = list(wb["Messages"].iter_rows(values_only=True))
    times = [r[1] for r in msg_rows[1:]]
    assert "时间未知" in times and all("1970" not in str(t) for t in times)
    conn2.close()


# ---------------------------------------------------------------------------
# Bug #6: QQ uncached media archive -> refresh index -> retry backfill without duplicate count
# ---------------------------------------------------------------------------


def test_qq_uncached_media_archive_retry_refresh_index_and_slot_backfill_no_dup_count(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    media_root = data_dir / "media"
    nt_data_dir = tmp_path / "fake_qq_nt_data"
    (nt_data_dir / "Pic" / "Ori").mkdir(parents=True, exist_ok=True)

    md5_1 = "11111111111111111111111111111111"
    md5_2 = "22222222222222222222222222222222"

    ts1 = 1_750_000_000_000
    ts2 = 1_750_000_060_000
    conn = connect_db(data_dir / "archive.db")
    init_db(conn)
    pkg = NormalizedPackage(
        source_type="qq_direct",
        source_uri="qq://direct/100001/private/u_peer_m",
        package_sha256=sha256_text("qq_uncached_test"),
        account=NormalizedAccount(platform="qq", external_uid="100001", nickname="Me"),
        conversation=NormalizedConversation(
            platform="qq",
            external_chat_id="u_peer_m",
            chat_type="private",
            title="MediaPeer",
            member_count=2,
        ),
        members=[NormalizedMember(platform="qq", external_uid="u_peer_m", display_name="MediaPeer")],
        messages=[
            NormalizedMessage(
                source_record_index=0,
                external_msg_id="qqm1",
                id_stability="stable",
                sender_uid="u_peer_m",
                sender_name_snapshot="MediaPeer",
                timestamp_ms=ts1,
                msg_type="image",
                content_text="[图片]",
                reply_to_external_id=None,
                mentions=[],
                status="active",
                content_hash=sha256_text("qqm1"),
                raw_payload_json=json.dumps({"is_self": False, "media_hints": [{"media_type": "image", "md5_hex": md5_1, "filename": f"{md5_1}.png"}]}),
                media_refs=[
                    NormalizedMediaRef(
                        source_record_index=0,
                        resource_index=0,
                        media_type="image",
                        source_path=None,
                        expected_present=False,
                        error_code="QQ_LOCAL_MEDIA_NOT_CACHED",
                        source_key=f"qq://100001/qqm1/0/{md5_1}",
                    )
                ],
            ),
            NormalizedMessage(
                source_record_index=1,
                external_msg_id="qqm2",
                id_stability="stable",
                sender_uid="u_peer_m",
                sender_name_snapshot="MediaPeer",
                timestamp_ms=ts2,
                msg_type="image",
                content_text="[图片]",
                reply_to_external_id=None,
                mentions=[],
                status="active",
                content_hash=sha256_text("qqm2"),
                raw_payload_json=json.dumps({"is_self": False, "media_hints": [{"media_type": "image", "md5_hex": md5_2, "filename": f"{md5_2}.png"}]}),
                media_refs=[
                    NormalizedMediaRef(
                        source_record_index=1,
                        resource_index=0,
                        media_type="image",
                        source_path=None,
                        expected_present=False,
                        error_code="QQ_LOCAL_MEDIA_NOT_CACHED",
                        source_key=f"qq://100001/qqm2/0/{md5_2}",
                    )
                ],
            ),
        ],
        window_start_ms=ts1,
        window_end_ms=ts2,
    )
    ing = ingest_package(conn, pkg, media_root=media_root)
    cid = int(ing["conversation_id"])
    assert ing["inserted_count"] == 2

    # Inject a duplicate legacy failed link on message 1's slot (0) to ensure cleanup removes duplicate counts on recovery
    m1_db_id = int(conn.execute("SELECT id FROM messages WHERE external_msg_id = 'qqm1'").fetchone()[0])
    extra_fail = int(
        conn.execute(
            "INSERT INTO media_assets (source_url_or_path, media_type, download_status, last_error) VALUES ('qq://dup/old', 'image', 'failed', 'QQ_LOCAL_MEDIA_NOT_CACHED')"
        ).lastrowid
    )
    conn.execute("INSERT INTO message_media (message_id, media_asset_id, resource_index) VALUES (?, ?, 0)", (m1_db_id, extra_fail))
    conn.commit()

    h0 = get_conversation_sync_health(conn, cid)
    assert h0["missing_local_media_count"] == 2 and h0["failed_media_count"] == 2

    # User views image 1 in QQ -> file appears in nt_data/Pic/Ori/
    _make_png(nt_data_dir / "Pic" / "Ori" / f"{md5_1}_0.png", color=(30, 180, 90))

    mgr = CollectorManager(data_dir=data_dir, db_path=data_dir / "archive.db", media_root=media_root)
    rec = mgr.recover_media(conn, conversation_id=cid, nt_data_dir_override=nt_data_dir)
    assert rec["index_refreshed"] is True
    assert rec["recovered_assets"] == 1
    assert rec["still_missing_assets"] == 1
    assert rec["failure_reasons"].get("QQ_LOCAL_MEDIA_NOT_CACHED") == 1

    # Slot on qqm1 must have ONLY 1 ready/recovered link, zero duplicate failed links!
    links_m1 = conn.execute(
        "SELECT ma.download_status FROM message_media mm JOIN media_assets ma ON ma.id = mm.media_asset_id WHERE mm.message_id = ?",
        (m1_db_id,),
    ).fetchall()
    assert [r[0] for r in links_m1] == ["ready"]

    h1 = get_conversation_sync_health(conn, cid)
    assert h1["ready_media_count"] == 1
    assert h1["recovered_media_count"] == 1
    assert h1["missing_local_media_count"] == 1
    assert h1["failed_media_count"] == 1
    conn.close()


def test_contact_backfill_strict_account_isolation_and_unarchived_account_noop(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "dual_acc_contacts.db")
    init_db(conn)
    media_root = tmp_path / "media"

    # Archive the SAME peer (wxid_shared_peer) under Account A and Account B (plus QQ shared peer)
    ing_a = ingest_package(
        conn,
        _dm_pkg(
            platform="wechat",
            acc_uid="wx_acc_a",
            acc_nick="AccountA",
            peer_uid="wxid_shared_peer",
            title="wxid_shared_peer",
            msg_id="wa1",
        ),
        media_root=media_root,
    )
    ing_b = ingest_package(
        conn,
        _dm_pkg(
            platform="wechat",
            acc_uid="wx_acc_b",
            acc_nick="AccountB",
            peer_uid="wxid_shared_peer",
            title="B原始备注",
            remark="B原始备注",
            nickname="B旧昵称",
            msg_id="wb1",
        ),
        media_root=media_root,
    )
    cid_a = int(ing_a["conversation_id"])
    cid_b = int(ing_b["conversation_id"])

    # Simulate conversation_members still holding raw uid under B as well, to verify A's refresh NEVER touches B's members!
    conn.execute(
        "UPDATE conversation_members SET display_name = external_uid, remark_name = NULL WHERE conversation_id = ? AND external_uid = 'wxid_shared_peer'",
        (cid_b,),
    )
    conn.commit()

    # 1. Refresh Account A: must update ONLY Account A's conversation & members; Account B must be 100% untouched
    res_a = backfill_conversation_contacts(
        conn,
        "wechat",
        [{"external_chat_id": "wxid_shared_peer", "remark": "A的新备注", "nickname": "林同学"}],
        account_external_uid="wx_acc_a",
    )
    assert res_a["updated_conversations"] == 1
    assert res_a["updated_members"] >= 1

    conv_a = conn.execute(
        "SELECT title, contact_remark, contact_nickname FROM conversations WHERE id = ?",
        (cid_a,),
    ).fetchone()
    assert conv_a["title"] == "A的新备注"
    assert conv_a["contact_remark"] == "A的新备注"
    assert conv_a["contact_nickname"] == "林同学"

    mem_a = conn.execute(
        "SELECT display_name, remark_name FROM conversation_members WHERE conversation_id = ? AND external_uid = 'wxid_shared_peer'",
        (cid_a,),
    ).fetchone()
    assert mem_a["display_name"] == "林同学"
    assert mem_a["remark_name"] == "A的新备注"

    conv_b = conn.execute(
        "SELECT title, contact_remark, contact_nickname FROM conversations WHERE id = ?",
        (cid_b,),
    ).fetchone()
    assert conv_b["title"] == "B原始备注"
    assert conv_b["contact_remark"] == "B原始备注"
    assert conv_b["contact_nickname"] == "B旧昵称"

    mem_b = conn.execute(
        "SELECT display_name, remark_name FROM conversation_members WHERE conversation_id = ? AND external_uid = 'wxid_shared_peer'",
        (cid_b,),
    ).fetchone()
    assert mem_b["display_name"] == "wxid_shared_peer"
    assert mem_b["remark_name"] is None

    # 2. Refresh an UNARCHIVED Account C: must affect ZERO rows across both conversations & members!
    res_c = backfill_conversation_contacts(
        conn,
        "wechat",
        [{"external_chat_id": "wxid_shared_peer", "remark": "C的误写备注", "nickname": "C昵称"}],
        account_external_uid="wx_acc_unarchived_c",
    )
    assert res_c == {"updated_conversations": 0, "updated_members": 0}

    # 3. Refresh with None / empty account_external_uid: must also affect ZERO rows!
    assert backfill_conversation_contacts(
        conn,
        "wechat",
        [{"external_chat_id": "wxid_shared_peer", "remark": "空账号误写", "nickname": "空账号"}],
        account_external_uid=None,
    ) == {"updated_conversations": 0, "updated_members": 0}
    assert backfill_conversation_contacts(
        conn,
        "wechat",
        [{"external_chat_id": "wxid_shared_peer", "remark": "空串误写", "nickname": "空串"}],
        account_external_uid="",
    ) == {"updated_conversations": 0, "updated_members": 0}

    # Re-verify A and B remain untouched after C / None / "" calls
    conv_a2 = conn.execute("SELECT title, contact_remark FROM conversations WHERE id = ?", (cid_a,)).fetchone()
    conv_b2 = conn.execute("SELECT title, contact_remark FROM conversations WHERE id = ?", (cid_b,)).fetchone()
    mem_b2 = conn.execute(
        "SELECT display_name, remark_name FROM conversation_members WHERE conversation_id = ? AND external_uid = 'wxid_shared_peer'",
        (cid_b,),
    ).fetchone()
    assert conv_a2["title"] == "A的新备注" and conv_a2["contact_remark"] == "A的新备注"
    assert conv_b2["title"] == "B原始备注" and conv_b2["contact_remark"] == "B原始备注"
    assert mem_b2["display_name"] == "wxid_shared_peer" and mem_b2["remark_name"] is None
    conn.close()


def test_qq_missing_profile_cache_uses_incoming_trusted_nickname_before_id(
    tmp_path: Path, monkeypatch
) -> None:
    import sqlite3
    from chat_archive.collectors import qq_collector as qc_mod

    data_dir = tmp_path / "qq_data"
    cache_root = data_dir / "collectors" / "qq"
    cdir = cache_root / "99887766"
    cdir.mkdir(parents=True)
    (cdir / "cache_meta.json").write_text(
        json.dumps({"self_uin": "99887766", "nt_data_dir": ""}, ensure_ascii=False),
        encoding="utf-8",
    )

    # Synthetic QQ nt_msg.db WITHOUT profile_info.db
    mconn = sqlite3.connect(str(cdir / "nt_msg.db"))
    mconn.execute(
        """
        CREATE TABLE c2c_msg_table (
            "40001" INTEGER PRIMARY KEY,
            "40003" INTEGER,
            "40011" INTEGER,
            "40013" INTEGER,
            "40020" TEXT,
            "40021" TEXT,
            "40030" TEXT,
            "40033" TEXT,
            "40050" INTEGER,
            "40090" TEXT,
            "40093" TEXT,
            "40800" BLOB
        )
        """
    )
    mconn.execute(
        """
        CREATE TABLE group_msg_table (
            "40001" INTEGER PRIMARY KEY,
            "40003" INTEGER,
            "40011" INTEGER,
            "40013" INTEGER,
            "40020" TEXT,
            "40021" TEXT,
            "40030" TEXT,
            "40033" TEXT,
            "40050" INTEGER,
            "40090" TEXT,
            "40093" TEXT,
            "40800" BLOB
        )
        """
    )
    rows = [
        # Peer 1 (u_peer_trusted): incoming message with trusted nick "云杉", followed later by outgoing msg
        (1, 1, 2, 0, "u_peer_trusted", "u_peer_trusted", "55667788", "55667788", 1750000100, "", "云杉", b""),
        (2, 2, 2, 2, "u_self_me", "u_peer_trusted", "55667788", "99887766", 1750000200, "", "我自己", b""),
        # Peer 2 (u_peer_rawonly): incoming only carries numeric/fallback sender nick -> must fall back to UIN 66778899
        (3, 3, 2, 0, "u_peer_rawonly", "u_peer_rawonly", "66778899", "66778899", 1750000300, "", "66778899", b""),
        (4, 4, 2, 0, "u_peer_rawonly", "u_peer_rawonly", "66778899", "66778899", 1750000400, "", "", b""),
        # Peer 3 (u_peer_no_uid_match): missing stable peer UID (40020='') -> must NOT trust 40093, fall back to UIN 77889911
        (5, 5, 2, 0, "", "u_peer_no_uid_match", "77889911", "77889911", 1750000500, "", "不可信匿名", b""),
    ]
    mconn.executemany(
        'INSERT INTO c2c_msg_table VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
        rows,
    )
    mconn.commit()
    mconn.close()

    monkeypatch.setattr(
        qc_mod,
        "detect_qq_runtime",
        lambda: {"qq_running": False, "qq_version": None, "pid": None, "self_uin": "99887766", "nt_data_dir": ""},
    )

    svc = qc_mod.QQCollectorService(data_dir=data_dir)
    sessions = {s["external_chat_id"]: s for s in svc.list_sessions(chat_type="private")}
    assert sessions["u_peer_trusted"]["title"] == "云杉"
    assert sessions["u_peer_trusted"]["nickname"] == "云杉"
    assert sessions["u_peer_trusted"]["peer_uin"] == "55667788"

    assert sessions["u_peer_rawonly"]["title"] == "66778899"
    assert sessions["u_peer_rawonly"]["nickname"] == ""

    assert sessions["u_peer_no_uid_match"]["title"] == "77889911"
    assert sessions["u_peer_no_uid_match"]["nickname"] == ""

    # Test build_normalized_package + ingest_package (even with limit=1 capturing ONLY outgoing msg!)
    pkg_trusted_limit1 = svc.build_normalized_package("u_peer_trusted", "private", include_media=False, limit=1)
    assert pkg_trusted_limit1.conversation.title == "云杉"
    assert pkg_trusted_limit1.conversation.contact_nickname == "云杉"
    assert pkg_trusted_limit1.conversation.peer_uin == "55667788"

    pkg_trusted_full = svc.build_normalized_package("u_peer_trusted", "private", include_media=False)
    pkg_rawonly = svc.build_normalized_package("u_peer_rawonly", "private", include_media=False)
    assert pkg_rawonly.conversation.title == "66778899"

    conn = connect_db(tmp_path / "qq_noprof_archive.db")
    init_db(conn)
    ing1 = ingest_package(conn, pkg_trusted_full, media_root=tmp_path / "media")
    ing2 = ingest_package(conn, pkg_rawonly, media_root=tmp_path / "media")
    r1 = conn.execute(
        "SELECT title, contact_nickname, peer_uin, title_source FROM conversations WHERE id = ?",
        (ing1["conversation_id"],),
    ).fetchone()
    r2 = conn.execute(
        "SELECT title, contact_nickname, peer_uin, title_source FROM conversations WHERE id = ?",
        (ing2["conversation_id"],),
    ).fetchone()
    assert r1["title"] == "云杉"
    assert r1["contact_nickname"] == "云杉"
    assert r1["peer_uin"] == "55667788"
    assert r1["title_source"] == "nickname"

    mem1 = conn.execute(
        "SELECT display_name FROM conversation_members WHERE conversation_id = ? AND external_uid = 'u_peer_trusted'",
        (ing1["conversation_id"],),
    ).fetchone()
    assert mem1["display_name"] == "云杉"

    assert r2["title"] == "66778899"
    assert r2["title_source"] == "fallback"
    conn.close()


def test_connect_db_allows_worker_thread_handoff_without_programming_error(tmp_path: Path) -> None:
    import concurrent.futures
    import threading

    db_path = tmp_path / "thread_handoff.db"
    conn = connect_db(db_path)
    init_db(conn)

    # Simulate FastAPI AnyIO threadpool handoff: opened on thread A, used & closed on thread B
    errors: list[BaseException] = []

    def _use_and_close() -> None:
        try:
            row = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()
            assert int(row[0]) == 0
            conn.close()
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=_use_and_close)
    t.start()
    t.join(timeout=5.0)
    assert not errors, f"Thread handoff raised: {errors}"

    # 16 concurrent threads opening, querying, and closing against WAL DB simultaneously
    def _concurrent_read(_i: int) -> int:
        c = connect_db(db_path)
        try:
            return int(c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0])
        finally:
            c.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(_concurrent_read, range(16)))
    assert results == [0] * 16


def test_word_usage_fast_prefilter_cache_and_invalidation(tmp_path: Path) -> None:
    from chat_archive.reports import generate_conversation_report, word_usage
    from chat_archive.word_variants import add_custom_variant_merge

    db_path = tmp_path / "word_cache.db"
    conn = connect_db(db_path)
    init_db(conn)
    pkg = NormalizedPackage(
        source_type="qq_direct",
        source_uri="synth://word_cache",
        package_sha256="wc_sha_1",
        account=NormalizedAccount(platform="qq", external_uid="100", nickname="Me"),
        conversation=NormalizedConversation(platform="qq", external_chat_id="g1", chat_type="group", title="TestGroup"),
        members=[
            NormalizedMember(platform="qq", external_uid="u1", display_name="Alice"),
            NormalizedMember(platform="qq", external_uid="u2", display_name="Bob"),
        ],
        window_start_ms=1700000001000,
        window_end_ms=1700000003000,
        messages=[
            NormalizedMessage(
                source_record_index=0, external_msg_id="m1", id_stability="stable",
                sender_uid="u1", sender_name_snapshot="Alice", timestamp_ms=1700000001000,
                msg_type="text", content_text="我真的好喜欢这款游戏", reply_to_external_id=None,
                mentions=[], status="active", content_hash="h1",
                raw_payload_json='{"is_self": false}',
            ),
            NormalizedMessage(
                source_record_index=1, external_msg_id="m2", id_stability="stable",
                sender_uid="u2", sender_name_snapshot="Bob", timestamp_ms=1700000002000,
                msg_type="text", content_text="寄吧太难打了，🐔8\u20e3真的离谱", reply_to_external_id=None,
                mentions=[], status="active", content_hash="h2",
                raw_payload_json='{"is_self": false}',
            ),
            NormalizedMessage(
                source_record_index=2, external_msg_id="m3", id_stability="stable",
                sender_uid="u1", sender_name_snapshot="Alice", timestamp_ms=1700000003000,
                msg_type="text", content_text="外面天气真不错啊", reply_to_external_id=None,
                mentions=[], status="active", content_hash="h3",
                raw_payload_json='{"is_self": false}',
            ),
        ],
    )
    ing = ingest_package(conn, pkg, media_root=tmp_path / "media")
    cid = int(ing["conversation_id"])

    # Warm corpus cache via conversation report
    rep = generate_conversation_report(conn, cid, merge_variants=True)
    assert any(w["word"] == "喜欢" for w in rep["top_words"])

    # Emoji variant without U+FE0F (🐔8\u20e3) must still match the pre-filter and group under 寄吧
    wu_jiba = word_usage(conn, word="寄吧", conversation_ids=[cid], merge_variants=True)
    assert wu_jiba["count"] == 2
    assert {v["word"] for v in wu_jiba["variants"]} == {"寄吧", "🐔8️⃣"}

    wu_like = word_usage(conn, word="喜欢", conversation_ids=[cid], merge_variants=True)
    assert wu_like["count"] == 1 and wu_like["messages"] == 1

    # Custom variant rule takes effect immediately even with warm corpus cache
    add_custom_variant_merge(conn, "喜欢", ["喜欢", "天气"])
    wu_merged = word_usage(conn, word="喜欢", conversation_ids=[cid], merge_variants=True)
    assert wu_merged["count"] == 2

    # Ingesting a new message automatically invalidates cache via (count, max_id)
    pkg2 = NormalizedPackage(
        source_type="qq_direct",
        source_uri="synth://word_cache_2",
        package_sha256="wc_sha_2",
        account=pkg.account,
        conversation=pkg.conversation,
        members=pkg.members,
        window_start_ms=1700000004000,
        window_end_ms=1700000004000,
        messages=[
            NormalizedMessage(
                source_record_index=0, external_msg_id="m4", id_stability="stable",
                sender_uid="u2", sender_name_snapshot="Bob", timestamp_ms=1700000004000,
                msg_type="text", content_text="我也特别喜欢这个", reply_to_external_id=None,
                mentions=[], status="active", content_hash="h4",
                raw_payload_json='{"is_self": false}',
            ),
        ],
    )
    ingest_package(conn, pkg2, media_root=tmp_path / "media")
    wu_after = word_usage(conn, word="喜欢", conversation_ids=[cid], merge_variants=False)
    assert wu_after["count"] == 2
    conn.close()


def test_get_setting_and_tick_do_not_call_init_db_on_initialized_db(tmp_path: Path, monkeypatch) -> None:
    import chat_archive.scheduler as sched_mod

    db_path = tmp_path / "no_lock_churn.db"
    conn = connect_db(db_path)
    init_db(conn)

    calls = 0
    orig_init = sched_mod.init_db

    def _spy_init(c):
        nonlocal calls
        calls += 1
        return orig_init(c)

    monkeypatch.setattr(sched_mod, "init_db", _spy_init)
    sched_mod.set_setting(conn, "scheduler_enabled", True)
    assert sched_mod.get_setting(conn, "scheduler_enabled") is True
    sched = sched_mod.BackgroundScheduler(db_path=db_path, media_root=tmp_path / "media", data_dir=tmp_path)
    sched.tick_once()
    assert calls == 0
    conn.close()


def test_ingest_and_qq_media_index_report_progress_callbacks(tmp_path: Path) -> None:
    from chat_archive.collectors.qq_collector import QQMediaIndex

    nt_data = tmp_path / "nt_data"
    pic_dir = nt_data / "Pic" / "2026-12" / "Ori"
    pic_dir.mkdir(parents=True)
    img = pic_dir / "abcdef0123456789abcdef0123456789.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0testjpg")

    idx_events: list[tuple[str, int, int, str]] = []
    idx = QQMediaIndex(nt_data)
    idx.build(progress_cb=lambda st, cur, tot, det="": idx_events.append((st, cur, tot, det)))
    assert idx.resolve({"md5_hex": "abcdef0123456789abcdef0123456789"}) == img
    assert any(e[0] == "media_index" for e in idx_events)

    db_path = tmp_path / "prog.db"
    conn = connect_db(db_path)
    init_db(conn)
    pkg = NormalizedPackage(
        source_type="qq_direct",
        source_uri="synth://prog",
        package_sha256="prog_sha",
        account=NormalizedAccount(platform="qq", external_uid="100", nickname="Me"),
        conversation=NormalizedConversation(platform="qq", external_chat_id="g1", chat_type="group", title="ProgGroup"),
        members=[NormalizedMember(platform="qq", external_uid="u1", display_name="Alice")],
        window_start_ms=1700000001000,
        window_end_ms=1700000001000,
        messages=[
            NormalizedMessage(
                source_record_index=0, external_msg_id="pm1", id_stability="stable",
                sender_uid="u1", sender_name_snapshot="Alice", timestamp_ms=1700000001000,
                msg_type="image", content_text="[图片]", reply_to_external_id=None,
                mentions=[], status="active", content_hash="ph1",
                raw_payload_json='{"is_self": false}',
                media_refs=[
                    NormalizedMediaRef(
                        source_record_index=0, resource_index=0, media_type="image",
                        source_path=str(img), expected_present=True, file_size=img.stat().st_size,
                        source_key=str(img),
                    )
                ],
            )
        ],
    )
    ing_events: list[tuple[str, int, int]] = []
    res = ingest_package(
        conn,
        pkg,
        media_root=tmp_path / "media",
        progress_cb=lambda st, cur, tot, det="", **kw: ing_events.append((st, cur, tot)),
    )
    assert res["inserted_count"] == 1
    assert res["media_ready"] == 1
    stages = {e[0] for e in ing_events}
    assert "ingest" in stages and "media" in stages

    # Second ingest of same package hits preloaded existing_by_ext_id map cleanly without duplicate insert
    res2 = ingest_package(conn, pkg, media_root=tmp_path / "media")
    assert res2["inserted_count"] == 0 and res2["matched_existing_count"] == 1
    conn.close()


def test_backend_report_cache_hits_and_invalidates_on_data_or_rule_change(tmp_path: Path, monkeypatch) -> None:
    import chat_archive.reports as rep_mod
    from chat_archive.word_variants import add_custom_variant_merge

    db_path = tmp_path / "rep_cache.db"
    conn = connect_db(db_path)
    init_db(conn)
    pkg = NormalizedPackage(
        source_type="qq_direct",
        source_uri="synth://rep_cache",
        package_sha256="rc_sha_1",
        account=NormalizedAccount(platform="qq", external_uid="100", nickname="Me"),
        conversation=NormalizedConversation(platform="qq", external_chat_id="g1", chat_type="group", title="CacheGroup"),
        members=[NormalizedMember(platform="qq", external_uid="u1", display_name="Alice")],
        window_start_ms=1700000001000,
        window_end_ms=1700000002000,
        messages=[
            NormalizedMessage(
                source_record_index=0, external_msg_id="rm1", id_stability="stable",
                sender_uid="u1", sender_name_snapshot="Alice", timestamp_ms=1700000001000,
                msg_type="text", content_text="今天游戏真好玩", reply_to_external_id=None,
                mentions=[], status="active", content_hash="rh1",
                raw_payload_json='{"is_self": false}',
            ),
            NormalizedMessage(
                source_record_index=1, external_msg_id="rm2", id_stability="stable",
                sender_uid="u1", sender_name_snapshot="Alice", timestamp_ms=1700000002000,
                msg_type="text", content_text="明天电影也想看", reply_to_external_id=None,
                mentions=[], status="active", content_hash="rh2",
                raw_payload_json='{"is_self": false}',
            ),
        ],
    )
    ing = ingest_package(conn, pkg, media_root=tmp_path / "media")
    cid = int(ing["conversation_id"])

    compute_calls = 0
    orig_compute = rep_mod._compute_top_words

    def _spy_compute(*args, **kwargs):
        nonlocal compute_calls
        compute_calls += 1
        return orig_compute(*args, **kwargs)

    monkeypatch.setattr(rep_mod, "_compute_top_words", _spy_compute)

    r1 = rep_mod.generate_conversation_report(conn, cid, merge_variants=True)
    assert compute_calls == 1
    # Second identical call hits backend report cache without recomputing
    r2 = rep_mod.generate_conversation_report(conn, cid, merge_variants=True)
    assert compute_calls == 1
    assert r2["summary"]["total_messages"] == 2

    # Personal report also caches
    p1 = rep_mod.generate_personal_report(conn, merge_variants=True)
    assert compute_calls == 2
    p2 = rep_mod.generate_personal_report(conn, merge_variants=True)
    assert compute_calls == 2
    assert p1["summary"]["total_messages"] == p2["summary"]["total_messages"] == 2

    # Changing custom variant rules invalidates both caches automatically
    add_custom_variant_merge(conn, "游戏", ["游戏", "电影"])
    r3 = rep_mod.generate_conversation_report(conn, cid, merge_variants=True)
    assert compute_calls == 3
    assert any(w["word"] == "游戏" and w["count"] == 2 for w in r3["top_words"])

    # Ingesting new data invalidates cache automatically
    pkg2 = NormalizedPackage(
        source_type="qq_direct",
        source_uri="synth://rep_cache_2",
        package_sha256="rc_sha_2",
        account=pkg.account,
        conversation=pkg.conversation,
        members=pkg.members,
        window_start_ms=1700000003000,
        window_end_ms=1700000003000,
        messages=[
            NormalizedMessage(
                source_record_index=0, external_msg_id="rm3", id_stability="stable",
                sender_uid="u1", sender_name_snapshot="Alice", timestamp_ms=1700000003000,
                msg_type="text", content_text="后天继续开黑", reply_to_external_id=None,
                mentions=[], status="active", content_hash="rh3",
                raw_payload_json='{"is_self": false}',
            ),
        ],
    )
    ingest_package(conn, pkg2, media_root=tmp_path / "media")
    r4 = rep_mod.generate_conversation_report(conn, cid, merge_variants=True)
    assert compute_calls == 4
    assert r4["summary"]["total_messages"] == 3
    conn.close()


def test_wechat_group_prefix_v7_migration_and_hotword_filtering(tmp_path: Path) -> None:
    from chat_archive.message_text import strip_wechat_group_prefix
    from chat_archive.reports import generate_conversation_report, word_usage
    from chat_archive.search import get_conversation_messages, list_conversations, search_messages

    assert strip_wechat_group_prefix("wechat", "wxid_abc123456789:\n你好世界", "wxid_abc123456789") == "你好世界"
    assert strip_wechat_group_prefix("wechat", "259842273197@openim:\n开会了", "259842273197@openim") == "开会了"
    assert strip_wechat_group_prefix("wechat", "明天安排:\n买菜", "wxid_abc123456789") == "明天安排:\n买菜"

    db_path = tmp_path / "wx_v6_legacy.db"
    conn = connect_db(db_path)
    init_db(conn)
    # Simulate a legacy v6 DB where WeChat group messages were stored with '<sender_uid>:\n'
    conn.execute("DELETE FROM schema_migrations WHERE version > 6")
    raw_old_1 = json.dumps({
        "server_id": 9001, "local_id": 1, "shard": "m0", "local_type": 1,
        "is_self": False, "sender_uid": "wxid_synth_member_01", "timestamp_ms": 1700000001000,
        "msg_type": "text", "content_text": "wxid_synth_member_01:\n[捂脸][Facepalm]系统刚刚更新了",
    }, ensure_ascii=False, sort_keys=True)
    raw_old_2 = json.dumps({
        "server_id": 9002, "local_id": 2, "shard": "m0", "local_type": 1,
        "is_self": False, "sender_uid": "10000002@openim", "timestamp_ms": 1700000002000,
        "msg_type": "text", "content_text": "10000002@openim:\n活动请戳：#小程序://示例商城/demoapp123456 好吃",
    }, ensure_ascii=False, sort_keys=True)
    pkg_old = NormalizedPackage(
        source_type="wechat_direct",
        source_uri="synth://wx_legacy",
        package_sha256="wx_old_sha",
        account=NormalizedAccount(platform="wechat", external_uid="wxid_owner", nickname="Me"),
        conversation=NormalizedConversation(platform="wechat", external_chat_id="grp1@chatroom", chat_type="group", title="SynthGroup"),
        members=[
            NormalizedMember(platform="wechat", external_uid="wxid_synth_member_01", display_name="Alice"),
            NormalizedMember(platform="wechat", external_uid="10000002@openim", display_name="OpenIM"),
        ],
        window_start_ms=1700000001000,
        window_end_ms=1700000002000,
        messages=[
            NormalizedMessage(
                source_record_index=0, external_msg_id="9001", id_stability="stable",
                sender_uid="wxid_synth_member_01", sender_name_snapshot="Alice", timestamp_ms=1700000001000,
                msg_type="text", content_text="wxid_synth_member_01:\n[捂脸][Facepalm]系统刚刚更新了",
                reply_to_external_id=None, mentions=[], status="active",
                content_hash=sha256_text(raw_old_1), raw_payload_json=raw_old_1,
            ),
            NormalizedMessage(
                source_record_index=1, external_msg_id="9002", id_stability="stable",
                sender_uid="10000002@openim", sender_name_snapshot="OpenIM", timestamp_ms=1700000002000,
                msg_type="text", content_text="10000002@openim:\n活动请戳：#小程序://示例商城/demoapp123456 好吃",
                reply_to_external_id=None, mentions=[], status="active",
                content_hash=sha256_text(raw_old_2), raw_payload_json=raw_old_2,
            ),
        ],
    )
    ing1 = ingest_package(conn, pkg_old, media_root=tmp_path / "media")
    cid = int(ing1["conversation_id"])
    conn.execute("DELETE FROM schema_migrations WHERE version > 6")
    conn.commit()
    conn.close()

    # Re-open and run v7 migration
    conn2 = connect_db(db_path)
    init_db(conn2)
    assert conn2.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == CURRENT_SCHEMA_VERSION

    # Messages, sidebar preview, FTS search, and reports must be completely free of wxid/openim/emoji/miniprogram noise
    msgs = get_conversation_messages(conn2, cid)["items"]
    assert msgs[0]["content_text"] == "[捂脸][Facepalm]系统刚刚更新了"
    assert msgs[1]["content_text"] == "活动请戳：#小程序://示例商城/demoapp123456 好吃"
    convs = list_conversations(conn2)
    assert "openim" not in convs[0]["last_message"] and "wxid_" not in convs[0]["last_message"]
    assert search_messages(conn2, "wxid")["total"] == 0

    rep = generate_conversation_report(conn2, cid, merge_variants=True)
    words = {w["word"] for w in rep["top_words"]}
    assert not (words & {"wxid", "synth", "openim", "facepalm", "捂脸", "demoapp123456"})
    assert "更新" in words and "好吃" in words
    assert word_usage(conn2, word="wxid", conversation_ids=[cid])["count"] == 0

    # Re-archiving clean WeChat package must match existing rows cleanly with zero false 'edited' events
    raw_new_1 = json.dumps({
        "server_id": 9001, "local_id": 1, "shard": "m0", "local_type": 1,
        "is_self": False, "sender_uid": "wxid_synth_member_01", "timestamp_ms": 1700000001000,
        "msg_type": "text", "content_text": "[捂脸][Facepalm]系统刚刚更新了",
    }, ensure_ascii=False, sort_keys=True)
    pkg_new = NormalizedPackage(
        source_type="wechat_direct",
        source_uri="synth://wx_clean",
        package_sha256="wx_new_sha",
        account=pkg_old.account,
        conversation=pkg_old.conversation,
        members=pkg_old.members,
        window_start_ms=1700000001000,
        window_end_ms=1700000001000,
        messages=[
            NormalizedMessage(
                source_record_index=0, external_msg_id="9001", id_stability="stable",
                sender_uid="wxid_synth_member_01", sender_name_snapshot="Alice", timestamp_ms=1700000001000,
                msg_type="text", content_text="[捂脸][Facepalm]系统刚刚更新了",
                reply_to_external_id=None, mentions=[], status="active",
                content_hash=sha256_text(raw_new_1), raw_payload_json=raw_new_1,
            ),
        ],
    )
    ing2 = ingest_package(conn2, pkg_new, media_root=tmp_path / "media")
    assert ing2["matched_existing_count"] == 1
    assert ing2["changed_existing_count"] == 0
    conn2.close()
