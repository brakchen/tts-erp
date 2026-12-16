from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from tts_erp_v2.publishing.daily.execution_client import DurableJournal

pytestmark = [pytest.mark.domain_publishing, pytest.mark.layer_unit]


def run_cli(*arguments):
    env = {key: value for key, value in os.environ.items()
           if key not in {"TTS_ERP_URL", "TTS_ERP_EXECUTOR_TOKEN"}}
    return subprocess.run(
        [sys.executable, "-m", "tts_erp_v2.publishing.daily.client_cli", *arguments],
        check=False, capture_output=True, text=True, encoding="utf-8", timeout=15, env=env,
    )


def test_cli_starts_and_exposes_executor_commands_without_network_configuration():
    result = run_cli("--help")
    assert result.returncode == 0, result.stderr
    assert all(command in result.stdout for command in ("manifest", "recover", "execute", "export-evidence"))


def test_cli_exports_original_observation_without_api_credentials(tmp_path):
    path = tmp_path / "private-receipts.json"
    journal = DurableJournal(path)
    observed = {"kind": "TEST_phone_state", "facts": {"captchaVisible": True}}
    reference = journal.save_evidence(observed)
    result = run_cli("--journal", str(path), "export-evidence", "--ref", reference)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["receipt"] == observed


def test_cli_evidence_export_requires_journal_without_creating_api_client():
    result = run_cli("export-evidence", "--ref", "urn:sha256:missing")
    assert result.returncode == 2
    assert json.loads(result.stdout) == {"error": {"code": "JOURNAL_REQUIRED"}}
