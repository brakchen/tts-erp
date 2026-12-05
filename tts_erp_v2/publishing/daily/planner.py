"""Validate and freeze caller-scanned manifests without touching local files."""

from __future__ import annotations

import re
from datetime import date
from pathlib import PurePosixPath, PureWindowsPath
from uuid import UUID

from tts_erp_v2.publishing.daily.domain import DailyError, canonical_hash, require_text


def normalize_manifest(params: dict, bindings: dict[str, tuple[int, bool]] | None = None) -> dict:
    """Validate a caller-submitted manifest.

    ``bindings`` is the authoritative serial -> (shop_pk, enabled) map loaded by
    the service layer; when given, every account's deviceSerial must be bound,
    enabled, and owned by the plan's shopPk (DEVICE_NOT_BOUND_TO_SHOP).
    """
    try:
        business_date = date.fromisoformat(params["businessDate"])
    except (KeyError, TypeError, ValueError) as exc:
        raise DailyError("INVALID_BUSINESS_DATE", 422) from exc
    if params.get("timezone", "Asia/Shanghai") != "Asia/Shanghai":
        raise DailyError("UNSUPPORTED_SCHEDULE_TIMEZONE", 422)
    plans = params.get("storePlans")
    if not isinstance(plans, list) or not plans or len(plans) > 100:
        raise DailyError("STORE_PLANS_REQUIRED", 422)
    normalized = []
    shops: set[int] = set()
    for raw in plans:
        if not isinstance(raw, dict):
            raise DailyError("INVALID_STORE_PLAN", 422)
        shop = raw.get("shopPk")
        if isinstance(shop, bool) or not isinstance(shop, int) or shop <= 0 or shop in shops:
            raise DailyError("INVALID_OR_DUPLICATE_SHOP", 422)
        shops.add(shop)
        accounts = raw.get("accountsSnapshot")
        if not isinstance(accounts, list) or not accounts:
            raise DailyError("ACCOUNTS_SNAPSHOT_REQUIRED", 422)
        by_account: dict[str, dict] = {}
        for account in accounts:
            if not isinstance(account, dict):
                raise DailyError("INVALID_ACCOUNT", 422)
            aid = require_text(account, "accountId")
            serial = require_text(account, "deviceSerial")
            if aid in by_account:
                raise DailyError("DUPLICATE_ACCOUNT_IDENTITY", 422)
            by_account[aid] = {"accountId": aid, "deviceSerial": serial, "accountName": account.get("accountName", aid)}
            if account.get("platformAccountId"):
                by_account[aid]["platformAccountId"] = require_text(account, "platformAccountId")
        if bindings is not None:
            for account in by_account.values():
                bound = bindings.get(account["deviceSerial"])
                if bound is None or not bound[1] or bound[0] != shop:
                    raise DailyError("DEVICE_NOT_BOUND_TO_SHOP", 422)
        raw_videos = raw.get("videos")
        if not isinstance(raw_videos, list) or not raw_videos or len(raw_videos) > 10000:
            raise DailyError("VIDEOS_REQUIRED_NOT_UNKNOWN_ZERO", 422)
        videos = []
        keys: set[str] = set()
        sources: set[tuple[str, str]] = set()
        media: set[tuple[str, str, str, int]] = set()
        product_accounts: dict[str, str] = {}
        for video in raw_videos:
            if not isinstance(video, dict):
                raise DailyError("INVALID_VIDEO", 422)
            out = {key: require_text(video, key, max_length=10000 if key == "caption" else 1000) for key in (
                "publicationKey", "sourceId", "relativePath", "sha256", "productId", "caption", "accountId", "deviceSerial",
            )}
            if out["publicationKey"] in keys:
                raise DailyError("DUPLICATE_PUBLICATION_KEY", 422)
            keys.add(out["publicationKey"])
            path = out["relativePath"].replace("\\", "/")
            if PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute() or ":" in path or ".." in PurePosixPath(path).parts:
                raise DailyError("RELATIVE_MEDIA_PATH_REQUIRED", 422)
            if PurePosixPath(path).suffix.lower() not in {".mp4", ".mov", ".m4v"}:
                raise DailyError("UNSUPPORTED_VIDEO_EXTENSION", 422)
            if not re.fullmatch(r"[0-9a-fA-F]{64}", out["sha256"]):
                raise DailyError("INVALID_MEDIA_SHA256", 422)
            size = video.get("sizeBytes")
            index = video.get("videoIndex")
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                raise DailyError("INVALID_VIDEO_SIZE", 422)
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise DailyError("INVALID_VIDEO_INDEX", 422)
            account = by_account.get(out["accountId"])
            if account is None or account["deviceSerial"] != out["deviceSerial"]:
                raise DailyError("VIDEO_ACCOUNT_NOT_IN_FROZEN_ROSTER", 422)
            prior = product_accounts.setdefault(out["productId"], out["accountId"])
            if prior != out["accountId"]:
                raise DailyError("PRODUCT_SPLIT_ACROSS_ACCOUNTS", 422)
            out.update(relativePath=path, sha256=out["sha256"].lower(), sizeBytes=size, videoIndex=index, accountName=account["accountName"])
            try:
                marker = "#tkd" + UUID(out["publicationKey"]).hex
            except ValueError as exc:
                raise DailyError("PUBLICATION_KEY_UUID_REQUIRED", 422) from exc
            if video.get("publicationMarker") not in {None, marker}:
                raise DailyError("PUBLICATION_MARKER_MISMATCH", 422)
            if marker not in out["caption"].split():
                out["caption"] = out["caption"].rstrip() + " " + marker
            if out["caption"].split().count(marker) != 1:
                raise DailyError("DUPLICATE_PUBLICATION_MARKER", 422)
            out["publicationMarker"] = marker
            out["sourceCaption"] = video.get("sourceCaption", out["caption"].replace(marker, "").strip())
            if account.get("platformAccountId"):
                out["platformAccountId"] = account["platformAccountId"]
            source_key = (out["sourceId"], path)
            media_key = (out["accountId"], out["sha256"], out["productId"], index)
            if source_key in sources or media_key in media:
                raise DailyError("DUPLICATE_MEDIA_INTENT", 422)
            sources.add(source_key)
            media.add(media_key)
            videos.append(out)
        normalized.append({
            "shopPk": shop,
            "accountsSnapshot": sorted(by_account.values(), key=lambda x: (x["deviceSerial"], x["accountId"])),
            "videos": sorted(videos, key=lambda x: x["publicationKey"]),
        })
    link_enabled = params.get("linkEnabled", True)
    if type(link_enabled) is not bool:
        raise DailyError("INVALID_LINK_POLICY", 422)
    manifest = {
        "schemaVersion": 1,
        "workflowKey": params.get("workflowKey", "daily-video"),
        "businessDate": business_date.isoformat(),
        "timezone": "Asia/Shanghai",
        "policyVersion": params.get("policyVersion", "v1"),
        "linkEnabled": link_enabled,
        "storePlans": sorted(normalized, key=lambda x: x["shopPk"]),
    }
    require_text(manifest, "workflowKey", max_length=100)
    require_text(manifest, "policyVersion", max_length=100)
    digest = canonical_hash(manifest)
    if params.get("manifestHash") is not None and params["manifestHash"] != digest:
        raise DailyError("MANIFEST_HASH_MISMATCH", 422)
    return {**manifest, "manifestHash": digest}


def allocate_products(products: list[str], accounts: list[str]) -> dict[str, str]:
    """Deterministic whole-SPU allocation; caller persists the result once."""
    if not accounts or len(accounts) != len(set(accounts)) or len(products) != len(set(products)):
        raise DailyError("INVALID_ALLOCATION_INPUT", 422)
    quotient, remainder = divmod(len(products), len(accounts))
    result = {}
    offset = 0
    for index, account in enumerate(accounts):
        count = quotient + (index < remainder)
        for product in products[offset:offset + count]:
            result[product] = account
        offset += count
    return result
