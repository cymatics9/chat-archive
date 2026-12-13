"""Normalized internal data structures shared by all import adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

PlatformType = Literal["wechat", "qq"]
ChatType = Literal["private", "group"]
IdStability = Literal["stable", "derived", "fallback"]
MsgType = Literal[
    "text",
    "image",
    "video",
    "voice",
    "sticker",
    "file",
    "system",
    "link",
    "forward",
    "other",
]
MessageStatus = Literal["active", "recalled", "edited"]
SourceType = Literal[
    "weflow_file",
    "qce_file",
    "qce_api",
    "weflow_api",
    "wechat_direct",
    "qq_direct",
]


@dataclass(slots=True)
class NormalizedAccount:
    platform: PlatformType
    external_uid: str
    nickname: str = ""
    avatar_path: str | None = None


@dataclass(slots=True)
class NormalizedConversation:
    platform: PlatformType
    external_chat_id: str
    chat_type: ChatType
    title: str
    member_count: int = 0
    contact_remark: str = ""
    contact_nickname: str = ""
    peer_uin: str = ""


@dataclass(slots=True)
class NormalizedMember:
    platform: PlatformType
    external_uid: str
    display_name: str
    remark_name: str | None = None
    role: str = "member"


@dataclass(slots=True)
class NormalizedMediaRef:
    source_record_index: int
    resource_index: int
    media_type: str
    source_path: str | None
    expected_present: bool
    error_code: str | None = None
    expected_sha256: str | None = None
    file_size: int = 0
    source_key: str = ""


@dataclass(slots=True)
class NormalizedMessage:
    source_record_index: int
    external_msg_id: str | None
    id_stability: IdStability
    sender_uid: str
    sender_name_snapshot: str
    timestamp_ms: int
    msg_type: MsgType
    content_text: str
    reply_to_external_id: str | None
    mentions: list[dict[str, Any]]
    status: MessageStatus
    content_hash: str
    raw_payload_json: str
    media_refs: list[NormalizedMediaRef] = field(default_factory=list)


@dataclass(slots=True)
class NormalizedPackage:
    source_type: SourceType
    source_uri: str
    package_sha256: str
    account: NormalizedAccount
    conversation: NormalizedConversation
    members: list[NormalizedMember]
    messages: list[NormalizedMessage]
    window_start_ms: int | None
    window_end_ms: int | None
    orphan_files: list[str] = field(default_factory=list)
    declared_media_count: int = 0
