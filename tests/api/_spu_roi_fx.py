"""在线汇率快照接入与失败闭锁用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from tts_erp_v2.analytics.spu_profitability import (
    _context,
)

# ─── 在线汇率接入(D1 落地 2026-09-06)─────────────────────────────────


def _fx_meta_of_empty_query(api_client, readonly_key) -> dict:
    """q 不命中 → items 空,meta.fx 仍按当前汇率解析给出(在线或回退)。"""
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_NO_MATCH_XYZ"},
    )
    assert r.status_code == 200, r.text
    return r.json()["meta"]["fx"]


def test_spu_roi_meta_uses_live_fx_rates(api_client, readonly_key, monkeypatch):
    """换算汇率来自在线 fx 快照:monkeypatch 一张非 D9 值的 USD 快照,
    验证实现真正走 fx-cache —— 值/来源/日期都取自已注入的快照(不是常量)。
    派生数学:CNY→USD = 1/rates[CNY] 量化 8dp；同时暴露 USD→CNY
    与 VND/CNY 供 CNY 金额对账。
    """
    from datetime import UTC, datetime

    from tts_erp_v2.fx.rates import RateMap

    rm = RateMap(
        snapshot_id=999_000_001,
        base_code="USD",
        upstream_last_update=datetime(2026, 9, 6, 0, 0, 1, tzinfo=UTC),
        next_update_at=datetime(2026, 9, 7, 0, 0, 1, tzinfo=UTC),
        fetched_at=datetime(2026, 9, 6, 6, 0, 0, tzinfo=UTC),
        rates={
            "USD": Decimal(1),
            "VND": Decimal(26000),
            "CNY": Decimal("6.9"),
        },
    )
    monkeypatch.setattr(
        _context, "load_rate_map", lambda sess, base_code="USD": rm
    )
    fx = _fx_meta_of_empty_query(api_client, readonly_key)
    usd_cny = Decimal("6.9")
    assert fx == {
        "usd_vnd": "26000.0000",
        "cny_usd": "0.1449",  # 1/6.9 = 0.14492753… → .4f
        "usd_cny": format(usd_cny, "f"),
        "cny_vnd": format(Decimal(26000) / usd_cny, "f"),
        "vnd_cny": format(usd_cny / Decimal(26000), "f"),
        "as_of": "2026-09-06",
        "as_of_at": "2026-09-06T00:00:01+00:00",
        "snapshot_id": 999_000_001,
        "source": "fx-cache",
    }


def test_spu_roi_fails_closed_when_no_fx_snapshot(
    api_client, readonly_key, monkeypatch
):
    """无完整数据库 FX 快照时整页不可计算，禁止固定汇率兜底。"""
    monkeypatch.setattr(
        _context, "load_rate_map", lambda sess, base_code="USD": None
    )
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_NO_MATCH_XYZ"},
    )
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "FX_RATE_UNAVAILABLE"
    assert body["message"] == "汇率数据缺失，无法计算结果"
    assert body["retryable"] is True
    assert body["requestId"]
    assert "data" not in body


@pytest.mark.parametrize(
    ("cny_rate", "vnd_rate"),
    [
        (Decimal(0), Decimal(26330)),
        (Decimal("6.8"), Decimal(-1)),
        (Decimal("NaN"), Decimal(26330)),
    ],
)
def test_spu_roi_rejects_malformed_fx_snapshot_as_unavailable(
    api_client,
    readonly_key,
    monkeypatch,
    cny_rate,
    vnd_rate,
):
    from datetime import UTC

    from tts_erp_v2.fx.rates import RateMap

    now = datetime(2026, 9, 6, tzinfo=UTC)
    rate_map = RateMap(
        snapshot_id=999_000_002,
        base_code="USD",
        upstream_last_update=now,
        next_update_at=now,
        fetched_at=now,
        rates={"USD": Decimal(1), "CNY": cny_rate, "VND": vnd_rate},
    )
    monkeypatch.setattr(
        _context,
        "load_rate_map",
        lambda sess, base_code="USD": rate_map,
    )
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_NO_MATCH_XYZ"},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "FX_RATE_UNAVAILABLE"
