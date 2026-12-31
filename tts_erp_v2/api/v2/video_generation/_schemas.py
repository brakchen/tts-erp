"""Video generation provider-neutral API request models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from tts_erp_v2.video_generation.contracts import MAX_SEED


class VideoGenerationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class VideoGenerationMediaRefIn(VideoGenerationInput):
    assetId: str = Field(min_length=1, max_length=32)


class VideoGenerationBatchItemIn(VideoGenerationInput):
    productImage: VideoGenerationMediaRefIn
    referenceVideo: VideoGenerationMediaRefIn
    seed: int | None = Field(default=None, ge=0, le=MAX_SEED)

    @field_validator("productImage", "referenceVideo", mode="before")
    @classmethod
    def _coerce_asset_ref(cls, value: Any) -> Any:
        if isinstance(value, str):
            return {"assetId": value}
        return value


class VideoGenerationBatchIn(VideoGenerationInput):
    requestId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    workflowId: str = Field(min_length=1, max_length=120)
    workflowVersion: int = Field(ge=1)
    mode: Literal["dry-run", "live"] = "dry-run"
    items: list[VideoGenerationBatchItemIn] = Field(min_length=1, max_length=2000)


class VideoGenerationEstimateIn(VideoGenerationInput):
    providerProfileId: str = Field(min_length=1, max_length=100)
    skuName: str = Field(min_length=1, max_length=150)
    gpuCount: int = Field(ge=1, le=8)


class VideoGenerationStartIn(VideoGenerationEstimateIn):
    confirmPaid: bool = False


class VideoGenerationCancelIn(VideoGenerationInput):
    reason: str | None = Field(default=None, max_length=500)


class VideoGenerationProviderProfileIn(VideoGenerationInput):
    provider: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    credentialRef: str | None = Field(default=None, max_length=150)
    apiKey: str | None = Field(default=None, min_length=1, max_length=16384)
    config: dict[str, Any] = Field(default_factory=dict)
    concurrency: int = Field(default=1, ge=1, le=8)
    priority: int = Field(default=100, ge=0, le=100000)
    enabled: bool = False


class VideoGenerationWorkflowBindingIn(VideoGenerationInput):
    workflowId: str = Field(min_length=1, max_length=120)
    workflowVersion: int = Field(ge=1)
    graph: dict[str, Any] | None = None
    validation: dict[str, Any] = Field(default_factory=dict)
    workflowVersionId: str | None = Field(default=None, max_length=100)
    default: bool = False
