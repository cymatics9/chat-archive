"""Milestone 3 tests: group interaction graph, high-energy analysis, cross-platform merge/unmerge, and local/cloud AI."""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from chat_archive.ai_engine import (
    CloudConfirmationRequiredError,
    execute_ai_task,
    preview_ai_task,
    save_ai_config,
)
from chat_archive.api import create_app
from chat_archive.db import connect_db, init_db
from chat_archive.identity import (
    generate_person_cross_platform_report,
    list_identity_candidates,
    merge_person_identities,
    remove_identity_from_person,
    unmerge_person,
)
from chat_archive.reports import generate_conversation_report
from chat_archive.search import get_message_context, search_messages
from chat_archive.time_range import LOCAL_TZ


def _seed_milestone3_dataset(db_path: Path) -> dict[str, Any]:
    conn = connect_db(db_path)
    init_db(conn)

    acc_wx = int(conn.execute("INSERT INTO accounts (platform, external_uid, nickname) VALUES ('wechat', 'me_wx', 'MeWX')").lastrowid)
    acc_qq = int(conn.execute("INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', 'me_qq', 'MeQQ')").lastrowid)

    # 1. Group conversation with replies, @mentions, rapid adjacency turns, and known facts
    grp_id = int(
        conn.execute(
            "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count) VALUES (?, 'qq', 'grp_m3', 'group', 'R&D Sync Group', 4)",
            (acc_qq,),
        ).lastrowid
    )
    b_grp = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'qce_file', 'm3_grp.json', 'sha_m3_grp', 'success', 'committed', 'not_needed')",
            (acc_qq, grp_id),
        ).lastrowid
    )

    t0 = int(datetime.datetime(2025, 10, 15, 21, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
    grp_msgs = [
        ("ext_1", "u_alice", "Alice", t0, "大家注意，研发周会改到每周三下午三点在星河会议室302举行。", None, []),
        ("ext_2", "u_bob", "Bob", t0 + 20_000, "@Alice 收到，星河会议室302的投影仪我来提前调试。", "ext_1", [{"uid": "u_alice", "name": "Alice"}]),
        ("ext_3", "u_carol", "Carol", t0 + 40_000, "顺便确认下预算：服务器采购预算上限是 48000 元，由张敏负责审批。", "ext_1", []),
        ("ext_4", "u_alice", "Alice", t0 + 60_000, "@Bob 多谢调试，另外请 Carol 周五前汇总性能压测报告。", None, [{"uid": "u_bob", "name": "Bob"}]),
        ("ext_5", "u_bob", "Bob", t0 + 75_000, "没问题，压测目标 QPS 至少达到 1500。", "ext_4", []),
        # Different hour burst
        ("ext_6", "u_carol", "Carol", t0 + 3_600_000, "夜间发布窗口定在周六凌晨 02:00。", None, []),
    ]
    msg_ids: list[int] = []
    for idx, (ext_id, suid, sname, ts, text, rep_id, mentions) in enumerate(grp_msgs):
        cur = conn.execute(
            """
            INSERT INTO messages (
                account_id, platform, conversation_id, external_msg_id, id_stability,
                source_batch_id, source_package_sha256, source_record_index,
                sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                content_text, reply_to_external_id, mentions_json, content_hash, raw_payload_json
            )
            VALUES (?, 'qq', ?, ?, 'stable', ?, 'sha_m3_grp', ?, ?, ?, ?, 'text', ?, ?, ?, ?, '{}')
            """,
            (acc_qq, grp_id, ext_id, b_grp, idx, suid, sname, ts, text, rep_id, json.dumps(mentions), f"hm3_{idx}"),
        )
        msg_ids.append(int(cur.lastrowid))

    # 2. Cross-platform DM conversations for the same friend (WeChat + QQ)
    wx_dm_id = int(
        conn.execute(
            "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title) VALUES (?, 'wechat', 'friend_wx_1', 'private', '小明(微信)')",
            (acc_wx,),
        ).lastrowid
    )
    qq_dm_id = int(
        conn.execute(
            "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title) VALUES (?, 'qq', 'friend_qq_1', 'private', '小明(QQ)')",
            (acc_qq,),
        ).lastrowid
    )
    b_wx = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'weflow_file', 'wx.json', 'sha_m3_wx', 'success', 'committed', 'not_needed')",
            (acc_wx, wx_dm_id),
        ).lastrowid
    )
    b_qq = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'qce_file', 'qq.json', 'sha_m3_qq', 'success', 'committed', 'not_needed')",
            (acc_qq, qq_dm_id),
        ).lastrowid
    )

    t_dm = int(datetime.datetime(2025, 11, 2, 20, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
    for idx, text in enumerate(["微信约周末爬青城山", "微信上发了高铁车次 G8521"]):
        conn.execute(
            """
            INSERT INTO messages (
                account_id, platform, conversation_id, external_msg_id, id_stability,
                source_batch_id, source_package_sha256, source_record_index,
                sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                content_text, content_hash, raw_payload_json
            )
            VALUES (?, 'wechat', ?, ?, 'stable', ?, 'sha_m3_wx', ?, 'friend_wx_1', '小明', ?, 'text', ?, ?, '{}')
            """,
            (acc_wx, wx_dm_id, f"wxm_{idx}", b_wx, idx, t_dm + idx * 60_000, text, f"hwxm_{idx}"),
        )
    for idx, text in enumerate(["QQ上传了行程表文档", "我回你 QQ 收到啦", "明年一月再去滑雪"]):
        sender = "me_qq" if idx == 1 else "friend_qq_1"
        ts_use = (
            int(datetime.datetime(2026, 1, 5, 10, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
            if idx == 2
            else t_dm + 120_000 + idx * 30_000
        )
        conn.execute(
            """
            INSERT INTO messages (
                account_id, platform, conversation_id, external_msg_id, id_stability,
                source_batch_id, source_package_sha256, source_record_index,
                sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                content_text, content_hash, raw_payload_json
            )
            VALUES (?, 'qq', ?, ?, 'stable', ?, 'sha_m3_qq', ?, ?, '小明', ?, 'text', ?, ?, '{}')
            """,
            (acc_qq, qq_dm_id, f"qqm_{idx}", b_qq, idx, sender, ts_use, text, f"hqqm_{idx}"),
        )

    conn.commit()
    conn.close()
    return {"grp_id": grp_id, "wx_dm_id": wx_dm_id, "qq_dm_id": qq_dm_id, "grp_msg_ids": msg_ids}


def test_group_interaction_graph_and_high_energy_analysis(tmp_path: Path) -> None:
    db_path = tmp_path / "m3_graph.db"
    ids = _seed_milestone3_dataset(db_path)
    conn = connect_db(db_path)
    try:
        rep = generate_conversation_report(conn, ids["grp_id"], year=2025)
        ig = rep["interaction_graph"]
        assert ig["total_interactions"] > 0
        assert len(ig["nodes"]) == 3
        edge_pairs = {(e["source"], e["target"]): e for e in ig["edges"]}
        # Bob replied (+3) and @mentioned (+2) Alice AND took an adjacent turn (+1)
        assert ("u_bob", "u_alice") in edge_pairs
        assert edge_pairs[("u_bob", "u_alice")]["reply_count"] >= 1
        assert edge_pairs[("u_bob", "u_alice")]["mention_count"] >= 1

        he = rep["high_energy_analysis"]
        assert len(he["peak_hours"]) >= 1
        assert he["peak_hours"][0]["hour"] == 21
        assert len(he["peak_days"]) == 1
        assert len(he["weekday_distribution"]) == 7
        assert len(he["weekday_hour_matrix"]) == 168
    finally:
        conn.close()


def test_cross_platform_identity_merge_annual_report_and_unmerge(tmp_path: Path) -> None:
    db_path = tmp_path / "m3_merge.db"
    ids = _seed_milestone3_dataset(db_path)
    conn = connect_db(db_path)
    try:
        cands = list_identity_candidates(conn)
        assert len(cands) == 2

        person = merge_person_identities(
            conn,
            "小明（合并）",
            [
                {"platform": "wechat", "external_uid": "friend_wx_1"},
                {"platform": "qq", "external_uid": "friend_qq_1"},
            ],
        )
        pid = int(person["id"])
        assert len(person["identities"]) == 2

        rep_2025 = generate_person_cross_platform_report(conn, pid, year=2025)
        assert rep_2025["summary"]["wechat_messages"] == 2
        assert rep_2025["summary"]["qq_messages"] == 2  # 3rd QQ message is in 2026!
        assert rep_2025["summary"]["total_messages"] == 4
        assert rep_2025["platform_breakdown"]["qq"]["self_messages"] == 1
        assert rep_2025["platform_breakdown"]["qq"]["peer_messages"] == 1

        rep_all = generate_person_cross_platform_report(conn, pid)
        assert rep_all["summary"]["total_messages"] == 5

        # Partial unlink -> still 1 identity left
        qq_ident_id = next(i["id"] for i in person["identities"] if i["platform"] == "qq")
        rm = remove_identity_from_person(conn, pid, qq_ident_id)
        assert rm["deleted_person"] is False

        # Full unmerge -> removes person cleanly; original WeChat & QQ conversations untouched!
        assert unmerge_person(conn, pid) is True
        assert int(conn.execute("SELECT COUNT(*) FROM conversations WHERE id IN (?, ?)", (ids["wx_dm_id"], ids["qq_dm_id"])).fetchone()[0]) == 2
        assert generate_conversation_report(conn, ids["wx_dm_id"])["summary"]["total_messages"] == 2
    finally:
        conn.close()


def test_ai_disabled_local_loopback_cloud_confirmation_and_citations(tmp_path: Path) -> None:
    db_path = tmp_path / "m3_ai.db"
    tok_path = tmp_path / "token.txt"
    ids = _seed_milestone3_dataset(db_path)

    app = create_app(db_path=db_path, media_root=tmp_path / "media", token_path=tok_path)
    client = TestClient(app)
    token = tok_path.read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}"}

    # 1. When AI is disabled by default -> core search/reports work normally, AI execute returns 400
    assert client.get(f"/reports/{ids['grp_id']}", headers=headers).status_code == 200
    assert client.get("/search?q=%E4%BC%9A%E8%AE%AE%E5%AE%A4", headers=headers).status_code == 200
    dis_res = client.post(
        "/ai/execute",
        json={"task_type": "semantic_qa", "params": {"conversation_id": ids["grp_id"], "question": "哪个会议室?"}},
        headers=headers,
    )
    assert dis_res.status_code == 400

    # 2. Local mode refuses non-loopback URLs
    bad_local = client.put(
        "/ai/config",
        json={"enabled": True, "provider_mode": "local", "local_base_url": "http://192.168.1.99:11434/v1"},
        headers=headers,
    )
    assert bad_local.status_code == 400

    # 3. Cloud confirmation gate: must preview first & require explicit one-time confirmation
    put_cloud = client.put(
        "/ai/config",
        json={
            "enabled": True,
            "provider_mode": "cloud",
            "cloud_base_url": "https://api.example.invalid/v1",
            "cloud_model": "demo-cloud",
            "cloud_api_key": "sk-secret-demo-12345",
        },
        headers=headers,
    )
    assert put_cloud.status_code == 200
    assert "sk-secret-demo-12345" not in put_cloud.text  # raw key NEVER exposed!

    qa_req = {"task_type": "semantic_qa", "params": {"conversation_id": ids["grp_id"], "question": "哪个会议室?"}}
    # Direct execute without confirmation -> 403 Forbidden
    assert client.post("/ai/execute", json=qa_req, headers=headers).status_code == 403

    # Preview issues confirm_token
    prev = client.post("/ai/preview", json=qa_req, headers=headers).json()
    assert prev["requires_confirmation"] is True
    assert prev["confirm_token"]

    # Forged confirm_token -> 403
    assert client.post("/ai/execute", json={**qa_req, "user_confirmed": True, "confirm_token": "forged"}, headers=headers).status_code == 403

    # Using valid confirm_token directly via execute_ai_task with mock poster -> succeeds once, then replay blocked!
    conn = connect_db(db_path)
    try:
        m0_id = ids["grp_msg_ids"][0]
        captured: list[dict[str, Any]] = []

        def fake_post(url: str, hdrs: dict[str, str], body: dict[str, Any], _timeout: float) -> dict[str, Any]:
            captured.append({"url": url, "headers": hdrs, "body": body})
            return {"choices": [{"message": {"content": f"研发周会在星河会议室302举行 [M{m0_id}]。"}}]}

        out = execute_ai_task(
            conn,
            task_type="semantic_qa",
            params=qa_req["params"],
            confirm_token=prev["confirm_token"],
            user_confirmed=True,
            http_post_fn=fake_post,
        )
        assert out["ok"] is True
        assert out["citation_count"] == 1
        assert out["citations"][0]["message_id"] == m0_id
        assert "星河会议室302" in out["citations"][0]["content_text"]

        # Replay of the SAME one-time confirm_token must fail!
        import pytest
        with pytest.raises(CloudConfirmationRequiredError):
            execute_ai_task(
                conn,
                task_type="semantic_qa",
                params=qa_req["params"],
                confirm_token=prev["confirm_token"],
                user_confirmed=True,
                http_post_fn=fake_post,
            )

        # Verify /messages/{id}/context returns surrounding messages & target flag
        ctx_res = client.get(f"/messages/{m0_id}/context?window=2", headers=headers)
        assert ctx_res.status_code == 200
        assert any(it["id"] == m0_id and it["is_target"] is True for it in ctx_res.json()["items"])
    finally:
        conn.close()
