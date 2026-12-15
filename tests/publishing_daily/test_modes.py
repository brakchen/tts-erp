from __future__ import annotations

import pytest

from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import DailyError


def test_default_and_modes(monkeypatch):
    for name in ("DAILY_INVENTORY_ENABLED", "DAILY_INVENTORY_SUBMIT"):
        monkeypatch.delenv(name, raising=False)
    assert service.inventory_flags() == (False, False)
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    assert service.inventory_flags() == (False, False)
    with pytest.raises(DailyError):
        service.create_batch(None, "TEST_actor", {"businessDate": "2026-01-01", "executionMode": "inventory_v2"})
