"""probe_cockpit_kept_cogs — 只读量化「保本 ROI 的保留货本按 (SPU, 天) 截断」的影响。

背景
----
保本 ROI 的分母含保留货本 ``cogs_kept = max(全部货本 − 严格全损成本, 0)``。
这个 ``max(..., 0)`` 在窗口口径里是**逐 SPU** 截断，在按天口径里是**逐 (SPU, 天)**
截断（驾驶舱日序列必须与 ``/v2/analytics/spu-roi`` 单日 ``totals`` 一致）。于是把多天的
按天分子分母相加时，在「某天全部货本 < 全损成本」的 (SPU, 天) 上会与窗口值有出入。

本脚本回答两个问题：

1. 生产数据里到底有没有这种 (SPU, 天)？（``VIOLATIONS`` 计数）
2. 逐 (SPU, 天) 截断与逐 SPU 窗口截断差多少金额？（``kept_cogs_gap_*``）

判定只用件数：单位成本是每 SPU 常数，所以
``cogs_all < full_loss_cost  <=>  units_sold + fl_cancelled_qty < fl_qty``。

SQL 直接复用引擎里的 ``_SQL_ROI_PROJECTION_BODY`` / ``_SQL_ROI_SALES_DAILY``，
定义不会与引擎漂移。

安全性
------
**纯只读**：只发 SELECT，事务设为 READ ONLY；不写任何表，可直接在生产库上跑。
不打印任何连接串或凭据。

用法::

    set -a; source .env; set +a
    PROBE_DAYS=365  .venv/bin/python scripts/probe_cockpit_kept_cogs.py
    PROBE_DAYS=3650 .venv/bin/python scripts/probe_cockpit_kept_cogs.py

输出里的每一行都带 ``db=``（``current_database()``），避免把 dockerized PG 的默认库
误当业务库。
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from tts_erp_v2.analytics.spu_profitability import ProfitScope, ProjectionPolicy
from tts_erp_v2.analytics.spu_profitability import _implementation as impl
from tts_erp_v2.db.base import get_session_factory

DAYS = int(os.environ.get("PROBE_DAYS", "365"))

PROJ_SQL = text(
    impl._SQL_ROI_PROJECTION_BODY
    + """
    SELECT spu_pk,
           (order_at AT TIME ZONE :reporting_timezone)::date AS report_day,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window AND status = 'CANCELLED'), 0)
               AS fl_cancelled_qty,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window), 0)
               AS fl_qty
    FROM line_facts
    GROUP BY spu_pk, report_day
    """
)


def main() -> None:
    end = datetime.now(UTC).date() - timedelta(days=1)
    start = end - timedelta(days=DAYS - 1)
    session = get_session_factory()()
    session.execute(text("SET default_transaction_read_only = on"))
    try:
        db = session.execute(text("SELECT current_database()")).scalar()
        print(f"db={db} window={start}~{end} days={DAYS} tz=UTC(all shops)")

        scope = ProfitScope(shop_pk=None, start_date=start, end_date=end)
        reporting_tz = UTC
        ws_dt, we_dt = impl._window_dates(scope.start_date, scope.end_date, reporting_tz)

        selection_query = impl.selected_spu_query(
            selection=scope.effective_selection,
            shop_pk=scope.shop_pk,
            catalog_search=None,
            active_only=not scope.include_inactive,
        )
        catalog = session.execute(selection_query.statement, selection_query.params).mappings().all()
        selected_pks = [int(row["spu_pk"]) for row in catalog]
        seller_ids = sorted({str(row["shop_id"]) for row in catalog if row.get("shop_id")})
        print(f"selected_spus={len(selected_pks)} sellers={len(seller_ids)}")
        if not selected_pks:
            return

        calculated_at = datetime.now(UTC)
        st0, st1 = impl._CASE_COMPLETED_STATUSES
        common = {
            "selected_pks": selected_pks,
            "paid_statuses": list(impl.PAID_SALES_ORDER_STATUSES),
            "st0": st0,
            "st1": st1,
            "ws": ws_dt,
            "we": we_dt,
            "reporting_timezone": "UTC",
        }
        policy = ProjectionPolicy(lookback_days=30)
        projection_window = policy.window(calculated_at, reporting_tz)
        sample_start, sample_end = impl._window_dates(
            projection_window.sample_start, projection_window.sample_end, reporting_tz
        )
        _, as_of_end = impl._window_dates(
            projection_window.as_of, projection_window.as_of, reporting_tz
        )
        projection_params = {
            **common,
            "projection_sample_start": sample_start,
            "projection_sample_end": sample_end,
            "projection_as_of_end": as_of_end,
            "projection_target_start": ws_dt,
            "projection_target_end": we_dt,
            "current_start": ws_dt,
            "current_end": we_dt,
            "delivery_terminal_order_statuses": list(impl._DELIVERY_TERMINAL_ORDER_STATUSES),
            "delivery_terminal_shipment_statuses": list(impl._DELIVERY_TERMINAL_SHIPMENT_STATUSES),
            "delivered_action_code": impl._TRACK_ACTION_CODE_DELIVERED,
            "overseas_action_code": impl._TRACK_ACTION_CODE_OVERSEAS,
            "returned_to_seller_action_code": impl._TRACK_ACTION_CODE_RETURNED_TO_SELLER,
        }

        sales_rows = session.execute(impl._SQL_ROI_SALES_DAILY, common).mappings().all()
        proj_rows = session.execute(PROJ_SQL, projection_params).mappings().all()
        print(f"sales_rows={len(sales_rows)} projection_rows={len(proj_rows)}")

        units: dict[tuple[int, object], int] = {}
        for row in sales_rows:
            units[(int(row["spu_pk"]), row["report_day"])] = int(row["units_sold"] or 0)

        fl: dict[tuple[int, object], tuple[int, int]] = {}
        for row in proj_rows:
            fl[(int(row["spu_pk"]), row["report_day"])] = (
                int(row["fl_cancelled_qty"] or 0),
                int(row["fl_qty"] or 0),
            )

        keys = set(units) | set(fl)
        violations: list[tuple[int, object, int, int, int]] = []
        with_loss = 0
        for key in keys:
            spu_pk, day = key
            sold = units.get(key, 0)
            cancelled, loss = fl.get(key, (0, 0))
            if loss > 0:
                with_loss += 1
            if sold + cancelled < loss:
                violations.append((spu_pk, day, sold, cancelled, loss))

        print(f"spu_day_pairs={len(keys)} pairs_with_full_loss={with_loss}")
        print(f"VIOLATIONS(cogs_all < full_loss_cost)={len(violations)}")
        for spu_pk, day, sold, cancelled, loss in sorted(
            violations, key=lambda item: item[2] + item[3] - item[4]
        )[:15]:
            print(
                f"  spu_pk={spu_pk} day={day} units_sold={sold} "
                f"fl_cancelled={cancelled} fl_qty={loss} gap={sold + cancelled - loss}"
            )

        # Kept-cogs gap between per-(SPU,day) clamping and per-SPU window clamping.
        cost_map = impl._resolve_costs_batch(session, selected_pks)
        daily_kept: dict[int, int] = {}
        window_sold: dict[int, int] = {}
        window_cancelled: dict[int, int] = {}
        window_loss: dict[int, int] = {}
        for key in keys:
            spu_pk, _ = key
            sold = units.get(key, 0)
            cancelled, loss = fl.get(key, (0, 0))
            daily_kept[spu_pk] = daily_kept.get(spu_pk, 0) + max(sold + cancelled - loss, 0)
            window_sold[spu_pk] = window_sold.get(spu_pk, 0) + sold
            window_cancelled[spu_pk] = window_cancelled.get(spu_pk, 0) + cancelled
            window_loss[spu_pk] = window_loss.get(spu_pk, 0) + loss

        diff_spus = 0
        diff_money = Decimal(0)
        for spu_pk in set(daily_kept) | set(window_sold):
            window_kept = max(
                window_sold.get(spu_pk, 0) + window_cancelled.get(spu_pk, 0) - window_loss.get(spu_pk, 0),
                0,
            )
            gap = daily_kept.get(spu_pk, 0) - window_kept
            if gap:
                diff_spus += 1
                unit_cost = cost_map.get(spu_pk, (impl.K1_DEFAULT_CNY, "DEFAULT_K1"))[0]
                diff_money += Decimal(gap) * Decimal(unit_cost)
        print(f"kept_cogs_gap_spus={diff_spus} kept_cogs_gap_cny={diff_money}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
