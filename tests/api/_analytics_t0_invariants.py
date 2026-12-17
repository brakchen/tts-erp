"""ad_daily 相关 ORM check 约束与 ad 新鲜度不变量。"""


from __future__ import annotations


from datetime import UTC, date, datetime, timedelta

from sqlalchemy import CheckConstraint, text


from tests.api._analytics_t0_support import ADVERTISER, ENDPOINT, SELLER


def test_orm_check_constraints_match_migration() -> None:
    from tts_erp_v2.db.base import Base

    expected = {
        "plugin.ad_daily": {
            "source_kind IN ('daily', 'today')",
        },
        "plugin.ad_sync_snapshots": {
            "last_kind IN ('daily', 'today')",
            "row_count >= 0",
            "payload_hash ~ '^[0-9a-f]{64}$'",
        },
        "plugin.ad_sync_runs": {
            "listed_campaign_count >= 0",
            "jsonb_typeof(selected_campaign_ids) = 'array'",
        },
        "plugin.ad_sync_snapshot_parts": {
            "chunk_index >= 1 AND chunk_count >= 1 AND chunk_index <= chunk_count",
            "payload_hash ~ '^[0-9a-f]{64}$'",
            "jsonb_typeof(rows) = 'array'",
            "total_count >= 0",
        },
    }
    for table_name, expected_sql in expected.items():
        table = Base.metadata.tables[table_name]
        actual_sql = {
            " ".join(str(constraint.sqltext).split())
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        }
        assert actual_sql == expected_sql


def test_completed_runs_drive_ad_freshness_without_replay_regression(db_session):
    from tts_erp_v2.api.v2.sync_status import _ads_synced_at

    now = datetime.now(UTC)
    db_session.execute(
        text(
            """
            INSERT INTO plugin.ad_sync_runs (
                snapshot_id, seller_id, advertiser_id, endpoint, day,
                started_observed_at, observed_at,
                listed_campaign_count, selected_campaign_ids, completed_at
            ) VALUES
                ('TEST_fresh_old', :s, :a, :e, :d, :old, :old, 0, '[]'::jsonb, :now),
                ('TEST_fresh_new', :s, :a, :e, :d, :new, :new, 0, '[]'::jsonb, :now)
            """
        ),
        {
            "s": SELLER,
            "a": ADVERTISER,
            "e": ENDPOINT,
            "d": date(2026, 12, 13),
            "old": now - timedelta(hours=3),
            "new": now - timedelta(minutes=5),
            "now": now,
        },
    )
    assert _ads_synced_at(db_session, SELLER) == now - timedelta(minutes=5)
