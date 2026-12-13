"""Post-commit content-addressed media storage and independent retry tracking."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Callable

from chat_archive.db import DEFAULT_MEDIA_ROOT, chunked, sha256_file

LOCAL_MISSING_ERROR_CODES = frozenset(
    {
        "QQ_LOCAL_MEDIA_NOT_CACHED",
        "WECHAT_LOCAL_MEDIA_MISSING",
        "MEDIA_SOURCE_MISSING",
        "MEDIA_MISSING",
        "QQ_NT_DATA_DIR_UNAVAILABLE",
    }
)


def cleanup_slot_stale_media(
    conn: sqlite3.Connection,
    message_id: int,
    resource_index: int,
    keep_asset_id: int,
) -> int:
    """Remove redundant non-ready media links on the same (message_id, resource_index) slot."""
    cur = conn.execute(
        """
        DELETE FROM message_media
        WHERE message_id = ? AND resource_index = ? AND media_asset_id != ?
          AND EXISTS (
              SELECT 1 FROM media_assets ma
              WHERE ma.id = message_media.media_asset_id AND ma.download_status != 'ready'
          )
        """,
        (message_id, resource_index, keep_asset_id),
    )
    return int(cur.rowcount or 0)


def store_media_file(src_path: Path, media_root: Path) -> tuple[str, str, int]:
    """Copy src_path into media/<sha256[:2]>/<sha256>.<ext> if absent.

    Returns (sha256, relative_path_posix, size_bytes).
    """
    digest = sha256_file(src_path)
    ext = src_path.suffix.lower() if src_path.suffix else ".bin"
    rel = Path(digest[:2]) / f"{digest}{ext}"
    dest = media_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.is_file():
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        shutil.copy2(src_path, tmp)
        tmp.replace(dest)
    size_bytes = dest.stat().st_size
    return digest, rel.as_posix(), size_bytes


def process_pending_media(
    conn: sqlite3.Connection,
    media_root: Path | str | None = None,
    asset_ids: list[int] | None = None,
    resolver: Callable[[sqlite3.Row], tuple[Path | None, str | None]] | None = None,
    progress_cb: Callable[[int, int, int], None] | None = None,
) -> dict[str, int]:
    """Materialize pending or failed media_assets outside the message transaction."""
    root = Path(media_root) if media_root is not None else DEFAULT_MEDIA_ROOT
    root.mkdir(parents=True, exist_ok=True)

    if asset_ids is not None:
        if not asset_ids:
            return {"ready": 0, "failed": 0, "skipped": 0}
        rows: list[sqlite3.Row] = []
        for batch in chunked(asset_ids, 500):
            placeholders = ",".join("?" for _ in batch)
            rows.extend(
                conn.execute(
                    f"""
                    SELECT id, sha256, source_url_or_path, media_type, file_size, download_status, local_path, last_error, retry_count
                    FROM media_assets
                    WHERE id IN ({placeholders})
                    """,
                    list(batch),
                ).fetchall()
            )
    else:
        rows = conn.execute(
            """
            SELECT id, sha256, source_url_or_path, media_type, file_size, download_status, local_path, last_error, retry_count
            FROM media_assets
            WHERE download_status IN ('pending', 'failed')
            """
        ).fetchall()

    ready_count = 0
    failed_count = 0
    skipped_count = 0
    total_rows = len(rows)
    if progress_cb is not None:
        progress_cb(0, total_rows, 0)

    for idx, row in enumerate(rows):
        asset_id = int(row["id"])
        status = row["download_status"]
        if status == "ready" and row["local_path"] and (root / row["local_path"]).is_file():
            ready_count += 1
            if progress_cb is not None and ((idx + 1) % 25 == 0 or (idx + 1) == total_rows):
                progress_cb(idx + 1, total_rows, ready_count)
            continue

        src_str = row["source_url_or_path"] or ""
        src_path = (
            Path(src_str)
            if src_str
            and not src_str.startswith("alpha-media-source://")
            and not src_str.startswith("weflow:")
            and not src_str.startswith("missing:")
            and not src_str.startswith("qq://")
            and not src_str.startswith("wechat://")
            and not src_str.startswith("synth://")
            else None
        )
        resolve_err: str | None = None
        if (src_path is None or not src_path.is_file()) and resolver is not None and status != "skipped_by_policy":
            resolved_cand, resolve_err = resolver(row)
            if resolved_cand is not None and Path(resolved_cand).is_file():
                src_path = Path(resolved_cand)

        if src_path is not None and src_path.is_file():
            try:
                digest, rel_posix, size_bytes = store_media_file(src_path, root)
                existing_owner = conn.execute(
                    "SELECT id FROM media_assets WHERE sha256 = ? AND id != ?",
                    (digest, asset_id),
                ).fetchone()
                linked_slots = conn.execute(
                    "SELECT message_id, resource_index FROM message_media WHERE media_asset_id = ?",
                    (asset_id,),
                ).fetchall()
                if existing_owner is not None:
                    canon_id = int(existing_owner["id"])
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO message_media (message_id, media_asset_id, resource_index)
                        SELECT message_id, ?, resource_index FROM message_media WHERE media_asset_id = ?
                        """,
                        (canon_id, asset_id),
                    )
                    conn.execute(
                        """
                        UPDATE media_assets
                        SET retry_count = MAX(retry_count, 1),
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (canon_id,),
                    )
                    conn.execute("DELETE FROM message_media WHERE media_asset_id = ?", (asset_id,))
                    conn.execute("DELETE FROM media_assets WHERE id = ?", (asset_id,))
                    winner_id = canon_id
                else:
                    conn.execute(
                        """
                        UPDATE media_assets
                        SET sha256 = ?, file_size = ?, local_path = ?,
                            download_status = 'ready', last_error = NULL,
                            retry_count = CASE WHEN ? IN ('failed', 'pending') AND ? IS NOT NULL AND ? != '' THEN retry_count + 1 ELSE retry_count END,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (digest, size_bytes, rel_posix, status, row["last_error"], row["last_error"], asset_id),
                    )
                    winner_id = asset_id
                for ls in linked_slots:
                    cleanup_slot_stale_media(conn, int(ls["message_id"]), int(ls["resource_index"]), winner_id)
                ready_count += 1
            except Exception as exc:
                conn.execute(
                    """
                    UPDATE media_assets
                    SET download_status = 'failed', retry_count = retry_count + 1,
                        last_error = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (str(exc), asset_id),
                )
                failed_count += 1
        elif status == "skipped_by_policy":
            skipped_count += 1
        else:
            err = resolve_err or row["last_error"] or "MEDIA_SOURCE_MISSING"
            conn.execute(
                """
                UPDATE media_assets
                SET download_status = 'failed', retry_count = retry_count + 1,
                    last_error = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (err, asset_id),
            )
            failed_count += 1
        if progress_cb is not None and ((idx + 1) % 25 == 0 or (idx + 1) == total_rows):
            progress_cb(idx + 1, total_rows, ready_count)

    conn.commit()
    return {"ready": ready_count, "failed": failed_count, "skipped": skipped_count}


def recompute_batch_media_state(
    conn: sqlite3.Connection,
    batch_id: int,
    media_last_error: str | None = None,
    increment_retry: bool = False,
) -> dict[str, Any]:
    """Recompute persistent media counts and media_status for a committed batch."""
    batch_row = conn.execute(
        """
        SELECT id, media_referenced, media_retry_count, media_last_error, report_json
        FROM import_batches
        WHERE id = ?
        """,
        (batch_id,),
    ).fetchone()
    if batch_row is None:
        raise ValueError(f"Batch {batch_id} not found")

    bmr_cnt_row = conn.execute(
        "SELECT COUNT(*) FROM batch_media_refs WHERE batch_id = ?",
        (batch_id,),
    ).fetchone()
    bmr_cnt = int(bmr_cnt_row[0]) if bmr_cnt_row else 0

    rows = conn.execute(
        """
        SELECT bmr.message_id, bmr.resource_index, ma.download_status, ma.last_error
        FROM batch_media_refs bmr
        JOIN message_media mm
          ON mm.message_id = bmr.message_id AND mm.resource_index = bmr.resource_index
        JOIN media_assets ma ON ma.id = mm.media_asset_id
        WHERE bmr.batch_id = ?
        """,
        (batch_id,),
    ).fetchall()

    slot_states: dict[tuple[int, int], tuple[str, str | None]] = {}
    for r in rows:
        key = (int(r["message_id"]), int(r["resource_index"]))
        st = r["download_status"]
        err = str(r["last_error"]) if r["last_error"] else None
        prev = slot_states.get(key)
        if prev is None:
            slot_states[key] = (st, err)
        else:
            prev_st, prev_err = prev
            if prev_st == "ready" or st == "ready":
                slot_states[key] = ("ready", None)
            elif prev_st == "pending" or st == "pending":
                slot_states[key] = ("pending", prev_err or err)
            else:
                slot_states[key] = (st, prev_err or err)

    ready_cnt = 0
    pending_cnt = 0
    missing_cnt = 0
    first_asset_err: str | None = None
    for st, err in slot_states.values():
        if st == "ready":
            ready_cnt += 1
        elif st == "pending":
            pending_cnt += 1
        else:
            missing_cnt += 1
            if first_asset_err is None and err:
                first_asset_err = err

    total_refs = bmr_cnt if bmr_cnt > 0 else int(batch_row["media_referenced"] or 0)
    if len(slot_states) < total_refs:
        # Unlinked refs remain pending if not yet resolved
        pending_cnt += total_refs - len(slot_states)

    if total_refs == 0:
        media_status = "not_needed"
    elif pending_cnt > 0:
        media_status = "pending"
    elif missing_cnt == 0 and ready_cnt >= total_refs:
        media_status = "completed"
    elif ready_cnt > 0:
        media_status = "partial_failed"
    else:
        media_status = "failed"

    retry_cnt = int(batch_row["media_retry_count"] or 0) + (1 if increment_retry else 0)
    if media_last_error is not None:
        final_error: str | None = media_last_error
    elif media_status in ("completed", "not_needed"):
        final_error = None
    else:
        final_error = first_asset_err or batch_row["media_last_error"]

    try:
        rep = json.loads(batch_row["report_json"] or "{}")
    except Exception:
        rep = {}
    rep.update(
        {
            "media_referenced": total_refs,
            "media_ready": ready_cnt,
            "media_missing": missing_cnt,
            "media_pending": pending_cnt,
            "media_status": media_status,
            "media_retry_count": retry_cnt,
            "media_last_error": final_error,
        }
    )

    conn.execute(
        """
        UPDATE import_batches
        SET media_referenced = ?,
            media_ready = ?,
            media_missing = ?,
            media_pending = ?,
            media_status = ?,
            media_retry_count = ?,
            media_last_error = ?,
            media_updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            report_json = ?
        WHERE id = ?
        """,
        (
            total_refs,
            ready_cnt,
            missing_cnt,
            pending_cnt,
            media_status,
            retry_cnt,
            final_error,
            json.dumps(rep, ensure_ascii=False),
            batch_id,
        ),
    )
    conn.commit()
    return {
        "batch_id": batch_id,
        "media_referenced": total_refs,
        "media_ready": ready_cnt,
        "media_missing": missing_cnt,
        "media_pending": pending_cnt,
        "media_status": media_status,
        "media_retry_count": retry_cnt,
        "media_last_error": final_error,
    }


def recover_incomplete_media(
    conn: sqlite3.Connection,
    media_root: Path | str | None = None,
    batch_id: int | None = None,
    conversation_id: int | None = None,
    resolver: Callable[[sqlite3.Row], tuple[Path | None, str | None]] | None = None,
) -> dict[str, Any]:
    """Retry pending/failed media for committed batches or a specific conversation, deduplicating slots."""
    root = Path(media_root) if media_root is not None else DEFAULT_MEDIA_ROOT
    if batch_id is not None:
        batch_rows = conn.execute(
            "SELECT id FROM import_batches WHERE id = ? AND text_status = 'committed'",
            (batch_id,),
        ).fetchall()
    elif conversation_id is not None:
        batch_rows = conn.execute(
            """
            SELECT id
            FROM import_batches
            WHERE conversation_id = ?
              AND text_status = 'committed'
              AND media_status IN ('pending', 'processing', 'partial_failed', 'failed')
            ORDER BY id ASC
            """,
            (conversation_id,),
        ).fetchall()
    else:
        batch_rows = conn.execute(
            """
            SELECT id
            FROM import_batches
            WHERE text_status = 'committed'
              AND media_status IN ('pending', 'processing', 'partial_failed', 'failed')
            ORDER BY id ASC
            """
        ).fetchall()

    recovered: list[dict[str, Any]] = []
    recovered_assets_total = 0
    processed_asset_ids: set[int] = set()

    for br in batch_rows:
        bid = int(br["id"])
        # Only retry slots that do NOT already have a ready asset
        asset_rows = conn.execute(
            """
            SELECT DISTINCT ma.id
            FROM batch_media_refs bmr
            JOIN message_media mm
              ON mm.message_id = bmr.message_id AND mm.resource_index = bmr.resource_index
            JOIN media_assets ma ON ma.id = mm.media_asset_id
            WHERE bmr.batch_id = ?
              AND ma.download_status IN ('pending', 'failed')
              AND NOT EXISTS (
                  SELECT 1
                  FROM message_media mm2
                  JOIN media_assets ma2 ON ma2.id = mm2.media_asset_id
                  WHERE mm2.message_id = bmr.message_id
                    AND mm2.resource_index = bmr.resource_index
                    AND ma2.download_status = 'ready'
              )
            """,
            (bid,),
        ).fetchall()
        asset_ids = [int(ar["id"]) for ar in asset_rows if int(ar["id"]) not in processed_asset_ids]
        if asset_ids:
            processed_asset_ids.update(asset_ids)
            conn.execute(
                "UPDATE import_batches SET media_status = 'processing' WHERE id = ?",
                (bid,),
            )
            conn.commit()
            try:
                p_res = process_pending_media(conn, media_root=root, asset_ids=asset_ids, resolver=resolver)
                recovered_assets_total += int(p_res.get("ready") or 0)
                recovered.append(recompute_batch_media_state(conn, bid, increment_retry=True))
            except Exception as exc:
                recovered.append(
                    recompute_batch_media_state(
                        conn, bid, media_last_error=str(exc), increment_retry=True
                    )
                )
        else:
            recovered.append(recompute_batch_media_state(conn, bid, increment_retry=True))

    # Defensive sweep: retry any remaining pending/failed slots (e.g. without batch_media_refs)
    orphan_pending_count = 0
    if batch_id is None:
        conv_filter = "AND m.conversation_id = ?" if conversation_id is not None else ""
        conv_params: list[Any] = [conversation_id] if conversation_id is not None else []
        orphan_rows = conn.execute(
            f"""
            SELECT DISTINCT ma.id
            FROM media_assets ma
            JOIN message_media mm ON mm.media_asset_id = ma.id
            JOIN messages m ON m.id = mm.message_id
            JOIN import_batches ib ON ib.id = m.source_batch_id
            WHERE ma.download_status IN ('pending', 'failed')
              AND ib.text_status = 'committed'
              {conv_filter}
              AND NOT EXISTS (
                  SELECT 1
                  FROM message_media mm2
                  JOIN media_assets ma2 ON ma2.id = mm2.media_asset_id
                  WHERE mm2.message_id = mm.message_id
                    AND mm2.resource_index = mm.resource_index
                    AND ma2.download_status = 'ready'
              )
            """,
            conv_params,
        ).fetchall()
        orphan_ids = [int(r["id"]) for r in orphan_rows if int(r["id"]) not in processed_asset_ids]
        if orphan_ids:
            orphan_pending_count = len(orphan_ids)
            p_res2 = process_pending_media(conn, media_root=root, asset_ids=orphan_ids, resolver=resolver)
            recovered_assets_total += int(p_res2.get("ready") or 0)

    # Summarize deduplicated remaining failures on target scope
    scope_where = "WHERE m.conversation_id = ?" if conversation_id is not None else ""
    scope_params: list[Any] = [conversation_id] if conversation_id is not None else []
    slot_rows = conn.execute(
        f"""
        SELECT mm.message_id, mm.resource_index, ma.download_status, ma.last_error
        FROM message_media mm
        JOIN messages m ON m.id = mm.message_id
        JOIN media_assets ma ON ma.id = mm.media_asset_id
        {scope_where}
        """,
        scope_params,
    ).fetchall()
    slot_map: dict[tuple[int, int], tuple[str, str | None]] = {}
    for sr in slot_rows:
        key = (int(sr["message_id"]), int(sr["resource_index"]))
        st = str(sr["download_status"])
        err = str(sr["last_error"]) if sr["last_error"] else None
        prev = slot_map.get(key)
        if prev is None or st == "ready" or (st == "pending" and prev[0] != "ready"):
            slot_map[key] = (st, err if st != "ready" else None)

    still_missing = 0
    pending_left = 0
    failure_reasons: dict[str, int] = {}
    for st, err in slot_map.values():
        if st == "pending":
            pending_left += 1
        elif st != "ready" and st != "skipped_by_policy":
            still_missing += 1
            reason_key = err or "MEDIA_SOURCE_MISSING"
            failure_reasons[reason_key] = failure_reasons.get(reason_key, 0) + 1

    return {
        "recovered_batches": len(recovered),
        "batches": recovered,
        "orphan_pending_recovered": orphan_pending_count,
        "recovered_assets": recovered_assets_total,
        "still_missing_assets": still_missing,
        "pending_assets": pending_left,
        "failure_reasons": failure_reasons,
    }


def count_media_files_on_disk(media_root: Path | str | None = None) -> int:
    root = Path(media_root) if media_root is not None else DEFAULT_MEDIA_ROOT
    if not root.is_dir():
        return 0
    return sum(1 for p in root.rglob("*") if p.is_file())


def get_batch_media_summary(conn: sqlite3.Connection, batch_asset_ids: list[int]) -> dict[str, Any]:
    if not batch_asset_ids:
        return {"ready": 0, "missing": 0}
    rows: list[sqlite3.Row] = []
    for batch in chunked(batch_asset_ids, 500):
        placeholders = ",".join("?" for _ in batch)
        rows.extend(
            conn.execute(
                f"SELECT download_status FROM media_assets WHERE id IN ({placeholders})",
                list(batch),
            ).fetchall()
        )
    ready = sum(1 for r in rows if r["download_status"] == "ready")
    missing = sum(1 for r in rows if r["download_status"] != "ready")
    return {"ready": ready, "missing": missing}
