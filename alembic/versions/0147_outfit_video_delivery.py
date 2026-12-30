"""Generated video QC lineage and Google Drive delivery records."""

from __future__ import annotations

from alembic import op

revision = "0147_outfit_video_delivery"
down_revision = "0146_video_generation_providers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE media.qc_jobs
        ADD COLUMN generation_artifact_id TEXT REFERENCES runninghub.artifacts(id)
        """)
    op.execute("CREATE UNIQUE INDEX ix_qc_generation_artifact ON media.qc_jobs(generation_artifact_id)")
    op.execute("""
        CREATE TABLE media.drive_deliveries (
            id text PRIMARY KEY,
            qc_job_id text NOT NULL REFERENCES media.qc_jobs(id),
            generation_artifact_id text NOT NULL REFERENCES runninghub.artifacts(id),
            kind text NOT NULL CONSTRAINT drive_delivery_kind CHECK (kind IN ('original','repaired')),
            source_bucket text NOT NULL,
            source_object_key text NOT NULL,
            source_sha256 text NOT NULL,
            content_type text NOT NULL DEFAULT 'video/mp4',
            size_bytes bigint,
            drive_id text,
            drive_file_id text,
            parent_id text,
            upload_state text NOT NULL DEFAULT 'pending'
                CONSTRAINT drive_delivery_state CHECK (upload_state IN ('pending','uploading','ready','error')),
            web_view_link text,
            error text,
            lease text,
            expires timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT drive_delivery_identity UNIQUE (qc_job_id, kind, source_sha256),
            CONSTRAINT drive_delivery_file_unique UNIQUE (drive_file_id)
        )
        """)
    op.execute("CREATE INDEX ix_drive_delivery_queue ON media.drive_deliveries(upload_state,created_at)")
    op.execute("""
        CREATE TABLE media.drive_exports (
            id text PRIMARY KEY,
            request_hash text NOT NULL,
            delivery_ids jsonb NOT NULL,
            state text NOT NULL DEFAULT 'pending'
                CONSTRAINT drive_export_state CHECK (state IN ('pending','ready','error')),
            zip_file_id text,
            manifest_file_id text,
            zip_sha256 text,
            manifest_sha256 text,
            error text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """)
    for table in ("drive_deliveries", "drive_exports"):
        op.execute(f"""
            CREATE TRIGGER trg_{table}_touch BEFORE UPDATE ON media.{table}
            FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()
            """)
    op.execute("""
        INSERT INTO security.permissions(code, kind, name)
        VALUES ('page:runninghub', 'page', '换装视频')
        ON CONFLICT DO NOTHING
        """)
    op.execute("""
        INSERT INTO security.role_permissions(role_code, permission_code)
        SELECT code, 'page:runninghub' FROM security.roles
        WHERE code IN ('admin','operator')
        ON CONFLICT DO NOTHING
        """)


def downgrade() -> None:
    raise RuntimeError("Generated QC lineage and Drive delivery history are retained")
