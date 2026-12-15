"""Local phone runner: one execution session per device.

Desktop automation never runs inside a model turn. The runner owns the
claim -> execute -> finish loop for the phones attached to this host, with one
execution session per phone so several phones publish concurrently. Session
tokens live in the journal, so a restarted runner resumes the same work instead
of registering a second identity. A model session only starts it and reads the
status files.

Nothing here decides eligibility: the server hands out work, and the runner
reports what actually happened on the phone.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from logging import getLogger
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from .adapters import execute as execute_action
from .execution_client import (
    DurableJournal,
    ExecutionClient,
    ExecutionError,
    input_hash,
)
from .manifest import Source, build_store_plan

logger = getLogger(__name__)

PHONE_OPERATIONS = [
    "publish_device", "precheck_device", "publish_one", "verify_submission",
    "closeout_device", "verify_human_resolution",
]
NO_MATERIAL_CODES = {"EMPTY_VIDEO_SOURCE"}
MAX_RECONCILE_ATTEMPTS = 3
RECONCILE_FACTS = {"executorStopped": True, "noInFlight": True, "controlReturned": True}


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise TypeError("CONFIG_MUST_BE_OBJECT")
    return value


def device_scopes(planner: dict[str, Any], runner: dict[str, Any], *, only: list[str] | None = None) -> list[dict[str, Any]]:
    """Split one node's declared scope into one session scope per phone.

    The planner carries the authoritative account -> device mapping; the runner
    configuration only declares the printable superset. Every derived scope must
    be a subset of it, so a misconfigured node fails before it registers.
    """
    devices: dict[str, set[int]] = {}
    for store in planner.get("stores", []):
        shop = store["shopPk"]
        for account in store.get("accounts", []):
            if account.get("enabled", True) is False:
                continue
            devices.setdefault(account["deviceSerial"], set()).add(shop)
    if not devices:
        raise ValueError("EMPTY_DEVICE_SCOPE")
    if only:
        unknown = sorted(set(only) - set(devices))
        if unknown:
            raise ValueError("UNKNOWN_DEVICE:" + ",".join(unknown))
        serials = list(dict.fromkeys(only))
    else:
        serials = sorted(devices)
    granted = set(runner.get("resources", []))
    granted_shops = set(runner.get("shopPks", []))
    if not set(PHONE_OPERATIONS) <= set(runner.get("operations", [])):
        raise ValueError("RUNNER_OPERATIONS_MISSING")
    instance = str(runner.get("clientInstance") or "daily-node")
    scopes = []
    for serial in serials:
        resources = [f"device:{serial}"]
        missing = sorted(set(resources) - granted)
        if missing:
            raise ValueError("RUNNER_RESOURCES_MISSING")
        if not devices[serial] <= granted_shops:
            raise ValueError("RUNNER_SHOPS_MISSING")
        scopes.append({
            "serial": serial,
            "clientInstance": f"{instance}/{serial}",
            "resources": resources,
            "operations": list(PHONE_OPERATIONS),
            "shopPks": sorted(devices[serial]),
        })
    return scopes


class DeviceStatus:
    """Small atomic status file per phone; the model session reads these."""

    def __init__(self, directory: Path, serial: str) -> None:
        self.directory = Path(directory)
        self.path = self.directory / f"{serial}.json"
        self._lock = threading.Lock()
        self.values: dict[str, Any] = {
            "serial": serial, "state": "starting", "done": 0, "blocked": 0,
            "lastError": None, "reason": None, "blockedWork": [],
        }

    def update(self, **fields: Any) -> None:
        with self._lock:
            self.values.update(fields)
            self.values["updatedAt"] = datetime.now(UTC).isoformat()
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(self.values, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, self.path)


class _DeviceLock:
    """Non-blocking host-local mutex for one phone's runner.

    The action adapter locks ``device:<serial>`` only while an action runs; the
    runner needs a different key so it can hold the phone for its whole life.
    This lock never reads the file: on Windows a byte-range lock held by another
    handle makes reads fail, which would surface as a permission error instead
    of a clean "already running".
    """

    def __init__(self, directory: Path, serial: str) -> None:
        self.path = Path(directory) / f"{input_hash('runner:device:' + serial)}.lock"
        self._stream: Any = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            return False
        self._stream = stream
        return True

    def release(self) -> None:
        if self._stream is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._stream.seek(0)
                msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
        finally:
            self._stream.close()
            self._stream = None


class DeviceRunner:
    def __init__(self, *, scope: dict[str, Any], client: Any, journal: DurableJournal,
                 adapter: dict[str, Any], status: DeviceStatus, lock_directory: Path,
                 planner: dict[str, Any] | None = None,
                 execute_fn: Callable[..., dict[str, Any]] = execute_action) -> None:
        self.scope = scope
        self.serial = scope["serial"]
        self.planner = planner or {"stores": []}
        self.client = client
        self.journal = journal
        self.adapter = adapter
        self.status = status
        self.lock = _DeviceLock(Path(lock_directory), self.serial)
        self.execute_fn = execute_fn
        self.session_id: str | None = None
        self.done = 0
        self.blocked = 0
        self._last_heal = 0.0

    # -- session ---------------------------------------------------------
    def _register(self, *, fresh: bool = False) -> str:
        key = f"register:{self.scope['clientInstance']}"
        if fresh:
            key = f"{key}:{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}"
        result = self.client.register(
            request_key=key, clientInstance=self.scope["clientInstance"], protocolVersion=self.scope.get("protocolVersion", "1"),
            resources=self.scope["resources"], operations=self.scope["operations"],
            shopPks=self.scope["shopPks"],
        )
        self.session_id = str(result["executionSessionId"])
        return self.session_id

    def _request(self, call: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        assert self.session_id is not None
        try:
            return call(self.session_id)
        except ExecutionError as error:
            if error.code not in {"EXECUTOR_GRANT_REVOKED", "EXECUTOR_SCOPE_CHANGED"}:
                raise
            # The operator changed the grant; the old session can never be used
            # again, so register once with a fresh key.
            self._register(fresh=True)
            return call(self.session_id)

    # -- recovery --------------------------------------------------------
    def _journal_state(self) -> tuple[list[tuple[str, dict]], dict[str, dict], dict[str, int]]:
        with self.journal.transaction() as data:
            actions = [(key, dict(value)) for key, value in data.get("actions", {}).items()]
            requests = dict(data.get("requests", {}))
            attempts = dict(data.get("reconcileAttempts", {}))
        return actions, requests, attempts

    def recover(self) -> int:
        """Settle actions a previous process left behind.

        A restarted runner proves ``executorStopped`` because it is a new
        process; unknown writes are never repeated, only handed to verification.
        """
        actions, requests, attempts = self._journal_state()
        handled = 0
        for action_id, record in actions:
            action = record.get("action") or {}
            owner = action.get("deviceSerial") or (action.get("input") or {}).get("deviceSerial")
            if owner and owner != self.serial:
                # One journal holds every phone's actions on this host. Only
                # this phone's own leftovers may be settled here; finishing
                # another phone's leased action would end work still running.
                continue
            generation = action.get("ownerGeneration")
            session_id = record.get("sessionId")
            finish = requests.get(f"{action_id}:{generation}:finish", {})
            if not session_id or "response" in finish:
                continue
            if record.get("settledGeneration") == generation:
                # Already observed as terminal on an earlier start; do not spend
                # a request on every historical action for the life of the journal.
                continue
            try:
                state = self.client.recover(action_id, session_id)
            except Exception as error:  # noqa: BLE001 - a dead action must not stop the phone
                self.status.update(lastError=f"recover:{type(error).__name__}")
                continue
            current = state.get("action") or {}
            status = current.get("status")
            if status in {"settled", "cancelled"}:
                with self.journal.transaction() as data:
                    data["actions"].setdefault(action_id, {})["settledGeneration"] = generation
            elif status == "orphaned":
                if (action.get("input") or {}).get("executionMode") == "inventory_v2":
                    # Restart alone cannot prove physical idleness or handback.
                    self.status.update(lastError="ORIGINAL_DEVICE_PROOF_REQUIRED")
                    continue
                if attempts.get(action_id, 0) >= MAX_RECONCILE_ATTEMPTS:
                    continue
                if self._reconcile(action_id, current, attempts.get(action_id, 0)):
                    handled += 1
            elif status == "leased" and self._finish_unknown(session_id, current, "EXECUTOR_RESTARTED"):
                handled += 1
        return handled

    def _reconcile(self, action_id: str, action: dict[str, Any], attempt: int) -> bool:
        facts = {**RECONCILE_FACTS, "reasonCode": "RUNNER_RESTARTED"}
        reference = self.journal.save_evidence({
            "actionId": action_id, "ownerGeneration": action.get("ownerGeneration"),
            "kind": "runner.reconcile", "facts": facts,
        })
        try:
            self.client.reconcile(action_id, facts=facts, evidence_refs=[reference],
                                  request_key=f"reconcile:{action_id}:{attempt + 1}")
        except ExecutionError as error:
            self.status.update(lastError=f"reconcile:{error.code}")
            return False
        with self.journal.transaction() as data:
            data.setdefault("reconcileAttempts", {})[action_id] = attempt + 1
        return True

    def _finish_unknown(self, session_id: str, action: dict[str, Any], reason: str) -> bool:
        try:
            context = self.client.context(session_id, action)
            context.finish("unknown", reason_code=reason, facts={"reasonCode": reason})
        except ExecutionError as error:
            self.status.update(lastError=f"finish-unknown:{error.code}")
            return False
        return True

    # -- execution -------------------------------------------------------
    def _execute_action(self, action: dict[str, Any]) -> dict[str, Any]:
        """Run one phone action and report its outcome; never retries a write."""
        operation = action.get("operation")
        self.status.update(state="executing", operation=operation, actionId=action.get("actionId"))
        context = self.client.context(self.session_id, action)
        try:
            with context:
                try:
                    observed = self.execute_fn(context, self.adapter, dry_run=False)
                except Exception as error:  # noqa: BLE001 - report, never retry a write
                    code = error.code if isinstance(error, ExecutionError) else "ADAPTER_EXECUTION_UNKNOWN"
                    facts: dict[str, Any] = {"reasonCode": code}
                    if code == "EXECUTION_CONTROL_LOST" and context.last_heartbeat_error:
                        facts["controlLostCause"] = context.last_heartbeat_error
                    try:
                        context.event("progress", facts, event_key="execution_error")
                    except ExecutionError:
                        pass
                    result = context.finish("unknown", reason_code=code)
                    return {"outcome": "unknown", "reasonCode": code,
                            "finished": (result.get("action") or result).get("status")}
                result = context.finish(observed["outcome"], reason_code=observed.get("reasonCode"),
                                        facts=observed.get("facts", {}), evidence_refs=observed.get("evidenceRefs", []))
                return {"outcome": observed["outcome"], "reasonCode": observed.get("reasonCode"),
                        "finished": (result.get("action") or result).get("status")}
        except ExecutionError as error:
            # The server no longer accepts this action (lease lost, control
            # lost); it stays for expiry/reconcile rather than being retried.
            self.status.update(state="error", lastError=error.code)
            return {"outcome": "error", "reasonCode": error.code, "finished": None}

    def _execute(self, action: dict[str, Any]) -> None:
        if action.get("operation") == "publish_device":
            self._publish_device(action)
            return
        observed = self._execute_action(action)
        if observed["finished"] == "settled":
            self.done += 1
        elif observed["finished"] == "blocked":
            self.blocked += 1
        self.status.update(state="idle", operation=None, actionId=None,
                           done=self.done, blocked=self.blocked, lastResult=observed["finished"])

    # -- self-planned device run ------------------------------------------
    def _scan(self, action: dict[str, Any]) -> list[dict[str, Any]]:
        """Read this phone's share of today's folders; the server never sees the tree."""
        payload = action["input"]
        shop, day = int(payload["shopPk"]), str(payload["businessDate"])
        store = next((s for s in self.planner.get("stores", []) if s.get("shopPk") == shop), None)
        if store is None:
            raise ExecutionError("PLANNER_STORE_MISSING")
        devices = sorted({a["deviceSerial"] for a in store.get("accounts", []) if a.get("enabled", True)})
        if self.serial not in devices:
            raise ExecutionError("PLANNER_DEVICE_MISSING")
        sources = []
        for spec in store.get("sources", []):
            base = Path(spec["directory"])
            dated = base if re.sub(r"[-_.]", "", base.name) == day.replace("-", "") else base / day
            if not dated.is_dir():
                # A category without a folder for this day contributes nothing.
                continue
            sources.append(Source(spec["sourceId"], dated, Path(spec.get("allowedRoot") or base)))
        if not sources:
            return []
        try:
            plan = build_store_plan(shop, day, sources, devices)
        except ValueError as error:
            if str(error) in NO_MATERIAL_CODES:
                return []
            raise ExecutionError(str(error)) from error
        return [row for row in plan["videos"] if row["deviceSerial"] == self.serial]

    def _publish_device(self, action: dict[str, Any]) -> None:
        """Declare, publish and report every video this phone still owes today."""
        facts = {"scanned": 0, "published": 0, "skipped": 0, "failed": 0, "unknown": 0,
                 "reasonCode": None}
        context = self.client.context(self.session_id, action)
        try:
            with context:
                try:
                    videos = self._scan(action)
                except ExecutionError as error:
                    facts["reasonCode"] = error.code
                    context.finish("blocked", reason_code=error.code,
                                   facts={**facts, "noInFlight": True})
                    self.status.update(state="blocked", operation=None, actionId=None,
                                       done=self.done, blocked=self.blocked + 1,
                                       lastError=error.code, lastFacts=facts)
                    return
                facts["scanned"] = len(videos)
                for video in videos:
                    if (self.status.directory / "stop").exists():
                        facts["reasonCode"] = "STOPPED"
                        break
                    started = context.publication(video)
                    if started.get("status") != "action":
                        facts["skipped"] += 1
                        continue
                    observed = self._execute_action(started["action"])
                    if observed["outcome"] in {"submitted", "published_verified"}:
                        facts["published"] += 1
                    elif observed["outcome"] in {"unknown", "error"}:
                        facts["unknown"] += 1
                    else:
                        facts["failed"] += 1
                terminal = "run_completed" if videos else "nothing_to_publish"
                result = context.finish(terminal, facts=facts)
        except ExecutionError as error:
            self.status.update(state="error", lastError=error.code)
            return
        finished = (result.get("action") or result).get("status")
        if finished == "settled":
            self.done += 1
        elif finished == "blocked":
            self.blocked += 1
        self.status.update(state="idle", operation=None, actionId=None, done=self.done,
                           blocked=self.blocked, lastResult=finished, lastFacts=facts)

    # -- loop ------------------------------------------------------------
    def _quarantined(self, result: dict[str, Any]) -> bool:
        return any(
            entry.get("code") == "RESOURCE_QUARANTINED" and entry.get("deviceSerial") == self.serial
            for entry in result.get("blocked", [])
        )

    def _loop(self, *, idle_exit: float, max_runtime: float, once: bool, stop: threading.Event) -> str:
        started = time.monotonic()
        idle_since: float | None = None
        quick_retries = 0
        while not stop.is_set():
            if max_runtime and time.monotonic() - started >= max_runtime:
                return "MAX_RUNTIME"
            if (self.status.directory / "stop").exists():
                return "STOPPED"
            result = self._request(lambda session: self.client.claim(
                session, request_key=f"claim:{session}:{uuid4()}"))
            status = result.get("status")
            if status == "action":
                idle_since = None
                self._execute(result["action"])
                if once:
                    return "ONCE"
                continue
            if status == "done":
                return "DONE"
            if idle_since is None:
                idle_since = time.monotonic()
            blocked = result.get("blocked") or []
            self.status.update(state="blocked" if blocked else "idle",
                               reason=result.get("reason"), blockedWork=blocked)
            if blocked and self._quarantined(result) and self._heal_due() and self.recover():
                idle_since = None
                continue
            if idle_exit is not None and time.monotonic() - idle_since >= idle_exit:
                return "NO_WORK"
            delay = min(float(result.get("retryAfterSeconds") or 30), 300)
            if delay <= 2 and quick_retries < 2:
                # Lost a claim race: try again immediately instead of sleeping.
                quick_retries += 1
                continue
            quick_retries = 0
            stop.wait(delay)
        return "STOPPED"

    def _heal_due(self) -> bool:
        now = time.monotonic()
        if now - self._last_heal < 60:
            return False
        self._last_heal = now
        return True

    def run(self, *, idle_exit: float = 1800, max_runtime: float = 21600,
            once: bool = False, stop: threading.Event | None = None) -> dict[str, Any]:
        stop = stop or threading.Event()
        if not self.lock.acquire():
            self.status.update(state="busy", lastError="DEVICE_ALREADY_RUNNING")
            return {"serial": self.serial, "ok": False, "code": "DEVICE_ALREADY_RUNNING"}
        try:
            session_id = self._register()
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            self.client.ensure_batch(today)
            self.status.update(state="starting", sessionId=session_id, clientInstance=self.scope["clientInstance"])
            handled = self.recover()
            if handled:
                self.status.update(recoveredActions=handled)
            reason = self._loop(idle_exit=idle_exit, max_runtime=max_runtime, once=once, stop=stop)
            self.status.update(state="idle", reason=reason)
            return {"serial": self.serial, "ok": reason in {"NO_WORK", "ONCE", "DONE", "MAX_RUNTIME", "STOPPED"},
                    "reason": reason, "sessionId": session_id, "done": self.done, "blocked": self.blocked}
        except ExecutionError as error:
            self.status.update(state="error", lastError=error.code)
            return {"serial": self.serial, "ok": False, "code": error.code}
        finally:
            try:
                self.client.close()
            except Exception:
                logger.debug("runner client close failed", exc_info=True)
            self.lock.release()


def run_devices(*, planner: dict[str, Any], runner: dict[str, Any], adapter: dict[str, Any],
                journal_path: Path, status_dir: Path | None = None, devices: list[str] | None = None,
                idle_exit: float = 1800, max_runtime: float = 21600, once: bool = False,
                url: str | None = None, token: str | None = None,
                execute_fn: Callable[..., dict[str, Any]] = execute_action) -> dict[str, Any]:
    scopes = device_scopes(planner, runner, only=devices)
    url = url or os.environ.get("TTS_ERP_URL")
    token = token or os.environ.get("TTS_ERP_EXECUTOR_TOKEN")
    if not url or not token:
        raise ValueError("EXECUTOR_ENVIRONMENT_REQUIRED")
    journal = DurableJournal(Path(journal_path))
    directory = Path(status_dir) if status_dir else Path(journal_path).parent / "status"
    stop = threading.Event()
    results: dict[str, dict[str, Any]] = {}
    threads: list[threading.Thread] = []
    for scope in scopes:
        status = DeviceStatus(directory, scope["serial"])
        device = DeviceRunner(
            scope=scope, client=ExecutionClient(url, token, journal), journal=journal,
            adapter=adapter, planner=planner, status=status,
            lock_directory=Path(adapter["lockDirectory"]), execute_fn=execute_fn,
        )

        def target(scope: dict[str, Any] = scope, device: DeviceRunner = device) -> None:
            results[scope["serial"]] = device.run(idle_exit=idle_exit, max_runtime=max_runtime,
                                                  once=once, stop=stop)

        thread = threading.Thread(target=target, name=f"daily-runner-{scope['serial']}", daemon=True)
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()
    ordered = [results[scope["serial"]] for scope in scopes if scope["serial"] in results]
    return {"devices": ordered, "ok": all(item.get("ok") for item in ordered)}
