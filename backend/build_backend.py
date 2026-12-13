#!/usr/bin/env python3
"""Build the backend using the same Windows icon as the desktop app."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
FRONTEND_ECHARTS = PROJECT_ROOT / "frontend" / "node_modules" / "echarts" / "dist" / "echarts.min.js"
DIST_BACKEND = PROJECT_ROOT / "dist-backend"
BUILD_WORK = PROJECT_ROOT / "build" / "pyinstaller"
ICON_PATH = PROJECT_ROOT / "desktop" / "assets" / "icon.ico"


def build() -> int:
    if not ICON_PATH.is_file():
        raise FileNotFoundError(f"Missing {ICON_PATH}. Run npm run icon --prefix desktop")

    if not FRONTEND_ECHARTS.is_file():
        raise FileNotFoundError(f"Missing echarts.min.js at {FRONTEND_ECHARTS}")

    schema_src = BACKEND_DIR / "src" / "chat_archive" / "schema.sql"
    entry_src = BACKEND_DIR / "src" / "chat_archive" / "server_entry.py"

    out_app_dir = DIST_BACKEND / "chat-archive-server"
    if out_app_dir.exists():
        shutil.rmtree(out_app_dir)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "chat-archive-server",
        "--icon",
        str(ICON_PATH),
        "--distpath",
        str(DIST_BACKEND),
        "--workpath",
        str(BUILD_WORK),
        "--specpath",
        str(BUILD_WORK),
        "--paths",
        str(BACKEND_DIR / "src"),
        "--add-data",
        f"{schema_src};chat_archive",
        "--add-data",
        f"{FRONTEND_ECHARTS};chat_archive/assets",
        "--collect-data",
        "jieba",
        "--collect-data",
        "pypinyin",
        "--collect-submodules",
        "pypinyin",
        "--collect-data",
        "wechatauto",
        "--collect-submodules",
        "cryptography",
        "--collect-submodules",
        "zstandard",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "openpyxl",
        "--hidden-import",
        "wechatauto.db",
        "--hidden-import",
        "wechatauto.media",
        "--hidden-import",
        "psutil",
        "--hidden-import",
        "win32api",
        "--hidden-import",
        "win32process",
        "--hidden-import",
        "win32con",
        "--hidden-import",
        "PIL",
        "--hidden-import",
        "chat_archive.collectors.wechat_collector",
        "--hidden-import",
        "chat_archive.collectors.qq_collector",
        "--hidden-import",
        "chat_archive.collectors.manager",
        str(entry_src),
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=True)
    exe_path = out_app_dir / "chat-archive-server.exe"
    if not exe_path.is_file():
        raise RuntimeError(f"Expected executable not found: {exe_path}")
    print(f"Backend bundle ready: {exe_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
