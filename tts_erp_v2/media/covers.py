"""Server-side cover frame extraction for uploaded video assets.

A video asset keeps one JPEG poster frame next to its source object
(``{object_key}.cover.jpg``) plus the clip's pixel size and duration. Extraction
runs off the request path: ``confirm_upload`` queues a single-worker background
job, and every failure leaves the asset ``ready`` with the cover columns unset.
"""

from __future__ import annotations

import io
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.base import get_session_factory
from tts_erp_v2.db.models.media import MediaAsset
from tts_erp_v2.media import repository
from tts_erp_v2.media.domain import AssetStatus
from tts_erp_v2.media.object_store import MediaObjectStore

logger = logging.getLogger(__name__)

#: Longest edge of a generated cover; smaller frames are kept at native size.
MAX_COVER_EDGE = 720
#: Cover jobs allowed to wait in the process-wide queue before new ones drop.
MAX_PENDING_COVERS = 8
#: FFmpeg's ``AV_TIME_BASE``: container durations are expressed in microseconds.
_AV_TIME_BASE = 1_000_000


def cover_key(object_key: str) -> str:
    """Return the cover object key stored next to one video object."""
    return f"{object_key}.cover.jpg"


@dataclass(frozen=True, slots=True)
class CoverResult:
    """Where a cover was written and what the source video looked like."""

    object_key: str
    width: int
    height: int
    duration_seconds: float | None


CoverGenerator = Callable[..., CoverResult | None]


def get_cover_generator() -> CoverGenerator:
    """Resolve the cover generator (tests override this)."""
    return generate_cover


def _scaled_size(width: int, height: int) -> tuple[int, int]:
    """Fit within MAX_COVER_EDGE on the longest edge, keeping aspect ratio."""
    longest = max(width, height)
    if longest <= MAX_COVER_EDGE:
        return width, height
    scale = MAX_COVER_EDGE / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def _container_duration_seconds(container, stream) -> float | None:
    """Read the container duration in seconds when the header carries one."""
    if container.duration is not None and container.duration > 0:
        return float(container.duration / _AV_TIME_BASE)
    if (
        stream.duration is not None
        and stream.duration > 0
        and stream.time_base is not None
    ):
        return float(stream.duration * stream.time_base)
    return None


def _first_frame(container):
    """Decode up to the first video frame that carries pixels."""
    for frame in container.decode(video=0):
        if frame.width > 0 and frame.height > 0:
            return frame
    return None


def _jpeg_pix_fmt(stream) -> str:
    """Pick the full-range 4:2:0 pixel format the ``mjpeg`` encoder expects."""
    for candidate in ("yuvj420p", "yuv420p"):
        try:
            stream.pix_fmt = candidate
        except ValueError:  # a future FFmpeg may drop the JPEG-range formats
            continue
        return candidate
    return stream.pix_fmt


def _encode_jpeg(av, frame, width: int, height: int) -> bytes:
    """Encode one frame as a standalone JPEG image via the ``mjpeg`` encoder.

    The frame is scaled and converted once, here, with area averaging; PyAV
    would otherwise reformat it to the stream's own size and pixel format
    with bilinear interpolation.
    """
    output = io.BytesIO()
    with av.open(output, mode="w", format="mjpeg") as container:
        stream = container.add_stream("mjpeg", rate=1, width=width, height=height)
        pix_fmt = _jpeg_pix_fmt(stream)
        packed = frame.reformat(
            width=width, height=height, format=pix_fmt, interpolation="AREA"
        )
        for packet in stream.encode(packed):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return output.getvalue()


def generate_cover(
    store: MediaObjectStore, *, object_key: str, data: bytes
) -> CoverResult | None:
    """Extract the first decodable video frame as a JPEG cover, or ``None``.

    PyAV is imported lazily: a missing wheel disables covers instead of
    breaking the API import graph.
    """
    try:
        import av
    except ImportError:
        logger.warning("PyAV is unavailable; media covers are disabled")
        return None
    try:
        with av.open(io.BytesIO(data)) as container:
            stream = container.streams.video[0]
            duration_seconds = _container_duration_seconds(container, stream)
            frame = _first_frame(container)
            if frame is None:
                logger.warning(
                    "media cover frame unavailable",
                    extra={"object_key": object_key},
                )
                return None
            width, height = frame.width, frame.height
            cover_width, cover_height = _scaled_size(width, height)
            jpeg_bytes = _encode_jpeg(av, frame, cover_width, cover_height)
        if not jpeg_bytes:
            logger.warning(
                "media cover encoding produced no bytes",
                extra={"object_key": object_key},
            )
            return None
        key = cover_key(object_key)
        store.put_bytes(key, jpeg_bytes, "image/jpeg")
        return CoverResult(
            object_key=key,
            width=width,
            height=height,
            duration_seconds=duration_seconds,
        )
    except Exception as error:  # noqa: BLE001 — a cover is optional metadata
        logger.warning(
            "media cover generation failed",
            extra={"object_key": object_key, "error_type": type(error).__name__},
        )
        return None


# --- Background extraction ---------------------------------------------------

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="media-cover")
_idle = threading.Condition()
_pending = 0


def extract_cover(
    asset_id: int, *, store: MediaObjectStore, generator: CoverGenerator
) -> bool:
    """Read one ready video, write its cover object and record its metadata."""
    try:
        with get_session_factory()() as session:
            asset = repository.get_asset(session, asset_id)
            if asset is None or asset.status != AssetStatus.READY.value:
                return False
            if asset.cover_object_key is not None:
                return False
            object_key = asset.object_key
        data = store.get_bytes(object_key)
        result = generator(store, object_key=object_key, data=data)
        if result is None:
            return False
        with get_session_factory()() as session:
            stored = repository.record_asset_cover(
                session,
                asset_id,
                cover_object_key=result.object_key,
                width=result.width,
                height=result.height,
                duration_seconds=result.duration_seconds,
            )
    except Exception as error:  # noqa: BLE001 — covers never downgrade an asset
        logger.warning(
            "media cover extraction failed",
            extra={"asset_id": asset_id, "error_type": type(error).__name__},
        )
        return False
    if not stored:
        # The asset was deleted or already covered while the frame was in
        # flight; the freshly written cover has no row pointing at it.
        try:
            store.remove(result.object_key)
        except Exception as error:  # noqa: BLE001 — best-effort cleanup
            logger.warning(
                "media cover cleanup failed",
                extra={
                    "asset_id": asset_id,
                    "object_key": result.object_key,
                    "error_type": type(error).__name__,
                },
            )
        return False
    return True


def _run_tracked(
    asset_id: int, store: MediaObjectStore, generator: CoverGenerator
) -> None:
    global _pending
    try:
        extract_cover(asset_id, store=store, generator=generator)
    finally:
        with _idle:
            _pending -= 1
            _idle.notify_all()


def schedule_cover_extraction(
    asset_id: int, *, store: MediaObjectStore, generator: CoverGenerator | None = None
) -> bool:
    """Queue cover extraction for one asset; never raises, never blocks."""
    global _pending
    task_generator = generator if generator is not None else get_cover_generator()
    with _idle:
        if _pending >= MAX_PENDING_COVERS:
            logger.warning(
                "media cover queue is full; dropping extraction",
                extra={"asset_id": asset_id, "pending": _pending},
            )
            return False
        _pending += 1
    try:
        _executor.submit(_run_tracked, asset_id, store, task_generator)
    except Exception as error:  # noqa: BLE001 — scheduling must not fail a request
        with _idle:
            _pending -= 1
            _idle.notify_all()
        logger.warning(
            "media cover job could not be scheduled",
            extra={"asset_id": asset_id, "error_type": type(error).__name__},
        )
        return False
    return True


def wait_for_idle(timeout: float = 5.0) -> bool:
    """Wait until queued cover jobs finish (the deterministic test seam)."""
    with _idle:
        return _idle.wait_for(lambda: _pending == 0, timeout=timeout)


# --- One-off backfill --------------------------------------------------------


def backfill_missing_covers(
    session: Session,
    store: MediaObjectStore | None,
    *,
    dry_run: bool = True,
    batch_size: int = 100,
    max_rows: int | None = None,
    report: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Cover ready videos that have no cover yet; idempotent across runs."""
    if not dry_run and store is None:
        raise ValueError("a media object store is required when writing covers")
    generator = get_cover_generator()
    summary = {"rows_pending": 0, "rows_covered": 0, "rows_failed": 0}
    processed = 0
    last_id = 0
    while max_rows is None or processed < max_rows:
        limit = (
            batch_size if max_rows is None else min(batch_size, max_rows - processed)
        )
        rows = session.scalars(
            select(MediaAsset)
            .where(
                MediaAsset.kind == "video",
                MediaAsset.status == AssetStatus.READY.value,
                MediaAsset.deleted_at.is_(None),
                MediaAsset.cover_object_key.is_(None),
                MediaAsset.id > last_id,
            )
            .order_by(MediaAsset.id)
            .limit(limit)
        ).all()
        if not rows:
            break
        for asset in rows:
            processed += 1
            last_id = asset.id
            if dry_run:
                summary["rows_pending"] += 1
                if report is not None:
                    report(
                        f"pending id={asset.id} object_key={asset.object_key} "
                        f"filename={asset.filename}"
                    )
                continue
            covered = extract_cover(asset.id, store=store, generator=generator)
            summary["rows_covered" if covered else "rows_failed"] += 1
            if report is not None:
                outcome = "covered" if covered else "failed"
                report(f"{outcome} id={asset.id} object_key={asset.object_key}")
        if len(rows) < limit:
            break
    return summary


__all__ = [
    "MAX_COVER_EDGE",
    "MAX_PENDING_COVERS",
    "CoverGenerator",
    "CoverResult",
    "backfill_missing_covers",
    "cover_key",
    "extract_cover",
    "generate_cover",
    "get_cover_generator",
    "schedule_cover_extraction",
    "wait_for_idle",
]
