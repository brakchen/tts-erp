from __future__ import annotations

import hashlib
import json
import zipfile

import pytest

from tts_erp_v2.publishing.daily import client_cli, evidence_archive
from tts_erp_v2.publishing.daily.execution_client import DurableJournal, ExecutionError

pytestmark = [pytest.mark.domain_publishing, pytest.mark.layer_unit]
PNG = b"\x89PNG\r\n\x1a\n" + b"TEST image bytes"


def observation(tmp_path):
    journal = DurableJournal(tmp_path / "private/receipts.json")
    with journal.transaction() as data:
        data["sessions"] = {"TEST-session": "TEST-private-session-secret-long"}
        data["requests"]["TEST"] = {"body": {"sessionToken": "TEST-private-session-secret-long"}}
    ref = journal.save_evidence({"actionId": "TEST-action", "kind": "observation", "facts": {"deviceReady": True}})
    return journal, ref


def test_archive_preserves_hashes_and_excludes_private_journal_sections(tmp_path):
    journal, ref = observation(tmp_path)
    output = tmp_path / "handoff.zip"
    result = evidence_archive.archive(journal, [ref], output)
    assert evidence_archive.verify(output) == {"ok": True, "sha256": result["sha256"], "receiptCount": 1, "attachmentCount": 0}
    before = output.read_bytes()
    assert evidence_archive.archive(journal, [ref], output)["sha256"] == result["sha256"]
    assert output.read_bytes() == before
    with zipfile.ZipFile(output) as bundle:
        data = b"\n".join(bundle.read(name) for name in bundle.namelist())
    assert b"TEST-private-session-secret-long" not in data
    assert b"sessionToken" not in data and b'"requests"' not in data


@pytest.mark.parametrize("facts", [
    {"sessionToken": "TEST-secret"}, {"note": "Bearer TEST-secret"},
    {"note": "copied TEST-private-session-secret-long"}, {"api_key": "TEST-api-secret"},
])
def test_sensitive_observation_is_rejected_instead_of_redacted_under_original_hash(tmp_path, facts):
    journal, _ = observation(tmp_path)
    ref = journal.save_evidence({"facts": facts})
    with pytest.raises(ExecutionError, match="EVIDENCE_CONTAINS_SECRET"):
        evidence_archive.archive(journal, [ref], tmp_path / "must-not-exist.zip")
    assert not (tmp_path / "must-not-exist.zip").exists()


def test_receipt_and_operator_images_keep_distinct_provenance(tmp_path):
    journal, ref = observation(tmp_path)
    image = tmp_path / "shots/observation.png"
    image.parent.mkdir()
    image.write_bytes(PNG)
    declaration = {"path": str(image), "sha256": hashlib.sha256(PNG).hexdigest()}
    attached_ref = journal.save_evidence({"facts": {"attachments": [declaration]}})
    output = tmp_path / "images.zip"
    result = evidence_archive.archive(journal, [ref, attached_ref], output, evidence_root=image.parent,
        attachments=[{"reference": ref, **declaration}])
    assert result["attachmentCount"] == 2
    assert evidence_archive.verify(output)["ok"]
    with zipfile.ZipFile(output) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
    assert {item["provenance"] for item in manifest["attachments"]} == {"receipt", "operator"}


def test_attachment_path_escape_hash_change_and_journal_disguise_are_rejected(tmp_path):
    journal, ref = observation(tmp_path)
    root = tmp_path / "shots"
    root.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    item = {"reference": ref, "path": str(outside), "sha256": hashlib.sha256(PNG).hexdigest()}
    with pytest.raises(ExecutionError, match="OUTSIDE_ROOT"):
        evidence_archive.archive(journal, [ref], tmp_path / "bad.zip", evidence_root=root, attachments=[item])
    inside = root / "image.png"
    inside.write_bytes(PNG + b"changed")
    item["path"] = str(inside)
    with pytest.raises(ExecutionError, match="HASH_MISMATCH"):
        evidence_archive.archive(journal, [ref], tmp_path / "bad.zip", evidence_root=root, attachments=[item])
    inside.write_bytes(b'{"sessionToken":"secret"}')
    item["sha256"] = hashlib.sha256(inside.read_bytes()).hexdigest()
    with pytest.raises(ExecutionError, match="NOT_IMAGE"):
        evidence_archive.archive(journal, [ref], tmp_path / "bad.zip", evidence_root=root, attachments=[item])
    assert not (tmp_path / "bad.zip").exists()


def test_budget_stops_before_reading_the_next_image(tmp_path, monkeypatch):
    journal, ref = observation(tmp_path)
    image = tmp_path / "image.png"
    image.write_bytes(PNG)
    record = evidence_archive.export_receipt(journal, ref)
    record_size = len(evidence_archive._json(record))
    monkeypatch.setattr(evidence_archive, "MAX_TOTAL", record_size + len(PNG) - 1)
    original = type(image).open
    def guarded_open(path, *args, **kwargs):
        if path == image:
            raise AssertionError("over-budget image must not be read")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(type(image), "open", guarded_open)
    with pytest.raises(ExecutionError, match="ARCHIVE_TOO_LARGE"):
        evidence_archive.archive(journal, [ref], tmp_path / "bad.zip", evidence_root=tmp_path,
            attachments=[{"reference": ref, "path": str(image), "sha256": hashlib.sha256(PNG).hexdigest()}])


def test_verifier_detects_changed_receipt_even_when_outer_file_hash_is_updated(tmp_path):
    journal, ref = observation(tmp_path)
    original, altered = tmp_path / "original.zip", tmp_path / "altered.zip"
    evidence_archive.archive(journal, [ref], original)
    with zipfile.ZipFile(original) as bundle:
        files = {name: bundle.read(name) for name in bundle.namelist()}
    manifest = json.loads(files["manifest.json"])
    name = manifest["records"][0]["path"]
    receipt = json.loads(files[name])
    receipt["receipt"]["facts"]["deviceReady"] = False
    files[name] = json.dumps(receipt).encode()
    manifest["files"][name] = {"sha256": hashlib.sha256(files[name]).hexdigest(), "sizeBytes": len(files[name])}
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(altered, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    with pytest.raises(ExecutionError, match="REFERENCE_HASH_MISMATCH"):
        evidence_archive.verify(altered)


def test_cli_archive_and_verify_need_no_api_credentials(tmp_path, monkeypatch, capsys):
    journal, ref = observation(tmp_path)
    for key in ("TTS_ERP_URL", "TTS_ERP_EXECUTOR_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    output = tmp_path / "cli.zip"
    assert client_cli.main(["--journal", str(journal.path), "archive-evidence", "--ref", ref, "--output", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["receiptCount"] == 1
    assert client_cli.main(["verify-evidence", "--archive", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
