"""数据库造数、清理与测试库身份判定（由 tests/support/spu_price_stats_live.py 无损拆分）。"""


from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop

# 会话 cookie 名以 app 常量为唯一来源（生产与测试同为 tts_erp_session）。
from tests.support._price_stats_live_specs import (
    API_KEY_NAME,
    API_KEY_PLAINTEXT,
    FX_NEXT_UPDATE_TS,
    FX_SEED_TS,
    LOGIN_CREDENTIAL,
    LOGIN_ROLE,
    LOGIN_USERNAME,
    PAID_STATUS,
    PREFIX_TEST,
    SHOP_A,
    SHOP_B,
    USD_CNY,
    USD_VND,
    PriceScene,
    SeededShop,
    SeedShop,
)
from tts_erp_v2.db.models import (
    ChannelAccount,
    ChannelProduct,
    FocusedSpu,
    ManualProductCost,
    RawRecord,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.commerce import SalesOrderLinePriceObservation

# ─── 数据库造数 / 清理 ───────────────────────────────────────────────


def make_engine(db_url: str) -> Engine:
    """本 lane 自用的 engine（不占用 `tests/conftest.db_engine` 的单例）。"""
    return create_engine(db_url, future=True)


# 本 lane 的清理语句：只按 `TEST_PRICE_E2E_` 前缀删自己的行，子表→父表排序。
_WIPE_STATEMENTS = (
    (
        "DELETE FROM commerce.sales_order_line_price_observations WHERE shop_pk IN "
        "(SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_PRICE_E2E_%')"
    ),
    (
        "DELETE FROM commerce.sales_order_lines WHERE order_pk IN ("
        "SELECT id FROM commerce.sales_orders WHERE shop_pk IN ("
        "SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_PRICE_E2E_%'))"
    ),
    (
        "DELETE FROM commerce.sales_orders WHERE shop_pk IN "
        "(SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_PRICE_E2E_%')"
    ),
    (
        "DELETE FROM reporting.focused_spus WHERE shop_pk IN "
        "(SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_PRICE_E2E_%')"
    ),
    (
        "DELETE FROM procurement.manual_product_costs WHERE spu_pk IN "
        "(SELECT id FROM commerce.products_spu WHERE spu_id LIKE 'TEST_PRICE_E2E_%')"
    ),
    "DELETE FROM integration.raw_records WHERE external_id LIKE 'TEST_PRICE_E2E_%'",
    "DELETE FROM commerce.products_spu WHERE spu_id LIKE 'TEST_PRICE_E2E_%'",
    "DELETE FROM commerce.shops WHERE shop_id LIKE 'TEST_PRICE_E2E_%'",
    (
        "DELETE FROM fx.exchange_rate_snapshots WHERE base_code = 'USD' "
        "AND upstream_last_update = :ts"
    ),
    "DELETE FROM security.api_keys WHERE name = :name",
    # 登录用户：子表 user_sessions / user_roles 在库里是 ON DELETE CASCADE。
    "DELETE FROM security.users WHERE username LIKE 'test_price_e2e_%'",
)


def _wipe(engine: Engine) -> None:
    """按子表→父表清掉本 lane 的 `TEST_PRICE_E2E_` 行。"""
    with engine.begin() as conn:
        # Capture only credentials selected by these exact fixture shops before
        # deleting the shops (their owned App rows use ON DELETE CASCADE).
        credentials = conn.execute(
            text(
                "SELECT c.id, c.external_account_id, c.service_id "
                "FROM commerce.shops s JOIN integration.credentials c "
                "ON c.id = s.credential_id "
                "WHERE s.platform = 'tiktok' AND c.provider = 'tiktok' "
                "AND c.external_account_id = s.shop_id "
                "AND c.service_id = s.service_id "
                "AND ((s.shop_id = :seller_a AND s.account_name = :account_a) "
                "OR (s.shop_id = :seller_b AND s.account_name = :account_b))"
            ),
            {
                "seller_a": SHOP_A.seller,
                "account_a": SHOP_A.account_name,
                "seller_b": SHOP_B.seller,
                "account_b": SHOP_B.account_name,
            },
        ).all()
        for statement in _WIPE_STATEMENTS:
            # pi-lens-ignore: python-sql-injection
            conn.execute(text(statement), {"ts": FX_SEED_TS, "name": API_KEY_NAME})
        for credential_id, shop_id, service_id in credentials:
            conn.execute(
                text(
                    "DELETE FROM integration.credentials c WHERE c.id = :credential_id "
                    "AND c.provider = 'tiktok' AND c.external_account_id = :shop_id "
                    "AND c.service_id = :service_id AND NOT EXISTS "
                    "(SELECT 1 FROM commerce.shops s WHERE s.credential_id = c.id)"
                ),
                {
                    "credential_id": credential_id,
                    "shop_id": shop_id,
                    "service_id": service_id,
                },
            )


def _seed_fx(sess: Session) -> int:
    # pi-lens-ignore: python-sql-injection
    snapshot_id = sess.execute(
        text(
            "INSERT INTO fx.exchange_rate_snapshots "
            "(base_code, upstream_last_update, next_update_at, fetched_at, rates_count) "
            "VALUES ('USD', :ts, :next_ts, now(), 3) RETURNING id"
        ),
        {"ts": FX_SEED_TS, "next_ts": FX_NEXT_UPDATE_TS},
    ).scalar_one()
    for code, rate in (("USD", "1"), ("CNY", str(USD_CNY)), ("VND", str(USD_VND))):
        # pi-lens-ignore: python-sql-injection
        sess.execute(
            text(
                "INSERT INTO fx.exchange_rates (snapshot_id, base_code, target_code, rate) "
                "VALUES (:sid, 'USD', :code, :rate)"
            ),
            {"sid": snapshot_id, "code": code, "rate": rate},
        )
    return int(snapshot_id)


def _seed_api_key(sess: Session) -> str:
    """只读 API key（页面与 API 都由它鉴权）；真实提交，app 才查得到。"""
    key_hash = hashlib.sha256(API_KEY_PLAINTEXT.encode()).hexdigest()
    # pi-lens-ignore: python-sql-injection
    sess.execute(
        text(
            "INSERT INTO security.api_keys (key_hash, key_prefix, name, role, status) "
            "VALUES (:hash, :prefix, :name, 'readonly', 'active') "
            "ON CONFLICT (key_hash) DO UPDATE SET "
            "key_prefix = EXCLUDED.key_prefix, name = EXCLUDED.name, "
            "role = EXCLUDED.role, status = EXCLUDED.status"
        ),
        {
            "hash": key_hash,
            "prefix": API_KEY_PLAINTEXT[:16],
            "name": API_KEY_NAME,
        },
    )
    return API_KEY_PLAINTEXT


def _seed_login_user(sess: Session) -> None:
    """真实 `security.users` TEST 用户（viewer 角色，可登录 spu-roi 页）。

    用 app 自己的 `accounts.service.create_user`（同一套 argon2 哈希与密码策略），
    浏览器再走真实 `POST /v2/auth/login` 拿 cookie；不硬编码生产口令、不绕过登录。
    """
    from tts_erp_v2.accounts import service  # 局部导入：仅供本 leg 使用

    service.create_user(
        sess,
        username=LOGIN_USERNAME,
        display_name=f"{PREFIX_TEST} 登录用户",
        password=LOGIN_CREDENTIAL,
        roles=[LOGIN_ROLE],
        actor="spu-price-e2e",
    )


def _day_timestamps(day: str) -> tuple[datetime, datetime]:
    """订单时间取当日 08:00Z（店铺本地 UTC+7 → 15:00，绝不跨日）。"""
    moment = datetime.fromisoformat(f"{day}T08:00:00+00:00")
    return moment, moment


def _seed_shop(sess: Session, spec: SeedShop) -> SeededShop:
    account = ChannelAccount(
        platform="tiktok",
        shop_id=spec.seller,
        account_name=spec.account_name,
        region=spec.region,
        status="active",
    )
    sess.add(account)
    sess.flush()
    authorize_test_shop(sess, account.id, account.shop_id)

    products: dict[str, ChannelProduct] = {}
    costs_seeded: set[str] = set()
    for ordinal, line in enumerate(spec.lines):
        product = products.get(line.spu_id)
        if product is None:
            product = ChannelProduct(
                shop_pk=account.id,
                spu_id=line.spu_id,
                title=f"{line.spu_id} 标题",
                status="ACTIVATE",
                main_image_url="https://img.test/price-e2e.png",
            )
            sess.add(product)
            sess.flush()
            products[line.spu_id] = product
        if line.unit_cost_cny is not None and line.spu_id not in costs_seeded:
            sess.add(
                ManualProductCost(
                    spu_pk=product.id,
                    unit_cost=line.unit_cost_cny,
                    currency="CNY",
                    note=f"{PREFIX_TEST} 人工成本",
                    created_by="spu-price-e2e",
                )
            )
            costs_seeded.add(line.spu_id)

        order_time, paid_at = _day_timestamps(line.day)
        key = f"{line.spu_id}_{line.day}_{ordinal}"
        order = SalesOrder(
            shop_pk=account.id,
            order_id=f"{PREFIX_TEST}_ORDER_{key}",
            status=PAID_STATUS,
            currency=line.currency,
            paid_at=paid_at,
            order_time=order_time,
            payment_amount=Decimal(0),
            total_amount=Decimal(0),
        )
        sess.add(order)
        sess.flush()
        sales_line = SalesOrderLine(
            order_pk=order.id,
            external_line_id=f"{PREFIX_TEST}_LINE_{key}",
            spu_pk=product.id,
            quantity=Decimal(line.quantity),
            unit_price=Decimal(0),
            currency=line.currency,
        )
        sess.add(sales_line)
        sess.flush()
        if not line.observed:
            continue

        raw = RawRecord(
            endpoint="/order/202309/orders/search",
            external_id=f"{PREFIX_TEST}_RAW_{key}",
            payload={"order_id": order.order_id},
            payload_hash=hashlib.sha256(key.encode()).hexdigest(),
        )
        sess.add(raw)
        sess.flush()
        sess.add(
            SalesOrderLinePriceObservation(
                shop_pk=account.id,
                order_pk=order.id,
                external_line_id=sales_line.external_line_id,
                raw_record_id=raw.id,
                source_endpoint="ORDER_SEARCH",
                source_payload_hash=f"{PREFIX_TEST}_PAYLOAD_{key}",
                semantic_observation_hash=f"{PREFIX_TEST}_SEM_{key}",
                source_order_version_at=order_time,
                source_captured_at=order_time,
                spu_pk=product.id,
                raw_quantity=Decimal(line.quantity),
                effective_quantity=Decimal(line.quantity),
                quantity_status="OBSERVED",
                line_status_raw=PAID_STATUS,
                parent_payment_status=PAID_STATUS,
                gift_status="NOT_GIFT",
                original_price_native=line.original_native,
                paid_price_native=line.paid_native,
                currency=line.currency,
                original_price_status=(
                    "OBSERVED" if line.original_native is not None else "MISSING"
                ),
                paid_price_status=(
                    "OBSERVED" if line.paid_native is not None else "MISSING"
                ),
            )
        )
        sess.flush()

    if spec.focused:
        for spu_id in sorted(products):
            sess.add(FocusedSpu(shop_pk=account.id, spu_id=spu_id, active=True))
        sess.flush()
    return SeededShop(pk=int(account.id), spec=spec)


@contextmanager
def priced_test_database(db_url: str) -> Iterator[PriceScene]:
    """在隔离测试库里落一套价格场景，退出时清干净并断开 engine。"""
    engine = make_engine(db_url)
    try:
        _wipe(engine)
        with Session(engine) as sess:
            snapshot_id = _seed_fx(sess)
            api_key = _seed_api_key(sess)
            _seed_login_user(sess)
            shop_a = _seed_shop(sess, SHOP_A)
            shop_b = _seed_shop(sess, SHOP_B)
            sess.commit()
        yield PriceScene(
            shop_a=shop_a,
            shop_b=shop_b,
            fx_snapshot_id=snapshot_id,
            api_key=api_key,
            login_username=LOGIN_USERNAME,
            login_credential=LOGIN_CREDENTIAL,
        )
    finally:
        _wipe(engine)
        engine.dispose()


def is_test_shaped(db_url: str) -> bool:
    """DB 名必须含 `test`——防止把价格造数打进生产库。"""
    name = db_url.rsplit("/", 1)[-1].split("?", 1)[0]
    return "test" in name
