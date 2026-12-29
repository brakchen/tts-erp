from __future__ import annotations

from pathlib import Path


def test_video_encoder_install_supports_flags_supervision_and_create_checks() -> None:
    source = Path("scripts/envsetup/install-video-encoder.ps1").read_text(encoding="utf-8")

    assert "Alias('dry-run')" in source
    assert "[switch]$Check" in source
    assert source.count(":restart") == 2
    assert source.count("goto restart") == 2
    assert "timeout /t 5 /nobreak" in source
    assert "ReturnValue -ne 0" in source
