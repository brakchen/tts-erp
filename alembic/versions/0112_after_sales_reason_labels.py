"""售后原因码中文转译配置键。

播种运行配置键 ``after_sales.reason_labels.v1``（草稿已带 35 条现行
reason_code → 中文标签映射，未发布）：售后管理页按 cases.reason_code
精确匹配注入中文标签。发布后生效；页面配置页或脚本发布均可。
"""

from __future__ import annotations

import json

from sqlalchemy import text

from alembic import op

revision: str = "0112_after_sales_reason_labels"
down_revision: str | None = "0111_reason_alert_shop_level"
branch_labels = None
depends_on = None

_LABELS_KEY = "after_sales.reason_labels.v1"

# 来源：运营维护的「售后原因样例订单」表（2026-12 与生产 cases 现行
# reason_code 全量对齐）；新增码由运营在该配置键上补草稿发布。
_SEED_LABELS: dict[str, str] = {
    "buyer_cancel_wrong_item_variation_(colour,_size,_etc.)": "需要更改颜色或尺寸",
    "buyer_return_and_refund_suspected_counterfeit": "疑似假货",
    "ecom_order_delivered_refund_and_return_reason_defective": "商品有缺陷或无法使用",
    "ecom_order_delivered_refund_and_return_reason_item_too_big_too_small": "商品太大或太小",
    "ecom_order_delivered_refund_and_return_reason_no_longer_needed_new": "改变主意",
    "ecom_order_delivered_refund_and_return_reason_not_match_description": "商品与描述不符",
    "ecom_order_delivered_refund_and_return_reason_poor_quality": "质量差",
    "ecom_order_delivered_refund_and_return_reason_wrong_product": "发错商品",
    "ecom_order_delivered_refund_and_return_reason_wrong_size": "拍错尺码",
    "ecom_order_delivered_refund_reason_damaged_seller": "包裹或商品损坏",
    "ecom_order_delivered_refund_reason_general_adjustment": "一般盘点",
    "ecom_order_delivered_refund_reason_missing_product": "已收到包裹，但部分商品缺失",
    "ecom_order_delivered_refund_reason_missing_product_seller": "缺少商品或配件",
    "ecom_order_shipped_refund_reason_not_arrive_on_time": "商品未按时送达",
    "ecom_order_to_ship_canceled_reason_better_price": "发现更优惠的价格",
    "ecom_order_to_ship_canceled_reason_change_payment_method": "需要更改付款方式",
    "ecom_order_to_ship_canceled_reason_created_by_mistakes": "不想要了",
    "ecom_order_to_ship_canceled_reason_high_delivery_costs": "运费过高",
    "ecom_order_to_ship_canceled_reason_seller_ask_cancel_SEA": "商家申请取消订单",
    "ecom_order_to_ship_canceled_reason_seller_no_response_SEA": "商家未响应咨询",
    "ecom_order_to_ship_canceled_reason_slow_shipping": "预计送达时间过晚",
    "ecom_order_to_ship_canceled_reason_wrong_delivery_info": "需要更改收货地址",
    "ecom_order_unpaid_canceled_reason_better_price": "发现更优惠的价格",
    "ecom_order_unpaid_canceled_reason_created_by_mistakes": "不想要了",
    "ecom_order_unpaid_canceled_reason_payment_method_not_available": "付款方式不可用",
    "ecom_order_unpaid_canceled_reason_wrong_delivery_info": "需要更改收货地址",
    "package_lost": "包裹丢失",
    "returned_to_shipper_other": "包裹送达失败",
    "seller_cancel_paid_reason_address_not_deliver": "无法送达客户地址",
    "seller_cancel_reason_out_of_stock": "无库存",
    "seller_shipped_refund_package_lost": "包裹丢失",
    "system_cancel_order_reason_shipping_timeout": "超时未揽收系统自动取消",
    "system_cancel_shipping_voucher_cancel_together_sea": "由于同一次结账中的其他订单被取消，此订单也已被取消",
    "system_cancel_unpaid_time_out": "客户超时支付",
    "system_refund_sample_buy_now_refund_later": "恭喜你符合买返样品条件",
}


def _labels_schema() -> dict[str, object]:
    return {
        "title": "售后原因中文转译",
        "description": (
            "售后原因码 → 中文标签的扁平 KV：键是 cases.reason_code 原文"
            "（区分大小写精确匹配），值是售后管理页展示的中文标签。"
            "未收录的码展示英文原文。"
        ),
        "type": "object",
        "additionalProperties": True,
    }


def upgrade() -> None:
    # pi-lens-ignore: python-sql-injection
    op.execute(
        text(
            """
            INSERT INTO config.runtime_config_items
                (config_key, display_name, json_schema, draft_payload,
                 draft_rollout, draft_version, published_version)
            VALUES
                (:config_key, :display_name,
                 CAST(:json_schema AS jsonb), CAST(:draft_payload AS jsonb),
                 '[]'::jsonb, 1, NULL)
            ON CONFLICT (config_key) DO NOTHING
            """
        ).bindparams(
            config_key=_LABELS_KEY,
            display_name="售后原因中文转译",
            json_schema=json.dumps(_labels_schema(), ensure_ascii=False),
            draft_payload=json.dumps(_SEED_LABELS, ensure_ascii=False),
        )
    )


def downgrade() -> None:
    # pi-lens-ignore: python-sql-injection
    op.execute(
        text("DELETE FROM config.runtime_config_items WHERE config_key = :key")
        .bindparams(key=_LABELS_KEY)
    )
