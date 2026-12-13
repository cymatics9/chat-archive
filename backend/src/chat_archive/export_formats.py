"""Multi-format snapshot-consistent archive exporters (JSON, Markdown, Excel, HTML dispatch)."""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable

from openpyxl import Workbook

from chat_archive.export_html import collect_snapshot_export_data, export_portable_html
from chat_archive.time_range import LOCAL_TZ

SUPPORTED_EXPORT_FORMATS = ("html", "json", "markdown", "excel")
_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _fmt_ms_local(ts_ms: int) -> tuple[str, str]:
    if not ts_ms or int(ts_ms) <= 0:
        return "时间未知", "时间未知"
    dt = datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=LOCAL_TZ)
    return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M:%S")


def sanitize_excel_cell(value: Any) -> Any:
    """Strip XML 1.0 illegal control characters and neutralize Excel formula prefixes."""
    if value is None or isinstance(value, (int, float, bool)):
        return value
    s = _ILLEGAL_XML_RE.sub("", str(value))
    if s and s[0] in _FORMULA_PREFIXES:
        s = "'" + s
    if len(s) > 32700:
        s = s[:32700] + "..."
    return s


def export_json_bundle(
    conn: sqlite3.Connection,
    conversation_id: int,
    output_dir: Path | str,
    media_root: Path | str | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    after_report_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Export snapshot-consistent archive.json + relative media directory."""
    snap = collect_snapshot_export_data(
        conn,
        conversation_id,
        output_dir=output_dir,
        media_root=media_root,
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
        after_report_hook=after_report_hook,
    )
    out = Path(output_dir)
    out_file = out / "archive.json"
    payload = {
        "schema_version": 1,
        "conversation": snap["conversation"],
        "time_range": snap["time_range"],
        "report": snap["report"],
        "messages": snap["messages"],
    }
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "format": "json",
        "output_dir": str(out.resolve()),
        "primary_file": str(out_file.resolve()),
        "conversation_id": conversation_id,
        "time_range": snap["time_range"],
        "message_count": len(snap["messages"]),
        "copied_media_files": snap["copied_media_files"],
        "missing_media_refs": snap["missing_media_refs"],
    }


def export_markdown_bundle(
    conn: sqlite3.Connection,
    conversation_id: int,
    output_dir: Path | str,
    media_root: Path | str | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    after_report_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Export snapshot-consistent archive.md grouped by UTC+08:00 date with relative media links."""
    snap = collect_snapshot_export_data(
        conn,
        conversation_id,
        output_dir=output_dir,
        media_root=media_root,
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
        after_report_hook=after_report_hook,
    )
    conv = snap["conversation"]
    tr = snap["time_range"]
    report = snap["report"]
    summary = report["summary"]
    out = Path(output_dir)
    out_file = out / "archive.md"

    with out_file.open("w", encoding="utf-8") as f:
        f.write(f"# {conv['title']} ({conv['platform']} / {conv['chat_type']})\n\n")
        f.write(f"- 统计时间范围: `{tr.get('label', '全时段')}`\n")
        f.write(f"- 消息总数: `{summary.get('total_messages', 0)}` | 活跃天数: `{summary.get('active_days', 0)}` | 总字符数: `{summary.get('total_chars', 0)}`\n")
        f.write(f"- 引用 / @: `{summary.get('reply_count', 0)}` / `{summary.get('mention_count', 0)}`\n\n")

        top_words = report.get("top_words") or []
        if top_words:
            f.write("## 高频词 Top 10\n\n")
            f.write("| 词语 | 频次 |\n|---|---|\n")
            for w in top_words[:10]:
                f.write(f"| {w['word']} | {w['count']} |\n")
            f.write("\n")

        rank_list = (report.get("rankings") or {}).get("dragon_king") or []
        if rank_list:
            f.write("## 活跃发送者 Top 10\n\n")
            f.write("| 发送者 | 消息数 | 字符数 |\n|---|---|---|\n")
            for r in rank_list[:10]:
                f.write(f"| {r['display_name']} | {r['message_count']} | {r['char_count']} |\n")
            f.write("\n")

        f.write("## 聊天记录\n\n")
        cur_date = None
        for m in snap["messages"]:
            d_str, dt_str = _fmt_ms_local(int(m["timestamp_ms"]))
            if d_str != cur_date:
                cur_date = d_str
                f.write(f"### {d_str}\n\n")
            text_clean = (m.get("content_text") or "").replace("\r\n", "\n")
            f.write(f"- **[{dt_str}] {m['sender_name']}** (`{m['msg_type']}`): {text_clean}\n")
            for med in m.get("media") or []:
                rp = med.get("rel_path")
                if rp:
                    if str(med.get("media_type")) in ("image", "sticker"):
                        f.write(f"  - ![{med.get('media_type')}]({rp})\n")
                    else:
                        f.write(f"  - [{med.get('media_type')}]({rp})\n")
                else:
                    f.write(f"  - *(媒体缺失: {med.get('error') or 'NOT_FOUND'})*\n")

    return {
        "format": "markdown",
        "output_dir": str(out.resolve()),
        "primary_file": str(out_file.resolve()),
        "conversation_id": conversation_id,
        "time_range": tr,
        "message_count": len(snap["messages"]),
        "copied_media_files": snap["copied_media_files"],
        "missing_media_refs": snap["missing_media_refs"],
    }


def export_excel_bundle(
    conn: sqlite3.Connection,
    conversation_id: int,
    output_dir: Path | str,
    media_root: Path | str | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    after_report_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Export snapshot-consistent streaming archive.xlsx (write_only) + relative media."""
    snap = collect_snapshot_export_data(
        conn,
        conversation_id,
        output_dir=output_dir,
        media_root=media_root,
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
        after_report_hook=after_report_hook,
    )
    conv = snap["conversation"]
    tr = snap["time_range"]
    report = snap["report"]
    summary = report["summary"]

    out = Path(output_dir)
    out_file = out / "archive.xlsx"

    wb = Workbook(write_only=True)
    ws_ov = wb.create_sheet("Overview")
    ws_ov.append(["Field", "Value"])
    for k, v in (
        ("Conversation ID", conv["id"]),
        ("Title", conv["title"]),
        ("Platform", conv["platform"]),
        ("Chat Type", conv["chat_type"]),
        ("Time Range", tr.get("label")),
        ("Total Messages", summary.get("total_messages", 0)),
        ("Active Days", summary.get("active_days", 0)),
        ("Total Chars", summary.get("total_chars", 0)),
        ("Participants", summary.get("participant_count", 0)),
        ("Copied Media Files", snap["copied_media_files"]),
        ("Missing Media Refs", snap["missing_media_refs"]),
    ):
        ws_ov.append([sanitize_excel_cell(k), sanitize_excel_cell(v)])

    ws_msg = wb.create_sheet("Messages")
    ws_msg.append(
        ["message_id", "local_time", "timestamp_ms", "sender_uid", "sender_name", "msg_type", "status", "content_text", "media_rel_paths"]
    )
    ws_med = wb.create_sheet("Media")
    ws_med.append(["message_id", "media_type", "download_status", "file_size", "sha256", "rel_path", "error"])

    for m in snap["messages"]:
        _, dt_str = _fmt_ms_local(int(m["timestamp_ms"]))
        med_list = m.get("media") or []
        rel_joined = "; ".join(str(md.get("rel_path") or md.get("error") or "") for md in med_list)
        ws_msg.append(
            [
                m["id"],
                dt_str,
                m["timestamp_ms"],
                sanitize_excel_cell(m["sender_uid"]),
                sanitize_excel_cell(m["sender_name"]),
                sanitize_excel_cell(m["msg_type"]),
                sanitize_excel_cell(m["status"]),
                sanitize_excel_cell(m["content_text"]),
                sanitize_excel_cell(rel_joined),
            ]
        )
        for md in med_list:
            ws_med.append(
                [
                    m["id"],
                    sanitize_excel_cell(md.get("media_type")),
                    sanitize_excel_cell(md.get("download_status")),
                    int(md.get("file_size") or 0),
                    sanitize_excel_cell(md.get("sha256") or ""),
                    sanitize_excel_cell(md.get("rel_path") or ""),
                    sanitize_excel_cell(md.get("error") or ""),
                ]
            )

    wb.save(str(out_file))
    return {
        "format": "excel",
        "output_dir": str(out.resolve()),
        "primary_file": str(out_file.resolve()),
        "conversation_id": conversation_id,
        "time_range": tr,
        "message_count": len(snap["messages"]),
        "copied_media_files": snap["copied_media_files"],
        "missing_media_refs": snap["missing_media_refs"],
    }


def export_conversation(
    conn: sqlite3.Connection,
    conversation_id: int,
    output_dir: Path | str,
    fmt: str = "html",
    media_root: Path | str | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    after_report_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Dispatch conversation export across html / json / markdown / excel."""
    norm_fmt = str(fmt or "html").strip().lower()
    if norm_fmt == "md":
        norm_fmt = "markdown"
    elif norm_fmt == "xlsx":
        norm_fmt = "excel"

    exporters = {
        "html": export_portable_html,
        "json": export_json_bundle,
        "markdown": export_markdown_bundle,
        "excel": export_excel_bundle,
    }
    fn = exporters.get(norm_fmt)
    if fn is None:
        raise ValueError(f"Unsupported export format '{fmt}'; expected one of {SUPPORTED_EXPORT_FORMATS}")
    return fn(
        conn,
        conversation_id,
        output_dir,
        media_root=media_root,
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
        after_report_hook=after_report_hook,
    )
