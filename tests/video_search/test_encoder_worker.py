from __future__ import annotations

import importlib
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager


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


@contextmanager
def _running_server(module, encoder):
    server = module.EncoderServer(("127.0.0.1", 0), encoder, 1024)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/encode"
    finally:
        server.shutdown()
        server.server_close()
        encoder.close()
        thread.join(timeout=2)


def _post(url, data=b"TEST"):
    request = urllib.request.Request(
        url, data=data, headers={"X-Media-Kind": "video", "Content-Type": "application/octet-stream"}
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_worker_maps_decode_oserror_to_422(monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.video_search.encoder_worker")
    adapter = _Adapter()
    encoder = module.MediaEncoder(adapter)
    monkeypatch.setattr(module, "prepare_image", lambda data: (_ for _ in ()).throw(OSError("bad image")))
    with _running_server(module, encoder) as url:
        adapter.prepare_bytes = lambda data: (_ for _ in ()).throw(OSError("decode failed"))
        assert _post(url) == 422
        adapter.prepare_bytes = lambda data: (_ for _ in ()).throw(IndexError("no video stream"))
        assert _post(url) == 422


def test_worker_bounds_concurrent_admission() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.encoder_worker")

    class SlowAdapter(_Adapter):
        def prepare_bytes(self, data):
            time.sleep(0.4)
            return super().prepare_bytes(data)

    encoder = module.MediaEncoder(SlowAdapter())
    with _running_server(module, encoder) as url:
        with ThreadPoolExecutor(max_workers=3) as pool:
            statuses = list(pool.map(_post, [url] * 3))

    assert statuses.count(200) == 2
    assert statuses.count(429) == 1
