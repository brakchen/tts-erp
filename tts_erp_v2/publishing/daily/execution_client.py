"""Skill execution protocol. The server owns eligibility; this client records effects.

Requests and step-start markers are durable before network/external calls. A lost
response is replayed with the original request ID, never as a new business action.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from uuid import uuid4

import httpx

PREFIX = "/v2/daily-video"
OPERATIONS = frozenset({
    "publish_device", "precheck_device", "publish_one", "verify_submission",
    "closeout_device", "verify_human_resolution",
})


def input_hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class ExecutionError(RuntimeError):
    """A protocol or authorization failure, with a safe machine-readable code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class UncertainEffect(ExecutionError):
    """The original action must be reconciled; it must not be executed again."""


class DurableJournal:
    """One local append-by-replacement journal; acknowledged records are retained.

    OS locks serialize processes, and replacement prevents partial JSON. This is
    an execution receipt/outbox, never a scheduler or replacement for ERP state.
    """

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread_lock = threading.RLock()

    def save_evidence(self, receipt: dict[str, Any]) -> str:
        digest = input_hash(receipt)
        with self.transaction() as data:
            data.setdefault("evidence", {}).setdefault(digest, {
                "sha256": digest, "receipt": receipt, "recordedAt": datetime.now(UTC).isoformat(),
            })
        return f"urn:tts-daily:evidence:sha256:{digest}"

    def export_evidence(self, reference: str) -> dict[str, Any]:
        prefix = "urn:tts-daily:evidence:sha256:"
        if not reference.startswith(prefix):
            raise ExecutionError("EVIDENCE_REFERENCE_INVALID")
        with self.transaction() as data:
            record = data.get("evidence", {}).get(reference[len(prefix):])
        if not record or input_hash(record["receipt"]) != record["sha256"]:
            raise ExecutionError("EVIDENCE_UNAVAILABLE_OR_CHANGED")
        return {"reference": reference, **record}

    @contextmanager
    def transaction(self) -> Iterator[dict[str, Any]]:
        with self._thread_lock, self.path.with_suffix(".lock").open("a+b") as lock:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                if not lock.read(1):
                    lock.write(b" ")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {
                    "version": 1, "requests": {}, "steps": {}, "events": {}, "actions": {},
                }
                if data.get("version") != 1:
                    raise ExecutionError("JOURNAL_VERSION_UNSUPPORTED")
                yield data
                temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
                try:
                    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, self.path)
                    if os.name != "nt":
                        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                        try:
                            os.fsync(directory)
                        finally:
                            os.close(directory)
                finally:
                    temporary.unlink(missing_ok=True)
            finally:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_UN)


class ExecutionClient:
    def __init__(self, base_url: str, token: str, journal: DurableJournal, *,
                 transport: httpx.BaseTransport | None = None, timeout: float = 30) -> None:
        url = httpx.URL(base_url)
        if url.scheme != "https" and not (url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}):
            raise ExecutionError("HTTPS_REQUIRED")
        if url.username or url.password or url.query or url.fragment:
            raise ExecutionError("INVALID_BASE_URL")
        self.http = httpx.Client(base_url=base_url.rstrip("/") + "/", timeout=timeout,
                                 # Heartbeats beat 10s apart; the default 5s keepalive
                                 # expiry forces a fresh TLS handshake per beat. Keep
                                 # connections warm so beats reuse a proven channel.
                                 limits=httpx.Limits(keepalive_expiry=60.0),
                                 headers={"Authorization": f"Bearer {token}"},
                                 transport=transport, follow_redirects=False)
        self.journal = journal

    def close(self) -> None:
        self.http.close()

    def _post(self, suffix: str, payload: dict[str, Any], request_key: str) -> dict[str, Any]:
        """Replaying a key reuses its exact body. Network errors leave the outbox pending."""
        fingerprint = input_hash({"path": suffix, "payload": payload})
        with self.journal.transaction() as data:
            old = data["requests"].get(request_key)
            if old and old["fingerprint"] != fingerprint:
                raise ExecutionError("REQUEST_KEY_CONFLICT")
            if old and "response" in old:
                return old["response"]
            if not old:
                old = {"fingerprint": fingerprint, "path": suffix,
                       "body": {**payload, "requestId": str(uuid4())}}
                data["requests"][request_key] = old
            body = dict(old["body"])
        error: httpx.TransportError | None = None
        one_shot = suffix.endswith("authorize-step") and payload.get("stepId") == "submit" and payload.get("protocolVersion") == 2
        for attempt in range(1 if one_shot else 3):
            try:
                # Same body and requestId on every retry: the server replays keys.
                response = self.http.post(PREFIX.lstrip("/") + suffix, json=body)
                break
            except httpx.TransportError as exc:
                error = exc
                if not one_shot and attempt < 2:
                    time.sleep(1 + attempt * 2)
        else:
            raise ExecutionError("CONTROL_TRANSPORT_UNKNOWN") from error
        try:
            result = response.json()
        except ValueError as exc:
            raise ExecutionError("CONTROL_RESPONSE_INVALID") from exc
        if not response.is_success:
            detail = result.get("detail", {}) if isinstance(result, dict) else {}
            code = detail.get("code") if isinstance(detail, dict) else None
            raise ExecutionError(code if isinstance(code, str) else "CONTROL_REQUEST_REJECTED")
        if not isinstance(result, dict):
            raise ExecutionError("CONTROL_RESPONSE_INVALID")
        with self.journal.transaction() as data:
            data["requests"][request_key]["response"] = result
        return result

    def register(self, *, request_key: str, **metadata: Any) -> dict[str, Any]:
        with self.journal.transaction() as data:
            tokens = data.setdefault("sessionTokens", {})
            token = tokens.setdefault(request_key, secrets.token_urlsafe(32))
        result = self._post("/executor/sessions", {**metadata, "sessionToken": token}, request_key)
        with self.journal.transaction() as data:
            data.setdefault("sessions", {})[result["executionSessionId"]] = token
        return result

    def _session(self, session_id: str) -> dict[str, str]:
        with self.journal.transaction() as data:
            token = data.get("sessions", {}).get(session_id)
        if not token:
            raise ExecutionError("SESSION_TOKEN_UNAVAILABLE")
        return {"executionSessionId": session_id, "sessionToken": token}

    def ensure_batch(self, business_date: str) -> dict[str, Any]:
        """Announce the day before claiming; idempotent per date."""
        return self._post("/batches", {"businessDate": business_date, "selfReported": True},
                          f"ensure-batch:{business_date}")

    def claim(self, session_id: str, *, request_key: str) -> dict[str, Any]:
        result = self._post("/executor/claim", self._session(session_id), request_key)
        if result.get("status") not in {"action", "wait", "hold", "done"}:
            raise ExecutionError("CLAIM_RESPONSE_INVALID")
        if result["status"] == "action":
            action = result.get("action", {})
            if action.get("operation") not in OPERATIONS:
                raise ExecutionError("OPERATION_UNSUPPORTED")
            if not isinstance(action.get("input"), dict) or not action.get("actionId"):
                raise ExecutionError("ACTION_INPUT_INVALID")
            if action.get("inputHash") != input_hash(action["input"]):
                raise ExecutionError("ACTION_INPUT_HASH_MISMATCH")
            with self.journal.transaction() as data:
                data["actions"][action["actionId"]] = {"sessionId": session_id, "action": action}
        return result

    def context(self, session_id: str, action: dict[str, Any]) -> ActionContext:
        return ActionContext(self, session_id, action)

    def submit_proof(self, action_id: str, reference: str) -> dict[str, Any]:
        """Replay a verified journal receipt without any physical handback assertion."""
        from uuid import UUID

        from .domain import published_evidence
        from .evidence_archive import export_receipt

        action_id = str(UUID(action_id))
        proof = export_receipt(self.journal, reference)["receipt"]
        with self.journal.transaction() as data:
            action = data["actions"].get(action_id, {}).get("action") or {}
            prepare = data["steps"].get(f"{action_id}:{action.get('ownerGeneration')}:prepare", {})
        snapshot = action.get("input", {})
        if (action.get("operation") != "publish_one" or snapshot.get("executionMode") != "inventory_v2"
                or action.get("inputHash") != input_hash(snapshot)):
            raise ExecutionError("ORIGINAL_PUBLICATION_REQUIRED")
        run = prepare.get("result", {}).get("runId")
        if not run or prepare.get("status") != "finished" or run != proof.get("runId"):
            raise ExecutionError("PROOF_IDENTITY_MISMATCH")
        facts = {k: proof.get(k) for k in ("deviceSerial", "runId", "publicationMarker",
                                           "observedAccount", "platformVideoId")}
        facts.update(platformProof=proof, evidenceRunId=run, verdict="published",
                     uniqueMatch=True, evidenceRefs=[reference])
        published_evidence(facts, {**snapshot, "runId": run}, facts)
        return self._post(f"/actions/{action_id}/reconcile", {
            "evidenceOnly": True, "facts": facts, "evidenceRefs": [reference],
        }, f"platform-proof:{action_id}:{reference}")

    def reconcile(self, action_id: str, *, facts: dict[str, Any], evidence_refs: list[str], request_key: str) -> dict[str, Any]:
        """Prove a crashed executor stopped so the server can release its phone.

        Only the three positive facts plus local evidence are submitted; the
        server still decides whether an unknown write becomes a verification.
        """
        from uuid import UUID
        action_id = str(UUID(action_id))
        return self._post(f"/actions/{action_id}/reconcile", {"facts": facts, "evidenceRefs": evidence_refs}, request_key)

    def recover(self, action_id: str, session_id: str) -> dict[str, Any]:
        # UUID validation prevents caller-controlled paths.
        from uuid import UUID
        action_id = str(UUID(action_id))
        session = self._session(session_id)
        # Only replay evidence and finish receipts, never tools or old grants.
        with self.journal.transaction() as data:
            pending = [(key, value) for key, value in data["requests"].items()
                       if "response" not in value and value["path"].startswith(f"/executor/actions/{action_id}/")
                       and value["path"].rsplit("/", 1)[-1] in {"events", "finish"}
                       and value["body"].get("executionSessionId") == session_id]
        pending.sort(key=lambda item: (item[1]["path"].endswith("/finish"), item[1]["body"].get("sequence", 0)))
        for key, request in pending:
            self._post(request["path"], {k: v for k, v in request["body"].items() if k != "requestId"}, key)
        response = self.http.get(f"{PREFIX.lstrip('/')}/executor/actions/{action_id}",
            params={"executionSessionId": session_id},
            headers={"X-Daily-Session-Token": session["sessionToken"]})
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise ExecutionError("CONTROL_RESPONSE_INVALID")
        return result


class ActionContext:
    def __init__(self, client: ExecutionClient, session_id: str, action: dict[str, Any]) -> None:
        from uuid import UUID
        self.client = client
        self.action = action
        if action.get("inputHash") != input_hash(action["input"]):
            raise ExecutionError("ACTION_INPUT_HASH_MISMATCH")
        self.session_id = session_id
        self.action_id = str(UUID(action["actionId"]))
        self.scope = f"{self.action_id}:{action['ownerGeneration']}"
        self.owner = {**client._session(session_id), "ownerGeneration": action["ownerGeneration"]}
        self.control_version = action["controlVersion"]
        self.inventory = action["input"].get("executionMode") == "inventory_v2"
        if self.inventory:
            self.owner.update(protocolVersion=2, inputHash=action["inputHash"], controlVersion=self.control_version)
        self.submit_deadline = 0.0
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        self._interval = max(0.05, min(float(action.get("heartbeatSeconds", 5)), 10))
        self.last_heartbeat_error: str | None = None

    def _post(self, operation: str, fields: dict[str, Any], key: str) -> dict[str, Any]:
        return self.client._post(f"/executor/actions/{self.action_id}/{operation}",
                                 {**self.owner, **fields}, f"{self.scope}:{key}")

    def check(self) -> None:
        if self.lost.is_set():
            raise ExecutionError("EXECUTION_CONTROL_LOST")

    def heartbeat(self) -> dict[str, Any]:
        result = self._post("heartbeat", {}, f"heartbeat:{uuid4()}")
        if result.get("controlVersion", self.control_version) != self.control_version:
            self.lost.set()
        if result.get("stopRequested") or result.get("status") in {"hold", "paused", "lost"}:
            self.lost.set()
        self.check()
        return result

    def __enter__(self) -> Self:
        self.heartbeat()
        last_ok = time.monotonic()
        # Tolerate short transport outages: the server lease outlives several
        # missed pulses, so only a sustained outage endangers ownership.
        tolerance = 3 * self._interval

        def pulse() -> None:
            nonlocal last_ok
            while not self._stop.wait(self._interval):
                try:
                    self.heartbeat()
                except Exception as exc:  # noqa: BLE001
                    detail = f"{type(exc).__name__}: {exc}"
                    if exc.__cause__ is not None:
                        detail += f" <- {type(exc.__cause__).__name__}: {exc.__cause__}"
                    self.last_heartbeat_error = detail[:200]
                    if time.monotonic() - last_ok >= tolerance:
                        self.lost.set()
                        return
                else:
                    last_ok = time.monotonic()

        self._heartbeat_thread = threading.Thread(target=pulse, name="daily-execution-heartbeat", daemon=True)
        self._heartbeat_thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._stop.set()
        if self._heartbeat_thread:
            self._heartbeat_thread.join(timeout=self.client.http.timeout.read or 30)

    def event(self, kind: str, facts: dict[str, Any], *, event_key: str,
              evidence_refs: list[str] | None = None) -> dict[str, Any]:
        evidence_refs = evidence_refs or [self.evidence(kind, facts)]
        key = f"{self.scope}:{event_key}"
        fingerprint = input_hash({"kind": kind, "facts": facts, "evidenceRefs": evidence_refs or []})
        with self.client.journal.transaction() as data:
            record = data["events"].get(key)
            if record and record["fingerprint"] != fingerprint:
                raise ExecutionError("EVENT_KEY_CONFLICT")
            if not record:
                sequence = 1 + max(int(self.action.get("lastSequence", 0)), max(
                    (r["body"]["sequence"] for r in data["events"].values()
                     if r["actionId"] == self.action_id), default=0))
                record = {"actionId": self.action_id, "fingerprint": fingerprint, "body": {
                    "eventId": str(uuid4()), "sequence": sequence, "kind": kind,
                    "facts": facts, "evidenceRefs": evidence_refs or [],
                }}
                data["events"][key] = record
            body = record["body"]
        return self._post("events", body, f"event:{event_key}")

    def publication(self, video: dict[str, Any]) -> dict[str, Any]:
        """Declare one video before upload; the server answers with an action or a skip."""
        result = self._post("publication", {"video": video}, f"publication:{video['sha256']}")
        registered = result.get("action")
        if isinstance(registered, dict) and registered.get("actionId"):
            # A restarted runner must be able to settle an interrupted upload.
            with self.client.journal.transaction() as data:
                data["actions"][registered["actionId"]] = {"sessionId": self.session_id,
                                                           "action": registered}
        return result

    def evidence(self, kind: str, facts: dict[str, Any]) -> str:
        return self.client.journal.save_evidence({"actionId": self.action_id,
            "ownerGeneration": self.owner["ownerGeneration"], "inputHash": self.action["inputHash"],
            "kind": kind, "facts": facts})

    def step(self, step_id: str, operation: Callable[[], Any], *, irreversible: bool = False) -> Any:
        self.check()
        key = f"{self.scope}:{step_id}"
        with self.client.journal.transaction() as data:
            state = data["steps"].get(key)
            if state and state["status"] in {"started", "unknown"}:
                raise UncertainEffect("STEP_RECONCILIATION_REQUIRED")
        if state and state["status"] == "finished":
            self.event("observation", {"stepId": step_id, "result": state["result"]},
                       event_key=f"step:{step_id}")
            return state["result"]
        guarded = self.inventory and step_id == "submit"
        if guarded:
            with self.client.journal.transaction() as data:
                if key in data["steps"]:
                    raise UncertainEffect("STEP_RECONCILIATION_REQUIRED")
                data["steps"][key] = {"status": "unknown", "irreversible": True}
        sent = time.monotonic()
        grant = self._post("authorize-step", {"stepId": step_id,
            "inputHash": self.action.get("inputHash") or input_hash(self.action["input"]),
            "controlVersion": self.control_version}, f"authorize:{step_id}")
        if grant.get("granted") is not True:
            raise ExecutionError("STEP_NOT_AUTHORIZED")
        if grant.get("ownerGeneration") != self.owner["ownerGeneration"] or grant.get("controlVersion") != self.control_version:
            raise ExecutionError("STEP_GRANT_SCOPE_MISMATCH")
        expires = datetime.fromisoformat(grant["expiresAt"])
        if guarded:
            duration = (expires - datetime.fromisoformat(grant["serverNow"])).total_seconds()
            self.submit_deadline = sent + min(5, duration) - 0.25
            if self.submit_deadline <= time.monotonic():
                raise ExecutionError("STEP_GRANT_EXPIRED")
        if expires.tzinfo is None or expires <= datetime.now(UTC):
            raise ExecutionError("STEP_GRANT_EXPIRED")
        self.check()
        with self.client.journal.transaction() as data:
            previous = data["steps"].get(key)
            if previous and not guarded:
                if previous["status"] == "finished":
                    return previous["result"]
                raise UncertainEffect("STEP_RECONCILIATION_REQUIRED")
            data["steps"][key] = {"status": "started", "irreversible": irreversible,
                                    "grantId": grant.get("grantId"), "startedAt": datetime.now(UTC).isoformat()}
        try:
            self.check()
            if guarded:
                self.heartbeat()
            if expires <= datetime.now(UTC) or (guarded and time.monotonic() >= self.submit_deadline):
                raise ExecutionError("STEP_GRANT_EXPIRED")
            result = operation()
            if guarded:
                result = {**result, "grantId": grant["grantId"]}
        except BaseException:
            with self.client.journal.transaction() as data:
                data["steps"][key]["status"] = "unknown"
            raise
        with self.client.journal.transaction() as data:
            data["steps"][key].update(status="finished", result=result)
        # Record returned facts even if a concurrent heartbeat lost ownership;
        # the server decides whether they are authoritative or late evidence.
        self.event("observation", {"stepId": step_id, "result": result}, event_key=f"step:{step_id}")
        self.check()
        return result

    def finish(self, outcome: str, *, reason_code: str | None = None,
               facts: dict[str, Any] | None = None, evidence_refs: list[str] | None = None) -> dict[str, Any]:
        if self.inventory and facts and facts.get("platformProof") and facts.get("verdict") == "published":
            from .domain import DailyError, published_evidence
            try:
                published_evidence(facts, self.action["input"], {"evidenceRefs": evidence_refs})
            except DailyError:
                outcome = "unknown"
                facts = {**facts, "verdict": "inconclusive", "reasonCode": "INVALID_PUBLICATION_EVIDENCE"}
                evidence_refs = None
            else:
                self.client.journal.save_evidence(facts["platformProof"])
        evidence_refs = evidence_refs or [self.evidence(f"finish:{outcome}", facts or {})]
        with self.client.journal.transaction() as data:
            sequence = max(int(self.action.get("lastSequence", 0)), max(
                (r["body"]["sequence"] for r in data["events"].values()
                 if r["actionId"] == self.action_id), default=0))
        return self._post("finish", {"outcome": outcome, "reasonCode": reason_code,
                                     "lastSequence": sequence, "facts": facts or {},
                                     "evidenceRefs": evidence_refs or []}, "finish")
