"""Render/check/install the independent bi-cockpit pre-aggregation units.

Adapted from scripts/envsetup/install-daily-notifications.py: same render /
check / atomic-install contract, extended to a service + timer pair. Installing
never enables or starts anything.

Usage (human-operated on the application host):
  python3 scripts/envsetup/install-bi-preagg.py --repo /opt/tts-erp \
    --env-file /opt/tts-erp/.env --service-user <existing-user> --check
  # Repeat with --dry-run to review, then --install as root to copy the units.
  # Activation stays manual:
  #   systemctl daemon-reload && systemctl enable --now tts-erp-bi-preagg.timer

No database, migrations, network requests, service restarts or secret reads.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

UNIT_NAMES = ("tts-erp-bi-preagg.service", "tts-erp-bi-preagg.timer")
TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "systemd"
MODULE_RELATIVE = "tts_erp_v2/analytics/bi_preagg.py"
# bi_preagg 拆成包后（tts_erp_v2/analytics/bi_preagg/__init__.py + __main__.py），
# 同一路径不再是文件；两种形态都要认，否则生产机 --check/--install 会误报缺模块。
MODULE_PACKAGE_RELATIVE = "tts_erp_v2/analytics/bi_preagg/__init__.py"


class InstallError(ValueError):
    pass


def safe_path(value):
    # Explicitly reject shell/systemd interpolation and ambiguous path segments.
    if not isinstance(value, str) or not re.fullmatch(r"/[A-Za-z0-9_./@+-]+", value) or any(p in {".", ".."} for p in value.split("/")):
        raise InstallError("ABSOLUTE_SIMPLE_PATH_REQUIRED")
    return Path(value)


def render_units(repo, env_file, service_user, python=None):
    repo, env_file = safe_path(str(repo)), safe_path(str(env_file))
    python = safe_path(str(python)) if python else repo / ".venv/bin/python"
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", service_user):
        raise InstallError("SERVICE_USER_INVALID")
    rendered = {}
    for name in UNIT_NAMES:
        unit = (TEMPLATE_DIR / name).read_text(encoding="utf-8")
        for key, value in {
            "REPO_ROOT": repo,
            "ENV_FILE": env_file,
            "SERVICE_USER": service_user,
            "PYTHON": python,
        }.items():
            unit = unit.replace(f"@{key}@", str(value))
        rendered[name] = unit
    return rendered


def check_files(repo, env_file, service_user, python=None):
    import pwd
    repo, env_file = Path(repo), Path(env_file)
    python = Path(python) if python else repo / ".venv/bin/python"
    try:
        user = pwd.getpwnam(service_user)
    except KeyError:
        raise InstallError("SERVICE_USER_NOT_FOUND") from None
    if not ((repo / MODULE_RELATIVE).is_file() or (repo / MODULE_PACKAGE_RELATIVE).is_file()):
        raise InstallError("PREAGG_MODULE_MISSING")
    if not python.is_file() or not os.access(python, os.X_OK):
        raise InstallError("PYTHON_EXECUTABLE_MISSING")
    if not env_file.is_file() or env_file.is_symlink():
        raise InstallError("ENV_FILE_MISSING_OR_SYMLINK")
    info = env_file.stat()
    if stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid not in {0, user.pw_uid}:
        raise InstallError("ENV_FILE_OWNER_PRIVATE_REQUIRED")


def install_units(rendered, unit_dir):
    """An explicit install only replaces the reviewed units; never systemctl."""
    if os.geteuid() != 0:
        raise InstallError("SYSTEM_UNIT_INSTALL_REQUIRES_ROOT")
    directory = safe_path(str(unit_dir))
    directory.mkdir(parents=True, exist_ok=True)
    changed = []
    for name in UNIT_NAMES:
        content = rendered[name]
        target = directory / name
        if target.is_symlink():
            raise InstallError("UNIT_SYMLINK_REJECTED")
        if target.exists() and target.read_text(encoding="utf-8") == content:
            continue
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=directory,
                prefix=".bi-preagg-", delete=False,
            ) as handle:
                temporary = handle.name
                os.chmod(temporary, 0o644)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
        changed.append(name)
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only file/user checks (default)")
    mode.add_argument("--dry-run", action="store_true", help="print units only; no writes or service commands")
    mode.add_argument("--install", action="store_true", help="human-only explicit unit installation; does not enable/start/restart")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--service-user", required=True)
    parser.add_argument("--python")
    parser.add_argument("--unit-dir", default="/etc/systemd/system")
    args = parser.parse_args(argv)
    try:
        rendered = render_units(args.repo, args.env_file, args.service_user, args.python)
        safe_path(args.unit_dir)
        if args.dry_run:
            for name in UNIT_NAMES:
                print(f"# ---- {name} ----")
                print(rendered[name], end="")
            return 0
        if sys.platform != "linux":
            raise InstallError("LINUX_SYSTEMD_HOST_REQUIRED")
        check_files(args.repo, args.env_file, args.service_user, args.python)
        if args.install:
            changed = install_units(rendered, args.unit_dir)
            print("UNITS_INSTALLED" if changed else "UNITS_UNCHANGED")
            for name in UNIT_NAMES:
                print(f"Next (manual): systemd-analyze verify {args.unit_dir}/{name}")
            print("Next (manual): systemctl daemon-reload; systemctl enable --now tts-erp-bi-preagg.timer")
        else:
            print("FILES_CHECKED_NO_SERVICES_CHANGED")
        return 0
    except InstallError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("BI_PREAGG_UNIT_CHECK_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
