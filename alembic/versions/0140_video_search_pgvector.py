"""Store versioned FashionSigLIP video embeddings in pgvector."""

from __future__ import annotations

from alembic import op

revision = "0140_video_search_pgvector"
down_revision = "0139_profit_parallel"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE SCHEMA IF NOT EXISTS video_search")
    op.execute("""
        CREATE TABLE video_search.datasets (
            id TEXT PRIMARY KEY,
            model TEXT NOT NULL,
            dimension INTEGER NOT NULL CHECK (dimension = 768),
            dtype TEXT NOT NULL CHECK (dtype = '<f4'),
            frame_fractions JSONB NOT NULL,
            ranker_version TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        INSERT INTO video_search.datasets
            (id, model, dimension, dtype, frame_fractions, ranker_version)
        VALUES
            ('sq_v1', 'Marqo/marqo-fashionSigLIP', 768, '<f4',
             '[0.05,0.15,0.28,0.42,0.56,0.70,0.84,0.95]', '1.0.0')
    """)
    op.execute("""
        CREATE TABLE video_search.videos (
            dataset_id TEXT NOT NULL REFERENCES video_search.datasets(id) ON DELETE RESTRICT,
            video_pk BIGINT NOT NULL CHECK (video_pk >= 0),
            aweme_id TEXT NOT NULL CHECK (aweme_id ~ '^[0-9]+$'),
            author_name TEXT NOT NULL CHECK (length(author_name) > 0),
            sha256 TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
            original_path TEXT NOT NULL,
            local_path TEXT NOT NULL,
            source TEXT NOT NULL,
            source_completed_at TEXT NOT NULL,
            embedding vector(768) STORAGE PLAIN NOT NULL,
            imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (dataset_id, video_pk),
            CONSTRAINT uq_video_search_aweme UNIQUE (dataset_id, aweme_id),
            CONSTRAINT ck_video_search_unit_norm
                CHECK (abs(vector_norm(embedding) - 1.0) <= 0.001)
        )
    """)
    op.execute("""
        CREATE INDEX ix_video_search_author_snapshot
        ON video_search.videos (dataset_id, author_name, video_pk)
    """)
    op.execute("""
        CREATE INDEX ix_video_search_hash
        ON video_search.videos (dataset_id, sha256, video_pk)
    """)
    op.execute("""
        CREATE TRIGGER trg_video_search_datasets_touch
        BEFORE UPDATE ON video_search.datasets
        FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()
    """)
    op.execute("""
        CREATE TRIGGER trg_video_search_videos_touch
        BEFORE UPDATE ON video_search.videos
        FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS video_search.videos")
    op.execute("DROP TABLE IF EXISTS video_search.datasets")
    op.execute("DROP SCHEMA IF EXISTS video_search")
