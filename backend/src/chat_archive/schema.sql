PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    external_uid TEXT NOT NULL,
    nickname TEXT NOT NULL DEFAULT '',
    avatar_path TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(platform, external_uid)
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    external_chat_id TEXT NOT NULL,
    chat_type TEXT NOT NULL CHECK (chat_type IN ('private', 'group')),
    title TEXT NOT NULL,
    contact_remark TEXT NOT NULL DEFAULT '',
    contact_nickname TEXT NOT NULL DEFAULT '',
    peer_uin TEXT NOT NULL DEFAULT '',
    title_source TEXT NOT NULL DEFAULT '',
    member_count INTEGER NOT NULL DEFAULT 0,
    coverage_start_ms INTEGER,
    coverage_end_ms INTEGER,
    last_success_sync_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(account_id, platform, external_chat_id)
);

CREATE TABLE IF NOT EXISTS conversation_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    external_uid TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    remark_name TEXT,
    role TEXT NOT NULL DEFAULT 'member',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(conversation_id, platform, external_uid)
);

CREATE TABLE IF NOT EXISTS import_batches (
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
);

CREATE INDEX IF NOT EXISTS idx_import_batches_sha ON import_batches(package_sha256, status);
CREATE INDEX IF NOT EXISTS idx_import_batches_text_media ON import_batches(text_status, media_status);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    external_msg_id TEXT,
    id_stability TEXT NOT NULL CHECK (id_stability IN ('stable', 'derived', 'fallback')),
    source_batch_id INTEGER NOT NULL REFERENCES import_batches(id),
    source_package_sha256 TEXT NOT NULL,
    source_record_index INTEGER NOT NULL,
    sender_uid TEXT NOT NULL,
    sender_name_snapshot TEXT NOT NULL DEFAULT '',
    timestamp_ms INTEGER NOT NULL,
    msg_type TEXT NOT NULL CHECK (msg_type IN (
        'text', 'image', 'video', 'voice', 'sticker', 'file', 'system', 'link', 'forward', 'other'
    )),
    content_text TEXT NOT NULL DEFAULT '',
    reply_to_external_id TEXT,
    mentions_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'recalled', 'edited')),
    content_hash TEXT NOT NULL,
    raw_payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_stable_id
    ON messages(account_id, conversation_id, external_msg_id)
    WHERE external_msg_id IS NOT NULL AND id_stability IN ('stable', 'derived');

CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_fallback_id
    ON messages(source_package_sha256, source_record_index)
    WHERE id_stability = 'fallback';

-- Personal bookmarks belong to this archive and never copy message text.
CREATE TABLE IF NOT EXISTS message_bookmarks (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_messages_conv_ts ON messages(conversation_id, timestamp_ms, id);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(conversation_id, sender_uid);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    message_id UNINDEXED,
    conversation_id UNINDEXED,
    segmented_text,
    tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS message_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES import_batches(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('recalled', 'edited')),
    event_timestamp_ms INTEGER NOT NULL,
    operator_uid TEXT,
    before_content TEXT,
    after_content TEXT,
    raw_event_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS media_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT UNIQUE,
    source_url_or_path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    local_path TEXT,
    download_status TEXT NOT NULL DEFAULT 'pending' CHECK (download_status IN ('pending', 'ready', 'failed', 'skipped_by_policy')),
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_media_assets_source ON media_assets(source_url_or_path);
CREATE INDEX IF NOT EXISTS idx_media_assets_status ON media_assets(download_status);

CREATE TABLE IF NOT EXISTS message_media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    media_asset_id INTEGER NOT NULL REFERENCES media_assets(id) ON DELETE CASCADE,
    resource_index INTEGER NOT NULL DEFAULT 0,
    UNIQUE(message_id, media_asset_id, resource_index)
);

CREATE TABLE IF NOT EXISTS batch_media_refs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    resource_index INTEGER NOT NULL DEFAULT 0,
    UNIQUE(batch_id, message_id, resource_index)
);

CREATE INDEX IF NOT EXISTS idx_batch_media_refs_batch ON batch_media_refs(batch_id);

CREATE TABLE IF NOT EXISTS sync_cursors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    adapter_name TEXT NOT NULL,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    cursor_lower_bound_ms INTEGER,
    cursor_upper_bound_ms INTEGER,
    last_scanned_window_start_ms INTEGER,
    last_scanned_window_end_ms INTEGER,
    cursor_external_msg_id TEXT,
    last_batch_id INTEGER REFERENCES import_batches(id) ON DELETE SET NULL,
    last_attempt_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    sync_status TEXT NOT NULL DEFAULT 'idle' CHECK (sync_status IN ('idle', 'ok', 'degraded', 'failed', 'auth_expired')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(account_id, adapter_name, conversation_id)
);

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
);

CREATE INDEX IF NOT EXISTS idx_sync_windows_conv ON sync_windows(conversation_id, window_start_ms, window_end_ms);

CREATE TABLE IF NOT EXISTS persons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    display_name TEXT NOT NULL,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS person_identities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('wechat', 'qq')),
    external_uid TEXT NOT NULL,
    UNIQUE(platform, external_uid)
);

CREATE TABLE IF NOT EXISTS sync_jobs (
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
);

CREATE TABLE IF NOT EXISTS sync_job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES sync_jobs(id) ON DELETE CASCADE,
    trigger_mode TEXT NOT NULL CHECK (trigger_mode IN ('scheduled', 'manual', 'startup_recovery')),
    status TEXT NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'failed', 'auth_expired', 'interrupted')),
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at TEXT,
    targets_total INTEGER NOT NULL DEFAULT 0,
    targets_succeeded INTEGER NOT NULL DEFAULT 0,
    targets_failed INTEGER NOT NULL DEFAULT 0,
    inserted_messages INTEGER NOT NULL DEFAULT 0,
    matched_messages INTEGER NOT NULL DEFAULT 0,
    media_recovered INTEGER NOT NULL DEFAULT 0,
    exports_generated INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_sync_job_runs_job_started
    ON sync_job_runs(job_id, started_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
