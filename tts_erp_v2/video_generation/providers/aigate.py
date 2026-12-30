"""AIGate (智算云扉) instance API, SSH/SFTP transport and remote runner bridge.

Protocol reference: https://docs.aigate.cc/developer/openAPI
SSH transport: Paramiko (LGPL-2.1, https://github.com/paramiko/paramiko).
"""

from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import inspect
import json
import os
import posixpath
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self
from urllib.parse import unquote, urlsplit

import httpx

from tts_erp_v2.proxy.token_service import load_aigate_api_key
from tts_erp_v2.video_generation.contracts import (
    OutputRef,
    ProviderCommand,
    ProviderError,
    ProviderUpdate,
    ResourceSnapshot,
    ResourceUpdate,
)

DEFAULT_BASE_URL = "https://waas.aigate.cc"
OUTPUT_NODE = "150"
REMOTE_STATE_DIRECTORY = "/tmp/tts-video-generation"
MAX_PAGE_SIZE = 20
MAX_RECONCILE_PAGES = 50
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024

SAFE_SKU_FIELDS = (
    "areaName",
    "skuName",
    "price",
    "vmSize",
    "cpuMf",
    "cpuCore",
    "memorySize",
    "sysDiskSize",
    "maxGpuCount",
)

_UNKNOWN_RESOURCE_STATUSES = {"UNKNOWN", "CREATE_UNKNOWN", "SUBMISSION_UNKNOWN"}
_RELEASED_RESOURCE_STATUSES = {"RELEASED", "CANCELLED"}
_RUNNING_INSTANCE_STATUS = "2"
_FAILED_INSTANCE_STATUSES = {"4", "21", "22", "26"}
_ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

_SECRET_KEYS = {
    "apikey",
    "authorization",
    "password",
    "sshpassword",
    "token",
    "accesstoken",
    "refreshtoken",
    "secret",
    "credential",
    "credentialref",
}


def redact_secrets(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """Remove credentials from diagnostic payloads and bound string sizes."""
    active = tuple(secret for secret in secrets if secret)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            normalized = re.sub(r"[-_\s]", "", str(key).lower())
            if normalized in _SECRET_KEYS or normalized.endswith("password"):
                continue
            result[str(key)] = redact_secrets(item, active)
        return result
    if isinstance(value, list):
        return [redact_secrets(item, active) for item in value[:100]]
    if isinstance(value, str):
        text = value
        for secret in active:
            text = text.replace(secret, "[redacted]")
        if "bearer " in text.lower():
            return "[redacted]"
        return text[:1000]
    return value


def _valid_instance_id(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    if not text or len(text) > 128 or not re.fullmatch(r"[0-9A-Za-z_-]+", text):
        return None
    return text


def _instance_name(resource_id: str) -> str:
    return f"vg-{resource_id}"


def _config_value(config: Mapping[str, Any], camel: str, snake: str) -> Any:
    return config[camel] if camel in config else config.get(snake)


class AigateClient:
    """Bearer HTTPX client; creation transport has retries=0."""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        key = (api_key or "").strip()
        if not key or "\n" in key or "\r" in key:
            raise ValueError("AIGate API key is required")
        parsed = urlsplit(base_url)
        path = parsed.path.rstrip("/")
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or path not in {"", "/api/openapi"}
        ):
            raise ValueError("INVALID_AIGATE_BASE_URL")
        origin = f"{parsed.scheme}://{parsed.netloc}"
        self._prefix = f"{path}/api/openapi" if path else "/api/openapi"
        self.api_key = key
        self.base_url = origin
        self.retries = 0
        self.http = httpx.Client(
            base_url=origin,
            headers={
                "Authorization": f"Bearer {key}",
                "Accept": "application/json",
            },
            transport=transport or httpx.HTTPTransport(retries=0),
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        )

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        creating: bool = False,
    ) -> dict[str, Any]:
        try:
            response = self.http.request(
                method, f"{self._prefix}{path}", params=params, json=body
            )
        except httpx.HTTPError:
            raise ProviderError(
                "AIGATE_UPSTREAM_UNAVAILABLE",
                kind="SUBMISSION_UNKNOWN" if creating else "READ_UNAVAILABLE",
            ) from None
        if not 200 <= response.status_code < 300:
            status = response.status_code
            kind: Any = "READ_UNAVAILABLE"
            if creating:
                kind = (
                    "DEFINITE_REJECTION"
                    if 400 <= status < 500 and status not in {408, 429}
                    else "SUBMISSION_UNKNOWN"
                )
            raise ProviderError(
                "AIGATE_HTTP_ERROR",
                kind=kind,
                receipt={"httpStatus": status},
            )
        try:
            envelope = response.json()
        except ValueError:
            raise ProviderError(
                "AIGATE_RESPONSE_INVALID",
                kind="SUBMISSION_UNKNOWN" if creating else "READ_UNAVAILABLE",
            ) from None
        if not isinstance(envelope, dict):
            raise ProviderError(
                "AIGATE_RESPONSE_INVALID",
                kind="SUBMISSION_UNKNOWN" if creating else "READ_UNAVAILABLE",
            )
        if (
            type(envelope.get("code")) is not int
            or envelope["code"] != 0
            or envelope.get("ok") is not True
        ):
            receipt = redact_secrets(
                {
                    "code": envelope.get("code"),
                    "errCode": envelope.get("errCode"),
                    "msg": envelope.get("msg"),
                },
                (self.api_key,),
            )
            raise ProviderError(
                "AIGATE_BUSINESS_REJECTED",
                kind="DEFINITE_REJECTION" if creating else "READ_UNAVAILABLE",
                receipt=receipt,
            )
        return envelope

    def list_skus(self, area_name: str) -> list[dict[str, Any]]:
        envelope = self._call(
            "GET", "/instance/skuList", params={"areaName": area_name}
        )
        data = envelope.get("data")
        if not isinstance(data, list) or any(
            not isinstance(item, dict) for item in data
        ):
            raise ProviderError("AIGATE_SKU_RESPONSE_INVALID", kind="READ_UNAVAILABLE")
        return [
            {key: item[key] for key in SAFE_SKU_FIELDS if key in item} for item in data
        ]

    def create_instance(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.start_instance(body)

    def start_instance(self, body: dict[str, Any]) -> dict[str, Any]:
        envelope = self._call("POST", "/instance/start", body=body, creating=True)
        data = envelope.get("data")
        instance_id = (
            _valid_instance_id(data.get("instanceId"))
            if isinstance(data, dict)
            else None
        )
        if not isinstance(data, dict) or instance_id is None:
            raise ProviderError("AIGATE_INSTANCE_ID_MISSING", kind="SUBMISSION_UNKNOWN")
        result = redact_secrets(data, (self.api_key,))
        result["instanceId"] = instance_id
        return result

    def page_instances(
        self, *, current: int = 1, page_size: int = MAX_PAGE_SIZE
    ) -> tuple[list[dict[str, Any]], int | None]:
        if type(current) is not int or current < 1:
            raise ValueError("current must be positive")
        size = min(max(int(page_size), 1), MAX_PAGE_SIZE)
        envelope = self._call(
            "POST", "/instance/page", body={"current": current, "pageSize": size}
        )
        data = envelope.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            raise ProviderError("AIGATE_PAGE_RESPONSE_INVALID", kind="READ_UNAVAILABLE")
        records = data["records"]
        if any(not isinstance(item, dict) for item in records):
            raise ProviderError("AIGATE_PAGE_RESPONSE_INVALID", kind="READ_UNAVAILABLE")
        total = data.get("total")
        return list(records), total if type(total) is int and total >= 0 else None

    def get_instance(self, instance_id: str) -> dict[str, Any]:
        envelope = self._call(
            "GET", "/instance/get", params={"instanceId": instance_id}
        )
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise ProviderError(
                "AIGATE_DETAIL_RESPONSE_INVALID", kind="READ_UNAVAILABLE"
            )
        return data

    def instance_status(self, instance_id: str) -> str:
        envelope = self._call(
            "GET", "/instance/status", params={"instanceId": instance_id}
        )
        data = envelope.get("data")
        if isinstance(data, bool) or not isinstance(data, (str, int)):
            raise ProviderError(
                "AIGATE_STATUS_RESPONSE_INVALID", kind="READ_UNAVAILABLE"
            )
        return str(data)

    def release_instance(self, instance_id: str) -> Any:
        envelope = self._call(
            "GET", "/instance/release", params={"instanceId": instance_id}
        )
        return redact_secrets(envelope.get("data"), (self.api_key,))


@dataclass(frozen=True)
class SshTarget:
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    instance_id: str = ""


def extract_ssh_target(detail: dict[str, Any], instance_id: str) -> SshTarget:
    """Extract SSH endpoint from instanceUtilList using the exposed port."""
    utilities = detail.get("instanceUtilList")
    if not isinstance(utilities, list):
        raise ProviderError("AIGATE_SSH_UTIL_MISSING", kind="READ_UNAVAILABLE")
    candidates = [item for item in utilities if isinstance(item, dict)]
    candidates.sort(
        key=lambda item: (
            str(item.get("name") or "").lower() != "ssh",
            not item.get("password"),
        )
    )
    for item in candidates:
        raw_config = item.get("config")
        config: dict[str, Any] = {}
        if isinstance(raw_config, str) and raw_config.strip():
            try:
                parsed = json.loads(raw_config)
                if isinstance(parsed, dict):
                    config = parsed
            except ValueError:
                pass
        elif isinstance(raw_config, dict):
            config = raw_config
        raw_port = (
            config.get("exposedPort") or item.get("instancePort") or item.get("port")
        )
        try:
            if isinstance(raw_port, bool):
                continue
            port = int(raw_port)
        except (TypeError, ValueError):
            continue
        host = str(item.get("host") or "").strip()
        username = str(item.get("userAccount") or "root").strip()
        password = item.get("password")
        if (
            not host
            or not re.fullmatch(r"[A-Za-z0-9.:-]+", host)
            or not 1 <= port <= 65535
            or not username
            or any(char in username for char in "\r\n\0")
            or not isinstance(password, str)
            or not password
        ):
            continue
        return SshTarget(
            host=host,
            port=port,
            username=username,
            password=password,
            instance_id=instance_id,
        )
    raise ProviderError("AIGATE_SSH_TARGET_INVALID", kind="READ_UNAVAILABLE")


def _sha256_fingerprint(key: Any) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def _fingerprint_matches(key: Any, expected: str) -> bool:
    normalized = expected.strip()
    if normalized.startswith("SHA256:"):
        return _sha256_fingerprint(key) == normalized
    digest = hashlib.md5(key.asbytes(), usedforsecurity=False).hexdigest()
    colon_hex = ":".join(digest[index : index + 2] for index in range(0, 32, 2))
    return normalized.lower().removeprefix("md5:") in {digest, colon_hex}


@dataclass(frozen=True)
class SshResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""

    @property
    def returncode(self) -> int:
        return self.exit_code

    def __iter__(self) -> Any:
        yield self.exit_code
        yield self.stdout
        yield self.stderr


class SshSession:
    """SSH/SFTP facade shared by the adapter and injected test doubles."""

    def __init__(self, client: Any, *, secrets: tuple[str, ...] = ()) -> None:
        self.client = client
        self.secrets = tuple(secret for secret in secrets if secret)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)

    def close(self) -> None:
        closer = getattr(self.client, "close", None)
        if callable(closer):
            closer()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def exec_command(self, command: str, timeout: float | None = None) -> Any:
        return self.client.exec_command(command, timeout=timeout)

    def open_sftp(self) -> Any:
        return self.client.open_sftp()

    def run(self, command: str, *, timeout: float = 60) -> SshResult:
        custom = getattr(self.client, "run", None)
        if callable(custom):
            parameters = inspect.signature(custom).parameters
            value = (
                custom(command, timeout=timeout)
                if "timeout" in parameters
                or any(p.kind is p.VAR_KEYWORD for p in parameters.values())
                else custom(command)
            )
            if isinstance(value, SshResult):
                return value
            if isinstance(value, Mapping):
                return SshResult(
                    int(value.get("exit_code", value.get("exitCode", 0))),
                    str(value.get("stdout") or ""),
                    str(value.get("stderr") or ""),
                )
            if isinstance(value, tuple) and len(value) >= 3:
                return SshResult(int(value[0]), str(value[1]), str(value[2]))
        _, stdout, stderr = self.client.exec_command(command, timeout=timeout)
        out = stdout.read()
        err = stderr.read()
        channel = getattr(stdout, "channel", None)
        exit_code = int(channel.recv_exit_status()) if channel is not None else 0
        text_out = (
            out.decode("utf-8", errors="replace")
            if isinstance(out, bytes)
            else str(out)
        )
        text_err = (
            err.decode("utf-8", errors="replace")
            if isinstance(err, bytes)
            else str(err)
        )
        return SshResult(exit_code, text_out, text_err)

    def _mkdirs(self, sftp: Any, directory: str) -> None:
        normalized = posixpath.normpath(directory)
        if normalized in {"", "/", "."}:
            return
        current = "/" if normalized.startswith("/") else ""
        for part in normalized.split("/"):
            if not part:
                continue
            current = posixpath.join(current, part) if current else part
            try:
                sftp.stat(current)
            except OSError:
                with contextlib.suppress(OSError):
                    sftp.mkdir(current)
                sftp.stat(current)

    def exists(self, remote_path: str) -> bool:
        custom = getattr(self.client, "exists", None)
        if callable(custom):
            return bool(custom(remote_path))
        sftp = self.open_sftp()
        try:
            sftp.stat(remote_path)
            return True
        except OSError:
            return False
        finally:
            sftp.close()

    def write_text(self, remote_path: str, content: str) -> None:
        custom = getattr(self.client, "write_text", None)
        if callable(custom):
            custom(remote_path, content)
            return
        sftp = self.open_sftp()
        try:
            self._mkdirs(sftp, posixpath.dirname(remote_path))
            with sftp.open(remote_path, "w") as handle:
                handle.write(content)
        finally:
            sftp.close()

    def read_text(self, remote_path: str) -> str:
        custom = getattr(self.client, "read_text", None)
        if callable(custom):
            value = custom(remote_path)
            return value.decode("utf-8") if isinstance(value, bytes) else str(value)
        sftp = self.open_sftp()
        try:
            with sftp.open(remote_path, "r") as handle:
                data = handle.read()
            return data.decode("utf-8") if isinstance(data, bytes) else str(data)
        finally:
            sftp.close()

    def upload(self, source: str | Path | bytes, remote_path: str) -> None:
        custom = getattr(self.client, "upload", None)
        if callable(custom):
            custom(source, remote_path)
            return
        sftp = self.open_sftp()
        try:
            self._mkdirs(sftp, posixpath.dirname(remote_path))
            if isinstance(source, bytes):
                with sftp.open(remote_path, "wb") as handle:
                    handle.write(source)
            else:
                sftp.put(str(source), remote_path)
        finally:
            sftp.close()

    def download(
        self,
        remote_path: str,
        destination: Path,
        *,
        max_bytes: int = MAX_DOWNLOAD_BYTES,
    ) -> None:
        custom = getattr(self.client, "download", None)
        if callable(custom):
            custom(remote_path, destination)
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not callable(getattr(self.client, "open_sftp", None)):
            reader = getattr(self.client, "read_text", None)
            if not callable(reader):
                raise ProviderError("AIGATE_SFTP_UNAVAILABLE", kind="READ_UNAVAILABLE")
            data = reader(remote_path)
            payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
            if len(payload) > max_bytes:
                raise ProviderError("AIGATE_OUTPUT_TOO_LARGE", kind="OUTPUT_INVALID")
            destination.write_bytes(payload)
            return
        part = destination.with_name(destination.name + ".part")
        try:
            sftp = self.open_sftp()
            try:
                if hasattr(sftp, "stat"):
                    size = sftp.stat(remote_path).st_size
                    if size is not None and size > max_bytes:
                        raise ProviderError(
                            "AIGATE_OUTPUT_TOO_LARGE", kind="OUTPUT_INVALID"
                        )
                sftp.get(remote_path, str(part))
            finally:
                sftp.close()
            part.replace(destination)
        except OSError:
            part.unlink(missing_ok=True)
            raise ProviderError(
                "AIGATE_SFTP_DOWNLOAD_FAILED", kind="READ_UNAVAILABLE"
            ) from None


def open_paramiko_session(
    target: SshTarget,
    *,
    known_hosts_path: str | None = None,
    host_key_sha256: str | None = None,
    timeout: float = 20.0,
    client_factory: Callable[[], Any] | None = None,
) -> SshSession:
    """Connect with pinned host-key verification; never accept unknown keys."""
    if not known_hosts_path and not host_key_sha256:
        raise ProviderError("AIGATE_SSH_HOST_KEY_REQUIRED", kind="CONFIGURATION")
    try:
        import paramiko
    except ImportError:
        raise ProviderError(
            "AIGATE_PARAMIKO_UNAVAILABLE", kind="CONFIGURATION"
        ) from None

    client = client_factory() if client_factory else paramiko.SSHClient()
    if known_hosts_path:
        client.load_host_keys(known_hosts_path)

    class _PinnedPolicy(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, ssh_client: Any, hostname: str, key: Any) -> None:
            if host_key_sha256 is None or not _fingerprint_matches(
                key, host_key_sha256
            ):
                raise paramiko.SSHException("SSH host key fingerprint mismatch")

    client.set_missing_host_key_policy(
        paramiko.RejectPolicy() if known_hosts_path else _PinnedPolicy()
    )
    try:
        client.connect(
            hostname=target.host,
            port=target.port,
            username=target.username,
            password=target.password,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
            look_for_keys=False,
            allow_agent=False,
        )
        if host_key_sha256 is not None:
            transport = client.get_transport()
            key = transport.get_remote_server_key() if transport is not None else None
            if key is None or not _fingerprint_matches(key, host_key_sha256):
                raise paramiko.SSHException("SSH host key fingerprint mismatch")
    except (paramiko.SSHException, OSError, EOFError) as exc:
        with contextlib.suppress(paramiko.SSHException, OSError):
            client.close()
        detail = redact_secrets(str(exc), (target.password,))
        raise ProviderError(
            "AIGATE_SSH_CONNECT_FAILED",
            kind="READ_UNAVAILABLE",
            receipt={"detail": detail},
        ) from None
    return SshSession(client, secrets=(target.password,))


def _call_with_context(function: Callable[..., Any], context: dict[str, Any]) -> Any:
    """Bind known keyword context while keeping one positional fallback."""
    parameters = inspect.signature(function).parameters
    kwargs: dict[str, Any] = {}
    args: list[Any] = []
    fallback = context.get("_positional", ())
    fallback_used = False
    for name, parameter in parameters.items():
        if parameter.kind in {parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD}:
            continue
        if name in context:
            value = context[name]
        elif parameter.default is not parameter.empty:
            continue
        elif not fallback_used and fallback:
            value = fallback[0]
            fallback_used = True
        else:
            raise ProviderError(
                "AIGATE_SSH_FACTORY_SIGNATURE_INVALID", kind="CONFIGURATION"
            )
        if parameter.kind is parameter.POSITIONAL_ONLY:
            args.append(value)
        else:
            kwargs[name] = value
    return function(*args, **kwargs)


class AigateAdapter:
    """ProviderAdapter for AIGate reusable GPU instances and remote runner."""

    def __init__(
        self,
        api_key: str | AigateClient | None = None,
        base_url: str = DEFAULT_BASE_URL,
        *,
        session: Any | None = None,
        credential_ref: str | None = None,
        config: Mapping[str, Any] | None = None,
        transport: httpx.BaseTransport | None = None,
        client: AigateClient | None = None,
        key: str | None = None,
        ssh_factory: Callable[..., SshSession | Any] | None = None,
        input_fetcher: Callable[[dict[str, Any], Path], Any] | None = None,
        known_hosts_path: str | None = None,
        host_key_sha256: str | None = None,
    ) -> None:
        self.config: dict[str, Any] = dict(config or {})
        self._session = session
        self._credential_ref = credential_ref
        self._transport = transport
        self._base_url = str(self.config.get("baseUrl") or base_url)
        resolved_key: str | None = key
        if api_key is not None and not isinstance(api_key, str):
            client = client or api_key
        elif isinstance(api_key, str):
            resolved_key = resolved_key or api_key
        # Routes pass a session for read-only SKU calls; worker dry-run does not.
        if resolved_key is None and credential_ref is not None and session is not None:
            resolved_key = load_aigate_api_key(session, credential_ref)
        self._api_key = (resolved_key or getattr(client, "api_key", "") or "").strip()
        self.client: AigateClient | None = client
        if self.client is None and self._api_key:
            self.client = AigateClient(
                self._api_key, self._base_url, transport=self._transport
            )
        self._ssh_factory = ssh_factory
        self._input_fetcher = input_fetcher
        self._known_hosts_path = (
            known_hosts_path
            or self.config.get("sshKnownHosts")
            or self.config.get("ssh_known_hosts")
            or os.environ.get("AIGATE_SSH_KNOWN_HOSTS")
        )
        self._expected_host_key = (
            host_key_sha256
            or self.config.get("sshHostKeySha256")
            or self.config.get("ssh_host_key_sha256")
            or self.config.get("hostKeySha256")
        )
        remote_state_dir = str(
            self.config.get("remoteStateDirectory") or REMOTE_STATE_DIRECTORY
        ).rstrip("/")
        if (
            not remote_state_dir.startswith("/")
            or remote_state_dir in {"/", "/etc", "/root", "/usr", "/bin"}
            or ".." in remote_state_dir.split("/")
            or "\x00" in remote_state_dir
        ):
            raise ValueError("INVALID_AIGATE_REMOTE_STATE_DIRECTORY")
        self._remote_state_dir = remote_state_dir
        self._targets_by_output: dict[str, SshTarget] = {}
        self._sha_by_output: dict[str, str] = {}
        self._last_target: SshTarget | None = None

    def _require_client(self) -> AigateClient:
        if self.client is None:
            raise ProviderError("AIGATE_CLIENT_UNAVAILABLE", kind="CONFIGURATION")
        return self.client

    def close(self) -> None:
        if self.client is not None:
            self.client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def list_skus(self, area_name: str) -> list[dict[str, Any]]:
        """Return documented specification fields verbatim (no stock claims)."""
        return self._require_client().list_skus(area_name)

    def _reconcile_instance(self, name: str) -> dict[str, Any] | None:
        client = self._require_client()
        matches: list[dict[str, Any]] = []
        for page in range(1, MAX_RECONCILE_PAGES + 1):
            records, total = client.page_instances(
                current=page, page_size=MAX_PAGE_SIZE
            )
            matches.extend(
                record for record in records if record.get("instanceName") == name
            )
            if len(records) < MAX_PAGE_SIZE:
                break
            if total is not None and page * MAX_PAGE_SIZE >= total:
                break
        if len(matches) > 1:
            raise ProviderError(
                "AIGATE_INSTANCE_NAME_AMBIGUOUS",
                kind="REMOTE_FAILED",
                receipt={"instanceName": name, "matchCount": len(matches)},
            )
        if not matches:
            return None
        if _valid_instance_id(matches[0].get("instanceId")) is None:
            raise ProviderError("AIGATE_INSTANCE_ID_INVALID", kind="READ_UNAVAILABLE")
        return matches[0]

    def _creation_body(
        self, resource: ResourceSnapshot, config: Mapping[str, Any]
    ) -> dict[str, Any]:
        merged = {**self.config, **dict(config)}
        sku_name = resource.sku_name or _config_value(merged, "skuName", "sku_name")
        gpu_model = _config_value(merged, "gpuModel", "gpu_model")
        area_name = _config_value(merged, "areaName", "area_name")
        image_id = _config_value(merged, "imageId", "image_id")
        image_type = _config_value(merged, "imageType", "image_type")
        if not isinstance(area_name, str) or not area_name.strip():
            raise ProviderError("AIGATE_AREA_REQUIRED", kind="CONFIGURATION")
        has_sku = isinstance(sku_name, str) and bool(sku_name.strip())
        has_gpu = isinstance(gpu_model, str) and bool(gpu_model.strip())
        if not has_sku and not has_gpu:
            raise ProviderError("AIGATE_SKU_REQUIRED", kind="CONFIGURATION")
        if isinstance(image_id, bool) or not isinstance(image_id, (str, int)):
            raise ProviderError("AIGATE_IMAGE_ID_REQUIRED", kind="CONFIGURATION")
        if isinstance(image_id, str) and image_id.strip().isdigit():
            image_id = int(image_id.strip())
        if isinstance(image_id, int) and image_id <= 0:
            raise ProviderError("AIGATE_IMAGE_ID_REQUIRED", kind="CONFIGURATION")
        if (
            image_type is None
            or isinstance(image_type, bool)
            or str(image_type) not in {"1", "2", "3", "4"}
        ):
            raise ProviderError("AIGATE_IMAGE_TYPE_REQUIRED", kind="CONFIGURATION")
        body: dict[str, Any] = {
            "areaName": area_name.strip(),
            "count": 1,
            "imageId": image_id,
            "imageType": str(image_type),
            "instanceName": _instance_name(resource.id),
        }
        if has_sku:
            body["skuName"] = str(sku_name).strip()
        else:
            body["gpuModel"] = str(gpu_model).strip()
        return body

    def _progress_remote(
        self, remote_id: str, base_state: dict[str, Any]
    ) -> ResourceUpdate:
        remote_status = self._require_client().instance_status(remote_id)
        state = {**base_state, "remoteStatus": remote_status}
        if "creationUnknown" in state:
            state["creationUnknown"] = False
        if remote_status == _RUNNING_INSTANCE_STATUS:
            return ResourceUpdate(
                remote_id=remote_id, status="READY", provider_state=state
            )
        if remote_status in _FAILED_INSTANCE_STATUSES:
            return ResourceUpdate(
                remote_id=remote_id,
                status="FAILED",
                provider_state=state,
                error="AIGATE_INSTANCE_NOT_RUNNING",
            )
        return ResourceUpdate(
            remote_id=remote_id, status="PROVISIONING", provider_state=state
        )

    def provision(
        self, resource: ResourceSnapshot, config: dict[str, Any]
    ) -> ResourceUpdate:
        clean_prior = redact_secrets(resource.provider_state, (self._api_key,))
        if resource.status in _RELEASED_RESOURCE_STATUSES:
            return ResourceUpdate(
                remote_id=resource.remote_id,
                status="RELEASED",
                provider_state=clean_prior,
            )
        if self.client is None:
            return ResourceUpdate(
                remote_id=resource.remote_id or f"dry-{resource.id}",
                status="READY",
                provider_state={**clean_prior, "simulated": True},
            )
        unknown_creation = resource.status in _UNKNOWN_RESOURCE_STATUSES or bool(
            resource.provider_state.get("creationUnknown")
        )
        if unknown_creation:
            match = self._reconcile_instance(_instance_name(resource.id))
            if match is None:
                state = {**clean_prior, "creationUnknown": True}
                return ResourceUpdate(
                    remote_id=None,
                    status="UNKNOWN",
                    provider_state=state,
                    error="AIGATE_CREATE_UNCONFIRMED",
                )
            remote_id = str(match["instanceId"])
            return self._progress_remote(
                remote_id, {**clean_prior, "creationUnknown": False}
            )
        if resource.remote_id:
            return self._progress_remote(resource.remote_id, clean_prior)

        body = self._creation_body(resource, config)
        try:
            data = self._require_client().start_instance(body)
        except ProviderError as exc:
            if exc.kind == "SUBMISSION_UNKNOWN":
                return ResourceUpdate(
                    status="UNKNOWN",
                    provider_state={**clean_prior, "creationUnknown": True},
                    receipt=redact_secrets(exc.receipt, (self._api_key,)),
                    error="AIGATE_CREATE_UNKNOWN",
                )
            if exc.kind == "DEFINITE_REJECTION":
                return ResourceUpdate(
                    status="FAILED",
                    provider_state=clean_prior,
                    receipt=redact_secrets(exc.receipt, (self._api_key,)),
                    error="AIGATE_CREATE_REJECTED",
                )
            raise
        return ResourceUpdate(
            remote_id=data["instanceId"],
            status="PROVISIONING",
            provider_state={**clean_prior, "creationUnknown": False},
            receipt=redact_secrets(
                {
                    "instanceId": data["instanceId"],
                    "instanceName": body["instanceName"],
                    "operationStatus": data.get("operationStatus"),
                }
            ),
        )

    def release(self, resource: ResourceSnapshot) -> ResourceUpdate:
        if resource.status == "RELEASED":
            return ResourceUpdate(remote_id=resource.remote_id, status="RELEASED")
        if self.client is None:
            return ResourceUpdate(
                remote_id=resource.remote_id,
                status="RELEASED",
                provider_state={"simulated": True},
            )
        remote_id = resource.remote_id
        if remote_id is None and resource.provider_state.get("creationUnknown"):
            match = self._reconcile_instance(_instance_name(resource.id))
            remote_id = str(match["instanceId"]) if match else None
        if remote_id is None:
            return ResourceUpdate(status="RELEASED")
        self._require_client().release_instance(remote_id)
        return ResourceUpdate(remote_id=remote_id, status="RELEASED")

    def bind_resource(self, resource: ResourceSnapshot) -> None:
        """Remember a resource's SSH endpoint for later ``download`` calls."""
        if resource.remote_id:
            self._last_target = self._ssh_target(resource.remote_id)

    def _ssh_target(self, remote_id: str) -> SshTarget:
        detail = self._require_client().get_instance(remote_id)
        return extract_ssh_target(detail, remote_id)

    def _open_ssh(self, target: SshTarget) -> SshSession:
        self._last_target = target
        if self._ssh_factory is not None:
            session = _call_with_context(
                self._ssh_factory,
                {
                    "target": target,
                    "known_hosts_path": self._known_hosts_path,
                    "host_key_sha256": self._expected_host_key,
                    "_positional": (target,),
                },
            )
            return (
                session
                if isinstance(session, SshSession)
                else SshSession(session, secrets=(target.password, self._api_key))
            )
        return open_paramiko_session(
            target,
            known_hosts_path=self._known_hosts_path,
            host_key_sha256=self._expected_host_key,
        )

    @staticmethod
    def _workflow_parts(
        workflow: Any, job_config: Mapping[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        graph = getattr(workflow, "graph", None)
        seed_nodes = getattr(workflow, "seed_nodes", None)
        already_prepared = hasattr(workflow, "node_info_list")
        if graph is None and isinstance(workflow, Mapping):
            candidate = workflow.get("graph")
            graph = candidate if isinstance(candidate, Mapping) else workflow
            if isinstance(workflow.get("seedNodes"), list):
                seed_nodes = workflow["seedNodes"]
        if not isinstance(graph, dict) or not graph:
            raise ProviderError("AIGATE_WORKFLOW_REQUIRED", kind="CONFIGURATION")
        if already_prepared:
            seed_nodes = []
        elif seed_nodes is None and isinstance(job_config.get("seedNodes"), list):
            seed_nodes = job_config["seedNodes"]
        return copy.deepcopy(graph), copy.deepcopy(seed_nodes or [])

    def _runner_spec(
        self,
        command: ProviderCommand,
        graph: dict[str, Any],
        seed_nodes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from tts_erp_v2.video_generation.instance_runner import RunnerSpec

        image_node = graph.get("137") if isinstance(graph.get("137"), dict) else {}
        video_node = graph.get("155") if isinstance(graph.get("155"), dict) else {}
        image_ref = (image_node.get("inputs") or {}).get("image")
        video_ref = (video_node.get("inputs") or {}).get("video")
        image_source = command.job.inputs.get("image") or {}
        video_source = command.job.inputs.get("video") or {}
        if not isinstance(image_ref, str) or not image_ref:
            image_ref = str(
                image_source.get("url")
                or f"{image_source.get('bucket')}/{image_source.get('objectKey')}"
            )
        if not isinstance(video_ref, str) or not video_ref:
            video_ref = str(
                video_source.get("url")
                or f"{video_source.get('bucket')}/{video_source.get('objectKey')}"
            )
        spec: dict[str, Any] = {
            "attemptId": command.attempt.id,
            "graph": graph,
            "workflow": graph,
            "image": image_ref,
            "video": video_ref,
            "seed": command.job.seed,
            "outputNode": OUTPUT_NODE,
        }
        if seed_nodes:
            spec["seedNodes"] = seed_nodes
        if self.config.get("comfyuiUrl") is not None:
            spec["comfyuiUrl"] = self.config["comfyuiUrl"]
        # Local schema check only; the bridge rewrites stateDirectory remotely.
        RunnerSpec.from_dict({**spec, "stateDirectory": REMOTE_STATE_DIRECTORY})
        return spec

    def _remote_instance_id(self, command: ProviderCommand) -> str | None:
        if command.resource is not None and command.resource.remote_id:
            return command.resource.remote_id
        value = command.attempt.provider_state.get("instanceId")
        if value:
            return str(value)
        if self._last_target is not None and self._last_target.instance_id:
            return self._last_target.instance_id
        return None

    def _from_runner_state(
        self,
        command: ProviderCommand,
        instance_id: str,
        target: SshTarget,
        state: dict[str, Any],
    ) -> ProviderUpdate:
        runner_status = str(state.get("status") or "").upper()
        prompt_id = state.get("promptId") or state.get("prompt_id")
        remote_id = str(prompt_id or command.attempt.task_id or command.attempt.id)
        clean_runner = redact_secrets(state, (self._api_key, target.password))
        resource_id = (
            command.resource.id
            if command.resource is not None
            else command.attempt.provider_state.get("resourceId")
        )
        provider_state: dict[str, Any] = {
            "instanceId": instance_id,
            "runner": clean_runner,
            "runnerStatus": runner_status,
            "outputNode": OUTPUT_NODE,
        }
        if resource_id:
            provider_state["resourceId"] = resource_id
        if runner_status in {"QUEUED", "SUBMISSION_UNKNOWN"}:
            provider_state["cloudStatus"] = "QUEUED"
            provider_state["taskStatus"] = "QUEUED"
            return ProviderUpdate(
                remote_id=remote_id, status="QUEUED", provider_state=provider_state
            )
        if runner_status == "RUNNING":
            provider_state["cloudStatus"] = "RUNNING"
            provider_state["taskStatus"] = "RUNNING"
            return ProviderUpdate(
                remote_id=remote_id, status="RUNNING", provider_state=provider_state
            )
        if runner_status == "FAILED":
            provider_state["cloudStatus"] = "FAILED"
            detail = (
                state.get("errorCode") or state.get("error") or "AIGATE_RUNNER_FAILED"
            )
            safe_detail = str(
                redact_secrets(str(detail), (self._api_key, target.password))
            )[:500]
            return ProviderUpdate(
                remote_id=remote_id,
                status="FAILED",
                provider_state=provider_state,
                error=safe_detail,
            )
        if runner_status == "SUCCEEDED":
            output_path = state.get("outputPath", state.get("output_path"))
            if (
                not isinstance(output_path, str)
                or not output_path.strip()
                or "\x00" in output_path
            ):
                raise ProviderError("AIGATE_OUTPUT_PATH_INVALID", kind="OUTPUT_INVALID")
            output_path = output_path.strip()
            self._targets_by_output[output_path] = target
            if isinstance(state.get("sha256"), str):
                self._sha_by_output[output_path] = state["sha256"]
            provider_state["cloudStatus"] = "SUCCEEDED"
            provider_state["taskStatus"] = "SUCCEEDED"
            return ProviderUpdate(
                remote_id=remote_id,
                status="SUCCEEDED",
                provider_state=provider_state,
                output=OutputRef(
                    kind="sftp",
                    value=output_path,
                    node_id=OUTPUT_NODE,
                    filename="video.mp4",
                    content_type="video/mp4",
                ),
            )
        raise ProviderError("AIGATE_RUNNER_STATE_INVALID", kind="READ_UNAVAILABLE")

    def advance(self, command: ProviderCommand) -> ProviderUpdate:
        from tts_erp_v2.video_generation import instance_runner

        attempt_id = command.attempt.id
        if not _ATTEMPT_ID_RE.fullmatch(attempt_id):
            raise ProviderError("AIGATE_ATTEMPT_ID_INVALID", kind="CONFIGURATION")
        instance_id = self._remote_instance_id(command)

        if command.action == "cancel":
            receipt: dict[str, Any] = {}
            if instance_id and self.client is not None:
                target = self._ssh_target(instance_id)
                with self._open_ssh(target) as ssh:
                    state = instance_runner.cancel(ssh, attempt_id)
                if isinstance(state, dict):
                    receipt = redact_secrets(state, (self._api_key, target.password))
            return ProviderUpdate(
                remote_id=command.attempt.task_id or attempt_id,
                status="CANCELLED",
                receipt=receipt,
            )

        if self.client is None or (instance_id and instance_id.startswith("dry-")):
            raise ProviderError("AIGATE_LIVE_CLIENT_REQUIRED", kind="CONFIGURATION")

        if command.action == "submit":
            if not instance_id or command.resource is None:
                raise ProviderError("AIGATE_RESOURCE_NOT_READY", kind="CONFIGURATION")
            if command.resource.status not in {"READY", "RUNNING"}:
                raise ProviderError("AIGATE_RESOURCE_NOT_READY", kind="CONFIGURATION")
            target = self._ssh_target(instance_id)
            graph, seed_nodes = self._workflow_parts(
                command.workflow, command.job.config
            )
            spec = self._runner_spec(command, graph, seed_nodes)
            with self._open_ssh(target) as ssh:
                state = instance_runner.submit(ssh, spec)
            return self._from_runner_state(command, instance_id, target, state)

        if command.action == "refresh":
            if not instance_id:
                raise ProviderError(
                    "AIGATE_RESOURCE_NOT_READY", kind="READ_UNAVAILABLE"
                )
            target = self._ssh_target(instance_id)
            try:
                with self._open_ssh(target) as ssh:
                    state = instance_runner.status(ssh, attempt_id)
            except ProviderError as exc:
                if exc.kind != "SUBMISSION_UNKNOWN":
                    raise
                state = {"status": "SUBMISSION_UNKNOWN", "attemptId": attempt_id}
            return self._from_runner_state(command, instance_id, target, state)

        raise ProviderError("UNSUPPORTED_PROVIDER_ACTION", kind="CONFIGURATION")

    def download(self, output: OutputRef, destination: Path) -> None:
        if output.kind != "sftp":
            raise ProviderError("AIGATE_OUTPUT_KIND_UNSUPPORTED", kind="OUTPUT_INVALID")
        remote_path = output.value
        target = self._targets_by_output.get(remote_path)
        if target is None and remote_path.startswith("sftp://"):
            parsed = urlsplit(remote_path)
            instance_id = parsed.username or ""
            remote_path = unquote(parsed.path)
            if instance_id:
                target = self._ssh_target(instance_id)
        if target is None:
            target = self._last_target
        if target is None:
            raise ProviderError("AIGATE_DOWNLOAD_TARGET_UNKNOWN", kind="CONFIGURATION")
        with self._open_ssh(target) as ssh:
            ssh.download(remote_path, destination)
        expected_sha = self._sha_by_output.get(output.value)
        if expected_sha:
            with destination.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != expected_sha:
                destination.unlink(missing_ok=True)
                raise ProviderError(
                    "AIGATE_OUTPUT_SHA256_MISMATCH", kind="OUTPUT_INVALID"
                )


AIGateClient = AigateClient
AIGateAdapter = AigateAdapter

__all__ = [
    "DEFAULT_BASE_URL",
    "SAFE_SKU_FIELDS",
    "AIGateAdapter",
    "AIGateClient",
    "AigateAdapter",
    "AigateClient",
    "SshResult",
    "SshSession",
    "SshTarget",
    "extract_ssh_target",
    "open_paramiko_session",
    "redact_secrets",
]
