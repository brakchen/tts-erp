"""Small custom-bot protocol adapter; no application-bot SDK or credentials.

Contract: https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot
Uses Python stdlib HMAC/SHA256/Base64 (PSF); the official lark-oapi SDK is for
broader OpenAPI integrations and would bypass the existing pinned transport.
Feishu does not promise deduplication of our X-Event-Id header.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any

from .notification_transport import NotificationError, _https_parts, post_json_https

HOST = "open.feishu.cn"
MAX_PAYLOAD_BYTES = 20 * 1024
MAX_RESPONSE_BYTES = 16 * 1024
EVENT_TITLES = {
    "captcha.required": "需要人工处理验证码",
    "captcha.reminder": "验证码待办提醒",
    "captcha.resolved": "验证码复查通过",
}


def validate_destination(url: str, allowed_hosts: list[str]) -> None:
    parts = _https_parts(url, "FEISHU_DESTINATION_REJECTED")
    if (allowed_hosts != [HOST] or parts.hostname != HOST or parts.query or "?" in url
        or not re.fullmatch(r"/open-apis/bot/v2/hook/[A-Za-z0-9_-]{1,200}", parts.path)):
        raise NotificationError("FEISHU_DESTINATION_REJECTED")


def signature(timestamp: int, secret: str) -> str:
    if type(timestamp) is not int or timestamp < 0 or not isinstance(secret, str) or not secret or len(secret) > 8192:
        raise NotificationError("FEISHU_SIGNING_INPUT_INVALID")
    # Official custom-bot scheme: timestamp + newline + secret is the HMAC KEY;
    # the message is empty. This is not an OpenAPI request-body signature.
    key = f"{timestamp}\n{secret}".encode("utf-8")
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode("ascii")


def message(event: dict[str, Any], signing_secret: str | None = None, *, timestamp: int | None = None) -> dict[str, Any]:
    """Render only the notification projection, never arbitrary evidence/facts."""
    kind = event.get("kind")
    fields = [event.get(key) for key in ("eventId", "incidentId", "device", "url")]
    if not isinstance(kind, str) or kind not in EVENT_TITLES or any(not isinstance(value, str) or not value for value in fields):
        raise NotificationError("FEISHU_EVENT_INVALID")
    event_id, incident_id, device, url = fields
    if (any(c in value for value in fields for c in ("\r", "\n", "<", ">"))
        or not re.fullmatch(r"…[^\r\n<>]{1,4}", device)):
        raise NotificationError("FEISHU_EVENT_INVALID")
    lines = [f"每日视频通知｜{EVENT_TITLES[kind]}", f"事件：{event_id}",
             f"待办：{incident_id}", f"设备：{device}", f"ERP 只读详情：{url}"]
    if kind == "captcha.resolved":
        lines.append("仅此验证码待办已复查通过；其余阻塞与任务进度以 ERP 为准。")
    else:
        lines.append("请打开 ERP 点击“已接手”，在手机处理验证码；停止手工操作并交还设备后，点击“已处理，请检查”。")
    lines.append("通知接受不代表已读或已处理；请勿直接解除设备等待。重试可能重复，请按事件编号识别。")
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": "\n".join(lines)}}
    if signing_secret is not None:
        stamp = int(time.time()) if timestamp is None else timestamp
        payload.update(timestamp=str(stamp), sign=signature(stamp, signing_secret))
    return payload


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate field")
        value[key] = item
    return value


def _invalid_constant(value: str) -> None:
    raise ValueError("non-JSON number")


def check_receipt(status: int, body: bytes) -> None:
    if type(status) is not int or not 100 <= status <= 599:
        raise NotificationError("WEBHOOK_RESPONSE_INVALID")
    if not 200 <= status < 300:
        raise NotificationError(f"WEBHOOK_HTTP_{status}")
    if len(body) > MAX_RESPONSE_BYTES:
        raise NotificationError("WEBHOOK_RESPONSE_TOO_LARGE")
    try:
        result = json.loads(body.decode("utf-8"), object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (ValueError, UnicodeError):
        raise NotificationError("FEISHU_RESPONSE_INVALID") from None
    if not isinstance(result, dict) or type(result.get("code")) is not int:
        raise NotificationError("FEISHU_RESPONSE_INVALID")
    code = result["code"]
    if code != 0:
        reason = {11232: "RATE_LIMITED", 19021: "SIGNATURE_REJECTED", 19022: "IP_REJECTED",
                  19024: "KEYWORD_REJECTED", 9499: "PAYLOAD_REJECTED"}.get(code, "BUSINESS_REJECTED")
        raise NotificationError("FEISHU_" + reason)


def send_feishu(url: str, signing_secret: str | None, event: dict[str, Any], event_id: str,
                allowed_hosts: list[str]) -> int:
    validate_destination(url, allowed_hosts)
    payload = message(event, signing_secret)
    status, body = post_json_https(url, None, payload, event_id, allowed_hosts,
        max_payload_bytes=MAX_PAYLOAD_BYTES, read_response=True)
    check_receipt(status, body)
    return status
