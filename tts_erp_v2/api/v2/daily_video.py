"""Daily task commands. Phone/browser effects remain in scoped pull executors."""
from __future__ import annotations

from logging import getLogger
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from tts_erp_v2.api.deps import SessionDep, require_cookie_csrf, require_role_at_least
from tts_erp_v2.db.models.publishing_daily import DailyCommand, DailyExecutorGrant
from tts_erp_v2.publishing.daily import (
    device_control,
    inventory_service,
    read_model,
    service,
)
from tts_erp_v2.publishing.daily.domain import OPERATIONS, DailyError, canonical_hash
from tts_erp_v2.publishing.daily.repository import (
    add_event,
    device_binding_map,
    lock_event_stream,
)

logger = getLogger(__name__)


class PrivateInputRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe(request: Request):
            # Never reflect session tokens, manifest contents or webhook material.
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": {"code": "INVALID_REQUEST"}})
            except DailyError as error:
                return JSONResponse(status_code=error.http_status, content={"detail": {"code": error.code}})
            except HTTPException:
                # Role/CSRF rejections keep their own status and body.
                raise
            except Exception as error:
                logger.exception("daily-video command failed")
                return JSONResponse(status_code=500, content={
                    "detail": {"code": "INTERNAL_ERROR", "kind": type(error).__name__}})
        return safe


def gate(request: Request) -> None:
    require_role_at_least(request, "readonly" if request.method == "GET" else "readwrite")
    if request.method != "GET":
        require_cookie_csrf(request)


router = APIRouter(prefix="/v2/daily-video", tags=["daily-video"],
                   dependencies=[Depends(gate)], route_class=PrivateInputRoute)
Payload = Annotated[dict, Body()]


def actor(request: Request) -> str:
    if request.scope.get("user_id"):
        return "user:" + str(request.scope["user_id"])
    key_hash = request.scope.get("api_key_hash")
    if not key_hash:
        raise HTTPException(403, {"code": "IDENTIFIED_PRINCIPAL_REQUIRED"})
    return "key:" + str(key_hash)


def _touched_batches(result: dict) -> list[str]:
    ids = []
    if isinstance(result, dict):
        batch = result.get("batch")
        if isinstance(batch, dict) and batch.get("batchId"):
            ids.append(batch["batchId"])
    return ids


def call(session, request, operation: str, params: dict, *, write: bool = False):
    # Every command takes its locks in one total order - batch advisory lock,
    # then action row, then resource rows sorted by key - so the known cycles
    # cannot form. The retry below is a last-resort guard only.
    for attempt in range(2):
        try:
            module = inventory_service if operation in {"commit_plan", "open_probe", "day_context", "begin_day", "scan_start", "scan_failed", "inventory"} else service
            result = getattr(module, operation)(session, actor(request), params)
            if write:
                session.commit()
                # Audit events are queued inside the business transaction and
                # copied into the ordered stream immediately afterwards.
                try:
                    service.drain_events(session)
                    session.commit()
                except Exception:
                    session.rollback()
                    logger.exception("daily event drain failed")
            return result
        except DailyError as error:
            session.rollback()
            raise HTTPException(error.http_status, {"code": error.code}) from None
        except OperationalError as error:
            session.rollback()
            if attempt == 0 and getattr(error.orig, "sqlstate", None) == "40P01":
                continue
            raise


def expected_version(body):
    if type(body.get("expectedVersion")) is not int or body["expectedVersion"] < 1:
        raise HTTPException(422, {"code": "EXPECTED_VERSION_REQUIRED"})


@router.get("/me")
def identity(request: Request):
    return {"actor": actor(request), "protocolVersion": "1"}


@router.post("/batches")
def create_batch(body: Payload, request: Request, session: SessionDep):
    """Ensure the day's root batch; publishing hosts register videos as they go."""
    return call(session, request, "create_batch", body, write=True)


@router.get("/batches")
def batches(request: Request, session: SessionDep, status: str | None = None,
            cursor: str | None = None, limit: int = Query(50, ge=1, le=100)):
    return read_model.batches(session, actor(request), status=status, cursor=cursor, limit=limit)


@router.get("/batches/{batch_id}")
def batch(batch_id: str, request: Request, session: SessionDep):
    return read_model.batch(session, actor(request), batch_id)


@router.get("/batches/{batch_id}/videos")
def videos(batch_id: str, request: Request, session: SessionDep,
           cursor: str | None = None, limit: int = Query(50, ge=1, le=100)):
    return read_model.videos(session, actor(request), batch_id, cursor=cursor, limit=limit)


@router.post("/batches/{batch_id}/pause")
def pause(batch_id: str, body: Payload, request: Request, session: SessionDep):
    expected_version(body)
    call(session, request, "pause_batch", {**body, "batchId": batch_id}, write=True)
    return read_model.batch(session, actor(request), batch_id)


@router.post("/batches/{batch_id}/resume")
def resume(batch_id: str, body: Payload, request: Request, session: SessionDep):
    expected_version(body)
    call(session, request, "resume_batch", {**body, "batchId": batch_id}, write=True)
    return read_model.batch(session, actor(request), batch_id)


@router.post("/batches/{batch_id}/void")
def void(batch_id: str, body: Payload, request: Request, session: SessionDep):
    expected_version(body)
    call(session, request, "void_batch", {**body, "batchId": batch_id}, write=True)
    return read_model.batch(session, actor(request), batch_id)


@router.get("/holds")
def holds(request: Request, session: SessionDep, status: str | None = None,
          cursor: str | None = None, limit: int = Query(50, ge=1, le=100)):
    return read_model.holds(session, actor(request), status=status, cursor=cursor, limit=limit)


@router.get("/holds/{incident_id}")
def hold(incident_id: str, request: Request, session: SessionDep):
    return read_model.hold(session, actor(request), incident_id)


@router.post("/holds/{incident_id}/ack")
def ack(incident_id: str, body: Payload, request: Request, session: SessionDep):
    expected_version(body)
    call(session, request, "acknowledge_incident", {**body, "incidentId": incident_id}, write=True)
    return read_model.hold(session, actor(request), incident_id)


@router.post("/holds/{incident_id}/request-recheck")
def recheck(incident_id: str, body: Payload, request: Request, session: SessionDep):
    expected_version(body)
    call(session, request, "request_recheck", {**body, "incidentId": incident_id}, write=True)
    return read_model.hold(session, actor(request), incident_id)


@router.get("/resources")
def resources(request: Request, session: SessionDep):
    return read_model.resources(session, actor(request))


@router.get("/controls")
def controls(request: Request, session: SessionDep):
    require_role_at_least(request, "readwrite")
    return read_model.controls(session)


@router.post("/controls/pause")
def pause_scope(body: Payload, request: Request, session: SessionDep):
    require_role_at_least(request, "readwrite")
    return call(session, request, "pause_scope", body, write=True)


@router.post("/controls/resume")
def resume_scope(body: Payload, request: Request, session: SessionDep):
    require_role_at_least(request, "readwrite")
    expected_version(body)
    return call(session, request, "resume_scope", body, write=True)


@router.get("/events")
def events(request: Request, session: SessionDep, cursor: str | None = None,
           batchId: str | None = None, limit: int = Query(50, ge=1, le=100)):
    return call(session, request, "read_events", {"cursor": cursor, "batchId": batchId, "limit": limit})


@router.get("/executor/day-context")
def day_context(request: Request, session: SessionDep):
    return call(session, request, "day_context", {})


@router.post("/executor/days/begin")
def begin_day(body: Payload, request: Request, session: SessionDep):
    return call(session, request, "begin_day", body, write=True)


@router.post("/executor/sessions")
def register(body: Payload, request: Request, session: SessionDep):
    return call(session, request, "register_execution_session", body, write=True)


@router.post("/executor/claim")
def claim(body: Payload, request: Request, session: SessionDep):
    return call(session, request, "claim_work", body, write=True)


@router.get("/executor/actions/{action_id}")
def action(action_id: str, executionSessionId: str, request: Request, session: SessionDep):
    return call(session, request, "get_action", {"actionId": action_id,
        "executionSessionId": executionSessionId,
        "sessionToken": request.headers.get("x-daily-session-token")})


@router.post("/executor/actions/{action_id}/heartbeat")
def heartbeat(action_id: str, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "heartbeat", {**body, "actionId": action_id}, write=True)


@router.post("/executor/actions/{action_id}/authorize-step")
def authorize(action_id: str, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "authorize_step", {**body, "actionId": action_id}, write=True)


@router.post("/executor/actions/{action_id}/events")
def append_events(action_id: str, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "append_events", {**body, "actionId": action_id}, write=True)


@router.post("/executor/actions/{action_id}/finish")
def finish(action_id: str, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "finish_action", {**body, "actionId": action_id}, write=True)


@router.post("/executor/actions/{action_id}/publication")
def start_publication(action_id: str, body: Payload, request: Request, session: SessionDep):
    """Declare one video before upload; returns a leased publish_one action or a skip reason."""
    return call(session, request, "start_publication", {**body, "actionId": action_id}, write=True)


@router.post("/actions/{action_id}/reconcile")
def reconcile(action_id: str, body: Payload, request: Request, session: SessionDep):
    require_role_at_least(request, "readwrite")
    return call(session, request, "reconcile_action", {**body, "actionId": action_id}, write=True)


@router.get("/device-bindings")
def device_bindings(request: Request, session: SessionDep, shopPk: int | None = None):
    return call(session, request, "list_device_bindings", {"shopPk": shopPk})


@router.put("/device-bindings/{serial}")
def device_binding(serial: str, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "upsert_device_binding", {**body, "deviceSerial": serial}, write=True)


@router.post("/device-bindings/batch-delete")
def device_bindings_delete(body: Payload, request: Request, session: SessionDep):
    """Soft-delete bindings; rows stay for audit while the machine slot is freed."""
    return call(session, request, "delete_device_bindings", body, write=True)


@router.post("/device-presence")
def device_presence(body: Payload, request: Request, session: SessionDep):
    """Host bridge reports the current ADB device list."""
    return call(session, request, "report_device_presence", body, write=True)


@router.post("/device-control/session")
def device_control_session(body: Payload, request: Request, session: SessionDep):
    """Acquire a TTL-bound control lease and mint a host-side bridge token."""
    result = call(session, request, "device_control_session", body, write=True)
    kick = result.pop("_kick", None)
    if kick:
        # Best effort after commit; heartbeat also invalidates the old session.
        device_control.kick_previous_sessions(kick["serial"], kick["exceptSid"])
    return result


@router.post("/device-control/session/{session_id}/heartbeat")
def device_control_heartbeat(session_id: str, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "device_control_heartbeat",
                {**body, "sessionId": session_id}, write=True)


@router.post("/device-control/session/{session_id}/release")
def device_control_release(session_id: str, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "device_control_release",
                {**body, "sessionId": session_id}, write=True)


@router.post("/device-control/session/{session_id}/token")
def device_control_refresh_token(session_id: str, body: Payload, request: Request, session: SessionDep):
    """Re-issue the bridge token for a still-current control session."""
    return call(session, request, "device_control_refresh_token",
                {**body, "sessionId": session_id}, write=True)


@router.post("/executor-grants")
def grant(body: Payload, request: Request, session: SessionDep):
    require_role_at_least(request, "readwrite")
    principal = actor(request)
    target = body.get("actor", "")
    request_id = body.get("requestId", "")
    resources, operations, shops = body.get("resources"), body.get("operations"), body.get("shopPks")
    if (not isinstance(target, str) or not target.startswith(("user:", "key:")) or len(target) > 128
        or not isinstance(request_id, str) or not 1 <= len(request_id) <= 128
        or not isinstance(resources, list) or not all(isinstance(x, str) and 1 < len(x) <= 200 for x in resources)
        or not isinstance(operations, list) or not all(isinstance(x, str) for x in operations) or not set(operations) <= OPERATIONS | {"coordinate_daily"}
        or not isinstance(shops, list) or not all(type(x) is int and x > 0 for x in shops)
        or type(body.get("enabled", True)) is not bool or type(body.get("expectedVersion")) is not int):
        raise HTTPException(422, {"code": "INVALID_GRANT"})
    if "coordinate_daily" in operations or any(r.startswith("daily-shop:") for r in resources):
        require_role_at_least(request, "admin")
        if principal == target or any(r.startswith("daily-shop:") and r not in {f"daily-shop:{pk}" for pk in shops} for r in resources):
            raise HTTPException(403, {"code": "INVALID_COORDINATOR_SCOPE"})
    digest = canonical_hash(body)
    lock_event_stream(session)
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {"key": "daily-grant:" + target})
    replay = session.scalar(select(DailyCommand).where(DailyCommand.actor == principal,
        DailyCommand.operation == "executor_grant", DailyCommand.request_id == request_id))
    if replay:
        if replay.payload_hash != digest:
            raise HTTPException(409, {"code": "REQUEST_ID_REUSED"})
        return replay.response
    bindings = device_binding_map(session)
    for item in resources:
        if item.startswith("device:"):
            bound = bindings.get(item.removeprefix("device:"))
            if bound is None or bound[0] not in shops:
                raise HTTPException(422, {"code": "GRANT_SCOPE_INCONSISTENT"})
    row = session.get(DailyExecutorGrant, target)
    if body["expectedVersion"] != (row.version if row else 0):
        raise HTTPException(409, {"code": "VERSION_CONFLICT"})
    if row is None:
        row = DailyExecutorGrant(actor=target, version=0)
        session.add(row)
    row.resources, row.operations, row.shop_pks = sorted(set(resources)), sorted(set(operations)), sorted(set(shops))
    row.enabled = body.get("enabled", True)
    row.version += 1
    result = {"actor": target, "resources": row.resources, "operations": row.operations,
              "shopPks": row.shop_pks, "enabled": row.enabled, "rowVersion": row.version}
    session.add(DailyCommand(actor=principal, operation="executor_grant", request_id=request_id,
                             payload_hash=digest, response=result))
    add_event(session, actor=principal, kind="executor.grant_changed",
              payload={"actor": target, "version": row.version, "enabled": row.enabled})
    session.commit()
    return result


@router.get("/executor-grants")
def grants(request: Request, session: SessionDep):
    require_role_at_least(request, "readwrite")
    return {"items": [{"actor": row.actor, "resources": row.resources, "operations": row.operations,
                       "shopPks": row.shop_pks, "enabled": row.enabled, "rowVersion": row.version}
                      for row in session.scalars(select(DailyExecutorGrant).order_by(DailyExecutorGrant.actor))]}


@router.post("/executor/days/{batch_id}/shops/{shop_pk}/scan-start")
def scan_start(batch_id: str, shop_pk: int, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "scan_start", {**body, "batchId": batch_id, "shopPk": shop_pk}, write=True)


@router.post("/executor/days/{batch_id}/shops/{shop_pk}/scan-failed")
def scan_failed(batch_id: str, shop_pk: int, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "scan_failed", {**body, "batchId": batch_id, "shopPk": shop_pk}, write=True)


@router.post("/executor/days/{batch_id}/shops/{shop_pk}/inventory")
def inventory(batch_id: str, shop_pk: int, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "inventory", {**body, "batchId": batch_id, "shopPk": shop_pk}, write=True)


@router.post("/executor/days/{batch_id}/shops/{shop_pk}/probes")
def open_probe(batch_id: str, shop_pk: int, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "open_probe", {**body, "batchId": batch_id, "shopPk": shop_pk}, write=True)


@router.post("/executor/days/{batch_id}/shops/{shop_pk}/commit-plan")
def commit_plan(batch_id: str, shop_pk: int, body: Payload, request: Request, session: SessionDep):
    return call(session, request, "commit_plan", {**body, "batchId": batch_id, "shopPk": shop_pk}, write=True)


def _inventory_response(request: Request, data: dict):
    from fastapi import Response

    stable = {k: v for k, v in data.items() if k not in {"updatedAt", "asOf"}}
    tag = '"' + canonical_hash([actor(request), request.url.path, str(request.query_params), stable]) + '"'
    headers = {"ETag": tag, "Cache-Control": "private, no-cache"}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    return JSONResponse(data, headers=headers)


@router.get("/days")
def inventory_days(request: Request, session: SessionDep, businessDate: str | None = None,
                   shopPk: int | None = None, exceptions: bool = False, incomplete: bool = False):
    from tts_erp_v2.publishing.daily.inventory_read import overview
    return _inventory_response(request, overview(session, actor(request), businessDate, shopPk, exceptions, incomplete))


@router.get("/days/{batch_id}/shops/{shop_pk}")
def inventory_shop(batch_id: str, shop_pk: int, request: Request, session: SessionDep, deviceSerial: str | None = None):
    from tts_erp_v2.publishing.daily.inventory_read import check_shop, overview
    from tts_erp_v2.publishing.daily.shop_video import scope_status

    batch = check_shop(session, actor(request), batch_id, shop_pk)

    data = overview(session, actor(request), batch.business_date.isoformat(), shop_pk)["shops"][0]
    data["shopAnalytics"] = scope_status(session, shop_pk)
    if deviceSerial:
        data["deviceRuns"] = [d for d in data["deviceRuns"] if d["deviceSerial"] == deviceSerial]
    return _inventory_response(request, data)


@router.get("/days/{batch_id}/shops/{shop_pk}/items")
def inventory_items(batch_id: str, shop_pk: int, request: Request, session: SessionDep,
                    deviceSerial: str | None = None, accountSlot: int | None = None, productId: str | None = None,
                    bucket: str | None = None, cursor: str | None = None, limit: int = 50):
    from tts_erp_v2.publishing.daily.inventory_read import items
    return _inventory_response(request, items(session, actor(request), batch_id, shop_pk, serial=deviceSerial,
                               slot=accountSlot, product=productId, category=bucket, cursor=cursor, limit=limit))


@router.get("/days/{batch_id}/shops/{shop_pk}/items/{publication_key}/shop-video")
def shop_video_candidate(batch_id: str, shop_pk: int, publication_key: str, request: Request, session: SessionDep):
    """Explicit read of a pending video's Shop Analytics candidate. Never confirms or publishes."""
    from tts_erp_v2.publishing.daily.shop_video import lookup

    require_role_at_least(request, "readwrite")
    result = lookup(session, actor(request), batch_id, shop_pk, publication_key)
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
