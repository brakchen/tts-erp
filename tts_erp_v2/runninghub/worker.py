"""Compatibility entry point; implementation lives in video_generation.worker."""

from __future__ import annotations

import time
from pathlib import Path

from tts_erp_v2.runninghub.client import download as _client_download
from tts_erp_v2.video_generation.contracts import OutputRef, ProviderAdapter
from tts_erp_v2.video_generation.worker import Worker as _NeutralWorker

download = _client_download


class Worker(_NeutralWorker):
    def _download_output(
        self, adapter: ProviderAdapter, output: OutputRef, destination: Path
    ) -> None:
        if output.kind == "http":
            download(output.value, destination)
        else:
            super()._download_output(adapter, output, destination)


def main() -> None:
    import argparse

    from tts_erp_v2.db.base import get_session_factory
    from tts_erp_v2.runninghub.media import ObjectStore

    parser = argparse.ArgumentParser(
        description="Persistent RunningHub worker; active dry-run batches never call RunningHub"
    )
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    worker = Worker(get_session_factory(), ObjectStore())
    while True:
        worker.run_once()
        if args.once:
            return
        time.sleep(1)


if __name__ == "__main__":
    main()
