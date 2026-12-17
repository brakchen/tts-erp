"""/v2/analytics/sync/* — Chrome extension (tk-adv-cost-monitor) ad-data ingest.

⚠ 命名历史：本模块及 URL 前缀 ``/v2/analytics/sync/*`` 保留 ``analytics``
名称，原因是 Chrome 扩展侧已将此路径作为 stable 契约依赖，改 URL 需要
扩展同步发版。实际数据全部写入 ``plugin`` schema
（``plugin.ad_daily`` / ``ad_raw_log`` / ``plugin_logs``），
仓储层在 ``tts_erp_v2/plugin/ads/repository.py``。
``analytics`` 仅是路由文件名和 URL 前缀层面的历史残留，不代表独立 schema。

v4 protocol（docs/design/daily-sync-with-coverage.md）：
- POST /dumps: daily/today 写结构化表，按源观察时间合并快照
- GET /coverage: 查询 daily 覆盖数据
- POST /plugin-logs: 插件运行时日志上传

Handler 结构说明：
- ``post_dumps`` 需要在 Pydantic 解析**之前**拿原始 body（413 尺寸闸 +
  MALFORMED_JSON 与 SCHEMA_INVALID 的区分），原始 body 只能异步读,
  因此用 async 依赖 ``_raw_body`` 喂给同步 handler —— handler 本体保持
  同步 + ``Depends(get_session)``,不引入 async session。
"""


from __future__ import annotations

from ._coverage import Depends as Depends
from ._coverage import Query as Query
from ._coverage import get_coverage_endpoint as get_coverage_endpoint
from ._coverage import get_session as get_session
from ._dumps import _post_campaign_snapshot as _post_campaign_snapshot
from ._dumps import json as json
from ._dumps import post_dumps as post_dumps
from ._lease_runs import _today_run_data as _today_run_data
from ._lease_runs import complete_today_run_endpoint as complete_today_run_endpoint
from ._lease_runs import post_collection_lease as post_collection_lease
from ._lease_runs import post_today_run as post_today_run
from ._leases import Session as Session
from ._leases import _generation as _generation
from ._leases import _lease_scope as _lease_scope
from ._leases import _reject_stale as _reject_stale
from ._leases import _today_run_error as _today_run_error
from ._leases import leases as leases
from ._leases import sql_text as sql_text
from ._models import AliasChoices as AliasChoices
from ._models import BaseModel as BaseModel
from ._models import DumpBodyIn as DumpBodyIn
from ._models import DumpRequest as DumpRequest
from ._models import Field as Field
from ._models import LeaseRequest as LeaseRequest
from ._models import Literal as Literal
from ._models import PluginLogEntryIn as PluginLogEntryIn
from ._models import PluginLogsRequest as PluginLogsRequest
from ._models import ScopeIn as ScopeIn
from ._models import TodayRunCompleteIn as TodayRunCompleteIn
from ._models import TodayRunCompleteRequest as TodayRunCompleteRequest
from ._models import TodayRunStartIn as TodayRunStartIn
from ._models import TodayRunStartRequest as TodayRunStartRequest
from ._models import _raw_body as _raw_body
from ._models import date as date
from ._models import datetime as datetime
from ._models import field_validator as field_validator
from ._plugin_logs import _PATH_PLUGIN_LOGS as _PATH_PLUGIN_LOGS
from ._plugin_logs import post_plugin_logs as post_plugin_logs
from ._protocol import _KNOWN_ENDPOINTS as _KNOWN_ENDPOINTS
from ._protocol import _PATH_COVERAGE as _PATH_COVERAGE
from ._protocol import _PATH_DUMPS as _PATH_DUMPS
from ._protocol import MAX_BODY_BYTES as MAX_BODY_BYTES
from ._protocol import MAX_RESPONSE_DATA_BYTES as MAX_RESPONSE_DATA_BYTES
from ._protocol import PROTOCOL_VERSION as PROTOCOL_VERSION
from ._protocol import PROTOCOL_VERSION_HEADER as PROTOCOL_VERSION_HEADER
from ._protocol import SUPPORTED_PROTOCOL_VERSIONS as SUPPORTED_PROTOCOL_VERSIONS
from ._protocol import Any as Any
from ._protocol import JSONResponse as JSONResponse
from ._protocol import Request as Request
from ._protocol import ValidationError as ValidationError
from ._protocol import _audit_and_error as _audit_and_error
from ._protocol import _collector_metadata as _collector_metadata
from ._protocol import _error_response as _error_response
from ._protocol import _key_prefix as _key_prefix
from ._protocol import _log_ingest_event as _log_ingest_event
from ._protocol import _log_run_collector as _log_run_collector
from ._protocol import _parse_content_length as _parse_content_length
from ._protocol import _request_id_from_headers as _request_id_from_headers
from ._protocol import _sanitize_message as _sanitize_message
from ._protocol import _sanitize_pydantic_errors as _sanitize_pydantic_errors
from ._protocol import _scopes as _scopes
from ._protocol import annotations as annotations
from ._protocol import cockpit_router as cockpit_router
from ._protocol import log as log
from ._protocol import logging as logging
from ._protocol import re as re
from ._protocol import roi_router as roi_router
from ._protocol import scope_grants as scope_grants
from ._protocol import sys as sys
from ._protocol import uuid as uuid
from ._router import APIRouter as APIRouter
from ._router import router as router
