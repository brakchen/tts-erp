from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..execution_client import (
    ActionContext,
    ExecutionError,
    UncertainEffect,
    input_hash,
)
from .process_tree import ProcessTree

STEPS = {
    "precheck_device": {"roster", "observe"}, "publish_one": {"ensure_account", "prepare", "submit", "observe"},
    "verify_submission": {"observe"}, "closeout_device": {"closeout"},
    "verify_human_resolution": {"human_resolution"},
}

#: Wire contract between this bridge and its private child. Bumping it refuses
#: a mismatched pair before the first checkpoint, instead of failing mid-action.
PROTOCOL_VERSION = 1


class _ChildFailure(ExecutionError):
    """The child died or broke the wire protocol; the caller classifies it."""

    def __init__(self, code: str, detail: dict[str, Any]) -> None:
        super().__init__(code)
        self.detail = detail


@contextmanager
def resource_lock(directory: Path, resource: str) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{input_hash(resource)}.lock"
    with path.open("a+b") as stream:
        stream.seek(0)
        if not stream.read(1):
            stream.write(b" ")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ExecutionError("LOCAL_RESOURCE_BUSY") from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ExecutionError("LOCAL_RESOURCE_BUSY") from exc
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _command(operation: str, config: dict[str, Any]) -> list[str]:
    if operation not in STEPS:
        raise ExecutionError("OPERATION_UNSUPPORTED")
    return [sys.executable, "-m", "tts_erp_v2.publishing.daily.adapters.phone_worker"]


def execute(context: ActionContext, config: dict[str, Any], *, dry_run: bool = True) -> dict[str, Any]:
    action = context.action
    operation = action["operation"]
    if operation not in STEPS:
        raise ExecutionError("OPERATION_UNSUPPORTED")
    if dry_run:
        return {"outcome": "blocked", "reasonCode": "DRY_RUN_NO_EXTERNAL_ACTION",
                "facts": {"operation": operation, "inputHash": input_hash(action["input"])}}
    if config.get("allowExecution") is not True:
        raise ExecutionError("LOCAL_EXECUTION_DISABLED")
    # Never accept a command, executable or source module from action input.
    key = "device:" + str(action["input"]["deviceSerial"])
    lock_root = Path(config["lockDirectory"]).resolve()
    with resource_lock(lock_root, key):
        with context.client.journal.transaction() as data:
            executions = data.setdefault("executions", {})
            old = executions.get(context.scope)
            if old:
                if old["status"] == "finished":
                    return old["result"]
                raise UncertainEffect("EXECUTION_RECONCILIATION_REQUIRED")
            executions[context.scope] = {"status": "started", "operation": operation}
        try:
            result = _run_child(context, config)
        except BaseException:
            with context.client.journal.transaction() as data:
                data["executions"][context.scope]["status"] = "unknown"
            raise
        with context.client.journal.transaction() as data:
            data["executions"][context.scope].update(status="finished", result=result)
        return result


def _crash_detail(message: dict[str, Any], granted: list[str]) -> dict[str, Any]:
    return {"stage": message.get("stage"), "errorType": message.get("errorType"),
            "error": str(message.get("error", ""))[:500], "grantedSteps": list(granted)}


def _run_child(context: ActionContext, config: dict[str, Any]) -> dict[str, Any]:
    operation = context.action["operation"]
    child = subprocess.Popen(_command(operation, config), stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        shell=False, cwd=Path(__file__).resolve().parents[4],
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    try:
        tree = ProcessTree(child)
    except BaseException:
        if child.stdin:
            child.stdin.close()
        if child.stdout:
            child.stdout.close()
        raise
    assert child.stdin is not None and child.stdout is not None
    messages: queue.Queue[str | None] = queue.Queue(maxsize=32)
    def drain() -> None:
        try:
            for line in child.stdout:
                messages.put(line)
        finally:
            messages.put(None)
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    deadline = time.monotonic() + min(float(config.get("actionTimeoutSeconds", 900)), 3600)
    # A live child heartbeats; silence past this limit means it hung rather than
    # died, and the executor must stop waiting for an action that never reports.
    silence_limit = max(15.0, float(config.get("heartbeatTimeoutSeconds", 120)))
    last_message_at = time.monotonic()
    granted: list[str] = []

    def send(value: dict[str, Any]) -> None:
        assert child.stdin is not None
        child.stdin.write(json.dumps(value, ensure_ascii=False) + "\n")
        child.stdin.flush()

    def receive() -> dict[str, Any]:
        nonlocal last_message_at
        while True:
            context.check()
            now = time.monotonic()
            if now >= deadline:
                raise _ChildFailure("ADAPTER_TIMEOUT", {"grantedSteps": list(granted)})
            if now - last_message_at > silence_limit:
                raise _ChildFailure("ADAPTER_UNRESPONSIVE",
                                    {"silenceSeconds": round(now - last_message_at, 1),
                                     "grantedSteps": list(granted)})
            try:
                line = messages.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                raise _ChildFailure("ADAPTER_RESULT_MISSING", {"grantedSteps": list(granted)})
            if len(line) > 4_000_000:
                raise _ChildFailure("ADAPTER_RESPONSE_TOO_LARGE", {})
            try:
                value = json.loads(line)
            except ValueError as exc:
                raise _ChildFailure("ADAPTER_PROTOCOL_INVALID", {"raw": line[:2000]}) from exc
            if not isinstance(value, dict):
                raise _ChildFailure("ADAPTER_PROTOCOL_INVALID", {"raw": line[:2000]})
            last_message_at = time.monotonic()
            if value.get("type") == "heartbeat":
                continue
            return value

    def report(failure: _ChildFailure) -> dict[str, Any]:
        """Classify a broken child by how far it was allowed to get.

        The child blocks on stdin for every checkpoint, so an attempt that never
        received a grant provably never touched the phone. That is reportable
        evidence, not an uncertain effect; anything past the first grant stays
        unreconcilable exactly as before.
        """
        if granted:
            context.evidence("adapter.protocol_violation",
                             {"reasonCode": failure.code, **failure.detail})
            raise UncertainEffect(failure.code)
        return {"outcome": "unknown", "reasonCode": failure.code,
                "facts": {"noInFlight": True, "grantedSteps": [], **failure.detail}}

    try:
        send({"operation": operation, "input": context.action["input"],
              "config": config, "protocolVersion": PROTOCOL_VERSION})
        hello = receive()
        # A child that dies while opening the phone still names where it died.
        if hello.get("type") == "crash":
            raise _ChildFailure("ADAPTER_CRASHED", _crash_detail(hello, granted))
        if hello.get("type") != "ready":
            raise _ChildFailure("ADAPTER_HANDSHAKE_MISSING", {"raw": hello})
        if hello.get("protocolVersion") != PROTOCOL_VERSION:
            raise _ChildFailure("ADAPTER_PROTOCOL_VERSION_MISMATCH",
                                {"childProtocolVersion": hello.get("protocolVersion")})
        seen: set[str] = set()
        while True:
            message = receive()
            if message.get("type") == "done":
                result = message.get("result")
                if not isinstance(result, dict) or not result.get("outcome"):
                    raise _ChildFailure("ADAPTER_RESULT_INVALID", {"raw": message})
                if child.wait(timeout=5) != 0:
                    raise UncertainEffect("ADAPTER_EXIT_RESULT_CONFLICT")
                result["facts"] = {**result.get("facts", {}), "executorStopped": True}
                return result
            if message.get("type") == "crash":
                raise _ChildFailure("ADAPTER_CRASHED", _crash_detail(message, granted))
            if message.get("type") != "step" or message.get("stepId") not in STEPS[operation]:
                raise _ChildFailure("ADAPTER_STEP_INVALID", {"raw": message})
            step_id = message["stepId"]
            if step_id in seen:
                raise _ChildFailure("ADAPTER_REPEATED_STEP", {"stepId": step_id})
            seen.add(step_id)
            def perform(step_id: str = step_id) -> dict[str, Any]:
                # From here on the child may act on the phone; every later
                # failure is an uncertain effect, never a safe report.
                granted.append(step_id)
                permission = {"allow": True, "stepId": step_id}
                if step_id == "submit" and context.action["input"].get("executionMode") == "inventory_v2":
                    context.check()
                    permission["deadline"] = context.submit_deadline
                send(permission)
                response = receive()
                # A child that dies inside a granted step still names where it died.
                if response.get("type") == "crash":
                    raise _ChildFailure("ADAPTER_CRASHED", _crash_detail(response, granted))
                if response.get("type") != "step_result" or response.get("stepId") != step_id:
                    raise _ChildFailure("ADAPTER_STEP_RESULT_INVALID", {"raw": response})
                result = response.get("result")
                if not isinstance(result, dict):
                    raise _ChildFailure("ADAPTER_STEP_RESULT_INVALID",
                                        {"raw": response, "reason": "STEP_RESULT_NOT_OBJECT"})
                return result
            result = context.step(step_id, perform, irreversible=step_id == "submit")
            if step_id == "submit" and result.get("submissionAttempted") and not result.get("clickReturned"):
                context.event("submission.observed", result, event_key="submission")
            if result.get("captchaDetected"):
                safe_before_write = "submit" not in seen
                if operation == "verify_submission":
                    safe_before_write = False  # Observation may follow an unknown write.
                if operation in {"verify_human_resolution", "closeout_device"}:
                    safe_before_write = safe_before_write and context.action["input"].get("noInFlight") is True
                result["noInFlight"] = safe_before_write
                context.event("captcha.detected", result, event_key="captcha")
                send({"continue": False})
                return {"outcome": "blocked" if result["noInFlight"] else "unknown",
                        "reasonCode": result.get("reasonCode") or "CAPTCHA_REQUIRES_HUMAN", "facts": result}
            else:
                send({"continue": True})
    except _ChildFailure as failure:
        return report(failure)
    finally:
        tree.close()
        child.stdin.close()
        child.stdout.close()
