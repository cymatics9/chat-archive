"""SQLite connection management, schema initialization, migrations, and jieba FTS5 helpers."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Iterator, Sequence, TypeVar

import jieba

PACKAGE_DIR = Path(__file__).resolve().parent
_MEIPASS = getattr(sys, "_MEIPASS", None)
if _MEIPASS and (Path(_MEIPASS) / "chat_archive" / "schema.sql").is_file():
    SCHEMA_PATH = Path(_MEIPASS) / "chat_archive" / "schema.sql"
else:
    SCHEMA_PATH = PACKAGE_DIR / "schema.sql"
DEFAULT_PROJECT_ROOT = Path(os.environ.get("CHAT_ARCHIVE_ROOT") or Path(__file__).resolve().parents[3])
DEFAULT_DB_PATH = DEFAULT_PROJECT_ROOT / "data" / "archive.db"
DEFAULT_MEDIA_ROOT = DEFAULT_PROJECT_ROOT / "data" / "media"
DEFAULT_USERDICT_PATH = DEFAULT_PROJECT_ROOT / "data" / "userdict.txt"

CURRENT_SCHEMA_VERSION = 7
_JIEBA_LOADED_DICT: str | None = None
_T = TypeVar("_T")


def chunked(seq: Sequence[_T], size: int = 500) -> Iterator[Sequence[_T]]:
    """Yield fixed-size slices (default 500) to stay safely under SQLite variable limits."""
    step = max(1, int(size))
    for i in range(0, len(seq), step):
        yield seq[i : i + step]


def resolve_data_dir(data_dir: Path | str | None = None) -> Path:
    """Resolve configurable data root (explicit -> env -> frozen APPDATA -> repo data/)."""
    if data_dir is not None and str(data_dir).strip():
        return Path(data_dir).expanduser().resolve()
    env_dir = os.environ.get("CHAT_ARCHIVE_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if getattr(sys, "frozen", False):
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else Path.home()
        return (base / "ChatArchive" / "data").resolve()
    return (DEFAULT_PROJECT_ROOT / "data").resolve()


def resolve_runtime_paths(
    data_dir: Path | str | None = None,
    db_path: Path | str | None = None,
    media_root: Path | str | None = None,
    token_path: Path | str | None = None,
    export_root: Path | str | None = None,
    backup_root: Path | str | None = None,
) -> dict[str, Path]:
    """Resolve all runtime storage paths consistently from data_dir and env overrides."""
    d_root = resolve_data_dir(data_dir)
    has_explicit_data_dir = data_dir is not None or bool(os.environ.get("CHAT_ARCHIVE_DATA_DIR", "").strip()) or bool(getattr(sys, "frozen", False))

    r_db = (
        Path(db_path)
        if db_path is not None
        else (
            Path(os.environ["CHAT_ARCHIVE_DB"])
            if os.environ.get("CHAT_ARCHIVE_DB", "").strip() and not (data_dir is not None)
            else d_root / "archive.db"
        )
    )
    r_media = (
        Path(media_root)
        if media_root is not None
        else (
            Path(os.environ["CHAT_ARCHIVE_MEDIA"])
            if os.environ.get("CHAT_ARCHIVE_MEDIA", "").strip() and not (data_dir is not None)
            else d_root / "media"
        )
    )
    r_token = (
        Path(token_path)
        if token_path is not None
        else (
            Path(os.environ["CHAT_ARCHIVE_TOKEN_PATH"])
            if os.environ.get("CHAT_ARCHIVE_TOKEN_PATH", "").strip() and not (data_dir is not None)
            else d_root / "token.txt"
        )
    )
    r_userdict = d_root / "userdict.txt"
    r_export = (
        Path(export_root)
        if export_root is not None
        else ((d_root / "exports") if has_explicit_data_dir else (DEFAULT_PROJECT_ROOT / "exports"))
    )
    r_backup = (
        Path(backup_root)
        if backup_root is not None
        else (d_root / "backups")
    )
    return {
        "data_dir": d_root,
        "db_path": r_db,
        "media_root": r_media,
        "token_path": r_token,
        "userdict_path": r_userdict,
        "export_root": r_export,
        "backup_root": r_backup,
    }


def ensure_jieba_initialized(userdict_path: Path | None = None) -> None:
    """Initialize jieba and optionally load a custom dictionary once."""
    global _JIEBA_LOADED_DICT
    jieba.setLogLevel(60)  # suppress noisy INFO logs on CLI/API
    jieba.initialize()
    target = userdict_path or DEFAULT_USERDICT_PATH
    if target and target.is_file():
        key = str(target.resolve())
        if _JIEBA_LOADED_DICT != key:
            jieba.load_userdict(key)
            _JIEBA_LOADED_DICT = key


def segment_for_index(text: str, userdict_path: Path | None = None) -> str:
    """Tokenize text with jieba cut_for_search for FTS5 indexing."""
    if not text or not text.strip():
        return ""
    ensure_jieba_initialized(userdict_path)
    tokens: list[str] = []
    seen_spans: set[str] = set()
    for tok in jieba.cut_for_search(text):
        cleaned = tok.strip()
        if cleaned:
            tokens.append(cleaned)
            seen_spans.add(cleaned)
    # Also include full-mode 2-char/word tokens so short domain abbreviations are always indexed
    for tok in jieba.lcut(text, cut_all=True):
        cleaned = tok.strip()
        if len(cleaned) >= 2 and cleaned not in seen_spans:
            tokens.append(cleaned)
            seen_spans.add(cleaned)
    return " ".join(tokens)


def build_fts_query(query: str, userdict_path: Path | None = None) -> str:
    """Build an FTS5 MATCH expression from a user query string."""
    q = query.strip()
    if not q:
        return ""
    ensure_jieba_initialized(userdict_path)
    raw_tokens = [t.strip() for t in jieba.cut(q, cut_all=False) if t.strip()]
    safe_tokens: list[str] = []
    for t in raw_tokens:
        cleaned = re.sub(r'["\*\(\)\:\^\-\+]', "", t).strip()
        if cleaned:
            safe_tokens.append(f'"{cleaned}"')
    if not safe_tokens:
        cleaned_full = re.sub(r'["\*\(\)\:\^\-\+]', "", q).strip()
        return f'"{cleaned_full}"' if cleaned_full else ""
    return " AND ".join(safe_tokens)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def connect_db(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and foreign keys."""
    resolved = Path(db_path) if db_path is not None else Path(
        os.environ.get("CHAT_ARCHIVE_DB", str(DEFAULT_DB_PATH))
    )
    resolved.parent.mkdir(parents=True, exist_ok=True)
    # FastAPI dependency cleanup may execute on a different AnyIO worker thread.
    conn = sqlite3.connect(str(resolved), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    mode_row = conn.execute("PRAGMA journal_mode").fetchone()
    if not mode_row or str(mode_row[0] or "").lower() != "wal":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def snapshot_read_connection(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Pin an isolated WAL MVCC read snapshot across multiple queries."""
    db_file = ""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            if r["name"] == "main":
                db_file = str(r["file"] or "")
                break
    except Exception:
        db_file = ""

    if not db_file:
        yield conn
        return

    snap = sqlite3.connect(db_file, timeout=30.0, isolation_level=None, check_same_thread=False)
    snap.row_factory = sqlite3.Row
    snap.execute("PRAGMA busy_timeout = 30000")
    snap.execute("PRAGMA foreign_keys = ON")
    snap.execute("PRAGMA query_only = ON")
    # Pin WAL read snapshot immediately via BEGIN + lightweight read
    snap.execute("BEGIN")
    snap.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    try:
        yield snap
    finally:
        try:
            snap.execute("ROLLBACK")
        except Exception:
            pass
        snap.close()


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r["name"]) for r in rows}


def _ensure_columns(
    conn: sqlite3.Connection,
    table_name: str,
    columns_ddl: list[tuple[str, str]],
) -> None:
    existing = _table_columns(conn, table_name)
    if not existing:
        return
    for col_name, col_def in columns_ddl:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def _compute_media_status(total_refs: int, ready_cnt: int, pending_cnt: int, missing_cnt: int) -> str:
    if total_refs == 0:
        return "not_needed"
    if pending_cnt > 0:
        return "pending"
    if missing_cnt == 0 and ready_cnt >= total_refs:
        return "completed"
    if ready_cnt > 0:
        return "partial_failed"
    return "failed"


def _migrate_v6_hygiene(conn: sqlite3.Connection) -> None:
    """Upgrade cleanup for v6: exclude zero timestamps from coverage/cursors and deduplicate ready media slots."""
    bad_convs = conn.execute(
        """
        SELECT id, coverage_start_ms, coverage_end_ms
        FROM conversations
        WHERE (coverage_start_ms IS NOT NULL AND coverage_start_ms <= 0)
           OR (coverage_end_ms IS NOT NULL AND coverage_end_ms <= 0)
        """
    ).fetchall()
    for row in bad_convs:
        cid = int(row["id"])
        bounds = conn.execute(
            """
            SELECT MIN(timestamp_ms) AS min_ts, MAX(timestamp_ms) AS max_ts
            FROM messages
            WHERE conversation_id = ? AND timestamp_ms > 0
            """,
            (cid,),
        ).fetchone()
        new_start = int(bounds["min_ts"]) if bounds and bounds["min_ts"] is not None else None
        new_end = int(bounds["max_ts"]) if bounds and bounds["max_ts"] is not None else None
        conn.execute(
            """
            UPDATE conversations
            SET coverage_start_ms = ?,
                coverage_end_ms = ?
            WHERE id = ?
            """,
            (new_start, new_end, cid),
        )

    conn.execute(
        """
        UPDATE sync_cursors
        SET cursor_lower_bound_ms = CASE WHEN cursor_lower_bound_ms IS NOT NULL AND cursor_lower_bound_ms <= 0 THEN NULL ELSE cursor_lower_bound_ms END,
            cursor_upper_bound_ms = CASE WHEN cursor_upper_bound_ms IS NOT NULL AND cursor_upper_bound_ms <= 0 THEN NULL ELSE cursor_upper_bound_ms END,
            last_scanned_window_start_ms = CASE WHEN last_scanned_window_start_ms IS NOT NULL AND last_scanned_window_start_ms <= 0 THEN NULL ELSE last_scanned_window_start_ms END,
            last_scanned_window_end_ms = CASE WHEN last_scanned_window_end_ms IS NOT NULL AND last_scanned_window_end_ms <= 0 THEN NULL ELSE last_scanned_window_end_ms END
        WHERE (cursor_lower_bound_ms IS NOT NULL AND cursor_lower_bound_ms <= 0)
           OR (cursor_upper_bound_ms IS NOT NULL AND cursor_upper_bound_ms <= 0)
           OR (last_scanned_window_start_ms IS NOT NULL AND last_scanned_window_start_ms <= 0)
           OR (last_scanned_window_end_ms IS NOT NULL AND last_scanned_window_end_ms <= 0)
        """
    )

    bad_sw = conn.execute(
        "SELECT id, conversation_id, window_start_ms, window_end_ms FROM sync_windows WHERE window_start_ms <= 0 OR window_end_ms <= 0"
    ).fetchall()
    for sw in bad_sw:
        sw_id = int(sw["id"])
        end_ms = int(sw["window_end_ms"] or 0)
        if end_ms <= 0:
            conn.execute("DELETE FROM sync_windows WHERE id = ?", (sw_id,))
        else:
            b = conn.execute(
                "SELECT MIN(timestamp_ms) AS min_ts FROM messages WHERE conversation_id = ? AND timestamp_ms > 0",
                (int(sw["conversation_id"]),),
            ).fetchone()
            fixed_start = int(b["min_ts"]) if b and b["min_ts"] is not None else end_ms
            conn.execute(
                "UPDATE sync_windows SET window_start_ms = ? WHERE id = ?",
                (min(fixed_start, end_ms), sw_id),
            )

    # Deduplicate failed/pending message_media rows on slots that already have a ready media asset
    conn.execute(
        """
        DELETE FROM message_media
        WHERE id IN (
            SELECT mm.id
            FROM message_media mm
            JOIN media_assets ma ON ma.id = mm.media_asset_id
            WHERE ma.download_status != 'ready'
              AND EXISTS (
                  SELECT 1
                  FROM message_media mm2
                  JOIN media_assets ma2 ON ma2.id = mm2.media_asset_id
                  WHERE mm2.message_id = mm.message_id
                    AND mm2.resource_index = mm.resource_index
                    AND ma2.download_status = 'ready'
              )
        )
        """
    )


def migrate_db(conn: sqlite3.Connection) -> None:
    """Idempotently upgrade an existing database up to CURRENT_SCHEMA_VERSION."""
    _ensure_columns(
        conn,
        "conversations",
        [
            ("contact_remark", "TEXT NOT NULL DEFAULT ''"),
            ("contact_nickname", "TEXT NOT NULL DEFAULT ''"),
            ("peer_uin", "TEXT NOT NULL DEFAULT ''"),
            ("title_source", "TEXT NOT NULL DEFAULT ''"),
        ],
    )
    _ensure_columns(
        conn,
        "import_batches",
        [
            ("media_pending", "INTEGER NOT NULL DEFAULT 0"),
            ("media_retry_count", "INTEGER NOT NULL DEFAULT 0"),
            ("media_last_error", "TEXT"),
            (
                "text_status",
                "TEXT NOT NULL DEFAULT 'pending' CHECK (text_status IN ('pending', 'committed', 'failed', 'needs_review'))",
            ),
            (
                "media_status",
                "TEXT NOT NULL DEFAULT 'pending' CHECK (media_status IN ('not_needed', 'pending', 'processing', 'completed', 'partial_failed', 'failed'))",
            ),
            (
                "review_state",
                "TEXT NOT NULL DEFAULT 'none' CHECK (review_state IN ('none', 'needs_review', 'resolved'))",
            ),
            ("scan_complete", "INTEGER NOT NULL DEFAULT 1 CHECK (scan_complete IN (0, 1))"),
            ("committed_at", "TEXT"),
            ("media_updated_at", "TEXT"),
        ],
    )

    _ensure_columns(
        conn,
        "sync_cursors",
        [
            ("cursor_lower_bound_ms", "INTEGER"),
            ("last_scanned_window_start_ms", "INTEGER"),
            ("last_scanned_window_end_ms", "INTEGER"),
            ("last_attempt_at", "TEXT"),
            ("last_success_at", "TEXT"),
            ("last_error", "TEXT"),
            ("consecutive_failures", "INTEGER NOT NULL DEFAULT 0"),
            (
                "sync_status",
                "TEXT NOT NULL DEFAULT 'idle' CHECK (sync_status IN ('idle', 'ok', 'degraded', 'failed', 'auth_expired'))",
            ),
        ],
    )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_import_batches_text_media ON import_batches(text_status, media_status)"
    )

    # 1) Backfill batch_media_refs FIRST from existing messages + message_media so legacy running
    #    batches with media_referenced=0 still have accurate persisted attachment links.
    conn.execute(
        """
        INSERT OR IGNORE INTO batch_media_refs (batch_id, message_id, resource_index)
        SELECT m.source_batch_id, mm.message_id, mm.resource_index
        FROM messages m
        JOIN message_media mm ON mm.message_id = m.id
        """
    )

    # 2) Reconcile legacy 'running' batches using persisted messages, events, media links, and cursor watermarks.
    running_rows = conn.execute(
        """
        SELECT id, conversation_id, window_start_ms, window_end_ms,
               total_records, inserted_count, matched_existing_count,
               changed_existing_count, media_referenced, created_at, report_json, review_state
        FROM import_batches
        WHERE status = 'running' AND review_state != 'needs_review'
        """
    ).fetchall()
    for rr in running_rows:
        bid = int(rr["id"])
        conv_id = rr["conversation_id"]
        msg_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM messages WHERE source_batch_id = ?", (bid,)
            ).fetchone()[0]
        )
        event_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM message_events WHERE batch_id = ?", (bid,)
            ).fetchone()[0]
        )
        cursor_row = conn.execute(
            "SELECT id, cursor_upper_bound_ms FROM sync_cursors WHERE last_batch_id = ? LIMIT 1",
            (bid,),
        ).fetchone()

        evidence: list[str] = []
        if msg_cnt > 0:
            evidence.append("messages")
        if event_cnt > 0:
            evidence.append("message_events")
        if cursor_row is not None:
            evidence.append("sync_cursor")

        if evidence:
            # For overlap-only committed running batches (msg_cnt == 0, cursor/event evidence exists),
            # also attach any pending media_assets within this batch's conversation/window so they are not skipped.
            if msg_cnt == 0 and conv_id is not None:
                w_start = rr["window_start_ms"]
                w_end = rr["window_end_ms"]
                if w_start is not None and w_end is not None:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO batch_media_refs (batch_id, message_id, resource_index)
                        SELECT ?, mm.message_id, mm.resource_index
                        FROM messages m
                        JOIN message_media mm ON mm.message_id = m.id
                        JOIN media_assets ma ON ma.id = mm.media_asset_id
                        WHERE m.conversation_id = ?
                          AND m.timestamp_ms >= ? AND m.timestamp_ms <= ?
                          AND ma.download_status = 'pending'
                        """,
                        (bid, conv_id, w_start, w_end),
                    )
                else:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO batch_media_refs (batch_id, message_id, resource_index)
                        SELECT ?, mm.message_id, mm.resource_index
                        FROM messages m
                        JOIN message_media mm ON mm.message_id = m.id
                        JOIN media_assets ma ON ma.id = mm.media_asset_id
                        WHERE m.conversation_id = ?
                          AND ma.download_status = 'pending'
                        """,
                        (bid, conv_id),
                    )

            ref_rows = conn.execute(
                """
                SELECT ma.download_status
                FROM batch_media_refs bmr
                JOIN message_media mm
                  ON mm.message_id = bmr.message_id AND mm.resource_index = bmr.resource_index
                JOIN media_assets ma ON ma.id = mm.media_asset_id
                WHERE bmr.batch_id = ?
                """,
                (bid,),
            ).fetchall()
            ready_cnt = sum(1 for r in ref_rows if r["download_status"] == "ready")
            pending_cnt = sum(1 for r in ref_rows if r["download_status"] == "pending")
            missing_cnt = sum(
                1 for r in ref_rows if r["download_status"] not in ("ready", "pending")
            )
            actual_ref_cnt = max(int(rr["media_referenced"] or 0), len(ref_rows))
            if len(ref_rows) < actual_ref_cnt:
                pending_cnt += actual_ref_cnt - len(ref_rows)

            m_status = _compute_media_status(actual_ref_cnt, ready_cnt, pending_cnt, missing_cnt)
            inserted_val = (
                int(rr["inserted_count"])
                if int(rr["inserted_count"] or 0) > 0
                else msg_cnt
            )
            matched_val = int(rr["matched_existing_count"] or 0)
            changed_val = max(int(rr["changed_existing_count"] or 0), event_cnt)
            if msg_cnt == 0 and matched_val == 0 and int(rr["total_records"] or 0) > 0:
                matched_val = max(0, int(rr["total_records"]) - event_cnt)

            try:
                rep = json.loads(rr["report_json"] or "{}")
            except Exception:
                rep = {}
            rep.update(
                {
                    "reconciled_from_legacy_running": True,
                    "reconcile_evidence": evidence,
                    "text_status": "committed",
                    "media_status": m_status,
                    "inserted_count": inserted_val,
                    "matched_existing_count": matched_val,
                    "changed_existing_count": changed_val,
                    "media_referenced": actual_ref_cnt,
                    "media_ready": ready_cnt,
                    "media_pending": pending_cnt,
                    "media_missing": missing_cnt,
                }
            )
            conn.execute(
                """
                UPDATE import_batches
                SET status = 'success',
                    text_status = 'committed',
                    review_state = 'none',
                    inserted_count = ?,
                    matched_existing_count = ?,
                    changed_existing_count = ?,
                    media_referenced = ?,
                    media_ready = ?,
                    media_pending = ?,
                    media_missing = ?,
                    media_status = ?,
                    committed_at = COALESCE(committed_at, ?),
                    report_json = ?
                WHERE id = ?
                """,
                (
                    inserted_val,
                    matched_val,
                    changed_val,
                    actual_ref_cnt,
                    ready_cnt,
                    pending_cnt,
                    missing_cnt,
                    m_status,
                    rr["created_at"],
                    json.dumps(rep, ensure_ascii=False),
                    bid,
                ),
            )
        else:
            # Insufficient evidence: do NOT guess failed or committed; hold for review
            try:
                rep = json.loads(rr["report_json"] or "{}")
            except Exception:
                rep = {}
            rep.update(
                {
                    "needs_review": True,
                    "review_reason": "Legacy running batch lacks persisted message, event, or cursor evidence",
                }
            )
            try:
                conn.execute(
                    """
                    UPDATE import_batches
                    SET text_status = 'needs_review',
                        review_state = 'needs_review',
                        scan_complete = 0,
                        error_message = COALESCE(error_message, 'Legacy running batch lacks persisted message/event/cursor evidence; review required'),
                        report_json = ?
                    WHERE id = ?
                    """,
                    (json.dumps(rep, ensure_ascii=False), bid),
                )
            except sqlite3.IntegrityError:
                # Fallback if DB was created with c804e36 CHECK constraint on text_status
                conn.execute(
                    """
                    UPDATE import_batches
                    SET review_state = 'needs_review',
                        scan_complete = 0,
                        error_message = COALESCE(error_message, 'Legacy running batch lacks persisted message/event/cursor evidence; review required'),
                        report_json = ?
                    WHERE id = ?
                    """,
                    (json.dumps(rep, ensure_ascii=False), bid),
                )

    # 3) Backfill Phase 1 success batches that haven't populated text_status/media_status yet
    legacy_success = conn.execute(
        """
        SELECT id, media_referenced, media_ready, media_missing, created_at, report_json
        FROM import_batches
        WHERE status = 'success' AND text_status = 'pending'
        """
    ).fetchall()
    for row in legacy_success:
        bid = int(row["id"])
        ref_rows = conn.execute(
            """
            SELECT ma.download_status
            FROM batch_media_refs bmr
            JOIN message_media mm
              ON mm.message_id = bmr.message_id AND mm.resource_index = bmr.resource_index
            JOIN media_assets ma ON ma.id = mm.media_asset_id
            WHERE bmr.batch_id = ?
            """,
            (bid,),
        ).fetchall()
        if ref_rows:
            ready_cnt = sum(1 for r in ref_rows if r["download_status"] == "ready")
            pending_cnt = sum(1 for r in ref_rows if r["download_status"] == "pending")
            miss_cnt = sum(1 for r in ref_rows if r["download_status"] not in ("ready", "pending"))
            ref_cnt = max(int(row["media_referenced"] or 0), len(ref_rows))
            if len(ref_rows) < ref_cnt:
                pending_cnt += ref_cnt - len(ref_rows)
        else:
            ref_cnt = int(row["media_referenced"] or 0)
            ready_cnt = int(row["media_ready"] or 0)
            miss_cnt = int(row["media_missing"] or 0)
            pending_cnt = max(0, ref_cnt - ready_cnt - miss_cnt)
        m_status = _compute_media_status(ref_cnt, ready_cnt, pending_cnt, miss_cnt)
        try:
            rep = json.loads(row["report_json"] or "{}")
        except Exception:
            rep = {}
        rep.setdefault("text_status", "committed")
        rep.setdefault("media_status", m_status)
        rep.setdefault("media_pending", pending_cnt)
        rep.setdefault("scan_complete", True)
        conn.execute(
            """
            UPDATE import_batches
            SET text_status = 'committed',
                media_referenced = ?,
                media_ready = ?,
                media_missing = ?,
                media_status = ?,
                media_pending = ?,
                committed_at = COALESCE(committed_at, ?),
                media_updated_at = COALESCE(media_updated_at, ?),
                report_json = ?
            WHERE id = ?
            """,
            (
                ref_cnt,
                ready_cnt,
                miss_cnt,
                m_status,
                pending_cnt,
                row["created_at"],
                row["created_at"],
                json.dumps(rep, ensure_ascii=False),
                bid,
            ),
        )

    # 4) Backfill legacy failed batches
    conn.execute(
        """
        UPDATE import_batches
        SET text_status = 'failed',
            media_status = 'failed',
            scan_complete = 0
        WHERE status = 'failed' AND text_status = 'pending'
        """
    )

    # 5) Backfill sync_cursors
    conn.execute(
        """
        UPDATE sync_cursors
        SET last_scanned_window_end_ms = COALESCE(last_scanned_window_end_ms, cursor_upper_bound_ms),
            last_success_at = COALESCE(last_success_at, updated_at),
            last_attempt_at = COALESCE(last_attempt_at, updated_at),
            sync_status = 'ok'
        WHERE cursor_upper_bound_ms IS NOT NULL AND sync_status = 'idle'
        """
    )

    # 6) Backfill sync_windows for committed batches that don't yet have a window entry
    conn.execute(
        """
        INSERT INTO sync_windows (
            account_id, conversation_id, adapter_name, batch_id,
            window_start_ms, window_end_ms, scan_complete, pages_fetched, pages_expected, created_at
        )
        SELECT b.account_id, b.conversation_id, b.source_type, b.id,
               b.window_start_ms, b.window_end_ms, b.scan_complete, 1, 1, b.created_at
        FROM import_batches b
        WHERE b.text_status = 'committed'
          AND b.conversation_id IS NOT NULL
          AND b.window_start_ms IS NOT NULL
          AND b.window_end_ms IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM sync_windows sw WHERE sw.batch_id = b.id)
        """
    )

    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        (CURRENT_SCHEMA_VERSION,),
    )
    _upgrade_check_constraints_v5(conn)
    _migrate_v6_hygiene(conn)
    _migrate_v7_wechat_group_prefixes(conn)
    conn.commit()


def _migrate_v7_wechat_group_prefixes(conn: sqlite3.Connection) -> None:
    """Strip legacy WeChat group '<sender_uid>:\\n' prefixes stored in content_text and re-index FTS."""
    from chat_archive.message_text import strip_wechat_group_prefix

    rows = conn.execute(
        """
        SELECT id, conversation_id, sender_uid, content_text
        FROM messages
        WHERE platform = 'wechat'
          AND (content_text LIKE '%:' || char(10) || '%' OR content_text LIKE '%:' || char(13) || char(10) || '%')
        """
    ).fetchall()
    if not rows:
        return
    has_fts = (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'").fetchone()
        is not None
    )
    for row in rows:
        old_text = str(row["content_text"] or "")
        cleaned = strip_wechat_group_prefix("wechat", old_text, row["sender_uid"])
        if cleaned == old_text:
            continue
        mid = int(row["id"])
        cid = int(row["conversation_id"])
        conn.execute("UPDATE messages SET content_text = ? WHERE id = ?", (cleaned, mid))
        if has_fts:
            conn.execute("DELETE FROM messages_fts WHERE message_id = ?", (mid,))
            conn.execute(
                "INSERT INTO messages_fts (message_id, conversation_id, segmented_text) VALUES (?, ?, ?)",
                (mid, cid, segment_for_index(cleaned)),
            )


def _rebuild_table_preserve_rows(
    conn: sqlite3.Connection,
    table_name: str,
    create_temp_sql: str,
    temp_name: str,
    post_indexes_sql: list[str] | None = None,
) -> None:
    cols = [str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()]
    col_list = ", ".join(cols)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        conn.execute(create_temp_sql)
        conn.execute(f"INSERT INTO {temp_name} ({col_list}) SELECT {col_list} FROM {table_name}")
        conn.execute(f"DROP TABLE {table_name}")
        conn.execute(f"ALTER TABLE {temp_name} RENAME TO {table_name}")
        for idx_sql in post_indexes_sql or ():
            conn.execute(idx_sql)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _upgrade_check_constraints_v5(conn: sqlite3.Connection) -> None:
    """Upgrade import_batches.source_type and sync_jobs.job_type CHECK constraints cleanly to v5."""
    rebuilt = False
    ib_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='import_batches'"
    ).fetchone()
    if ib_row and ib_row["sql"] and "wechat_direct" not in str(ib_row["sql"]):
        rebuilt = True
        _rebuild_table_preserve_rows(
            conn,
            "import_batches",
            """
            CREATE TABLE import_batches_v5 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
                source_type TEXT NOT NULL CHECK (source_type IN ('weflow_file', 'qce_file', 'qce_api', 'weflow_api', 'wechat_direct', 'qq_direct')),
                source_uri TEXT NOT NULL,
                package_sha256 TEXT NOT NULL,
                is_repeat_package INTEGER NOT NULL DEFAULT 0 CHECK (is_repeat_package IN (0, 1)),
                window_start_ms INTEGER,
                window_end_ms INTEGER,
                total_records INTEGER NOT NULL DEFAULT 0,
                inserted_count INTEGER NOT NULL DEFAULT 0,
                matched_existing_count INTEGER NOT NULL DEFAULT 0,
                changed_existing_count INTEGER NOT NULL DEFAULT 0,
                ambiguous_count INTEGER NOT NULL DEFAULT 0,
                media_referenced INTEGER NOT NULL DEFAULT 0,
                media_ready INTEGER NOT NULL DEFAULT 0,
                media_missing INTEGER NOT NULL DEFAULT 0,
                media_pending INTEGER NOT NULL DEFAULT 0,
                media_retry_count INTEGER NOT NULL DEFAULT 0,
                media_last_error TEXT,
                media_orphan_files INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL CHECK (status IN ('running', 'success', 'failed')),
                text_status TEXT NOT NULL DEFAULT 'pending' CHECK (text_status IN ('pending', 'committed', 'failed', 'needs_review')),
                media_status TEXT NOT NULL DEFAULT 'pending' CHECK (media_status IN ('not_needed', 'pending', 'processing', 'completed', 'partial_failed', 'failed')),
                review_state TEXT NOT NULL DEFAULT 'none' CHECK (review_state IN ('none', 'needs_review', 'resolved')),
                scan_complete INTEGER NOT NULL DEFAULT 1 CHECK (scan_complete IN (0, 1)),
                committed_at TEXT,
                media_updated_at TEXT,
                error_message TEXT,
                report_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
            """,
            "import_batches_v5",
            [
                "CREATE INDEX IF NOT EXISTS idx_import_batches_sha ON import_batches(package_sha256, status)",
                "CREATE INDEX IF NOT EXISTS idx_import_batches_text_media ON import_batches(text_status, media_status)",
            ],
        )

    sj_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='sync_jobs'"
    ).fetchone()
    if sj_row and sj_row["sql"] and "wechat_direct" not in str(sj_row["sql"]):
        rebuilt = True
        _rebuild_table_preserve_rows(
            conn,
            "sync_jobs",
            """
            CREATE TABLE sync_jobs_v5 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                job_type TEXT NOT NULL CHECK (job_type IN ('weflow_dir', 'qce_api', 'wechat_direct', 'qq_direct')),
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),
                interval_minutes INTEGER NOT NULL DEFAULT 30 CHECK (interval_minutes >= 1),
                overlap_minutes INTEGER NOT NULL DEFAULT 30 CHECK (overlap_minutes >= 0),
                watch_dir TEXT,
                qce_base_url TEXT,
                whitelist_json TEXT NOT NULL DEFAULT '[]',
                auto_export_enabled INTEGER NOT NULL DEFAULT 0 CHECK (auto_export_enabled IN (0, 1)),
                auto_export_dir TEXT,
                auto_export_formats_json TEXT NOT NULL DEFAULT '["html"]',
                config_json TEXT NOT NULL DEFAULT '{}',
                next_run_at TEXT,
                last_run_at TEXT,
                last_success_at TEXT,
                last_status TEXT NOT NULL DEFAULT 'idle' CHECK (last_status IN ('idle', 'running', 'ok', 'partial', 'failed', 'auth_expired')),
                last_error TEXT,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
            """,
            "sync_jobs_v5",
        )

    if rebuilt:
        fk_Violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_Violations:
            raise sqlite3.IntegrityError(f"Foreign key check failed after v5 migration: {fk_Violations[0]}")


def _current_schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    vrow = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(vrow[0]) if vrow and vrow[0] is not None else 0


def init_db(conn: sqlite3.Connection) -> None:
    """Apply schema.sql and run idempotent migrations."""
    has_batches = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='import_batches'"
        ).fetchone()
        is not None
    )
    if has_batches and _current_schema_version(conn) >= CURRENT_SCHEMA_VERSION:
        expected_tables = (
            "schema_migrations", "accounts", "conversations", "conversation_members",
            "import_batches", "messages", "message_bookmarks", "messages_fts",
            "message_events", "media_assets", "message_media", "batch_media_refs",
            "sync_cursors", "sync_windows", "persons", "person_identities",
            "sync_jobs", "sync_job_runs", "app_settings",
        )
        placeholders = ",".join("?" for _ in expected_tables)
        has_core = conn.execute(
            f"SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
            expected_tables,
        ).fetchone()
        if has_core and int(has_core[0]) == len(expected_tables):
            conn.execute("PRAGMA foreign_keys = ON")
            return

    if has_batches:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS batch_media_refs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
                message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                resource_index INTEGER NOT NULL DEFAULT 0,
                UNIQUE(batch_id, message_id, resource_index)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_windows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                adapter_name TEXT NOT NULL,
                batch_id INTEGER REFERENCES import_batches(id) ON DELETE SET NULL,
                window_start_ms INTEGER NOT NULL,
                window_end_ms INTEGER NOT NULL,
                scan_complete INTEGER NOT NULL DEFAULT 1 CHECK (scan_complete IN (0, 1)),
                pages_fetched INTEGER NOT NULL DEFAULT 1,
                pages_expected INTEGER,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
            """
        )
        migrate_db(conn)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    migrate_db(conn)
    conn.execute("PRAGMA foreign_keys = ON")
