"""QCE (QQChatExporter) Local HTTP API client and raw NapCat message normalizer."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from chat_archive.db import sha256_text
from chat_archive.models import (
    MsgType,
    NormalizedAccount,
    NormalizedConversation,
    NormalizedMember,
    NormalizedMessage,
    NormalizedPackage,
)

DEFAULT_QCE_BASE_URL = "http://127.0.0.1:40653"
DEFAULT_QCE_SECURITY_PATHS = [
    Path(r"D:\QQChatExporter\QQChatExporter\.qce-config\security.json"),
    Path.home() / ".qq-chat-exporter" / "security.json",
]

ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class QceError(RuntimeError):
    """Base error for QCE API calls."""


class QceAuthError(QceError):
    """Raised when QCE rejects the token (HTTP 401/403)."""


class QceOfflineError(QceError):
    """Raised when QCE or QQ NapCat bridge is offline / unreachable."""


class QceFetchError(QceError):
    """Raised when QCE returns an API/fetch failure."""


def resolve_qce_token(
    explicit_token: str | None = None,
    security_json_path: Path | str | None = None,
) -> str:
    """Resolve QCE access token in memory without logging or persisting it."""
    if explicit_token and explicit_token.strip():
        return explicit_token.strip()
    env_tok = os.environ.get("QCE_ACCESS_TOKEN", "").strip()
    if env_tok:
        return env_tok
    candidates: list[Path] = []
    if security_json_path is not None:
        candidates.append(Path(security_json_path))
    env_cfg = os.environ.get("QCE_SECURITY_JSON", "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg))
    candidates.extend(DEFAULT_QCE_SECURITY_PATHS)
    for p in candidates:
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            tok = str(data.get("accessToken") or "").strip()
            if tok:
                return tok
    raise QceAuthError("Unable to locate QCE accessToken")


def _normalize_to_ms(raw_ts: Any) -> int:
    try:
        val = int(raw_ts or 0)
    except (TypeError, ValueError):
        return 0
    if 1_000_000_000 < abs(val) < 10_000_000_000:
        return val * 1000
    return val


class QceApiClient:
    """Loopback-only HTTP client for QQChatExporter local API."""

    def __init__(
        self,
        base_url: str = DEFAULT_QCE_BASE_URL,
        token: str | None = None,
        security_json_path: Path | str | None = None,
        timeout_sec: float = 30.0,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.hostname not in ALLOWED_LOOPBACK_HOSTS:
            raise ValueError(f"Refusing non-loopback QCE host: {parsed.hostname}")
        self.base_url = base_url.rstrip("/")
        self._token = resolve_qce_token(token, security_json_path)
        self.timeout_sec = timeout_sec

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (401, 403):
                raise QceAuthError(f"QCE auth error HTTP {exc.code}: {err_body}") from exc
            raise QceFetchError(f"QCE HTTP {exc.code}: {err_body}") from exc
        except urllib.error.URLError as exc:
            raise QceOfflineError(f"QCE unreachable at {self.base_url}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise QceOfflineError(f"QCE request timeout: {exc}") from exc

        if not payload.get("success", False):
            err_obj = payload.get("error") or {}
            code = err_obj.get("code") or "QCE_API_ERROR"
            msg = err_obj.get("message") or str(payload)
            if code in ("INVALID_TOKEN", "TOKEN_EXPIRED", "IP_NOT_ALLOWED"):
                raise QceAuthError(f"{code}: {msg}")
            raise QceFetchError(f"{code}: {msg}")
        return payload

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")["data"]

    def system_info(self) -> dict[str, Any]:
        return self._request("GET", "/api/system/info")["data"]

    def fetch_messages_page(
        self,
        *,
        chat_type: int,
        peer_uid: str,
        start_time_ms: int | None,
        end_time_ms: int | None,
        page: int = 1,
        limit: int = 50,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        filt: dict[str, Any] = {}
        if start_time_ms is not None:
            filt["startTime"] = int(start_time_ms)
        if end_time_ms is not None:
            filt["endTime"] = int(end_time_ms)
        body = {
            "peer": {"chatType": int(chat_type), "peerUid": str(peer_uid)},
            "filter": filt,
            "page": int(page),
            "limit": int(limit),
            "forceRefresh": bool(force_refresh),
        }
        return self._request("POST", "/api/messages/fetch", body)["data"]

    def list_friends(self, page_limit: int = 100) -> list[dict[str, Any]]:
        """Enumerate all QQ friends exposed by local QCE /api/friends."""
        seen: set[str] = set()
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._request("GET", f"/api/friends?page={page}&limit={int(page_limit)}")["data"]
            items = data.get("friends") or []
            for f in items:
                uid = str(f.get("uid") or "").strip()
                if not uid or uid in seen:
                    continue
                seen.add(uid)
                uin = str(f.get("uin") or "")
                nick = str(f.get("nick") or "")
                remark = str(f.get("remark") or "")
                results.append(
                    {
                        "chat_type": 1,
                        "peer_uid": uid,
                        "uin": uin,
                        "nick": nick,
                        "remark": remark,
                        "title": remark or nick or uin or uid,
                    }
                )
            total_pages = max(1, int(data.get("totalPages") or 1))
            has_next = bool(data.get("hasNext"))
            if not items or (page >= total_pages and not has_next):
                break
            page += 1
            if page > 500:
                break
        return results

    def list_groups(self, page_limit: int = 100) -> list[dict[str, Any]]:
        """Enumerate all QQ groups exposed by local QCE /api/groups."""
        seen: set[str] = set()
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._request("GET", f"/api/groups?page={page}&limit={int(page_limit)}")["data"]
            items = data.get("groups") or []
            for g in items:
                code = str(g.get("groupCode") or "").strip()
                if not code or code in seen:
                    continue
                seen.add(code)
                group_name = str(g.get("groupName") or "")
                remark = str(g.get("remark") or "")
                results.append(
                    {
                        "chat_type": 2,
                        "peer_uid": code,
                        "group_name": group_name,
                        "remark": remark,
                        "member_count": int(g.get("memberCount") or 0),
                        "title": remark or group_name or code,
                    }
                )
            total_pages = max(1, int(data.get("totalPages") or 1))
            has_next = bool(data.get("hasNext"))
            if not items or (page >= total_pages and not has_next):
                break
            page += 1
            if page > 500:
                break
        return results


def _parse_napcat_elements(raw_msg: dict[str, Any]) -> tuple[MsgType, str, str | None, list[dict[str, Any]], bool]:
    """Extract normalized msg_type, content_text, reply_to_external_id, mentions, and recalled flag."""
    elements = raw_msg.get("elements") or []
    raw_msg_type = int(raw_msg.get("msgType") or 0)
    recall_time = str(raw_msg.get("recallTime") or "0")
    recalled = recall_time not in ("", "0")

    text_parts: list[str] = []
    mentions: list[dict[str, Any]] = []
    reply_to_id: str | None = None
    has_pic = False
    has_face_only = False
    has_market_face = False
    has_ark = False
    has_gray_tip = False
    has_video = False
    has_ptt = False
    has_file = False

    for el in elements:
        et = int(el.get("elementType") or 0)
        if et == 1 and el.get("textElement"):
            te = el["textElement"]
            at_type = int(te.get("atType") or 0)
            if at_type > 0:
                mentions.append(
                    {
                        "uid": str(te.get("atUid") or te.get("atNtUid") or ""),
                        "name": str(te.get("content") or ""),
                    }
                )
            txt = str(te.get("content") or "")
            if txt:
                text_parts.append(txt)
        elif et == 2 and el.get("picElement"):
            has_pic = True
            pe = el["picElement"]
            fname = str(pe.get("fileName") or "图片")
            text_parts.append(f"[图片:{fname}]")
        elif et == 3 and el.get("fileElement"):
            has_file = True
            fe = el["fileElement"]
            text_parts.append(f"[文件:{fe.get('fileName') or ''}]")
        elif et == 4 and el.get("pttElement"):
            has_ptt = True
            text_parts.append("[语音]")
        elif et == 5 and el.get("videoElement"):
            has_video = True
            text_parts.append("[视频]")
        elif et == 6 and el.get("faceElement"):
            has_face_only = True
            face_txt = str(el["faceElement"].get("faceText") or "")
            if face_txt:
                text_parts.append(face_txt)
            else:
                text_parts.append(f"[表情:{el['faceElement'].get('faceIndex', '')}]")
        elif et == 7 and el.get("replyElement"):
            re_el = el["replyElement"]
            ref_id = re_el.get("referencedMessageId") or re_el.get("replayMsgId") or re_el.get("sourceMsgIdInRecords")
            if ref_id is not None and str(ref_id) not in ("", "0"):
                reply_to_id = str(ref_id)
        elif et == 8 and el.get("grayTipElement"):
            has_gray_tip = True
            gt = el["grayTipElement"]
            if gt.get("revokeElement"):
                recalled = True
                rev = gt["revokeElement"]
                op = str(rev.get("operatorNick") or rev.get("origMsgSenderNick") or "")
                wording = str(rev.get("wording") or "").strip()
                suffix = f"（{wording.rstrip('。.')}）" if wording else ""
                text_parts.append(f"{op} 撤回了一条消息{suffix}".strip())
            elif gt.get("jsonGrayTipElement"):
                try:
                    j = json.loads(str(gt["jsonGrayTipElement"].get("jsonStr") or "{}"))
                    items = j.get("items") or []
                    t = "".join(str(it.get("txt") or it.get("nm") or "") for it in items)
                    if t:
                        text_parts.append(t)
                except Exception:
                    pass
        elif et == 10 and el.get("arkElement"):
            has_ark = True
            try:
                ark = json.loads(str(el["arkElement"].get("bytesData") or "{}"))
                prompt = ark.get("prompt") or ""
                text_parts.append(f"[JSON消息] {prompt}".strip())
            except Exception:
                text_parts.append("[JSON消息]")
        elif et == 11 and el.get("marketFaceElement"):
            has_market_face = True
            mf = el["marketFaceElement"]
            face_name = str(mf.get("faceName") or "[商城表情]")
            text_parts.append(f"[{face_name}]")

    if raw_msg_type == 5 or has_gray_tip or recalled:
        mtype: MsgType = "system"
    elif has_video:
        mtype = "video"
    elif has_ptt:
        mtype = "voice"
    elif has_file:
        mtype = "file"
    elif has_ark:
        mtype = "link"
    elif has_market_face or (has_face_only and not any(e.get("elementType") == 1 for e in elements)):
        mtype = "sticker"
    elif has_pic and not any(e.get("elementType") == 1 for e in elements):
        mtype = "image"
    else:
        mtype = "text"

    content_text = "".join(text_parts)
    return mtype, content_text, reply_to_id, mentions, recalled


def napcat_messages_to_package(
    *,
    raw_messages: list[dict[str, Any]],
    self_info: dict[str, Any],
    chat_type: int,
    peer_uid: str,
    title: str | None,
    window_start_ms: int,
    window_end_ms: int,
    source_uri: str,
) -> NormalizedPackage:
    """Convert raw NapCat messages fetched from QCE API into a NormalizedPackage."""
    self_uin = str(self_info.get("uin") or self_info.get("uid") or "qq_owner")
    self_uid = str(self_info.get("uid") or self_uin)
    self_name = str(self_info.get("nick") or self_uin)

    norm_chat_type = "group" if int(chat_type) == 2 else "private"
    conv_title = title or (
        next(
            (str(m.get("peerName")) for m in raw_messages if m.get("peerName")),
            str(peer_uid),
        )
    )

    account = NormalizedAccount(
        platform="qq",
        external_uid=self_uin,
        nickname=self_name,
    )

    member_map: dict[str, NormalizedMember] = {}
    if self_uid:
        member_map[self_uid] = NormalizedMember(
            platform="qq",
            external_uid=self_uid,
            display_name=self_name,
        )

    # Sort deterministically by timestamp asc, msgId asc
    ordered_msgs = sorted(
        raw_messages,
        key=lambda m: (_normalize_to_ms(m.get("msgTime")), str(m.get("msgId") or "")),
    )

    messages: list[NormalizedMessage] = []
    for idx0, raw in enumerate(ordered_msgs):
        ext_id = str(raw.get("msgId") or "").strip() or None
        stability = "stable" if (ext_id and ext_id.isdigit()) else ("derived" if ext_id else "fallback")
        ts_ms = _normalize_to_ms(raw.get("msgTime"))
        sender_uid = str(raw.get("senderUid") or raw.get("senderUin") or "")
        sender_display = str(
            raw.get("sendMemberName")
            or raw.get("sendRemarkName")
            or raw.get("sendNickName")
            or raw.get("senderUin")
            or sender_uid
        )
        if sender_uid:
            member_map[sender_uid] = NormalizedMember(
                platform="qq",
                external_uid=sender_uid,
                display_name=str(raw.get("sendNickName") or sender_display),
                remark_name=str(raw.get("sendRemarkName")) if raw.get("sendRemarkName") else None,
            )

        mtype, content_text, reply_to_id, mentions, recalled = _parse_napcat_elements(raw)
        canonical_payload = json.dumps(raw, ensure_ascii=False, sort_keys=True)
        content_hash = sha256_text(canonical_payload)

        messages.append(
            NormalizedMessage(
                source_record_index=idx0,
                external_msg_id=ext_id,
                id_stability=stability,  # type: ignore[arg-type]
                sender_uid=sender_uid,
                sender_name_snapshot=sender_display,
                timestamp_ms=ts_ms,
                msg_type=mtype,
                content_text=content_text,
                reply_to_external_id=reply_to_id,
                mentions=mentions,
                status="recalled" if recalled else "active",
                content_hash=content_hash,
                raw_payload_json=canonical_payload,
                media_refs=[],
            )
        )

    pkg_fingerprint = sha256_text(
        json.dumps(
            {
                "peer_uid": peer_uid,
                "chat_type": chat_type,
                "window_start_ms": window_start_ms,
                "window_end_ms": window_end_ms,
                "ids": [m.external_msg_id for m in messages],
            },
            sort_keys=True,
        )
    )

    members = list(member_map.values())
    conversation = NormalizedConversation(
        platform="qq",
        external_chat_id=str(peer_uid),
        chat_type=norm_chat_type,  # type: ignore[arg-type]
        title=conv_title,
        member_count=len(members),
    )

    return NormalizedPackage(
        source_type="qce_api",
        source_uri=source_uri,
        package_sha256=pkg_fingerprint,
        account=account,
        conversation=conversation,
        members=members,
        messages=messages,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        orphan_files=[],
        declared_media_count=0,
    )
