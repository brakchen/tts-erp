"""Guard sequential wrapper dispatch, complete evidence and cancellation cleanup."""

from __future__ import annotations

import json
import os
import signal
import subprocess
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import _test_phases as phases
from scripts._run_selected_tests import Phase
from scripts._test_selection import Selection

TEMPLATE_RECEIPT = {"schemaVersion": 1, "fingerprint": "a" * 64}


def _write_receipt(env: dict[str, str], fingerprint: str = "a" * 64) -> None:
    Path(env["TTS_ERP_TEST_TEMPLATE_RECEIPT"]).write_text(json.dumps({"schemaVersion": 1, "fingerprint": fingerprint}))


def _report(phase: Phase, *, status: int = 0, node: str | None = None) -> dict:
    node = node or f"{phase.targets[0]}::test_example"
    return {
        "phase": phase.name, "required": phase.required, "status": status, "ran": 1,
        "failed": [node] if status == 1 else [], "missing": [], "nodes": [node], "collectedNodes": [node],
        "executedNodes": [node],
        "terminalOutcomes": {node: "failed" if status == 1 else "passed"}, "allowedSkips": [],
    }


@pytest.fixture
def dispatch(monkeypatch, tmp_path):
    for name in ("TTS_ERP_TEST_RUN_PROOF", "TTS_ERP_TEST_RUN_ID", "TTS_ERP_TEST_DB_NAME"):
        monkeypatch.delenv(name, raising=False)
    selected = [Phase(name, [f"tests/{name}/test_example.py"], [f"tests/{name}/test_example.py"])
                for name in ("backend", "frontend")]
    plan = Selection(frontend=True)
    monkeypatch.setattr(phases, "committed_plan", lambda *_args: ("base", "head", plan))
    monkeypatch.setattr(phases, "phase_plan", lambda *_args: selected)
    return selected, plan, tmp_path / "report.json"


def test_dispatch_uses_new_wrapper_per_phase_and_refreshes_only_first(dispatch, monkeypatch):
    selected, plan, destination = dispatch
    plan.refresh_template = True
    calls = []
    monkeypatch.setenv("TTS_ERP_TEST_PREPARED_RELEASE", "TEST_stale")
    monkeypatch.setenv("TTS_ERP_TEST_REFRESHED_SELECTION_HEAD", "TEST_stale")
    monkeypatch.setenv("TTS_ERP_TEST_TEMPLATE_RECEIPT", "TEST_stale")
    monkeypatch.setenv("TTS_ERP_TEST_EXPECTED_TEMPLATE_FINGERPRINT", "b" * 64)

    def execute(args, env, name, log, progress):
        phase = next(entry for entry in selected if entry.name == name)
        calls.append((args, env))
        assert args[:2] == ["bash", "scripts/test_isolated.sh"]
        assert "pytest" not in args and "TTS_ERP_TEST_PREPARED_RELEASE" not in env
        assert env["TTS_ERP_TEST_PROGRESS"] == str(progress)
        report = Path(args[args.index("--report") + 1])
        report.write_text(json.dumps(_report(phase, status=int(name == "backend"))))
        assert env["TTS_ERP_TEST_TEMPLATE_RECEIPT"] == str(destination.parent / f"{name}.template.json")
        _write_receipt(env)
        if name == "frontend":
            Path(env["TTS_ERP_COMPONENT_REPORT"]).write_text(json.dumps({
                "schemaVersion": 1, "complete": True, "status": "passed", "failedTests": [], "rerunCommands": [],
            }))
        return int(name == "backend")

    monkeypatch.setattr(phases, "_execute", execute)
    assert phases.run("base", "head", str(destination), ["page-assets"], "auto", refresh=True) == 1
    assert len(calls) == 2  # Ordinary assertion failure does not suppress the remaining phases.
    assert ["--refresh-template" in args for args, _ in calls] == [True, False]
    assert "TTS_ERP_TEST_REFRESHED_SELECTION_HEAD" not in calls[0][1]
    assert all(env["TTS_ERP_TEST_REFRESHED_SELECTION_HEAD"] == "head" for _, env in calls[1:])
    assert "TTS_ERP_TEST_EXPECTED_TEMPLATE_FINGERPRINT" not in calls[0][1]
    assert all(env["TTS_ERP_TEST_EXPECTED_TEMPLATE_FINGERPRINT"] == "a" * 64 for _, env in calls[1:])
    assert all(args[-2:] == ["--scenario", "page-assets"] for args, _ in calls)
    result = json.loads(destination.read_text())
    assert result["ran"] == 2 and result["missing"] == []
    assert len(result["failed"]) == 1
    assert [phase["name"] for phase in result["phases"]] == [entry.name for entry in selected]
    assert all(phase["elapsedSeconds"] >= 0 for phase in result["phases"])


@pytest.mark.parametrize("failure", ["missing", "malformed", "cleanup", "cancelled"])
def test_infrastructure_failure_retains_never_started_phase_requirements(dispatch, monkeypatch, failure):
    selected, _plan, destination = dispatch
    calls = []
    # A prior successful file must not make a failed wrapper appear complete.
    (destination.parent / "backend.json").write_text(json.dumps(_report(selected[0])))

    def execute(args, env, name, _log, _progress):
        calls.append(name)
        child = Path(args[args.index("--report") + 1])
        assert not child.exists()
        if failure == "malformed":
            child.write_text("[]")
        elif failure == "cleanup":
            child.write_text(json.dumps(_report(selected[0])))
            _write_receipt(env)
            return 70
        elif failure == "cancelled":
            raise KeyboardInterrupt
        return 2

    monkeypatch.setattr(phases, "_execute", execute)
    if failure == "cancelled":
        with pytest.raises(KeyboardInterrupt):
            phases.run("base", "head", str(destination), [], "auto")
    else:
        assert phases.run("base", "head", str(destination), [], "auto") == 2
    assert calls == ["backend"]
    result = json.loads(destination.read_text())
    assert {"phase:frontend", *selected[1].required} <= set(result["missing"])


@pytest.mark.parametrize("component", [None, {}, {"schemaVersion": 1, "status": "incomplete", "complete": False}])
def test_incomplete_component_evidence_cannot_be_green(component):
    phase = Phase("frontend", ["tests/frontend/test_components.py"], ["tests/frontend/test_components.py"])
    result = phases.aggregate([phase], {"frontend": {
        "report": _report(phase), "exitCode": 0, "componentsRequired": True, "components": component,
        "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 2
    assert result["missing"] == ["frontend:component-report"]


@pytest.mark.parametrize("outcome", ["failed", "error"])
def test_terminal_failure_cannot_be_hidden_by_success_header(outcome):
    phase = Phase("backend", ["tests/api/test_example.py"], [])
    value = _report(phase)
    [node] = value["nodes"]
    value["terminalOutcomes"][node] = outcome
    result = phases.aggregate([phase], {"backend": {
        "report": value, "exitCode": 0, "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 2
    assert result["failed"] == [node]
    assert "phase:backend:inconsistent-failures" in result["missing"]


def test_failure_list_cannot_invent_a_failure_for_a_passing_terminal():
    phase = Phase("backend", ["tests/api/test_example.py"], [])
    value = _report(phase, status=1)
    [node] = value["nodes"]
    value["terminalOutcomes"][node] = "passed"
    result = phases.aggregate([phase], {"backend": {
        "report": value, "exitCode": 1, "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 2 and "phase:backend:inconsistent-failures" in result["missing"]


@pytest.mark.parametrize("contradiction", ["undercount", "double-count", "omit-passed", "omit-node-union"])
def test_execution_count_requires_matching_call_evidence(contradiction):
    phase = Phase("backend", ["tests/api/test_example.py"], [])
    value = _report(phase)
    if contradiction == "undercount":
        value["ran"] = 0
    elif contradiction == "double-count":
        value["ran"] = 2
        value["executedNodes"] *= 2
    elif contradiction == "omit-passed":
        value.update(ran=0, executedNodes=[], nodes=[])
    else:
        value["nodes"] = []
    result = phases.aggregate([phase], {"backend": {
        "report": value, "exitCode": 0, "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 2 and "phase:backend:inconsistent-execution" in result["missing"]


def test_setup_error_and_teardown_error_keep_distinct_execution_counts():
    phase = Phase("backend", ["tests/api/test_example.py"], [])
    value = _report(phase, status=1)
    [teardown] = value["nodes"]
    setup = "tests/api/test_example.py::test_setup_error"
    value["nodes"].append(setup)
    value["failed"].append(setup)
    value["collectedNodes"].append(setup)
    value["terminalOutcomes"] = {teardown: "error", setup: "error"}
    result = phases.aggregate([phase], {"backend": {
        "report": value, "exitCode": 1, "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 1 and result["missing"] == []
    assert result["ran"] == 1 and len(result["failed"]) == 2


@pytest.mark.parametrize("other_failure", [False, True])
def test_failed_components_require_failure_of_the_component_wrapper(other_failure):
    phase = Phase("frontend", ["tests/frontend/test_components.py"], [])
    value = _report(phase)
    if other_failure:
        other = "tests/frontend/test_contract.py::test_contract"
        value.update(status=1, ran=2, failed=[other])
        for field in ("nodes", "collectedNodes", "executedNodes"):
            value[field].append(other)
        value["terminalOutcomes"][other] = "failed"
    result = phases.aggregate([phase], {"frontend": {
        "report": value, "exitCode": int(other_failure), "templateReceipt": TEMPLATE_RECEIPT,
        "componentsRequired": True, "components": {"schemaVersion": 1, "complete": True, "status": "failed"},
    }})
    assert result["status"] == 2 and "frontend:component-outcome-mismatch" in result["missing"]


def test_failed_components_with_matching_pytest_failure_remain_complete():
    phase = Phase("frontend", ["tests/frontend/test_components.py"], [])
    result = phases.aggregate([phase], {"frontend": {
        "report": _report(phase, status=1), "exitCode": 1, "templateReceipt": TEMPLATE_RECEIPT,
        "componentsRequired": True, "components": {"schemaVersion": 1, "complete": True, "status": "failed"},
    }})
    assert result["status"] == 1 and result["missing"] == []


def test_duplicate_nodes_and_no_selection_fail_closed():
    first, second = Phase("backend", ["tests/api"], []), Phase("frontend", ["tests/api"], [])
    node = "tests/api/test_assets.py::test_shared"
    result = phases.aggregate([first, second], {
        phase.name: {"report": _report(phase, node=node), "exitCode": 0, "templateReceipt": TEMPLATE_RECEIPT}
        for phase in (first, second)
    })
    assert result["status"] == 2 and result["missing"] == [f"duplicate:{node}"]
    assert phases.aggregate([], {})["missing"] == ["selection:empty"]


def test_claimed_pass_with_zero_execution_fails_closed():
    phase = Phase("backend", ["tests/api"], ["tests/api"])
    value = {**_report(phase), "nodes": [], "collectedNodes": [], "ran": 0}
    result = phases.aggregate([phase], {"backend": {
        "report": value, "exitCode": 0, "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 2 and "phase:backend:empty" in result["missing"]


@pytest.mark.parametrize("receipt", [None, {}, {"schemaVersion": 1, "fingerprint": "TEST_bad"}])
def test_first_phase_without_valid_template_receipt_stops_dispatch(dispatch, monkeypatch, receipt):
    selected, _plan, destination = dispatch
    calls = []

    def execute(args, env, name, _log, _progress):
        calls.append(name)
        Path(args[args.index("--report") + 1]).write_text(json.dumps(_report(selected[0])))
        if receipt is not None:
            Path(env["TTS_ERP_TEST_TEMPLATE_RECEIPT"]).write_text(json.dumps(receipt))
        return 0

    monkeypatch.setattr(phases, "_execute", execute)
    assert phases.run("base", "head", str(destination), [], "auto") == 2
    assert calls == ["backend"]
    result = json.loads(destination.read_text())
    assert {"phase:backend:template-receipt", "phase:frontend"} <= set(result["missing"])


def test_changed_template_receipt_stops_before_next_phase(dispatch, monkeypatch):
    selected, _plan, destination = dispatch
    calls = []

    def execute(args, env, name, _log, _progress):
        calls.append(name)
        phase = next(entry for entry in selected if entry.name == name)
        Path(args[args.index("--report") + 1]).write_text(json.dumps(_report(phase)))
        if name == "backend":
            _write_receipt(env)
        else:
            assert env["TTS_ERP_TEST_EXPECTED_TEMPLATE_FINGERPRINT"] == "a" * 64
            _write_receipt(env, "b" * 64)
        return 0

    monkeypatch.setattr(phases, "_execute", execute)
    assert phases.run("base", "head", str(destination), [], "auto") == 2
    assert calls == ["backend", "frontend"]
    result = json.loads(destination.read_text())
    assert {"phase:frontend:template-changed"} <= set(result["missing"])


def test_collected_node_without_terminal_report_is_incomplete():
    phase = Phase("backend", ["tests/api/test_example.py"], [])
    value = _report(phase)
    absent = "tests/api/test_example.py::test_unreported"
    value["collectedNodes"].append(absent)
    result = phases.aggregate([phase], {"backend": {
        "report": value, "exitCode": 0, "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 2 and f"unreported:{absent}" in result["missing"]


def test_undeclared_skip_is_rejected_even_if_child_omits_missing_field():
    phase = Phase("backend", ["tests/api/test_example.py"], [])
    value = _report(phase)
    skipped = "tests/api/test_example.py::test_missing_environment"
    value["collectedNodes"].append(skipped)
    value["terminalOutcomes"][skipped] = "skipped"
    result = phases.aggregate([phase], {"backend": {
        "report": value, "exitCode": 0, "templateReceipt": TEMPLATE_RECEIPT,
    }})
    assert result["status"] == 2 and f"skipped:{skipped}" in result["missing"]


def test_phase_heartbeat_shows_progress_without_streaming_full_logs(tmp_path, monkeypatch, capsys):
    progress, log = tmp_path / "progress.json", tmp_path / "phase.log"
    progress.write_text(json.dumps({"stage": "call", "current": "TEST_case", "completed": 2, "collected": 4}))

    class Process:
        calls = 0

        def wait(self, timeout):
            assert timeout <= 30
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired("TEST_command", timeout)
            return 0

        def poll(self):
            return 0

    @contextmanager
    def owner(*_args, **_kwargs):
        yield Process()

    monkeypatch.setattr(phases, "owned_process", owner)
    assert phases._execute(["TEST_command"], {}, "backend", log, progress) == 0
    output = capsys.readouterr().out
    assert output.count("[test-progress]") == 2
    assert "completed=2/4 current=TEST_case" in output and str(log) in output


def test_cancelled_phase_waits_for_wrapper_cleanup_before_owner_exits(tmp_path, monkeypatch):
    signals = []

    class Process:
        pid = 12345
        cleaned = False

        def wait(self, timeout):
            if not signals:
                raise KeyboardInterrupt
            assert timeout == phases.CLEANUP_GRACE_SECONDS
            self.cleaned = True
            return 130

        def poll(self):
            return 130 if self.cleaned else None

    process = Process()

    @contextmanager
    def owner(*_args, **_kwargs):
        try:
            yield process
        finally:
            assert process.cleaned

    monkeypatch.setattr(phases, "owned_process", owner)
    monkeypatch.setattr(os, "killpg", lambda pid, signum: signals.append((pid, signum)))
    with pytest.raises(KeyboardInterrupt):
        phases._execute(["TEST_command"], {}, "backend", tmp_path / "phase.log", tmp_path / "progress.json")
    assert signals == [(process.pid, signal.SIGINT)]


def test_phase_timeout_terminates_wrapper_and_reports_timeout(tmp_path, monkeypatch, capsys):
    progress, log = tmp_path / "progress.json", tmp_path / "phase.log"
    progress.write_text(json.dumps({"stage": "call"}))
    signals = []

    class Process:
        pid = 4242
        cleaned = False

        def wait(self, timeout):
            if not signals:
                raise subprocess.TimeoutExpired("TEST_command", timeout)
            assert timeout == phases.CLEANUP_GRACE_SECONDS
            self.cleaned = True
            return 143

        def poll(self):
            return 143 if self.cleaned else None

    process = Process()

    @contextmanager
    def owner(*_args, **_kwargs):
        try:
            yield process
        finally:
            assert process.cleaned

    # started, heartbeat + deadline check, one heartbeat wait, then the deadline
    # check that trips the timeout.
    ticks = iter([0.0, 10.0, 20.0, phases.PHASE_TIMEOUT_SECONDS - 10, phases.PHASE_TIMEOUT_SECONDS + 10])
    monkeypatch.setattr(phases, "owned_process", owner)
    # 假时钟必须只作用于 _test_phases 模块:替换全局 time.monotonic 会让
    # tests/support/test_runtime.py 的进度插件在同一测试期间拿到耗尽的迭代器,
    # 触发 StopIteration 并让整个 pytest 会话 INTERNALERROR。
    monkeypatch.setattr(phases, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(os, "killpg", lambda pid, signum: signals.append((pid, signum)))
    assert phases._execute(["TEST_command"], {}, "backend", log, progress) == phases.PHASE_TIMEOUT_EXIT_CODE
    assert signals == [(process.pid, signal.SIGINT)]
    assert f"exceeded {phases.PHASE_TIMEOUT_SECONDS}s" in capsys.readouterr().out


def test_phase_timeout_stops_dispatch_even_with_a_valid_report(dispatch, monkeypatch):
    selected, _plan, destination = dispatch
    calls = []

    def execute(args, env, name, _log, _progress):
        calls.append(name)
        phase = next(entry for entry in selected if entry.name == name)
        Path(args[args.index("--report") + 1]).write_text(json.dumps(_report(phase)))
        _write_receipt(env)
        return phases.PHASE_TIMEOUT_EXIT_CODE

    monkeypatch.setattr(phases, "_execute", execute)
    assert phases.run("base", "head", str(destination), [], "auto") == 2
    assert calls == ["backend"]
    result = json.loads(destination.read_text())
    assert "phase:backend:incomplete" in result["missing"]
    assert {"phase:frontend", *selected[1].required} <= set(result["missing"])


@pytest.mark.parametrize("variable", ["TTS_ERP_TEST_RUN_PROOF", "TTS_ERP_TEST_RUN_ID", "TTS_ERP_TEST_DB_NAME"])
def test_outer_refuses_inherited_run_identity(dispatch, monkeypatch, variable):
    _selected, _plan, destination = dispatch
    monkeypatch.setenv(variable, "TEST_existing")
    with pytest.raises(ValueError, match="existing isolated run|generated per-phase"):
        phases.run("base", "head", str(destination), [], "auto")


def test_external_vitest_does_not_require_nested_component_evidence(dispatch, monkeypatch):
    _selected, _plan, destination = dispatch
    monkeypatch.setenv("TTS_ERP_TEST_EXTERNAL_VITEST", "1")

    def execute(args, env, name, _log, _progress):
        phase = next(entry for entry in _selected if entry.name == name)
        Path(args[args.index("--report") + 1]).write_text(json.dumps(_report(phase)))
        _write_receipt(env)
        assert "TTS_ERP_COMPONENT_REPORT" not in env
        return 0

    monkeypatch.setattr(phases, "_execute", execute)
    assert phases.run("base", "head", str(destination), [], "auto") == 0
    result = json.loads(destination.read_text())
    assert result["missing"] == []
    assert all(not phase["componentsRequired"] for phase in result["phases"])


def test_phase_reports_slowest_case_timings(dispatch, monkeypatch, capsys):
    selected, _plan, destination = dispatch
    monkeypatch.setenv("TTS_ERP_TEST_EXTERNAL_VITEST", "1")

    def execute(args, env, name, _log, _progress):
        phase = next(entry for entry in selected if entry.name == name)
        value = _report(phase)
        value["slowest"] = [{
            "nodeid": "tests/api/test_example.py::test_slow",
            "setupSeconds": 1.25, "callSeconds": 2.5, "teardownSeconds": 0.75,
        }]
        Path(args[args.index("--report") + 1]).write_text(json.dumps(value))
        _write_receipt(env)
        return 0

    monkeypatch.setattr(phases, "_execute", execute)
    assert phases.run("base", "head", str(destination), [], "auto") == 0
    output = capsys.readouterr().out
    assert output.count("[test-slow] total=4.500s setup=1.250s call=2.500s teardown=0.750s") == 2
    assert output.count("node=tests/api/test_example.py::test_slow") == 2
