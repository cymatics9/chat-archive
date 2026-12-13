"""Cross-platform friend identity merge, reversible unmerge, and unified annual reporting."""

from __future__ import annotations

import collections
import datetime
import json
import sqlite3
from pathlib import Path
from typing import Any


from chat_archive.db import ensure_jieba_initialized, init_db
from chat_archive.message_text import safe_message_text
from chat_archive.star_map import report_type, is_speaker
from chat_archive.reports import (
    _compute_top_words,
    _derive_self_uids,
    build_high_energy_analysis,
    classify_is_self,
    spoken_text,
)
from chat_archive.time_range import LOCAL_TZ, resolve_time_range, time_range_sql_clause


class PersonNotFoundError(ValueError):
    """Raised when a merged person ID does not exist."""


def _ts_to_local(ts_ms: int) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=LOCAL_TZ)


def list_identity_candidates(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """List private DM conversations across WeChat & QQ available for identity linking."""
    init_db(conn)
    rows = conn.execute(
        """
        SELECT c.id AS conversation_id, c.platform, c.external_chat_id AS external_uid,
               c.title AS display_name, c.coverage_start_ms, c.coverage_end_ms,
               COUNT(m.id) AS message_count,
               pi.id AS identity_id, pi.person_id, p.display_name AS linked_person_name
        FROM conversations c
        LEFT JOIN messages m ON m.conversation_id = c.id
        LEFT JOIN person_identities pi
          ON pi.platform = c.platform AND pi.external_uid = c.external_chat_id
        LEFT JOIN persons p ON p.id = pi.person_id
        WHERE c.chat_type = 'private'
        GROUP BY c.id
        ORDER BY c.platform ASC, message_count DESC, c.id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_person(conn: sqlite3.Connection, person_id: int) -> dict[str, Any] | None:
    init_db(conn)
    prow = conn.execute("SELECT * FROM persons WHERE id = ?", (person_id,)).fetchone()
    if prow is None:
        return None
    ident_rows = conn.execute(
        """
        SELECT pi.id, pi.person_id, pi.platform, pi.external_uid,
               c.id AS conversation_id, c.title AS conversation_title,
               (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
        FROM person_identities pi
        LEFT JOIN conversations c
          ON c.platform = pi.platform AND c.chat_type = 'private' AND c.external_chat_id = pi.external_uid
        WHERE pi.person_id = ?
        ORDER BY pi.platform ASC, pi.id ASC
        """,
        (person_id,),
    ).fetchall()
    d = dict(prow)
    d["identities"] = [dict(ir) for ir in ident_rows]
    return d


def list_persons(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    init_db(conn)
    prows = conn.execute("SELECT id FROM persons ORDER BY id DESC").fetchall()
    return [p for p in (get_person(conn, int(r["id"])) for r in prows) if p is not None]


def merge_person_identities(
    conn: sqlite3.Connection,
    display_name: str,
    identities: list[dict[str, str]],
    notes: str = "",
) -> dict[str, Any]:
    """Create a merged person linking one or more (platform, external_uid) friend identities."""
    init_db(conn)
    clean_name = str(display_name or "").strip()
    if not clean_name:
        raise ValueError("display_name is required")
    if not identities:
        raise ValueError("At least one identity is required to merge")

    deduped: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for item in identities:
        plat = str(item.get("platform") or "").strip().lower()
        uid = str(item.get("external_uid") or "").strip()
        if plat not in ("wechat", "qq"):
            raise ValueError(f"Unsupported platform: {plat}")
        if not uid:
            raise ValueError("external_uid cannot be empty")
        if (plat, uid) not in seen_pairs:
            seen_pairs.add((plat, uid))
            deduped.append((plat, uid))

    for plat, uid in deduped:
        existing = conn.execute(
            "SELECT person_id FROM person_identities WHERE platform = ? AND external_uid = ?",
            (plat, uid),
        ).fetchone()
        if existing is not None:
            raise ValueError(
                f"IDENTITY_ALREADY_MERGED: ({plat}, {uid}) is already linked to person #{existing['person_id']}"
            )

    try:
        conn.execute("BEGIN")
        p_cur = conn.execute(
            "INSERT INTO persons (display_name, notes) VALUES (?, ?)",
            (clean_name, str(notes or "")),
        )
        person_id = int(p_cur.lastrowid)
        for plat, uid in deduped:
            conn.execute(
                "INSERT INTO person_identities (person_id, platform, external_uid) VALUES (?, ?, ?)",
                (person_id, plat, uid),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    person = get_person(conn, person_id)
    assert person is not None
    return person


def add_identity_to_person(
    conn: sqlite3.Connection,
    person_id: int,
    platform: str,
    external_uid: str,
) -> dict[str, Any]:
    if get_person(conn, person_id) is None:
        raise PersonNotFoundError(f"Person {person_id} not found")
    plat = str(platform or "").strip().lower()
    uid = str(external_uid or "").strip()
    if plat not in ("wechat", "qq") or not uid:
        raise ValueError("Valid platform ('wechat'|'qq') and non-empty external_uid are required")
    existing = conn.execute(
        "SELECT person_id FROM person_identities WHERE platform = ? AND external_uid = ?",
        (plat, uid),
    ).fetchone()
    if existing is not None:
        if int(existing["person_id"]) != person_id:
            raise ValueError(f"IDENTITY_ALREADY_MERGED: ({plat}, {uid}) belongs to person #{existing['person_id']}")
    else:
        conn.execute(
            "INSERT INTO person_identities (person_id, platform, external_uid) VALUES (?, ?, ?)",
            (person_id, plat, uid),
        )
        conn.commit()
    updated = get_person(conn, person_id)
    assert updated is not None
    return updated


def remove_identity_from_person(
    conn: sqlite3.Connection,
    person_id: int,
    identity_id: int,
) -> dict[str, Any]:
    if get_person(conn, person_id) is None:
        raise PersonNotFoundError(f"Person {person_id} not found")
    cur = conn.execute(
        "DELETE FROM person_identities WHERE id = ? AND person_id = ?",
        (identity_id, person_id),
    )
    if cur.rowcount == 0:
        raise ValueError(f"Identity {identity_id} not linked to person {person_id}")
    rem = int(conn.execute("SELECT COUNT(*) FROM person_identities WHERE person_id = ?", (person_id,)).fetchone()[0])
    if rem == 0:
        conn.execute("DELETE FROM persons WHERE id = ?", (person_id,))
        conn.commit()
        return {"deleted_person": True, "person_id": person_id}
    conn.commit()
    return {"deleted_person": False, "person": get_person(conn, person_id)}


def unmerge_person(conn: sqlite3.Connection, person_id: int) -> bool:
    init_db(conn)
    cur = conn.execute("DELETE FROM persons WHERE id = ?", (person_id,))
    conn.commit()
    return cur.rowcount > 0


def resolve_person_conversation_ids(conn: sqlite3.Connection, person_id: int) -> list[int]:
    """Return private DM conversation IDs linked to a merged person."""
    rows = conn.execute(
        """
        SELECT DISTINCT c.id
        FROM person_identities pi
        JOIN conversations c
          ON c.platform = pi.platform AND c.chat_type = 'private' AND c.external_chat_id = pi.external_uid
        WHERE pi.person_id = ?
        ORDER BY c.id ASC
        """,
        (person_id,),
    ).fetchall()
    return [int(r["id"]) for r in rows]


def generate_person_cross_platform_report(
    conn: sqlite3.Connection,
    person_id: int,
    *,
    highlight_window_minutes: int = 10,
    userdict_path: Path | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> dict[str, Any]:
    """Compute unified cross-platform WeChat + QQ annual/range report for a merged friend."""
    person = get_person(conn, person_id)
    if person is None:
        raise PersonNotFoundError(f"Person {person_id} not found")

    tr = resolve_time_range(
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
    )

    conv_rows = conn.execute(
        """
        SELECT c.*, a.external_uid AS account_external_uid, a.nickname AS account_nickname
        FROM person_identities pi
        JOIN conversations c
          ON c.platform = pi.platform AND c.chat_type = 'private' AND c.external_chat_id = pi.external_uid
        JOIN accounts a ON a.id = c.account_id
        WHERE pi.person_id = ?
        ORDER BY c.platform ASC, c.id ASC
        """,
        (person_id,),
    ).fetchall()

    conv_ids = [int(c["id"]) for c in conv_rows]
    account_ids = {c["id"]: c["account_external_uid"] for c in conv_rows}
    self_uids_by_conv: dict[int, set[str]] = {}
    for c in conv_rows:
        cid = int(c["id"])
        self_uids_by_conv[cid] = _derive_self_uids(
            conn,
            cid,
            str(c["account_external_uid"] or ""),
            str(c["external_chat_id"] or ""),
        )

    available_years: list[int] = []
    rows: list[sqlite3.Row] = []
    media_total = 0
    if conv_ids:
        placeholders = ",".join("?" for _ in conv_ids)
        yr_rows = conn.execute(
            f"""
            SELECT DISTINCT CAST(strftime('%Y', timestamp_ms / 1000.0, 'unixepoch', '+8 hours') AS INTEGER) AS yr
            FROM messages
            WHERE conversation_id IN ({placeholders}) AND timestamp_ms > 0
            ORDER BY yr ASC
            """,
            conv_ids,
        ).fetchall()
        available_years = [int(r["yr"]) for r in yr_rows if r["yr"] is not None]

        msg_clause, msg_params = time_range_sql_clause(tr, col="m.timestamp_ms")
        rows = conn.execute(
            f"""
            SELECT m.id, m.conversation_id, m.platform, m.sender_uid, m.sender_name_snapshot,
                   m.timestamp_ms, m.msg_type, m.content_text, m.reply_to_external_id, m.mentions_json, m.status,
                   m.raw_payload_json
            FROM messages m
            WHERE m.conversation_id IN ({placeholders}){msg_clause}
            ORDER BY m.timestamp_ms ASC, m.id ASC
            """,
            [*conv_ids, *msg_params],
        ).fetchall()

        media_clause, media_params = time_range_sql_clause(tr, col="m.timestamp_ms")
        media_total = int(
            conn.execute(
                f"""
                SELECT COUNT(*)
                FROM message_media mm
                JOIN messages m ON m.id = mm.message_id
                WHERE m.conversation_id IN ({placeholders}){media_clause}
                """,
                [*conv_ids, *media_params],
            ).fetchone()[0]
        )

    ensure_jieba_initialized(userdict_path)

    daily_total: collections.Counter[str] = collections.Counter()
    daily_plat: dict[str, collections.Counter[str]] = {"wechat": collections.Counter(), "qq": collections.Counter()}
    monthly_total: collections.Counter[str] = collections.Counter()
    monthly_plat: dict[str, collections.Counter[str]] = {"wechat": collections.Counter(), "qq": collections.Counter()}
    hourly_total = [0] * 24
    hourly_plat = {"wechat": [0] * 24, "qq": [0] * 24}
    msg_type_counts: collections.Counter[str] = collections.Counter()
    word_counts: collections.Counter[str] = collections.Counter()

    plat_summary: dict[str, dict[str, Any]] = {
        "wechat": {"messages": 0, "chars": 0, "active_days_set": set(), "self_messages": 0, "peer_messages": 0},
        "qq": {"messages": 0, "chars": 0, "active_days_set": set(), "self_messages": 0, "peer_messages": 0},
    }

    total_chars = 0
    unknown_time_messages = 0
    reply_count = 0
    mention_count = 0
    window_ms = highlight_window_minutes * 60 * 1000
    bucket_msgs: dict[int, list[sqlite3.Row]] = collections.defaultdict(list)

    spoken_bodies: list[str] = []
    for r in rows:
        plat = str(r["platform"])
        ts_ms = int(r["timestamp_ms"])
        d_str = ""
        if ts_ms > 0:
            dt = _ts_to_local(ts_ms)
            d_str = dt.strftime("%Y-%m-%d")
            m_str = dt.strftime("%Y-%m")
            daily_total[d_str] += 1
            monthly_total[m_str] += 1
            hourly_total[dt.hour] += 1
            if plat in plat_summary:
                daily_plat[plat][d_str] += 1
                monthly_plat[plat][m_str] += 1
                hourly_plat[plat][dt.hour] += 1
        else:
            unknown_time_messages += 1

        mtype = report_type(r)
        msg_type_counts[mtype] += 1
        text = str(r["content_text"] or "")
        tlen = len(text)
        total_chars += tlen
        if r["reply_to_external_id"]:
            reply_count += 1
        try:
            mentions = json.loads(r["mentions_json"] or "[]")
        except Exception:
            mentions = []
        mention_count += len(mentions)

        cid = int(r["conversation_id"])
        is_self_msg = classify_is_self(
            r["raw_payload_json"],
            str(r["sender_uid"]),
            self_uids_by_conv.get(cid, set()),
            account_ids[cid],
        )

        if plat in plat_summary:
            ps = plat_summary[plat]
            ps["messages"] += 1
            ps["chars"] += tlen
            if d_str:
                ps["active_days_set"].add(d_str)
            if mtype != "system":
                if is_self_msg:
                    ps["self_messages"] += 1
                else:
                    ps["peer_messages"] += 1

        body_spoken = spoken_text(r)
        if body_spoken:
            spoken_bodies.append(body_spoken)

        if ts_ms > 0:
            bucket_msgs[ts_ms // window_ms].append(r)

    if tr.mode == "year" and tr.year is not None:
        monthly_keys = [f"{tr.year:04d}-{m:02d}" for m in range(1, 13)]
    else:
        monthly_keys = sorted(monthly_total.keys())
    monthly_distribution = [
        {
            "month": mk,
            "count": monthly_total.get(mk, 0),
            "wechat": monthly_plat["wechat"].get(mk, 0),
            "qq": monthly_plat["qq"].get(mk, 0),
        }
        for mk in monthly_keys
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
                "platforms": sorted({str(br["platform"]) for br in b_rows}),
                "sample_message_ids": [int(br["id"]) for br in b_rows[:5]],
                "preview": [
                    f"[{br['platform']}] {br['sender_name_snapshot']}: "
                    f"{safe_message_text(br['platform'], br['msg_type'], br['content_text'])[:50]}"
                    for br in b_rows[:3]
                    if is_speaker(br) and br["content_text"]
                ],
            }
        )

    high_energy = build_high_energy_analysis(
        rows=rows,
        hourly_counts=hourly_total,
        daily_counts=daily_total,
        burst_windows=burst_windows,
    )

    total_msgs = len(rows)
    wx_msgs = plat_summary["wechat"]["messages"]
    qq_msgs = plat_summary["qq"]["messages"]
    breakdown_out = {
        p: {
            "messages": d["messages"],
            "chars": d["chars"],
            "active_days": len(d["active_days_set"]),
            "self_messages": d["self_messages"],
            "peer_messages": d["peer_messages"],
        }
        for p, d in plat_summary.items()
    }

    return {
        "person": person,
        "time_range": tr.to_dict(),
        "available_years": available_years,
        "linked_conversations": [
            {"id": int(c["id"]), "platform": c["platform"], "title": c["title"], "external_chat_id": c["external_chat_id"]}
            for c in conv_rows
        ],
        "summary": {
            "total_messages": total_msgs,
            "unknown_time_messages": unknown_time_messages,
            "wechat_messages": wx_msgs,
            "qq_messages": qq_msgs,
            "wechat_pct": round(wx_msgs * 100.0 / max(1, total_msgs), 2),
            "qq_pct": round(qq_msgs * 100.0 / max(1, total_msgs), 2),
            "active_days": len(daily_total),
            "total_chars": total_chars,
            "reply_count": reply_count,
            "mention_count": mention_count,
            "media_attachments": media_total,
            "msg_type_distribution": dict(sorted(msg_type_counts.items())),
        },
        "platform_breakdown": breakdown_out,
        "monthly_distribution": monthly_distribution,
        "daily_heatmap": [
            {
                "date": d,
                "count": c,
                "wechat": daily_plat["wechat"].get(d, 0),
                "qq": daily_plat["qq"].get(d, 0),
            }
            for d, c in sorted(daily_total.items())
        ],
        "hourly_distribution": [
            {
                "hour": h,
                "count": hourly_total[h],
                "wechat": hourly_plat["wechat"][h],
                "qq": hourly_plat["qq"][h],
            }
            for h in range(24)
        ],
        "top_words": _compute_top_words(conn, spoken_bodies, merge_variants=False, limit=100),
        "high_energy_analysis": high_energy,
    }
