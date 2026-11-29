"""Transport contract tests replace DNS/TLS; never send an external notification."""
from uuid import uuid4

import pytest

from tts_erp_v2.publishing.daily import notification_transport as T

pytestmark = [pytest.mark.domain_api]


@pytest.mark.parametrize("base,prefix", [("https://erp.example.com", ""), ("https://erp.example.com/tts/", "/tts")])
def test_public_link_preserves_deployment_prefix(base, prefix):
    incident = uuid4()
    link = T.incident_link(base, incident)
    assert link == {"url": f"https://erp.example.com{prefix}/v2/pages/daily-video?incidentId={incident}",
                    "path": f"{prefix}/v2/pages/daily-video?incidentId={incident}"}


@pytest.mark.parametrize("base", [None, "http://erp.example.com/tts", "https://u:p@erp.example.com/tts",
    "https://erp.example.com/tts?token=x", "https://erp.example.com/tts#x", "https://erp.example.com/a/../tts",
    "https://erp.example.com/%2f%2fevil", "https://erp.example.com/tts\n", "https://erp.example.com//tts"])
def test_invalid_public_root_cannot_make_misleading_links(base):
    with pytest.raises(T.NotificationError, match="PUBLIC_BASE_URL_INVALID"):
        T.public_base_url(base)


@pytest.mark.parametrize("url,auth,event,payload,code", [
    (" https://example.com/hook", None, "TEST", {}, "DESTINATION"),
    ("https://example.com\\@other.com/hook", None, "TEST", {}, "DESTINATION"),
    ("https://example.com:bad/hook", None, "TEST", {}, "DESTINATION"),
    ("https://example.com/hook", "Bearer x\r\nX-Leak: y", "TEST", {}, "AUTH"),
    ("https://example.com/hook", None, "TEST\r\nX-Leak", {}, "EVENT_ID"),
    ("https://example.com/hook", None, "TEST", {"invalid": float("nan")}, "PAYLOAD"),
    ("https://example.com/hook", None, "TEST", {"large": "x" * 65537}, "PAYLOAD_TOO_LARGE"),
])
def test_invalid_contract_is_rejected_before_dns(monkeypatch, url, auth, event, payload, code):
    monkeypatch.setattr(T.socket, "getaddrinfo", lambda *a, **k: pytest.fail("invalid request reached DNS"))
    with pytest.raises(T.NotificationError, match=code):
        T.send_https(url, auth, payload, event, ["example.com"])


def test_mixed_public_and_private_dns_is_rejected(monkeypatch):
    monkeypatch.setattr(T.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 443)) for ip in ["93.184.216.34", "10.1.2.3"]])
    monkeypatch.setattr(T, "PinnedHTTPSConnection", lambda *a: pytest.fail("mixed DNS connected"))
    with pytest.raises(T.NotificationError, match="ADDRESS_REJECTED"):
        T.send_https("https://example.com/hook", None, {}, "TEST", ["example.com"])


@pytest.mark.parametrize("status", [204, 302, 429, 500])
def test_https_uses_pinned_address_and_preserves_generic_http_receipt(monkeypatch, status):
    sent = []
    monkeypatch.setattr(T.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    class Response:
        def read(self, limit):
            assert limit == 1024
            return b'{"secret":"TEST_not_logged","businessError":true}'
    response = Response()
    response.status = status
    class Connection:
        def __init__(self, host, ip, port):
            assert (host, ip, port) == ("example.com", "93.184.216.34", 443)
        def request(self, method, path, data, headers):
            sent.append((method, path, data, headers))
        def getresponse(self):
            return response
        def close(self):
            sent.append("closed")
    monkeypatch.setattr(T, "PinnedHTTPSConnection", Connection)
    assert T.send_https("https://example.com/hook?key=TEST_secret", "Bearer TEST", {"eventId": "42"}, "42:ops", ["example.com"]) == status
    assert sent[0] == ("POST", "/hook?key=TEST_secret", b'{"eventId":"42"}',
        {"Content-Type": "application/json", "X-Event-Id": "42:ops", "Authorization": "Bearer TEST"})
    assert sent[1] == "closed" and len(sent) == 2  # Includes redirects: never followed.
