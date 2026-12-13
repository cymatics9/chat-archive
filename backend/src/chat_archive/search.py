"""Full-text search and filtered message query helpers backed by SQLite FTS5 + jieba."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from chat_archive.db import build_fts_query, chunked
from chat_archive.media import LOCAL_MISSING_ERROR_CODES
from chat_archive.message_text import archived_message_text, MESSAGE_KIND_SQL, SPEAKER_SQL
from chat_archive.sync_health import get_conversation_sync_health
from chat_archive.time_range import list_conversation_years, resolve_time_range, time_range_sql_clause


def _message_with_display_text(
    conn: sqlite3.Connection, row: sqlite3.Row, platform: str
) -> dict[str, Any]:
    message = dict(row)
    message["content_text"] = archived_message_text(
        conn,
        int(message["id"]),
        platform,
        message["msg_type"],
        message["content_text"],
        message.get("sender_uid"),
    )
    if message["msg_type"] == "system":
        message["sender_name_snapshot"] = "系统"
        if not message["content_text"]:
            message["content_text"] = "未提供内容的群记录" if platform == "qq" else "系统消息"
    return message


def _build_message_filters(
    *,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    date: str | None = None,
    weekday: int | None = None,
    hour: int | None = None,
    window_start_ms: int | None = None,
    window_end_ms: int | None = None,
    sender_uid: str | None = None,
    msg_type: str | None = None,
    has_media: bool | None = None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if year is not None or start_date or end_date:
        tr = resolve_time_range(year=year, start_date=start_date, end_date=end_date)
        tr_clause, tr_params = time_range_sql_clause(tr, col="m.timestamp_ms")
        if tr_clause:
            clauses.append(tr_clause.removeprefix(" AND "))
            params.extend(tr_params)

    if date and str(date).strip():
        clauses.append("m.timestamp_ms > 0")
        clauses.append("strftime('%Y-%m-%d', m.timestamp_ms / 1000.0, 'unixepoch', '+8 hours') = ?")
        params.append(str(date).strip())

    if weekday is not None:
        wd = int(weekday)
        if wd < 0 or wd > 6:
            raise ValueError(f"weekday must be 0..6, got {weekday}")
        clauses.append("m.timestamp_ms > 0")
        clauses.append(
            "((CAST(strftime('%w', m.timestamp_ms / 1000.0, 'unixepoch', '+8 hours') AS INTEGER) + 6) % 7) = ?"
        )
        params.append(wd)

    if hour is not None:
        hr = int(hour)
        if hr < 0 or hr > 23:
            raise ValueError(f"hour must be 0..23, got {hour}")
        clauses.append("m.timestamp_ms > 0")
        clauses.append(
            "CAST(strftime('%H', m.timestamp_ms / 1000.0, 'unixepoch', '+8 hours') AS INTEGER) = ?"
        )
        params.append(hr)

    if window_start_ms is not None or window_end_ms is not None:
        if window_start_ms is None or window_end_ms is None or not (0 <= window_start_ms < window_end_ms <= 2**63-1):
            raise ValueError("需要有效的起止时间")
        clauses.append("m.timestamp_ms > 0 AND m.timestamp_ms >= ? AND m.timestamp_ms < ?")
        params.extend([window_start_ms, window_end_ms])

    if sender_uid and str(sender_uid).strip():
        clauses.extend(["m.sender_uid = ?", SPEAKER_SQL])
        params.append(str(sender_uid).strip())

    if msg_type and str(msg_type).strip():
        clauses.append(f"({MESSAGE_KIND_SQL}) = ?")
        params.append(str(msg_type).strip())

    if has_media is True:
        clauses.append("EXISTS (SELECT 1 FROM message_media mm WHERE mm.message_id = m.id)")
    elif has_media is False:
        clauses.append("NOT EXISTS (SELECT 1 FROM message_media mm WHERE mm.message_id = m.id)")

    return clauses, params


def _compute_media_display_status(download_status: str, retry_count: int, last_error: str | None) -> str:
    st = str(download_status or "pending")
    if st == "ready":
        return "recovered" if int(retry_count or 0) > 0 else "ready"
    if st == "pending":
        return "pending"
    if str(last_error or "") in LOCAL_MISSING_ERROR_CODES:
        return "missing_local"
    return "failed"


def _fetch_media_by_msg_ids(conn: sqlite3.Connection, msg_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    media_by_msg: dict[int, list[dict[str, Any]]] = {mid: [] for mid in msg_ids}
    if not msg_ids:
        return media_by_msg
    best_by_slot: dict[tuple[int, int], dict[str, Any]] = {}
    rank = {"ready": 0, "pending": 1, "skipped_by_policy": 2, "failed": 3}
    for batch in chunked(msg_ids, 500):
        placeholders = ",".join("?" for _ in batch)
        mrows = conn.execute(
            f"""
            SELECT mm.message_id, mm.resource_index, ma.id AS asset_id,
                   ma.media_type, ma.local_path, ma.source_url_or_path,
                   ma.download_status, ma.last_error, ma.retry_count, ma.file_size
            FROM message_media mm
            JOIN media_assets ma ON ma.id = mm.media_asset_id
            WHERE mm.message_id IN ({placeholders})
            ORDER BY mm.message_id ASC, mm.resource_index ASC
            """,
            list(batch),
        ).fetchall()
        for mr in mrows:
            d = dict(mr)
            d["display_status"] = _compute_media_display_status(
                d.get("download_status", ""),
                int(d.get("retry_count") or 0),
                d.get("last_error"),
            )
            key = (int(d["message_id"]), int(d["resource_index"]))
            prev = best_by_slot.get(key)
            if prev is None or rank.get(d["download_status"], 9) < rank.get(prev["download_status"], 9):
                best_by_slot[key] = d
    for (mid, _ridx), item in sorted(best_by_slot.items()):
        media_by_msg[mid].append(item)
    return media_by_msg


def search_messages(
    conn: sqlite3.Connection,
    query: str = "",
    platform: str | None = None,
    conversation_id: int | None = None,
    *,
    person_id: int | None = None,
    scope: str = "all",
    conversation_ids: list[int] | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    date: str | None = None,
    weekday: int | None = None,
    hour: int | None = None,
    window_start_ms: int | None = None,
    window_end_ms: int | None = None,
    sender_uid: str | None = None,
    msg_type: str | None = None,
    has_media: bool | None = None,
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
    userdict_path: Path | None = None,
) -> dict[str, Any]:
    """Search and filter messages across WeChat and QQ using jieba-segmented FTS5 and/or structured predicates."""
    t0 = time.perf_counter()
    clean_q = str(query or "").strip()
    fts_expr = build_fts_query(clean_q, userdict_path=userdict_path) if clean_q else ""

    filter_clauses, filter_params = _build_message_filters(
        year=year,
        start_date=start_date,
        end_date=end_date,
        date=date,
        weekday=weekday,
        hour=hour,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        sender_uid=sender_uid,
        msg_type=msg_type,
        has_media=has_media,
    )

    where_clauses: list[str] = []
    params: list[Any] = []
    join_fts = ""

    if clean_q:
        if not fts_expr:
            return {"query": query, "fts_expr": "", "elapsed_ms": 0.0, "total": 0, "items": []}
        join_fts = "JOIN messages_fts ON messages_fts.message_id = m.id"
        where_clauses.append("messages_fts MATCH ?")
        params.append(fts_expr)

    if scope != "all" or conversation_ids is not None:
        from chat_archive.reports import personal_filters
        _, _, filters, values = personal_filters(conn, platform or "", scope, conversation_ids)
        where_clauses.extend(filters)
        params.extend(values)
    elif platform:
        where_clauses.append("m.platform = ?")
        params.append(platform)
    if conversation_id is not None:
        where_clauses.append("m.conversation_id = ?")
        params.append(conversation_id)
    if person_id is not None:
        from chat_archive.identity import resolve_person_conversation_ids

        person_cids = resolve_person_conversation_ids(conn, person_id)
        if not person_cids:
            return {"query": query, "fts_expr": fts_expr, "elapsed_ms": 0.0, "total": 0, "items": []}
        ph = ",".join("?" for _ in person_cids)
        where_clauses.append(f"m.conversation_id IN ({ph})")
        params.extend(person_cids)

    where_clauses.extend(filter_clauses)
    params.extend(filter_params)

    if not where_clauses:
        return {"query": query, "fts_expr": "", "elapsed_ms": 0.0, "total": 0, "items": []}

    order_sql = "ASC" if order == "asc" else "DESC"
    where_sql = " AND ".join(where_clauses)

    total_row = conn.execute(
        f"""
        SELECT COUNT(*) AS cnt
        FROM messages m
        {join_fts}
        WHERE {where_sql}
        """,
        params,
    ).fetchone()
    total = int(total_row["cnt"]) if total_row else 0

    rows = conn.execute(
        f"""
        SELECT m.id, m.conversation_id, m.platform, c.title AS conversation_title,
               c.chat_type, m.external_msg_id, m.id_stability,
               m.sender_uid, m.sender_name_snapshot, m.timestamp_ms,
               {MESSAGE_KIND_SQL} AS msg_type, m.content_text, m.status
        FROM messages m
        {join_fts}
        JOIN conversations c ON c.id = m.conversation_id
        WHERE {where_sql}
        ORDER BY m.timestamp_ms {order_sql}, m.id {order_sql}
        LIMIT ? OFFSET ?
        """,
        [*params, limit, offset],
    ).fetchall()

    msg_ids = [int(r["id"]) for r in rows]
    media_by_msg = _fetch_media_by_msg_ids(conn, msg_ids)

    items = []
    for r in rows:
        d = _message_with_display_text(conn, r, r["platform"])
        d["media"] = media_by_msg.get(int(r["id"]), [])
        items.append(d)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "query": query,
        "fts_expr": fts_expr,
        "elapsed_ms": round(elapsed_ms, 3),
        "total": total,
        "items": items,
    }


def _preview(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    if row["status"] == "recalled":
        return "消息已撤回"
    text = " ".join(_message_with_display_text(conn, row, row["platform"])["content_text"].split())
    if text:
        return text[:96] + ("…" if len(text) > 96 else "")
    return {"image": "[图片]", "video": "[视频]", "voice": "[语音]", "file": "[文件]",
            "sticker": "[表情]", "link": "[链接]", "forward": "[聊天记录]",
            "system": "[系统消息]"}.get(row["msg_type"], "[消息]")


def list_bookmarks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("""
        SELECT m.id, m.platform, m.conversation_id, m.sender_uid, m.sender_name_snapshot, m.timestamp_ms,
               m.msg_type, m.status, m.content_text, c.title AS conversation_title
        FROM message_bookmarks b JOIN messages m ON m.id = b.message_id
        JOIN conversations c ON c.id = m.conversation_id
        ORDER BY b.saved_at DESC, b.message_id DESC
    """)
    return [{**dict(row), "content_text": _preview(conn, row)} for row in rows]


def list_conversations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.*, a.external_uid AS account_external_uid, a.nickname AS account_nickname,
               COUNT(m.id) AS message_count
        FROM conversations c
        JOIN accounts a ON a.id = c.account_id
        LEFT JOIN messages m ON m.conversation_id = c.id
        GROUP BY c.id
        ORDER BY COALESCE(c.coverage_end_ms, 0) DESC, c.id ASC
        """
    ).fetchall()
    result: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        cid = int(d["id"])
        if d.get("coverage_start_ms") is not None and int(d["coverage_start_ms"]) <= 0:
            d["coverage_start_ms"] = None
        if d.get("coverage_end_ms") is not None and int(d["coverage_end_ms"]) <= 0:
            d["coverage_end_ms"] = None
        # The existing (conversation_id, timestamp_ms, id) index breaks ties
        # deterministically and lets the list avoid loading message histories.
        latest = conn.execute("""
            SELECT id, platform, sender_uid, sender_name_snapshot, timestamp_ms, msg_type, content_text, status
            FROM messages WHERE conversation_id = ? ORDER BY timestamp_ms DESC, id DESC LIMIT 1
        """, (cid,)).fetchone()
        if latest is not None:
            sender = latest["sender_name_snapshot"] if d["chat_type"] == "group" and latest["msg_type"] != "system" else ""
            d["last_message"] = (f"{sender}：" if sender else "") + _preview(conn, latest)
            d["last_message_ms"] = latest["timestamp_ms"]
        d["available_years"] = list_conversation_years(conn, cid)
        health = get_conversation_sync_health(conn, cid)
        d["sync_health"] = {
            "sync_status": health["sync_status"],
            "gap_count": health["gap_count"],
            "ready_media_count": health["ready_media_count"],
            "recovered_media_count": health["recovered_media_count"],
            "pending_media_count": health["pending_media_count"],
            "missing_local_media_count": health["missing_local_media_count"],
            "failed_media_count": health["failed_media_count"],
            "media_failure_reasons": health["media_failure_reasons"],
            "warnings": health["warnings"],
        }
        result.append(d)
    return result


def list_conversation_senders(conn: sqlite3.Connection, conversation_id: int) -> list[dict[str, Any]]:
    """Return distinct senders in a conversation ordered by message count descending."""
    rows = conn.execute(
        f"""
        SELECT m.sender_uid,
               COALESCE(MAX(NULLIF(NULLIF(m.sender_name_snapshot, ''), m.sender_uid)), m.sender_uid) AS display_name,
               COUNT(*) AS message_count
        FROM messages m
        WHERE m.conversation_id = ? AND {SPEAKER_SQL}
        GROUP BY m.sender_uid
        ORDER BY message_count DESC, display_name ASC
        """,
        (conversation_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_conversation_messages(
    conn: sqlite3.Connection,
    conversation_id: int,
    limit: int = 100,
    offset: int = 0,
    order: str = "asc",
    *,
    query: str | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    date: str | None = None,
    weekday: int | None = None,
    hour: int | None = None,
    window_start_ms: int | None = None,
    window_end_ms: int | None = None,
    sender_uid: str | None = None,
    msg_type: str | None = None,
    has_media: bool | None = None,
    userdict_path: Path | None = None,
) -> dict[str, Any]:
    order_sql = "DESC" if order.lower() == "desc" else "ASC"

    filter_clauses, filter_params = _build_message_filters(
        year=year,
        start_date=start_date,
        end_date=end_date,
        date=date,
        weekday=weekday,
        hour=hour,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        sender_uid=sender_uid,
        msg_type=msg_type,
        has_media=has_media,
    )

    where_clauses = ["m.conversation_id = ?"]
    params: list[Any] = [conversation_id]
    join_fts = ""

    clean_q = str(query or "").strip()
    if clean_q:
        fts_expr = build_fts_query(clean_q, userdict_path=userdict_path)
        if not fts_expr:
            return {"conversation_id": conversation_id, "total": 0, "items": []}
        join_fts = "JOIN messages_fts ON messages_fts.message_id = m.id"
        where_clauses.append("messages_fts MATCH ?")
        params.append(fts_expr)

    where_clauses.extend(filter_clauses)
    params.extend(filter_params)
    where_sql = " AND ".join(where_clauses)

    total_row = conn.execute(
        f"SELECT COUNT(*) AS cnt FROM messages m {join_fts} WHERE {where_sql}",
        params,
    ).fetchone()
    total = int(total_row["cnt"]) if total_row else 0

    rows = conn.execute(
        f"""
        SELECT m.id, m.conversation_id, m.platform, m.external_msg_id, m.id_stability,
               m.source_batch_id, m.source_record_index, m.sender_uid,
               m.sender_name_snapshot, m.timestamp_ms, {MESSAGE_KIND_SQL} AS msg_type, m.content_text,
               m.reply_to_external_id, m.mentions_json, m.status
        FROM messages m
        {join_fts}
        WHERE {where_sql}
        ORDER BY m.timestamp_ms {order_sql}, m.id {order_sql}
        LIMIT ? OFFSET ?
        """,
        [*params, limit, offset],
    ).fetchall()

    msg_ids = [int(r["id"]) for r in rows]
    media_by_msg = _fetch_media_by_msg_ids(conn, msg_ids)

    items = []
    for r in rows:
        d = _message_with_display_text(conn, r, r["platform"])
        try:
            d["mentions"] = json.loads(d.pop("mentions_json") or "[]")
        except Exception:
            d["mentions"] = []
        d["media"] = media_by_msg.get(int(r["id"]), [])
        items.append(d)

    return {"conversation_id": conversation_id, "total": total, "items": items}


def list_batches(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.*, c.title AS conversation_title, c.platform
        FROM import_batches b
        LEFT JOIN conversations c ON c.id = b.conversation_id
        ORDER BY b.id DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_batch_detail(conn: sqlite3.Connection, batch_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT b.*, c.title AS conversation_title, c.platform
        FROM import_batches b
        LEFT JOIN conversations c ON c.id = b.conversation_id
        WHERE b.id = ?
        """,
        (batch_id,),
    ).fetchone()
    if row is None:
        return None
    d = dict(row)
    try:
        d["report"] = json.loads(d.get("report_json") or "{}")
    except Exception:
        d["report"] = {}
    return d


def get_message_context(
    conn: sqlite3.Connection,
    message_id: int,
    window: int = 5,
    *,
    direction: str = "both",
    include_media: bool = False,
) -> dict[str, Any] | None:
    """Center on one message, or extend a timeline strictly past its edge cursor."""
    if direction not in ("both", "before", "after"):
        raise ValueError("Invalid context direction")
    fields = f"""m.id, m.sender_uid, m.sender_name_snapshot, m.timestamp_ms,
                 {MESSAGE_KIND_SQL} AS msg_type, m.content_text, m.status"""
    target = conn.execute(
        f"""SELECT {fields}, m.conversation_id, m.platform, c.title AS conversation_title
            FROM messages m JOIN conversations c ON c.id = m.conversation_id
            WHERE m.id = ?""",
        (message_id,),
    ).fetchone()
    if target is None:
        return None

    conv_id = int(target["conversation_id"])
    size = max(1, int(window))

    def neighbors(earlier: bool):
        op, order = ("<", "DESC") if earlier else (">", "ASC")
        # Use idx_messages_conv_ts. A timestamp alone skips messages in the same
        # millisecond, and page offsets shift when older history is backfilled.
        return conn.execute(
            f"""SELECT {fields} FROM messages m
                WHERE m.conversation_id = ? AND (m.timestamp_ms, m.id) {op} (?, ?)
                ORDER BY m.timestamp_ms {order}, m.id {order} LIMIT ?""",
            (conv_id, target["timestamp_ms"], message_id, size + 1),
        ).fetchall()

    before = neighbors(True) if direction != "after" else []
    after = neighbors(False) if direction != "before" else []
    rows = list(reversed(before[:size]))
    if direction == "both":
        rows.append(target)
    rows.extend(after[:size])
    media = _fetch_media_by_msg_ids(conn, [r["id"] for r in rows]) if include_media else {}
    timeline = []
    for row in rows:
        item = _message_with_display_text(conn, row, target["platform"])
        for key in ("conversation_id", "platform", "conversation_title"):
            item.pop(key, None)
        item["is_target"] = row["id"] == message_id
        if include_media:
            item["media"] = media.get(row["id"], [])
        timeline.append(item)

    return {
        "target_message_id": message_id,
        "conversation_id": conv_id,
        "conversation_title": target["conversation_title"],
        "platform": target["platform"],
        "has_before": direction == "after" or len(before) > size,
        "has_after": direction == "before" or len(after) > size,
        "items": timeline,
    }
