"""Generator for synthetic fallback (ID-less) fixtures inside backend/tests/fixtures."""

from __future__ import annotations

import json
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def ensure_fallback_fixtures() -> dict[str, Path]:
    """Create deterministic ID-less WeChat & QQ copies for fallback identity tests."""
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)

    wx_p1 = {
        "chatlab": {"exportedAt": 1796960000, "generator": "test-fixture", "version": "0.0.2"},
        "meta": {
            "name": "fallback-wx-test",
            "ownerId": "owner-fb-1",
            "platform": "weixin",
            "type": "private",
        },
        "members": [
            {"accountName": "Me", "platformId": "owner-fb-1"},
            {"accountName": "Peer", "platformId": "peer-fb-1"},
        ],
        "messages": [
            # Same second, same sender, identical text, NO platformMessageId
            {
                "accountName": "Peer",
                "content": "收到",
                "platformMessageId": None,
                "sender": "peer-fb-1",
                "timestamp": 1760000100,
                "type": 0,
            },
            {
                "accountName": "Peer",
                "content": "收到",
                "platformMessageId": None,
                "sender": "peer-fb-1",
                "timestamp": 1760000100,
                "type": 0,
            },
            {
                "accountName": "Me",
                "content": "好的明天见",
                "platformMessageId": None,
                "sender": "owner-fb-1",
                "timestamp": 1760000200,
                "type": 0,
            },
        ],
    }

    # Overlapping second package (different package sha256, overlapping message with no ID)
    wx_p2 = {
        "chatlab": {"exportedAt": 1796960900, "generator": "test-fixture", "version": "0.0.2"},
        "meta": {
            "name": "fallback-wx-test",
            "ownerId": "owner-fb-1",
            "platform": "weixin",
            "type": "private",
        },
        "members": [
            {"accountName": "Me", "platformId": "owner-fb-1"},
            {"accountName": "Peer", "platformId": "peer-fb-1"},
        ],
        "messages": [
            {
                "accountName": "Me",
                "content": "好的明天见",
                "platformMessageId": None,
                "sender": "owner-fb-1",
                "timestamp": 1760000200,
                "type": 0,
            },
            {
                "accountName": "Peer",
                "content": "没问题",
                "platformMessageId": None,
                "sender": "peer-fb-1",
                "timestamp": 1760000300,
                "type": 0,
            },
        ],
    }

    p1_path = FIXTURES_DIR / "fallback_wx_part1.json"
    p2_path = FIXTURES_DIR / "fallback_wx_part2.json"
    p1_path.write_text(json.dumps(wx_p1, ensure_ascii=False, indent=2), encoding="utf-8")
    p2_path.write_text(json.dumps(wx_p2, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"p1": p1_path, "p2": p2_path}
