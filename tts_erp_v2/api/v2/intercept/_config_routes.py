"""拦截配置管理路由：列表、导出、详情、创建、更新、删除、启停、批量与导入。"""


from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session, require_destructive_guard

from ._base import log, router
from ._helpers import _serialize_config
from ._schemas import (
    InterceptConfigBatch,
    InterceptConfigImport,
    InterceptConfigIn,
    InterceptConfigToggle,
)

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
