"""Enumerate API-sync-eligible shops using the shared shop-access policy."""

from __future__ import annotations

import logging

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.models import ChannelAccount

log = logging.getLogger("tts_erp_v2.sync_worker.scheduler")

# Secondary guard against upstream calls for dev credentials. The primary
# filter is the owned credential/App pair in authorized_shop_clause().
# MOCK_ leaked 1008 calls/day in 2026-08; TEST_ also covers OAuth-test shops.
NON_PRODUCTION_SHOP_PREFIXES = ("MOCK_", "TEST_")


def _enumerate_tiktok_shops(session: Session, *, strict: bool = False) -> list[str]:
    """Return sorted shops whose own linked credential and App are eligible.

    Plugin discovery or an unrelated historical token cannot activate sync.
    DB errors return an empty tick; the next scheduled tick retries normally.
    """
    try:
        rows = session.execute(
            select(ChannelAccount.shop_id)
            .where(
                ChannelAccount.platform == "tiktok",
                text(authorized_shop_clause()),
            )
            .order_by(ChannelAccount.shop_id)
        ).all()
    except Exception:
        if strict:
            raise
        log.exception("_enumerate_tiktok_shops failed; returning empty list")
        return []
    return [
        row[0]
        for row in rows
        if row[0] and not row[0].startswith(NON_PRODUCTION_SHOP_PREFIXES)
    ]


def _enumerate_tiktok_shops_in_factory(
    session_factory: sessionmaker[Session],
) -> list[str]:
    """Close the short enumeration transaction before running any jobs."""
    with session_factory() as session, session.begin():
        return _enumerate_tiktok_shops(session)


__all__ = ["NON_PRODUCTION_SHOP_PREFIXES", "_enumerate_tiktok_shops"]
