#!/usr/bin/env python
"""Static /v2 route inventory (AST only, no FastAPI import).

Why this exists
---------------
tests/access/test_route_page_coverage.py is the authoritative guard: it walks
build_app().routes and fails when a route is neither covered by
tts_erp_v2/accounts/route_pages.py nor explicitly exempted. That test needs
the runtime dependencies (fastapi/sqlalchemy/psycopg), which are not
installed on every workstation.

This probe answers the same question from source only, so the mapping table
can be authored and reviewed without booting the app. It resolves
APIRouter(prefix=...), nested router.include_router(...) and the
app.include_router(module.router, prefix=...) calls in app.py.

Usage::

    python scripts/probe_route_inventory.py            # JSON to stdout
    python scripts/probe_route_inventory.py --table    # method + path table
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "tts_erp_v2"

# --check imports tts_erp_v2.accounts.route_pages; running this file directly
# puts scripts/ on sys.path, not the project root.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _literal(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    try:
        value = ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None
    return value if isinstance(value, str) else None


class Module:
    def __init__(self, path: Path, tree: ast.Module) -> None:
        self.path = path
        self.tree = tree
        self.name = path.relative_to(ROOT).with_suffix("").as_posix().replace("/", ".")
        self.routers: dict[str, str] = {}
        self.aliases: dict[str, tuple[str, str]] = {}
        self.modules: dict[str, str] = {}
        self.routes: list[tuple[str, str, str]] = []
        self.includes: list[tuple[str, ast.AST, str]] = []


def _parse(path: Path) -> Module:
    module = Module(path, ast.parse(path.read_text(encoding="utf-8")))
    for node in ast.walk(module.tree):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            for alias in node.names:
                target = alias.asname or alias.name
                module.aliases[target] = (base, alias.name)
                module.modules[target] = f"{base}.{alias.name}" if base else alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                module.modules[alias.asname or alias.name] = alias.name

    for node in module.tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Name) and func.id == "APIRouter":
                prefix = ""
                for kw in node.value.keywords:
                    if kw.arg == "prefix":
                        prefix = _literal(kw.value) or ""
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        module.routers[target.id] = prefix

    for node in ast.walk(module.tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            func = dec.func
            if not isinstance(func, ast.Attribute) or func.attr not in HTTP_METHODS:
                continue
            if not isinstance(func.value, ast.Name):
                continue
            path = _literal(dec.args[0]) if dec.args else None
            if path is None:
                for kw in dec.keywords:
                    if kw.arg == "path":
                        path = _literal(kw.value)
            if path is None:
                continue
            module.routes.append((func.value.id, func.attr.upper(), path))

    for node in ast.walk(module.tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "include_router":
            continue
        if not isinstance(func.value, ast.Name):
            continue
        prefix = ""
        for kw in node.keywords:
            if kw.arg == "prefix":
                prefix = _literal(kw.value) or ""
        module.includes.append((func.value.id, node.args[0] if node.args else None, prefix))
    return module


def _load() -> dict[str, Module]:
    modules: dict[str, Module] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        module = _parse(path)
        modules[module.name] = module
        modules.setdefault(path.stem, module)
    return modules


def _resolve_router(
    modules: dict[str, Module], module: Module, node: ast.AST | None
) -> Module | None:
    if isinstance(node, ast.Name):
        if node.id in module.routers:
            return module
        alias = module.aliases.get(node.id)
        if alias is not None:
            base, original = alias
            for candidate in (f"{base}.{original}", base):
                target = modules.get(candidate)
                if target is not None and original in target.routers:
                    return target
        return None
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        dotted = module.modules.get(node.value.id, node.value.id)
        for candidate in (dotted, node.value.id):
            target = modules.get(candidate)
            if target is None:
                continue
            if node.attr in target.routers:
                return target
            # module.attr where attr is itself an imported APIRouter object.
            reexport = target.aliases.get(node.attr)
            if reexport is not None:
                base, original = reexport
                for inner in (f"{base}.{original}", base):
                    owner = modules.get(inner)
                    if owner is not None and original in owner.routers:
                        return owner
    return None


def _join(*parts: str) -> str:
    out = ""
    for part in parts:
        if not part:
            continue
        if not part.startswith("/"):
            part = "/" + part
        out += part.rstrip("/") if part != "/" else ""
    return out or "/"


def inventory() -> list[dict[str, str]]:
    modules = _load()
    app = modules["tts_erp_v2.app"]
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def emit(module: Module, owner: str, method: str, path: str, prefix: str) -> None:
        full = _join(prefix, module.routers.get(owner, ""), path)
        key = (method, full)
        if key in seen:
            return
        seen.add(key)
        rows.append(
            {
                "method": method,
                "path": full,
                "module": module.name,
                "handler": owner,
            }
        )

    def walk(module: Module, prefix: str, depth: int = 0) -> None:
        if depth > 4:
            return
        for owner, method, path in module.routes:
            emit(module, owner, method, path, prefix)
        for owner, target, extra in module.includes:
            if owner not in module.routers and owner != "app":
                continue
            child = _resolve_router(modules, module, target)
            if child is None:
                continue
            base = module.routers.get(owner, "") if owner != "app" else ""
            walk(child, prefix + base + extra, depth + 1)

    for owner, target, extra in app.includes:
        child = _resolve_router(modules, app, target)
        if child is None:
            continue
        walk(child, extra)
    for owner, method, path in app.routes:
        if owner == "app":
            emit(app, owner, method, path, "")
    return sorted(rows, key=lambda row: (row["path"], row["method"]))


def sample_path(template: str) -> str:
    """Turn a route template into a concrete path (``{spu_pk:int}`` -> ``1``)."""

    return "/".join(
        "1" if segment.startswith("{") and segment.endswith("}") else segment
        for segment in template.split("/")
    )


def coverage_gaps(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Routes that are neither mapped nor explicitly exempted."""

    from tts_erp_v2.accounts.route_pages import classify, page_requirement

    gaps: list[dict[str, str]] = []
    for row in rows:
        sample = sample_path(row["path"])
        if classify(row["method"], sample, {}) is not None:
            continue
        if page_requirement(row["method"], sample, {}) is not None:
            continue
        gaps.append(row)
    return gaps


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--table", action="store_true", help="print a readable table")
    parser.add_argument("--prefix", default="", help="only paths starting with this prefix")
    parser.add_argument(
        "--check",
        action="store_true",
        help="report routes with no route_pages rule and no legacy page gate",
    )
    args = parser.parse_args()
    rows = [row for row in inventory() if row["path"].startswith(args.prefix)]
    if args.check:
        gaps = coverage_gaps(rows)
        for row in gaps:
            print(f"UNMAPPED {row['method']:<7} {row['path']:<62} {row['module']}")
        print(f"\n{len(rows)} routes checked, {len(gaps)} unmapped")
        return 1 if gaps else 0
    if args.table:
        for row in rows:
            print(f"{row['method']:<7} {row['path']:<62} {row['module']}")
        print(f"\n{len(rows)} routes")
    else:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
