"""Retire only the manually marked ledger. Restore from the pre-release backup if needed."""

from __future__ import annotations

from alembic import op

revision = "0125_retire_buy_refunds"
down_revision = "0124_sync_run_cancellations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The shared destructive guard runs in alembic/env.py. Check under lock so
    # a late upload from an older extension cannot invalidate the backup.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL TIME ZONE 'UTC'")
    op.execute("""
        DO $retire$
        DECLARE fingerprint text;
        BEGIN
            IF to_regclass('plugin.buy_assistant_refunds') IS NOT NULL THEN
                LOCK TABLE plugin.buy_assistant_refunds IN ACCESS EXCLUSIVE MODE;
                SELECT encode(sha256(convert_to(jsonb_agg(t ORDER BY id)::text,'UTF8')), 'hex')
                  INTO fingerprint FROM plugin.buy_assistant_refunds t;
                IF fingerprint IS NOT NULL AND fingerprint <>
                   '6e49e5b205828988a3108650bd1856d286500b131b606f76a3e4489211283a0c' THEN
                    RAISE EXCEPTION 'Legacy ledger differs from verified backup. Stop retirement.';
                END IF;
            END IF;
        END $retire$
    """)
    # The old page permission also gated suppliers. Transfer only actual grants.
    op.execute("""
        INSERT INTO security.permissions(code, kind, name)
        VALUES ('page:buy-assistant-suppliers', 'page', '采购助手供应商接口')
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO security.role_permissions(role_code, permission_code)
        SELECT role_code, 'page:buy-assistant-suppliers'
        FROM security.role_permissions WHERE permission_code='page:buy-assistant-refunds'
        ON CONFLICT DO NOTHING
    """)
    op.execute(
        "DELETE FROM security.role_permissions WHERE permission_code='page:buy-assistant-refunds'"
    )
    op.execute(
        "DELETE FROM security.permissions WHERE code='page:buy-assistant-refunds'"
    )
    op.execute("DROP TABLE IF EXISTS plugin.buy_assistant_refunds RESTRICT")


def downgrade() -> None:
    raise RuntimeError("Retired ledger requires an explicit backup restore")
