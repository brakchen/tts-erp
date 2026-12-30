"""RunningHub 接口的 pydantic 请求模型。"""


from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from tts_erp_v2.runninghub.media import MediaError, component


class ArtifactCaptionUploadOut(BaseModel):
    artifact_id: str = Field(serialization_alias="artifactId")
    object_key: str
    upload_url: str
    upload_expires_at: datetime
    required_headers: dict[str, str]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProfileIn(Input):
    credentialRef: str = Field(default="env:RUNNINGHUB_API_KEY", max_length=150)
    workflowId: str = "2111762608670990337"
    instanceType: Literal["default", "plus", "ultra"] = "plus"
    concurrency: int = Field(default=5, ge=1, le=5)


class CheckIn(Input):
    graph: dict[str, Any] | None = None


class TemplateIn(Input):
    humanId: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    name: str = Field(min_length=1, max_length=80)
    assetIds: list[Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]] = Field(
        min_length=1
    )

    @field_validator("name")
    @classmethod
    def name_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("TEMPLATE_NAME_REQUIRED")
        try:
            component(value)
        except MediaError:
            raise ValueError("INVALID_EXPORT_NAME") from None
        return value


class ImageIn(Input):
    source: Literal["media"] = "media"
    assetId: str = Field(pattern=r"^[1-9][0-9]*$")
    skuId: str = Field(min_length=1, max_length=120)
    style: str = Field(min_length=1, max_length=120)
    skuLabel: str | None = Field(default=None, max_length=120)


class PlanIn(Input):
    images: list[ImageIn] = Field(min_length=1, max_length=200)
    templateIds: list[str] = Field(min_length=1, max_length=100)
    single: bool = False


class BatchIn(PlanIn):
    requestId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    mode: Literal["dry-run", "live"] = "dry-run"
    instructions: dict[Literal["173", "174", "185"], str] = Field(default_factory=dict)


class StartIn(Input):
    confirmPaid: bool = False


class TerminateIn(Input):
    confirmTerminate: Literal[True]


class ResolutionIn(Input):
    taskId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,100}$")
    confirmedNotCreated: bool = False
    note: str = Field(min_length=1, max_length=500)
