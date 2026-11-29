"""Bounded XLSX/JSON upload and atomic purchase-price history import."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from tts_erp_v2.api.deps import SessionDep, require_cookie_csrf, require_role_at_least
from tts_erp_v2.reporting.purchase_price_import import (
    MAX_FILE_BYTES,
    CostImportError,
    ParsedCosts,
    parse_cost_file,
    parse_cost_payload,
    preview_cost_import,
)
from tts_erp_v2.reporting.purchase_price_lock import lock_purchase_price_spus
from tts_erp_v2.reporting.purchase_prices import (
    PurchasePriceEntry,
    append_purchase_prices,
)

router = APIRouter(prefix="/import")
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
JSON_MIME = "application/json"
UPLOAD_SCHEMA = {"requestBody": {"required": True, "content": {
    XLSX_MIME: {"schema": {"type": "string", "format": "binary"}},
    JSON_MIME: {"schema": {"type": "object"}},
}}}
# One import at a time keeps worst-case parsing memory from multiplying.
import_lock = asyncio.Lock()


def upload_content_type(request: Request) -> str:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type not in (XLSX_MIME, JSON_MIME):
        raise HTTPException(415, "仅支持 .xlsx 文件或 JSON 导入数据")
    return content_type


async def read_upload(request: Request) -> bytes:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_FILE_BYTES:
            raise HTTPException(413, "文件不能超过 8 MB")
        content.extend(chunk)
    return bytes(content)


def parse_upload(content: bytes, content_type: str) -> ParsedCosts:
    if content_type == JSON_MIME:
        try:
            payload = json.loads(content)
        except (UnicodeDecodeError, ValueError) as exc:
            raise CostImportError("导入数据不是有效的 JSON") from exc
        return parse_cost_payload(payload)
    return parse_cost_file(content)


def process_import(
    session: Session, content: bytes, created_by: str, fingerprint: str | None = None,
    *, write: bool = False, content_type: str = XLSX_MIME,
) -> dict[str, Any]:
    """All synchronous parsing/database work runs off the event loop."""
    try:
        parsed = parse_upload(content, content_type)
        preview = preview_cost_import(session, content, parsed)
        if not write and fingerprint is None:
            return preview
        # Match and current costs are re-read after taking all shared writer locks.
        locked = {item["spuPk"] for item in preview["items"]}
        lock_purchase_price_spus(session, spu_pks=[int(pk) for pk in locked])
        preview = preview_cost_import(session, content, parsed)
        if any(item["spuPk"] not in locked for item in preview["items"]):
            raise HTTPException(409, "商品匹配已变化，请重新上传文件")
        if fingerprint is not None and preview["fingerprint"] != fingerprint:
            raise HTTPException(409, "文件、商品匹配或当前采购价已变化，请重新预览后确认")
        if fingerprint is not None and not preview["items"]:
            raise HTTPException(422, "没有可以导入的商品")
        append_purchase_prices(session, prices=[PurchasePriceEntry(
            spu_pk=int(item["spuPk"]), unit_cost=Decimal(item["unitCost"]), currency="CNY",
            note=f"订单包裹文件导入；{item['sampleCount']} 条非空采购金额的算术平均值",
        ) for item in preview["items"]], created_by=created_by)
        session.commit()
        return {"importedCount": preview["readyCount"], "importRows": preview["importRows"],
                "totalRows": preview["totalRows"], "blankCostRows": preview["blankCostRows"],
                "skippedRows": preview["skippedRows"], "issues": preview["issues"]}
    except CostImportError as exc:
        raise HTTPException(422, str(exc)) from exc


async def run_single_import(
    session: Session, content: bytes, created_by: str, fingerprint: str | None,
    *, write: bool, content_type: str,
) -> dict[str, Any]:
    if import_lock.locked():
        raise HTTPException(429, "有导入正在进行，请稍后重试")
    async with import_lock:
        return await run_in_threadpool(
            process_import, session, content, created_by, fingerprint,
            write=write, content_type=content_type,
        )


@router.post("", status_code=201, openapi_extra=UPLOAD_SCHEMA)
async def import_prices(request: Request, session: SessionDep) -> dict[str, Any]:
    content_type = upload_content_type(request)
    content = await read_upload(request)
    created_by = f"api_key:{request.scope.get('api_key_role') or 'unknown'}"
    return await run_single_import(session, content, created_by, None, write=True, content_type=content_type)


@router.post("/preview", deprecated=True, openapi_extra=UPLOAD_SCHEMA)
async def preview_import(request: Request, session: SessionDep) -> dict[str, Any]:
    content_type = upload_content_type(request)
    content = await read_upload(request)
    return await run_single_import(session, content, "", None, write=False, content_type=content_type)


@router.post("/confirm", status_code=201, deprecated=True, openapi_extra=UPLOAD_SCHEMA)
async def confirm_import(
    request: Request,
    session: SessionDep,
    fingerprint: Annotated[str, Query(min_length=64, max_length=64, pattern="^[a-f0-9]{64}$")],
) -> dict[str, Any]:
    content_type = upload_content_type(request)
    content = await read_upload(request)
    created_by = f"api_key:{request.scope.get('api_key_role') or 'unknown'}"
    return await run_single_import(session, content, created_by, fingerprint, write=True, content_type=content_type)
