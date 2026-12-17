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


from ._coverage import (
    Depends as Depends,
    Query as Query,
    get_coverage_endpoint as get_coverage_endpoint,
    get_session as get_session,
)
from ._dumps import (
    _post_campaign_snapshot as _post_campaign_snapshot,
    json as json,
    post_dumps as post_dumps,
)
from ._lease_runs import (
    _today_run_data as _today_run_data,
    complete_today_run_endpoint as complete_today_run_endpoint,
    post_collection_lease as post_collection_lease,
    post_today_run as post_today_run,
)
from ._leases import (
    Session as Session,
    _generation as _generation,
    _lease_scope as _lease_scope,
    _reject_stale as _reject_stale,
    _today_run_error as _today_run_error,
    leases as leases,
    sql_text as sql_text,
)
from ._models import (
    AliasChoices as AliasChoices,
    BaseModel as BaseModel,
    DumpBodyIn as DumpBodyIn,
    DumpRequest as DumpRequest,
    Field as Field,
    LeaseRequest as LeaseRequest,
    Literal as Literal,
    PluginLogEntryIn as PluginLogEntryIn,
    PluginLogsRequest as PluginLogsRequest,
    ScopeIn as ScopeIn,
    TodayRunCompleteIn as TodayRunCompleteIn,
    TodayRunCompleteRequest as TodayRunCompleteRequest,
    TodayRunStartIn as TodayRunStartIn,
    TodayRunStartRequest as TodayRunStartRequest,
    _raw_body as _raw_body,
    date as date,
    datetime as datetime,
    field_validator as field_validator,
)
from ._plugin_logs import (
    _PATH_PLUGIN_LOGS as _PATH_PLUGIN_LOGS,
    post_plugin_logs as post_plugin_logs,
)
from ._protocol import (
    Any as Any,
    JSONResponse as JSONResponse,
    MAX_BODY_BYTES as MAX_BODY_BYTES,
    MAX_RESPONSE_DATA_BYTES as MAX_RESPONSE_DATA_BYTES,
    PROTOCOL_VERSION as PROTOCOL_VERSION,
    PROTOCOL_VERSION_HEADER as PROTOCOL_VERSION_HEADER,
    Request as Request,
    SUPPORTED_PROTOCOL_VERSIONS as SUPPORTED_PROTOCOL_VERSIONS,
    ValidationError as ValidationError,
    _KNOWN_ENDPOINTS as _KNOWN_ENDPOINTS,
    _PATH_COVERAGE as _PATH_COVERAGE,
    _PATH_DUMPS as _PATH_DUMPS,
    _audit_and_error as _audit_and_error,
    _collector_metadata as _collector_metadata,
    _error_response as _error_response,
    _key_prefix as _key_prefix,
    _log_ingest_event as _log_ingest_event,
    _log_run_collector as _log_run_collector,
    _parse_content_length as _parse_content_length,
    _request_id_from_headers as _request_id_from_headers,
    _sanitize_message as _sanitize_message,
    _sanitize_pydantic_errors as _sanitize_pydantic_errors,
    _scopes as _scopes,
    annotations as annotations,
    cockpit_router as cockpit_router,
    log as log,
    logging as logging,
    re as re,
    roi_router as roi_router,
    scope_grants as scope_grants,
    sys as sys,
    uuid as uuid,
)
from ._router import APIRouter as APIRouter, router as router
