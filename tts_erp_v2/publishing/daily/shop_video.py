"""Read-only TikTok Shop analytics. A title match is never publication proof."""
from __future__ import annotations

import re
from datetime import date, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.models.publishing_daily import DailyInventoryItem, DailyVideoTask
from tts_erp_v2.proxy.errors import AuthenticationError, ProxyError
from tts_erp_v2.proxy.tts_shop import products_api

from .allocation import username_key
from .domain import DailyError, identifier
from .inventory_read import bucket, check_shop

SCOPE = "data.shop_analytics.public.read"
PATH = "/analytics/202605/shop_videos/performance"


def scope_status(db: Session, shop: int) -> str:
    # Select only scope metadata. No token decryption for a missing or unknown grant.
    row = db.execute(text(
        "SELECT c.granted_scopes, c.expires_at <= now() FROM commerce.shops s "
        "JOIN integration.credentials c ON c.id = s.credential_id "
        "WHERE s.id = :shop AND s.platform = 'tiktok' AND " + authorized_shop_clause("s")
    ), {"shop": shop}).first()
    if not row:
        return "not_authorized"
    scopes, expired = row
    if not isinstance(scopes, list):
        return "unknown_scope"
    if SCOPE not in scopes:
        return "missing_scope"
    return "expired" if expired else "granted"


def scan(client, token: str, cipher: str, day: date, account: str, marker: str) -> dict:
    if not re.fullmatch("#tkd[0-9a-f]{32}", marker):
        return {"state": "invalid_marker"}
    query = {"shop_cipher": cipher, "start_date_ge": (day - timedelta(days=1)).isoformat(),
             "end_date_lt": (day + timedelta(days=1)).isoformat(), "account_type": "ALL",
             "sort_field": "post_time", "sort_order": "DESC", "page_size": "100"}
    seen = set()
    candidate = None
    count = 0
    for _ in range(10):
        response = client.get(path=PATH, access_token=token, extra_params=dict(query))
        data = products_api._check_envelope(response.payload)
        videos = data.get("videos")
        if not isinstance(videos, list):
            return {"state": "incomplete"}
        count += len(videos)
        for video in videos:
            if not isinstance(video, dict):
                return {"state": "incomplete"}
            title = video.get("title")
            if not isinstance(title, str) or marker not in title:
                continue
            try:
                if username_key(video.get("username")) != username_key(account):
                    continue
            except ValueError:
                return {"state": "incomplete"}
            if candidate or title.count(marker) != 1 or re.findall(r"(?<!\w)#tkd[0-9a-f]{32}(?!\w)", title) != [marker]:
                return {"state": "ambiguous"}
            candidate = video.get("id")
            if not isinstance(candidate, str) or not re.fullmatch("[1-9][0-9]{0,19}", candidate):
                return {"state": "incomplete"}
        cursor = data.get("next_page_token")
        if cursor in (None, ""):
            if data.get("total_count", count) != count:
                return {"state": "incomplete"}
            return {"state": "candidate", "candidateId": candidate} if candidate else {"state": "not_found"}
        if not isinstance(cursor, str) or cursor in seen or not videos:
            return {"state": "incomplete"}
        seen.add(cursor)
        query["page_token"] = cursor
    return {"state": "incomplete"}


def lookup(db: Session, actor: str, batch_id: str, shop: int, key: str) -> dict:
    batch = check_shop(db, actor, batch_id, shop)
    task = db.scalar(select(DailyVideoTask).join(DailyInventoryItem, DailyInventoryItem.task_id == DailyVideoTask.id)
                     .where(DailyInventoryItem.id == identifier(key), DailyInventoryItem.batch_id == batch.id,
                            DailyInventoryItem.shop_pk == shop, DailyVideoTask.batch_id == batch.id,
                            DailyVideoTask.shop_pk == shop))
    if not task or bucket(task) != "pendingVerification":
        raise DailyError("PENDING_VIDEO_NOT_FOUND", 404)
    state = scope_status(db, shop)
    if state != "granted":
        return {"state": state}
    try:
        external = products_api._resolve_shop_id(db, shop)
        credential = products_api._load_tiktok_credentials(db, external)
        if SCOPE not in (credential.granted_scopes or []):
            return {"state": "missing_scope"}
        return scan(products_api._build_default_client(db, external), credential.access_token,
                    credential.shop_cipher, batch.business_date, task.snapshot["expectedAccount"],
                    task.snapshot.get("publicationMarker") or "")
    except products_api.UpstreamBusinessError as exc:
        return {"state": "missing_scope" if exc.code == 105005 else "unavailable"}
    except AuthenticationError:
        return {"state": "auth_rejected"}
    except ProxyError:
        return {"state": "unavailable"}
