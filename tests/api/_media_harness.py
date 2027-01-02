"""媒体库测试共享夹具与助手：pytestmark、TEST_ 行清理、假对象存储、聚焦测试客户端与上传助手 — 由 test_media_api.py 无损拆分而来。"""


from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

# 与其他 tests/api 用例一致：归入 domain_api，否则 `scripts/test.sh api <file>`
# 的 `-m domain_api` 过滤会把本文件整体静默反选（exit 5）。
pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


#: Every row this file creates carries a TEST_ marker so the local cleanup
#: below can remove exactly what it wrote. The media library is a global
#: pool, so the marker — not a shop scope — is what bounds the deletion.
TEST_MARKER = "TEST_"


@pytest.fixture(autouse=True)
def _wipe_media_test_rows(db_engine):
    """Remove the media rows this file created, before and after each test.

    The shared ``tests/api/conftest.py`` wipe covers the tables of the lanes
    that existed when it was written; the media schema is new, so this file
    owns its own cleanup instead of widening that shared contract.
    """

    def wipe() -> None:
        with db_engine.begin() as conn:
            conn.execute(text("DELETE FROM media.media_packs WHERE name LIKE 'TEST_%'"))
            conn.execute(
                text("DELETE FROM media.media_assets WHERE filename LIKE 'TEST_%'")
            )

    wipe()
    yield
    wipe()


def _build_test_app(fake_store: MagicMock) -> FastAPI:
    """Build a minimal FastAPI app with only the media router."""
    from tts_erp_v2.api.v2 import media
    from tts_erp_v2.api.v2.media import _asset_routes, _helpers

    app = FastAPI()
    app.include_router(media.router)

    def _fake_get_store():
        return fake_store

    # 门面重导出不保 monkeypatch：_helpers 定义并调用 get_store，
    # _asset_routes 按值导入后调用，两处都要替。
    _helpers.get_store = _fake_get_store  # type: ignore[assignment]
    _asset_routes.get_store = _fake_get_store  # type: ignore[assignment]

    from tts_erp_v2.middleware.auth import AuthMiddleware

    app.add_middleware(AuthMiddleware)
    return app


@pytest.fixture()
def fake_store() -> MagicMock:
    """A MagicMock mimicking the MediaObjectStore surface the router uses."""
    store = MagicMock(name="MediaObjectStore")
    store.bucket.return_value = "tts-erp-media"
    store.default_expiry = timedelta(minutes=15)
    store.presign_put.return_value = (
        "http://127.0.0.1:9000/tts-erp-media/assets/2026-11-03/1-a.jpg"
        "?X-Amz-Signature=fake"
    )
    store.presign_get.return_value = (
        (
            "http://127.0.0.1:9000/tts-erp-media/assets/2026-11-03/1-a.jpg"
            "?X-Amz-Signature=fake"
        ),
        datetime.now(UTC) + timedelta(minutes=15),
    )
    store.stat.return_value = {
        "size": 1024,
        "content_type": "image/jpeg",
        "etag": "abc",
    }
    store.remove.return_value = None
    store.ensure_bucket.return_value = None
    return store


@pytest.fixture()
def api_client_focused(fake_store) -> Iterator[TestClient]:
    app = _build_test_app(fake_store)
    with TestClient(app) as client:
        yield client


# ---------------------------------------------------------------------------
# Cover frame extraction helpers
# ---------------------------------------------------------------------------

#: Bytes the fake cover generator writes; the prefix is a real JPEG start marker.
FAKE_COVER_JPEG = b"\xff\xd8\xff\xe0TEST cover frame"


class FakeCoverGenerator:
    """Deterministic stand-in for PyAV cover extraction.

    Mirrors the production contract: the cover object is written through the
    store, so assertions still see the object key and content type.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.fail = False
        self.width = 1080
        self.height = 1920
        self.duration_seconds: float | None = 12.5

    def __call__(self, store, *, object_key, data):
        from tts_erp_v2.media.covers import CoverResult, cover_key

        self.calls.append({"object_key": object_key, "data": data})
        if self.fail:
            return None
        key = cover_key(object_key)
        store.put_bytes(key, FAKE_COVER_JPEG, "image/jpeg")
        return CoverResult(
            object_key=key,
            width=self.width,
            height=self.height,
            duration_seconds=self.duration_seconds,
        )


@pytest.fixture()
def fake_cover_generator(monkeypatch):
    """Replace cover extraction in both patch points the router may resolve."""
    from tts_erp_v2.api.v2.media import _asset_routes, _helpers

    generator = FakeCoverGenerator()

    def _get_cover_generator():
        return generator

    # 同 get_store：门面重导出不保 monkeypatch，两处都要替。
    monkeypatch.setattr(_helpers, "get_cover_generator", _get_cover_generator)
    monkeypatch.setattr(_asset_routes, "get_cover_generator", _get_cover_generator)
    return generator


def wait_for_covers(timeout: float = 10.0) -> None:
    """Drain the background cover queue instead of sleeping a fixed time."""
    from tts_erp_v2.media.covers import wait_for_idle

    assert wait_for_idle(timeout), "TEST cover jobs did not finish in time"


# ---------------------------------------------------------------------------
# POST /v2/media/assets/{id}/confirm
# ---------------------------------------------------------------------------


def _upload_one(api_client_focused, key: str, **body) -> int:
    payload = {"filename": "TEST_a.jpg", "contentType": "image/jpeg", "sizeBytes": 1024}
    payload.update(body)
    r = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers={"Authorization": f"Bearer {key}"},
        json=payload,
    )
    assert r.status_code == 201, r.text
    return int(r.json()["asset_id"])


def _ready_video(api_client_focused, key: str) -> int:
    asset_id = _upload_one(api_client_focused, key, filename="TEST_caption.mp4", contentType="video/mp4")
    response = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm", headers={"Authorization": f"Bearer {key}"}
    )
    assert response.status_code == 200, response.text
    return asset_id


@pytest.fixture()
def production_delete_policy(monkeypatch):
    """Exercise the production policy while keeping the isolated DB binding."""
    from tts_erp_v2.api import deps

    monkeypatch.setattr(deps, "is_prod_shaped_db", lambda: True)
    monkeypatch.delenv("ALLOW_PROD_DESTRUCTIVE", raising=False)
