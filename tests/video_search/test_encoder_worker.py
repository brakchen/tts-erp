from __future__ import annotations

import importlib


class _Adapter:
    def __init__(self):
        self.model = object()
        self.loads = 0
        self.prepared = []
        self.inferred = []

    def load(self):
        self.loads += 1
        return self.model

    def prepare_bytes(self, data):
        self.prepared.append(data)
        return ("video", data)

    def infer(self, model, items):
        self.inferred.append((model, items))
        return [[1.0, *([0.0] * 767)] for _ in items]


def test_media_encoder_handles_video_and_image_with_one_warm_model(monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.video_search.encoder_worker")
    adapter = _Adapter()
    encoder = module.MediaEncoder(adapter)
    monkeypatch.setattr(module, "prepare_image", lambda data: ("image", data))

    video = encoder.encode(b"TEST video", "video")
    image = encoder.encode(b"TEST image", "image")

    assert video == [1.0, *([0.0] * 767)]
    assert image == video
    assert adapter.loads == 1
    assert adapter.prepared == [b"TEST video"]
    assert adapter.inferred == [
        (adapter.model, [("video", b"TEST video")]),
        (adapter.model, [("image", b"TEST image")]),
    ]


def test_worker_logging_does_not_require_console_stderr() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.encoder_worker")

    assert module.EncoderHandler.log_message(object(), "request %s", "TEST") is None


def test_media_encoder_rejects_an_invalid_adapter_vector() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.encoder_worker")
    adapter = _Adapter()
    adapter.infer = lambda model, items: [[0.0] * 768]
    encoder = module.MediaEncoder(adapter)

    try:
        encoder.encode(b"TEST video", "video")
    except ValueError as exc:
        assert str(exc) == "invalid encoder vector"
    else:
        raise AssertionError("a zero vector must not be returned to pgvector")
