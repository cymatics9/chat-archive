"""Unified time-range resolution for annual reports, API, CLI, and portable HTML export."""

from __future__ import annotations

import datetime
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=8))
TIMEZONE_LABEL = "UTC+08:00"

TimeRangeMode = Literal["all", "year", "custom"]


@dataclass(frozen=True, slots=True)
class ResolvedTimeRange:
    mode: TimeRangeMode
    label: str
    year: int | None
    start_date: str | None
    end_date: str | None
    start_ms: int | None
    end_ms_exclusive: int | None
    end_ms_inclusive: int | None
    timezone: str = TIMEZONE_LABEL

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "label": self.label,
            "year": self.year,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "start_ms": self.start_ms,
            "end_ms_exclusive": self.end_ms_exclusive,
            "end_ms_inclusive": self.end_ms_inclusive,
            "timezone": self.timezone,
        }

    def slug(self) -> str:
        if self.mode == "year" and self.year is not None:
            return str(self.year)
        if self.mode == "custom":
            s = (self.start_date or "start").replace("-", "")
            e = (self.end_date or "end").replace("-", "")
            return f"{s}_{e}"
        return "all"


def is_valid_timestamp_ms(ts_ms: Any) -> bool:
    """Return True only when ts_ms represents a positive timestamp (excludes missing/zero 1970-01-01)."""
    if ts_ms is None:
        return False
    try:
        return int(ts_ms) > 0
    except (TypeError, ValueError):
        return False


def _parse_date_start_ms(date_str: str) -> tuple[int, str]:
    try:
        d = datetime.date.fromisoformat(date_str.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid date format '{date_str}', expected YYYY-MM-DD") from exc
    dt = datetime.datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=LOCAL_TZ)
    return int(dt.timestamp() * 1000), d.isoformat()


def _parse_date_end_exclusive_ms(date_str: str) -> tuple[int, str]:
    try:
        d = datetime.date.fromisoformat(date_str.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid date format '{date_str}', expected YYYY-MM-DD") from exc
    next_day = d + datetime.timedelta(days=1)
    dt = datetime.datetime(next_day.year, next_day.month, next_day.day, 0, 0, 0, tzinfo=LOCAL_TZ)
    return int(dt.timestamp() * 1000), d.isoformat()


def resolve_time_range(
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> ResolvedTimeRange:
    """Resolve and validate mutually consistent report/export time boundaries."""
    s_date = start_date.strip() if isinstance(start_date, str) and start_date.strip() else None
    e_date = end_date.strip() if isinstance(end_date, str) and end_date.strip() else None

    if year is not None and any(v is not None for v in (s_date, e_date, start_ms, end_ms)):
        raise ValueError("Cannot combine 'year' with explicit date or timestamp range")

    if (s_date is not None or e_date is not None) and (start_ms is not None or end_ms is not None):
        raise ValueError("Cannot combine YYYY-MM-DD dates with raw start_ms/end_ms")

    if year is not None:
        if year < 1970 or year > 2100:
            raise ValueError(f"Year out of supported range: {year}")
        start_dt = datetime.datetime(year, 1, 1, 0, 0, 0, tzinfo=LOCAL_TZ)
        end_dt = datetime.datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=LOCAL_TZ)
        s_ms = int(start_dt.timestamp() * 1000)
        e_excl = int(end_dt.timestamp() * 1000)
        return ResolvedTimeRange(
            mode="year",
            label=f"{year} 年度 ({year}-01-01 ~ {year}-12-31)",
            year=year,
            start_date=f"{year}-01-01",
            end_date=f"{year}-12-31",
            start_ms=s_ms,
            end_ms_exclusive=e_excl,
            end_ms_inclusive=e_excl - 1,
        )

    if s_date is not None or e_date is not None:
        s_ms: int | None = None
        e_excl: int | None = None
        norm_s: str | None = None
        norm_e: str | None = None
        if s_date is not None:
            s_ms, norm_s = _parse_date_start_ms(s_date)
        if e_date is not None:
            e_excl, norm_e = _parse_date_end_exclusive_ms(e_date)
        if s_ms is not None and e_excl is not None and s_ms >= e_excl:
            raise ValueError(f"Invalid date range: start_date ({norm_s}) is after end_date ({norm_e})")
        label = f"{norm_s or '...'} ~ {norm_e or '...'}"
        return ResolvedTimeRange(
            mode="custom",
            label=label,
            year=None,
            start_date=norm_s,
            end_date=norm_e,
            start_ms=s_ms,
            end_ms_exclusive=e_excl,
            end_ms_inclusive=(e_excl - 1) if e_excl is not None else None,
        )

    if start_ms is not None or end_ms is not None:
        s_ms = int(start_ms) if start_ms is not None else None
        e_excl = (int(end_ms) + 1) if end_ms is not None else None
        if s_ms is not None and e_excl is not None and s_ms >= e_excl:
            raise ValueError("Invalid timestamp range: start_ms > end_ms")
        s_str = (
            datetime.datetime.fromtimestamp(s_ms / 1000.0, tz=LOCAL_TZ).strftime("%Y-%m-%d")
            if s_ms is not None
            else None
        )
        e_str = (
            datetime.datetime.fromtimestamp((e_excl - 1) / 1000.0, tz=LOCAL_TZ).strftime("%Y-%m-%d")
            if e_excl is not None
            else None
        )
        return ResolvedTimeRange(
            mode="custom",
            label=f"{s_str or '...'} ~ {e_str or '...'}",
            year=None,
            start_date=s_str,
            end_date=e_str,
            start_ms=s_ms,
            end_ms_exclusive=e_excl,
            end_ms_inclusive=(e_excl - 1) if e_excl is not None else None,
        )

    return ResolvedTimeRange(
        mode="all",
        label="全时段",
        year=None,
        start_date=None,
        end_date=None,
        start_ms=None,
        end_ms_exclusive=None,
        end_ms_inclusive=None,
    )


def time_range_sql_clause(
    tr: ResolvedTimeRange,
    col: str = "timestamp_ms",
) -> tuple[str, list[int]]:
    """Build parameterized SQL AND conditions using [start_ms, end_ms_exclusive)."""
    clauses: list[str] = []
    params: list[int] = []
    if tr.start_ms is not None:
        clauses.append(f"{col} >= ?")
        params.append(tr.start_ms)
    if tr.end_ms_exclusive is not None:
        if tr.start_ms is None:
            clauses.append(f"{col} > 0")
        clauses.append(f"{col} < ?")
        params.append(tr.end_ms_exclusive)
    if not clauses:
        return "", []
    return " AND " + " AND ".join(clauses), params


def list_conversation_years(conn: sqlite3.Connection, conversation_id: int) -> list[int]:
    """Return sorted distinct local (UTC+8) years that have positive timestamps in this conversation."""
    rows = conn.execute(
        "SELECT timestamp_ms FROM messages WHERE conversation_id = ? AND timestamp_ms > 0",
        (conversation_id,),
    ).fetchall()
    years = {
        datetime.datetime.fromtimestamp(int(r["timestamp_ms"]) / 1000.0, tz=LOCAL_TZ).year
        for r in rows
    }
    return sorted(years)
