"""只读数据存在性查询。"""


from __future__ import annotations

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import (
    ChromeOrder,
    ChromeSettlement,
    ChromeShipment,
)

# ── has_data_bulk ───────────────────────────────────────────────────


def has_data_bulk(
    sess: Session,
    *,
    domain: str,
    shop_id: str,
    ids: list[str],
    versions: dict[str, int | list[int]] | None = None,
) -> dict[str, bool]:
    """批量查业务表存在性。

    返回 {id: True/False}，True 表示已存在。
    - orders: 查 ChromeOrder.order_id
    - logistics: 查 ChromeShipment.order_id (distinct)
    - statements: 默认查 statement_id；提供 versions 时按 statement_id + version 查
    """
    if not ids:
        return {}

    ids_set = set(ids)

    if domain == "orders":
        rows = (
            sess.execute(
                select(ChromeOrder.order_id).where(
                    ChromeOrder.shop_id == shop_id,
                    ChromeOrder.order_id.in_(ids),
                )
            )
            .scalars()
            .all()
        )
    elif domain == "logistics":
        rows = (
            sess.execute(
                select(ChromeShipment.order_id.distinct()).where(
                    ChromeShipment.shop_id == shop_id,
                    ChromeShipment.order_id.in_(ids),
                )
            )
            .scalars()
            .all()
        )
    elif domain == "statements":
        if versions is None:
            rows = (
                sess.execute(
                    select(ChromeSettlement.statement_id).where(
                        ChromeSettlement.shop_id == shop_id,
                        ChromeSettlement.statement_id.in_(ids),
                    )
                )
                .scalars()
                .all()
            )
        else:
            requested: list[tuple[str, int]] = []
            for statement_id in ids:
                raw_versions = versions.get(statement_id)
                if raw_versions is None:
                    continue
                version_list = [raw_versions] if isinstance(raw_versions, int) else raw_versions
                requested.extend((statement_id, version) for version in set(version_list))
            unversioned = [
                statement_id for statement_id in ids if statement_id not in versions
            ]
            predicates = [
                and_(
                    ChromeSettlement.statement_id == statement_id,
                    ChromeSettlement.statement_version == version,
                )
                for statement_id, version in requested
            ]
            if unversioned:
                predicates.append(ChromeSettlement.statement_id.in_(unversioned))
            rows = sess.execute(
                select(
                    ChromeSettlement.statement_id, ChromeSettlement.statement_version
                ).where(
                    ChromeSettlement.shop_id == shop_id,
                    or_(*predicates) if predicates else False,
                )
            ).all()
            found_pairs = set(rows)
            return {
                id_: (
                    all(
                        (id_, version) in found_pairs
                        for version in (
                            [versions[id_]]
                            if isinstance(versions[id_], int)
                            else set(versions[id_])
                        )
                    )
                    if id_ in versions
                    else any(row_id == id_ for row_id, _ in found_pairs)
                )
                for id_ in ids_set
            }
    else:
        return dict.fromkeys(ids, False)

    found = set(rows)
    return {id_: (id_ in found) for id_ in ids_set}
