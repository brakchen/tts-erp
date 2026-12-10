"""Private SPU-selection relation for the profitability implementation."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._types import (
    ExactIdsSelection,
    FocusedSelection,
    SpuSelection,
)
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
    require_authorized_shop,
)
from tts_erp_v2.db.constants import DELISTED_PRODUCT_STATUSES

_SQL_SELECTED_CATALOG = text(
    """
    SELECT cp.id AS spu_pk, cp.shop_pk, cp.spu_id, cp.title, cp.status,
           cp.main_image_url, s.shop_id, s.region,
           COALESCE(NULLIF(s.shop_alias, ''), s.account_name) AS shop_name
    FROM commerce.products_spu cp
    LEFT JOIN commerce.shops s ON s.id = cp.shop_pk
    WHERE """
    + authorized_shop_clause("s")
    + """
      AND (CAST(:platform AS text) IS NULL OR s.platform = CAST(:platform AS text))
      AND (CAST(:shop_pk AS bigint) IS NULL
           OR cp.shop_pk = CAST(:shop_pk AS bigint))
      AND (CAST(:only_spu_pk AS bigint) IS NULL
           OR cp.id = CAST(:only_spu_pk AS bigint))
      AND (CAST(:q AS text) IS NULL OR cp.spu_id ILIKE '%' || :q || '%')
      AND (CAST(:spu_ids AS text[]) IS NULL
           OR cp.spu_id = ANY(CAST(:spu_ids AS text[])))
      AND (CAST(:focused_scope AS boolean) IS NOT TRUE
           OR EXISTS (
               SELECT 1 FROM reporting.focused_spus fs
               WHERE fs.shop_pk = cp.shop_pk
                 AND fs.spu_id = cp.spu_id
                 AND fs.active IS TRUE
           ))
      AND (CAST(:active_only AS boolean) IS NOT TRUE
           OR cp.status ILIKE 'activate')
      AND (CAST(:delisted_only AS boolean) IS NOT TRUE
           OR UPPER(cp.status) = ANY(CAST(:delisted_statuses AS text[])))
    ORDER BY cp.id
    """
)


_SQL_WIDE_CATALOG = text(
    """
    SELECT cp.id AS spu_pk, cp.shop_pk, cp.spu_id, cp.title, cp.status,
           cp.main_image_url, s.shop_id, s.region,
           COALESCE(NULLIF(s.shop_alias, ''), s.account_name) AS shop_name
    FROM commerce.products_spu cp
    LEFT JOIN commerce.shops s ON s.id = cp.shop_pk
    WHERE """
    + authorized_shop_clause("s")
    + """
      AND (CAST(:platform AS text) IS NULL OR s.platform = CAST(:platform AS text))
      AND (CAST(:shop_pk AS bigint) IS NULL
           OR cp.shop_pk = CAST(:shop_pk AS bigint))
      AND (CAST(:only_spu_pk AS bigint) IS NULL
           OR cp.id = CAST(:only_spu_pk AS bigint))
    ORDER BY cp.id
    """
)


def wide_spu_query(
    *, shop_pk: int | None, only_spu_pk: int | None = None, platform: str | None = None
) -> ReadQuery:
    """Build the authorization-scoped catalog read of the wide (大盘) set.

    The wide set drops every catalog filter -- directory status, ``spu_ids``,
    ``focused`` membership and the search text -- but keeps the authorization
    clause and the shop scope.  Authorization is a security boundary, not a
    catalog filter, so it constrains the wide set exactly as it constrains the
    listing set.
    """
    return ReadQuery(
        _SQL_WIDE_CATALOG,
        {"shop_pk": shop_pk, "only_spu_pk": only_spu_pk, "platform": platform},
    )


def selected_spu_query(
    *,
    selection: SpuSelection,
    shop_pk: int | None,
    catalog_search: str | None,
    active_only: bool,
    delisted_only: bool = False,
    only_spu_pk: int | None = None,
    platform: str | None = None,
) -> ReadQuery:
    """Build the same authorized catalog read for staged or standalone reads."""
    spu_ids = selection.spu_ids if isinstance(selection, ExactIdsSelection) else None
    return ReadQuery(
        _SQL_SELECTED_CATALOG,
        {
            "shop_pk": shop_pk,
            "platform": platform,
            "only_spu_pk": only_spu_pk,
            "q": catalog_search,
            "spu_ids": list(spu_ids) if spu_ids is not None else None,
            "focused_scope": isinstance(selection, FocusedSelection),
            "active_only": active_only,
            "delisted_only": delisted_only,
            "delisted_statuses": sorted(DELISTED_PRODUCT_STATUSES),
        },
    )


def resolve_selected_spus(
    session: Session,
    *,
    selection: SpuSelection,
    shop_pk: int | None,
    catalog_search: str | None,
    active_only: bool,
    delisted_only: bool = False,
    only_spu_pk: int | None = None,
) -> list[Any]:
    """Resolve one selection into catalog rows inside the caller's snapshot."""
    if shop_pk is not None:
        require_authorized_shop(session, shop_pk=shop_pk)
    query = selected_spu_query(
        selection=selection,
        shop_pk=shop_pk,
        catalog_search=catalog_search,
        active_only=active_only,
        delisted_only=delisted_only,
        only_spu_pk=only_spu_pk,
    )
    return list(session.execute(query.statement, query.params).mappings())
