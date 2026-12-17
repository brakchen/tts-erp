#!/usr/bin/env python3
"""AGENTS.md 五条规则的纯静态门禁。

把 AGENTS.md 里只靠文字约束的五条规则做成 CI 可拦截的检查：

1. async def 函数体内不得做同步数据库操作（psycopg/psycopg2 属性访问、
   Session(/SessionLocal(、未 await 的 .execute/.commit/.scalars/.scalar
   调用）。嵌套的 def / lambda / 内部类按定义排除。
2. 凭证只能走 tts_erp_v2.proxy.token_service：不得查询旧表 oauth_tokens，
   不得直接调用 decrypt / Fernet。
3. scripts/*.py 文件名必须是 oneoff_ / probe_ / smoke_ / dump_ 前缀，
   或在白名单登记为常驻脚本。
4. AGENTS.md 里反引号引用的 docs/... 路径必须存在（只查这一个文件）。
5. alembic/versions/*.py 的 revision 长度不得超过 32。

存量违规登记在 scripts/repo_rules_allowlist.txt（每行必须写原因），
新增违规才失败。纯静态：只用 ast 与文本，不连库、不读 .env、不 import
应用代码。

Usage::

    python scripts/check_repo_rules.py [ROOT] [--allowlist FILE]

Exit codes: 0 通过；1 存在新增违规或白名单格式错误；2 读不到必要文件
（AGENTS.md / 白名单 / 扫描文件无法解析）。
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys
from dataclasses import dataclass

ROOT = pathlib.Path(__file__).resolve().parents[1]

#: 扫描 Python 文件时整体跳过的目录名。plugins/ 与 uiautomator2/ 是外部子模块；
#: docs/ 是文档与历史归档（AGENTS.md 明确不得执行归档代码）；dist/build 是
#: 前端构建产物（node_modules 已在其中）。
EXCLUDED_DIR_NAMES = frozenset(
    {
        "plugins",
        "uiautomator2",
        ".worktrees",
        ".git",
        "node_modules",
        "dist",
        "build",
        "docs",
        "__pycache__",
        ".venv",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)

RULE_TITLES: dict[int, str] = {
    1: "async handler 内同步数据库操作",
    2: "凭证访问必须走 tts_erp_v2.proxy.token_service",
    3: "scripts/*.py 命名",
    4: "AGENTS.md 引用的 docs 路径存在",
    5: "alembic revision id 长度 <= 32",
}

# ─── 规则 1 ───────────────────────────────────────────────────────────
SYNC_DRIVERS = frozenset({"psycopg", "psycopg2"})
SYNC_SESSION_CONSTRUCTORS = frozenset({"Session", "SessionLocal"})
SYNC_SESSION_CALLS = frozenset({"execute", "commit", "scalars", "scalar"})

# ─── 规则 2 ───────────────────────────────────────────────────────────
#: 允许直接接触凭证模型 / 解密 / 旧表名的文件。AGENTS.md §3 原文只写了
#: "Credentials must go through token_service; never query legacy oauth_tokens
#: or decrypt integration.credentials directly."，没有写模型定义与迁移例外；
#: 这里的例外属于模型定义与历史迁移的实现需要，已在交付报告中标注待定。
RULE2_EXEMPT_EXACT = frozenset({"tts_erp_v2/proxy/token_service.py"})
RULE2_EXEMPT_PREFIXES = (
    "tts_erp_v2/db/models/",
    "alembic/versions/",
    "tests/",
)
OAUTH_SQL_RE = re.compile(
    r"\b(?:from|join|into|update|table)\s+(?:[A-Za-z_][A-Za-z0-9_]*\.)?oauth_tokens\b",
    re.IGNORECASE,
)
DECRYPT_CALL_NAMES = frozenset({"decrypt", "decrypt_credentials", "Fernet"})

# ─── 规则 3 ───────────────────────────────────────────────────────────
SCRIPT_PREFIX_RE = re.compile(r"^(?:oneoff_|probe_|smoke_|dump_)")

# ─── 规则 4 ───────────────────────────────────────────────────────────
BACKTICK_RE = re.compile("\x60([^\x60\\n]+)\x60")

# ─── 规则 5 ───────────────────────────────────────────────────────────
MAX_REVISION_LENGTH = 32


@dataclass(frozen=True)
class Finding:
    """一条命中的违规。target 用于白名单匹配与输出。"""

    rule: int
    target: str
    reason: str


@dataclass(frozen=True)
class AllowEntry:
    rule: int
    target: str
    reason: str


def iter_python_files(root: pathlib.Path):
    """遍历扫描范围内的 Python 文件，产出 (path, 相对路径 posix)。"""
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(part in EXCLUDED_DIR_NAMES for part in rel.parts[:-1]):
            continue
        yield path, rel.as_posix()


def _walk_async_body(nodes, parent: ast.AST | None = None):
    """遍历 async 函数体，跳过嵌套的 def / async def / lambda / 内部类。"""
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield parent, node
        yield from _walk_async_body(ast.iter_child_nodes(node), node)


def rule1_findings(rel: str, tree: ast.Module) -> list[Finding]:
    """规则 1：async 函数体内的同步数据库调用。"""
    findings: list[Finding] = []
    seen: set[tuple[str, str]] = set()

    def add(line: int, message: str) -> None:
        key = (f"{rel}:{line}", message)
        if key in seen:
            return
        seen.add(key)
        findings.append(Finding(1, f"{rel}:{line}", message))

    for func in ast.walk(tree):
        if not isinstance(func, ast.AsyncFunctionDef):
            continue
        for parent, node in _walk_async_body(func.body):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in SYNC_DRIVERS
            ):
                add(node.lineno, f"async 函数 {func.name} 内访问同步驱动 {node.value.id}.{node.attr}")
            elif isinstance(node, ast.Call):
                callee = node.func
                if isinstance(callee, ast.Name) and callee.id in SYNC_SESSION_CONSTRUCTORS:
                    add(node.lineno, f"async 函数 {func.name} 内创建同步会话 {callee.id}()")
                elif isinstance(callee, ast.Attribute) and callee.attr in SYNC_SESSION_CALLS:
                    # 被 await 的 .execute() 属于异步会话调用，不判违规。
                    if isinstance(parent, ast.Await):
                        continue
                    add(node.lineno, f"async 函数 {func.name} 内同步调用 .{callee.attr}()")
    findings.sort(key=lambda f: f.target)
    return findings


def _rule2_exempt(rel: str) -> bool:
    return rel in RULE2_EXEMPT_EXACT or rel.startswith(RULE2_EXEMPT_PREFIXES)


def rule2_findings(rel: str, tree: ast.Module) -> list[Finding]:
    """规则 2：旧表 oauth_tokens 查询与直接解密调用。"""
    if _rule2_exempt(rel):
        return []
    findings: list[Finding] = []
    seen: set[tuple[str, str]] = set()

    def add(line: int, message: str) -> None:
        key = (f"{rel}:{line}", message)
        if key in seen:
            return
        seen.add(key)
        findings.append(Finding(2, f"{rel}:{line}", message))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if OAUTH_SQL_RE.search(node.value):
                add(node.lineno, "SQL 文本引用旧表 oauth_tokens")
        elif isinstance(node, ast.Name) and node.id == "oauth_tokens":
            add(node.lineno, "引用 legacy 表/模型 oauth_tokens")
        elif isinstance(node, ast.Attribute) and node.attr == "oauth_tokens":
            add(node.lineno, "访问 legacy 表/模型 oauth_tokens")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            module = getattr(node, "module", None) or ""
            names = [alias.name for alias in node.names]
            if "fernet" in module.lower() or any("fernet" in name.lower() for name in names):
                add(node.lineno, "直接导入 Fernet 解密实现")
        elif isinstance(node, ast.Call):
            callee = node.func
            name = (
                callee.id
                if isinstance(callee, ast.Name)
                else callee.attr
                if isinstance(callee, ast.Attribute)
                else None
            )
            if name in DECRYPT_CALL_NAMES:
                add(node.lineno, f"直接调用 {name}() 解密")
            elif name == "oauth_tokens":
                add(node.lineno, "select() 目标包含 legacy oauth_tokens")
    findings.sort(key=lambda f: f.target)
    return findings


def rule3_findings(root: pathlib.Path) -> list[Finding]:
    """规则 3：scripts/*.py 命名。"""
    scripts_dir = root / "scripts"
    if not scripts_dir.is_dir():
        return []
    findings: list[Finding] = []
    for path in sorted(scripts_dir.glob("*.py")):
        if path.name == "__init__.py":
            continue
        if SCRIPT_PREFIX_RE.match(path.name):
            continue
        target = f"scripts/{path.name}"
        findings.append(
            Finding(
                3,
                target,
                "scripts/*.py 需带 oneoff_/probe_/smoke_/dump_ 前缀，或在此白名单登记为常驻脚本",
            )
        )
    return findings


def rule4_findings(root: pathlib.Path) -> list[Finding]:
    """规则 4：AGENTS.md 反引号引用的 docs 路径存在。"""
    agents = root / "AGENTS.md"
    text = agents.read_text(encoding="utf-8")
    findings: list[Finding] = []
    seen: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in BACKTICK_RE.finditer(line):
            token = match.group(1).strip()
            if not token.startswith("docs/") or token in seen:
                continue
            seen.add(token)
            if not (root / token).exists():
                findings.append(
                    Finding(4, token, f"AGENTS.md:{lineno} 引用的 docs 路径不存在")
                )
    return findings


def revision_of(tree: ast.Module) -> str | None:
    """迁移模块顶层的 revision 字符串字面量。"""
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


def rule5_findings(root: pathlib.Path) -> list[Finding]:
    """规则 5：alembic revision id 长度 <= 32。"""
    versions_dir = root / "alembic" / "versions"
    if not versions_dir.is_dir():
        return []
    findings: list[Finding] = []
    for path in sorted(versions_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        revision = revision_of(tree)
        if revision is not None and len(revision) > MAX_REVISION_LENGTH:
            target = f"alembic/versions/{path.name}"
            findings.append(
                Finding(
                    5,
                    target,
                    f"revision {revision!r} 长度 {len(revision)} 超过 {MAX_REVISION_LENGTH}",
                )
            )
    return findings


_LINE_TARGET_RE = re.compile(r"^[^\s:]+\.py:[1-9][0-9]*$")


def _validate_target(rule: int, target: str) -> str | None:
    if rule in (1, 2) and not _LINE_TARGET_RE.match(target):
        return "目标必须是 文件:行号"
    if rule == 3 and not (target.startswith("scripts/") and target.endswith(".py")):
        return "目标必须是 scripts/<文件名>.py"
    if rule == 4 and not target.startswith("docs/"):
        return "目标必须是 docs/... 路径"
    if rule == 5 and not (target.startswith("alembic/versions/") and target.endswith(".py")):
        return "目标必须是 alembic/versions/<文件名>.py"
    return None


def load_allowlist(path: pathlib.Path) -> tuple[list[AllowEntry], list[str]]:
    """解析白名单，返回条目与格式错误列表。"""
    entries: list[AllowEntry] = []
    problems: list[str] = []
    seen: set[tuple[int, str]] = set()
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if "#" not in raw:
            problems.append(f"{path.name}:{lineno}: 缺少原因(格式: 规则编号  目标  # 原因)")
            continue
        head, _, note = raw.partition("#")
        parts = head.split()
        note = note.strip()
        if len(parts) != 2:
            problems.append(f"{path.name}:{lineno}: 格式应为 '规则编号  目标  # 原因'")
            continue
        rule_text, target = parts
        if rule_text not in {"1", "2", "3", "4", "5"}:
            problems.append(f"{path.name}:{lineno}: 规则编号无效: {rule_text}")
            continue
        if not note:
            problems.append(f"{path.name}:{lineno}: 原因为空，把条目加进来静音门禁不算出路")
            continue
        rule = int(rule_text)
        target_problem = _validate_target(rule, target)
        if target_problem is not None:
            problems.append(f"{path.name}:{lineno}: {target_problem}: {target}")
            continue
        key = (rule, target)
        if key in seen:
            problems.append(f"{path.name}:{lineno}: 重复条目: {rule} {target}")
            continue
        seen.add(key)
        entries.append(AllowEntry(rule=rule, target=target, reason=note))
    return entries, problems


def _collect_findings(root: pathlib.Path) -> list[Finding]:
    findings: list[Finding] = []
    for path, rel in iter_python_files(root):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        findings.extend(rule1_findings(rel, tree))
        findings.extend(rule2_findings(rel, tree))
    findings.extend(rule3_findings(root))
    findings.extend(rule4_findings(root))
    findings.extend(rule5_findings(root))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=pathlib.Path, default=ROOT)
    parser.add_argument("--allowlist", type=pathlib.Path, default=None)
    args = parser.parse_args(argv)

    root: pathlib.Path = args.root.resolve()
    allowlist_path: pathlib.Path = (
        args.allowlist.resolve()
        if args.allowlist is not None
        else root / "scripts" / "repo_rules_allowlist.txt"
    )
    if not allowlist_path.is_file():
        print(f"[repo-rules] 找不到白名单: {allowlist_path}", file=sys.stderr)
        return 2
    if not (root / "AGENTS.md").is_file():
        print(f"[repo-rules] 找不到 AGENTS.md: {root / 'AGENTS.md'}", file=sys.stderr)
        return 2

    entries, problems = load_allowlist(allowlist_path)
    allowed = {(entry.rule, entry.target) for entry in entries}

    try:
        findings = _collect_findings(root)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"[repo-rules] 无法读取或解析扫描文件: {exc}", file=sys.stderr)
        return 2

    new_findings = [f for f in findings if (f.rule, f.target) not in allowed]
    matched_findings = [f for f in findings if (f.rule, f.target) in allowed]
    new_findings.sort(key=lambda f: (f.rule, f.target))
    matched_findings.sort(key=lambda f: (f.rule, f.target))

    if problems:
        print("[repo-rules] 白名单格式错误:")
        for problem in problems:
            print(f"  {problem}")

    for rule in sorted(RULE_TITLES):
        rule_new = [f for f in new_findings if f.rule == rule]
        rule_matched = [f for f in matched_findings if f.rule == rule]
        if not rule_new and not rule_matched:
            continue
        print(f"[规则 {rule}] {RULE_TITLES[rule]}")
        for finding in rule_new:
            print(f"  新增违规 {finding.target} — {finding.reason}")
        for finding in rule_matched:
            print(f"  allowlist 命中 {finding.target} — {finding.reason}")

    print(f"汇总: 新增违规 {len(new_findings)} 条 / allowlist 命中 {len(matched_findings)} 条")

    if problems or new_findings:
        if new_findings:
            print(
                "[repo-rules] 失败: 新增违规需修复；存量违规登记到 "
                f"{allowlist_path.name} 并写明原因。"
            )
        else:
            print(f"[repo-rules] 失败: {allowlist_path.name} 存在格式错误。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
