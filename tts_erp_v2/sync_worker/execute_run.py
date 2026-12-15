"""Internal short-lived worker child, never submits another request."""

from __future__ import annotations

if __name__ == "__main__":
    import sys

    from tts_erp_v2.db.base import get_session_factory
    from tts_erp_v2.sync_worker.queue import execute

    execute(get_session_factory(), int(sys.argv[2]), sys.argv[1])
