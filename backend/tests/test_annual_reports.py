"""Stage 2 tests: true annual & date-range reports, API, and portable HTML export consistency."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chat_archive.api import create_app
from chat_archive.db import DEFAULT_PROJECT_ROOT, connect_db, init_db
from chat_archive.export_html import verify_portable_bundle
from chat_archive.ingest import ingest_path
from chat_archive.reports import generate_conversation_report
from chat_archive.time_range import LOCAL_TZ

SAMPLES = DEFAULT_PROJECT_ROOT / "samples"


def _ts_sec(y: int, m: int, d: int, hh: int, mm: int, ss: int) -> int:
    dt = datetime.datetime(y, m, d, hh, mm, ss, tzinfo=LOCAL_TZ)
    return int(dt.timestamp())


def _create_cross_year_qce_package(pkg_dir: Path) -> Path:
    """Create a synthetic cross-year QCE export with millisecond boundary messages + images."""
    res_dir = pkg_dir / "resources" / "images"
    res_dir.mkdir(parents=True, exist_ok=True)
    for name in ("y2024.png", "y2025a.png", "y2025b.png", "y2026.png"):
        (res_dir / name).write_bytes(f"IMG_{name}".encode("utf-8"))

    # Exact UTC+8 boundary timestamps (ms)
    t_2024_end = int(datetime.datetime(2024, 12, 31, 23, 59, 59, 999000, tzinfo=LOCAL_TZ).timestamp() * 1000)
    t_2025_start = int(datetime.datetime(2025, 1, 1, 0, 0, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
    t_2025_mid = int(datetime.datetime(2025, 6, 15, 12, 0, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)
    t_2025_end = int(datetime.datetime(2025, 12, 31, 23, 59, 59, 999000, tzinfo=LOCAL_TZ).timestamp() * 1000)
    t_2026_start = int(datetime.datetime(2026, 1, 1, 0, 0, 0, 0, tzinfo=LOCAL_TZ).timestamp() * 1000)

    def make_msg(mid: str, ts_ms: int, sender_uid: str, sender_name: str, text: str, img: str | None) -> dict:
        resources = []
        elements = [{"type": "text", "data": {"text": text}}]
        if img:
            resources.append(
                {
                    "type": "image",
                    "filename": img,
                    "size": 12,
                    "url": f"resources/images/{img}",
                    "localPath": f"images/{img}",
                }
            )
            elements.append({"type": "image", "data": {"filename": img}})
        return {
            "id": mid,
            "seq": mid,
            "timestamp": ts_ms,
            "sender": {"uid": sender_uid, "uin": sender_uid, "name": sender_name, "nickname": sender_name},
            "type": "text",
            "content": {"text": text, "elements": elements, "resources": resources, "mentions": []},
            "recalled": False,
            "system": False,
        }

    qce_payload = {
        "metadata": {"name": "QQChatExporter", "version": "0.1.0"},
        "chatInfo": {
            "name": "跨年边界测试_part1",
            "type": "private",
            "selfUid": "self_1",
            "selfUin": "10001",
            "selfName": "我",
            "peerUid": "peer_1",
        },
        "messages": [
            make_msg("5001", t_2024_end, "10001", "我", "2024年末最后一毫秒", "y2024.png"),
            make_msg("5002", t_2025_start, "peer_1", "好友", "2025新年第一毫秒", "y2025a.png"),
            make_msg("5003", t_2025_mid, "10001", "我", "2025年中讨论年度报告", None),
            make_msg("5004", t_2025_end, "peer_1", "好友", "2025年末最后一毫秒", "y2025b.png"),
            make_msg("5005", t_2026_start, "10001", "我", "2026新年第一毫秒", "y2026.png"),
        ],
    }
    json_path = pkg_dir / "cross_year.json"
    json_path.write_text(json.dumps(qce_payload, ensure_ascii=False), encoding="utf-8")
    return json_path


def test_cross_year_boundary_report_api_and_export_consistency(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "pkg"
    _create_cross_year_qce_package(pkg_dir)

    db_path = tmp_path / "annual.db"
    media_root = tmp_path / "media"
    tok_path = tmp_path / "token.txt"
    tok_path.write_text("annual-test-token", encoding="utf-8")

    conn = connect_db(db_path)
    init_db(conn)
    ingest_path(conn, pkg_dir, media_root=media_root)
    conv_id = int(conn.execute("SELECT id FROM conversations").fetchone()[0])

    rep_all = generate_conversation_report(conn, conv_id)
    assert rep_all["available_years"] == [2024, 2025, 2026]
    assert rep_all["time_range"]["mode"] == "all"
    assert rep_all["summary"]["total_messages"] == 5

    rep_2024 = generate_conversation_report(conn, conv_id, year=2024)
    rep_2025 = generate_conversation_report(conn, conv_id, year=2025)
    rep_2026 = generate_conversation_report(conn, conv_id, year=2026)
    rep_2023 = generate_conversation_report(conn, conv_id, year=2023)
    assert rep_2024["summary"]["total_messages"] == 1
    assert rep_2025["summary"]["total_messages"] == 3
    assert rep_2026["summary"]["total_messages"] == 1
    assert rep_2023["summary"]["total_messages"] == 0
    assert len(rep_2025["monthly_distribution"]) == 12
    assert rep_2025["monthly_distribution"][0] == {"month": "2025-01", "count": 1}
    assert rep_2025["monthly_distribution"][5] == {"month": "2025-06", "count": 1}
    assert rep_2025["monthly_distribution"][11] == {"month": "2025-12", "count": 1}
    assert rep_2025["bidirectional_stats"]["self_messages"] == 1
    assert rep_2025["bidirectional_stats"]["peer_messages"] == 2
    conn.close()

    app = create_app(db_path=db_path, media_root=media_root, token_path=tok_path)
    client = TestClient(app)
    headers = {"Authorization": "Bearer annual-test-token"}

    # Check /conversations lists available_years
    convs_res = client.get("/conversations", headers=headers)
    assert convs_res.status_code == 200
    assert convs_res.json()["items"][0]["available_years"] == [2024, 2025, 2026]

    # Check API report & export consistency for year=2025
    r_2025 = client.get(f"/reports/{conv_id}?year=2025", headers=headers)
    assert r_2025.status_code == 200
    assert r_2025.json()["summary"]["total_messages"] == 3
    assert r_2025.json()["summary"]["media_attachments"] == 2

    exp_2025_dir = tmp_path / "exp_2025"
    e_2025 = client.post(
        f"/export/{conv_id}",
        headers=headers,
        json={"output_dir": str(exp_2025_dir), "year": 2025},
    )
    assert e_2025.status_code == 200
    e_body = e_2025.json()
    assert e_body["message_count"] == 3
    assert e_body["copied_media_files"] == 2
    assert e_body["time_range"]["year"] == 2025

    data_js = (exp_2025_dir / "data.js").read_text(encoding="utf-8")
    payload = json.loads(data_js[len("window.ARCHIVE_DATA = "):].rstrip().rstrip(";"))
    assert len(payload["messages"]) == 3
    assert payload["report"]["summary"]["total_messages"] == 3
    assert {m["content_text"] for m in payload["messages"]} == {
        "2025新年第一毫秒",
        "2025年中讨论年度报告",
        "2025年末最后一毫秒",
    }
    # Only the 2 images from 2025 were copied into exp_2025/media/
    copied_files = [p for p in (exp_2025_dir / "media").rglob("*") if p.is_file()]
    assert len(copied_files) == 2

    # Custom inclusive date range: 2025-01-01 ~ 2025-06-15 -> 2 msgs, 1 image
    r_custom = client.get(f"/reports/{conv_id}?start_date=2025-01-01&end_date=2025-06-15", headers=headers)
    assert r_custom.status_code == 200
    assert r_custom.json()["summary"]["total_messages"] == 2
    assert r_custom.json()["summary"]["media_attachments"] == 1

    exp_custom_dir = tmp_path / "exp_custom"
    e_custom = client.post(
        f"/export/{conv_id}",
        headers=headers,
        json={"output_dir": str(exp_custom_dir), "start_date": "2025-01-01", "end_date": "2025-06-15"},
    )
    assert e_custom.status_code == 200
    assert e_custom.json()["message_count"] == 2
    assert e_custom.json()["copied_media_files"] == 1

    # Invalid range combinations return HTTP 400
    assert client.get(f"/reports/{conv_id}?year=2025&start_date=2025-01-01", headers=headers).status_code == 400
    assert client.get(f"/reports/{conv_id}?start_date=2025-12-01&end_date=2025-01-01", headers=headers).status_code == 400


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="private local samples/ directory not present")
def test_real_cross_year_samples_partition_and_portable_export(tmp_path: Path) -> None:
    db_path = tmp_path / "real_annual.db"
    media_root = tmp_path / "media"
    conn = connect_db(db_path)
    init_db(conn)
    for d in ("wx-dm-part1", "wx-dm-part2", "qq-group-part1", "qq-group-part2"):
        ingest_path(conn, SAMPLES / d, media_root=media_root)

    convs = conn.execute("SELECT id, title, platform FROM conversations ORDER BY id").fetchall()
    assert len(convs) == 2

    for c in convs:
        cid = int(c["id"])
        rep_all = generate_conversation_report(conn, cid)
        years = rep_all["available_years"]
        assert len(years) >= 2
        year_sum = sum(generate_conversation_report(conn, cid, year=y)["summary"]["total_messages"] for y in years)
        assert year_sum == rep_all["summary"]["total_messages"]

    # Export one real year bundle and verify portable integrity (including echarts bundle)
    wx_id = int(next(c["id"] for c in convs if c["platform"] == "wechat"))
    out_2025 = tmp_path / "wx_2025"
    from chat_archive.export_html import export_portable_html

    res = export_portable_html(conn, wx_id, out_2025, media_root=media_root, year=2025)
    assert res["message_count"] == generate_conversation_report(conn, wx_id, year=2025)["summary"]["total_messages"]
    assert res["has_echarts_bundle"] is True
    chk = verify_portable_bundle(out_2025)
    assert chk["ok"], chk
    conn.close()
