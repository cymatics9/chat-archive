"""Read profile photos for known identities. Never accept a URL or path from the UI."""
from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.request
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

MAX_BYTES = 1024 * 1024
MAX_SIDE = 2048
FRESH_SECONDS = 24 * 3600
WX_HOSTS = {"wx.qlogo.cn", "mmhead.c2c.wechat.com", "mmhead.hk.wechat.com", "wework.qpic.cn"}
QQ_ID = re.compile(r"[1-9][0-9]{4,14}")


@dataclass(frozen=True)
class Subject:
    platform: str
    owner: str
    uid: str
    group: bool = False
    peer: str = ""

    @property
    def key(self) -> str:
        kind = "group" if self.group else "user"
        return hashlib.sha256(repr((self.platform, self.owner, kind, self.uid)).encode()).hexdigest()


def archived_subject(conn: sqlite3.Connection, cid: int, sender: str | None) -> Subject | None:
    row = conn.execute(
        """SELECT c.platform, a.external_uid, c.external_chat_id, c.chat_type, c.peer_uin
             FROM conversations c JOIN accounts a ON a.id=c.account_id AND a.platform=c.platform
            WHERE c.id=?""", (cid,),
    ).fetchone()
    if not row:
        return None
    platform, owner, peer_id, kind, peer_uin = row
    if sender is None:
        return Subject(platform, owner, peer_id, kind == "group", peer_uin)
    if not sender or sender in ("SYSTEM", "unknown"):
        return None
    if sender != owner and not conn.execute(
        """SELECT 1 FROM conversation_members WHERE conversation_id=? AND external_uid=?
           UNION ALL SELECT 1 FROM messages WHERE conversation_id=? AND sender_uid=? LIMIT 1""",
        (cid, sender, cid, sender),
    ).fetchone():
        return None
    peer = peer_uin if kind == "private" and sender == peer_id else ""
    return Subject(platform, owner, sender, False, peer)


def _lookup(path: Path, query: str, uid: str):
    if path.is_file():
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                return db.execute(query, (uid,)).fetchone()
        except sqlite3.Error:
            pass
    return None


def _wx_url(value: str) -> str | None:
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if (url.scheme not in ("http", "https") or url.netloc not in WX_HOSTS or url.query or url.fragment
            or not re.fullmatch(r"/(?:mmhead|mmcrhead|wwhead|wwpic[a-z0-9]*)/(?:[a-zA-Z0-9_-]{1,32}/)?[a-zA-Z0-9_+=-]{4,768}/[0-9]{1,4}", url.path)):
        return None
    return "https://" + url.netloc + url.path


def _wechat_meta_matches(folder: Path, owner: str) -> bool:
    meta_path = folder / "account_meta.json"
    if not meta_path.is_file():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return False
        wxid = str(meta.get("wxid") or "").strip()
        acct = str(meta.get("account") or "").strip()
        return wxid == owner or acct == owner or re.sub(r"_[A-Za-z0-9]{4}$", "", acct) == owner
    except (OSError, ValueError):
        return False


def _wechat_urls(root: Path, who: Subject, *, extra_contact_dbs: list[Path] | None = None) -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,128}", who.owner):
        return []
    if who.group != who.uid.endswith("@chatroom"):
        return []
    # Windows adds a four-character suffix to the account directory. Never use
    # an unrelated (e.g. last opened) contact book as a fallback.
    candidates: list[Path] = []
    if extra_contact_dbs:
        for p in extra_contact_dbs:
            if p.is_file():
                candidates.append(p)
    if root.is_dir():
        pattern = re.compile(re.escape(who.owner) + r"(?:_[A-Za-z0-9]{4})?")
        for p in root.iterdir():
            if not p.is_dir():
                continue
            if pattern.fullmatch(p.name) or _wechat_meta_matches(p, who.owner):
                cdb = p / "workdir" / "contact__contact.db"
                if cdb.is_file():
                    candidates.append(cdb)
    seen: set[Path] = set()
    unique_paths: list[Path] = []
    for p in candidates:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            unique_paths.append(p)
    for path in sorted(unique_paths, key=lambda p: p.stat().st_mtime, reverse=True):
        row = _lookup(path, "SELECT small_head_url,big_head_url FROM contact WHERE username=? LIMIT 1", who.uid)
        if row:
            return list(dict.fromkeys(url for raw in row if raw and (url := _wx_url(str(raw)))))
    return []


def _qq_urls(root: Path, who: Subject) -> list[str]:
    if not QQ_ID.fullmatch(who.owner):
        return []
    folder = root / who.owner
    if not any((folder / name).is_file() for name in ('profile_info.db', 'group_info.db')):
        return []
    if who.group:
        gid = who.uid if QQ_ID.fullmatch(who.uid) else who.peer
        if not QQ_ID.fullmatch(gid or ""):
            return []
        return [f"https://p.qlogo.cn/gh/{gid}/{gid}/100"]
    uin = who.uid
    if not QQ_ID.fullmatch(uin):
        # Archive v2.0 often has an empty peer_uin. Never treat display text as an ID.
        row = _lookup(folder / "profile_info.db",
                      'SELECT "1002" FROM profile_info_v6 WHERE "1000"=? AND "1002">0 LIMIT 1', who.uid)
        if not row:
            row = _lookup(folder / "group_info.db",
                          'SELECT "1002" FROM group_member3 WHERE "1000"=? AND "1002">0 LIMIT 1', who.uid)
        uin = str(row[0]) if row else who.peer
    if not QQ_ID.fullmatch(uin or "") or (who.peer and QQ_ID.fullmatch(who.peer) and uin != who.peer):
        return []
    return [f"https://q1.qlogo.cn/g?b=qq&nk={uin}&s=100"]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _download(url: str) -> bytes:
    with urllib.request.build_opener(_NoRedirect()).open(url, timeout=4) as response:
        return response.read(MAX_BYTES + 1)


def _as_image(body: bytes) -> str | None:
    if not body or len(body) > MAX_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(body), formats=("JPEG", "PNG", "WEBP", "GIF")) as img:
            if min(img.size) < 12 or max(img.size) > MAX_SIDE:
                return None
            img.load()
            mime = Image.MIME[img.format]
    except (OSError, ValueError, KeyError, SyntaxError, Image.DecompressionBombError):
        return None
    return "data:" + mime + ";base64," + base64.b64encode(body).decode("ascii")


class AvatarService:
    def __init__(self, data_dir: Path):
        self.collectors = data_dir / "collectors"
        self.cache = data_dir / "avatars"
        self._locks = [threading.Lock() for _ in range(32)]
        self._failed_until: dict[str, float] = {}
        self._catalog: dict[str, dict[str, Subject]] = {}
        self._wechat_dbs: dict[str, Path] = {}

    def register_wechat_contact_db(self, owner: str, contact_db: Path) -> None:
        if owner and contact_db.is_file():
            prev = self._wechat_dbs.get(owner)
            self._wechat_dbs[owner] = contact_db
            if prev != contact_db:
                self._failed_until.clear()

    def catalog(self, platform: str, owner: str, items: list[dict]) -> dict:
        """Only offer pre-archive avatars for sessions returned by this collector."""
        if not owner:
            self._catalog.pop(platform, None)
            return {"items": items}
        entries: dict[str, Subject] = {}
        for item in items:
            who = Subject(platform, owner, str(item["external_chat_id"]), item["chat_type"] == "group",
                          str(item.get("peer_uin") or ""))
            entries[who.key] = who
            item["avatar_key"] = who.key
        account = Subject(platform, owner, owner)
        entries[account.key] = account
        self._catalog[platform] = entries
        return {"items": items, "account_avatar_key": account.key}

    def session_subject(self, key: str) -> Subject | None:
        return self._catalog.get("qq", {}).get(key) or self._catalog.get("wechat", {}).get(key)

    def resolve(self, who: Subject, online: bool) -> str | None:
        if who.platform not in ('qq', 'wechat'):
            return None
        key = who.key
        path = self.cache / key[:2] / key
        with self._locks[int(key[:2], 16) % len(self._locks)]:
            previous = None
            try:
                stat = path.stat()
                if stat.st_size <= MAX_BYTES:
                    previous = _as_image(path.read_bytes())
                if previous and time.time() - stat.st_mtime < FRESH_SECONDS:
                    return previous
            except OSError:
                pass
            if not online or self._failed_until.get(key, 0) > time.monotonic():
                return previous
            try:
                if who.platform == "wechat":
                    live_db = self._wechat_dbs.get(who.owner)
                    urls = _wechat_urls(
                        self.collectors / "wechat",
                        who,
                        extra_contact_dbs=[live_db] if live_db is not None else None,
                    )
                else:
                    urls = _qq_urls(self.collectors / "qq", who)
            except OSError:
                return previous
            for url in urls:
                try:
                    body = _download(url)
                    image = _as_image(body)
                except (OSError, ValueError, http.client.HTTPException):
                    continue
                if image:
                    tmp = path.with_suffix("." + secrets.token_hex(5) + ".tmp")
                    try:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        tmp.write_bytes(body)
                        os.replace(tmp, path)
                    except OSError:
                        try:
                            tmp.unlink(missing_ok=True)
                        except OSError:
                            pass
                    self._failed_until.pop(key, None)
                    return image
            if urls:
                self._failed_until[key] = time.monotonic() + 300
            return previous
