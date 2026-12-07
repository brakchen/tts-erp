"""API key 不受页面门约束（方案 §4.4-5）。

同步 worker / 插件 / 外部调用没有页面权限；若把页面门套到 API key 上，
生产同步链会直接断掉。本文件同时钉住「tier 门仍然生效」。
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterator

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from tts_erp_v2.access import (
    AccessEffect,
    AccessRequest,
    AuthMode,
    PageGateMode,
    Role,
    UserCredential,
    clear_credential_cache,
    evaluate_access,
)
from tts_erp_v2.db.models.security import ApiKey
from tts_erp_v2.middleware.rate_limit import reset_shared

pytestmark = [pytest.mark.layer_integration]

_KEYS = {
    "readonly": "TEST_page_gate_readonly_key",
    "readwrite": "TEST_page_gate_readwrite_key",
}


def _hash(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


@pytest.fixture()
def api_keys(db_engine) -> Iterator[dict[str, str]]:
    clear_credential_cache()
    with Session(db_engine) as session:
        for role, plaintext in _KEYS.items():
            session.execute(delete(ApiKey).where(ApiKey.key_hash == _hash(plaintext)))
            session.add(
                ApiKey(
                    key_hash=_hash(plaintext),
                    key_prefix=plaintext[:16],
                    name=f"TEST_page_gate_{role}",
                    role=role,
                    status="active",
                )
            )
        session.commit()
    clear_credential_cache()
    reset_shared(limit=100_000)
    yield dict(_KEYS)
    with Session(db_engine) as session:
        for plaintext in _KEYS.values():
            session.execute(delete(ApiKey).where(ApiKey.key_hash == _hash(plaintext)))
        session.commit()
    clear_credential_cache()
    reset_shared()


def _decide(method: str, path: str, key: str, query: dict[str, str] | None = None):
    return asyncio.run(
        evaluate_access(
            AccessRequest(
                method=method,
                route_path=path,
                accepts_html=False,
                client_ip="127.0.0.1",
                bearer_key=key,
                query=query or {},
            ),
            mode=AuthMode.ENFORCE,
            page_gate=PageGateMode.ENFORCE,
        )
    )


def test_readonly_key_reads_a_page_gated_endpoint(api_keys) -> None:
    decision = _decide("GET", "/v2/commerce/channel-accounts", api_keys["readonly"])
    assert decision.effect is AccessEffect.ALLOW
    assert decision.grant.auth_method == "bearer"


def test_readonly_key_still_obeys_the_tier_gate(api_keys) -> None:
    decision = _decide("GET", "/v2/users", api_keys["readonly"])
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403
    assert decision.detail == "requires readwrite"


def test_page_gate_does_not_run_for_api_keys(api_keys) -> None:
    """legacy 页面门（/v2/daily-video/*）对 API key 同样不生效，只看 tier。"""

    decision = _decide("GET", "/v2/daily-video/batches", api_keys["readonly"])
    assert decision.effect is AccessEffect.ALLOW


def test_write_endpoint_still_requires_readwrite_for_api_keys(api_keys) -> None:
    decision = _decide(
        "POST", "/v2/daily-video/executor/claim", api_keys["readonly"]
    )
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403
    assert decision.detail == "requires readwrite"


def test_sync_jobs_page_route_layering_is_unchanged(api_keys) -> None:
    """tests/api/test_frontend_remaining_pages.py:102 的 403 来自 handler 的
    Depends(_require_readwrite)，不是访问层；P1 不改变这一分层，所以该断言无需修改。"""

    decision = _decide("GET", "/v2/pages/sync-jobs", api_keys["readonly"])
    assert decision.effect is AccessEffect.ALLOW
    assert decision.required_role is Role.READONLY


def test_session_user_without_pages_is_denied_on_the_same_endpoint(monkeypatch) -> None:
    """对照组：同一端点上，会话用户受页面门约束，API key 不受。"""

    from tts_erp_v2.access import _access

    credential = UserCredential(
        user_id=1,
        username="TEST_bypass_contrast",
        display_name="TEST bypass contrast",
        role=Role.ADMIN,
        pages=frozenset(),
    )
    monkeypatch.setattr(
        _access, "authenticate_session_cookie", lambda value: credential, raising=False
    )
    decision = asyncio.run(
        evaluate_access(
            AccessRequest(
                method="GET",
                route_path="/v2/commerce/channel-accounts",
                accepts_html=False,
                client_ip="127.0.0.1",
                session_cookie="TEST_bypass_contrast_token",
                query={},
            ),
            mode=AuthMode.ENFORCE,
            page_gate=PageGateMode.ENFORCE,
        )
    )
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403
