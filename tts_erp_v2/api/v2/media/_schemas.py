"""媒体资产与公共素材包端点的 pydantic 请求 / 响应模型。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class UploadUrlIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=127, alias="contentType")
    size_bytes: int = Field(ge=1, alias="sizeBytes")
    tags: list[str] = Field(default_factory=list)


class UploadUrlOut(BaseModel):
    asset_id: int
    object_key: str
    upload_url: str
    upload_expires_at: datetime
    required_headers: dict[str, str]


class ConfirmOut(BaseModel):
    asset_id: int
    status: str
    object_key: str
    size_bytes: int
    content_type: str
    url: str | None = None
    url_expires_at: datetime | None = None


class CaptionUploadIn(BaseModel):
    size_bytes: int = Field(ge=1, le=1024 * 1024, alias="sizeBytes")
    language: str = Field(default="zh-CN", min_length=2, max_length=35, pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


class CaptionUploadOut(BaseModel):
    asset_id: int
    object_key: str
    upload_url: str
    upload_expires_at: datetime
    required_headers: dict[str, str]


class AssetOut(BaseModel):
    model_config = {"populate_by_name": True}

    asset_id: int
    kind: str
    filename: str
    content_type: str
    size_bytes: int
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    status: str
    failure_reason: str | None = None
    uploaded_at: datetime | None = None
    uploaded_by_prefix: str | None = None
    created_at: datetime
    url: str | None = None
    url_expires_at: datetime | None = None
    caption_url: str | None = Field(default=None, serialization_alias="captionUrl")
    caption_language: str | None = Field(default=None, serialization_alias="captionLanguage")
    used_by_packs: list[PackReferenceOut] | None = Field(default=None, serialization_alias="usedByPacks")
    cover_url: str | None = None
    cover_url_expires_at: datetime | None = None
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None


class PackReferenceOut(BaseModel):
    pack_id: int = Field(serialization_alias="packId")
    name: str
    position: int | None = None


class AssetDetailOut(AssetOut):
    used_by_packs: list[PackReferenceOut] = Field(serialization_alias="usedByPacks")


class AssetListOut(BaseModel):
    items: list[AssetOut]
    total: int
    limit: int
    offset: int
    next_cursor: str | None = Field(default=None, serialization_alias="nextCursor")


class AssetUpdateIn(BaseModel):
    filename: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = None
