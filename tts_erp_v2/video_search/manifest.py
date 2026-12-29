from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import DIMENSION, DTYPE, FRAME_FRACTIONS, MODEL, RANKER_VERSION


@dataclass(frozen=True)
class SnapshotManifest:
    dataset_id: str
    row_count: int
    high_water: int
    dimension: int
    dtype: str
    model: str
    frame_fractions: tuple[float, ...]
    ranker_version: str
    matrix_sha256: str
    index_sha256: str
    created_at: str

    @classmethod
    def create(cls, dataset_id: str, row_count: int, matrix_sha256: str, index_sha256: str):
        return cls(
            dataset_id=dataset_id,
            row_count=row_count,
            high_water=row_count - 1,
            dimension=DIMENSION,
            dtype=DTYPE,
            model=MODEL,
            frame_fractions=FRAME_FRACTIONS,
            ranker_version=RANKER_VERSION,
            matrix_sha256=matrix_sha256,
            index_sha256=index_sha256,
            created_at=datetime.now(UTC).isoformat(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "datasetId": self.dataset_id,
            "rowCount": self.row_count,
            "highWater": self.high_water,
            "dimension": self.dimension,
            "dtype": self.dtype,
            "model": self.model,
            "frameFractions": list(self.frame_fractions),
            "rankerVersion": self.ranker_version,
            "matrixSha256": self.matrix_sha256,
            "indexSha256": self.index_sha256,
            "createdAt": self.created_at,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SnapshotManifest:
        return cls(
            dataset_id=str(value["datasetId"]),
            row_count=int(value["rowCount"]),
            high_water=int(value["highWater"]),
            dimension=int(value["dimension"]),
            dtype=str(value["dtype"]),
            model=str(value["model"]),
            frame_fractions=tuple(float(v) for v in value["frameFractions"]),
            ranker_version=str(value["rankerVersion"]),
            matrix_sha256=str(value["matrixSha256"]),
            index_sha256=str(value["indexSha256"]),
            created_at=str(value["createdAt"]),
        )


def read_manifest(snapshot: Path) -> SnapshotManifest:
    manifest = SnapshotManifest.from_dict(
        json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    )
    if (
        manifest.row_count < 0
        or manifest.high_water != manifest.row_count - 1
        or manifest.dimension != DIMENSION
        or manifest.dtype != DTYPE
    ):
        raise ValueError("invalid snapshot manifest")
    return manifest
