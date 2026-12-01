"""/v2/intercept/* — 请求拦截配置管理与数据同步。

Chrome 扩展 HTTP 请求拦截配置管理 + 数据接收。

端点分类：
- 配置管理 (readwrite): CRUD + 批量操作
- 配置下发 (readonly): 插件拉取配置
- 数据接收 (readwrite): 插件上传拦截数据
- 数据查询 (readonly): 查询拦截记录
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session, require_destructive_guard
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

# ─── Config ───────────────────────────────────────────────────────────

PROTOCOL_VERSION = 1
SUPPORTED_PROTOCOL_VERSIONS = {1}

# ─── Logger ──────────────────────────────────────────────────────────

log = logging.getLogger("tts_erp_v2.intercept")
log.setLevel(logging.INFO)
if not any(
    isinstance(h, logging.StreamHandler) and h.stream is sys.stdout
    for h in log.handlers
):
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_handler)


# ─── Pydantic Models ─────────────────────────────────────────────────


class InterceptConfigIn(BaseModel):
    """创建/更新配置的请求体"""

    domain: str = Field(min_length=1, max_length=255)
    endpoint: str = Field(min_length=1, max_length=512)
    mode: str = Field(
        default="whitelist",
        pattern=r"^(whitelist|blacklist)$",
        description="whitelist = 记录匹配请求; blacklist = 完全跳过",
    )
    capture_headers: bool = True
    capture_body: bool = True
    description: str | None = None
    tags: list[str] = []
    enabled: bool = True


class InterceptConfigToggle(BaseModel):
    """启停用配置的请求体"""

    enabled: bool


class InterceptConfigBatch(BaseModel):
    """批量操作的请求体"""

    action: str = Field(pattern=r"^(enable|disable|delete)$")
    ids: list[int] = Field(min_length=1)


class InterceptConfigImport(BaseModel):
    """批量导入的请求体"""

    configs: list[InterceptConfigIn] = Field(min_length=1)


class SessionIn(BaseModel):
    """会话信息"""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(
        min_length=1,
        max_length=128,
        alias="sessionId",
    )
    tab_id: int | None = Field(None, alias="tabId")
    tab_url: str | None = Field(None, alias="tabUrl")
    started_at: datetime = Field(alias="startedAt")


class InterceptedRequestIn(BaseModel):
    """拦截的请求记录"""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=128, alias="requestId")
    trace_id: str | None = Field(None, alias="traceId")
    session_id: str = Field(min_length=1, max_length=128, alias="sessionId")
    method: str = Field(min_length=1, max_length=16)
    url: str = Field(min_length=1)
    endpoint_path: str = Field(min_length=1, max_length=512, alias="endpointPath")
    endpoint_host: str = Field(min_length=1, max_length=255, alias="endpointHost")
    is_whitelisted: bool = Field(alias="isWhitelisted")
    matched_config_id: int | None = Field(None, alias="matchedConfigId")
    request_headers: dict[str, Any] | None = Field(None, alias="requestHeaders")
    request_body: Any | None = Field(None, alias="requestBody")
    response_status: int | None = Field(None, alias="responseStatus")
    response_status_text: str | None = Field(None, alias="responseStatusText")
    response_headers: dict[str, Any] | None = Field(None, alias="responseHeaders")
    response_body: Any | None = Field(None, alias="responseBody")
    duration_ms: int | None = Field(None, alias="durationMs")
    error_type: str | None = Field(None, alias="errorType")
    error_message: str | None = Field(None, alias="errorMessage")
    seller_id: str | None = Field(None, alias="sellerId")
    advertiser_id: str | None = Field(None, alias="advertiserId")
    business_context: dict[str, Any] | None = Field(None, alias="businessContext")
    pagination: dict[str, Any] | None = Field(None, alias="pagination")
    captured_at: datetime = Field(alias="capturedAt")


class InterceptScope(BaseModel):
    """同步协议 scope（wire 字段统一使用 camelCase）。"""

    model_config = ConfigDict(extra="forbid")

    seller_id: str | None = Field(None, alias="sellerId")
    advertiser_id: str | None = Field(None, alias="advertiserId")


class InterceptSyncRequest(BaseModel):
    """数据同步请求"""

    model_config = ConfigDict(extra="forbid")

    protocol_version: int = Field(alias="protocolVersion")
    request_id: str | None = Field(None, alias="requestId")
    scope: InterceptScope
    session: SessionIn
    requests: list[InterceptedRequestIn]



# ─── Helpers ─────────────────────────────────────────────────────────


def _serialize_datetime(obj: Any) -> Any:
    """序列化 datetime 对象为 ISO 格式字符串"""
    if isinstance(obj, datetime):
        return obj.isoformat()
    return obj


def _serialize_config(config: dict) -> dict:
    """序列化配置对象"""
    return {
        k: _serialize_datetime(v)
        for k, v in config.items()
    }


def _jsonb_parameter(value: Any) -> str | None:
    """Serialize JSONB values without dropping valid falsey values."""
    return None if value is None else json.dumps(value)


def _compute_url_hash(url: str) -> str:
    """计算 URL 的 SHA-256 哈希"""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


# TikTok OEC SDK (i18n_ecom_shop, aid=6556) 在所有 JSON API URL 的 query string 里
# 都带这两个 key 作为客户端身份。Manifest V3 下的扩展侧 webRequest API 默认拿不到
# Cookie / Authorization (见 §7.3)，所以即使 request_headers 只有 1~2 个 key，
# 也能从 URL 里把卖家 / 广告主 id 捡回来。优先 oec_seller_id（更稳定）。
_URL_SELLER_ID_KEYS = ("oec_seller_id", "seller_id")


def _extract_seller_id_from_url(url: str) -> str | None:
    """从 URL query string 里提取卖家 id。

    优先 ``oec_seller_id``，fallback 到 ``seller_id``；两者都取不到返回 None。
    只取第一个值（OEC SDK 总是单值），不入库为多值列表。
    """
    try:
        qs = parse_qs(urlparse(url).query, keep_blank_values=False)
    except (ValueError, TypeError):
        return None
    for key in _URL_SELLER_ID_KEYS:
        values = qs.get(key)
        if values:
            value = values[0].strip()
            if value:
                return value[:128]
    return None


def _match_endpoint_pattern(path: str, pattern: str) -> bool:
    """匹配 endpoint 模式（支持 * 通配符）"""
    if "*" not in pattern:
        return path == pattern

    # 将模式转换为正则表达式
    escaped = re.escape(pattern)
    regex_pattern = escaped.replace(r"\*", "[^/]*")
    regex_pattern = f"^{regex_pattern}(/.*)?$"

    return bool(re.match(regex_pattern, path))


def _endpoint_specificity(endpoint: str) -> int:
    """计算 endpoint 的具体程度（路径段数）"""
    return len([s for s in endpoint.split("/") if s])


def _sanitize_message(message: Any) -> str:
    """清理消息文本"""
    return " ".join(str(message).split())[:500]


# ─── Router ──────────────────────────────────────────────────────────

router = APIRouter(prefix="/v2/intercept", tags=["intercept"])


# ─── Config Management (readwrite) ───────────────────────────────────


@router.get("/configs")
def list_configs(
    request: Request,
    enabled: bool | None = None,
    domain: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_session),
) -> Response:
    """查询配置列表"""
    query = "SELECT * FROM plugin.intercept_configs WHERE 1=1"
    params: dict[str, Any] = {"limit": limit, "offset": offset}

    if enabled is not None:
        query += " AND enabled = :enabled"
        params["enabled"] = enabled

    if domain:
        query += " AND domain = :domain"
        params["domain"] = domain

    query += " ORDER BY id DESC LIMIT :limit OFFSET :offset"

    result = db.execute(text(query), params)
    configs = [dict(row._mapping) for row in result]

    # 获取总数
    count_query = "SELECT COUNT(*) FROM plugin.intercept_configs WHERE 1=1"
    count_params: dict[str, Any] = {}
    if enabled is not None:
        count_query += " AND enabled = :enabled"
        count_params["enabled"] = enabled
    if domain:
        count_query += " AND domain = :domain"
        count_params["domain"] = domain

    total = db.execute(text(count_query), count_params).scalar()

    # 转换 JSON 字段和序列化 datetime
    for config in configs:
        if config.get("tags") and isinstance(config["tags"], str):
            try:
                config["tags"] = json.loads(config["tags"])
            except json.JSONDecodeError:
                config["tags"] = []

    return JSONResponse(
        content={"configs": [_serialize_config(c) for c in configs], "total": total}
    )


@router.get("/configs/export")
def export_configs(
    db: Session = Depends(get_session),
) -> Response:
    """导出配置"""
    result = db.execute(
        text("SELECT * FROM plugin.intercept_configs ORDER BY id")
    )
    configs = [dict(row._mapping) for row in result]

    # 转换 JSON 字段
    for config in configs:
        if config.get("tags") and isinstance(config["tags"], str):
            try:
                config["tags"] = json.loads(config["tags"])
            except json.JSONDecodeError:
                config["tags"] = []

    return JSONResponse(
        content={"configs": [_serialize_config(c) for c in configs]},
        headers={
            "Content-Disposition": "attachment; filename=intercept_configs.json"
        },
    )


@router.get("/configs/{config_id}")
def get_config(
    config_id: int,
    db: Session = Depends(get_session),
) -> Response:
    """查询单个配置"""
    result = db.execute(
        text("SELECT * FROM plugin.intercept_configs WHERE id = :id"),
        {"id": config_id},
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Config not found")

    config = dict(row._mapping)
    if config.get("tags") and isinstance(config["tags"], str):
        try:
            config["tags"] = json.loads(config["tags"])
        except json.JSONDecodeError:
            config["tags"] = []

    return JSONResponse(content={"config": _serialize_config(config)})


@router.post("/configs", status_code=status.HTTP_201_CREATED)
def create_config(
    body: InterceptConfigIn,
    db: Session = Depends(get_session),
) -> Response:
    """创建配置"""
    # 检查是否已存在
    existing = db.execute(
        text(
            "SELECT id FROM plugin.intercept_configs WHERE domain = :domain AND endpoint = :endpoint"
        ),
        {"domain": body.domain, "endpoint": body.endpoint},
    ).first()

    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Config with this domain and endpoint already exists",
        )

    result = db.execute(
        text(
            """
            INSERT INTO plugin.intercept_configs (domain, endpoint, mode, capture_headers, capture_body, description, tags, enabled)
            VALUES (:domain, :endpoint, :mode, :capture_headers, :capture_body, :description, :tags, :enabled)
            RETURNING *
            """
        ),
        {
            "domain": body.domain,
            "endpoint": body.endpoint,
            "mode": body.mode,
            "capture_headers": body.capture_headers,
            "capture_body": body.capture_body,
            "description": body.description,
            "tags": json.dumps(body.tags),
            "enabled": body.enabled,
        },
    )
    db.commit()

    config_row = result.first()
    if config_row is None:
        raise HTTPException(status_code=500, detail="Config insert returned no row")
    config = dict(config_row._mapping)
    if config.get("tags") and isinstance(config["tags"], str):
        try:
            config["tags"] = json.loads(config["tags"])
        except json.JSONDecodeError:
            config["tags"] = []

    log.info(f"Created intercept config: {config['id']}")
    return JSONResponse(content={"config": _serialize_config(config)}, status_code=status.HTTP_201_CREATED)


@router.put("/configs/{config_id}")
def update_config(
    config_id: int,
    body: InterceptConfigIn,
    db: Session = Depends(get_session),
) -> Response:
    """更新配置"""
    # 检查是否存在
    existing = db.execute(
        text("SELECT id FROM plugin.intercept_configs WHERE id = :id"),
        {"id": config_id},
    ).first()

    if not existing:
        raise HTTPException(status_code=404, detail="Config not found")

    # 检查 domain + endpoint 唯一性（排除自身）
    duplicate = db.execute(
        text(
            "SELECT id FROM plugin.intercept_configs WHERE domain = :domain AND endpoint = :endpoint AND id != :id"
        ),
        {"domain": body.domain, "endpoint": body.endpoint, "id": config_id},
    ).first()

    if duplicate:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Config with this domain and endpoint already exists",
        )

    result = db.execute(
        text(
            """
            UPDATE plugin.intercept_configs
            SET domain = :domain, endpoint = :endpoint, mode = :mode,
                capture_headers = :capture_headers, capture_body = :capture_body,
                description = :description, tags = :tags, enabled = :enabled
            WHERE id = :id
            RETURNING *
            """
        ),
        {
            "id": config_id,
            "domain": body.domain,
            "endpoint": body.endpoint,
            "mode": body.mode,
            "capture_headers": body.capture_headers,
            "capture_body": body.capture_body,
            "description": body.description,
            "tags": json.dumps(body.tags),
            "enabled": body.enabled,
        },
    )
    db.commit()

    config_row = result.first()
    if config_row is None:
        raise HTTPException(status_code=500, detail="Config update returned no row")
    config = dict(config_row._mapping)
    if config.get("tags") and isinstance(config["tags"], str):
        try:
            config["tags"] = json.loads(config["tags"])
        except json.JSONDecodeError:
            config["tags"] = []

    log.info(f"Updated intercept config: {config_id}")
    return JSONResponse(content={"config": _serialize_config(config)})


@router.delete("/configs/{config_id}")
def delete_config(
    request: Request,
    config_id: int,
    db: Session = Depends(get_session),
) -> Response:
    """删除配置"""
    require_destructive_guard(request, op_name="intercept_config.delete")
    result = db.execute(
        text("DELETE FROM plugin.intercept_configs WHERE id = :id RETURNING id"),
        {"id": config_id},
    )
    db.commit()

    if not result.first():
        raise HTTPException(status_code=404, detail="Config not found")

    log.info(f"Deleted intercept config: {config_id}")
    return JSONResponse(content={"success": True})


@router.patch("/configs/{config_id}/toggle")
def toggle_config(
    config_id: int,
    body: InterceptConfigToggle,
    db: Session = Depends(get_session),
) -> Response:
    """启停用配置"""
    result = db.execute(
        text(
            """
            UPDATE plugin.intercept_configs
            SET enabled = :enabled
            WHERE id = :id
            RETURNING *
            """
        ),
        {"id": config_id, "enabled": body.enabled},
    )
    db.commit()

    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Config not found")

    config = dict(row._mapping)
    if config.get("tags") and isinstance(config["tags"], str):
        try:
            config["tags"] = json.loads(config["tags"])
        except json.JSONDecodeError:
            config["tags"] = []

    log.info(f"Toggled intercept config {config_id} to enabled={body.enabled}")
    return JSONResponse(content={"config": _serialize_config(config)})


@router.post("/configs/batch")
def batch_configs(
    request: Request,
    body: InterceptConfigBatch,
    db: Session = Depends(get_session),
) -> Response:
    """批量操作"""
    if body.action == "delete":
        require_destructive_guard(request, op_name="intercept_config.batch_delete")
        result = db.execute(
            text(
                "DELETE FROM plugin.intercept_configs WHERE id = ANY(:ids) RETURNING id"
            ),
            {"ids": body.ids},
        )
    else:
        enabled = body.action == "enable"
        result = db.execute(
            text(
                """
                UPDATE plugin.intercept_configs
                SET enabled = :enabled
                WHERE id = ANY(:ids)
                RETURNING id
                """
            ),
            {"ids": body.ids, "enabled": enabled},
        )
    db.commit()

    affected = len(result.fetchall())
    log.info(f"Batch {body.action} intercept configs: {affected} affected")
    return JSONResponse(content={"affected": affected})


@router.post("/configs/import")
def import_configs(
    body: InterceptConfigImport,
    db: Session = Depends(get_session),
) -> Response:
    """批量导入配置"""
    imported = 0
    skipped = 0
    errors = []

    for i, config_in in enumerate(body.configs):
        try:
            # 检查是否已存在
            existing = db.execute(
                text(
                    "SELECT id FROM plugin.intercept_configs WHERE domain = :domain AND endpoint = :endpoint"
                ),
                {"domain": config_in.domain, "endpoint": config_in.endpoint},
            ).first()

            if existing:
                skipped += 1
                continue

            db.execute(
                text(
                    """
                    INSERT INTO plugin.intercept_configs (domain, endpoint, mode, capture_headers, capture_body, description, tags, enabled)
                    VALUES (:domain, :endpoint, :mode, :capture_headers, :capture_body, :description, :tags, :enabled)
                    """
                ),
                {
                    "domain": config_in.domain,
                    "endpoint": config_in.endpoint,
                    "mode": config_in.mode,
                    "capture_headers": config_in.capture_headers,
                    "capture_body": config_in.capture_body,
                    "description": config_in.description,
                    "tags": json.dumps(config_in.tags),
                    "enabled": config_in.enabled,
                },
            )
            imported += 1
        except Exception as e:
            errors.append({"index": i, "error": str(e)})

    db.commit()

    log.info(f"Imported intercept configs: {imported} imported, {skipped} skipped")
    return JSONResponse(
        content={
            "imported": imported,
            "skipped": skipped,
            "errors": errors,
        }
    )


# ─── Config Distribution (readonly) ──────────────────────────────────


@router.get("/config")
def get_config_for_plugin(
    db: Session = Depends(get_session),
) -> Response:
    """配置下发（插件用）"""
    result = db.execute(
        text(
            "SELECT * FROM plugin.intercept_configs WHERE enabled = true ORDER BY id"
        )
    )
    configs = [dict(row._mapping) for row in result]

    # 转换 JSON 字段
    for config in configs:
        if config.get("tags") and isinstance(config["tags"], str):
            try:
                config["tags"] = json.loads(config["tags"])
            except json.JSONDecodeError:
                config["tags"] = []

    # 计算配置版本（基于配置内容的哈希）
    config_hash = hashlib.sha256(
        json.dumps(configs, sort_keys=True, default=str).encode()
    ).hexdigest()
    version = int(config_hash[:8], 16) % 1000000

    return JSONResponse(
        content={
            "version": version,
            "configs": [_serialize_config(c) for c in configs],
        }
    )


# ─── Data Sync (readwrite) ───────────────────────────────────────────


@router.post("/sync")
def sync_intercepted_requests(
    body: InterceptSyncRequest,
    db: Session = Depends(get_session),
) -> Response:
    """数据同步（插件用）"""
    if body.protocol_version not in SUPPORTED_PROTOCOL_VERSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported protocol version: {body.protocol_version}",
        )

    accepted = 0
    inserted = 0
    rejected = 0
    errors = []

    # 插入请求记录
    for i, req in enumerate(body.requests):
        try:
            url_hash = _compute_url_hash(req.url)

            with db.begin_nested():
                insert_result = db.execute(
                    text(
                        """
                        INSERT INTO plugin.intercepted_requests (
                            request_id, trace_id, session_id, method, url, url_hash,
                            endpoint_path, endpoint_host, is_whitelisted, matched_config_id,
                            request_headers, request_body, response_status, response_status_text,
                            response_headers, response_body, duration_ms, error_type, error_message,
                            seller_id, advertiser_id, business_context, pagination, captured_at
                        ) VALUES (
                            :request_id, :trace_id, :session_id, :method, :url, :url_hash,
                            :endpoint_path, :endpoint_host, :is_whitelisted, :matched_config_id,
                            :request_headers, :request_body, :response_status, :response_status_text,
                            :response_headers, :response_body, :duration_ms, :error_type, :error_message,
                            :seller_id, :advertiser_id, :business_context, :pagination, :captured_at
                        )
                        ON CONFLICT (request_id) DO NOTHING
                        RETURNING request_id
                        """
                    ),
                    {
                        "request_id": req.request_id,
                        "trace_id": req.trace_id,
                        "session_id": req.session_id,
                        "method": req.method,
                        "url": req.url,
                        "url_hash": url_hash,
                        "endpoint_path": req.endpoint_path,
                        "endpoint_host": req.endpoint_host,
                        "is_whitelisted": req.is_whitelisted,
                        "matched_config_id": req.matched_config_id,
                        "request_headers": _jsonb_parameter(req.request_headers),
                        "request_body": _jsonb_parameter(req.request_body),
                        "response_status": req.response_status,
                        "response_status_text": req.response_status_text,
                        "response_headers": _jsonb_parameter(req.response_headers),
                        "response_body": _jsonb_parameter(req.response_body),
                        "duration_ms": req.duration_ms,
                        "error_type": req.error_type,
                        "error_message": req.error_message,
                        "seller_id": req.seller_id or _extract_seller_id_from_url(req.url),
                        "advertiser_id": req.advertiser_id,
                        "business_context": _jsonb_parameter(req.business_context),
                        "pagination": _jsonb_parameter(req.pagination),
                        "captured_at": req.captured_at,
                    },
                )
            accepted += 1
            inserted += 1 if insert_result.first() is not None else 0
        except Exception as e:
            rejected += 1
            errors.append({"index": i, "error": str(e)})

    # 会话统计只增加实际新插入的请求，避免重试/重复 request_id 造成膨胀。
    session_data = body.session
    db.execute(
        text(
            """
            INSERT INTO plugin.intercept_sessions (session_id, tab_id, tab_url, started_at, total_requests)
            VALUES (:session_id, :tab_id, :tab_url, :started_at, :total_requests)
            ON CONFLICT (session_id) DO UPDATE SET
                tab_id = EXCLUDED.tab_id,
                tab_url = EXCLUDED.tab_url,
                last_request_at = now(),
                total_requests = plugin.intercept_sessions.total_requests + EXCLUDED.total_requests
            """
        ),
        {
            "session_id": session_data.session_id,
            "tab_id": session_data.tab_id,
            "tab_url": session_data.tab_url,
            "started_at": session_data.started_at,
            "total_requests": inserted,
        },
    )

    # 更新同步游标
    cursor_key = (
        body.scope.seller_id
        or next((req.seller_id for req in body.requests if req.seller_id), "default")
    )
    try:
        cursor_total = db.execute(
            text(
                """
                INSERT INTO plugin.intercept_sync_cursors (cursor_key, last_synced_at, total_synced)
                VALUES (:cursor_key, now(), :total_synced)
                ON CONFLICT (cursor_key) DO UPDATE SET
                    last_synced_at = now(),
                    total_synced = plugin.intercept_sync_cursors.total_synced + EXCLUDED.total_synced
                RETURNING total_synced
                """
            ),
            {"cursor_key": cursor_key, "total_synced": inserted},
        ).scalar_one()
        # 请求、会话和游标必须在同一事务中提交，避免游标永久落后。
        db.commit()
    except Exception:
        db.rollback()
        raise

    log.info(
        f"Synced intercepted requests: {accepted} accepted, {inserted} inserted, {rejected} rejected"
    )

    return JSONResponse(
        content={
            "accepted": accepted,
            "inserted": inserted,
            "rejected": rejected,
            "errors": errors,
            "cursor": {
                "key": cursor_key,
                "totalSynced": cursor_total,
            },
        }
    )


# ─── Data Query (readonly) ───────────────────────────────────────────


def _distribution_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _distribution_payload(
    rows: Sequence[Any], *, key: str, denominator: int | None
) -> list[dict[str, Any]]:
    """Serialize ordered distribution rows with a backend-owned percentage."""
    total = _distribution_int(denominator)
    payload: list[dict[str, Any]] = []
    for raw_label, raw_count in rows:
        count = _distribution_int(raw_count)
        percentage = f"{(count * 100 / total) if total else 0:.1f}"
        payload.append(
            {
                key: raw_label,
                "label": str(raw_label) if raw_label is not None else "未知",
                "count": count,
                "percentage": percentage,
            }
        )
    return payload


_VISIBLE_CAPTURE = (
    "(seller_id IS NULL OR seller_id IN (SELECT s.shop_id FROM commerce.shops s "
    "WHERE s.platform = 'tiktok' AND " + authorized_shop_clause("s") + "))"
)


def _capture_query(sql: str):
    """Apply the same shop visibility to the list, details and aggregate reads."""
    return text(sql.replace("WHERE ", "WHERE " + _VISIBLE_CAPTURE + " AND ", 1))


@router.get("/requests/stats")
def get_requests_stats(
    request: Request,
    days: int = Query(7, ge=1, le=31),
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    db: Session = Depends(get_session),
) -> Response:
    """获取拦截统计"""
    # 默认最近 7 天
    if not from_date:
        from_date = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    if not to_date:
        to_date = datetime.now(UTC).isoformat()

    # 总请求数
    total = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE captured_at >= :from_date AND captured_at <= :to_date"
        ),
        {"from_date": from_date, "to_date": to_date},
    ).scalar()

    # 白名单请求数
    whitelisted = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE is_whitelisted = true AND captured_at >= :from_date AND captured_at <= :to_date"
        ),
        {"from_date": from_date, "to_date": to_date},
    ).scalar()

    # 今日请求数
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    today_count = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE captured_at >= :today"
        ),
        {"today": today},
    ).scalar()

    # 错误请求数
    errors = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE error_type IS NOT NULL AND captured_at >= :from_date AND captured_at <= :to_date"
        ),
        {"from_date": from_date, "to_date": to_date},
    ).scalar()

    # 按域名分布
    by_host = db.execute(
        _capture_query(
            """
            SELECT endpoint_host, COUNT(*) as count
            FROM plugin.intercepted_requests
            WHERE captured_at >= :from_date AND captured_at <= :to_date
            GROUP BY endpoint_host
            ORDER BY count DESC
            LIMIT 10
            """
        ),
        {"from_date": from_date, "to_date": to_date},
    ).fetchall()

    # 按方法分布
    by_method = db.execute(
        _capture_query(
            """
            SELECT method, COUNT(*) as count
            FROM plugin.intercepted_requests
            WHERE captured_at >= :from_date AND captured_at <= :to_date
            GROUP BY method
            ORDER BY count DESC
            """
        ),
        {"from_date": from_date, "to_date": to_date},
    ).fetchall()

    # 按状态码分布
    by_status = db.execute(
        _capture_query(
            """
            SELECT response_status, COUNT(*) as count
            FROM plugin.intercepted_requests
            WHERE captured_at >= :from_date AND captured_at <= :to_date
            GROUP BY response_status
            ORDER BY count DESC
            LIMIT 10
            """
        ),
        {"from_date": from_date, "to_date": to_date},
    ).fetchall()

    daily = db.execute(
        _capture_query(
            """
            SELECT DATE(captured_at AT TIME ZONE 'UTC') AS day, COUNT(*) AS count
            FROM plugin.intercepted_requests
            WHERE captured_at >= :from_date AND captured_at <= :to_date
            GROUP BY day
            ORDER BY day
            """
        ),
        {"from_date": from_date, "to_date": to_date},
    ).fetchall()

    host_distribution = _distribution_payload(
        list(by_host), key="host", denominator=total
    )
    method_distribution = _distribution_payload(
        list(by_method), key="method", denominator=total
    )
    status_distribution = _distribution_payload(
        list(by_status), key="status", denominator=total
    )
    return JSONResponse(
        content={
            "total": total,
            "total_requests": total,
            "whitelisted": whitelisted,
            "whitelisted_requests": whitelisted,
            "today": today_count,
            "today_requests": today_count,
            "errors": errors,
            "error_requests": errors,
            "by_host": host_distribution,
            "byHost": host_distribution,
            "by_method": method_distribution,
            "byMethod": method_distribution,
            "by_status": status_distribution,
            "byStatus": status_distribution,
            "daily": [{"date": str(row[0]), "count": row[1]} for row in daily],
        }
    )


# List metadata only — never pull request/response headers/body or other
# large JSON columns. Detail (get_request) still reads the full row from PG.
_LIST_REQUEST_METADATA_COLUMNS = (
    "id",
    "request_id",
    "trace_id",
    "session_id",
    "method",
    "url",
    "url_hash",
    "endpoint_path",
    "endpoint_host",
    "is_whitelisted",
    "matched_config_id",
    "response_status",
    "response_status_text",
    "duration_ms",
    "error_type",
    "error_message",
    "seller_id",
    "advertiser_id",
    "captured_at",
    "received_at",
)
_LIST_REQUEST_BODY_FIELDS = (
    "request_headers",
    "request_body",
    "response_headers",
    "response_body",
    "business_context",
    "pagination",
)


@router.get("/requests")
def list_requests(
    request: Request,
    seller_id: str | None = None,
    endpoint_host: str | None = None,
    endpoint_path: str | None = None,
    is_whitelisted: bool | None = None,
    method: str | None = None,
    status_code: int | None = Query(None, alias="status"),
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_session),
) -> Response:
    """查询拦截记录（列表只读元数据，不拉取 headers/body 等大 JSON）。"""
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    filters = ""

    if seller_id:
        filters += " AND seller_id = :seller_id"
        params["seller_id"] = seller_id

    if endpoint_host:
        filters += " AND endpoint_host = :endpoint_host"
        params["endpoint_host"] = endpoint_host

    if endpoint_path:
        filters += " AND endpoint_path LIKE :endpoint_path"
        params["endpoint_path"] = f"%{endpoint_path}%"

    if is_whitelisted is not None:
        filters += " AND is_whitelisted = :is_whitelisted"
        params["is_whitelisted"] = is_whitelisted

    if method:
        filters += " AND method = :method"
        params["method"] = method

    if status_code is not None:
        filters += " AND response_status = :status_code"
        params["status_code"] = status_code

    if from_date:
        filters += " AND captured_at >= :from_date"
        params["from_date"] = from_date

    if to_date:
        filters += " AND captured_at <= :to_date"
        params["to_date"] = to_date

    select_list = ", ".join(_LIST_REQUEST_METADATA_COLUMNS)
    query = (
        f"SELECT {select_list} FROM plugin.intercepted_requests WHERE 1=1"
        f"{filters} ORDER BY captured_at DESC LIMIT :limit OFFSET :offset"
    )
    count_query = (
        "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE 1=1" + filters
    )

    result = db.execute(_capture_query(query), params)
    requests = [dict(row._mapping) for row in result]
    total = db.execute(_capture_query(count_query), params).scalar()

    # Response model still exposes these fields; list returns null and
    # does not fetch them from PG.
    for req in requests:
        for field in _LIST_REQUEST_BODY_FIELDS:
            req[field] = None

    return JSONResponse(
        content={
            "requests": [_serialize_config(r) for r in requests],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


@router.get("/requests/{request_id}")
def get_request(
    request_id: str,
    db: Session = Depends(get_session),
) -> Response:
    """查询单条记录"""
    result = db.execute(
        _capture_query("SELECT * FROM plugin.intercepted_requests WHERE request_id = :request_id"),
        {"request_id": request_id},
    )
    row = result.first()

    if not row:
        raise HTTPException(status_code=404, detail="Request not found")

    req = dict(row._mapping)

    # 转换 JSON 字段
    for field in ["request_headers", "request_body", "response_headers", "response_body", "business_context", "pagination"]:
        if req.get(field) and isinstance(req[field], str):
            try:
                req[field] = json.loads(req[field])
            except json.JSONDecodeError:
                pass

    return JSONResponse(content={"request": _serialize_config(req)})
