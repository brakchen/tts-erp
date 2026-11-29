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
    "precheck_device", "publish_one", "verify_submission", "scan_link_candidates",
    "link_one", "verify_link", "audit_batch", "closeout_device", "verify_human_resolution",
}
PHONE_OPERATIONS = OPERATIONS - {"scan_link_candidates", "link_one", "verify_link", "audit_batch"}
SECRET_KEYS = {"token", "sessiontoken", "authorization", "apikey", "password", "secret", "credential"}
WINDOWS = os.name == "nt"


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("CONFIG_MUST_BE_OBJECT")
    return value


def _bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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
            identity, serial = account["accountId"], account["deviceSerial"]
            if not identity or not serial or not account["accountName"] or identity in accounts:
                raise ValueError("ACCOUNT_SNAPSHOT_INVALID")
            accounts.add(identity)
            if operations & PHONE_OPERATIONS:
                required |= {"account:" + identity, "device:" + serial}
        if operations - PHONE_OPERATIONS:
            required |= {"browser:shop:" + str(shop), "link:global"}
            binding = adapter.get("stores", {}).get(str(shop), {})
            if not binding.get("storeId") or not binding.get("expectedName"):
                raise ValueError("BROWSER_STORE_BINDING_MISSING")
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
        pins = {p.name: _hash(p) for p in root.glob("*.py") if p.is_file()}
        record("legacyPhoneHashes", bool(pins) and pins == adapter.get("legacyPhoneHashes"), str(root))
        required = {"run_tk_post_win.py", "publish_pipeline.py", "tk_account.py", "tk_daily_publish.py"}
        record("legacyPhoneModules", required <= pins.keys(), "files inspected without importing")
        record("adbOnPath", bool(shutil.which("adb")), "PATH lookup only; no device probe")
        record("windowsPhoneHost", WINDOWS, os.name)
    if operations - PHONE_OPERATIONS:
        node = Path(adapter.get("nodeExecutable", ""))
        record("nodeExecutable", node.is_absolute() and node.is_file() and (not WINDOWS or node.suffix.lower() == ".exe"), str(node))
        native, script = adapter.get("ziniaoExecutable"), adapter.get("ziniaoNodeScript")
        record("ziniaoEntryExclusive", bool(native) != bool(script), "configure exactly one fixed CLI entry")
        if native:
            path = Path(native)
            record("ziniaoExecutable", path.is_absolute() and path.is_file()
                   and (not WINDOWS or path.suffix.lower() == ".exe"), str(path))
        if script:
            path = Path(script)
            record("ziniaoNodeScript", path.is_absolute() and path.is_file()
                   and path.suffix.lower() in {".js", ".cjs", ".mjs"}, str(path))
    record("lockDirectoryAbsolute", Path(adapter["lockDirectory"]).is_absolute())
    return {"ok": all(item["ok"] for item in checks), "checks": checks,
            "deviceActionsRun": False, "apiCallsRun": False,
            "liveEnabled": adapter["allowExecution"], "readiness": "local_dependencies_only",
            "ntfsAclVerified": False, "privacyStatus": "operator_configuration_required"}


def install_skill(source: Path, destination: Path, *, apply: bool = False) -> dict[str, Any]:
    source, destination = source.resolve(strict=True), destination.absolute()
    if not (source / "SKILL.md").is_file() or destination == source or destination.is_relative_to(source):
        raise ValueError("SKILL_PATH_INVALID")
    files: dict[str, bytes] = {}
    for path in source.rglob("*"):
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(source):
            raise ValueError("SKILL_LINK_OUTSIDE_PACKAGE")
        if path.is_file():
            if path.suffix not in {".md", ".json", ".yaml", ".py", ".ps1"}:
                raise ValueError("SKILL_FILE_UNEXPECTED")
            files[path.relative_to(source).as_posix()] = path.read_bytes()
    for name, content in files.items():
        if name.endswith(".md"):
            for link in re.findall(r"\]\(([^)]+)\)", content.decode()):
                if "://" not in link and not link.startswith("#"):
                    referenced = (source / name).parent / link.split("#")[0]
                    if not referenced.resolve().is_relative_to(source) or not referenced.is_file():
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
