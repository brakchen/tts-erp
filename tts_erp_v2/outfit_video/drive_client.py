from __future__ import annotations

import os
import re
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

    def upload_resumable(
        self, path: Path, *, file_id: str, name: str, content_type: str
    ) -> dict:
        parent_id = os.environ.get("GOOGLE_DRIVE_DELIVERY_PARENT_ID", "").strip()
        if not parent_id:
            raise DriveUnavailableError("GOOGLE_DRIVE_DELIVERY_PARENT_ID")
        total = path.stat().st_size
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
            headers={
                "X-Upload-Content-Type": content_type,
                "X-Upload-Content-Length": str(total),
            },
        )
        if response.status_code != 200:
            raise DriveUnavailableError
        session_uri = response.headers.get("Location")
        if not session_uri:
            raise DriveUnavailableError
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
                    continue
                if uploaded.status_code not in {200, 201}:
                    raise DriveUnavailableError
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

    def open_content(self, file_id: str):
        if not _FILE_ID.fullmatch(file_id):
            raise DriveNotFoundError(file_id)
        response = self._request(
            "GET",
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"alt": "media", "supportsAllDrives": "true"},
            stream=True,
        )
        if response.status_code != 200:
            raise DriveUnavailableError
        return response
