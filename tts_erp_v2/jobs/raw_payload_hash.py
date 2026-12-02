"""Canonical hash for ``integration.raw_records.payload_hash``.

The formula is the source of truth already used by
``jobs/runner.py::record_raw_payload``,
``jobs/tiktok/orders.py::_store_raw``, and
``jobs/tiktok/finance.py::_store_raw``:

    sha256 hex of json.dumps(payload, ensure_ascii=False, sort_keys=True)
    .encode("utf-8")

Do not add compact separators or otherwise change the dumps kwargs;
that would diverge from existing rows and the hash backfill script.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_payload_hash(payload: Any) -> str:
    """Return the sha256 hex used on ``integration.raw_records.payload_hash``."""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
