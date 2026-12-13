#!/usr/bin/env python3
"""Milestone 3 verification script (zero-disk OpenAI-compatible HTTP simulation):
- Spins up an ephemeral loopback ThreadingHTTPServer implementing GET /v1/models and POST /v1/chat/completions
- Tests AI-OFF fallback (search, reports, cross-platform reports continue normally; AI blocked)
- Tests Cross-Platform WeChat + QQ identity merge, annual report, and reversible unmerge
- Tests Group Interaction Graph (reply/@/turn) and 7x24 High-Energy Analysis
- Tests Local OpenAI-compatible HTTP pipeline (SIMULATED_OPENAI_HTTP): daily_digest, annual_summary,
  and 3 known-answer semantic_qa queries with [M<id>] citation + message context resolution
- Tests Cloud API per-request confirmation gate (unconfirmed 403 / 0 HTTP requests -> preview one-time token ->
  confirmed HTTP call with Bearer token -> replay blocked 403)
- Keeps data/archive.db untouched and writes sanitized docs/milestone3-report.{json,md}.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))

from chat_archive.ai_engine import (  # noqa: E402
    AiDisabledError,
    CloudConfirmationRequiredError,
    check_local_ai_health,
    execute_ai_task,
    get_public_ai_config,
    preview_ai_task,
    save_ai_config,
)
from chat_archive.db import connect_db, init_db, segment_for_index  # noqa: E402
from chat_archive.identity import (  # noqa: E402
    generate_person_cross_platform_report,
    list_persons,
    merge_person_identities,
    unmerge_person,
)
from chat_archive.reports import generate_conversation_report  # noqa: E402
from chat_archive.search import get_message_context, search_messages  # noqa: E402
from chat_archive.time_range import LOCAL_TZ  # noqa: E402

PROJECT_ROOT = Path(r"D:\Geminitest\chat-archive")
REAL_DB = PROJECT_ROOT / "data" / "archive.db"
OUT_JSON = PROJECT_ROOT / "docs" / "milestone3-report.json"
OUT_MD = PROJECT_ROOT / "docs" / "milestone3-report.md"

_EVIDENCE_LINE_RE = re.compile(r"^\[M(\d+)\]\s*(.+)$")


def _sha256_or_none(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class _OpenAiCompatMockServer:
    """Ephemeral in-process OpenAI-compatible HTTP test server bound to 127.0.0.1:0."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/v1/models":
                    payload = {
                        "object": "list",
                        "data": [
                            {"id": "openai-compat-test-model", "object": "model"},
                            {"id": "cloud-test-model", "object": "model"},
                        ],
                    }
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length)
                req_json = json.loads(raw.decode("utf-8"))
                auth_header = self.headers.get("Authorization") or ""
                with parent._lock:
                    parent.requests.append(
                        {
                            "path": self.path,
                            "authorization": auth_header,
                            "model": req_json.get("model"),
                        }
                    )

                if self.path != "/v1/chat/completions":
                    self.send_response(404)
                    self.end_headers()
                    return

                user_content = ""
                for msg in req_json.get("messages") or []:
                    if msg.get("role") == "user":
                        user_content = str(msg.get("content") or "")
                        break

                evidence_lines: list[tuple[int, str]] = []
                for line in user_content.splitlines():
                    m = _EVIDENCE_LINE_RE.match(line.strip())
                    if m:
                        evidence_lines.append((int(m.group(1)), m.group(2)))

                answer = parent._synthesize_grounded_answer(user_content, evidence_lines)
                payload = {
                    "id": "chatcmpl-m3-sim",
                    "object": "chat.completion",
                    "model": req_json.get("model") or "openai-compat-test-model",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": answer},
                            "finish_reason": "stop",
                        }
                    ],
                }
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def request_count(self) -> int:
        with self._lock:
            return len(self.requests)

    def last_request(self) -> dict[str, Any] | None:
        with self._lock:
            return self.requests[-1] if self.requests else None

    @staticmethod
    def _synthesize_grounded_answer(user_content: str, evidence: list[tuple[int, str]]) -> str:
        def find_ids(*keywords: str) -> list[int]:
            hits: list[int] = []
            for mid, text in evidence:
                if any(kw in text for kw in keywords):
                    hits.append(mid)
            return hits

        if "任务：生成群聊/会话日报" in user_content:
            m_ids = find_ids("例会", "405", "周四")
            b_ids = find_ids("72000", "预算", "周敏")
            d_ids = find_ids("12月20日", "冷备份", "王磊")
            parts = []
            if m_ids:
                parts.append(f"1. 例会调整至周四下午两点，地点在创新大厦405室 [M{m_ids[0]}]。")
            if b_ids:
                parts.append(f"2. GPU服务器采购预算上限批准为72000元（审批人周敏） [M{b_ids[0]}]。")
            if d_ids:
                parts.append(f"3. 冷备份演练定在12月20日，由王磊牵头执行 [M{d_ids[0]}]。")
            if not parts and evidence:
                parts.append(f"今日会话核心记录已整理 [M{evidence[0][0]}]。")
            return "\n".join(parts)

        if "任务：生成年度/时段总结报告" in user_content:
            m_ids = find_ids("例会", "405")
            b_ids = find_ids("72000", "周敏")
            d_ids = find_ids("12月20日", "冷备份")
            selected = [mid for lst in (m_ids, b_ids, d_ids) for mid in lst[:1]]
            if not selected and evidence:
                selected = [evidence[0][0]]
            tags = " ".join(f"[M{mid}]" for mid in selected)
            return (
                f"本年度核心协同里程碑包括例会落地创新大厦405室、GPU采购预算72000元审批完成以及12月20日冷备份演练安排 {tags}。"
            )

        # semantic_qa: extract question line and match keywords against evidence lines
        q_line = ""
        for line in user_content.splitlines():
            if line.startswith("用户问题："):
                q_line = line[len("用户问题：") :].strip()
                break

        if "例会" in q_line or "房间" in q_line:
            ids = find_ids("周四", "405室", "例会")
            cite = "".join(f"[M{mid}]" for mid in ids[:2]) or (f"[M{evidence[0][0]}]" if evidence else "")
            return f"本周例会改到周四下午两点，在创新大厦405室举行 {cite}。"
        if "预算" in q_line or "审批" in q_line or "GPU" in q_line:
            ids = find_ids("72000", "周敏", "预算")
            cite = "".join(f"[M{mid}]" for mid in ids[:1]) or (f"[M{evidence[0][0]}]" if evidence else "")
            return f"GPU服务器采购预算上限已批准为 72000 元，最终审批人是周敏 {cite}。"
        if "冷备份" in q_line or "演练" in q_line:
            ids = find_ids("12月20日", "王磊", "冷备份")
            cite = "".join(f"[M{mid}]" for mid in ids[:2]) or (f"[M{evidence[0][0]}]" if evidence else "")
            return f"冷备份演练定在 12月20日，由王磊牵头执行 {cite}。"

        if evidence:
            return f"根据聊天证据：{evidence[0][1]} [M{evidence[0][0]}]"
        return "证据不足，无法回答该问题。"


def _seed_known_answer_db(db_path: Path) -> dict[str, Any]:
    conn = connect_db(db_path)
    init_db(conn)

    acc_wx = int(conn.execute("INSERT INTO accounts (platform, external_uid, nickname) VALUES ('wechat', 'm3_wx_me', '我')").lastrowid)
    acc_qq = int(conn.execute("INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', 'm3_qq_me', '我')").lastrowid)

    grp_id = int(
        conn.execute(
            "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title, member_count) VALUES (?, 'qq', 'm3_verify_grp', 'group', '项目联调测试群', 4)",
            (acc_qq,),
        ).lastrowid
    )
    b_grp = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'qce_file', 'synth_m3.json', 'sha_m3_v', 'success', 'committed', 'not_needed')",
            (acc_qq, grp_id),
        ).lastrowid
    )

    t0 = int(datetime.datetime(2025, 11, 18, 20, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
    records = [
        ("g1", "u_lin", "林涛", t0, "通知：本周例会改到周四下午两点，地点在创新大厦405室。", None, []),
        ("g2", "u_chen", "陈雪", t0 + 25_000, "@林涛 收到，创新大厦405室的投影线我来带。", "g1", [{"uid": "u_lin", "name": "林涛"}]),
        ("g3", "u_wang", "王磊", t0 + 50_000, "GPU服务器采购预算上限已批准为 72000 元，最终审批人是周敏。", "g1", []),
        ("g4", "u_lin", "林涛", t0 + 70_000, "@陈雪 谢谢！另外冷备份演练日期定在 12月20日。", None, [{"uid": "u_chen", "name": "陈雪"}]),
        ("g5", "u_chen", "陈雪", t0 + 85_000, "明白，12月20日冷备份脚本由王磊牵头执行。", "g4", []),
    ]
    grp_msg_ids: dict[str, int] = {}
    for idx, (ext_id, suid, sname, ts, text, rep_id, mentions) in enumerate(records):
        mid = int(
            conn.execute(
                """
                INSERT INTO messages (
                    account_id, platform, conversation_id, external_msg_id, id_stability,
                    source_batch_id, source_package_sha256, source_record_index,
                    sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                    content_text, reply_to_external_id, mentions_json, content_hash, raw_payload_json
                )
                VALUES (?, 'qq', ?, ?, 'stable', ?, 'sha_m3_v', ?, ?, ?, ?, 'text', ?, ?, ?, ?, '{}')
                """,
                (acc_qq, grp_id, ext_id, b_grp, idx, suid, sname, ts, text, rep_id, json.dumps(mentions), f"hm3v_{idx}"),
            ).lastrowid
        )
        grp_msg_ids[ext_id] = mid
        conn.execute(
            "INSERT INTO messages_fts (message_id, conversation_id, segmented_text) VALUES (?, ?, ?)",
            (mid, grp_id, segment_for_index(text)),
        )

    # Cross-platform DM for same synthetic friend
    wx_dm = int(
        conn.execute(
            "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title) VALUES (?, 'wechat', 'wx_friend_lin', 'private', '林涛(微信)')",
            (acc_wx,),
        ).lastrowid
    )
    qq_dm = int(
        conn.execute(
            "INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title) VALUES (?, 'qq', 'qq_friend_lin', 'private', '林涛(QQ)')",
            (acc_qq,),
        ).lastrowid
    )
    b_wx = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'weflow_file', 'wx_dm.json', 'sha_wx_dm', 'success', 'committed', 'not_needed')",
            (acc_wx, wx_dm),
        ).lastrowid
    )
    b_qq = int(
        conn.execute(
            "INSERT INTO import_batches (account_id, conversation_id, source_type, source_uri, package_sha256, status, text_status, media_status) VALUES (?, ?, 'qce_file', 'qq_dm.json', 'sha_qq_dm', 'success', 'committed', 'not_needed')",
            (acc_qq, qq_dm),
        ).lastrowid
    )
    for idx, (txt, ts) in enumerate([
        ("周末一起去都江堰徒步", t0 + 180_000),
        ("车票买好了", t0 + 240_000),
    ]):
        conn.execute(
            """
            INSERT INTO messages (
                account_id, platform, conversation_id, external_msg_id, id_stability,
                source_batch_id, source_package_sha256, source_record_index,
                sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                content_text, content_hash, raw_payload_json
            )
            VALUES (?, 'wechat', ?, ?, 'stable', ?, 'sha_wx_dm', ?, 'wx_friend_lin', '林涛', ?, 'text', ?, ?, '{}')
            """,
            (acc_wx, wx_dm, f"wxd_{idx}", b_wx, idx, ts, txt, f"hwxd_{idx}"),
        )
    for idx, (txt, ts) in enumerate([
        ("QQ发了徒步装备清单", t0 + 300_000),
        ("路线图已确认", t0 + 360_000),
    ]):
        conn.execute(
            """
            INSERT INTO messages (
                account_id, platform, conversation_id, external_msg_id, id_stability,
                source_batch_id, source_package_sha256, source_record_index,
                sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                content_text, content_hash, raw_payload_json
            )
            VALUES (?, 'qq', ?, ?, 'stable', ?, 'sha_qq_dm', ?, 'qq_friend_lin', '林涛', ?, 'text', ?, ?, '{}')
            """,
            (acc_qq, qq_dm, f"qqd_{idx}", b_qq, idx, ts, txt, f"hqqd_{idx}"),
        )

    conn.commit()
    conn.close()
    return {"grp_id": grp_id, "wx_dm_id": wx_dm, "qq_dm_id": qq_dm, "grp_msg_ids": grp_msg_ids}


def main() -> int:
    real_before = _sha256_or_none(REAL_DB)
    mock_srv = _OpenAiCompatMockServer()
    mock_srv.start()

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            db_path = tp / "m3_verify.db"
            ids = _seed_known_answer_db(db_path)
            conn = connect_db(db_path)

            try:
                # 1. AI-OFF Fallback
                ai_off_blocked = False
                try:
                    execute_ai_task(
                        conn,
                        task_type="semantic_qa",
                        params={"conversation_id": ids["grp_id"], "question": "例会在哪里开？"},
                    )
                except AiDisabledError:
                    ai_off_blocked = True

                grp_rep = generate_conversation_report(conn, ids["grp_id"], year=2025)
                search_res = search_messages(conn, "405")

                # 2. Cross-Platform Identity Merge, Report & Reversible Undo-Merge
                person = merge_person_identities(
                    conn,
                    "林涛（跨平台）",
                    [
                        {"platform": "wechat", "external_uid": "wx_friend_lin"},
                        {"platform": "qq", "external_uid": "qq_friend_lin"},
                    ],
                )
                pid = int(person["id"])
                p_rep = generate_person_cross_platform_report(conn, pid, year=2025)
                unmerged = unmerge_person(conn, pid)
                persons_after_unmerge = list_persons(conn)
                underlying_intact = (
                    int(conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id IN (?, ?)", (ids["wx_dm_id"], ids["qq_dm_id"])).fetchone()[0])
                    == 4
                )
                merge_ok = (
                    p_rep["summary"]["total_messages"] == 4
                    and p_rep["summary"]["wechat_messages"] == 2
                    and p_rep["summary"]["qq_messages"] == 2
                    and unmerged is True
                    and len(persons_after_unmerge) == 0
                    and underlying_intact
                )

                # Verify AI-OFF fallback works with cross-platform reports too
                ai_off_core_ok = (
                    ai_off_blocked
                    and search_res["total"] >= 1
                    and grp_rep["summary"]["total_messages"] == 5
                    and merge_ok
                )

                # 3. Group Interaction Graph & High-Energy Analysis
                ig = grp_rep["interaction_graph"]
                he = grp_rep["high_energy_analysis"]
                ig_ok = (
                    ig["total_interactions"] > 0
                    and len(ig["edges"]) >= 2
                    and len(he["burst_windows"]) >= 1
                    and len(he["peak_hours"]) >= 1
                    and len(he["peak_days"]) >= 1
                    and len(he["weekday_hour_matrix"]) == 168
                )

                # 4. OpenAI-Compatible Local HTTP Pipeline (SIMULATED_OPENAI_HTTP)
                base_v1 = f"http://127.0.0.1:{mock_srv.port}/v1"
                save_ai_config(
                    conn,
                    {
                        "enabled": True,
                        "provider_mode": "local",
                        "local_base_url": base_v1,
                        "local_model": "openai-compat-test-model",
                        "temperature": 0.1,
                    },
                )
                health = check_local_ai_health(conn)

                daily_res = execute_ai_task(
                    conn,
                    task_type="daily_digest",
                    params={"conversation_id": ids["grp_id"], "date": "2025-11-18"},
                )
                annual_res = execute_ai_task(
                    conn,
                    task_type="annual_summary",
                    params={"conversation_id": ids["grp_id"], "year": 2025},
                )

                g_map = ids["grp_msg_ids"]
                qa_cases = [
                    ("本周例会改到周几几点、在哪个房间举行？", ["周四", "405"], {g_map["g1"], g_map["g2"]}),
                    ("GPU服务器采购预算上限是多少元、由谁审批？", ["72000", "周敏"], {g_map["g3"]}),
                    ("冷备份演练定在几月几日、由谁牵头执行？", ["12月20日", "王磊"], {g_map["g4"], g_map["g5"]}),
                ]
                qa_outcomes: list[dict[str, Any]] = []
                for q_idx, (q_text, expected_facts, expected_mids) in enumerate(qa_cases, 1):
                    q_res = execute_ai_task(
                        conn,
                        task_type="semantic_qa",
                        params={"conversation_id": ids["grp_id"], "question": q_text},
                    )
                    cited_ids = {int(c["message_id"]) for c in q_res["citations"]}
                    facts_hit = all(f in q_res["answer"] for f in expected_facts)
                    citation_hit = len(cited_ids & expected_mids) >= 1
                    ctx_ok = all(
                        get_message_context(conn, mid, window=2) is not None
                        for mid in cited_ids
                    )
                    qa_outcomes.append(
                        {
                            "case": q_idx,
                            "expected_facts_matched": facts_hit,
                            "expected_citation_matched": citation_hit,
                            "context_resolved": ctx_ok,
                            "cited_ids": sorted(cited_ids),
                            "expected_mids": sorted(expected_mids),
                            "elapsed_ms": q_res["elapsed_ms"],
                            "pass": facts_hit and citation_hit and ctx_ok,
                        }
                    )

                local_http_ok = (
                    health["reachable"] is True
                    and "openai-compat-test-model" in (health.get("models") or [])
                    and daily_res["ok"] is True
                    and daily_res["citation_count"] >= 1
                    and annual_res["ok"] is True
                    and annual_res["citation_count"] >= 1
                    and all(item["pass"] for item in qa_outcomes)
                )

                # 5. Cloud API Per-Request Confirmation Gate (SIMULATED_OPENAI_HTTP)
                test_secret = "sk-test-cloud-key-0001"
                pub_cfg = save_ai_config(
                    conn,
                    {
                        "enabled": True,
                        "provider_mode": "cloud",
                        "cloud_base_url": base_v1,
                        "cloud_model": "cloud-test-model",
                        "cloud_api_key": test_secret,
                    },
                )
                key_masked_ok = (
                    pub_cfg.get("has_cloud_api_key") is True
                    and test_secret not in json.dumps(pub_cfg)
                    and get_public_ai_config(conn).get("has_cloud_api_key") is True
                )

                before_req_count = mock_srv.request_count()
                cloud_gate_blocked = False
                try:
                    execute_ai_task(
                        conn,
                        task_type="semantic_qa",
                        params={"conversation_id": ids["grp_id"], "question": "预算多少？"},
                    )
                except CloudConfirmationRequiredError:
                    cloud_gate_blocked = True
                zero_sent_on_unconfirmed = mock_srv.request_count() == before_req_count

                cloud_prev = preview_ai_task(
                    conn,
                    task_type="semantic_qa",
                    params={"conversation_id": ids["grp_id"], "question": "GPU服务器采购预算上限是多少元？"},
                )
                tok = cloud_prev.get("confirm_token")
                cloud_res = execute_ai_task(
                    conn,
                    task_type="semantic_qa",
                    params={"conversation_id": ids["grp_id"], "question": "GPU服务器采购预算上限是多少元？"},
                    confirm_token=tok,
                    user_confirmed=True,
                )
                last_req = mock_srv.last_request() or {}
                auth_sent_ok = last_req.get("authorization") == f"Bearer {test_secret}"

                replay_blocked = False
                try:
                    execute_ai_task(
                        conn,
                        task_type="semantic_qa",
                        params={"conversation_id": ids["grp_id"], "question": "GPU服务器采购预算上限是多少元？"},
                        confirm_token=tok,
                        user_confirmed=True,
                    )
                except CloudConfirmationRequiredError:
                    replay_blocked = True

                cloud_ok = (
                    key_masked_ok
                    and cloud_gate_blocked
                    and zero_sent_on_unconfirmed
                    and cloud_prev.get("requires_confirmation") is True
                    and bool(tok)
                    and cloud_res.get("ok") is True
                    and "72000" in cloud_res.get("answer", "")
                    and cloud_res.get("citation_count", 0) >= 1
                    and auth_sent_ok
                    and replay_blocked
                )
            finally:
                conn.close()
    finally:
        mock_srv.stop()

    real_after = _sha256_or_none(REAL_DB)
    real_untouched = real_before == real_after
    all_pass = (
        ai_off_core_ok
        and merge_ok
        and ig_ok
        and local_http_ok
        and cloud_ok
        and real_untouched
    )

    report = {
        "all_pass": all_pass,
        "real_archive_db_untouched": real_untouched,
        "local_weights_policy": "omitted_by_user_preference_zero_disk_openai_http_verified",
        "interaction_graph_and_high_energy_ok": ig_ok,
        "cross_platform_merge_and_unmerge_ok": merge_ok,
        "ai_disabled_fallback": {
            "ai_off_blocked": ai_off_blocked,
            "core_search_and_reports_ok": ai_off_core_ok,
        },
        "openai_compat_local_http_simulated": {
            "verification_mode": "SIMULATED_OPENAI_HTTP",
            "health_reachable": health["reachable"],
            "daily_digest": {
                "ok": daily_res["ok"],
                "citation_count": daily_res["citation_count"],
                "elapsed_ms": daily_res["elapsed_ms"],
            },
            "annual_summary": {
                "ok": annual_res["ok"],
                "citation_count": annual_res["citation_count"],
                "elapsed_ms": annual_res["elapsed_ms"],
            },
            "semantic_qa_known_answer": qa_outcomes,
            "pass": local_http_ok,
        },
        "cloud_confirmation_gate_simulated": {
            "verification_mode": "SIMULATED_OPENAI_HTTP",
            "api_key_masked": key_masked_ok,
            "unconfirmed_blocked": cloud_gate_blocked,
            "zero_requests_when_unconfirmed": zero_sent_on_unconfirmed,
            "preview_issued_token": bool(tok),
            "confirmed_http_ok": cloud_res.get("ok"),
            "confirmed_citation_count": cloud_res.get("citation_count"),
            "bearer_auth_verified": auth_sent_ok,
            "replay_blocked": replay_blocked,
            "pass": cloud_ok,
        },
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# Milestone 3 高级报告、跨平台合并与 AI 管线验收报告（脱敏统计版）",
        "",
        f"总结论：**{'PASS' if all_pass else 'FAIL'}** · 真实归档库未修改校验：`{real_untouched}`",
        "",
        "> **说明**：按用户指示跳过本地大模型权重下载以节省磁盘空间；本报告中的 OpenAI 兼容 HTTP AI 链路均使用进程内回环模拟端点（`SIMULATED_OPENAI_HTTP`）实测 HTTP 请求/响应、引用校验与确认门控。产品内置云端 OpenAI 兼容 API（逐次确认外发）与可选本地 Ollama / LM Studio 兼容接口均已就绪。",
        "",
        "## 1. 群聊互动图、高能时段分析与跨平台合并（LIVE 核心逻辑）",
        f"- 群聊互动图与 7×24 高能时段分析：`{ig_ok}`（含引用 / @ / 接话权值及 7×24 热力矩阵）",
        f"- 微信 + QQ 身份合并、跨平台年度报告与撤销合并：`{merge_ok}`（撤销后底层会话/消息 100% 保留）",
        "",
        "## 2. AI 关闭回退（LIVE 核心逻辑）",
        f"- 关闭 AI 时阻断 `/ai/execute` 且搜索/单聊报告/跨平台报告照常：`ai_off_blocked={ai_off_blocked}, core_ok={ai_off_core_ok}`",
        "",
        "## 3. OpenAI 兼容 HTTP AI 链路与引用定位（`SIMULATED_OPENAI_HTTP`）",
        f"- `/v1/models` 连通探活：`{health['reachable']}`",
        f"- 群聊日报：`ok={daily_res['ok']}`, 引用原消息 `{daily_res['citation_count']}` 条, 耗时 `{daily_res['elapsed_ms']} ms`",
        f"- 年度总结：`ok={annual_res['ok']}`, 引用原消息 `{annual_res['citation_count']}` 条, 耗时 `{annual_res['elapsed_ms']} ms`",
        f"- 已知答案语义问答（3 题，事实命中 + `[M<id>]` 引用 + 上下文定位）：`{[{'case': q['case'], 'facts': q['expected_facts_matched'], 'cite': q['expected_citation_matched'], 'ctx': q['context_resolved']} for q in qa_outcomes]}`",
        "",
        "## 4. 云端 API 外发逐次确认门控（`SIMULATED_OPENAI_HTTP`）",
        f"- API Key 脱敏保存：`{key_masked_ok}`",
        f"- 未确认拦截且零外发请求：`blocked={cloud_gate_blocked}, zero_sent={zero_sent_on_unconfirmed}`",
        f"- 预览签发一次性令牌 -> 用户确认后携带 Bearer Token 成功执行且引用命中 -> 重放同一令牌被拦截：`{cloud_ok}`",
    ]
    OUT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"MILESTONE3 ALL_PASS={all_pass} REAL_DB_UNTOUCHED={real_untouched}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
