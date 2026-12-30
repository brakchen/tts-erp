"""Object storage, integrity checks and export paths for generated videos."""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from datetime import timedelta
from pathlib import Path
from typing import Any

from minio.commonconfig import CopySource

from tts_erp_v2.publishing.object_store import MinioVideoStore
from tts_erp_v2.storage.minio_client import MinioClient


class MediaError(RuntimeError):
    pass


def component(value: str) -> str:
    value = unicodedata.normalize("NFC", value).strip()
    value = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", value).strip(". ")[:90]
    if not value or value in {".", ".."}:
        raise MediaError("INVALID_EXPORT_NAME")
    return value


def archive_path(inputs: dict) -> str:
    style, sku, human = (
        component(inputs[k]) for k in ("style", "skuLabel", "humanName")
    )
    # The planner always writes archiveTemplateName. Historical jobs keep their
    # frozen inputs["archivePath"] and are never re-derived through this helper.
    template = component(inputs["archiveTemplateName"])
    return f"成果/{style}/模板{template}/{human}/{sku}/{style}_{sku}_{human}_{template}{inputs['clip']:02d}.mp4"


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


class ObjectStore:
    def __init__(self, client: MinioClient | None = None) -> None:
        self.client = client or MinioClient.from_env().with_bucket(
            os.environ.get("RUNNINGHUB_MINIO_BUCKET", "tts-erp-runninghub")
        )

    @property
    def bucket(self) -> str:
        return self.client.bucket

    def freeze(self, source: dict, key: str) -> dict:
        sdk = self.client._sdk
        self.client.ensure_bucket()
        original = sdk.stat_object(source["bucket"], source["objectKey"])
        if original.size != source["sizeBytes"]:
            raise MediaError("SOURCE_SIZE_CHANGED")
        sdk.copy_object(
            self.bucket,
            key,
            CopySource(source["bucket"], source["objectKey"], match_etag=original.etag),
        )
        frozen = self.client.stat(key)
        return {
            **source,
            "bucket": self.bucket,
            "objectKey": key,
            "etag": frozen["etag"],
        }

    def fetch(self, source: dict, destination: Path) -> str:
        bound = self.client.with_bucket(source["bucket"])
        return MinioVideoStore(bound, expected_bucket=bound.bucket).download(
            source["objectKey"], destination, source["etag"]
        )

    def put(self, path: Path, key: str) -> dict:
        self.client.ensure_bucket()
        self.client._sdk.fput_object(
            self.bucket, key, str(path), content_type="video/mp4"
        )
        return {"bucket": self.bucket, "objectKey": key, "sha256": sha256(path)}

    def url(self, bucket: str, key: str) -> str:
        return self.client.with_bucket(bucket).presign_get(key)[0]

    def presign_put(self, bucket: str, key: str) -> str:
        return self.client.with_bucket(bucket).presign_put(key, "text/vtt")

    def stat(self, bucket: str, key: str) -> dict:
        return self.client.with_bucket(bucket).stat(key)

    def get_bytes(self, bucket: str, key: str) -> bytes:
        return self.client.with_bucket(bucket).get_bytes(key)

    @property
    def default_expiry(self) -> timedelta:
        return self.client.default_expiry

    def fetch_artifact(self, artifact: Any, destination: Path) -> None:
        bound = self.client.with_bucket(artifact.bucket)
        stat = bound.stat(artifact.object_key)
        MinioVideoStore(bound, expected_bucket=bound.bucket).download(artifact.object_key, destination, stat["etag"])
        if sha256(destination) != artifact.sha256:
            raise MediaError("ARTIFACT_HASH_MISMATCH")
