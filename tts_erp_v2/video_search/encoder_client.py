from __future__ import annotations

import math
import os

import httpx

_VECTOR_SIZE = 768


class MediaEncodingError(ValueError):
    pass


class EncoderUnavailableError(RuntimeError):
    pass


class UploadTooLargeError(ValueError):
    pass


class EncoderBusyError(RuntimeError):
    pass


def encode_media(data: bytes, media_kind: str) -> list[float]:
    url = os.environ.get("TTS_ERP_VIDEO_ENCODER_URL", "http://127.0.0.1:9765/encode")
    try:
        response = httpx.post(
            url,
            content=data,
            headers={"X-Media-Kind": media_kind, "Content-Type": "application/octet-stream"},
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        raise EncoderUnavailableError from exc
    if response.status_code in {400, 415, 422}:
        raise MediaEncodingError
    if response.status_code == 413:
        raise UploadTooLargeError
    if response.status_code == 429:
        raise EncoderBusyError
    if response.status_code != 200:
        raise EncoderUnavailableError
    try:
        values = response.json()["embedding"]
        vector = [float(value) for value in values]
    except (KeyError, TypeError, ValueError) as exc:
        raise MediaEncodingError from exc
    if (
        len(vector) != _VECTOR_SIZE
        or not all(math.isfinite(value) for value in vector)
        or abs(math.sqrt(sum(value * value for value in vector)) - 1.0) > 0.001
    ):
        raise MediaEncodingError
    return vector
