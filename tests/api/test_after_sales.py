"""API tests for the 售后管理 page data endpoints (/v2/after-sales/*)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
from tts_erp_v2.reporting import after_sales_reason_labels

SHOP_ID = "TEST_AFTERSALES_SHOP_A"
ORDER_ID = "TEST_AFTERSALES_ORDER_1"


def _seed_case(db_engine) -> dict[str, int]:
    with db_engine.begin() as conn:
        shop_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', :shop_id, :shop_id, 'active') RETURNING id"
            ),
            {"shop_id": SHOP_ID},
        ).scalar_one()
        order_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.sales_orders "
                "(shop_pk, order_id, status, currency, total_amount) "
                "VALUES (:shop_pk, :order_id, 'COMPLETED', 'VND', 100000) "
                "RETURNING id"
            ),
            {"shop_pk": shop_pk, "order_id": ORDER_ID},
        ).scalar_one()
        spu_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.products_spu "
                "(shop_pk, spu_id, title, status) "
                "VALUES (:shop_pk, 'TEST_SPU_1', 'TEST Polo', 'ACTIVATE') "
                "RETURNING id"
            ),
            {"shop_pk": shop_pk},
        ).scalar_one()
        line_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.sales_order_lines "
                "(order_pk, external_line_id, spu_pk, product_name_snapshot, "
                " variant_name_snapshot, image_url_snapshot, quantity) "
                "VALUES (:order_pk, 'TEST_LINE_1', :spu_pk, 'TEST Polo', "
                " '黑色 3XL', 'https://TEST.example/TEST_line_image.webp', 1) "
                "RETURNING id"
            ),
            {"order_pk": order_pk, "spu_pk": spu_pk},
        ).scalar_one()
        case_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO after_sales.cases "
                "(shop_pk, order_pk, external_case_id, case_type, status, "
                " reason_code, reason_text, refund_amount, currency, "
                " created_at_source) "
                "VALUES (:shop_pk, :order_pk, 'TEST_CASE_1', 'RETURN_AND_REFUND', "
                " 'AWAITING_BUYER_SHIP', 'TEST_reason_code', "
                " 'TEST Change of mind', 528687, 'VND', :created) "
                "RETURNING id"
            ),
            {
                "shop_pk": shop_pk,
                "order_pk": order_pk,
                "created": datetime(2026, 11, 13, 2, 34, tzinfo=UTC),
            },
        ).scalar_one()
        conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO after_sales.case_lines "
                "(case_id, sales_order_line_id, external_case_line_id, "
                " quantity, refund_amount, currency) "
                "VALUES (:case_pk, :line_pk, 'TEST_CL_1', 1, 528687, 'VND')"
            ),
            {"case_pk": case_pk, "line_pk": line_pk},
        )
    with Session(db_engine) as session, session.begin():
        authorize_test_shop(session, shop_pk, SHOP_ID)
    return {"shop_pk": int(shop_pk), "case_pk": int(case_pk)}


def test_after_sales_page_renders_bootstrap(api_client, db_engine, readonly_key):
    _seed_case(db_engine)
    response = api_client.get(
        "/v2/pages/after-sales",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "private, no-store"

    from tests.api.test_frontend_pages import _bootstrap

    bootstrap = _bootstrap(response.text)
    assert bootstrap["pageId"] == "after-sales"
    active = [item for item in bootstrap["navigation"] if item["id"] == "after-sales"]
    assert len(active) == 1
    assert active[0]["label"] == "售后管理"
    assert active[0]["group"] == "售后"


def test_after_sales_cases_list_with_lines(api_client, db_engine, readonly_key):
    seeded = _seed_case(db_engine)
    response = api_client.get(
        "/v2/after-sales/cases",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] >= 1
    match = [item for item in body["items"] if item["casePk"] == seeded["case_pk"]]
    assert len(match) == 1
    case = match[0]
    assert case["caseType"] == "RETURN_AND_REFUND"
    assert case["status"] == "AWAITING_BUYER_SHIP"
    assert case["reasonText"] == "TEST Change of mind"
    assert case["orderId"] == ORDER_ID
    assert case["refundAmount"] == "528687.0000"
    assert case["currency"] == "VND"
    assert len(case["lines"]) == 1
    assert case["lines"][0]["productName"] == "TEST Polo"
    assert case["lines"][0]["variantName"] == "黑色 3XL"
    assert case["lines"][0]["quantity"] == "1.0000"
    assert case["lines"][0]["spuId"] == "TEST_SPU_1"
    # 无 MinIO 镜像时回退到订单行的 CDN 快照 URL
    assert case["lines"][0]["imageUrl"] == "https://TEST.example/TEST_line_image.webp"


def test_after_sales_cases_filters(api_client, db_engine, readonly_key):
    _seed_case(db_engine)
    auth = {"Authorization": f"Bearer {readonly_key}"}
    # caseType filter hit
    hit = api_client.get(
        "/v2/after-sales/cases?caseType=RETURN_AND_REFUND", headers=auth
    ).json()
    assert any(item["orderId"] == ORDER_ID for item in hit["items"])
    # caseType filter miss
    miss = api_client.get("/v2/after-sales/cases?caseType=CANCEL", headers=auth).json()
    assert not any(item["orderId"] == ORDER_ID for item in miss["items"])
    # reasonSearch filter
    reason = api_client.get(
        "/v2/after-sales/cases?reasonSearch=TEST%20Change", headers=auth
    ).json()
    assert any(item["orderId"] == ORDER_ID for item in reason["items"])
    # orderIdSearch filter
    order = api_client.get(
        "/v2/after-sales/cases?orderIdSearch=TEST_AFTERSALES", headers=auth
    ).json()
    assert any(item["orderId"] == ORDER_ID for item in order["items"])
    # pagination echo
    paged = api_client.get(
        "/v2/after-sales/cases?limit=1&offset=0", headers=auth
    ).json()
    assert paged["limit"] == 1 and paged["offset"] == 0 and len(paged["items"]) == 1


def test_after_sales_cases_rejects_unknown_case_type(api_client, readonly_key):
    response = api_client.get(
        "/v2/after-sales/cases?caseType=NOT_A_TYPE",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 422


def test_after_sales_statuses(api_client, db_engine, readonly_key):
    _seed_case(db_engine)
    response = api_client.get(
        "/v2/after-sales/statuses",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200
    statuses = response.json()["statusesByCaseType"]
    assert "AWAITING_BUYER_SHIP" in statuses.get("RETURN_AND_REFUND", [])


def _seed_cancel_cases(db_engine) -> None:
    """一行 CANCEL（现行同步写法）+ 一行 CANCELLATION（2026-08 v1 迁移写法）。

    历史行同时覆盖两个边界：created_at_source 为 NULL、reason_text 为 NULL
    （只有 reason_code 可展示）。
    """
    with db_engine.begin() as conn:
        shop_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', 'TEST_AFTERSALES_SHOP_CANCEL', "
                " 'TEST_AFTERSALES_SHOP_CANCEL', 'active') RETURNING id"
            )
        ).scalar_one()
        rows = (
            # (order_id, external_case_id, case_type, reason_code, reason_text, created)
            (
                "TEST_AFTERSALES_ORDER_CANCEL_NEW",
                "TEST_CASE_CANCEL_NEW",
                "CANCEL",
                "TEST_buyer_cancel",
                "TEST Buyer cancel",
                datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
            ),
            (
                "TEST_AFTERSALES_ORDER_CANCEL_LEGACY",
                "TEST_CASE_CANCEL_LEGACY",
                "CANCELLATION",
                "TEST_legacy_code",
                None,
                None,
            ),
        )
        for order_id, ext_id, case_type, code, rtext, created in rows:
            order_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
                text(
                    "INSERT INTO commerce.sales_orders "
                    "(shop_pk, order_id, status, currency, total_amount) "
                    "VALUES (:shop_pk, :order_id, 'COMPLETED', 'VND', 100000) "
                    "RETURNING id"
                ),
                {"shop_pk": shop_pk, "order_id": order_id},
            ).scalar_one()
            conn.execute(  # pi-lens-ignore: python-sql-injection
                text(
                    "INSERT INTO after_sales.cases "
                    "(shop_pk, order_pk, external_case_id, case_type, status, "
                    " reason_code, reason_text, refund_amount, currency, "
                    " created_at_source) "
                    "VALUES (:shop_pk, :order_pk, :ext_id, :case_type, "
                    " 'CANCELLATION_REQUEST_COMPLETE', :code, :rtext, "
                    " 528687, 'VND', :created)"
                ),
                {
                    "shop_pk": shop_pk,
                    "order_pk": order_pk,
                    "ext_id": ext_id,
                    "case_type": case_type,
                    "code": code,
                    "rtext": rtext,
                    "created": created,
                },
            )
    with Session(db_engine) as session, session.begin():
        authorize_test_shop(session, shop_pk, "TEST_AFTERSALES_SHOP_CANCEL")


def test_after_sales_cancel_filter_covers_legacy_cancellation(
    api_client, db_engine, readonly_key
):
    _seed_cancel_cases(db_engine)
    auth = {"Authorization": f"Bearer {readonly_key}"}
    body = api_client.get(
        "/v2/after-sales/cases?caseType=CANCEL"
        "&orderIdSearch=TEST_AFTERSALES_ORDER_CANCEL",
        headers=auth,
    ).json()
    assert body["total"] == 2
    by_ext = {item["externalCaseId"]: item for item in body["items"]}
    assert set(by_ext) == {"TEST_CASE_CANCEL_NEW", "TEST_CASE_CANCEL_LEGACY"}
    # 两种存储拼写展示时统一归一化为 CANCEL
    assert all(item["caseType"] == "CANCEL" for item in body["items"])
    # NULLS LAST：有创建时间的案例排在 undated 历史案例之前
    assert body["items"][0]["externalCaseId"] == "TEST_CASE_CANCEL_NEW"

    statuses = api_client.get("/v2/after-sales/statuses", headers=auth).json()[
        "statusesByCaseType"
    ]
    assert "CANCELLATION_REQUEST_COMPLETE" in statuses.get("CANCEL", [])
    assert "CANCELLATION" not in statuses


def test_after_sales_reason_search_matches_code_only_row(
    api_client, db_engine, readonly_key
):
    _seed_cancel_cases(db_engine)
    auth = {"Authorization": f"Bearer {readonly_key}"}
    body = api_client.get(
        "/v2/after-sales/cases?reasonSearch=TEST_legacy_code", headers=auth
    ).json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["externalCaseId"] == "TEST_CASE_CANCEL_LEGACY"
    assert item["reasonText"] is None
    assert item["reasonCode"] == "TEST_legacy_code"


def test_case_handled_mark_and_unmark(api_client, db_engine, readwrite_key):
    seeded = _seed_case(db_engine)
    auth = {"Authorization": f"Bearer {readwrite_key}"}

    marked = api_client.post(
        f"/v2/after-sales/cases/{seeded['case_pk']}/handled",
        json={"handled": True},
        headers=auth,
    )
    assert marked.status_code == 200
    body = marked.json()
    assert body["casePk"] == seeded["case_pk"]
    assert body["handled"] is True
    assert body["handledAt"] is not None
    assert body["handledBy"] is not None

    # 列表回读标记字段 + handled 过滤两端命中
    listed = api_client.get("/v2/after-sales/cases?handled=true", headers=auth).json()
    match = [i for i in listed["items"] if i["casePk"] == seeded["case_pk"]]
    assert len(match) == 1
    assert match[0]["handledAt"] is not None
    unhandled = api_client.get(
        "/v2/after-sales/cases?handled=false", headers=auth
    ).json()
    assert not any(i["casePk"] == seeded["case_pk"] for i in unhandled["items"])

    unmarked = api_client.post(
        f"/v2/after-sales/cases/{seeded['case_pk']}/handled",
        json={"handled": False},
        headers=auth,
    )
    assert unmarked.status_code == 200
    assert unmarked.json()["handledAt"] is None
    assert unmarked.json()["handledBy"] is None


def test_case_handled_unknown_case_404(api_client, readwrite_key):
    response = api_client.post(
        "/v2/after-sales/cases/999999999/handled",
        json={"handled": True},
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert response.status_code == 404


def test_case_handled_readonly_key_denied(api_client, db_engine, readonly_key):
    seeded = _seed_case(db_engine)
    response = api_client.post(
        f"/v2/after-sales/cases/{seeded['case_pk']}/handled",
        json={"handled": True},
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 403


def test_after_sales_cases_reason_label_zh(
    api_client, db_engine, readonly_key, monkeypatch
):
    seeded = _seed_case(db_engine)  # reason_code = TEST_reason_code
    auth = {"Authorization": f"Bearer {readonly_key}"}

    # 未发布转译配置（迁移播种的只是草稿）时回退 None
    listed = api_client.get("/v2/after-sales/cases", headers=auth).json()
    match = [item for item in listed["items"] if item["casePk"] == seeded["case_pk"]]
    assert len(match) == 1
    assert match[0]["reasonLabelZh"] is None

    # 发布转译配置后按 reasonCode 精确匹配注入中文标签
    key = "TEST_after_sales_reason_labels_api"
    monkeypatch.setattr(after_sales_reason_labels, "REASON_LABELS_CONFIG_KEY", key)
    with db_engine.begin() as conn:
        conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO config.runtime_config_items "
                "(config_key, display_name, json_schema, draft_payload, "
                " draft_rollout, draft_version, published_version) "
                "VALUES (:key, 'TEST 售后原因中文转译', '{}'::jsonb, NULL, "
                " '[]'::jsonb, 1, 1)"
            ),
            {"key": key},
        )
        conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO config.runtime_config_revisions "
                "(config_key, version, payload, rollout, created_by) "
                "VALUES (:key, 1, CAST(:payload AS jsonb), '[]'::jsonb, "
                " 'TEST_actor')"
            ),
            {"key": key, "payload": json.dumps({"TEST_reason_code": "测试改变主意"})},
        )

    listed = api_client.get("/v2/after-sales/cases", headers=auth).json()
    match = [item for item in listed["items"] if item["casePk"] == seeded["case_pk"]]
    assert len(match) == 1
    assert match[0]["reasonLabelZh"] == "测试改变主意"
    assert match[0]["reasonCode"] == "TEST_reason_code"


def test_analysis_roundtrip(api_client, db_engine, readonly_key, readwrite_key):
    from tts_erp_v2.reporting.after_sales_monitor import CODES

    seeded = _seed_case(db_engine)
    pk = seeded["shop_pk"]
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE commerce.sales_orders SET delivered_at=now()-interval '16 days' WHERE shop_pk=:pk"
            ),
            {"pk": pk},
        )
        conn.execute(
            text(
                "UPDATE after_sales.cases SET reason_code=:code,created_at_source=now()-interval '15 days' WHERE shop_pk=:pk"
            ),
            {"pk": pk, "code": CODES["wrong"][0]},
        )
        for job in ("orders", "logistics", "after_sales"):
            conn.execute(
                text(
                    "INSERT INTO integration.sync_cursors(job_name,scope,cursor_epoch_ms) VALUES(:job,:shop,extract(epoch from now())*1000) ON CONFLICT(job_name,scope) DO UPDATE SET cursor_epoch_ms=excluded.cursor_epoch_ms"
                ),
                {"job": "tiktok." + job + ".success", "shop": SHOP_ID},
            )
        eid = conn.execute(
            text(
                "INSERT INTO after_sales.monitor_events(group_key,scope,shop_pk,reason_group,cycle,last_new_order_at,rule_version) VALUES(:g,'shop',:pk,'wrong',1,now(),1) RETURNING id"
            ),
            {"pk": pk, "g": f"{pk}-0-wrong"},
        ).scalar_one()
    root = "/v2/after-sales/"
    auth = {"Authorization": f"Bearer {readonly_key}"}

    def get(path, **params):
        return api_client.get(
            root + path, headers=auth, params=dict(shopPk=pk, **params)
        )

    assert (
        get("cases", reasonGroup="wrong", spuIdSearch="TEST_SPU_1").json()["total"] == 1
    )
    assert get("monitor/overview").json()["summary"]["monitoredOrders"] == 1
    g = get("monitor/groups", view="all").json()
    assert g["items"][0]["orders"] == 1
    assert get("monitor/groups", view="followed", scope="shop").json()["items"][0][
        "eventId"
    ] == str(eid)
    assert get("monitor/groups", spuPk=99999999).status_code == 404
    assert get("cohorts", spuPk=99999999).status_code == 404
    assert get("monitor/groups/fake/evidence").status_code == 404
    assert (
        get(
            "monitor/groups/" + g["items"][0]["groupKey"] + "/evidence",
            revision=g["watermark"]["revision"],
        ).json()["total"]
        == 1
    )
    b = get("cohorts", scope="spu").json()
    assert b["watermark"]["coverage"]["mode"] == "FULL"
    assert b["watermark"]["coverage"]["includedShopPks"] == [pk]
    assert b["items"][0]["current"]["size"] == 1
    assert (
        get("cohorts", scope="spu", spuIdSearch="missing", offset=50).json()["summary"]
        == b["summary"]
    )
    assert get("cohorts", signedTo="2099-01-01").status_code == 422
    args = {"signedTo": b["window"]["signedTo"], "spuPk": b["items"][0]["spuPk"]}
    assert get("cohorts/evidence", revision="old", **args).status_code == 409
    assert (
        get("cohorts/evidence", revision=b["watermark"]["revision"], **args).json()[
            "total"
        ]
        == 1
    )
    assert (
        api_client.get(root + "cohorts?shopPk=9999999", headers=auth).status_code == 404
    )
    body = {"expectedVersion": 1, "state": "IN_PROGRESS"}
    url = root + f"events/{eid}/follow"
    assert api_client.post(url, headers=auth, json=body).status_code == 403
    auth = {"Authorization": f"Bearer {readwrite_key}"}
    for _ in range(2):
        assert api_client.post(url, headers=auth, json=body).json()["version"] == 2
    assert (
        api_client.post(url, headers=auth, json=dict(body, note="stale")).status_code
        == 409
    )

    for v, state in [(2, "OBSERVING"), (3, "CLOSED")]:
        assert (
            api_client.post(
                url, headers=auth, json={"expectedVersion": v, "state": state}
            ).status_code
            == 200
        )
    history = get("monitor/groups", view="followed", scope="shop").json()
    row = history["items"][0]
    assert row["state"] == "CLOSED"
    past = get(
        "monitor/groups/" + row["groupKey"] + "/evidence",
        scope="shop",
        view="followed",
        revision=history["watermark"]["revision"],
    ).json()
    assert len(past["changes"]) == 3
    assert past["archiveTotal"] == 0
    with db_engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO after_sales.monitor_evidence(event_id,case_pk,order_pk,snapshot)
          SELECT :eid,seq,o.id,'{}'::jsonb FROM commerce.sales_orders o CROSS JOIN generate_series(1,51) seq WHERE o.shop_pk=:pk"""),
            {"pk": pk, "eid": eid},
        )
    page2 = get(
        "monitor/groups/" + row["groupKey"] + "/evidence",
        scope="shop",
        view="followed",
        revision=history["watermark"]["revision"],
        offset=50,
    ).json()
    assert (
        page2["archiveTotal"] == 51
        and len(page2["archive"]) == 1
        and not page2["items"]
    )


def test_cohort_seconds_and_packages(db_engine):
    from datetime import date

    from tts_erp_v2.reporting.after_sales_cohorts import COHORT_FACTS_SQL
    from tts_erp_v2.reporting.after_sales_monitor import CODES

    pk = _seed_case(db_engine)["shop_pk"]
    with db_engine.begin() as c:
        params = {
            "shop_pks": [pk],
            "end_day": date(2026, 11, 30),
            "days": 7,
            "through_day": date(2026, 12, 14),
        }
        c.execute(
            text(
                "UPDATE commerce.sales_orders SET delivered_at='2026-11-23T17:00:00Z' WHERE shop_pk=:pk"
            ),
            {"pk": pk},
        )
        for seconds, expected in [
            (-1, False),
            (0, True),
            (336 * 3600 - 1, True),
            (336 * 3600, False),
        ]:
            c.execute(
                text(
                    """UPDATE after_sales.cases SET created_at_source=timestamptz '2026-11-23T17:00:00Z'+:seconds*interval '1 second',reason_code=:reason WHERE shop_pk=:pk"""
                ),
                {"seconds": seconds, "pk": pk, "reason": CODES["fit"][0]},
            )
            facts = c.execute(text(COHORT_FACTS_SQL), params).all()
            assert len(facts) == 2 and all(
                x.period == "current" and x.fit == expected for x in facts
            )
        c.execute(
            text(
                "UPDATE commerce.sales_orders SET delivered_at=NULL WHERE shop_pk=:pk"
            ),
            {"pk": pk},
        )
        for i in (1, 2):
            c.execute(
                text("""INSERT INTO fulfillment.shipments(order_pk,external_package_id,status,delivered_at)
             SELECT id,:ref,'DELIVERED',CASE WHEN :i=1 THEN timestamptz '2026-11-23T17:00:00Z' END FROM commerce.sales_orders WHERE shop_pk=:pk"""),
                {"pk": pk, "ref": f"TEST_pkg{i}", "i": i},
            )
        assert not c.execute(text(COHORT_FACTS_SQL), params).all()
        c.rollback()


def test_missing_logistics_diagnostics(api_client, db_engine, readonly_key):
    pk = _seed_case(db_engine)["shop_pk"]
    with db_engine.begin() as conn:
        for source in ("orders", "after_sales", "logistics"):
            conn.execute(text("""
                INSERT INTO integration.sync_cursors(job_name, scope, cursor_epoch_ms)
                VALUES (:job,:shop,extract(epoch FROM now())*1000 + :delta)
                ON CONFLICT(job_name,scope) DO UPDATE SET cursor_epoch_ms=excluded.cursor_epoch_ms
            """), {"job": f"tiktok.{source}.success", "shop": SHOP_ID,
                   "delta": 3600000 if source == "logistics" else 0})
    response = api_client.get("/v2/after-sales/cohorts", params={"shopPk": pk},
                              headers={"Authorization": f"Bearer {readonly_key}"})
    assert response.status_code == 503
    assert response.json()["detail"] == "MISSING_SOURCE_WATERMARK"
    coverage = response.json()["watermark"]["coverage"]
    assert coverage["mode"] == "UNAVAILABLE"
    assert coverage["shops"][0]["missingSources"] == ["logistics"]
    with Session(db_engine) as session, session.begin():
        other = "TEST_AFTERSALES_OTHER"
        other_pk = session.scalar(text("""
            INSERT INTO commerce.shops(platform,shop_id,status)
            VALUES ('tiktok',:shop,'active') RETURNING id
        """), {"shop": other})
        authorize_test_shop(session, other_pk, other)
    overview = api_client.get("/v2/after-sales/monitor/overview", params={"shopPk": pk},
                              headers={"Authorization": f"Bearer {readonly_key}"})
    assert overview.status_code == 200
    assert overview.json()["watermark"]["coverage"] == coverage
