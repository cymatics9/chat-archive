"""Standalone loopback FastAPI server entry point for PyInstaller desktop packaging."""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from chat_archive.api import create_app
from chat_archive.db import CURRENT_SCHEMA_VERSION, resolve_runtime_paths


def _pick_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chat Archive Bundled Local Server")
    parser.add_argument("--data-dir", default=None, help="Configurable data directory")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (forced 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0, help="Port to bind (0 = auto free port)")
    parser.add_argument("--static-dir", default=None, help="Built frontend/dist directory")
    parser.add_argument("--no-scheduler", action="store_true", help="Disable background scheduler thread")
    args = parser.parse_args(argv)

    if args.host != "127.0.0.1":
        print("Refusing non-loopback host; forcing 127.0.0.1", file=sys.stderr, flush=True)

    paths = resolve_runtime_paths(data_dir=args.data_dir)
    port = args.port if args.port > 0 else _pick_free_port("127.0.0.1")

    static_dir: Path | None = None
    if args.static_dir:
        cand = Path(args.static_dir)
        if (cand / "index.html").is_file():
            static_dir = cand

    server_ref: dict[str, uvicorn.Server | None] = {"srv": None}

    def trigger_shutdown() -> None:
        def _stop() -> None:
            time.sleep(0.1)
            srv = server_ref.get("srv")
            if srv is not None:
                srv.should_exit = True

        threading.Thread(target=_stop, daemon=True).start()

    app = create_app(
        data_dir=paths["data_dir"],
        static_dir=static_dir,
        enable_scheduler=not args.no_scheduler,
        shutdown_callback=trigger_shutdown,
    )

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    server_ref["srv"] = server

    def _emit_ready_when_listening() -> None:
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if server.started:
                payload = {
                    "port": port,
                    "data_dir": str(paths["data_dir"]),
                    "schema_version": CURRENT_SCHEMA_VERSION,
                }
                print(f"CHAT_ARCHIVE_READY {json.dumps(payload, ensure_ascii=False)}", flush=True)
                return
            time.sleep(0.05)

    threading.Thread(target=_emit_ready_when_listening, daemon=True).start()

    try:
        server.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
