"""Read/render and temp-directory install only; never touch a service manager."""
import importlib.util
import os
from pathlib import Path
import pwd

import pytest

pytestmark = [pytest.mark.domain_api]
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def installer():
    spec = importlib.util.spec_from_file_location("daily_notification_installer", ROOT / "scripts/envsetup/install-daily-notifications.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_unit_render_is_system_level_and_never_contains_inline_secrets(installer):
    unit = installer.render_unit("/opt/tts-erp", "/etc/tts-erp/notifications.env", "tts-erp")
    assert "User=tts-erp" in unit and "WantedBy=multi-user.target" in unit
    assert "EnvironmentFile=/etc/tts-erp/notifications.env" in unit
    assert "ExecStart=/opt/tts-erp/.venv/bin/python -m tts_erp_v2.publishing.daily.notifications" in unit
    assert "--health-file /run/tts-erp-daily-notifications/health.json" in unit
    assert "Restart=on-failure" in unit and "RuntimeDirectory=tts-erp-daily-notifications" in unit
    assert "TTS_ERP_FERNET_KEY=" not in unit and "@REPO_ROOT@" not in unit


@pytest.mark.parametrize("path", ["relative/path", "/opt/repo%h", "/opt/repo\nExecStart=evil", "/opt/../repo", "/opt/repo with spaces"])
def test_systemd_interpolation_and_ambiguous_paths_fail_closed(installer, path):
    with pytest.raises(installer.InstallError, match="ABSOLUTE_SIMPLE_PATH_REQUIRED"):
        installer.render_unit(path, "/etc/tts-erp.env", "tts-erp")


def test_dry_run_writes_no_files_and_does_not_check_or_start_services(installer, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(installer, "check_files", lambda *a: pytest.fail("dry run inspected environment"))
    monkeypatch.setattr(installer, "install_unit", lambda *a: pytest.fail("dry run installed service"))
    assert installer.main(["--repo", "/opt/tts-erp", "--env-file", "/etc/tts-erp.env",
        "--service-user", "tts-erp", "--unit-dir", str(tmp_path / "units"), "--dry-run"]) == 0
    assert "[Service]" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_install_is_atomic_idempotent_and_leaves_activation_manual(installer, tmp_path, monkeypatch):
    monkeypatch.setattr(installer.os, "geteuid", lambda: 0)
    unit = installer.render_unit("/opt/tts-erp", "/etc/tts-erp.env", "tts-erp")
    assert installer.install_unit(unit, tmp_path) is True
    target = tmp_path / installer.UNIT_NAME
    original = target.stat().st_mtime_ns
    assert installer.install_unit(unit, tmp_path) is False
    assert target.read_text() == unit and target.stat().st_mtime_ns == original
    assert target.stat().st_mode & 0o777 == 0o644
    assert list(tmp_path.iterdir()) == [target]


def test_check_requires_private_environment_file_without_reading_it(installer, tmp_path):
    package = tmp_path / "tts_erp_v2/publishing/daily"
    package.mkdir(parents=True)
    (package / "notifications.py").write_text("")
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
