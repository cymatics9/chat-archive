"""Tests for v2.0 standalone collector decoding, v5 migration, search filters, heatmaps, and personal reports."""

from __future__ import annotations

import datetime
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from chat_archive.api import create_app, load_or_create_token
from chat_archive.collectors.qq_collector import decode_qq_40800
from chat_archive.db import CURRENT_SCHEMA_VERSION, connect_db, init_db, sha256_text
from chat_archive.export_html import collect_snapshot_export_data
from chat_archive.identity import generate_person_cross_platform_report, merge_person_identities
from chat_archive.ingest import ingest_package
from chat_archive.message_text import QQ_SYSTEM_NOTICE
from chat_archive.models import (
    NormalizedAccount,
    NormalizedConversation,
    NormalizedMediaRef,
    NormalizedMember,
    NormalizedMessage,
    NormalizedPackage,
)
from chat_archive.reports import generate_conversation_report, generate_personal_report
from chat_archive.scheduler import create_sync_job, execute_sync_job
from chat_archive.search import get_conversation_messages, get_message_context, list_conversation_senders, search_messages

CST = datetime.timezone(datetime.timedelta(hours=8))


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    val = int(n)
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_varint(field_num: int, val: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(val)


def _pb_bytes(field_num: int, payload: bytes | str) -> bytes:
    raw = payload.encode("utf-8") if isinstance(payload, str) else payload
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(raw)) + raw


def _pb_msg_body(*segments: bytes) -> bytes:
    return b"".join(_pb_bytes(40800, seg) for seg in segments)


def _ts_ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime.datetime(year, month, day, hour, minute, 0, tzinfo=CST).timestamp() * 1000)


def _seed_dual_platform_db(tmp_path: Path) -> tuple[Path, sqlite3.Connection, int, int]:
    db_path = tmp_path / "parity.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)

    # Create sample media file on disk
    sample_img = tmp_path / "sample.png"
    sample_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"testimg" * 4)

    wx_msgs_spec = [
        ("wx1", "self_wx", "我", _ts_ms(2025, 11, 20, 10, 5), "text", "微信跨年项目准备", True, None),
        ("wx2", "alice_wx", "Alice", _ts_ms(2025, 11, 20, 10, 8), "image", "[图片]", False, sample_img),
        ("wx3", "self_wx", "我", _ts_ms(2026, 3, 4, 21, 15), "text", "三月讨论发布方案", True, None),
        ("wx4", "alice_wx", "Alice", _ts_ms(2026, 3, 4, 21, 30), "voice", "[语音]", False, None),
        ("wx5", "alice_wx", "Alice", _ts_ms(2026, 3, 7, 14, 10), "text", "周末看电影吗", False, None),
    ]
    wx_msgs: list[NormalizedMessage] = []
    for idx, (mid, suid, sname, ts, mtype, txt, is_self, mfile) in enumerate(wx_msgs_spec):
        payload = json.dumps({"id": mid, "is_self": is_self, "txt": txt}, ensure_ascii=False)
        mrefs = (
            [
                NormalizedMediaRef(
                    source_record_index=idx,
                    resource_index=0,
                    media_type="image",
                    source_path=str(mfile),
                    expected_present=True,
                    source_key=str(mfile),
                )
            ]
            if mfile
            else []
        )
        wx_msgs.append(
            NormalizedMessage(
                source_record_index=idx,
                external_msg_id=mid,
                id_stability="stable",
                sender_uid=suid,
                sender_name_snapshot=sname,
                timestamp_ms=ts,
                msg_type=mtype,  # type: ignore[arg-type]
                content_text=txt,
                reply_to_external_id=None,
                mentions=[],
                status="active",
                content_hash=sha256_text(payload),
                raw_payload_json=payload,
                media_refs=mrefs,
            )
        )

    wx_pkg = NormalizedPackage(
        source_type="wechat_direct",
        source_uri="wechat://direct/self_wx/alice_wx",
        package_sha256=sha256_text("wx_pkg_v2"),
        account=NormalizedAccount(platform="wechat", external_uid="self_wx", nickname="我"),
        conversation=NormalizedConversation(
            platform="wechat", external_chat_id="alice_wx", chat_type="private", title="Alice(微信)", member_count=2
        ),
        members=[
            NormalizedMember(platform="wechat", external_uid="self_wx", display_name="我"),
            NormalizedMember(platform="wechat", external_uid="alice_wx", display_name="Alice"),
        ],
        messages=wx_msgs,
        window_start_ms=wx_msgs[0].timestamp_ms,
        window_end_ms=wx_msgs[-1].timestamp_ms,
    )
    wx_res = ingest_package(conn, wx_pkg, media_root=media_root)

    qq_msgs_spec = [
        ("100001", "u_self", "我QQ", _ts_ms(2025, 12, 31, 23, 50), "text", "跨年倒计时", True, None),
        ("100002", "u_alice", "AliceQQ", _ts_ms(2026, 1, 1, 0, 5), "text", "新年快乐！", False, None),
        ("100003", "u_self", "我QQ", _ts_ms(2026, 3, 4, 21, 45), "image", "[图片]", True, sample_img),
        ("100004", "u_alice", "AliceQQ", _ts_ms(2026, 6, 15, 9, 20), "file", "[文件: report.pdf]", False, None),
    ]
    qq_msgs: list[NormalizedMessage] = []
    for idx, (mid, suid, sname, ts, mtype, txt, is_self, mfile) in enumerate(qq_msgs_spec):
        payload = json.dumps({"id": mid, "is_self": is_self, "txt": txt}, ensure_ascii=False)
        mrefs = (
            [
                NormalizedMediaRef(
                    source_record_index=idx,
                    resource_index=0,
                    media_type="image",
                    source_path=str(mfile),
                    expected_present=True,
                    source_key=str(mfile),
                )
            ]
            if mfile
            else []
        )
        qq_msgs.append(
            NormalizedMessage(
                source_record_index=idx,
                external_msg_id=mid,
                id_stability="stable",
                sender_uid=suid,
                sender_name_snapshot=sname,
                timestamp_ms=ts,
                msg_type=mtype,  # type: ignore[arg-type]
                content_text=txt,
                reply_to_external_id=None,
                mentions=[],
                status="active",
                content_hash=sha256_text(payload),
                raw_payload_json=payload,
                media_refs=mrefs,
            )
        )

    qq_pkg = NormalizedPackage(
        source_type="qq_direct",
        source_uri="qq://direct/535700/private/u_alice",
        package_sha256=sha256_text("qq_pkg_v2"),
        account=NormalizedAccount(platform="qq", external_uid="535700", nickname="我QQ"),
        conversation=NormalizedConversation(
            platform="qq", external_chat_id="u_alice", chat_type="private", title="Alice(QQ)", member_count=2
        ),
        members=[
            NormalizedMember(platform="qq", external_uid="535700", display_name="我QQ"),
            NormalizedMember(platform="qq", external_uid="u_alice", display_name="AliceQQ"),
        ],
        messages=qq_msgs,
        window_start_ms=qq_msgs[0].timestamp_ms,
        window_end_ms=qq_msgs[-1].timestamp_ms,
    )
    qq_res = ingest_package(conn, qq_pkg, media_root=media_root)
    return db_path, conn, int(wx_res["conversation_id"]), int(qq_res["conversation_id"])


def test_qq_40800_protobuf_decoder_variants() -> None:
    # 1) Multi-segment text + mention + reply + image
    reply_seg = _pb_varint(45002, 7) + _pb_varint(47401, 987654321012345)
    at_seg = _pb_varint(45002, 1) + _pb_bytes(45101, "@Alice") + _pb_varint(45103, 2) + _pb_bytes(45105, "u_alice_123")
    text_seg = _pb_varint(45002, 1) + _pb_bytes(45101, "看看这张图")
    img_md5 = bytes.fromhex("a1b2c3d4e5f60718293a4b5c6d7e8f90")
    img_seg = _pb_varint(45002, 2) + _pb_bytes(45402, "A1B2C3D4E5F60718293A4B5C6D7E8F90.jpg") + _pb_bytes(45406, img_md5) + _pb_varint(45405, 12345)
    dec = decode_qq_40800(_pb_msg_body(reply_seg, at_seg, text_seg, img_seg))
    assert dec.reply_to_external_id == "987654321012345"
    assert len(dec.mentions) == 1 and dec.mentions[0]["uid"] == "u_alice_123"
    assert "看看这张图" in dec.content_text
    assert dec.msg_type == "text"
    assert len(dec.media_hints) == 1 and dec.media_hints[0]["md5_hex"] == img_md5.hex()

    # 2) Pure image
    dec_img = decode_qq_40800(_pb_msg_body(img_seg))
    assert dec_img.msg_type == "image" and dec_img.content_text == "[图片]"

    # 3) File, Voice, Video, Ark Card, Recall GrayTip
    dec_file = decode_qq_40800(_pb_msg_body(_pb_varint(45002, 3) + _pb_bytes(45402, "notes.pdf") + _pb_varint(45405, 999)))
    assert dec_file.msg_type == "file" and "notes.pdf" in dec_file.content_text
    dec_voice = decode_qq_40800(_pb_msg_body(_pb_varint(45002, 4) + _pb_bytes(45402, "v1.amr")))
    assert dec_voice.msg_type == "voice"
    dec_video = decode_qq_40800(_pb_msg_body(_pb_varint(45002, 5) + _pb_bytes(45402, "clip.mp4")))
    assert dec_video.msg_type == "video"
    dec_ark = decode_qq_40800(_pb_msg_body(_pb_varint(45002, 10) + _pb_bytes(47901, '{"prompt":"[分享] 测试卡片"}')))
    assert dec_ark.msg_type == "link" and "测试卡片" in dec_ark.content_text
    dec_recall = decode_qq_40800(_pb_msg_body(_pb_varint(45002, 8) + _pb_bytes(80900, "对方撤回了一条消息")))
    assert dec_recall.msg_type == "system" and dec_recall.recalled is True


def _qq_invitation_fixture() -> tuple[bytes, str]:
    inviter = "u_test_inviter_000000000"
    invitee = "u_test_invitee_000000000"
    inviter_data = _pb_bytes(1005, inviter) + _pb_bytes(1006, "甲方🙂")
    invitee_data = _pb_bytes(1005, invitee) + _pb_bytes(1006, "乙方")
    template = (
        f'<gtip align="center"><qq uin="{inviter}"/><nor txt="邀请"/>'
        f'<qq uin="{invitee}"/><nor txt="加入了群聊。"/></gtip>'
    )
    notice = _pb_varint(45002, 8) + _pb_bytes(48210, inviter_data) + _pb_bytes(48210, invitee_data)
    blob = _pb_msg_body(notice + _pb_bytes(48214, template))
    return blob, inviter_data.decode("utf-8", errors="ignore")


def test_qq_gray_tip_uses_explicit_template_and_never_shows_binary() -> None:
    blob, _ = _qq_invitation_fixture()
    decoded = decode_qq_40800(blob, msg_type_outer=5)
    assert decoded.msg_type == "system"
    assert decoded.content_text == "甲方🙂邀请乙方加入了群聊。"

    opaque = _pb_varint(45002, 8) + _pb_bytes(48210, _pb_bytes(1006, "不该出现在通知中的昵称"))
    assert decode_qq_40800(_pb_msg_body(opaque)).content_text == QQ_SYSTEM_NOTICE
    valid_text = opaque + _pb_bytes(45101, "群通知🙂")
    decoded = decode_qq_40800(_pb_msg_body(valid_text))
    assert (decoded.msg_type, decoded.content_text) == ("system", "群通知🙂")


def test_legacy_qq_gray_tip_reads_exact_cached_invitation_without_modifying_archive(tmp_path: Path) -> None:
    raw, legacy = _qq_invitation_fixture()
    timestamp = _ts_ms(2025, 7, 8, 23)
    with closing(connect_db(tmp_path / "archive.db")) as archive:
        init_db(archive)
        archive.execute("INSERT INTO accounts (id, platform, external_uid) VALUES (1, 'qq', '10001')")
        archive.execute(
            """INSERT INTO conversations (id, account_id, platform, external_chat_id, chat_type, title)
               VALUES (1, 1, 'qq', '20002', 'group', '测试群')"""
        )
        archive.execute(
            """INSERT INTO import_batches (id, account_id, conversation_id, source_type, source_uri,
                                          package_sha256, status, text_status)
               VALUES (1, 1, 1, 'qq_direct', 'fixture', 'sha', 'success', 'committed')"""
        )
        archive.execute(
            """INSERT INTO messages (id, account_id, platform, conversation_id, external_msg_id, id_stability,
                                     source_batch_id, source_package_sha256, source_record_index, sender_uid,
                                     timestamp_ms, msg_type, content_text, content_hash, raw_payload_json)
               VALUES (1, 1, 'qq', 1, '90001', 'stable', 1, 'sha', 0, 'SYSTEM', ?, 'system', ?, 'hash', '{}')""",
            (timestamp, legacy),
        )
        archive.commit()
        assert get_conversation_messages(archive, 1)["items"][0]["content_text"] == QQ_SYSTEM_NOTICE

        cache_dir = tmp_path / "collectors" / "qq" / "10001"
        cache_dir.mkdir(parents=True)
        with closing(sqlite3.connect(cache_dir / "nt_msg.db")) as source:
            source.execute(
                """CREATE TABLE group_msg_table ("40001" INTEGER, "40050" INTEGER, "40021" TEXT,
                                                  "40030" INTEGER, "40800" BLOB, "40011" INTEGER,
                                                  "40013" INTEGER)"""
            )
            source.execute("INSERT INTO group_msg_table VALUES (90001, ?, 'wrong group', 0, ?, 5, 3)",
                           (timestamp // 1000, raw))
            source.commit()
            assert get_conversation_messages(archive, 1)["items"][0]["content_text"] == QQ_SYSTEM_NOTICE
            source.execute("UPDATE group_msg_table SET \"40030\" = 20002")
            source.commit()

        expected = "甲方🙂邀请乙方加入了群聊。"
        assert get_conversation_messages(archive, 1)["items"][0]["content_text"] == expected
        assert search_messages(archive, "", conversation_id=1)["items"][0]["content_text"] == expected
        context = get_message_context(archive, 1)
        assert context is not None and context["items"][0]["content_text"] == expected
        export = collect_snapshot_export_data(archive, 1, tmp_path / "out")
        assert export["messages"][0]["content_text"] == expected
        assert archive.execute("SELECT content_text FROM messages").fetchone()[0] == legacy


def test_v4_to_v5_migration_preserves_rows_and_enables_direct_types(tmp_path: Path) -> None:
    from chat_archive.db import SCHEMA_PATH

    legacy_db = tmp_path / "legacy_v4.db"
    v4_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    v4_sql = v4_sql.replace(
        "'weflow_file', 'qce_file', 'qce_api', 'weflow_api', 'wechat_direct', 'qq_direct'",
        "'weflow_file', 'qce_file', 'qce_api', 'weflow_api'",
    ).replace(
        "'weflow_dir', 'qce_api', 'wechat_direct', 'qq_direct'",
        "'weflow_dir', 'qce_api'",
    )
    conn = sqlite3.connect(str(legacy_db))
    conn.row_factory = sqlite3.Row
    conn.executescript(v4_sql)
    conn.executescript(
        """
        INSERT INTO schema_migrations (version) VALUES (4);
        INSERT INTO accounts (id, platform, external_uid, nickname) VALUES (1, 'wechat', 'u1', 'Owner');
        INSERT INTO conversations (id, account_id, platform, external_chat_id, chat_type, title) VALUES (1, 1, 'wechat', 'peer1', 'private', 'Peer1');
        INSERT INTO import_batches (id, account_id, conversation_id, source_type, source_uri, package_sha256, total_records, inserted_count, status, text_status, media_status)
            VALUES (1, 1, 1, 'weflow_file', 'sample.json', 'sha1', 1, 1, 'success', 'committed', 'not_needed');
        INSERT INTO messages (id, account_id, platform, conversation_id, external_msg_id, id_stability, source_batch_id, source_package_sha256, source_record_index, sender_uid, sender_name_snapshot, timestamp_ms, msg_type, content_text, content_hash, raw_payload_json)
            VALUES (1, 1, 'wechat', 1, 'm1', 'stable', 1, 'sha1', 0, 'u1', 'Owner', 1763604300000, 'text', 'legacy message', 'h1', '{}');
        INSERT INTO sync_jobs (id, name, job_type) VALUES (1, 'Legacy Job', 'weflow_dir');
        """
    )
    conn.close()

    upgraded = connect_db(legacy_db)
    try:
        init_db(upgraded)
        ver = upgraded.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        assert ver == CURRENT_SCHEMA_VERSION
        assert upgraded.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
        assert upgraded.execute("SELECT COUNT(*) FROM sync_jobs").fetchone()[0] == 1
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []

        # New direct job_type & source_type must now be permitted
        job = create_sync_job(upgraded, {"name": "QQ Direct", "job_type": "qq_direct", "whitelist": [{"external_chat_id": "u_test"}]})
        assert job["job_type"] == "qq_direct"
    finally:
        upgraded.close()


def test_heatmap_click_filters_and_personal_report_consistency(tmp_path: Path) -> None:
    db_path, conn, wx_cid, qq_cid = _seed_dual_platform_db(tmp_path)
    try:
        for cid in (wx_cid, qq_cid):
            for yr in (None, 2026):
                rep = generate_conversation_report(conn, cid, year=yr)
                total = rep["summary"]["total_messages"]
                assert sum(d["count"] for d in rep["daily_heatmap"]) == total
                assert sum(p[2] for p in rep["high_energy_analysis"]["weekday_hour_matrix"]) == total
                # Every non-zero calendar heatmap date matches filtered conversation query
                for d_item in rep["daily_heatmap"]:
                    res = get_conversation_messages(conn, cid, year=yr, date=d_item["date"])
                    assert res["total"] == d_item["count"]
                # Every non-zero 7x24 heatmap slot matches filtered conversation query
                for wd, hr, cnt in rep["high_energy_analysis"]["weekday_hour_matrix"]:
                    if cnt > 0:
                        res = get_conversation_messages(conn, cid, year=yr, weekday=wd, hour=hr)
                        assert res["total"] == cnt

        # Sender, msg_type, has_media, and filter-only global search
        senders = list_conversation_senders(conn, wx_cid)
        assert len(senders) == 2
        assert get_conversation_messages(conn, wx_cid, has_media=True)["total"] == 1
        assert get_conversation_messages(conn, wx_cid, msg_type="voice")["total"] == 1
        assert get_conversation_messages(conn, wx_cid, sender_uid="self_wx")["total"] == 2
        assert search_messages(conn, "", platform="qq", year=2026, weekday=0, hour=9)["total"] == 1

        # Personal report (all / wechat / qq)
        p_all = generate_personal_report(conn, year=2026)
        assert p_all["summary"]["total_messages"] == 6
        assert sum(d["count"] for d in p_all["daily_heatmap"]) == 6
        assert sum(x[2] for x in p_all["high_energy_analysis"]["weekday_hour_matrix"]) == 6
        assert p_all["platform_breakdown"]["wechat"]["messages"] == 3
        assert p_all["platform_breakdown"]["qq"]["messages"] == 3

        p_qq = generate_personal_report(conn, platform="qq", year=2026)
        assert p_qq["summary"]["total_messages"] == 3
        assert len(p_qq["top_private_chats"]) == 1

        # Cross-platform report available_years (tests sqlite unixepoch fix!) & msg_type_distribution
        merged = merge_person_identities(
            conn,
            "Alice Merged",
            [
                {"platform": "wechat", "external_uid": "alice_wx"},
                {"platform": "qq", "external_uid": "u_alice"},
            ],
        )
        m_rep = generate_person_cross_platform_report(conn, merged["id"])
        assert m_rep["available_years"] == [2025, 2026]
        assert m_rep["summary"]["msg_type_distribution"]["text"] == 5

        # API endpoints check
        tok_path = tmp_path / "tok.txt"
        app = create_app(db_path=db_path, media_root=tmp_path / "media", token_path=tok_path)
        token = load_or_create_token(tok_path)
        hdrs = {"Authorization": f"Bearer {token}"}
        client = TestClient(app)
        assert client.get("/api/collectors/status", headers=hdrs).status_code == 200
        rp = client.get("/api/reports/personal?year=2026", headers=hdrs)
        assert rp.status_code == 200 and rp.json()["summary"]["total_messages"] == 6
        sp = client.get(f"/api/conversations/{wx_cid}/senders", headers=hdrs)
        assert sp.status_code == 200 and len(sp.json()["items"]) == 2
        srch = client.get("/api/search?platform=qq&year=2026&msg_type=file", headers=hdrs)
        assert srch.status_code == 200 and srch.json()["total"] == 1
    finally:
        conn.close()


def test_direct_scheduler_job_execution_with_mock_collector(tmp_path: Path) -> None:
    db_path = tmp_path / "sched_v2.db"
    media_root = tmp_path / "media"
    export_dir = tmp_path / "auto_exports"
    conn = connect_db(db_path)
    init_db(conn)
    try:
        class _FakeWeChatCollector:
            def build_normalized_package(self, ext_id, ctype, **kwargs):
                ts = _ts_ms(2026, 7, 1, 12, 0)
                payload = json.dumps({"id": "wx_s1", "is_self": True}, ensure_ascii=False)
                return NormalizedPackage(
                    source_type="wechat_direct",
                    source_uri=f"wechat://direct/self/{ext_id}",
                    package_sha256=sha256_text(f"{ext_id}_{ts}"),
                    account=NormalizedAccount(platform="wechat", external_uid="self", nickname="Self"),
                    conversation=NormalizedConversation(
                        platform="wechat", external_chat_id=ext_id, chat_type=ctype, title="SchedFriend", member_count=2
                    ),
                    members=[],
                    messages=[
                        NormalizedMessage(
                            source_record_index=0,
                            external_msg_id="wx_s1",
                            id_stability="stable",
                            sender_uid="self",
                            sender_name_snapshot="Self",
                            timestamp_ms=ts,
                            msg_type="text",
                            content_text="定时直连归档测试",
                            reply_to_external_id=None,
                            mentions=[],
                            status="active",
                            content_hash=sha256_text(payload),
                            raw_payload_json=payload,
                            media_refs=[],
                        )
                    ],
                    window_start_ms=ts,
                    window_end_ms=ts,
                )

        job = create_sync_job(
            conn,
            {
                "name": "微信直连任务",
                "job_type": "wechat_direct",
                "whitelist": [{"external_chat_id": "wx_friend_1", "chat_type": "private", "title": "SchedFriend"}],
                "auto_export_enabled": True,
                "auto_export_dir": str(export_dir),
                "auto_export_formats": ["json"],
            },
        )
        run = execute_sync_job(
            conn,
            job["id"],
            media_root=media_root,
            data_dir=tmp_path,
            collector_provider=lambda _plat: _FakeWeChatCollector(),
        )
        assert run["status"] == "ok"
        assert run["inserted_messages"] == 1
        assert run["exports_generated"] == 1
        assert list(export_dir.rglob("*.json"))
    finally:
        conn.close()


def test_bookmarks_and_last_message_upgrade(tmp_path: Path) -> None:
    db_path, conn, wx, qq = _seed_dual_platform_db(tmp_path)
    with closing(conn):
        conn.execute("DROP TABLE message_bookmarks")
        conn.execute("UPDATE messages SET timestamp_ms=1000 WHERE conversation_id=?", (wx,))
        rows = conn.execute("SELECT id FROM messages WHERE conversation_id=? ORDER BY id", (wx,)).fetchall()
        mid = rows[-1][0]
        conn.execute("UPDATE messages SET content_text='最后一行' WHERE id=?", (mid,))
        conn.commit()
        init_db(conn)
        token_path = tmp_path / "token.txt"
        app = create_app(db_path=db_path, media_root=tmp_path / "media", token_path=token_path)
        headers = {"Authorization": f"Bearer {load_or_create_token(token_path)}"}
        client = TestClient(app)
        assert client.get("/api/bookmarks").status_code == 401
        endpoint = f"/api/bookmarks/{mid}"
        assert client.post(endpoint).status_code == 401
        conversations = client.get("/api/conversations", headers=headers).json()["items"]
        assert next(c for c in conversations if c["id"] == wx)["last_message"] == "最后一行"
        for _ in range(2):
            assert client.post(endpoint, headers=headers).json() == {"saved": True}
        init_db(conn)
        assert [b["id"] for b in client.get("/api/bookmarks", headers=headers).json()["items"]] == [mid]
        pos = client.get(f"/api/messages/{mid}/position", headers=headers).json()
        assert pos == {"conversation_id": wx, "position": len(rows) - 1}
        assert client.post("/api/bookmarks/9999999", headers=headers).status_code == 404
        assert client.delete(endpoint, headers=headers).json() == {"saved": False}
        assert client.get("/api/bookmarks", headers=headers).json()["items"] == []
        assert conn.execute("SELECT content_text FROM messages WHERE id=?", (mid,)).fetchone()[0] == "最后一行"


def test_direct_relationships_include_both_directions_and_ignore_nearby_turns() -> None:
    from chat_archive.reports import _build_interaction_graph
    stats = {u: {"display_name": u, "sender_uid": u, "message_count": 1, "char_count": 1} for u in "abc"}
    rows = [{"external_msg_id": str(i), "sender_uid": who, "timestamp_ms": 1000 + i,
             "msg_type": "text", "reply_to_external_id": reply,
             "mentions_json": json.dumps([{"uid": mention}] if mention else [])}
            for i, (who, reply, mention) in enumerate([
                ("a", None, None), ("b", "0", None), ("c", None, None), ("a", None, "b")])]
    graph = _build_interaction_graph(rows=rows, sender_stats=stats)
    assert graph["direct_ranking"] == [{"source": "a", "target": "b", "source_name": "a",
                                        "target_name": "b", "replies": 1, "mentions": 1}]
    assert len(graph["edges"]) > 2
