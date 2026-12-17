"""订单、物流、订单详情与订单历史响应的解析规则。"""


from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from tts_erp_v2.plugin.orders.repository import (
    _to_decimal,
    _ts_to_datetime,
    upsert_order,
    upsert_order_detail,
    upsert_order_line,
    upsert_order_timeline,
    upsert_shipment,
    upsert_tracking_event,
)

from ._normalize import _parse_track_time

# ── 订单解析 ────────────────────────────────────────────────────────


def parse_order_response(
    sess: Session,
    *,
    shop_id: str,
    response_body: dict,
    captured_at: datetime,
) -> int:
    """解析 order/list 响应 → 写 orders + order_lines。返回写入行数。"""
    rows_written = 0
    # 兼容两种格式：
    #   1. 完整 API 响应: {"data": {"main_orders": [...]}}
    #   2. 单个订单对象: {"main_order_id": "...", "sku_module": [...], ...}
    data = response_body.get("data")
    if isinstance(data, dict) and "main_orders" in data:
        # 格式1：完整 API 响应
        main_orders = data["main_orders"]
        if not isinstance(main_orders, list):
            raise ValueError("order response data.main_orders must be a list")
    elif "main_order_id" in response_body:
        # 格式2：单个订单对象
        main_orders = [response_body]
    else:
        raise ValueError("order response missing data.main_orders")

    for order in main_orders:
        if not isinstance(order, dict):
            raise ValueError("order response data.main_orders items must be objects")  # noqa: TRY004 - 上游 payload 结构不符时抛 ValueError 是模块既有契约,调用方按 ValueError 捕获
        order_id = str(order.get("main_order_id", ""))
        if not order_id:
            raise ValueError(
                "order response data.main_orders item missing main_order_id"
            )

        # ✅ 实测确认（2026-09-09 域名观察）
        # order_status_module 是数组，每个 order_line 一个元素
        osm_list = order.get("order_status_module") or []
        osm_first = osm_list[0] if isinstance(osm_list, list) and osm_list else {}
        # price_module: grand_total=实付, sub_total=总额
        pm = order.get("price_module") or {}
        grand_total = pm.get("grand_total") or {}
        sub_total = pm.get("sub_total") or {}
        # 时间戳在 trade_order_module（不在 order_status_module）
        tom = order.get("trade_order_module") or {}
        # buyer 信息
        bim = order.get("buyer_info_module") or {}

        main_order_status = osm_first.get("main_order_status")  # 整数
        sku_display_status = osm_first.get("sku_display_status")  # 整数
        currency = grand_total.get("currency") or sub_total.get("currency")
        payment_amount = _to_decimal(
            grand_total.get("price_val"), field="orders.payment_amount"
        )
        total_amount = _to_decimal(
            sub_total.get("price_val"), field="orders.total_amount"
        )
        fulfillment_type = tom.get("fulfillment_type")  # 整数
        pay_method = tom.get("pay_method")  # 文本
        sale_region = tom.get("sale_region")  # 如 "VN"
        order_time = _ts_to_datetime(tom.get("create_time"))  # 秒级字符串
        update_time = _ts_to_datetime(tom.get("update_time"))  # 毫秒级字符串
        latest_rts_time = _ts_to_datetime(tom.get("latest_rts_time"))
        latest_tts_time = _ts_to_datetime(tom.get("latest_tts_time"))
        buyer_nickname = bim.get("buyer_nickname")

        upsert_order(
            sess,
            shop_id=shop_id,
            order_id=order_id,
            main_order_status=main_order_status,
            sku_display_status=sku_display_status,
            currency=currency,
            payment_amount=payment_amount,
            total_amount=total_amount,
            fulfillment_type=fulfillment_type,
            pay_method=pay_method,
            sale_region=sale_region,
            order_time=order_time,
            update_time=update_time,
            latest_rts_time=latest_rts_time,
            latest_tts_time=latest_tts_time,
            buyer_nickname=buyer_nickname,
        )
        rows_written += 1

        # sku_module 优先，fulfill_line_module 备选
        sku_items = order.get("sku_module") or order.get("fulfill_line_module") or []
        seen_skus: set[str] = set()
        for item in sku_items:
            sku_id = str(item.get("sku_id", ""))
            if not sku_id or sku_id in seen_skus:
                continue
            seen_skus.add(sku_id)

            # ✅ 实测确认（2026-09-09）
            product_id = item.get("product_id")
            product_name = item.get("product_name")
            variant_name = item.get("sku_name")
            # product_image.url_list[0]（不是 sku_image 字符串）
            image_obj = item.get("product_image") or {}
            image_url = (image_obj.get("url_list") or [None])[0]
            quantity = _to_decimal(item.get("quantity"), field="order_lines.quantity")
            # sku_unit_price.price_val（不是 sale_price.amount）
            unit_price_obj = item.get("sku_unit_price") or {}
            total_price_obj = item.get("sku_total_price") or {}
            unit_price = _to_decimal(
                unit_price_obj.get("price_val"), field="order_lines.unit_price"
            )
            total_price = _to_decimal(
                total_price_obj.get("price_val"), field="order_lines.total_price"
            )
            line_currency = unit_price_obj.get("currency")
            # order_status_module 按 order_line_id 关联
            line_ids = item.get("order_line_ids") or []
            line_main_status = None
            line_sku_status = None
            if line_ids:
                for osm_item in osm_list:
                    if (
                        isinstance(osm_item, dict)
                        and osm_item.get("order_line_id") == line_ids[0]
                    ):
                        line_main_status = osm_item.get("main_order_status")
                        line_sku_status = osm_item.get("sku_display_status")
                        break

            upsert_order_line(
                sess,
                shop_id=shop_id,
                order_id=order_id,
                sku_id=sku_id,
                product_id=str(product_id) if product_id is not None else None,
                product_name=product_name,
                variant_name=variant_name,
                image_url=image_url,
                quantity=quantity,
                unit_price=unit_price,
                total_price=total_price,
                currency=line_currency,
                main_order_status=line_main_status,
                sku_display_status=line_sku_status,
            )
            rows_written += 1

    return rows_written


def parse_logistics_response(
    sess: Session,
    *,
    shop_id: str,
    order_id: str,
    response_body: dict,
    captured_at: datetime,
) -> int:
    """解析 logistic_detail/list 响应 → 写 shipments + tracking_events。返回写入行数。"""
    rows_written = 0
    data = response_body.get("data")
    if not isinstance(data, dict) or "package_list" not in data:
        raise ValueError("logistics response missing data.package_list")
    package_list = data["package_list"]
    if not isinstance(package_list, list):
        raise ValueError("logistics response data.package_list must be a list")  # noqa: TRY004 - 上游 payload 结构不符时抛 ValueError 是模块既有契约,调用方按 ValueError 捕获

    for pkg in package_list:
        if not isinstance(pkg, dict):
            raise ValueError(  # noqa: TRY004 - 上游 payload 结构不符时抛 ValueError 是模块既有契约,调用方按 ValueError 捕获
                "logistics response data.package_list items must be objects"
            )
        package_id = str(pkg.get("package_id", ""))
        if not package_id:
            raise ValueError(
                "logistics response data.package_list item missing package_id"
            )

        tracking_number = pkg.get("tracking_no")
        supplier = pkg.get("logistic_supplier")
        carrier_name = (
            supplier.get("supplier_name")
            if isinstance(supplier, dict)
            else str(supplier)
            if supplier
            else None
        )

        # track_list → status, shipped_at, delivered_at
        logistic_detail = pkg.get("logistic_detail") or {}
        raw_track_list = logistic_detail.get("track_list") or []
        # TikTok 不保证轨迹返回顺序；按业务时间排序后再取首/尾，避免倒序
        # 响应把 Delivered 解析成发货状态，或把 delivered_at 丢掉。
        track_list = [
            track
            for _index, track in sorted(
                enumerate(raw_track_list),
                key=lambda item: (
                    _parse_track_time(item[1].get("time"))
                    or datetime.min.replace(tzinfo=UTC),
                    item[0],
                ),
            )
        ]

        status = None
        shipped_at = None
        delivered_at = None
        if track_list:
            first_track = track_list[0]
            last_track = track_list[-1]
            status = last_track.get("track_status")
            if status is not None and not isinstance(status, str):
                status = str(status)
            shipped_at = _parse_track_time(first_track.get("time"))
            last_time = _parse_track_time(last_track.get("time"))
            # 仅当 status 含 "elivered" 时填 delivered_at
            if isinstance(status, str) and "elivered" in status.lower():
                delivered_at = last_time
            else:
                delivered_at = None
            # The exact status/action-code guard below removes substring false positives.
            try:
                last_action_code = int(last_track.get("action_code"))
            except (TypeError, ValueError):
                last_action_code = None
            if (
                delivered_at is not None
                and last_action_code != 50101
                and not (
                    isinstance(status, str)
                    and status.strip().casefold()
                    in {"delivered", "已签收", "签收", "已送达"}
                )
            ):
                delivered_at = None
            # Status may be localized (for example, 已签收) and therefore
            # cannot rely on an English substring check above. Recompute the
            # terminal timestamp from the exact status/action-code contract.
            normalized_status = (
                status.strip().casefold() if isinstance(status, str) else ""
            )
            is_delivered_status = normalized_status in {
                "delivered",
                "已签收",
                "签收",
                "已送达",
            }
            delivered_at = (
                last_time if last_action_code == 50101 or is_delivered_status else None
            )

        upsert_shipment(
            sess,
            shop_id=shop_id,
            order_id=order_id,
            package_id=package_id,
            tracking_number=tracking_number,
            carrier_name=carrier_name,
            status=status,
            shipped_at=shipped_at,
            delivered_at=delivered_at,
        )
        rows_written += 1

        # tracking_events
        for track in track_list:
            event_id = track.get("event_id") or track.get("id")
            event_key = (
                f"{package_id}:{event_id}"
                if event_id is not None
                else ":".join(
                    [
                        package_id,
                        str(track.get("time", "")),
                        str(track.get("title", "")),
                        str(track.get("track_status", "")),
                    ]
                )
            )
            event_at = _parse_track_time(track.get("time"))
            description = track.get("title") or track.get("content")
            location = track.get("location")

            upsert_tracking_event(
                sess,
                shop_id=shop_id,
                package_id=package_id,
                event_key=event_key,
                action_code=(
                    int(track["action_code"])
                    if str(track.get("action_code", "")).isdigit()
                    else None
                ),
                event_at=event_at,
                description=description,
                location=location,
            )
            rows_written += 1

    return rows_written


# ── order/get 解析（独立 parser，不复用 parse_order_response）─────────


def parse_order_detail_response(
    sess: Session,
    *,
    shop_id: str,
    response_body: dict,
    captured_at: datetime,
) -> int:
    """解析 order/get 响应 → 写 plugin.order_details。返回写入行数。

    与 parse_order_response 完全独立：order/get 返回全量详情字段
    （价格明细、物流仓库、退货、买家地址），存储到独立的 order_details 表。
    """
    rows_written = 0
    data = response_body.get("data")
    if not isinstance(data, dict) or "main_order" not in data:
        raise ValueError("order detail response missing data.main_order")
    main_orders = data["main_order"]
    if not isinstance(main_orders, list):
        raise TypeError("order detail response data.main_order must be a list")

    for order in main_orders:
        if not isinstance(order, dict):
            raise TypeError("order detail response data.main_order items must be objects")
        order_id = str(order.get("main_order_id", ""))
        if not order_id:
            raise ValueError(
                "order detail response data.main_order item missing main_order_id"
            )

        # trade_order_module
        tom = order.get("trade_order_module") or {}
        # price_module
        pm = order.get("price_module") or {}
        # buyer_info_module
        bim = order.get("buyer_info_module") or {}
        # order_status_module（取第一条）
        osm_list = order.get("order_status_module") or []
        osm = osm_list[0] if isinstance(osm_list, list) and osm_list else {}
        # delivery_module（取第一条）
        dm_list = order.get("delivery_module") or []
        dm = dm_list[0] if isinstance(dm_list, list) and dm_list else {}
        # reverse_module（取第一条）
        rm_list = order.get("reverse_module") or []
        rm = rm_list[0] if isinstance(rm_list, list) and rm_list else {}
        # pkg_attr
        pkg = dm.get("pkg_attr") or {}
        weight = pkg.get("weight") or {}
        dim = pkg.get("dimension") or {}
        # shipment_provider_info
        sp = dm.get("shipment_provider_info") or {}
        # logistics_service_info
        lsi = dm.get("logistics_service_info") or {}
        # promotion_infos
        raw_promos = pm.get("promotion_infos") or []
        promotion_infos = (
            [
                {
                    "name": p.get("promotion_name"),
                    "cost": p.get("promotion_cost"),
                    "type": p.get("promotion_type"),
                }
                for p in raw_promos
            ]
            if raw_promos
            else None
        )

        fields = {
            # trade_order_module
            "create_time": _ts_to_datetime(tom.get("create_time")),
            "payment_time": _ts_to_datetime(tom.get("payment_time")),
            "pay_method": tom.get("pay_method"),
            "sale_region": tom.get("sale_region"),
            "fulfillment_type": tom.get("fulfillment_type"),
            "latest_rts_time": _ts_to_datetime(tom.get("latest_rts_time")),
            "latest_tts_time": _ts_to_datetime(tom.get("latest_tts_time")),
            "close_sla_time": _ts_to_datetime(tom.get("close_sla_time")),
            # price_module
            "sub_total": _to_decimal(
                (pm.get("sub_total") or {}).get("price_val"),
                field="order_details.sub_total",
            ),
            "grand_total": _to_decimal(
                (pm.get("grand_total") or {}).get("price_val"),
                field="order_details.grand_total",
            ),
            "shipping_fee": _to_decimal(
                (pm.get("shipping_fee") or {}).get("price_val"),
                field="order_details.shipping_fee",
            ),
            "platform_discount": _to_decimal(
                (pm.get("platform_discount_total") or {}).get("price_val"),
                field="order_details.platform_discount",
            ),
            "seller_discount": _to_decimal(
                (pm.get("seller_discount_total") or {}).get("price_val"),
                field="order_details.seller_discount",
            ),
            "origin_sale_price": _to_decimal(
                (pm.get("main_order_origin_sale_price") or {}).get("price_val"),
                field="order_details.origin_sale_price",
            ),
            "shipping_origin_fee": _to_decimal(
                (pm.get("shipping_origin_fee") or {}).get("price_val"),
                field="order_details.shipping_origin_fee",
            ),
            "shipping_fee_discount_seller": _to_decimal(
                (pm.get("shipping_fee_discount_seller") or {}).get("price_val"),
                field="order_details.shipping_fee_discount_seller",
            ),
            "shipping_fee_discount_platform": _to_decimal(
                (pm.get("shipping_fee_discount_platform") or {}).get("price_val"),
                field="order_details.shipping_fee_discount_platform",
            ),
            "currency": (pm.get("grand_total") or {}).get("currency")
            or (pm.get("sub_total") or {}).get("currency"),
            "promotion_infos": promotion_infos,
            # buyer_info_module
            "buyer_nickname": bim.get("buyer_nickname"),
            "buyer_address": bim.get("shipping_address"),
            # reverse_module
            "reverse_status": rm.get("reverse_status"),
            "reverse_type": rm.get("reverse_type"),
            "reverse_reason": rm.get("reverse_reason"),
            "reverse_order_id": rm.get("reverse_order_id"),
            "cancelled_time": _ts_to_datetime(rm.get("cancelled_time")),
            # delivery_module
            "tracking_number": dm.get("tracking_no") or dm.get("last_tracking_no"),
            "warehouse_id": dm.get("warehouse_id"),
            "warehouse_name": dm.get("warehouse_name"),
            "warehouse_region": dm.get("warehouse_region"),
            "buyer_region": dm.get("buyer_region"),
            "logistics_service_name": lsi.get("logistics_service_name"),
            "logistics_service_level": lsi.get("logistics_service_level"),
            "carrier_name": sp.get("name"),
            "carrier_id": sp.get("id"),
            # pkg_attr
            "weight_value": weight.get("weight"),
            "weight_unit": weight.get("unit"),
            "dimension_length": dim.get("length"),
            "dimension_width": dim.get("width"),
            "dimension_height": dim.get("height"),
            "dimension_unit": dim.get("unit"),
            # order_status_module
            "main_order_status": osm.get("main_order_status"),
            "main_sub_order_status": osm.get("main_sub_order_status"),
            "sku_display_status": osm.get("sku_display_status"),
            # raw
            "raw_payload": order,
        }

        upsert_order_detail(sess, shop_id=shop_id, order_id=order_id, fields=fields)
        rows_written += 1

    return rows_written


# ── order/history 解析（独立 parser）───────────────────────────────────


def parse_order_history_response(
    sess: Session,
    *,
    shop_id: str,
    order_id: str,
    response_body: dict,
    captured_at: datetime,
) -> int:
    """解析 order/history 响应 → 写 plugin.order_timeline。返回写入行数。

    时间线按 event_index 排序存储（0 = 最早事件），支持后续分析。
    """
    rows_written = 0
    data = response_body.get("data")
    if not isinstance(data, dict) or "order_history" not in data:
        raise ValueError("order history response missing data.order_history")
    history = data["order_history"]
    if not isinstance(history, list):
        raise TypeError("order history response data.order_history must be a list")

    for index, event in enumerate(history):
        if not isinstance(event, dict):
            raise TypeError(
                "order history response data.order_history items must be objects"
            )
        description = event.get("description")
        event_at = _ts_to_datetime(event.get("timestamp"))
        detail = event.get("detail")

        upsert_order_timeline(
            sess,
            shop_id=shop_id,
            order_id=order_id,
            event_index=index,
            description=description,
            event_at=event_at,
            detail=detail,
            raw_payload=event,
        )
        rows_written += 1

    return rows_written
