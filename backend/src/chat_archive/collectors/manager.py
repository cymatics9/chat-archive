"""Unified collector coordinator & background archive task tracker."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chat_archive.avatars import Subject
from chat_archive.collectors.qq_collector import QQCollectorService
from chat_archive.collectors.wechat_collector import WeChatCollectorService
from chat_archive.contacts import backfill_conversation_contacts
from chat_archive.db import connect_db, init_db
from chat_archive.ingest import ingest_package
from chat_archive.media import recover_incomplete_media
from chat_archive.scheduler import create_sync_job
from chat_archive.time_range import resolve_time_range


@dataclass(frozen=True)
class _QQRefresh:
    request_id: str
    account_key: str
    snapshot_ms: int
    checked_at: float


class CollectorManager:
    """Thread-safe lifecycle & task manager for standalone WeChat and QQ collectors."""

    def __init__(
        self,
        *,
        data_dir: Path,
        db_path: Path,
        media_root: Path,
        userdict_path: Path | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.db_path = Path(db_path).resolve()
        self.media_root = Path(media_root).resolve()
        self.userdict_path = userdict_path
        self.wechat = WeChatCollectorService(self.data_dir)
        self.qq = QQCollectorService(self.data_dir)
        self._lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._qq_refresh: _QQRefresh | None = None

    def confirm_qq_refresh(self, info: dict[str, Any], started_ms: int) -> str:
        """Bind one follow-up archive to the snapshot from this interactive refresh."""
        state = self.qq.snapshot_status()
        owner = str(info.get("self_uin") or "")
        stamp = state.get("snapshot_at_ms")
        if not owner or not stamp or state["snapshot_state"] == "unavailable":
            raise ValueError("无法确认本次 QQ 数据，请确认登录状态后重试。")
        # A busy client may already have received another message while preparing the
        # catalogue. Only a newly published message snapshot can qualify in that case.
        published = stamp >= started_ms and "nt_msg.db" in (info.get("refreshed_dbs") or [])
        if state["snapshot_state"] != "current" and not published:
            raise ValueError("QQ 消息列表已变化，请重试。")
        refresh = _QQRefresh(uuid.uuid4().hex, Subject("qq", owner, owner).key, stamp, time.monotonic())
        with self._lock:
            self._qq_refresh = refresh
        return refresh.request_id

    def _consume_qq_refresh(self, request_id: str, account_key: str | None) -> _QQRefresh:
        with self._lock:
            refresh = self._qq_refresh
            if not refresh or refresh.request_id != request_id or refresh.account_key != account_key:
                raise ValueError("QQ 账号或会话列表已变化，请重新确认。")
            self._qq_refresh = None
        if time.monotonic() - refresh.checked_at > 180:
            raise ValueError("本次 QQ 刷新已超时，请重试。")
        return refresh

    def status(self) -> dict[str, Any]:
        return {
            "wechat": self.wechat.detect_status(),
            "qq": self.qq.detect_status(),
        }

    def start_archive_task(
        self,
        targets: list[dict[str, Any]],
        *,
        year: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        include_media: bool = True,
        media_types: list[str] | None = None,
        create_schedule: bool = False,
        interval_minutes: int = 30,
        limit_per_chat: int | None = None,
        sync_mode: bool = False,
        qq_refresh_id: str | None = None,
        qq_account_key: str | None = None,
    ) -> dict[str, Any]:
        if not targets:
            raise ValueError("请至少选择一个会话进行归档")

        tr = resolve_time_range(year=year, start_date=start_date, end_date=end_date)
        refresh = self._consume_qq_refresh(qq_refresh_id, qq_account_key) if qq_refresh_id else None
        task_id = uuid.uuid4().hex[:12]
        task_state: dict[str, Any] = {
            "task_id": task_id,
            "status": "running",
            "total_targets": len(targets),
            "completed_targets": 0,
            "current_target": "",
            "stage": "init",
            "stage_detail": "准备开始归档…",
            "progress_pct": 0,
            "inserted_messages": 0,
            "matched_messages": 0,
            "changed_messages": 0,
            "qq_snapshot_advanced": False,
            "media_ready": 0,
            "media_missing": 0,
            "conversation_ids": [],
            "batches": [],
            "errors": [],
            "created_job_ids": [],
            "time_range": tr.to_dict(),
            "started_at_ms": int(time.time() * 1000),
            "finished_at_ms": None,
        }
        with self._lock:
            self._tasks[task_id] = task_state

        def _worker() -> None:
            conn = connect_db(self.db_path)
            init_db(conn)
            try:
                wx_targets: list[dict[str, Any]] = []
                qq_targets: list[dict[str, Any]] = []
                qq_snapshot: dict[str, Any] | None = None
                total_targets = max(1, len(targets))
                base_inserted = 0
                base_matched = 0
                base_media_ready = 0

                for idx, tgt in enumerate(targets):
                    plat = str(tgt.get("platform") or "").strip().lower()
                    ext_id = str(tgt.get("external_chat_id") or "").strip()
                    ctype = "group" if str(tgt.get("chat_type") or "") == "group" or "@chatroom" in ext_id else "private"
                    title_hint = str(tgt.get("title") or ext_id)
                    with self._lock:
                        task_state["current_target"] = f"{plat}:{title_hint}"
                        task_state["stage"] = "prepare"
                        task_state["stage_detail"] = "读取会话数据…"

                    def _on_progress(
                        stage: str,
                        current: int,
                        total: int,
                        detail: str = "",
                        *,
                        inserted: int | None = None,
                        matched: int | None = None,
                        media_ready: int | None = None,
                    ) -> None:
                        if include_media:
                            if stage == "media_index":
                                frac = (
                                    0.15
                                    if total > 0 and current >= total
                                    else 0.15 * (1.0 - 1.0 / (1.0 + max(0, current) / 20000.0))
                                )
                            elif stage == "decode":
                                frac = 0.15 + 0.25 * (min(1.0, current / total) if total > 0 else 1.0)
                            elif stage == "ingest":
                                frac = 0.40 + 0.40 * (min(1.0, current / total) if total > 0 else 1.0)
                            elif stage == "media":
                                frac = 0.80 + 0.20 * (min(1.0, current / total) if total > 0 else 1.0)
                            else:
                                frac = 0.0
                        else:
                            if stage == "decode":
                                frac = 0.35 * (min(1.0, current / total) if total > 0 else 1.0)
                            elif stage == "ingest":
                                frac = 0.35 + 0.65 * (min(1.0, current / total) if total > 0 else 1.0)
                            else:
                                frac = 0.0
                        overall = int(round(((idx + frac) / total_targets) * 100.0))
                        overall = max(0, min(99, overall))
                        with self._lock:
                            task_state["stage"] = stage
                            if detail:
                                task_state["stage_detail"] = detail
                            if overall > int(task_state.get("progress_pct") or 0):
                                task_state["progress_pct"] = overall
                            if inserted is not None:
                                task_state["inserted_messages"] = base_inserted + int(inserted)
                            if matched is not None:
                                task_state["matched_messages"] = base_matched + int(matched)
                            if media_ready is not None:
                                task_state["media_ready"] = base_media_ready + int(media_ready)

                    stage_dir: Path | None = None
                    try:
                        if plat == "wechat":
                            wx_targets.append(
                                {
                                    "external_chat_id": ext_id,
                                    "chat_type": ctype,
                                    "title": title_hint,
                                }
                            )
                            stage_dir = self.data_dir / "collectors" / "wechat" / "_staging" / f"{task_id}_{idx}"
                            pkg = self.wechat.build_normalized_package(
                                ext_id,
                                ctype,
                                start_ms=tr.start_ms,
                                end_ms=tr.end_ms_inclusive,
                                include_media=include_media,
                                media_types=media_types,
                                title_hint=title_hint,
                                limit=limit_per_chat,
                                media_staging_dir=stage_dir,
                                progress_cb=_on_progress,
                            )
                        elif plat == "qq":
                            if refresh or qq_snapshot is None:
                                qq_snapshot = self.qq.snapshot_status()
                            if qq_snapshot["snapshot_state"] not in ("current", "stale"):
                                raise ValueError("无法确认当前 QQ 账号的数据是否最新，未使用旧快照。")
                            if refresh and refresh.snapshot_ms != qq_snapshot["snapshot_at_ms"]:
                                raise ValueError("QQ 会话列表已被替换，请重新确认。")
                            if qq_snapshot["snapshot_state"] == "stale" and not refresh:
                                raise ValueError("QQ 数据已更新，当前快照已过期。本次未写入，请更新会话列表后重试。")
                            pkg = self.qq.build_normalized_package(
                                ext_id,
                                ctype,
                                start_ms=tr.start_ms,
                                end_ms=tr.end_ms_inclusive,
                                include_media=include_media,
                                media_types=media_types,
                                title_hint=title_hint,
                                limit=limit_per_chat,
                                progress_cb=_on_progress,
                            )
                            if refresh:
                                owner = pkg.account.external_uid
                                after = self.qq.snapshot_status()
                                if (Subject("qq", owner, owner).key != refresh.account_key
                                        or after.get("snapshot_at_ms") != refresh.snapshot_ms
                                        or after["snapshot_state"] not in ("current", "stale")
                                        or pkg.conversation.external_chat_id != ext_id
                                        or pkg.conversation.chat_type != ctype):
                                    raise ValueError("QQ 账号、会话或数据版本已变化，已停止写入。")
                                if after["snapshot_state"] == "stale":
                                    with self._lock:
                                        task_state["qq_snapshot_advanced"] = True
                        else:
                            raise ValueError(f"Unsupported platform: {plat}")

                        res = ingest_package(
                            conn,
                            pkg,
                            media_root=self.media_root,
                            userdict_path=self.userdict_path,
                            advance_watermark=True,
                            scanned_window_start_ms=pkg.window_start_ms,
                            scanned_window_end_ms=pkg.window_end_ms,
                            progress_cb=_on_progress,
                        )
                        if plat == "qq":
                            qq_targets.append({"external_chat_id": ext_id, "chat_type": ctype, "title": title_hint})
                        latest_ms = max((m.timestamp_ms for m in pkg.messages if m.timestamp_ms), default=None)
                        base_inserted += int(res.get("inserted_count") or 0)
                        base_matched += int(res.get("matched_existing_count") or 0)
                        base_media_ready += int(res.get("media_ready") or 0)
                        with self._lock:
                            task_state["inserted_messages"] = base_inserted
                            task_state["changed_messages"] += int(res.get("changed_existing_count") or 0)
                            task_state["matched_messages"] = base_matched
                            task_state["media_ready"] = base_media_ready
                            task_state["media_missing"] += int(res.get("media_missing") or 0)
                            cid = res.get("conversation_id")
                            if cid is not None and int(cid) not in task_state["conversation_ids"]:
                                task_state["conversation_ids"].append(int(cid))
                            task_state["batches"].append(
                                {
                                    "batch_id": res.get("batch_id"),
                                    "conversation_id": cid,
                                    "platform": plat,
                                    "title": title_hint,
                                    "total_records": res.get("total_records", 0),
                                    "inserted_count": res.get("inserted_count", 0),
                                    "matched_existing_count": res.get("matched_existing_count", 0),
                                    "changed_existing_count": res.get("changed_existing_count", 0),
                                    "last_message_ms": latest_ms,
                                    "media_ready": res.get("media_ready", 0),
                                    "media_missing": res.get("media_missing", 0),
                                }
                            )
                    except Exception as exc:
                        with self._lock:
                            task_state["errors"].append(
                                {"platform": plat, "external_chat_id": ext_id, "title": title_hint, "error": str(exc)}
                            )
                    finally:
                        if stage_dir and stage_dir.exists():
                            shutil.rmtree(stage_dir, ignore_errors=True)
                        with self._lock:
                            task_state["completed_targets"] += 1
                            done_pct = int(round((task_state["completed_targets"] / total_targets) * 100.0))
                            task_state["progress_pct"] = max(int(task_state.get("progress_pct") or 0), min(99, done_pct))

                if create_schedule:
                    if wx_targets:
                        job = create_sync_job(
                            conn,
                            {
                                "name": f"微信直连定时归档 ({len(wx_targets)}会话)",
                                "job_type": "wechat_direct",
                                "interval_minutes": max(5, int(interval_minutes or 30)),
                                "overlap_minutes": 60,
                                "whitelist": wx_targets,
                                "config": {
                                    "include_media": include_media,
                                    "media_types": media_types or ["image", "video", "voice", "file"],
                                },
                            },
                        )
                        with self._lock:
                            task_state["created_job_ids"].append(int(job["id"]))
                    if qq_targets:
                        job = create_sync_job(
                            conn,
                            {
                                "name": f"QQ直连定时归档 ({len(qq_targets)}会话)",
                                "job_type": "qq_direct",
                                "interval_minutes": max(5, int(interval_minutes or 30)),
                                "overlap_minutes": 60,
                                "whitelist": qq_targets,
                                "config": {
                                    "include_media": include_media,
                                    "media_types": media_types or ["image", "video", "voice", "file"],
                                },
                            },
                        )
                        with self._lock:
                            task_state["created_job_ids"].append(int(job["id"]))

                with self._lock:
                    if task_state["errors"] and not task_state["batches"]:
                        task_state["status"] = "failed"
                    elif task_state["errors"]:
                        task_state["status"] = "partial"
                    else:
                        task_state["status"] = "completed"
                    task_state["current_target"] = ""
                    task_state["stage"] = "done"
                    task_state["stage_detail"] = ""
                    task_state["progress_pct"] = 100
                    task_state["finished_at_ms"] = int(time.time() * 1000)
            finally:
                conn.close()

        if sync_mode:
            _worker()
            return self.get_task(task_id) or task_state

        t = threading.Thread(target=_worker, name=f"archive-task-{task_id}", daemon=True)
        t.start()
        return self.get_task(task_id) or task_state

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            t = self._tasks.get(task_id)
            return dict(t) if t is not None else None

    def backfill_contacts(
        self,
        conn: sqlite3.Connection,
        platform: str | None = None,
    ) -> dict[str, Any]:
        """Backfill already-archived conversation remarks/nicknames using stable IDs."""
        res: dict[str, Any] = {"updated_conversations": 0, "updated_members": 0, "platforms": []}
        targets = [platform] if platform in ("wechat", "qq") else ["wechat", "qq"]
        if "wechat" in targets:
            try:
                status = self.wechat.detect_status()
                if status.get("connected"):
                    profs = self.wechat.get_contact_profiles()
                    acc_uid = str(
                        (getattr(self.wechat._db, "wxid", None) if self.wechat._db is not None else None)
                        or status.get("wxid")
                        or ""
                    ).strip()
                    if acc_uid:
                        r = backfill_conversation_contacts(conn, "wechat", profs, account_external_uid=acc_uid)
                        res["updated_conversations"] += r["updated_conversations"]
                        res["updated_members"] += r["updated_members"]
                        res["platforms"].append("wechat")
            except Exception:
                pass
        if "qq" in targets:
            try:
                status = self.qq.detect_status()
                if status.get("connected"):
                    profs = self.qq.get_contact_profiles()
                    acc_uid = str(self.qq._last_info.get("self_uin") or status.get("self_uin") or "").strip()
                    if not acc_uid:
                        try:
                            acc_uid = str(self.qq._active_cache_dir()[1] or "").strip()
                        except Exception:
                            acc_uid = ""
                    if acc_uid:
                        r = backfill_conversation_contacts(conn, "qq", profs, account_external_uid=acc_uid)
                        res["updated_conversations"] += r["updated_conversations"]
                        res["updated_members"] += r["updated_members"]
                        res["platforms"].append("qq")
            except Exception:
                pass
        return res

    def recover_media(
        self,
        conn: sqlite3.Connection,
        *,
        conversation_id: int | None = None,
        batch_id: int | None = None,
        nt_data_dir_override: Path | None = None,
    ) -> dict[str, Any]:
        """Refresh QQ local media index and retry incomplete/uncached attachments with slot backfill."""
        idx = self.qq.refresh_media_index(nt_data_dir=nt_data_dir_override)
        index_refreshed = idx is not None

        def _resolver(asset_row: Any) -> tuple[Path | None, str | None]:
            asset_id = int(asset_row["id"])
            src_str = str(asset_row["source_url_or_path"] or "")
            if not src_str.startswith("qq://"):
                if src_str.startswith("wechat://"):
                    return None, str(asset_row["last_error"] or "WECHAT_LOCAL_MEDIA_MISSING")
                return None, str(asset_row["last_error"] or "MEDIA_SOURCE_MISSING")

            hint: dict[str, Any] = {}
            linked = conn.execute(
                """
                SELECT mm.resource_index, m.raw_payload_json
                FROM message_media mm
                JOIN messages m ON m.id = mm.message_id
                WHERE mm.media_asset_id = ?
                LIMIT 1
                """,
                (asset_id,),
            ).fetchone()
            if linked is not None:
                try:
                    raw = json.loads(linked["raw_payload_json"] or "{}")
                    hints = raw.get("media_hints") or []
                    r_idx = int(linked["resource_index"] or 0)
                    if 0 <= r_idx < len(hints) and isinstance(hints[r_idx], dict):
                        hint = dict(hints[r_idx])
                except Exception:
                    hint = {}
            if not hint:
                # Fallback parse from qq://<uin>/<msg_id>/<res_idx>/<md5_or_name>
                parts = src_str.split("/", 5)
                if len(parts) >= 6:
                    tail = parts[5]
                    if len(tail) == 32 and all(ch in "0123456789abcdefABCDEF" for ch in tail):
                        hint["md5_hex"] = tail.lower()
                    elif tail and tail != "missing":
                        hint["filename"] = tail
            return self.qq.resolve_media_hint(
                hint,
                force_refresh_index=False,
                nt_data_dir_override=nt_data_dir_override,
            )

        out = recover_incomplete_media(
            conn,
            media_root=self.media_root,
            batch_id=batch_id,
            conversation_id=conversation_id,
            resolver=_resolver,
        )
        out["index_refreshed"] = index_refreshed
        out["conversation_id"] = conversation_id
        reasons_txt = ", ".join(f"{k}:{v}" for k, v in sorted((out.get("failure_reasons") or {}).items()))
        out["summary_message"] = (
            f"刷新索引后恢复 {out.get('recovered_assets', 0)} 个附件，"
            f"仍无法匹配 {out.get('still_missing_assets', 0)} 个"
            + (f"（原因: {reasons_txt}）" if reasons_txt else "")
        )
        return out
