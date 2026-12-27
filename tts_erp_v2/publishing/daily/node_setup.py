"""Local configuration/install checks. Never imports or starts a device driver.

Uses stdlib venv/pip through the companion PowerShell entry point. No secrets
are copied into configuration or skill bundles; all writes require --apply.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

OPERATIONS = {
    "publish_device", "precheck_device", "publish_one", "verify_submission",
    "closeout_device", "verify_human_resolution",
}
PHONE_OPERATIONS = set(OPERATIONS)
SECRET_KEYS = {"token", "sessiontoken", "authorization", "apikey", "password", "secret", "credential"}
WINDOWS = os.name == "nt"
# The phone tree's only external entry declares this contract version. The
# check reads that declaration from the file and imports nothing from that tree.
PHONE_API_VERSION = 1


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("CONFIG_MUST_BE_OBJECT")  # noqa: TRY004
    return value


def _bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z]", "", key.lower())
            if normalized in SECRET_KEYS or normalized.endswith(("token", "password", "secret", "apikey")):
                raise ValueError("CONFIG_SECRET_FORBIDDEN")
            _no_secrets(item)
    elif isinstance(value, list):
        for item in value:
            _no_secrets(item)


def render_config(config: dict[str, Any], business_date: str) -> dict[str, Any]:
    """Expand only the explicit businessDate placeholder, then validate mappings."""
    if date.fromisoformat(business_date).isoformat() != business_date:
        raise ValueError("BUSINESS_DATE_INVALID")
    _no_secrets(config)
    def expand(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace("{businessDate}", business_date)
        if isinstance(value, dict):
            return {expand(k): expand(v) for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v) for v in value]
        return value
    result = expand(config)
    url = urlsplit(result["erpUrl"])
    if (url.scheme != "https" and not (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"})):
        raise ValueError("HTTPS_REQUIRED")
    if not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("INVALID_BASE_URL")
    planner, runner, adapter = (result[k] for k in ("planner", "runner", "adapter"))
    operations = set(runner["operations"])
    if not operations or not operations <= OPERATIONS:
        raise ValueError("OPERATIONS_INVALID")
    if not runner.get("clientInstance") or not isinstance(adapter.get("allowExecution"), bool):
        raise ValueError("NODE_CONFIG_INCOMPLETE")
    shops, required, sources, accounts = set(), set(), {}, set()
    for store in planner["stores"]:
        shop = store["shopPk"]
        if type(shop) is not int or shop <= 0 or shop in shops:
            raise ValueError("STORE_SCOPE_INVALID")
        shops.add(shop)
        for source in store["sources"]:
            source_id = source["sourceId"]
            directory, allowed = Path(source["directory"]), Path(source["allowedRoot"])
            if not source_id or source_id in sources or business_date not in source_id:
                raise ValueError("SOURCE_ID_MUST_BE_UNIQUE_AND_DATED")
            if not directory.is_absolute() or not allowed.is_absolute():
                raise ValueError("SOURCE_PATH_MUST_BE_ABSOLUTE")
            resolved, root = directory.resolve(), allowed.resolve()
            if not resolved.is_relative_to(root) or resolved.name != business_date:
                raise ValueError("SOURCE_DATE_OR_ROOT_MISMATCH")
            if Path(adapter["sources"].get(source_id, "")).resolve() != resolved:
                raise ValueError("PLANNER_ADAPTER_SOURCE_MISMATCH")
            sources[source_id] = str(resolved)
        for account in store["accounts"]:
            if not account.get("enabled", True):
                continue
            serial = account["deviceSerial"]
            if not serial or serial in accounts:
                raise ValueError("DEVICE_SNAPSHOT_INVALID")
            accounts.add(serial)
            if operations & PHONE_OPERATIONS:
                required |= {"device:" + serial}
    if not shops or not sources or not accounts:
        raise ValueError("EMPTY_NODE_SCOPE")
    if set(runner["shopPks"]) != shops or set(runner["resources"]) != required:
        raise ValueError("RUNNER_PLAN_SCOPE_MISMATCH")
    # Additional old-date mappings are deliberate: pending batches retain them.
    result["businessDate"] = business_date
    result["sourceBindings"] = {k: str(Path(v).resolve()) for k, v in adapter["sources"].items()}
    return result


def _write_atomic(path: Path, content: bytes) -> None:
    fd, name = tempfile.mkstemp(prefix=".daily-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare(config: dict[str, Any], business_date: str, output: Path, *, apply: bool = False) -> dict[str, Any]:
    rendered = render_config(config, business_date)
    output = output.resolve()
    target = output / business_date
    bindings_file = output / "source-bindings.json"
    old = read_json(bindings_file) if bindings_file.exists() else {}
    for key, value in rendered["sourceBindings"].items():
        if key in old and Path(old[key]).resolve() != Path(value):
            raise ValueError("SOURCE_REBIND_FORBIDDEN")
    bindings = {**old, **rendered["sourceBindings"]}
    # Every new day's adapter retains previous source identities for recovery.
    previous_adapter = target / "adapter.json"
    rendered["adapter"]["sources"] = (
        {**read_json(previous_adapter)["sources"], **rendered["sourceBindings"]}
        if previous_adapter.exists() else bindings
    )
    files = {f"{kind}.json": _bytes(rendered[kind]) for kind in ("planner", "runner", "adapter")}
    files["node.json"] = _bytes({"businessDate": business_date, "erpUrl": rendered["erpUrl"],
        "configs": {kind: f"{kind}.json" for kind in ("planner", "runner", "adapter")}})
    for name, content in files.items():
        path = target / name
        if path.exists() and path.read_bytes() != content:
            raise ValueError("EXISTING_CONFIG_DIFFERS")
    changes = [str(target / name) for name in files if not (target / name).exists()]
    if not bindings_file.exists() or bindings_file.read_bytes() != _bytes(bindings):
        changes.append(str(bindings_file))
    if apply:
        # Setup is an operator action, serialized across this output directory.
        output.mkdir(parents=True, exist_ok=True)
        lock = output / ".prepare.lock"
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as error:
            raise ValueError("NODE_PREPARE_BUSY") from error
        try:
            os.close(fd)
            # Detect a concurrent preparation that completed before lock acquisition.
            current = read_json(bindings_file) if bindings_file.exists() else {}
            if current != old:
                raise ValueError("NODE_PREPARE_RETRY")
            target.mkdir(parents=True, exist_ok=True)
            for name, content in files.items():
                path = target / name
                if path.exists() and path.read_bytes() != content:
                    raise ValueError("EXISTING_CONFIG_DIFFERS")
                if not path.exists():
                    _write_atomic(path, content)
            if str(bindings_file) in changes:
                _write_atomic(bindings_file, _bytes(bindings))
        finally:
            lock.unlink()
    return {"mode": "apply" if apply else "dry-run", "changedFiles": changes,
            "nodeDirectory": str(target), "businessDate": business_date,
            "liveEnabled": rendered["adapter"]["allowExecution"],
            "ntfsAclVerified": False, "privacyStatus": "operator_configuration_required"}


def check(config: dict[str, Any], business_date: str) -> dict[str, Any]:
    rendered = render_config(config, business_date)
    adapter, operations = rendered["adapter"], set(rendered["runner"]["operations"])
    checks: list[dict[str, Any]] = []
    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})
    record("python", sys.version_info >= (3, 13), sys.version.split()[0])
    packages = ["httpx", "tts-erp"]
    if operations & PHONE_OPERATIONS:
        packages += ["uiautomator2", "adbutils", "Pillow"]
    for package in packages:
        try:
            version = importlib.metadata.version(package)
            record("package:" + package, package != "uiautomator2" or version == "3.7.0", version)
        except importlib.metadata.PackageNotFoundError:
            record("package:" + package, False, "not installed in this interpreter")
    for source_id, directory in rendered["sourceBindings"].items():
        record("source:" + source_id, Path(directory).is_dir(), directory)
    if operations & PHONE_OPERATIONS:
        root = Path(adapter["legacyPhoneRoot"]).resolve()
        api = root / "phone_api.py"
        declared = (re.search(r"^API_VERSION\s*=\s*(\d+)\s*$", api.read_text(encoding="utf-8"), re.MULTILINE)
                    if api.is_file() else None)
        record("phoneApiVersion", declared is not None and int(declared.group(1)) == PHONE_API_VERSION,
               declared.group(1) if declared else "API_VERSION not declared")
        record("adbOnPath", bool(shutil.which("adb")), "PATH lookup only; no device probe")
        record("windowsPhoneHost", WINDOWS, os.name)
    record("lockDirectoryAbsolute", Path(adapter["lockDirectory"]).is_absolute())
    return {"ok": all(item["ok"] for item in checks), "checks": checks,
            "deviceActionsRun": False, "apiCallsRun": False,
            "liveEnabled": adapter["allowExecution"], "readiness": "local_dependencies_only",
            "ntfsAclVerified": False, "privacyStatus": "operator_configuration_required"}


def _executor_entrypoints(files: dict[str, bytes]) -> None:
    """Generate the optional host package from the offline example at install time."""
    example = "assets/node.example.json"
    if files.keys() != {example}:
        raise ValueError("SKILL_PATH_INVALID")
    config = json.loads(files[example])
    _no_secrets(config)
    if not isinstance(config, dict) or not isinstance(config.get("adapter"), dict) or (
        config["adapter"].get("allowExecution") is not False
    ):
        raise ValueError("SKILL_EXAMPLE_UNSAFE")
    cli = "python -m tts_erp_v2.publishing.daily.client_cli"
    setup = "python -m tts_erp_v2.publishing.daily.node_setup"
    files["SKILL.md"] = (
        "---\nname: tiktok-daily-executor\n"
        "description: ERP 每日视频执行、断线恢复与离线回执核验\n---\n\n"
        "[配置](references/windows.md) · 仅限已授权的设备与店铺。保留私有 journal。"
        "验证码交人工，结果未知先恢复原动作，禁止重发。\n\n"
        + "\n".join(f"- `{cli} {action} --help`" for action in (
            "run", "recover", "export-evidence", "archive-evidence", "verify-evidence",
        )) + "\n"
    ).encode()
    files["references/windows.md"] = (
        f"[配置样例](../{example})\n\n`{setup} check --help`\n\n`{setup} prepare --help`\n"
    ).encode()


def install_skill(source: Path, destination: Path, *, apply: bool = False) -> dict[str, Any]:
    source, destination = source.resolve(strict=True), destination.absolute()
    if destination == source or destination.is_relative_to(source) or not source.is_dir():
        raise ValueError("SKILL_PATH_INVALID")
    files: dict[str, bytes] = {}
    for path in source.rglob("*"):
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(source):
            raise ValueError("SKILL_LINK_OUTSIDE_PACKAGE")
        if path.is_file():
            if path.suffix not in {".md", ".json", ".yaml", ".py", ".ps1"}:
                raise ValueError("SKILL_FILE_UNEXPECTED")
            files[path.relative_to(source).as_posix()] = path.read_bytes()
    if "SKILL.md" not in files:
        if source.name != "tiktok-daily-executor":
            raise ValueError("SKILL_PATH_INVALID")
        _executor_entrypoints(files)
    for name, content in files.items():
        if name.endswith(".md"):
            for link in re.findall(r"\]\(([^)]+)\)", content.decode()):
                if "://" not in link and not link.startswith("#"):
                    referenced = ((source / name).parent / link.split("#")[0]).resolve()
                    if not referenced.is_relative_to(source) or referenced.relative_to(source).as_posix() not in files:
                        raise ValueError("SKILL_REFERENCE_NOT_PACKAGED")
    if destination.exists():
        if destination.is_junction() or any(p.is_symlink() or p.is_junction() for p in destination.rglob("*")):
            raise ValueError("SKILL_DESTINATION_DIFFERS")
        installed = {p.relative_to(destination).as_posix(): p.read_bytes()
                     for p in destination.rglob("*") if p.is_file() and not p.is_symlink()}
        if destination.is_symlink() or installed != files:
            raise ValueError("SKILL_DESTINATION_DIFFERS")
        return {"mode": "apply" if apply else "dry-run", "destination": str(destination), "changed": False}
    if apply:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".daily-skill-", dir=destination.parent))
        try:
            for name, content in files.items():
                path = temporary / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            temporary.rename(destination)
        finally:
            if temporary.exists() and temporary.resolve().is_relative_to(destination.parent.resolve()):
                shutil.rmtree(temporary)
    return {"mode": "apply" if apply else "dry-run", "destination": str(destination), "changed": True,
            "files": {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "prepare"):
        child = commands.add_parser(name)
        child.add_argument("--config", type=Path, required=True)
        child.add_argument("--date", required=True)
        if name == "prepare":
            child.add_argument("--output", type=Path, required=True)
            child.add_argument("--apply", action="store_true")
    skill = commands.add_parser("install-skill")
    skill.add_argument("--source", type=Path, required=True)
    skill.add_argument("--destination", type=Path, required=True)
    skill.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "install-skill":
            result = install_skill(args.source, args.destination, apply=args.apply)
        elif args.command == "prepare":
            result = prepare(read_json(args.config), args.date, args.output, apply=args.apply)
        else:
            result = check(read_json(args.config), args.date)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok", True) else 2
    except (ValueError, OSError, KeyError, TypeError) as error:
        code = str(error) if isinstance(error, ValueError) and re.fullmatch(r"[A-Z_]+", str(error)) else "LOCAL_CONFIGURATION_INVALID"
        print(json.dumps({"error": {"code": code}}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
