"""Local GPU node and video review queue."""

from __future__ import annotations

from alembic import op

revision = "0143_video_qc"
down_revision = "0142_video_search_drive_file_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE media.qc_nodes (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT FALSE, info JSONB NOT NULL, seen TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE media.qc_jobs (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, actor TEXT NOT NULL,
            source BIGINT REFERENCES media.media_assets(id), reference BIGINT REFERENCES media.media_assets(id),
            target TEXT REFERENCES media.qc_nodes(id), node TEXT REFERENCES media.qc_nodes(id),
            state TEXT NOT NULL CONSTRAINT qc_job_state CHECK (state IN ('queued','running','done','error')),
            settings JSONB NOT NULL, lease TEXT, expires TIMESTAMPTZ, attempts INTEGER NOT NULL DEFAULT 0,
            result JSONB, review JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TRIGGER trg_qc_nodes_touch BEFORE UPDATE ON media.qc_nodes
        FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()
    """)
    op.execute("""
        CREATE TRIGGER trg_qc_jobs_touch BEFORE UPDATE ON media.qc_jobs
        FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()
    """)
    op.execute("CREATE INDEX ix_qc_queue ON media.qc_jobs(state,created_at)")
    op.execute("""
        INSERT INTO security.permissions(code,kind,name) VALUES ('page:video-qc','page','视频质检')
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO security.role_permissions(role_code,permission_code)
        SELECT code,'page:video-qc' FROM security.roles WHERE code IN ('admin','operator')
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    # Retain evidence and job history. No automated destructive downgrade.
    raise NotImplementedError("Restore a database snapshot to revert the QC ledger")
