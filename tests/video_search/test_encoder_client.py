from __future__ import annotations

import importlib

import httpx
import pytest


def test_encoder_client_posts_bounded_media_and_validates_vector(monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.video_search.encoder_client")
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, json={"embedding": [1.0, *([0.0] * 767)]})

    monkeypatch.setattr(module.httpx, "post", post)
    monkeypatch.setenv("TTS_ERP_VIDEO_ENCODER_URL", "http://127.0.0.1:9765/encode")

    result = module.encode_media(b"TEST video", "video")

    assert result == [1.0, *([0.0] * 767)]
    assert calls == [(
        "http://127.0.0.1:9765/encode",
        {
            "content": b"TEST video",
            "headers": {"X-Media-Kind": "video", "Content-Type": "application/octet-stream"},
            "timeout": 120.0,
        },
    )]


def test_encoder_client_separates_bad_media_from_unavailable_service(monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.video_search.encoder_client")
    monkeypatch.setattr(module.httpx, "post", lambda *args, **kwargs: httpx.Response(422, json={"detail": "bad media"}))
    with pytest.raises(module.MediaEncodingError):
        module.encode_media(b"BAD", "video")

    monkeypatch.setattr(module.httpx, "post", lambda *args, **kwargs: httpx.Response(503, json={"detail": "offline"}))
    with pytest.raises(module.EncoderUnavailableError):
        module.encode_media(b"TEST", "video")

    monkeypatch.setattr(module.httpx, "post", lambda *args, **kwargs: httpx.Response(413, json={"detail": "too large"}))
    with pytest.raises(module.UploadTooLargeError):
        module.encode_media(b"TEST", "video")

    monkeypatch.setattr(module.httpx, "post", lambda *args, **kwargs: httpx.Response(429, json={"detail": "busy"}))
    with pytest.raises(module.EncoderBusyError):
        module.encode_media(b"TEST", "video")

    monkeypatch.setattr(module.httpx, "post", lambda *args, **kwargs: httpx.Response(200, json={"embedding": [1.0]}))
    with pytest.raises(module.MediaEncodingError):
        module.encode_media(b"TEST", "video")
