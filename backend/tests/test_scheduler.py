"""Milestone 1 tests: unattended scheduler, crash recovery, fault injection, auto-export, and v4 migration."""

from __future__ import annotations

import datetime
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import chat_archive.ingest as ingest_mod
import chat_archive.scheduler as scheduler_mod
from chat_archive.adapters.qce_api import QceAuthError, QceOfflineError
from chat_archive.api import create_app
from chat_archive.db import CURRENT_SCHEMA_VERSION, DEFAULT_PROJECT_ROOT, connect_db, init_db
from chat_archive.scheduler import (
    BackgroundScheduler,
    create_sync_job,
    execute_sync_job,
    list_sync_job_runs,
    list_sync_jobs,
    recover_interrupted_state,
    set_sync_job_paused,
)
from chat_archive.sync_health import get_conversation_sync_health
from test_phase2_pilot import FakeQceClient, _find_main_chatlab_json, _napcat_msg
from test_recovery import LEGACY_5B30577_SCHEMA, _make_synth_weflow_pkg

SAMPLES = DEFAULT_PROJECT_ROOT / "samples"


def test_legacy_5b30577_to_v4_migration_creates_scheduler_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v4.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(LEGACY_5B30577_SCHEMA)
    conn.executescript(
        """
        INSERT INTO accounts (platform, external_uid, nickname) VALUES ('wechat', 'acc1', 'Me');
        INSERT INTO conversations (account_id, platform, external_chat_id, chat_type, title)
        VALUES (1, 'wechat', 'peer_v4', 'private', 'LegacyV4');
        """
    )
    conn.commit()
    conn.close()

    conn2 = connect_db(db_path)
    init_db(conn2)
    tables = {
        r[0]
        for r in conn2.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert {"sync_jobs", "sync_job_runs", "app_settings"}.issubset(tables)
    assert conn2.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == CURRENT_SCHEMA_VERSION
    assert conn2.execute("SELECT COUNT(*) FROM conversations WHERE title = 'LegacyV4'").fetchone()[0] == 1
    conn2.close()


def test_scheduler_api_crud_pause_toggle_and_settings(tmp_path: Path) -> None:
    db_path = tmp_path / "api_sched.db"
    media_root = tmp_path / "media"
    tok_path = tmp_path / "token.txt"
    watch_dir = tmp_path / "watch"
    watch_dir.mkdir()

    app = create_app(db_path=db_path, media_root=media_root, token_path=tok_path)
    client = TestClient(app)
    token = tok_path.read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}"}

    # Unauthenticated must be 401
    assert client.get("/jobs").status_code == 401

    # Toggle scheduler globally
    st = client.get("/scheduler/status", headers=headers).json()
    assert st["scheduler_enabled"] is True
    st2 = client.post("/scheduler/toggle", json={"enabled": False}, headers=headers).json()
    assert st2["scheduler_enabled"] is False

    # Create job via API
    create_res = client.post(
        "/jobs",
        json={
            "name": "WeFlow Watch Pilot",
            "job_type": "weflow_dir",
            "interval_minutes": 15,
            "overlap_minutes": 10,
            "watch_dir": str(watch_dir),
            "config": {"allow_all_chats": True},
        },
        headers=headers,
    )
    assert create_res.status_code == 200
    job = create_res.json()
    jid = job["id"]
    assert job["paused"] is False

    # Pause -> Resume
    assert client.post(f"/jobs/{jid}/pause", json={"paused": True}, headers=headers).json()["paused"] is True
    assert client.post(f"/jobs/{jid}/pause", json={"paused": False}, headers=headers).json()["paused"] is False

    # Run immediately -> check runs list
    run = client.post(f"/jobs/{jid}/run", headers=headers).json()
    assert run["status"] == "ok"
    assert run["trigger_mode"] == "manual"
    runs = client.get(f"/jobs/runs?job_id={jid}", headers=headers).json()["items"]
    assert len(runs) == 1

    # Settings roundtrip
    s_put = client.put("/settings", json={"settings": {"close_to_tray": True}}, headers=headers).json()
    assert s_put["settings"]["close_to_tray"] is True

    # Invalid loopback refusal on QCE URL
    bad_job = client.post(
        "/jobs",
        json={
            "name": "Bad Remote",
            "job_type": "qce_api",
            "qce_base_url": "http://192.168.1.10:40653",
            "whitelist": [{"chat_type": 1, "peer_uid": "u_1"}],
        },
        headers=headers,
    )
    assert bad_job.status_code == 400

    # Delete job
    assert client.delete(f"/jobs/{jid}", headers=headers).json()["deleted"] is True


def test_crash_recovery_resets_running_job_and_recovers_pending_media(tmp_path: Path) -> None:
    db_path = tmp_path / "crash_sched.db"
    media_root = tmp_path / "media"
    watch_dir = tmp_path / "wf_watch"
    pkg_json = _make_synth_weflow_pkg(watch_dir / "pkg1", include_images=True, create_files=True)
    raw = json.loads(pkg_json.read_text(encoding="utf-8"))
    chat_id = next(m["platformId"] for m in raw["members"] if m["platformId"] != raw["meta"]["ownerId"])

    conn = connect_db(db_path)
    init_db(conn)
    job = create_sync_job(
        conn,
        {
            "name": "WF Crash Test",
            "job_type": "weflow_dir",
            "watch_dir": str(watch_dir),
            "whitelist": [{"platform": "wechat", "chat_type": 1, "external_chat_id": chat_id}],
            "interval_minutes": 60,
        },
    )

    # First inject a mid-run process crash (both media copy & end-of-run recovery aborted)
    orig_proc = ingest_mod.process_pending_media
    orig_rec = scheduler_mod.recover_incomplete_media

    def crash_media(*args, **kwargs):
        raise RuntimeError("simulated mid-run crash during media")

    def crash_rec(*args, **kwargs):
        raise RuntimeError("simulated abrupt kill before recovery")

    ingest_mod.process_pending_media = crash_media
    scheduler_mod.recover_incomplete_media = crash_rec
    try:
        r1 = execute_sync_job(conn, job["id"], trigger_mode="scheduled", media_root=media_root)
    finally:
        ingest_mod.process_pending_media = orig_proc
        scheduler_mod.recover_incomplete_media = orig_rec

    assert r1["status"] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM media_assets WHERE download_status = 'pending'").fetchone()[0] == 2

    # Simulate an abrupt process kill during a second run ('running' left in DB + future next_run_at)
    conn.execute(
        "INSERT INTO sync_job_runs (job_id, trigger_mode, status) VALUES (?, 'scheduled', 'running')",
        (job["id"],),
    )
    conn.execute(
        "UPDATE sync_jobs SET last_status = 'running', next_run_at = '2099-01-01T00:00:00.000Z' WHERE id = ?",
        (job["id"],),
    )
    conn.commit()
    conn.close()

    # Restart scheduler -> startup recovery must mark interrupted run, reset job due immediately, and finish media
    sched = BackgroundScheduler(db_path=db_path, media_root=media_root)
    rec = sched.recover_on_startup()
    assert rec["interrupted_runs"] == 1
    assert rec["reset_jobs"] == 1
    assert rec["media_recovery"]["recovered_batches"] >= 1

    conn2 = connect_db(db_path)
    assert conn2.execute("SELECT COUNT(*) FROM media_assets WHERE download_status = 'ready'").fetchone()[0] == 2
    runs = list_sync_job_runs(conn2, job_id=job["id"])
    assert runs[0]["status"] == "interrupted"
    conn2.close()

    # Subsequent tick runs immediately and finishes cleanly without duplicating messages
    tick_runs = sched.tick_once()
    assert len(tick_runs) == 1
    assert tick_runs[0]["status"] == "ok"

    conn3 = connect_db(db_path)
    assert conn3.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
    conn3.close()


def test_qce_job_faults_keep_watermark_safe_and_handle_empty_windows(tmp_path: Path) -> None:
    db_path = tmp_path / "qce_faults.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)

    job = create_sync_job(
        conn,
        {
            "name": "QQ Multi-Fault Pilot",
            "job_type": "qce_api",
            "qce_base_url": "http://127.0.0.1:40653",
            "interval_minutes": 30,
            "overlap_minutes": 10,
            "whitelist": [{"platform": "qq", "chat_type": 1, "peer_uid": "u_peer_q", "title": "PeerQ"}],
        },
    )

    pages_ok = [
        [_napcat_msg("201", 1760000100, "hi 1", sender_uid="u_peer_q")],
        [_napcat_msg("202", 1760000200, "hi 2", sender_uid="u_peer_q")],
    ]
    # 1. Partial pagination fail on page 2 -> watermark stays NULL, run fails
    bad_client = FakeQceClient(pages=pages_ok, fail_on_page=2, fail_exc=QceOfflineError("timeout p2"))
    r_fail = execute_sync_job(
        conn,
        job["id"],
        media_root=media_root,
        qce_client_factory=lambda _u: bad_client,  # type: ignore[arg-type]
        now_ms=1760000500000,
    )
    assert r_fail["status"] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert conn.execute("SELECT cursor_upper_bound_ms FROM sync_cursors").fetchone()[0] is None

    # 2. Retry succeeds -> watermark advances to 1760000500000
    good_client = FakeQceClient(pages=pages_ok)
    r_ok = execute_sync_job(
        conn,
        job["id"],
        media_root=media_root,
        qce_client_factory=lambda _u: good_client,  # type: ignore[arg-type]
        now_ms=1760000500000,
    )
    assert r_ok["status"] == "ok"
    assert r_ok["inserted_messages"] == 2
    assert conn.execute("SELECT cursor_upper_bound_ms FROM sync_cursors").fetchone()[0] == 1760000500000

    # 3. 403 auth_expired -> watermark does NOT advance to 1760001000000; health marks auth_expired
    class _AuthFailClient:
        def system_info(self) -> dict[str, Any]:
            raise QceAuthError("403 expired")

    r_auth = execute_sync_job(
        conn,
        job["id"],
        media_root=media_root,
        qce_client_factory=lambda _u: _AuthFailClient(),  # type: ignore[arg-type]
        now_ms=1760001000000,
    )
    assert r_auth["status"] == "auth_expired"
    assert conn.execute("SELECT cursor_upper_bound_ms FROM sync_cursors").fetchone()[0] == 1760000500000
    conv_id = int(conn.execute("SELECT id FROM conversations").fetchone()[0])
    assert get_conversation_sync_health(conn, conv_id)["sync_status"] == "auth_expired"

    # 4. After relogin, an empty window returns 0 messages -> succeeds & advances watermark safely!
    empty_client = FakeQceClient(pages=[[]])
    r_empty = execute_sync_job(
        conn,
        job["id"],
        media_root=media_root,
        qce_client_factory=lambda _u: empty_client,  # type: ignore[arg-type]
        now_ms=1760001200000,
    )
    assert r_empty["status"] == "ok"
    assert r_empty["inserted_messages"] == 0
    assert conn.execute("SELECT cursor_upper_bound_ms FROM sync_cursors").fetchone()[0] == 1760001200000
    conn.close()


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="private local samples/ directory not present")
def test_weflow_job_whitelist_dm_and_group_with_auto_export(tmp_path: Path) -> None:
    watch = tmp_path / "wf_dir"
    export_dir = tmp_path / "auto_exports"
    watch.mkdir()
    media_root = tmp_path / "media"

    wx_dm_dir = next(p for p in (SAMPLES / "wx-dm-part1").iterdir() if p.is_dir())
    wx_grp_dir = next(p for p in (SAMPLES / "wx-group-part1").iterdir() if p.is_dir())
    dm_raw = json.loads(_find_main_chatlab_json(wx_dm_dir).read_text(encoding="utf-8"))
    grp_raw = json.loads(_find_main_chatlab_json(wx_grp_dir).read_text(encoding="utf-8"))

    dm_owner = str(dm_raw["meta"]["ownerId"])
    dm_chat_id = next(str(m["platformId"]) for m in dm_raw["members"] if str(m["platformId"]) != dm_owner)
    grp_chat_id = str(grp_raw["meta"].get("platformId") or wx_grp_dir.name)

    # Copy both DM & Group into watch directory, plus an excluded/in-progress dir
    shutil.copytree(wx_dm_dir, watch / "dm_p1")
    shutil.copytree(wx_grp_dir, watch / "grp_p1")
    in_prog = watch / "writing_now"
    in_prog.mkdir()
    (in_prog / "a.chatlab.json.tmp").write_text("wip", encoding="utf-8")

    conn = connect_db(tmp_path / "wf_auto.db")
    init_db(conn)
    # Whitelist ONLY DM first -> group should be filtered out
    job = create_sync_job(
        conn,
        {
            "name": "WF Whitelist + AutoExport",
            "job_type": "weflow_dir",
            "watch_dir": str(watch),
            "whitelist": [{"platform": "wechat", "chat_type": 1, "external_chat_id": dm_chat_id}],
            "auto_export_enabled": True,
            "auto_export_dir": str(export_dir),
            "auto_export_formats": ["html"],
        },
    )

    r1 = execute_sync_job(conn, job["id"], trigger_mode="scheduled", media_root=media_root)
    assert r1["status"] == "ok"
    assert r1["inserted_messages"] == 146
    assert r1["exports_generated"] == 1
    assert (export_dir / "conv-1-all" / "index.html").is_file()

    # Re-run unchanged -> 0 new messages, 0 redundant auto-exports
    r2 = execute_sync_job(conn, job["id"], trigger_mode="scheduled", media_root=media_root)
    assert r2["status"] == "ok"
    assert r2["inserted_messages"] == 0
    assert r2["exports_generated"] == 0

    # Paused job must not run in tick_once
    set_sync_job_paused(conn, job["id"], True)
    conn.close()
    sched = BackgroundScheduler(db_path=tmp_path / "wf_auto.db", media_root=media_root)
    assert sched.tick_once(now_utc=datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)) == []
