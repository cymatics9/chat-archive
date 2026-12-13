"""Consistent point-in-time backup, SHA256/integrity verification, and directory restore."""

from __future__ import annotations

import datetime
import json
import os
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Callable

from chat_archive.db import connect_db, init_db, sha256_file

BACKUP_MANIFEST_NAME = "backup-manifest.json"
BACKUP_VERSION = 1


def _utc_iso() -> str:
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _collect_db_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tbl in ("accounts", "conversations", "messages", "media_assets", "import_batches", "sync_jobs", "sync_job_runs"):
        try:
            counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
        except sqlite3.OperationalError:
            counts[tbl] = 0
    return counts


def _sqlite_integrity_ok(db_file: Path) -> tuple[bool, str]:
    conn = sqlite3.connect(str(db_file), timeout=30.0)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        res = str(row[0]) if row else "UNKNOWN"
        return res.lower() == "ok", res
    finally:
        conn.close()


def create_backup(
    db_path: Path | str,
    media_root: Path | str,
    backup_dir: Path | str,
    userdict_path: Path | str | None = None,
) -> dict[str, Any]:
    """Create a consistent WAL-consolidated backup of SQLite DB + media files + manifest."""
    src_db = Path(db_path)
    src_media = Path(media_root)
    out_dir = Path(backup_dir)
    if not src_db.is_file():
        raise FileNotFoundError(f"Source database not found: {src_db}")

    out_dir.mkdir(parents=True, exist_ok=True)
    dst_db = out_dir / "archive.db"
    stage_db = out_dir / "archive.db.tmp"
    if stage_db.exists():
        stage_db.unlink()

    src_conn = connect_db(src_db)
    try:
        dst_conn = sqlite3.connect(str(stage_db), timeout=30.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    if dst_db.exists():
        dst_db.unlink()
    stage_db.replace(dst_db)

    integrity_ok, integrity_msg = _sqlite_integrity_ok(dst_db)
    if not integrity_ok:
        raise RuntimeError(f"Backup DB failed integrity_check: {integrity_msg}")

    chk_conn = sqlite3.connect(str(dst_db))
    try:
        counts = _collect_db_counts(chk_conn)
    finally:
        chk_conn.close()

    dst_media = out_dir / "media"
    dst_media.mkdir(parents=True, exist_ok=True)
    media_entries: list[dict[str, Any]] = []
    if src_media.is_dir():
        for src_file in sorted(p for p in src_media.rglob("*") if p.is_file()):
            rel = src_file.relative_to(src_media).as_posix()
            dest_file = dst_media / rel
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dest_file)
            media_entries.append(
                {
                    "rel_path": rel,
                    "size_bytes": dest_file.stat().st_size,
                    "sha256": sha256_file(dest_file),
                }
            )

    has_userdict = False
    if userdict_path is not None and Path(userdict_path).is_file():
        shutil.copy2(userdict_path, out_dir / "userdict.txt")
        has_userdict = True

    db_sha = sha256_file(dst_db)
    manifest = {
        "backup_version": BACKUP_VERSION,
        "created_at_utc": _utc_iso(),
        "backup_dir": str(out_dir.resolve()),
        "db_sha256": db_sha,
        "db_size_bytes": dst_db.stat().st_size,
        "integrity_ok": integrity_ok,
        "counts": counts,
        "media_count": len(media_entries),
        "media_files": media_entries,
        "has_userdict": has_userdict,
    }
    (out_dir / BACKUP_MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {k: v for k, v in manifest.items() if k != "media_files"}


def verify_backup(backup_dir: Path | str) -> dict[str, Any]:
    """Verify backup DB SHA256, SQLite integrity_check, and every media file SHA256."""
    b_dir = Path(backup_dir)
    manifest_path = b_dir / BACKUP_MANIFEST_NAME
    if not manifest_path.is_file():
        return {"ok": False, "issues": [f"Missing {BACKUP_MANIFEST_NAME}"], "counts": {}, "media_count": 0}

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    issues: list[str] = []

    db_file = b_dir / "archive.db"
    if not db_file.is_file():
        issues.append("Missing archive.db")
    else:
        actual_sha = sha256_file(db_file)
        if actual_sha != manifest.get("db_sha256"):
            issues.append("DB SHA256 mismatch")
        ok_int, int_msg = _sqlite_integrity_ok(db_file)
        if not ok_int:
            issues.append(f"PRAGMA integrity_check failed: {int_msg}")

    media_root = b_dir / "media"
    for entry in manifest.get("media_files") or []:
        rel = str(entry.get("rel_path") or "")
        fpath = media_root / rel
        if not fpath.is_file():
            issues.append(f"Missing media file: {rel}")
            continue
        if sha256_file(fpath) != entry.get("sha256"):
            issues.append(f"Media SHA256 mismatch: {rel}")

    return {
        "ok": len(issues) == 0,
        "backup_dir": str(b_dir.resolve()),
        "created_at_utc": manifest.get("created_at_utc"),
        "counts": manifest.get("counts") or {},
        "media_count": int(manifest.get("media_count") or 0),
        "issues": issues,
    }


class RestoreRollbackError(RuntimeError):
    """Raised when overwrite restore AND rollback both fail; recovery_dir is preserved."""

    def __init__(self, message: str, recovery_dir: Path) -> None:
        super().__init__(message)
        self.recovery_dir = Path(recovery_dir)


def _safe_move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))


def restore_backup(
    backup_dir: Path | str,
    target_data_dir: Path | str,
    overwrite: bool = False,
    *,
    _copy_file_fn: Callable[[Path, Path], Any] | None = None,
    _move_fn: Callable[[Path, Path], Any] | None = None,
    _post_db_swap_hook: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    """Verify, completely stage, integrity-check, and atomically swap DB + media into target directory."""
    check = verify_backup(backup_dir)
    if not check["ok"]:
        raise ValueError(f"Backup verification failed: {'; '.join(check['issues'])}")

    b_dir = Path(backup_dir)
    manifest = json.loads((b_dir / BACKUP_MANIFEST_NAME).read_text(encoding="utf-8"))
    tgt = Path(target_data_dir).expanduser().resolve()
    tgt.mkdir(parents=True, exist_ok=True)
    tgt_db = tgt / "archive.db"
    if tgt_db.exists() and not overwrite:
        raise FileExistsError(f"Target database already exists (pass overwrite=True): {tgt_db}")

    copy_fn = _copy_file_fn or shutil.copy2
    move_fn = _move_fn or _safe_move
    stage_dir = tgt / f".restore-stage-{uuid.uuid4().hex[:8]}"
    rollback_dir = tgt / f".restore-rollback-{uuid.uuid4().hex[:8]}"
    stage_dir.mkdir(parents=True, exist_ok=True)

    restored_media = 0
    counts: dict[str, int] = {}
    tgt_media = tgt / "media"
    can_clean_rollback = True

    try:
        # Phase 1: Stage and verify ALL artifacts inside stage_dir before touching tgt's live DB or media
        staged_db = stage_dir / "archive.db"
        copy_fn(b_dir / "archive.db", staged_db)
        if not staged_db.is_file() or sha256_file(staged_db) != manifest.get("db_sha256"):
            raise RuntimeError("Staged database SHA256 mismatch")
        ok_int, int_msg = _sqlite_integrity_ok(staged_db)
        if not ok_int:
            raise RuntimeError(f"Staged DB failed integrity_check: {int_msg}")

        staged_media = stage_dir / "media"
        staged_media.mkdir(parents=True, exist_ok=True)
        src_media = b_dir / "media"
        media_entries = manifest.get("media_files") or []
        if media_entries:
            for entry in media_entries:
                rel = str(entry.get("rel_path") or "")
                mfile = src_media / rel
                dest = staged_media / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                copy_fn(mfile, dest)
                if not dest.is_file() or sha256_file(dest) != entry.get("sha256"):
                    raise RuntimeError(f"Staged media SHA256 mismatch: {rel}")
                restored_media += 1
        elif src_media.is_dir():
            for mfile in sorted(p for p in src_media.rglob("*") if p.is_file()):
                rel_p = mfile.relative_to(src_media)
                dest = staged_media / rel_p
                dest.parent.mkdir(parents=True, exist_ok=True)
                copy_fn(mfile, dest)
                restored_media += 1

        staged_ud = stage_dir / "userdict.txt"
        src_ud = b_dir / "userdict.txt"
        if src_ud.is_file():
            copy_fn(src_ud, staged_ud)

        # Ensure schema compatibility and consolidate any WAL inside staging before swap
        conn = connect_db(staged_db)
        try:
            init_db(conn)
            counts = _collect_db_counts(conn)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        finally:
            conn.close()
        for sidecar in (stage_dir / "archive.db-wal", stage_dir / "archive.db-shm"):
            if sidecar.exists():
                sidecar.unlink()
        ok_int2, int_msg2 = _sqlite_integrity_ok(staged_db)
        if not ok_int2:
            raise RuntimeError(f"Staged DB post-init integrity_check failed: {int_msg2}")

        # Phase 2: Move existing live files to rollback_dir and atomically promote staged artifacts
        rollback_dir.mkdir(parents=True, exist_ok=True)
        backed_up_items: list[tuple[str, Path]] = []
        placed_items: list[Path] = []
        try:
            for name in ("archive.db", "archive.db-wal", "archive.db-shm", "media", "userdict.txt"):
                live_path = tgt / name
                if live_path.exists():
                    rb_path = rollback_dir / name
                    can_clean_rollback = False
                    move_fn(live_path, rb_path)
                    backed_up_items.append((name, rb_path))

            move_fn(staged_db, tgt_db)
            placed_items.append(tgt_db)
            if _post_db_swap_hook is not None:
                _post_db_swap_hook(tgt)

            if staged_media.exists():
                move_fn(staged_media, tgt_media)
                placed_items.append(tgt_media)
            else:
                tgt_media.mkdir(parents=True, exist_ok=True)
                placed_items.append(tgt_media)

            if staged_ud.is_file():
                tgt_ud = tgt / "userdict.txt"
                move_fn(staged_ud, tgt_ud)
                placed_items.append(tgt_ud)

            ok_final, final_msg = _sqlite_integrity_ok(tgt_db)
            if not ok_final:
                raise RuntimeError(f"Restored DB failed final integrity_check: {final_msg}")
            can_clean_rollback = True
        except Exception as swap_exc:
            rollback_errors: list[tuple[str, str]] = []
            for p in placed_items:
                try:
                    if p.is_dir():
                        if p.exists():
                            shutil.rmtree(p)
                    elif p.exists():
                        p.unlink()
                except Exception as rem_err:
                    rollback_errors.append((str(p.name), str(rem_err)))

            for name, rb_path in backed_up_items:
                if rb_path.exists():
                    try:
                        move_fn(rb_path, tgt / name)
                    except Exception as mv_err:
                        rollback_errors.append((name, repr(mv_err)))

            if not rollback_errors:
                # Verify every backed-up item is back in place & DB intact before allowing cleanup
                all_restored = all((tgt / name).exists() for name, _ in backed_up_items)
                if all_restored and (not any(n == "archive.db" for n, _ in backed_up_items) or _sqlite_integrity_ok(tgt_db)[0]):
                    can_clean_rollback = True
                    raise
                rollback_errors.append(("verify", "Restored rollback verification failed"))

            # Rollback failed (double fault): preserve a complete recoverable snapshot inside rollback_dir!
            can_clean_rollback = False
            for name, rb_path in backed_up_items:
                live_p = tgt / name
                if not rb_path.exists() and live_p.exists():
                    try:
                        if live_p.is_dir():
                            shutil.copytree(live_p, rb_path, dirs_exist_ok=True)
                        else:
                            rb_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(live_p, rb_path)
                    except Exception:
                        pass

            err_detail = "; ".join(f"{n}: {e}" for n, e in rollback_errors)
            raise RestoreRollbackError(
                f"Overwrite restore failed ({swap_exc}); rollback failed ({err_detail}). "
                f"Original DB and media copy preserved for manual recovery at: {rollback_dir.resolve()}",
                recovery_dir=rollback_dir.resolve(),
            ) from swap_exc
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
        if can_clean_rollback:
            shutil.rmtree(rollback_dir, ignore_errors=True)

    return {
        "ok": True,
        "backup_dir": str(b_dir.resolve()),
        "target_data_dir": str(tgt),
        "db_path": str(tgt_db),
        "media_root": str(tgt_media),
        "media_files_restored": restored_media,
        "counts": counts,
    }
