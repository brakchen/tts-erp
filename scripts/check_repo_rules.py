#!/usr/bin/env python3
"""仓库静态检查。只解析 AST 与文本，不导入应用、不连库。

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
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.util import resolve_name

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
    6: "TikTok Shop 只读接口",
    7: "汇率上游仅允许 fx.sync 访问",
}

# ─── 规则 1 ───────────────────────────────────────────────────────────
SYNC_DRIVERS = frozenset({"psycopg", "psycopg2"})
SYNC_SESSION_CONSTRUCTORS = frozenset({"Session", "SessionLocal"})
SYNC_SESSION_CALLS = frozenset({"execute", "commit", "scalars", "scalar"})

# ─── 规则 2 ───────────────────────────────────────────────────────────
RULE2_EXEMPT_EXACT = frozenset({"tts_erp_v2/proxy/token_service.py"})
RULE2_EXEMPT_PREFIXES = (
    "tts_erp_v2/db/models/",
    "alembic/versions/",
    "tests/",
)
OAUTH_SQL_RE = re.compile(
    r'\b(?:from|join|into|update|table)\s+(?:only\s+)?'
    r'(?:(?:"[^"]+"|[a-z_]\w*)\s*\.\s*)?(?:"oauth_tokens"|oauth_tokens\b)',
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


def iter_python_files(root: pathlib.Path) -> Iterator[tuple[pathlib.Path, str]]:
    """遍历扫描范围内的 Python 文件，产出 (path, 相对路径 posix)。"""
    for directory, dirs, files in root.walk():
        dirs[:] = [
            name for name in dirs
            if name not in EXCLUDED_DIR_NAMES and not (directory == root and name == "reports")
        ]
        for name in files:
            if name.endswith(".py"):
                path = directory / name
                yield path, path.relative_to(root).as_posix()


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


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def rule2_findings(rel: str, nodes: list[ast.AST]) -> list[Finding]:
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

    aliases = {
        alias.asname: alias.name
        for node in nodes
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "token_service"
        for alias in node.names
        if alias.asname
    }

    def resolve(node: ast.AST) -> str:
        return aliases.get(node.id, node.id) if isinstance(node, ast.Name) else _name(node)

    for node in nodes:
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
            name = resolve(callee)
            if name in DECRYPT_CALL_NAMES:
                add(node.lineno, f"直接调用 {name}() 解密")
            elif (
                name == "from_row"
                and isinstance(callee, ast.Attribute)
                and resolve(callee.value) == "CredentialsView"
            ):
                add(node.lineno, "禁止直接解密凭证行，使用 token_service.load_credentials")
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


SHOP_PATH = re.compile(
    r"^(?:https://open-api\.tiktokglobalshop\.com)?"
    r"/(?:authorization|order|product|fulfillment|return_refund|finance|shop)/\d{6}/"
)
SHOP_WRITE = re.compile(
    r"/(?:returns|cancellations|confirm|cancel|update_status|shipping_info|verify_shipping|"
    r"create|update|delete|activate|deactivate|publish|ship)/?(?:[?#].*)?$"
)


def _path_template(node: ast.expr | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
    return ""


def _shop_endpoints(tree: ast.Module) -> dict[str, str]:
    endpoints = {}
    for stmt in tree.body:
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            continue
        target = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
        if isinstance(target, ast.Name) and target.id.isupper():
            endpoints[target.id] = _path_template(stmt.value)
    return endpoints


def rule6_findings(rel: str, tree: ast.Module, nodes: list[ast.AST]) -> list[Finding]:
    """检查静态 TikTok 路径与 HTTP 调用。动态拼接、跨模块转发不作推断。"""
    if rel.startswith(("tests/", "alembic/")):
        return []
    findings = []
    endpoints = _shop_endpoints(tree)
    for node in nodes:
        method = ""
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            path = _path_template(node.value)
        elif isinstance(node, ast.Call):
            name = _name(node.func)
            if name not in {"proxy_call", "proxy", "request", "post", "put", "patch", "delete"}:
                continue
            kwargs = {kw.arg: kw.value for kw in node.keywords}
            args = iter(node.args)
            if name in {"proxy_call", "proxy", "request"}:
                method = _path_template(next(args, kwargs.get("method"))).upper()
            else:
                method = name.upper()
            route = next(args, kwargs.get("path") or kwargs.get("url"))
            path = endpoints.get(route.id, "") if isinstance(route, ast.Name) else _path_template(route)
        else:
            continue
        if not SHOP_PATH.match(path):
            continue
        if (
            SHOP_WRITE.search(path)
            or method in {"PUT", "PATCH", "DELETE"}
            or (method == "POST" and not path.partition("?")[0].rstrip("/").endswith("/search"))
        ):
            findings.append(Finding(6, f"{rel}:{node.lineno}", "禁止新增写店接口，POST 仅用于检索"))
    return findings


FX_PROXY = "tts_erp_v2.proxy.exchangerate"


def _imports_fx_client(node: ast.Import | ast.ImportFrom, package: str) -> bool:
    prefix = ""
    if isinstance(node, ast.ImportFrom):
        try:
            prefix = resolve_name("." * node.level + (node.module or ""), package) + "."
        except ImportError:  # 无法解析越界的相对导入
            return False
    for item in node.names:
        name = prefix + item.name
        # Worker 需要异常类型来判断重试，值类型本身也不会触发网络。
        if name in {f"{FX_PROXY}.ExchangeRateAPIError", f"{FX_PROXY}.StandardRates"}:
            continue
        if name == FX_PROXY or name.startswith(FX_PROXY + "."):
            return True
    return False


def rule7_findings(rel: str, nodes: list[ast.AST]) -> list[Finding]:
    if not rel.startswith(("tts_erp_v2/", "miaoshou/")) or rel.startswith(
        ("tts_erp_v2/jobs/exchangerate/", "tts_erp_v2/proxy/exchangerate/")
    ):
        return []
    package = rel.rsplit("/", 1)[0].replace("/", ".")
    findings = []
    docstrings = set()
    for node in nodes:
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr):
                docstrings.add(node.body[0].value)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if _imports_fx_client(node, package):
                findings.append(Finding(7, f"{rel}:{node.lineno}", "请使用 tts_erp_v2.fx.rates 读取快照"))
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node not in docstrings
            and ("v6.exchangerate-api.com" in node.value.lower() or "EXCHANGERATE_API_KEY" in node.value)
        ) or _name(node) == "EXCHANGERATE_API_KEY":
            findings.append(Finding(7, f"{rel}:{node.lineno}", "禁止在汇率同步以外访问上游或其密钥"))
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
        # 规则 6、7 不接受白名单豁免。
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
        nodes = list(ast.walk(tree))
        findings.extend(rule2_findings(rel, nodes))
        findings.extend(rule6_findings(rel, tree, nodes))
        findings.extend(rule7_findings(rel, nodes))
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
