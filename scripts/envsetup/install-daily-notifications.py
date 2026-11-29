#!/usr/bin/env python3
"""Render/check an independent notification unit. Installation never starts it.

Usage (human-operated on the application host):
  python3 scripts/envsetup/install-daily-notifications.py --repo /opt/tts-erp \
    --env-file /opt/tts-erp/.env --service-user <existing-user> --check
  # Repeat with --dry-run to review, then --install as root to copy the unit.

No database, migrations, network requests, service restarts or secret reads.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

UNIT_NAME = "tts-erp-daily-notifications.service"
TEMPLATE = Path(__file__).resolve().parents[1] / "systemd" / UNIT_NAME


class InstallError(ValueError):
    pass


def safe_path(value):
    # Explicitly reject shell/systemd interpolation and ambiguous path segments.
    if not isinstance(value, str) or not re.fullmatch(r"/[A-Za-z0-9_./@+-]+", value) or any(p in {".", ".."} for p in value.split("/")):
        raise InstallError("ABSOLUTE_SIMPLE_PATH_REQUIRED")
    return Path(value)


def render_unit(repo, env_file, service_user, python=None):
    repo, env_file = safe_path(str(repo)), safe_path(str(env_file))
    python = safe_path(str(python)) if python else repo / ".venv/bin/python"
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", service_user):
        raise InstallError("SERVICE_USER_INVALID")
    rendered = TEMPLATE.read_text(encoding="utf-8")
    for key, value in {"REPO_ROOT": repo, "ENV_FILE": env_file, "SERVICE_USER": service_user, "PYTHON": python}.items():
        rendered = rendered.replace(f"@{key}@", str(value))
    return rendered


def check_files(repo, env_file, service_user, python=None):
    import pwd
    repo, env_file = Path(repo), Path(env_file)
    python = Path(python) if python else repo / ".venv/bin/python"
    try:
        user = pwd.getpwnam(service_user)
    except KeyError:
        raise InstallError("SERVICE_USER_NOT_FOUND") from None
    if not (repo / "tts_erp_v2/publishing/daily/notifications.py").is_file():
        raise InstallError("NOTIFICATION_MODULE_MISSING")
    if not python.is_file() or not os.access(python, os.X_OK):
        raise InstallError("PYTHON_EXECUTABLE_MISSING")
    if not env_file.is_file() or env_file.is_symlink():
        raise InstallError("ENV_FILE_MISSING_OR_SYMLINK")
    info = env_file.stat()
    if stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid not in {0, user.pw_uid}:
        raise InstallError("ENV_FILE_OWNER_PRIVATE_REQUIRED")


def install_unit(rendered, unit_dir):
    """An explicit install only replaces the reviewed unit; never systemctl."""
    if os.geteuid() != 0:
        raise InstallError("SYSTEM_UNIT_INSTALL_REQUIRES_ROOT")
    directory = safe_path(str(unit_dir))
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / UNIT_NAME
    if target.is_symlink():
        raise InstallError("UNIT_SYMLINK_REJECTED")
    if target.exists() and target.read_text(encoding="utf-8") == rendered:
        return False
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         prefix=".daily-notification-", delete=False) as handle:
            temporary = handle.name
            os.chmod(temporary, 0o644)
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only file/user checks (default)")
    mode.add_argument("--dry-run", action="store_true", help="print unit only; no writes or service commands")
    mode.add_argument("--install", action="store_true", help="human-only explicit unit installation; does not enable/start/restart")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--service-user", required=True)
    parser.add_argument("--python")
    parser.add_argument("--unit-dir", default="/etc/systemd/system")
    args = parser.parse_args(argv)
    try:
        rendered = render_unit(args.repo, args.env_file, args.service_user, args.python)
        safe_path(args.unit_dir)
        if args.dry_run:
            print(rendered, end="")
            return 0
        if sys.platform != "linux":
            raise InstallError("LINUX_SYSTEMD_HOST_REQUIRED")
        check_files(args.repo, args.env_file, args.service_user, args.python)
        if args.install:
            changed = install_unit(rendered, args.unit_dir)
            print("UNIT_INSTALLED" if changed else "UNIT_UNCHANGED")
            print(f"Next (manual): systemd-analyze verify {args.unit_dir}/{UNIT_NAME}")
            print(f"Next (manual, after configuration/migration review): systemctl daemon-reload; systemctl enable --now {UNIT_NAME}")
        else:
            print("FILES_CHECKED_NO_SERVICES_CHANGED")
        return 0
    except InstallError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("NOTIFICATION_UNIT_CHECK_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
