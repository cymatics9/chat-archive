"""Optional local-first AI engine (daily digest, annual summary, semantic Q&A) with citation grounding and cloud confirmation gate."""

from __future__ import annotations

import datetime
import json
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

import jieba

from chat_archive.adapters.qce_api import ALLOWED_LOOPBACK_HOSTS
from chat_archive.db import ensure_jieba_initialized, init_db, sha256_text
from chat_archive.identity import generate_person_cross_platform_report, resolve_person_conversation_ids
from chat_archive.reports import generate_conversation_report
from chat_archive.scheduler import get_setting, set_setting
from chat_archive.time_range import LOCAL_TZ, resolve_time_range, time_range_sql_clause

AI_SETTING_KEY = "ai_config"
_CITATION_RE = re.compile(r"\[?M(\d+)\]?", flags=re.IGNORECASE)
_QUESTION_STOPWORDS = {
    "什么", "哪里", "哪个", "哪些", "谁", "多少", "怎么", "如何", "为什么", "何时",
    "什么时候", "请问", "一下", "一下吗", "是不是", "有没有", "是否", "可以", "关于",
    "里面", "聊天", "记录", "提到", "说过", "讨论", "的", "了", "吗", "呢", "啊",
}

# One-time confirmation tokens for cloud AI requests: token -> {payload_sha256, expires_at, used}
_PENDING_CLOUD_CONFIRMATIONS: dict[str, dict[str, Any]] = {}


class AiDisabledError(ValueError):
    """Raised when AI execution is attempted while AI is disabled."""


class CloudConfirmationRequiredError(PermissionError):
    """Raised when a cloud AI request lacks a fresh one-time user confirmation token."""


class AiProviderError(RuntimeError):
    """Raised when the local or cloud OpenAI-compatible AI endpoint fails."""


DEFAULT_AI_CONFIG: dict[str, Any] = {
    "enabled": False,
    "provider_mode": "local",  # "local" | "cloud"
    "local_base_url": "http://127.0.0.1:11434/v1",
    "local_model": "qwen2.5:1.5b",
    "cloud_base_url": "",
    "cloud_model": "",
    "cloud_api_key": "",
    "temperature": 0.2,
    "max_context_messages": 80,
    "timeout_sec": 120.0,
}


def _fmt_local_ms(ts_ms: int) -> str:
    return datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _validate_loopback_base_url(url: str) -> str:
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(f"Local AI endpoint must bind loopback (127.0.0.1 / localhost): {url}")
    return cleaned


def _validate_cloud_base_url(url: str) -> str:
    cleaned = str(url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("Cloud AI base URL is required when provider_mode is 'cloud'")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid cloud base URL: {url}")
    return cleaned


def get_ai_config(conn: sqlite3.Connection) -> dict[str, Any]:
    init_db(conn)
    saved = get_setting(conn, AI_SETTING_KEY, {})
    cfg = dict(DEFAULT_AI_CONFIG)
    if isinstance(saved, dict):
        for k in DEFAULT_AI_CONFIG:
            if k in saved and saved[k] is not None:
                cfg[k] = saved[k]
    cfg["enabled"] = bool(cfg.get("enabled", False))
    cfg["provider_mode"] = "cloud" if cfg.get("provider_mode") == "cloud" else "local"
    cfg["temperature"] = float(cfg.get("temperature", 0.2))
    cfg["max_context_messages"] = max(10, min(200, int(cfg.get("max_context_messages", 80))))
    cfg["timeout_sec"] = max(5.0, min(300.0, float(cfg.get("timeout_sec", 120.0))))
    return cfg


def get_public_ai_config(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return AI config with cloud_api_key masked so raw secrets never leave backend."""
    cfg = get_ai_config(conn)
    raw_key = str(cfg.pop("cloud_api_key", "") or "").strip()
    cfg["has_cloud_api_key"] = bool(raw_key)
    if len(raw_key) >= 8:
        cfg["cloud_api_key_masked"] = f"{raw_key[:3]}***{raw_key[-3:]}"
    elif raw_key:
        cfg["cloud_api_key_masked"] = "***"
    else:
        cfg["cloud_api_key_masked"] = ""
    return cfg


def save_ai_config(conn: sqlite3.Connection, patch: dict[str, Any]) -> dict[str, Any]:
    cfg = get_ai_config(conn)
    for k in DEFAULT_AI_CONFIG:
        if k not in patch:
            continue
        if k == "cloud_api_key":
            # Only overwrite key when a non-empty value is supplied, unless explicitly cleared with clear_cloud_api_key
            new_k = str(patch[k] or "").strip()
            if new_k:
                cfg["cloud_api_key"] = new_k
            continue
        if patch[k] is not None:
            cfg[k] = patch[k]

    if patch.get("clear_cloud_api_key"):
        cfg["cloud_api_key"] = ""

    cfg["enabled"] = bool(cfg["enabled"])
    cfg["provider_mode"] = "cloud" if cfg.get("provider_mode") == "cloud" else "local"
    if cfg["local_base_url"]:
        cfg["local_base_url"] = _validate_loopback_base_url(str(cfg["local_base_url"]))
    if cfg["provider_mode"] == "cloud" and cfg["enabled"]:
        _validate_cloud_base_url(str(cfg.get("cloud_base_url") or ""))

    set_setting(conn, AI_SETTING_KEY, cfg)
    return get_public_ai_config(conn)


def _fetch_messages_by_ids(conn: sqlite3.Connection, msg_ids: list[int]) -> dict[int, dict[str, Any]]:
    if not msg_ids:
        return {}
    placeholders = ",".join("?" for _ in msg_ids)
    rows = conn.execute(
        f"""
        SELECT m.id, m.conversation_id, m.platform, c.title AS conversation_title,
               m.sender_uid, m.sender_name_snapshot, m.timestamp_ms, m.msg_type, m.content_text
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        WHERE m.id IN ({placeholders})
        """,
        msg_ids,
    ).fetchall()
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        out[int(r["id"])] = {
            "message_id": int(r["id"]),
            "conversation_id": int(r["conversation_id"]),
            "conversation_title": str(r["conversation_title"]),
            "platform": str(r["platform"]),
            "sender_name": str(r["sender_name_snapshot"] or r["sender_uid"]),
            "timestamp_ms": int(r["timestamp_ms"]),
            "timestamp_local": _fmt_local_ms(int(r["timestamp_ms"])),
            "msg_type": str(r["msg_type"]),
            "content_text": str(r["content_text"] or ""),
        }
    return out


def _resolve_scope_conversations(
    conn: sqlite3.Connection,
    conversation_id: int | None,
    person_id: int | None,
) -> list[int]:
    if conversation_id is not None:
        return [int(conversation_id)]
    if person_id is not None:
        cids = resolve_person_conversation_ids(conn, int(person_id))
        if not cids:
            raise ValueError(f"Merged person #{person_id} has no linked conversations")
        return cids
    rows = conn.execute("SELECT id FROM conversations ORDER BY id ASC").fetchall()
    return [int(r["id"]) for r in rows]


def _format_evidence_lines(msgs: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for m in msgs:
        txt = (m.get("content_text") or f"[{m.get('msg_type')}]").replace("\n", " ").strip()
        lines.append(
            f"[M{m['message_id']}] ({m['timestamp_local']}, {m['platform']}, {m['sender_name']}): {txt[:240]}"
        )
    return "\n".join(lines)


def _fetch_daily_evidence(
    conn: sqlite3.Connection,
    conversation_id: int,
    date_str: str,
    limit: int,
) -> tuple[list[dict[str, Any]], str]:
    tr = resolve_time_range(start_date=date_str, end_date=date_str)
    clause, params = time_range_sql_clause(tr, col="m.timestamp_ms")
    rows = conn.execute(
        f"""
        SELECT m.id, m.conversation_id, m.platform, c.title AS conversation_title,
               m.sender_uid, m.sender_name_snapshot, m.timestamp_ms, m.msg_type, m.content_text
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        WHERE m.conversation_id = ?{clause}
        ORDER BY m.timestamp_ms ASC, m.id ASC
        LIMIT ?
        """,
        [conversation_id, *params, int(limit)],
    ).fetchall()
    msgs = [
        {
            "message_id": int(r["id"]),
            "conversation_id": int(r["conversation_id"]),
            "conversation_title": str(r["conversation_title"]),
            "platform": str(r["platform"]),
            "sender_name": str(r["sender_name_snapshot"] or r["sender_uid"]),
            "timestamp_ms": int(r["timestamp_ms"]),
            "timestamp_local": _fmt_local_ms(int(r["timestamp_ms"])),
            "msg_type": str(r["msg_type"]),
            "content_text": str(r["content_text"] or ""),
        }
        for r in rows
    ]
    conv_row = conn.execute("SELECT title FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
    conv_title = conv_row["title"] if conv_row else f"Conv {conversation_id}"
    header = f"会话：{conv_title}，日期：{date_str}（UTC+08:00），消息数：{len(msgs)}"
    return msgs, header


def _fetch_annual_evidence(
    conn: sqlite3.Connection,
    *,
    conversation_id: int | None,
    person_id: int | None,
    year: int | None,
    start_date: str | None,
    end_date: str | None,
    limit: int,
) -> tuple[list[dict[str, Any]], str]:
    if person_id is not None:
        rep = generate_person_cross_platform_report(
            conn, int(person_id), year=year, start_date=start_date, end_date=end_date
        )
        scope_title = f"跨平台合并好友：{rep['person']['display_name']}"
        cids = resolve_person_conversation_ids(conn, int(person_id))
    elif conversation_id is not None:
        rep = generate_conversation_report(
            conn, int(conversation_id), year=year, start_date=start_date, end_date=end_date
        )
        scope_title = f"会话：{rep['conversation']['title']}"
        cids = [int(conversation_id)]
    else:
        raise ValueError("annual_summary requires conversation_id or person_id")

    tr = resolve_time_range(year=year, start_date=start_date, end_date=end_date)
    burst_ids: list[int] = []
    for bw in (rep.get("high_energy_analysis") or {}).get("burst_windows") or []:
        for mid in bw.get("sample_message_ids") or []:
            if int(mid) not in burst_ids:
                burst_ids.append(int(mid))

    clause, params = time_range_sql_clause(tr, col="m.timestamp_ms")
    ph = ",".join("?" for _ in cids)
    all_rows = conn.execute(
        f"""
        SELECT m.id, m.conversation_id, m.platform, c.title AS conversation_title,
               m.sender_uid, m.sender_name_snapshot, m.timestamp_ms, m.msg_type, m.content_text
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        WHERE m.conversation_id IN ({ph}) AND m.msg_type != 'system'{clause}
        ORDER BY m.timestamp_ms ASC, m.id ASC
        """,
        [*cids, *params],
    ).fetchall()

    selected_map: dict[int, dict[str, Any]] = {}
    if burst_ids:
        selected_map.update(_fetch_messages_by_ids(conn, burst_ids[: max(10, limit // 2)]))

    if all_rows:
        step = max(1, len(all_rows) // max(1, limit - len(selected_map)))
        for idx in range(0, len(all_rows), step):
            if len(selected_map) >= limit:
                break
            r = all_rows[idx]
            mid = int(r["id"])
            if mid not in selected_map:
                selected_map[mid] = {
                    "message_id": mid,
                    "conversation_id": int(r["conversation_id"]),
                    "conversation_title": str(r["conversation_title"]),
                    "platform": str(r["platform"]),
                    "sender_name": str(r["sender_name_snapshot"] or r["sender_uid"]),
                    "timestamp_ms": int(r["timestamp_ms"]),
                    "timestamp_local": _fmt_local_ms(int(r["timestamp_ms"])),
                    "msg_type": str(r["msg_type"]),
                    "content_text": str(r["content_text"] or ""),
                }

    msgs = sorted(selected_map.values(), key=lambda m: (m["timestamp_ms"], m["message_id"]))[:limit]
    summary = rep["summary"]
    top_words = ", ".join(w["word"] for w in (rep.get("top_words") or [])[:12])
    stats_line = (
        f"{scope_title}，范围：{rep['time_range']['label']}，总消息 {summary['total_messages']} 条，"
        f"活跃 {summary['active_days']} 天，总字符 {summary['total_chars']}。高频词：{top_words}"
    )
    return msgs, stats_line


def _extract_query_terms(question: str) -> list[str]:
    ensure_jieba_initialized()
    terms: list[str] = []
    seen: set[str] = set()
    for t in jieba.cut_for_search(question):
        w = re.sub(r"[^\w\u4e00-\u9fff]+", "", t).strip().lower()
        if len(w) >= 2 and w not in _QUESTION_STOPWORDS and w not in seen:
            seen.add(w)
            terms.append(w)
    # Add adjacent Chinese character 2-grams for robust substring recall
    zh_only = "".join(re.findall(r"[\u4e00-\u9fff]+", question))
    for i in range(len(zh_only) - 1):
        bg = zh_only[i : i + 2]
        if bg not in _QUESTION_STOPWORDS and bg not in seen:
            seen.add(bg)
            terms.append(bg)
    return terms


def _retrieve_qa_evidence(
    conn: sqlite3.Connection,
    question: str,
    *,
    conversation_id: int | None,
    person_id: int | None,
    year: int | None,
    start_date: str | None,
    end_date: str | None,
    top_k: int = 24,
) -> tuple[list[dict[str, Any]], str]:
    cids = _resolve_scope_conversations(conn, conversation_id, person_id)
    tr = resolve_time_range(year=year, start_date=start_date, end_date=end_date)
    clause, params = time_range_sql_clause(tr, col="m.timestamp_ms")
    ph = ",".join("?" for _ in cids)

    rows = conn.execute(
        f"""
        SELECT m.id, m.conversation_id, m.platform, c.title AS conversation_title,
               m.sender_uid, m.sender_name_snapshot, m.timestamp_ms, m.msg_type, m.content_text
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        WHERE m.conversation_id IN ({ph}) AND m.content_text != ''{clause}
        ORDER BY m.timestamp_ms ASC, m.id ASC
        """,
        [*cids, *params],
    ).fetchall()

    terms = _extract_query_terms(question)
    scored: list[tuple[int, int]] = []
    for idx, r in enumerate(rows):
        hay = f"{r['sender_name_snapshot']} {r['content_text']}".lower()
        score = sum(len(t) for t in terms if t in hay)
        if score > 0:
            scored.append((score, idx))

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    picked_indices: set[int] = set()
    for _, idx in scored[:top_k]:
        picked_indices.add(idx)
        if idx > 0 and len(picked_indices) < top_k + 8:
            picked_indices.add(idx - 1)
        if idx + 1 < len(rows) and len(picked_indices) < top_k + 12:
            picked_indices.add(idx + 1)

    if not picked_indices and rows:
        for idx in range(min(top_k, len(rows))):
            picked_indices.add(idx)

    msgs = []
    for idx in sorted(picked_indices)[: max(top_k + 12, 30)]:
        r = rows[idx]
        msgs.append(
            {
                "message_id": int(r["id"]),
                "conversation_id": int(r["conversation_id"]),
                "conversation_title": str(r["conversation_title"]),
                "platform": str(r["platform"]),
                "sender_name": str(r["sender_name_snapshot"] or r["sender_uid"]),
                "timestamp_ms": int(r["timestamp_ms"]),
                "timestamp_local": _fmt_local_ms(int(r["timestamp_ms"])),
                "msg_type": str(r["msg_type"]),
                "content_text": str(r["content_text"] or ""),
            }
        )
    scope_desc = f"范围 {tr.label}，共检索 {len(rows)} 条消息，提取证据 {len(msgs)} 条"
    return msgs, scope_desc


def _build_prompt_bundle(
    conn: sqlite3.Connection,
    *,
    task_type: str,
    params: dict[str, Any],
    max_context_messages: int,
) -> tuple[list[dict[str, str]], list[dict[str, Any]], str]:
    system_prompt = (
        "你是一个严谨的本地聊天记录分析助手。请严格只依据提供的【聊天证据】回答，"
        "不得编造聊天中不存在的事实。每陈述一个具体事实或结论，必须在句末标注原始消息编号，格式为 [M数字]（例如 [M12]）。"
    )
    if task_type == "daily_digest":
        cid = params.get("conversation_id")
        date_str = str(params.get("date") or "").strip()
        if cid is None or not date_str:
            raise ValueError("daily_digest requires conversation_id and date (YYYY-MM-DD)")
        msgs, header = _fetch_daily_evidence(conn, int(cid), date_str, limit=max_context_messages)
        if not msgs:
            raise ValueError(f"No messages found on {date_str} for conversation #{cid}")
        user_prompt = (
            f"任务：生成群聊/会话日报。\n背景：{header}\n\n"
            f"请分条总结今日核心话题、重要决定和待办事项，并在每条结论后用 [M编号] 引用原始消息。\n\n"
            f"【聊天证据】\n{_format_evidence_lines(msgs)}"
        )
    elif task_type == "annual_summary":
        cid = params.get("conversation_id")
        pid = params.get("person_id")
        year = int(params["year"]) if params.get("year") else None
        sdate = params.get("start_date")
        edate = params.get("end_date")
        msgs, header = _fetch_annual_evidence(
            conn,
            conversation_id=int(cid) if cid is not None else None,
            person_id=int(pid) if pid is not None else None,
            year=year,
            start_date=sdate,
            end_date=edate,
            limit=min(max_context_messages, 60),
        )
        if not msgs:
            raise ValueError("No messages found in the selected time range for annual summary")
        user_prompt = (
            f"任务：生成年度/时段总结报告。\n统计摘要：{header}\n\n"
            f"请结合统计摘要与关键聊天样本，总结年度互动亮点、核心关注点与里程碑事件，并在每条结论后标注 [M编号] 引用。\n\n"
            f"【聊天证据】\n{_format_evidence_lines(msgs)}"
        )
    elif task_type == "semantic_qa":
        question = str(params.get("question") or "").strip()
        if not question:
            raise ValueError("semantic_qa requires non-empty question")
        cid = params.get("conversation_id")
        pid = params.get("person_id")
        year = int(params["year"]) if params.get("year") else None
        sdate = params.get("start_date")
        edate = params.get("end_date")
        msgs, header = _retrieve_qa_evidence(
            conn,
            question,
            conversation_id=int(cid) if cid is not None else None,
            person_id=int(pid) if pid is not None else None,
            year=year,
            start_date=sdate,
            end_date=edate,
            top_k=min(24, max_context_messages),
        )
        if not msgs:
            raise ValueError("No relevant messages found for this query")
        user_prompt = (
            f"任务：基于聊天记录回答用户问题。\n{header}\n"
            f"用户问题：{question}\n\n"
            f"要求：直接给出明确答案；如果证据不足请如实说明；并在答案中用 [M编号] 引用支撑结论的原始消息。\n\n"
            f"【聊天证据】\n{_format_evidence_lines(msgs)}"
        )
    else:
        raise ValueError(f"Unsupported AI task_type: {task_type}")

    chat_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    return chat_messages, msgs, user_prompt


def _payload_digest(provider_mode: str, endpoint: str, model: str, messages: list[dict[str, str]]) -> str:
    return sha256_text(
        json.dumps(
            {
                "provider_mode": provider_mode,
                "endpoint": endpoint,
                "model": model,
                "messages": messages,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
    )


def preview_ai_task(
    conn: sqlite3.Connection,
    *,
    task_type: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Assemble exact AI prompt + candidate evidence and issue a one-time confirm token if cloud mode."""
    cfg = get_ai_config(conn)
    provider_mode = cfg["provider_mode"]
    endpoint = (
        _validate_cloud_base_url(cfg["cloud_base_url"])
        if provider_mode == "cloud" and cfg["cloud_base_url"]
        else _validate_loopback_base_url(cfg["local_base_url"])
    )
    model = str(cfg["cloud_model"] if provider_mode == "cloud" else cfg["local_model"] or "")

    chat_messages, evidence_msgs, user_prompt = _build_prompt_bundle(
        conn,
        task_type=task_type,
        params=params,
        max_context_messages=cfg["max_context_messages"],
    )
    digest = _payload_digest(provider_mode, endpoint, model, chat_messages)
    confirm_token: str | None = None
    requires_confirmation = provider_mode == "cloud"
    if requires_confirmation:
        confirm_token = secrets.token_urlsafe(24)
        _PENDING_CLOUD_CONFIRMATIONS[confirm_token] = {
            "payload_sha256": digest,
            "expires_at": time.time() + 300.0,
            "used": False,
        }

    return {
        "ai_enabled": cfg["enabled"],
        "provider_mode": provider_mode,
        "endpoint_url": endpoint,
        "model": model,
        "task_type": task_type,
        "requires_confirmation": requires_confirmation,
        "confirm_token": confirm_token,
        "payload_sha256": digest,
        "message_count": len(evidence_msgs),
        "char_count": sum(len(m["content"]) for m in chat_messages),
        "candidate_messages": evidence_msgs,
        "prompt_preview": user_prompt[:2000],
    }


def _default_openai_post(url: str, headers: dict[str, str], body: dict[str, Any], timeout_sec: float) -> dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", errors="replace")
        raise AiProviderError(f"AI HTTP {exc.code}: {err[:400]}") from exc
    except urllib.error.URLError as exc:
        raise AiProviderError(f"AI endpoint unreachable: {exc.reason}") from exc
    except TimeoutError as exc:
        raise AiProviderError(f"AI request timeout: {exc}") from exc


def execute_ai_task(
    conn: sqlite3.Connection,
    *,
    task_type: str,
    params: dict[str, Any],
    confirm_token: str | None = None,
    user_confirmed: bool = False,
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute AI task if enabled, enforcing cloud one-time user confirmation and verifying citations."""
    cfg = get_ai_config(conn)
    if not cfg["enabled"]:
        raise AiDisabledError("AI 功能当前已关闭，请在设置中启用本地或云端模型后再试。")

    provider_mode = cfg["provider_mode"]
    if provider_mode == "cloud":
        endpoint = _validate_cloud_base_url(cfg["cloud_base_url"])
        model = str(cfg["cloud_model"] or "").strip()
        if not model:
            raise ValueError("Cloud model name is required")
    else:
        endpoint = _validate_loopback_base_url(cfg["local_base_url"])
        model = str(cfg["local_model"] or "").strip()
        if not model:
            raise ValueError("Local model name is required")

    chat_messages, evidence_msgs, _ = _build_prompt_bundle(
        conn,
        task_type=task_type,
        params=params,
        max_context_messages=cfg["max_context_messages"],
    )
    digest = _payload_digest(provider_mode, endpoint, model, chat_messages)

    if provider_mode == "cloud":
        if not user_confirmed or not confirm_token:
            raise CloudConfirmationRequiredError(
                "CLOUD_CONFIRMATION_REQUIRED: 向云端模型发送实际聊天内容前，必须先预览并由用户逐次确认。"
            )
        rec = _PENDING_CLOUD_CONFIRMATIONS.get(confirm_token)
        if rec is None or rec.get("used") or time.time() > float(rec.get("expires_at", 0)):
            raise CloudConfirmationRequiredError("CLOUD_CONFIRM_TOKEN_INVALID_OR_EXPIRED")
        if rec.get("payload_sha256") != digest:
            raise CloudConfirmationRequiredError("CLOUD_CONFIRM_PAYLOAD_MISMATCH")
        rec["used"] = True

    headers = {"Content-Type": "application/json"}
    if provider_mode == "cloud" and cfg.get("cloud_api_key"):
        headers["Authorization"] = f"Bearer {cfg['cloud_api_key']}"

    body = {
        "model": model,
        "messages": chat_messages,
        "temperature": cfg["temperature"],
        "max_tokens": 240 if provider_mode == "local" else 800,
    }
    t0 = time.perf_counter()
    poster = http_post_fn or _default_openai_post
    resp_json = poster(f"{endpoint}/chat/completions", headers, body, cfg["timeout_sec"])
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    choices = resp_json.get("choices") or []
    if not choices:
        raise AiProviderError(f"Empty AI response choices: {resp_json}")
    answer_text = str(((choices[0].get("message") or {}).get("content")) or "").strip()

    # Extract and verify [M<id>] citations strictly against evidence_msgs + DB
    evidence_by_id = {int(m["message_id"]): m for m in evidence_msgs}
    cited_ids: list[int] = []
    for raw_id in _CITATION_RE.findall(answer_text):
        mid = int(raw_id)
        if mid in evidence_by_id and mid not in cited_ids:
            cited_ids.append(mid)

    # Fallback: if model answered without explicit [M...] tag, verify any ID present in evidence DB map?
    # Keep strict: extract verified citations first; enrich from DB for accuracy
    citations = [evidence_by_id[mid] for mid in cited_ids]

    return {
        "ok": True,
        "task_type": task_type,
        "provider_mode": provider_mode,
        "model": model,
        "answer": answer_text,
        "citations": citations,
        "citation_count": len(citations),
        "candidate_count": len(evidence_msgs),
        "elapsed_ms": elapsed_ms,
    }


def check_local_ai_health(conn: sqlite3.Connection) -> dict[str, Any]:
    """Probe local OpenAI-compatible server (/models) strictly over loopback."""
    cfg = get_ai_config(conn)
    try:
        base = _validate_loopback_base_url(cfg["local_base_url"])
    except ValueError as exc:
        return {"reachable": False, "models": [], "error": str(exc)}

    req = urllib.request.Request(f"{base}/models", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [str(m.get("id") or "") for m in (data.get("data") or []) if m.get("id")]
        return {"reachable": True, "endpoint": base, "models": models, "error": None}
    except Exception as exc:
        return {"reachable": False, "endpoint": base, "models": [], "error": str(exc)}
