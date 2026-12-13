"""Read-only standalone WeChat 4.x collector powered by wechatauto-replica (Apache-2.0).

Strictly read-only with respect to official Weixin.exe and xwechat_files:
- Extracts SQLCipher keys and image cfg_dword seed using WeChatDB into
  <data_dir>/collectors/wechat/<account>/.
- Decrypts shard databases and .dat media into chat-archive's private directory.
- Never prints or logs keys, wxids, contact names, or message contents.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

import psutil

from chat_archive.db import sha256_text
from chat_archive.message_text import strip_wechat_group_prefix
from chat_archive.models import (
    MsgType,
    NormalizedAccount,
    NormalizedConversation,
    NormalizedMediaRef,
    NormalizedMember,
    NormalizedMessage,
    NormalizedPackage,
)

_WECHAT_MEDIA_LOCAL_TYPES = {3, 34, 43}
_SYSTEM_USER_PREFIXES = ("gh_", "fmessage", "medianote", "floatbottle", "brandsessionholder", "newsapp", "weibo", "qqmail")
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _import_wechatauto():
    """Import wechatauto lazily without letting it overwrite or close sys.stdout/sys.stderr."""
    orig_out, orig_err = sys.stdout, sys.stderr
    try:
        if "wechatauto.db" not in sys.modules or "wechatauto.media" not in sys.modules:
            sys.stdout = io.StringIO()
            sys.stderr = io.StringIO()
        from wechatauto.db import WeChatDB, auto_detect_db_dir
        from wechatauto.media import MediaDownloader

        return WeChatDB, auto_detect_db_dir, MediaDownloader
    finally:
        sys.stdout = orig_out
        sys.stderr = orig_err


class WeChatCollectorError(RuntimeError):
    """Raised when the standalone WeChat collector cannot connect or extract."""


def _mask_uid(uid: str) -> str:
    s = str(uid or "").strip()
    if len(s) <= 4:
        return "***"
    return f"{s[:4]}***{s[-2:]} (len={len(s)})"


def _detect_weixin_process() -> tuple[bool, str | None]:
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            if (proc.info.get("name") or "").lower() != "weixin.exe":
                continue
            exe = proc.info.get("exe")
            if exe and Path(exe).is_file():
                try:
                    from win32api import GetFileVersionInfo  # type: ignore

                    info = GetFileVersionInfo(str(exe), "\\")
                    ms = info["FileVersionMS"]
                    ls = info["FileVersionLS"]
                    return True, f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
                except Exception:
                    return True, None
            return True, None
        except Exception:
            continue
    return False, None


def detect_wechat_runtime() -> dict[str, Any]:
    """Inspect running Weixin.exe and xwechat_files/db_storage path without side effects."""
    wx_running, wx_ver = _detect_weixin_process()
    try:
        _, auto_detect_db_dir, _ = _import_wechatauto()
        db_dir = auto_detect_db_dir()
    except Exception:
        db_dir = None
    has_db = bool(db_dir and os.path.isdir(db_dir))
    account_name = ""
    if has_db and db_dir:
        db_p = Path(db_dir)
        if db_p.name == "db_storage":
            account_name = db_p.parent.name
        else:
            def _db_storage_mtime(acct_dir: Path) -> float:
                st_dir = acct_dir / "db_storage"
                best = st_dir.stat().st_mtime
                try:
                    for root_p, _, files in os.walk(st_dir):
                        for fn in files:
                            if fn.endswith(".db") or fn.endswith(".db-wal"):
                                try:
                                    mt = os.path.getmtime(os.path.join(root_p, fn))
                                    if mt > best:
                                        best = mt
                                except OSError:
                                    pass
                except OSError:
                    pass
                return best

            cands = sorted(
                (
                    d
                    for d in db_p.iterdir()
                    if d.is_dir() and (d / "db_storage").is_dir()
                ),
                key=_db_storage_mtime,
                reverse=True,
            )
            account_name = cands[0].name if cands else db_p.name
    return {
        "weixin_running": wx_running,
        "weixin_version": wx_ver,
        "db_storage_detected": has_db,
        "db_dir": str(db_dir) if has_db and db_dir else None,
        "account_name": account_name,
        "account_masked": _mask_uid(account_name) if account_name else None,
    }


def _strip_xml_text(raw: str) -> str:
    return re.sub(r"\s+", " ", _TAG_STRIP_RE.sub("", raw or "")).strip()


def _parse_wechat_content(local_type: int, raw_content: Any, compress_content: Any) -> tuple[MsgType, str, str | None, bool, int]:
    """Decode WeChat 4.x local_type + content/compress_content into normalized MsgType & readable text."""
    WeChatDB, _, _ = _import_wechatauto()
    base_type = int(local_type) & 0xFFFFFFFF
    sub_type = int(local_type) >> 32
    mtype_label = WeChatDB._msg_type_name(local_type)

    text_val = ""
    if isinstance(raw_content, bytes):
        text_val = WeChatDB._friendly_content(raw_content, mtype_label)
    elif raw_content is not None:
        text_val = str(raw_content).strip()

    if (not text_val or text_val == f"[{mtype_label}]") and isinstance(compress_content, bytes) and compress_content:
        cc_txt = WeChatDB._friendly_content(compress_content, mtype_label)
        if cc_txt and cc_txt != f"[{mtype_label}]":
            text_val = cc_txt

    recalled = False
    reply_to_id: str | None = None
    app_type = sub_type

    if base_type == 1:
        return "text", text_val, None, False, app_type
    if base_type == 3:
        return "image", "[图片]", None, False, app_type
    if base_type == 34:
        return "voice", "[语音]", None, False, app_type
    if base_type in (43, 62):
        return "video", "[视频]", None, False, app_type
    if base_type == 47 or (base_type & 0xFFFF) == 11000:
        return "sticker", "[表情]", None, False, app_type
    if base_type in (10000, 10002):
        cleaned = text_val
        if "<revokemsg" in cleaned or "<replacemsg" in cleaned:
            m = re.search(r"<replacemsg>\s*(?:<!\[CDATA\[(.*?)\]\]>|([^<]*))\s*</replacemsg>", cleaned, re.DOTALL)
            if m:
                cleaned = (m.group(1) or m.group(2) or "").strip()
            else:
                cleaned = _strip_xml_text(cleaned)
        elif "<" in cleaned and ">" in cleaned:
            cleaned = _strip_xml_text(cleaned)
        if "撤回了一条消息" in cleaned:
            recalled = True
        return "system", cleaned or "[系统消息]", None, recalled, app_type

    if base_type == 49:
        xml_str = text_val
        # Group messages often prepend "<sender_wxid>:\n<msg>..."
        if ":\n<msg" in xml_str:
            xml_str = xml_str.split(":\n", 1)[1]
        elif ":\n<?xml" in xml_str:
            xml_str = xml_str.split(":\n", 1)[1]
        msg_start = xml_str.find("<msg")
        if msg_start >= 0:
            xml_candidate = xml_str[msg_start:]
            msg_end = xml_candidate.rfind("</msg>")
            if msg_end >= 0:
                xml_candidate = xml_candidate[: msg_end + len("</msg>")]
            try:
                root = ET.fromstring(xml_candidate)
                appmsg = root.find("appmsg")
                if appmsg is not None:
                    type_el = appmsg.find("type")
                    if type_el is not None and (type_el.text or "").strip().isdigit():
                        app_type = int((type_el.text or "").strip())
                    title = (appmsg.findtext("title") or "").strip()
                    des = (appmsg.findtext("des") or "").strip()
                    refermsg = appmsg.find("refermsg")
                    if refermsg is not None:
                        svrid = (refermsg.findtext("svrid") or "").strip()
                        if svrid and svrid != "0":
                            reply_to_id = svrid
                    if app_type == 57:
                        return "text", title or "[引用回复]", reply_to_id, False, app_type
                    if app_type == 6:
                        return "file", f"[文件: {title}]" if title else "[文件]", None, False, app_type
                    if app_type == 19:
                        return "forward", f"[合并转发] {title}".strip() if title else "[合并转发]", None, False, app_type
                    if app_type in (4, 5, 33, 36, 51, 63, 74):
                        summary = title or des or "[链接/小程序]"
                        return "link", summary, None, False, app_type
                    if title:
                        return "link", title, reply_to_id, False, app_type
            except Exception:
                pass
        cleaned = _strip_xml_text(xml_str)
        return "link", cleaned or "[应用消息]", reply_to_id, False, app_type

    if base_type in (48, 50):
        return ("link" if base_type == 48 else "other"), text_val or f"[{mtype_label}]", None, False, app_type

    return "other", text_val or f"[{mtype_label}]", None, False, app_type


class WeChatCollectorService:
    """Stateful read-only WeChat 4.x collector bound to a chat-archive data_dir."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.cache_root = self.data_dir / "collectors" / "wechat"
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self._db: Any = None
        self._dl: Any = None
        self._last_info: dict[str, Any] = {}
        self._connect_lock = threading.Lock()

    def _account_dir(self, account_name: str) -> Path:
        safe = re.sub(r"[^0-9A-Za-z_-]", "_", account_name) or "default"
        d = self.cache_root / safe
        (d / "workdir").mkdir(parents=True, exist_ok=True)
        return d

    def _try_existing_account_dir(self, account_name: str) -> Path | None:
        if account_name:
            d = self._account_dir(account_name)
            if (d / "keys.json").is_file():
                return d
            norm_wxid = re.sub(r"_[A-Za-z0-9]{4}$", "", account_name)
            for cand in sorted(self.cache_root.iterdir()):
                if not cand.is_dir() or not (cand / "keys.json").is_file():
                    continue
                meta_p = cand / "account_meta.json"
                if meta_p.is_file():
                    try:
                        meta = json.loads(meta_p.read_text(encoding="utf-8"))
                        if meta.get("account") == account_name or meta.get("wxid") == norm_wxid:
                            return cand
                    except Exception:
                        pass
        for cand in sorted(self.cache_root.iterdir()):
            if cand.is_dir() and (cand / "keys.json").is_file():
                return cand
        return None

    def active_contact_db(self, owner_wxid: str) -> Path | None:
        if self._db is None:
            return None
        db_wxid = str(getattr(self._db, "wxid", "") or "").strip()
        if owner_wxid and db_wxid and db_wxid != owner_wxid:
            return None
        wd = getattr(self._db, "workdir", None)
        if not wd:
            return None
        cdb = Path(str(wd)) / "contact__contact.db"
        return cdb if cdb.is_file() else None

    def detect_status(self) -> dict[str, Any]:
        rt = detect_wechat_runtime()
        cdir = self._try_existing_account_dir(rt.get("account_name") or "")
        connected = self._db is not None or cdir is not None
        return {
            "platform": "wechat",
            "available": bool(rt["db_storage_detected"]),
            "client_running": bool(rt["weixin_running"]),
            "client_version": rt["weixin_version"],
            "connected": connected,
            "account_masked": rt["account_masked"],
            "self_name": self._last_info.get("self_name") or "",
            "private_count": int(self._last_info.get("private_count") or 0),
            "group_count": int(self._last_info.get("group_count") or 0),
        }

    def connect(self, force_refresh: bool = False) -> dict[str, Any]:
        with self._connect_lock:
            return self._connect_locked(force_refresh=force_refresh)

    def _connect_locked(self, force_refresh: bool = False) -> dict[str, Any]:
        rt = detect_wechat_runtime()
        if not rt["db_storage_detected"] or not rt["db_dir"]:
            raise WeChatCollectorError("未检测到电脑版微信数据目录（请先启动并登录电脑版微信 4.x）")
        account = rt["account_name"] or "default"
        existing = None if force_refresh else self._try_existing_account_dir(account)
        adir = existing if existing is not None else self._account_dir(account)
        keys_file = adir / "keys.json"
        workdir = adir / "workdir"
        workdir.mkdir(parents=True, exist_ok=True)
        media_tmp = adir / "_staging_default"
        media_tmp.mkdir(parents=True, exist_ok=True)

        if force_refresh:
            self._db = None
            self._dl = None
            if keys_file.is_file():
                keys_file.unlink()
            if workdir.exists():
                shutil.rmtree(workdir, ignore_errors=True)
            workdir.mkdir(parents=True, exist_ok=True)

        if self._db is None or force_refresh:
            try:
                WeChatDB, _, MediaDownloader = _import_wechatauto()
                db = WeChatDB(
                    db_dir=rt["db_dir"],
                    keys_file=str(keys_file),
                    workdir=str(workdir),
                )
                keys = getattr(db, "_keys", None) or db.extract_keys()
                if not keys:
                    raise WeChatCollectorError(
                        "未能提取微信数据库密钥，请确保电脑版微信已登录并处于运行状态后重试"
                    )
                dl = MediaDownloader(db, save_dir=str(media_tmp), cfg_dword=db.cfg_dword)
                self._db = db
                self._dl = dl
                try:
                    real_wxid = str(getattr(db, "wxid", "") or "").strip()
                    real_acct = str(getattr(db, "account", "") or account).strip()
                    if real_wxid:
                        meta_path = Path(str(db.workdir)).parent / "account_meta.json"
                        meta_path.write_text(
                            json.dumps({"wxid": real_wxid, "account": real_acct}, ensure_ascii=False),
                            encoding="utf-8",
                        )
                except OSError:
                    pass
            except WeChatCollectorError:
                raise
            except Exception as exc:
                raise WeChatCollectorError(f"连接电脑版微信失败（请确认微信已运行并登录）: {exc}") from exc

        assert self._db is not None
        self_info = self._db.get_self_info()
        self_name = str(self_info.get("nick_name") or self_info.get("remark") or self._db.wxid)
        sessions = self.list_sessions()
        priv_cnt = sum(1 for s in sessions if s["chat_type"] == "private")
        grp_cnt = sum(1 for s in sessions if s["chat_type"] == "group")

        info = {
            "platform": "wechat",
            "connected": True,
            "client_running": bool(rt["weixin_running"]),
            "client_version": rt["weixin_version"],
            "self_wxid_masked": _mask_uid(self._db.wxid),
            "account_masked": rt["account_masked"],
            "self_name": self_name,
            "private_count": priv_cnt,
            "group_count": grp_cnt,
        }
        self._last_info = info
        return info

    def _ensure_connected(self) -> tuple[Any, Any]:
        if self._db is None or self._dl is None:
            self.connect(force_refresh=False)
        assert self._db is not None and self._dl is not None
        return self._db, self._dl

    def _load_contact_profiles(self, db: Any) -> dict[str, dict[str, str]]:
        profiles: dict[str, dict[str, str]] = {}
        for rel, path, _ in getattr(db, "_db_files", ()):
            if os.path.basename(path) != "contact.db":
                continue
            c = db._open(rel)
            try:
                for u, n, r in c.execute("SELECT username, nick_name, remark FROM contact").fetchall():
                    uid = str(u or "").strip()
                    if not uid:
                        continue
                    profiles[uid] = {
                        "external_chat_id": uid,
                        "nickname": str(n or "").strip(),
                        "remark": str(r or "").strip(),
                    }
            except Exception:
                pass
            finally:
                c.close()
            break
        return profiles

    def get_contact_profiles(self) -> list[dict[str, str]]:
        db, _dl = self._ensure_connected()
        return list(self._load_contact_profiles(db).values())

    def list_sessions(self, query: str = "", chat_type: str = "all") -> list[dict[str, Any]]:
        db, _dl = self._ensure_connected()
        raw_chats = db.list_message_chats()
        sess_map = {s["username"]: s for s in db.get_sessions(limit=500)}
        grp_map = {g["username"]: g for g in db.get_groups()}
        nicks = db.nickname_map()
        profiles = self._load_contact_profiles(db)

        items: list[dict[str, Any]] = []
        for ch in raw_chats:
            uname = str(ch.get("username") or "").strip()
            if not uname or uname == ch.get("md5") or uname.startswith(_SYSTEM_USER_PREFIXES):
                continue
            is_group = "@chatroom" in uname
            ctype = "group" if is_group else "private"
            if chat_type != "all" and ctype != chat_type:
                continue
            gmeta = grp_map.get(uname) or {}
            smeta = sess_map.get(uname) or {}
            prof = profiles.get(uname) or {}
            remark = prof.get("remark") or ""
            nickname = prof.get("nickname") or ""
            if is_group:
                title = str(gmeta.get("name") or remark or ch.get("name") or nickname or nicks.get(uname) or uname).strip()
            else:
                title = str(remark or nickname or ch.get("name") or nicks.get(uname) or uname).strip()
            if uname == "filehelper" and (not title or title == uname):
                title = "文件传输助手"
            last_sec = int(smeta.get("last_time") or 0)
            items.append(
                {
                    "platform": "wechat",
                    "external_chat_id": uname,
                    "chat_type": ctype,
                    "title": title,
                    "nickname": nickname,
                    "remark": remark,
                    "message_count": int(ch.get("message_count") or 0),
                    "last_time_ms": last_sec * 1000 if last_sec > 0 else 0,
                    "member_count": int(gmeta.get("member_count") or (2 if not is_group else 0)),
                }
            )

        q = query.strip().lower()
        if q:
            items = [
                it
                for it in items
                if q in it["title"].lower()
                or q in it["external_chat_id"].lower()
                or q in it.get("nickname", "").lower()
                or q in it.get("remark", "").lower()
            ]
        items.sort(key=lambda x: (x["last_time_ms"], x["message_count"]), reverse=True)
        return items

    def build_normalized_package(
        self,
        external_chat_id: str,
        chat_type: str,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        include_media: bool = True,
        media_types: list[str] | None = None,
        title_hint: str | None = None,
        limit: int | None = None,
        media_staging_dir: Path | None = None,
        progress_cb: Callable[..., None] | None = None,
    ) -> NormalizedPackage:
        db, dl = self._ensure_connected()
        is_group = chat_type == "group" or "@chatroom" in external_chat_id
        self_info = db.get_self_info()
        self_uid = str(db.wxid or "wechat_owner")
        self_name = str(self_info.get("nick_name") or self_info.get("remark") or self_uid)
        nicks = db.nickname_map()
        profiles = self._load_contact_profiles(db)
        grp_map = {g["username"]: g for g in db.get_groups()} if is_group else {}

        where_clauses: list[str] = []
        params: list[Any] = []
        if start_ms is not None:
            where_clauses.append("create_time >= ?")
            params.append(int(start_ms) // 1000)
        if end_ms is not None:
            where_clauses.append("create_time <= ?")
            params.append(int(end_ms) // 1000)
        sql_ext = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        def _query(tables: Any) -> tuple[list[Any], dict[str, dict[int, str]]]:
            if limit is not None and limit > 0:
                rows = db._shard_rows(
                    tables,
                    sql_ext,
                    tuple(params),
                    order_ext=db._MSG_ORDER_DESC,
                    per_shard_limit=int(limit),
                )
            else:
                rows = db._shard_rows(
                    tables,
                    sql_ext,
                    tuple(params),
                    order_ext="ORDER BY sort_seq ASC, local_id ASC",
                )
            return rows, db._shard_maps(tables)

        got = db._run_msg_query(external_chat_id, _query)
        raw_rows, shard_maps = got if got else ([], {})
        raw_rows.sort(key=lambda r: (int(r["sort_seq"] or 0), int(r["create_time"] or 0), int(r["local_id"] or 0)))
        if limit is not None and limit > 0 and len(raw_rows) > limit:
            raw_rows = raw_rows[-limit:]

        allowed_media = {m.strip().lower() for m in media_types} if media_types else {"image", "video", "voice", "file"}
        stage_dir = media_staging_dir or (
            self.cache_root / "_staging" / re.sub(r"[^0-9A-Za-z_-]", "_", external_chat_id)
        )
        if include_media:
            stage_dir.mkdir(parents=True, exist_ok=True)

        member_map: dict[str, NormalizedMember] = {
            self_uid: NormalizedMember(platform="wechat", external_uid=self_uid, display_name=self_name)
        }
        if is_group and external_chat_id in grp_map:
            for m in grp_map[external_chat_id].get("members") or []:
                uid = str(m.get("username") or "").strip()
                if uid:
                    member_map[uid] = NormalizedMember(
                        platform="wechat",
                        external_uid=uid,
                        display_name=str(m.get("nick_name") or nicks.get(uid) or uid),
                        remark_name=str(m.get("display_name") or "") or None,
                    )

        messages: list[NormalizedMessage] = []
        ts_values: list[int] = []
        declared_media_count = 0
        total_raw = len(raw_rows)
        if progress_cb is not None:
            progress_cb("decode", 0, total_raw, f"解析消息 0 / {total_raw:,}")

        for idx0, r in enumerate(raw_rows):
            if progress_cb is not None and idx0 > 0 and idx0 % 500 == 0:
                progress_cb("decode", idx0, total_raw, f"解析消息 {idx0:,} / {total_raw:,}")
            local_id = int(r["local_id"])
            server_id = int(r["server_id"] or 0)
            shard = str(r["shard"] or "")
            local_type = int(r["local_type"])
            base_type = local_type & 0xFFFFFFFF
            ts_ms = int(r["create_time"] or 0) * 1000
            ts_values.append(ts_ms)

            raw_sender_id = r["real_sender_id"]
            sender_uid = ""
            if raw_sender_id is not None:
                mp = shard_maps.get(shard, {}) or {}
                sender_uid = str(mp.get(int(raw_sender_id), "") or "").strip()

            msg_type, content_text, reply_to_id, recalled, app_type = _parse_wechat_content(
                local_type, r["message_content"], r["compress_content"]
            )
            if is_group and content_text:
                if not sender_uid and (":\n" in content_text or ":\r\n" in content_text):
                    first_line = content_text.split("\n", 1)[0].rstrip("\r")
                    if first_line.endswith(":"):
                        cand_uid = first_line[:-1].strip()
                        if cand_uid and (
                            cand_uid in member_map
                            or cand_uid.startswith(("wxid_", "gh_"))
                            or cand_uid.endswith(("@openim", "@stranger"))
                        ):
                            sender_uid = cand_uid
                content_text = strip_wechat_group_prefix("wechat", content_text, sender_uid)
            if msg_type == "system" and not sender_uid:
                sender_uid = "SYSTEM"
            elif not sender_uid:
                sender_uid = "unknown"

            is_self = sender_uid == self_uid
            if is_self:
                sender_name = self_name
            elif sender_uid in ("SYSTEM", "unknown"):
                sender_name = sender_uid
            else:
                mem = member_map.get(sender_uid)
                sender_name = (
                    (mem.remark_name if mem and mem.remark_name else None)
                    or (mem.display_name if mem else None)
                    or nicks.get(sender_uid)
                    or sender_uid
                )
                if sender_uid not in member_map:
                    member_map[sender_uid] = NormalizedMember(
                        platform="wechat",
                        external_uid=sender_uid,
                        display_name=sender_name,
                    )

            media_refs: list[NormalizedMediaRef] = []
            want_media_kind: str | None = None
            if base_type == 3:
                want_media_kind = "image"
            elif base_type == 34:
                want_media_kind = "voice"
            elif base_type in (43, 62):
                want_media_kind = "video"
            elif base_type == 49 and app_type == 6:
                want_media_kind = "file"

            if include_media and want_media_kind and want_media_kind in allowed_media:
                declared_media_count += 1
                saved_path: str | None = None
                err_code: str | None = None
                try:
                    if want_media_kind == "image":
                        saved_path = dl.download_image(
                            external_chat_id,
                            local_id,
                            save_dir=str(stage_dir),
                            tier="best",
                            shard=shard,
                        )
                    elif want_media_kind == "voice":
                        saved_path = dl.download_voice(
                            external_chat_id,
                            local_id,
                            save_dir=str(stage_dir),
                            shard=shard,
                            to_wav=True,
                        )
                    elif want_media_kind == "video":
                        saved_path = dl.download_video(
                            external_chat_id,
                            local_id,
                            save_dir=str(stage_dir),
                            shard=shard,
                        )
                    elif want_media_kind == "file":
                        saved_path = dl.download_file(
                            external_chat_id,
                            local_id,
                            save_dir=str(stage_dir),
                            shard=shard,
                        )
                except Exception:
                    saved_path = None
                    err_code = "WECHAT_MEDIA_DECRYPT_FAILED"

                resolved_file = Path(saved_path).resolve() if saved_path and Path(saved_path).is_file() else None
                if resolved_file is None and err_code is None:
                    err_code = "WECHAT_LOCAL_MEDIA_MISSING"
                fsize = int(resolved_file.stat().st_size) if resolved_file is not None else 0
                media_refs.append(
                    NormalizedMediaRef(
                        source_record_index=idx0,
                        resource_index=0,
                        media_type=want_media_kind,
                        source_path=str(resolved_file) if resolved_file is not None else None,
                        expected_present=resolved_file is not None,
                        error_code=err_code,
                        expected_sha256=None,
                        file_size=fsize,
                        source_key=(
                            str(resolved_file)
                            if resolved_file is not None
                            else f"wechat://{self_uid}/{external_chat_id}/{shard}/{local_id}/{want_media_kind}"
                        ),
                    )
                )

            if server_id > 0:
                ext_id = str(server_id)
                stability = "stable"
            else:
                ext_id = f"wx-{shard or 'm'}-{local_id}"
                stability = "derived"

            payload_meta = {
                "server_id": server_id,
                "local_id": local_id,
                "shard": shard,
                "local_type": local_type,
                "is_self": is_self,
                "sender_uid": sender_uid,
                "timestamp_ms": ts_ms,
                "msg_type": msg_type,
                "content_text": content_text,
            }
            payload_json = json.dumps(payload_meta, ensure_ascii=False, sort_keys=True)
            messages.append(
                NormalizedMessage(
                    source_record_index=idx0,
                    external_msg_id=ext_id,
                    id_stability=stability,  # type: ignore[arg-type]
                    sender_uid=sender_uid,
                    sender_name_snapshot=sender_name,
                    timestamp_ms=ts_ms,
                    msg_type=msg_type,
                    content_text=content_text,
                    reply_to_external_id=reply_to_id,
                    mentions=[],
                    status="recalled" if recalled else "active",
                    content_hash=sha256_text(payload_json),
                    raw_payload_json=payload_json,
                    media_refs=media_refs,
                )
            )

        peer_prof = profiles.get(external_chat_id) or {}
        peer_remark = peer_prof.get("remark") or ""
        peer_nickname = peer_prof.get("nickname") or ""
        if is_group:
            gmeta = grp_map.get(external_chat_id) or {}
            title = str(gmeta.get("name") or peer_remark or nicks.get(external_chat_id) or title_hint or external_chat_id).strip()
            member_count = max(int(gmeta.get("member_count") or 0), len(member_map))
        else:
            from chat_archive.contacts import is_fallback_identifier_title

            hint_val = str(title_hint or "").strip()
            trusted_hint = "" if is_fallback_identifier_title(hint_val, external_chat_id, "", "wechat") else hint_val
            title = str(peer_remark or peer_nickname or nicks.get(external_chat_id) or trusted_hint or external_chat_id).strip()
            if external_chat_id == "filehelper" and (not title or title == "filehelper"):
                title = "文件传输助手"
            if external_chat_id not in member_map:
                member_map[external_chat_id] = NormalizedMember(
                    platform="wechat",
                    external_uid=external_chat_id,
                    display_name=peer_nickname or nicks.get(external_chat_id) or title,
                    remark_name=peer_remark or None,
                )
            member_count = max(2, len(member_map))

        valid_ts = [t for t in ts_values if t > 0]
        win_start = start_ms if (start_ms is not None and start_ms > 0) else (min(valid_ts) if valid_ts else None)
        win_end = end_ms if (end_ms is not None and end_ms > 0) else (max(valid_ts) if valid_ts else None)
        source_uri = f"wechat://direct/{self_uid}/{external_chat_id}"
        pkg_sha = sha256_text(
            f"{source_uri}|{win_start}|{win_end}|{len(messages)}|{messages[0].external_msg_id if messages else ''}|{messages[-1].external_msg_id if messages else ''}"
        )

        return NormalizedPackage(
            source_type="wechat_direct",
            source_uri=source_uri,
            package_sha256=pkg_sha,
            account=NormalizedAccount(platform="wechat", external_uid=self_uid, nickname=self_name),
            conversation=NormalizedConversation(
                platform="wechat",
                external_chat_id=external_chat_id,
                chat_type="group" if is_group else "private",
                title=title,
                member_count=member_count,
                contact_remark=peer_remark,
                contact_nickname=peer_nickname,
            ),
            members=list(member_map.values()),
            messages=messages,
            window_start_ms=win_start,
            window_end_ms=win_end,
            orphan_files=[],
            declared_media_count=declared_media_count,
        )
