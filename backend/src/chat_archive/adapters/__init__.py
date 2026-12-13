"""Adapters registry and common helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chat_archive.adapters.qce_json import parse_qce_json
from chat_archive.adapters.weflow_chatlab import parse_weflow_chatlab
from chat_archive.models import IdStability, NormalizedPackage


def classify_external_id(raw_id: Any) -> tuple[str | None, IdStability]:
    """Classify an external message id as stable, derived, or fallback."""
    if raw_id is None:
        return None, "fallback"
    s = str(raw_id).strip()
    if not s:
        return None, "fallback"
    if s.isdigit():
        return s, "stable"
    if s.startswith("msg-"):
        return s, "derived"
    return s, "stable"


def discover_package_json_files(path: Path) -> list[Path]:
    """Locate primary export JSON files from a file or directory path.

    Explicitly ignores .alpha-export.json (which can point to stale filenames)
    and *.media-manifest.json files.
    """
    if path.is_file():
        if path.name.endswith(".media-manifest.json") or path.name.startswith("."):
            return []
        return [path]
    if not path.is_dir():
        raise FileNotFoundError(f"Import path does not exist: {path}")

    found: list[Path] = []
    for p in sorted(path.rglob("*.json")):
        if p.name.endswith(".media-manifest.json") or p.name.startswith("."):
            continue
        # Only pick JSON files that are recognized WeFlow ChatLab or QCE exports
        try:
            with p.open("r", encoding="utf-8") as f:
                head = f.read(4096)
            if '"chatlab"' in head or '"QQChatExporter"' in head:
                found.append(p)
        except OSError:
            continue
    return found


def parse_export_file(json_path: Path) -> NormalizedPackage:
    """Auto-detect export format by JSON structure and parse into NormalizedPackage."""
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if "chatlab" in raw:
        return parse_weflow_chatlab(json_path, raw)
    if (raw.get("metadata") or {}).get("name") == "QQChatExporter":
        return parse_qce_json(json_path, raw)
    raise ValueError(f"Unrecognized export format in {json_path}")
