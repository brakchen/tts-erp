from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Verdict = Literal["通过", "可修复", "不通过"]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )


class Settings(Contract):
    minimum: float = Field(default=8, ge=1, le=120)
    maxJoins: int = Field(default=1, ge=0, le=1)
    requireReference: bool = False
    autoRepair: bool = True


class Submit(Contract):
    jobId: Identifier
    videoId: int = Field(gt=0)
    referenceId: int | None = Field(default=None, gt=0)
    target: Identifier | None = None
    settings: Settings = Field(default_factory=Settings)


class Bind(Contract):
    nodeId: Identifier


class Heartbeat(Bind):
    name: str = Field(min_length=1, max_length=80)
    gpu: str = Field(max_length=120)
    freeMiB: int = Field(ge=0, le=1000000)
    pending: int = Field(ge=0, le=1000000)
    status: str = Field(max_length=120)
    version: str = Field(max_length=60)
    jobId: Identifier | None = None
    lease: Identifier | None = None


class Local(Bind):
    jobId: Identifier
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\]+$")
    settings: Settings


class Token(Bind):
    lease: Identifier


class Incident(Contract):
    start: float = Field(ge=0, le=3600)
    end: float = Field(gt=0, le=3600)
    reason: str = Field(min_length=1, max_length=120)


class QCResult(Contract):
    initial: Verdict
    final: Verdict
    rechecked: bool
    duration: float = Field(gt=0, le=3600)
    retained: float = Field(ge=0, le=3600)
    seconds: float = Field(ge=0, le=604800)
    reason: str = Field(min_length=1, max_length=2000)
    incidents: list[Incident] = Field(max_length=100)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: str = Field(min_length=1, max_length=60)
    hasReference: bool

    @model_validator(mode="after")
    def coherent(self) -> QCResult:
        if self.retained > self.duration + 0.05 or any(
            i.end <= i.start or i.end > self.duration + 0.05 for i in self.incidents
        ):
            raise ValueError("invalid timeline")
        if self.initial == "可修复":
            if self.rechecked != (self.final != "可修复"):
                raise ValueError("invalid recheck")
        elif self.initial != self.final or self.rechecked:
            raise ValueError("invalid transition")
        return self


class Finish(Token):
    result: QCResult


class Failure(Token):
    message: str = Field(min_length=1, max_length=300)


class Review(Contract):
    verdict: Verdict
    note: str = Field(default="", max_length=500)
    revision: int = Field(ge=0)


class Toggle(Contract):
    enabled: bool
