"""Audit business behaviors with actual routes, HTTP helpers and the local CodeGraph.

This is an analysis probe, not a line-coverage metric. It prints evidence for
human review and never connects to a database or an upstream service.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sqlite3
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from tts_erp_v2.app import build_app
from tts_erp_v2.sync_worker.registry import JOBS

ROOT = Path(__file__).resolve().parents[1]
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}


def literal(node: ast.AST, constants: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.JoinedStr):
        return "".join(
            literal(value, constants) if isinstance(value, ast.Constant) else "{}"
            for value in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = literal(node.left, constants), literal(node.right, constants)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" and node.args:
        return literal(node.func.value, constants)
    return None


def constants(tree: ast.Module) -> dict[str, str]:
    result: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = literal(node.value, result)
        if value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                result[target.id] = value
    return result


def expand_literal(node: ast.AST, values: dict[str, list[str]]) -> list[str] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        return values.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts = [expand_literal(value, values) if isinstance(value, ast.Constant) else ["{}"] for value in node.values]
        if any(part is None for part in parts):
            return None
        result = [""]
        for part in parts:
            result = [prefix + value for prefix in result for value in part][:32]
        return result
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = expand_literal(node.left, values), expand_literal(node.right, values)
        if left is not None and right is not None:
            return [a + b for a in left for b in right][:32]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" and node.args:
        return expand_literal(node.func.value, values)
    return None


def local_variants(function: ast.AST, tree: ast.Module) -> dict[str, list[str]]:
    values = {name: [value] for name, value in constants(tree).items()}
    if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for decorator in function.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute) or decorator.func.attr != "parametrize" or not decorator.args:
                continue
            names = literal(decorator.args[0], {})
            source = decorator.args[1] if len(decorator.args) > 1 else None
            if not names or not isinstance(source, (ast.List, ast.Tuple)):
                continue
            columns = [name.strip() for name in names.split(",")]
            for index, name in enumerate(columns):
                choices = []
                for case in source.elts:
                    item = case if len(columns) == 1 else (case.elts[index] if isinstance(case, ast.Tuple) and index < len(case.elts) else None)
                    if isinstance(item, ast.Constant) and isinstance(item.value, str):
                        choices.append(item.value)
                if choices:
                    values[name] = choices
    for node in ast.walk(function):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            evaluated = expand_literal(node.value, values)
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    if evaluated:
                        values[target.id] = evaluated
                    else:
                        values.pop(target.id, None)
        elif isinstance(node, ast.For) and isinstance(node.iter, (ast.List, ast.Tuple)):
            choices = []
            for item in node.iter.elts:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    choices.append(item.value)
                elif isinstance(item, ast.Tuple) and item.elts and isinstance(item.elts[0], ast.Constant) and isinstance(item.elts[0].value, str):
                    choices.append(item.elts[0].value)
            if choices:
                if isinstance(node.target, ast.Name):
                    values[node.target.id] = choices
                elif isinstance(node.target, ast.Tuple) and node.target.elts and isinstance(node.target.elts[0], ast.Name):
                    values[node.target.elts[0].id] = choices
    return values


def http_calls(tree: ast.Module) -> list[tuple[str, str, int, str]]:
    calls = []
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for function in functions:
        values = local_variants(function, tree)
        for node in ast.walk(function):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            method = node.func.attr.upper()
            arguments = None
            if method in METHODS and node.args:
                arguments = expand_literal(node.args[0], values)
            elif method == "REQUEST" and len(node.args) > 1:
                verbs = expand_literal(node.args[0], values)
                arguments = expand_literal(node.args[1], values)
                method = (verbs[0] if verbs else "").upper()
            for argument in arguments or []:
                if method in METHODS and "/" in argument:
                    calls.append((method, argument.split("?")[0], function.lineno, function.name))
    return calls


def route_pattern(route: str) -> re.Pattern[str]:
    parts = []
    for part in route.split("/"):
        if part.startswith("{") and part.endswith("}"):
            parts.append(".*" if part.endswith(":path}") else "[^/]+")
        else:
            parts.append(re.escape(part))
    return re.compile("/".join(parts))


def raw_path(raw: str) -> str | None:
    if "/v2/" in raw:
        return raw[raw.index("/v2/") :]
    return raw if raw.startswith("/") else None


def canonical_route(route: str) -> str:
    return "/".join("{}" if part.startswith("{") and part.endswith("}") else part for part in route.split("/"))


@lru_cache(maxsize=1)
def graph_indexes(graph: sqlite3.Connection) -> tuple[set[str], dict[str, set[str]]]:
    tests = {
        row[0]
        for row in graph.execute(
            "SELECT id FROM nodes WHERE file_path LIKE 'tests/%' "
            "AND name LIKE 'test_%' AND kind IN ('function','method')"
        )
    }
    parents: dict[str, set[str]] = defaultdict(set)
    for source, target in graph.execute("SELECT source,target FROM edges WHERE kind IN ('calls','references')"):
        parents[target].add(source)
    return tests, parents


def test_evidence(graph: sqlite3.Connection, starts: set[str]) -> set[str]:
    tests, parents = graph_indexes(graph)
    evidence = starts & tests
    frontier = starts
    seen = set(starts)
    for _ in range(3):
        following = set()
        for node in frontier:
            for parent in parents[node]:
                if parent in seen:
                    continue
                if parent in tests:
                    evidence.add(parent)
                else:
                    following.add(parent)
        seen.update(following)
        frontier = following
    return evidence


def job_calls(tree: ast.Module) -> list[tuple[str, str, str]]:
    aliases: dict[str, str] = {}
    direct: dict[tuple[str, str], set[str]] = defaultdict(set)
    dynamic: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                direct[(node.module, alias.name)].add(local)
                aliases[local] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                if isinstance(child, ast.Return) and isinstance(child.value, ast.Call):
                    call = child.value
                    if isinstance(call.func, ast.Attribute) and call.func.attr == "import_module" and call.args:
                        value = literal(call.args[0], constants(tree))
                        if value:
                            dynamic[node.name] = value
    values = constants(tree)
    results = []
    for function in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        local_aliases = dict(aliases)
        for node in ast.walk(function):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
                if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name):
                    callee = node.value.func.id
                    if callee in dynamic:
                        local_aliases[target] = dynamic[callee]
                if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute) and node.value.func.attr == "import_module":
                    value = literal(node.value.args[0], values) if node.value.args else None
                    if value:
                        local_aliases[target] = value
        has_dispatch = any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "dispatch"
            for node in ast.walk(function)
        )
        for node in ast.walk(function):
            called = set()
            if isinstance(node, ast.Name):
                called = {(module, name) for (module, name), names in direct.items() if node.id in names}
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in local_aliases:
                called = {(local_aliases[node.value.id], "__scheduled__" if has_dispatch and node.attr == "JOB_NAME" else node.attr)}
            for module, name in called:
                results.append((module, name, function.lineno, function.name))
    return results


def module_name(path: str) -> str:
    module = path.removesuffix(".py").removesuffix("/__init__")
    return module.replace("/", ".")


def implementation_candidates(graph: sqlite3.Connection, route_id: str) -> set[tuple[str, str]]:
    frontier = {row[0] for row in graph.execute("SELECT target FROM edges WHERE source=? AND kind='references'", (route_id,))}
    seen = set(frontier)
    candidates = set()
    for _ in range(2):
        following = set()
        for node in frontier:
            file_path, name = graph.execute("SELECT file_path,name FROM nodes WHERE id=?", (node,)).fetchone()
            if not file_path.startswith("tests/"):
                candidates.add((module_name(file_path), name))
            for row in graph.execute("SELECT target FROM edges WHERE source=? AND kind IN ('calls','references')", (node,)):
                target = row[0]
                if target not in seen:
                    following.add(target)
        seen.update(following)
        frontier = following
    return candidates


def graph_routes(graph: sqlite3.Connection, method: str, path: str) -> set[tuple[str, str]]:
    matches = []
    for route_id, name in graph.execute("SELECT id,name FROM nodes WHERE kind='route' AND file_path NOT LIKE 'tests/%'"):
        route_method, route_path = name.split(" ", 1)
        if route_method == method and (route_path == path or path.endswith(route_path)):
            matches.append((len(route_path), route_id))
    if not matches:
        return set()
    longest = max(length for length, _ in matches)
    route_ids = {route_id for length, route_id in matches if length == longest}
    if len(route_ids) != 1:
        return set()
    return implementation_candidates(graph, route_ids.pop())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, default=ROOT / ".codegraph" / "codegraph.db")
    parser.add_argument("--output", type=Path, default=ROOT / "frontend" / ".cache" / "business-coverage.json")
    parser.add_argument("--fail-under", type=float, default=80.0)
    args = parser.parse_args()
    graph = sqlite3.connect(f"file:{args.graph.resolve().as_posix()}?mode=ro", uri=True)
    graph_nodes = graph.execute("SELECT kind,COUNT(*) FROM nodes GROUP BY kind").fetchall()
    graph_edges = graph.execute("SELECT COUNT(*) FROM edges").fetchone()[0]

    document = build_app().openapi()
    routes = [
        (method.upper(), path)
        for path, operations in document["paths"].items()
        for method in operations
        if method in {"get", "post", "put", "patch", "delete", "head"}
    ]
    route_patterns = [(method, path, route_pattern(path)) for method, path in routes]
    helpers: dict[tuple[str, str], set[str]] = defaultdict(set)
    job_helpers: dict[str, set[str]] = defaultdict(set)
    references: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path in sorted(ROOT.joinpath("tests").rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        relative = path.relative_to(ROOT).as_posix()
        nodes = graph.execute("SELECT id,start_line,name FROM nodes WHERE file_path=?", (relative,)).fetchall()
        ids = {(line, name): node_id for node_id, line, name in nodes}
        for method, raw, line, function in http_calls(tree):
            sample = raw_path(raw)
            if sample is None:
                continue
            for route_method, route, pattern in route_patterns:
                matches = canonical_route(route) == sample if "{}" in sample else pattern.fullmatch(sample)
                if method == route_method and matches:
                    helpers[(route_method, route)].add(ids.get((line, function), f"missing:{path}:{line}:{function}"))
        for module, name, line, function in job_calls(tree):
            references[(module, name)].add(ids.get((line, function), f"missing:{relative}:{line}:{function}"))
            for job_name, spec in JOBS.items():
                if module == spec.module_path and name in {spec.entrypoint, "__scheduled__"}:
                    job_helpers[job_name].update(test_evidence(
                        graph, {ids.get((line, function), f"missing:{relative}:{line}:{function}")},
                    ))

    reference_evidence = {key: test_evidence(graph, values) for key, values in references.items()}
    route_report = []
    for method, path, _pattern in route_patterns:
        http_evidence = test_evidence(graph, helpers[(method, path)])
        service_evidence = set()
        for candidate in graph_routes(graph, method, path):
            service_evidence.update(reference_evidence.get(candidate, set()))
        evidence = http_evidence | service_evidence
        route_report.append({
            "method": method, "path": path, "testCount": len(evidence), "tests": sorted(evidence),
            "httpTests": len(http_evidence), "serviceTests": len(service_evidence),
        })
    documented = {(entry["method"], entry["path"]) for entry in route_report}
    for route_id, route_name, file_path in graph.execute(
        "SELECT id,name,file_path FROM nodes WHERE kind='route' AND file_path NOT LIKE 'tests/%'",
    ):
        method, relative = route_name.split(" ", 1)
        if file_path == "tts_erp_v2/app.py" and relative == "/healthz":
            path = relative
        elif file_path.startswith("tts_erp_v2/device_agents/"):
            path = relative if relative.startswith("/v2/") else "/v2/device-agents" + relative
        else:
            continue
        if (method, path) in documented:
            continue
        http_evidence = test_evidence(graph, helpers[(method, path)])
        service_evidence = set()
        for candidate in implementation_candidates(graph, route_id):
            service_evidence.update(reference_evidence.get(candidate, set()))
        evidence = http_evidence | service_evidence
        route_report.append({
            "method": method, "path": path, "testCount": len(evidence), "tests": sorted(evidence),
            "httpTests": len(http_evidence), "serviceTests": len(service_evidence), "includeInSchema": False,
        })

    jobs = []
    for name, spec in JOBS.items():
        jobs.append({"name": name, "module": spec.module_path, "entrypoint": spec.entrypoint,
                     "testCount": len(job_helpers[name]), "tests": sorted(job_helpers[name])})
    linked_routes = sum(bool(entry["testCount"]) for entry in route_report)
    linked_jobs = sum(bool(entry["testCount"]) for entry in jobs)
    route_coverage = linked_routes * 100 / len(route_report)
    job_coverage = linked_jobs * 100 / len(jobs)
    overall_coverage = (linked_routes + linked_jobs) * 100 / (len(route_report) + len(jobs))
    report = {
        "schemaVersion": 1,
        "graph": {"nodesByKind": dict(graph_nodes), "edges": graph_edges},
        "scope": "Actual OpenAPI and hidden device operations plus scheduler entrypoints; HTTP and implementation evidence, never line coverage.",
        "coverage": {
            "routePercent": route_coverage, "jobPercent": job_coverage, "overallPercent": overall_coverage,
            "linkedRoutes": linked_routes, "totalRoutes": len(route_report),
            "linkedJobs": linked_jobs, "totalJobs": len(jobs),
        },
        "routes": route_report,
        "jobs": jobs,
        "unlinkedRoutes": [entry["path"] for entry in route_report if not entry["testCount"]],
        "unlinkedJobs": [entry["name"] for entry in jobs if not entry["testCount"]],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Route behaviors: {linked_routes}/{len(route_report)} linked; jobs: {linked_jobs}/{len(jobs)} linked")
    print("Unlinked routes:", *report["unlinkedRoutes"], sep="\n")
    print("Unlinked jobs:", report["unlinkedJobs"])
    print(f"Business behavior coverage: {overall_coverage:.2f}% (required > {args.fail_under:.2f}%)")
    print(f"Report: {args.output}")
    return int(overall_coverage <= args.fail_under)


if __name__ == "__main__":
    raise SystemExit(main())
