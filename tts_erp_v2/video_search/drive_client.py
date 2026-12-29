from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3

import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials

_SUMMARY_FILE_ID = "1B8aePFO9iyr8nekzTq2-xSl7rOTR6veQ"
_FILE_ID = re.compile(r"[A-Za-z0-9_-]{10,100}")


class DriveNotFoundError(ValueError):
    pass


class DriveConflictError(ValueError):
    pass


class DriveAuthorizationError(RuntimeError):
    pass


class DriveUnavailableError(RuntimeError):
    pass


def _authorized_session():
    path = os.environ.get("TTS_ERP_DRIVE_OAUTH_DB", "/var/lib/tts-drive-oauth/oauth.sqlite")
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
            row = conn.execute("SELECT data FROM settings WHERE id=1").fetchone()
        if row is None:
            raise DriveUnavailableError
        data = json.loads(row[0])
        grant = data["grant"]
        client = data["client"]
        return AuthorizedSession(Credentials(
            None,
            refresh_token=grant["refresh_token"],
            client_id=client["client_id"],
            client_secret=client["client_secret"],
            token_uri="https://oauth2.googleapis.com/token",
            scopes=[grant["scope"]],
        ))
    except (sqlite3.Error, KeyError, TypeError, ValueError, GoogleAuthError) as exc:
        raise DriveUnavailableError from exc


class DriveClient:
    def __init__(self, session=None):
        self.session = session or _authorized_session()
        self.summary_id = os.environ.get("TTS_ERP_DRIVE_SUMMARY_ID", _SUMMARY_FILE_ID)

    def _get(self, url: str, **kwargs):
        try:
            response = self.session.get(url, timeout=(5, 30), **kwargs)
        except (requests.RequestException, GoogleAuthError) as exc:
            raise DriveUnavailableError from exc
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

    def create_share_link(self, aweme_id: str, author: str) -> dict:
        authors = self._rows(self.summary_id)
        indexes = [row for row in authors if row.get("博主") == author and row.get("明细索引文件ID")]
        if not indexes:
            raise DriveNotFoundError(author)
        detail_ids = {row["明细索引文件ID"] for row in indexes}
        if len(detail_ids) != 1:
            raise DriveConflictError(author)
        detail_id = detail_ids.pop()
        if not _FILE_ID.fullmatch(detail_id):
            raise DriveConflictError(author)
        matches = [row for row in self._rows(detail_id) if row.get("作品ID") == aweme_id]
        if not matches:
            raise DriveNotFoundError(aweme_id)
        if len(matches) != 1:
            raise DriveConflictError(aweme_id)
        file_id = matches[0].get("Drive文件ID", "")
        if not _FILE_ID.fullmatch(file_id):
            raise DriveConflictError(aweme_id)
        try:
            metadata = self._get(
                f"https://www.googleapis.com/drive/v3/files/{file_id}",
                params={"fields": "id,name,webViewLink,capabilities,permissions(type,role)"},
            ).json()
        except ValueError as exc:
            raise DriveUnavailableError from exc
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
