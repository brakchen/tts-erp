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


def test_lookup_saved_no_write(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    from unittest.mock import Mock

    from tts_erp_v2.publishing.daily import client_cli
    from tts_erp_v2.publishing.daily.evidence_archive import export_receipt

    from .test_execution_client import action

    result = json.loads(Path(__file__).with_name("TEST_display_receipt.json").read_text())
    journal = DurableJournal(tmp_path / "journal.json")
    original = action(input={"deviceSerial": "TEST01", "executionMode": "inventory_v2",
                              "publicationMarker": result["publicationMarker"], "expectedAccount": "one"})
    identity = original["actionId"]
    with journal.transaction() as data:
        data["actions"][identity] = {"action": original}
        data["steps"][identity + ":1:prepare"] = {"status": "finished", "result": {"runId": "TEST_run"}}
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"legacyPhoneRoot": str(tmp_path)}))
    args = ["--journal", str(journal.path), "lookup-proof", "--action-id", identity, "--config", str(config)]
    api = Mock()
    api.lookup_saved_proof.return_value = result
    load = Mock(return_value=api)
    monkeypatch.setattr(client_cli, "_lookup_api", load)
    monkeypatch.setattr(client_cli, "ExecutionClient", Mock(side_effect=AssertionError("no ERP requests")))
    monkeypatch.setattr(sys.stdout.__class__, "reconfigure", lambda *a, **kw: None, raising=False)
    assert client_cli.main(args) == 0
    load.assert_not_called()
    assert client_cli.main([*args, "--live"]) == 0
    api.lookup_saved_proof.assert_called_once_with("TEST01", "TEST_run", expected_account="one",
                                                   publication_marker=result["publicationMarker"])
    assert export_receipt(journal, result["evidenceRefs"][0])["receipt"] == result["platformProof"]
    assert "TEST_run" not in capsys.readouterr().out
    api.lookup_saved_proof.return_value = dict(result, runId="wrong")
    assert client_cli.main([*args, "--live"]) == 2
