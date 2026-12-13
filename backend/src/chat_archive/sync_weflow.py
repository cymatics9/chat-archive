"""WeFlow completed-export directory consumer (Phase 2 pilot)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from chat_archive.adapters.weflow_chatlab import parse_weflow_chatlab
from chat_archive.db import init_db, sha256_file
from chat_archive.ingest import ingest_package
from chat_archive.media import recover_incomplete_media

IN_PROGRESS_SUFFIXES = (".tmp", ".part", ".writing", ".lock", ".downloading")


def _has_active_temp_sibling(json_path: Path) -> bool:
    parent = json_path.parent
    for p in parent.iterdir():
        name_lower = p.name.lower()
        if any(name_lower.endswith(suf) for suf in IN_PROGRESS_SUFFIXES):
            return True
    return False


def _is_file_stable(path: Path, min_stable_age_sec: float) -> bool:
    st1 = path.stat()
    if min_stable_age_sec > 0 and (time.time() - st1.st_mtime) < min_stable_age_sec:
        return False
    # Double-stat check to catch actively written files
    time.sleep(0.02)
    st2 = path.stat()
    return st1.st_size == st2.st_size and st1.st_mtime_ns == st2.st_mtime_ns


def _is_complete_chatlab_json(path: Path) -> tuple[bool, dict[str, Any] | None, str | None]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, None, f"INVALID_OR_PARTIAL_JSON: {exc}"
    if not isinstance(raw, dict) or "chatlab" not in raw or "messages" not in raw:
        return False, None, "NOT_A_CHATLAB_EXPORT"
    return True, raw, None


def consume_weflow_export_dir(
    conn: sqlite3.Connection,
    watch_dir: Path | str,
    media_root: Path | str | None = None,
    allowed_chat_ids: set[str] | list[str] | None = None,
    min_stable_age_sec: float = 0.0,
) -> dict[str, Any]:
    """Scan a WeFlow export directory and ingest completed ChatLab JSON packages.

    - Ignores .alpha-export.json and *.media-manifest.json
    - Defers incomplete packages (.tmp/.part siblings, unstable size, truncated JSON)
    - Skips already-committed & media-complete packages idempotently by package_sha256
    - Optionally restricts ingestion to authorized external_chat_ids
    """
    init_db(conn)
    root = Path(watch_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"WeFlow watch directory not found: {root}")

    allowed_set = set(allowed_chat_ids) if allowed_chat_ids is not None else None

    deferred_incomplete: list[dict[str, str]] = []
    filtered_out: list[dict[str, str]] = []
    skipped_already_consumed: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    ready_packages: list[tuple[int, int, Path, Any]] = []

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        name_lower = p.name.lower()
        if any(name_lower.endswith(suf) for suf in IN_PROGRESS_SUFFIXES):
            deferred_incomplete.append({"path": str(p), "reason": "ACTIVE_TEMP_FILE"})
            continue
        if not name_lower.endswith(".json"):
            continue
        if name_lower.endswith(".media-manifest.json") or p.name.startswith("."):
            continue

        if _has_active_temp_sibling(p):
            deferred_incomplete.append({"path": str(p), "reason": "SIBLING_TEMP_MARKER_PRESENT"})
            continue
        if not _is_file_stable(p, min_stable_age_sec=min_stable_age_sec):
            deferred_incomplete.append({"path": str(p), "reason": "FILE_NOT_STABLE_YET"})
            continue

        ok, raw, err = _is_complete_chatlab_json(p)
        if not ok or raw is None:
            if err and err.startswith("INVALID_OR_PARTIAL_JSON"):
                deferred_incomplete.append({"path": str(p), "reason": err})
            continue

        try:
            pkg = parse_weflow_chatlab(p, raw)
        except Exception as exc:
            errors.append({"path": str(p), "error": str(exc)})
            continue

        if allowed_set is not None and pkg.conversation.external_chat_id not in allowed_set:
            filtered_out.append(
                {
                    "path": str(p),
                    "external_chat_id": pkg.conversation.external_chat_id,
                    "reason": "NOT_IN_ALLOWED_CHAT_IDS",
                }
            )
            continue

        # Check if this exact package SHA256 was already committed
        existing = conn.execute(
            """
            SELECT id, media_status
            FROM import_batches
            WHERE package_sha256 = ? AND text_status = 'committed'
            ORDER BY id DESC
            LIMIT 1
            """,
            (pkg.package_sha256,),
        ).fetchone()
        if existing is not None:
            if existing["media_status"] in ("not_needed", "completed"):
                skipped_already_consumed.append(
                    {
                        "path": str(p),
                        "package_sha256": pkg.package_sha256,
                        "existing_batch_id": int(existing["id"]),
                    }
                )
                continue
            # Text committed, media incomplete -> trigger recovery instead of skipping
            rec = recover_incomplete_media(conn, media_root=media_root, batch_id=int(existing["id"]))
            skipped_already_consumed.append(
                {
                    "path": str(p),
                    "package_sha256": pkg.package_sha256,
                    "existing_batch_id": int(existing["id"]),
                    "media_recovered": rec,
                }
            )
            continue

        w_start = pkg.window_start_ms if pkg.window_start_ms is not None else 0
        w_end = pkg.window_end_ms if pkg.window_end_ms is not None else 0
        ready_packages.append((w_start, w_end, p, pkg))

    # Consume ready packages chronologically by window
    ready_packages.sort(key=lambda item: (item[0], item[1], str(item[2])))
    consumed_batches: list[dict[str, Any]] = []
    for _, _, p, pkg in ready_packages:
        try:
            rep = ingest_package(
                conn,
                pkg,
                media_root=media_root,
                advance_watermark=True,
                scanned_window_start_ms=pkg.window_start_ms,
                scanned_window_end_ms=pkg.window_end_ms,
            )
            consumed_batches.append(rep)
        except Exception as exc:
            errors.append({"path": str(p), "error": str(exc)})

    return {
        "watch_dir": str(root.resolve()),
        "consumed_count": len(consumed_batches),
        "consumed_batches": consumed_batches,
        "skipped_already_consumed": skipped_already_consumed,
        "deferred_incomplete": deferred_incomplete,
        "filtered_out": filtered_out,
        "errors": errors,
    }
