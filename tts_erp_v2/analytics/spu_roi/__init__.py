"""HTTP adapter for the v10 SPU profitability deep module.

The historical module name and ``/v2/analytics/spu-roi`` URLs are stable wire
contracts.  PostgreSQL queries and profitability behavior live behind
``tts_erp_v2.analytics.spu_profitability``; this adapter only validates query
parameters, serializes exact domain values, and maps domain failures to HTTP.
"""


from __future__ import annotations

from ._payloads import _COST_ASSUMPTION as _COST_ASSUMPTION
from ._payloads import _DEFAULT_COST_ALERT_MESSAGE as _DEFAULT_COST_ALERT_MESSAGE
from ._payloads import _FEE_FALLBACK_MESSAGE as _FEE_FALLBACK_MESSAGE
from ._payloads import _FEE_NOTE as _FEE_NOTE
from ._payloads import _FOUR_DECIMAL_RATIO_FIELDS as _FOUR_DECIMAL_RATIO_FIELDS
from ._payloads import _MONEY_FIELDS as _MONEY_FIELDS
from ._payloads import _MONEY_Q as _MONEY_Q
from ._payloads import _PNL_HINTS as _PNL_HINTS
from ._payloads import _PROJECTION_NOTE as _PROJECTION_NOTE
from ._payloads import _RATE_Q as _RATE_Q
from ._payloads import _RATIO_FIELDS as _RATIO_FIELDS
from ._payloads import _RATIO_Q as _RATIO_Q
from ._payloads import _REFUND_RATE_ALERT_MESSAGE as _REFUND_RATE_ALERT_MESSAGE
from ._payloads import _SUMMARY_HINTS as _SUMMARY_HINTS
from ._payloads import _TABLE_FIELDS as _TABLE_FIELDS
from ._payloads import _TOTAL_RATE_FIELDS as _TOTAL_RATE_FIELDS
from ._payloads import _UNSETTLED_ALERT_MESSAGE as _UNSETTLED_ALERT_MESSAGE
from ._payloads import REFUND_RATE_ALERT_THRESHOLD as REFUND_RATE_ALERT_THRESHOLD
from ._payloads import REPORTING_TIMEZONE as REPORTING_TIMEZONE
from ._payloads import ROUND_HALF_UP as ROUND_HALF_UP
from ._payloads import UTC as UTC
from ._payloads import Any as Any
from ._payloads import Decimal as Decimal
from ._payloads import Enum as Enum
from ._payloads import Mapping as Mapping
from ._payloads import PriceCoverage as PriceCoverage
from ._payloads import PriceMetric as PriceMetric
from ._payloads import PriceStatsOverview as PriceStatsOverview
from ._payloads import ProfitabilityListing as ProfitabilityListing
from ._payloads import ProfitScope as ProfitScope
from ._payloads import SpuPriceStats as SpuPriceStats
from ._payloads import _estimate_payload as _estimate_payload
from ._payloads import _fmt as _fmt
from ._payloads import _fmt_rate as _fmt_rate
from ._payloads import _iso_utc as _iso_utc
from ._payloads import _listing_payload as _listing_payload
from ._payloads import _meta_payload as _meta_payload
from ._payloads import _overview_payload as _overview_payload
from ._payloads import _price_coverage_payload as _price_coverage_payload
from ._payloads import _price_meta as _price_meta
from ._payloads import _price_metric_payload as _price_metric_payload
from ._payloads import _price_stats_payload as _price_stats_payload
from ._payloads import _profit_comparison_payload as _profit_comparison_payload
from ._payloads import _row_payload as _row_payload
from ._payloads import _totals_payload as _totals_payload
from ._payloads import _wire_value as _wire_value
from ._payloads import annotations as annotations
from ._payloads import date as date
from ._payloads import datetime as datetime
from ._payloads import fields as fields
from ._payloads import is_dataclass as is_dataclass
from ._route import APIRouter as APIRouter
from ._route import Depends as Depends
from ._route import EmptyFocusedOverview as EmptyFocusedOverview
from ._route import FocusedSelection as FocusedSelection
from ._route import FxRateUnavailable as FxRateUnavailable
from ._route import HTTPException as HTTPException
from ._route import JSONResponse as JSONResponse
from ._route import Literal as Literal
from ._route import PriceFxUnavailable as PriceFxUnavailable
from ._route import ProjectionPolicy as ProjectionPolicy
from ._route import Query as Query
from ._route import ReportingTimezoneUnavailable as ReportingTimezoneUnavailable
from ._route import Request as Request
from ._route import RowView as RowView
from ._route import Session as Session
from ._route import SortDirection as SortDirection
from ._route import SortField as SortField
from ._route import _fx_error as _fx_error
from ._route import _scope as _scope
from ._route import error_response as error_response
from ._route import get_session as get_session
from ._route import is_price_sort_field as is_price_sort_field
from ._route import list_spu_roi as list_spu_roi
from ._route import parse_spu_ids as parse_spu_ids
from ._route import read_listing as read_listing
from ._route import read_overview as read_overview
from ._route import read_report as read_report
from ._route import request_id as request_id
from ._route import roi_router as roi_router
