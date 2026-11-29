"""Official custom-bot receipt contract; all DNS/TLS/senders are replaced."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from tts_erp_v2.publishing.daily import feishu_notification as F
from tts_erp_v2.publishing.daily import notification_transport as T
from tts_erp_v2.runtime_config.validation import ConfigValidationError, validate_payload, validate_schema

pytestmark = [pytest.mark.domain_api]
URL = "https://open.feishu.cn/open-apis/bot/v2/hook/TEST_webhook_secret"


def event(kind="captcha.required"):
    incident = str(uuid4())
    return {"kind": kind, "eventId": "42", "incidentId": incident, "device": "…1234",
        "url": f"https://erp.example.com/tts/v2/pages/daily-video?incidentId={incident}",
        "unrendered": "TEST_PRIVATE_EVIDENCE_MUST_NOT_APPEAR"}


def fake_https(monkeypatch, status=200, body=b'{"code":0,"msg":"success"}'):
    requests = []
    monkeypatch.setattr(T.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))])
    class Response:
        def read(self, limit):
            assert limit == F.MAX_RESPONSE_BYTES + 1
            return body[:limit]
    response = Response()
    response.status = status
    class Connection:
        def __init__(self, host, ip, port):
            assert (host, ip, port) == (F.HOST, "93.184.216.34", 443)
        def request(self, method, path, data, headers):
            requests.append((method, path, json.loads(data), headers))
        def getresponse(self):
            return response
        def close(self):
            requests.append("closed")
    monkeypatch.setattr(T, "PinnedHTTPSConnection", Connection)
    return requests


def test_signature_uses_empty_message_and_timestamp_secret_key_fixed_vector():
    # Official guide's demo timestamp/secret; expected value independently
    # calculated with .NET HMACSHA256, not the function under test.
    assert F.signature(1599360473, "demo") == "l1N0gAcBjdwBvGm1xMjOF0XSyaLRpR7tuO5dHfhAYc8="


@pytest.mark.parametrize("kind", list(F.EVENT_TITLES))
def test_text_has_safe_readonly_link_and_human_instructions(kind):
    source = event(kind)
    payload = F.message(source)
    assert payload["msg_type"] == "text" and set(payload) == {"msg_type", "content"}
    text = payload["content"]["text"]
    assert "每日视频通知" in text and source["url"] in text
    assert source["eventId"] in text and source["incidentId"] in text and "…1234" in text
    assert "不代表已读或已处理" in text and "重试可能重复" in text
    assert "TEST_PRIVATE_EVIDENCE" not in text
    if kind != "captcha.resolved":
        assert "已接手" in text and "已处理，请检查" in text and "交还设备" in text


def test_signed_send_refreshes_seconds_signature_and_keeps_secret_out_of_text(monkeypatch):
    sent = fake_https(monkeypatch)
    source = event()
    monkeypatch.setattr(F.time, "time", lambda: 1599360473.9)
    assert F.send_feishu(URL, "demo", source, "42:ops", [F.HOST]) == 200
    first = sent[0]
    assert first[0:2] == ("POST", "/open-apis/bot/v2/hook/TEST_webhook_secret")
    assert first[2]["timestamp"] == "1599360473"
    assert first[2]["sign"] == "l1N0gAcBjdwBvGm1xMjOF0XSyaLRpR7tuO5dHfhAYc8="
    assert "demo" not in first[2]["content"]["text"]
    assert "Authorization" not in first[3] and first[3]["X-Event-Id"] == "42:ops"
    monkeypatch.setattr(F.time, "time", lambda: 1599360475)
    F.send_feishu(URL, "demo", source, "42:ops", [F.HOST])
    assert sent[2][2]["timestamp"] == "1599360475" and sent[2][2]["sign"] != first[2]["sign"]
    assert sent[2][2]["content"] == first[2]["content"]


@pytest.mark.parametrize("url,hosts", [
    ("https://example.com/open-apis/bot/v2/hook/TEST", ["example.com"]),
    (URL, [F.HOST, "example.com"]),
    ("https://open.feishu.cn.evil.com/open-apis/bot/v2/hook/TEST", [F.HOST]),
    ("https://open.feishu.cn/open-apis/bot/v2/hook/", [F.HOST]),
    (URL + "/more", [F.HOST]), (URL + "?x=secret", [F.HOST]), (URL + "?", [F.HOST]),
    (URL + "#fragment", [F.HOST]), (URL.replace("hook/", "hook/%2F"), [F.HOST]),
    (URL.replace("https://", "http://"), [F.HOST]),
    (URL.replace("open.feishu.cn", "open.feishu.cn:444"), [F.HOST]),
    (URL.replace("open.feishu.cn", "user:pass@open.feishu.cn"), [F.HOST]),
])
def test_feishu_url_scope_rejected_before_dns_or_signing(monkeypatch, url, hosts):
    monkeypatch.setattr(T.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("invalid destination reached DNS"))
    monkeypatch.setattr(F, "signature", lambda *a: pytest.fail("signed for invalid destination"))
    with pytest.raises(F.NotificationError, match="FEISHU_DESTINATION_REJECTED"):
        F.send_feishu(url, "TEST_signing_secret", event(), "42:ops", hosts)


@pytest.mark.parametrize("status,body,code", [
    (200, b'{"code":19021,"msg":"TEST_PRIVATE_RESPONSE"}', "FEISHU_SIGNATURE_REJECTED"),
    (200, b'{"code":11232}', "FEISHU_RATE_LIMITED"),
    (200, b'{"code":19022}', "FEISHU_IP_REJECTED"),
    (200, b'{"code":19024}', "FEISHU_KEYWORD_REJECTED"),
    (200, b'{"code":9499}', "FEISHU_PAYLOAD_REJECTED"),
    (200, b'{"code":9}', "FEISHU_BUSINESS_REJECTED"),
    (200, b'{"StatusCode":0}', "FEISHU_RESPONSE_INVALID"),
    (200, b'{"code":false}', "FEISHU_RESPONSE_INVALID"),
    (200, b'{"code":"0"}', "FEISHU_RESPONSE_INVALID"),
    (200, b'{"code":0.0}', "FEISHU_RESPONSE_INVALID"),
    (200, b'{"code":0,"code":1}', "FEISHU_RESPONSE_INVALID"),
    (200, b'{"code":0,"other":NaN}', "FEISHU_RESPONSE_INVALID"),
    (200, b'[]', "FEISHU_RESPONSE_INVALID"), (200, b'null', "FEISHU_RESPONSE_INVALID"),
    (200, b'not JSON TEST_PRIVATE_RESPONSE', "FEISHU_RESPONSE_INVALID"),
    (200, b'\xff', "FEISHU_RESPONSE_INVALID"), (204, b'', "FEISHU_RESPONSE_INVALID"),
    (302, b'{"code":0}', "WEBHOOK_HTTP_302"), (429, b'{"code":0}', "WEBHOOK_HTTP_429"),
    (500, b'{"code":0}', "WEBHOOK_HTTP_500"),
    (200, b'{"code":0,"msg":"' + b'x' * 16384 + b'"}', "WEBHOOK_RESPONSE_TOO_LARGE"),
])
def test_only_http_and_integer_zero_receipt_is_accepted(monkeypatch, status, body, code):
    sent = fake_https(monkeypatch, status, body)
    with pytest.raises(F.NotificationError) as error:
        F.send_feishu(URL, None, event(), "42:ops", [F.HOST])
    assert str(error.value) == code
    assert "TEST_PRIVATE_RESPONSE" not in str(error.value) and "TEST_webhook_secret" not in str(error.value)
    assert sent[-1] == "closed" and len(sent) == 2  # Redirects are never followed.


def test_code_zero_ignores_deprecated_status_code(monkeypatch):
    fake_https(monkeypatch, 200, b'{"code":0,"StatusCode":99}')
    assert F.send_feishu(URL, None, event(), "42:ops", [F.HOST]) == 200


def test_feishu_body_limit_is_stricter_than_generic_before_network(monkeypatch):
    source = {**event(), "eventId": "x" * (20 * 1024)}
    monkeypatch.setattr(T.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("oversized message reached DNS"))
    with pytest.raises(F.NotificationError, match="WEBHOOK_PAYLOAD_TOO_LARGE"):
        F.send_feishu(URL, None, source, "42:ops", [F.HOST])


def test_feishu_reuses_private_dns_guard(monkeypatch):
    monkeypatch.setattr(T.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("10.0.0.1", 443))])
    with pytest.raises(F.NotificationError, match="WEBHOOK_ADDRESS_REJECTED"):
        F.send_feishu(URL, None, event(), "42:ops", [F.HOST])


def notification_example():
    root = Path(__file__).resolve().parents[2]
    return json.loads((root / "docs/video-publish/daily/notification-config.example.json").read_text(encoding="utf-8"))


def test_examples_use_the_actual_runtime_config_schema_subset():
    from tts_erp_v2.publishing.daily.notifications import validate_config
    example = notification_example()
    schema = validate_schema(example["jsonSchema"])
    validate_payload(example["draftPayload"], schema)
    for key in ("channelExample", "genericChannelExample"):
        payload = {**example["draftPayload"], "enabled": True, "channels": [example[key]]}
        validate_payload(payload, schema)
        validate_config(payload)


@pytest.mark.parametrize("changes", [
    {"signingSecret": "TEST_plaintext"}, {"signing_secret": "TEST_plaintext"},
    {"signingSecretRef": "TEST_plaintext"}, {"urlRef": "TEST_plaintext"},
    {"format": []}, {"format": {}}, {"format": "unregistered"},
])
def test_example_schema_rejects_plaintext_and_invalid_formats_before_publication(changes):
    example = notification_example()
    payload = {**example["draftPayload"], "enabled": True,
               "channels": [{**example["channelExample"], **changes}]}
    with pytest.raises(ConfigValidationError):
        validate_payload(payload, example["jsonSchema"])
