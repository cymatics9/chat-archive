"""Display compatibility for malformed historical QQ system notices."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3


# Read-time classification shared by reports, sender filters and message lists.
# Legacy QQ group rows used the chat number when the sender was missing. Require
# matching archive metadata, never infer this from a numeric display name alone.
MESSAGE_KIND_SQL = """CASE
    WHEN m.platform <> 'qq' OR m.msg_type = 'system' THEN m.msg_type
    WHEN m.msg_type = 'text' AND m.content_text LIKE '[通话]%'
         AND CASE WHEN json_valid(m.raw_payload_json)
                  THEN CAST(json_extract(m.raw_payload_json,'$.msg_type_raw') AS TEXT) = '19' END
         THEN 'system'
    WHEN m.msg_type = 'other' AND COALESCE(m.content_text, '') = ''
         AND m.sender_uid = (SELECT external_chat_id FROM conversations
                             WHERE id = m.conversation_id AND chat_type = 'group')
         AND CASE WHEN json_valid(m.raw_payload_json) THEN
                 CAST(json_extract(m.raw_payload_json,'$.msg_type_raw') AS TEXT) = '1'
                 AND json_extract(m.raw_payload_json,'$.sender_uin') IN ('', '0', 0)
                 AND json_extract(m.raw_payload_json,'$.direction') IN ('0', 0) END
         THEN 'system'
    ELSE m.msg_type END"""
SPEAKER_SQL = f"m.sender_uid NOT IN ('', 'SYSTEM', 'unknown') AND ({MESSAGE_KIND_SQL}) <> 'system'"

QQ_SYSTEM_NOTICE = "QQ 系统通知"
_WIRE_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffd]")
_QQ_INTERNAL_UID = re.compile(r"(?<!\w)u_[A-Za-z0-9_-]{16,}(?!\w)")
_WECHAT_ID_PREFIX = re.compile(
    r"^(?:wxid_[A-Za-z0-9_-]{4,64}|[A-Za-z0-9_.-]{4,64}@openim|v[123]_[A-Za-z0-9_+=-]{12,}@stranger|gh_[A-Za-z0-9_-]{4,64}):\r?\n"
)


def strip_wechat_group_prefix(platform: str, text: str, sender_uid: str | None = None) -> str:
    """Strip WeChat 4.x group storage prefix '<sender_wxid>:\\n' while preserving ordinary prose."""
    if platform != "wechat" or not text or ":\n" not in text and ":\r\n" not in text:
        return text
    suid = str(sender_uid or "").strip()
    if suid and suid not in ("SYSTEM", "unknown"):
        if text.startswith(suid + ":\n"):
            return text[len(suid) + 2 :]
        if text.startswith(suid + ":\r\n"):
            return text[len(suid) + 3 :]
    m = _WECHAT_ID_PREFIX.match(text)
    if m:
        return text[m.end() :]
    return text


def is_qq_notice_display_text(text: str) -> bool:
    """Accept display text, excluding binary wire data and unrendered templates."""
    stripped = text.strip()
    return bool(
        stripped
        and not _WIRE_CONTROLS.search(text)
        and not _QQ_INTERNAL_UID.search(text)
        and not stripped.startswith("<")
    )


def safe_message_text(platform: str, msg_type: str, text: str, sender_uid: str | None = None) -> str:
    if platform == "wechat" and text:
        text = strip_wechat_group_prefix(platform, text, sender_uid)
    if platform == "qq" and msg_type == "system" and text and not is_qq_notice_display_text(text):
        return QQ_SYSTEM_NOTICE
    return text


def archived_message_text(
    conn: sqlite3.Connection,
    message_id: int,
    platform: str,
    msg_type: str,
    text: str,
    sender_uid: str | None = None,
) -> str:
    """Render legacy system notices using the matching local collector snapshot, when present."""
    cleaned = strip_wechat_group_prefix(platform, text, sender_uid) if platform == "wechat" and text else text
    display = safe_message_text(platform, msg_type, cleaned, sender_uid)
    if display == cleaned:
        return display

    message = conn.execute(
        """
        SELECT a.external_uid, c.external_chat_id, c.chat_type, m.external_msg_id, m.timestamp_ms
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        JOIN accounts a ON a.id = c.account_id
        JOIN import_batches b ON b.id = m.source_batch_id
        WHERE m.id = ? AND b.source_type = 'qq_direct'
        """,
        (message_id,),
    ).fetchone()
    if message is None:
        return display

    account, chat_id, chat_type, source_id, timestamp_ms = message
    if (
        not re.fullmatch(r"[0-9]+", account or "")
        or not re.fullmatch(r"[0-9]{1,19}", source_id or "")
        or int(source_id) >= 2**63
        or int(timestamp_ms or 0) <= 0
    ):
        return display

    db_file = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), "")
    if not db_file:
        return display
    snapshot = Path(db_file).resolve().parent / "collectors" / "qq" / account / "nt_msg.db"
    if not snapshot.is_file():
        return display

    if chat_type == "group":
        table = "group_msg_table"
        chat_clause = '"40021" = ? OR CAST("40030" AS TEXT) = ?'
        chat_params = (chat_id, chat_id)
    else:
        table = "c2c_msg_table"
        chat_clause = '"40021" = ?'
        chat_params = (chat_id,)

    from chat_archive.collectors.qq_collector import decode_qq_40800

    try:
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as source:
            matches = source.execute(
                f"""
                SELECT "40800", "40011", "40013" FROM "{table}"
                WHERE "40001" = ? AND "40050" = ? AND ({chat_clause})
                LIMIT 2
                """,
                (int(source_id), int(timestamp_ms) // 1000, *chat_params),
            ).fetchall()
    except sqlite3.Error:
        return display
    if len(matches) != 1:
        return display

    blob, outer_type, direction = matches[0]
    if not isinstance(blob, bytes):
        return display
    decoded = decode_qq_40800(
        blob,
        msg_type_outer=outer_type,
        recalled_flag=outer_type == 17 and direction == 3,
    )
    if decoded.msg_type == "system" and is_qq_notice_display_text(decoded.content_text):
        return decoded.content_text
    return display
