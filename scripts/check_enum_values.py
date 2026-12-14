#!/usr/bin/env python3
"""docs/reference/enums/ 的值集必须与代码实际约束的值一致。

docs/reference/enums/ 里每个文件是一个枚举值空间。其中一部分文件在来源一节
声明了机器可核对的出处:数据库 CheckConstraint,或 tts_erp_v2/db/constants.py
里的常量。对这些文件,"取值"表里带 ✅ 的那几行就是对代码的断言;断言没人核对
就会漂移 —— ad-raw-log-kind.md 长期只写 daily/today,而 ck_ad_raw_log_kind 早已
接受 campaignSnapshot。

本门禁对每个声明了机器来源的文件,把文档的 ✅ 值集与代码值集做**完全相等**比较,
任一方向有差异即失败。没有机器来源的文件跳过,但会逐条打印
skipped (no machine source),让覆盖边界可见,而不是被默认假设成"检查过了"。

声明语法(惯例写在 "## 来源" 一节;解析时扫全文,只认这两种行,名字用反引号包裹):

    - DB constraint: `ck_xxx: 列 IN ('a', 'b')`
    - 固化常量: `CONST_A`, `CONST_B`

DB constraint 行里的值列表只是给人读的说明,**代码才是事实来源** —— 门禁只按
约束名取代码值集,不拿那串字面量当依据。

用法::

    python scripts/check_enum_values.py [DOCS_DIR] [--models-dir DIR] [--constants FILE]

退出码: 0 全部一致;1 值集不一致或声明的来源解析不到;2 目录/文件读不到。
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys
from dataclasses import dataclass

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_DOCS = ROOT / "docs" / "reference" / "enums"
DEFAULT_MODELS = ROOT / "tts_erp_v2" / "db" / "models"
DEFAULT_CONSTANTS = ROOT / "tts_erp_v2" / "db" / "constants.py"

#: 逐值等级标记,见 docs/reference/enums/conventions.md §3.2
CONFIRMED = "✅"
GRADES = frozenset({CONFIRMED, "🟡", "🔴"})

#: "##/### 取值/实测样本/已知值" 段 —— 只有这些段里的表参与比较
VALUE_SECTION = re.compile(r"^(#{1,3})\s.*?(?:取值|实测样本|已知值)")
HEADING = re.compile(r"^(#{1,3})\s")
DECL_DB = re.compile(r"^\s*[-*]\s*DB\s+constraint\s*[:：]\s*(?P<rest>\S.*)$")
DECL_CONST = re.compile(r"^\s*[-*]\s*固化常量\s*[:：]\s*(?P<rest>\S.*)$")
CODE_SPAN = re.compile(r"`([^`]+)`")
IN_CLAUSE = re.compile(r"\bIN\s*\(([^()]*)\)", re.IGNORECASE)
SQL_LITERAL = re.compile(r"""'((?:[^']|'')*)'|"((?:[^"]|"")*)"|(\d+)""")
PAREN_CUT = re.compile(r"[（(]")

#: 值容器构造函数 —— 展开成值集时按集合语义处理
COLLECTION_CALLS = frozenset({"frozenset", "set", "tuple", "list"})


@dataclass(frozen=True)
class Declaration:
    """文档里一条机器来源声明。kind 是 "db" 或 "constant"。"""

    kind: str
    name: str
    line: int


@dataclass(frozen=True)
class Constraint:
    """一个带 IN 值集的 CheckConstraint。"""

    name: str
    values: frozenset[str]
    path: pathlib.Path
    sql: str


def rel(path: pathlib.Path) -> str:
    """报告里用的路径:仓库内用相对路径,仓库外用绝对路径。"""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def string_literal(node: ast.AST | None) -> str | None:
    """取字符串字面量;兼容 text("...") 这种包装。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Call):
        for arg in node.args:
            found = string_literal(arg)
            if found is not None:
                return found
    return None


def parse_in_values(sql: str) -> list[str]:
    """取 "... IN ('a', 'b')" 里的值;没有 IN 子句返回空列表。"""
    match = IN_CLAUSE.search(sql)
    if match is None:
        return []
    values: list[str] = []
    for single, double, number in SQL_LITERAL.findall(match.group(1)):
        if single:
            values.append(single.replace("''", "'"))
        elif double:
            values.append(double.replace('""', '"'))
        else:
            values.append(number)
    return values


def load_constraints(models_dir: pathlib.Path) -> dict[str, Constraint]:
    """约束名 -> 值集。只收带 IN 值集的 CheckConstraint,其余约束(范围/正则)无关。"""
    constraints: dict[str, Constraint] = {}
    for path in sorted(models_dir.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if called != "CheckConstraint":
                continue
            name: str | None = None
            sql: str | None = None
            if node.args:
                sql = string_literal(node.args[0])
            for keyword in node.keywords:
                if keyword.arg == "name":
                    name = string_literal(keyword.value)
                elif keyword.arg == "sqltext":
                    sql = string_literal(keyword.value)
            if not name or sql is None:
                continue
            values = parse_in_values(sql)
            if not values:
                continue
            constraints[name] = Constraint(
                name=name,
                values=frozenset(values),
                path=path,
                sql=" ".join(sql.split()),
            )
    return constraints


def module_literals(tree: ast.Module) -> dict[str, ast.expr]:
    """模块级名字 -> 赋值表达式。"""
    found: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                found[target.id] = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            found[node.target.id] = node.value
    return found


def literal_values(
    node: ast.expr, env: dict[str, ast.expr], seen: frozenset[str]
) -> frozenset[str] | None:
    """把常量表达式静态展开成字符串值集;展不开(引用外部/非字面量)返回 None。"""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return frozenset({node.value})
        if isinstance(node.value, int) and not isinstance(node.value, bool):
            return frozenset({str(node.value)})
        return None
    if isinstance(node, ast.Name):
        if node.id in seen or node.id not in env:
            return None
        return literal_values(env[node.id], env, seen | {node.id})
    if isinstance(node, ast.Set | ast.List | ast.Tuple):
        collected: set[str] = set()
        for element in node.elts:
            resolved = literal_values(element, env, seen)
            if resolved is None:
                return None
            collected |= resolved
        return frozenset(collected)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in COLLECTION_CALLS
        and len(node.args) == 1
    ):
        return literal_values(node.args[0], env, seen)
    return None


def load_constants(constants_file: pathlib.Path) -> dict[str, frozenset[str]]:
    """constants.py 里能静态展开成值集的模块级常量。"""
    source = constants_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(constants_file))
    env = module_literals(tree)
    constants: dict[str, frozenset[str]] = {}
    for name in env:
        resolved = literal_values(env[name], env, frozenset({name}))
        if resolved is not None:
            constants[name] = resolved
    return constants


def load_declarations(text: str) -> list[Declaration]:
    """文档里声明了机器来源的行。"""
    declarations: list[Declaration] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        db_match = DECL_DB.match(line)
        if db_match is not None:
            spans = CODE_SPAN.findall(db_match.group("rest"))
            if spans:
                name = spans[0].split(":", 1)[0].strip()
                if name:
                    declarations.append(Declaration("db", name, lineno))
            continue
        const_match = DECL_CONST.match(line)
        if const_match is not None:
            head = PAREN_CUT.split(const_match.group("rest"), maxsplit=1)[0]
            for span in CODE_SPAN.findall(head):
                name = span.strip()
                if name:
                    declarations.append(Declaration("constant", name, lineno))
    return declarations


def doc_grade_value(cell: str) -> str:
    """表格单元格 -> 值文本。去掉一侧或多侧反引号,其余原样(整数与字符串不混同)。"""
    value = cell.strip()
    while len(value) >= 2 and value.startswith("`") and value.endswith("`"):
        value = value[1:-1].strip()
    return value


def doc_confirmed_values(text: str) -> list[tuple[int, str]]:
    """"取值/实测样本/已知值" 段里等级为 ✅ 的 (行号, 值)。🟡/🔴 不参与比较。"""
    rows: list[tuple[int, str]] = []
    section_level: int | None = None
    for lineno, line in enumerate(text.splitlines(), start=1):
        heading = HEADING.match(line)
        if heading is not None:
            level = len(heading.group(1))
            if section_level is not None and level <= section_level:
                section_level = None
            if section_level is None and VALUE_SECTION.match(line) is not None:
                section_level = level
            continue
        if section_level is None or not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2 or cells[0] != CONFIRMED:
            continue
        value = doc_grade_value(cells[1])
        if value:
            rows.append((lineno, value))
    return rows


def render(values: list[str]) -> str:
    return ", ".join(values) if values else "(无)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("docs", nargs="?", type=pathlib.Path, default=DEFAULT_DOCS)
    parser.add_argument("--models-dir", type=pathlib.Path, default=DEFAULT_MODELS)
    parser.add_argument("--constants", type=pathlib.Path, default=DEFAULT_CONSTANTS)
    args = parser.parse_args(argv)

    for label, target in (("枚举文档目录", args.docs), ("模型目录", args.models_dir)):
        if not target.is_dir():
            print(f"[enum-values] 找不到{label}: {target}", file=sys.stderr)
            return 2
    if not args.constants.is_file():
        print(f"[enum-values] 找不到常量文件: {args.constants}", file=sys.stderr)
        return 2
    try:
        constraints = load_constraints(args.models_dir)
        constants = load_constants(args.constants)
    except (OSError, SyntaxError) as exc:
        print(f"[enum-values] 无法解析代码: {exc}", file=sys.stderr)
        return 2

    problems: list[str] = []
    checked = 0
    skipped = 0

    for path in sorted(args.docs.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[enum-values] 无法读取 {path}: {exc}", file=sys.stderr)
            return 2

        declarations = load_declarations(text)
        if not declarations:
            skipped += 1
            print(f"skipped (no machine source): {rel(path)}")
            continue

        code_values: set[str] = set()
        sources: list[str] = []
        unresolved = False
        for declaration in declarations:
            if declaration.kind == "db":
                constraint = constraints.get(declaration.name)
                if constraint is None:
                    unresolved = True
                    problems.append(
                        f"{rel(path)}:{declaration.line}: 声明的 DB 约束 "
                        f"{declaration.name} 在 {rel(args.models_dir)} 里找不到带 IN 值集的"
                        "同名 CheckConstraint(文档锚点已失效)"
                    )
                    continue
                code_values |= constraint.values
                sources.append(
                    f"CheckConstraint {declaration.name} @ {rel(constraint.path)}: {constraint.sql}"
                )
            else:
                resolved_constant = constants.get(declaration.name)
                if resolved_constant is None:
                    unresolved = True
                    problems.append(
                        f"{rel(path)}:{declaration.line}: 声明的常量 {declaration.name} 在 "
                        f"{rel(args.constants)} 里找不到或无法静态展开(文档锚点已失效)"
                    )
                    continue
                code_values |= resolved_constant
                sources.append(f"常量 {declaration.name} @ {rel(args.constants)}")
        if unresolved:
            continue

        doc_values = {value for _, value in doc_confirmed_values(text)}
        if doc_values == code_values:
            checked += 1
            print(f"ok: {rel(path)} — {len(code_values)} 个值一致")
            continue

        problems.append(
            f"{rel(path)}: 文档固化值集与代码不一致\n"
            f"    来源    : {'; '.join(sources)}\n"
            f"    文档值集: {render(sorted(doc_values))}\n"
            f"    代码值集: {render(sorted(code_values))}\n"
            f"    文档缺  : {render(sorted(code_values - doc_values))}\n"
            f"    文档多  : {render(sorted(doc_values - code_values))}"
        )

    for problem in problems:
        print(f"[enum-values] {problem}")
    if problems:
        print(
            f"[enum-values] 失败:{len(problems)} 处不一致。文档与代码必须一致 —— "
            "先确认哪边是对的再改另一边,不要放宽门禁规则。"
        )
        return 1

    print(
        f"[enum-values] OK — {checked} 个声明了机器来源的枚举与代码一致,"
        f"{skipped} 个跳过(无机器来源)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
