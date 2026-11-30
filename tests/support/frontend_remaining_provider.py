"""Session-owned real API processes; module-owned peers, accounts and facts.

Imported fixture aliases are distinct FixtureDefs, so their scope alone cannot
share a child. pytest's public Config.stash and Session finalizer own the pool:
https://docs.pytest.org/en/stable/reference/reference.html#stash
Only the maintained collaborator profile is pooled, never a DB Session/client.
"""

from __future__ import annotations

from contextlib import ExitStack

import pytest

from scripts._test_db_connections import RunBinding
from tests.support.frontend_p2_binding import REFUSAL, current_binding
from tests.support.frontend_p2_canary import _bound_json
from tests.support.frontend_p2_live import VerifiedChild, live_api_server


class RemainingApiProvider:
    """One process per prefix in this isolated pytest session, with no retries."""

    def __init__(self) -> None:
        self._stack = ExitStack()
        self._binding: RunBinding | None = None
        self._children: dict[str, VerifiedChild] = {}
        self._peers: dict[tuple[str, str], str] = {}
        self._closed = False

    def acquire(self, prefix: str, module: str) -> tuple[VerifiedChild, str]:
        try:
            if self._closed or prefix not in ("", "/tts") or not module:
                raise ValueError(REFUSAL)
            value, binding = current_binding()
            if self._binding is None:
                self._binding = binding
            if binding != self._binding:
                raise ValueError(REFUSAL)
            child = self._children.get(prefix)
            if child is None:
                child = self._stack.enter_context(live_api_server(value, collaborators=True))
                self._children[prefix] = child
            if child.binding != binding:
                raise ValueError(REFUSAL)
            child.require_live()
            # Reuse the existing no-retry HTTP receipt check: retained pid/start,
            # current run proof and the response's launch nonce must still match.
            health = _bound_json(child, "/healthz")
            if not isinstance(health, dict) or health.get("auth_mode") != "enforce":
                raise ValueError(REFUSAL)
            key = (module, prefix)
            if key not in self._peers:
                if len(self._peers) >= 253:
                    raise ValueError(REFUSAL)
                # Linux loopback /8: separate real peers preserve each module's
                # default login budget. Never spoof XFF or reset the limiter.
                self._peers[key] = f"127.0.0.{len(self._peers) + 2}"
            return child, self._peers[key]
        except BaseException:
            # A failed launch/identity must not be hidden by a later fresh child.
            self.close()
            raise

    def close(self) -> None:
        self._closed = True
        self._stack.close()


_PROVIDER = pytest.StashKey[RemainingApiProvider]()


def remaining_api_provider(request: pytest.FixtureRequest) -> RemainingApiProvider:
    provider = request.config.stash.get(_PROVIDER, None)
    if provider is None:
        provider = RemainingApiProvider()
        # Register before starting a process, including failed fixture setup.
        # Session teardown runs after module/client/fact fixture finalizers.
        request.session.addfinalizer(provider.close)
        request.config.stash[_PROVIDER] = provider
    return provider
