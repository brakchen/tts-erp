from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests
from google.auth.exceptions import GoogleAuthError

from tts_erp_v2.video_search.drive_client import (
    DriveAuthorizationError,
    DriveClient,
    DriveNotFoundError,
    DriveUnavailableError,
)

_FILE_ID = re.compile(r"[A-Za-z0-9_-]{10,100}")
_CHUNK_BYTES = 8 * 1024 * 1024
_METADATA_FIELDS = (
    "id,driveId,size,sha256Checksum,md5Checksum,trashed,capabilities,webViewLink"
)


class GoogleDriveDeliveryClient:
    def __init__(self, session: Any = None) -> None:
        self.session = session or DriveClient().session

    def _request(self, method: str, url: str, **kwargs: Any):
        try:
            response = self.session.request(method, url, timeout=(5, 60), **kwargs)
        except (requests.RequestException, GoogleAuthError) as exc:
            raise DriveUnavailableError from exc
        if response.status_code == 403:
            raise DriveAuthorizationError(url)
        if response.status_code == 404:
            raise DriveNotFoundError(url)
        return response

    @staticmethod
    def _json(response: Any) -> dict:
        try:
            value = response.json()
        except ValueError as exc:
            raise DriveUnavailableError from exc
        if not isinstance(value, dict):
            raise DriveUnavailableError
        return value

    def generate_id(self) -> str:
        response = self._request(
            "GET",
            "https://www.googleapis.com/drive/v3/files/generateIds",
            params={"count": 1},
        )
        if response.status_code != 200:
            raise DriveUnavailableError
        ids = self._json(response).get("ids")
        if not isinstance(ids, list) or len(ids) != 1 or not _FILE_ID.fullmatch(ids[0]):
            raise DriveUnavailableError
        return ids[0]

    def _start_resumable(self, *, file_id: str, name: str, content_type: str) -> str:
        parent_id = os.environ.get("GOOGLE_DRIVE_DELIVERY_PARENT_ID", "").strip()
        if not parent_id:
            raise DriveUnavailableError("GOOGLE_DRIVE_DELIVERY_PARENT_ID")
        response = self._request(
            "POST",
            "https://www.googleapis.com/upload/drive/v3/files",
            params={"uploadType": "resumable", "supportsAllDrives": "true"},
            json={
                "id": file_id,
                "name": name,
                "mimeType": content_type,
                "parents": [parent_id],
                "appProperties": {"source": "tts-erp-outfit-video"},
            },
            headers={"X-Upload-Content-Type": content_type},
        )
        if response.status_code != 200:
            raise DriveUnavailableError
        session_uri = response.headers.get("Location")
        if not session_uri:
            raise DriveUnavailableError
        return session_uri

    def open_upload(self, *, file_id: str, name: str, content_type: str):
        return ResumableDriveWriter(
            self,
            self._start_resumable(
                file_id=file_id, name=name, content_type=content_type
            ),
            content_type,
        )

    def upload_resumable(
        self,
        path: Path,
        *,
        file_id: str,
        name: str,
        content_type: str,
        on_chunk: Callable[[], None] | None = None,
    ) -> dict:
        total = path.stat().st_size
        session_uri = self._start_resumable(
            file_id=file_id, name=name, content_type=content_type
        )
        with path.open("rb") as stream:
            offset = 0
            while offset < total:
                chunk = stream.read(_CHUNK_BYTES)
                end = offset + len(chunk) - 1
                uploaded = self._request(
                    "PUT",
                    session_uri,
                    data=chunk,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{total}",
                        "Content-Type": content_type,
                    },
                )
                if uploaded.status_code == 308:
                    offset = end + 1
                    if on_chunk:
                        on_chunk()
                    continue
                if uploaded.status_code not in {200, 201}:
                    raise DriveUnavailableError
                if on_chunk:
                    on_chunk()
                return self._json(uploaded)
        raise DriveUnavailableError

    def metadata(self, file_id: str) -> dict:
        if not _FILE_ID.fullmatch(file_id):
            raise DriveNotFoundError(file_id)
        response = self._request(
            "GET",
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": _METADATA_FIELDS, "supportsAllDrives": "true"},
        )
        if response.status_code != 200:
            raise DriveUnavailableError
        return self._json(response)

    def open_content(self, file_id: str, *, range_header: str | None = None):
        if not _FILE_ID.fullmatch(file_id):
            raise DriveNotFoundError(file_id)
        response = self._request(
            "GET",
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"alt": "media", "supportsAllDrives": "true"},
            headers={"Range": range_header} if range_header else {},
            stream=True,
        )
        if response.status_code not in {200, 206}:
            raise DriveUnavailableError
        return response


class ResumableDriveWriter:
    def __init__(
        self, client: GoogleDriveDeliveryClient, session_uri: str, content_type: str
    ) -> None:
        self.client = client
        self.session_uri = session_uri
        self.content_type = content_type
        self.position = 0
        self.buffer = bytearray()
        self.sha256 = hashlib.sha256()
        self.metadata: dict | None = None
        self.closed = False

    def tell(self) -> int:
        return self.position + len(self.buffer)

    def seekable(self) -> bool:
        return False

    def write(self, data: bytes) -> int:
        if self.closed:
            raise ValueError("DRIVE_UPLOAD_CLOSED")
        self.sha256.update(data)
        self.buffer.extend(data)
        while len(self.buffer) >= _CHUNK_BYTES:
            self._flush(final=False)
        return len(data)

    def flush(self) -> None:
        while len(self.buffer) >= _CHUNK_BYTES:
            self._flush(final=False)

    def _flush(self, *, final: bool) -> None:
        if not self.buffer:
            if not final:
                return
            response = self.client._request(
                "PUT",
                self.session_uri,
                data=b"",
                headers={
                    "Content-Length": "0",
                    "Content-Range": f"bytes */{self.position}",
                    "Content-Type": self.content_type,
                },
            )
            if response.status_code not in {200, 201}:
                raise DriveUnavailableError
            self.metadata = self.client._json(response)
            return
        start = self.position
        chunk_size = min(len(self.buffer), _CHUNK_BYTES)
        end = start + chunk_size - 1
        total = self.tell()
        chunk = bytes(self.buffer[:chunk_size])
        response = self.client._request(
            "PUT",
            self.session_uri,
            data=chunk,
            headers={
                "Content-Length": str(chunk_size),
                "Content-Range": f"bytes {start}-{end}/{total if final else '*'}",
                "Content-Type": self.content_type,
            },
        )
        if response.status_code == 308 and not final:
            self.position = end + 1
            del self.buffer[:chunk_size]
            return
        if response.status_code not in {200, 201}:
            raise DriveUnavailableError
        self.position = end + 1
        del self.buffer[:chunk_size]
        self.metadata = self.client._json(response)

    def close(self) -> None:
        if self.closed:
            return
        self._flush(final=True)
        self.closed = True
