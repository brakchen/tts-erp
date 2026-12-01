#!/usr/bin/env python3
"""Create the private raw-archive MinIO bucket (do not run on production yet).

This script reuses the existing MINIO_* endpoint/credentials and binds the
new private bucket ``tts-erp-raw-archive`` (or RAW_ARCHIVE_MINIO_BUCKET).
It does not change the SPU/media/publish buckets, does not attach a public
read policy, and does not print credentials.

Default mode is a dry run. Pass --execute only on an environment where
creating this bucket is intended. This phase must not be executed against
production.
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually create the bucket if it is missing. Default is dry-run.",
    )
    args = parser.parse_args(argv)

    # Import late so --help works without MinIO env.
    from tts_erp_v2.storage.raw_archive import DEFAULT_BUCKET, archive_bucket_name
    from tts_erp_v2.storage.minio_client import MinioClient

    bucket = archive_bucket_name()
    print(f"target bucket: {bucket}")
    print(f"default name:  {DEFAULT_BUCKET}")
    print("policy:        private (no public download policy will be set)")
    print("note:          do not run --execute against production in this phase")
    if not args.execute:
        print("dry-run: pass --execute to create the bucket if missing")
        return 0

    client = MinioClient.from_env().with_bucket(bucket)
    if client.bucket != bucket:
        print(f"error: client bound to unexpected bucket {client.bucket}", file=sys.stderr)
        return 1
    client.ensure_bucket()
    print(f"ensured private bucket exists: {bucket}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
