from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
from threading import Lock
from urllib.parse import urlsplit

import requests
from google.auth.exceptions import GoogleAuthError, RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

_SUMMARY_FILE_ID = "1B8aePFO9iyr8nekzTq2-xSl7rOTR6veQ"
_FILE_ID = re.compile(r"[A-Za-z0-9_-]{10,100}")
_THUMBNAIL_TYPES = {"image/jpeg", "image/png", "image/webp"}
_MAX_THUMBNAIL_BYTES = 5 * 1024 * 1024
_CREDENTIALS: Credentials | None = None
_CREDENTIALS_LOCK = Lock()


class DriveNotFoundError(ValueError):
    pass


class DriveConflictError(ValueError):
    pass


class DriveAuthorizationError(RuntimeError):
    pass


class DriveUnavailableError(RuntimeError):
    pass


def _credentials() -> Credentials:
    global _CREDENTIALS
    with _CREDENTIALS_LOCK:
        if _CREDENTIALS is not None and _CREDENTIALS.valid:
            return _CREDENTIALS
        path = os.environ.get("TTS_ERP_DRIVE_OAUTH_DB", "/var/lib/tts-drive-oauth/oauth.sqlite")
        try:
            with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
                row = conn.execute("SELECT data FROM settings WHERE id=1").fetchone()
            if row is None:
                raise DriveUnavailableError
            data = json.loads(row[0])
            grant = data["grant"]
            client = data["client"]
            credentials = Credentials(
                None,
                refresh_token=grant["refresh_token"],
                client_id=client["client_id"],
                client_secret=client["client_secret"],
                token_uri="https://oauth2.googleapis.com/token",
                scopes=[grant["scope"]],
            )
            credentials.refresh(Request())
        except RefreshError as exc:
            raise DriveAuthorizationError from exc
        except (sqlite3.Error, KeyError, TypeError, ValueError, GoogleAuthError) as exc:
            raise DriveUnavailableError from exc
        _CREDENTIALS = credentials
        return credentials


def _authorized_session() -> AuthorizedSession:
    return AuthorizedSession(_credentials())


class DriveClient:
    def __init__(self, session=None):
        self.session = session or _authorized_session()
        self.summary_id = os.environ.get("TTS_ERP_DRIVE_SUMMARY_ID", _SUMMARY_FILE_ID)

    def _get(self, url: str, **kwargs):
        try:
            response = self.session.get(url, timeout=(5, 30), **kwargs)
        except RefreshError as exc:
            raise DriveAuthorizationError from exc
        except (requests.RequestException, GoogleAuthError) as exc:
            raise DriveUnavailableError from exc
        if response.status_code == 403:
            raise DriveAuthorizationError(url)
        if response.status_code == 404:
            raise DriveNotFoundError(url)
        if response.status_code != 200:
            raise DriveUnavailableError
        return response

    def _rows(self, file_id: str) -> list[dict[str, str]]:
        response = self._get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"alt": "media"},
        )
        try:
            return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
        except (UnicodeError, csv.Error) as exc:
            raise DriveUnavailableError from exc

    def thumbnail(self, file_id: str) -> tuple[bytes, str]:
        if not file_id:
            raise DriveNotFoundError(file_id)
        if not _FILE_ID.fullmatch(file_id):
            raise DriveConflictError(file_id)
        response = self._get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "thumbnailLink"},
        )
        try:
            metadata = response.json()
        except ValueError as exc:
            raise DriveUnavailableError from exc
        if not isinstance(metadata, dict):
            raise DriveUnavailableError(file_id)
        url = metadata.get("thumbnailLink")
        if not isinstance(url, str) or not url:
            raise DriveNotFoundError(file_id)
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise DriveUnavailableError from exc
        hostname = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or not (hostname == "googleusercontent.com" or hostname.endswith(".googleusercontent.com"))
        ):
            raise DriveUnavailableError(url)
        response = self._get(url, allow_redirects=False)
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if (
            content_type not in _THUMBNAIL_TYPES
            or not response.content
            or len(response.content) > _MAX_THUMBNAIL_BYTES
        ):
            raise DriveUnavailableError(url)
        return response.content, content_type

    def create_share_link(self, aweme_id: str, file_id: str) -> dict:
        if not file_id:
            raise DriveNotFoundError(aweme_id)
        if not _FILE_ID.fullmatch(file_id):
            raise DriveConflictError(aweme_id)
        response = self._get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "id,name,webViewLink,capabilities,permissions(type,role)"},
        )
        try:
            metadata = response.json()
        except ValueError as exc:
            raise DriveUnavailableError from exc
        if not isinstance(metadata, dict):
            raise DriveUnavailableError(file_id)
        if metadata.get("capabilities", {}).get("canShare") is not True:
            raise DriveAuthorizationError(aweme_id)
        public = any(
            item.get("type") == "anyone" and item.get("role") == "reader"
            for item in metadata.get("permissions", [])
        )
        if not public:
            try:
                response = self.session.post(
                    f"https://www.googleapis.com/drive/v3/files/{file_id}/permissions",
                    json={"type": "anyone", "role": "reader"},
                    timeout=(5, 30),
                )
            except (requests.RequestException, GoogleAuthError) as exc:
                raise DriveUnavailableError from exc
            if response.status_code == 403:
                raise DriveAuthorizationError(aweme_id)
            if response.status_code != 200:
                raise DriveUnavailableError
        return {
            "awemeId": aweme_id,
            "driveUrl": metadata.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view",
            "permissionCreated": not public,
        }
