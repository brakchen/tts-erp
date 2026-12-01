from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..execution_client import ActionContext, ExecutionError, UncertainEffect, input_hash
from .process_tree import ProcessTree

STEPS = {
    "precheck_device": {"observe"}, "publish_one": {"prepare", "submit", "observe"},
    "verify_submission": {"observe"}, "scan_link_candidates": {"read"},
    "link_one": {"read", "create_once", "verify"}, "verify_link": {"verify"},
    "audit_batch": {"read", "verify"}, "closeout_device": {"closeout"},
    "verify_human_resolution": {"human_resolution"},
}
LINK_OPERATIONS = {"scan_link_candidates", "link_one", "verify_link", "audit_batch"}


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
    if operation in LINK_OPERATIONS:
        node = Path(config["nodeExecutable"]).resolve(strict=True)
        if not node.is_file():
            raise ExecutionError("NODE_EXECUTABLE_INVALID")
        return [str(node), str(Path(__file__).with_name("link_worker.mjs"))]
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
    key = "link:global" if operation in LINK_OPERATIONS else "device:" + str(action["input"]["deviceSerial"])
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
    def send(value: dict[str, Any]) -> None:
        assert child.stdin is not None
        child.stdin.write(json.dumps(value, ensure_ascii=False) + "\n")
        child.stdin.flush()
    def receive() -> dict[str, Any]:
        while True:
            context.check()
            if time.monotonic() >= deadline:
                raise UncertainEffect("ADAPTER_TIMEOUT")
            try:
                line = messages.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                raise UncertainEffect("ADAPTER_RESULT_MISSING")
            if len(line) > 4_000_000:
                raise ExecutionError("ADAPTER_RESPONSE_TOO_LARGE")
            try:
                value = json.loads(line)
            except ValueError as exc:
                raise ExecutionError("ADAPTER_PROTOCOL_INVALID") from exc
            if not isinstance(value, dict):
                raise ExecutionError("ADAPTER_PROTOCOL_INVALID")
            return value
    try:
        send({"operation": operation, "input": context.action["input"], "config": config})
        seen: set[str] = set()
        while True:
            message = receive()
            if message.get("type") == "done":
                result = message.get("result")
                if not isinstance(result, dict) or not result.get("outcome"):
                    raise ExecutionError("ADAPTER_RESULT_INVALID")
                if child.wait(timeout=5) != 0:
                    raise UncertainEffect("ADAPTER_EXIT_RESULT_CONFLICT")
                result["facts"] = {**result.get("facts", {}), "executorStopped": True}
                return result
            if message.get("type") != "step" or message.get("stepId") not in STEPS[operation]:
                raise ExecutionError("ADAPTER_STEP_INVALID")
            step_id = message["stepId"]
            if step_id in seen:
                raise UncertainEffect("ADAPTER_REPEATED_STEP")
            seen.add(step_id)
            def perform() -> dict[str, Any]:
                send({"allow": True, "stepId": step_id})
                response = receive()
                if response.get("type") != "step_result" or response.get("stepId") != step_id:
                    raise ExecutionError("ADAPTER_STEP_RESULT_INVALID")
                result = response.get("result")
                if not isinstance(result, dict):
                    raise ExecutionError("ADAPTER_STEP_RESULT_INVALID")
                return result
            result = context.step(step_id, perform, irreversible=step_id in {"submit", "create_once"})
            if step_id == "submit" and result.get("submissionAttempted"):
                context.event("submission.observed", result, event_key="submission")
            if result.get("captchaDetected"):
                safe_before_write = not bool(seen & {"submit", "create_once"})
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
    finally:
        tree.close()
        child.stdin.close()
        child.stdout.close()
