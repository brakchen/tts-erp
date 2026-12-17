"""共用常量、构造器与 setup fixture。"""


from __future__ import annotations


import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from tests._job_invocation import authorize_test_shop
from tts_erp_v2.analytics.forecast_audit.daily import JOBS, run_daily
from tts_erp_v2.analytics.forecast_audit.serving import NUM, STAGES, STATES
from tts_erp_v2.db.models.commerce import (
    ChannelAccount,
    ChannelProduct,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.fx import ExchangeRate, ExchangeRateSnapshot
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.db.models.procurement import ManualProductCost


CUT = datetime(2099, 10, 9, 17, tzinfo=UTC)


HOUR = timedelta(hours=1)


def _add(session, obj):
    session.add(obj)
    session.flush()
    return obj


def _model(shop: int, support: int = 30):
    return {
        "version": "stage-eb-v15",
        "fit_day": "2099-10-07",
        "price_time": (CUT - HOUR).isoformat(),
        "strategy": "age_half",
        "num": NUM,
        "stages": STAGES,
        "shop_order": [shop],
        "shops": {
            shop: {
                "support": support,
                "n": 50,
                "pool": 200,
                "original": "0.70",
                "keep": "0.80",
                "reverse": "-20000",
                "cat_loss": "-5",
                "rates": {k: ["0.1", "0"] for k in STATES},
            }
        },
        "stress_rate": "0.05",
        "risks": {
            i: {
                "app": 10,
                "loss_app": 9,
                "no_app": 30,
                "loss_without_app": 0,
                "p_if_open": "0.9",
            }
            for i in range(16)
        },
        "trees": [{"splits": [[0, 3]], "leaves": [5, -5]}],
        "scale": 1,
        "bias": 0,
    }


@pytest.fixture
def setup(db_session, tmp_path):
    s = db_session
    shop = _add(
        s,
        ChannelAccount(
            platform="tiktok",
            shop_id="TEST_PF_PIPE",
            account_name="TEST_PF_PIPE",
            region="VN",
        ),
    )
    authorize_test_shop(s, shop.id, shop.shop_id)
    product = _add(
        s, ChannelProduct(shop_pk=shop.id, spu_id="TEST_PRODUCT_PF", status="ACTIVATE")
    )
    for name in JOBS:
        _add(
            s,
            SyncJob(
                job_name=name,
                status="succeeded",
                extra={"shop_id": shop.shop_id},
                started_at=CUT - HOUR,
                finished_at=CUT - HOUR / 2,
            ),
        )
    snap = _add(
        s,
        ExchangeRateSnapshot(
            base_code="USD",
            upstream_last_update=CUT - HOUR,
            fetched_at=CUT - HOUR,
            rates_count=2,
        ),
    )
    for code, rate in (("CNY", 7), ("VND", 28000)):
        _add(
            s,
            ExchangeRate(
                snapshot_id=snap.id, base_code="USD", target_code=code, rate=rate
            ),
        )
    for when, to, cost in ((CUT - HOUR, CUT, 30), (CUT, None, 35)):
        _add(
            s,
            ManualProductCost(
                spu_pk=product.id,
                unit_cost=cost,
                currency="CNY",
                valid_from=when,
                valid_to=to,
                created_at=when,
            ),
        )
    path = tmp_path / "bundle.json"

    def publish(model=None, *, intraday=False, now=CUT + HOUR):
        path.write_text(json.dumps(model or _model(shop.id)), encoding="utf8")
        return run_daily(
            s,
            now=now,
            intraday=intraday,
            model_path=path,
            expected_sha256=sha256(path.read_bytes()).hexdigest(),
        )

    def order(key, **kwargs):
        o = _add(
            s,
            SalesOrder(
                shop_pk=shop.id,
                order_id="TEST_PF_" + key,
                currency="VND",
                order_time=kwargs.pop("order_time", CUT - HOUR * 30),
                status="DELIVERED",
                **kwargs,
            ),
        )
        _add(
            s,
            SalesOrderLine(
                order_pk=o.id,
                external_line_id="TEST_LINE_" + key,
                spu_pk=product.id,
                quantity=1,
                currency="VND",
                unit_price=400000,
            ),
        )
        return o

    return shop, publish, order
