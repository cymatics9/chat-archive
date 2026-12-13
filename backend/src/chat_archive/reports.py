"""Pure local statistical reporting engine (SQL + jieba, zero LLM)."""

from __future__ import annotations

import collections
import copy
import datetime
import json
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

import jieba

from chat_archive.db import ensure_jieba_initialized
from chat_archive.message_text import safe_message_text, strip_wechat_group_prefix
from chat_archive.message_text import MESSAGE_KIND_SQL, SPEAKER_SQL
from chat_archive.star_map import events, is_call_notice, report_type, timeline, is_speaker
from chat_archive.time_range import (
    LOCAL_TZ,
    list_conversation_years,
    resolve_time_range,
    time_range_sql_clause,
)
from chat_archive.word_variants import (
    aggregate_top_words,
    build_variant_needle_regex,
    count_spoken_words,
    discover_corpus_new_words,
    load_variant_rules,
    normalize_token_key,
    resolve_lookup_variants,
    tokenize_spoken,
)

# Bounded LRU cache for corpus-level word analysis (extra_words, raw_word_counts) so
# word drilldown, variant toggles, speaker switches, and pagination stay sub-second on 100k+ chats.
_CORPUS_WORD_CACHE_LOCK = threading.Lock()
_CORPUS_WORD_CACHE: collections.OrderedDict[tuple[Any, ...], tuple[frozenset[str], collections.Counter[str]]] = (
    collections.OrderedDict()
)
_CORPUS_WORD_CACHE_MAX = 16


def _db_cache_identity(conn: sqlite3.Connection) -> str:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            if str(r[1]) == "main":
                fpath = str(r[2] or "").strip()
                if fpath:
                    return fpath
    except Exception:
        pass
    return f"mem:{id(conn)}"


def _cache_get_corpus_words(key: tuple[Any, ...]) -> tuple[frozenset[str], collections.Counter[str]] | None:
    with _CORPUS_WORD_CACHE_LOCK:
        hit = _CORPUS_WORD_CACHE.get(key)
        if hit is not None:
            _CORPUS_WORD_CACHE.move_to_end(key)
        return hit


def _cache_put_corpus_words(
    key: tuple[Any, ...], extra_words: frozenset[str], raw_counts: collections.Counter[str]
) -> None:
    with _CORPUS_WORD_CACHE_LOCK:
        _CORPUS_WORD_CACHE[key] = (extra_words, raw_counts)
        _CORPUS_WORD_CACHE.move_to_end(key)
        while len(_CORPUS_WORD_CACHE) > _CORPUS_WORD_CACHE_MAX:
            _CORPUS_WORD_CACHE.popitem(last=False)


_REPORT_CACHE_LOCK = threading.Lock()
_CONV_REPORT_CACHE: collections.OrderedDict[tuple[Any, ...], dict[str, Any]] = collections.OrderedDict()
_CONV_REPORT_CACHE_MAX = 16
_PERSONAL_REPORT_CACHE: collections.OrderedDict[tuple[Any, ...], dict[str, Any]] = collections.OrderedDict()
_PERSONAL_REPORT_CACHE_MAX = 10


def _cache_get_report(
    store: collections.OrderedDict[tuple[Any, ...], dict[str, Any]], key: tuple[Any, ...]
) -> dict[str, Any] | None:
    with _REPORT_CACHE_LOCK:
        hit = store.get(key)
        if hit is not None:
            store.move_to_end(key)
            return copy.deepcopy(hit)
    return None


def _cache_put_report(
    store: collections.OrderedDict[tuple[Any, ...], dict[str, Any]],
    max_size: int,
    key: tuple[Any, ...],
    value: dict[str, Any],
) -> None:
    with _REPORT_CACHE_LOCK:
        store[key] = copy.deepcopy(value)
        store.move_to_end(key)
        while len(store) > max_size:
            store.popitem(last=False)

STOPWORDS = {
    "的", "了", "是", "我", "你", "他", "她", "它", "在", "就", "都", "也", "和", "与",
    "有", "不", "没", "这", "那", "啊", "吗", "呢", "吧", "呀", "哦", "嗯", "哈", "哈哈",
    "哈哈哈", "什么", "怎么", "一个", "可以", "还是", "但是", "因为", "所以", "如果",
    "就是", "不是", "没有", "自己", "我们", "你们", "他们", "图片", "表情", "视频",
    "小程序", "json", "消息", "撤回", "一条", "拍了拍", "现在", "一下", "这个", "那个",
    "已经", "这样", "觉得", "知道", "出来", "然后", "或者", "虽然", "而且", "起来",
    "这里", "那里", "多少", "什么样", "这么", "那么", "真的", "应该", "其实", "的话",
    "https", "http", "com", "www", "cn", "co",
}


class ConversationNotFoundError(ValueError):
    """Raised when a conversation ID does not exist."""


def _ts_to_local(ts_ms: int) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=LOCAL_TZ)


def classify_is_self(
    raw_payload_json: str | None,
    sender_uid: str,
    self_uids: set[str],
    account_uid: str = "",
) -> bool:
    """Use a direct QQ sender account when known, then flags and stable self IDs."""
    if raw_payload_json:
        try:
            raw_meta = json.loads(raw_payload_json)
            if isinstance(raw_meta, dict):
                # QQNT snapshots inferred is_self from direction. Some forwarded and
                # special messages have direction 0 or 5 even for the owner's UID.
                sender_uin = str(raw_meta.get("sender_uin") or "")
                if ("msg_type_raw" in raw_meta and "direction" in raw_meta
                        and str(raw_meta.get("sender_uid")) == sender_uid
                        and account_uid.isdecimal() and sender_uin.isdecimal() and int(sender_uin) > 0):
                    return sender_uin == account_uid
                if isinstance(raw_meta.get("is_self"), bool):
                    return bool(raw_meta["is_self"])
                if isinstance(raw_meta.get("isSelf"), bool):
                    return bool(raw_meta["isSelf"])
                if raw_meta.get("direction") in (0, 1, 2):
                    return int(raw_meta["direction"]) in (1, 2)
                for k in ("isSend", "is_send"):
                    if k in raw_meta and isinstance(raw_meta[k], (bool, int)):
                        return bool(raw_meta[k])
                s_obj = raw_meta.get("sender")
                if isinstance(s_obj, dict) and isinstance(s_obj.get("isSelf"), bool):
                    return bool(s_obj["isSelf"])
        except Exception:
            pass
    return str(sender_uid) in self_uids


def _derive_self_uids(
    conn: sqlite3.Connection,
    conversation_id: int,
    account_external_uid: str,
    external_chat_id: str,
) -> set[str]:
    """Derive stable self UIDs strictly from account_external_uid and explicit self-flagged messages."""
    self_uids = {str(account_external_uid)} if account_external_uid else set()
    cur = conn.execute(
        "SELECT sender_uid, raw_payload_json FROM messages WHERE conversation_id = ?",
        (conversation_id,),
    )
    ext_chat_str = str(external_chat_id)
    while True:
        batch = cur.fetchmany(2000)
        if not batch:
            break
        for r in batch:
            suid = str(r["sender_uid"] or "").strip()
            if not suid or suid == ext_chat_str or suid in ("SYSTEM", "unknown") or suid in self_uids:
                continue
            if classify_is_self(r["raw_payload_json"], suid, set(), account_external_uid):
                self_uids.add(suid)
    return self_uids


_AT_TAG = re.compile(r"\[CQ:at,[^\]\r\n]*\]|(?<![a-zA-Z0-9_.+-])[@＠][^\s@＠,，。!！?？:：;；、（）()\[\]<>]+")
_WX_MENTION = re.compile(r"(?<![a-zA-Z0-9_.+-])[@＠][^@＠\r\n\u2005]{1,80}\u2005")


def word_text(text: str, mentions_json: str | None) -> str:
    """Strip only mention spans for tokenisation. Leave the original text and metrics intact."""
    if "@" not in text and "＠" not in text and "[CQ:at," not in text:
        return text
    try:
        refs = json.loads(mentions_json or "[]")
    except ValueError:
        refs = []
    if isinstance(refs, list):
        names = {str(m.get("name") or "").lstrip("@＠").strip() for m in refs if isinstance(m, dict)}
        for name in sorted(names, key=len, reverse=True):
            if name:
                # QQ embeds the literal display name, sometimes without a following space.
                text = re.sub(r"(?<![a-zA-Z0-9.+_-])[@＠]" + re.escape(name), " ", text)
    return _AT_TAG.sub(" ", _WX_MENTION.sub(" ", text))


_MEDIA_LABEL = re.compile(r"\[(?:图片|语音|视频|文件|表情|商城表情|动画表情|引用回复|合并转发|卡片消息|红包|链接/小程序)(?:[:：][^\]\n]*)?\]")
# Official WeChat built-in emoji shortcodes (CN + EN) embedded as literal '[...]' inside text messages.
# Excluded from spoken word-frequency rankings for parity with QQ T_QQFace (display text stays untouched).
_WECHAT_EMOJI_TAGS = frozenset({
    "微笑", "撇嘴", "色", "发呆", "得意", "流泪", "害羞", "闭嘴", "睡", "大哭", "尴尬", "发怒",
    "调皮", "呲牙", "惊讶", "难过", "囧", "抓狂", "吐", "偷笑", "愉快", "白眼", "傲慢", "困",
    "惊恐", "憨笑", "悠闲", "咒骂", "疑问", "嘘", "晕", "衰", "骷髅", "敲打", "再见", "擦汗",
    "抠鼻", "鼓掌", "坏笑", "右哼哼", "鄙视", "委屈", "快哭了", "阴险", "亲亲", "可怜", "笑脸",
    "生病", "脸红", "破涕为笑", "恐惧", "失望", "无语", "嘿哈", "捂脸", "奸笑", "机智", "皱眉",
    "耶", "吃瓜", "加油", "汗", "天啊", "emm", "社会社会", "旺柴", "好的", "打脸", "哇", "翻白眼",
    "666", "让我看看", "叹气", "苦涩", "裂开", "嘴唇", "爱心", "心碎", "拥抱", "强", "弱", "握手",
    "胜利", "抱拳", "勾引", "拳头", "ok", "合十", "啤酒", "咖啡", "蛋糕", "玫瑰", "凋谢", "菜刀",
    "炸弹", "便便", "月亮", "太阳", "庆祝", "礼物", "红包", "發", "发", "福", "烟花", "爆竹",
    "猪头", "跳跳", "发抖", "转圈", "西瓜", "笑哭", "狗头", "加油加油", "苦笑", "暗中观察", "祈祷",
    "smile", "grimace", "drool", "scowl", "coolguy", "sob", "shy", "silent", "sleep", "cry",
    "awkward", "angry", "tongue", "grin", "surprise", "frown", "blush", "scream", "puke", "chuckle",
    "joyful", "slight", "smug", "drowsy", "panic", "laugh", "commando", "scold", "shocked", "shhh",
    "dizzy", "toasted", "skull", "hammer", "wave", "speechless", "nosepick", "clap", "trick", "bah!r",
    "pooh-pooh", "shrunken", "tearingup", "sly", "kiss", "whimper", "happy", "sick", "flushed", "lol",
    "terror", "letdown", "duh", "hey", "facepalm", "smirk", "smart", "concerned", "yeah!", "onlooker",
    "goforit", "sweats", "omg", "respect", "doge", "noprob", "mybad", "wow", "boring", "awesome",
    "letmesee", "sigh", "hurt", "broken", "lips", "heart", "brokenheart", "hug", "thumbsup",
    "thumbsdown", "shake", "peace", "fight", "beckon", "fist", "worship", "beer", "coffee", "cake",
    "rose", "wilt", "cleaver", "bomb", "poop", "moon", "sun", "party", "gift", "packet", "rich",
    "blessing", "fireworks", "firecracker", "pig", "waddle", "tremble", "twirl", "salute", "bitter",
    "social", "sweat", "sweating", "keepfighting", "determined", "crying", "sleepy", "snicker",
})
_WECHAT_BRACKET_RE = re.compile(r"\[([^\]\r\n]{1,20})\]")


def _strip_wechat_emoji_tags(text: str) -> str:
    if "[" not in text:
        return text
    return _WECHAT_BRACKET_RE.sub(
        lambda m: " " if m.group(1).strip().lower() in _WECHAT_EMOJI_TAGS else m.group(0),
        text,
    )
_URL = re.compile(
    r"(?:#小程序://[^\s，。！？；;、）】》]+|(?:https?://|www\.|(?:b23\.tv|v\.douyin\.com|xhslink\.com|m\.tb\.cn|t\.cn)/)[^\s\u4e00-\u9fff，。！？【】]+)",
    re.IGNORECASE,
)
_DOUYIN_URL = re.compile(r"(?:https?://)?v\.douyin\.com/", re.IGNORECASE)
_DOUYIN_TEMPLATE = re.compile(r"复制.{0,35}?(?:抖音|Dou音)|(?:抖音|Dou音).{0,35}?复制", re.IGNORECASE)
_DOUYIN_TAIL = re.compile(
    r"^[ \t]*复制(?:此链接|本条信息|口令)?[^\r\n]{0,60}?(?:抖音|Dou音)[^\r\n]{0,40}",
    re.IGNORECASE,
)
_XHS_URL = re.compile(r"(?:https?://)?xhslink\.com/", re.IGNORECASE)
_XHS_BEFORE = re.compile(r"(?:\d+\s+)?[^\r\n]{0,40}?发布了一篇小红书笔记[^\r\n]*$")
_XHS_AFTER = re.compile(r"^[ \t]*复制[^\r\n]{0,50}?小红书[^\r\n]{0,40}")
_SHARE_PLATFORM_BRACKET = re.compile(
    r"[-—–\s](?:哔哩哔哩|bilibili|知乎|微博|抖音|小红书|网易云音乐|QQ音乐|快手|西瓜视频|今日头条|百度|豆瓣|贴吧)[^】\r\n]{0,8}】$",
    re.IGNORECASE,
)
_SHARE_FROM_TAIL = re.compile(r"^[ \t]*[（(]来自[@＠]?[^\r\n）)]{1,24}[）)]")


def _without_shares(text: str) -> str:
    """Drop pasted share captions before stripping URLs, preserving surrounding comments."""
    if not _URL.search(text):
        return text
    keep = []
    start = 0
    for url in _URL.finditer(text):
        if url.start() < start:
            continue
        before = text[start:url.start()]
        start = url.end()
        # An ordinary QQ / WeChat text element can contain a complete share,
        # including nested brackets: 【【系列】标题-哔哩哔哩】 https://b23.tv/...
        caption = before.rstrip(" \t\r\n\u2005\u3000\u200b:：")
        if caption.endswith("】"):
            depth = 0
            matched = False
            for i in range(len(caption) - 1, -1, -1):
                if caption[i] == "】":
                    depth += 1
                elif caption[i] == "【":
                    depth -= 1
                    if depth == 0:
                        before = caption[:i]
                        matched = True
                        break
            if not matched and _SHARE_PLATFORM_BRACKET.search(caption):
                line_start = caption.rfind("\n") + 1
                open_idx = caption.find("【", line_start)
                if open_idx != -1:
                    before = caption[:open_idx]
        if _DOUYIN_URL.match(url.group()):
            # Douyin's copy command, caption and trailing ASCII code form one
            # share. Do not drop a line just for mentioning the platform.
            line = before.rstrip().rpartition("\n")
            marker = _DOUYIN_TEMPLATE.search(line[2])
            if marker:
                prefix = re.sub(r"(?:\d+\.\d+|[\w.@:/-]*[@:/][\w.@:/-]*)\s*$", "", line[2][:marker.start()], flags=re.ASCII)
                before = line[0] + line[1] + prefix
            code = re.match(r"(?:[ \t]+[a-zA-Z0-9@:/._-]*[@:/][a-zA-Z0-9@:/._-]*)+", text[start:])
            if code:
                start += code.end()
            tail = _DOUYIN_TAIL.match(text[start:])
            if tail:
                start += tail.end()
        elif _XHS_URL.match(url.group()):
            line = before.rstrip().rpartition("\n")
            m_xhs = _XHS_BEFORE.search(line[2])
            if m_xhs:
                before = line[0] + line[1] + line[2][:m_xhs.start()]
            tail = _XHS_AFTER.match(text[start:])
            if tail:
                start += tail.end()
        from_tail = _SHARE_FROM_TAIL.match(text[start:])
        if from_tail:
            start += from_tail.end()
        keep.append(before)
    keep.append(text[start:])
    return " ".join(keep)


def spoken_text(row) -> str:
    """Extract what the sender wrote, never the rendering of a shared card or a quoted message."""
    if row["sender_uid"] in ("", "SYSTEM", "unknown") or report_type(row) != "text":
        return ""
    if "status" in row.keys() and row["status"] == "recalled":
        return ""
    text = row["content_text"] or ""
    try:
        raw = json.loads(row["raw_payload_json"] or "{}")
    except (ValueError, TypeError):
        raw = {}
    if isinstance(raw, dict):
        content = raw.get("content")
        parts = content.get("elements") if isinstance(content, dict) else raw.get("elements")
        if isinstance(raw.get("authored_text"), str):
            text = raw["authored_text"]
        elif isinstance(parts, list) and parts:
            # QQ export and QQ API store different element shapes. Only accept
            # explicitly authored text elements, even when the display text mixes types.
            speech = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    data = part.get("data")
                    item = data.get("text") if isinstance(data, dict) else part.get("text")
                    if isinstance(item, str):
                        speech.append(item)
                elif str(part.get("elementType")) == "1":
                    data = part.get("textElement")
                    if isinstance(data, dict) and str(data.get("atType") or 0) == "0":
                        speech.append(str(data.get("content") or ""))
            text = " ".join(speech)
    plat = row["platform"] if "platform" in row.keys() else ""
    if plat == "wechat" and text:
        text = strip_wechat_group_prefix("wechat", text, row["sender_uid"])
    text = _without_shares(text)
    if plat == "wechat" and "[" in text:
        text = _strip_wechat_emoji_tags(text)
    return word_text(_MEDIA_LABEL.sub(" ", text), row["mentions_json"]).strip()


def spoken_words(row, extra_words: frozenset[str] = frozenset()):
    return (word for word, _, _ in _ranked_tokens(spoken_text(row), extra_words=extra_words))


def _ranked_tokens(text: str, extra_words: frozenset[str] = frozenset()):
    """Use one segmentation and exclusion rule for totals, per-sender counts and marks."""
    yield from tokenize_spoken(text, STOPWORDS, extra_words=extra_words)


def _compute_top_words(
    conn: sqlite3.Connection,
    spoken_bodies: list[str],
    *,
    merge_variants: bool = False,
    limit: int = 100,
    cache_key: tuple[Any, ...] | None = None,
) -> list[dict[str, Any]]:
    cached = _cache_get_corpus_words(cache_key) if cache_key is not None else None
    if cached is not None:
        extra_words, word_counts = cached
    else:
        extra_words = discover_corpus_new_words(spoken_bodies, STOPWORDS)
        word_counts = count_spoken_words(spoken_bodies, STOPWORDS, extra_words=extra_words)
        if cache_key is not None:
            _cache_put_corpus_words(cache_key, extra_words, word_counts)
    rules = load_variant_rules(conn) if merge_variants else None
    return aggregate_top_words(
        word_counts,
        merge_variants=merge_variants,
        rules=rules,
        discovered_words=extra_words,
        limit=limit,
    )


def _marked_excerpt(body: str, spans: list[tuple[int, int]]) -> list[str]:
    """Alternating plain/matched pieces avoid JS UTF-16 offsets and substring highlights."""
    cursor = max(0, spans[0][0] - 54)
    end = min(len(body), max(cursor + 220, spans[0][1] + 16))
    pieces = []
    for start, stop in spans:
        if stop > end:
            end = min(end, start)
            break
        pieces.extend([("…" if cursor and not pieces else "") + body[cursor:start], body[start:stop]])
        cursor = stop
    pieces.append(body[cursor:end] + ("…" if end < len(body) else ""))
    return pieces


def generate_conversation_report(
    conn: sqlite3.Connection,
    conversation_id: int,
    highlight_window_minutes: int = 10,
    userdict_path: Path | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    include_stars: bool = False,
    merge_variants: bool = False,
) -> dict[str, Any]:
    """Build annual/date-range/all-time report metrics purely from SQLite + jieba."""
    tr = resolve_time_range(
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
    )

    conv = conn.execute(
        """
        SELECT c.*, a.external_uid AS account_external_uid, a.nickname AS account_nickname
        FROM conversations c
        JOIN accounts a ON a.id = c.account_id
        WHERE c.id = ?
        """,
        (conversation_id,),
    ).fetchone()
    if conv is None:
        raise ConversationNotFoundError(f"Conversation {conversation_id} not found")

    msg_clause, msg_params = time_range_sql_clause(tr, col="timestamp_ms")
    media_clause, media_params = time_range_sql_clause(tr, col="m.timestamp_ms")
    stat_row = conn.execute(
        f"""
        SELECT COUNT(*) AS cnt, COALESCE(MAX(id), 0) AS max_id,
               COALESCE(SUM(LENGTH(content_text)), 0) AS len_sum
        FROM messages
        WHERE conversation_id = ?{msg_clause}
        """,
        [conversation_id, *msg_params],
    ).fetchone()
    media_cnt_row = conn.execute(
        f"""
        SELECT COUNT(*) AS cnt
        FROM message_media mm
        JOIN messages m ON m.id = mm.message_id
        WHERE m.conversation_id = ?{media_clause}
        """,
        [conversation_id, *media_params],
    ).fetchone()
    rules_sig = (
        json.dumps(load_variant_rules(conn), sort_keys=True, ensure_ascii=False)
        if merge_variants
        else ""
    )
    conv_report_cache_key = (
        _db_cache_identity(conn),
        int(conversation_id),
        tr.mode,
        tr.year,
        tr.start_ms,
        tr.end_ms_inclusive,
        int(highlight_window_minutes),
        bool(include_stars),
        bool(merge_variants),
        str(conv["title"] or ""),
        conv["coverage_start_ms"],
        conv["coverage_end_ms"],
        conv["last_success_sync_at"],
        int(stat_row["cnt"]) if stat_row else 0,
        int(stat_row["max_id"]) if stat_row else 0,
        int(stat_row["len_sum"]) if stat_row else 0,
        int(media_cnt_row["cnt"]) if media_cnt_row else 0,
        rules_sig,
    )
    cached_report = _cache_get_report(_CONV_REPORT_CACHE, conv_report_cache_key)
    if cached_report is not None:
        return cached_report

    available_years = list_conversation_years(conn, conversation_id)

    # Resolve self UIDs strictly by account UID and explicit message direction (never by nickname!)
    self_uids = (
        _derive_self_uids(
            conn,
            conversation_id,
            str(conv["account_external_uid"] or ""),
            str(conv["external_chat_id"] or ""),
        )
        if conv["chat_type"] == "private"
        else set()
    )

    rows = conn.execute(
        f"""
        SELECT id, platform, external_msg_id, sender_uid, sender_name_snapshot, timestamp_ms, {MESSAGE_KIND_SQL} AS msg_type,
               content_text, reply_to_external_id, mentions_json, raw_payload_json, status
        FROM messages m
        WHERE conversation_id = ?{msg_clause}
        ORDER BY timestamp_ms ASC, id ASC
        """,
        [conversation_id, *msg_params],
    ).fetchall()

    media_rows = conn.execute(
        f"""
        SELECT mm.message_id, ma.media_type, ma.download_status
        FROM message_media mm
        JOIN messages m ON m.id = mm.message_id
        JOIN media_assets ma ON ma.id = mm.media_asset_id
        WHERE m.conversation_id = ?{media_clause}
        """,
        [conversation_id, *media_params],
    ).fetchall()
    msg_media_count: dict[int, int] = collections.Counter()
    for mr in media_rows:
        msg_media_count[int(mr["message_id"])] += 1

    ensure_jieba_initialized(userdict_path)

    daily_counts: collections.Counter[str] = collections.Counter()
    monthly_counts: collections.Counter[str] = collections.Counter()
    hourly_counts = [0] * 24
    msg_type_counts: collections.Counter[str] = collections.Counter()
    word_counts: collections.Counter[str] = collections.Counter()

    sender_stats: dict[str, dict[str, Any]] = {}
    dm_bidirectional = {
        "self_messages": 0,
        "peer_messages": 0,
        "self_chars": 0,
        "peer_chars": 0,
        "system_messages": 0,
    }

    total_chars = 0
    unknown_time_messages = 0
    reply_count = 0
    mention_received: collections.Counter[str] = collections.Counter()
    mention_sent: collections.Counter[str] = collections.Counter()

    window_ms = highlight_window_minutes * 60 * 1000
    bucket_msgs: dict[int, list[sqlite3.Row]] = collections.defaultdict(list)

    spoken_bodies: list[str] = []
    for r in rows:
        ts_ms = int(r["timestamp_ms"])
        if ts_ms > 0:
            dt = _ts_to_local(ts_ms)
            daily_counts[dt.strftime("%Y-%m-%d")] += 1
            monthly_counts[dt.strftime("%Y-%m")] += 1
            hourly_counts[dt.hour] += 1
        else:
            unknown_time_messages += 1

        mtype = report_type(r)
        msg_type_counts[mtype] += 1

        sender_uid = str(r["sender_uid"])
        sender_name = str(r["sender_name_snapshot"] or sender_uid)
        text = str(r["content_text"] or "")
        text_len = len(text)
        total_chars += text_len

        if mtype == "system" or sender_uid in ("SYSTEM", "unknown"):
            if conv["chat_type"] == "private":
                dm_bidirectional["system_messages"] += 1
            if ts_ms > 0:
                bucket_msgs[ts_ms // window_ms].append(r)
            continue

        st = sender_stats.setdefault(
            sender_uid,
            {
                "sender_uid": sender_uid,
                "display_name": sender_name,
                "message_count": 0,
                "char_count": 0,
                "image_sticker_count": 0,
                "reply_count": 0,
                "mention_sent_count": 0,
                "mention_received_count": 0,
            },
        )
        if sender_name and sender_name != sender_uid:
            st["display_name"] = sender_name
        st["message_count"] += 1
        st["char_count"] += text_len
        if mtype in ("image", "sticker") or msg_media_count.get(int(r["id"]), 0) > 0:
            st["image_sticker_count"] += 1

        if r["reply_to_external_id"]:
            reply_count += 1
            st["reply_count"] += 1

        try:
            mentions = json.loads(r["mentions_json"] or "[]")
        except Exception:
            mentions = []
        if mentions:
            st["mention_sent_count"] += len(mentions)
            mention_sent[sender_uid] += len(mentions)
            for m in mentions:
                target_label = str(m.get("name") or m.get("uid") or "").strip()
                if target_label:
                    mention_received[target_label] += 1

        if conv["chat_type"] == "private":
            is_self_msg = classify_is_self(r["raw_payload_json"], sender_uid, self_uids, conv["account_external_uid"])
            if is_self_msg:
                dm_bidirectional["self_messages"] += 1
                dm_bidirectional["self_chars"] += text_len
            else:
                dm_bidirectional["peer_messages"] += 1
                dm_bidirectional["peer_chars"] += text_len

        body_spoken = spoken_text(r)
        if body_spoken:
            spoken_bodies.append(body_spoken)

        if ts_ms > 0:
            bucket_id = ts_ms // window_ms
            bucket_msgs[bucket_id].append(r)

    if tr.mode == "year" and tr.year is not None:
        monthly_distribution = [
            {"month": f"{tr.year:04d}-{m:02d}", "count": monthly_counts.get(f"{tr.year:04d}-{m:02d}", 0)}
            for m in range(1, 13)
        ]
    else:
        monthly_distribution = [
            {"month": m, "count": c} for m, c in sorted(monthly_counts.items())
        ]

    sorted_buckets = sorted(
        bucket_msgs.items(),
        key=lambda kv: (len(kv[1]), kv[0]),
        reverse=True,
    )[:8]
    highlight_moments = []
    for b_id, b_rows in sorted_buckets:
        b_start = b_id * window_ms
        b_end = b_start + window_ms
        participants_cnt = len({str(br["sender_uid"]) for br in b_rows if is_speaker(br)})
        sample_texts = [
            f"{br['sender_name_snapshot']}: "
            f"{safe_message_text(conv['platform'], br['msg_type'], br['content_text'], br['sender_uid'])[:60]}"
            for br in b_rows[:3]
            if is_speaker(br) and br["content_text"]
        ]
        highlight_moments.append(
            {
                "window_start_ms": b_start,
                "window_end_ms": b_end,
                "window_start_local": _ts_to_local(b_start).strftime("%Y-%m-%d %H:%M"),
                "window_end_local": _ts_to_local(b_end).strftime("%Y-%m-%d %H:%M"),
                "message_count": len(b_rows),
                "participants": participants_cnt,
                "intensity_score": len(b_rows) * max(1, participants_cnt),
                "sample_message_ids": [int(br["id"]) for br in b_rows[:5]],
                "preview": sample_texts,
            }
        )

    high_energy_analysis = build_high_energy_analysis(
        rows=rows,
        hourly_counts=hourly_counts,
        daily_counts=daily_counts,
        burst_windows=highlight_moments,
    )
    interaction_graph = _build_interaction_graph(rows=rows, sender_stats=sender_stats)
    if include_stars and conv["chat_type"] == "group":
        interaction_graph["timeline"] = timeline(rows, tr)

    sender_list = list(sender_stats.values())
    dragon_king_rank = sorted(sender_list, key=lambda x: x["message_count"], reverse=True)[:15]
    char_rank = sorted(sender_list, key=lambda x: x["char_count"], reverse=True)[:15]
    media_sticker_rank = sorted(
        [s for s in sender_list if s["image_sticker_count"] > 0],
        key=lambda x: x["image_sticker_count"],
        reverse=True,
    )[:15]

    text_row_count = 0
    text_max_id = 0
    for r in rows:
        if r["msg_type"] == "text":
            text_row_count += 1
            rid = int(r["id"])
            if rid > text_max_id:
                text_max_id = rid
    conv_word_cache_key = (
        _db_cache_identity(conn),
        "",
        "all",
        (int(conversation_id),),
        tr.mode,
        tr.year,
        tr.start_ms,
        tr.end_ms_inclusive,
        text_row_count,
        text_max_id,
    )

    report_result = {
        "conversation": {
            "id": conv["id"],
            "platform": conv["platform"],
            "chat_type": conv["chat_type"],
            "title": conv["title"],
            "external_chat_id": conv["external_chat_id"],
            "coverage_start_ms": int(conv["coverage_start_ms"]) if (conv["coverage_start_ms"] is not None and int(conv["coverage_start_ms"]) > 0) else None,
            "coverage_end_ms": int(conv["coverage_end_ms"]) if (conv["coverage_end_ms"] is not None and int(conv["coverage_end_ms"]) > 0) else None,
            "last_success_sync_at": conv["last_success_sync_at"],
        },
        "time_range": tr.to_dict(),
        "available_years": available_years,
        "summary": {
            "total_messages": len(rows),
            "unknown_time_messages": unknown_time_messages,
            "total_chars": total_chars,
            "active_days": len(daily_counts),
            "participant_count": len(sender_stats),
            "reply_count": reply_count,
            "mention_count": sum(mention_sent.values()),
            "media_attachments": len(media_rows),
            "msg_type_distribution": dict(sorted(msg_type_counts.items())),
        },
        "monthly_distribution": monthly_distribution,
        "daily_heatmap": [
            {"date": d, "count": c} for d, c in sorted(daily_counts.items())
        ],
        "hourly_distribution": [
            {"hour": h, "count": hourly_counts[h]} for h in range(24)
        ],
        "top_words": _compute_top_words(
            conn, spoken_bodies, merge_variants=merge_variants, limit=100, cache_key=conv_word_cache_key
        ),
        "bidirectional_stats": dm_bidirectional if conv["chat_type"] == "private" else None,
        "rankings": {
            "dragon_king": dragon_king_rank,
            "by_chars": char_rank,
            "by_image_sticker": media_sticker_rank,
        },
        "interaction_stats": {
            "reply_total": reply_count,
            "mention_sent_total": sum(mention_sent.values()),
            "mention_received_top": [
                {"target": k, "count": v} for k, v in mention_received.most_common(10)
            ],
        },
        "interaction_graph": interaction_graph,
        "high_energy_analysis": high_energy_analysis,
        "highlight_moments": highlight_moments[:5],
    }
    _cache_put_report(_CONV_REPORT_CACHE, _CONV_REPORT_CACHE_MAX, conv_report_cache_key, report_result)
    return report_result


WEEKDAY_LABELS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def build_high_energy_analysis(
    *,
    rows: list[Any],
    hourly_counts: list[int],
    daily_counts: collections.Counter[str],
    burst_windows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute peak hours, peak days, weekday distribution, and 7x24 heatmap matrix (excluding ts <= 0)."""
    timed_rows = [r for r in rows if int(r["timestamp_ms"]) > 0]
    total_msgs = max(1, len(timed_rows))
    peak_hours = [
        {
            "hour": h,
            "count": hourly_counts[h],
            "pct": round(hourly_counts[h] * 100.0 / total_msgs, 2),
        }
        for h in sorted(range(24), key=lambda x: (hourly_counts[x], -x), reverse=True)[:3]
        if hourly_counts[h] > 0
    ]

    daily_participants: dict[str, set[str]] = collections.defaultdict(set)
    weekday_counts = [0] * 7
    matrix_counts: collections.Counter[tuple[int, int]] = collections.Counter()

    for r in timed_rows:
        dt = _ts_to_local(int(r["timestamp_ms"]))
        d_str = dt.strftime("%Y-%m-%d")
        if is_speaker(r):
            daily_participants[d_str].add(str(r["sender_uid"]))
        wd = dt.weekday()
        weekday_counts[wd] += 1
        matrix_counts[(wd, dt.hour)] += 1

    peak_days = [
        {
            "date": d,
            "count": c,
            "participants": len(daily_participants.get(d, ())),
        }
        for d, c in daily_counts.most_common(5)
    ]
    weekday_distribution = [
        {"weekday": wd, "label": WEEKDAY_LABELS[wd], "count": weekday_counts[wd]}
        for wd in range(7)
    ]
    weekday_hour_matrix = [
        [wd, hr, matrix_counts.get((wd, hr), 0)]
        for wd in range(7)
        for hr in range(24)
    ]
    return {
        "burst_windows": burst_windows,
        "peak_hours": peak_hours,
        "peak_days": peak_days,
        "weekday_distribution": weekday_distribution,
        "weekday_hour_matrix": weekday_hour_matrix,
    }


def _build_interaction_graph(
    *,
    rows: list[sqlite3.Row],
    sender_stats: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Build directed/pairwise reply, @mention, and rapid-turn interaction graph."""
    names = {uid: str(st.get("display_name") or uid) for uid, st in sender_stats.items()}
    edge_stats: dict[tuple[str, str], dict[str, int]] = {}
    for row, dst, kind, _ in events(rows, names):
        pair = edge_stats.setdefault((row["sender_uid"], dst),
                                     {"weight": 0, "reply_count": 0, "mention_count": 0, "turn_count": 0})
        pair["weight"] += {"reply": 3, "mention": 2, "turn": 1}[kind]
        pair[kind + "_count"] += 1

    # Rank explicit exchanges before the graph limits and the adjacent-turn weights.
    direct: dict[tuple[str, str], list[int]] = {}
    for (src, dst), stats in edge_stats.items():
        if stats["reply_count"] or stats["mention_count"]:
            key = (src, dst) if src < dst else (dst, src)
            counts = direct.setdefault(key, [0, 0])
            counts[0] += stats["reply_count"]
            counts[1] += stats["mention_count"]
    ranking = [
        {"source": src, "target": dst,
         "source_name": (sender_stats.get(src) or {}).get("display_name", src),
         "target_name": (sender_stats.get(dst) or {}).get("display_name", dst),
         "replies": replies, "mentions": mentions}
        for (src, dst), (replies, mentions) in sorted(direct.items(), key=lambda p: (-sum(p[1]), p[0]))[:30]
    ]

    degree_map: collections.Counter[str] = collections.Counter()
    edges: list[dict[str, Any]] = []
    for (src, dst), vals in sorted(edge_stats.items(), key=lambda kv: kv[1]["weight"], reverse=True)[:60]:
        degree_map[src] += vals["weight"]
        degree_map[dst] += vals["weight"]
        edges.append(
            {
                "source": src,
                "source_name": (sender_stats.get(src) or {}).get("display_name", src),
                "target": dst,
                "target_name": (sender_stats.get(dst) or {}).get("display_name", dst),
                **vals,
            }
        )

    top_participants = sorted(
        [s for s in sender_stats.values() if s["sender_uid"] not in ("SYSTEM", "unknown")],
        key=lambda x: (degree_map.get(x["sender_uid"], 0), x["message_count"]),
        reverse=True,
    )[:30]
    nodes = [
        {
            "id": p["sender_uid"],
            "name": p["display_name"],
            "message_count": p["message_count"],
            "char_count": p["char_count"],
            "degree": degree_map.get(p["sender_uid"], 0),
        }
        for p in top_participants
    ]
    return {
        "nodes": nodes,
        "edges": edges,
        "direct_ranking": ranking,
        "total_interactions": sum(v["weight"] for v in edge_stats.values()),
    }


def personal_filters(
    conn: sqlite3.Connection, platform: str, scope: str, conversation_ids: list[int] | None,
    *, include_owners: bool = True,
) -> tuple[list[sqlite3.Row], dict[int, set[str]], list[str], list[Any]]:
    """Share the precise participant filter across the report and paged heatmap details."""
    if scope not in ("all", "self"):
        raise ValueError("Invalid personal scope")
    filters, args = [], []
    if platform:
        filters.append("c.platform = ?")
        args.append(platform)
    if conversation_ids is not None:
        filters.append("c.id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(conversation_ids))
    where = " WHERE " + " AND ".join(filters) if filters else ""
    chats = conn.execute(
        """SELECT c.*, a.external_uid AS account_external_uid, a.nickname AS account_nickname
           FROM conversations c JOIN accounts a ON a.id = c.account_id""" + where, args,
    ).fetchall()
    ids = [c["id"] for c in chats]
    owners = {}
    if include_owners or scope == "self":
        owners = {c["id"]: _derive_self_uids(conn, c["id"], c["account_external_uid"], c["external_chat_id"])
                  for c in chats}
    clauses = ["m.conversation_id IN (SELECT value FROM json_each(?))"]
    if scope == "self":
        account_ids = {c["id"]: c["account_external_uid"] for c in chats}

        def sent_by_me(cid, uid, raw, text):
            return not is_call_notice(text, raw) and classify_is_self(raw, uid, owners.get(cid, set()), account_ids.get(cid, ""))

        conn.create_function("sent_by_me", 4, sent_by_me)
        clauses += [SPEAKER_SQL,
                    "sent_by_me(m.conversation_id, m.sender_uid, m.raw_payload_json, m.content_text)"]
    return chats, owners, clauses, [json.dumps(ids)]


def word_usage(conn: sqlite3.Connection, *, word: str, platform="", scope="all", conversation_ids=None,
               sender_uid=None, account_id=None, offset=0, userdict_path=None,
               merge_variants: bool = False, variant: str | None = None, **dates) -> dict[str, Any]:
    """Count exact tokens (and optional variant groups), keeping pagination independent of sender totals."""
    term = normalize_token_key(word)
    if not term:
        raise ValueError("请输入一个词")
    ensure_jieba_initialized(userdict_path)
    tr = resolve_time_range(**dates)
    chats, _, clauses, args = personal_filters(conn, platform, scope, conversation_ids, include_owners=False)
    period, bounds = time_range_sql_clause(tr, "m.timestamp_ms")
    where_sql = f"m.msg_type='text' AND {' AND '.join(clauses)}{period}"
    sql_params = [*args, *bounds]

    stat_row = conn.execute(
        f"SELECT COUNT(*) AS cnt, COALESCE(MAX(m.id), 0) AS max_id FROM messages m WHERE {where_sql}",
        sql_params,
    ).fetchone()
    text_row_count = int(stat_row["cnt"]) if stat_row else 0
    text_max_id = int(stat_row["max_id"]) if stat_row else 0
    scope_conv_ids = tuple(sorted(int(c["id"]) for c in chats))
    cache_key = (
        _db_cache_identity(conn),
        str(platform or "").strip().lower(),
        scope,
        scope_conv_ids,
        tr.mode,
        tr.year,
        tr.start_ms,
        tr.end_ms_inclusive,
        text_row_count,
        text_max_id,
    )

    rules = load_variant_rules(conn) if merge_variants else None
    cached = _cache_get_corpus_words(cache_key)

    if cached is not None:
        extra_words, raw_counts = cached
        if merge_variants:
            group_variants = resolve_lookup_variants(
                term, raw_counts, merge_variants=True, rules=rules, discovered_words=extra_words
            )
        else:
            group_variants = [term]
    else:
        # Cold cache: compute corpus new words & raw token counts once, then cache for subsequent clicks.
        cold_bodies: list[str] = []
        cold_cur = conn.execute(
            f"""SELECT m.platform, m.sender_uid, m.msg_type, m.content_text, m.mentions_json, m.raw_payload_json, m.status
                FROM messages m
                WHERE {where_sql}""",
            sql_params,
        )
        while True:
            chunk = cold_cur.fetchmany(2000)
            if not chunk:
                break
            for r in chunk:
                body = spoken_text(r)
                if body:
                    cold_bodies.append(body)
        extra_words = discover_corpus_new_words(cold_bodies, STOPWORDS)
        raw_counts = count_spoken_words(cold_bodies, STOPWORDS, extra_words=extra_words)
        _cache_put_corpus_words(cache_key, extra_words, raw_counts)
        if merge_variants:
            group_variants = resolve_lookup_variants(
                term, raw_counts, merge_variants=True, rules=rules, discovered_words=extra_words
            )
        else:
            group_variants = [term]

    group_set = set(group_variants)
    active_variant = normalize_token_key(variant) if variant else ""
    active_set = {active_variant} if (active_variant and active_variant in group_set) else group_set
    needle_re = build_variant_needle_regex(group_set)

    # Stream rows through a fast C-level needle pre-filter so jieba & json.loads only run on candidate rows.
    candidate_rows: list[tuple[sqlite3.Row, str]] = []
    cur = conn.execute(
        f"""SELECT m.id,m.platform,m.conversation_id,m.account_id,m.sender_uid,m.sender_name_snapshot,
                   m.timestamp_ms,m.content_text,m.msg_type,m.mentions_json,m.raw_payload_json,m.status,
                   c.title AS conversation_title
            FROM messages m JOIN conversations c ON m.conversation_id=c.id
            WHERE {where_sql}
            ORDER BY m.timestamp_ms DESC,m.id DESC""",
        sql_params,
    )
    needle_search = needle_re.search if needle_re is not None else None
    while True:
        chunk = cur.fetchmany(2000)
        if not chunk:
            break
        for row in chunk:
            if needle_search is not None:
                ctext = row["content_text"] or ""
                if not needle_search(ctext):
                    rjson = row["raw_payload_json"] or ""
                    if len(rjson) <= 2 or ("\\u" not in rjson and not needle_search(rjson)):
                        continue
            body = spoken_text(row)
            if not body:
                continue
            if needle_search is not None and not needle_search(body):
                continue
            candidate_rows.append((row, body))

    variant_counts: collections.Counter[str] = collections.Counter()
    people: dict[tuple[int, str], dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    occurrences = messages = matched = 0

    for row, body in candidate_rows:
        spans: list[tuple[int, int]] = []
        for token, start, end in _ranked_tokens(body, extra_words=extra_words):
            if token in group_set:
                variant_counts[token] += 1
            if token in active_set:
                spans.append((start, end))
        hits = len(spans)
        if not hits:
            continue
        aid, uid = row["account_id"], row["sender_uid"]
        person = people.setdefault((aid, uid), {
            "sender_uid": uid, "account_id": aid, "name": row["sender_name_snapshot"] or uid,
            "conversation_id": row["conversation_id"], "platform": row["platform"],
            "count": 0, "messages": 0,
        })
        person["count"] += hits
        person["messages"] += 1
        occurrences += hits
        messages += 1
        if sender_uid and (uid != sender_uid or aid != account_id):
            continue
        if offset <= matched < offset + 40:
            pieces = _marked_excerpt(body, spans)
            items.append({"id": row["id"], "timestamp_ms": row["timestamp_ms"], "sender_uid": uid,
                          "conversation_id": row["conversation_id"], "conversation": row["conversation_title"],
                          "name": person["name"], "count": hits,
                          "text": "".join(pieces), "pieces": pieces})
        matched += 1

    # Fallback for arbitrary user-typed phrases/slang not tokenized as a single token.
    if occurrences == 0 and not variant_counts:
        pat = build_variant_needle_regex(active_set)
        if pat is not None:
            for row, body in candidate_rows:
                spans = [(m.start(), m.end()) for m in pat.finditer(body)]
                hits = len(spans)
                if not hits:
                    continue
                for s, e in spans:
                    variant_counts[normalize_token_key(body[s:e])] += 1
                aid, uid = row["account_id"], row["sender_uid"]
                person = people.setdefault((aid, uid), {
                    "sender_uid": uid, "account_id": aid, "name": row["sender_name_snapshot"] or uid,
                    "conversation_id": row["conversation_id"], "platform": row["platform"],
                    "count": 0, "messages": 0,
                })
                person["count"] += hits
                person["messages"] += 1
                occurrences += hits
                messages += 1
                if sender_uid and (uid != sender_uid or aid != account_id):
                    continue
                if offset <= matched < offset + 40:
                    pieces = _marked_excerpt(body, spans)
                    items.append({"id": row["id"], "timestamp_ms": row["timestamp_ms"], "sender_uid": uid,
                                  "conversation_id": row["conversation_id"], "conversation": row["conversation_title"],
                                  "name": person["name"], "count": hits,
                                  "text": "".join(pieces), "pieces": pieces})
                matched += 1

    variants_out = [{"word": w, "count": int(c)} for w, c in variant_counts.most_common() if c > 0]
    return {"word": term, "count": occurrences, "messages": messages, "matched": matched,
            "merged": bool(merge_variants and len(variants_out) > 1),
            "variants": variants_out,
            "senders": sorted(people.values(), key=lambda p: (-p["count"], -p["messages"], p["name"])),
            "items": items}


def generate_personal_report(
    conn: sqlite3.Connection,
    *,
    platform: str | None = None,
    scope: str = "all",
    conversation_ids: list[int] | None = None,
    highlight_window_minutes: int = 10,
    userdict_path: Path | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    merge_variants: bool = False,
) -> dict[str, Any]:
    """Build Personal Annual / Range Report across all conversations or filtered by platform."""
    plat_filter = str(platform or "").strip().lower()
    if plat_filter in ("", "all"):
        plat_filter = ""
    elif plat_filter not in ("wechat", "qq"):
        raise ValueError(f"Unsupported platform filter: {platform}")

    tr = resolve_time_range(
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
    )

    conv_rows, self_uids_by_conv, msg_wheres, q_params = personal_filters(
        conn, plat_filter, scope, conversation_ids
    )
    conv_meta: dict[int, dict[str, Any]] = {}
    for c in conv_rows:
        cid = int(c["id"])
        conv_meta[cid] = {
            "conversation_id": cid,
            "platform": str(c["platform"]),
            "chat_type": str(c["chat_type"]),
            "title": str(c["title"]),
            "account_external_uid": str(c["account_external_uid"]),
            "account_nickname": str(c["account_nickname"] or ""),
        }
    yr_where = "WHERE m.timestamp_ms > 0 AND " + " AND ".join(msg_wheres)
    yr_rows = conn.execute(
        f"""
        SELECT DISTINCT CAST(strftime('%Y', m.timestamp_ms / 1000.0, 'unixepoch', '+8 hours') AS INTEGER) AS yr
        FROM messages m
        {yr_where}
        ORDER BY yr ASC
        """,
        q_params,
    ).fetchall()
    available_years = [int(r["yr"]) for r in yr_rows if r["yr"] is not None]

    msg_clause, msg_params = time_range_sql_clause(tr, col="m.timestamp_ms")
    if msg_clause:
        msg_wheres.append(msg_clause.removeprefix(" AND "))
        q_params.extend(msg_params)
    msg_where_sql = f"WHERE {' AND '.join(msg_wheres)}" if msg_wheres else ""

    p_stat_row = conn.execute(
        f"""
        SELECT COUNT(*) AS cnt, COALESCE(MAX(m.id), 0) AS max_id,
               COALESCE(SUM(LENGTH(m.content_text)), 0) AS len_sum
        FROM messages m
        {msg_where_sql}
        """,
        q_params,
    ).fetchone()
    media_total = int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM message_media mm
            JOIN messages m ON m.id = mm.message_id
            {msg_where_sql}
            """,
            q_params,
        ).fetchone()[0]
    )
    p_rules_sig = (
        json.dumps(load_variant_rules(conn), sort_keys=True, ensure_ascii=False)
        if merge_variants
        else ""
    )
    pers_report_cache_key = (
        _db_cache_identity(conn),
        plat_filter,
        scope,
        tuple(sorted((int(c["id"]), str(c["title"] or "")) for c in conv_rows)),
        tr.mode,
        tr.year,
        tr.start_ms,
        tr.end_ms_inclusive,
        int(highlight_window_minutes),
        bool(merge_variants),
        int(p_stat_row["cnt"]) if p_stat_row else 0,
        int(p_stat_row["max_id"]) if p_stat_row else 0,
        int(p_stat_row["len_sum"]) if p_stat_row else 0,
        media_total,
        p_rules_sig,
    )
    cached_pers = _cache_get_report(_PERSONAL_REPORT_CACHE, pers_report_cache_key)
    if cached_pers is not None:
        return cached_pers

    rows = conn.execute(
        f"""
        SELECT m.id, m.conversation_id, m.platform, m.sender_uid, m.sender_name_snapshot,
               m.timestamp_ms, {MESSAGE_KIND_SQL} AS msg_type, m.content_text, m.mentions_json, m.raw_payload_json, m.status
        FROM messages m
        {msg_where_sql}
        ORDER BY m.timestamp_ms ASC, m.id ASC
        """,
        q_params,
    ).fetchall()

    ensure_jieba_initialized(userdict_path)

    daily_counts: collections.Counter[str] = collections.Counter()
    monthly_counts: collections.Counter[str] = collections.Counter()
    hourly_counts = [0] * 24
    msg_type_counts: collections.Counter[str] = collections.Counter()
    word_counts: collections.Counter[str] = collections.Counter()
    plat_counts: dict[str, dict[str, Any]] = {
        "wechat": {"messages": 0, "self_messages": 0, "chars": 0, "days": set(), "convs": set()},
        "qq": {"messages": 0, "self_messages": 0, "chars": 0, "days": set(), "convs": set()},
    }
    chat_stats: dict[int, dict[str, Any]] = {}

    self_messages = 0
    received_messages = 0
    system_messages = 0
    unknown_time_messages = 0
    total_chars = 0
    window_ms = highlight_window_minutes * 60 * 1000
    bucket_msgs: dict[int, list[sqlite3.Row]] = collections.defaultdict(list)

    spoken_bodies: list[str] = []
    for r in rows:
        cid = int(r["conversation_id"])
        plat = str(r["platform"])
        ts_ms = int(r["timestamp_ms"])
        d_str = ""
        if ts_ms > 0:
            dt = _ts_to_local(ts_ms)
            d_str = dt.strftime("%Y-%m-%d")
            m_str = dt.strftime("%Y-%m")
            daily_counts[d_str] += 1
            monthly_counts[m_str] += 1
            hourly_counts[dt.hour] += 1
        else:
            unknown_time_messages += 1

        mtype = report_type(r)
        msg_type_counts[mtype] += 1
        text = str(r["content_text"] or "")
        tlen = len(text)
        total_chars += tlen

        sender_uid = str(r["sender_uid"])
        is_self = scope == "self" or classify_is_self(
            r["raw_payload_json"], sender_uid, self_uids_by_conv[cid], conv_meta[cid]["account_external_uid"]
        )

        is_sys = mtype == "system" or sender_uid in ("SYSTEM", "unknown")
        if is_sys:
            system_messages += 1
        elif is_self:
            self_messages += 1
        else:
            received_messages += 1

        if plat in plat_counts:
            pc = plat_counts[plat]
            pc["messages"] += 1
            if is_self and not is_sys:
                pc["self_messages"] += 1
            pc["chars"] += tlen
            if d_str:
                pc["days"].add(d_str)
            pc["convs"].add(cid)

        cm = conv_meta.get(cid)
        if cm:
            cs = chat_stats.setdefault(
                cid,
                {
                    "conversation_id": cid,
                    "platform": cm["platform"],
                    "chat_type": cm["chat_type"],
                    "title": cm["title"],
                    "message_count": 0,
                    "self_messages": 0,
                    "peer_messages": 0,
                    "char_count": 0,
                },
            )
            cs["message_count"] += 1
            cs["char_count"] += tlen
            if not is_sys:
                if is_self:
                    cs["self_messages"] += 1
                else:
                    cs["peer_messages"] += 1

        body_spoken = spoken_text(r)
        if body_spoken:
            spoken_bodies.append(body_spoken)

        if ts_ms > 0:
            bucket_msgs[ts_ms // window_ms].append(r)

    if tr.mode == "year" and tr.year is not None:
        monthly_distribution = [
            {"month": f"{tr.year:04d}-{m:02d}", "count": monthly_counts.get(f"{tr.year:04d}-{m:02d}", 0)}
            for m in range(1, 13)
        ]
    else:
        monthly_distribution = [
            {"month": m, "count": c} for m, c in sorted(monthly_counts.items())
        ]

    sorted_buckets = sorted(bucket_msgs.items(), key=lambda kv: (len(kv[1]), kv[0]), reverse=True)[:8]
    burst_windows = []
    for b_id, b_rows in sorted_buckets:
        b_start = b_id * window_ms
        b_end = b_start + window_ms
        burst_windows.append(
            {
                "window_start_ms": b_start,
                "window_end_ms": b_end,
                "window_start_local": _ts_to_local(b_start).strftime("%Y-%m-%d %H:%M"),
                "window_end_local": _ts_to_local(b_end).strftime("%Y-%m-%d %H:%M"),
                "message_count": len(b_rows),
                "participants": len({str(br["sender_uid"]) for br in b_rows if is_speaker(br)}),
                "preview": [
                    f"{br['sender_name_snapshot']}: "
                    f"{safe_message_text(br['platform'], br['msg_type'], br['content_text'], br['sender_uid'])[:50]}"
                    for br in b_rows[:3]
                    if is_speaker(br) and br["content_text"]
                ],
            }
        )

    high_energy = build_high_energy_analysis(
        rows=rows,
        hourly_counts=hourly_counts,
        daily_counts=daily_counts,
        burst_windows=burst_windows,
    )

    priv_top = sorted(
        [c for c in chat_stats.values() if c["chat_type"] == "private"],
        key=lambda x: x["message_count"],
        reverse=True,
    )[:15]
    grp_top = sorted(
        [c for c in chat_stats.values() if c["chat_type"] == "group"],
        key=lambda x: x["message_count"],
        reverse=True,
    )[:15]

    p_text_count = 0
    p_text_max_id = 0
    for r in rows:
        if r["msg_type"] == "text":
            p_text_count += 1
            rid = int(r["id"])
            if rid > p_text_max_id:
                p_text_max_id = rid
    pers_word_cache_key = (
        _db_cache_identity(conn),
        plat_filter,
        scope,
        tuple(sorted(int(c["id"]) for c in conv_rows)),
        tr.mode,
        tr.year,
        tr.start_ms,
        tr.end_ms_inclusive,
        p_text_count,
        p_text_max_id,
    )

    non_sys = max(1, self_messages + received_messages)
    pers_result = {
        "platform": plat_filter or "all",
        "scope": scope,
        "time_range": tr.to_dict(),
        "available_years": available_years,
        "summary": {
            "total_messages": len(rows),
            "unknown_time_messages": unknown_time_messages,
            "self_messages": self_messages,
            "received_messages": received_messages,
            "system_messages": system_messages,
            "self_pct": round(self_messages * 100.0 / non_sys, 2),
            "total_chars": total_chars,
            "active_days": len(daily_counts),
            "conversation_count": len(chat_stats),
            "private_conversation_count": sum(1 for c in chat_stats.values() if c["chat_type"] == "private"),
            "group_conversation_count": sum(1 for c in chat_stats.values() if c["chat_type"] == "group"),
            "media_attachments": media_total,
            "msg_type_distribution": dict(sorted(msg_type_counts.items())),
        },
        "platform_breakdown": {
            k: {
                "messages": v["messages"],
                "self_messages": v["self_messages"],
                "chars": v["chars"],
                "active_days": len(v["days"]),
                "conversations": len(v["convs"]),
            }
            for k, v in plat_counts.items()
        },
        "monthly_distribution": monthly_distribution,
        "daily_heatmap": [{"date": d, "count": c} for d, c in sorted(daily_counts.items())],
        "hourly_distribution": [{"hour": h, "count": hourly_counts[h]} for h in range(24)],
        "top_words": _compute_top_words(
            conn, spoken_bodies, merge_variants=merge_variants, limit=100, cache_key=pers_word_cache_key
        ),
        "top_private_chats": priv_top,
        "top_group_chats": grp_top,
        "high_energy_analysis": high_energy,
    }
    _cache_put_report(_PERSONAL_REPORT_CACHE, _PERSONAL_REPORT_CACHE_MAX, pers_report_cache_key, pers_result)
    return pers_result
