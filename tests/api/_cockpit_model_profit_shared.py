"""驾驶舱模型利润测试共享夹具与助手 — 由 test_cockpit_model_profit.py 无损拆分而来。"""


from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from tests.api.test_bi_cockpit import _seed_ad, _seed_spu
from tests.api.test_outstanding_profit import CUT, HOUR, NOW, _shop
from tts_erp_v2.analytics import cockpit, spu_profitability
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models import (
    ChannelAccount,
    ChannelProduct,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.fx import ExchangeRate, ExchangeRateSnapshot
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOrder,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


DAY = timedelta(days=1)


# Same UTC date. The second instant is midnight on December 11 in Vietnam.
BEFORE = CUT - DAY - timedelta(seconds=1)


MIDNIGHT = CUT - DAY


@pytest.fixture
def read(api_client, readonly_key, db_session, monkeypatch):
    # Use real HTTP handlers and the rollback fixture's uncommitted data.
    monkeypatch.setitem(
        api_client.app.dependency_overrides, get_session, lambda: db_session
    )
    # Both the outer request and the nested SPU overview use this transaction.
    for module in (cockpit, spu_profitability):
        monkeypatch.setattr(
            module, "consistent_read_snapshot", lambda _: nullcontext(NOW)
        )
    snapshot = ExchangeRateSnapshot(
        base_code="USD",
        upstream_last_update=CUT - 3 * HOUR,
        fetched_at=CUT - HOUR,
        rates_count=3,
    )
    db_session.add(snapshot)
    db_session.flush()
    for currency, rate in (("USD", 1), ("CNY", 7), ("VND", 35000)):
        db_session.add(
            ExchangeRate(
                snapshot_id=snapshot.id,
                base_code="USD",
                target_code=currency,
                rate=Decimal(rate),
            )
        )
    db_session.flush()

    def get(path: str, **params):
        db_session.flush()
        query = {"start_date": "2026-12-08", "end_date": "2026-12-11", **params}
        response = api_client.get(
            "/v2/bi/" + path,
            params={key: value for key, value in query.items() if value is not None},
            headers={"X-API-Key": readonly_key},
        )
        assert response.status_code == 200, response.text
        return response.json()

    return get


def _store(session: Session, number: int) -> tuple[int, int]:
    key = _shop(session, f"TEST_PROFIT_{number}")
    session.get(ChannelAccount, key).shop_alias = f"{number}店-TEST_PROFIT"
    spu = _seed_spu(session, key, spu_id=f"TEST_PROFIT_SPU_{number}")
    return key, spu


def _order(
    session: Session, store: tuple[int, int], created: datetime, *, lines: int = 1
) -> SalesOrder:
    shop, spu = store
    order = SalesOrder(
        shop_pk=shop,
        order_id=f"TEST_PROFIT_{uuid4()}",
        status="DELIVERED",
        currency="VND",
        order_time=created,
        paid_at=CUT - HOUR,
        synced_at=created,
    )
    session.add(order)
    session.flush()
    for i in range(lines):
        session.add(
            SalesOrderLine(
                order_pk=order.id,
                external_line_id=f"TEST_PROFIT_{order.id}_{i}",
                spu_pk=spu,
                quantity=Decimal(1),
                unit_price=Decimal(500000),
                currency="VND",
                synced_at=created,
            )
        )
    session.flush()
    return order


def _predict(
    session: Session,
    run: UUID,
    order: SalesOrder,
    amount: int,
    *,
    processing: bool = False,
    cost: int = 40,
    features: dict | None = None,
) -> None:
    selected = "processing" if processing else "status_mid"
    session.add(
        ProfitForecastOrder(
            run_id=run,
            shop_pk=order.shop_pk,
            order_pk=order.id,
            stage="SIGNED",
            signed_age=0,
            bucket="processing" if processing else "unbilled",
            gmv_cny=100,
            cost_cny=cost,
            fx_vnd_per_cny=4000,
            expected_cny=amount,
            stress_cny=amount if processing else amount - 5,
            loss_probability=None if processing else Decimal("0.2"),
            selected_model=selected,
            features=features or {},
            candidates={
                selected: {"expected_cny": str(amount)},
                "v14": {"expected_cny": "999"},
            },
        )
    )
    session.flush()


def _ad(session: Session, store: tuple[int, int], day: int, dollars: int) -> None:
    key, spu = store
    _seed_ad(
        session,
        day=date(2026, 12, day),
        spend=str(dollars),
        seller=session.get(ChannelAccount, key).shop_id,
        product=session.get(ChannelProduct, spu).spu_id,
    )


def _quality(
    record: dict, *, covered: int = 0, estimated: int = 0, missing: int = 0
) -> None:
    quality = record["forecast_quality"]
    total = covered + estimated + missing
    assert quality["total_count"] == total
    assert quality["covered_count"] == covered
    assert quality["estimated_count"] == estimated
    assert quality["missing_count"] == missing
    if total:
        assert isinstance(quality["coverage_rate"], str)
        assert Decimal(quality["coverage_rate"]) == Decimal(covered) / total
    else:
        assert quality["coverage_rate"] is None


def _check_both(
    read,
    expected: dict[int | None, list[int | Decimal | None]],
    *,
    partial_totals: dict[int | None, int] | None = None,
    reconciled: bool = False,
) -> dict[int | None, dict]:
    rows = {row["shopPk"]: row for row in read("shop-comparison")["rows"]}
    for shop, amounts in expected.items():
        row = rows[shop]
        dashboard = read(
            "business",
            **({"shop_pk": shop} if shop is not None else {}),
        )
        assert dashboard["range"]["timezone"] == "Asia/Ho_Chi_Minh"
        assert len(dashboard["series"]) == len(row["days"]) == 4
        for i, (point, entry, value) in enumerate(
            zip(dashboard["series"], row["days"], amounts, strict=True)
        ):
            assert point["date"] == entry["date"] == date(2026, 12, 8 + i).isoformat()
            assert point["forecast_quality"] == entry["forecast_quality"]
            if value is None:
                assert point["forecast_profit"] is entry["values"]["forecast"] is None
            else:
                assert (
                    Decimal(point["forecast_profit"])
                    == Decimal(entry["values"]["forecast"])
                    == value
                )
                if reconciled:
                    assert (
                        Decimal(point["net_profit"])
                        == Decimal(entry["values"]["profit"])
                        == value
                    )
        if partial_totals and shop in partial_totals:
            assert Decimal(row["current"]["forecast"]) == partial_totals[shop]
        elif None in amounts:
            assert row["current"]["forecast"] is None
        else:
            assert Decimal(row["current"]["forecast"]) == sum(amounts)
        if reconciled:
            daily_total = sum(
                (Decimal(point["net_profit"]) for point in dashboard["series"]),
                Decimal(0),
            )
            assert (
                daily_total
                == Decimal(row["current"]["profit"])
                == Decimal(row["current"]["forecast"])
            )
    return rows
