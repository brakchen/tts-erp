from __future__ import annotations

from scripts.regen_schema import _clean


def test_schema_snapshot_keeps_pgvector_but_drops_instance_extensions() -> None:
    dump = """CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements WITH SCHEMA public;
CREATE TABLE video_search.example (embedding vector(768));
"""
    cleaned = _clean(dump)
    assert "CREATE EXTENSION IF NOT EXISTS vector" in cleaned
    assert "pg_stat_statements" not in cleaned
    assert "CREATE TABLE IF NOT EXISTS video_search.example" in cleaned
