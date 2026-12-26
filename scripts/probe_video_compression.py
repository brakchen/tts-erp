from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import random
import re
import shutil
import statistics
import subprocess
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


@dataclass(frozen=True)
class Profile:
    name: str
    encoder: str
    crf: int
    preset: str
    audio_bitrate: str = "128k"
    max_short_edge: int | None = None
    fps: int | None = None


@dataclass(frozen=True)
class VideoMeta:
    sample_id: str
    path: str
    relative_path: str
    group: str
    sha256: str
    size_bytes: int
    duration_seconds: float
    codec_name: str
    width: int
    height: int
    frame_rate: float
    bit_rate: int
    has_audio: bool


PROFILES = (
    Profile("h264_crf18", "libx264", 18, "medium"),
    Profile("h265_crf20", "libx265", 20, "medium"),
    Profile("h265_crf23", "libx265", 23, "medium"),
    Profile("h265_crf26", "libx265", 26, "medium"),
    Profile("av1_crf26", "libsvtav1", 26, "8"),
    Profile("av1_crf30", "libsvtav1", 30, "8"),
    Profile("av1_crf34", "libsvtav1", 34, "8"),
)

STORAGE_PROFILES = (
    Profile("h265_crf30", "libx265", 30, "medium", "64k"),
    Profile("h265_crf34", "libx265", 34, "medium", "64k"),
    Profile("av1_crf36", "libsvtav1", 36, "8", "64k"),
    Profile("av1_crf40", "libsvtav1", 40, "8", "64k"),
    Profile("av1_540p15_crf34", "libsvtav1", 34, "8", "48k", 540, 15),
    Profile("av1_540p15_crf38", "libsvtav1", 38, "8", "48k", 540, 15),
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_fraction(value: str) -> float:
    if not value or value == "0/0":
        return 0.0
    if "/" in value:
        numerator, denominator = value.split("/", 1)
        return float(numerator) / float(denominator)
    return float(value)


def run_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def ffprobe_metadata(ffprobe: Path, path: Path) -> dict[str, Any]:
    completed = run_command([
        str(ffprobe), "-v", "error", "-show_entries",
        "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,avg_frame_rate,bit_rate",
        "-of", "json", str(path),
    ])
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip())
    return json.loads(completed.stdout)


def metadata_for(ffprobe: Path, path: Path, source_root: Path, digest: str) -> VideoMeta:
    probed = ffprobe_metadata(ffprobe, path)
    video = next(stream for stream in probed["streams"] if stream.get("codec_type") == "video")
    relative = path.relative_to(source_root).as_posix()
    relative_parts = relative.split("/")
    group = relative_parts[1] if relative_parts[0] == "archive" and len(relative_parts) > 1 else relative_parts[0]
    return VideoMeta(
        sample_id="",
        path=str(path),
        relative_path=relative,
        group=group,
        sha256=digest,
        size_bytes=path.stat().st_size,
        duration_seconds=float(probed["format"]["duration"]),
        codec_name=video["codec_name"],
        width=int(video["width"]),
        height=int(video["height"]),
        frame_rate=parse_fraction(video.get("avg_frame_rate", "0/0")),
        bit_rate=int(probed["format"].get("bit_rate") or video.get("bit_rate") or 0),
        has_audio=any(stream.get("codec_type") == "audio" for stream in probed["streams"]),
    )


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_candidates(manifest_file: Path, source_root: Path) -> list[Path]:
    candidates = []
    seen = set()
    with manifest_file.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if record.get("media_type") != "video":
                continue
            for relative in record.get("file_paths", []):
                path = source_root / relative
                if path.suffix.lower() not in VIDEO_EXTENSIONS:
                    continue
                key = str(path).casefold()
                if key not in seen:
                    seen.add(key)
                    candidates.append(path)
    return candidates


def select_candidate_paths(
    candidates: list[Path],
    source_root: Path,
    limit: int,
    seed: int,
) -> list[Path]:
    groups: dict[str, list[Path]] = defaultdict(list)
    for path in candidates:
        groups[path.relative_to(source_root).parts[0]].append(path)
    for paths in groups.values():
        random.Random(f"{seed}:manifest").shuffle(paths)
    selected = []
    while len(selected) < min(limit, len(candidates)):
        progressed = False
        for group in sorted(groups):
            if groups[group]:
                selected.append(groups[group].pop())
                progressed = True
                if len(selected) == limit:
                    break
        if not progressed:
            break
    return selected


def resolve_candidate_path(path: Path, source_root: Path) -> Path:
    if path.exists():
        return path
    archived = source_root / "archive" / path.relative_to(source_root)
    return archived if archived.exists() else path


def build_inventory(
    source_root: Path,
    ffprobe: Path,
    output_dir: Path,
    manifest_file: Path | None = None,
    candidate_limit: int = 600,
    seed: int = 20261224,
) -> dict[str, Any]:
    if manifest_file:
        all_candidates = manifest_candidates(manifest_file, source_root)
        candidates = select_candidate_paths(all_candidates, source_root, candidate_limit, seed)
        candidates = [resolve_candidate_path(path, source_root) for path in candidates]
    else:
        all_candidates = sorted(
            path for path in source_root.rglob("*")
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        )
        candidates = all_candidates
    unique: dict[str, Path] = {}
    errors: list[dict[str, str]] = []
    duplicate_count = 0
    for index, path in enumerate(candidates, 1):
        try:
            if path.stat().st_size == 0:
                errors.append({"path": str(path), "error": "empty file"})
                continue
            digest = file_sha256(path)
        except OSError as exc:
            errors.append({"path": str(path), "error": str(exc)})
            continue
        if digest in unique:
            duplicate_count += 1
        else:
            unique[digest] = path
        if index % 100 == 0:
            print(f"Hashing {index}/{len(candidates)}", flush=True)

    def inspect(item: tuple[str, Path]) -> VideoMeta:
        digest, path = item
        return metadata_for(ffprobe, path, source_root, digest)

    records: list[VideoMeta] = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = {executor.submit(inspect, item): item for item in unique.items()}
        for index, future in enumerate(futures, 1):
            digest, path = futures[future]
            try:
                records.append(future.result())
            except (OSError, RuntimeError, ValueError, KeyError, StopIteration) as exc:
                errors.append({"path": str(path), "sha256": digest, "error": str(exc)})
            if index % 100 == 0:
                print(f"Probing {index}/{len(futures)}", flush=True)
    records.sort(key=lambda item: item.relative_path)
    inventory = {
        "generated_at": utc_now(),
        "source_root": str(source_root),
        "candidate_count": len(all_candidates),
        "inspected_count": len(candidates),
        "manifest_file": str(manifest_file) if manifest_file else None,
        "unique_count": len(unique),
        "valid_count": len(records),
        "duplicate_count": duplicate_count,
        "errors": errors,
        "files": [asdict(record) for record in records],
    }
    write_json(output_dir / "inventory.json", inventory)
    return inventory


def allocate_counts(sizes: dict[str, int], count: int) -> dict[str, int]:
    if count < len(sizes):
        raise ValueError("sample count must be at least the number of strata")
    total = sum(sizes.values())
    remaining = count - len(sizes)
    raw = {key: remaining * size / total for key, size in sizes.items()}
    allocated = {key: min(sizes[key], 1 + math.floor(value)) for key, value in raw.items()}
    left = count - sum(allocated.values())
    for _ in range(left):
        candidates = [key for key in sizes if allocated[key] < sizes[key]]
        if not candidates:
            raise ValueError("sample count exceeds available records")
        key = min(candidates, key=lambda item: (allocated[item] - 1 - raw[item], item))
        allocated[key] += 1
    return allocated


def duration_bucket(duration: float) -> str:
    if duration < 30:
        return "00_under_30s"
    if duration < 120:
        return "01_30_to_120s"
    if duration < 600:
        return "02_2_to_10min"
    return "03_over_10min"


def resolution_bucket(record: VideoMeta) -> str:
    short_edge = min(record.width, record.height)
    if short_edge <= 480:
        return "00_up_to_480p"
    if short_edge <= 720:
        return "01_up_to_720p"
    return "02_above_720p"


def select_samples(records: list[VideoMeta], count: int, seed: int) -> list[VideoMeta]:
    groups: dict[str, list[VideoMeta]] = defaultdict(list)
    for record in records:
        groups[record.group].append(record)
    if count < len(groups):
        selected_groups = sorted(groups, key=lambda key: (-len(groups[key]), key))[:count]
        groups = {key: groups[key] for key in selected_groups}
    allocations = allocate_counts({key: len(value) for key, value in groups.items()}, count)
    selected: list[VideoMeta] = []
    for group in sorted(groups):
        buckets: dict[tuple[str, str], list[VideoMeta]] = defaultdict(list)
        for record in groups[group]:
            buckets[(duration_bucket(record.duration_seconds), resolution_bucket(record))].append(record)
        rng = random.Random(f"{seed}:{group}")
        for bucket in buckets.values():
            rng.shuffle(bucket)
        chosen: list[VideoMeta] = []
        while len(chosen) < allocations[group]:
            progressed = False
            for key in sorted(buckets):
                if buckets[key]:
                    chosen.append(buckets[key].pop())
                    progressed = True
                    if len(chosen) == allocations[group]:
                        break
            if not progressed:
                raise ValueError(f"not enough records in stratum {group}")
        selected.extend(chosen)
    return selected


def weighted_ratio(pairs: list[tuple[int, int]]) -> float:
    source = sum(pair[0] for pair in pairs)
    output = sum(pair[1] for pair in pairs)
    if source <= 0 or output < 0:
        raise ValueError("invalid byte totals")
    return output / source


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        raise ValueError("percentile requires values")
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def output_path(output_dir: Path, sample: VideoMeta, profile: Profile) -> Path:
    return output_dir / "outputs" / profile.name / f"{sample.sample_id}.mp4"


def result_path(output_dir: Path, sample: VideoMeta, profile: Profile) -> Path:
    return output_dir / "results" / f"{sample.sample_id}_{profile.name}.json"


def encode_command(ffmpeg: Path, source: Path, destination: Path, profile: Profile) -> list[str]:
    command = [
        str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?",
    ]
    if profile.max_short_edge:
        edge = profile.max_short_edge
        command.extend([
            "-vf",
            f"scale='if(lte(iw,ih),min(iw,{edge}),-2)':'if(lte(iw,ih),-2,min(ih,{edge}))'"
            + (f",fps={profile.fps}" if profile.fps else ""),
        ])
    command.extend([
        "-c:v", profile.encoder,
        "-preset", profile.preset, "-crf", str(profile.crf), "-pix_fmt", "yuv420p",
        "-fps_mode", "passthrough", "-c:a", "aac", "-b:a", profile.audio_bitrate,
        "-movflags", "+faststart", str(destination),
    ])
    return command


def extract_score(output: str, pattern: str) -> float:
    matches = re.findall(pattern, output)
    if not matches:
        raise RuntimeError(f"quality score not found: {output[-2000:]}")
    return float(matches[-1])


def quality_filter(
    metric: str,
    reference_size: tuple[int, int],
    fps: int | None,
) -> str:
    width, height = reference_size
    if fps is None:
        distorted = f"scale={width}:{height},format=yuv420p"
        reference = "format=yuv420p"
    else:
        alignment = "settb=AVTB,setpts=PTS-STARTPTS"
        distorted = f"fps={fps},scale={width}:{height},format=yuv420p,{alignment}"
        reference = f"fps={fps},format=yuv420p,{alignment}"
    return f"[0:v:0]{distorted}[a];[1:v:0]{reference}[b];[a][b]{metric}"


def measure_ssim(
    ffmpeg: Path,
    source: Path,
    encoded: Path,
    reference_size: tuple[int, int],
    fps: int | None = None,
) -> float:
    completed = run_command([
        str(ffmpeg), "-hide_banner", "-nostdin", "-i", str(encoded), "-i", str(source),
        "-filter_complex", quality_filter("ssim", reference_size, fps),
        "-an", "-f", "null", "-",
    ])
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr[-4000:])
    return extract_score(completed.stderr, r"SSIM.*?All:([0-9.]+)")


def measure_vmaf(
    ffmpeg: Path,
    source: Path,
    encoded: Path,
    reference_size: tuple[int, int],
    fps: int | None = None,
) -> float:
    completed = run_command([
        str(ffmpeg), "-hide_banner", "-nostdin", "-i", str(encoded), "-i", str(source),
        "-filter_complex", quality_filter("libvmaf", reference_size, fps),
        "-an", "-f", "null", "-",
    ])
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr[-4000:])
    return extract_score(completed.stderr, r"VMAF score:\s*([0-9.]+)")


def verify_output(
    ffmpeg: Path,
    ffprobe: Path,
    source: VideoMeta,
    encoded: Path,
    profile: Profile,
) -> dict[str, Any]:
    completed = run_command([
        str(ffmpeg), "-v", "error", "-nostdin", "-i", str(encoded),
        "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-",
    ])
    if completed.returncode != 0 or completed.stderr.strip():
        raise RuntimeError(f"decode validation failed: {completed.stderr[-4000:]}")
    probed = ffprobe_metadata(ffprobe, encoded)
    video = next(stream for stream in probed["streams"] if stream.get("codec_type") == "video")
    duration = float(probed["format"]["duration"])
    tolerance = max(0.25, source.duration_seconds * 0.005)
    if abs(duration - source.duration_seconds) > tolerance:
        raise RuntimeError(f"duration mismatch: source={source.duration_seconds}, output={duration}")
    width, height = int(video["width"]), int(video["height"])
    if profile.max_short_edge is None and (width != source.width or height != source.height):
        raise RuntimeError("resolution mismatch")
    if profile.max_short_edge is not None:
        source_aspect = source.width / source.height
        output_aspect = width / height
        if min(width, height) > profile.max_short_edge or abs(source_aspect - output_aspect) > 0.01:
            raise RuntimeError("scaled resolution mismatch")
    output_fps = parse_fraction(video.get("avg_frame_rate", "0/0"))
    if profile.fps is not None and abs(output_fps - profile.fps) > 0.1:
        raise RuntimeError(f"frame rate mismatch: expected={profile.fps}, output={output_fps}")
    return {
        "duration_seconds": duration,
        "bit_rate": int(probed["format"].get("bit_rate") or 0),
        "has_audio": any(stream.get("codec_type") == "audio" for stream in probed["streams"]),
    }


def run_one(
    ffmpeg: Path,
    ffprobe: Path,
    output_dir: Path,
    sample: VideoMeta,
    profile: Profile,
    retain_output: bool = True,
) -> dict[str, Any]:
    started = time.monotonic()
    destination = output_path(output_dir, sample, profile)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.stem + ".tmp.mp4")
    result: dict[str, Any] = {
        "sample_id": sample.sample_id,
        "profile": profile.name,
        "source_path": sample.path,
        "source_sha256": sample.sha256,
        "source_size_bytes": sample.size_bytes,
        "source_duration_seconds": sample.duration_seconds,
        "started_at": utc_now(),
        "status": "error",
    }
    try:
        completed = run_command(encode_command(ffmpeg, Path(sample.path), temporary, profile))
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr[-6000:])
        os.replace(temporary, destination)
        elapsed = time.monotonic() - started
        verified = verify_output(ffmpeg, ffprobe, sample, destination, profile)
        ssim = measure_ssim(
            ffmpeg,
            Path(sample.path),
            destination,
            (sample.width, sample.height),
            profile.fps,
        )
        output_size = destination.stat().st_size
        if not retain_output:
            destination.unlink()
        result.update({
            "status": "ok",
            "finished_at": utc_now(),
            "output_retained": retain_output,
            "output_size_bytes": output_size,
            "output_duration_seconds": verified["duration_seconds"],
            "output_bit_rate": verified["bit_rate"],
            "output_has_audio": verified["has_audio"],
            "encode_seconds": elapsed,
            "speed_x": sample.duration_seconds / elapsed if elapsed else None,
            "ssim": ssim,
            "vmaf": None,
            "error": "",
        })
    except (OSError, RuntimeError, ValueError, KeyError, StopIteration) as exc:
        result.update({"finished_at": utc_now(), "error": str(exc)})
        if temporary.exists():
            temporary.unlink()
    write_json(result_path(output_dir, sample, profile), result)
    return result


def result_matches_sample(result: dict[str, Any], sample: VideoMeta) -> bool:
    return (
        result.get("source_path") == sample.path
        and result.get("source_sha256") == sample.sha256
    )


def load_samples(output_dir: Path) -> list[VideoMeta]:
    return [VideoMeta(**value) for value in load_json(output_dir / "sample.json")]


def load_results(output_dir: Path) -> list[dict[str, Any]]:
    return [load_json(path) for path in sorted((output_dir / "results").glob("*.json"))]


def build_motion_review(
    results: list[dict[str, Any]],
    quality_ids: list[str],
    profiles: tuple[Profile, ...] = PROFILES,
) -> list[dict[str, Any]]:
    review = []
    for profile in profiles:
        candidates = [
            result for result in results
            if result["sample_id"] in quality_ids
            and result["profile"] == profile.name
            and result["status"] == "ok"
            and result.get("vmaf") is not None
        ]
        candidates.sort(key=lambda result: (float(result["vmaf"]), result["sample_id"]))
        for result in candidates[:3]:
            review.append({
                "sample_id": result["sample_id"],
                "profile": profile.name,
                "vmaf": result["vmaf"],
                "ssim": result["ssim"],
                "source_path": result["source_path"],
                "review_status": "pending",
            })
    return review


def format_number(value: float | None, digits: int = 2) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def choose_candidate(
    rows: list[dict[str, Any]],
    required_vmaf_count: int,
    min_ssim: float = 0.97,
    min_vmaf: float = 90,
) -> dict[str, Any] | None:
    if required_vmaf_count <= 0:
        return None
    eligible = [
        row for row in rows
        if row["mean_ssim"] >= min_ssim
        and (row["mean_vmaf"] or 0) >= min_vmaf
        and row.get("ratio", 0) < 1
        and row["vmaf_count"] == required_vmaf_count
        and row["vmaf_ids_match"]
    ]
    return min(eligible, key=lambda row: row["output_bytes"]) if eligible else None


def summarize_report(
    output_dir: Path,
    ffmpeg: Path,
    source_root: Path,
    profiles: tuple[Profile, ...] = PROFILES,
) -> None:
    samples = load_samples(output_dir)
    inventory_path = output_dir / "inventory.json"
    inventory = load_json(inventory_path) if inventory_path.exists() else {}
    by_id = {sample.sample_id: sample for sample in samples}
    results = load_results(output_dir)
    successful = {
        (result["sample_id"], result["profile"]): result
        for result in results
        if result["status"] == "ok"
        and result["sample_id"] in by_id
        and result_matches_sample(result, by_id[result["sample_id"]])
    }
    quality_path = output_dir / "quality_sample.json"
    quality_ids = (
        [value["sample_id"] for value in load_json(quality_path)]
        if quality_path.exists() else []
    )
    common_ids = sorted({
        sample.sample_id for sample in samples
        if all((sample.sample_id, profile.name) in successful for profile in profiles)
    })
    if not common_ids:
        raise RuntimeError("no sample has successful outputs for every profile")
    common_bytes = sum(by_id[sample_id].size_bytes for sample_id in common_ids)
    rows: list[dict[str, Any]] = []
    for profile in profiles:
        selected = [successful[(sample_id, profile.name)] for sample_id in common_ids]
        pairs = [(result["source_size_bytes"], result["output_size_bytes"]) for result in selected]
        ratio = weighted_ratio(pairs)
        ratios = [source / output for source, output in pairs]
        ssim_values = [float(result["ssim"]) for result in selected]
        vmaf_ids = {
            sample_id for sample_id in quality_ids
            if (sample_id, profile.name) in successful
            and successful[(sample_id, profile.name)].get("vmaf") is not None
        }
        vmaf_values = [float(successful[(sample_id, profile.name)]["vmaf"]) for sample_id in sorted(vmaf_ids)]
        encode_seconds = sum(float(result["encode_seconds"]) for result in selected)
        rows.append({
            "profile": profile.name,
            "output_bytes": sum(output for _, output in pairs),
            "ratio": ratio,
            "compression": 1 / ratio,
            "savings": 1 - ratio,
            "projected_tb": ratio * 1000,
            "projected_tib": ratio * 1024,
            "median_compression": statistics.median(ratios),
            "p90_compression": percentile(ratios, 0.9),
            "mean_ssim": statistics.fmean(ssim_values),
            "min_ssim": min(ssim_values),
            "vmaf_count": len(vmaf_values),
            "vmaf_ids_match": vmaf_ids == set(quality_ids) and bool(quality_ids),
            "mean_vmaf": statistics.fmean(vmaf_values) if vmaf_values else None,
            "min_vmaf": min(vmaf_values) if vmaf_values else None,
            "encode_hours": encode_seconds / 3600,
            "aggregate_speed": sum(by_id[sample_id].duration_seconds for sample_id in common_ids) / encode_seconds,
        })

    smallest = min(rows, key=lambda row: row["output_bytes"])
    capacity_advice = (
        f"**最终建议：保留原始视频，不执行二次母版转码。** {len(profiles)} 个档位总体容量均增大；"
        f"最小的 {smallest['profile']} 仍增加 {smallest['ratio'] - 1:.1%}，"
        f"1 TB 外推为 {smallest['projected_tb']:.1f} GB。VMAF 合格只代表画质可保持，不代表有存储收益。"
        if all(row["ratio"] >= 1 for row in rows) else
        "**存在总体容量下降的档位。** 最终选择仍需同时满足统一 VMAF 覆盖和最差运动画面验收。"
    )
    report = [
        "# 视频高质量母版压缩测试报告",
        "",
        f"生成时间：{utc_now()}",
        "",
        capacity_advice,
        "",
        "## 结论摘要",
        "",
        f"样本共 {len(samples)} 个去重视频；{len(common_ids)} 个视频在全部 {len(profiles)} 个档位成功。容量汇总统一使用这 {len(common_ids)} 个完整样本。",
        "",
        "| 档位 | 样本原容量 GB | 输出容量 GB | 总体压缩比 | 节省空间 | 1 TB 外推 GB | 1 TiB 外推 GiB | 平均 SSIM | VMAF 均值（覆盖数） | 编码速度 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        report.append(
            f"| {row['profile']} | {common_bytes / 1e9:.3f} | {row['output_bytes'] / 1e9:.3f} "
            f"| {row['compression']:.2f}:1 | {row['savings']:.1%} | {row['projected_tb']:.1f} "
            f"| {row['projected_tib']:.1f} | {row['mean_ssim']:.5f} "
            f"| {format_number(row['mean_vmaf'])}（{row['vmaf_count']}/{len(quality_ids)}） | {row['aggregate_speed']:.2f}x |"
        )
    min_ssim, min_vmaf = (0.90, 80) if profiles is STORAGE_PROFILES else (0.97, 90)
    candidate = choose_candidate(rows, len(quality_ids), min_ssim, min_vmaf)
    candidate_text = (
        f"自动候选：**{candidate['profile']}**。所有档位均覆盖同一批 {len(quality_ids)} 个 VMAF 样本，"
        f"候选再按平均 SSIM ≥ {min_ssim}、VMAF ≥ {min_vmaf} 取最小容量；最终推荐仍须结合最差运动画面验收。"
        if candidate else
        "**不生成自动候选**：VMAF 未完整覆盖同一批样本，或没有档位达到 SSIM/VMAF 门槛。"
    )
    report.extend([
        "",
        candidate_text,
        "",
        "## 容量计算口径",
        "",
        "- 总体压缩比 = 样本原始总字节 ÷ 输出总字节，不是单文件压缩比的算术平均。",
        "- 1 TB 外推 GB = 1000 × 输出总字节 ÷ 原始总字节；1 TiB 外推 GiB 使用 1024。",
        "- 音频按档位使用 AAC 48～128 kbps，输出容量包含音频和容器开销。",
        "- 外推假设完整视频库与本次样本具有相似的编码、时长、画面复杂度和重复内容比例。",
        "",
        "## 单文件分布与编码成本",
        "",
        "| 档位 | 单文件压缩比中位数 | P90 | 最低 SSIM | 最低 VMAF | 总编码耗时小时 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for row in rows:
        report.append(
            f"| {row['profile']} | {row['median_compression']:.2f} | {row['p90_compression']:.2f} "
            f"| {row['min_ssim']:.5f} | {format_number(row['min_vmaf'])} | {row['encode_hours']:.3f} |"
        )
    report.extend([
        "",
        "## 长视频离群值敏感性",
        "",
        "下表剔除时长超过 10 分钟的样本后重新按总字节计算。",
        "",
        "| 档位 | 完整样本 1 TB 外推 GB | 剔除长视频后 1 TB 外推 GB | 剔除数量 |",
        "| --- | ---: | ---: | ---: |",
    ])
    short_ids = [sample_id for sample_id in common_ids if by_id[sample_id].duration_seconds <= 600]
    for row, profile in zip(rows, profiles, strict=True):
        if short_ids:
            pairs = [
                (by_id[sample_id].size_bytes, successful[(sample_id, profile.name)]["output_size_bytes"])
                for sample_id in short_ids
            ]
            projected = weighted_ratio(pairs) * 1000
        else:
            projected = float("nan")
        report.append(f"| {profile.name} | {row['projected_tb']:.1f} | {projected:.1f} | {len(common_ids) - len(short_ids)} |")

    report.extend([
        "",
        "## 分时长结果（1 TB 外推 GB）",
        "",
        "| 时长分组 | 视频数 | 原始容量 GB | " + " | ".join(profile.name for profile in profiles) + " |",
        "| --- | ---: | ---: | " + " | ".join("---:" for _ in profiles) + " |",
    ])
    for bucket in sorted({duration_bucket(by_id[sample_id].duration_seconds) for sample_id in common_ids}):
        ids = [sample_id for sample_id in common_ids if duration_bucket(by_id[sample_id].duration_seconds) == bucket]
        source_size = sum(by_id[sample_id].size_bytes for sample_id in ids)
        projections = []
        for profile in profiles:
            pairs = [(by_id[item].size_bytes, successful[(item, profile.name)]["output_size_bytes"]) for item in ids]
            projections.append(f"{weighted_ratio(pairs) * 1000:.1f}")
        report.append(f"| {bucket} | {len(ids)} | {source_size / 1e9:.3f} | " + " | ".join(projections) + " |")

    motion_path = output_dir / "motion_review.json"
    motion_review = load_json(motion_path) if motion_path.exists() else []
    report.extend([
        "",
        "## 最差运动画面验收",
        "",
        "每个档位从统一 VMAF 样本中选出最低分的 3 段，生成 25%、50%、75% 时间点对比图。衣服图案、面料和手指需结合这些片段单独复核。",
        "",
        "| 档位 | 样本 | VMAF | SSIM | 人工验收状态 |",
        "| --- | --- | ---: | ---: | --- |",
    ])
    for item in motion_review:
        report.append(
            f"| {item['profile']} | {item['sample_id']} | {float(item['vmaf']):.2f} "
            f"| {float(item['ssim']):.5f} | {item['review_status']} |"
        )
    if not motion_review:
        report.append("| — | — | — | — | 尚未生成 |")

    failures = [result for result in results if result["status"] != "ok"]
    report.extend([
        "",
        "## 样本与环境",
        "",
        f"- 原视频目录：`{source_root}`",
        f"- 清单候选数：{inventory.get('candidate_count', '未知')}；实际哈希/探测候选数：{inventory.get('inspected_count', '未知')}；有效唯一候选数：{inventory.get('valid_count', '未知')}。",
        f"- FFmpeg：`{ffmpeg}`",
        f"- 系统：{platform.platform()}；处理器：{os.environ.get('PROCESSOR_IDENTIFIER', platform.processor())}",
        "- 视频像素格式 yuv420p；MP4 faststart；所有档位均为 CPU 编码。",
        "- 档位参数：" + "；".join(
            f"{profile.name}(audio={profile.audio_bitrate},max_short_edge={profile.max_short_edge},fps={profile.fps})"
            for profile in profiles
        ) + "。",
        "- 样本明细见 `sample.csv`，逐项结果见 `results.csv`，原始记录见 `results/*.json`。",
        f"- 实际保留输出数：{sum(result.get('output_retained') is not False for result in results if result['status'] == 'ok')}；其余成功输出仅保留测量记录。",
        "- 代表画面对比见 `contact_sheets/`。",
        "",
        "## 失败与限制",
        "",
        f"- 转码或 SSIM 失败记录：{len(failures)} 项。",
        "- SSIM/VMAF 是客观参考指标，不能替代对文字、人脸、商品纹理和暗部的人工复核。",
        "- 本报告是有损母版测试，不提供逐字节还原原视频的能力。",
        "- 样本来自本机一个视频目录，外推不是对未见过的完整 1 TB 视频库的容量保证。",
        "",
    ])
    if failures:
        report.extend(["| 样本 | 档位 | 错误摘要 |", "| --- | --- | --- |"])
        for failure in failures[:50]:
            error = failure["error"].replace("\n", " ")[:500]
            report.append(f"| {failure['sample_id']} | {failure['profile']} | {error} |")
        report.append("")
    (output_dir / "report.md").write_text("\n".join(report), encoding="utf-8")

    result_fields = sorted({key for result in results for key in result})
    with (output_dir / "results.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=result_fields)
        writer.writeheader()
        writer.writerows(results)
    with (output_dir / "sample.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(asdict(samples[0])))
        writer.writeheader()
        writer.writerows(asdict(sample) for sample in samples)
    write_json(output_dir / "summary.json", {
        "common_ids": common_ids,
        "quality_ids": quality_ids,
        "profiles": rows,
    })


def create_contact_sheet(
    ffmpeg: Path,
    output_dir: Path,
    sample: VideoMeta,
    seek_fraction: float = 0.5,
    suffix: str = "",
    profiles: tuple[Profile, ...] = PROFILES,
) -> Path:
    inputs = [("original", Path(sample.path))]
    inputs.extend((profile.name, output_path(output_dir, sample, profile)) for profile in profiles)
    command = [str(ffmpeg), "-hide_banner", "-nostdin", "-y"]
    seek = str(max(0.0, sample.duration_seconds * seek_fraction))
    for _, path in inputs:
        command.extend(["-ss", seek, "-i", str(path)])
    filters = []
    for index, (label, _) in enumerate(inputs):
        filters.append(
            f"[{index}:v:0]scale=240:220:force_original_aspect_ratio=decrease,"
            f"pad=240:250:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"drawtext=fontfile='C\\:/Windows/Fonts/arial.ttf':text='{label}':"
            f"x=6:y=6:fontsize=16:fontcolor=white:box=1:boxcolor=black@0.6[v{index}]"
        )
    layout = "|".join(f"{240 * (index % 4)}_{250 * (index // 4)}" for index in range(len(inputs)))
    filters.append(
        "".join(f"[v{index}]" for index in range(len(inputs)))
        + f"xstack=inputs={len(inputs)}:layout={layout}[out]"
    )
    destination = output_dir / "contact_sheets" / f"{sample.sample_id}{suffix}.png"
    destination.parent.mkdir(parents=True, exist_ok=True)
    command.extend(["-filter_complex", ";".join(filters), "-map", "[out]", "-frames:v", "1", "-update", "1", str(destination)])
    completed = run_command(command)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr[-4000:])
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark high-quality video master compression")
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--ffprobe", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--inventory-file", type=Path)
    parser.add_argument("--manifest-file", type=Path)
    parser.add_argument("--candidate-limit", type=int, default=600)
    parser.add_argument("--sample-size", type=int, default=150)
    parser.add_argument("--profile-set", choices=("master", "storage"), default="master")
    parser.add_argument("--seed", type=int, default=20261224)
    parser.add_argument("--refresh-inventory", action="store_true")
    parser.add_argument("--retain-quality-only", action="store_true")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    profiles = STORAGE_PROFILES if args.profile_set == "storage" else PROFILES
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.report_only:
        summarize_report(output_dir, args.ffmpeg, args.source_root.resolve(), profiles)
        return
    inventory_path = args.inventory_file.resolve() if args.inventory_file else output_dir / "inventory.json"
    if args.inventory_file:
        inventory = load_json(inventory_path)
    elif args.refresh_inventory or not inventory_path.exists():
        inventory = build_inventory(
            args.source_root.resolve(),
            args.ffprobe,
            output_dir,
            args.manifest_file.resolve() if args.manifest_file else None,
            args.candidate_limit,
            args.seed,
        )
    else:
        inventory = load_json(inventory_path)
    records = [VideoMeta(**value) for value in inventory["files"]]
    selected = select_samples(records, args.sample_size, args.seed)
    selected.sort(key=lambda item: (item.group, item.relative_path))
    samples = [replace(record, sample_id=f"V{index:04d}") for index, record in enumerate(selected, 1)]
    samples = [
        replace(sample, path=str(resolve_candidate_path(Path(sample.path), args.source_root.resolve())))
        for sample in samples
    ]
    write_json(output_dir / "sample.json", [asdict(sample) for sample in samples])
    quality_samples = select_samples(samples, min(30, len(samples)), args.seed + 101)
    write_json(output_dir / "quality_sample.json", [asdict(sample) for sample in quality_samples])
    visual_samples = select_samples(samples, min(12, len(samples)), args.seed + 202)
    retained_ids = {sample.sample_id for sample in [*quality_samples, *visual_samples]}
    print(
        f"Selected {len(samples)} from {len(records)} valid unique videos; "
        f"source bytes={sum(sample.size_bytes for sample in samples)}",
        flush=True,
    )
    if args.prepare_only:
        return

    required_free = int(sum(sample.size_bytes for sample in samples) * 3 + 500_000_000)
    free = shutil.disk_usage(output_dir).free
    if free < required_free:
        raise RuntimeError(f"insufficient output disk space: free={free}, conservative requirement={required_free}")

    total = len(samples) * len(profiles)
    completed_count = 0
    for sample in samples:
        for profile in profiles:
            completed_count += 1
            checkpoint = result_path(output_dir, sample, profile)
            destination = output_path(output_dir, sample, profile)
            if checkpoint.exists():
                previous = load_json(checkpoint)
                if (
                    previous["status"] == "ok"
                    and previous.get("source_path") != sample.path
                    and previous.get("source_sha256") == sample.sha256
                    and Path(sample.path).exists()
                    and file_sha256(Path(sample.path)) == sample.sha256
                ):
                    previous["source_path"] = sample.path
                    write_json(checkpoint, previous)
                output_available = destination.exists() or previous.get("output_retained") is False
                if previous["status"] == "ok" and result_matches_sample(previous, sample) and output_available:
                    print(f"[{completed_count}/{total}] skip {sample.sample_id} {profile.name}", flush=True)
                    continue
            retain_output = not args.retain_quality_only or sample.sample_id in retained_ids
            result = run_one(args.ffmpeg, args.ffprobe, output_dir, sample, profile, retain_output)
            if result["status"] == "ok":
                print(
                    f"[{completed_count}/{total}] {sample.sample_id} {profile.name}: "
                    f"{result['source_size_bytes']} -> {result['output_size_bytes']} bytes, "
                    f"SSIM={result['ssim']:.5f}, {result['encode_seconds']:.1f}s",
                    flush=True,
                )
            else:
                print(f"[{completed_count}/{total}] ERROR {sample.sample_id} {profile.name}: {result['error']}", flush=True)

    for index, sample in enumerate(quality_samples, 1):
        for profile in profiles:
            checkpoint = result_path(output_dir, sample, profile)
            if not checkpoint.exists():
                continue
            result = load_json(checkpoint)
            if result["status"] != "ok" or result.get("vmaf") is not None:
                continue
            try:
                result["vmaf"] = measure_vmaf(
                    args.ffmpeg,
                    Path(sample.path),
                    output_path(output_dir, sample, profile),
                    (sample.width, sample.height),
                    profile.fps,
                )
                result["vmaf_error"] = ""
            except RuntimeError as exc:
                result["vmaf_error"] = str(exc)
            write_json(checkpoint, result)
            print(f"VMAF {index}/{len(quality_samples)} {sample.sample_id} {profile.name}: {result.get('vmaf')}", flush=True)

    quality_ids = [sample.sample_id for sample in quality_samples]
    motion_review = build_motion_review(load_results(output_dir), quality_ids, profiles)
    write_json(output_dir / "motion_review.json", motion_review)
    motion_ids = {item["sample_id"] for item in motion_review}

    visual_errors = []
    for sample in visual_samples:
        if not all(result_path(output_dir, sample, profile).exists() for profile in profiles):
            continue
        try:
            sheet = create_contact_sheet(args.ffmpeg, output_dir, sample, profiles=profiles)
            print(f"Contact sheet: {sheet}", flush=True)
        except RuntimeError as exc:
            visual_errors.append({"sample_id": sample.sample_id, "error": str(exc)})
    for sample in samples:
        if sample.sample_id not in motion_ids:
            continue
        for fraction in (0.25, 0.5, 0.75):
            suffix = f"_t{int(fraction * 100)}"
            try:
                sheet = create_contact_sheet(args.ffmpeg, output_dir, sample, fraction, suffix, profiles)
                print(f"Motion review sheet: {sheet}", flush=True)
            except RuntimeError as exc:
                visual_errors.append({"sample_id": sample.sample_id, "suffix": suffix, "error": str(exc)})
    write_json(output_dir / "contact_sheet_errors.json", visual_errors)
    summarize_report(output_dir, args.ffmpeg, args.source_root.resolve(), profiles)
    print(f"Report: {output_dir / 'report.md'}", flush=True)


if __name__ == "__main__":
    main()
