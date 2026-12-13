"""User-initiated re-archive should not silently replay a stale QQ snapshot."""

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chat_archive.api import create_app
from chat_archive.avatars import Subject
from chat_archive.collectors import qq_collector
from chat_archive.collectors.manager import CollectorManager
from chat_archive.models import NormalizedAccount, NormalizedConversation, NormalizedMessage, NormalizedPackage


FIRST = 1770000000000
NEXT = FIRST + 86400000
GROUP = {"external_chat_id": "group", "platform": "qq", "chat_type": "group", "title": "Test"}


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def message(idx, ts, body, *, kind="text", legacy=False):
    payload = dict(msg_id=str(idx), timestamp_ms=ts, sender_uid="user", msg_type=kind, content_text=body)
    if not legacy:
        payload["media_hints"] = []
        if kind == "text":
            payload["authored_text"] = body
    raw = json.dumps(payload, sort_keys=True)
    return NormalizedMessage(
        source_record_index=idx, external_msg_id=str(idx), id_stability="stable",
        sender_uid="user", sender_name_snapshot="User", timestamp_ms=ts, msg_type=kind,
        content_text=body, reply_to_external_id=None, mentions=[], status="active",
        content_hash=digest(raw), raw_payload_json=raw,
    )


def package(*messages):
    return NormalizedPackage(
        source_type="qq_direct", source_uri="fixture",
        package_sha256=digest("".join(m.content_hash for m in messages)),
        account=NormalizedAccount("qq", "demo"),
        conversation=NormalizedConversation("qq", "group", "group", "Test"),
        members=[], messages=list(messages), window_start_ms=FIRST, window_end_ms=NEXT + 5000,
    )


@pytest.fixture
def files(tmp_path: Path, monkeypatch):
    mgr = CollectorManager(data_dir=tmp_path, db_path=tmp_path/"test.db", media_root=tmp_path/"media")
    source = tmp_path/"source"
    source.mkdir()
    rt = {"self_uin":"demo", "nt_db_dir":str(source)}
    monkeypatch.setattr(qq_collector, "detect_qq_runtime", lambda: rt)
    db = source/"nt_msg.db"
    db.write_bytes(b"fixture")
    dest = mgr.qq._account_cache_dir("demo")
    (dest/"nt_msg.db").write_bytes(b"snapshot")
    meta = dest/"cache_meta.json"

    def publish():
        meta.write_text(json.dumps({"self_uin":"demo", "updated_at":FIRST,
             "dbs": {"nt_msg.db":mgr.qq._source_signature(db)}}), encoding="utf8")
    publish()
    return mgr, db, meta, publish


@pytest.mark.parametrize("drift", ["db", "wal", "metadata", "missing", "owner"])
def test_stale_snapshot_no_fake_success(files, monkeypatch, drift):
    mgr, db, meta, publish = files
    monkeypatch.setattr(mgr.qq, "build_normalized_package", lambda *a, **kw: pytest.fail("stale read"))
    assert mgr.qq.snapshot_status()["snapshot_state"] == "current"
    if drift == "db":
        db.write_bytes(b"fixture modified")
    elif drift == "wal":
        db.with_name(db.name+"-wal").write_bytes(b"new rows")
    elif drift == "metadata":
        meta.write_text("not-json")
    elif drift == "owner":
        meta.write_text(meta.read_text().replace("demo", "other"))
    else:
        db.unlink()
    task = mgr.start_archive_task([GROUP], sync_mode=True, create_schedule=True)
    assert task["status"] == "failed" and not task["batches"]
    assert task["completed_targets"] == 1 and not task["created_job_ids"]
    with sqlite3.connect(mgr.db_path) as conn:
        for table in ["import_batches", "messages", "sync_cursors", "sync_jobs", "sync_windows"]:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_rearchive_only_new_messages(files, monkeypatch):
    mgr, db, meta, publish = files
    current = package(message(1, FIRST, "old", legacy=True),
                      message(2, FIRST+1, "old system", kind="system", legacy=True))
    monkeypatch.setattr(mgr.qq, "build_normalized_package", lambda *a, **kw: current)
    def archive():
        return mgr.start_archive_task([GROUP], sync_mode=True, include_media=False)
    assert archive()["inserted_messages"] == 2
    db.with_name(db.name+"-wal").write_bytes(b"more")
    assert archive()["status"] == "failed"
    with sqlite3.connect(mgr.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM import_batches").fetchone()[0] == 1
        assert conn.execute("SELECT last_batch_id FROM sync_cursors").fetchone()[0] == 1
    publish()
    current = package(message(1, FIRST, "old"), message(2, FIRST+1, "new system", kind="system"),
                      message(3, NEXT, "new"))
    task = archive()
    assert task["status"] == "completed"
    assert (task["inserted_messages"],task["matched_messages"],task["changed_messages"]) == (1,2,0)
    assert task["batches"][0]["last_message_ms"] == NEXT
    assert archive()["matched_messages"] == 3
    with sqlite3.connect(mgr.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 3
        assert conn.execute("SELECT count(*) FROM message_events").fetchone()[0] == 0
    current = package(message(1, FIRST, "edited text"))
    assert archive()["changed_messages"] == 1
    with sqlite3.connect(mgr.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM message_events WHERE event_type='edited'").fetchone()[0] == 1


def test_archive_after_refresh_api(files, monkeypatch):
    """An explicit refresh can finish against the verified snapshot even in a busy group."""
    fixture, db, meta, publish = files
    token = fixture.data_dir/"fake-test-token"
    token.write_text("fixture-secret", encoding="utf-8")
    app = create_app(data_dir=fixture.data_dir, db_path=fixture.db_path, token_path=token)
    mgr = app.state.collector_manager
    monkeypatch.setattr(mgr, "backfill_contacts", lambda *a, **kw: {})
    wal = db.with_name(db.name+"-wal")
    wal.write_bytes(b"pending")
    latest = package(message(1, FIRST, "old"), message(2, NEXT, "new"))
    def refresh(**kwargs):
        assert not kwargs["force_refresh"]
        publish()
        return {"self_uin":"demo", "refreshed_dbs":["nt_msg.db"]}
    monkeypatch.setattr(mgr.qq, "connect", refresh)
    monkeypatch.setattr(mgr.qq, "list_sessions", lambda **kwargs:[dict(GROUP, last_time_ms=NEXT)])
    monkeypatch.setattr(mgr.qq, "build_normalized_package", lambda *args, **kwargs:latest)
    with TestClient(app, headers={"Authorization":"Bearer fixture-secret"}) as client:
        root = "/api/collectors"
        result = client.post(root+"/qq/connect", json={"archive_after_refresh":True})
        assert result.status_code == 200, result.text
        rid = result.json()["qq_refresh_id"]
        wal.write_bytes(b"messages after the refresh")
        catalogue = client.get(root+"/qq/sessions").json()
        assert catalogue["snapshot_state"] == "stale"
        body = {"targets":[GROUP],"sync_mode":True,"qq_refresh_id":rid,
                "qq_account_key":catalogue["account_avatar_key"]}
        assert client.post(root+"/archive-now",json={**body,"qq_account_key":"wrong"}).status_code == 400
        archived = client.post(root+"/archive-now",json=body).json()
        assert archived["status"] == "completed" and archived["qq_snapshot_advanced"]
        assert archived["inserted_messages"] == 2
        assert archived["batches"][0]["last_message_ms"] == NEXT
        assert client.post(root+"/archive-now",json=body).status_code == 400
        assert client.post(root+"/archive-now",json={"targets":[GROUP],"sync_mode":True}).json()["status"] == "failed"
        # A later refresh imports only what arrived while the previous operation was running.
        latest = package(*latest.messages, message(3, NEXT+1000,"later"))
        body["qq_refresh_id"] = client.post(root+"/qq/connect",json={"archive_after_refresh":True}).json()["qq_refresh_id"]
        updated = client.post(root+"/archive-now",json=body).json()
        assert (updated["inserted_messages"],updated["matched_messages"]) == (1,2)
        assert not updated["qq_snapshot_advanced"]


def test_old_snapshot_cannot_be_confirmed(files):
    mgr, db, meta, publish = files
    db.write_bytes(b"later")
    with pytest.raises(ValueError):
        mgr.confirm_qq_refresh({"self_uin":"demo"}, FIRST)
    with pytest.raises(ValueError):
        mgr.confirm_qq_refresh({"self_uin":"demo","refreshed_dbs":["nt_msg.db"]}, FIRST+1)
    assert mgr.confirm_qq_refresh({"self_uin":"demo","refreshed_dbs":["nt_msg.db"]}, FIRST)


@pytest.mark.parametrize("change", ["owner", "target", "replacement", "expired"])
def test_refresh_is_bound_to_one_data_version(files, monkeypatch, change):
    mgr, db, meta, publish = files
    key = Subject("qq","demo","demo").key
    rid = mgr.confirm_qq_refresh({"self_uin":"demo"}, NEXT)
    if change == "expired":
        now = mgr._qq_refresh.checked_at
        monkeypatch.setattr("chat_archive.collectors.manager.time.monotonic",lambda:now+181)
        with pytest.raises(ValueError):
            mgr.start_archive_task([GROUP],sync_mode=True,qq_refresh_id=rid,qq_account_key=key)
        return
    def build(*a, **kw):
        result = package(message(1,FIRST,"test"))
        if change == "owner":
            result.account.external_uid = "another"
        if change == "target":
            result.conversation.external_chat_id = "another"
        if change == "replacement":
            meta.write_text(json.dumps({**json.loads(meta.read_text()),"updated_at":NEXT}))
        return result
    monkeypatch.setattr(mgr.qq, "build_normalized_package",build)
    task = mgr.start_archive_task([GROUP],sync_mode=True,qq_refresh_id=rid,qq_account_key=key)
    assert task["status"] == "failed"
    with sqlite3.connect(mgr.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM import_batches").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0


def test_qq_connect_harvests_all_keys_before_decrypt_and_handles_aux_miss(tmp_path, monkeypatch):
    src = tmp_path / "qq_src"
    src.mkdir()
    for name in ("nt_msg.db", "profile_info.db", "group_info.db"):
        (src / name).write_bytes(b"\x00" * 8192)

    svc = qq_collector.QQCollectorService(tmp_path / "data")
    cdir = svc._account_cache_dir("10001")
    # Pre-seed an existing cached profile_info.db to verify fallback preservation.
    cached_prof = cdir / "profile_info.db"
    cached_prof.write_bytes(b"cached-prof")

    events: list[str] = []

    class _FakeK32:
        ReadProcessMemory = object()

        def CloseHandle(self, _h):
            events.append("close_handle")

    monkeypatch.setattr(
        qq_collector,
        "detect_qq_runtime",
        lambda: {
            "qq_running": True,
            "qq_version": "9.9.38",
            "pid": 1234,
            "candidate_pids": [1234],
            "nt_db_detected": True,
            "nt_db_dir": str(src),
            "nt_data_dir": str(tmp_path),
            "self_uin": "10001",
            "self_uin_masked": "10***01",
        },
    )
    monkeypatch.setattr(qq_collector, "_scan_rw_private_regions", lambda pid: (_FakeK32(), 99, [(0x10000, b"x")]))
    monkeypatch.setattr(qq_collector.time, "sleep", lambda _s: None)

    def _fake_find(_rpm, _h, _regs, db_path: Path):
        events.append(f"key:{db_path.name}")
        if db_path.name == "profile_info.db":
            return None  # simulate temporarily unloaded auxiliary DB during phone import
        return (b"k" * 32, 48)

    def _fake_decrypt(src_db: Path, _key32: bytes, _res: int, dst_db: Path):
        events.append(f"decrypt:{src_db.name}")
        dst_db.write_bytes(b"decrypted:" + src_db.name.encode())
        return {"pages": 1, "wal_frames_applied": 0}

    monkeypatch.setattr(qq_collector, "_find_sqlcipher_key_for_db", _fake_find)
    monkeypatch.setattr(qq_collector, "_decrypt_qq_db_with_wal", _fake_decrypt)
    monkeypatch.setattr(svc, "_resolve_self_identity", lambda _c, _u: {"self_nt_uid": "u_1", "self_name": "Me"})
    monkeypatch.setattr(svc, "list_sessions", lambda **_kw: [])

    info = svc.connect(force_refresh=True)
    assert info["connected"] is True
    assert set(info["refreshed_dbs"]) == {"nt_msg.db", "group_info.db"}
    assert any("profile_info.db" in w for w in info["warnings"])
    assert cached_prof.read_bytes() == b"cached-prof"
    # Every key lookup and handle close MUST finish before the very first disk decrypt starts.
    first_decrypt_idx = next(i for i, e in enumerate(events) if e.startswith("decrypt:"))
    assert all(i < first_decrypt_idx for i, e in enumerate(events) if e.startswith("key:") or e == "close_handle")

    # Missing core nt_msg.db key MUST still raise QQCollectorError.
    monkeypatch.setattr(qq_collector, "_find_sqlcipher_key_for_db", lambda *_a: None)
    with pytest.raises(qq_collector.QQCollectorError, match="nt_msg.db"):
        svc.connect(force_refresh=True)


def test_qq_decrypt_verifies_sqlite_and_cleans_tmp_on_corrupt(tmp_path, monkeypatch):
    src = tmp_path / "nt_msg.db"
    dst = tmp_path / "out" / "nt_msg.db"
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b"existing-good-cache")
    src.write_bytes(b"\x00" * (1024 + 4096))

    monkeypatch.setattr(qq_collector, "_decrypt_page", lambda page, *_a, **_kw: b"not-a-valid-sqlite-page".ljust(4096, b"\x00"))
    monkeypatch.setattr(qq_collector.time, "sleep", lambda _s: None)

    with pytest.raises(qq_collector.QQCollectorError, match="校验未通过"):
        qq_collector._decrypt_qq_db_with_wal(src, b"k" * 32, 48, dst)

    assert dst.read_bytes() == b"existing-good-cache"
    assert list(dst.parent.glob("*.tmp")) == []


def test_qq_lock_byte_page_relocation_patches_btree_pointers(tmp_path, monkeypatch):
    # Create a real multi-page SQLite DB and simulate QQNT's shifted lock-byte page:
    # move a live leaf page to "old_pg" while leaving "new_pg" empty, then verify relocation restores all rows.
    db_file = tmp_path / "reloc.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("PRAGMA page_size = 4096")
    conn.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, body TEXT)")
    conn.executemany("INSERT INTO items(body) VALUES(?)", [(f"row-{i}-" + "x" * 180,) for i in range(400)])
    conn.commit()
    conn.close()

    raw = bytearray(db_file.read_bytes())
    psize = 4096
    orig_pages = len(raw) // psize
    assert orig_pages >= 20

    # Find an interior page (0x05) and its first child leaf page so we can relocate that child to old_pg.
    import struct

    interior_pno = child_pno = child_ptr_off = None
    for pno in range(2, orig_pages + 1):
        pg = raw[(pno - 1) * psize : pno * psize]
        if pg[0] == 0x05:
            coff = struct.unpack_from(">H", pg, 12)[0]
            child_pno = struct.unpack_from(">I", pg, coff)[0]
            interior_pno = pno
            child_ptr_off = coff
            break
    assert interior_pno and child_pno and child_ptr_off is not None

    # Append 2 synthetic pages: new_pg (zeroed QQ lock-byte slot) and old_pg (holding child_pno's real data).
    new_pg = orig_pages + 1
    old_pg = orig_pages + 2
    child_bytes = bytes(raw[(child_pno - 1) * psize : child_pno * psize])
    raw.extend(b"\x00" * psize)  # new_pg
    raw.extend(child_bytes)      # old_pg
    # Update total page count in SQLite header + point interior cell to old_pg.
    struct.pack_into(">I", raw, 28, old_pg)
    struct.pack_into(">I", raw, (interior_pno - 1) * psize + child_ptr_off, old_pg)
    # Zero out the original child_pno slot so only old_pg holds those rows.
    raw[(child_pno - 1) * psize : child_pno * psize] = b"\x00" * psize
    db_file.write_bytes(raw)

    monkeypatch.setattr(qq_collector, "_QQ_LOCK_BYTE_PAGE", new_pg)
    monkeypatch.setattr(qq_collector, "_SQLITE_LOCK_BYTE_PAGE", old_pg)
    patched = qq_collector._relocate_qq_lock_byte_page(db_file, old_pg)
    assert patched == 1

    # Verify old_pg is now zeroed and SQLite reads all 400 rows cleanly from new_pg.
    after = db_file.read_bytes()
    assert after[(old_pg - 1) * psize : old_pg * psize] == b"\x00" * psize
    c2 = sqlite3.connect(str(db_file))
    rows = c2.execute("SELECT id, body FROM items ORDER BY id").fetchall()
    assert len(rows) == 400
    assert rows[0][1].startswith("row-0-") and rows[-1][1].startswith("row-399-")
    assert c2.execute("PRAGMA integrity_check(items)").fetchone()[0] == "ok"
    c2.close()


