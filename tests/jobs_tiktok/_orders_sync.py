"""orders job 增量同步、水位推进、解析失败与上游错误（由 test_orders_job.py 无损拆分而来）。"""


from __future__ import annotations

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tests.jobs_tiktok._orders_fixtures import (
    FakeProxy,
    _make_channel_account,
    _order_payload,
)
from tts_erp_v2.db.models import (
    ChannelProduct,
    RawRecord,
    SalesOrder,
    SalesOrderLine,
    SyncIssue,
    SyncJob,
)
from tts_erp_v2.jobs.tiktok import orders as orders_job
from tts_erp_v2.jobs.tiktok.orders import run as run_orders
from tts_erp_v2.sync_worker import watermarks
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

# ─── Happy path ────────────────────────────────────────────────────


def test_orders_first_run_writes_raw_records_and_normalized_rows(
    db_session,
) -> None:
    """No prior watermark → first run ingests everything; raw_records +
    sales_orders + sales_order_lines all populated."""
    account = _make_channel_account(db_session)
    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000001",
                            update_time=1_700_000_100,
                            status="UNSHIPPED",
                            lines=[
                                {
                                    "line_id": "L1",
                                    "product_id": "P1",
                                    "sku_id": "S1",
                                    "product_name": "TEST prod 1",
                                    "sku_name": "TEST sku 1",
                                    "quantity": 1,
                                    "sale_price": {
                                        "amount": "12.50",
                                        "currency": "USD",
                                    },
                                },
                            ],
                        ),
                        _order_payload(
                            order_id="5800000000000002",
                            update_time=1_700_000_200,
                            status="TO_FULFILL",
                        ),
                    ],
                    "next_page_token": "page_2_tok",
                },
            },
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000003",
                            update_time=1_700_000_300,
                            status="SHIPPED",
                        ),
                    ],
                    "next_page_token": "",
                },
            },
        ]
    )

    sync_row, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )

    # ── sync_jobs row reflects the run ────────────────────────────
    assert sync_row.status == "succeeded"
    assert result.rows_total == 3
    assert result.rows_inserted == 3
    assert sync_row.rows_failed == 0

    # ── raw_records: one per order ─────────────────────────────────
    raw_ids = {
        r.external_id
        for r in db_session.execute(
            select(RawRecord).where(
                RawRecord.external_id.in_(
                    [
                        "5800000000000001",
                        "5800000000000002",
                        "5800000000000003",
                    ]
                )
            )
        )
        .scalars()
        .all()
    }
    assert raw_ids == {
        "5800000000000001",
        "5800000000000002",
        "5800000000000003",
    }

    # ── sales_orders: 3 rows, all upserted ─────────────────────────
    order_rows = (
        db_session.execute(
            select(SalesOrder).where(
                SalesOrder.order_id.in_(
                    [
                        "5800000000000001",
                        "5800000000000002",
                        "5800000000000003",
                    ]
                )
            )
        )
        .scalars()
        .all()
    )
    assert {o.order_id for o in order_rows} == {
        "5800000000000001",
        "5800000000000002",
        "5800000000000003",
    }
    assert all(o.shop_pk == account.id for o in order_rows)
    assert all(o.raw_record_id is not None for o in order_rows)

    # ── sales_order_lines: only the one order had lines ────────────
    lines = (
        db_session.execute(
            select(SalesOrderLine).where(SalesOrderLine.external_line_id == "L1")
        )
        .scalars()
        .all()
    )
    assert len(lines) == 1
    assert lines[0].external_line_id == "L1"
    assert lines[0].external_product_id_snapshot == "P1"
    assert lines[0].external_variant_id_snapshot == "S1"

    # ── sync_cursors: watermark advanced to max update_time ms ────
    cursor_value = watermarks.get_cursor(
        db_session, job_name="tiktok.orders", scope=account.shop_id
    )
    assert cursor_value == 1_700_000_300_000  # ms = s × 1000


def test_orders_line_without_quantity_defaults_to_one(db_session) -> None:
    """TikTok 202309 line_items[] = one row per piece and does NOT send
    a ``quantity`` field (verified on live payloads 2026-09-06: 0/3686
    lines carry it; a 2-piece order arrives as two identical lines with
    distinct line_ids). A line that omits quantity must be stored as
    exactly 1 unit; if upstream ever does send a real quantity we keep
    it (future-proof). Regression: these lines used to be stored with
    quantity=NULL, zeroing every line-aggregated revenue report.
    """
    account = _make_channel_account(db_session)
    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000099",
                            update_time=1_700_000_999,
                            status="UNSHIPPED",
                            lines=[
                                {
                                    "line_id": "L_NOQTY",
                                    "product_id": "P1",
                                    "sku_id": "S1",
                                    "product_name": "TEST prod 1",
                                    "sku_name": "TEST sku 1",
                                    # NOTE: TikTok 202309 does not
                                    # include ``quantity`` on the line
                                    "sale_price": {
                                        "amount": "12.50",
                                        "currency": "USD",
                                    },
                                },
                                {
                                    "line_id": "L_QTY3",
                                    "product_id": "P1",
                                    "sku_id": "S1",
                                    "product_name": "TEST prod 1",
                                    "sku_name": "TEST sku 1",
                                    "quantity": 3,
                                    "sale_price": {
                                        "amount": "12.50",
                                        "currency": "USD",
                                    },
                                },
                            ],
                        ),
                    ],
                    "next_page_token": "",
                },
            },
        ]
    )

    sync_row, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )
    assert sync_row.status == "succeeded"
    assert result.rows_failed == 0

    lines = (
        db_session.execute(
            select(SalesOrderLine).where(
                SalesOrderLine.external_line_id.in_(["L_NOQTY", "L_QTY3"])
            )
        )
        .scalars()
        .all()
    )
    by_id = {ln.external_line_id: ln for ln in lines}
    assert set(by_id) == {"L_NOQTY", "L_QTY3"}
    # Missing upstream quantity → exactly one unit per line (per-piece model).
    assert by_id["L_NOQTY"].quantity == 1
    # Explicit upstream quantity is honoured.
    assert by_id["L_QTY3"].quantity == 3


def test_orders_line_links_spu_when_catalog_known(db_session) -> None:
    """写入时按 external_product_id_snapshot 关联 products_spu(同店)。

    Regression 2026-09-06: orders job 曾永远留 spu_pk NULL("later
    join"注释),导致 8-31 后新单整单从 SPU 级报表消失。目录已含该
    产品时,行应在写库时就带上 spu_pk。
    """
    account = _make_channel_account(db_session)
    prod = ChannelProduct(shop_pk=account.id, spu_id="P1", title="TEST 目录商品")
    db_session.add(prod)
    prod_num = ChannelProduct(
        shop_pk=account.id, spu_id="999888777", title="TEST 目录数字 id"
    )
    db_session.add(prod_num)
    db_session.flush()

    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000088",
                            update_time=1_700_000_888,
                            status="UNSHIPPED",
                            lines=[
                                {
                                    "line_id": "L_SPU1",
                                    "product_id": "P1",
                                    "sku_id": "S1",
                                    "quantity": 1,
                                    "sale_price": {
                                        "amount": "12.50",
                                        "currency": "USD",
                                    },
                                },
                                {
                                    "line_id": "L_SPU_NUMERIC",
                                    "product_id": 999888777,  # JSON number
                                    "sku_id": "S8",
                                    "quantity": 1,
                                    "sale_price": {
                                        "amount": "11.00",
                                        "currency": "USD",
                                    },
                                },
                                {
                                    "line_id": "L_SPU_MISSING",
                                    "product_id": "P_NOT_IN_CATALOG",
                                    "sku_id": "S9",
                                    "quantity": 1,
                                    "sale_price": {
                                        "amount": "8.00",
                                        "currency": "USD",
                                    },
                                },
                            ],
                        ),
                    ],
                    "next_page_token": "",
                },
            },
        ]
    )

    sync_row, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )
    assert sync_row.status == "succeeded"
    assert result.rows_failed == 0

    lines = (
        db_session.execute(
            select(SalesOrderLine).where(
                SalesOrderLine.external_line_id.in_(
                    ["L_SPU1", "L_SPU_NUMERIC", "L_SPU_MISSING"]
                )
            )
        )
        .scalars()
        .all()
    )
    by_id = {ln.external_line_id: ln for ln in lines}
    assert by_id["L_SPU1"].spu_pk == prod.id  # 目录命中 → 直接关联
    assert by_id["L_SPU_NUMERIC"].spu_pk == prod_num.id  # 数字 id 归一化后命中
    assert by_id["L_SPU_MISSING"].spu_pk is None  # 目录缺失 → 留 NULL 待 products 回填


def test_orders_second_run_advances_watermark_only(db_session) -> None:
    """A second run with the cursor advanced picks up only newer orders
    and the cursor advances again. Idempotency: re-seen order is upserted
    (update) without duplicating."""
    account = _make_channel_account(db_session)
    watermarks.set_cursor(
        db_session,
        job_name="tiktok.orders",
        scope=account.shop_id,
        cursor_epoch_ms=1_700_000_300_000,
    )
    db_session.commit()

    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000004",
                            update_time=1_700_000_400,
                            status="SHIPPED",
                        ),
                    ],
                    "next_page_token": "",
                },
            },
        ]
    )

    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )

    assert result.rows_inserted == 1
    assert result.rows_total == 1
    # The second-run request must carry update_time_ge derived from
    # the stored cursor (seconds = ms / 1000).
    assert proxy.requests[0]["body"].get("update_time_ge") == 1_700_000_300
    cursor = watermarks.get_cursor(
        db_session, job_name="tiktok.orders", scope=account.shop_id
    )
    assert cursor == 1_700_000_400_000


def test_orders_re_upsert_is_idempotent(db_session) -> None:
    """Re-running on the same window with the same order must update
    the existing sales_orders row, not insert a duplicate."""
    account = _make_channel_account(db_session)
    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000099",
                            update_time=1_700_001_000,
                            status="SHIPPED",
                        ),
                    ],
                    "next_page_token": "",
                },
            },
        ]
    )

    # First run
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )
    first_count = len(
        db_session.execute(
            select(SalesOrder).where(SalesOrder.order_id == "5800000000000099")
        )
        .scalars()
        .all()
    )
    assert first_count == 1

    # Reset watermark so the second run re-sees the same row.
    watermarks.set_cursor(
        db_session,
        job_name="tiktok.orders",
        scope=account.shop_id,
        cursor_epoch_ms=1_700_000_000_000,
    )
    db_session.commit()

    # Second run on the same order
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )

    # No new row, just an update.
    second_count = len(
        db_session.execute(
            select(SalesOrder).where(SalesOrder.order_id == "5800000000000099")
        )
        .scalars()
        .all()
    )
    assert second_count == 1
    assert (
        result.rows_inserted == 1
    )  # upsert counts as insert for JobResult bookkeeping


# ─── Parse failures ────────────────────────────────────────────────


def test_orders_parse_failure_writes_sync_issue_continues(db_session) -> None:
    """An order missing required fields (e.g. order_id) → sync_issues row;
    main job does NOT abort."""
    account = _make_channel_account(db_session)
    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        # Missing order_id → ParseError
                        {
                            "order_status": "UNSHIPPED",
                            "currency": "USD",
                            "update_time": 1_700_000_500,
                        },
                        # Valid order follows
                        _order_payload(
                            order_id="5800000000000010",
                            update_time=1_700_000_600,
                            status="UNSHIPPED",
                        ),
                    ],
                    "next_page_token": "",
                },
            },
        ]
    )

    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )

    # 2 orders seen, 1 failed to parse, 1 ingested
    assert result.rows_total == 2
    assert result.rows_failed == 1
    assert result.rows_inserted == 1

    # sync_issues: 1 row, issue_type=PARSE_ERROR (or similar)
    issues = (
        db_session.execute(
            select(SyncIssue).where(SyncIssue.job_name == "tiktok.orders")
        )
        .scalars()
        .all()
    )
    assert len(issues) == 1
    assert issues[0].job_name == "tiktok.orders"
    assert issues[0].issue_type == "PARSE_ERROR"
    # The valid order still landed
    valid_orders = (
        db_session.execute(
            select(SalesOrder).where(SalesOrder.order_id == "5800000000000010")
        )
        .scalars()
        .all()
    )
    assert len(valid_orders) == 1
    assert valid_orders[0].order_id == "5800000000000010"


# ─── Upstream errors ───────────────────────────────────────────────


def test_orders_non_zero_upstream_code_fails_sync_job(db_session) -> None:
    """Upstream returning ``code != 0`` aborts the job → status='failed'."""
    account = _make_channel_account(db_session)
    proxy = FakeProxy(
        pages=[
            {
                "code": 105005,
                "message": "Access denied",
                "data": None,
            },
        ]
    )

    with pytest.raises(orders_job.UpstreamJobError):
        invoke_seeded_job(run_with_sync_job,
            db_session,
            job_name="tiktok.orders",
            credential_id=account.credential_id,
            inner=run_orders,
            inner_kwargs={
                "proxy_call": proxy,
                "shop_id": account.shop_id,
            },
        )

    # Filter by credential_id — prod has 649 tiktok.orders SyncJobs that
    # would otherwise inflate the count.
    rows = (
        db_session.execute(
            select(SyncJob).where(
                SyncJob.job_name == "tiktok.orders",
                SyncJob.credential_id == account.credential_id,
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].status == "failed"
    assert "105005" in (rows[0].error_message or "")


# ─── Empty pages ───────────────────────────────────────────────────


def test_orders_empty_response_is_a_noop(db_session) -> None:
    """First run with no orders → sync_jobs succeeded, 0 rows, cursor
    stays None (no watermark advance on empty data)."""
    account = _make_channel_account(db_session)
    proxy = FakeProxy(
        pages=[
            {"code": 0, "message": "ok", "data": {"orders": [], "next_page_token": ""}},
        ]
    )

    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
        },
    )

    assert result.rows_total == 0
    assert result.rows_inserted == 0
    assert result.cursor is None
    cursor = watermarks.get_cursor(
        db_session, job_name="tiktok.orders", scope=account.shop_id
    )
    assert cursor is None
