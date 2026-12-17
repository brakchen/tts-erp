"""作业入口：列表增量同步 sync_packages 与单包裹详情同步 sync_package_detail。"""


from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.jobs.miaoshou._common import resolve_miaoshou_context
from tts_erp_v2.jobs.runner import finish_job, run_job

from ._constants import (
    DETAIL_ENDPOINT,
    DETAIL_JOB_NAME,
    JOB_NAME,
    MAX_PAGES,
    PAGE_SIZE,
    SEARCH_ENDPOINT,
    log,
)
from ._fetch import _fetch_detail, _fetch_page, _MiaoshouClientProto, _unwrap_detail
from ._parse import _parse_datetime
from ._persist import (
    _load_modified_cursor,
    _persist_package,
    _record_issue,
    _save_modified_cursor,
    _schema_ready,
)


def _skipped_result() -> dict[str, Any]:
    return {
        "pages_walked": 0,
        "packages_seen": 0,
        "packages_upserted": 0,
        "items_upserted": 0,
        "gifts_upserted": 0,
        "rate_limit_retries": 0,
        "issues": 0,
        "skipped": True,
    }


def sync_packages(
    session: Session,
    *,
    client: _MiaoshouClientProto | None = None,
    license_id: str | None = None,
    gmt_modified_from: str | None = None,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Incrementally synchronize package list data into ``miaoshou.*``."""
    from tts_erp_v2.proxy.miaoshou.retry import (
        PageResult,
        paginate_with_retry,
        raise_if_rate_limited_response,
    )

    with run_job(session, job_name=JOB_NAME) as job:
        with session.begin():
            if not _schema_ready(session):
                result = _skipped_result()
                finish_job(
                    session,
                    job,
                    status="skipped",
                    extra={"reason": "miaoshou schema migration not applied"},
                )
                return result
        ctx = resolve_miaoshou_context(session, license_id=license_id)
        if ctx is None:
            raise RuntimeError("no miaoshou credentials row; cannot construct context")
        if client is None:
            from tts_erp_v2.jobs.miaoshou._common import miaoshou_client_factory

            client = miaoshou_client_factory(ctx)

        modified_from = gmt_modified_from
        with session.begin():
            if modified_from is None:
                modified_from = _load_modified_cursor(
                    session, credential_id=ctx.credentials.id
                )
        rate_limit_retries = 0
        advertised_total_pages: int | None = None
        advertised_total_count: int | None = None

        def _on_retry(attempt: int, err: BaseException) -> None:
            nonlocal rate_limit_retries
            rate_limit_retries += 1
            log.warning("miaoshou.packages page retry attempt=%d err=%r", attempt, err)

        def wrapped_fetch(page: int) -> PageResult:
            nonlocal advertised_total_count, advertised_total_pages
            payload = _fetch_page(
                client,  # type: ignore[arg-type]
                page=page,
                gmt_modified_from=modified_from,
            )
            raise_if_rate_limited_response(payload)
            data = payload.get("data") or {}
            if isinstance(data, list):
                pages = [row for row in data if isinstance(row, dict)]
                items = [
                    item for row in pages for item in row.get("orderPackageList") or []
                ]
                data = pages[-1] if pages else {}
            elif isinstance(data, dict):
                items = data.get("orderPackageList") or []
            else:
                items = []
                data = {}
            total = data.get("total")
            total_pages = None
            if isinstance(total, int):
                total_pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
                advertised_total_count = total
                advertised_total_pages = total_pages
            return PageResult(
                items=list(items) if isinstance(items, list) else [],
                page=data.get("page") or page,
                total_count=total,
                total_pages=total_pages,
            )

        packages, last_page = paginate_with_retry(
            wrapped_fetch,
            start_page=1,
            max_pages=MAX_PAGES,
            max_retries=max_retries,
            on_retry=_on_retry,
        )
        if advertised_total_pages is not None and last_page < advertised_total_pages:
            raise RuntimeError(
                "package pagination incomplete: "
                f"walked={last_page} advertised={advertised_total_pages}"
            )
        if (
            advertised_total_count is not None
            and len(packages) < advertised_total_count
        ):
            raise RuntimeError(
                "package pagination row-count mismatch: "
                f"fetched={len(packages)} advertised={advertised_total_count}"
            )

        packages_upserted = 0
        items_upserted = 0
        gifts_upserted = 0
        issues = 0
        max_modified: datetime | None = None
        for package in packages:
            with session.begin():
                if not isinstance(package, dict):
                    issues += 1
                    _record_issue(
                        session,
                        credential_id=ctx.credentials.id,
                        issue_type="PACKAGE_PARSE_FAILED",
                        external_id=None,
                        details={"package": repr(package)[:300]},
                    )
                    continue
                package_count, item_count, gift_count, issue_count = _persist_package(
                    session,
                    package=package,
                    credential_id=ctx.credentials.id,
                    source_endpoint=SEARCH_ENDPOINT,
                )
                packages_upserted += package_count
                items_upserted += item_count
                gifts_upserted += gift_count
                issues += issue_count
                order_info = package.get("orderInfo")
                if isinstance(order_info, dict):
                    modified = _parse_datetime(order_info.get("gmtOrderModified"))
                    if modified is not None and (
                        max_modified is None or modified > max_modified
                    ):
                        max_modified = modified

        with session.begin():
            if not issues and max_modified is not None:
                _save_modified_cursor(
                    session,
                    credential_id=ctx.credentials.id,
                    value=max_modified,
                )

        job.rows_total = len(packages)
        job.rows_inserted = packages_upserted + items_upserted + gifts_upserted
        job.rows_failed = issues
        job.extra = {
            "pages_walked": last_page,
            "modified_from": modified_from,
            "max_modified": max_modified.isoformat() if max_modified else None,
            "items_upserted": items_upserted,
            "gifts_upserted": gifts_upserted,
            "rate_limit_retries": rate_limit_retries,
            "finished_at_iso": datetime.now(UTC).isoformat(),
        }
        return {
            "pages_walked": last_page,
            "packages_seen": len(packages),
            "packages_upserted": packages_upserted,
            "items_upserted": items_upserted,
            "gifts_upserted": gifts_upserted,
            "rate_limit_retries": rate_limit_retries,
            "issues": issues,
            "skipped": False,
        }


def sync_package_detail(
    session: Session,
    *,
    op_order_package_id: int | str,
    client: _MiaoshouClientProto | None = None,
    license_id: str | None = None,
) -> dict[str, Any]:
    """Fetch and persist one package via ``get_package_info``."""
    with run_job(session, job_name=DETAIL_JOB_NAME) as job:
        with session.begin():
            if not _schema_ready(session):
                finish_job(
                    session,
                    job,
                    status="skipped",
                    extra={"reason": "miaoshou schema migration not applied"},
                )
                return {
                    "packages_upserted": 0,
                    "items_upserted": 0,
                    "gifts_upserted": 0,
                    "issues": 0,
                    "skipped": True,
                }
        ctx = resolve_miaoshou_context(session, license_id=license_id)
        if ctx is None:
            raise RuntimeError("no miaoshou credentials row; cannot construct context")
        if client is None:
            from tts_erp_v2.jobs.miaoshou._common import miaoshou_client_factory

            client = miaoshou_client_factory(ctx)
        payload = _fetch_detail(
            client,  # type: ignore[arg-type]
            op_order_package_id=op_order_package_id,
        )
        package = _unwrap_detail(payload)
        with session.begin():
            if package is None:
                _record_issue(
                    session,
                    credential_id=ctx.credentials.id,
                    issue_type="PACKAGE_DETAIL_MISSING",
                    external_id=str(op_order_package_id),
                    details={"response_keys": list(payload.keys())[:20]},
                )
                job.rows_total = job.rows_inserted = 0
                job.rows_failed = 1
                return {
                    "packages_upserted": 0,
                    "items_upserted": 0,
                    "gifts_upserted": 0,
                    "issues": 1,
                    "skipped": False,
                }
            package_count, item_count, gift_count, issues = _persist_package(
                session,
                package=package,
                credential_id=ctx.credentials.id,
                source_endpoint=DETAIL_ENDPOINT,
            )
        job.rows_total = 1
        job.rows_inserted = package_count + item_count + gift_count
        job.rows_failed = issues
        return {
            "packages_upserted": package_count,
            "items_upserted": item_count,
            "gifts_upserted": gift_count,
            "issues": issues,
            "skipped": False,
        }
