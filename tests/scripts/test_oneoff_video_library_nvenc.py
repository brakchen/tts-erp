from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import oneoff_video_library_nvenc as script
from scripts import probe_video_compression as benchmark

pytestmark = [pytest.mark.layer_unit]


def test_destination_preserves_relative_directory_and_uses_source_hash(tmp_path: Path) -> None:
    source_root = tmp_path / "TEST_source"
    output_root = tmp_path / "TEST_output"
    source = source_root / "author" / "post" / "TEST_original.mov"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"TEST_video_content")
    digest = benchmark.file_sha256(source)
    destination = script.destination_for(source, source_root, output_root, digest)
    assert destination == output_root / "author" / "post" / f"{digest}.mp4"


def test_filesystem_path_uses_windows_extended_length_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(script.os, "name", "nt")
    assert script.filesystem_path(Path("TEST_long_path.mp4")).startswith("\\\\?\\")


def test_nvenc_command_uses_gpu_and_preserves_source_timing(tmp_path: Path) -> None:
    command = script.nvenc_encode_command(
        Path("ffmpeg"), Path("TEST_input.mp4"), tmp_path / "TEST_output.mp4", cq=34,
    )
    assert command[command.index("-c:v") + 1] == "hevc_nvenc"
    assert command[command.index("-rc") + 1] == "vbr"
    assert command[command.index("-cq") + 1] == "34"
    assert command[command.index("-b:v") + 1] == "0"
    assert command[command.index("-b:a") + 1] == "64k"
    assert command[command.index("-fps_mode") + 1] == "passthrough"


def test_checkpoint_requires_matching_source_destination_and_profile(tmp_path: Path) -> None:
    destination = tmp_path / "TEST_hash.mp4"
    record = {
        "status": "ok",
        "source_sha256": "TEST_sha256",
        "destination": str(destination),
        "profile": script.profile_settings(cq=34),
    }
    assert script.checkpoint_matches(record, "TEST_sha256", destination, cq=34)
    assert not script.checkpoint_matches(record, "OTHER_sha256", destination, cq=34)
    assert not script.checkpoint_matches(record, "TEST_sha256", destination, cq=35)
    assert not script.checkpoint_matches({**record, "status": "error"}, "TEST_sha256", destination, cq=34)


def make_video(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"TEST_video_content")


def fake_metadata(ffprobe: Path, path: Path, source_root: Path, digest: str) -> object:
    return benchmark.VideoMeta(
        sample_id="",
        path=str(path),
        relative_path=path.relative_to(source_root).as_posix(),
        group=path.relative_to(source_root).parts[0],
        sha256=digest,
        size_bytes=path.stat().st_size,
        duration_seconds=1.0,
        codec_name="h264",
        width=64,
        height=64,
        frame_rate=30.0,
        bit_rate=1,
        has_audio=False,
    )


def test_process_one_writes_hash_output_and_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "TEST_source"
    output_root = tmp_path / "TEST_output"
    source = source_root / "author" / "post" / "TEST_original.mp4"
    make_video(source)
    commands = []

    def fake_run_command(command: list[str]) -> object:
        commands.append(command)
        destination = Path(command[-1])
        if destination.suffix == ".mp4" and ".tmp." in destination.name:
            destination.write_bytes(b"TEST_encoded")
        return script.subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(script.benchmark, "run_command", fake_run_command)
    monkeypatch.setattr(script.benchmark, "metadata_for", fake_metadata)
    monkeypatch.setattr(
        script.benchmark,
        "verify_output",
        lambda *args: {"duration_seconds": 1.0, "bit_rate": 1, "has_audio": False},
    )
    checkpoints = {}
    first = script.process_one(Path("ffmpeg"), Path("ffprobe"), source_root, output_root, source, checkpoints)
    second = script.process_one(Path("ffmpeg"), Path("ffprobe"), source_root, output_root, source, checkpoints)
    digest = benchmark.file_sha256(source)
    destination = output_root / "author" / "post" / f"{digest}.mp4"
    assert first["status"] == "ok"
    assert second["status"] == "skipped"
    assert destination.read_bytes() == b"TEST_encoded"
    assert len(commands) == 1


def test_existing_output_without_matching_checkpoint_is_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "TEST_source"
    output_root = tmp_path / "TEST_output"
    source = source_root / "author" / "post" / "TEST_original.mp4"
    make_video(source)
    digest = benchmark.file_sha256(source)
    destination = script.destination_for(source, source_root, output_root, digest)
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"TEST_existing_output")
    monkeypatch.setattr(script.benchmark, "metadata_for", fake_metadata)
    result = script.process_one(Path("ffmpeg"), Path("ffprobe"), source_root, output_root, source, {})
    assert result["status"] == "error"
    assert "existing output" in result["error"]
    assert destination.read_bytes() == b"TEST_existing_output"


def test_video_candidates_can_use_download_manifest(tmp_path: Path) -> None:
    source_root = tmp_path / "TEST_source"
    manifest = tmp_path / "TEST_manifest.jsonl"
    records = [
        {"media_type": "video", "file_paths": ["author/post/TEST_video.mp4", "author/post/TEST_video.mp4"]},
        {"media_type": "image", "file_paths": ["author/post/TEST_image.mp4"]},
        {"media_type": "video", "file_paths": ["author/post/TEST_image.jpg"]},
    ]
    manifest.write_text("\n".join(json.dumps(record) for record in records), encoding="utf-8")
    assert script.video_candidates(source_root, manifest) == [source_root / "author/post/TEST_video.mp4"]


def test_dry_run_tolerates_candidate_that_disappears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "TEST_source"
    output_root = tmp_path / "TEST_output"
    log_dir = tmp_path / "TEST_log"
    source_root.mkdir()
    monkeypatch.setattr(
        script,
        "video_candidates",
        lambda *args, **kwargs: [source_root / "author/post/TEST_moved.mp4"],
    )
    monkeypatch.setattr("sys.argv", [
        "oneoff_video_library_nvenc.py",
        "--source-root", str(source_root),
        "--output-root", str(output_root),
        "--log-dir", str(log_dir),
        "--ffmpeg", "ffmpeg",
        "--ffprobe", "ffprobe",
        "--dry-run",
    ])
    assert script.main() == 0
    assert not output_root.exists()
    assert not log_dir.exists()
