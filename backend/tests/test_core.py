"""Unit and integration tests for adapters, identity rules, ingestion, API, and export."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from chat_archive.adapters import discover_package_json_files, parse_export_file
from chat_archive.api import create_app
from chat_archive.db import connect_db, init_db
from chat_archive.export_html import export_portable_html
from chat_archive.ingest import ingest_path
from chat_archive.reports import generate_conversation_report
from chat_archive.search import search_messages
from fallback_fixtures import ensure_fallback_fixtures


def _make_sample_chatlab_dir(root: Path, *, title: str = "DemoFriend", chat_type: str = "private") -> Path:
    pkg_dir = root / "chatlab_pkg"
    media_dir = pkg_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    # 1 referenced image + 1 orphan image
    (media_dir / "img_1.png").write_bytes(b"\x89PNG\r\n\x1a\nDEMO1")
    (media_dir / "orphan.png").write_bytes(b"\x89PNG\r\n\x1a\nORPHAN")
    # Manifest with 1 referenced image (message index 3) and stale .alpha-export.json that discover_package_json_files ignores
    manifest = {
        "items": [
            {
                "message_index_1based": 3,
                "status": "included",
                "relative_path": "media/img_1.png",
                "media_type": "image",
            }
        ]
    }
    (pkg_dir / f"{title}.media-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (pkg_dir / ".alpha-export.json").write_text("{}", encoding="utf-8")
    data = {
        "chatlab": {"exportedAt": 1796960000, "generator": "test", "version": "0.0.2"},
        "meta": {"name": title, "ownerId": "wxid_owner_demo", "platform": "weixin", "type": chat_type},
        "members": [
            {"accountName": "Me", "platformId": "wxid_owner_demo"},
            {"accountName": title, "platformId": "wxid_peer_demo"},
        ],
        "messages": [
            {"accountName": title, "content": "准备模拟测试", "platformMessageId": "20001", "sender": "wxid_peer_demo", "timestamp": 1760000000, "type": 0},
            {"accountName": title, "content": "同秒第二条", "platformMessageId": "20002", "sender": "wxid_peer_demo", "timestamp": 1760000000, "type": 0},
            {"accountName": title, "content": "media/img_1.png", "platformMessageId": "20003", "sender": "wxid_peer_demo", "timestamp": 1760000060, "type": 1},
        ],
    }
    (pkg_dir / f"{title}.chatlab.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return pkg_dir


def _make_sample_qce_dir(root: Path, *, title: str = "示例技术交流群") -> Path:
    pkg_dir = root / "qce_pkg"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "metadata": {"name": "QQChatExporter", "version": "1.0"},
        "chatInfo": {"name": f"{title}_part2", "type": "group", "peerUid": "90000001"},
        "statistics": {"totalMessages": 2},
        "messages": [
            {
                "id": "5001",
                "timestamp": 1760000100000,
                "sender": {"uid": "u_mask****01", "uin": "10001", "name": "成员甲"},
                "type": "text",
                "content": {"text": "收到模拟测试安排"},
            },
            {
                "id": "5002",
                "timestamp": 1760000200000,
                "sender": {"uid": "u_mask****02", "uin": "10002", "name": "成员乙"},
                "type": "text",
                "content": {
                    "text": "@成员甲 好的",
                    "elements": [
                        {"type": "reply", "data": {"messageId": "5001"}},
                        {"type": "at", "data": {"uid": "u_mask****01", "name": "成员甲"}},
                    ],
                },
            },
        ],
    }
    (pkg_dir / "group_part2.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return pkg_dir


def test_discover_ignores_stale_alpha_export_and_manifests(tmp_path: Path) -> None:
    pkg_dir = _make_sample_chatlab_dir(tmp_path, title="DemoFriend")
    files = discover_package_json_files(pkg_dir)
    assert len(files) == 1
    assert files[0].name == "DemoFriend.chatlab.json"


def test_qce_adapter_strips_part_suffix_and_preserves_masked_uid(tmp_path: Path) -> None:
    pkg_dir = _make_sample_qce_dir(tmp_path, title="示例技术交流群")
    files = discover_package_json_files(pkg_dir)
    assert len(files) == 1
    pkg = parse_export_file(files[0])
    assert pkg.conversation.title == "示例技术交流群"
    assert any("****" in m.sender_uid for m in pkg.messages)
    assert any(m.reply_to_external_id for m in pkg.messages)
    assert any(m.mentions for m in pkg.messages)


def test_weflow_adapter_maps_media_by_index_and_detects_orphans(tmp_path: Path) -> None:
    pkg_dir = _make_sample_chatlab_dir(tmp_path, title="DemoFriend")
    files = discover_package_json_files(pkg_dir)
    pkg = parse_export_file(files[0])
    assert len(pkg.orphan_files) == 1
    assert sum(len(m.media_refs) for m in pkg.messages) == 1
    # Same-second distinct IDs preserved
    ts_list = [m.timestamp_ms for m in pkg.messages]
    assert len(ts_list) > len(set(ts_list))


def test_fallback_identity_rules(tmp_path: Path) -> None:
    fixtures = ensure_fallback_fixtures()
    db_path = tmp_path / "fb.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)

    # First import of p1: 3 fallback records (including 2 identical same-second messages)
    b1 = ingest_path(conn, fixtures["p1"], media_root=media_root)[0]
    assert b1["total_records"] == 3
    assert b1["inserted_count"] == 3
    assert b1["ambiguous_count"] == 3
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3

    # Repeat import of EXACT same p1 package: idempotent by (package_sha256, source_record_index)
    b2 = ingest_path(conn, fixtures["p1"], media_root=media_root)[0]
    assert b2["is_repeat_package"] is True
    assert b2["inserted_count"] == 0
    assert b2["matched_existing_count"] == 3
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3

    # Cross-package import of p2: never collapse fallback records by (ts, text)
    b3 = ingest_path(conn, fixtures["p2"], media_root=media_root)[0]
    assert b3["is_repeat_package"] is False
    assert b3["inserted_count"] == 2
    assert b3["ambiguous_count"] == 2
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 5
    conn.close()


def test_changed_existing_creates_edit_event(tmp_path: Path) -> None:
    # Build two packages with same stable external_msg_id but modified content
    p1 = tmp_path / "pkg1.chatlab.json"
    p2 = tmp_path / "pkg2.chatlab.json"
    base = {
        "chatlab": {"exportedAt": 1796960000, "generator": "test", "version": "0.0.2"},
        "meta": {"name": "edit-test", "ownerId": "o1", "platform": "weixin", "type": "private"},
        "members": [{"accountName": "Me", "platformId": "o1"}, {"accountName": "U", "platformId": "u1"}],
        "messages": [
            {"accountName": "U", "content": "原消息", "platformMessageId": "10001", "sender": "u1", "timestamp": 1760000000, "type": 0}
        ],
    }
    p1.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    base2 = json.loads(json.dumps(base))
    base2["messages"][0]["content"] = "修改后的消息"
    p2.write_text(json.dumps(base2, ensure_ascii=False), encoding="utf-8")

    conn = connect_db(tmp_path / "edit.db")
    init_db(conn)
    ingest_path(conn, p1, media_root=tmp_path / "media")
    r2 = ingest_path(conn, p2, media_root=tmp_path / "media")[0]
    assert r2["changed_existing_count"] == 1
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    assert conn.execute("SELECT content_text FROM messages").fetchone()[0] == "原消息"
    ev = conn.execute("SELECT event_type, before_content, after_content FROM message_events").fetchone()
    assert ev["event_type"] == "edited"
    assert ev["before_content"] == "原消息"
    assert ev["after_content"] == "修改后的消息"
    conn.close()


def test_api_auth_search_report_and_export(tmp_path: Path) -> None:
    db_path = tmp_path / "api.db"
    media_root = tmp_path / "media"
    tok_path = tmp_path / "token.txt"
    tok_path.write_text("secret-test-token", encoding="utf-8")

    conn = connect_db(db_path)
    init_db(conn)
    wx_dir = _make_sample_chatlab_dir(tmp_path / "src_wx", title="示例微信群", chat_type="group")
    qq_dir = _make_sample_qce_dir(tmp_path / "src_qq", title="示例QQ群")
    ingest_path(conn, wx_dir, media_root=media_root)
    ingest_path(conn, qq_dir, media_root=media_root)
    convs = conn.execute("SELECT id FROM conversations ORDER BY id").fetchall()
    conv_id = int(convs[0]["id"])
    # Search and report sanity check
    res = search_messages(conn, "模拟测试")
    assert res["total"] >= 1
    rep = generate_conversation_report(conn, conv_id)
    assert rep["summary"]["total_messages"] > 0
    out_dir = tmp_path / "portable"
    export_portable_html(conn, conv_id, out_dir, media_root=media_root)
    conn.close()

    # Check static portable bundle (ignore echarts size if frontend not yet installed during early test)
    assert (out_dir / "index.html").is_file()
    assert (out_dir / "data.js").is_file()

    app = create_app(db_path=db_path, media_root=media_root, token_path=tok_path)
    client = TestClient(app)

    assert client.get("/conversations").status_code == 401
    r_ok = client.get("/conversations", headers={"Authorization": "Bearer secret-test-token"})
    assert r_ok.status_code == 200
    assert len(r_ok.json()["items"]) == 2
