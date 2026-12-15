"""Shop-scoped focused-SPU persistence.

The module hides SQL, validation, stable pagination, and atomic delta semantics
from HTTP adapters.  It deliberately stores current membership state rather
than a complete event history.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.commerce.shop_access import authorized_shop_clause

_MAX_PATCH_IDS = 500
_MAX_SPU_ID_LENGTH = 128


class FocusedSpuError(ValueError):
    """Base class for focused-SPU domain validation errors."""


class FocusedShopNotFound(FocusedSpuError):
    """The requested internal shop primary key does not exist."""


class FocusedSpuChanged(FocusedSpuError):
    """Undo no longer matches the last committed change."""


class FocusedSpuPatchConflict(FocusedSpuError):
    """An SPU occurs in both add and remove sets."""


class FocusedSpuPatchTooLarge(FocusedSpuError):
    """One mutation request exceeds the bounded batch size."""


class FocusedSpuNotFoundInShop(FocusedSpuError):
    """At least one requested addition is not owned by the target shop."""

    def __init__(self, spu_ids: tuple[str, ...]) -> None:
        self.spu_ids = spu_ids
        super().__init__(f"SPUs not found in shop: {', '.join(spu_ids)}")


@dataclass(frozen=True, slots=True)
class FocusedSpuQuery:
    search: str | None = None
    limit: int = 50
    offset: int = 0

    def __post_init__(self) -> None:
        if self.search is not None and len(self.search) > 200:
            raise FocusedSpuError("search must contain at most 200 characters")
        if self.limit < 1 or self.limit > 500:
            raise FocusedSpuError("limit must be between 1 and 500")
        if self.offset < 0:
            raise FocusedSpuError("offset must be >= 0")


@dataclass(frozen=True, slots=True)
class FocusedSpuPatch:
    add_spu_ids: tuple[str, ...] = ()
    remove_spu_ids: tuple[str, ...] = ()
    undo_if_updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class FocusChange:
    spu_id: str
    active: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class FocusedSpuItem:
    spu_pk: int
    spu_id: str
    title: str | None
    status: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class FocusedSpuPage:
    shop_pk: int
    items: tuple[FocusedSpuItem, ...]
    total: int
    matched_total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class FocusedSpuPatchResult:
    shop_pk: int
    total: int
    added_spu_ids: tuple[str, ...]
    removed_spu_ids: tuple[str, ...]
    changes: tuple[FocusChange, ...]


_SQL_SHOP_EXISTS = text(
    "SELECT 1 FROM commerce.shops WHERE id = :shop_pk AND " + authorized_shop_clause()
)
_SQL_PRODUCT_IDS = text(
    "SELECT spu_id FROM commerce.products_spu "
    "WHERE shop_pk = :shop_pk AND spu_id = ANY(CAST(:spu_ids AS text[]))"
)
_SQL_TOTAL = text(
    "SELECT count(*)::int FROM reporting.focused_spus "
    "WHERE shop_pk = :shop_pk AND active IS TRUE"
)
# One statement serves both the filtered count and the requested page.
# `matched` is referenced twice, so PostgreSQL materialises the catalogue join
# and the ILIKE scan once instead of repeating them for count and page. The
# LEFT JOIN keeps one row carrying `matched_total` even when the page is
# empty; its page columns are NULL and the reader skips that row.
_SQL_MATCHED_PAGE = text(
    """
    WITH matched AS (
        SELECT cp.id AS spu_pk, fs.spu_id, cp.title, cp.status,
               fs.created_at, fs.updated_at
        FROM reporting.focused_spus fs
        JOIN commerce.products_spu cp
          ON cp.shop_pk = fs.shop_pk AND cp.spu_id = fs.spu_id
        WHERE fs.shop_pk = :shop_pk
          AND fs.active IS TRUE
          AND (CAST(:q AS text) IS NULL
               OR fs.spu_id ILIKE '%' || CAST(:q AS text) || '%'
               OR coalesce(cp.title, '') ILIKE '%' || CAST(:q AS text) || '%')
    ), page AS (
        SELECT spu_pk, spu_id, title, status, created_at, updated_at
        FROM matched
        ORDER BY updated_at DESC, spu_id ASC
        LIMIT :limit OFFSET :offset
    )
    SELECT c.matched_total, p.spu_pk, p.spu_id, p.title, p.status,
           p.created_at, p.updated_at
    FROM (SELECT count(*)::int AS matched_total FROM matched) c
    LEFT JOIN page p ON TRUE
    ORDER BY p.updated_at DESC, p.spu_id ASC
    """
)
_SQL_REMOVE = text(
    """
    UPDATE reporting.focused_spus
    SET active = FALSE,
        removed_by = :actor,
        removed_at = now()
    WHERE shop_pk = :shop_pk
      AND spu_id = ANY(CAST(:spu_ids AS text[]))
      AND active IS TRUE
    RETURNING spu_id, active, updated_at
    """
)
_SQL_ADD = text(
    """
    INSERT INTO reporting.focused_spus (
        shop_pk, spu_id, active, added_by, removed_by, removed_at
    )
    SELECT :shop_pk, ids.spu_id, TRUE, :actor, NULL, NULL
    FROM unnest(CAST(:spu_ids AS text[])) AS ids(spu_id)
    ON CONFLICT (shop_pk, spu_id) DO UPDATE
    SET active = TRUE,
        added_by = EXCLUDED.added_by,
        removed_by = NULL,
        removed_at = NULL
    WHERE NOT focused_spus.active
    RETURNING spu_id, active, updated_at
    """
)


def _require_shop(session: Session, shop_pk: int) -> None:
    if shop_pk < 1 or session.execute(_SQL_SHOP_EXISTS, {"shop_pk": shop_pk}).first() is None:
        raise FocusedShopNotFound(f"shop {shop_pk} not found")


def _normalize_ids(values: tuple[str, ...]) -> tuple[str, ...]:
    normalized = tuple(dict.fromkeys(value.strip() for value in values if value.strip()))
    if any(len(value) > _MAX_SPU_ID_LENGTH for value in normalized):
        raise FocusedSpuError("each spu_id must contain between 1 and 128 characters")
    return normalized


def list_focused_spus(
    session: Session,
    *,
    shop_pk: int,
    query: FocusedSpuQuery,
) -> FocusedSpuPage:
    """Return one stable management page and both scoped counts."""

    _require_shop(session, shop_pk)
    search = query.search.strip() if query.search and query.search.strip() else None
    params = {
        "shop_pk": shop_pk,
        "q": search,
        "limit": query.limit,
        "offset": query.offset,
    }
    total = int(session.execute(_SQL_TOTAL, params).scalar_one())
    rows = session.execute(_SQL_MATCHED_PAGE, params).mappings().all()
    # Every returned row carries the same filtered count; the placeholder row
    # of an empty page carries it alone.
    matched_total = int(rows[0]["matched_total"]) if rows else 0
    return FocusedSpuPage(
        shop_pk=shop_pk,
        items=tuple(
            FocusedSpuItem(
                spu_pk=int(row["spu_pk"]),
                spu_id=str(row["spu_id"]),
                title=row["title"],
                status=row["status"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
            if row["spu_pk"] is not None
        ),
        total=total,
        matched_total=matched_total,
        limit=query.limit,
        offset=query.offset,
    )


def apply_patch(
    session: Session,
    *,
    shop_pk: int,
    patch: FocusedSpuPatch,
    actor: str | None,
) -> FocusedSpuPatchResult:
    """Validate and apply one atomic add/remove delta.

    The caller owns commit/rollback. All additions are validated before either
    mutation statement runs, so invalid mixed batches cannot partially apply.
    """

    _require_shop(session, shop_pk)
    add_ids = _normalize_ids(patch.add_spu_ids)
    remove_ids = _normalize_ids(patch.remove_spu_ids)
    if len(add_ids) + len(remove_ids) > _MAX_PATCH_IDS:
        raise FocusedSpuPatchTooLarge(
            f"patch must contain at most {_MAX_PATCH_IDS} SPU ids"
        )
    overlap = tuple(sorted(set(add_ids).intersection(remove_ids)))
    if overlap:
        raise FocusedSpuPatchConflict(
            f"SPUs cannot be both added and removed: {', '.join(overlap)}"
        )

    if patch.undo_if_updated_at is not None:
        if len(add_ids + remove_ids) != 1 or patch.undo_if_updated_at.tzinfo is None:
            raise FocusedSpuError("undo requires one SPU and a timezone-aware timestamp")
        row = session.execute(
            text("SELECT active, updated_at FROM reporting.focused_spus "
                 "WHERE shop_pk = :shop AND spu_id = :spu FOR UPDATE"),
            {"shop": shop_pk, "spu": (add_ids or remove_ids)[0]},
        ).first()
        if row is None or row.active == bool(add_ids) or row.updated_at != patch.undo_if_updated_at:
            raise FocusedSpuChanged("关注状态已改变，请刷新后重试")

    if add_ids:
        found = {
            str(value)
            for value in session.execute(
                _SQL_PRODUCT_IDS,
                {"shop_pk": shop_pk, "spu_ids": list(add_ids)},
            ).scalars()
        }
        missing = tuple(value for value in add_ids if value not in found)
        if missing:
            raise FocusedSpuNotFoundInShop(missing)

    params = {"shop_pk": shop_pk, "actor": actor}
    changes = []
    for statement, ids in ((_SQL_REMOVE, remove_ids), (_SQL_ADD, add_ids)):
        if ids:
            rows = session.execute(statement, {**params, "spu_ids": sorted(ids)})
            changes.extend(FocusChange(*row) for row in rows)
    total = int(session.execute(_SQL_TOTAL, {"shop_pk": shop_pk}).scalar_one())
    return FocusedSpuPatchResult(
        shop_pk=shop_pk,
        total=total,
        added_spu_ids=add_ids,
        removed_spu_ids=remove_ids,
        changes=tuple(changes),
    )


# Keep discovery and mutation on the same authorized product relation. An
# external ID alone need not identify a unique shop, but a product PK does.
_AUTHORIZED_PRODUCTS = """
    FROM commerce.products_spu cp
    JOIN commerce.shops s ON s.id = cp.shop_pk
    WHERE s.platform = 'tiktok' AND """ + authorized_shop_clause("s")

_CROSS_PAGE = text("""
    WITH products AS (
        SELECT cp.id, cp.shop_pk, cp.spu_id, cp.title,
               COALESCE(NULLIF(trim(s.shop_alias), ''), NULLIF(trim(s.account_name), ''), s.shop_id) AS shop_name,
               s.shop_id
        """ + _AUTHORIZED_PRODUCTS + """
    ), matched AS (
        SELECT p.*, fs.updated_at
        FROM products p
        LEFT JOIN reporting.focused_spus fs
          ON fs.shop_pk = p.shop_pk AND fs.spu_id = p.spu_id AND fs.active IS TRUE
        WHERE (:catalog OR fs.shop_pk IS NOT NULL)
          AND (CAST(:q AS text) IS NULL OR p.spu_id ILIKE '%' || :q || '%'
               OR p.title ILIKE '%' || :q || '%' OR p.shop_name ILIKE '%' || :q || '%'
               OR p.shop_id ILIKE '%' || :q || '%')
    ), page AS (
        SELECT * FROM matched ORDER BY updated_at DESC NULLS FIRST, id
        LIMIT :limit OFFSET :offset
    )
    SELECT page.*, c.total FROM (SELECT count(*) AS total FROM matched) c
    LEFT JOIN page ON TRUE ORDER BY page.updated_at DESC NULLS FIRST, page.id
""")


def cross_shop_page(session: Session, query: FocusedSpuQuery, *, catalog: bool) -> dict:
    rows = session.execute(_CROSS_PAGE, {
        "catalog": catalog, "q": (query.search or "").strip() or None,
        "limit": query.limit, "offset": query.offset,
    }).mappings().all()
    return {
        "total": rows[0]["total"],
        "items": [
            {"shop_pk": str(r["shop_pk"]), "shop_name": r["shop_name"], "shop_id": r["shop_id"],
             "spu_pk": str(r["id"]), "spu_id": r["spu_id"], "title": r["title"],
             "is_focused": r["updated_at"] is not None}
            for r in rows if r["id"] is not None
        ],
    }


def apply_cross_shop_patch(
    session: Session, *, add_spu_ids: list[str], add_spu_pks: list[int],
    remove_spu_pks: list[int], actor: str | None,
) -> dict:
    """Resolve one operation, validate exact picks together and commit only in the caller."""
    if sum(bool(values) for values in (add_spu_ids, add_spu_pks, remove_spu_pks)) != 1:
        raise FocusedSpuError("每次只能提交一种关注操作")
    ids = _normalize_ids(tuple(add_spu_ids))
    pks = sorted(set(add_spu_pks or remove_spu_pks))
    if not 1 <= len(ids or pks) <= _MAX_PATCH_IDS:
        raise FocusedSpuError("请选择 1 至 500 个商品")
    select_products = "SELECT cp.id, cp.shop_pk, cp.spu_id " + _AUTHORIZED_PRODUCTS
    if ids:
        rows = session.execute(text(
            select_products + " AND cp.spu_id = ANY(CAST(:ids AS text[]))"
        ), {"ids": list(ids)}).all()
    else:
        rows = session.execute(text(
            select_products + " AND cp.id = ANY(CAST(:pks AS bigint[]))"
        ), {"pks": pks}).all()
        if len(rows) != len(pks):
            raise FocusedSpuError("部分商品已不可用，请刷新后重选")

    matches: dict[str, list[int]] = {}
    for row in rows:
        matches.setdefault(row.spu_id, []).append(row.shop_pk)
    grouped: dict[int, list[str]] = {}
    for code, shops in matches.items():
        if ids and len(shops) > 1:
            continue
        for shop in shops:
            grouped.setdefault(shop, []).append(code)

    changed = 0
    for shop in sorted(grouped):
        codes = tuple(sorted(grouped[shop]))
        patch = (FocusedSpuPatch(remove_spu_ids=codes) if remove_spu_pks
                 else FocusedSpuPatch(add_spu_ids=codes))
        changed += len(apply_patch(session, shop_pk=shop, patch=patch, actor=actor).changes)
    return {
        "changed": changed,
        "unmatched_spu_ids": [code for code in ids if code not in matches],
        "ambiguous_spu_ids": [code for code in ids if len(matches.get(code, ())) > 1],
    }
