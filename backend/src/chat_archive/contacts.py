"""Stable contact identity resolution, display name priority, and backfill helpers."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

_PURE_DIGITS_RE = re.compile(r"^\d{5,}$")
_WXID_RE = re.compile(r"^wxid_[0-9A-Za-z_-]+$", re.IGNORECASE)
_QQ_UID_RE = re.compile(r"^u_[0-9A-Za-z_-]{6,}$", re.IGNORECASE)
_GROUP_FALLBACK_RE = re.compile(r"^(?:群|QQ|Chat)\s*\d+$", re.IGNORECASE)


def is_fallback_identifier_title(
    title: str,
    external_chat_id: str = "",
    peer_uin: str = "",
    platform: str = "",
) -> bool:
    """Return True if title looks like a raw platform/numeric identifier rather than a display name."""
    clean = str(title or "").strip()
    if not clean:
        return True
    low = clean.lower()
    if low in ("unknown", "未命名会话", "未命名"):
        return True
    if external_chat_id and clean == str(external_chat_id).strip():
        return True
    if peer_uin and clean == str(peer_uin).strip():
        return True
    if _PURE_DIGITS_RE.match(clean):
        return True
    if _WXID_RE.match(clean):
        return True
    if _QQ_UID_RE.match(clean):
        return True
    if _GROUP_FALLBACK_RE.match(clean):
        return True
    if platform == "wechat" and clean == "filehelper":
        return True
    return False


def resolve_display_title(
    *,
    existing_title: str = "",
    existing_remark: str = "",
    existing_nickname: str = "",
    existing_source: str = "",
    external_chat_id: str = "",
    peer_uin: str = "",
    platform: str = "",
    chat_type: str = "private",
    incoming_remark: str = "",
    incoming_nickname: str = "",
    incoming_title: str = "",
) -> tuple[str, str, str, str]:
    """Compute (best_title, merged_remark, merged_nickname, title_source) cleanly.

    Priority for display:
      1. Remark (when non-empty and not raw ID) -> source='remark'
      2. Nickname (when non-empty and not raw ID) -> source='nickname'
      3. Trusted non-fallback title (never let a numeric/ID incoming title overwrite an existing trusted title!)
      4. Fallback identifier (peer_uin > external_chat_id > any incoming/existing title) -> source='fallback'
    """
    ext_id = str(external_chat_id or "").strip()
    puin = str(peer_uin or "").strip()

    if platform == "wechat" and ext_id == "filehelper":
        return "文件传输助手", str(incoming_remark or existing_remark).strip(), "文件传输助手", "remark"

    in_rem = str(incoming_remark or "").strip()
    ex_rem = str(existing_remark or "").strip()
    best_remark = in_rem or ex_rem

    in_nick = str(incoming_nickname or "").strip()
    ex_nick = str(existing_nickname or "").strip()
    best_nickname = in_nick or ex_nick

    # Ignore fallback-looking remark/nickname if somehow populated with raw ID
    if is_fallback_identifier_title(best_remark, ext_id, puin, platform):
        valid_remark = ""
    else:
        valid_remark = best_remark

    if is_fallback_identifier_title(best_nickname, ext_id, puin, platform):
        valid_nickname = ""
    else:
        valid_nickname = best_nickname

    ex_t = str(existing_title or "").strip()
    in_t = str(incoming_title or "").strip()
    ex_trusted = bool(ex_t) and not is_fallback_identifier_title(ex_t, ext_id, puin, platform)
    in_trusted = bool(in_t) and not is_fallback_identifier_title(in_t, ext_id, puin, platform)

    if valid_remark:
        return valid_remark, best_remark, best_nickname, "remark"
    if valid_nickname:
        return valid_nickname, best_remark, best_nickname, "nickname"

    if ex_trusted and not in_trusted:
        # Protect existing human-readable title against numeric/ID overwrite
        src = existing_source if existing_source in ("remark", "nickname", "title") else "title"
        return ex_t, best_remark, best_nickname, src

    if in_trusted:
        return in_t, best_remark, best_nickname, "title"
    if ex_trusted:
        src = existing_source if existing_source in ("remark", "nickname", "title") else "title"
        return ex_t, best_remark, best_nickname, src

    fallback = (
        (f"群 {ext_id}" if chat_type == "group" and ext_id and not ext_id.startswith("群") else "")
        or (puin if chat_type == "private" and puin else "")
        or ext_id
        or in_t
        or ex_t
        or "未命名会话"
    )
    return fallback, best_remark, best_nickname, "fallback"


def backfill_conversation_contacts(
    conn: sqlite3.Connection,
    platform: str,
    profiles: list[dict[str, Any]],
    *,
    account_external_uid: str | None = None,
) -> dict[str, int]:
    """Match archived conversations strictly by stable IDs (never by nickname!) and backfill titles."""
    plat = str(platform or "").strip().lower()
    if plat not in ("wechat", "qq") or not profiles:
        return {"updated_conversations": 0, "updated_members": 0}

    acc_uid = str(account_external_uid or "").strip()
    if not acc_uid:
        return {"updated_conversations": 0, "updated_members": 0}
    arow = conn.execute(
        "SELECT id FROM accounts WHERE platform = ? AND external_uid = ? LIMIT 1",
        (plat, acc_uid),
    ).fetchone()
    if arow is None:
        return {"updated_conversations": 0, "updated_members": 0}
    acc_id = int(arow["id"])

    by_ext_id: dict[str, dict[str, str]] = {}
    by_uin: dict[str, dict[str, str]] = {}
    for p in profiles:
        ext_id = str(p.get("external_chat_id") or p.get("external_uid") or "").strip()
        puin = str(p.get("peer_uin") or "").strip()
        item = {
            "external_chat_id": ext_id,
            "peer_uin": puin,
            "remark": str(p.get("remark") or "").strip(),
            "nickname": str(p.get("nickname") or "").strip(),
            "title": str(p.get("title") or "").strip(),
        }
        if ext_id:
            by_ext_id[ext_id] = item
        if puin and not ext_id.startswith("群"):
            by_uin[puin] = item

    conv_rows = conn.execute(
        """
        SELECT id, account_id, platform, external_chat_id, chat_type,
               title, contact_remark, contact_nickname, peer_uin, title_source
        FROM conversations
        WHERE platform = ? AND account_id = ?
        """,
        (plat, acc_id),
    ).fetchall()
    updated_convs = 0
    updated_members = 0

    for c in conv_rows:
        cid = int(c["id"])
        ext_id = str(c["external_chat_id"] or "").strip()
        puin = str(c["peer_uin"] or "").strip()
        prof = by_ext_id.get(ext_id)
        if prof is None and puin:
            prof = by_uin.get(puin)
        if prof is None and ext_id in by_uin and str(c["chat_type"]) == "private":
            prof = by_uin.get(ext_id)
        if prof is None:
            continue

        merged_puin = prof["peer_uin"] or puin
        new_title, new_rem, new_nick, new_src = resolve_display_title(
            existing_title=str(c["title"] or ""),
            existing_remark=str(c["contact_remark"] or ""),
            existing_nickname=str(c["contact_nickname"] or ""),
            existing_source=str(c["title_source"] or ""),
            external_chat_id=ext_id,
            peer_uin=merged_puin,
            platform=plat,
            chat_type=str(c["chat_type"]),
            incoming_remark=prof["remark"],
            incoming_nickname=prof["nickname"],
            incoming_title=prof["title"],
        )
        if (
            new_title != c["title"]
            or new_rem != c["contact_remark"]
            or new_nick != c["contact_nickname"]
            or merged_puin != c["peer_uin"]
            or new_src != c["title_source"]
        ):
            conn.execute(
                """
                UPDATE conversations
                SET title = ?,
                    contact_remark = ?,
                    contact_nickname = ?,
                    peer_uin = ?,
                    title_source = ?
                WHERE id = ? AND platform = ? AND account_id = ?
                """,
                (new_title, new_rem, new_nick, merged_puin, new_src, cid, plat, acc_id),
            )
            updated_convs += 1

    # Also backfill conversation_members strictly scoped to this account's conversations
    for uid, prof in by_ext_id.items():
        valid_nick = "" if is_fallback_identifier_title(prof["nickname"], uid, prof["peer_uin"], plat) else prof["nickname"]
        valid_rem = "" if is_fallback_identifier_title(prof["remark"], uid, prof["peer_uin"], plat) else prof["remark"]
        best_disp = valid_nick or valid_rem
        if not best_disp and not valid_rem:
            continue
        cur = conn.execute(
            """
            UPDATE conversation_members
            SET display_name = CASE
                    WHEN ? != '' AND (
                        display_name = external_uid
                        OR display_name = ''
                        OR (? != '' AND display_name = ?)
                    ) THEN ?
                    ELSE display_name
                END,
                remark_name = CASE
                    WHEN ? != '' THEN ?
                    ELSE remark_name
                END,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE platform = ?
              AND external_uid = ?
              AND conversation_id IN (
                  SELECT id FROM conversations WHERE platform = ? AND account_id = ?
              )
              AND (
                  (? != '' AND (
                      display_name = external_uid
                      OR display_name = ''
                      OR (? != '' AND display_name = ?)
                  ))
                  OR (? != '' AND COALESCE(remark_name, '') != ?)
              )
            """,
            (
                best_disp, prof["peer_uin"], prof["peer_uin"], best_disp,
                valid_rem, valid_rem,
                plat, uid, plat, acc_id,
                best_disp, prof["peer_uin"], prof["peer_uin"],
                valid_rem, valid_rem,
            ),
        )
        updated_members += int(cur.rowcount or 0)

    conn.commit()
    return {"updated_conversations": updated_convs, "updated_members": updated_members}


def repair_cached_qq_titles(conn: sqlite3.Connection, data_dir: Path) -> int:
    """Fill legacy numeric private titles from the matching account's read-only profile cache."""
    root = data_dir / "collectors" / "qq"
    if not root.is_dir():
        return 0
    changed = 0
    for account in conn.execute("SELECT id,external_uid FROM accounts WHERE platform='qq'").fetchall():
        owner = account["external_uid"]
        if not re.fullmatch(r"[1-9][0-9]{4,14}", owner):
            continue
        path = root / owner / "profile_info.db"
        if not path.is_file():
            continue
        chats = conn.execute(
            """SELECT id,external_chat_id,title,peer_uin,contact_remark,contact_nickname
               FROM conversations WHERE platform='qq' AND account_id=? AND chat_type='private'""",
            (account["id"],),
        ).fetchall()
        try:
            profile = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
            with closing(profile):
                for chat in chats:
                    uid, old = chat["external_chat_id"], chat["title"]
                    if not is_fallback_identifier_title(old, uid, chat["peer_uin"], "qq"):
                        continue
                    row = profile.execute(
                        'SELECT [1002], [20002], [20009] FROM profile_info_v6 WHERE [1000]=? LIMIT 1', (uid,),
                    ).fetchone()
                    if not row:
                        continue
                    uin = str(row[0] or "")
                    if chat["peer_uin"] and uin and chat["peer_uin"] != uin:
                        continue
                    nick = row[1] if isinstance(row[1], str) else ""
                    remark = row[2] if isinstance(row[2], str) else ""
                    title, rem, nickname, source = resolve_display_title(
                        platform="qq", external_chat_id=uid, existing_title=old,
                        existing_nickname=chat["contact_nickname"], existing_remark=chat["contact_remark"],
                        incoming_nickname=nick, incoming_remark=remark, peer_uin=uin or chat["peer_uin"],
                    )
                    if source not in ("remark", "nickname"):
                        continue
                    with conn:
                        n = conn.execute(
                            """UPDATE conversations SET title=?,contact_remark=?,contact_nickname=?,
                               peer_uin=?,title_source=? WHERE id=? AND account_id=? AND title=?""",
                            (title, rem, nickname, uin or chat["peer_uin"], source,
                             chat["id"], account["id"], old),
                        ).rowcount
                        if n:
                            changed += n
                            conn.execute(
                                """UPDATE conversation_members SET display_name=?
                                   WHERE conversation_id=? AND external_uid=? AND platform='qq'
                                   AND display_name IN ('', ?, ?, ?)""",
                                (title, chat["id"], uid, old, uid, uin),
                            )
        except (sqlite3.Error, OSError):
            # A missing or incompatible optional cache must not block application startup.
            continue
    return changed
