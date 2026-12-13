"""Command-line interface for chat_archive (`python -m chat_archive ...`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import uvicorn

from chat_archive.api import create_app, load_or_create_token
from chat_archive.backup import create_backup, restore_backup, verify_backup
from chat_archive.db import connect_db, init_db, resolve_runtime_paths
from chat_archive.export_formats import export_conversation
from chat_archive.export_html import export_portable_html
from chat_archive.identity import generate_person_cross_platform_report
from chat_archive.ingest import ingest_path
from chat_archive.media import recover_incomplete_media
from chat_archive.reports import generate_conversation_report
from chat_archive.scheduler import BackgroundScheduler
from chat_archive.search import get_batch_detail, search_messages
from chat_archive.sync_health import get_conversation_sync_health
from chat_archive.sync_weflow import consume_weflow_export_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chat_archive", description="Unified Chat Archive CLI")
    parser.add_argument("--data-dir", default=None, help="Base data directory (db, media, token, backups)")
    parser.add_argument("--db", default=None, help="SQLite DB path override")
    parser.add_argument("--media", default=None, help="Media repository root override")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_imp = sub.add_parser("import", help="Import one or more export directories or JSON files")
    p_imp.add_argument("paths", nargs="+", help="Paths to WeFlow or QCE export folders/files")

    p_rep = sub.add_parser("report", help="Show reconciliation report for a batch ID")
    p_rep.add_argument("batch_id", type=int)

    p_sch = sub.add_parser("search", help="Full-text search across archived conversations")
    p_sch.add_argument("query", help="Search query")
    p_sch.add_argument("--platform", choices=["wechat", "qq"], default=None)
    p_sch.add_argument("--conv", type=int, default=None)
    p_sch.add_argument("--limit", type=int, default=20)

    p_st = sub.add_parser("stats", help="Generate pure-local statistical report for a conversation")
    p_st.add_argument("conversation_id", type=int)
    p_st.add_argument("--year", type=int, default=None)
    p_st.add_argument("--start-date", default=None)
    p_st.add_argument("--end-date", default=None)

    p_exp = sub.add_parser("export-html", help="Export relocatable offline HTML + media bundle")
    p_exp.add_argument("conversation_id", type=int)
    p_exp.add_argument("outdir")
    p_exp.add_argument("--year", type=int, default=None)
    p_exp.add_argument("--start-date", default=None)
    p_exp.add_argument("--end-date", default=None)

    p_exm = sub.add_parser("export", help="Export conversation in html, json, markdown, or excel format")
    p_exm.add_argument("conversation_id", type=int)
    p_exm.add_argument("outdir")
    p_exm.add_argument("--format", default="html", choices=["html", "json", "markdown", "excel"])
    p_exm.add_argument("--year", type=int, default=None)
    p_exm.add_argument("--start-date", default=None)
    p_exm.add_argument("--end-date", default=None)

    p_bk = sub.add_parser("backup", help="Create a consistent WAL backup of DB + media + manifest")
    p_bk.add_argument("outdir")

    p_rs = sub.add_parser("restore", help="Verify and restore a backup into a target data directory")
    p_rs.add_argument("backup_dir")
    p_rs.add_argument("target_data_dir")
    p_rs.add_argument("--overwrite", action="store_true")

    p_vb = sub.add_parser("verify-backup", help="Verify backup SHA256 hashes and SQLite integrity")
    p_vb.add_argument("backup_dir")

    p_rec = sub.add_parser("recover-media", help="Recover pending/failed media for committed batches")
    p_rec.add_argument("--batch-id", type=int, default=None)

    p_wf = sub.add_parser("consume-weflow", help="Consume completed WeFlow export packages in a directory")
    p_wf.add_argument("watch_dir")
    p_wf.add_argument("--allow-chat-id", action="append", default=None)

    p_sh = sub.add_parser("sync-health", help="Inspect coverage intervals, gaps, and sync health")
    p_sh.add_argument("conversation_id", type=int)

    p_pr = sub.add_parser("person-report", help="Generate unified cross-platform report for a merged person")
    p_pr.add_argument("person_id", type=int)
    p_pr.add_argument("--year", type=int, default=None)
    p_pr.add_argument("--start-date", default=None)
    p_pr.add_argument("--end-date", default=None)

    sub.add_parser("scheduler-tick", help="Run startup recovery and execute any due sync jobs once")

    p_rj = sub.add_parser("run-job", help="Run a configured sync job immediately by ID")
    p_rj.add_argument("job_id", type=int)

    p_srv = sub.add_parser("serve", help="Run local FastAPI server on 127.0.0.1")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)

    args = parser.parse_args(argv)
    paths = resolve_runtime_paths(data_dir=args.data_dir, db_path=args.db, media_root=args.media)
    db_path = paths["db_path"]
    media_root = paths["media_root"]

    if args.cmd == "serve":
        if args.host != "127.0.0.1":
            print("Refusing non-loopback bind; forcing 127.0.0.1 per security baseline.", file=sys.stderr)
        tok = load_or_create_token(paths["token_path"])
        print(f"Starting chat-archive API on http://127.0.0.1:{args.port} (Bearer token in {paths['token_path']}: {tok[:8]}...)")
        app = create_app(
            data_dir=paths["data_dir"],
            db_path=db_path,
            media_root=media_root,
            token_path=paths["token_path"],
            enable_scheduler=True,
        )
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")
        return 0

    if args.cmd == "backup":
        res = create_backup(db_path, media_root, args.outdir, userdict_path=paths["userdict_path"])
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "verify-backup":
        res = verify_backup(args.backup_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    if args.cmd == "restore":
        res = restore_backup(args.backup_dir, args.target_data_dir, overwrite=args.overwrite)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "scheduler-tick":
        sched = BackgroundScheduler(db_path=db_path, media_root=media_root)
        rec = sched.recover_on_startup()
        runs = sched.tick_once()
        print(json.dumps({"recovery": rec, "runs": runs}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "run-job":
        sched = BackgroundScheduler(db_path=db_path, media_root=media_root)
        res = sched.run_job_now(args.job_id, trigger_mode="manual")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    conn = connect_db(db_path)
    init_db(conn)
    try:
        if args.cmd == "import":
            all_batches = []
            for p in args.paths:
                all_batches.extend(ingest_path(conn, p, media_root=media_root))
            print(json.dumps(all_batches, ensure_ascii=False, indent=2))
        elif args.cmd == "report":
            detail = get_batch_detail(conn, args.batch_id)
            if detail is None:
                print(f"Batch {args.batch_id} not found", file=sys.stderr)
                return 1
            print(json.dumps(detail, ensure_ascii=False, indent=2))
        elif args.cmd == "search":
            res = search_messages(
                conn,
                args.query,
                platform=args.platform,
                conversation_id=args.conv,
                limit=args.limit,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "stats":
            rep = generate_conversation_report(
                conn,
                args.conversation_id,
                year=args.year,
                start_date=args.start_date,
                end_date=args.end_date,
            )
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        elif args.cmd == "export-html":
            res = export_portable_html(
                conn,
                args.conversation_id,
                args.outdir,
                media_root=media_root,
                year=args.year,
                start_date=args.start_date,
                end_date=args.end_date,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "export":
            res = export_conversation(
                conn,
                args.conversation_id,
                args.outdir,
                fmt=args.format,
                media_root=media_root,
                year=args.year,
                start_date=args.start_date,
                end_date=args.end_date,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "recover-media":
            res = recover_incomplete_media(conn, media_root=media_root, batch_id=args.batch_id)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "consume-weflow":
            res = consume_weflow_export_dir(
                conn,
                args.watch_dir,
                media_root=media_root,
                allowed_chat_ids=args.allow_chat_id,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "sync-health":
            res = get_conversation_sync_health(conn, args.conversation_id)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "person-report":
            res = generate_person_cross_platform_report(
                conn,
                args.person_id,
                year=args.year,
                start_date=args.start_date,
                end_date=args.end_date,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
