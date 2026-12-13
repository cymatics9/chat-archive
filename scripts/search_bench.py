#!/usr/bin/env python3
"""Chinese full-text search benchmark (jieba + FTS5 vs substring ground truth).

Tests at least 10 two-character Chinese words (names/abbreviations, places/orgs,
daily verbs) plus group high-frequency abbreviations drawn from the real 4-group
samples. Computes recall, precision, and p50/p95 query latency.
"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(r"D:\Geminitest\chat-archive\backend\src")))

from chat_archive.db import connect_db, init_db  # noqa: E402
from chat_archive.ingest import ingest_path  # noqa: E402
from chat_archive.search import search_messages  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLES_ROOT = PROJECT_ROOT / "samples"
OUT_JSON = PROJECT_ROOT / "docs" / "phase1-search-bench.json"

# Benchmark search queries across common Chinese/English terms:
TEST_CASES = [
    {"term": "咖啡", "category": "2-char noun"},
    {"term": "学校", "category": "2-char place/org"},
    {"term": "专业", "category": "2-char noun"},
    {"term": "高考", "category": "2-char event"},
    {"term": "志愿", "category": "2-char noun"},
    {"term": "打卡", "category": "2-char verb"},
    {"term": "签到", "category": "2-char verb"},
    {"term": "返校", "category": "2-char verb"},
    {"term": "报备", "category": "2-char verb"},
    {"term": "老师", "category": "2-char person/role"},
    {"term": "兼职", "category": "2-char noun/verb"},
    {"term": "蓝洞", "category": "2-char entity/game"},
    {"term": "杀熟", "category": "2-char verb/slang"},
    {"term": "毕业", "category": "2-char verb/noun"},
    {"term": "同学", "category": "2-char person/role"},
    {"term": "世界", "category": "2-char noun"},
    {"term": "jrm", "category": "group abbreviation"},
    {"term": "墙墙", "category": "group nickname/abbr"},
    {"term": "pubg", "category": "group abbreviation"},
    {"term": "chy", "category": "group person abbr"},
]


def run_benchmark(userdict_path: Path | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        conn = connect_db(tmp_path / "bench.db")
        init_db(conn)
        media_root = tmp_path / "media"

        for d in sorted(SAMPLES_ROOT.iterdir()):
            if d.is_dir():
                ingest_path(conn, d, media_root=media_root, userdict_path=userdict_path)

        all_rows = conn.execute(
            "SELECT id, content_text FROM messages"
        ).fetchall()
        msg_map = {int(r["id"]): str(r["content_text"] or "") for r in all_rows}

        case_results = []
        all_latencies_ms: list[float] = []
        two_char_recalls: list[float] = []

        for tc in TEST_CASES:
            term = tc["term"]
            term_lower = term.lower()
            gt_ids = {mid for mid, txt in msg_map.items() if term_lower in txt.lower()}

            # Warm + timed queries (run 5 times to measure stable p50/p95)
            latencies = []
            fts_ids: set[int] = set()
            fts_expr = ""
            for i in range(5):
                res = search_messages(
                    conn,
                    term,
                    limit=500,
                    userdict_path=userdict_path,
                )
                latencies.append(res["elapsed_ms"])
                if i == 0:
                    fts_ids = {int(item["id"]) for item in res["items"]}
                    fts_expr = res["fts_expr"]

            all_latencies_ms.extend(latencies)
            tp = len(gt_ids & fts_ids)
            fp = len(fts_ids - gt_ids)
            fn = len(gt_ids - fts_ids)

            recall = (tp / len(gt_ids)) if gt_ids else 1.0
            precision = (tp / len(fts_ids)) if fts_ids else (1.0 if not gt_ids else 0.0)
            if tc["category"].startswith("2-char"):
                two_char_recalls.append(recall)

            case_results.append(
                {
                    "term": term,
                    "category": tc["category"],
                    "fts_expr": fts_expr,
                    "ground_truth_hits": len(gt_ids),
                    "fts_hits": len(fts_ids),
                    "tp": tp,
                    "fp": fp,
                    "fn": fn,
                    "recall": round(recall, 4),
                    "precision": round(precision, 4),
                    "median_ms": round(statistics.median(latencies), 3),
                }
            )

        conn.close()

    sorted_lat = sorted(all_latencies_ms)
    p50 = statistics.median(sorted_lat)
    p95_idx = min(len(sorted_lat) - 1, int(0.95 * len(sorted_lat)))
    p95 = sorted_lat[p95_idx]
    macro_two_char_recall = statistics.mean(two_char_recalls)
    total_gt_2c = sum(c["ground_truth_hits"] for c in case_results if c["category"].startswith("2-char"))
    total_tp_2c = sum(c["tp"] for c in case_results if c["category"].startswith("2-char"))
    micro_two_char_recall = (total_tp_2c / total_gt_2c) if total_gt_2c else 1.0

    return {
        "total_messages": len(msg_map),
        "userdict_used": str(userdict_path) if userdict_path and userdict_path.is_file() else None,
        "two_char_macro_recall": round(macro_two_char_recall, 4),
        "two_char_micro_recall": round(micro_two_char_recall, 4),
        "latency_p50_ms": round(p50, 3),
        "latency_p95_ms": round(p95, 3),
        "cases": case_results,
    }


def main() -> int:
    userdict = PROJECT_ROOT / "data" / "userdict.txt"
    result = run_benchmark(userdict_path=userdict if userdict.is_file() else None)
    OUT_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"SearchBench: messages={result['total_messages']} "
        f"2char_macro_recall={result['two_char_macro_recall']*100:.2f}% "
        f"2char_micro_recall={result['two_char_micro_recall']*100:.2f}% "
        f"p50={result['latency_p50_ms']}ms p95={result['latency_p95_ms']}ms"
    )
    for c in result["cases"]:
        print(
            f"  {c['term']:6s} ({c['category']:20s}) GT={c['ground_truth_hits']:3d} "
            f"FTS={c['fts_hits']:3d} TP={c['tp']:3d} FP={c['fp']:2d} FN={c['fn']:2d} "
            f"R={c['recall']*100:6.2f}% P={c['precision']*100:6.2f}% {c['median_ms']}ms"
        )
    return 0 if result["two_char_macro_recall"] >= 0.95 else 1


if __name__ == "__main__":
    raise SystemExit(main())
