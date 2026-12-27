"""1688 采集快照必须防乱序覆盖，且不能把残缺的退款证据标记为最新。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import (
    AlibabaOrder,
    AlibabaOrderDetail,
    AlibabaRefund,
    PluginLog,
)
from tts_erp_v2.plugin.alibaba.intake import (
    DumpDomain,
    DumpIntakeRequest,
    IntakeStatus,
    intake_dump,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

ACCOUNT = "TEST_1688_guard"
ORDER_ID = "TEST_guard_order"
REFUND_ID = "TEST_guard_refund"
AT = datetime(2026, 12, 20, tzinfo=UTC)
LATER = AT + timedelta(minutes=5)
ORDER = {
    "idStr": ORDER_ID,
    "status": "waitbuyerreceive",
    "sumPayment": "1150",
    "sellerInfo": {"companyName": "TEST_vendor"},
    "orderEntries": [
        {
            "entryId": "TEST_a",
            "quantity": 2,
            "entryExtension": {"refundId": REFUND_ID, "refundStatus": "refundsuccess"},
        },
        {"entryId": "TEST_b", "quantity": 1},
    ],
}
DETAIL = {
    "id": ORDER_ID,
    "gmtGoodsSend": "2026-12-18 08:00:00",
    "logistics": {"billNo": "TEST_bill", "logisticsCompanyName": "TEST_company"},
    "orderEntries": [
        {"id": "TEST_a", "refundCount": 1},
        {"id": "TEST_b", "refundCount": 0},
    ],
}
CARD = {
    "refundId": REFUND_ID,
    "orderId": ORDER_ID,
    "titleType": "退款成功",
    "disputeType": "TEST_dispute",
}
LIST = DumpDomain.ORDER_LIST
QUERY = DumpDomain.ORDER_DETAIL
REFUND = DumpDomain.REFUND_LIST
MODELS = {LIST: AlibabaOrder, QUERY: AlibabaOrderDetail, REFUND: AlibabaRefund}


def _send(
    session: Session,
    domain: DumpDomain,
    at: datetime,
    *rows: dict,
    account: str = ACCOUNT,
) -> int:
    if domain == LIST:
        body = {"data": {"data": {"result": json.dumps({"data": {"data": rows}})}}}
    elif domain == QUERY:
        body = {"data": {"model": rows[0]}}
    else:
        body = {"data": {"data": {"cardBlocks": list(rows)}}}
    outcome = intake_dump(
        session,
        request=DumpIntakeRequest(
            domain=domain,
            account_id=account,
            endpoint="/TEST_mtop",
            captured_at=at,
            response_body=body,
            main_order_id=ORDER_ID if domain == QUERY else None,
        ),
    )
    assert outcome.status == IntakeStatus.ACCEPTED
    return outcome.rows_written


@pytest.mark.parametrize(
    ("domain", "payload", "change"),
    [
        (LIST, ORDER, {"status": "success"}),
        (QUERY, DETAIL, {"logistics": {"billNo": "TEST_new"}}),
        (REFUND, CARD, {"titleType": "已退款"}),
    ],
)
def test_stale_dump_is_noop_and_counted_per_account(
    db_session: Session, domain: DumpDomain, payload: dict, change: dict
) -> None:
    latest = {**payload, **change}
    assert _send(db_session, domain, LATER, latest) == 1
    model = MODELS[domain]
    stmt = select(model).where(model.account_id == ACCOUNT)
    original_update = db_session.scalars(stmt).one().updated_at
    db_session.commit()
    assert _send(db_session, domain, AT, payload) == 0
    assert _send(db_session, domain, AT, payload, account=ACCOUNT + "_other") == 1
    row = db_session.scalars(stmt).one()
    assert row.raw_payload == latest
    assert (row.captured_at, row.updated_at) == (LATER, original_update)
    context = db_session.scalar(
        select(PluginLog.context).where(
            PluginLog.seller_id == ACCOUNT, PluginLog.occurred_at == AT
        )
    )
    assert context["rows_written"] == 0
    assert context["parse_error_class"] is None


@pytest.mark.parametrize(
    ("domain", "payload", "patch"),
    [
        (LIST, ORDER, {"orderEntries": None}),
        (LIST, ORDER, {"orderEntries": []}),
        (LIST, ORDER, {"orderEntries": [{}, {}]}),
        (LIST, ORDER, {"orderEntries": ORDER["orderEntries"][:1]}),
        (
            LIST,
            ORDER,
            {
                "orderEntries": [
                    {"entryId": "TEST_a", "quantity": 2},
                    ORDER["orderEntries"][1],
                ]
            },
        ),
        (LIST, ORDER, {"status": " "}),
        (QUERY, DETAIL, {"orderEntries": None}),
        (
            QUERY,
            DETAIL,
            {"orderEntries": [{"id": "TEST_a"}, DETAIL["orderEntries"][1]]},
        ),
        (
            QUERY,
            DETAIL,
            {
                "orderEntries": [
                    {"id": "TEST_a", "refundCount": "bad"},
                    DETAIL["orderEntries"][1],
                ]
            },
        ),
        (REFUND, CARD, {"titleType": "  "}),
    ],
)
def test_incomplete_evidence_does_not_advance_snapshot(
    db_session: Session, domain: DumpDomain, payload: dict, patch: dict
) -> None:
    assert _send(db_session, domain, AT, payload) == 1
    assert _send(db_session, domain, LATER, {**payload, **patch}) == 0
    model = MODELS[domain]
    row = db_session.scalars(select(model).where(model.account_id == ACCOUNT)).one()
    assert (row.raw_payload, row.captured_at) == (payload, AT)


def test_valid_updates_preserve_optional_fields_and_explicit_zeros(
    db_session: Session,
) -> None:
    assert _send(db_session, LIST, AT, ORDER) == 1
    assert _send(db_session, QUERY, AT, DETAIL) == 1
    assert _send(db_session, REFUND, AT, CARD) == 1
    order = {**ORDER, "status": "success", "sumPayment": "0", "sellerInfo": {}}
    detail = {
        "id": ORDER_ID,
        "logistics": {"billNo": " "},
        "orderEntries": [
            {"id": "TEST_b", "refundCount": 0},
            {"id": "TEST_a", "refundCount": 0},
        ],
    }
    assert _send(db_session, LIST, AT, order) == 1  # 同一采集时间仍允许补正
    assert _send(db_session, QUERY, LATER, detail) == 1
    assert (
        _send(
            db_session,
            REFUND,
            LATER,
            {**CARD, "titleType": "已退款", "disputeType": None},
        )
        == 1
    )
    order_row = db_session.scalars(
        select(AlibabaOrder).filter_by(account_id=ACCOUNT)
    ).one()
    assert (order_row.status, order_row.sum_payment_cents, order_row.seller_info) == (
        "success",
        0,
        ORDER["sellerInfo"],
    )
    detail_row = db_session.scalars(
        select(AlibabaOrderDetail).filter_by(account_id=ACCOUNT)
    ).one()
    assert detail_row.logistics_bill_no == "TEST_bill"
    assert detail_row.logistics_company == "TEST_company"
    assert detail_row.gmt_goods_send == datetime(2026, 12, 18, tzinfo=UTC)
    assert (detail_row.raw_payload, detail_row.captured_at) == (detail, LATER)
    card = db_session.scalars(select(AlibabaRefund).filter_by(account_id=ACCOUNT)).one()
    assert (card.title_type, card.dispute_type) == ("已退款", "TEST_dispute")


@pytest.mark.parametrize(
    ("domain", "payload", "key", "change"),
    [
        (LIST, ORDER, "idStr", {"status": "success"}),
        (REFUND, CARD, "refundId", {"titleType": "已退款"}),
    ],
)
def test_mixed_batch_counts_distinct_applied_keys(
    db_session: Session, domain: DumpDomain, payload: dict, key: str, change: dict
) -> None:
    assert _send(db_session, domain, LATER, payload) == 1
    fresh = {**payload, key: "TEST_new"}
    corrected = {**fresh, **change}
    assert _send(db_session, domain, AT, payload, fresh, corrected) == 1
    model = MODELS[domain]
    rows = db_session.scalars(
        select(model.raw_payload).where(model.account_id == ACCOUNT)
    ).all()
    assert len(rows) == 2 and corrected in rows


@pytest.mark.parametrize(
    "bad", [{}, {"calAmount": "2"}, {"realAmount": None}, "bad", 0]
)
def test_quantity_object_cannot_be_replaced_by_missing_amount(
    db_session: Session, bad: object
) -> None:
    initial = {
        **ORDER,
        "orderEntries": [
            {
                "entryId": "TEST_1",
                "quantity": {
                    "realAmountStr": "2",
                    "realAmount": 2.0,
                    "calAmount": "2",
                    "amountFactor": 1.0,
                },
            }
        ],
    }
    assert _send(db_session, LIST, AT, initial) == 1
    invalid = {**ORDER, "orderEntries": [{"entryId": "TEST_1", "quantity": bad}]}
    assert _send(db_session, LIST, LATER, invalid) == 0
    corrected = {
        **ORDER,
        "orderEntries": [{"entryId": "TEST_1", "quantity": {"realAmount": 2.0}}],
    }
    assert _send(db_session, LIST, LATER, corrected) == 1


@pytest.mark.parametrize(
    ("domain", "payload"), [(LIST, ORDER), (QUERY, DETAIL), (REFUND, CARD)]
)
def test_legacy_null_timestamp_and_null_json_allow_refresh(
    db_session: Session, domain: DumpDomain, payload: dict
) -> None:
    model = MODELS[domain]
    values = {
        "account_id": ACCOUNT,
        "order_id": ORDER_ID,
        "captured_at": None,
        "raw_payload": None,
    }
    if domain == LIST:
        values["order_entries"] = None
    if domain == REFUND:
        values["refund_id"] = REFUND_ID
    db_session.add(model(**values))
    db_session.commit()
    assert _send(db_session, domain, AT, payload) == 1
    row = db_session.scalars(select(model).filter_by(account_id=ACCOUNT)).one()
    assert (row.raw_payload, row.captured_at) == (payload, AT)


def test_incomplete_duplicate_does_not_erase_same_page_order(
    db_session: Session,
) -> None:
    assert (
        _send(db_session, LIST, AT, ORDER, {"idStr": ORDER_ID, "status": "success"})
        == 1
    )
    row = db_session.scalars(select(AlibabaOrder).filter_by(account_id=ACCOUNT)).one()
    assert row.raw_payload == ORDER
    assert row.order_entries == ORDER["orderEntries"]


@pytest.mark.parametrize(
    ("domain", "payload", "key"), [(LIST, ORDER, "entryId"), (QUERY, DETAIL, "id")]
)
def test_repeated_entry_id_does_not_advance_snapshot(
    db_session: Session, domain: DumpDomain, payload: dict, key: str
) -> None:
    first = payload["orderEntries"][0]
    original = {**payload, "orderEntries": [first]}
    duplicate = {**first, key: "TEST_other", key + "Str": first[key]}
    assert _send(db_session, domain, AT, original) == 1
    assert (
        _send(
            db_session, domain, LATER, {**payload, "orderEntries": [first, duplicate]}
        )
        == 0
    )
    row = db_session.scalars(select(MODELS[domain]).filter_by(account_id=ACCOUNT)).one()
    assert (row.raw_payload, row.captured_at) == (original, AT)


@pytest.mark.parametrize(("domain", "payload"), [(LIST, ORDER), (QUERY, DETAIL)])
def test_corrected_snapshot_replaces_legacy_duplicate_and_empty_entries(
    db_session: Session, domain: DumpDomain, payload: dict
) -> None:
    first = payload["orderEntries"][0]
    entries = [first, first, {}, None]
    legacy = {**payload, "orderEntries": entries}
    model = MODELS[domain]
    row = model(
        account_id=ACCOUNT, order_id=ORDER_ID, raw_payload=legacy, captured_at=AT
    )
    if domain == LIST:
        row.order_entries = entries
    db_session.add(row)
    db_session.commit()
    corrected = {**payload, "orderEntries": [first]}
    assert _send(db_session, domain, LATER, corrected) == 1
    db_session.refresh(row)
    assert (row.raw_payload, row.captured_at) == (corrected, LATER)


@pytest.mark.parametrize(("domain", "payload"), [(LIST, ORDER), (QUERY, DETAIL)])
def test_uncoded_entries_with_evidence_still_count_individually(
    db_session: Session, domain: DumpDomain, payload: dict
) -> None:
    initial = {**payload, "orderEntries": [{"quantity": 1}, {"quantity": 1}]}
    assert _send(db_session, domain, AT, initial) == 1
    invalid = {**payload, "orderEntries": [{"quantity": 1}, {}]}
    assert _send(db_session, domain, LATER, invalid) == 0


@pytest.mark.parametrize(
    ("channel", "rid", "phase"),
    [
        ("regular", "refundId", "refundStatus"),
        ("afterSale", "refundIdForAs", "refundStatusForAs"),
    ],
)
def test_missing_pending_refund_preserves_original_time_until_fresh_snapshot(
    db_session: Session,
    channel: str,
    rid: str,
    phase: str,
) -> None:
    a, b = ORDER["orderEntries"]
    pending = {rid: REFUND_ID, phase: "waitselleragree"}
    original = {**ORDER, "orderEntries": [{**a, "entryExtension": pending}, b]}
    assert _send(db_session, LIST, AT, original) == 1
    fresh = {
        **ORDER,
        "status": "success",
        "orderEntries": [
            b,
            {
                "entryId": "TEST_a",
                "quantity": {"realAmountStr": "2"},
                "entryExtension": {"sku": "TEST_1"},
            },
        ],
    }
    assert _send(db_session, LIST, LATER, fresh) == 1
    stmt = select(AlibabaOrder).filter_by(account_id=ACCOUNT)
    row = db_session.scalars(stmt).one()
    assert (row.captured_at, row.status, row.raw_payload) == (LATER, "success", fresh)
    assert row.order_entries[0] == b
    assert row.order_entries[1]["entryExtension"] == {"sku": "TEST_1", **pending}
    assert row.order_entries[1]["_erpCarriedRefundAt"] == {channel: AT.isoformat()}
    db_session.commit()
    newest = LATER + timedelta(hours=1)
    assert _send(db_session, LIST, newest, fresh) == 1
    assert _send(db_session, LIST, AT, original) == 0
    db_session.refresh(row)
    assert row.captured_at == newest
    assert row.order_entries[1]["_erpCarriedRefundAt"] == {channel: AT.isoformat()}
    db_session.commit()
    corrected = {
        **fresh,
        "orderEntries": [
            {**a, "entryExtension": {**pending, phase: "refundsuccess"}},
            b,
        ],
    }
    assert _send(db_session, LIST, newest, corrected) == 1
    db_session.refresh(row)
    assert row.order_entries == corrected["orderEntries"]


@pytest.mark.parametrize(
    "first",
    [
        {"entryId": "TEST_a", "quantity": 1},
        {"entryId": "TEST_b", "quantity": 2},
        {"entryId": "TEST_other", "quantity": 2},
        {
            "entryId": "TEST_a",
            "quantity": 2,
            "entryExtension": {"refundId": "TEST_other"},
        },
        {
            "entryId": "TEST_a",
            "quantity": 2,
            "entryExtension": {"refundStatus": "refundsuccess"},
        },
        {
            "entryId": "TEST_a",
            "quantity": 2,
            "entryExtension": {"refundId": REFUND_ID, "refundStatus": False},
        },
        {"entryId": "TEST_a", "quantity": 2, "entryExtension": "TEST_malformed"},
    ],
)
def test_changed_status_does_not_bypass_invalid_line_or_mix_refunds(
    db_session: Session,
    first: dict,
) -> None:
    assert _send(db_session, LIST, AT, ORDER) == 1
    invalid = {
        **ORDER,
        "status": "success",
        "orderEntries": [first, ORDER["orderEntries"][1]],
    }
    assert _send(db_session, LIST, LATER, invalid) == 0
    row = db_session.scalars(select(AlibabaOrder).filter_by(account_id=ACCOUNT)).one()
    assert (row.captured_at, row.raw_payload) == (AT, ORDER)


def test_preserving_one_channel_does_not_overwrite_the_other(
    db_session: Session,
) -> None:
    a, b = ORDER["orderEntries"]
    after = {"refundIdForAs": "TEST_second", "refundStatusForAs": "waitselleragree"}
    both = {**a, "entryExtension": {**a["entryExtension"], **after}}
    assert _send(db_session, LIST, AT, {**ORDER, "orderEntries": [both, b]}) == 1
    regular = {"refundId": "TEST_fresh", "refundStatus": "refundclose"}
    updated = {
        **a,
        "entryExtension": regular,
        "_erpCarriedRefundAt": {"regular": "TEST_fake"},
    }
    payload = {**ORDER, "orderEntries": [updated, b]}
    assert _send(db_session, LIST, LATER, payload) == 1
    row = db_session.scalars(select(AlibabaOrder).filter_by(account_id=ACCOUNT)).one()
    assert row.order_entries[0]["entryExtension"] == {**regular, **after}
    assert row.order_entries[0]["_erpCarriedRefundAt"] == {"afterSale": AT.isoformat()}
    assert row.raw_payload == payload


def test_cannot_inject_carried_refund_marker(db_session: Session) -> None:
    a, b = ORDER["orderEntries"]
    with_marker = {**a, "_erpCarriedRefundAt": {"regular": "TEST_fake"}}
    assert _send(db_session, LIST, AT, {**ORDER, "orderEntries": [with_marker, b]}) == 1
    row = db_session.scalars(select(AlibabaOrder).filter_by(account_id=ACCOUNT)).one()
    assert row.order_entries == ORDER["orderEntries"]


@pytest.mark.parametrize(("source", "target"), [("", "ForAs"), ("ForAs", "")])
def test_same_refund_can_move_between_channels_without_stale_copy(
    db_session: Session, source: str, target: str
) -> None:
    a, b = ORDER["orderEntries"]
    first = {
        **a,
        "entryExtension": {
            "refundId" + source: REFUND_ID,
            "refundStatus" + source: "waitselleragree",
        },
    }
    last = {
        **a,
        "entryExtension": {
            "refundId" + target + "Str": REFUND_ID,
            "refundStatus" + target: "refundsuccess",
        },
    }
    assert _send(db_session, LIST, AT, {**ORDER, "orderEntries": [first, b]}) == 1
    assert _send(db_session, LIST, LATER, {**ORDER, "orderEntries": [b, last]}) == 1
    row = db_session.scalars(select(AlibabaOrder).filter_by(account_id=ACCOUNT)).one()
    assert row.order_entries == [b, last]
    assert row.captured_at == LATER
    ctx = db_session.scalar(
        select(PluginLog.context).where(
            PluginLog.seller_id == ACCOUNT, PluginLog.occurred_at == LATER
        )
    )
    assert ctx["orders_carried"] == ctx["orders_recheck"] == 0


@pytest.mark.parametrize(
    ("rid", "phase", "other_line"),
    [
        ("TEST_other", "refundsuccess", False),
        (REFUND_ID, None, False),
        (REFUND_ID, "TEST_unknown", False),
        (REFUND_ID, "refundsuccess", True),
    ],
)
def test_channel_change_requires_matching_entry_id_refund_id_and_valid_status(
    db_session: Session, rid: str, phase: str | None, other_line: bool
) -> None:
    assert _send(db_session, LIST, AT, ORDER) == 1
    a, b = ORDER["orderEntries"]
    entries = [{**a, "entryExtension": {}}, dict(b)]
    entries[int(other_line)]["entryExtension"] = {
        "refundIdForAs": rid,
        "refundStatusForAs": phase,
    }
    assert _send(db_session, LIST, LATER, {**ORDER, "orderEntries": entries}) == 0
    row = db_session.scalars(select(AlibabaOrder).filter_by(account_id=ACCOUNT)).one()
    assert (row.order_entries, row.captured_at) == (ORDER["orderEntries"], AT)
