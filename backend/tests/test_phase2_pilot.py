"""Stage 3 offline unit tests for Phase 2 pilot modules (WeFlow consumer, QCE API sync, gap detection)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from chat_archive.adapters.qce_api import QceAuthError, QceOfflineError
from chat_archive.db import DEFAULT_PROJECT_ROOT, connect_db, init_db
from chat_archive.ingest import ingest_path
from chat_archive.sync_health import get_conversation_sync_health
from chat_archive.sync_qce import sync_qce_incremental, sync_qce_window
from chat_archive.sync_weflow import consume_weflow_export_dir

SAMPLES = DEFAULT_PROJECT_ROOT / "samples"


class FakeQceClient:
    """In-memory mock of QCE local HTTP API reproducing QCE's pagination & cache quirks."""

    def __init__(
        self,
        *,
        self_uin: str = "10000001",
        self_uid: str = "u_self",
        self_name: str = "TestSelf",
        pages: list[list[dict[str, Any]]] | None = None,
        fail_on_page: int | None = None,
        fail_exc: Exception | None = None,
    ) -> None:
        self.self_info = {"uid": self_uid, "uin": self_uin, "nick": self_name}
        self.pages = pages or []
        self.fail_on_page = fail_on_page
        self.fail_exc = fail_exc
        self.calls: list[dict[str, Any]] = []

    def system_info(self) -> dict[str, Any]:
        if self.fail_on_page == 0 and self.fail_exc is not None:
            raise self.fail_exc
        return {"napcat": {"online": True, "selfInfo": self.self_info}}

    def fetch_messages_page(
        self,
        *,
        chat_type: int,
        peer_uid: str,
        start_time_ms: int | None,
        end_time_ms: int | None,
        page: int = 1,
        limit: int = 50,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "chat_type": chat_type,
                "peer_uid": peer_uid,
                "start_time_ms": start_time_ms,
                "end_time_ms": end_time_ms,
                "page": page,
                "limit": limit,
                "force_refresh": force_refresh,
            }
        )
        if self.fail_on_page == page and self.fail_exc is not None:
            raise self.fail_exc
        total_pages = max(1, len(self.pages))
        msgs = self.pages[page - 1] if 1 <= page <= len(self.pages) else []
        total_count = sum(len(p) for p in self.pages)
        # Reproduce QCE's real bug: page 2 cacheHit returns hasNext=False even when page 3 exists!
        has_next = page == 1 and total_pages > 1
        return {
            "messages": msgs,
            "totalCount": total_count,
            "currentPage": page,
            "totalPages": total_pages,
            "hasNext": has_next,
            "cacheHit": page > 1,
        }


def _napcat_msg(mid: str, ts_sec: int, text: str, sender_uid: str = "u_peer") -> dict[str, Any]:
    return {
        "msgId": mid,
        "msgSeq": mid,
        "msgTime": str(ts_sec),
        "msgType": 2,
        "chatType": 1,
        "peerUid": "u_peer",
        "peerName": "测试好友",
        "senderUid": sender_uid,
        "senderUin": "10000002",
        "sendNickName": "测试好友",
        "recallTime": "0",
        "elements": [{"elementType": 1, "textElement": {"content": text, "atType": 0}}],
    }


def _find_main_chatlab_json(folder: Path) -> Path:
    return next(
        p
        for p in folder.glob("*.json")
        if not p.name.endswith(".alpha-export.json")
        and not p.name.endswith(".media-manifest.json")
    )


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="private local samples/ directory not present")
def test_weflow_directory_consumer_defers_tmp_and_detects_gaps(tmp_path: Path) -> None:
    watch = tmp_path / "weflow_watch"
    watch.mkdir()

    wx_p1_dir = next(p for p in (SAMPLES / "wx-dm-part1").iterdir() if p.is_dir())
    wx_p2_dir = next(p for p in (SAMPLES / "wx-dm-part2").iterdir() if p.is_dir())
    p1_raw = json.loads(_find_main_chatlab_json(wx_p1_dir).read_text(encoding="utf-8"))
    meta = dict(p1_raw["meta"])
    members = list(p1_raw["members"])
    owner_id = str(meta["ownerId"])
    allowed_chat_id = next(str(m["platformId"]) for m in members if str(m["platformId"]) != owner_id)
    peer_member = next(m for m in members if str(m["platformId"]) == allowed_chat_id)

    # Copy real wx-dm-part1 into watch dir
    shutil.copytree(wx_p1_dir, watch / "pkg1")
    # Create an in-progress package with .tmp marker + truncated JSON
    in_prog = watch / "in_progress_pkg"
    in_prog.mkdir()
    (in_prog / "partial.chatlab.json").write_text('{"chatlab": {"version": "0.0.2"', encoding="utf-8")
    (in_prog / "partial.chatlab.json.tmp").write_text("writing", encoding="utf-8")

    conn = connect_db(tmp_path / "wf.db")
    init_db(conn)
    media_root = tmp_path / "media"

    res1 = consume_weflow_export_dir(
        conn, watch, media_root=media_root, allowed_chat_ids={allowed_chat_id}
    )
    assert res1["consumed_count"] == 1
    assert res1["consumed_batches"][0]["inserted_count"] == 146
    assert len(res1["deferred_incomplete"]) >= 1
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 146

    # Re-run without changes -> idempotent skip
    res2 = consume_weflow_export_dir(
        conn, watch, media_root=media_root, allowed_chat_ids={allowed_chat_id}
    )
    assert res2["consumed_count"] == 0
    assert len(res2["skipped_already_consumed"]) == 1

    # Add overlapping wx-dm-part2
    shutil.copytree(wx_p2_dir, watch / "pkg2")
    res3 = consume_weflow_export_dir(
        conn, watch, media_root=media_root, allowed_chat_ids={allowed_chat_id}
    )
    assert res3["consumed_count"] == 1
    assert res3["consumed_batches"][0]["inserted_count"] == 51
    assert res3["consumed_batches"][0]["matched_existing_count"] == 97
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 197

    conv_id = int(conn.execute("SELECT id FROM conversations").fetchone()[0])
    health = get_conversation_sync_health(conn, conv_id)
    assert health["gap_count"] == 0

    # Add a disconnected future package (gap > 60s after pkg2)
    future_dir = watch / "pkg3_future"
    future_dir.mkdir()
    future_json = {
        "chatlab": {"exportedAt": 1800000000, "generator": "alpha-engine", "version": "0.0.2"},
        "meta": meta,
        "members": members,
        "messages": [
            {
                "accountName": peer_member.get("accountName") or meta.get("name") or "Peer",
                "content": "未来窗口测试",
                "platformMessageId": "999999999999",
                "sender": allowed_chat_id,
                "timestamp": 1797500000,
                "type": 0,
            }
        ],
    }
    (future_dir / "future.chatlab.json").write_text(json.dumps(future_json, ensure_ascii=False), encoding="utf-8")
    res4 = consume_weflow_export_dir(
        conn, watch, media_root=media_root, allowed_chat_ids={allowed_chat_id}
    )
    assert res4["consumed_count"] == 1
    health2 = get_conversation_sync_health(conn, conv_id)
    assert health2["gap_count"] == 1
    assert health2["sync_status"] == "degraded"
    assert any(w["code"] == "COVERAGE_GAP" for w in health2["warnings"])
    conn.close()


def test_qce_pagination_partial_failure_auth_expired_and_overlap_recovery(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "qce_pilot.db")
    init_db(conn)
    media_root = tmp_path / "media"

    pages_w1 = [
        [_napcat_msg("101", 1760000100, "msg 1"), _napcat_msg("102", 1760000200, "msg 2")],
        [_napcat_msg("103", 1760000300, "msg 3")],
        [_napcat_msg("104", 1760000400, "msg 4")],
    ]

    # 1. Partial pagination failure on page 2 -> must NOT advance watermark or commit partial messages!
    bad_client = FakeQceClient(pages=pages_w1, fail_on_page=2, fail_exc=QceOfflineError("timeout on page 2"))
    fail_res = sync_qce_window(
        conn,
        bad_client,  # type: ignore[arg-type]
        chat_type=1,
        peer_uid="u_peer",
        window_start_ms=1760000000000,
        window_end_ms=1760000500000,
        title="测试好友",
        page_limit=2,
        media_root=media_root,
    )
    assert fail_res["ok"] is False
    assert fail_res["watermark_advanced"] is False
    assert fail_res["pages_fetched"] == 1
    assert fail_res["pages_expected"] == 3
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sync_windows WHERE scan_complete = 1").fetchone()[0] == 0
    cur = conn.execute("SELECT cursor_upper_bound_ms, sync_status, consecutive_failures FROM sync_cursors").fetchone()
    assert cur["cursor_upper_bound_ms"] is None
    assert cur["sync_status"] == "failed"
    assert cur["consecutive_failures"] == 1

    # 2. Auth expired (403) -> records auth_expired, watermark stays None
    auth_client = FakeQceClient(pages=pages_w1, fail_on_page=0, fail_exc=QceAuthError("TOKEN_EXPIRED"))
    auth_res = sync_qce_window(
        conn,
        auth_client,  # type: ignore[arg-type]
        chat_type=1,
        peer_uid="u_peer",
        window_start_ms=1760000000000,
        window_end_ms=1760000500000,
        title="测试好友",
        page_limit=2,
        media_root=media_root,
    )
    assert auth_res["ok"] is False
    assert auth_res["auth_expired"] is True
    conv_id = int(conn.execute("SELECT id FROM conversations").fetchone()[0])
    h_auth = get_conversation_sync_health(conn, conv_id)
    assert h_auth["sync_status"] == "auth_expired"
    assert any(w["code"] == "AUTH_EXPIRED" for w in h_auth["warnings"])

    # 3. Full recovery across all 3 pages (even though FakeQceClient sets hasNext=False on page 2!)
    ok_client = FakeQceClient(pages=pages_w1)
    ok_res = sync_qce_window(
        conn,
        ok_client,  # type: ignore[arg-type]
        chat_type=1,
        peer_uid="u_peer",
        window_start_ms=1760000000000,
        window_end_ms=1760000500000,
        title="测试好友",
        page_limit=2,
        media_root=media_root,
    )
    assert ok_res["ok"] is True
    assert ok_res["pages_fetched"] == 3
    assert ok_res["inserted_count"] == 4
    assert [c["force_refresh"] for c in ok_client.calls] == [True, False, False]
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 4

    # 4. Incremental overlap backfill: cursor is 1760000500000, overlap 200_000 -> starts at 1760000300000
    pages_w2 = [
        [
            _napcat_msg("103", 1760000300, "msg 3"),
            _napcat_msg("104", 1760000400, "msg 4"),
            _napcat_msg("105", 1760000600, "msg 5"),
        ]
    ]
    inc_client = FakeQceClient(pages=pages_w2)
    inc_res = sync_qce_incremental(
        conn,
        inc_client,  # type: ignore[arg-type]
        chat_type=1,
        peer_uid="u_peer",
        window_end_ms=1760000700000,
        overlap_ms=200_000,
        title="测试好友",
        page_limit=50,
        media_root=media_root,
    )
    assert inc_res["ok"] is True
    assert inc_client.calls[0]["start_time_ms"] == 1760000300000
    assert inc_res["inserted_count"] == 1
    assert inc_res["matched_existing_count"] == 2
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 5

    health_final = get_conversation_sync_health(conn, conv_id)
    assert health_final["gap_count"] == 0
    assert health_final["sync_status"] == "degraded"  # due to earlier incomplete scan_complete=0 record
    assert any(w["code"] == "INCOMPLETE_SCAN_WINDOWS" for w in health_final["warnings"])
    conn.close()


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="private local samples/ directory not present")
def test_cross_source_qce_file_then_api_produces_zero_false_edits(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "cross_src.db")
    init_db(conn)
    media_root = tmp_path / "media"

    # Import qq-dm-part1 file first
    ingest_path(conn, SAMPLES / "qq-dm-part1", media_root=media_root)
    dm_json_path = next((SAMPLES / "qq-dm-part1").glob("*.json"))
    dm_file = json.loads(dm_json_path.read_text(encoding="utf-8"))
    self_uin = str(conn.execute("SELECT external_uid FROM accounts LIMIT 1").fetchone()[0])
    first_msg = dm_file["messages"][0]
    mock_api_msg = _napcat_msg(
        str(first_msg["id"]),
        int(first_msg["timestamp"]) // 1000,
        first_msg["content"]["text"],
        sender_uid=first_msg["sender"]["uid"],
    )
    mock_api_msg["senderUin"] = str(first_msg["sender"].get("uin") or "10000002")
    mock_api_msg["peerUid"] = dm_file["chatInfo"]["peerUid"]
    client = FakeQceClient(self_uin=self_uin, pages=[[mock_api_msg]])
    res = sync_qce_window(
        conn,
        client,  # type: ignore[arg-type]
        chat_type=1,
        peer_uid=dm_file["chatInfo"]["peerUid"],
        window_start_ms=int(first_msg["timestamp"]),
        window_end_ms=int(first_msg["timestamp"]) + 1000,
        page_limit=50,
        media_root=media_root,
    )
    assert res["ok"] is True
    assert res["inserted_count"] == 0
    assert res["matched_existing_count"] == 1
    assert res["changed_existing_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM message_events").fetchone()[0] == 0
    conn.close()
