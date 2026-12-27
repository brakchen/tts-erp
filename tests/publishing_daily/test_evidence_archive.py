from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from tts_erp_v2.publishing.daily import client_cli, evidence_archive
from tts_erp_v2.publishing.daily.execution_client import (
    DurableJournal,
    ExecutionError,
    input_hash,
)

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


def _shared_image_bundle(
    path: Path, receipt_count: int = 1, attachment_count: int = 1, **overrides: object
) -> None:
    """Generate valid receipts without rewriting a private journal for every row."""
    digest = hashlib.sha256(PNG).hexdigest()
    image_path = f"attachments/{digest}.png"
    files = {image_path: PNG}
    records = []
    for index in range(receipt_count):
        receipt = {"actionId": f"TEST_{index}", "facts": {}}
        sha = input_hash(receipt)
        name = f"receipts/{sha}.json"
        record = {"reference": evidence_archive.PREFIX + sha, "sha256": sha}
        records.append({**record, "path": name})
        files[name] = json.dumps({**record, "receipt": receipt}).encode()
    manifest = {
        "schemaVersion": 1,
        "records": records,
        "attachments": [
            {"path": image_path, "sha256": digest, "provenance": "operator",
             "reference": records[index % receipt_count]["reference"]}
            for index in range(attachment_count)
        ],
        "files": {
            name: {"sizeBytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in files.items()
        },
        **overrides,
    }
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest))
        for name, data in files.items():
            bundle.writestr(name, data)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names = []
    read = zipfile.ZipFile.read

    def tracked_read(bundle: zipfile.ZipFile, name: str, pwd: bytes | None = None) -> bytes:
        names.append(name)
        return read(bundle, name, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "read", tracked_read)
    return names


def test_independent_limits_with_one_shared_image(tmp_path: Path, reads: list[str]) -> None:
    path = tmp_path / "TEST_shared.zip"
    _shared_image_bundle(path, 1000, 1000)
    verified = evidence_archive.verify(path)
    assert verified["receiptCount"] == verified["attachmentCount"] == 1000
    assert sum(name.startswith("attachments/") for name in reads) == 1


@pytest.mark.parametrize(("records", "attachments"), [(0, 0), (1001, 1), (1, 1001)])
def test_limits_apply_before_member_reads(
    tmp_path: Path, reads: list[str], records: int, attachments: int
) -> None:
    path = tmp_path / "TEST_overflow.zip"
    _shared_image_bundle(path, records, attachments)
    with pytest.raises(ExecutionError, match="^EVIDENCE_SELECTION_INVALID$"):
        evidence_archive.verify(path)
    assert reads == ["manifest.json"]


@pytest.mark.parametrize("field", ["records", "attachments"])
@pytest.mark.parametrize("invalid", [None, {}, "TEST", [False], [{}], [{"path": 123}]])
def test_invalid_manifest_shapes_fail_before_member_reads(
    tmp_path: Path, reads: list[str], field: str, invalid: object
) -> None:
    path = tmp_path / "TEST_invalid.zip"
    _shared_image_bundle(path, **{field: invalid})
    with pytest.raises(ExecutionError, match="^EVIDENCE_ARCHIVE_INVALID$"):
        evidence_archive.verify(path)
    assert reads == ["manifest.json"]


def test_shared_image_checks_every_declared_digest(tmp_path: Path) -> None:
    path = tmp_path / "TEST_shared.zip"
    _shared_image_bundle(path, attachment_count=2)
    with zipfile.ZipFile(path) as bundle:
        files = {name: bundle.read(name) for name in bundle.namelist()}
    manifest = json.loads(files["manifest.json"])
    manifest["attachments"][1]["sha256"] = "0" * 64
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
    with pytest.raises(ExecutionError, match="^EVIDENCE_ATTACHMENT_HASH_MISMATCH$"):
        evidence_archive.verify(path)


def test_cli_archive_and_verify_need_no_api_credentials(tmp_path, monkeypatch, capsys):
    journal, ref = observation(tmp_path)
    for key in ("TTS_ERP_URL", "TTS_ERP_EXECUTOR_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    output = tmp_path / "cli.zip"
    assert client_cli.main(["--journal", str(journal.path), "archive-evidence", "--ref", ref, "--output", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["receiptCount"] == 1
    assert client_cli.main(["verify-evidence", "--archive", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
