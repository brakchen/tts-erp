"""SQL statements and resolved query variants for SPU profitability."""


from __future__ import annotations

from ._ads import _AD_DELIVERY_NONE as _AD_DELIVERY_NONE
from ._ads import _SQL_ROI_AD as _SQL_ROI_AD
from ._ads import _SQL_ROI_AD_DAILY as _SQL_ROI_AD_DAILY
from ._ads import _SQL_ROI_AD_STATUS as _SQL_ROI_AD_STATUS
from ._ads import annotations as annotations
from ._ads import spu_ad_delivery_view as spu_ad_delivery_view
from ._ads import text as text
from ._profit_projection import _DAILY_LOSS_SELECT as _DAILY_LOSS_SELECT
from ._profit_projection import _SQL_CURRENT_FULL_LOSS as _SQL_CURRENT_FULL_LOSS
from ._profit_projection import (
    _SQL_CURRENT_FULL_LOSS_COLUMNS as _SQL_CURRENT_FULL_LOSS_COLUMNS,
)
from ._profit_projection import _SQL_ROI_PROJECTION as _SQL_ROI_PROJECTION
from ._profit_projection import _SQL_ROI_PROJECTION_BODY as _SQL_ROI_PROJECTION_BODY
from ._profit_projection import _SQL_ROI_PROJECTION_DAILY as _SQL_ROI_PROJECTION_DAILY
from ._profit_projection import (
    _SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY as _SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY,
)
from ._profit_projection import _SQL_ROI_PROJECTION_TAIL as _SQL_ROI_PROJECTION_TAIL
from ._refunds import _SQL_ROI_REFUNDS as _SQL_ROI_REFUNDS
from ._refunds import _SQL_ROI_REFUNDS_COLUMNS as _SQL_ROI_REFUNDS_COLUMNS
from ._refunds import _SQL_ROI_REFUNDS_DAILY as _SQL_ROI_REFUNDS_DAILY
from ._refunds import (
    _SQL_ROI_REFUNDS_DAILY_SELECT_DAY as _SQL_ROI_REFUNDS_DAILY_SELECT_DAY,
)
from ._refunds import _SQL_ROI_REFUNDS_FROM as _SQL_ROI_REFUNDS_FROM
from ._refunds import _SQL_ROI_REFUNDS_SELECT as _SQL_ROI_REFUNDS_SELECT
from ._row_status import _SQL_ROI_ROW_STATUS as _SQL_ROI_ROW_STATUS
from ._row_status import _SQL_ROI_ROW_STATUS_DAILY as _SQL_ROI_ROW_STATUS_DAILY
from ._sales import _DAILY_SALES_LINES as _DAILY_SALES_LINES
from ._sales import _SQL_ROI_SALES as _SQL_ROI_SALES
from ._sales import _SQL_ROI_SALES_AGGREGATES as _SQL_ROI_SALES_AGGREGATES
from ._sales import _SQL_ROI_SALES_BODY as _SQL_ROI_SALES_BODY
from ._sales import _SQL_ROI_SALES_DAILY as _SQL_ROI_SALES_DAILY
from ._sales import _SQL_ROI_SALES_DAILY_DAY_COLUMN as _SQL_ROI_SALES_DAILY_DAY_COLUMN
from ._sales import _SQL_ROI_SALES_DAILY_SELECT_DAY as _SQL_ROI_SALES_DAILY_SELECT_DAY
from ._sales import _SQL_ROI_SALES_DAILY_SO_JOIN as _SQL_ROI_SALES_DAILY_SO_JOIN
from ._sales import _SQL_ROI_SALES_LINES_FROM as _SQL_ROI_SALES_LINES_FROM
from ._sales import _SQL_ROI_SALES_LINES_TAIL as _SQL_ROI_SALES_LINES_TAIL
from ._sales import _SQL_ROI_SALES_SELECT as _SQL_ROI_SALES_SELECT
from ._sales import COMPONENT_SOURCE as COMPONENT_SOURCE
from ._sales import TX_SOURCE as TX_SOURCE
from ._scope import _SQL_ROI_ORDER_SCOPE as _SQL_ROI_ORDER_SCOPE
from ._scope import _SQL_ROI_ORDER_SCOPE_COLUMNS as _SQL_ROI_ORDER_SCOPE_COLUMNS
from ._scope import _SQL_ROI_ORDER_SCOPE_DAILY as _SQL_ROI_ORDER_SCOPE_DAILY
from ._scope import (
    _SQL_ROI_ORDER_SCOPE_DAILY_SELECT_DAY as _SQL_ROI_ORDER_SCOPE_DAILY_SELECT_DAY,
)
from ._scope import _SQL_ROI_ORDER_SCOPE_FROM as _SQL_ROI_ORDER_SCOPE_FROM
from ._scope import _SQL_ROI_ORDER_SCOPE_SELECT as _SQL_ROI_ORDER_SCOPE_SELECT
from ._scope import _SQL_ROI_REFUND_SCOPE as _SQL_ROI_REFUND_SCOPE
from ._scope import _SQL_ROI_REFUND_SCOPE_DAILY as _SQL_ROI_REFUND_SCOPE_DAILY
from ._scope import _SQL_ROI_REFUND_SCOPE_FROM as _SQL_ROI_REFUND_SCOPE_FROM
from ._shop import _RESOLVED_SHOP_FACTS as _RESOLVED_SHOP_FACTS
from ._shop import _SQL_ROI_DATA_WINDOW as _SQL_ROI_DATA_WINDOW
from ._shop import _SQL_ROI_UNATTRIBUTED as _SQL_ROI_UNATTRIBUTED
from ._shop import _SQL_ROI_WINDOW as _SQL_ROI_WINDOW
from ._shop import _SQL_SHOP_DAILY_FULL_LOSS as _SQL_SHOP_DAILY_FULL_LOSS
from ._shop import _SQL_SHOP_DAILY_REVENUE as _SQL_SHOP_DAILY_REVENUE
from ._shop import _SQL_SHOP_FEE_RATES as _SQL_SHOP_FEE_RATES
from ._shop import _SQL_SHOP_FEE_TABLE_EXISTS as _SQL_SHOP_FEE_TABLE_EXISTS
from ._shop import RATE_TABLE as RATE_TABLE
from ._shop import with_resolved_shop_lines as with_resolved_shop_lines
