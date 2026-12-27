"""1688 商品行的退款证据只能按行号和退款号关联，不能推断资金到账。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tts_erp_v2.plugin.alibaba.refund_reconciliation import reconcile_order, refund_ids

pytestmark = [pytest.mark.domain_plugin, pytest.mark.layer_unit]

NOW = datetime(2026, 12, 25, tzinfo=UTC)
OLD = NOW - timedelta(days=1)
SUCCESS = {
    "entryId": "TEST_A",
    "quantity": 2,
    "entryExtension": {"refundId": "TEST_R", "refundStatus": "refundsuccess"},
}
PLAIN = {"entryId": "TEST_B", "quantity": 1}


def check(entries, details=None, *, cards=(), at=NOW, issues=None):
    return reconcile_order(
        order_entries=entries,
        order_captured_at=NOW if entries else None,
        detail_payload={"orderEntries": details} if details is not None else None,
        detail_captured_at=at if details is not None else None,
        cards=iter(cards),
        card_order_issues=issues,
    )


def test_partial_by_line_without_card_and_reordered_detail() -> None:
    result = check(
        [SUCCESS, PLAIN],
        [{"id": "TEST_B", "refundCount": 0}, {"id": "TEST_A", "refundCount": "2"}],
    )
    assert result["status"] == "partial_refund"
    assert "missing_card" in result["reasons"]
    assert [e["status"] for e in result["entries"]] == ["full_refund", "no_refund"]
    assert [e["refundCount"] for e in result["entries"]] == [2, 0]
    assert result["entries"][0]["refundStatus"] == "refundsuccess"
    assert (
        result["orderCapturedAt"]
        == result["detailCapturedAt"]
        == "2026-12-25T08:00:00+08:00"
    )


@pytest.mark.parametrize(
    ("count", "at", "status", "reason"),
    [
        (1, NOW, "partial_refund", "missing_card"),
        (2, NOW, "full_refund", "missing_card"),
        (0, NOW, "conflict", "refund_count_conflict"),
        (0, OLD, "incomplete", "stale_detail"),
        (3, OLD, "conflict", "refund_count_conflict"),
        (None, NOW, "incomplete", "missing_refund_count"),
        (-1, NOW, "incomplete", "missing_refund_count"),
        (True, NOW, "incomplete", "missing_refund_count"),
        ("1.5", NOW, "incomplete", "missing_refund_count"),
    ],
)
def test_success_requires_supported_count(count, at, status, reason) -> None:
    result = check([SUCCESS], [{"id": "TEST_A", "refundCount": count}], at=at)
    assert result["status"] == status
    assert reason in result["entries"][0]["reasons"]


def test_success_without_detail_does_not_imply_all_items_refunded() -> None:
    result = check([SUCCESS], cards=[("TEST_R", "退款成功", NOW)])
    assert result["status"] == "incomplete"
    assert result["entries"][0]["refundCount"] is None
    assert result["detailCapturedAt"] is None


@pytest.mark.parametrize(
    ("title", "at", "status", "reason"),
    [
        ("待寄回退货", OLD, "full_refund", "stale_card"),
        ("待寄回退货", NOW, "conflict", "card_status_conflict"),
        ("待寄回退货", None, "conflict", "card_status_conflict"),
        ("退款关闭", OLD, "conflict", "card_status_conflict"),
        ("TEST_未知", NOW, "incomplete", "unknown_card_status"),
    ],
)
def test_only_strictly_older_pending_card_can_be_superseded(
    title, at, status, reason
) -> None:
    result = check(
        [SUCCESS], [{"id": "TEST_A", "refundCount": 2}], cards=[("TEST_R", title, at)]
    )
    assert result["status"] == status
    assert reason in result["reasons"]
    assert result["cards"][0]["titleType"] == title
    assert result["entries"][0]["refundId"] == result["cards"][0]["refundId"]


def test_multiple_entries_per_refund_and_independent_processing_refund() -> None:
    pending = {
        "entryId": "TEST_C",
        "quantity": 1,
        "entryExtension": {"refundStatus": "waitselleragree", "refundId": "TEST_R2"},
    }
    result = check(
        [SUCCESS, {**SUCCESS, "entryId": "TEST_B"}, pending],
        [{"id": "TEST_B", "refundCount": "1"}, {"id": "TEST_A", "refundCount": 2}],
        cards=[("TEST_R2", "商家拒绝退款待修改", NOW), ("TEST_R", "退款成功", NOW)],
    )
    assert result["status"] == "processing"
    assert [e["status"] for e in result["entries"]] == [
        "full_refund",
        "partial_refund",
        "processing",
    ]


def test_missing_link_keeps_all_sources_and_prevents_accidental_match() -> None:
    result = check(
        [SUCCESS],
        [{"id": "TEST_B", "refundCount": 2}],
        cards=[("TEST_OTHER", "退款成功", OLD)],
    )
    assert result["status"] == "incomplete"
    assert "unmatched_card" in result["reasons"]
    assert result["entries"][0]["refundCount"] is None
    assert result["entries"][1]["entryId"] == "TEST_B"
    assert result["entries"][1]["refundCount"] == 2


def test_long_string_ids_take_precedence_over_rounded_values() -> None:
    number = "9999999999999999999"
    entry = {
        "entryIdStr": number,
        "entryId": 10000000000000000000,
        "quantity": "1",
        "entryExtension": {
            "refundId": 10000000000000000000,
            "refundIdStr": number,
            "refundStatus": "refundsuccess",
        },
    }
    result = check(
        [entry],
        [{"id": int(number), "refundCount": 1}],
        cards=[(number, "已退款", NOW)],
    )
    assert result["status"] == "full_refund"
    assert result["entries"][0]["entryId"] == result["entries"][0]["refundId"] == number


@pytest.mark.parametrize(
    ("entries", "details", "status"),
    [
        ([PLAIN], None, "no_refund"),
        ([PLAIN], [{"id": "TEST_B", "refundCount": 1}], "conflict"),
        (
            [{**PLAIN, "entryExtension": {"refundComplaintDoing": True}}],
            None,
            "processing",
        ),
        (
            [{**PLAIN, "entryExtension": {"refundStatus": "refundclosed"}}],
            None,
            "no_refund",
        ),
        (
            [{**PLAIN, "entryExtension": {"refundStatus": "TEST_未知"}}],
            None,
            "incomplete",
        ),
        ([{**PLAIN, "entryExtension": {"refundId": "TEST_R"}}], None, "incomplete"),
        ([SUCCESS, SUCCESS], [{"id": "TEST_A", "refundCount": 2}], "conflict"),
        ([SUCCESS], [{"id": "TEST_A", "refundCount": 1}] * 2, "conflict"),
        ([SUCCESS], [{"id": "TEST_A", "quantity": 3, "refundCount": 2}], "conflict"),
        (
            [{**SUCCESS, "quantity": 0}],
            [{"id": "TEST_A", "refundCount": 2}],
            "incomplete",
        ),
        ([{}, None], [None], "incomplete"),
        ([], None, "incomplete"),
        (None, [{"id": "TEST_A", "refundCount": 1}], "incomplete"),
    ],
)
def test_unconfirmed_and_conflicting_evidence(entries, details, status) -> None:
    assert check(entries, details)["status"] == status


@pytest.mark.parametrize(
    ("quantity", "detail_quantity", "expected"),
    [
        (
            {
                "calAmount": "1",
                "realAmount": 1.0,
                "realAmountStr": "1",
                "amountFactor": 1.0,
            },
            "1.0",
            "full_refund",
        ),
        (
            {
                "calAmount": "2",
                "realAmount": 2.0,
                "realAmountStr": "2",
                "amountFactor": 1.0,
            },
            "2.0",
            "partial_refund",
        ),
        ({"realAmount": 1.5, "realAmountStr": "1.5"}, "1.5", "incomplete"),
    ],
)
def test_1688_quantity_object_and_decimal_string(
    quantity, detail_quantity, expected
) -> None:
    result = check(
        [{**SUCCESS, "quantity": quantity}],
        [{"id": "TEST_A", "quantity": detail_quantity, "refundCount": "1"}],
    )
    assert result["status"] == expected


def test_same_refund_id_with_two_incompatible_states_needs_review() -> None:
    pending = {
        **PLAIN,
        "entryExtension": {"refundId": "TEST_R", "refundStatus": "waitselleragree"},
    }
    result = check([SUCCESS, pending], [{"id": "TEST_A", "refundCount": 2}])
    assert result["status"] == "conflict"
    assert "refund_status_conflict" in result["reasons"]
    assert [entry["status"] for entry in result["entries"]] == [
        "full_refund",
        "processing",
    ]


@pytest.mark.parametrize("extension", [{"refundStatus": 123}, "TEST_bad"])
def test_malformed_status_is_not_absence_of_refund(extension) -> None:
    result = check([{**PLAIN, "entryExtension": extension}])
    assert result["status"] == "incomplete"
    assert "unknown_refund_status" in result["reasons"]


@pytest.mark.parametrize("quantity", ["0", "1.5", "TEST_bad", None, False])
def test_invalid_detail_quantity_prevents_full_refund(quantity) -> None:
    result = check(
        [SUCCESS], [{"id": "TEST_A", "quantity": quantity, "refundCount": 2}]
    )
    assert result["status"] == result["entries"][0]["status"] == "incomplete"
    assert "invalid_detail_quantity" in result["reasons"]


def test_refund_ids_share_line_matching_rules() -> None:
    assert refund_ids(None) == set()
    assert refund_ids(
        [
            SUCCESS,
            SUCCESS,
            PLAIN,
            None,
            {"entryExtension": {"refundId": " "}},
            {"entryExtension": {"refundId": True}},
            {"entryExtension": {"refundId": 123}},
            {"entryExtension": {"refundId": 456, "refundIdStr": "TEST_STR"}},
        ]
    ) == {"TEST_R", "123", "TEST_STR"}


@pytest.mark.parametrize(
    ("issue", "status"),
    [
        ("missing_card_order_id", "incomplete"),
        ("card_order_conflict", "conflict"),
    ],
)
def test_issue_applies_to_unmatched_refund_id_only(issue, status) -> None:
    details = [{"id": "TEST_A", "refundCount": 2}]
    issues = {"TEST_R": issue}
    result = check([SUCCESS], details, issues=issues)
    assert result["status"] == result["entries"][0]["status"] == status
    assert result["reasons"] == result["entries"][0]["reasons"] == [issue]
    matched = check(
        [SUCCESS], details, cards=[("TEST_R", "已退款", NOW)], issues=issues
    )
    assert matched["status"] == "full_refund" and not matched["reasons"]
    unrelated = check([SUCCESS], details, issues={"TEST_OTHER": issue})
    assert unrelated["status"] == "full_refund" and unrelated["reasons"] == [
        "missing_card"
    ]


def after_sale(**extra) -> dict:
    return {
        **SUCCESS,
        "entryExtension": {
            "refundIdForAs": "TEST_AS",
            "refundStatusForAs": "refundsuccess",
            **extra,
        },
    }


@pytest.mark.parametrize(
    ("phase", "count", "expected"),
    [
        ("refundsuccess", None, "incomplete"),
        ("refundsuccess", 0, "conflict"),
        ("refundsuccess", 1, "partial_refund"),
        ("refundsuccess", 2, "full_refund"),
        ("waitselleragree", 0, "processing"),
        ("refundclose", 0, "no_refund"),
        ("refundclosed", 0, "no_refund"),
        ("refundclose", 1, "conflict"),
        ("TEST_other", 0, "incomplete"),
        (None, 0, "incomplete"),
        (False, 0, "incomplete"),
    ],
)
def test_after_sale_status_keeps_the_same_evidence_rules(phase, count, expected):
    details = None if count is None else [{"id": "TEST_A", "refundCount": count}]
    result = check([after_sale(refundStatusForAs=phase)], details)
    (entry,) = result["entries"]
    assert result["status"] == entry["status"] == expected
    assert entry["refundId"] == entry["refundIdForAs"] == "TEST_AS"
    assert entry["refundStatus"] == entry["refundStatusForAs"]
    assert entry["refundCount"] == count
    if count is None:
        assert "missing_refund_count" in result["reasons"]


def test_after_sale_string_id_matches_card_and_old_detail_needs_refresh():
    row = after_sale(refundIdForAs=123, refundIdForAsStr="TEST_AS")
    assert refund_ids([row]) == {"TEST_AS"}
    result = check(
        [row],
        [{"id": "TEST_A", "refundCount": 0}],
        at=OLD,
        cards=[("TEST_AS", "待寄回退货", OLD)],
    )
    assert result["status"] == "incomplete"
    assert set(result["reasons"]) == {"stale_detail", "stale_card"}


def test_mixed_refunds_match_both_cards_and_count_the_line_once():
    row = after_sale(refundId="TEST_R", refundStatus="waitselleragree")
    assert refund_ids([row]) == {"TEST_R", "TEST_AS"}
    result = check(
        [row],
        [{"id": "TEST_A", "refundCount": 1}],
        cards=[("TEST_R", "待寄回退货", NOW), ("TEST_AS", "退款成功", NOW)],
    )
    (entry,) = result["entries"]
    assert (entry["refundId"], entry["refundStatus"]) == ("TEST_R", "waitselleragree")
    assert (entry["refundIdForAs"], entry["refundStatusForAs"]) == (
        "TEST_AS",
        "refundsuccess",
    )
    assert entry["refundCount"] == 1
    assert result["status"] == "processing"
    assert not result["reasons"]


def test_refund_sources_cannot_supply_each_others_missing_fields():
    row = after_sale(refundId="TEST_R", refundIdForAs=None)
    result = check([row], [{"id": "TEST_A", "refundCount": 2}])
    (entry,) = result["entries"]
    assert entry["refundId"] == "TEST_R" and entry["refundStatus"] is None
    assert (
        entry["refundIdForAs"] is None and entry["refundStatusForAs"] == "refundsuccess"
    )
    assert result["status"] == "incomplete"
    assert "missing_refund_status" in result["reasons"]


@pytest.mark.parametrize("same_line", [True, False])
def test_same_refund_number_must_agree_across_sources(same_line):
    rows = (
        [after_sale(refundId="TEST_AS", refundStatus="refundclose")]
        if same_line
        else [
            SUCCESS,
            {
                **after_sale(
                    refundIdForAs="TEST_R", refundStatusForAs="waitselleragree"
                ),
                "entryId": "TEST_B",
            },
        ]
    )
    result = check(rows, [{"id": "TEST_A", "refundCount": 2}])
    assert result["status"] == "conflict"
    assert "refund_status_conflict" in result["reasons"]


@pytest.mark.parametrize(
    ("row", "key", "rid"),
    [(SUCCESS, "regular", "TEST_R"), (after_sale(), "afterSale", "TEST_AS")],
)
@pytest.mark.parametrize("when", [None, OLD.isoformat()])
def test_carried_refunds_are_not_current_evidence(row, key, rid, when):
    result = check(
        [{**row, "_erpCarriedRefundAt": {key: when}}],
        [{"id": "TEST_A", "refundCount": 0}],
        cards=[(rid, "待寄回退货", NOW)],
    )
    (entry,) = result["entries"]
    assert result["status"] == entry["status"] == "incomplete"
    assert entry["refundId"] == rid
    assert "stale_refund_evidence" in result["reasons"]
    assert "card_status_conflict" not in result["reasons"]
    assert "refund_count_conflict" not in result["reasons"]
