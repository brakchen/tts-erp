"""驾驶舱商业历史（business history）接口测试 — 由 test_bi_cockpit.py 无损拆分而来。"""


from __future__ import annotations


from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session



from tests.api._cockpit_shared import _seed_cancelled_full_loss


def test_business_history_round_trip_preserves_forecast_and_nulls():
    import json

    from tts_erp_v2.analytics import business_history, shop_comparison

    day = date(2026, 11, 4)
    facts = shop_comparison.Facts(orders=3, gmv=Decimal("4.22506"), ads=Decimal("7.316"))
    facts.forecast.estimated = 1
    facts.forecast.missing = 2
    facts.forecast.contribution = Decimal("-2.33505")
    facts.forecast._cost = None
    encoded = business_history.encode({day: facts})
    assert business_history.decode(json.loads(encoded)) == {day: facts}


def test_business_history_matches_live_and_skips_historical_valuation(
    db_engine, api_client, readonly_key, seeded, monkeypatch,
):
    from sqlalchemy import inspect
    from sqlalchemy.orm import sessionmaker

    from tests.analytics.test_bi_preagg import _apply_migration
    from tts_erp_v2.analytics import business_history, shop_comparison
    from tts_erp_v2.analytics.spu_profitability import _snapshot

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 3, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(_snapshot, "datetime", Clock)
    with db_engine.begin() as connection:
        if not inspect(connection).has_table("bi_business_history", schema="analytics"):
            _apply_migration(connection, "0118_bi_business_daily.py")
        connection.execute(text("UPDATE commerce.shops SET shop_alias='3店-TEST' WHERE id=:pk"),
                           {"pk": seeded["shop_pk"]})

    def panel():
        response = api_client.get(
            "/v2/bi/business",
            params={"start_date": "2026-08-31", "end_date": "2026-09-01"},
            headers={"X-API-Key": readonly_key},
        )
        assert response.status_code == 200, response.text
        return response.json()

    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    live = panel()
    assert live["history_at"] is None
    business_history.refresh(sessionmaker(bind=db_engine))
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "1")

    def unexpected_read(*args, **kwargs):
        pytest.fail("covered historical days should not read orders again")

    with monkeypatch.context() as guard:
        guard.setattr(shop_comparison, "read_shop_days", unexpected_read)
        cached = panel()
    assert cached["history_at"] is not None
    assert cached["series"] == live["series"]
    assert cached["comparison"] == live["comparison"]

    with Session(db_engine) as session:
        _seed_cancelled_full_loss(
            session, shop_pk=seeded["shop_pk"], spu_pk=seeded["spu_pk"],
            order_id="TEST_COCKPIT_UNDATED_LOSS", at=datetime(2026, 9, 1, 8, tzinfo=UTC),
        )
        session.execute(text("""
            UPDATE commerce.sales_orders SET order_time = NULL, paid_at = NULL
            WHERE order_id = 'TEST_COCKPIT_UNDATED_LOSS' AND shop_pk = :pk
        """), {"pk": seeded["shop_pk"]})
        session.commit()
    headers = {"X-API-Key": readonly_key}
    unbounded = api_client.get("/v2/bi/business", headers=headers).json()
    assert unbounded["history_at"] is None
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    assert unbounded["comparison"] == api_client.get("/v2/bi/business", headers=headers).json()["comparison"]
