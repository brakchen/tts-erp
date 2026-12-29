"""Video-vector snapshot import and exact retrieval helpers."""

from __future__ import annotations

DATASET_SQ_V1 = "sq_v1"
DIMENSION = 768
DTYPE = "<f4"
MODEL = "Marqo/marqo-fashionSigLIP"
RANKER_VERSION = "1.0.0"
FRAME_FRACTIONS = (0.05, 0.15, 0.28, 0.42, 0.56, 0.70, 0.84, 0.95)
NPY_HEADER_BYTES = 128

__all__ = [
    "DATASET_SQ_V1",
    "DIMENSION",
    "DTYPE",
    "FRAME_FRACTIONS",
    "MODEL",
    "NPY_HEADER_BYTES",
    "RANKER_VERSION",
]
