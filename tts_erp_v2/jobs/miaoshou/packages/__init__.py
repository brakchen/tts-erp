"""Synchronize Miaoshou package APIs into the source-owned ``miaoshou`` schema.

Package headers, items, gifts, raw payloads, cursors, and issues all remain
under ``miaoshou.*``. The only cross-cutting write is the generic
``integration.sync_jobs`` execution audit supplied by :func:`run_job`.
"""


from __future__ import annotations

from ._constants import _CURSOR_OVERLAP as _CURSOR_OVERLAP
from ._constants import _MIAOSHOU_TZ as _MIAOSHOU_TZ
from ._constants import DETAIL_ENDPOINT, DETAIL_JOB_NAME, JOB_NAME, SEARCH_ENDPOINT
from ._constants import DETAIL_PATH as DETAIL_PATH
from ._constants import MAX_PAGES as MAX_PAGES
from ._constants import PAGE_SIZE as PAGE_SIZE
from ._constants import RESOURCE as RESOURCE
from ._constants import SEARCH_PATH as SEARCH_PATH
from ._constants import ZoneInfo as ZoneInfo
from ._constants import annotations as annotations
from ._constants import log as log
from ._constants import logging as logging
from ._constants import timedelta as timedelta
from ._fetch import Protocol as Protocol
from ._fetch import _fetch_detail as _fetch_detail
from ._fetch import _fetch_page as _fetch_page
from ._fetch import _MiaoshouClientProto as _MiaoshouClientProto
from ._fetch import _unwrap_detail as _unwrap_detail
from ._jobs import _skipped_result as _skipped_result
from ._jobs import finish_job as finish_job
from ._jobs import resolve_miaoshou_context as resolve_miaoshou_context
from ._jobs import run_job as run_job
from ._jobs import sync_package_detail, sync_packages
from ._parse import UTC as UTC
from ._parse import Any as Any
from ._parse import Decimal as Decimal
from ._parse import _parse_datetime as _parse_datetime
from ._parse import _parse_package as _parse_package
from ._parse import _string as _string
from ._parse import _to_decimal as _to_decimal
from ._parse import datetime as datetime
from ._persist import MiaoshouPackage as MiaoshouPackage
from ._persist import MiaoshouPackageGiftItem as MiaoshouPackageGiftItem
from ._persist import MiaoshouPackageItem as MiaoshouPackageItem
from ._persist import MiaoshouPackageRawRecord as MiaoshouPackageRawRecord
from ._persist import MiaoshouSyncCursor as MiaoshouSyncCursor
from ._persist import MiaoshouSyncIssue as MiaoshouSyncIssue
from ._persist import Session as Session
from ._persist import _load_modified_cursor as _load_modified_cursor
from ._persist import _persist_package as _persist_package
from ._persist import _record_issue as _record_issue
from ._persist import _record_raw_payload as _record_raw_payload
from ._persist import _resolve_issues as _resolve_issues
from ._persist import _save_modified_cursor as _save_modified_cursor
from ._persist import _schema_ready as _schema_ready
from ._persist import _upsert_gifts as _upsert_gifts
from ._persist import _upsert_items as _upsert_items
from ._persist import _upsert_package as _upsert_package
from ._persist import hashlib as hashlib
from ._persist import inspect as inspect
from ._persist import json as json
from ._persist import pg_insert as pg_insert
from ._persist import select as select
from ._persist import update as update

__all__ = [
    "DETAIL_ENDPOINT",
    "DETAIL_JOB_NAME",
    "JOB_NAME",
    "SEARCH_ENDPOINT",
    "sync_package_detail",
    "sync_packages",
]
