"""Pool lifecycle contracts; real HTTP/auth coverage stays in the six modules."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import cast

import pytest

from scripts._test_db_connections import RunBinding
from tests.support import frontend_remaining_provider as support
from tests.support.frontend_p2_binding import REFUSAL
from tests.support.frontend_p2_live import VerifiedChild

pytestmark = [pytest.mark.domain_frontend, pytest.mark.layer_unit]


@dataclass(eq=False)
class Child:
    binding: RunBinding
    live: bool = True
    receipt_valid: bool = True

    def require_live(self) -> None:
        if not self.live:
            raise ValueError(REFUSAL)


@pytest.fixture()
def launches(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(
        binding=RunBinding("a" * 64, "tts_erp_test_provider", 123, "1", "b" * 64),
        children=[], closed=[], attempts=0, fail_launch=False,
    )
    monkeypatch.setattr(support, "current_binding", lambda: ("TEST_DSN", state.binding))

    @contextmanager
    def launch(value: str, *, collaborators: bool) -> Iterator[VerifiedChild]:
        assert value == "TEST_DSN" and collaborators is True
        state.attempts += 1
        if state.fail_launch:
            raise RuntimeError("TEST_startup_failed")
        child = Child(state.binding)
        state.children.append(child)
        try:
            yield cast(VerifiedChild, child)
        finally:
            child.live = False
            state.closed.append(child)

    def receipt(child: Child, path: str) -> dict[str, str]:
        assert path == "/healthz"
        child.require_live()
        if not child.receipt_valid:
            raise ValueError(REFUSAL)
        return {"auth_mode": "enforce"}

    monkeypatch.setattr(support, "live_api_server", launch)
    monkeypatch.setattr(support, "_bound_json", receipt)
    return state


def request_for(
    config: SimpleNamespace, finalizers: list[Callable[[], None]],
) -> pytest.FixtureRequest:
    return cast(pytest.FixtureRequest, SimpleNamespace(
        config=config, session=SimpleNamespace(addfinalizer=finalizers.append),
    ))


def test_module_aliases_share_two_children_but_keep_stable_separate_peers(
    launches: SimpleNamespace,
) -> None:
    config, finalizers = SimpleNamespace(stash=pytest.Stash()), []
    first = support.remaining_api_provider(request_for(config, finalizers))
    second = support.remaining_api_provider(request_for(config, finalizers))
    assert first is second
    peers = set()
    try:
        for module in ("catalogue", "financial", "auth", "roles", "runtime", "video"):
            for prefix in ("", "/tts"):
                child, peer = first.acquire(prefix, module)
                assert second.acquire(prefix, module) == (child, peer)
                assert child is launches.children[0 if prefix == "" else 1]
                peers.add(peer)
        assert launches.attempts == 2
        assert len(peers) == 12
        assert len(finalizers) == 1
    finally:
        for finalize in finalizers:
            finalize()
    assert launches.closed == launches.children[::-1]
    with pytest.raises(ValueError, match=REFUSAL):
        first.acquire("", "after_session")
    assert launches.attempts == 2


def test_separate_pytest_configs_do_not_share_children(launches: SimpleNamespace) -> None:
    finalizers = []
    providers = [support.remaining_api_provider(request_for(
        SimpleNamespace(stash=pytest.Stash()), finalizers,
    )) for _ in range(2)]
    try:
        children = [provider.acquire("", "same_module")[0] for provider in providers]
        assert children[0] is not children[1]
        assert launches.attempts == 2
    finally:
        for finalize in finalizers:
            finalize()
    assert len(launches.closed) == 2


@pytest.mark.parametrize("failure", ["run", "dead_child", "receipt"])
def test_changed_identity_closes_all_children_without_respawning(
    launches: SimpleNamespace, failure: str,
) -> None:
    provider = support.RemainingApiProvider()
    provider.acquire("", "first")
    provider.acquire("/tts", "first")
    if failure == "run":
        launches.binding = replace(launches.binding, run_id="c" * 64)
    elif failure == "dead_child":
        launches.children[0].live = False
    else:
        launches.children[0].receipt_valid = False
    with pytest.raises(ValueError, match=REFUSAL):
        provider.acquire("", "second")
    assert launches.closed == launches.children[::-1]
    with pytest.raises(ValueError, match=REFUSAL):
        provider.acquire("/tts", "second")
    assert launches.attempts == 2


def test_second_prefix_startup_failure_closes_first_and_cannot_retry(
    launches: SimpleNamespace,
) -> None:
    provider = support.RemainingApiProvider()
    provider.acquire("", "first")
    launches.fail_launch = True
    with pytest.raises(RuntimeError, match="TEST_startup_failed"):
        provider.acquire("/tts", "first")
    assert launches.closed == launches.children
    launches.fail_launch = False
    with pytest.raises(ValueError, match=REFUSAL):
        provider.acquire("/tts", "second")
    assert launches.attempts == 2
