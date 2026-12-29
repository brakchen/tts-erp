#!/usr/bin/env python3
"""Regenerate docs/schema/schema_tts_erp.sql from a live tts_erp-shaped PG database.

Run:
    python3 scripts/regen_schema.py --db-url postgresql://postgres@localhost/tts_erp_test_template
    TTS_ERP_DB_URL=URL python3 scripts/regen_schema.py   # 环境变量覆盖
    PG_DUMP=/path/to/pg_dump python3 scripts/regen_schema.py   # pg_dump 不在 PATH 时

库 URL 解析优先级：`--db-url` > 环境变量 `TTS_ERP_DB_URL` > `.env` 文件。

**本脚本只读库（pg_dump），不写任何数据库** —— 产物是
``docs/schema/schema_tts_erp.sql`` 文本快照。**只对跑完全部迁移的库执行**
（推荐 ``tts_erp_test_template``，先确认它在当前 alembic head；或临时 clone
后跑完迁移的 test 库）。不要从落后于 head 的库（如旧的 ``tts_erp_v3_test``）
生成快照，那会把旧结构写进文档。

What it does:
  1. Runs `pg_dump --schema-only --no-owner --no-privileges
     --no-tablespaces --no-comments` on the host (no docker),
     connecting with the URL above.
  2. Cleans the dump:
       - Strips `\\restrict ...` security token (NOT for source control)
       - Keeps CREATE SEQUENCE / ALTER SEQUENCE (pg_dump decomposes
         SERIAL/BIGSERIAL into column + sequence + SET DEFAULT; dropping any
         piece breaks inserts on a fresh replay), rewriting CREATE SEQUENCE
         to IF NOT EXISTS for idempotency
       - Adds IF NOT EXISTS to CREATE TABLE / CREATE FUNCTION for
         idempotency (docs/schema/schema_tts_erp.sql is meant to be re-runnable)
       - Strips `pg_catalog.set_config` lines (session-only noise)
  3. Writes the cleaned dump to docs/schema/schema_tts_erp.sql with a header banner.

Why a script, not a manual edit:
  - As of 2026-08-25 the schema.sql had drifted from reality (missing 7 new
    tables; wrong `order_status` vs `order_status_name`). Drift was found
    when healthz / sync / db inspection disagreed.
  - Re-running this script after any future schema change is the only
    way to keep schema.sql authoritative.

The script is intentionally dumb (no AST parsing of SQL, just text
transformations of pg_dump output). If pg_dump format changes
substantively, the script needs updating — which is fine because
that means schema.sql was probably going to be inaccurate anyway.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _env_value(key: str) -> str | None:
    """Read KEY=... from .env (no shell). Returns None if missing."""
    if not ENV_PATH.exists():
        return None
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return None


def _resolve_db_url(cli_url: str | None) -> str | None:
    """Resolve the source DB URL: --db-url > $TTS_ERP_DB_URL > .env."""
    return cli_url or os.environ.get("TTS_ERP_DB_URL") or _env_value("TTS_ERP_DB_URL")


def _redact(url: str) -> str:
    """postgresql://user:pass@host/db → postgresql://user:***@host/db."""
    return re.sub(r"://([^:]+):[^@]+@", r"://\1:***@", url)


def _pg_dump(db_url: str) -> str:
    """Run pg_dump with safe options and return the cleaned dump.

    pg_dump runs on the host (no docker indirection): it must be on PATH, or
    point ``PG_DUMP`` at the binary.
    """
    dsn, password = _libpq_dsn(db_url)
    env = os.environ.copy()
    if password:
        # Never pass the password on the command line: it would show up in the
        # process list. libpq reads it from PGPASSWORD.
        env["PGPASSWORD"] = password
    raw = subprocess.check_output(
        [
            os.environ.get("PG_DUMP", "pg_dump"),
            "--dbname",
            dsn,
            "--schema-only",
            "--no-owner",
            "--no-privileges",
            "--no-tablespaces",
            "--no-comments",
        ],
        stderr=subprocess.STDOUT,
        env=env,
    )
    return _clean(_normalize_newlines(raw.decode("utf-8")))


def _normalize_newlines(dump: str) -> str:
    """Collapse CR / CRLF runs into plain LF.

    A host pg_dump on Windows writes \r\r\n for function bodies whose source
    already carries \r\n, which would otherwise add a blank line after every
    statement in the snapshot. The committed snapshot is LF-normalized, so the
    dump has to be too — otherwise every regen from Windows emits pure noise.
    """
    return re.sub(r"\r+\n", "\n", dump).replace("\r", "\n")


def _libpq_dsn(db_url: str) -> tuple[str, str | None]:
    """SQLAlchemy URL -> (libpq DSN without password, password or None).

    pg_dump speaks libpq, so ``postgresql+psycopg://`` has to lose the driver
    suffix. The password is stripped from the DSN and returned separately so
    the caller hands it to libpq through PGPASSWORD instead of argv.
    """
    parts = urlsplit(db_url)
    if not parts.scheme.startswith("postgresql"):
        raise RuntimeError(f"not a PostgreSQL URL: {_redact(db_url)}")
    if not parts.path.strip("/"):
        raise RuntimeError(f"could not extract db name from {_redact(db_url)!r}")
    netloc = ""
    if parts.username:
        netloc += quote(unquote(parts.username), safe="") + "@"
    if parts.hostname:
        netloc += parts.hostname
        if parts.port:
            netloc += f":{parts.port}"
    dsn = urlunsplit(("postgresql", netloc, parts.path, parts.query, ""))
    password = unquote(parts.password) if parts.password else None
    return dsn, password


def _clean(dump: str) -> str:
    """Strip noise from pg_dump output."""
    lines = dump.splitlines()
    out: list[str] = []
    for line in lines:
        # Instance-level extensions (e.g. pg_stat_statements) are container
        # config. pgvector is an application type dependency and is required
        # before video_search tables can be replayed into an empty database.
        if line.startswith("CREATE EXTENSION ") and " vector " not in line:
            continue
        # The comment header for a stripped extension would otherwise be an
        # orphan line in the snapshot.
        if line.startswith("-- Name: ") and "; Type: EXTENSION;" in line:
            continue
        # Security token — NEVER commit (pg_dump ≥17 pairs \restrict with a
        # matching \unrestrict carrying a fresh random token on EVERY run; both
        # must be dropped or every regen emits a spurious one-line diff).
        if line.startswith(("\\restrict", "\\unrestrict")):
            continue
        # Session config noise
        if line.startswith("SET ") and (
            "search_path" in line
            or "statement_timeout" in line
            or "lock_timeout" in line
            or "idle_in_transaction" in line
            or "transaction_timeout" in line
            or "client_encoding" in line
            or "standard_conforming" in line
            or "check_function_bodies" in line
            or "xmloption" in line
            or "client_min_messages" in line
            or "row_security" in line
            or "default_tablespace" in line
            or "default_table_access_method" in line
        ):
            continue
        # Drop the dump-version preamble
        if line.startswith(
            ("-- Dumped from database version", "-- Dumped by pg_dump version")
        ):
            continue
        # Keep sequences, but make CREATE idempotent (Postgres 9.5+).
        # pg_dump decomposes SERIAL/BIGSERIAL into a plain column plus a
        # sequence plus ``ALTER COLUMN ... SET DEFAULT nextval(...)``; dropping
        # the sequence (or its default) silently breaks app inserts on a fresh
        # replay, and orphaning the ``AS <type>`` clause breaks the dump
        # syntactically. Re-running SET DEFAULT / ALTER SEQUENCE ... OWNED BY
        # is a harmless no-op.
        if line.startswith("CREATE SEQUENCE "):
            line = line.replace("CREATE SEQUENCE ", "CREATE SEQUENCE IF NOT EXISTS ", 1)
        if line == "CREATE FUNCTION" or line.startswith("CREATE FUNCTION "):
            # pass through
            pass
        # Add IF NOT EXISTS to CREATE TABLE (Postgres 9.1+).
        if line.startswith("CREATE TABLE "):
            line = line.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
        # CREATE FUNCTION does not support IF NOT EXISTS in Postgres (any
        # version as of 18). Use CREATE OR REPLACE FUNCTION for idempotency.
        if line.startswith("CREATE FUNCTION "):
            line = line.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)
        # CREATE INDEX supports IF NOT EXISTS (Postgres 9.5+); the UNIQUE
        # variant needs the same treatment (partial unique indexes like
        # uq_daily_batch_day are emitted this way).
        if line.startswith("CREATE INDEX "):
            line = line.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
        if line.startswith("CREATE UNIQUE INDEX "):
            line = line.replace(
                "CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1
            )
        # CREATE TRIGGER: IF NOT EXISTS is not supported in any PG version (even
        # though docs claim PG 14+ — actual error). Use OR REPLACE for idempotency.
        if line.startswith("CREATE TRIGGER "):
            line = line.replace("CREATE TRIGGER ", "CREATE OR REPLACE TRIGGER ", 1)
        # Keep "ALTER TABLE ONLY ... ALTER COLUMN id SET DEFAULT nextval(...)":
        # pg_dump decomposes SERIAL/BIGSERIAL into column + sequence + default,
        # and the default is the piece app inserts rely on. Re-running the
        # ALTER is a harmless no-op.
        if line.strip() == "-- Name: " and False:  # placeholder
            continue
        # Skip the "Type: TABLE / Schema: public / Owner: -" comment blocks
        if line.strip().startswith("-- Owner:") or line.strip() == "--":
            # Keep `--` separators that look meaningful
            if line.strip() in ("--",):
                continue
            if "Owner:" in line:
                continue
        out.append(line)
    return "\n".join(out) + "\n"


TTS_HEADER = """-- =============================================================================
-- tts_erp schema (regenerated by scripts/regen_schema.py)
-- =============================================================================
--
-- DO NOT EDIT BY HAND. Run `python3 scripts/regen_schema.py` after any
-- schema change (every merged migration); it rewrites docs/schema/schema_tts_erp.sql.
--
-- To apply:
--     docker exec -i postgres psql -U postgres -d tts_erp < docs/schema/schema_tts_erp.sql
--
-- FK policy (2026-08-27): sync-mirror tables carry NO foreign keys.
-- Writes are idempotent upserts keyed by natural primary keys; parents
-- are always written before children by the sync layer. The one legacy
-- exception (logistics_events → orders) was dropped in Wave 2 together
-- with that dead table.
--
-- Idempotency:
--   - CREATE TABLE / CREATE SEQUENCE / CREATE INDEX / CREATE TRIGGER use
--     IF NOT EXISTS / OR REPLACE — re-applying is safe.
--   - ALTER TABLE ... ADD CONSTRAINT is NOT idempotent in PG 18; on a
--     populated DB a re-apply emits "already exists" notices (harmless).
--   - ALTER SEQUENCE ... OWNED BY and ALTER COLUMN ... SET DEFAULT nextval
--     re-apply as harmless no-ops; the SET DEFAULT lines are required —
--     pg_dump decomposes SERIAL/BIGSERIAL and app inserts rely on the default.
--
-- Designed target is "fresh DB clean apply". Do not re-run against a
-- populated production DB without reading the diff carefully.
-- =============================================================================

"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    cli_url: str | None = None
    if "--db-url" in args:
        i = args.index("--db-url")
        if i + 1 >= len(args):
            sys.stderr.write("fatal: --db-url requires a value\n")
            return 2
        cli_url = args[i + 1]
        del args[i : i + 2]
    if args:
        sys.stderr.write(f"fatal: unexpected arguments: {args}\n")
        return 2

    tts_url = _resolve_db_url(cli_url)
    if not tts_url:
        sys.stderr.write(
            f"fatal: no DB URL (pass --db-url, set TTS_ERP_DB_URL, or add it to {ENV_PATH})\n"
        )
        return 1

    sys.stderr.write(f"# source: {_redact(tts_url)}\n")
    out_dir = Path(__file__).resolve().parent.parent

    tts_dump = _pg_dump(tts_url)
    out_path = out_dir / "docs" / "schema" / "schema_tts_erp.sql"
    out_path.write_text(TTS_HEADER + tts_dump, encoding="utf-8")
    sys.stderr.write("# wrote docs/schema/schema_tts_erp.sql\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
