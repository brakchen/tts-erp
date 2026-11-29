"""Pinned webhook transport with separately interpreted provider receipts.

No redirects or proxy discovery. DNS is checked once and the checked public IP
is pinned while TLS still authenticates the configured hostname.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
from urllib.parse import urlsplit


class NotificationError(ValueError):
    """A safe code only; never include a destination, token or response body."""


def valid_host(host):
    if not isinstance(host, str) or not host or len(host) > 253 or not host.isascii():
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return len(host.split(".")) >= 2 and all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
            for part in host.split("."))


def _https_parts(url, code):
    if (not isinstance(url, str) or not url or len(url) > 4096 or not url.isascii()
        or any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url
        or re.search(r"%(?![0-9a-fA-F]{2})", url)):
        raise NotificationError(code)
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or not valid_host(parts.hostname)
            or parts.username is not None or parts.password is not None
            or parts.fragment or "#" in url or parts.port not in {None, 443}):
            raise ValueError
    except (ValueError, TypeError):
        raise NotificationError(code) from None
    return parts


def public_base_url(value):
    """Validate without DNS/network access and preserve the deployment prefix."""
    parts = _https_parts(value, "PUBLIC_BASE_URL_INVALID")
    if (parts.query or "?" in value or not re.fullmatch(r"/[A-Za-z0-9_./~-]*|", parts.path)
        or any(segment in {".", ".."} for segment in parts.path.split("/"))
        or "//" in parts.path):
        raise NotificationError("PUBLIC_BASE_URL_INVALID")
    return value.rstrip("/")


def incident_link(base, incident_id):
    base = public_base_url(base)
    suffix = f"/v2/pages/daily-video?incidentId={incident_id}"
    return {"url": base + suffix, "path": urlsplit(base).path + suffix}


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, hostname, address, port):
        super().__init__(hostname, port=port, timeout=10, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        self.sock = socket.create_connection((self.address, self.port), timeout=self.timeout)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


def post_json_https(url, auth, payload, event_id, allowed_hosts, *, max_payload_bytes=65536,
                    read_response=False):
    """Share DNS/TLS safeguards; capture a bounded receipt only when requested."""
    try:
        parts = _https_parts(url, "WEBHOOK_DESTINATION_REJECTED")
        host = parts.hostname.lower()
        if (not isinstance(allowed_hosts, list) or not allowed_hosts
            or not all(valid_host(h) for h in allowed_hosts)
            or host not in {h.lower() for h in allowed_hosts}):
            raise NotificationError("WEBHOOK_DESTINATION_REJECTED")
        if (auth is not None and (not isinstance(auth, str) or not auth or len(auth) > 8192
            or any(ord(c) < 32 or ord(c) > 126 for c in auth))):
            raise NotificationError("WEBHOOK_AUTH_INVALID")
        if (not isinstance(event_id, str) or not event_id or len(event_id) > 200
            or any(ord(c) < 33 or ord(c) > 126 for c in event_id)):
            raise NotificationError("WEBHOOK_EVENT_ID_INVALID")
        if not isinstance(payload, dict):
            raise NotificationError("WEBHOOK_PAYLOAD_INVALID")
        try:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        except (ValueError, TypeError):
            raise NotificationError("WEBHOOK_PAYLOAD_INVALID") from None
        if len(data) > max_payload_bytes:
            raise NotificationError("WEBHOOK_PAYLOAD_TOO_LARGE")
        addresses = {r[4][0] for r in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
            raise NotificationError("WEBHOOK_ADDRESS_REJECTED")
        headers = {"Content-Type": "application/json", "X-Event-Id": event_id}
        if auth:
            headers["Authorization"] = auth
        address = sorted(addresses, key=lambda value: (ipaddress.ip_address(value).version, value))[0]
        connection = PinnedHTTPSConnection(host, address, 443)
        try:
            connection.request("POST", (parts.path or "/") + ("?" + parts.query if parts.query else ""), data, headers)
            response = connection.getresponse()
            status = response.status
            if type(status) is not int or not 100 <= status <= 599:
                raise NotificationError("WEBHOOK_RESPONSE_INVALID")
            body = response.read(16385 if read_response else 1024)
            if read_response and len(body) > 16384:
                raise NotificationError("WEBHOOK_RESPONSE_TOO_LARGE")
        finally:
            connection.close()
        return status, body if read_response else b""
    except NotificationError:
        raise
    except Exception:
        raise NotificationError("WEBHOOK_TRANSPORT_FAILED") from None


def send_https(url, auth, payload, event_id, allowed_hosts):
    """Generic receivers acknowledge durable acceptance through HTTP alone."""
    status, _ = post_json_https(url, auth, payload, event_id, allowed_hosts)
    return status
