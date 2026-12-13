"""Local FastAPI server bound strictly to 127.0.0.1 with Bearer Token auth."""

from __future__ import annotations

from contextlib import asynccontextmanager
import datetime
import os
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from chat_archive import __version__
from chat_archive.contacts import repair_cached_qq_titles
from chat_archive.star_map import interaction_records
from chat_archive.avatars import AvatarService, archived_subject

from chat_archive.adapters.qce_api import (
    DEFAULT_QCE_BASE_URL,
    QceApiClient,
    QceAuthError,
    QceError,
)
from chat_archive.ai_engine import (
    AiDisabledError,
    AiProviderError,
    CloudConfirmationRequiredError,
    check_local_ai_health,
    execute_ai_task,
    get_public_ai_config,
    preview_ai_task,
    save_ai_config,
)
from chat_archive.backup import RestoreRollbackError, create_backup, restore_backup, verify_backup
from chat_archive.collectors.manager import CollectorManager
from chat_archive.collectors.qq_collector import QQCollectorError
from chat_archive.collectors.wechat_collector import WeChatCollectorError
from chat_archive.db import (
    CURRENT_SCHEMA_VERSION,
    DEFAULT_PROJECT_ROOT,
    connect_db,
    init_db,
    resolve_runtime_paths,
)
from chat_archive.export_formats import export_conversation
from chat_archive.identity import (
    PersonNotFoundError,
    add_identity_to_person,
    generate_person_cross_platform_report,
    list_identity_candidates,
    list_persons,
    merge_person_identities,
    remove_identity_from_person,
    unmerge_person,
)
from chat_archive.ingest import ingest_path
from chat_archive.media import recover_incomplete_media
from chat_archive.reports import (
    ConversationNotFoundError,
    generate_conversation_report,
    generate_personal_report,
    word_usage,
)
from chat_archive.scheduler import (
    BackgroundScheduler,
    create_sync_job,
    delete_sync_job,
    get_all_settings,
    get_sync_job,
    list_sync_job_runs,
    list_sync_jobs,
    recover_interrupted_state,
    set_setting,
    set_sync_job_paused,
    update_sync_job,
)
from chat_archive.search import (
    get_batch_detail,
    get_conversation_messages,
    get_message_context,
    list_batches,
    list_bookmarks,
    list_conversation_senders,
    list_conversations,
    search_messages,
)
from chat_archive.sync_health import get_conversation_sync_health
from chat_archive.sync_weflow import consume_weflow_export_dir
from chat_archive.time_range import resolve_time_range
from chat_archive.word_variants import (
    add_custom_variant_merge,
    load_variant_rules,
    split_variant_from_group,
    suggest_variants_with_ai,
)

DEFAULT_TOKEN_PATH = DEFAULT_PROJECT_ROOT / "data" / "token.txt"


def load_or_create_token(token_path: Path | None = None) -> str:
    env_tok = os.environ.get("CHAT_ARCHIVE_TOKEN")
    if env_tok:
        return env_tok.strip()
    path = token_path or Path(os.environ.get("CHAT_ARCHIVE_TOKEN_PATH", str(DEFAULT_TOKEN_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    tok = secrets.token_urlsafe(32)
    path.write_text(tok, encoding="utf-8")
    return tok


class WordRequest(BaseModel):
    word: str = Field(min_length=1, max_length=512)
    platform: str = Field(default="", pattern="^(|wechat|qq)$")
    conversation_ids: list[int] | None = None
    scope: str = Field(default="all", pattern="^(all|self)$")
    year: int | None = None
    start_date: str | None = None
    end_date: str | None = None
    offset: int = Field(default=0, ge=0)
    sender_uid: str | None = None
    account_id: int | None = None
    merge_variants: bool = False
    variant: str | None = None


class WordVariantMergeRequest(BaseModel):
    canonical: str = Field(min_length=1, max_length=128)
    variants: list[str] = Field(min_length=1)


class WordVariantSplitRequest(BaseModel):
    variant: str = Field(min_length=1, max_length=128)


class WordVariantAiSuggestRequest(BaseModel):
    words: list[str] = Field(min_length=2)
    confirm_token: str | None = None


class WordVariantApplyRequest(BaseModel):
    groups: list[WordVariantMergeRequest] = Field(min_length=1)


class InteractionRequest(BaseModel):
    source: str = Field(min_length=1, max_length=256)
    target: str = Field(min_length=1, max_length=256)
    month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    include_turns: bool = False
    offset: int = Field(default=0, ge=0)
    year: int | None = None
    start_date: str | None = None
    end_date: str | None = None


class AvatarRequest(BaseModel):
    conversation_id: int | None = Field(default=None, gt=0)
    sender_uid: str | None = Field(default=None, max_length=256)
    session_key: str | None = Field(default=None, max_length=64)


class ImportRequest(BaseModel):
    path: str


class ExportRequest(BaseModel):
    output_dir: str | None = None
    format: str = "html"
    year: int | None = None
    start_date: str | None = None
    end_date: str | None = None


class WeFlowSyncRequest(BaseModel):
    watch_dir: str
    allowed_chat_ids: list[str] | None = None


class SchedulerToggleRequest(BaseModel):
    enabled: bool


class JobPauseRequest(BaseModel):
    paused: bool


class SyncJobCreateRequest(BaseModel):
    name: str
    job_type: str
    enabled: bool = True
    paused: bool = False
    interval_minutes: int = 30
    overlap_minutes: int = 30
    watch_dir: str | None = None
    qce_base_url: str | None = None
    whitelist: list[dict[str, Any]] = Field(default_factory=list)
    auto_export_enabled: bool = False
    auto_export_dir: str | None = None
    auto_export_formats: list[str] = Field(default_factory=lambda: ["html"])
    config: dict[str, Any] = Field(default_factory=dict)


class SyncJobUpdateRequest(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    paused: bool | None = None
    interval_minutes: int | None = None
    overlap_minutes: int | None = None
    watch_dir: str | None = None
    qce_base_url: str | None = None
    whitelist: list[dict[str, Any]] | None = None
    auto_export_enabled: bool | None = None
    auto_export_dir: str | None = None
    auto_export_formats: list[str] | None = None
    config: dict[str, Any] | None = None


class SettingsUpdateRequest(BaseModel):
    settings: dict[str, Any]


class BackupCreateRequest(BaseModel):
    output_dir: str | None = None


class BackupVerifyRequest(BaseModel):
    backup_dir: str


class BackupRestoreRequest(BaseModel):
    backup_dir: str
    target_data_dir: str
    overwrite: bool = False


class MergePersonRequest(BaseModel):
    display_name: str
    identities: list[dict[str, str]]
    notes: str = ""


class AddIdentityRequest(BaseModel):
    platform: str
    external_uid: str


class AiConfigUpdateRequest(BaseModel):
    enabled: bool | None = None
    provider_mode: str | None = None
    local_base_url: str | None = None
    local_model: str | None = None
    cloud_base_url: str | None = None
    cloud_model: str | None = None
    cloud_api_key: str | None = None
    clear_cloud_api_key: bool = False
    temperature: float | None = None
    max_context_messages: int | None = None
    timeout_sec: float | None = None


class AiTaskRequest(BaseModel):
    task_type: str
    params: dict[str, Any] = Field(default_factory=dict)
    confirm_token: str | None = None
    user_confirmed: bool = False


class CollectorConnectRequest(BaseModel):
    force_refresh: bool = False
    archive_after_refresh: bool = False


class CollectorArchiveNowRequest(BaseModel):
    targets: list[dict[str, Any]]
    qq_refresh_id: str | None = None
    qq_account_key: str | None = None
    year: int | None = None
    start_date: str | None = None
    end_date: str | None = None
    include_media: bool = True
    media_types: list[str] | None = None
    create_schedule: bool = False
    interval_minutes: int = 30
    limit_per_chat: int | None = None
    sync_mode: bool = False


def create_app(
    db_path: Path | str | None = None,
    media_root: Path | str | None = None,
    token_path: Path | None = None,
    enable_scheduler: bool = False,
    default_export_root: Path | str | None = None,
    data_dir: Path | str | None = None,
    static_dir: Path | str | None = None,
    backup_root: Path | str | None = None,
    shutdown_callback: Callable[[], None] | None = None,
) -> FastAPI:
    paths = resolve_runtime_paths(
        data_dir=data_dir,
        db_path=db_path,
        media_root=media_root,
        token_path=token_path,
        export_root=default_export_root,
        backup_root=backup_root,
    )
    resolved_data = paths["data_dir"]
    resolved_db = paths["db_path"]
    resolved_media = paths["media_root"]
    resolved_exports = paths["export_root"]
    resolved_backups = paths["backup_root"]
    resolved_userdict = paths["userdict_path"]
    expected_token = load_or_create_token(paths["token_path"])

    conn0 = connect_db(resolved_db)
    try:
        init_db(conn0)
        repair_cached_qq_titles(conn0, resolved_data)
    finally:
        conn0.close()

    avatars = AvatarService(resolved_data)
    scheduler = BackgroundScheduler(
        db_path=resolved_db,
        media_root=resolved_media,
        default_export_root=resolved_exports,
        data_dir=resolved_data,
    )
    collector_manager = CollectorManager(
        data_dir=resolved_data,
        db_path=resolved_db,
        media_root=resolved_media,
        userdict_path=resolved_userdict,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_scheduler:
            scheduler.start()
        try:
            yield
        finally:
            if enable_scheduler:
                scheduler.stop()

    app = FastAPI(title="Chat Archive Local API", version=__version__, lifespan=lifespan)
    app.state.scheduler = scheduler
    app.state.collector_manager = collector_manager
    app.state.runtime_paths = paths

    def require_token(authorization: str | None = Header(default=None)) -> str:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing Bearer token")
        provided = authorization[len("Bearer "):].strip()
        if not secrets.compare_digest(provided, expected_token):
            raise HTTPException(status_code=401, detail="Invalid Bearer token")
        return provided

    def get_conn():
        conn = connect_db(resolved_db)
        try:
            yield conn
        finally:
            conn.close()

    router = APIRouter()

    @router.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.post("/avatars/resolve")
    def api_avatar(req: AvatarRequest, _: str = Depends(require_token), conn=Depends(get_conn)):
        if req.conversation_id is not None:
            who = archived_subject(conn, req.conversation_id, req.sender_uid)
        else:
            who = avatars.session_subject(req.session_key or "")
        if who is None:
            return {"image": None}
        row = conn.execute("SELECT value_json FROM app_settings WHERE key='avatar_network'").fetchone()
        enabled = not row or row[0] == "true"
        return {"image": avatars.resolve(who, online=enabled)}

    @router.get("/system/info")
    def api_system_info(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        counts = {
            "conversations": int(conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]),
            "messages": int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]),
            "media_assets": int(conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]),
            "sync_jobs": int(conn.execute("SELECT COUNT(*) FROM sync_jobs").fetchone()[0]),
        }
        latest = None
        try:
            last_manifest = max((p.stat().st_mtime for p in resolved_backups.glob("backup-*/backup-manifest.json")), default=None)
            if last_manifest is not None:
                latest = datetime.datetime.fromtimestamp(last_manifest, datetime.timezone.utc).isoformat()
        except OSError:
            pass
        return {
            "version": __version__,
            "schema_version": CURRENT_SCHEMA_VERSION,
            "default_backup_modified_at": latest,
            "database_bytes": conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0],
            "media_bytes": conn.execute("SELECT COALESCE(SUM(file_size),0) FROM media_assets WHERE download_status='ready'").fetchone()[0],
            "data_dir": str(resolved_data),
            "db_path": str(resolved_db),
            "media_root": str(resolved_media),
            "export_root": str(resolved_exports),
            "backup_root": str(resolved_backups),
            "counts": counts,
        }

    @router.post("/system/shutdown")
    def api_system_shutdown(_: str = Depends(require_token)) -> dict[str, Any]:
        if shutdown_callback is not None:
            shutdown_callback()
            return {"shutting_down": True}
        return {"shutting_down": False}

    @router.get("/conversations")
    def api_conversations(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return {"items": list_conversations(conn)}

    @router.get("/conversations/{conversation_id}/senders")
    def api_conversation_senders(
        conversation_id: int,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        return {"items": list_conversation_senders(conn, conversation_id)}

    @router.get("/conversations/{conversation_id}/messages")
    def api_conversation_messages(
        conversation_id: int,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        order: str = Query(default="asc"),
        q: str | None = Query(default=None),
        year: int | None = Query(default=None),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        date: str | None = Query(default=None),
        weekday: int | None = Query(default=None, ge=0, le=6),
        hour: int | None = Query(default=None, ge=0, le=23),
        window_start_ms: int | None = Query(default=None),
        window_end_ms: int | None = Query(default=None),
        sender_uid: str | None = Query(default=None),
        msg_type: str | None = Query(default=None),
        has_media: bool | None = Query(default=None),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return get_conversation_messages(
                conn,
                conversation_id,
                limit=limit,
                offset=offset,
                order=order,
                query=q,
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
                userdict_path=resolved_userdict,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/collectors/status")
    def api_collectors_status(_: str = Depends(require_token)) -> dict[str, Any]:
        return collector_manager.status()

    @router.post("/collectors/wechat/connect")
    def api_collectors_wechat_connect(
        req: CollectorConnectRequest | None = None,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            info = collector_manager.wechat.connect(force_refresh=bool(req and req.force_refresh))
            owner = str(getattr(getattr(collector_manager.wechat, "_db", None), "wxid", "") or "")
            if owner:
                cdb = collector_manager.wechat.active_contact_db(owner)
                if cdb is not None:
                    avatars.register_wechat_contact_db(owner, cdb)
            info["backfill"] = collector_manager.backfill_contacts(conn, platform="wechat")
            return info
        except WeChatCollectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @router.get("/collectors/wechat/sessions")
    def api_collectors_wechat_sessions(
        q: str = Query(default=""),
        chat_type: str = Query(default="all"),
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        try:
            wechat = collector_manager.wechat
            items = wechat.list_sessions(query=q, chat_type=chat_type)
            owner = str(getattr(getattr(wechat, "_db", None), "wxid", "") or "")
            if owner:
                cdb = wechat.active_contact_db(owner)
                if cdb is not None:
                    avatars.register_wechat_contact_db(owner, cdb)
            return avatars.catalog("wechat", owner, items)
        except WeChatCollectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @router.post("/collectors/qq/connect")
    def api_collectors_qq_connect(
        req: CollectorConnectRequest | None = None,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            started_ms = int(time.time() * 1000)
            info = collector_manager.qq.connect(force_refresh=bool(req and req.force_refresh))
            info["backfill"] = collector_manager.backfill_contacts(conn, platform="qq")
            if req and req.archive_after_refresh:
                try:
                    info = {**info, "qq_refresh_id": collector_manager.confirm_qq_refresh(info, started_ms)}
                except ValueError as exc:
                    raise QQCollectorError(str(exc)) from exc
            return info
        except QQCollectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @router.post("/collectors/backfill-contacts")
    def api_collectors_backfill_contacts(
        platform: str | None = Query(default=None),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        return collector_manager.backfill_contacts(conn, platform=platform)

    @router.get("/collectors/qq/sessions")
    def api_collectors_qq_sessions(
        q: str = Query(default=""),
        chat_type: str = Query(default="all"),
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        try:
            qq = collector_manager.qq
            folder, owner, _ = qq._active_cache_dir()
            items = qq.list_sessions(query=q, chat_type=chat_type, cache_dir=folder, self_uin=owner)
            return {**avatars.catalog("qq", owner, items), **qq.snapshot_status()}
        except QQCollectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @router.post("/collectors/archive-now")
    def api_collectors_archive_now(
        req: CollectorArchiveNowRequest,
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        try:
            return collector_manager.start_archive_task(
                req.targets,
                year=req.year,
                start_date=req.start_date,
                end_date=req.end_date,
                include_media=req.include_media,
                media_types=req.media_types,
                create_schedule=req.create_schedule,
                interval_minutes=req.interval_minutes,
                limit_per_chat=req.limit_per_chat,
                sync_mode=req.sync_mode,
                qq_refresh_id=req.qq_refresh_id,
                qq_account_key=req.qq_account_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/collectors/tasks/{task_id}")
    def api_collectors_task_status(
        task_id: str,
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        t = collector_manager.get_task(task_id)
        if t is None:
            raise HTTPException(status_code=404, detail=f"Archive task {task_id} not found")
        return t

    @router.get("/bookmarks")
    def api_bookmarks(_: str = Depends(require_token), conn=Depends(get_conn)):
        return {"items": list_bookmarks(conn)}

    @router.post("/bookmarks/{message_id}")
    def api_bookmark(message_id: int, _: str = Depends(require_token), conn=Depends(get_conn)):
        with conn:
            conn.execute("INSERT OR IGNORE INTO message_bookmarks(message_id) SELECT id FROM messages WHERE id=?", (message_id,))
            if not conn.execute("SELECT 1 FROM message_bookmarks WHERE message_id=?", (message_id,)).fetchone():
                raise HTTPException(status_code=404, detail="找不到这条消息")
        return {"saved": True}

    @router.delete("/bookmarks/{message_id}")
    def api_remove_bookmark(message_id: int, _: str = Depends(require_token), conn=Depends(get_conn)):
        with conn:
            conn.execute("DELETE FROM message_bookmarks WHERE message_id=?", (message_id,))
        return {"saved": False}

    @router.get("/messages/{message_id}/position")
    def api_message_position(message_id: int, _: str = Depends(require_token), conn=Depends(get_conn)):
        # Match the ascending unfiltered timeline, including unknown timestamps.
        row = conn.execute("""
            SELECT t.conversation_id, (SELECT COUNT(*) FROM messages m
                WHERE m.conversation_id=t.conversation_id
                  AND (m.timestamp_ms,m.id)<(t.timestamp_ms,t.id)) AS position
            FROM messages t WHERE t.id=?
        """, (message_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="找不到原消息")
        return dict(row)

    @router.get("/batches")
    def api_batches(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return {"items": list_batches(conn)}

    @router.get("/batches/{batch_id}")
    def api_batch_detail(
        batch_id: int,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        detail = get_batch_detail(conn, batch_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        return detail

    @router.get("/search")
    def api_search(
        order: str = Query(default="desc", pattern="^(asc|desc)$"),
        q: str = Query(default=""),
        platform: str | None = Query(default=None),
        scope: str = Query(default="all", pattern="^(self|all)$"),
        conversation_ids: list[int] | None = Query(default=None),
        conversation_id: int | None = Query(default=None),
        person_id: int | None = Query(default=None),
        year: int | None = Query(default=None),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        date: str | None = Query(default=None),
        weekday: int | None = Query(default=None, ge=0, le=6),
        hour: int | None = Query(default=None, ge=0, le=23),
        window_start_ms: int | None = Query(default=None),
        window_end_ms: int | None = Query(default=None),
        sender_uid: str | None = Query(default=None),
        msg_type: str | None = Query(default=None),
        has_media: bool | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return search_messages(
                conn,
                q,
                order=order,
                platform=platform,
                scope=scope,
                conversation_ids=conversation_ids,
                conversation_id=conversation_id,
                person_id=person_id,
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
                limit=limit,
                offset=offset,
                userdict_path=resolved_userdict,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/reports/personal")
    def api_personal_report(
        platform: str | None = Query(default=None),
        scope: str = Query(default="all", pattern="^(self|all)$"),
        conversation_ids: list[int] | None = Query(default=None),
        window_minutes: int = Query(default=10, ge=1, le=120),
        year: int | None = Query(default=None),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        merge_variants: bool = Query(default=False),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return generate_personal_report(
                conn,
                platform=platform,
                scope=scope,
                conversation_ids=conversation_ids,
                highlight_window_minutes=window_minutes,
                userdict_path=resolved_userdict,
                year=year,
                start_date=start_date,
                end_date=end_date,
                merge_variants=merge_variants,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/reports/word-variants")
    def api_word_variants_get(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        cfg = get_public_ai_config(conn)
        ai_ready = bool(cfg.get("enabled")) and (
            bool(cfg.get("cloud_base_url") and cfg.get("cloud_model"))
            if cfg.get("provider_mode") == "cloud"
            else bool(cfg.get("local_base_url") and cfg.get("local_model"))
        )
        return {
            "rules": load_variant_rules(conn),
            "ai_available": ai_ready,
            "ai_provider_mode": cfg.get("provider_mode", "local"),
        }

    @router.post("/reports/word-variants/merge")
    def api_word_variants_merge(
        req: WordVariantMergeRequest, _: str = Depends(require_token), conn=Depends(get_conn)
    ) -> dict[str, Any]:
        try:
            rules = add_custom_variant_merge(conn, req.canonical, req.variants)
            return {"ok": True, "rules": rules}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/reports/word-variants/split")
    def api_word_variants_split(
        req: WordVariantSplitRequest, _: str = Depends(require_token), conn=Depends(get_conn)
    ) -> dict[str, Any]:
        try:
            rules = split_variant_from_group(conn, req.variant)
            return {"ok": True, "rules": rules}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/reports/word-variants/apply")
    def api_word_variants_apply(
        req: WordVariantApplyRequest, _: str = Depends(require_token), conn=Depends(get_conn)
    ) -> dict[str, Any]:
        try:
            rules = load_variant_rules(conn)
            for grp in req.groups:
                rules = add_custom_variant_merge(conn, grp.canonical, grp.variants)
            return {"ok": True, "rules": rules}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/reports/word-variants/ai-suggest")
    def api_word_variants_ai_suggest(
        req: WordVariantAiSuggestRequest, _: str = Depends(require_token), conn=Depends(get_conn)
    ) -> dict[str, Any]:
        try:
            return suggest_variants_with_ai(conn, req.words, confirm_token=req.confirm_token)
        except AiDisabledError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except CloudConfirmationRequiredError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except AiProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @router.post("/reports/word-usage")
    def api_word_usage(req: WordRequest, _: str = Depends(require_token), conn=Depends(get_conn)):
        try:
            return word_usage(conn, userdict_path=resolved_userdict, **req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/reports/{conversation_id}/interactions")
    def api_interactions(conversation_id: int, req: InteractionRequest,
                         _: str = Depends(require_token), conn=Depends(get_conn)):
        try:
            return interaction_records(conn, conversation_id, **req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/reports/{conversation_id}")
    def api_report(
        conversation_id: int,
        window_minutes: int = Query(default=10, ge=1, le=120),
        year: int | None = Query(default=None),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        merge_variants: bool = Query(default=False),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return generate_conversation_report(
                conn,
                conversation_id,
                include_stars=True,
                highlight_window_minutes=window_minutes,
                userdict_path=resolved_userdict,
                year=year,
                start_date=start_date,
                end_date=end_date,
                merge_variants=merge_variants,
            )
        except ConversationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/import")
    def api_import(
        req: ImportRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            results = ingest_path(conn, req.path, media_root=resolved_media, userdict_path=resolved_userdict)
            return {"batches": results}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/export/{conversation_id}")
    def api_export(
        conversation_id: int,
        req: ExportRequest | None = None,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        year = req.year if req else None
        start_date = req.start_date if req else None
        end_date = req.end_date if req else None
        fmt = (req.format if req and req.format else "html").strip().lower()
        try:
            tr = resolve_time_range(year=year, start_date=start_date, end_date=end_date)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        suffix = "" if fmt == "html" else f"-{fmt}"
        out_dir = (
            Path(req.output_dir)
            if req and req.output_dir
            else resolved_exports / f"conv-{conversation_id}-{tr.slug()}{suffix}"
        )
        try:
            return export_conversation(
                conn,
                conversation_id,
                out_dir,
                fmt=fmt,
                media_root=resolved_media,
                year=year,
                start_date=start_date,
                end_date=end_date,
            )
        except ConversationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/backup/create")
    def api_backup_create(
        req: BackupCreateRequest | None = None,
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        stamp = datetime.datetime.now().strftime("backup-%Y%m%d-%H%M%S")
        out_dir = Path(req.output_dir) if req and req.output_dir else resolved_backups / stamp
        try:
            return create_backup(resolved_db, resolved_media, out_dir, userdict_path=resolved_userdict)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @router.post("/backup/verify")
    def api_backup_verify(
        req: BackupVerifyRequest,
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        return verify_backup(req.backup_dir)

    @router.post("/backup/restore")
    def api_backup_restore(
        req: BackupRestoreRequest,
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        try:
            return restore_backup(req.backup_dir, req.target_data_dir, overwrite=req.overwrite)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except (RestoreRollbackError, PermissionError, RuntimeError) as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @router.get("/conversations/{conversation_id}/sync-health")
    def api_conversation_sync_health(
        conversation_id: int,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return get_conversation_sync_health(conn, conversation_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/sync/weflow-dir")
    def api_sync_weflow_dir(
        req: WeFlowSyncRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return consume_weflow_export_dir(
                conn,
                req.watch_dir,
                media_root=resolved_media,
                allowed_chat_ids=req.allowed_chat_ids,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/media/recover")
    def api_recover_media(
        conversation_id: int | None = Query(default=None),
        batch_id: int | None = Query(default=None),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        return collector_manager.recover_media(
            conn,
            conversation_id=conversation_id,
            batch_id=batch_id,
        )

    @router.get("/scheduler/status")
    def api_scheduler_status(_: str = Depends(require_token)) -> dict[str, Any]:
        return scheduler.status()

    @router.post("/scheduler/toggle")
    def api_scheduler_toggle(
        req: SchedulerToggleRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        set_setting(conn, "scheduler_enabled", bool(req.enabled))
        return scheduler.status()

    @router.post("/scheduler/recover")
    def api_scheduler_recover(
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        return recover_interrupted_state(conn, media_root=resolved_media)

    @router.get("/jobs")
    def api_list_jobs(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return {"items": list_sync_jobs(conn)}

    @router.post("/jobs")
    def api_create_job(
        req: SyncJobCreateRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return create_sync_job(conn, req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.put("/jobs/{job_id}")
    def api_update_job(
        job_id: int,
        req: SyncJobUpdateRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return update_sync_job(conn, job_id, req.model_dump(exclude_unset=True))
        except ValueError as exc:
            code = 404 if "not found" in str(exc).lower() else 400
            raise HTTPException(status_code=code, detail=str(exc))

    @router.delete("/jobs/{job_id}")
    def api_delete_job(
        job_id: int,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        ok = delete_sync_job(conn, job_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Sync job {job_id} not found")
        return {"deleted": True, "id": job_id}

    @router.post("/jobs/{job_id}/pause")
    def api_pause_job(
        job_id: int,
        req: JobPauseRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return set_sync_job_paused(conn, job_id, req.paused)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/jobs/{job_id}/run")
    def api_run_job(
        job_id: int,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        if get_sync_job(conn, job_id) is None:
            raise HTTPException(status_code=404, detail=f"Sync job {job_id} not found")
        return scheduler.run_job_now(job_id, trigger_mode="manual")

    @router.get("/jobs/runs")
    def api_job_runs(
        job_id: int | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        return {"items": list_sync_job_runs(conn, job_id=job_id, limit=limit)}

    @router.get("/qce/targets")
    def api_qce_targets(
        base_url: str | None = Query(default=None),
        _: str = Depends(require_token),
    ) -> dict[str, Any]:
        target_url = (base_url or DEFAULT_QCE_BASE_URL).strip()
        try:
            client = QceApiClient(base_url=target_url, timeout_sec=5.0)
            sys_info = client.system_info()
            napcat = sys_info.get("napcat") or {}
            online = bool(napcat.get("online"))
            friends = client.list_friends()
            groups = client.list_groups()
            return {
                "online": online,
                "auth_expired": False,
                "self_info": napcat.get("selfInfo") or {},
                "friends": friends,
                "groups": groups,
                "error": None,
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except QceAuthError as exc:
            return {
                "online": False,
                "auth_expired": True,
                "self_info": {},
                "friends": [],
                "groups": [],
                "error": str(exc),
            }
        except (QceError, Exception) as exc:
            return {
                "online": False,
                "auth_expired": False,
                "self_info": {},
                "friends": [],
                "groups": [],
                "error": str(exc),
            }

    @router.get("/settings")
    def api_get_settings(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return {"settings": get_all_settings(conn)}

    @router.put("/settings")
    def api_put_settings(
        req: SettingsUpdateRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        for k, v in req.settings.items():
            set_setting(conn, str(k), v)
        return {"settings": get_all_settings(conn)}

    @router.get("/messages/{message_id}/context")
    def api_message_context(
        message_id: int,
        window: int = Query(default=5, ge=1, le=50),
        direction: str = Query(default="both", pattern="^(both|before|after)$"),
        include_media: bool = False,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        ctx = get_message_context(conn, message_id, window=window, direction=direction, include_media=include_media)
        if ctx is None:
            raise HTTPException(status_code=404, detail=f"Message {message_id} not found")
        return ctx

    @router.get("/identities/candidates")
    def api_identity_candidates(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return {"items": list_identity_candidates(conn)}

    @router.get("/persons")
    def api_list_persons(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return {"items": list_persons(conn)}

    @router.post("/persons/merge")
    def api_merge_persons(
        req: MergePersonRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return merge_person_identities(conn, req.display_name, req.identities, notes=req.notes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/persons/{person_id}/identities")
    def api_add_identity(
        person_id: int,
        req: AddIdentityRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return add_identity_to_person(conn, person_id, req.platform, req.external_uid)
        except PersonNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.delete("/persons/{person_id}/identities/{identity_id}")
    def api_remove_identity(
        person_id: int,
        identity_id: int,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return remove_identity_from_person(conn, person_id, identity_id)
        except PersonNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.delete("/persons/{person_id}")
    def api_unmerge_person(
        person_id: int,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        ok = unmerge_person(conn, person_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Person {person_id} not found")
        return {"deleted": True, "person_id": person_id}

    @router.get("/reports/person/{person_id}")
    def api_person_report(
        person_id: int,
        window_minutes: int = Query(default=10, ge=1, le=120),
        year: int | None = Query(default=None),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return generate_person_cross_platform_report(
                conn,
                person_id,
                highlight_window_minutes=window_minutes,
                userdict_path=resolved_userdict,
                year=year,
                start_date=start_date,
                end_date=end_date,
            )
        except PersonNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/ai/config")
    def api_get_ai_config(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return {"config": get_public_ai_config(conn)}

    @router.put("/ai/config")
    def api_put_ai_config(
        req: AiConfigUpdateRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return {"config": save_ai_config(conn, req.model_dump(exclude_unset=True))}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/ai/local-health")
    def api_ai_local_health(_: str = Depends(require_token), conn=Depends(get_conn)) -> dict[str, Any]:
        return check_local_ai_health(conn)

    @router.post("/ai/preview")
    def api_ai_preview(
        req: AiTaskRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return preview_ai_task(conn, task_type=req.task_type, params=req.params)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/ai/execute")
    def api_ai_execute(
        req: AiTaskRequest,
        _: str = Depends(require_token),
        conn=Depends(get_conn),
    ) -> dict[str, Any]:
        try:
            return execute_ai_task(
                conn,
                task_type=req.task_type,
                params=req.params,
                confirm_token=req.confirm_token,
                user_confirmed=req.user_confirmed,
            )
        except AiDisabledError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except CloudConfirmationRequiredError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except AiProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @router.get("/media/{rel_path:path}")
    def api_media(rel_path: str, _: str = Depends(require_token)) -> FileResponse:
        target = (resolved_media / rel_path).resolve()
        root_resolved = resolved_media.resolve()
        if not str(target).startswith(str(root_resolved)) or not target.is_file():
            raise HTTPException(status_code=404, detail="Media file not found")
        return FileResponse(target)

    # Support BOTH direct routes (/conversations) and Vite/desktop proxy prefix (/api/conversations)
    app.include_router(router)
    app.include_router(router, prefix="/api")

    if static_dir is not None:
        s_root = Path(static_dir).resolve()
        index_html = s_root / "index.html"
        if index_html.is_file():
            @app.get("/")
            def serve_index() -> FileResponse:
                return FileResponse(index_html)

            @app.get("/assets/{asset_path:path}")
            def serve_asset(asset_path: str) -> FileResponse:
                target = (s_root / "assets" / asset_path).resolve()
                assets_root = (s_root / "assets").resolve()
                if not str(target).startswith(str(assets_root)) or not target.is_file():
                    raise HTTPException(status_code=404, detail="Asset not found")
                return FileResponse(target)

    return app


def __getattr__(name: str) -> Any:
    if name == "app":
        return create_app()
    raise AttributeError(name)
