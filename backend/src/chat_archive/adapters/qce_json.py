"""QQChatExporter (QCE) JSON adapter."""

from __future__ import annotations

import json
import re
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

QCE_TYPE_MAP: dict[str, MsgType] = {
    "text": "text",
    "image": "image",
    "video": "video",
    "voice": "voice",
    "ptt": "voice",
    "face": "sticker",
    "market_face": "sticker",
    "type_17": "sticker",
    "file": "file",
    "system": "system",
    "json": "link",
    "xml": "link",
    "forward": "forward",
    "multiforward": "forward",
}


def _strip_part_suffix(title: str) -> str:
    return re.sub(r"_part\d+$", "", title).strip()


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


def _resolve_qce_media_path(pkg_root: Path, res: dict[str, Any]) -> Path | None:
    candidates: list[Path] = []
    local_path = res.get("localPath") or ""
    url_path = res.get("url") or ""
    if local_path:
        candidates.append((pkg_root / "resources" / local_path).resolve())
        candidates.append((pkg_root / local_path).resolve())
    if url_path:
        candidates.append((pkg_root / url_path).resolve())
    for c in candidates:
        if c.is_file():
            return c
    return None


def parse_qce_json(json_path: Path, raw: dict[str, Any] | None = None) -> NormalizedPackage:
    """Parse a QQChatExporter JSON file and associate local resources."""
    if raw is None:
        raw = json.loads(json_path.read_text(encoding="utf-8"))

    pkg_root = json_path.resolve().parent
    pkg_sha = sha256_file(json_path)

    chat_info = raw.get("chatInfo") or {}
    self_uid = str(chat_info.get("selfUin") or chat_info.get("selfUid") or "qq_owner")
    self_name = str(chat_info.get("selfName") or self_uid)
    chat_type = "group" if chat_info.get("type") == "group" else "private"
    raw_title = str(chat_info.get("name") or json_path.stem)
    title = _strip_part_suffix(raw_title)
    peer_uid = str(chat_info.get("peerUid") or title)

    account = NormalizedAccount(
        platform="qq",
        external_uid=self_uid,
        nickname=self_name,
    )

    member_map: dict[str, NormalizedMember] = {}
    if chat_info.get("selfUid") or chat_info.get("selfUin"):
        self_key = str(chat_info.get("selfUid") or chat_info.get("selfUin"))
        member_map[self_key] = NormalizedMember(
            platform="qq",
            external_uid=self_key,
            display_name=self_name,
        )

    raw_messages = raw.get("messages") or []
    messages: list[NormalizedMessage] = []
    ts_values: list[int] = []
    referenced_files: set[Path] = set()
    declared_media_count = 0

    for idx0, msg in enumerate(raw_messages):
        ext_id, stability = _classify_id(msg.get("id"))
        ts_ms = int(msg.get("timestamp") or 0)
        ts_values.append(ts_ms)

        sender = msg.get("sender") or {}
        sender_uid = str(sender.get("uid") or sender.get("uin") or "")
        sender_display = str(
            sender.get("groupCard")
            or sender.get("remark")
            or sender.get("nickname")
            or sender.get("name")
            or sender_uid
        )
        remark = sender.get("remark") or None
        if sender_uid:
            member_map[sender_uid] = NormalizedMember(
                platform="qq",
                external_uid=sender_uid,
                display_name=str(sender.get("name") or sender.get("nickname") or sender_uid),
                remark_name=str(remark) if remark else None,
            )

        content = msg.get("content") or {}
        elements = content.get("elements") or []
        raw_type = str(msg.get("type") or "text")
        msg_type: MsgType = QCE_TYPE_MAP.get(raw_type, "other")

        # If a message is purely images with empty text, mark as image for clearer stats/UI
        text_val = str(content.get("text") or "")
        if raw_type == "text" and elements and all(e.get("type") == "image" for e in elements):
            msg_type = "image"
            if not text_val:
                text_val = "[图片]"

        reply_to_id: str | None = None
        mentions: list[dict[str, Any]] = list(content.get("mentions") or [])
        extra_text_parts: list[str] = []

        for elem in elements:
            etype = elem.get("type")
            edata = elem.get("data") or {}
            if etype == "reply" and not reply_to_id:
                reply_target = edata.get("messageId") or edata.get("id") or edata.get("seq")
                if reply_target is not None:
                    reply_to_id = str(reply_target)
            elif etype == "at":
                mentions.append(
                    {
                        "uid": str(edata.get("uid") or edata.get("uin") or ""),
                        "name": str(edata.get("name") or edata.get("text") or ""),
                    }
                )
            elif etype == "json" and not text_val:
                raw_json_str = str(edata.get("content") or "")
                try:
                    parsed_card = json.loads(raw_json_str)
                    prompt = parsed_card.get("prompt") or ""
                    if prompt:
                        extra_text_parts.append(str(prompt))
                except Exception:
                    pass

        if not text_val and extra_text_parts:
            text_val = " ".join(extra_text_parts)
        elif text_val == "[JSON消息]" and extra_text_parts:
            text_val = f"[JSON消息] {' '.join(extra_text_parts)}"

        # Media resources
        media_refs: list[NormalizedMediaRef] = []
        resources = content.get("resources") or []
        for r_idx, res in enumerate(resources):
            declared_media_count += 1
            resolved = _resolve_qce_media_path(pkg_root, res)
            if resolved is not None:
                referenced_files.add(resolved)
            rel_hint = str(res.get("localPath") or res.get("url") or f"resource_{r_idx}")
            source_key = (
                str(resolved)
                if resolved is not None
                else str((pkg_root / "resources" / rel_hint).resolve())
            )
            media_refs.append(
                NormalizedMediaRef(
                    source_record_index=idx0,
                    resource_index=r_idx,
                    media_type=str(res.get("type") or "image"),
                    source_path=str(resolved) if resolved is not None else source_key,
                    expected_present=resolved is not None,
                    error_code=None if resolved is not None else "RESOURCE_FILE_MISSING",
                    expected_sha256=None,
                    file_size=int(res.get("size") or 0),
                    source_key=source_key,
                )
            )

        recalled_flag = bool(msg.get("recalled"))
        status_str = "recalled" if recalled_flag else "active"

        canonical_payload = json.dumps(msg, ensure_ascii=False, sort_keys=True)
        content_hash = sha256_text(canonical_payload)

        messages.append(
            NormalizedMessage(
                source_record_index=idx0,
                external_msg_id=ext_id,
                id_stability=stability,  # type: ignore[arg-type]
                sender_uid=sender_uid,
                sender_name_snapshot=sender_display,
                timestamp_ms=ts_ms,
                msg_type=msg_type,
                content_text=text_val,
                reply_to_external_id=reply_to_id,
                mentions=mentions,
                status=status_str,  # type: ignore[arg-type]
                content_hash=content_hash,
                raw_payload_json=canonical_payload,
                media_refs=media_refs,
            )
        )

    # Check disk orphan files under resources/
    orphan_files: list[str] = []
    res_dir = pkg_root / "resources"
    if res_dir.is_dir():
        for disk_file in sorted(p.resolve() for p in res_dir.rglob("*") if p.is_file()):
            if disk_file not in referenced_files:
                orphan_files.append(str(disk_file.relative_to(pkg_root)).replace("\\", "/"))

    members = list(member_map.values())
    peer_member = member_map.get(peer_uid)
    peer_uin_str = str(chat_info.get("peerUin") or "")
    conversation = NormalizedConversation(
        platform="qq",
        external_chat_id=peer_uid,
        chat_type=chat_type,
        title=title,
        member_count=len(members),
        contact_remark=(peer_member.remark_name or "") if peer_member else "",
        contact_nickname=peer_member.display_name if peer_member else "",
        peer_uin=peer_uin_str,
    )

    valid_ts = [t for t in ts_values if t > 0]
    return NormalizedPackage(
        source_type="qce_file",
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
