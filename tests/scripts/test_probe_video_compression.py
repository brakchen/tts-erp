from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.layer_unit]
SCRIPT = Path(__file__).parents[2] / "scripts/probe_video_compression.py"
spec = importlib.util.spec_from_file_location("probe_video_compression", SCRIPT)
assert spec and spec.loader
script = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = script
spec.loader.exec_module(script)


def make_video(group: str, index: int, duration: float = 20, width: int = 576) -> object:
    return script.VideoMeta(
        sample_id=f"TEST_{group}_{index}",
        path=f"TEST_{group}_{index}.mp4",
        relative_path=f"{group}/TEST_{index}.mp4",
        group=group,
        sha256=f"{group}-{index}",
        size_bytes=1000 + index,
        duration_seconds=duration,
        codec_name="h264",
        width=width,
        height=1024,
        frame_rate=24,
        bit_rate=1_000_000,
        has_audio=True,
    )


def test_allocate_counts_is_proportional_with_one_per_stratum() -> None:
    allocated = script.allocate_counts({"large": 90, "small": 10}, 20)
    assert allocated == {"large": 17, "small": 3}
    assert sum(allocated.values()) == 20


def test_allocate_counts_rejects_too_few_samples() -> None:
    with pytest.raises(ValueError, match="at least"):
        script.allocate_counts({"a": 10, "b": 10}, 1)


def test_allocate_counts_redistributes_when_small_stratum_is_full() -> None:
    allocated = script.allocate_counts({"large": 149, "small": 1}, 150)
    assert allocated == {"large": 149, "small": 1}


def test_select_samples_is_deterministic_and_covers_every_group() -> None:
    records = [
        make_video(group, index, duration=20 if index % 2 else 90, width=576 if index % 3 else 1280)
        for group, size in (("a", 30), ("b", 20), ("c", 10))
        for index in range(size)
    ]
    first = script.select_samples(records, 24, 42)
    second = script.select_samples(records, 24, 42)
    assert first == second
    assert len(first) == 24
    assert {record.group for record in first} == {"a", "b", "c"}
    assert len({record.sample_id for record in first}) == 24


def test_select_samples_supports_fewer_samples_than_groups() -> None:
    records = [make_video(group, index) for group in ("a", "b", "c") for index in range(5)]
    selected = script.select_samples(records, 2, 42)
    assert len(selected) == 2
    assert len({record.group for record in selected}) == 2


def test_weighted_ratio_uses_total_bytes() -> None:
    ratio = script.weighted_ratio([(1000, 100), (100, 100)])
    assert ratio == pytest.approx(200 / 1100)
    assert ratio * 1000 == pytest.approx(181.8181818)


def test_percentile_interpolates() -> None:
    assert script.percentile([1, 2, 3, 4], 0.9) == pytest.approx(3.7)


def test_duration_bucket_boundaries() -> None:
    assert script.duration_bucket(29.9) == "00_under_30s"
    assert script.duration_bucket(30) == "01_30_to_120s"
    assert script.duration_bucket(120) == "02_2_to_10min"
    assert script.duration_bucket(600) == "03_over_10min"


def test_candidate_requires_complete_vmaf_coverage() -> None:
    rows = [
        {
            "profile": "partial_av1",
            "mean_ssim": 0.99,
            "mean_vmaf": 98,
            "vmaf_count": 1,
            "vmaf_ids_match": False,
            "output_bytes": 100,
        },
        {
            "profile": "complete_h264",
            "mean_ssim": 0.98,
            "mean_vmaf": 94,
            "vmaf_count": 30,
            "vmaf_ids_match": True,
            "output_bytes": 200,
        },
    ]
    assert script.choose_candidate(rows, 30)["profile"] == "complete_h264"
    assert script.choose_candidate(rows[:1], 30) is None
    assert script.choose_candidate([{**rows[1], "ratio": 1.2}], 30) is None


def test_result_mapping_requires_source_path_and_hash() -> None:
    sample = make_video("TEST_mapping", 1)
    result = {"source_path": sample.path, "source_sha256": sample.sha256}
    assert script.result_matches_sample(result, sample)
    assert not script.result_matches_sample({**result, "source_sha256": "other"}, sample)
    assert not script.result_matches_sample({**result, "source_path": "other.mp4"}, sample)


def test_manifest_candidate_selection_covers_authors() -> None:
    root = Path("/TEST_library")
    candidates = [
        root / author / "post" / f"TEST_{index}.mp4"
        for author in ("author_a", "author_b", "author_c")
        for index in range(10)
    ]
    selected = script.select_candidate_paths(candidates, root, 9, 42)
    assert len(selected) == 9
    assert {path.relative_to(root).parts[0] for path in selected} == {
        "author_a", "author_b", "author_c",
    }
    assert selected == script.select_candidate_paths(candidates, root, 9, 42)


def test_candidate_path_falls_back_to_archive(tmp_path: Path) -> None:
    root = tmp_path / "TEST_library"
    original = root / "author" / "post" / "TEST_video.mp4"
    archived = root / "archive" / "author" / "post" / "TEST_video.mp4"
    archived.parent.mkdir(parents=True)
    archived.write_bytes(b"TEST_video")
    assert script.resolve_candidate_path(original, root) == archived
    assert script.resolve_candidate_path(archived, root) == archived


def test_storage_profile_builds_scaled_low_bitrate_command(tmp_path: Path) -> None:
    profile = script.STORAGE_PROFILES[-1]
    command = script.encode_command(
        Path("ffmpeg"), Path("TEST_input.mp4"), tmp_path / "TEST_output.mp4", profile,
    )
    assert "-vf" in command
    video_filter = command[command.index("-vf") + 1]
    assert "scale=" in video_filter
    assert "fps=15" in video_filter
    assert command[command.index("-b:a") + 1] == "48k"
    assert command[command.index("-crf") + 1] == "38"


@pytest.mark.parametrize(
    ("metric_name", "output"),
    [
        ("measure_ssim", "SSIM Y:0.96 (14) All:0.970983 (15)"),
        ("measure_vmaf", "VMAF score: 84.675888"),
    ],
)
def test_quality_metrics_align_reduced_frame_rate(
    monkeypatch: pytest.MonkeyPatch,
    metric_name: str,
    output: str,
) -> None:
    captured: list[str] = []

    def fake_run_command(command: list[str]) -> object:
        captured.extend(command)
        return script.subprocess.CompletedProcess(command, 0, stdout="", stderr=output)

    monkeypatch.setattr(script, "run_command", fake_run_command)
    metric = getattr(script, metric_name)
    metric(Path("ffmpeg"), Path("TEST_source.mp4"), Path("TEST_encoded.mp4"), (720, 1280), fps=15)
    video_filter = captured[captured.index("-filter_complex") + 1]
    assert video_filter.count("fps=15") == 2
    assert video_filter.count("settb=AVTB") == 2
    assert video_filter.count("setpts=PTS-STARTPTS") == 2
