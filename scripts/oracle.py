#!/usr/bin/env python3
"""Independent oracle script for Phase 0 sample auditing.

Reads ./samples directly (without importing chat_archive)
and writes docs/phase0-expected.json with exact counts, ID hashes, overlaps,
media accounting (referenced / ready / missing / orphan files), and same-second pairs.
"""

from __future__ import annotations

import collections
import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLES_ROOT = PROJECT_ROOT / "samples"
OUT_JSON = PROJECT_ROOT / "docs" / "phase0-expected.json"

GROUPS = [
    ("wx-dm", "wechat", "private"),
    ("wx-group", "wechat", "group"),
    ("qq-dm", "qq", "private"),
    ("qq-group", "qq", "group"),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_id_set(ids: list[str]) -> str:
    joined = "\n".join(sorted(ids)).encode("utf-8")
    return hashlib.sha256(joined).hexdigest()


def iso_utc(ts_ms: int) -> str:
    return datetime.datetime.fromtimestamp(
        ts_ms / 1000.0, tz=datetime.timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def find_main_json(part_dir: Path) -> Path:
    candidates = [
        p
        for p in part_dir.rglob("*.json")
        if not p.name.endswith(".media-manifest.json") and not p.name.startswith(".")
    ]
    if len(candidates) != 1:
        raise RuntimeError(f"Expected 1 main json in {part_dir}, found {candidates}")
    return candidates[0]


def inspect_wx_package(part_dir: Path, main_json: Path) -> dict[str, Any]:
    data = json.loads(main_json.read_text(encoding="utf-8"))
    msgs = data["messages"]
    pkg_root = main_json.parent

    ids: list[str] = []
    ts_list: list[int] = []
    types: collections.Counter[str] = collections.Counter()
    same_sec_counter: collections.Counter[int] = collections.Counter()

    for m in msgs:
        mid = str(m["platformMessageId"])
        ids.append(mid)
        ts_ms = int(m["timestamp"]) * 1000
        ts_list.append(ts_ms)
        types[str(m["type"])] += 1
        same_sec_counter[int(m["timestamp"])] += 1

    # Media manifest inspection
    manifest_candidates = list(pkg_root.glob("*.media-manifest.json"))
    referenced_rel_paths: set[Path] = set()
    media_referenced = 0
    media_ready = 0
    media_missing = 0

    if manifest_candidates:
        manifest = json.loads(manifest_candidates[0].read_text(encoding="utf-8"))
        items = manifest.get("items", [])
        media_referenced = len(items)
        for it in items:
            rel = it.get("relative_path") or ""
            status = it.get("status", "")
            if status == "included" and rel:
                p = (pkg_root / rel).resolve()
                referenced_rel_paths.add(p)
                if p.is_file():
                    media_ready += 1
                else:
                    media_missing += 1
            else:
                media_missing += 1

    # Walk media/ directory on disk for orphan files
    media_dir = pkg_root / "media"
    disk_files: list[Path] = []
    if media_dir.is_dir():
        disk_files = [p.resolve() for p in media_dir.rglob("*") if p.is_file()]
    orphan_files = [
        str(p.relative_to(pkg_root)).replace("\\", "/")
        for p in sorted(disk_files)
        if p not in referenced_rel_paths
    ]

    same_sec_pairs = sum(c * (c - 1) // 2 for c in same_sec_counter.values() if c > 1)
    same_sec_buckets = {str(k): c for k, c in same_sec_counter.items() if c > 1}

    return {
        "part_dir": str(part_dir),
        "main_json": str(main_json),
        "package_sha256": sha256_file(main_json),
        "platform": "wechat",
        "message_count": len(msgs),
        "unique_id_count": len(set(ids)),
        "null_id_count": sum(1 for m in msgs if not m.get("platformMessageId")),
        "id_set_sha256": sha256_id_set(ids),
        "min_ts_ms": min(ts_list),
        "max_ts_ms": max(ts_list),
        "min_time_utc": iso_utc(min(ts_list)),
        "max_time_utc": iso_utc(max(ts_list)),
        "type_distribution": dict(sorted(types.items())),
        "same_second_buckets": same_sec_buckets,
        "same_second_pairs": same_sec_pairs,
        "media": {
            "referenced": media_referenced,
            "ready": media_ready,
            "missing": media_missing,
            "disk_files": len(disk_files),
            "orphan_count": len(orphan_files),
            "orphan_files": orphan_files,
        },
        "_ids": ids,
        "_msg_map": {
            str(m["platformMessageId"]): (
                int(m["timestamp"]) * 1000,
                str(m.get("sender", "")),
                json.dumps(m.get("content"), ensure_ascii=False, sort_keys=True),
            )
            for m in msgs
        },
    }


def inspect_qq_package(part_dir: Path, main_json: Path) -> dict[str, Any]:
    data = json.loads(main_json.read_text(encoding="utf-8"))
    msgs = data["messages"]
    pkg_root = main_json.parent

    ids: list[str] = []
    ts_list: list[int] = []
    types: collections.Counter[str] = collections.Counter()
    same_sec_counter: collections.Counter[int] = collections.Counter()

    referenced_paths: set[Path] = set()
    media_referenced = 0
    media_ready = 0
    media_missing = 0

    for m in msgs:
        mid = str(m["id"])
        ids.append(mid)
        ts_ms = int(m["timestamp"])
        ts_list.append(ts_ms)
        types[str(m["type"])] += 1
        same_sec_counter[ts_ms // 1000] += 1

        content = m.get("content") or {}
        resources = content.get("resources") or []
        for res in resources:
            media_referenced += 1
            rel = res.get("localPath") or ""
            # QCE localPath is e.g. "images/xxx.png" while actual directory is "resources/images/xxx.png"
            # Also check res.get("url") which is e.g. "resources/images/xxx.png"
            candidates = []
            if rel:
                candidates.append((pkg_root / "resources" / rel).resolve())
                candidates.append((pkg_root / rel).resolve())
            url = res.get("url") or ""
            if url:
                candidates.append((pkg_root / url).resolve())
            found = next((c for c in candidates if c.is_file()), None)
            if found is not None:
                referenced_paths.add(found)
                media_ready += 1
            else:
                media_missing += 1

    res_dir = pkg_root / "resources"
    disk_files: list[Path] = []
    if res_dir.is_dir():
        disk_files = [p.resolve() for p in res_dir.rglob("*") if p.is_file()]
    orphan_files = [
        str(p.relative_to(pkg_root)).replace("\\", "/")
        for p in sorted(disk_files)
        if p not in referenced_paths
    ]

    same_sec_pairs = sum(c * (c - 1) // 2 for c in same_sec_counter.values() if c > 1)
    same_sec_buckets = {str(k): c for k, c in same_sec_counter.items() if c > 1}

    return {
        "part_dir": str(part_dir),
        "main_json": str(main_json),
        "package_sha256": sha256_file(main_json),
        "platform": "qq",
        "message_count": len(msgs),
        "unique_id_count": len(set(ids)),
        "null_id_count": sum(1 for m in msgs if not m.get("id")),
        "id_set_sha256": sha256_id_set(ids),
        "min_ts_ms": min(ts_list),
        "max_ts_ms": max(ts_list),
        "min_time_utc": iso_utc(min(ts_list)),
        "max_time_utc": iso_utc(max(ts_list)),
        "type_distribution": dict(sorted(types.items())),
        "same_second_buckets": same_sec_buckets,
        "same_second_pairs": same_sec_pairs,
        "media": {
            "referenced": media_referenced,
            "ready": media_ready,
            "missing": media_missing,
            "disk_files": len(disk_files),
            "orphan_count": len(orphan_files),
            "orphan_files": orphan_files,
        },
        "_ids": ids,
        "_msg_map": {
            str(m["id"]): (
                int(m["timestamp"]),
                str((m.get("sender") or {}).get("uid", "")),
                json.dumps(
                    (m.get("content") or {}).get("elements"),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            )
            for m in msgs
        },
    }


def main() -> None:
    report: dict[str, Any] = {
        "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "samples_root": str(SAMPLES_ROOT),
        "groups": {},
        "total_union_messages": 0,
    }

    total_union = 0
    for group_key, platform, chat_type in GROUPS:
        parts: dict[str, Any] = {}
        for part_num in (1, 2):
            part_dir = SAMPLES_ROOT / f"{group_key}-part{part_num}"
            main_json = find_main_json(part_dir)
            if platform == "wechat":
                info = inspect_wx_package(part_dir, main_json)
            else:
                info = inspect_qq_package(part_dir, main_json)
            parts[f"part{part_num}"] = info

        id1 = set(parts["part1"]["_ids"])
        id2 = set(parts["part2"]["_ids"])
        only_p1 = sorted(id1 - id2)
        both = sorted(id1 & id2)
        only_p2 = sorted(id2 - id1)
        union = sorted(id1 | id2)
        total_union += len(union)

        # Fingerprint stability check
        map1 = parts["part1"]["_msg_map"]
        map2 = parts["part2"]["_msg_map"]
        same_id_diff_payload = [mid for mid in both if map1[mid] != map2[mid]]
        fp1 = {v: k for k, v in map1.items()}
        fp2 = {v: k for k, v in map2.items()}
        same_fp_diff_id = [
            (fp1[fp], fp2[fp]) for fp in (set(fp1) & set(fp2)) if fp1[fp] != fp2[fp]
        ]

        # Strip internal helper keys before serializing
        for p in ("part1", "part2"):
            parts[p].pop("_ids", None)
            parts[p].pop("_msg_map", None)

        report["groups"][group_key] = {
            "platform": platform,
            "chat_type": chat_type,
            "part1": parts["part1"],
            "part2": parts["part2"],
            "overlap": {
                "only_p1": len(only_p1),
                "both": len(both),
                "only_p2": len(only_p2),
                "union": len(union),
                "union_id_set_sha256": sha256_id_set(union),
                "same_id_diff_payload_count": len(same_id_diff_payload),
                "same_fp_diff_id_count": len(same_fp_diff_id),
            },
        }

    report["total_union_messages"] = total_union
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Wrote {OUT_JSON}")
    for g, info in report["groups"].items():
        ov = info["overlap"]
        p1m = info["part1"]["media"]
        p2m = info["part2"]["media"]
        print(
            f"{g:10s} P1={info['part1']['message_count']} P2={info['part2']['message_count']} "
            f"onlyP1={ov['only_p1']} both={ov['both']} onlyP2={ov['only_p2']} union={ov['union']} "
            f"mediaP1={p1m['ready']}/{p1m['referenced']}(miss={p1m['missing']},orphan={p1m['orphan_count']}) "
            f"mediaP2={p2m['ready']}/{p2m['referenced']}(miss={p2m['missing']},orphan={p2m['orphan_count']})"
        )
    print(f"TOTAL_UNION={total_union}")


if __name__ == "__main__":
    main()
