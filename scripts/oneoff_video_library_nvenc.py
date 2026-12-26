from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from scripts import probe_video_compression as benchmark


def profile_settings(cq: int = 34) -> dict[str, Any]:
    return {
        "name": f"h265_nvenc_cq{cq}",
        "encoder": "hevc_nvenc",
        "preset": "p5",
        "rate_control": "vbr",
        "cq": cq,
        "audio_bitrate": "64k",
    }


def nvenc_encode_command(
    ffmpeg: Path,
    source: Path,
    destination: Path,
    cq: int = 34,
) -> list[str]:
    settings = profile_settings(cq)
    return [
        str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?",
        "-c:v", settings["encoder"],
        "-preset", settings["preset"],
        "-rc", settings["rate_control"],
        "-cq", str(settings["cq"]),
        "-b:v", "0",
        "-pix_fmt", "yuv420p",
        "-fps_mode", "passthrough",
        "-c:a", "aac",
        "-b:a", settings["audio_bitrate"],
        "-movflags", "+faststart",
        str(destination),
    ]


def destination_for(
    source: Path,
    source_root: Path,
    output_root: Path,
    source_sha256: str,
) -> Path:
    relative = source.relative_to(source_root)
    return output_root / relative.parent / f"{source_sha256}.mp4"


def checkpoint_key(destination: Path) -> str:
    return str(destination).casefold()


def filesystem_path(path: Path, windows: bool | None = None) -> str:
    value = str(path.resolve())
    if windows is None:
        windows = os.name == "nt"
    if windows and not value.startswith("\\\\?\\"):
        return "\\\\?\\" + value
    return value


def checkpoint_matches(
    record: dict[str, Any],
    source_sha256: str,
    destination: Path,
    cq: int = 34,
) -> bool:
    return (
        record.get("status") == "ok"
        and record.get("source_sha256") == source_sha256
        and record.get("destination") == str(destination)
        and record.get("profile") == profile_settings(cq)
    )


def process_one(
    ffmpeg: Path,
    ffprobe: Path,
    source_root: Path,
    output_root: Path,
    candidate: Path,
    checkpoints: dict[str, dict[str, Any]],
    cq: int = 34,
) -> dict[str, Any]:
    started = time.monotonic()
    result: dict[str, Any] = {
        "source_path": str(candidate),
        "source_sha256": "",
        "destination": "",
        "started_at": benchmark.utc_now(),
        "status": "error",
        "error": "",
        "profile": profile_settings(cq),
    }
    temporary: Path | None = None
    try:
        source = benchmark.resolve_candidate_path(candidate, source_root)
        source_sha256 = benchmark.file_sha256(source)
        metadata = benchmark.metadata_for(ffprobe, source, source_root, source_sha256)
        destination = destination_for(source, source_root, output_root, source_sha256)
        key = checkpoint_key(destination)
        result.update({
            "source_path": str(source),
            "relative_path": metadata.relative_path,
            "source_sha256": source_sha256,
            "source_size_bytes": metadata.size_bytes,
            "source_duration_seconds": metadata.duration_seconds,
            "destination": str(destination),
        })
        previous = checkpoints.get(key)
        if os.path.exists(filesystem_path(destination)):
            if previous and checkpoint_matches(previous, source_sha256, destination, cq):
                return {
                    **previous,
                    "status": "skipped",
                    "finished_at": benchmark.utc_now(),
                    "encode_seconds": time.monotonic() - started,
                }
            raise RuntimeError("existing output without matching checkpoint")
        os.makedirs(filesystem_path(destination.parent), exist_ok=True)
        temporary = destination.with_name(f".{destination.stem}.tmp.mp4")
        completed = benchmark.run_command(nvenc_encode_command(ffmpeg, source, temporary, cq))
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr[-6000:])
        profile = benchmark.Profile(
            f"h265_nvenc_cq{cq}",
            "hevc_nvenc",
            cq,
            "p5",
            "64k",
        )
        verified = benchmark.verify_output(ffmpeg, ffprobe, metadata, temporary, profile)
        os.replace(filesystem_path(temporary), filesystem_path(destination))
        elapsed = time.monotonic() - started
        result.update({
            "status": "ok",
            "finished_at": benchmark.utc_now(),
            "output_size_bytes": os.stat(filesystem_path(destination)).st_size,
            "output_duration_seconds": verified["duration_seconds"],
            "output_bit_rate": verified["bit_rate"],
            "output_has_audio": verified["has_audio"],
            "encode_seconds": elapsed,
            "speed_x": metadata.duration_seconds / elapsed if elapsed else None,
        })
        checkpoints[key] = result
    except (OSError, RuntimeError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as exc:
        result.update({
            "finished_at": benchmark.utc_now(),
            "encode_seconds": time.monotonic() - started,
            "error": str(exc),
        })
        if temporary is not None:
            try:
                os.unlink(filesystem_path(temporary))
            except FileNotFoundError:
                pass
    return result


def load_checkpoints(path: Path) -> dict[str, dict[str, Any]]:
    checkpoints: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return checkpoints
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                print(f"Ignoring incomplete checkpoint line {line_number}", flush=True)
                continue
            if record.get("status") == "ok" and record.get("destination"):
                checkpoints[checkpoint_key(Path(record["destination"]))] = record
    return checkpoints


def append_result(path: Path, result: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False) + "\n")
        stream.flush()


def video_candidates(source_root: Path, manifest_file: Path | None = None) -> list[Path]:
    if manifest_file is not None:
        return benchmark.manifest_candidates(manifest_file, source_root)
    candidates = []
    for directory, dirnames, filenames in os.walk(source_root):
        dirnames.sort()
        for filename in sorted(filenames):
            path = Path(directory) / filename
            if path.suffix.lower() in benchmark.VIDEO_EXTENSIONS:
                candidates.append(path)
    return candidates


def write_progress(
    log_dir: Path,
    *,
    total: int,
    processed: int,
    succeeded: int,
    skipped: int,
    errors: int,
    source_bytes: int,
    output_bytes: int,
    elapsed_seconds: float,
    complete: bool,
) -> dict[str, Any]:
    progress = {
        "updated_at": benchmark.utc_now(),
        "total": total,
        "processed": processed,
        "succeeded": succeeded,
        "skipped": skipped,
        "errors": errors,
        "encoded_source_bytes": source_bytes,
        "encoded_output_bytes": output_bytes,
        "encoded_ratio": output_bytes / source_bytes if source_bytes else None,
        "elapsed_seconds": elapsed_seconds,
        "complete": complete,
    }
    benchmark.write_json(log_dir / "progress.json", progress)
    return progress


def main() -> int:
    parser = argparse.ArgumentParser(description="Compress a video library with NVIDIA HEVC NVENC")
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--ffprobe", type=Path, required=True)
    parser.add_argument("--manifest-file", type=Path)
    parser.add_argument("--cq", type=int, default=34)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-errors", type=int, default=100)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    source_root = args.source_root.resolve()
    output_root = args.output_root.resolve()
    log_dir = args.log_dir.resolve()
    if not source_root.is_dir():
        raise ValueError(f"source root does not exist: {source_root}")
    if output_root == source_root or source_root in output_root.parents:
        raise ValueError("output root must be outside the source root")
    started = time.monotonic()
    manifest_file = args.manifest_file.resolve() if args.manifest_file else None
    print(f"Loading candidates from {manifest_file or source_root}", flush=True)
    candidates = video_candidates(source_root, manifest_file)
    print(f"Discovered {len(candidates)} videos", flush=True)
    if args.dry_run:
        return 0
    selected = candidates[:args.limit] if args.limit is not None else candidates
    output_root.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    results_path = log_dir / "results.jsonl"
    checkpoints = load_checkpoints(results_path)
    succeeded = 0
    skipped = 0
    errors = 0
    encoded_source_bytes = 0
    encoded_output_bytes = 0
    processed = 0
    for index, candidate in enumerate(selected, 1):
        processed = index
        result = process_one(
            args.ffmpeg,
            args.ffprobe,
            source_root,
            output_root,
            candidate,
            checkpoints,
            args.cq,
        )
        if result["status"] == "skipped":
            skipped += 1
        else:
            append_result(results_path, result)
            if result["status"] == "ok":
                succeeded += 1
                encoded_source_bytes += result["source_size_bytes"]
                encoded_output_bytes += result["output_size_bytes"]
            else:
                errors += 1
        if index <= 10 or index % 100 == 0 or result["status"] == "error":
            print(
                f"[{index}/{len(selected)}] {result['status']} {result.get('relative_path', candidate.name)} "
                f"source={result.get('source_size_bytes', 0)} output={result.get('output_size_bytes', 0)} "
                f"error={result['error']}",
                flush=True,
            )
        if index % 100 == 0 or index == len(selected) or errors >= args.max_errors:
            write_progress(
                log_dir,
                total=len(selected),
                processed=processed,
                succeeded=succeeded,
                skipped=skipped,
                errors=errors,
                source_bytes=encoded_source_bytes,
                output_bytes=encoded_output_bytes,
                elapsed_seconds=time.monotonic() - started,
                complete=False,
            )
        if errors >= args.max_errors:
            break
    complete = processed == len(selected) and errors == 0
    summary = write_progress(
        log_dir,
        total=len(selected),
        processed=processed,
        succeeded=succeeded,
        skipped=skipped,
        errors=errors,
        source_bytes=encoded_source_bytes,
        output_bytes=encoded_output_bytes,
        elapsed_seconds=time.monotonic() - started,
        complete=complete,
    )
    benchmark.write_json(log_dir / "summary.json", {**summary, "profile": profile_settings(args.cq)})
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
