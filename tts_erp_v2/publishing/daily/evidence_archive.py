"""Portable, hash-verifiable observations; private execution journals stay local.

Archives use Python zipfile/hashlib (PSF stdlib). Hashes prove byte integrity,
not platform truth or a digital signature. Never extract untrusted ZIP paths.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from .execution_client import DurableJournal, ExecutionError, input_hash

PREFIX = "urn:tts-daily:evidence:sha256:"
MAX_FILE = 25 * 1024 * 1024
MAX_TOTAL = 100 * 1024 * 1024
MAX_RECORDS = 1000


def _sensitive(key: str) -> bool:
    key = re.sub(r"[^a-z]", "", key.lower())
    return key in {"authorization", "cookie", "setcookie", "credential", "credentials", "secret"} or key.endswith(("token", "password", "apikey", "secret"))


def _secret_values(journal: DurableJournal) -> set[str]:
    values = {os.environ[name] for name in ("TTS_ERP_EXECUTOR_TOKEN",)
              if os.environ.get(name)}
    def collect(value: Any, secret: bool = False) -> None:
        if isinstance(value, str) and secret:
            values.add(value)
        elif isinstance(value, dict):
            for key, item in value.items():
                collect(item, secret or _sensitive(key) or key in {"sessions", "sessionTokens"})
        elif isinstance(value, list):
            for item in value:
                collect(item, secret)
    with journal.transaction() as data:
        collect(data)
    return values - {""}


def _assert_public(value: Any, secrets: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if _sensitive(key):
                raise ExecutionError("EVIDENCE_CONTAINS_SECRET")
            _assert_public(item, secrets)
    elif isinstance(value, list):
        for item in value:
            _assert_public(item, secrets)
    elif isinstance(value, str) and (
        re.search(r"\bBearer\s+\S+", value, re.IGNORECASE)
        or any(secret in value if len(secret) >= 8 else secret == value for secret in secrets)
    ):
        raise ExecutionError("EVIDENCE_CONTAINS_SECRET")


def export_receipt(journal: DurableJournal, reference: str) -> dict[str, Any]:
    if not re.fullmatch(re.escape(PREFIX) + r"[a-f0-9]{64}", reference):
        raise ExecutionError("EVIDENCE_REFERENCE_INVALID")
    record = journal.export_evidence(reference)
    if record["sha256"] != reference[len(PREFIX):]:
        raise ExecutionError("EVIDENCE_REFERENCE_HASH_MISMATCH")
    _assert_public(record, _secret_values(journal))
    return record


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _image(path: Path, root: Path, expected: str, secrets: set[str], remaining: int) -> tuple[bytes, str]:
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ExecutionError("EVIDENCE_ATTACHMENT_OUTSIDE_ROOT")
    if resolved.stat().st_size > MAX_FILE:
        raise ExecutionError("EVIDENCE_ATTACHMENT_TOO_LARGE")
    if resolved.stat().st_size > remaining:
        raise ExecutionError("EVIDENCE_ARCHIVE_TOO_LARGE")
    with resolved.open("rb") as stream:
        content = stream.read(min(MAX_FILE, remaining) + 1)
    if len(content) > remaining:
        raise ExecutionError("EVIDENCE_ARCHIVE_TOO_LARGE")
    if len(content) > MAX_FILE or hashlib.sha256(content).hexdigest() != expected:
        raise ExecutionError("EVIDENCE_ATTACHMENT_HASH_MISMATCH")
    suffix = resolved.suffix.lower()
    image_format = (
        suffix == ".png" and content.startswith(b"\x89PNG\r\n\x1a\n")
        or suffix in {".jpg", ".jpeg"} and content.startswith(b"\xff\xd8") and content.endswith(b"\xff\xd9")
        or suffix == ".webp" and content.startswith(b"RIFF") and content[8:12] == b"WEBP"
    )
    if not image_format:
        raise ExecutionError("EVIDENCE_ATTACHMENT_NOT_IMAGE")
    if any(secret.encode() in content for secret in secrets if len(secret) >= 8):
        raise ExecutionError("EVIDENCE_CONTAINS_SECRET")
    return content, suffix


def archive(journal: DurableJournal, references: list[str], output: Path, *,
            evidence_root: Path | None = None, attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if not references or len(references) > MAX_RECORDS:
        raise ExecutionError("EVIDENCE_SELECTION_INVALID")
    secrets = _secret_values(journal)
    files, index, selected = {}, [], set(references)
    total = 0
    declarations: list[dict[str, Any]] = []
    for reference in sorted(selected):
        record = export_receipt(journal, reference)
        name = "receipts/" + record["sha256"] + ".json"
        files[name] = _json(record)
        total += len(files[name])
        if len(files[name]) > MAX_FILE or total > MAX_TOTAL:
            raise ExecutionError("EVIDENCE_ARCHIVE_TOO_LARGE")
        index.append({"reference": record["reference"], "path": name, "sha256": record["sha256"]})
        declared = record["receipt"].get("facts", {}).get("attachments", [])
        if not isinstance(declared, list):
            raise ExecutionError("EVIDENCE_ATTACHMENTS_INVALID")
        if any(not isinstance(item, dict) for item in declared):
            raise ExecutionError("EVIDENCE_ATTACHMENTS_INVALID")
        declarations += [{**item, "reference": record["reference"], "provenance": "receipt"} for item in declared]
    if attachments is not None and (not isinstance(attachments, list) or any(not isinstance(item, dict) for item in attachments)):
        raise ExecutionError("EVIDENCE_ATTACHMENTS_INVALID")
    declarations += [{**item, "provenance": "operator"} for item in attachments or []]
    if len(declarations) > MAX_RECORDS:
        raise ExecutionError("EVIDENCE_SELECTION_INVALID")
    if declarations and evidence_root is None:
        raise ExecutionError("EVIDENCE_ROOT_REQUIRED")
    root = evidence_root.resolve(strict=True) if evidence_root else None
    attachment_index = []
    for item in declarations:
        if not isinstance(item.get("reference"), str) or item["reference"] not in selected or not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"]):
            raise ExecutionError("EVIDENCE_ATTACHMENT_REFERENCE_INVALID")
        _assert_public(item, secrets)
        if not isinstance(item.get("path"), str):
            raise ExecutionError("EVIDENCE_ATTACHMENT_PATH_NOT_ABSOLUTE")
        path = Path(item["path"])
        if not path.is_absolute():
            raise ExecutionError("EVIDENCE_ATTACHMENT_PATH_NOT_ABSOLUTE")
        assert root is not None
        content, suffix = _image(path, root, item["sha256"], secrets, MAX_TOTAL - total)
        name = "attachments/" + item["sha256"] + suffix
        if name not in files:
            total += len(content)
        if total > MAX_TOTAL:
            raise ExecutionError("EVIDENCE_ARCHIVE_TOO_LARGE")
        files[name] = content
        attachment_index.append({"reference": item["reference"], "path": name,
            "sha256": item["sha256"], "provenance": item["provenance"]})
    manifest = {"schemaVersion": 1, "records": index, "attachments": attachment_index,
        "files": {name: {"sha256": hashlib.sha256(content).hexdigest(), "sizeBytes": len(content)}
                  for name, content in sorted(files.items())}}
    files["manifest.json"] = _json(manifest)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name, content in sorted(files.items()):
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            bundle.writestr(info, content)
    content = buffer.getvalue()
    output = output.absolute()
    if output.is_symlink() or output.resolve() == journal.path:
        raise ExecutionError("EVIDENCE_OUTPUT_INVALID")
    if output.exists():
        if output.read_bytes() != content:
            raise ExecutionError("EVIDENCE_ARCHIVE_EXISTS_CHANGED")
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".evidence-", dir=output.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            # Atomic no-clobber publication, same filesystem on Windows/Linux.
            os.link(temporary, output)
        except FileExistsError as error:
            raise ExecutionError("EVIDENCE_ARCHIVE_EXISTS_CHANGED") from error
        finally:
            temporary.unlink(missing_ok=True)
    return {"archive": str(output), "sha256": hashlib.sha256(content).hexdigest(),
            "receiptCount": len(selected), "attachmentCount": len(attachment_index)}


def _check_selection(manifest: dict[str, Any]) -> None:
    records, attachments = manifest["records"], manifest["attachments"]
    if not isinstance(records, list) or not isinstance(attachments, list):
        raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")
    if not 1 <= len(records) <= MAX_RECORDS or len(attachments) > MAX_RECORDS:
        raise ExecutionError("EVIDENCE_SELECTION_INVALID")
    common = ("path", "reference", "sha256")
    for entries, keys in ((records, common), (attachments, (*common, "provenance"))):
        for entry in entries:
            if not isinstance(entry, dict) or not all(isinstance(entry.get(key), str) for key in keys):
                raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")


def verify(path: Path) -> dict[str, Any]:
    """Validate members in memory, never extract paths supplied by an archive."""
    try:
        with zipfile.ZipFile(path) as bundle:
            infos = bundle.infolist()
            names = [item.filename for item in infos]
            if len(names) != len(set(names)) or len(names) > MAX_RECORDS * 2 + 1:
                raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")
            if sum(item.file_size for item in infos) > MAX_TOTAL + MAX_FILE:
                raise ExecutionError("EVIDENCE_ARCHIVE_TOO_LARGE")
            for item in infos:
                member = PurePosixPath(item.filename)
                if member.is_absolute() or ".." in member.parts or "\\" in item.filename or item.file_size > MAX_FILE:
                    raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")
            manifest = json.loads(bundle.read("manifest.json"))
            if (
                manifest["schemaVersion"] != 1
                or not isinstance(manifest["files"], dict)
                or set(names) != set(manifest["files"]) | {"manifest.json"}
            ):
                raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")
            _check_selection(manifest)
            _assert_public(manifest, set())
            for name, expected in manifest["files"].items():
                content = bundle.read(name)
                if len(content) != expected["sizeBytes"] or hashlib.sha256(content).hexdigest() != expected["sha256"]:
                    raise ExecutionError("EVIDENCE_ARCHIVE_HASH_MISMATCH")
            refs, covered, receipts = set(), set(), {}
            for entry in manifest["records"]:
                record = json.loads(bundle.read(entry["path"]))
                digest = input_hash(record["receipt"])
                if not (digest == record["sha256"] == entry["sha256"] and record["reference"] == entry["reference"] == PREFIX + digest):
                    raise ExecutionError("EVIDENCE_REFERENCE_HASH_MISMATCH")
                _assert_public(record, set())
                if entry["path"] != "receipts/" + digest + ".json" or record["reference"] in refs:
                    raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")
                covered.add(entry["path"])
                refs.add(record["reference"])
                receipts[record["reference"]] = record["receipt"]
            for entry in manifest["attachments"]:
                if entry["reference"] not in refs or entry["provenance"] not in {"receipt", "operator"}:
                    raise ExecutionError("EVIDENCE_ATTACHMENT_REFERENCE_INVALID")
                # The file table was checked against the bytes once, even for shared images.
                if manifest["files"][entry["path"]]["sha256"] != entry["sha256"]:
                    raise ExecutionError("EVIDENCE_ATTACHMENT_HASH_MISMATCH")
                suffix = PurePosixPath(entry["path"]).suffix
                if suffix not in {".png", ".jpg", ".jpeg", ".webp"} or entry["path"] != "attachments/" + entry["sha256"] + suffix:
                    raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")
                if entry["provenance"] == "receipt" and not any(
                    item.get("sha256") == entry["sha256"] for item in receipts[entry["reference"]].get("facts", {}).get("attachments", [])
                ):
                    raise ExecutionError("EVIDENCE_ATTACHMENT_REFERENCE_INVALID")
                covered.add(entry["path"])
            if covered != set(manifest["files"]):
                raise ExecutionError("EVIDENCE_ARCHIVE_INVALID")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return {"ok": True, "sha256": digest, "receiptCount": len(refs),
                "attachmentCount": len(manifest["attachments"])}
    except (OSError, KeyError, ValueError, TypeError, zipfile.BadZipFile) as error:
        raise ExecutionError("EVIDENCE_ARCHIVE_INVALID") from error
