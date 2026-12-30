"""Report actual selected pytest outcomes to the parent baseline driver."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from _pytest.terminal import TerminalReporter

_collected: list[str] = []
_declared_marks: dict[str, list[str]] = {}
_allowed_skips: dict[str, dict[str, object]] = {}
_durations: dict[str, dict[str, float]] = {}
_shard_required: list[str] | None = None
_shard: tuple[int, int] = (0, 1)


def _shard_spec() -> tuple[int, int]:
    index, _, count = os.environ.get("TTS_ERP_TEST_SHARD", "").partition("/")
    try:
        return int(index), int(count)
    except ValueError:
        return 0, 1


def _shard_of(nodeid: str, count: int) -> int:
    digest = hashlib.sha256(nodeid.encode("utf-8")).hexdigest()
    return int(digest, 16) % count


def _matches(node: str, target: str) -> bool:
    return node == target or node.startswith((f"{target}::", f"{target}[", f"{target}/"))


def _phase(item: pytest.Item) -> str:
    if (item.nodeid.startswith("tests/frontend/")
            or item.get_closest_marker("requires_frontend_build")
            or item.get_closest_marker("requires_browser")
            or "frontend_build" in item.fixturenames):
        return "frontend"
    return "backend"


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> Iterator[None]:
    # Run after marker selection and directory conftests have finished. Pytest's
    # public collection hook preserves the same SAFE_MARKS policy in all phases.
    yield
    live = json.loads(os.environ["TTS_ERP_TEST_SELECTED_LIVE"])
    phase = os.environ["TTS_ERP_TEST_PHASE"]
    deselected = [
        item
        for item in items
        if _phase(item) != phase or (
            live is not None and item.get_closest_marker("requires_frontend_build")
            and not any(_matches(item.nodeid, target) for target in live)
        )
    ]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        rejected = set(deselected)
        items[:] = [item for item in items if item not in rejected]
    global _shard_required, _shard
    _shard_required = None
    _shard = _shard_spec()
    shard_index, shard_count = _shard
    if shard_count > 1 and phase == "backend":
        # 分片变量只作用于本次收集:读出即移除,避免泄漏进测试进程内的
        # 嵌套 pytest / phased-runner 调用(元测试按未分片语义断言)。
        os.environ.pop("TTS_ERP_TEST_SHARD", None)
        # CI 分片:按 nodeid 哈希把 backend 用例确定性地分给本作业。
        full = list(items)
        items[:] = [item for item in full if _shard_of(item.nodeid, shard_count) == shard_index]
        kept = {id(item) for item in items}
        dropped = [item for item in full if id(item) not in kept]
        if dropped:
            config.hook.pytest_deselected(items=dropped)
        # required 目标由拥有其匹配用例的分片各自验收;任何分片都收集不到
        # 用例的过期目标由 0 号分片报 missing,保证恰好报一次。
        required = json.loads(os.environ["TTS_ERP_TEST_SELECTION_REQUIRED"])
        _shard_required = [
            target
            for target in required
            if any(
                _shard_of(item.nodeid, shard_count) == shard_index
                for item in full
                if _matches(item.nodeid, target)
            )
            or (shard_index == 0 and not any(_matches(item.nodeid, target) for item in full))
        ]
    _collected[:] = [item.nodeid for item in items]
    _declared_marks.clear()
    _allowed_skips.clear()
    _durations.clear()
    _declared_marks.update({
        item.nodeid: sorted({mark.name for mark in item.iter_markers() if mark.name in {"skip", "skipif"}})
        for item in items
    })


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    phases = _durations.setdefault(report.nodeid, {"setup": 0.0, "call": 0.0, "teardown": 0.0})
    phases[report.when] += report.duration


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Iterator[None]:
    outcome = yield
    report = outcome.get_result()
    # Pytest's own skip-mark setup raises skip.Exception with this evidence.
    # Observe the actual decision instead of evaluating skipif expressions a
    # second time. A false skipif followed by pytest.skip() is not an allowance.
    # Pytest 9.0.2 skip-mark protocol (MIT):
    # https://github.com/pytest-dev/pytest/blob/9.0.2/src/_pytest/skipping.py
    if (report.when == "setup" and report.skipped and not hasattr(report, "wasxfail")
            and _declared_marks.get(item.nodeid) and call.excinfo is not None
            and isinstance(call.excinfo.value, pytest.skip.Exception)
            and getattr(call.excinfo.value, "_use_item_location", False)):
        _allowed_skips[item.nodeid] = {
            "nodeid": item.nodeid, "markers": _declared_marks[item.nodeid],
            "reason": str(call.excinfo.value),
        }


def pytest_terminal_summary(terminalreporter: TerminalReporter, exitstatus: int) -> None:
    stats = terminalreporter.stats
    ran = {
        report.nodeid
        for outcome in ("passed", "failed", "xfailed", "xpassed")
        for report in stats.get(outcome, ())
        if getattr(report, "when", None) == "call"
    }
    failed = {
        report.nodeid
        for outcome in ("failed", "error")
        for report in stats.get(outcome, ())
        if getattr(report, "when", None) in {"setup", "call", "teardown"}
    }
    terminal = {
        report.nodeid: outcome
        for outcome in ("passed", "xfailed", "xpassed", "skipped", "failed", "error")
        for report in stats.get(outcome, ())
        if (getattr(report, "when", None) == "call"
            or (getattr(report, "when", None) in {"setup", "teardown"}
                and outcome in {"failed", "error", "skipped", "xfailed"}))
    }
    required = json.loads(os.environ["TTS_ERP_TEST_SELECTION_REQUIRED"])
    if _shard_required is not None:
        required = list(_shard_required)
    evidence = ran | failed | {node for node, outcome in terminal.items() if outcome == "xfailed"}
    missing = [target for target in required if not any(
        _matches(node, target) for node in evidence | (set(_allowed_skips) if "::" not in target else set())
    )]
    missing.extend(f"unreported:{node}" for node in _collected if node not in terminal)
    missing.extend(f"skipped:{node}" for node, outcome in terminal.items()
                   if outcome == "skipped" and (
                       node not in _allowed_skips
                       or any("::" in target and _matches(node, target) for target in required)
                   ))
    if os.environ["TTS_ERP_TEST_SELECTION_BACKEND_ALL"] == "1" and not (ran | failed):
        missing.append("backend")
    progress = {}
    progress_path = os.environ.get("TTS_ERP_TEST_PROGRESS")
    if progress_path:
        try:
            progress = json.loads(Path(progress_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    slowest = [
        {"nodeid": node, **{f"{phase}Seconds": round(seconds, 6) for phase, seconds in phases.items()}}
        for node, phases in sorted(
            _durations.items(), key=lambda item: sum(item[1].values()), reverse=True,
        )[:20]
    ]
    Path(os.environ["TTS_ERP_TEST_SELECTION_REPORT"]).write_text(
        json.dumps({
            "status": int(exitstatus), "ran": len(ran), "failed": sorted(failed), "missing": missing,
            "phase": os.environ["TTS_ERP_TEST_PHASE"], "required": required,
            "shard": {"index": _shard[0], "count": _shard[1]},
            "nodes": sorted(ran | failed), "collectedNodes": _collected,
            "executedNodes": sorted(ran),
            "terminalOutcomes": terminal,
            "allowedSkips": [_allowed_skips[node] for node in sorted(_allowed_skips)],
            "timings": progress.get("timings", {}),
            "slowest": slowest,
        }),
        encoding="utf-8",
    )
