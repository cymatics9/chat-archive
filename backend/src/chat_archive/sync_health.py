"""Sync health, scanned interval merging, gap detection, and failure recording."""

from __future__ import annotations

import datetime
import sqlite3
from typing import Any

from chat_archive.media import LOCAL_MISSING_ERROR_CODES

LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=8))


def _fmt_local_ms(ts_ms: int | None) -> str | None:
    if ts_ms is None:
        return None
    return datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=LOCAL_TZ).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def merge_intervals(intervals: list[tuple[int, int]], tolerance_ms: int = 0) -> list[tuple[int, int]]:
    """Merge overlapping or adjacent [start_ms, end_ms] intervals."""
    if not intervals:
        return []
    ordered = sorted((int(a), int(b)) for a, b in intervals if b >= a)
    merged: list[tuple[int, int]] = [ordered[0]]
    for s, e in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e + tolerance_ms:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def record_sync_failure(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    adapter_name: str,
    conversation_id: int,
    error_msg: str,
    auth_expired: bool = False,
    window_start_ms: int | None = None,
    window_end_ms: int | None = None,
    pages_fetched: int = 0,
    pages_expected: int | None = None,
    source_uri: str = "",
) -> int:
    """Record a failed or partial sync attempt WITHOUT advancing cursor watermarks."""
    new_status = "auth_expired" if auth_expired else "failed"
    uri = source_uri or f"{adapter_name}://conv/{conversation_id}"

    b_cur = conn.execute(
        """
        INSERT INTO import_batches (
            account_id, conversation_id, source_type, source_uri,
            package_sha256, is_repeat_package, window_start_ms, window_end_ms,
            total_records, status, text_status, media_status, scan_complete, error_message
        )
        VALUES (?, ?, ?, ?, '', 0, ?, ?, 0, 'failed', 'failed', 'not_needed', 0, ?)
        """,
        (account_id, conversation_id, adapter_name, uri, window_start_ms, window_end_ms, error_msg),
    )
    batch_id = int(b_cur.lastrowid)

    conn.execute(
        """
        INSERT INTO sync_cursors (
            account_id, adapter_name, conversation_id,
            last_attempt_at, last_error, consecutive_failures, sync_status
        )
        VALUES (?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?, 1, ?)
        ON CONFLICT(account_id, adapter_name, conversation_id) DO UPDATE SET
            last_attempt_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            last_error = excluded.last_error,
            consecutive_failures = sync_cursors.consecutive_failures + 1,
            sync_status = excluded.sync_status,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        """,
        (account_id, adapter_name, conversation_id, error_msg, new_status),
    )

    if window_start_ms is not None and window_end_ms is not None:
        conn.execute(
            """
            INSERT INTO sync_windows (
                account_id, conversation_id, adapter_name, batch_id,
                window_start_ms, window_end_ms, scan_complete,
                pages_fetched, pages_expected
            )
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                account_id,
                conversation_id,
                adapter_name,
                batch_id,
                window_start_ms,
                window_end_ms,
                pages_fetched,
                pages_expected,
            ),
        )
    conn.commit()
    return batch_id


def get_conversation_sync_health(
    conn: sqlite3.Connection,
    conversation_id: int,
    gap_threshold_ms: int = 60_000,
) -> dict[str, Any]:
    """Compute coverage intervals, detected gaps, cursor watermarks, media backlog, and warnings."""
    conv = conn.execute(
        "SELECT id, account_id, platform, external_chat_id, chat_type, title, coverage_start_ms, coverage_end_ms, last_success_sync_at FROM conversations WHERE id = ?",
        (conversation_id,),
    ).fetchone()
    if conv is None:
        raise ValueError(f"Conversation {conversation_id} not found")

    cursors = [
        dict(r)
        for r in conn.execute(
            """
            SELECT adapter_name, cursor_lower_bound_ms, cursor_upper_bound_ms,
                   last_scanned_window_start_ms, last_scanned_window_end_ms,
                   last_attempt_at, last_success_at, last_error,
                   consecutive_failures, sync_status
            FROM sync_cursors
            WHERE conversation_id = ?
            ORDER BY adapter_name ASC
            """,
            (conversation_id,),
        ).fetchall()
    ]

    complete_rows = conn.execute(
        """
        SELECT window_start_ms, window_end_ms, adapter_name, pages_fetched, pages_expected
        FROM sync_windows
        WHERE conversation_id = ? AND scan_complete = 1
        ORDER BY window_start_ms ASC, window_end_ms ASC
        """,
        (conversation_id,),
    ).fetchall()

    raw_intervals = [
        (int(r["window_start_ms"]), int(r["window_end_ms"]))
        for r in complete_rows
        if r["window_start_ms"] is not None
        and r["window_end_ms"] is not None
        and int(r["window_start_ms"]) > 0
        and int(r["window_end_ms"]) > 0
    ]
    merged = merge_intervals(raw_intervals, tolerance_ms=gap_threshold_ms)

    gaps: list[dict[str, Any]] = []
    for idx in range(len(merged) - 1):
        prev_end = merged[idx][1]
        next_start = merged[idx + 1][0]
        if next_start > prev_end + gap_threshold_ms:
            gaps.append(
                {
                    "gap_start_ms": prev_end,
                    "gap_end_ms": next_start,
                    "gap_start_local": _fmt_local_ms(prev_end),
                    "gap_end_local": _fmt_local_ms(next_start),
                    "duration_ms": next_start - prev_end,
                }
            )

    failed_scans = [
        dict(r)
        for r in conn.execute(
            """
            SELECT sw.batch_id, sw.adapter_name, sw.window_start_ms, sw.window_end_ms,
                   sw.pages_fetched, sw.pages_expected, ib.error_message, sw.created_at
            FROM sync_windows sw
            LEFT JOIN import_batches ib ON ib.id = sw.batch_id
            WHERE sw.conversation_id = ? AND sw.scan_complete = 0
            ORDER BY sw.id DESC
            LIMIT 20
            """,
            (conversation_id,),
        ).fetchall()
    ]

    slot_rows = conn.execute(
        """
        SELECT mm.message_id, mm.resource_index, ma.download_status, ma.last_error, ma.retry_count
        FROM messages m
        JOIN message_media mm ON mm.message_id = m.id
        JOIN media_assets ma ON ma.id = mm.media_asset_id
        WHERE m.conversation_id = ?
        """,
        (conversation_id,),
    ).fetchall()
    slot_states: dict[tuple[int, int], tuple[str, str | None, int]] = {}
    for sr in slot_rows:
        key = (int(sr["message_id"]), int(sr["resource_index"]))
        st = str(sr["download_status"])
        err = str(sr["last_error"]) if sr["last_error"] else None
        rc = int(sr["retry_count"] or 0)
        prev = slot_states.get(key)
        if prev is None:
            slot_states[key] = (st, err, rc)
        else:
            p_st, p_err, p_rc = prev
            if p_st == "ready" or st == "ready":
                slot_states[key] = ("ready", None, max(p_rc, rc))
            elif p_st == "pending" or st == "pending":
                slot_states[key] = ("pending", p_err or err, max(p_rc, rc))
            else:
                slot_states[key] = (st, p_err or err, max(p_rc, rc))

    ready_media = 0
    recovered_media = 0
    pending_media = 0
    missing_local_media = 0
    failed_media = 0
    media_failure_reasons: dict[str, int] = {}
    for st, err, rc in slot_states.values():
        if st == "ready":
            ready_media += 1
            if rc > 0:
                recovered_media += 1
        elif st == "pending":
            pending_media += 1
        elif st != "skipped_by_policy":
            failed_media += 1
            reason = err or "MEDIA_SOURCE_MISSING"
            media_failure_reasons[reason] = media_failure_reasons.get(reason, 0) + 1
            if reason in LOCAL_MISSING_ERROR_CODES:
                missing_local_media += 1

    warnings: list[dict[str, Any]] = []
    overall_status = "ok"

    for c in cursors:
        st = c["sync_status"]
        if st == "auth_expired":
            overall_status = "auth_expired"
            warnings.append(
                {
                    "code": "AUTH_EXPIRED",
                    "severity": "error",
                    "adapter": c["adapter_name"],
                    "message": f"{c['adapter_name']} 登录态或访问令牌已失效: {c['last_error'] or '请重新登录/刷新令牌'}",
                }
            )
        elif st == "failed" or int(c["consecutive_failures"] or 0) > 0:
            if overall_status != "auth_expired":
                overall_status = "failed"
            warnings.append(
                {
                    "code": "SYNC_FAILED",
                    "severity": "error",
                    "adapter": c["adapter_name"],
                    "message": f"{c['adapter_name']} 最近同步失败 ({c['consecutive_failures']} 次): {c['last_error'] or '未知错误'}",
                }
            )

    if gaps:
        if overall_status == "ok":
            overall_status = "degraded"
        for g in gaps:
            warnings.append(
                {
                    "code": "COVERAGE_GAP",
                    "severity": "warning",
                    "message": f"检测到未扫描覆盖缺口: {g['gap_start_local']} ~ {g['gap_end_local']}",
                    "gap": g,
                }
            )

    if failed_scans:
        if overall_status == "ok":
            overall_status = "degraded"
        warnings.append(
            {
                "code": "INCOMPLETE_SCAN_WINDOWS",
                "severity": "warning",
                "message": f"存在 {len(failed_scans)} 个未完成/中断的同步窗口，水位未推进，等待补跑",
            }
        )

    review_batches = conn.execute(
        """
        SELECT id, created_at
        FROM import_batches
        WHERE conversation_id = ?
          AND (text_status = 'needs_review' OR review_state = 'needs_review')
        ORDER BY id DESC
        """,
        (conversation_id,),
    ).fetchall()
    if review_batches:
        if overall_status == "ok":
            overall_status = "degraded"
        warnings.append(
            {
                "code": "BATCH_NEEDS_REVIEW",
                "severity": "warning",
                "batch_ids": [int(rb["id"]) for rb in review_batches],
                "message": f"存在 {len(review_batches)} 个历史未明运行批次（缺少足够提交/水位证据），保留待复核",
            }
        )

    if pending_media > 0 or failed_media > 0:
        reason_text = ", ".join(f"{k}: {v}" for k, v in sorted(media_failure_reasons.items()))
        warnings.append(
            {
                "code": "MEDIA_BACKLOG",
                "severity": "info" if failed_media == 0 else "warning",
                "message": (
                    f"媒体状态: 已就绪 {ready_media}（恢复 {recovered_media}），"
                    f"待重试 {pending_media}，本地找不到/未缓存 {missing_local_media}，总失败 {failed_media}"
                    + (f" ({reason_text})" if reason_text else "")
                ),
            }
        )

    cov_start = int(conv["coverage_start_ms"]) if (conv["coverage_start_ms"] is not None and int(conv["coverage_start_ms"]) > 0) else None
    cov_end = int(conv["coverage_end_ms"]) if (conv["coverage_end_ms"] is not None and int(conv["coverage_end_ms"]) > 0) else None

    return {
        "conversation_id": int(conv["id"]),
        "platform": conv["platform"],
        "title": conv["title"],
        "sync_status": overall_status,
        "coverage_start_ms": cov_start,
        "coverage_end_ms": cov_end,
        "last_success_sync_at": conv["last_success_sync_at"],
        "scanned_intervals": [
            {
                "start_ms": s,
                "end_ms": e,
                "start_local": _fmt_local_ms(s),
                "end_local": _fmt_local_ms(e),
            }
            for s, e in merged
        ],
        "gaps": gaps,
        "gap_count": len(gaps),
        "incomplete_scans": failed_scans,
        "cursors": cursors,
        "ready_media_count": ready_media,
        "recovered_media_count": recovered_media,
        "pending_media_count": pending_media,
        "missing_local_media_count": missing_local_media,
        "failed_media_count": failed_media,
        "media_failure_reasons": media_failure_reasons,
        "warnings": warnings,
    }
