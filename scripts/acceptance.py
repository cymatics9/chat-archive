#!/usr/bin/env python3
"""Phase 1 hard acceptance runner (S1-S7) against docs/phase0-expected.json.

Each scenario uses a fresh temporary SQLite database and media repository so
same-package repeat imports and cross-package overlapping deduplication are
verified in complete isolation.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))
sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\tests")))

from chat_archive.db import connect_db, init_db  # noqa: E402
from chat_archive.ingest import ingest_path  # noqa: E402
from chat_archive.media import count_media_files_on_disk  # noqa: E402
from fallback_fixtures import ensure_fallback_fixtures  # noqa: E402

PROJECT_ROOT = Path(r"D:\Geminitest\chat-archive")
EXPECTED_PATH = PROJECT_ROOT / "docs" / "phase0-expected.json"
OUT_JSON = PROJECT_ROOT / "docs" / "phase1-acceptance-report.json"
OUT_MD = PROJECT_ROOT / "docs" / "phase1-acceptance-report.md"


def load_source_ids(main_json: Path, platform: str) -> set[str]:
    data = json.loads(main_json.read_text(encoding="utf-8"))
    key = "platformMessageId" if platform == "wechat" else "id"
    return {str(m[key]) for m in data["messages"]}


def run_s1_same_package_repeat(expected: dict[str, Any]) -> list[dict[str, Any]]:
    """S1: Import each of the 8 packages twice into its own fresh DB."""
    results = []
    for group_key, ginfo in expected["groups"].items():
        platform = ginfo["platform"]
        for part_name in ("part1", "part2"):
            pinfo = ginfo[part_name]
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                conn = connect_db(tmp_path / "s1.db")
                init_db(conn)
                media_root = tmp_path / "media"

                b1 = ingest_path(conn, pinfo["part_dir"], media_root=media_root)[0]
                media_files_after_first = count_media_files_on_disk(media_root)

                b2 = ingest_path(conn, pinfo["part_dir"], media_root=media_root)[0]
                media_files_after_second = count_media_files_on_disk(media_root)

                total_in_db = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                conn.close()

                n = pinfo["message_count"]
                ok = (
                    b1["is_repeat_package"] is False
                    and b1["inserted_count"] == n
                    and b2["is_repeat_package"] is True
                    and b2["inserted_count"] == 0
                    and b2["matched_existing_count"] == n
                    and b2["changed_existing_count"] == 0
                    and total_in_db == n
                    and media_files_after_first == media_files_after_second
                )
                results.append(
                    {
                        "group": group_key,
                        "part": part_name,
                        "expected_count": n,
                        "first_inserted": b1["inserted_count"],
                        "second_is_repeat": b2["is_repeat_package"],
                        "second_inserted": b2["inserted_count"],
                        "second_matched": b2["matched_existing_count"],
                        "db_total": total_in_db,
                        "media_files_1": media_files_after_first,
                        "media_files_2": media_files_after_second,
                        "pass": ok,
                    }
                )
    return results


def run_s2_s3_cross_package_overlap(expected: dict[str, Any]) -> list[dict[str, Any]]:
    """S2 (P1->P2) and S3 (P2->P1) cross-package overlapping deduplication."""
    results = []
    for group_key, ginfo in expected["groups"].items():
        platform = ginfo["platform"]
        ov = ginfo["overlap"]
        p1 = ginfo["part1"]
        p2 = ginfo["part2"]
        expected_union_ids = load_source_ids(Path(p1["main_json"]), platform) | load_source_ids(
            Path(p2["main_json"]), platform
        )

        # S2: P1 -> P2
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            conn = connect_db(tmp_path / "s2.db")
            init_db(conn)
            media_root = tmp_path / "media"

            b1 = ingest_path(conn, p1["part_dir"], media_root=media_root)[0]
            b2 = ingest_path(conn, p2["part_dir"], media_root=media_root)[0]
            db_ids_s2 = {
                r[0] for r in conn.execute("SELECT external_msg_id FROM messages").fetchall()
            }
            conn.close()

            s2_ok = (
                b1["inserted_count"] == p1["message_count"]
                and b2["inserted_count"] == ov["only_p2"]
                and b2["matched_existing_count"] == ov["both"]
                and b2["changed_existing_count"] == 0
                and len(db_ids_s2) == ov["union"]
                and db_ids_s2 == expected_union_ids
            )

        # S3: P2 -> P1 (order independence)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            conn = connect_db(tmp_path / "s3.db")
            init_db(conn)
            media_root = tmp_path / "media"

            r1 = ingest_path(conn, p2["part_dir"], media_root=media_root)[0]
            r2 = ingest_path(conn, p1["part_dir"], media_root=media_root)[0]
            db_ids_s3 = {
                r[0] for r in conn.execute("SELECT external_msg_id FROM messages").fetchall()
            }
            conn.close()

            s3_ok = (
                r1["inserted_count"] == p2["message_count"]
                and r2["inserted_count"] == ov["only_p1"]
                and r2["matched_existing_count"] == ov["both"]
                and r2["changed_existing_count"] == 0
                and len(db_ids_s3) == ov["union"]
                and db_ids_s3 == db_ids_s2
            )

        results.append(
            {
                "group": group_key,
                "expected_only_p1": ov["only_p1"],
                "expected_both": ov["both"],
                "expected_only_p2": ov["only_p2"],
                "expected_union": ov["union"],
                "s2_p2_inserted": b2["inserted_count"],
                "s2_p2_matched": b2["matched_existing_count"],
                "s2_db_count": len(db_ids_s2),
                "s2_pass": s2_ok,
                "s3_p1_inserted": r2["inserted_count"],
                "s3_p1_matched": r2["matched_existing_count"],
                "s3_db_count": len(db_ids_s3),
                "s3_pass": s3_ok,
                "pass": s2_ok and s3_ok,
            }
        )
    return results


def run_s4_mixed_all_8_twice(expected: dict[str, Any]) -> dict[str, Any]:
    """S4: Import P1, P2, P1, P2 across all 4 groups into one unified DB."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        conn = connect_db(tmp_path / "s4.db")
        init_db(conn)
        media_root = tmp_path / "media"

        batches = []
        for group_key, ginfo in expected["groups"].items():
            for round_idx in (1, 2):
                for part_name in ("part1", "part2"):
                    batches.extend(
                        ingest_path(conn, ginfo[part_name]["part_dir"], media_root=media_root)
                    )

        total_msgs = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        conv_counts = {
            r["title"]: r["cnt"]
            for r in conn.execute(
                """
                SELECT c.title, COUNT(m.id) AS cnt
                FROM conversations c JOIN messages m ON m.conversation_id = c.id
                GROUP BY c.id
                """
            ).fetchall()
        }
        changed_total = sum(b["changed_existing_count"] for b in batches)
        conn.close()

        ok = (
            total_msgs == expected["total_union_messages"]
            and changed_total == 0
            and len(conv_counts) == 4
        )
        return {
            "total_batches": len(batches),
            "expected_total_union": expected["total_union_messages"],
            "actual_total_messages": total_msgs,
            "changed_existing_total": changed_total,
            "conversation_counts": conv_counts,
            "pass": ok,
        }


def run_s5_same_second_preservation(expected: dict[str, Any]) -> dict[str, Any]:
    """S5: Verify same-second messages in wx-dm are never dropped."""
    ginfo = expected["groups"]["wx-dm"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        conn = connect_db(tmp_path / "s5.db")
        init_db(conn)
        media_root = tmp_path / "media"
        ingest_path(conn, ginfo["part1"]["part_dir"], media_root=media_root)
        ingest_path(conn, ginfo["part2"]["part_dir"], media_root=media_root)

        rows = conn.execute(
            "SELECT timestamp_ms, COUNT(*) AS cnt FROM messages GROUP BY timestamp_ms HAVING cnt > 1"
        ).fetchall()
        multi_buckets = len(rows)
        sample_pair = conn.execute(
            "SELECT external_msg_id, msg_type, content_text FROM messages WHERE timestamp_ms = 1725524345000 ORDER BY id"
        ).fetchall()
        conn.close()

        ok = multi_buckets > 0 and len(sample_pair) == 2
        return {
            "same_second_buckets_in_db": multi_buckets,
            "sample_1725524345_count": len(sample_pair),
            "pass": ok,
        }


def run_s6_fallback_rules() -> dict[str, Any]:
    """S6: Verify ID-less fallback rules (same-pkg idempotent, cross-pkg non-merge, same-ts-same-text)."""
    fixtures = ensure_fallback_fixtures()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        conn = connect_db(tmp_path / "s6.db")
        init_db(conn)
        media_root = tmp_path / "media"

        b1 = ingest_path(conn, fixtures["p1"], media_root=media_root)[0]
        b2 = ingest_path(conn, fixtures["p1"], media_root=media_root)[0]
        b3 = ingest_path(conn, fixtures["p2"], media_root=media_root)[0]
        total_rows = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        same_text_rows = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE timestamp_ms = 1760000100000 AND content_text = '收到'"
        ).fetchone()[0]
        conn.close()

        ok = (
            b1["inserted_count"] == 3
            and b2["is_repeat_package"] is True
            and b2["inserted_count"] == 0
            and b2["matched_existing_count"] == 3
            and b3["inserted_count"] == 2
            and b3["ambiguous_count"] == 2
            and total_rows == 5
            and same_text_rows == 2
        )
        return {
            "p1_first_inserted": b1["inserted_count"],
            "p1_repeat_inserted": b2["inserted_count"],
            "p2_cross_inserted": b3["inserted_count"],
            "p2_ambiguous": b3["ambiguous_count"],
            "total_rows": total_rows,
            "same_ts_same_text_preserved": same_text_rows,
            "pass": ok,
        }


def run_s7_media_accounting(expected: dict[str, Any]) -> list[dict[str, Any]]:
    """S7: Verify each batch's media referenced/ready/missing/orphan matches oracle."""
    results = []
    for group_key, ginfo in expected["groups"].items():
        for part_name in ("part1", "part2"):
            pinfo = ginfo[part_name]
            exp_m = pinfo["media"]
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                conn = connect_db(tmp_path / "s7.db")
                init_db(conn)
                b = ingest_path(conn, pinfo["part_dir"], media_root=tmp_path / "media")[0]
                conn.close()
                ok = (
                    b["media_referenced"] == exp_m["referenced"]
                    and b["media_ready"] == exp_m["ready"]
                    and b["media_missing"] == exp_m["missing"]
                    and b["media_orphan_files"] == exp_m["orphan_count"]
                )
                results.append(
                    {
                        "group": group_key,
                        "part": part_name,
                        "expected": exp_m,
                        "actual": {
                            "referenced": b["media_referenced"],
                            "ready": b["media_ready"],
                            "missing": b["media_missing"],
                            "orphan_count": b["media_orphan_files"],
                        },
                        "pass": ok,
                    }
                )
    return results


def main() -> int:
    expected = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))
    s1 = run_s1_same_package_repeat(expected)
    s2_s3 = run_s2_s3_cross_package_overlap(expected)
    s4 = run_s4_mixed_all_8_twice(expected)
    s5 = run_s5_same_second_preservation(expected)
    s6 = run_s6_fallback_rules()
    s7 = run_s7_media_accounting(expected)

    all_pass = (
        all(x["pass"] for x in s1)
        and all(x["pass"] for x in s2_s3)
        and s4["pass"]
        and s5["pass"]
        and s6["pass"]
        and all(x["pass"] for x in s7)
    )

    payload = {
        "all_pass": all_pass,
        "S1_same_package_repeat": s1,
        "S2_S3_cross_package_overlap": s2_s3,
        "S4_mixed_all_8_twice": s4,
        "S5_same_second_preservation": s5,
        "S6_fallback_rules": s6,
        "S7_media_accounting": s7,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write concise markdown summary
    lines = ["# Phase 1 对账与去重验收报告（S1–S7）", "", f"总结论：**{'PASS' if all_pass else 'FAIL'}**", ""]
    lines.append("## S1：同包重复导入（每份连续导 2 次）")
    lines.append("| 组 | 分包 | 源消息数 | 首次新增 | 次次重复标记 | 次次新增 | 次次匹配 | 媒体文件数(1次/2次) | 结果 |")
    lines.append("| :--- | :--- | ---: | ---: | :---: | ---: | ---: | :---: | :---: |")
    for r in s1:
        lines.append(
            f"| {r['group']} | {r['part']} | {r['expected_count']} | {r['first_inserted']} | "
            f"{r['second_is_repeat']} | {r['second_inserted']} | {r['second_matched']} | "
            f"{r['media_files_1']} / {r['media_files_2']} | {'PASS' if r['pass'] else 'FAIL'} |"
        )
    lines.append("")
    lines.append("## S2 / S3：跨包重叠去重（P1→P2 与 P2→P1）")
    lines.append("| 组 | 仅P1 | 重叠 | 仅P2 | 预期并集 | S2(P2新增/匹配/库总数) | S3(P1新增/匹配/库总数) | 结果 |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | :---: | :---: | :---: |")
    for r in s2_s3:
        lines.append(
            f"| {r['group']} | {r['expected_only_p1']} | {r['expected_both']} | {r['expected_only_p2']} | "
            f"{r['expected_union']} | {r['s2_p2_inserted']}/{r['s2_p2_matched']}/{r['s2_db_count']} | "
            f"{r['s3_p1_inserted']}/{r['s3_p1_matched']}/{r['s3_db_count']} | {'PASS' if r['pass'] else 'FAIL'} |"
        )
    lines.append("")
    lines.append(f"- **S4 混合 8 包反复导**：总消息数 `{s4['actual_total_messages']}/{s4['expected_total_union']}`，`changed_existing={s4['changed_existing_total']}` -> **{'PASS' if s4['pass'] else 'FAIL'}**")
    lines.append(f"- **S5 同秒多消息不误删**：同秒桶 `{s5['same_second_buckets_in_db']}`，样本 `ts=1725524345` 保留 `{s5['sample_1725524345_count']}` 条 -> **{'PASS' if s5['pass'] else 'FAIL'}**")
    lines.append(f"- **S6 Fallback 无ID规则**：P1首导 `{s6['p1_first_inserted']}`、P1复导 `{s6['p1_repeat_inserted']}`、P2跨包 `{s6['p2_cross_inserted']}` (ambiguous=`{s6['p2_ambiguous']}`)、同秒同文本保留 `{s6['same_ts_same_text_preserved']}` -> **{'PASS' if s6['pass'] else 'FAIL'}**")
    lines.append("")
    lines.append("## S7：媒体引用 / 就绪 / 缺失 / 孤儿核对")
    lines.append("| 组 | 分包 | 引用 | 就绪 | 缺失 | 孤儿文件 | 结果 |")
    lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | :---: |")
    for r in s7:
        a = r["actual"]
        lines.append(
            f"| {r['group']} | {r['part']} | {a['referenced']} | {a['ready']} | {a['missing']} | {a['orphan_count']} | {'PASS' if r['pass'] else 'FAIL'} |"
        )
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"S1-S7 ALL_PASS={all_pass}")
    print(f"Wrote {OUT_JSON} and {OUT_MD}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
