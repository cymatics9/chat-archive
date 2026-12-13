"""Regression checks using generated messages and local image bytes only."""
import io
import json
import os
import sqlite3

from fastapi.testclient import TestClient
from PIL import Image

from chat_archive import avatars
from chat_archive.api import create_app
from chat_archive.db import connect_db, init_db
from chat_archive.reports import classify_is_self, word_text


def _client(root):
    token = root / "token.txt"
    token.write_text("local-test", encoding="utf-8")
    conn = connect_db(root / "archive.db")
    init_db(conn)
    for cid, platform, owner, peer, kind in (
        (1, "qq", "10001", "20002", "private"),
        (2, "wechat", "wxid_owner", "team@chatroom", "group"),
    ):
        conn.execute("INSERT INTO accounts (id,platform,external_uid) VALUES(?,?,?)", (cid, platform, owner))
        conn.execute("""INSERT INTO conversations (id,account_id,platform,external_chat_id,chat_type,title)
                     VALUES (?,?,?,?,?,?)""", (cid, cid, platform, peer, kind, kind))
        conn.execute("""INSERT INTO import_batches(id,account_id,conversation_id,source_type,source_uri,
                     package_sha256,status,text_status) VALUES(?,?,?,?,?,?,'success','committed')""",
                     (cid, cid, cid, platform+"_direct", "test", str(cid)))
        for idx, (sender, raw, typ) in enumerate([
            (owner, {}, "text"), ("me_alias", {"is_self": True}, "text"),
            ("me_alias", {}, "text"), (peer, {}, "text"), (owner, {"is_self": False}, "text"),
            (owner, {"is_self": True}, "system"),
        ]):
            conn.execute("""INSERT INTO messages(account_id,platform,conversation_id,external_msg_id,id_stability,
                source_batch_id,source_package_sha256,source_record_index,sender_uid,timestamp_ms,msg_type,
                content_text,mentions_json,content_hash,raw_payload_json)
                VALUES(?,?,?,?,'stable',?,?,?,?,?,?,?,?,?,?)""",
                (cid, platform, cid, str(idx), cid, str(cid), idx, sender, 1735689600000+idx, typ,
                 "@橘子汽水 归档", json.dumps([{"name": "橘子汽水", "uid": "u1"}]), str(idx), json.dumps(raw)))
    conn.commit()
    conn.close()
    return TestClient(create_app(data_dir=root, token_path=token))


AUTH = {"Authorization": "Bearer local-test"}


def test_context_cursor_pages_include_ties_and_stop_at_conversation_boundaries(tmp_path):
    with _client(tmp_path) as client:
        db = connect_db(tmp_path / "archive.db")
        db.execute("UPDATE messages SET timestamp_ms = 1000")
        db.execute("UPDATE messages SET timestamp_ms = 0 WHERE id = 4")
        db.commit()
        db.close()

        def page(mid, direction="both", size=1):
            res = client.get(f"/messages/{mid}/context", headers=AUTH, params={
                "direction": direction, "window": size, "include_media": True,
            })
            assert res.status_code == 200
            result = res.json()
            assert result["target_message_id"] == mid and result["conversation_id"] == 1
            assert all(isinstance(i["media"], list) for i in result["items"])
            return result

        assert client.get("/messages/2/context").status_code == 401
        assert client.get("/messages/9999/context", headers=AUTH).status_code == 404
        assert client.get("/messages/2/context?direction=bad", headers=AUTH).status_code == 422
        center = page(2)
        assert [i["id"] for i in center["items"]] == [1, 2, 3]
        assert [i["is_target"] for i in center["items"]] == [False, True, False]
        assert center["has_before"] and center["has_after"]
        before = page(1, "before")
        after = page(3, "after", 2)
        assert not before["has_before"] and not after["has_after"]
        assert [i["id"] for i in before["items"] + center["items"] + after["items"]] == [4, 1, 2, 3, 5, 6]
        assert not page(4, "before")["items"] and not page(6, "after")["items"]
        assert "media" not in client.get("/messages/2/context", headers=AUTH).json()["items"][0]


def test_personal_summary_agrees_with_filtered_heatmaps_and_search(tmp_path):
    with _client(tmp_path) as client:
        for scope, ids, total in [("all", [1, 2], 12), ("self", [1, 2], 6),
                                  ("self", [2], 3), ("all", [2], 6), ("self", [99], 0)]:
            params = {"scope": scope, "conversation_ids": ids, "year": 2025}
            report = client.get("/reports/personal", params=params, headers=AUTH).json()
            assert report["summary"]["total_messages"] == total
            assert sum(d["count"] for d in report["daily_heatmap"]) == total
            assert sum(d[2] for d in report["high_energy_analysis"]["weekday_hour_matrix"]) == total
            assert all(w["word"] not in ("橘子", "汽水") for w in report["top_words"])
            if scope == "self":
                assert report["summary"]["self_messages"] == total
                assert report["summary"]["system_messages"] == 0
            for detail in [{"date": "2025-01-01"}, {"weekday": 2, "hour": 8}]:
                hits = client.get("/search", params={**params, **detail, "limit": 2}, headers=AUTH).json()
                assert hits["total"] == total
                assert all(m["conversation_id"] in ids for m in hits["items"])
        assert client.get("/reports/personal?scope=self&conversation_ids=1&platform=wechat",
                          headers=AUTH).json()["summary"]["total_messages"] == 0
        assert client.get("/reports/personal?scope=other", headers=AUTH).status_code == 422
        assert client.get("/reports/personal", headers=AUTH).json()["summary"]["total_messages"] == 12
        group = client.get("/reports/2", headers=AUTH).json()
        assert [w["word"] for w in group["top_words"]] == ["归档"]


def test_qqnt_sender_account_beats_derived_direction():
    for direction in (0, 5):
        raw = json.dumps({"sender_uin": "10001", "sender_uid": "u_owner", "msg_type_raw": 11,
                          "direction": direction, "is_self": False})
        assert classify_is_self(raw, "u_owner", {"10001"}, "10001")
        assert not classify_is_self(raw, "u_owner", {"u_owner"}, "20002")
    assert not classify_is_self('{"is_self":false}', "u_owner", {"u_owner"}, "10001")


def test_only_strip_actual_mention_spans():
    refs = json.dumps([{"name": "小王"}, {"name": "小王 老师"}])
    assert word_text("@小王 老师 你好 @小王，今天小王值日", refs).split() == ["你好", "，今天小王值日"]
    assert word_text("@Lin Lee\u2005谢谢 ＠王五！", "[]").split() == ["谢谢", "！"]
    assert word_text("谢谢@小王 老师\u2005收到", None).split() == ["谢谢", "收到"]
    assert word_text("发给 a@example.org [CQ:at,qq=123]", None).strip() == "发给 a@example.org"


def _photo():
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "gray").save(buf, format="PNG")
    return buf.getvalue()


def test_known_avatar_auth_cache_offline_and_no_unknown_fetch(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(avatars, "_download", lambda url: calls.append(url) or _photo())
    qq = tmp_path / "collectors" / "qq" / "10001"
    qq.mkdir(parents=True)
    (qq / "profile_info.db").touch()
    with _client(tmp_path) as client:
        path = "/avatars/resolve"
        body = {"conversation_id": 1}
        assert client.post(path, json=body).status_code == 401
        for other in [{"conversation_id": 999}, {"session_key": "bogus"}, {**body, "sender_uid": "31337"}]:
            assert client.post(path, json=other, headers=AUTH).json()["image"] is None
        assert not calls
        first = client.post(path, json=body, headers=AUTH).json()["image"]
        assert first.startswith("data:image/png;base64,")
        assert client.post(path, json=body, headers=AUTH).json()["image"] == first
        client.put("/settings", json={"settings": {"avatar_network": False}}, headers=AUTH)
        assert client.post(path, json={**body, "sender_uid": "10001"}, headers=AUTH).json()["image"] is None
        assert len(calls) == 1
    service = avatars.AvatarService(tmp_path)
    subject = avatars.Subject("qq", "10001", "20002")
    assert service.resolve(subject, online=False) == first
    path = service.cache / subject.key[:2] / subject.key
    os.utime(path, times=(1, 1))
    monkeypatch.setattr(avatars, "_download", lambda url: b"bad image")
    assert service.resolve(subject, online=True) == first
    assert path.read_bytes() == _photo()


def test_group_photo_is_scoped_to_the_current_contact_book(tmp_path, monkeypatch):
    folder = tmp_path / "collectors" / "wechat" / "wxid_a_1234" / "workdir"
    folder.mkdir(parents=True)
    with sqlite3.connect(folder / "contact__contact.db") as conn:
        conn.execute("CREATE TABLE contact(username,small_head_url,big_head_url)")
        conn.execute("INSERT INTO contact VALUES('g@chatroom','http://wx.qlogo.cn/mmcrhead/abcde/132','')")
    calls = []
    monkeypatch.setattr(avatars, "_download", lambda url: calls.append(url) or _photo())
    service = avatars.AvatarService(tmp_path)
    items = service.catalog("wechat", "wxid_a", [{"external_chat_id": "g@chatroom", "chat_type": "group"}])
    key = items["items"][0]["avatar_key"]
    assert service.resolve(service.session_subject(key), online=True)
    assert calls == ["https://wx.qlogo.cn/mmcrhead/abcde/132"]
    service.catalog("wechat", "wxid_b", [])
    assert service.session_subject(key) is None
    assert service.resolve(avatars.Subject("wechat", "wxid_b", "g@chatroom", True), online=True) is None
    assert not avatars._wx_url("https://wx.qlogo.cn.example.org/mmhead/abcde/132")

    # Enterprise WeChat /wwpic and /wwpic3az paths are allowed on wework.qpic.cn only
    assert avatars._wx_url("https://wework.qpic.cn/wwpic3az/109973_QDwzqr1-RxuPHuV_1745519580/140") == (
        "https://wework.qpic.cn/wwpic3az/109973_QDwzqr1-RxuPHuV_1745519580/140"
    )
    assert not avatars._wx_url("https://evil.example.org/wwpic3az/109973_abc/140")

    # Multi-account folder mismatch: account_meta.json binds actual wxid_real without leaking to wxid_other
    meta_dir = tmp_path / "collectors" / "wechat" / "wxid_other_9999"
    (meta_dir / "workdir").mkdir(parents=True)
    (meta_dir / "account_meta.json").write_text(
        json.dumps({"wxid": "wxid_real", "account": "wxid_real_abcd"}), encoding="utf-8"
    )
    with sqlite3.connect(meta_dir / "workdir" / "contact__contact.db") as conn:
        conn.execute("CREATE TABLE contact(username,small_head_url,big_head_url)")
        conn.execute("INSERT INTO contact VALUES('wxid_real','https://wx.qlogo.cn/mmhead/realhead123/132','')")
    calls.clear()
    assert service.resolve(avatars.Subject("wechat", "wxid_real", "wxid_real", False), online=True)
    assert calls == ["https://wx.qlogo.cn/mmhead/realhead123/132"]
    assert service.resolve(avatars.Subject("wechat", "wxid_unrelated", "wxid_real", False), online=True) is None


def test_spoken_word_ranking_drilldown_and_pagination(tmp_path):
    with _client(tmp_path) as client:
        db = connect_db(tmp_path / "archive.db")
        db.execute("DELETE FROM messages")
        cases = [
            ("text", "[通话] 语音通话已结束", {"msg_type_raw": 19}),
            ("text", "通话 通话 @程序", {}),
            ("text", "@程序\u2005通话", {}),
            ("forward", "小程序 程序 通话", {}),
            ("link", "通话", {}),
            ("system", "通话", {}),
            ("image", "通话", {}),
            ("text", "程序 [引用回复] 通话", {"authored_text": "程序"}),
            ("text", "@程序 通话", {"content": {"elements": [
                {"type": "at", "name": "程序"}, {"type": "text", "data": {"text": "通话"}}
            ]}}),
            ("text", "通话", {"elements": [
                {"elementType": 1, "textElement": {"content": "@通话", "atType": 2}}
            ]}),
        ] + [("text", "通话", {})] * 42
        for i, (kind, text, raw) in enumerate(cases):
            db.execute("""INSERT INTO messages(account_id,platform,conversation_id,external_msg_id,
                id_stability,source_batch_id,source_package_sha256,source_record_index,
                sender_uid,sender_name_snapshot,timestamp_ms,msg_type,content_text,content_hash,raw_payload_json)
                VALUES(1,'qq',1,?,'stable',1,'x',? ,?,'同名',?,?,?,?,?)""",
                (str(i), i, "10001" if i == 1 else "20002", 1735689600000 + i, kind, text, str(i), json.dumps(raw)))
        db.commit()
        db.close()
        req = {"word": "通话", "conversation_ids": [1], "year": 2025}
        url = "/reports/word-usage"
        assert client.post(url, json=req).status_code == 401
        report = client.get("/reports/1?year=2025", headers=AUTH).json()
        counts = {v["word"]: v["count"] for v in report["top_words"]}
        assert counts == {"通话": 46, "程序": 1}
        stats = client.post(url, json=req, headers=AUTH).json()
        assert stats["count"] == counts["通话"]
        assert stats["messages"] == stats["matched"] == 45
        assert len(stats["items"]) == 40
        assert [(p["count"], p["messages"]) for p in stats["senders"]] == [(44, 44), (2, 1)]
        page2 = client.post(url, json=dict(req, offset=40), headers=AUTH).json()
        assert len(page2["items"]) == 5
        assert len({i["id"] for i in stats["items"] + page2["items"]}) == 45
        one = client.post(url, json=dict(req, account_id=1, sender_uid="10001"), headers=AUTH).json()
        assert one["matched"] == 1 and one["items"][0]["count"] == 2 and one["count"] == 46
        assert one["items"][0]["pieces"] == ["", "通话", " ", "通话", ""]
        mine = client.post(url, json=dict(req, scope="self"), headers=AUTH).json()
        assert mine["messages"] == 1 and mine["count"] == 2
        assert not client.post(url, json=dict(req, year=2024), headers=AUTH).json()["messages"]


def test_word_marks_are_exact_tokens_not_substrings(tmp_path):
    with _client(tmp_path) as client:
        db = connect_db(tmp_path / "archive.db")
        db.execute("UPDATE messages SET content_text='🚲 toolbox Tool tools tool' WHERE conversation_id=2")
        db.commit()
        db.close()
        request = {"conversation_ids": [2], "word": "TOOL"}
        usage = client.post("/reports/word-usage", json=request, headers=AUTH).json()
        assert usage["count"] == 2 * usage["messages"] == 10
        for item in usage["items"]:
            assert item["pieces"] == ["🚲 toolbox ", "Tool", " tools ", "tool", ""]
            assert item["text"] == "".join(item["pieces"])


def test_monthly_stars_and_pair_history_are_the_same_events(tmp_path):
    with _client(tmp_path) as client:
        db = connect_db(tmp_path / "archive.db")
        db.execute("DELETE FROM messages WHERE conversation_id=2")
        # Midnight in UTC+8 separates a question and reply. The third speaker
        # has the same display name as the second, so the final @ is ambiguous.
        for i, (uid, name, body, parent) in enumerate([
            ("a", "甲", "你好", None), ("b", "乙", "@甲\u2005收到", "1"),
            ("c", "乙", "你好", None), ("a", "甲", "@乙\u2005好", None),
        ]):
            db.execute("""INSERT INTO messages(account_id,platform,conversation_id,external_msg_id,
                id_stability,source_batch_id,source_package_sha256,source_record_index,
                sender_uid,sender_name_snapshot,timestamp_ms,msg_type,content_text,reply_to_external_id,content_hash,raw_payload_json)
                VALUES(2,'wechat',2,?,'stable',2,'x',?, ?,?,?,'text',?,?,?,'{}')""",
                (str(i+1), i, uid, name, 1738339200000 + (i-1)*1000, body, parent, str(i)))
        db.commit()
        db.close()
        g = client.get("/reports/2?year=2025", headers=AUTH).json()["interaction_graph"]
        tl = g["timeline"]
        assert len(tl["months"]) == 12
        assert len(tl["frames"]["2025-01"]["nodes"]) == 1
        assert sum(v["messages"] for v in tl["frames"]["2025-02"]["nodes"]) == 3
        assert len(g["direct_ranking"]) == 1
        url = "/reports/2/interactions"
        req = {"year": 2025, "month": "2025-02", "source": "a", "target": "b"}
        direct = client.post(url, json=req, headers=AUTH).json()
        assert direct["total"] == 2
        assert {r["kind"] for r in direct["items"]} == {"reply", "mention"}
        assert {r["source"] for r in direct["items"]} == {"b"}
        assert any(r["original"] == "你好" for r in direct["items"])
        assert client.post(url, json=dict(req, month="2025-01"), headers=AUTH).json()["total"] == 0
        assert client.post(url, json=dict(req, include_turns=True), headers=AUTH).json()["total"] == 3


def test_legacy_numeric_title_uses_only_matching_local_cache(tmp_path):
    from chat_archive.contacts import repair_cached_qq_titles
    with _client(tmp_path):
        pass
    db = connect_db(tmp_path / "archive.db")
    db.execute("UPDATE conversations SET title='20002' WHERE id=1")
    db.commit()
    root = tmp_path / "collectors" / "qq"
    for owner in ("10002", "10001"):
        path = root / owner
        path.mkdir(parents=True)
        cache = sqlite3.connect(path / "profile_info.db")
        cache.execute("CREATE TABLE profile_info_v6 ([1000], [1002], [20002], [20009])")
        cache.execute("INSERT INTO profile_info_v6 VALUES ('20002','20002','QQ邮箱提醒','')")
        cache.commit()
        cache.close()
        assert repair_cached_qq_titles(db, tmp_path) == int(owner == "10001")
    assert db.execute("SELECT title FROM conversations WHERE id=1").fetchone()[0] == "QQ邮箱提醒"
    db.execute("UPDATE conversations SET title='自定义备注' WHERE id=1")
    db.commit()
    assert not repair_cached_qq_titles(db, tmp_path)
    assert db.execute("SELECT title FROM conversations WHERE id=1").fetchone()[0] == "自定义备注"
    db.close()


def test_qq_sequence_replies_do_not_guess_missing_ambiguous_or_future_parents():
    from chat_archive.star_map import events
    rows = [
        dict(platform="qq", external_msg_id=str(msg_id), sender_uid=uid, timestamp_ms=ts,
             msg_type="text", raw_payload_json=json.dumps({"seq": seq, "msg_type_raw": 2}),
             reply_to_external_id=parent, mentions_json="[]")
        for msg_id, uid, ts, seq, parent in [
            (150, "a", 10, 20, None), (151, "b", 13, 21, "20"), (152, "a", 20, 22, "151"),
            (153, "c", 25, 22, None), (154, "b", 30, 23, "22"), (155, "b", 31, 24, "99"),
            (156, "c", 40, 99, "32"),
        ]
    ]
    pairs = [(r["sender_uid"], dst) for r, dst, kind, _ in events(rows, {n: n for n in "abc"}) if kind == "reply"]
    assert pairs == [("b", "a"), ("a", "b")]


def test_qq_group_sender_placeholder_and_exact_drilldown(tmp_path):
    with _client(tmp_path) as client:
        db = connect_db(tmp_path / "archive.db")
        db.execute("UPDATE conversations SET chat_type='group' WHERE id=1")
        start = 1735689600000
        # A real numeric sender, a call card, a blank group reference, a system notice,
        # an ordinary text mentioning calls, and the first message of the next bucket.
        for idx, (uid, typ, body, raw, delta) in enumerate([
            ("30003", "text", "甲", {}, 0),
            ("30003", "text", "[通话]结束", {"msg_type_raw": 19}, 10),
            ("20002", "other", "", {"msg_type_raw": 1, "sender_uin": "", "direction": 0}, 20),
            ("20002", "system", "通知", {}, 21),
            ("30003", "text", "[通话]说明", {"msg_type_raw": 1}, 599999),
            ("40004", "text", "乙", {}, 600000),
        ]):
            db.execute("""UPDATE messages SET sender_uid=?,sender_name_snapshot=?,msg_type=?,
                content_text=?,raw_payload_json=?,timestamp_ms=? WHERE conversation_id=1 AND source_record_index=?""",
                (uid, uid, typ, body, json.dumps(raw), start + delta, idx))
        db.commit()
        db.close()

        def get(path, **params):
            res = client.get(path, params=params, headers=AUTH)
            assert res.status_code == 200
            return res.json()

        report = get("/reports/1")
        assert report["summary"]["total_messages"] == 6
        assert report["summary"]["participant_count"] == 2
        senders = get("/conversations/1/senders")["items"]
        counts = {s["sender_uid"]: s["message_count"] for s in senders}
        assert counts == {"30003": 2, "40004": 1}
        nodes = report["interaction_graph"]["timeline"]["total"]["nodes"]
        assert {n["id"]: n["messages"] for n in nodes} == counts
        assert get("/conversations/1/messages", sender_uid="20002")["total"] == 0
        assert get("/conversations/1/messages", msg_type="system")["total"] == 3
        energy = report["high_energy_analysis"]
        burst = energy["burst_windows"][0]
        assert burst["participants"] == 1
        span = {key: burst[key] for key in ("window_start_ms", "window_end_ms")}
        for path, scope in [("/conversations/1/messages", {}), ("/search", {"conversation_ids": [1]})]:
            page = get(path, **scope, **span, order="asc")
            assert page["total"] == burst["message_count"] == 5
            assert page["items"][0]["timestamp_ms"] == start
            assert page["items"][-1]["timestamp_ms"] == start + 599999
            assert page["items"][2]["msg_type"] == "system" and page["items"][2]["content_text"]
            assert get(path, **scope, **span, sender_uid="30003")["total"] == 2
            peak = energy["peak_hours"][0]
            assert get(path, **scope, hour=peak["hour"])["total"] == peak["count"] == 6
            assert client.get(path, params={"window_start_ms": start}, headers=AUTH).status_code == 400
        # Matching the group number alone cannot exclude a sender with a real account.
        db = connect_db(tmp_path / "archive.db")
        assert db.execute("SELECT msg_type FROM messages WHERE conversation_id=1 AND source_record_index=2").fetchone()[0] == "other"
        db.execute("""UPDATE messages SET raw_payload_json=json_set(raw_payload_json,'$.sender_uin','20002')
                   WHERE conversation_id=1 AND source_record_index=2""")
        db.commit()
        db.close()
        assert get("/conversations/1/messages", sender_uid="20002")["total"] == 1


def test_share_link_captions_excluded_from_top_words_preserving_user_comments(tmp_path):
    with _client(tmp_path) as client:
        db = connect_db(tmp_path / "archive.db")
        db.execute("DELETE FROM messages WHERE conversation_id=1")
        samples = [
            "【【TGA 2026】《双人成行2》正式发表，游戏将于2028年推出。-哔哩哔哩】 https://b23.tv/demo01",
            "快看这个：【川大大一新生的ai作业-哔哩哔哩】：https://b23.tv/demo02 太精彩了",
            "【【未闭合标题-哔哩哔哩】 b23.tv/demo03",
            "6.15 复制打开抖音，看看【某某的作品】超长视频标题 https://v.douyin.com/iDemo01/ 04/12 a@b.c",
            "夜宵推荐\n视频简介 https://v.douyin.com/iDemo02/ 复制此链接，打开Dou音搜索，直接观看视频！",
            "周末参考\n52 某某发布了一篇小红书笔记，快来看吧！ 😆 abc 😆 http://xhslink.com/a/demo01 复制本条信息，打开【小红书】App查看精彩内容！",
            "我刚才在哔哩哔哩看了一个纪录片",
            "【重要通知】今晚八点复盘",
        ]
        for idx, body in enumerate(samples):
            db.execute(
                """INSERT INTO messages(account_id,platform,conversation_id,external_msg_id,id_stability,
                   source_batch_id,source_package_sha256,source_record_index,sender_uid,sender_name_snapshot,
                   timestamp_ms,msg_type,content_text,mentions_json,content_hash,raw_payload_json)
                   VALUES(1,'qq',1,?,'stable',1,'share',?,'20002','好友',?,'text',?,'[]',?,'{}')""",
                (f"sh-{idx}", idx, 1735689600000 + idx * 1000, body, f"h-sh-{idx}"),
            )
        db.commit()
        db.close()

        rep = client.get("/reports/1", headers=AUTH).json()
        words = {w["word"]: w["count"] for w in rep["top_words"]}
        # Only the genuine non-URL sentence contributes "哔哩" (twice for "哔哩哔哩").
        assert words.get("哔哩") == 2
        assert "双人" not in words and "成行" not in words and "作业" not in words
        assert "抖音" not in words and "小红书" not in words and "精彩内容" not in words
        # User comments before/after share links and plain bracket text remain intact.
        assert words.get("太精彩") == 1
        assert words.get("夜宵") == 1
        assert words.get("周末") == 1
        assert words.get("纪录片") == 1
        assert words.get("复盘") == 1

        usage = client.post("/reports/word-usage", json={"conversation_ids": [1], "word": "哔哩"}, headers=AUTH).json()
        assert usage["count"] == 2
        assert usage["messages"] == 1
        assert len(usage["items"]) == 1
        assert "纪录片" in usage["items"][0]["text"]


def test_word_variants_emoji_meme_discovery_custom_and_ai_cluster(tmp_path):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    with _client(tmp_path) as client:
        db = connect_db(tmp_path / "archive.db")
        db.execute("DELETE FROM messages WHERE conversation_id=1")
        samples = [
            "寄吧啥子群",
            "坤吧空气质量怎么变好了",
            "困吧发错了",
            "🐔8️⃣太离谱了",
            "🏀吧真难绷",
            "jb今天真冷",
            "🐮🍺大佬",
            "nb确实厉害",
            "卧槽怎么又下雨了",
            "wc这也行",
            "公式和攻势完全不是一个意思",
            "昨天昮昪来了",
            "今天昮昪又迟到",
            "听说昮昪很忙",
            "群内暗号甲乙丙",
            "群内暗号丁戊己",
        ]
        for idx, body in enumerate(samples):
            db.execute(
                """INSERT INTO messages(account_id,platform,conversation_id,external_msg_id,id_stability,
                   source_batch_id,source_package_sha256,source_record_index,sender_uid,sender_name_snapshot,
                   timestamp_ms,msg_type,content_text,mentions_json,content_hash,raw_payload_json)
                   VALUES(1,'qq',1,?,'stable',1,'var',?,'20002','好友',?,'text',?,'[]',?,'{}')""",
                (f"var-{idx}", idx, 1735689600000 + idx * 1000, body, f"h-var-{idx}"),
            )
        db.commit()
        db.close()

        # 1) Unmerged mode still recovers slang, emojis, and corpus-discovered new words.
        raw_rep = client.get("/reports/1", headers=AUTH).json()
        raw_words = {w["word"]: w["count"] for w in raw_rep["top_words"]}
        assert raw_words["寄吧"] == 1
        assert raw_words["坤吧"] == 1
        assert raw_words["困吧"] == 1
        assert raw_words["🐔8️⃣"] == 1
        assert raw_words["🏀吧"] == 1
        assert raw_words["jb"] == 1
        assert raw_words["🐮🍺"] == 1
        assert raw_words["昮昪"] == 3  # discovered automatically from shattered single chars

        # 2) Merged mode groups homophones, memes, abbreviations & emojis, without conflating 公式/攻势.
        merged_rep = client.get("/reports/1?merge_variants=true", headers=AUTH).json()
        merged_map = {w["word"]: w for w in merged_rep["top_words"]}
        assert merged_map["寄吧"]["count"] == 6
        assert {v["word"] for v in merged_map["寄吧"]["variants"]} == {"寄吧", "坤吧", "困吧", "🐔8️⃣", "🏀吧", "jb"}
        assert merged_map.get("nb", {}).get("count") == 2
        assert merged_map.get("卧槽", {}).get("count") == 2
        assert merged_map["公式"]["count"] == 1 and "variants" not in merged_map["公式"]
        assert merged_map["攻势"]["count"] == 1 and "variants" not in merged_map["攻势"]

        # 3) word-usage with merge_variants=True returns breakdown & supports variant filter + emoji marks.
        usage_all = client.post(
            "/reports/word-usage",
            json={"conversation_ids": [1], "word": "jiba", "merge_variants": True},
            headers=AUTH,
        ).json()
        assert usage_all["count"] == 6
        assert usage_all["merged"] is True
        assert len(usage_all["variants"]) == 6

        usage_emoji = client.post(
            "/reports/word-usage",
            json={"conversation_ids": [1], "word": "寄吧", "merge_variants": True, "variant": "🐔8️⃣"},
            headers=AUTH,
        ).json()
        assert usage_emoji["count"] == 1
        assert "🐔8️⃣" in usage_emoji["items"][0]["pieces"]

        # 4) Arbitrary phrase fallback finds rare unsegmented phrases cleanly.
        phrase_hit = client.post(
            "/reports/word-usage",
            json={"conversation_ids": [1], "word": "暗号甲乙丙", "merge_variants": False},
            headers=AUTH,
        ).json()
        assert phrase_hit["count"] == 1 and phrase_hit["messages"] == 1

        # 5) Custom split and custom merge persist and take effect immediately.
        assert client.post("/reports/word-variants/split", json={"variant": "困吧"}, headers=AUTH).status_code == 200
        after_split = client.get("/reports/1?merge_variants=true", headers=AUTH).json()
        split_map = {w["word"]: w for w in after_split["top_words"]}
        assert split_map["寄吧"]["count"] == 5
        assert split_map["困吧"]["count"] == 1

        assert client.post(
            "/reports/word-variants/merge",
            json={"canonical": "昮昪", "variants": ["昮昪", "困吧"]},
            headers=AUTH,
        ).status_code == 200
        after_merge = client.get("/reports/1?merge_variants=true", headers=AUTH).json()
        merge_map = {w["word"]: w for w in after_merge["top_words"]}
        assert merge_map["昮昪"]["count"] == 4

        # 6) Optional AI word-list clustering sends ONLY words (no chat bodies) with cloud confirmation gate.
        received_prompts: list[str] = []

        class _MockAiHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                received_prompts.append(payload["messages"][-1]["content"])
                resp = {
                    "choices": [{
                        "message": {
                            "content": json.dumps([
                                {"canonical": "大佬", "variants": ["大佬", "厉害"], "reason": "群内夸赞同义"}
                            ], ensure_ascii=False)
                        }
                    }]
                }
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), _MockAiHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            client.put(
                "/ai/config",
                json={
                    "enabled": True,
                    "provider_mode": "cloud",
                    "cloud_base_url": f"http://127.0.0.1:{port}/v1",
                    "cloud_model": "mock-cloud",
                    "cloud_api_key": "sk-test-demo-key",
                },
                headers=AUTH,
            )
            info = client.get("/reports/word-variants", headers=AUTH).json()
            assert info["ai_available"] is True

            preview = client.post(
                "/reports/word-variants/ai-suggest",
                json={"words": ["大佬", "厉害", "寄吧"]},
                headers=AUTH,
            ).json()
            assert preview["needs_confirmation"] is True and preview["confirm_token"]

            suggested = client.post(
                "/reports/word-variants/ai-suggest",
                json={"words": ["大佬", "厉害", "寄吧"], "confirm_token": preview["confirm_token"]},
                headers=AUTH,
            ).json()
            assert len(suggested["suggestions"]) == 1
            assert suggested["suggestions"][0]["canonical"] == "大佬"
            assert received_prompts and "群内暗号甲乙丙" not in received_prompts[0]

            assert client.post(
                "/reports/word-variants/apply",
                json={"groups": suggested["suggestions"]},
                headers=AUTH,
            ).status_code == 200
            after_ai = client.get("/reports/1?merge_variants=true", headers=AUTH).json()
            ai_map = {w["word"]: w for w in after_ai["top_words"]}
            assert ai_map["大佬"]["count"] == 2
        finally:
            srv.shutdown()
            srv.server_close()


