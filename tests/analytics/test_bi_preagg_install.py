"""Read/render and temp-directory install only; never touch a service manager."""
import importlib.util
import os
import pwd
from pathlib import Path

import pytest

pytestmark = [pytest.mark.domain_reporting]
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def installer():
    spec = importlib.util.spec_from_file_location(
        "bi_preagg_installer", ROOT / "scripts/envsetup/install-bi-preagg.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_units_render_system_level_and_never_contain_inline_secrets(installer):
    units = installer.render_units("/opt/tts-erp", "/etc/tts-erp/bi-preagg.env", "tts-erp")
    service = units["tts-erp-bi-preagg.service"]
    timer = units["tts-erp-bi-preagg.timer"]
    assert "User=tts-erp" in service and "Type=oneshot" in service
    assert "EnvironmentFile=/etc/tts-erp/bi-preagg.env" in service
    assert "ExecStart=/opt/tts-erp/.venv/bin/python -m tts_erp_v2.analytics.bi_preagg" in service
    assert "@REPO_ROOT@" not in service and "@PYTHON@" not in service
    assert "TTS_ERP_DB_URL=" not in service
    assert "OnCalendar=*:0/10" in timer and "Persistent=true" in timer
    assert "Unit=tts-erp-bi-preagg.service" in timer
    assert "WantedBy=timers.target" in timer
    # 独立 timer：不得把作业塞回现有调度器。
    assert "sync_worker" not in service and "sync_worker" not in timer


@pytest.mark.parametrize("path", ["relative/path", "/opt/repo%h", "/opt/repo\nExecStart=evil", "/opt/../repo", "/opt/repo with spaces"])
def test_systemd_interpolation_and_ambiguous_paths_fail_closed(installer, path):
    with pytest.raises(installer.InstallError, match="ABSOLUTE_SIMPLE_PATH_REQUIRED"):
        installer.render_units(path, "/etc/tts-erp/bi-preagg.env", "tts-erp")


def test_dry_run_writes_no_files_and_does_not_check_or_start_services(
    installer, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(installer, "check_files", lambda *a: pytest.fail("dry run inspected environment"))
    monkeypatch.setattr(installer, "install_units", lambda *a: pytest.fail("dry run installed units"))
    assert installer.main([
        "--repo", "/opt/tts-erp", "--env-file", "/etc/tts-erp/bi-preagg.env",
        "--service-user", "tts-erp", "--unit-dir", str(tmp_path / "units"), "--dry-run",
    ]) == 0
    out = capsys.readouterr().out
    assert "[Service]" in out and "[Timer]" in out
    assert list(tmp_path.iterdir()) == []


def test_install_is_atomic_idempotent_and_leaves_activation_manual(
    installer, tmp_path, monkeypatch
):
    monkeypatch.setattr(installer.os, "geteuid", lambda: 0)
    units = installer.render_units("/opt/tts-erp", "/etc/tts-erp/bi-preagg.env", "tts-erp")
    assert installer.install_units(units, tmp_path) == list(installer.UNIT_NAMES)
    targets = {name: tmp_path / name for name in installer.UNIT_NAMES}
    originals = {name: target.stat().st_mtime_ns for name, target in targets.items()}
    assert installer.install_units(units, tmp_path) == []
    for name, target in targets.items():
        assert target.read_text(encoding="utf-8") == units[name]
        assert target.stat().st_mtime_ns == originals[name]
        assert target.stat().st_mode & 0o777 == 0o644
    assert {path.name for path in tmp_path.iterdir()} == set(installer.UNIT_NAMES)


def test_check_requires_private_environment_file_without_reading_it(
    installer, tmp_path
):
    package = tmp_path / "tts_erp_v2/analytics"
    package.mkdir(parents=True)
    (package / "bi_preagg.py").write_text("")
    python = tmp_path / "python"
    python.write_text("TEST_non_executed_placeholder")
    python.chmod(0o700)
    env = tmp_path / "private.env"
    env.write_text("TEST_SECRET=never-read")
    user = pwd.getpwuid(os.getuid()).pw_name
    env.chmod(0o644)
    with pytest.raises(installer.InstallError, match="ENV_FILE_OWNER_PRIVATE_REQUIRED"):
        installer.check_files(tmp_path, env, user, python)
    env.chmod(0o600)
    installer.check_files(tmp_path, env, user, python)
