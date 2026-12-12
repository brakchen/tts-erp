#!/usr/bin/env python3
"""Destructive migrations must carry a recorded authorization.

A migration whose ``upgrade()`` drops a column or a table, truncates, or
deletes rows is irreversible for the data it touches. The repository already
says in prose that such a change needs explicit human authorization; this
check makes that statement enforceable instead of advisory.

Only ``upgrade()`` is inspected. ``downgrade()`` is expected to undo things
and is never flagged.

Every destructive migration must appear in the allowlist with a non-empty
authorization note (``revision_id  # 授权来源``). An entry without a note is
rejected, so "add the id to silence the gate" is not a way out.

Usage::

    python scripts/check_destructive_migrations.py [VERSIONS_DIR] [--allowlist FILE]

Exit codes: ``0`` clean, ``1`` an unauthorized destructive migration (or a
malformed allowlist entry) was found, ``2`` the tree could not be read.
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_VERSIONS = ROOT / "alembic" / "versions"
DEFAULT_ALLOWLIST = pathlib.Path(__file__).resolve().parent / "destructive_migrations_allowlist.txt"

SQL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"DROP\s+COLUMN", re.IGNORECASE), "DROP COLUMN"),
    (re.compile(r"DROP\s+TABLE", re.IGNORECASE), "DROP TABLE"),
    (re.compile(r"\bTRUNCATE\b", re.IGNORECASE), "TRUNCATE"),
    (re.compile(r"DELETE\s+FROM", re.IGNORECASE), "DELETE FROM"),
)

#: Alembic operations that destroy schema objects.
OP_CALLS = frozenset({"drop_column", "drop_table"})


def revision_of(tree: ast.Module) -> str | None:
    """The module-level ``revision`` string, if it is a plain literal."""
    for node in tree.body:
        target = None
        value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        if (
            isinstance(target, ast.Name)
            and target.id == "revision"
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            return value.value
    return None


def destructive_ops(source: str, filename: str) -> list[tuple[int, str]]:
    """Destructive operations inside ``upgrade()``, as ``(line, kind)``."""
    tree = ast.parse(source, filename=filename)
    upgrade = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "upgrade":
            upgrade = node
            break
    if upgrade is None:
        return []

    docstring = None
    first = upgrade.body[0] if upgrade.body else None
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        docstring = first.value

    found: list[tuple[int, str]] = []
    for node in ast.walk(upgrade):
        if node is docstring:
            continue
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in OP_CALLS
        ):
            found.append((node.lineno, f"op.{node.func.attr}()"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for pattern, label in SQL_PATTERNS:
                if pattern.search(node.value):
                    found.append((node.lineno, label))
                    break
    found.sort()
    return found


def load_allowlist(path: pathlib.Path) -> tuple[dict[str, str], list[str]]:
    """Return ``{revision: note}`` plus a list of malformed lines."""
    entries: dict[str, str] = {}
    problems: list[str] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if "#" not in raw:
            problems.append(f"{path.name}:{lineno}: 缺少授权来源(格式: revision_id  # 授权来源)")
            continue
        revision, _, note = raw.partition("#")
        revision, note = revision.strip(), note.strip()
        if not revision or not note:
            problems.append(f"{path.name}:{lineno}: revision 或授权来源为空")
            continue
        entries[revision] = note
    return entries, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("versions", nargs="?", type=pathlib.Path, default=DEFAULT_VERSIONS)
    parser.add_argument("--allowlist", type=pathlib.Path, default=DEFAULT_ALLOWLIST)
    args = parser.parse_args(argv)

    if not args.allowlist.is_file():
        print(f"[destructive-migrations] 找不到白名单: {args.allowlist}", file=sys.stderr)
        return 2
    if not args.versions.is_dir():
        print(f"[destructive-migrations] 找不到迁移目录: {args.versions}", file=sys.stderr)
        return 2

    allowlist, problems = load_allowlist(args.allowlist)

    unauthorized: list[str] = []
    for path in sorted(args.versions.glob("*.py")):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError) as exc:
            print(f"[destructive-migrations] 无法解析 {path}: {exc}", file=sys.stderr)
            return 2
        ops = destructive_ops(source, str(path))
        if not ops:
            continue
        revision = revision_of(tree) or path.stem
        if revision in allowlist:
            continue
        detail = ", ".join(f"{kind}@L{line}" for line, kind in ops)
        unauthorized.append(f"{path.name} (revision={revision}): {detail}")

    for problem in problems:
        print(f"[destructive-migrations] 白名单格式错误: {problem}")
    for item in unauthorized:
        print(f"[destructive-migrations] 未登记授权的破坏性迁移: {item}")

    if problems or unauthorized:
        print(
            "[destructive-migrations] 失败:破坏性迁移必须在 "
            f"{args.allowlist.name} 里登记 revision 与授权来源。"
        )
        return 1

    print("[destructive-migrations] OK — 破坏性迁移均已登记授权")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
