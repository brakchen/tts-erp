"""Contracts for the sync worker's responsibility split and execution seam."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytestmark = [pytest.mark.domain_sync]

PACKAGE = "tts_erp_v2.sync_worker"


@pytest.mark.parametrize(
    "name", ["registry", "controls", "shops", "execution", "child_process"]
)
def test_responsibility_module_exists(name: str) -> None:
    assert importlib.util.find_spec(f"{PACKAGE}.{name}") is not None


def test_registry_import_does_not_load_scheduler_database_or_jobs() -> None:
    """A fresh interpreter proves this is not hidden by pytest's import cache."""
    assert importlib.util.find_spec(f"{PACKAGE}.registry") is not None
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import builtins\n"
                "original_import = builtins.__import__\n"
                "blocked = ('sqlalchemy', 'apscheduler', 'tts_erp_v2.db', "
                "'tts_erp_v2.jobs', 'tts_erp_v2.proxy', "
                "'tts_erp_v2.sync_worker.scheduler')\n"
                "def guarded_import(name, *args, **kwargs):\n"
                "    assert not any(name == p or name.startswith(p + '.') "
                "for p in blocked), name\n"
                "    return original_import(name, *args, **kwargs)\n"
                "builtins.__import__ = guarded_import\n"
                "from tts_erp_v2.sync_worker.registry import JOBS\n"
                "assert len(JOBS) == 17\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_scheduler_public_imports_are_identity_preserving_reexports() -> None:
    from tts_erp_v2.sync_worker import scheduler

    owners = {
        "registry": ["JOBS", "JobSpec"],
        "controls": [
            "CONTROL_DISABLED",
            "CONTROL_ENABLED",
            "SCHEDULER_CONTROL_JOB",
            "get_job_control_values",
            "is_job_enabled",
            "set_job_enabled",
        ],
        "shops": ["NON_PRODUCTION_SHOP_PREFIXES", "_enumerate_tiktok_shops"],
        "execution": ["run_scheduled_job_once"],
    }
    for module_name, names in owners.items():
        owner = importlib.import_module(f"{PACKAGE}.{module_name}")
        for name in names:
            assert getattr(scheduler, name) is getattr(owner, name)


@pytest.mark.parametrize(
    "name", ["registry", "controls", "shops", "execution", "child_process"]
)
def test_extracted_modules_do_not_depend_on_scheduler(name: str) -> None:
    spec = importlib.util.find_spec(f"{PACKAGE}.{name}")
    assert spec is not None and spec.origin is not None
    tree = ast.parse(Path(spec.origin).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module != f"{PACKAGE}.scheduler"
            if node.module == PACKAGE:
                assert all(alias.name != "scheduler" for alias in node.names)
        elif isinstance(node, ast.Import):
            assert all(alias.name != f"{PACKAGE}.scheduler" for alias in node.names)


@pytest.mark.parametrize(
    ("job_name", "shop_id", "target"),
    [
        ("tiktok.orders", None, "_run_tiktok_job"),
        ("tiktok.orders", "TEST_SHOP", "_run_tiktok_job_for_shop"),
        ("fx.sync", None, "_run_system_job"),
    ],
)
def test_execution_accepts_injected_factory_and_dispatches(
    monkeypatch: pytest.MonkeyPatch, job_name: str, shop_id: str | None, target: str
) -> None:
    execution = importlib.import_module(f"{PACKAGE}.execution")
    registry = importlib.import_module(f"{PACKAGE}.registry")
    dispatch = MagicMock()
    factory = MagicMock(name="TEST_session_factory")
    default_factory = MagicMock(side_effect=AssertionError("must use injected factory"))
    monkeypatch.setattr("tts_erp_v2.db.base.get_session_factory", default_factory)
    monkeypatch.setattr(execution, target, dispatch)

    execution.run_scheduled_job_once(job_name, session_factory=factory, shop_id=shop_id)

    if shop_id is None:
        dispatch.assert_called_once_with(registry.JOBS[job_name], factory)
    else:
        dispatch.assert_called_once_with(
            registry.JOBS[job_name], factory, shop_id=shop_id
        )
    default_factory.assert_not_called()


def test_execution_rejects_system_job_shop_scope_without_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    execution = importlib.import_module(f"{PACKAGE}.execution")
    dispatch = MagicMock()
    monkeypatch.setattr(execution, "_run_system_job", dispatch)
    with pytest.raises(ValueError, match="not shop-scoped"):
        execution.run_scheduled_job_once(
            "fx.sync", session_factory=MagicMock(), shop_id="TEST_SHOP"
        )
    dispatch.assert_not_called()


def test_execution_propagates_failure_to_cli_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    execution = importlib.import_module(f"{PACKAGE}.execution")
    from dataclasses import replace

    from tts_erp_v2.sync_worker import main

    key = "analytics.profit_forecast"
    monkeypatch.setitem(main.JOBS, key, replace(main.JOBS[key], queued=False))

    failure = RuntimeError("TEST_job_failed")
    dispatch = MagicMock(side_effect=failure)
    monkeypatch.setattr(execution, "_run_system_job", dispatch)
    monkeypatch.setattr("tts_erp_v2.db.base.get_session_factory", MagicMock())
    assert main._run_one_job("analytics.profit_forecast") == 1
    dispatch.assert_called_once()


@pytest.mark.parametrize("returncode", [0, 1, -9])
def test_child_exit_only_compensates_on_failure(
    monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    child_process = importlib.import_module(f"{PACKAGE}.child_process")
    factory = MagicMock(name="TEST_session_factory")
    compensate = MagicMock()
    spawn = MagicMock(return_value=subprocess.CompletedProcess([], returncode))
    monkeypatch.setattr(child_process.subprocess, "run", spawn)
    monkeypatch.setattr(child_process, "_close_orphaned_running_row", compensate)

    child_process._run_scheduled_job_child("tiktok.orders", factory)

    spawn.assert_called_once_with(
        [sys.executable, "-m", f"{PACKAGE}.main", "run", "tiktok.orders"],
        check=False,
    )
    if returncode:
        compensate.assert_called_once_with("tiktok.orders", returncode, factory)
    else:
        compensate.assert_not_called()
