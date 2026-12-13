"""Atomic transactional reconciliation and ingestion pipeline."""

from __future__ import annotations

import collections
import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from chat_archive.adapters import discover_package_json_files, parse_export_file
from chat_archive.contacts import resolve_display_title
from chat_archive.db import DEFAULT_MEDIA_ROOT, init_db, segment_for_index
from chat_archive.media import cleanup_slot_stale_media, process_pending_media, recompute_batch_media_state
from chat_archive.message_text import strip_wechat_group_prefix
from chat_archive.models import NormalizedMessage, NormalizedPackage


def _same_qq_message(row: sqlite3.Row, msg: NormalizedMessage) -> bool:
    """Ignore decoder additions on old direct archives, but keep real edits and recalls."""
    if row["status"] != msg.status:
        return False
    try:
        before = json.loads(row["raw_payload_json"])
        after = json.loads(msg.raw_payload_json)
    except (ValueError, TypeError):
        return False
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    if not {"msg_id", "timestamp_ms", "msg_type", "content_text", "sender_uid"} <= before.keys():
        return False
    if before["content_text"] != row["content_text"] or after.get("content_text") != msg.content_text:
        return False
    for payload in (before, after):
        payload.pop("authored_text", None)
    # Older snapshots lacked media_hints, including for plain text. A new renderer
    # also replaced the placeholder text of old system notifications.
    if "media_hints" not in before and "media_hints" in after:
        after.pop("media_hints")
        if before["msg_type"] == "system" and msg.msg_type == "system":
            before.pop("content_text")
            after.pop("content_text", None)
    return before == after


def _same_wechat_message(row: sqlite3.Row | dict[str, Any], msg: NormalizedMessage) -> bool:
    """Ignore legacy WeChat group '<sender_uid>:\\n' prefix stripping when re-archiving."""
    if row["status"] != msg.status:
        return False
    cleaned_old = strip_wechat_group_prefix("wechat", str(row["content_text"] or ""), msg.sender_uid)
    if cleaned_old != msg.content_text:
        return False
    try:
        before = json.loads(row["raw_payload_json"])
        after = json.loads(msg.raw_payload_json)
    except (ValueError, TypeError):
        return False
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    if not {"local_id", "timestamp_ms", "msg_type", "sender_uid"} <= before.keys():
        return False
    before["content_text"] = strip_wechat_group_prefix("wechat", str(before.get("content_text") or ""), msg.sender_uid)
    return before == after


def _upsert_account(conn: sqlite3.Connection, pkg: NormalizedPackage) -> int:
    row = conn.execute(
        "SELECT id FROM accounts WHERE platform = ? AND external_uid = ?",
        (pkg.account.platform, pkg.account.external_uid),
    ).fetchone()
    if row is not None:
        if pkg.account.nickname:
            conn.execute(
                "UPDATE accounts SET nickname = ? WHERE id = ?",
                (pkg.account.nickname, row["id"]),
            )
        return int(row["id"])
    cur = conn.execute(
        "INSERT INTO accounts (platform, external_uid, nickname, avatar_path) VALUES (?, ?, ?, ?)",
        (pkg.account.platform, pkg.account.external_uid, pkg.account.nickname, pkg.account.avatar_path),
    )
    return int(cur.lastrowid)


def _upsert_conversation(
    conn: sqlite3.Connection,
    account_id: int,
    pkg: NormalizedPackage,
    update_coverage: bool = True,
) -> int:
    in_remark = str(getattr(pkg.conversation, "contact_remark", "") or "").strip()
    in_nickname = str(getattr(pkg.conversation, "contact_nickname", "") or "").strip()
    in_peer_uin = str(getattr(pkg.conversation, "peer_uin", "") or "").strip()
    if pkg.conversation.chat_type == "private":
        for mem in pkg.members:
            if mem.external_uid == pkg.conversation.external_chat_id or (
                in_peer_uin and mem.external_uid == in_peer_uin
            ):
                if not in_remark and mem.remark_name:
                    in_remark = str(mem.remark_name).strip()
                if not in_nickname and mem.display_name:
                    in_nickname = str(mem.display_name).strip()
                break

    new_start = pkg.window_start_ms if (pkg.window_start_ms is not None and int(pkg.window_start_ms) > 0) else None
    new_end = pkg.window_end_ms if (pkg.window_end_ms is not None and int(pkg.window_end_ms) > 0) else None

    row = conn.execute(
        """
        SELECT id, title, contact_remark, contact_nickname, peer_uin, title_source,
               coverage_start_ms, coverage_end_ms
        FROM conversations
        WHERE account_id = ? AND platform = ? AND external_chat_id = ?
        """,
        (account_id, pkg.conversation.platform, pkg.conversation.external_chat_id),
    ).fetchone()
    if row is not None:
        conv_id = int(row["id"])
        merged_puin = in_peer_uin or str(row["peer_uin"] or "").strip()
        best_title, best_remark, best_nick, best_src = resolve_display_title(
            existing_title=str(row["title"] or ""),
            existing_remark=str(row["contact_remark"] or ""),
            existing_nickname=str(row["contact_nickname"] or ""),
            existing_source=str(row["title_source"] or ""),
            external_chat_id=pkg.conversation.external_chat_id,
            peer_uin=merged_puin,
            platform=pkg.conversation.platform,
            chat_type=pkg.conversation.chat_type,
            incoming_remark=in_remark,
            incoming_nickname=in_nickname,
            incoming_title=pkg.conversation.title,
        )
        if update_coverage:
            ex_s_raw = row["coverage_start_ms"]
            ex_e_raw = row["coverage_end_ms"]
            existing_start = int(ex_s_raw) if (ex_s_raw is not None and int(ex_s_raw) > 0) else None
            existing_end = int(ex_e_raw) if (ex_e_raw is not None and int(ex_e_raw) > 0) else None
            valid_starts = [x for x in (existing_start, new_start) if x is not None and x > 0]
            valid_ends = [x for x in (existing_end, new_end) if x is not None and x > 0]
            merged_start = min(valid_starts) if valid_starts else None
            merged_end = max(valid_ends) if valid_ends else None
            conn.execute(
                """
                UPDATE conversations
                SET title = ?,
                    contact_remark = ?,
                    contact_nickname = ?,
                    peer_uin = ?,
                    title_source = ?,
                    member_count = CASE WHEN ? > member_count THEN ? ELSE member_count END,
                    coverage_start_ms = ?,
                    coverage_end_ms = ?,
                    last_success_sync_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    best_title,
                    best_remark,
                    best_nick,
                    merged_puin,
                    best_src,
                    pkg.conversation.member_count,
                    pkg.conversation.member_count,
                    merged_start,
                    merged_end,
                    conv_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE conversations
                SET title = ?,
                    contact_remark = ?,
                    contact_nickname = ?,
                    peer_uin = ?,
                    title_source = ?
                WHERE id = ?
                """,
                (best_title, best_remark, best_nick, merged_puin, best_src, conv_id),
            )
    else:
        best_title, best_remark, best_nick, best_src = resolve_display_title(
            external_chat_id=pkg.conversation.external_chat_id,
            peer_uin=in_peer_uin,
            platform=pkg.conversation.platform,
            chat_type=pkg.conversation.chat_type,
            incoming_remark=in_remark,
            incoming_nickname=in_nickname,
            incoming_title=pkg.conversation.title,
        )
        cov_start = new_start if update_coverage else None
        cov_end = new_end if update_coverage else None
        last_sync = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')" if update_coverage else "NULL"
        cur = conn.execute(
            f"""
            INSERT INTO conversations (
                account_id, platform, external_chat_id, chat_type, title,
                contact_remark, contact_nickname, peer_uin, title_source,
                member_count, coverage_start_ms, coverage_end_ms, last_success_sync_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {last_sync})
            """,
            (
                account_id,
                pkg.conversation.platform,
                pkg.conversation.external_chat_id,
                pkg.conversation.chat_type,
                best_title,
                best_remark,
                best_nick,
                in_peer_uin,
                best_src,
                pkg.conversation.member_count,
                cov_start,
                cov_end,
            ),
        )
        conv_id = int(cur.lastrowid)

    for mem in pkg.members:
        conn.execute(
            """
            INSERT INTO conversation_members (
                conversation_id, platform, external_uid, display_name, remark_name, role
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(conversation_id, platform, external_uid) DO UPDATE SET
                display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE conversation_members.display_name END,
                remark_name = COALESCE(excluded.remark_name, conversation_members.remark_name),
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (conv_id, mem.platform, mem.external_uid, mem.display_name, mem.remark_name, mem.role),
        )
    return conv_id


def ingest_package(
    conn: sqlite3.Connection,
    pkg: NormalizedPackage,
    media_root: Path | str | None = None,
    userdict_path: Path | None = None,
    advance_watermark: bool = True,
    scanned_window_start_ms: int | None = None,
    scanned_window_end_ms: int | None = None,
    pages_fetched: int = 1,
    pages_expected: int | None = None,
    pre_commit_hook: Callable[[], None] | None = None,
    progress_cb: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Ingest one NormalizedPackage atomically for text + batch/cursor state, then process media."""
    init_db(conn)

    valid_msg_ts = [int(m.timestamp_ms) for m in pkg.messages if int(m.timestamp_ms or 0) > 0]
    raw_ws = scanned_window_start_ms if scanned_window_start_ms is not None else pkg.window_start_ms
    raw_we = scanned_window_end_ms if scanned_window_end_ms is not None else pkg.window_end_ms
    effective_win_start = (
        int(raw_ws)
        if (raw_ws is not None and int(raw_ws) > 0)
        else (min(valid_msg_ts) if valid_msg_ts else None)
    )
    effective_win_end = (
        int(raw_we)
        if (raw_we is not None and int(raw_we) > 0)
        else (max(valid_msg_ts) if valid_msg_ts else None)
    )

    # Detect repeat package (same main JSON SHA256 already committed earlier)
    prev_repeat = conn.execute(
        "SELECT id FROM import_batches WHERE package_sha256 = ? AND text_status = 'committed' LIMIT 1",
        (pkg.package_sha256,),
    ).fetchone()
    is_repeat_package = 1 if prev_repeat is not None else 0

    derived_counts = collections.Counter(
        m.external_msg_id for m in pkg.messages if m.id_stability == "derived" and m.external_msg_id
    )
    duplicate_derived_ids = {mid for mid, cnt in derived_counts.items() if cnt > 1}

    inserted_count = 0
    matched_existing_count = 0
    changed_existing_count = 0
    ambiguous_count = 0

    media_ref_count = 0
    media_asset_refs: list[tuple[int, int, int]] = []  # (msg_id, media_asset_id, resource_index)
    orphan_count = len(pkg.orphan_files)

    batch_id: int | None = None
    conv_id: int | None = None
    account_id: int | None = None

    try:
        account_id = _upsert_account(conn, pkg)
        conv_id = _upsert_conversation(conn, account_id, pkg, update_coverage=advance_watermark)

        cur = conn.execute(
            """
            INSERT INTO import_batches (
                account_id, conversation_id, source_type, source_uri,
                package_sha256, is_repeat_package, window_start_ms, window_end_ms,
                total_records, status, text_status, media_status, scan_complete
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', 'pending', 'pending', ?)
            """,
            (
                account_id,
                conv_id,
                pkg.source_type,
                pkg.source_uri,
                pkg.package_sha256,
                is_repeat_package,
                effective_win_start,
                effective_win_end,
                len(pkg.messages),
                1 if advance_watermark else 0,
            ),
        )
        batch_id = int(cur.lastrowid)

        # Pre-load existing stable/derived messages for this conversation in bulk to avoid N per-row SELECTs.
        existing_by_ext_id: dict[str, dict[str, Any]] = {}
        for er in conn.execute(
            """
            SELECT m.id, m.external_msg_id, m.content_hash, m.content_text, m.raw_payload_json, m.status,
                   b.source_type AS existing_source_type
            FROM messages m
            JOIN import_batches b ON b.id = m.source_batch_id
            WHERE m.account_id = ? AND m.conversation_id = ?
              AND m.external_msg_id IS NOT NULL
              AND m.id_stability IN ('stable', 'derived')
            """,
            (account_id, conv_id),
        ).fetchall():
            ext_k = er["external_msg_id"]
            if ext_k is not None:
                existing_by_ext_id[str(ext_k)] = {
                    "id": int(er["id"]),
                    "content_hash": er["content_hash"],
                    "content_text": er["content_text"],
                    "raw_payload_json": er["raw_payload_json"],
                    "status": er["status"],
                    "existing_source_type": er["existing_source_type"],
                }

        # Cache known media_assets source keys during this transaction to reduce per-attachment SELECTs.
        media_asset_by_source: dict[str, int] = {}

        total_msgs = len(pkg.messages)
        if progress_cb is not None:
            progress_cb("ingest", 0, total_msgs, f"写入与建索引 0 / {total_msgs:,}", inserted=0, matched=0)

        for msg_idx, msg in enumerate(pkg.messages):
            effective_stability = msg.id_stability
            if msg.id_stability == "derived" and msg.external_msg_id in duplicate_derived_ids:
                effective_stability = "fallback"
                ambiguous_count += 1

            existing_row = None
            if effective_stability in ("stable", "derived") and msg.external_msg_id is not None:
                existing_row = existing_by_ext_id.get(str(msg.external_msg_id))
            else:
                existing_row = conn.execute(
                    """
                    SELECT m.id, m.content_hash, m.content_text, m.raw_payload_json, m.status,
                           b.source_type AS existing_source_type
                    FROM messages m
                    JOIN import_batches b ON b.id = m.source_batch_id
                    WHERE m.source_package_sha256 = ? AND m.source_record_index = ?
                      AND m.id_stability = 'fallback'
                    """,
                    (pkg.package_sha256, msg.source_record_index),
                ).fetchone()
                if existing_row is None and not is_repeat_package:
                    ambiguous_count += 1

            if existing_row is not None:
                msg_id = int(existing_row["id"])
                same_source_type = existing_row["existing_source_type"] == pkg.source_type
                if same_source_type:
                    if existing_row["content_hash"] == msg.content_hash or (
                        pkg.source_type == "qq_direct" and _same_qq_message(existing_row, msg)
                    ):
                        matched_existing_count += 1
                    elif pkg.source_type == "wechat_direct" and _same_wechat_message(existing_row, msg):
                        matched_existing_count += 1
                        if existing_row["content_text"] != msg.content_text:
                            conn.execute(
                                "UPDATE messages SET content_text = ?, content_hash = ?, raw_payload_json = ? WHERE id = ?",
                                (msg.content_text, msg.content_hash, msg.raw_payload_json, msg_id),
                            )
                            conn.execute("DELETE FROM messages_fts WHERE message_id = ?", (msg_id,))
                            conn.execute(
                                "INSERT INTO messages_fts (message_id, conversation_id, segmented_text) VALUES (?, ?, ?)",
                                (msg_id, conv_id, segment_for_index(msg.content_text, userdict_path=userdict_path)),
                            )
                    else:
                        changed_existing_count += 1
                        conn.execute(
                            """
                            INSERT INTO message_events (
                                message_id, batch_id, event_type, event_timestamp_ms,
                                operator_uid, before_content, after_content, raw_event_json
                            )
                            VALUES (?, ?, 'edited', ?, ?, ?, ?, ?)
                            """,
                            (
                                msg_id,
                                batch_id,
                                msg.timestamp_ms,
                                msg.sender_uid,
                                existing_row["content_text"],
                                msg.content_text,
                                msg.raw_payload_json,
                            ),
                        )
                else:
                    # Cross-source reconciliation (e.g., qce_file <-> qce_api):
                    # different raw JSON shapes should not generate false 'edited' events.
                    if existing_row["status"] != "recalled" and msg.status == "recalled":
                        changed_existing_count += 1
                        conn.execute(
                            """
                            INSERT INTO message_events (
                                message_id, batch_id, event_type, event_timestamp_ms,
                                operator_uid, before_content, after_content, raw_event_json
                            )
                            VALUES (?, ?, 'recalled', ?, ?, ?, ?, ?)
                            """,
                            (
                                msg_id,
                                batch_id,
                                msg.timestamp_ms,
                                msg.sender_uid,
                                existing_row["content_text"],
                                msg.content_text,
                                msg.raw_payload_json,
                            ),
                        )
                    else:
                        matched_existing_count += 1
            else:
                ins = conn.execute(
                    """
                    INSERT INTO messages (
                        account_id, platform, conversation_id, external_msg_id, id_stability,
                        source_batch_id, source_package_sha256, source_record_index,
                        sender_uid, sender_name_snapshot, timestamp_ms, msg_type,
                        content_text, reply_to_external_id, mentions_json, status,
                        content_hash, raw_payload_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        account_id,
                        pkg.conversation.platform,
                        conv_id,
                        msg.external_msg_id,
                        effective_stability,
                        batch_id,
                        pkg.package_sha256,
                        msg.source_record_index,
                        msg.sender_uid,
                        msg.sender_name_snapshot,
                        msg.timestamp_ms,
                        msg.msg_type,
                        msg.content_text,
                        msg.reply_to_external_id,
                        json.dumps(msg.mentions, ensure_ascii=False),
                        msg.status,
                        msg.content_hash,
                        msg.raw_payload_json,
                    ),
                )
                msg_id = int(ins.lastrowid)
                inserted_count += 1
                if effective_stability in ("stable", "derived") and msg.external_msg_id is not None:
                    existing_by_ext_id[str(msg.external_msg_id)] = {
                        "id": msg_id,
                        "content_hash": msg.content_hash,
                        "content_text": msg.content_text,
                        "raw_payload_json": msg.raw_payload_json,
                        "status": msg.status,
                        "existing_source_type": pkg.source_type,
                    }

                segmented = segment_for_index(msg.content_text, userdict_path=userdict_path)
                conn.execute(
                    "INSERT INTO messages_fts (message_id, conversation_id, segmented_text) VALUES (?, ?, ?)",
                    (msg_id, conv_id, segmented),
                )

            # Register media_assets rows as pending inside transaction (no file copy yet)
            for mref in msg.media_refs:
                media_ref_count += 1
                source_key = (
                    mref.source_key
                    or mref.source_path
                    or f"missing:{batch_id}:{msg.source_record_index}:{mref.resource_index}"
                )
                ready_link = (
                    conn.execute(
                        """
                        SELECT ma.id
                        FROM message_media mm
                        JOIN media_assets ma ON ma.id = mm.media_asset_id
                        WHERE mm.message_id = ? AND mm.resource_index = ? AND ma.download_status = 'ready'
                        LIMIT 1
                        """,
                        (msg_id, mref.resource_index),
                    ).fetchone()
                    if existing_row is not None
                    else None
                )
                if ready_link is not None:
                    asset_id = int(ready_link["id"])
                    cleanup_slot_stale_media(conn, msg_id, mref.resource_index, asset_id)
                else:
                    cached_aid = media_asset_by_source.get(source_key)
                    if cached_aid is not None:
                        asset_id = cached_aid
                    else:
                        asset_row = conn.execute(
                            "SELECT id FROM media_assets WHERE source_url_or_path = ?",
                            (source_key,),
                        ).fetchone()
                        if asset_row is not None:
                            asset_id = int(asset_row["id"])
                        else:
                            init_err = None if mref.expected_present else (mref.error_code or "MEDIA_MISSING")
                            a_cur = conn.execute(
                                """
                                INSERT INTO media_assets (
                                    source_url_or_path, media_type, file_size, download_status, last_error
                                )
                                VALUES (?, ?, ?, 'pending', ?)
                                """,
                                (source_key, mref.media_type, mref.file_size, init_err),
                            )
                            asset_id = int(a_cur.lastrowid)
                        media_asset_by_source[source_key] = asset_id
                conn.execute(
                    """
                    INSERT OR IGNORE INTO message_media (message_id, media_asset_id, resource_index)
                    VALUES (?, ?, ?)
                    """,
                    (msg_id, asset_id, mref.resource_index),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO batch_media_refs (batch_id, message_id, resource_index)
                    VALUES (?, ?, ?)
                    """,
                    (batch_id, msg_id, mref.resource_index),
                )
                media_asset_refs.append((msg_id, asset_id, mref.resource_index))

            if progress_cb is not None and ((msg_idx + 1) % 1000 == 0 or (msg_idx + 1) == total_msgs):
                progress_cb(
                    "ingest",
                    msg_idx + 1,
                    total_msgs,
                    f"写入与建索引 {msg_idx + 1:,} / {total_msgs:,}",
                    inserted=inserted_count,
                    matched=matched_existing_count,
                )

        # Advance sync_cursors and record sync_windows ONLY when scan is complete
        if advance_watermark:
            conn.execute(
                """
                INSERT INTO sync_cursors (
                    account_id, adapter_name, conversation_id,
                    cursor_lower_bound_ms, cursor_upper_bound_ms,
                    last_scanned_window_start_ms, last_scanned_window_end_ms,
                    cursor_external_msg_id, last_batch_id,
                    last_attempt_at, last_success_at, last_error,
                    consecutive_failures, sync_status
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    NULL, 0, 'ok'
                )
                ON CONFLICT(account_id, adapter_name, conversation_id) DO UPDATE SET
                    cursor_lower_bound_ms = CASE
                        WHEN sync_cursors.cursor_lower_bound_ms IS NULL THEN excluded.cursor_lower_bound_ms
                        WHEN excluded.cursor_lower_bound_ms IS NULL THEN sync_cursors.cursor_lower_bound_ms
                        WHEN excluded.cursor_lower_bound_ms < sync_cursors.cursor_lower_bound_ms THEN excluded.cursor_lower_bound_ms
                        ELSE sync_cursors.cursor_lower_bound_ms
                    END,
                    cursor_upper_bound_ms = CASE
                        WHEN sync_cursors.cursor_upper_bound_ms IS NULL THEN excluded.cursor_upper_bound_ms
                        WHEN excluded.cursor_upper_bound_ms IS NULL THEN sync_cursors.cursor_upper_bound_ms
                        WHEN excluded.cursor_upper_bound_ms > sync_cursors.cursor_upper_bound_ms THEN excluded.cursor_upper_bound_ms
                        ELSE sync_cursors.cursor_upper_bound_ms
                    END,
                    last_scanned_window_start_ms = excluded.last_scanned_window_start_ms,
                    last_scanned_window_end_ms = excluded.last_scanned_window_end_ms,
                    cursor_external_msg_id = COALESCE(excluded.cursor_external_msg_id, sync_cursors.cursor_external_msg_id),
                    last_batch_id = excluded.last_batch_id,
                    last_attempt_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    last_success_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    last_error = NULL,
                    consecutive_failures = 0,
                    sync_status = 'ok',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (
                    account_id,
                    pkg.source_type,
                    conv_id,
                    effective_win_start,
                    effective_win_end,
                    effective_win_start,
                    effective_win_end,
                    pkg.messages[-1].external_msg_id if pkg.messages else None,
                    batch_id,
                ),
            )
            if effective_win_start is not None and effective_win_end is not None:
                conn.execute(
                    """
                    INSERT INTO sync_windows (
                        account_id, conversation_id, adapter_name, batch_id,
                        window_start_ms, window_end_ms, scan_complete,
                        pages_fetched, pages_expected
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        account_id,
                        conv_id,
                        pkg.source_type,
                        batch_id,
                        effective_win_start,
                        effective_win_end,
                        pages_fetched,
                        pages_expected if pages_expected is not None else pages_fetched,
                    ),
                )

        if pre_commit_hook is not None:
            pre_commit_hook()

        initial_media_status = "not_needed" if media_ref_count == 0 else "pending"
        initial_media_pending = media_ref_count
        text_report = {
            "batch_id": batch_id,
            "conversation_id": conv_id,
            "platform": pkg.conversation.platform,
            "title": pkg.conversation.title,
            "source_type": pkg.source_type,
            "source_uri": pkg.source_uri,
            "package_sha256": pkg.package_sha256,
            "is_repeat_package": bool(is_repeat_package),
            "window_start_ms": effective_win_start,
            "window_end_ms": effective_win_end,
            "scan_complete": bool(advance_watermark),
            "total_records": len(pkg.messages),
            "inserted_count": inserted_count,
            "matched_existing_count": matched_existing_count,
            "changed_existing_count": changed_existing_count,
            "ambiguous_count": ambiguous_count,
            "status": "success",
            "text_status": "committed",
            "media_status": initial_media_status,
            "media_referenced": media_ref_count,
            "media_ready": 0,
            "media_missing": 0,
            "media_pending": initial_media_pending,
            "media_retry_count": 0,
            "media_last_error": None,
            "media_orphan_files": orphan_count,
            "orphan_files": pkg.orphan_files,
        }

        conn.execute(
            """
            UPDATE import_batches
            SET inserted_count = ?,
                matched_existing_count = ?,
                changed_existing_count = ?,
                ambiguous_count = ?,
                media_referenced = ?,
                media_ready = 0,
                media_missing = 0,
                media_pending = ?,
                media_orphan_files = ?,
                status = 'success',
                text_status = 'committed',
                media_status = ?,
                committed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                report_json = ?
            WHERE id = ?
            """,
            (
                inserted_count,
                matched_existing_count,
                changed_existing_count,
                ambiguous_count,
                media_ref_count,
                initial_media_pending,
                orphan_count,
                initial_media_status,
                json.dumps(text_report, ensure_ascii=False),
                batch_id,
            ),
        )

        # Atomic commit: messages + FTS + batch text_status + sync_cursor/sync_windows!
        conn.commit()
    except Exception as exc:
        conn.rollback()
        # Record failed batch audit WITHOUT advancing watermark or conversation coverage
        err_acc_id = _upsert_account(conn, pkg)
        err_conv_id = _upsert_conversation(conn, err_acc_id, pkg, update_coverage=False)
        conn.execute(
            """
            INSERT INTO import_batches (
                account_id, conversation_id, source_type, source_uri,
                package_sha256, is_repeat_package, window_start_ms, window_end_ms,
                total_records, status, text_status, media_status, scan_complete, error_message
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'failed', 'failed', 'failed', 0, ?)
            """,
            (
                err_acc_id,
                err_conv_id,
                pkg.source_type,
                pkg.source_uri,
                pkg.package_sha256,
                is_repeat_package,
                effective_win_start,
                effective_win_end,
                len(pkg.messages),
                str(exc),
            ),
        )
        conn.commit()
        raise

    # Post-commit media materialization: failures here NEVER leave batch stuck in 'running'
    m_root = Path(media_root) if media_root is not None else DEFAULT_MEDIA_ROOT
    batch_asset_ids = sorted({a_id for _, a_id, _ in media_asset_refs})

    if media_ref_count > 0:
        conn.execute(
            "UPDATE import_batches SET media_status = 'processing' WHERE id = ?",
            (batch_id,),
        )
        conn.commit()
        try:
            def _on_media_progress(done: int, total: int, ready: int) -> None:
                if progress_cb is not None:
                    progress_cb(
                        "media",
                        done,
                        total,
                        f"处理附件 {done:,} / {total:,}（就绪 {ready:,}）",
                        media_ready=ready,
                    )

            process_pending_media(
                conn,
                media_root=m_root,
                asset_ids=batch_asset_ids,
                progress_cb=_on_media_progress if progress_cb is not None else None,
            )
        except Exception as exc:
            recompute_batch_media_state(
                conn,
                batch_id,
                media_last_error=str(exc),
                increment_retry=True,
            )
            raise
        # Remove stale failed/pending links on any slot that now has a ready asset
        for m_id, _a_id, r_idx in media_asset_refs:
            r_row = conn.execute(
                """
                SELECT ma.id
                FROM message_media mm
                JOIN media_assets ma ON ma.id = mm.media_asset_id
                WHERE mm.message_id = ? AND mm.resource_index = ? AND ma.download_status = 'ready'
                LIMIT 1
                """,
                (m_id, r_idx),
            ).fetchone()
            if r_row is not None:
                cleanup_slot_stale_media(conn, m_id, r_idx, int(r_row["id"]))
        conn.commit()

    media_state = recompute_batch_media_state(conn, batch_id)

    # Also refresh any earlier committed batches on this conversation whose shared media just finished
    prior_incomplete = conn.execute(
        """
        SELECT id
        FROM import_batches
        WHERE conversation_id = ?
          AND id != ?
          AND text_status = 'committed'
          AND media_status IN ('pending', 'processing', 'partial_failed', 'failed')
        """,
        (conv_id, batch_id),
    ).fetchall()
    for pr in prior_incomplete:
        recompute_batch_media_state(conn, int(pr["id"]))

    text_report.update(media_state)
    return text_report


def ingest_path(
    conn: sqlite3.Connection,
    path: Path | str,
    media_root: Path | str | None = None,
    userdict_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Discover and ingest one or more export packages from a file or directory."""
    target = Path(path)
    json_files = discover_package_json_files(target)
    if not json_files:
        raise ValueError(f"No recognized WeFlow ChatLab or QCE export JSON found in {target}")
    results: list[dict[str, Any]] = []
    for jf in json_files:
        pkg = parse_export_file(jf)
        results.append(ingest_package(conn, pkg, media_root=media_root, userdict_path=userdict_path))
    return results
