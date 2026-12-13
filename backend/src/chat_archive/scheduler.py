"""Persistent unattended sync scheduler, job runner, and crash/restart recovery."""

from __future__ import annotations

import datetime
import json
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from chat_archive.adapters.qce_api import (
    ALLOWED_LOOPBACK_HOSTS,
    DEFAULT_QCE_BASE_URL,
    QceApiClient,
    QceAuthError,
    QceError,
)
from chat_archive.db import (
    DEFAULT_DB_PATH,
    DEFAULT_MEDIA_ROOT,
    DEFAULT_PROJECT_ROOT,
    connect_db,
    init_db,
)
from chat_archive.export_formats import export_conversation
from chat_archive.media import recover_incomplete_media
from chat_archive.sync_health import record_sync_failure
from chat_archive.sync_qce import sync_qce_incremental
from chat_archive.sync_weflow import consume_weflow_export_dir

UTC = datetime.timezone.utc


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(tz=UTC)


def _fmt_utc_iso(dt: datetime.datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _validate_loopback_url(url: str | None) -> str | None:
    if url is None or not str(url).strip():
        return None
    cleaned = str(url).strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(f"Refusing non-loopback QCE base URL: {url}")
    return cleaned


def _deserialize_job(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for src_col, dst_key, default in (
        ("whitelist_json", "whitelist", []),
        ("auto_export_formats_json", "auto_export_formats", ["html"]),
        ("config_json", "config", {}),
    ):
        try:
            d[dst_key] = json.loads(d.get(src_col) or json.dumps(default))
        except Exception:
            d[dst_key] = default
    d["enabled"] = bool(d.get("enabled"))
    d["paused"] = bool(d.get("paused"))
    d["auto_export_enabled"] = bool(d.get("auto_export_enabled"))
    return d


def _deserialize_run(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    try:
        d["details"] = json.loads(d.get("details_json") or "{}")
    except Exception:
        d["details"] = {}
    return d


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Fast read-only check before calling init_db, avoiding write-lock churn on hot paths."""
    row = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('app_settings', 'sync_jobs')"
    ).fetchone()
    if row is None or int(row[0]) < 2:
        init_db(conn)


def get_setting(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    _ensure_schema(conn)
    row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value_json"])
    except Exception:
        return default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> Any:
    _ensure_schema(conn)
    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        """,
        (key, json.dumps(value, ensure_ascii=False)),
    )
    conn.commit()
    return value


def get_all_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    _ensure_schema(conn)
    rows = conn.execute("SELECT key, value_json FROM app_settings ORDER BY key ASC").fetchall()
    out: dict[str, Any] = {
        "scheduler_enabled": True,
        "close_to_tray": False,
        "start_minimized": False,
    }
    for r in rows:
        try:
            out[str(r["key"])] = json.loads(r["value_json"])
        except Exception:
            out[str(r["key"])] = r["value_json"]
    return out


def list_sync_jobs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    _ensure_schema(conn)
    rows = conn.execute("SELECT * FROM sync_jobs ORDER BY id ASC").fetchall()
    return [_deserialize_job(r) for r in rows]


def get_sync_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any] | None:
    _ensure_schema(conn)
    row = conn.execute("SELECT * FROM sync_jobs WHERE id = ?", (job_id,)).fetchone()
    return _deserialize_job(row) if row is not None else None


def create_sync_job(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    _ensure_schema(conn)
    job_type = str(data.get("job_type") or "").strip()
    if job_type not in ("weflow_dir", "qce_api", "wechat_direct", "qq_direct"):
        raise ValueError(f"Unsupported job_type: {job_type}")
    name = str(data.get("name") or "").strip()
    if not name:
        raise ValueError("Job name is required")
    interval_minutes = int(data.get("interval_minutes") or 30)
    if interval_minutes < 1:
        raise ValueError("interval_minutes must be >= 1")
    overlap_minutes = int(data.get("overlap_minutes") if data.get("overlap_minutes") is not None else 30)
    if overlap_minutes < 0:
        raise ValueError("overlap_minutes must be >= 0")

    qce_url = _validate_loopback_url(data.get("qce_base_url"))
    watch_dir = str(data["watch_dir"]).strip() if data.get("watch_dir") else None
    if job_type == "weflow_dir" and not watch_dir:
        raise ValueError("watch_dir is required for weflow_dir jobs")

    whitelist = data.get("whitelist") if isinstance(data.get("whitelist"), list) else []
    formats = data.get("auto_export_formats") if isinstance(data.get("auto_export_formats"), list) else ["html"]
    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    enabled = 1 if data.get("enabled", True) else 0
    paused = 1 if data.get("paused", False) else 0
    auto_export_enabled = 1 if data.get("auto_export_enabled", False) else 0
    auto_export_dir = str(data["auto_export_dir"]).strip() if data.get("auto_export_dir") else None
    next_run_at = data.get("next_run_at") or _fmt_utc_iso(_utc_now())

    cur = conn.execute(
        """
        INSERT INTO sync_jobs (
            name, job_type, enabled, paused, interval_minutes, overlap_minutes,
            watch_dir, qce_base_url, whitelist_json,
            auto_export_enabled, auto_export_dir, auto_export_formats_json,
            config_json, next_run_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            name,
            job_type,
            enabled,
            paused,
            interval_minutes,
            overlap_minutes,
            watch_dir,
            qce_url,
            json.dumps(whitelist, ensure_ascii=False),
            auto_export_enabled,
            auto_export_dir,
            json.dumps(formats, ensure_ascii=False),
            json.dumps(config, ensure_ascii=False),
            next_run_at,
        ),
    )
    conn.commit()
    job = get_sync_job(conn, int(cur.lastrowid))
    assert job is not None
    return job


def update_sync_job(conn: sqlite3.Connection, job_id: int, data: dict[str, Any]) -> dict[str, Any]:
    existing = get_sync_job(conn, job_id)
    if existing is None:
        raise ValueError(f"Sync job {job_id} not found")

    name = str(data["name"]).strip() if "name" in data and data["name"] is not None else existing["name"]
    if not name:
        raise ValueError("Job name cannot be empty")
    interval_minutes = int(
        data["interval_minutes"] if "interval_minutes" in data and data["interval_minutes"] is not None else existing["interval_minutes"]
    )
    if interval_minutes < 1:
        raise ValueError("interval_minutes must be >= 1")
    overlap_minutes = int(
        data["overlap_minutes"] if "overlap_minutes" in data and data["overlap_minutes"] is not None else existing["overlap_minutes"]
    )
    if overlap_minutes < 0:
        raise ValueError("overlap_minutes must be >= 0")

    enabled = 1 if (data["enabled"] if "enabled" in data and data["enabled"] is not None else existing["enabled"]) else 0
    paused = 1 if (data["paused"] if "paused" in data and data["paused"] is not None else existing["paused"]) else 0
    watch_dir = str(data["watch_dir"]).strip() if "watch_dir" in data and data["watch_dir"] is not None else existing["watch_dir"]
    if "qce_base_url" in data:
        qce_url = _validate_loopback_url(data["qce_base_url"])
    else:
        qce_url = existing["qce_base_url"]

    whitelist = data["whitelist"] if "whitelist" in data and data["whitelist"] is not None else existing["whitelist"]
    auto_export_enabled = (
        1
        if (
            data["auto_export_enabled"]
            if "auto_export_enabled" in data and data["auto_export_enabled"] is not None
            else existing["auto_export_enabled"]
        )
        else 0
    )
    auto_export_dir = (
        str(data["auto_export_dir"]).strip()
        if "auto_export_dir" in data and data["auto_export_dir"] is not None
        else existing["auto_export_dir"]
    )
    if "auto_export_dir" in data and data["auto_export_dir"] == "":
        auto_export_dir = None
    formats = (
        data["auto_export_formats"]
        if "auto_export_formats" in data and data["auto_export_formats"] is not None
        else existing["auto_export_formats"]
    )
    config = data["config"] if "config" in data and data["config"] is not None else existing["config"]
    next_run_at = data.get("next_run_at", existing.get("next_run_at"))

    conn.execute(
        """
        UPDATE sync_jobs
        SET name = ?, enabled = ?, paused = ?, interval_minutes = ?, overlap_minutes = ?,
            watch_dir = ?, qce_base_url = ?, whitelist_json = ?,
            auto_export_enabled = ?, auto_export_dir = ?, auto_export_formats_json = ?,
            config_json = ?, next_run_at = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (
            name,
            enabled,
            paused,
            interval_minutes,
            overlap_minutes,
            watch_dir,
            qce_url,
            json.dumps(whitelist, ensure_ascii=False),
            auto_export_enabled,
            auto_export_dir,
            json.dumps(formats, ensure_ascii=False),
            json.dumps(config, ensure_ascii=False),
            next_run_at,
            job_id,
        ),
    )
    conn.commit()
    updated = get_sync_job(conn, job_id)
    assert updated is not None
    return updated


def delete_sync_job(conn: sqlite3.Connection, job_id: int) -> bool:
    _ensure_schema(conn)
    cur = conn.execute("DELETE FROM sync_jobs WHERE id = ?", (job_id,))
    conn.commit()
    return cur.rowcount > 0


def set_sync_job_paused(conn: sqlite3.Connection, job_id: int, paused: bool) -> dict[str, Any]:
    job = get_sync_job(conn, job_id)
    if job is None:
        raise ValueError(f"Sync job {job_id} not found")
    next_run = job.get("next_run_at")
    if not paused and not next_run:
        next_run = _fmt_utc_iso(_utc_now())
    conn.execute(
        """
        UPDATE sync_jobs
        SET paused = ?, next_run_at = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (1 if paused else 0, next_run, job_id),
    )
    conn.commit()
    updated = get_sync_job(conn, job_id)
    assert updated is not None
    return updated


def list_sync_job_runs(
    conn: sqlite3.Connection,
    job_id: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    _ensure_schema(conn)
    if job_id is not None:
        rows = conn.execute(
            """
            SELECT r.*, j.name AS job_name, j.job_type
            FROM sync_job_runs r
            JOIN sync_jobs j ON j.id = r.job_id
            WHERE r.job_id = ?
            ORDER BY r.id DESC
            LIMIT ?
            """,
            (job_id, int(limit)),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT r.*, j.name AS job_name, j.job_type
            FROM sync_job_runs r
            JOIN sync_jobs j ON j.id = r.job_id
            ORDER BY r.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    return [_deserialize_run(r) for r in rows]


def recover_interrupted_state(
    conn: sqlite3.Connection,
    media_root: Path | str | None = None,
) -> dict[str, Any]:
    """Reconcile any crashed 'running' scheduler runs/jobs and recover pending media."""
    init_db(conn)
    now_iso = _fmt_utc_iso(_utc_now())

    cur_runs = conn.execute(
        """
        UPDATE sync_job_runs
        SET status = 'interrupted',
            finished_at = COALESCE(finished_at, ?),
            error_message = COALESCE(error_message, 'PROCESS_INTERRUPTED_BEFORE_COMPLETION')
        WHERE status = 'running'
        """,
        (now_iso,),
    )
    cur_jobs = conn.execute(
        """
        UPDATE sync_jobs
        SET last_status = 'failed',
            last_error = COALESCE(last_error, 'PROCESS_INTERRUPTED_BEFORE_COMPLETION'),
            next_run_at = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE last_status = 'running'
        """,
        (now_iso,),
    )
    conn.commit()

    media_rec = recover_incomplete_media(conn, media_root=media_root)
    return {
        "interrupted_runs": int(cur_runs.rowcount),
        "reset_jobs": int(cur_jobs.rowcount),
        "media_recovery": media_rec,
    }


def _atomic_export_conversation(
    conn: sqlite3.Connection,
    conversation_id: int,
    export_base_dir: Path,
    formats: list[str],
    media_root: Path | str | None,
) -> list[dict[str, Any]]:
    """Export requested formats for one conversation atomically via temp staging."""
    export_base_dir.mkdir(parents=True, exist_ok=True)
    generated: list[dict[str, Any]] = []
    for raw_fmt in formats or ["html"]:
        fmt = str(raw_fmt).strip().lower()
        final_dir = export_base_dir / f"conv-{conversation_id}-all-{fmt}" if fmt != "html" else export_base_dir / f"conv-{conversation_id}-all"
        stage_dir = export_base_dir / f".tmp-conv-{conversation_id}-{fmt}-{int(time.time() * 1000)}"
        try:
            res = export_conversation(
                conn,
                conversation_id,
                stage_dir,
                fmt=fmt,
                media_root=media_root,
            )
            if final_dir.exists():
                shutil.rmtree(final_dir)
            stage_dir.replace(final_dir)
            res["output_dir"] = str(final_dir.resolve())
            generated.append({"conversation_id": conversation_id, **res})
        finally:
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
    return generated


def execute_sync_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    trigger_mode: str = "manual",
    media_root: Path | str | None = None,
    default_export_root: Path | str | None = None,
    qce_client_factory: Callable[[str], QceApiClient] | None = None,
    now_ms: int | None = None,
    on_before_qce_page: Callable[[int], None] | None = None,
    data_dir: Path | str | None = None,
    collector_provider: Any | None = None,
) -> dict[str, Any]:
    """Execute one sync job persistently, recording run status, counts, and next schedule."""
    job = get_sync_job(conn, job_id)
    if job is None:
        raise ValueError(f"Sync job {job_id} not found")

    started_dt = _utc_now()
    started_iso = _fmt_utc_iso(started_dt)
    m_root = Path(media_root) if media_root is not None else DEFAULT_MEDIA_ROOT

    cur = conn.execute(
        """
        INSERT INTO sync_job_runs (job_id, trigger_mode, status, started_at)
        VALUES (?, ?, 'running', ?)
        """,
        (job_id, trigger_mode, started_iso),
    )
    run_id = int(cur.lastrowid)
    conn.execute(
        """
        UPDATE sync_jobs
        SET last_status = 'running', last_run_at = ?, last_error = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (started_iso, job_id),
    )
    conn.commit()

    targets_total = 0
    targets_succeeded = 0
    targets_failed = 0
    inserted_messages = 0
    matched_messages = 0
    media_recovered_cnt = 0
    exports_generated = 0
    auth_expired_seen = False
    errors: list[str] = []
    affected_convs: dict[int, int] = {}
    details: dict[str, Any] = {"job_type": job["job_type"]}

    cfg = job.get("config") or {}
    whitelist = job.get("whitelist") or []

    try:
        if job["job_type"] == "weflow_dir":
            watch_dir = job.get("watch_dir") or ""
            allow_all = bool(cfg.get("allow_all_chats", False))
            allowed_ids = None
            if not allow_all:
                allowed_ids = [
                    str(item.get("external_chat_id") or item.get("peer_uid") or "")
                    for item in whitelist
                    if isinstance(item, dict) and (item.get("external_chat_id") or item.get("peer_uid"))
                ]
            targets_total = 1 if allow_all else len(allowed_ids or [])
            if not allow_all and targets_total == 0:
                raise ValueError("WEFLOW_WHITELIST_EMPTY: configure allowed chats or enable allow_all_chats")

            wf_res = consume_weflow_export_dir(
                conn,
                watch_dir,
                media_root=m_root,
                allowed_chat_ids=allowed_ids,
                min_stable_age_sec=float(cfg.get("min_stable_age_sec", 0.0)),
            )
            for b in wf_res.get("consumed_batches") or []:
                ins = int(b.get("inserted_count") or 0)
                mat = int(b.get("matched_existing_count") or 0)
                inserted_messages += ins
                matched_messages += mat
                cid = b.get("conversation_id")
                if cid is not None:
                    affected_convs[int(cid)] = affected_convs.get(int(cid), 0) + ins

            media_rec = recover_incomplete_media(conn, media_root=m_root)
            media_recovered_cnt = int(media_rec.get("recovered_batches") or 0)

            wf_errors = wf_res.get("errors") or []
            if wf_errors:
                targets_failed = len(wf_errors)
                errors.extend(str(e.get("error") or e) for e in wf_errors)
            else:
                targets_succeeded = max(1, len(wf_res.get("consumed_batches") or [])) if targets_total > 0 else 0

            details["weflow"] = {
                "consumed_count": wf_res.get("consumed_count", 0),
                "skipped_count": len(wf_res.get("skipped_already_consumed") or []),
                "deferred_count": len(wf_res.get("deferred_incomplete") or []),
                "filtered_out_count": len(wf_res.get("filtered_out") or []),
                "error_count": len(wf_errors),
                "media_recovered_batches": media_recovered_cnt,
            }

        elif job["job_type"] == "qce_api":
            qce_url = job.get("qce_base_url") or DEFAULT_QCE_BASE_URL
            targets_total = len(whitelist)
            if targets_total == 0:
                raise ValueError("QCE_WHITELIST_EMPTY: configure at least one QQ friend or group")

            eff_now_ms = int(now_ms) if now_ms is not None else int(time.time() * 1000)
            default_lookback_ms = int(cfg.get("initial_lookback_hours", 168)) * 3600_000
            overlap_ms = int(job["overlap_minutes"]) * 60_000
            page_limit = int(cfg.get("page_limit", 50))

            try:
                client = qce_client_factory(qce_url) if qce_client_factory is not None else QceApiClient(base_url=qce_url)
            except Exception as exc:
                is_auth = isinstance(exc, QceAuthError)
                if is_auth:
                    auth_expired_seen = True
                errors.append(str(exc))
                targets_failed = targets_total
                for item in whitelist:
                    if not isinstance(item, dict):
                        continue
                    peer_uid = str(item.get("peer_uid") or item.get("external_chat_id") or "")
                    if not peer_uid:
                        continue
                    existing_conv = conn.execute(
                        "SELECT id, account_id FROM conversations WHERE platform = 'qq' AND external_chat_id = ? LIMIT 1",
                        (peer_uid,),
                    ).fetchone()
                    if existing_conv is not None:
                        record_sync_failure(
                            conn,
                            account_id=int(existing_conv["account_id"]),
                            adapter_name="qce_api",
                            conversation_id=int(existing_conv["id"]),
                            error_msg=str(exc),
                            auth_expired=is_auth,
                            source_uri=f"qce://api/unknown/{peer_uid}",
                        )
            else:
                target_summaries: list[dict[str, Any]] = []
                for item in whitelist:
                    if not isinstance(item, dict):
                        continue
                    raw_ct = item.get("chat_type", 1)
                    chat_type_int = 2 if raw_ct in (2, "2", "group") else 1
                    peer_uid = str(item.get("peer_uid") or item.get("external_chat_id") or "")
                    if not peer_uid:
                        targets_failed += 1
                        errors.append("MISSING_PEER_UID_IN_WHITELIST")
                        continue
                    t_title = item.get("title") or item.get("remark") or item.get("nick") or item.get("group_name")
                    res = sync_qce_incremental(
                        conn,
                        client,
                        chat_type=chat_type_int,
                        peer_uid=peer_uid,
                        window_end_ms=eff_now_ms,
                        default_lookback_ms=default_lookback_ms,
                        overlap_ms=overlap_ms,
                        title=str(t_title) if t_title else None,
                        page_limit=page_limit,
                        media_root=m_root,
                        on_before_page=on_before_qce_page,
                    )
                    if res.get("ok"):
                        targets_succeeded += 1
                        ins = int(res.get("inserted_count") or 0)
                        mat = int(res.get("matched_existing_count") or 0)
                        inserted_messages += ins
                        matched_messages += mat
                        cid = res.get("conversation_id")
                        if cid is not None:
                            affected_convs[int(cid)] = affected_convs.get(int(cid), 0) + ins
                        target_summaries.append(
                            {
                                "chat_type": chat_type_int,
                                "peer_uid": peer_uid,
                                "ok": True,
                                "inserted": ins,
                                "matched": mat,
                                "pages_fetched": res.get("pages_fetched", 1),
                            }
                        )
                    else:
                        targets_failed += 1
                        err_text = str(res.get("error") or "QCE_SYNC_FAILED")
                        errors.append(f"{peer_uid}: {err_text}")
                        if res.get("auth_expired"):
                            auth_expired_seen = True
                        target_summaries.append(
                            {
                                "chat_type": chat_type_int,
                                "peer_uid": peer_uid,
                                "ok": False,
                                "auth_expired": bool(res.get("auth_expired")),
                                "error": err_text,
                            }
                        )
                        if auth_expired_seen:
                            break

                media_rec = recover_incomplete_media(conn, media_root=m_root)
                media_recovered_cnt = int(media_rec.get("recovered_batches") or 0)
                details["qce"] = {"targets": target_summaries}

        elif job["job_type"] in ("wechat_direct", "qq_direct"):
            from chat_archive.ingest import ingest_package

            plat = "wechat" if job["job_type"] == "wechat_direct" else "qq"
            targets_total = len(whitelist)
            if targets_total == 0:
                raise ValueError(f"{plat.upper()}_WHITELIST_EMPTY: 请至少配置一个同步会话")

            eff_data_dir = Path(data_dir) if data_dir is not None else m_root.parent
            if collector_provider is not None:
                collector = collector_provider(plat)
            elif plat == "wechat":
                from chat_archive.collectors.wechat_collector import WeChatCollectorService

                collector = WeChatCollectorService(eff_data_dir)
                collector.connect(force_refresh=bool(cfg.get("force_refresh", False)))
            else:
                from chat_archive.collectors.qq_collector import QQCollectorService

                collector = QQCollectorService(eff_data_dir)
                collector.connect(force_refresh=bool(cfg.get("force_refresh", False)))

            eff_now_ms = int(now_ms) if now_ms is not None else int(time.time() * 1000)
            overlap_ms = int(job["overlap_minutes"]) * 60_000
            initial_hours = cfg.get("initial_lookback_hours")
            include_media = bool(cfg.get("include_media", True))
            media_types = cfg.get("media_types") or ["image", "video", "voice", "file"]
            direct_summaries: list[dict[str, Any]] = []

            for idx, item in enumerate(whitelist):
                if not isinstance(item, dict):
                    continue
                ext_id = str(item.get("external_chat_id") or item.get("peer_uid") or "").strip()
                if not ext_id:
                    targets_failed += 1
                    errors.append("MISSING_EXTERNAL_CHAT_ID")
                    continue
                raw_ct = item.get("chat_type", "private")
                ctype = "group" if raw_ct in (2, "2", "group") or "@chatroom" in ext_id else "private"
                t_title = str(item.get("title") or ext_id)

                # Incremental start_ms from last completed watermark minus overlap
                cur_row = conn.execute(
                    """
                    SELECT sc.cursor_upper_bound_ms, c.id AS conversation_id, c.account_id
                    FROM conversations c
                    LEFT JOIN sync_cursors sc ON sc.conversation_id = c.id
                    WHERE c.platform = ? AND c.external_chat_id = ?
                    ORDER BY COALESCE(sc.cursor_upper_bound_ms, 0) DESC
                    LIMIT 1
                    """,
                    (plat, ext_id),
                ).fetchone()
                start_ms_val: int | None = None
                if cur_row and cur_row["cursor_upper_bound_ms"] is not None:
                    start_ms_val = max(0, int(cur_row["cursor_upper_bound_ms"]) - overlap_ms)
                elif initial_hours is not None:
                    start_ms_val = max(0, eff_now_ms - int(initial_hours) * 3600_000)

                stage_dir: Path | None = None
                try:
                    if plat == "wechat":
                        stage_dir = eff_data_dir / "collectors" / "wechat" / "_sched_staging" / f"job{job_id}_{run_id}_{idx}"
                        pkg = collector.build_normalized_package(
                            ext_id,
                            ctype,
                            start_ms=start_ms_val,
                            end_ms=eff_now_ms,
                            include_media=include_media,
                            media_types=media_types,
                            title_hint=t_title,
                            media_staging_dir=stage_dir,
                        )
                    else:
                        pkg = collector.build_normalized_package(
                            ext_id,
                            ctype,
                            start_ms=start_ms_val,
                            end_ms=eff_now_ms,
                            include_media=include_media,
                            media_types=media_types,
                            title_hint=t_title,
                        )

                    ing_res = ingest_package(
                        conn,
                        pkg,
                        media_root=m_root,
                        advance_watermark=True,
                        scanned_window_start_ms=start_ms_val if start_ms_val is not None else pkg.window_start_ms,
                        scanned_window_end_ms=eff_now_ms,
                    )
                    targets_succeeded += 1
                    ins = int(ing_res.get("inserted_count") or 0)
                    mat = int(ing_res.get("matched_existing_count") or 0)
                    inserted_messages += ins
                    matched_messages += mat
                    cid = ing_res.get("conversation_id")
                    if cid is not None:
                        affected_convs[int(cid)] = affected_convs.get(int(cid), 0) + ins
                    direct_summaries.append(
                        {
                            "external_chat_id": ext_id,
                            "chat_type": ctype,
                            "ok": True,
                            "inserted": ins,
                            "matched": mat,
                        }
                    )
                except Exception as exc:
                    targets_failed += 1
                    errors.append(f"{ext_id}: {exc}")
                    if cur_row is not None:
                        record_sync_failure(
                            conn,
                            account_id=int(cur_row["account_id"]),
                            adapter_name=job["job_type"],
                            conversation_id=int(cur_row["conversation_id"]),
                            error_msg=str(exc),
                            source_uri=f"{plat}://direct/{ext_id}",
                        )
                    direct_summaries.append({"external_chat_id": ext_id, "ok": False, "error": str(exc)})
                finally:
                    if stage_dir and stage_dir.exists():
                        shutil.rmtree(stage_dir, ignore_errors=True)

            media_rec = recover_incomplete_media(conn, media_root=m_root)
            media_recovered_cnt = int(media_rec.get("recovered_batches") or 0)
            details[job["job_type"]] = {"targets": direct_summaries}

        # Auto-export phase (after sync completes, only for affected conversations with new msgs or forced)
        if job.get("auto_export_enabled") and affected_convs:
            export_even_unchanged = bool(cfg.get("export_even_if_unchanged", False))
            export_base = (
                Path(job["auto_export_dir"])
                if job.get("auto_export_dir")
                else Path(default_export_root or (DEFAULT_PROJECT_ROOT / "exports")) / "auto"
            )
            exported_items: list[dict[str, Any]] = []
            for cid, ins_cnt in sorted(affected_convs.items()):
                if ins_cnt > 0 or export_even_unchanged:
                    exp_res = _atomic_export_conversation(
                        conn,
                        cid,
                        export_base,
                        job.get("auto_export_formats") or ["html"],
                        m_root,
                    )
                    exports_generated += len(exp_res)
                    exported_items.extend(exp_res)
            details["auto_exports"] = exported_items

    except Exception as exc:
        if isinstance(exc, QceAuthError):
            auth_expired_seen = True
        errors.append(str(exc))
        if targets_failed == 0:
            targets_failed = max(1, targets_total)

    finished_dt = _utc_now()
    finished_iso = _fmt_utc_iso(finished_dt)
    next_dt = finished_dt + datetime.timedelta(minutes=int(job["interval_minutes"]))
    next_iso = _fmt_utc_iso(next_dt)

    if auth_expired_seen:
        run_status = "auth_expired"
    elif errors and targets_succeeded == 0:
        run_status = "failed"
    elif errors:
        run_status = "partial"
    else:
        run_status = "ok"

    err_summary = "; ".join(errors)[:1000] if errors else None

    conn.execute(
        """
        UPDATE sync_job_runs
        SET status = ?, finished_at = ?,
            targets_total = ?, targets_succeeded = ?, targets_failed = ?,
            inserted_messages = ?, matched_messages = ?,
            media_recovered = ?, exports_generated = ?,
            error_message = ?, details_json = ?
        WHERE id = ?
        """,
        (
            run_status,
            finished_iso,
            targets_total,
            targets_succeeded,
            targets_failed,
            inserted_messages,
            matched_messages,
            media_recovered_cnt,
            exports_generated,
            err_summary,
            json.dumps(details, ensure_ascii=False),
            run_id,
        ),
    )
    conn.execute(
        """
        UPDATE sync_jobs
        SET last_status = ?,
            last_success_at = CASE WHEN ? = 'ok' THEN ? ELSE last_success_at END,
            next_run_at = ?,
            last_error = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (
            run_status,
            run_status,
            finished_iso,
            next_iso,
            err_summary,
            job_id,
        ),
    )
    conn.commit()

    run_row = conn.execute(
        """
        SELECT r.*, j.name AS job_name, j.job_type
        FROM sync_job_runs r
        JOIN sync_jobs j ON j.id = r.job_id
        WHERE r.id = ?
        """,
        (run_id,),
    ).fetchone()
    assert run_row is not None
    return _deserialize_run(run_row)


class BackgroundScheduler:
    """Thread-safe unattended polling scheduler bound to FastAPI lifespan or CLI tick."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        media_root: Path | str | None = None,
        default_export_root: Path | str | None = None,
        poll_interval_sec: float = 5.0,
        data_dir: Path | str | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.media_root = Path(media_root) if media_root is not None else DEFAULT_MEDIA_ROOT
        self.default_export_root = (
            Path(default_export_root) if default_export_root is not None else DEFAULT_PROJECT_ROOT / "exports"
        )
        self.data_dir = Path(data_dir) if data_dir is not None else self.media_root.parent
        self.poll_interval_sec = poll_interval_sec
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._locks_guard = threading.Lock()
        self._job_locks: dict[int, threading.Lock] = {}
        self._active_jobs: set[int] = set()
        self.last_tick_at: str | None = None
        self.startup_recovery: dict[str, Any] | None = None

    def _lock_for(self, job_id: int) -> threading.Lock:
        with self._locks_guard:
            if job_id not in self._job_locks:
                self._job_locks[job_id] = threading.Lock()
            return self._job_locks[job_id]

    def recover_on_startup(self) -> dict[str, Any]:
        conn = connect_db(self.db_path)
        try:
            res = recover_interrupted_state(conn, media_root=self.media_root)
            self.startup_recovery = res
            return res
        finally:
            conn.close()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.recover_on_startup()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="chat-archive-scheduler", daemon=True)
        self._thread.start()

    def stop(self, timeout_sec: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_sec)
        self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick_once()
            except Exception:
                # Never crash background loop on transient I/O errors
                pass
            self._stop_event.wait(self.poll_interval_sec)

    def tick_once(self, now_utc: datetime.datetime | None = None) -> list[dict[str, Any]]:
        now_dt = now_utc or _utc_now()
        now_iso = _fmt_utc_iso(now_dt)
        self.last_tick_at = now_iso

        conn = connect_db(self.db_path)
        try:
            _ensure_schema(conn)
            if not get_setting(conn, "scheduler_enabled", True):
                return []
            due_rows = conn.execute(
                """
                SELECT id
                FROM sync_jobs
                WHERE enabled = 1 AND paused = 0
                  AND (next_run_at IS NULL OR next_run_at <= ?)
                ORDER BY id ASC
                """,
                (now_iso,),
            ).fetchall()
            due_ids = [int(r["id"]) for r in due_rows]
        finally:
            conn.close()

        runs: list[dict[str, Any]] = []
        for jid in due_ids:
            if self._stop_event.is_set():
                break
            runs.append(self.run_job_now(jid, trigger_mode="scheduled"))
        return runs

    def run_job_now(self, job_id: int, trigger_mode: str = "manual") -> dict[str, Any]:
        lock = self._lock_for(job_id)
        with lock:
            with self._locks_guard:
                self._active_jobs.add(job_id)
            conn = connect_db(self.db_path)
            try:
                return execute_sync_job(
                    conn,
                    job_id,
                    trigger_mode=trigger_mode,
                    media_root=self.media_root,
                    default_export_root=self.default_export_root,
                    data_dir=self.data_dir,
                )
            finally:
                conn.close()
                with self._locks_guard:
                    self._active_jobs.discard(job_id)

    def status(self) -> dict[str, Any]:
        conn = connect_db(self.db_path)
        try:
            _ensure_schema(conn)
            enabled = bool(get_setting(conn, "scheduler_enabled", True))
        finally:
            conn.close()
        with self._locks_guard:
            active_ids = sorted(self._active_jobs)
        return {
            "thread_running": self._thread is not None and self._thread.is_alive(),
            "scheduler_enabled": enabled,
            "active_job_ids": active_ids,
            "last_tick_at": self.last_tick_at,
            "startup_recovery": self.startup_recovery,
        }
