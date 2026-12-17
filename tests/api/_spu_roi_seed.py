"""基础造数 helpers：清表、店铺/SPU/广告/订单/结算种子与场景 A（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from collections.abc import Callable

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
from tests.api._spu_roi_support import DAY, PAID_ORDER_STATUS

# ─── 造数 helpers(handler 用独立 session,必须真 commit)────────────────


def _seed_shop(sess, seller: str, *, region: str | None = "VN") -> int:
    # pi-lens-ignore: python-sql-injection
    shop_pk = sess.execute(
        text(
            "INSERT INTO commerce.shops "
            "(platform, shop_id, account_name, status, region) "
            "VALUES ('tiktok', :sid, :name, 'active', :region) RETURNING id"
        ),
        {"sid": seller, "name": f"{seller} 店铺", "region": region},
    ).scalar_one()
    authorize_test_shop(sess, shop_pk, seller)
    return shop_pk


def _seed_spu(
    sess,
    shop_pk: int,
    spu_id: str,
    *,
    title: str | None = None,
    status: str | None = "ACTIVATE",
) -> int:
    # pi-lens-ignore: python-sql-injection
    return sess.execute(
        text(
            "INSERT INTO commerce.products_spu "
            "(shop_pk, spu_id, title, status, main_image_url) "
            "VALUES (:shop, :sid, :title, :status, 'https://img.test/x.png') "
            "RETURNING id"
        ),
        {
            "shop": shop_pk,
            "sid": spu_id,
            "title": title or f"{spu_id} 标题",
            "status": status,
        },
    ).scalar_one()


def _seed_ad_dump(
    sess,
    *,
    seller: str,
    product_id: str,
    campaign_id: str,
    spend: str,
    orders: str,
    gmv: str,
    day: str = DAY,
) -> None:
    """post_product_list 一条 ad_daily(1 campaign×SPU×1 day)。

    v8.1（2026-09-15 fix/spu-roi-v81-ad-source）后，_SQL_ROI_AD / _SQL_DETAIL_ADS
    只读 plugin.ad_daily。ad_today 曾是被遗弃的临时表（merge job 2026-09-13
    禁用前作为当天暂存区），2026-12-12 chore/retire-ad-today 起表已 DROP。
    所以测试夹具必须写 ad_daily，否则 ROI 计算会拿到 spend=0。
    """
    # pi-lens-ignore: python-sql-injection
    sess.execute(
        text(
            """
            INSERT INTO plugin.ad_daily (
                seller_id, advertiser_id, campaign_id, product_id, endpoint, day,
                mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value,
                onsite_mixed_real_roi2_shopping, metrics_extra, created_at
            ) VALUES (
                :seller, :advertiser, :campaign, :product_id,
                '/oec_ads/shopping/v1/oec/stat/post_product_list',
                CAST(:day AS date),
                CAST(:spend AS NUMERIC), CAST(:orders AS BIGINT), CAST(:gmv AS NUMERIC),
                NULL, '{}'::JSONB, now()
            )
            ON CONFLICT ON CONSTRAINT uq_ad_daily DO UPDATE SET
                mixed_real_cost = EXCLUDED.mixed_real_cost,
                onsite_roi2_shopping_sku = EXCLUDED.onsite_roi2_shopping_sku,
                onsite_roi2_shopping_value = EXCLUDED.onsite_roi2_shopping_value,
                updated_at = now()
            """
        ),
        {
            "seller": seller,
            "advertiser": "TEST_ADV",
            "campaign": campaign_id,
            "product_id": product_id,
            "day": day,
            "spend": spend,
            "orders": orders,
            "gmv": gmv,
        },
    )


def _seed_order_line(
    sess,
    *,
    shop_pk: int,
    spu_pk: int,
    order_id: str,
    status: str,
    line_ext: str,
    qty: str,
    unit_price: str,
    paid: bool,
    paid_iso: str | None = None,
    order_iso: str | None = None,
) -> int:
    """插入一单(可带多行);返回 order id。

    paid_iso 自定义 paid_at(ISO,默认 2026-09-01),供窗口裁剪测试。
    order_iso 自定义 order_time(默认跟随 paid_iso 或 2026-09-01)——归属口径为
    下单时间优先 COALESCE(order_time, paid_at)，窗口测试用它钉死语义。
    """
    paid_at = None
    if paid:
        paid_at = paid_iso or "2026-09-01T08:00:00+00:00"
    order_time = order_iso or paid_iso or "2026-09-01T08:00:00+00:00"
    # pi-lens-ignore: python-sql-injection
    order_pk = sess.execute(
        text(
            "INSERT INTO commerce.sales_orders "
            "(shop_pk, order_id, status, currency, paid_at, order_time) "
            "VALUES (:shop, :oid, :status, 'VND', CAST(:paid AS timestamptz), "
            "CAST(:ot AS timestamptz)) "
            "RETURNING id"
        ),
        {"shop": shop_pk, "oid": order_id, "status": status, "paid": paid_at, "ot": order_time},
    ).scalar_one()
    # pi-lens-ignore: python-sql-injection
    sess.execute(
        text(
            "INSERT INTO commerce.sales_order_lines "
            "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
            "VALUES (:o, :ext, :spu, CAST(:qty AS numeric), "
            "CAST(:price AS numeric), 'VND')"
        ),
        {
            "o": order_pk,
            "ext": line_ext,
            "spu": spu_pk,
            "qty": qty,
            "price": unit_price,
        },
    )
    return order_pk


def _seed_case(
    sess,
    *,
    shop_pk: int,
    order_pk: int,
    ext_case: str,
    case_type: str,
    status: str,
    lines: list[
        tuple[int, str, str, str | None]
    ],  # (sales_order_line_id, ext, qty, refund_amt)
    updated_iso: str | None = None,
) -> None:
    updated = updated_iso or "2026-09-03T00:00:00+00:00"
    case_pk = sess.execute(
        text(
            "INSERT INTO after_sales.cases "
            "(shop_pk, order_pk, external_case_id, case_type, status, "
            " created_at_source, updated_at_source, currency) "
            "VALUES (:shop, :o, :ec, :ct, :st, "
            " CAST('2026-09-02T00:00:00+00:00' AS timestamptz), "
            " CAST(:updated AS timestamptz), 'VND') "
            "RETURNING id"
        ),
        {
            "shop": shop_pk,
            "o": order_pk,
            "ec": ext_case,
            "ct": case_type,
            "st": status,
            "updated": updated,
        },
    ).scalar_one()
    for line_pk, ext, qty, amt in lines:
        sess.execute(
            text(
                "INSERT INTO after_sales.case_lines "
                "(case_id, sales_order_line_id, external_case_line_id, "
                " quantity, refund_amount, currency) "
                "VALUES (:c, :sl, :ext, CAST(:qty AS numeric), "
                " CAST(:amt AS numeric), 'VND')"
            ),
            {"c": case_pk, "sl": line_pk, "ext": ext, "qty": qty, "amt": amt},
        )


def _seed_settlement(
    sess,
    *,
    order_pk: int,
    external_id: str,
    amount_vnd: str,
    customer_refund_vnd: str | None = None,
) -> None:
    statement_pk = sess.execute(
        text(
            "INSERT INTO finance.settlement_statements "
            "(external_statement_id, statement_time, currency) "
            "VALUES (:statement_id, '2026-09-15T00:00:00+00:00', 'VND') "
            "RETURNING id"
        ),
        {"statement_id": f"TEST_STATEMENT_{external_id}"},
    ).scalar_one()
    transaction_pk = sess.execute(
        text(
            "INSERT INTO finance.settlement_transactions "
            "(settlement_statement_id, external_transaction_id, order_pk, "
            "transaction_time) VALUES (:statement_pk, :external_id, :order_pk, "
            "'2026-09-15T00:00:00+00:00') RETURNING id"
        ),
        {
            "statement_pk": statement_pk,
            "external_id": external_id,
            "order_pk": order_pk,
        },
    ).scalar_one()
    sess.execute(
        text(
            "INSERT INTO finance.settlement_components "
            "(transaction_id, component_code, amount, currency) "
            "VALUES (:transaction_pk, 'SETTLEMENT', :amount, 'VND')"
        ),
        {"transaction_pk": transaction_pk, "amount": amount_vnd},
    )
    if customer_refund_vnd is not None:
        sess.execute(
            text(
                "INSERT INTO finance.settlement_components "
                "(transaction_id, component_code, amount, currency) "
                "VALUES (:transaction_pk, 'CUSTOMER_REFUND', :amount, 'VND')"
            ),
            {"transaction_pk": transaction_pk, "amount": customer_refund_vnd},
        )


def _fetch_spu_line_id(sess, order_id: str) -> int:
    return sess.execute(
        text(
            "SELECT id FROM commerce.sales_order_lines "
            "WHERE order_pk = (SELECT id FROM commerce.sales_orders "
            "WHERE order_id = :oid LIMIT 1) LIMIT 1"
        ),
        {"oid": order_id},
    ).scalar_one()


def _seed_scenario_a(sess) -> int:
    """主口径场景 SPU A(含默认成本 DEFAULT_K1):

    - 广告:campaign C1 × TEST_ROI_SPU_A,spend=10.00 USD、ad_orders=5、gmv=50
    - 有效销售:1 单(DELIVERED,已付)5 件 × 526,600 VND(=$20/件) → sales=$100
    - 退货退款:1 条已完结 RETURN_AND_REFUND,1 件退款 526,600 VND(=$20)
    - 取消退款:另 1 张 CANCELLED 单(已付后被取消),case 完结,2 行取消:
      1 行有金额(526,600 VND=$20)、1 行金额 NULL(missing_lines=1)

    期望(见测试断言):sales=100.0000 / refund_net=20.0000(取消桶不入净额)/
    net_profit=17.0390 / roi_real=7.56 / roi_breakeven=2.79 / cpa=2.0000。
    """
    seller = "TEST_SELLER_A"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_A")
    _seed_ad_dump(
        sess,
        seller=seller,
        product_id="TEST_ROI_SPU_A",
        campaign_id="TEST_CAMP_A",
        spend="10.00",
        orders="5",
        gmv="50.00",
    )
    # 有效销售单(1 行 5 件 × $20)
    o1 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_A1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_A1",
        qty="5",
        unit_price="526600",
        paid=True,
    )
    line1 = _fetch_spu_line_id(sess, "TEST_ORDER_A1")
    # 已付被取消单(不计销售,取消退款进信息列)
    o2 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_A2",
        status="CANCELLED",
        line_ext="TEST_LINE_A2",
        qty="2",
        unit_price="526600",
        paid=True,
    )
    line2 = _fetch_spu_line_id(sess, "TEST_ORDER_A2")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o1,
        ext_case="TEST_CASE_A1",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line1, "TEST_CLINE_A1", "1", "526600")],
    )
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o2,
        ext_case="TEST_CASE_A2",
        case_type="CANCELLATION",
        status="CANCELLATION_REQUEST_COMPLETE",
        lines=[
            (line2, "TEST_CLINE_A2", "1", "526600"),
            (line2, "TEST_CLINE_A3", "1", None),
        ],
    )
    return spu_pk


def _seed_extra_order_line(
    sess, *, order_id: str, spu_pk: int, line_ext: str, qty: str, unit_price: str
) -> None:
    """给已存在订单补插一行(跨 SPU 订单用:同一 order_id 多行)。"""
    # pi-lens-ignore: python-sql-injection
    sess.execute(
        text(
            "INSERT INTO commerce.sales_order_lines "
            "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
            "SELECT id, :ext, :spu, CAST(:qty AS numeric), "
            "CAST(:price AS numeric), 'VND' FROM commerce.sales_orders "
            "WHERE order_id = :oid"
        ),
        {
            "ext": line_ext,
            "spu": spu_pk,
            "qty": qty,
            "price": unit_price,
            "oid": order_id,
        },
    )


def _seed_cross_spu_orders(sess) -> tuple[int, int]:
    """跨 SPU 去重场景(review MINOR 补测):两个 SPU X/Y 共享同一张订单。

    - TEST_ROI_SPU_X / TEST_ROI_SPU_Y(同店铺,均 ACTIVATE)
    - 有效订单 O1(DELIVERED,已付):两行,分别挂 X(1×$10)与 Y(1×$10)
      → 每 SPU 行 order_count=1,但全局 distinct 有效单只有 1
    - 已付被取消订单 O2(CANCELLED,已付):两行 X/Y(各 1×$5)
      → 全局 distinct 取消单 = 1;取消原额 10 计入 GMV

    期望:行加总(∑order_count=2)≠ totals.order_count=1;GMV = 20+10。
    """
    seller = "TEST_SELLER_XY"
    shop_pk = _seed_shop(sess, seller)
    x = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_X")
    y = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_Y")
    # O1: 有效单(首行挂 X,补一行挂 Y → 同一张单跨两 SPU)
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=x,
        order_id="TEST_ORDER_XY1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_XY1",
        qty="1",
        unit_price="263300",
        paid=True,  # $10
    )
    _seed_extra_order_line(
        sess,
        order_id="TEST_ORDER_XY1",
        spu_pk=y,
        line_ext="TEST_LINE_XY2",
        qty="1",
        unit_price="263300",  # $10
    )
    # O2: 已付被取消,同样跨两 SPU(各 $5)
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=x,
        order_id="TEST_ORDER_XY2",
        status="CANCELLED",
        line_ext="TEST_LINE_XY3",
        qty="1",
        unit_price="131650",
        paid=True,  # $5
    )
    _seed_extra_order_line(
        sess,
        order_id="TEST_ORDER_XY2",
        spu_pk=y,
        line_ext="TEST_LINE_XY4",
        qty="1",
        unit_price="131650",  # $5
    )
    return x, y


def _commit_all(sess) -> None:
    sess.commit()


def _seed[R](sess: Session, fn: Callable[[Session], R]) -> R:
    """在真 commit 的 session 里执行一个 seed 函数。"""
    result = fn(sess)
    sess.commit()
    return result
