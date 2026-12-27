"""Live Miaoshou registry wiring and system-job dispatch/transaction ownership."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tts_erp_v2.sync_worker import execution
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec


def test_jobs_registry_includes_miaoshou():
    expected = {
        "miaoshou.collect_box": (
            "tts_erp_v2.jobs.miaoshou.collect_box",
            "sync_collect_box",
            1800,
        ),
        "miaoshou.move_collect": (
            "tts_erp_v2.jobs.miaoshou.move_collect",
            "sync_move_collect",
            1800,
        ),
        "miaoshou.packages": (
            "tts_erp_v2.jobs.miaoshou.packages",
            "sync_packages",
            1800,
        ),
        "miaoshou.purchase_order_links": (
            "tts_erp_v2.jobs.miaoshou.purchase_order_links",
            "sync_purchase_order_links",
            3600,
        ),
    }
    for name, (module_path, entrypoint, interval) in expected.items():
        spec = JOBS.get(name)
        assert spec is not None, f"{name} missing from JOBS"
        assert spec.module_path == module_path
        assert spec.entrypoint == entrypoint
        assert spec.interval_seconds == interval
        assert spec.is_tiktok is False
        assert spec.needs_token_registry is False


def test_token_refresh_spec_uses_registry_entrypoint():
    spec = JOBS["token.refresh"]
    assert spec.is_tiktok is False
    assert spec.entrypoint == "sync_token_refresh"
    assert spec.needs_token_registry is True


def _fake_module(monkeypatch: pytest.MonkeyPatch, fn) -> None:
    fake = MagicMock()
    fake.fake_entry = fn
    monkeypatch.setattr(execution.importlib, "import_module", lambda _path: fake)


def test_system_job_commits_on_success(monkeypatch):
    called = {"n": 0}

    def fake_entry(session, **_kwargs):
        called["n"] += 1
        return {"ok": True}

    _fake_module(monkeypatch, fake_entry)
    session = MagicMock()
    session.__enter__.return_value = session
    factory = MagicMock(return_value=session)
    spec = JobSpec(
        job_name="fx.sync",
        module_path="fake.module",
        interval_seconds=60,
        is_tiktok=False,
        entrypoint="fake_entry",
    )
    execution._run_system_job(spec, factory)
    assert called["n"] == 1
    session.commit.assert_not_called()
    session.__exit__.assert_called_once()


def test_system_job_writes_sentinel_on_exception(monkeypatch):
    def boom(_session, **_kwargs):
        raise RuntimeError("boom")

    _fake_module(monkeypatch, boom)
    session = MagicMock()
    session.__enter__.return_value = session
    factory = MagicMock(return_value=session)
    sentinel_calls = []
    monkeypatch.setattr(
        execution,
        "_record_failed_tick",
        lambda sf, spec, reason: sentinel_calls.append(reason),
    )
    spec = JobSpec(
        job_name="fx.sync",
        module_path="fake.module",
        interval_seconds=60,
        is_tiktok=False,
        entrypoint="fake_entry",
    )
    with pytest.raises(RuntimeError, match="boom"):
        execution._run_system_job(spec, factory)
    session.rollback.assert_not_called()
    session.__exit__.assert_called_once()
    assert sentinel_calls == []


def test_system_job_retries_transient_miaoshou_fail(monkeypatch):
    from tts_erp_v2.proxy.miaoshou.client import MiaoshouApiError

    calls = {"n": 0}
    sleeps: list[float] = []

    def flaky_entry(session, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise MiaoshouApiError("fail", "fail")
        return {"ok": True}

    _fake_module(monkeypatch, flaky_entry)
    monkeypatch.setattr(execution.time, "sleep", sleeps.append)
    session = MagicMock()
    session.__enter__.return_value = session
    factory = MagicMock(return_value=session)
    spec = JobSpec(
        job_name="miaoshou.packages",
        module_path="fake.module",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="fake_entry",
    )

    execution._run_system_job(spec, factory)

    assert calls["n"] == 2
    assert sleeps == [5]
    assert factory.call_count == 2


def test_system_job_does_not_retry_auth_error(monkeypatch):
    from tts_erp_v2.proxy.miaoshou.client import MiaoshouApiError

    calls = {"n": 0}

    def auth_error(_session, **_kwargs):
        calls["n"] += 1
        raise MiaoshouApiError("signInvalid", "bad sign")

    _fake_module(monkeypatch, auth_error)
    monkeypatch.setattr(execution.time, "sleep", lambda _seconds: None)
    session = MagicMock()
    session.__enter__.return_value = session
    factory = MagicMock(return_value=session)
    spec = JobSpec(
        job_name="miaoshou.packages",
        module_path="fake.module",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="fake_entry",
    )

    with pytest.raises(MiaoshouApiError, match="bad sign"):
        execution._run_system_job(spec, factory)

    assert calls["n"] == 1
    assert factory.call_count == 1


def test_system_job_passes_registry_only_for_token_refresh(monkeypatch):
    seen_kwargs = {}

    def fake_entry(session, **kwargs):
        seen_kwargs.update(kwargs)
        return {}

    _fake_module(monkeypatch, fake_entry)
    session = MagicMock()
    session.__enter__.return_value = session
    factory = MagicMock(return_value=session)
    fake_registry = MagicMock(return_value=object())
    monkeypatch.setattr(
        "tts_erp_v2.proxy.tiktok_auth.build_token_registry", fake_registry
    )
    spec = JobSpec(
        job_name="token.refresh",
        module_path="fake.module",
        interval_seconds=60,
        is_tiktok=False,
        entrypoint="fake_entry",
        needs_token_registry=True,
    )
    execution._run_system_job(spec, factory)
    assert "registry" in seen_kwargs


def test_queue_registry():
    assert {k for k, v in JOBS.items() if v.queued} == {
        "tiktok.orders",
        "tiktok.order_detail",
        "tiktok.products",
        "tiktok.logistics",
        "tiktok.after_sales",
        "tiktok.finance",
        "fx.sync",
        "analytics.shop_fee_rate",
        "spu.image_mirror",
        "buy_assistant.supplier_retention",
        "raw.cold_archive",
        "analytics.profit_forecast",
        "analytics.profit_parallel",
        "token.refresh",
        "after_sales.reason_alert",
    }
