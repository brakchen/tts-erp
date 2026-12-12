"""XLSX/JSON import preserves identity, exact averages and transactional history."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from io import BytesIO

import pytest
from fastapi import HTTPException, Request
from openpyxl import Workbook
from sqlalchemy import event, select, update
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from tests.api.test_frontend_remaining_manual_identity import _facts
from tests.api.test_frontend_remaining_manual_identity import products as _products
from tts_erp_v2.api.v2 import purchase_price_import as routes
from tts_erp_v2.db.models import ChannelAccount, ChannelProduct
from tts_erp_v2.reporting.purchase_price_import import (
    CostImportError,
    parse_cost_file,
    parse_cost_payload,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
products = _products
BASE = "/v2/reporting/purchase-prices/import/"
HEADERS = ["采购金额(产品-RMB)", "店铺名称", "产品ID"]
SHARED = "TEST_remaining_shared_spu"
UNIQUE = "TEST_remaining_unique_spu"
SHOP_A = "TEST remaining shop 0"
SHOP_B = "TEST remaining shop 1"


def xlsx(rows, headers=HEADERS):
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def post(client, key, content, action="preview"):
    return client.post(BASE + action if action else BASE.rstrip("/"), content=content, headers={
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    })


def json_rows(rows):
    entries = [
        {"row": index + 2, "shopName": shop or "", "spuId": spu or "", "spuIdKind": spu_kind,
         "amount": amount, "amountKind": amount_kind}
        for index, (amount, shop, spu, spu_kind, amount_kind) in enumerate(rows)
    ]
    return json.dumps({"rows": entries}).encode()


def post_json(client, key, content, action="preview"):
    return client.post(BASE + action if action else BASE.rstrip("/"), content=content, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
    })


@pytest.mark.layer_unit
def test_parser_preserves_text_ids_and_excludes_only_blank_amounts():
    parsed = parse_cost_file(xlsx([
        ["0.1", "TEST shop", "1730000000000000001"],
        ["0.2", "TEST shop", "1730000000000000001"],
        [None, "TEST shop", "1730000000000000001"],
        [0, "TEST shop", "TEST_zero"],
        ["=1+2", "TEST shop", "TEST_formula"],
    ]))
    assert parsed.total_rows == 5 and parsed.blank_rows == 1
    assert str(parsed.groups[0].total) == "0.3"
    assert parsed.groups[0].count == 2
    assert parsed.groups[0].spu_id == "1730000000000000001"
    # An unusable amount drops only its own row; the product keeps its valid rows.
    assert [group.count for group in parsed.groups[1:]] == [0, 0]
    assert [issue["reason"] for issue in parsed.issues] == ["采购金额必须为正数；该行已跳过"] * 2


@pytest.mark.layer_unit
def test_parser_rejects_rounded_numeric_ids_and_accepts_header_punctuation():
    parsed = parse_cost_file(xlsx([["12", "TEST", 1730000000000000001]],
                                  [" 采购金额（产品-RMB） ", "店铺名称", "产品ID，"]))
    assert not parsed.groups
    assert "文本" in parsed.issues[0]["reason"]


@pytest.mark.layer_unit
@pytest.mark.parametrize("content", [b"not an xlsx", xlsx([], ["TEST wrong header"])])
def test_parser_rejects_invalid_file_and_headers(content):
    with pytest.raises(CostImportError):
        parse_cost_file(content)


@pytest.mark.parametrize("action", ["", "preview", "confirm?fingerprint=" + "a" * 64])
def test_import_requires_readwrite(api_client, readonly_key, action):
    assert post(api_client, readonly_key, b"TEST", action).status_code == 403


@pytest.mark.asyncio
@pytest.mark.layer_unit
async def test_cookie_upload_requires_csrf_before_reading_file():
    request = Request({"type": "http", "method": "POST", "path": BASE + "confirm",
                       "headers": [], "api_key_role": "readwrite", "auth_method": "cookie"})
    with pytest.raises(HTTPException) as error:
        await routes.read_upload(request)
    assert error.value.status_code == 403


def test_single_upload_imports_averages_and_reports_skips(api_client, readwrite_key, db_engine, products):
    content = xlsx([
        ["10", SHOP_A, SHARED], ["20", SHOP_A, SHARED], [None, SHOP_A, SHARED],
        ["8", SHOP_B, SHARED], ["9", "TEST wrong shop", SHARED],
    ])
    statements = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(db_engine, "before_cursor_execute", capture)
    try:
        response = post(api_client, readwrite_key, content, "")
    finally:
        event.remove(db_engine, "before_cursor_execute", capture)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["importedCount"] == 2 and result["importRows"] == 3
    assert result["totalRows"] == 5 and result["blankCostRows"] == 1 and result["skippedRows"] == 1
    assert result["issues"][0]["reason"] == "店铺或商品未匹配"
    assert "fingerprint" not in result and "items" not in result
    # Bulk history operations stay constant instead of growing per product.
    assert sum("pg_advisory_xact_lock" in sql for sql in statements) == 2
    assert sum(sql.startswith("UPDATE procurement.manual_product_costs") for sql in statements) == 1
    assert sum(sql.startswith("INSERT INTO procurement.manual_product_costs") for sql in statements) == 1
    facts = _facts(db_engine, products)
    for pk, expected in ((products[0], "15.0000"), (products[1], "8.0000")):
        history = [row for row in facts if row.spu_pk == pk]
        assert len(history) == 2 and history[0].valid_to is not None
        assert history[1].valid_to is None and str(history[1].unit_cost) == expected
        assert history[1].currency == "CNY"
        headers = {"Authorization": f"Bearer {readwrite_key}"}
        detail = api_client.get(f"/v2/commerce/channel-products/{pk}", headers=headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["unit_cost"] == expected
        assert "source_unit_cost" not in detail.json()
        catalogue = api_client.get("/v2/commerce/channel-products", headers=headers)
        assert catalogue.status_code == 200, catalogue.text
        product = next(row for row in catalogue.json() if row["id"] == pk)
        assert product["unit_cost"] == expected
        assert "source_unit_cost" not in product


def test_single_upload_reports_no_eligible_rows_without_changing_prices(api_client, readwrite_key, db_engine, products):
    before = _facts(db_engine, products)
    response = post(api_client, readwrite_key, xlsx([[None, SHOP_A, SHARED], ["9", "TEST wrong shop", SHARED]]), "")
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["importedCount"] == 0 and result["importRows"] == 0
    assert result["blankCostRows"] == 1 and result["skippedRows"] == 1
    assert result["issues"] and _facts(db_engine, products) == before


def test_preview_matches_shops_averages_and_never_writes(api_client, readwrite_key, db_engine, products):
    before = _facts(db_engine, products)
    content = xlsx([
        ["10", SHOP_A, SHARED], ["20", SHOP_A, SHARED], ["20", SHOP_A, SHARED],
        [None, SHOP_A, SHARED], ["8.12", SHOP_B, SHARED],
        ["7", "TEST wrong shop", SHARED], ["9", None, SHARED],
        ["0.1", None, UNIQUE], ["0.2", None, UNIQUE],
    ])
    response = post(api_client, readwrite_key, content)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["readyCount"] == 3
    assert preview["blankCostRows"] == 1 and preview["skippedRows"] == 2
    assert preview["importRows"] == 6
    items = {item["spuPk"]: item for item in preview["items"]}
    assert items[str(products[0])]["unitCost"] == "16.6667"
    assert items[str(products[1])]["unitCost"] == "8.1200"
    assert items[str(products[2])]["unitCost"] == "0.1500"
    assert items[str(products[0])]["sampleCount"] == 3
    assert _facts(db_engine, products) == before


def test_confirm_preserves_old_costs_and_rejects_replay(api_client, readwrite_key, db_engine, products):
    content = xlsx([["10", SHOP_A, SHARED], ["20", SHOP_A, SHARED], ["5", SHOP_B, SHARED]])
    preview = post(api_client, readwrite_key, content).json()
    path = "confirm?fingerprint=" + preview["fingerprint"]
    response = post(api_client, readwrite_key, content, path)
    assert response.status_code == 201, response.text
    assert response.json()["importedCount"] == 2
    facts = _facts(db_engine, products)
    for pk, cost in ((products[0], "15.0000"), (products[1], "5.0000")):
        rows = [row for row in facts if row.spu_pk == pk]
        assert len(rows) == 2
        assert rows[0].valid_to is not None
        assert rows[1].valid_to is None
        assert str(rows[1].unit_cost) == cost and rows[1].currency == "CNY"
    assert post(api_client, readwrite_key, content, path).status_code == 409
    assert _facts(db_engine, products) == facts


def test_changed_file_or_current_price_requires_new_preview(api_client, readwrite_key, db_engine, products):
    content = xlsx([["10", SHOP_A, SHARED]])
    preview = post(api_client, readwrite_key, content).json()
    path = "confirm?fingerprint=" + preview["fingerprint"]
    changed = xlsx([["99", SHOP_A, SHARED]])
    before = _facts(db_engine, products)
    assert post(api_client, readwrite_key, changed, path).status_code == 409
    assert _facts(db_engine, products) == before
    response = api_client.post("/v2/reporting/manual-costs", headers={"X-API-Key": readwrite_key},
                               json={"spu_pk": products[0], "spu_id": SHARED, "unit_cost": "20", "currency": "CNY"})
    assert response.status_code == 201
    changed_facts = _facts(db_engine, products)
    assert post(api_client, readwrite_key, content, path).status_code == 409
    assert _facts(db_engine, products) == changed_facts


@pytest.mark.parametrize("direct", [False, True])
def test_failure_rolls_back_whole_import(api_client, readwrite_key, db_engine, products, monkeypatch, direct):
    content = xlsx([["10", SHOP_A, SHARED], ["20", SHOP_B, SHARED]])
    action = "" if direct else "confirm?fingerprint=" + post(api_client, readwrite_key, content).json()["fingerprint"]
    before = _facts(db_engine, products)
    append = routes.append_purchase_prices

    def fail_insert(session, *, prices, created_by):
        # The bulk UPDATE has closed old versions before the INSERT overflows.
        invalid = [prices[0], replace(prices[1], unit_cost=Decimal("1e30"))]
        return append(session, prices=invalid, created_by=created_by)

    monkeypatch.setattr(routes, "append_purchase_prices", fail_insert)
    with pytest.raises(DataError):
        post(api_client, readwrite_key, content, action)
    assert _facts(db_engine, products) == before


def test_missing_shop_column_only_resolves_unique_spu(api_client, readwrite_key, products):
    content = xlsx([["10", SHARED], ["12.12345", UNIQUE]], [HEADERS[0], HEADERS[2]])
    response = post(api_client, readwrite_key, content)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["readyCount"] == 1 and preview["skippedRows"] == 1
    assert preview["items"][0]["spuPk"] == str(products[2])
    assert preview["items"][0]["unitCost"] == "12.1235"


def test_invalid_amount_row_is_skipped_without_blocking_the_product(api_client, readwrite_key, db_engine, products):
    before = _facts(db_engine, products)
    content = xlsx([["10", SHOP_A, SHARED], ["TEST invalid", SHOP_A, SHARED], ["20", SHOP_A, SHARED]])
    response = post(api_client, readwrite_key, content)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["readyCount"] == 1 and preview["importRows"] == 2 and preview["skippedRows"] == 1
    item, = preview["items"]
    assert item["spuPk"] == str(products[0])
    assert item["sampleCount"] == 2 and item["unitCost"] == "15.0000"
    assert [issue["reason"] for issue in preview["issues"]] == ["采购金额必须为正数；该行已跳过"]
    assert _facts(db_engine, products) == before


def test_product_without_any_valid_amount_is_reported_and_not_imported(api_client, readwrite_key, db_engine, products):
    before = _facts(db_engine, products)
    content = xlsx([["0", SHOP_A, SHARED], ["TEST invalid", SHOP_A, SHARED]])
    response = post(api_client, readwrite_key, content)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["readyCount"] == 0 and preview["importRows"] == 0 and preview["skippedRows"] == 2
    assert [issue["reason"] for issue in preview["issues"]] == [
        "采购金额必须为正数；该行已跳过", "采购金额必须为正数；该行已跳过", "没有有效采购金额，未导入"]
    response = post(api_client, readwrite_key, content, "confirm?fingerprint=" + preview["fingerprint"])
    assert response.status_code == 422
    assert _facts(db_engine, products) == before


def test_shop_alias_samples_merge_before_averaging(api_client, readwrite_key, db_engine, products):
    with Session(db_engine) as session:
        shop_pk = session.scalar(select(ChannelProduct.shop_pk).where(ChannelProduct.id == products[0]))
        session.execute(update(ChannelAccount).where(ChannelAccount.id == shop_pk).values(shop_alias="TEST alias"))
        session.commit()
    content = xlsx([["10", SHOP_A, SHARED], ["20", "TEST alias", SHARED], ["30", "TEST alias", SHARED]])
    response = post(api_client, readwrite_key, content)
    assert response.status_code == 200, response.text
    item, = response.json()["items"]
    assert item["spuPk"] == str(products[0])
    assert item["sampleCount"] == 3 and item["unitCost"] == "20.0000"


def test_unauthorized_shops_are_not_import_targets(api_client, readwrite_key, db_engine, products):
    with Session(db_engine) as session:
        shop_pk = session.scalar(select(ChannelProduct.shop_pk).where(ChannelProduct.id == products[0]))
        session.execute(update(ChannelAccount).where(ChannelAccount.id == shop_pk).values(credential_id=None))
        session.commit()
    response = post(api_client, readwrite_key, xlsx([["10", SHOP_A, SHARED]]))
    assert response.status_code == 200, response.text
    assert response.json()["readyCount"] == 0


def test_unnamed_shop_can_use_an_unambiguous_spu(api_client, readwrite_key, db_engine, products):
    with Session(db_engine) as session:
        shop_pk = session.scalar(select(ChannelProduct.shop_pk).where(ChannelProduct.id == products[2]))
        session.execute(update(ChannelAccount).where(ChannelAccount.id == shop_pk).values(account_name=None, shop_alias=None))
        session.commit()
    response = post(api_client, readwrite_key, xlsx([["10", "TEST export shop", UNIQUE]]))
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["spuPk"] == str(products[2])


def test_shared_writer_keeps_single_entry_response_at_database_precision(api_client, readwrite_key, db_engine, products):
    response = api_client.post("/v2/reporting/manual-costs", headers={"X-API-Key": readwrite_key},
                               json={"spu_pk": products[2], "spu_id": UNIQUE, "unit_cost": "12.123456", "currency": "CNY"})
    assert response.status_code == 201, response.text
    assert response.json()["unit_cost"] == "12.1235"
    rows = [row for row in _facts(db_engine, products) if row.spu_pk == products[2]]
    assert len(rows) == 1 and str(rows[0].unit_cost) == response.json()["unit_cost"]


@pytest.mark.layer_unit
def test_payload_parser_applies_xlsx_rules_to_browser_rows():
    parsed = parse_cost_payload({"rows": [
        {"row": 2, "shopName": "TEST shop", "spuId": "1730000000000000001", "spuIdKind": "s", "amount": "0.1", "amountKind": "n"},
        {"row": 3, "shopName": "TEST shop", "spuId": "1730000000000000001", "spuIdKind": "s", "amount": "0.2", "amountKind": "s"},
        {"row": 4, "shopName": "TEST shop", "spuId": "1730000000000000001", "spuIdKind": "s", "amount": None, "amountKind": "s"},
        {"row": 5, "shopName": "TEST shop", "spuId": "TEST_zero", "spuIdKind": "s", "amount": "0", "amountKind": "n"},
        {"row": 6, "shopName": "TEST shop", "spuId": "TEST_formula", "spuIdKind": "s", "amount": "=1+2", "amountKind": "f"},
    ]})
    assert parsed.total_rows == 5 and parsed.blank_rows == 1
    assert str(parsed.groups[0].total) == "0.3" and parsed.groups[0].count == 2
    assert [group.count for group in parsed.groups[1:]] == [0, 0]
    assert [issue["reason"] for issue in parsed.issues] == ["采购金额必须为正数；该行已跳过"] * 2


@pytest.mark.layer_unit
def test_payload_parser_rejects_rounded_numeric_ids_and_accepts_bounded_integers():
    parsed = parse_cost_payload({"rows": [
        {"row": 2, "shopName": "TEST", "spuId": "1.7300000000000001e+18", "spuIdKind": "n", "amount": "12", "amountKind": "n"},
        {"row": 3, "shopName": "TEST", "spuId": "=A1", "spuIdKind": "f", "amount": "12", "amountKind": "s"},
        {"row": 4, "shopName": "TEST", "spuId": "173000000000001", "spuIdKind": "n", "amount": "5", "amountKind": "s"},
    ]})
    group, = parsed.groups
    assert group.spu_id == "173000000000001" and str(group.total) == "5"
    assert len(parsed.issues) == 2 and "文本" in parsed.issues[0]["reason"]


@pytest.mark.layer_unit
@pytest.mark.parametrize("payload", [
    {"rows": []},
    {"rows": "TEST"},
    {"totalRows": 3},
    {"rows": [{"row": 1, "shopName": "", "spuId": "TEST_a", "spuIdKind": "s", "amount": "1", "amountKind": "s"}]},
    {"rows": [{"row": 2, "shopName": "", "spuId": "TEST_a", "spuIdKind": "x", "amount": "1", "amountKind": "s"}]},
    {"rows": [{"row": 2, "shopName": "", "spuId": "TEST_a", "spuIdKind": "s", "amount": 1.5, "amountKind": "n"}]},
])
def test_payload_parser_rejects_malformed_envelopes(payload):
    with pytest.raises(CostImportError):
        parse_cost_payload(payload)


@pytest.mark.layer_unit
def test_payload_parser_enforces_the_row_cap(monkeypatch):
    monkeypatch.setattr("tts_erp_v2.reporting.purchase_price_import.MAX_ROWS", 2)
    rows = [{"row": index + 2, "shopName": "", "spuId": "TEST_a", "spuIdKind": "s",
             "amount": "1", "amountKind": "s"} for index in range(3)]
    with pytest.raises(CostImportError, match="50,000"):
        parse_cost_payload({"rows": rows})


def test_json_upload_imports_averages_and_reports_skips(api_client, readwrite_key, db_engine, products):
    content = json_rows([
        ("10", SHOP_A, SHARED, "s", "s"), ("20", SHOP_A, SHARED, "s", "s"), (None, SHOP_A, SHARED, "s", "s"),
        ("8", SHOP_B, SHARED, "s", "s"), ("9", "TEST wrong shop", SHARED, "s", "s"),
    ])
    response = post_json(api_client, readwrite_key, content, "")
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["importedCount"] == 2 and result["importRows"] == 3
    assert result["totalRows"] == 5 and result["blankCostRows"] == 1 and result["skippedRows"] == 1
    assert result["issues"][0]["reason"] == "店铺或商品未匹配"
    facts = _facts(db_engine, products)
    for pk, expected in ((products[0], "15.0000"), (products[1], "8.0000")):
        history = [row for row in facts if row.spu_pk == pk]
        assert len(history) == 2 and history[0].valid_to is not None
        assert history[1].valid_to is None and str(history[1].unit_cost) == expected


def test_json_preview_confirm_roundtrip_and_replay_protection(api_client, readwrite_key, db_engine, products):
    content = json_rows([("10", SHOP_A, SHARED, "s", "s"), ("20", SHOP_A, SHARED, "s", "s"), ("5", SHOP_B, SHARED, "s", "s")])
    preview = post_json(api_client, readwrite_key, content).json()
    path = "confirm?fingerprint=" + preview["fingerprint"]
    response = post_json(api_client, readwrite_key, content, path)
    assert response.status_code == 201, response.text
    assert response.json()["importedCount"] == 2
    facts = _facts(db_engine, products)
    assert post_json(api_client, readwrite_key, content, path).status_code == 409
    assert _facts(db_engine, products) == facts


def test_json_upload_rejects_invalid_json_and_wrong_content_type(api_client, readwrite_key, products):
    assert post_json(api_client, readwrite_key, b"TEST not json", "").status_code == 422
    response = api_client.post(BASE.rstrip("/"), content=b"TEST", headers={
        "Authorization": f"Bearer {readwrite_key}", "Content-Type": "text/plain"})
    assert response.status_code == 415


@pytest.mark.asyncio
@pytest.mark.layer_unit
async def test_concurrent_import_returns_429(api_client, readwrite_key, products):
    await routes.import_lock.acquire()
    try:
        response = post_json(api_client, readwrite_key, json_rows([("10", SHOP_A, SHARED, "s", "s")]), "")
        assert response.status_code == 429
    finally:
        routes.import_lock.release()
