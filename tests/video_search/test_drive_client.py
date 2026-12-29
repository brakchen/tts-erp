from __future__ import annotations

import importlib

import pytest


class _Response:
    def __init__(self, status_code, body, text="", headers=None):
        self.status_code = status_code
        self._body = body
        self.text = text
        self.content = text.encode()
        self.headers = headers or {}

    def json(self):
        return self._body


class _Session:
    def __init__(self, public=False):
        self.calls = []
        self.public = public

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url.endswith("/summary"):
            return _Response(200, None, "博主,明细索引文件ID\nTEST_author,detail-file-1\n")
        if url.endswith("/detail-file-1"):
            return _Response(200, None, "作品ID,Drive文件ID\n100000,drive-file-1\n")
        if url.endswith("/drive-file-1"):
            return _Response(200, {
                "id": "drive-file-1", "webViewLink": "https://drive.google.com/file/d/drive-file-1/view",
                "thumbnailLink": "https://lh3.googleusercontent.com/TEST",
                "capabilities": {"canShare": True},
                "permissions": [{"type": "anyone", "role": "reader"}] if self.public else [],
            })
        if url == "https://lh3.googleusercontent.com/TEST":
            return _Response(200, None, "TEST image", {"Content-Type": "image/jpeg"})
        raise AssertionError(url)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        assert url.endswith("/drive-file-1/permissions")
        return _Response(200, {"id": "permission-1"})


def test_drive_client_creates_one_public_link_from_the_author_index() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    session = _Session()
    client = module.DriveClient(session=session)

    result = client.create_share_link("100000", "drive-file-1")

    assert result == {
        "awemeId": "100000",
        "driveUrl": "https://drive.google.com/file/d/drive-file-1/view",
        "permissionCreated": True,
    }
    post = [call for call in session.calls if call[0] == "POST"]
    assert len(post) == 1
    assert post[0][2]["json"] == {"type": "anyone", "role": "reader"}


def test_drive_client_is_idempotent_for_an_existing_public_link() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    session = _Session(public=True)
    client = module.DriveClient(session=session)

    result = client.create_share_link("100000", "drive-file-1")

    assert result["permissionCreated"] is False
    assert not [call for call in session.calls if call[0] == "POST"]


def test_drive_client_reports_a_missing_file_id_without_downloading_indexes() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    session = _Session()
    client = module.DriveClient(session=session)

    with pytest.raises(module.DriveNotFoundError):
        client.create_share_link("100000", "")
    assert session.calls == []


def test_drive_client_reads_only_the_selected_file_metadata() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    session = _Session(public=True)
    client = module.DriveClient(session=session)

    result = client.create_share_link("100000", "drive-file-1")

    assert result["permissionCreated"] is False
    assert [call[1] for call in session.calls] == ["https://www.googleapis.com/drive/v3/files/drive-file-1"]


def test_drive_client_downloads_a_thumbnail() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    session = _Session()
    client = module.DriveClient(session=session)

    assert client.thumbnail("drive-file-1") == (b"TEST image", "image/jpeg")
    assert session.calls[-1][2]["allow_redirects"] is False


class _ThumbnailSession:
    def __init__(self, metadata, response=None):
        self.metadata = metadata
        self.response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if "googleapis.com" in url:
            return _Response(200, self.metadata)
        return self.response


def test_drive_client_requires_a_generated_thumbnail() -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    client = module.DriveClient(session=_ThumbnailSession({}))

    with pytest.raises(module.DriveNotFoundError):
        client.thumbnail("drive-file-1")


@pytest.mark.parametrize("url", [
    "http://lh3.googleusercontent.com/TEST",
    "https://example.com/TEST",
    "https://lh3.googleusercontent.com.evil.test/TEST",
    "https://user@lh3.googleusercontent.com/TEST",
    "https://lh3.googleusercontent.com:444/TEST",
])
def test_drive_client_rejects_untrusted_thumbnail_urls(url) -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    session = _ThumbnailSession({"thumbnailLink": url})
    client = module.DriveClient(session=session)

    with pytest.raises(module.DriveUnavailableError):
        client.thumbnail("drive-file-1")
    assert len(session.calls) == 1


@pytest.mark.parametrize("response", [
    _Response(200, None, "TEST", {"Content-Type": "text/plain"}),
    _Response(200, None, "", {"Content-Type": "image/jpeg"}),
    _Response(200, None, "x" * (5 * 1024 * 1024 + 1), {"Content-Type": "image/jpeg"}),
])
def test_drive_client_rejects_invalid_thumbnail_images(response) -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_client")
    session = _ThumbnailSession(
        {"thumbnailLink": "https://lh3.googleusercontent.com/TEST"}, response,
    )
    client = module.DriveClient(session=session)

    with pytest.raises(module.DriveUnavailableError):
        client.thumbnail("drive-file-1")
