"""probe_cockpit_data_range — 只读量一下驾驶舱时间窗口口径的实际数据边界。

驾驶舱已移除 preset 与 366 天上限（``f6f4b9c5``），两端都不传即全历史，所以需要知道
「全历史」在生产库上到底覆盖多长，用来判断按天序列的点数规模与缩放的必要性。

安全性
------
**纯只读**：只发 SELECT，事务设为 READ ONLY；不写任何表。不打印任何连接串或凭据。

用法::

    set -a; source .env; set +a
    .venv/bin/python scripts/probe_cockpit_data_range.py

输出第一行带 ``db=``（``current_database()``），避免把 dockerized PG 的默认库误当业务库。
"""

from __future__ import annotations

from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory


def main() -> None:
    session = get_session_factory()()
    session.execute(text("SET default_transaction_read_only = on"))
    try:
        db = session.execute(text("SELECT current_database()")).scalar()
        print(f"db={db}")
        row = session.execute(
            text(
                """
                SELECT count(*) AS orders,
                       min(coalesce(order_time, paid_at)) AS first_order,
                       max(coalesce(order_time, paid_at)) AS last_order
                FROM commerce.sales_orders
                """
            )
        ).one()
        print(f"orders={row.orders} first={row.first_order} last={row.last_order}")
        row = session.execute(
            text("SELECT count(*) AS rows, min(day) AS first_day, max(day) AS last_day FROM plugin.ad_daily")
        ).one()
        print(f"ad_daily_rows={row.rows} first_day={row.first_day} last_day={row.last_day}")
        row = session.execute(text("SELECT count(*) AS spus FROM commerce.products_spu")).one()
        print(f"products_spu={row.spus}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
