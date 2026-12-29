from __future__ import annotations

import argparse
import json
import math
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

_VECTOR_SIZE = 768
_MAX_IMAGE_PIXELS = 40_000_000


def prepare_image(data: bytes):
    import io

    import numpy as np
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError("unsupported image")
            image = ImageOps.exif_transpose(source).convert("RGB")
        frame = np.asarray(image.resize((224, 224), Image.Resampling.BICUBIC))
    except (OSError, ValueError, IndexError, Image.DecompressionBombError) as exc:
        raise ValueError("unable to decode image") from exc
    return np.stack([frame] * 8), np.ones(8, dtype=bool)


class MediaEncoder:
    def __init__(self, adapter: Any = None, app: str = r"D:\douzy_vector\sq_v1\app"):
        self.adapter = adapter
        self.app = app
        self.model = None
        self._lock = threading.Lock()

    @property
    def model_loaded(self) -> bool:
        return self.model is not None

    def _load_adapter(self):
        if self.app not in sys.path:
            sys.path.insert(0, self.app)
        from encoder import enc_nv

        return enc_nv

    def encode(self, data: bytes, media_kind: str) -> list[float]:
        if media_kind not in {"video", "image"}:
            raise ValueError("unsupported media kind")
        with self._lock:
            if self.adapter is None:
                self.adapter = self._load_adapter()
            try:
                prepared = self.adapter.prepare_bytes(data) if media_kind == "video" else prepare_image(data)
            except (OSError, ValueError, IndexError) as exc:
                raise ValueError("unable to decode media") from exc
            if self.model is None:
                self.model = self.adapter.load()
            result = self.adapter.infer(self.model, [prepared])[0]
            vector = [float(value) for value in result]
        if (
            len(vector) != _VECTOR_SIZE
            or not all(math.isfinite(value) for value in vector)
            or abs(math.sqrt(sum(value * value for value in vector)) - 1.0) > 0.001
        ):
            raise ValueError("invalid encoder vector")
        return vector

    def close(self) -> None:
        with self._lock:
            if self.model is not None and hasattr(self.model, "close"):
                self.model.close()
            self.model = None


class EncoderServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 4

    def __init__(self, address: tuple[str, int], encoder: MediaEncoder, max_bytes: int):
        super().__init__(address, EncoderHandler)
        self.encoder = encoder
        self.max_bytes = max_bytes
        self.admission = threading.BoundedSemaphore(2)


class EncoderHandler(BaseHTTPRequestHandler):
    server: EncoderServer

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(130)

    def _reply(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path != "/healthz":
            self._reply(404, {"detail": "not found"})
            return
        self._reply(200, {"status": "ok", "modelLoaded": self.server.encoder.model_loaded})

    def do_POST(self) -> None:
        if not self.server.admission.acquire(blocking=False):
            self._reply(429, {"detail": "encoder busy"})
            return
        try:
            self._handle_post()
        finally:
            self.server.admission.release()

    def _handle_post(self) -> None:
        if self.path != "/encode":
            self._reply(404, {"detail": "not found"})
            return
        media_kind = self.headers.get("X-Media-Kind", "")
        if media_kind not in {"video", "image"}:
            self._reply(415, {"detail": "unsupported media kind"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._reply(400, {"detail": "invalid content length"})
            return
        if length <= 0:
            self._reply(422, {"detail": "empty media"})
            return
        if length > self.server.max_bytes:
            self._reply(413, {"detail": "media too large"})
            return
        data = self.rfile.read(length)
        if len(data) != length:
            self._reply(400, {"detail": "incomplete media"})
            return
        try:
            vector = self.server.encoder.encode(data, media_kind)
        except ValueError:
            self._reply(422, {"detail": "unable to decode media"})
            return
        except Exception:  # noqa: BLE001 - HTTP boundary must not expose decoder internals
            self._reply(503, {"detail": "encoder unavailable"})
            return
        self._reply(200, {"embedding": vector})


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9765)
    parser.add_argument("--app", default=r"D:\douzy_vector\sq_v1\app")
    parser.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024)
    args = parser.parse_args(argv)
    if not Path(args.app).is_dir():
        raise ValueError("encoder app directory is missing")
    encoder = MediaEncoder(app=args.app)
    server = EncoderServer((args.host, args.port), encoder, args.max_bytes)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        encoder.close()


if __name__ == "__main__":
    main()
