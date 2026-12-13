"""QCE API alignment verifier, fixed-window paginated fetcher, and overlap backfill."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from chat_archive.adapters.qce_api import (
    QceApiClient,
    QceAuthError,
    QceError,
    _normalize_to_ms,
    napcat_messages_to_package,
)
from chat_archive.db import init_db
from chat_archive.ingest import ingest_package
from chat_archive.models import (
    NormalizedAccount,
    NormalizedConversation,
    NormalizedPackage,
)
from chat_archive.sync_health import record_sync_failure


def fetch_all_qce_window_pages(
    client: QceApiClient,
    *,
    chat_type: int,
    peer_uid: str,
    window_start_ms: int,
    window_end_ms: int,
    page_limit: int = 50,
    on_before_page: Callable[[int], None] | None = None,
    progress_out: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """Fetch ALL pages for a fixed [window_start_ms, window_end_ms] window.

    Handles QCE's pagination cache quirk:
    - Only page 1 sends forceRefresh=True; page >= 2 sends forceRefresh=False to reuse server cache.
    - QCE cache hits on intermediate pages may return hasNext=False while currentPage < totalPages,
      so loop termination checks `page < total_pages or has_next`.

    Returns (deduped_raw_messages, pages_fetched, total_pages).
    """
    seen_ids: set[str] = set()
    collected: list[dict[str, Any]] = []
    page = 1
    pages_fetched = 0
    total_pages = 1

    while True:
        if on_before_page is not None:
            on_before_page(page)
        data = client.fetch_messages_page(
            chat_type=chat_type,
            peer_uid=peer_uid,
            start_time_ms=window_start_ms,
            end_time_ms=window_end_ms,
            page=page,
            limit=page_limit,
            force_refresh=(page == 1),
        )
        pages_fetched += 1
        batch_msgs = data.get("messages") or []
        total_pages = max(1, int(data.get("totalPages") or 1))
        has_next = bool(data.get("hasNext"))
        if progress_out is not None:
            progress_out["pages_fetched"] = pages_fetched
            progress_out["pages_expected"] = total_pages

        for m in batch_msgs:
            mid = str(m.get("msgId") or "")
            if not mid or mid not in seen_ids:
                if mid:
                    seen_ids.add(mid)
                collected.append(m)

        if not batch_msgs:
            break
        if page >= total_pages and not has_next:
            break
        page += 1
        if page > 10_000:
            raise QceError("Pagination safety limit exceeded (>10,000 pages)")

    return collected, pages_fetched, total_pages


def verify_qce_file_api_alignment(
    client: QceApiClient,
    qce_json_path: Path | str,
    page_limit: int = 100,
) -> dict[str, Any]:
    """Verify conversation & message ID alignment between a QCE file export and live QCE API."""
    path = Path(qce_json_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    chat_info = raw.get("chatInfo") or {}
    chat_type_int = 2 if chat_info.get("type") == "group" else 1
    peer_uid = str(chat_info.get("peerUid") or "")
    file_self_uin = str(chat_info.get("selfUin") or "")
    file_msgs = raw.get("messages") or []
    file_ids = {str(m["id"]) for m in file_msgs}
    file_ts_by_id = {str(m["id"]): int(m["timestamp"]) for m in file_msgs}

    min_ts = min(int(m["timestamp"]) for m in file_msgs)
    max_ts = max(int(m["timestamp"]) for m in file_msgs)

    sys_info = client.system_info()
    api_self = (sys_info.get("napcat") or {}).get("selfInfo") or {}
    api_self_uin = str(api_self.get("uin") or "")

    api_msgs, pages_fetched, total_pages = fetch_all_qce_window_pages(
        client,
        chat_type=chat_type_int,
        peer_uid=peer_uid,
        window_start_ms=min_ts,
        window_end_ms=max_ts,
        page_limit=page_limit,
    )
    api_ids = {str(m.get("msgId") or "") for m in api_msgs if m.get("msgId")}
    api_ts_by_id = {
        str(m["msgId"]): _normalize_to_ms(m.get("msgTime"))
        for m in api_msgs
        if m.get("msgId")
    }

    intersection = file_ids & api_ids
    only_in_file = sorted(file_ids - api_ids)
    only_in_api = sorted(api_ids - file_ids)
    ts_mismatches = [
        mid for mid in intersection if abs(file_ts_by_id[mid] - api_ts_by_id[mid]) > 1000
    ]

    return {
        "qce_file": path.name,
        "chat_type": chat_info.get("type"),
        "peer_uid": peer_uid,
        "self_uin_match": file_self_uin == api_self_uin,
        "file_self_uin": file_self_uin,
        "api_self_uin": api_self_uin,
        "window_start_ms": min_ts,
        "window_end_ms": max_ts,
        "pages_fetched": pages_fetched,
        "total_pages": total_pages,
        "file_count": len(file_ids),
        "api_count": len(api_ids),
        "intersection_count": len(intersection),
        "only_in_file_count": len(only_in_file),
        "only_in_api_count": len(only_in_api),
        "timestamp_mismatch_count": len(ts_mismatches),
        "aligned": (
            file_self_uin == api_self_uin
            and len(only_in_file) == 0
            and len(only_in_api) == 0
            and len(ts_mismatches) == 0
        ),
    }


def _ensure_stub_account_and_conv(
    conn: sqlite3.Connection,
    *,
    self_uin: str,
    self_name: str,
    chat_type: int,
    peer_uid: str,
    title: str | None,
) -> tuple[int, int]:
    acc = conn.execute(
        "SELECT id FROM accounts WHERE platform = 'qq' AND external_uid = ?",
        (self_uin,),
    ).fetchone()
    if acc is not None:
        acc_id = int(acc["id"])
    else:
        cur = conn.execute(
            "INSERT INTO accounts (platform, external_uid, nickname) VALUES ('qq', ?, ?)",
            (self_uin, self_name),
        )
        acc_id = int(cur.lastrowid)

    conv = conn.execute(
        """
        SELECT id FROM conversations
        WHERE account_id = ? AND platform = 'qq' AND external_chat_id = ?
        """,
        (acc_id, str(peer_uid)),
    ).fetchone()
    if conv is not None:
        conv_id = int(conv["id"])
    else:
        norm_type = "group" if int(chat_type) == 2 else "private"
        cur = conn.execute(
            """
            INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title)
            VALUES (?, 'qq', ?, ?, ?)
            """,
            (acc_id, str(peer_uid), norm_type, title or str(peer_uid)),
        )
        conv_id = int(cur.lastrowid)
    conn.commit()
    return acc_id, conv_id


def sync_qce_window(
    conn: sqlite3.Connection,
    client: QceApiClient,
    *,
    chat_type: int,
    peer_uid: str,
    window_start_ms: int,
    window_end_ms: int,
    title: str | None = None,
    page_limit: int = 50,
    media_root: Path | str | None = None,
    userdict_path: Path | None = None,
    fallback_self_uin: str | None = None,
    on_before_page: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Sync a fixed [window_start_ms, window_end_ms] window via QCE API pagination.

    Only commits messages and advances watermark if ALL pages in the window succeed.
    Any auth/offline/mid-pagination error records a failed sync state without advancing watermark.
    """
    init_db(conn)
    source_uri = f"qce_api://{chat_type}/{peer_uid}?start={window_start_ms}&end={window_end_ms}"

    self_info: dict[str, Any] = {}
    try:
        sys_info = client.system_info()
        self_info = (sys_info.get("napcat") or {}).get("selfInfo") or {}
    except Exception as exc:
        # Resolve existing account/conv if present so failure is recorded accurately
        uin_hint = fallback_self_uin or ""
        if not uin_hint:
            existing_acc = conn.execute(
                "SELECT external_uid FROM accounts WHERE platform = 'qq' ORDER BY id LIMIT 1"
            ).fetchone()
            uin_hint = str(existing_acc["external_uid"]) if existing_acc else "qq_owner"
        acc_id, conv_id = _ensure_stub_account_and_conv(
            conn,
            self_uin=uin_hint,
            self_name=uin_hint,
            chat_type=chat_type,
            peer_uid=peer_uid,
            title=title,
        )
        batch_id = record_sync_failure(
            conn,
            account_id=acc_id,
            adapter_name="qce_api",
            conversation_id=conv_id,
            error_msg=str(exc),
            auth_expired=isinstance(exc, QceAuthError),
            window_start_ms=window_start_ms,
            window_end_ms=window_end_ms,
            pages_fetched=0,
            pages_expected=None,
            source_uri=source_uri,
        )
        return {
            "ok": False,
            "batch_id": batch_id,
            "conversation_id": conv_id,
            "auth_expired": isinstance(exc, QceAuthError),
            "error": str(exc),
            "watermark_advanced": False,
        }

    self_uin = str(self_info.get("uin") or self_info.get("uid") or fallback_self_uin or "qq_owner")
    self_name = str(self_info.get("nick") or self_uin)

    progress_state: dict[str, Any] = {"pages_fetched": 0, "pages_expected": None}
    try:
        raw_msgs, pages_fetched, total_pages = fetch_all_qce_window_pages(
            client,
            chat_type=chat_type,
            peer_uid=peer_uid,
            window_start_ms=window_start_ms,
            window_end_ms=window_end_ms,
            page_limit=page_limit,
            on_before_page=on_before_page,
            progress_out=progress_state,
        )
    except Exception as exc:
        acc_id, conv_id = _ensure_stub_account_and_conv(
            conn,
            self_uin=self_uin,
            self_name=self_name,
            chat_type=chat_type,
            peer_uid=peer_uid,
            title=title,
        )
        batch_id = record_sync_failure(
            conn,
            account_id=acc_id,
            adapter_name="qce_api",
            conversation_id=conv_id,
            error_msg=str(exc),
            auth_expired=isinstance(exc, QceAuthError),
            window_start_ms=window_start_ms,
            window_end_ms=window_end_ms,
            pages_fetched=int(progress_state.get("pages_fetched") or 0),
            pages_expected=progress_state.get("pages_expected"),
            source_uri=source_uri,
        )
        return {
            "ok": False,
            "batch_id": batch_id,
            "conversation_id": conv_id,
            "auth_expired": isinstance(exc, QceAuthError),
            "pages_fetched": int(progress_state.get("pages_fetched") or 0),
            "pages_expected": progress_state.get("pages_expected"),
            "error": str(exc),
            "watermark_advanced": False,
        }

    pkg = napcat_messages_to_package(
        raw_messages=raw_msgs,
        self_info=self_info,
        chat_type=chat_type,
        peer_uid=peer_uid,
        title=title,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        source_uri=source_uri,
    )
    report = ingest_package(
        conn,
        pkg,
        media_root=media_root,
        userdict_path=userdict_path,
        advance_watermark=True,
        scanned_window_start_ms=window_start_ms,
        scanned_window_end_ms=window_end_ms,
        pages_fetched=pages_fetched,
        pages_expected=total_pages,
    )
    report["ok"] = True
    report["pages_fetched"] = pages_fetched
    report["pages_expected"] = total_pages
    report["watermark_advanced"] = True
    return report


def sync_qce_incremental(
    conn: sqlite3.Connection,
    client: QceApiClient,
    *,
    chat_type: int,
    peer_uid: str,
    window_end_ms: int,
    default_lookback_ms: int = 86_400_000,
    overlap_ms: int = 1_800_000,
    title: str | None = None,
    page_limit: int = 50,
    media_root: Path | str | None = None,
    on_before_page: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Compute [cursor - overlap, window_end] from sync_cursors and perform a full QCE sync."""
    init_db(conn)
    row = conn.execute(
        """
        SELECT MAX(sc.cursor_upper_bound_ms) AS max_ub
        FROM sync_cursors sc
        JOIN conversations c ON c.id = sc.conversation_id
        WHERE c.platform = 'qq' AND c.external_chat_id = ?
        """,
        (str(peer_uid),),
    ).fetchone()
    last_ub = row["max_ub"] if row and row["max_ub"] is not None else None
    if last_ub is not None:
        window_start_ms = max(0, int(last_ub) - int(overlap_ms))
    else:
        window_start_ms = max(0, int(window_end_ms) - int(default_lookback_ms))

    if window_start_ms > window_end_ms:
        window_start_ms = max(0, int(window_end_ms) - int(overlap_ms))

    return sync_qce_window(
        conn,
        client,
        chat_type=chat_type,
        peer_uid=peer_uid,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        title=title,
        page_limit=page_limit,
        media_root=media_root,
        on_before_page=on_before_page,
    )
