"""Provider profiles and reusable GPU resources for video generation."""

from __future__ import annotations

from alembic import op

revision = "0146_video_generation_providers"
down_revision = "0145_runninghub_template_names"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE runninghub.provider_profiles (
            id TEXT PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            provider TEXT NOT NULL,
            credential_ref TEXT NOT NULL,
            config JSONB NOT NULL DEFAULT '{}',
            concurrency INTEGER NOT NULL CHECK (concurrency BETWEEN 1 AND 8),
            priority INTEGER NOT NULL DEFAULT 100,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            workflow_bindings JSONB NOT NULL DEFAULT '{}',
            default_workflows JSONB NOT NULL DEFAULT '[]'
        )
    """)
    op.execute("""
        CREATE TABLE runninghub.provider_resources (
            id TEXT PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            batch_id TEXT NOT NULL REFERENCES runninghub.batches(id),
            provider_profile_id TEXT NOT NULL REFERENCES runninghub.provider_profiles(id),
            remote_id TEXT UNIQUE,
            sku_name TEXT,
            status TEXT NOT NULL DEFAULT 'PLANNED',
            provider_state JSONB NOT NULL DEFAULT '{}',
            request_hash TEXT,
            receipt JSONB NOT NULL DEFAULT '{}',
            error TEXT,
            current_attempt_id TEXT,
            lease_token TEXT,
            lease_until TIMESTAMPTZ,
            next_poll_at TIMESTAMPTZ
        )
    """)
    op.execute("""
        CREATE INDEX ix_rh_provider_resources_batch
        ON runninghub.provider_resources(batch_id, status)
    """)
    op.execute("""
        ALTER TABLE runninghub.attempts
            ADD COLUMN provider_key TEXT NOT NULL DEFAULT 'runninghub',
            ADD COLUMN provider_profile_id TEXT REFERENCES runninghub.provider_profiles(id),
            ADD COLUMN resource_id TEXT REFERENCES runninghub.provider_resources(id),
            ADD COLUMN provider_state JSONB NOT NULL DEFAULT '{}',
            ADD COLUMN cleanup_status TEXT,
            ADD COLUMN cleanup_error TEXT
    """)
    op.execute("""
        ALTER TABLE runninghub.quotas
            DROP CONSTRAINT quotas_limit_count_check,
            ADD CONSTRAINT rh_quota_limit_count CHECK (limit_count BETWEEN 1 AND 8)
    """)
    op.execute("""
        INSERT INTO runninghub.provider_profiles (
            id, provider, credential_ref, config, concurrency, priority, enabled,
            workflow_bindings, default_workflows
        )
        SELECT
            'runninghub-default', 'runninghub', credential_ref,
            jsonb_build_object('instanceType', instance_type), concurrency, 100, TRUE,
            CASE WHEN workflow_version_id IS NULL THEN '{}'::jsonb
                 ELSE jsonb_build_object('outfit-h3@1', workflow_version_id) END,
            CASE WHEN workflow_version_id IS NULL THEN '[]'::jsonb
                 ELSE jsonb_build_array('outfit-h3@1') END
        FROM runninghub.profiles WHERE id = 'default'
        ON CONFLICT (id) DO NOTHING
    """)
    op.execute("""
        INSERT INTO security.permissions(code, kind, name)
        VALUES ('page:video-generation', 'page', '视频生成')
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO security.role_permissions(role_code, permission_code)
        SELECT code, 'page:video-generation' FROM security.roles
        WHERE code IN ('admin', 'operator') ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Provider and generation audit history requires a reviewed restore"
    )
