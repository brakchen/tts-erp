"""One fixed test-only task/storage profile, never production setup.

Uses Starlette's lifespan context and pytest's MonkeyPatch cleanup; both are
existing project dependencies/public test seams. No session, role, database
getter, scheduler registry or business fact is faked.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI
from pytest import MonkeyPatch
from starlette.applications import Starlette

from tests.support.frontend_p2_binding import (
    REFUSAL,
    current_binding,
    validate_application,
)
from tests.support.frontend_p2_live import _COLLABORATOR_PROFILE, COLLABORATORS
from tests.support.frontend_test_object_store import ControlledObjectStore


@dataclass
class Collaborators:
    """Observable in-process effects only; never a claim of real job completion."""

    store: ControlledObjectStore
    jobs: list[tuple[str, str | None]] = field(default_factory=list)


def install(app: FastAPI) -> Callable[[Starlette], AbstractAsyncContextManager[None]]:
    """Return the test root's lifecycle; mounted application hooks stay unchanged.

    FastAPI lifespans run only on the main app, not mounted sub-applications:
    https://fastapi.tiangolo.com/advanced/events/#sub-applications
    """
    if os.environ.get(COLLABORATORS) != _COLLABORATOR_PROFILE:
        raise ValueError(REFUSAL)
    _value, binding = current_binding()
    from tts_erp_v2.db.base import get_engine, get_session_factory

    validate_application(binding, get_engine(), get_session_factory())
    if getattr(app.state, "frontend_test_profile", None) is not None:
        raise ValueError(REFUSAL)

    from tts_erp_v2.api.v2 import admin
    from tts_erp_v2.sync_worker import queue

    @asynccontextmanager
    async def configured(_outer: Starlette) -> AsyncIterator[None]:
        with ControlledObjectStore() as store, MonkeyPatch.context() as patch:
            state = Collaborators(store)

            def record_job(job_name: str, *, shop_id: str | None = None) -> None:
                state.jobs.append((job_name, shop_id))

            def record_submission(factory, job_name, source, shop_id=None):
                record_job(job_name, shop_id=shop_id)
                return len(state.jobs)

            patch.setattr(queue, "submit", record_submission)
            # Patch exact collaborators, not authentication/session/DB providers.
            patch.setattr(admin, "run_scheduled_job_once", record_job)
            patch.setattr(
                app.state, "frontend_test_collaborators", state, raising=False
            )
            validate_application(binding, get_engine(), get_session_factory())
            yield

    app.state.frontend_test_profile = _COLLABORATOR_PROFILE
    return configured
