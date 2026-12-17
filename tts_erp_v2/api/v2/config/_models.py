"""versioned runtime configuration 的 wire 模型（create/draft/preview/publish/rollback/secret）。"""


from __future__ import annotations


from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator



# ── Versioned runtime configuration ─────────────────────────────────


class _RuntimeWireModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class RuntimeConfigCreate(_RuntimeWireModel):
    # Payload-bearing workflow models reject retired rollout inputs explicitly.
    # It is what turns a retired ``draftRollout``/``rollout`` field into an
    # explicit 422 instead of a silently dropped input.
    model_config = ConfigDict(extra="forbid")

    config_key: str = Field(
        alias="configKey", min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_.-]*$"
    )
    display_name: str = Field(alias="displayName", min_length=1, max_length=256)
    json_schema: dict[str, Any] | None = Field(default=None, alias="jsonSchema")
    draft_payload: dict[str, Any] | None = Field(default=None, alias="draftPayload")


class RuntimeSchemaPreview(_RuntimeWireModel):
    payload: dict[str, Any]


class RuntimeDraftUpdate(_RuntimeWireModel):
    model_config = ConfigDict(extra="forbid")

    expected_draft_version: int = Field(alias="expectedDraftVersion", ge=0)
    payload: dict[str, Any]


class RuntimeCandidatePreview(_RuntimeWireModel):
    model_config = ConfigDict(extra="forbid")

    expected_draft_version: int = Field(alias="expectedDraftVersion", ge=0)
    expected_published_version: int | None = Field(alias="expectedPublishedVersion", ge=1)
    payload: dict[str, Any]
    source_revision_version: int | None = Field(default=None, alias="sourceRevisionVersion", ge=1)


class RuntimePublish(_RuntimeWireModel):
    expected_draft_version: int = Field(alias="expectedDraftVersion", ge=0)
    expected_published_version: int | None = Field(default=None, alias="expectedPublishedVersion", ge=1)
    payload: dict[str, Any] | None = None
    source_revision_version: int | None = Field(default=None, alias="sourceRevisionVersion", ge=1)
    comment: str | None = Field(default=None, max_length=2_000)

    @model_validator(mode="before")
    @classmethod
    def reject_retired_rollout(cls, value: Any) -> Any:
        # Preserve legacy ignore-extra compatibility except retired capabilities.
        if isinstance(value, dict) and any(
            field in value for field in ("rollout", "draftRollout", "draft_rollout")
        ):
            raise ValueError("rollout and draftRollout are no longer supported")
        return value

    @model_validator(mode="after")
    def validate_candidate_mode(self) -> RuntimePublish:
        if "payload" in self.model_fields_set:
            if self.payload is None:
                raise ValueError("payload must be an object")
            if "expected_published_version" not in self.model_fields_set:
                raise ValueError("expectedPublishedVersion is required with payload")
        elif self.source_revision_version is not None:
            raise ValueError("sourceRevisionVersion requires payload")
        return self


class RuntimeRollback(_RuntimeWireModel):
    expected_draft_version: int = Field(alias="expectedDraftVersion", ge=0)
    target_version: int = Field(alias="targetVersion", ge=1)
    comment: str | None = Field(default=None, max_length=2_000)


class RuntimeSecretUpsert(_RuntimeWireModel):
    value: str = Field(min_length=1, max_length=16_384)
