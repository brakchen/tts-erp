"""Database-name classification shared by HTTP and script safety guards.

Keep this module independent of the HTTP/ORM stack: isolated-run identity
checks need the same fail-closed classification without starting a web app.
Destructive operations still enter the guards exposed by ``api.deps``.
"""

from __future__ import annotations

_PROD_SHAPED_DBNAMES: frozenset[str] = frozenset({"tts_erp", "tts_erp_prod"})


def is_prod_shaped_db() -> bool:
    """Classify ``TTS_ERP_DB_URL``; missing/unparseable names fail closed."""
    import os as _os
    from urllib.parse import urlparse as _urlparse

    db_url = _os.environ.get("TTS_ERP_DB_URL", "").strip()
    if not db_url:
        # A missing variable usually means the operator forgot to source .env.
        return True
    try:
        path = _urlparse(
            db_url.replace("postgresql+psycopg://", "postgresql://")
        ).path
        dbname = path.lstrip("/").split("?")[0]
    except Exception:  # noqa: BLE001 — defensive: bad URL = refuse.
        return True
    if not dbname:
        return True
    return (
        dbname in _PROD_SHAPED_DBNAMES
        or dbname.startswith("tts_erp_prod_")
    )
