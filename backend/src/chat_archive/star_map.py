"""Per-conversation social timeline and the exact event stream behind each edge."""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from collections import defaultdict

from chat_archive.message_text import safe_message_text
from chat_archive.time_range import LOCAL_TZ, resolve_time_range, time_range_sql_clause

from chat_archive.message_text import MESSAGE_KIND_SQL

_SYSTEM = {"", "SYSTEM", "unknown"}
# WeChat plain-text mentions end in a four-per-em space, even for names containing spaces.
_WX_TAG = re.compile(r"[@＠]([^@＠\r\n\u2005]{1,80})\u2005")


def is_call_notice(text: str, raw: str | None) -> bool:
    """Legacy QQNT marked call cards as text. Do not suppress users discussing a call."""
    if not text or not text.startswith("[通话]"):
        return False
    try:
        meta = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return False
    return isinstance(meta, dict) and str(meta.get("msg_type_raw")) == "19"


def report_type(row) -> str:
    kind = row["msg_type"]
    if kind == "text" and "content_text" in row.keys() and "raw_payload_json" in row.keys():
        if is_call_notice(row["content_text"], row["raw_payload_json"]):
            return "system"
    return kind


def is_speaker(row):
    return row["sender_uid"] not in _SYSTEM and report_type(row) != "system"


def _names(rows):
    names = {}
    for row in rows:
        if not is_speaker(row):
            continue
        uid = row["sender_uid"]
        name = row["sender_name_snapshot"]
        if name and name != uid:
            names[uid] = name
        elif uid not in names:
            names[uid] = uid
    return names


def _mentions(row):
    try:
        tags = json.loads(row["mentions_json"] or "[]")
    except (TypeError, ValueError):
        tags = []
    if isinstance(tags, list) and tags:
        yield from (t for t in tags if isinstance(t, dict))
    elif "content_text" in row.keys():
        for name in _WX_TAG.findall(row["content_text"] or ""):
            yield {"name": name}


def events(rows, names):
    """Emit (row, target UID, reason, referenced row). Never guess between namesakes."""
    external = {}
    # QQNT can reference a per-chat sequence number instead of a message ID.
    # Preserve ambiguity (including system rows) rather than guessing a recipient.
    sequences = {}
    need_seq = any("platform" in row.keys() and row["platform"] == "qq"
                   and row["reply_to_external_id"] for row in rows)
    aliases = defaultdict(set)
    for uid, name in names.items():
        if uid not in _SYSTEM:
            aliases[name.strip().casefold()].add(uid)
    for row in rows:
        if need_seq and row["platform"] == "qq":
            try:
                meta = json.loads(row["raw_payload_json"] or "{}")
            except (ValueError, TypeError):
                meta = {}
            if isinstance(meta, dict) and "msg_type_raw" in meta:
                seq = str(meta.get("seq") or "")
                if seq.isdecimal() and seq != "0":
                    sequences[seq] = row if seq not in sequences else None
        if not is_speaker(row):
            continue
        if "external_msg_id" in row.keys() and row["external_msg_id"]:
            external[str(row["external_msg_id"])] = row
        if "sender_name_snapshot" in row.keys() and row["sender_name_snapshot"]:
            aliases[row["sender_name_snapshot"].strip().casefold()].add(row["sender_uid"])
    previous = None
    for row in rows:
        if not is_speaker(row):
            continue
        src = row["sender_uid"]
        ref = str(row["reply_to_external_id"] or "")
        parent = external.get(ref)
        if parent is None and need_seq and ref and row["platform"] == "qq":
            candidate = sequences.get(ref)
            if (candidate is not None and is_speaker(candidate) and
                    0 < candidate["timestamp_ms"] <= row["timestamp_ms"]):
                parent = candidate
        if parent is not None and parent["sender_uid"] != src:
            yield row, parent["sender_uid"], "reply", parent
        for tag in _mentions(row):
            uid = str(tag.get("uid") or "").strip()
            name = str(tag.get("name") or "").lstrip("@＠").strip().casefold()
            if uid not in names:
                choices = aliases.get(name, set())
                if len(choices) != 1:
                    continue
                uid = next(iter(choices))
            if uid != src and uid not in _SYSTEM:
                yield row, uid, "mention", None
        ts = row["timestamp_ms"]
        if ts > 0:
            if (previous is not None and previous["sender_uid"] != src
                    and 0 <= ts - previous["timestamp_ms"] <= 120_000):
                yield row, previous["sender_uid"], "turn", previous
            previous = row


def _local(ts):
    return dt.datetime.fromtimestamp(ts / 1000, LOCAL_TZ)


class Frame:
    def __init__(self):
        self.nodes = {}
        self.days = defaultdict(set)
        self.edges = {}

    def member(self, uid):
        if uid not in self.nodes:
            self.nodes[uid] = {"id": uid, "messages": 0, "chars": 0, "hours": [0] * 24}
        return self.nodes[uid]

    def add(self, row, date):
        uid = row["sender_uid"]
        node = self.member(uid)
        node["messages"] += 1
        if row["msg_type"] == "text":
            node["chars"] += len(row["content_text"] or "")
        if date:
            node["hours"][date.hour] += 1
            self.days[uid].add(date.date())

    def link(self, src, dst, kind):
        self.member(dst)
        counts = self.edges.setdefault((src, dst), dict(source=src, target=dst, reply=0, mention=0, turn=0))
        counts[kind] += 1

    def export(self):
        return {"nodes": [dict(node, days=len(self.days[uid])) for uid, node in self.nodes.items()],
                "edges": list(self.edges.values())}


def timeline(rows, time_range):
    names = _names(rows)
    total = Frame()
    frames = defaultdict(Frame)
    months = {}
    for row in rows:
        if not is_speaker(row):
            continue
        date = _local(row["timestamp_ms"]) if row["timestamp_ms"] > 0 else None
        total.add(row, date)
        if date:
            key = date.strftime("%Y-%m")
            months[row["id"]] = key
            frames[key].add(row, date)
    for row, target, kind, _ in events(rows, names):
        total.link(row["sender_uid"], target, kind)
        if month := months.get(row["id"]):
            frames[month].link(row["sender_uid"], target, kind)
    current = dt.datetime.now(LOCAL_TZ).strftime("%Y-%m")
    first = time_range.start_date[:7] if time_range.start_date else min(frames, default=current)
    last = time_range.end_date[:7] if time_range.end_date else max(frames, default=first)
    # Anchor recent chats to this month, and historical archives to their last active month.
    if not time_range.end_date and frames and 0 <= _month_index(current) - _month_index(last) < 12:
        last = current
    if not time_range.start_date:
        first = min(first, _month_name(_month_index(last) - 11))
    return {"names": names, "total": total.export(),
            "months": [_month_name(i) for i in range(_month_index(first), _month_index(last) + 1)],
            "frames": {month: frame.export() for month, frame in frames.items()}}


def _month_index(month):
    return int(month[:4]) * 12 + int(month[5:]) - 1


def _month_name(index):
    year, month = divmod(index, 12)
    return f"{year:04}-{month + 1:02}"


def interaction_records(conn: sqlite3.Connection, conversation_id: int, *, source, target, month=None,
                        include_turns=False, offset=0, limit=40, **dates):
    if source == target:
        raise ValueError("请选择两位成员")
    tr = resolve_time_range(**dates)
    clause, params = time_range_sql_clause(tr)
    # Resolve the whole selected range before slicing by sending month, including
    # replies to another month. Use the same event stream as the on-screen totals.
    rows = conn.execute(
        f"""SELECT id,external_msg_id,sender_uid,sender_name_snapshot,timestamp_ms,{MESSAGE_KIND_SQL} AS msg_type,
                   reply_to_external_id,mentions_json,content_text,raw_payload_json,platform
            FROM messages m WHERE conversation_id=?{clause} ORDER BY timestamp_ms,id""",
        [conversation_id, *params],
    ).fetchall()
    matches = []
    for row, dst, kind, parent in events(rows, _names(rows)):
        if kind == "turn" and not include_turns:
            continue
        if (row["sender_uid"], dst) not in ((source, target), (target, source)):
            continue
        if month and (row["timestamp_ms"] <= 0 or _local(row["timestamp_ms"]).strftime("%Y-%m") != month):
            continue
        matches.append((row, dst, kind, parent))
    matches.reverse()

    def excerpt(r):
        return safe_message_text(r["platform"], r["msg_type"], r["content_text"] or "")[:240]

    return {"total": len(matches), "items": [
        dict(id=row["id"], timestamp_ms=row["timestamp_ms"], source=row["sender_uid"], target=dst,
             kind=kind, text=excerpt(row), original=excerpt(parent) if parent is not None else None)
        for row, dst, kind, parent in matches[offset:offset+limit]
    ]}
