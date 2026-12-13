"""WeFlow alpha-engine ChatLab JSON adapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chat_archive.db import sha256_file, sha256_text
from chat_archive.models import (
    MsgType,
    NormalizedAccount,
    NormalizedConversation,
    NormalizedMediaRef,
    NormalizedMember,
    NormalizedMessage,
    NormalizedPackage,
)

# ChatLab MessageType numeric enum -> v2 normalized enum
CHATLAB_TYPE_MAP: dict[int, MsgType] = {
    0: "text",
    1: "image",
    2: "voice",
    3: "video",
    4: "file",
    5: "sticker",
    7: "link",
    8: "link",       # location -> link/other; keep searchable text
    20: "other",     # red_packet
    21: "other",     # transfer
    22: "system",    # poke
    23: "other",     # call
    24: "link",      # share / mini-program
    25: "text",      # reply
    26: "forward",
    27: "other",     # contact
    80: "system",
    81: "system",    # recall notice
    99: "other",
}


def _classify_id(raw_id: Any) -> tuple[str | None, str]:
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


def _find_manifest_path(json_path: Path) -> Path | None:
    exact = json_path.with_name(json_path.name + ".media-manifest.json")
    if exact.is_file():
        return exact
    candidates = sorted(json_path.parent.glob("*.media-manifest.json"))
    return candidates[0] if candidates else None


def parse_weflow_chatlab(json_path: Path, raw: dict[str, Any] | None = None) -> NormalizedPackage:
    """Parse a WeFlow ChatLab JSON export and its optional media manifest."""
    if raw is None:
        raw = json.loads(json_path.read_text(encoding="utf-8"))

    pkg_root = json_path.resolve().parent
    pkg_sha = sha256_file(json_path)

    meta = raw.get("meta") or {}
    owner_id = str(meta.get("ownerId") or "")
    chat_type = "group" if meta.get("type") == "group" else "private"
    title = str(meta.get("name") or json_path.stem)

    raw_members = raw.get("members") or []
    members: list[NormalizedMember] = []
    owner_nickname = ""
    peer_uid = ""
    for mem in raw_members:
        pid = str(mem.get("platformId") or "")
        aname = str(mem.get("accountName") or "")
        if not pid:
            continue
        if pid == owner_id and aname:
            owner_nickname = aname
        elif pid != owner_id and not peer_uid and pid not in ("unknown", "SYSTEM"):
            peer_uid = pid
        members.append(
            NormalizedMember(
                platform="wechat",
                external_uid=pid,
                display_name=aname or pid,
            )
        )

    if chat_type == "group":
        external_chat_id = str(meta.get("groupId") or peer_uid or title)
    else:
        external_chat_id = str(peer_uid or meta.get("groupId") or title)

    account = NormalizedAccount(
        platform="wechat",
        external_uid=owner_id or "wechat_owner",
        nickname=owner_nickname or owner_id,
    )
    conversation = NormalizedConversation(
        platform="wechat",
        external_chat_id=external_chat_id,
        chat_type=chat_type,
        title=title,
        member_count=len(members),
    )

    # Index media manifest items by 1-based message index inside THIS package
    manifest_by_index: dict[int, list[dict[str, Any]]] = {}
    referenced_abs_paths: set[Path] = set()
    manifest_path = _find_manifest_path(json_path)
    declared_media_count = 0
    if manifest_path is not None:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        items = manifest.get("items") or []
        declared_media_count = len(items)
        for item in items:
            idx1 = int(item.get("message_index_1based") or 0)
            manifest_by_index.setdefault(idx1, []).append(item)
            rel = item.get("relative_path") or ""
            if item.get("status") == "included" and rel:
                resolved = (pkg_root / rel).resolve()
                if resolved.is_file():
                    referenced_abs_paths.add(resolved)

    # Detect disk orphan files under media/
    orphan_files: list[str] = []
    media_dir = pkg_root / "media"
    if media_dir.is_dir():
        for disk_file in sorted(p.resolve() for p in media_dir.rglob("*") if p.is_file()):
            if disk_file not in referenced_abs_paths:
                orphan_files.append(str(disk_file.relative_to(pkg_root)).replace("\\", "/"))

    raw_messages = raw.get("messages") or []
    messages: list[NormalizedMessage] = []
    ts_values: list[int] = []

    for idx0, msg in enumerate(raw_messages):
        idx1 = idx0 + 1
        ext_id, stability = _classify_id(msg.get("platformMessageId"))
        ts_sec = int(msg.get("timestamp") or 0)
        ts_ms = ts_sec * 1000 if ts_sec < 10_000_000_000 else ts_sec
        ts_values.append(ts_ms)

        raw_type = int(msg.get("type") if msg.get("type") is not None else 99)
        msg_type: MsgType = CHATLAB_TYPE_MAP.get(raw_type, "other")

        content_val = msg.get("content")
        content_text = "" if content_val is None else str(content_val)
        if not content_text and msg_type == "image":
            content_text = "[图片]"

        canonical_payload = json.dumps(msg, ensure_ascii=False, sort_keys=True)
        content_hash = sha256_text(canonical_payload)

        media_refs: list[NormalizedMediaRef] = []
        for item in manifest_by_index.get(idx1, []):
            rel = item.get("relative_path") or ""
            status = item.get("status") or ""
            resolved = (pkg_root / rel).resolve() if rel else None
            present = bool(status == "included" and resolved is not None and resolved.is_file())
            source_key = (
                str(resolved)
                if resolved is not None
                else str(item.get("source_ref") or f"weflow:{pkg_sha}:{idx1}:{item.get('resource_index', 0)}")
            )
            media_refs.append(
                NormalizedMediaRef(
                    source_record_index=idx0,
                    resource_index=int(item.get("resource_index") or 0),
                    media_type=str(item.get("media_kind") or msg_type or "image"),
                    source_path=str(resolved) if resolved is not None else None,
                    expected_present=present,
                    error_code=str(item.get("error_code") or "") or (None if present else "MEDIA_MISSING"),
                    expected_sha256=str(item.get("sha256") or "") or None,
                    file_size=int(item.get("size_bytes") or 0),
                    source_key=source_key,
                )
            )

        status_str = "active"
        if raw_type == 81 or ("撤回了一条消息" in content_text and msg_type == "system"):
            status_str = "recalled"

        messages.append(
            NormalizedMessage(
                source_record_index=idx0,
                external_msg_id=ext_id,
                id_stability=stability,  # type: ignore[arg-type]
                sender_uid=str(msg.get("sender") or ""),
                sender_name_snapshot=str(msg.get("accountName") or msg.get("sender") or ""),
                timestamp_ms=ts_ms,
                msg_type=msg_type,
                content_text=content_text,
                reply_to_external_id=str(msg.get("replyToMessageId")) if msg.get("replyToMessageId") else None,
                mentions=[],
                status=status_str,  # type: ignore[arg-type]
                content_hash=content_hash,
                raw_payload_json=canonical_payload,
                media_refs=media_refs,
            )
        )

    valid_ts = [t for t in ts_values if t > 0]
    return NormalizedPackage(
        source_type="weflow_file",
        source_uri=str(json_path.resolve()),
        package_sha256=pkg_sha,
        account=account,
        conversation=conversation,
        members=members,
        messages=messages,
        window_start_ms=min(valid_ts) if valid_ts else None,
        window_end_ms=max(valid_ts) if valid_ts else None,
        orphan_files=orphan_files,
        declared_media_count=declared_media_count,
    )
