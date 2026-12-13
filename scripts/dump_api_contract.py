#!/usr/bin/env python3
"""Generate docs/api/_generated/endpoints.md from the live FastAPI app.

Run::

    python scripts/dump_api_contract.py            # 重新生成并写入
    python scripts/dump_api_contract.py --check    # 生成物过期即失败(CI 用)

Sources of truth:

* ``tts_erp_v2.app.build_app().openapi()`` —— 路由、参数、请求体、响应状态码与模型。
* ``tts_erp_v2.access.required_role(method, path)`` —— API 档位门(readonly/readwrite/admin)。

本脚本不连数据库、不读 .env。``TTS_ERP_EXTERNAL_PREFIX`` 会被显式清空:
它只影响 ``root_path``,不影响路由路径,清空后生成物与部署前缀无关,
本机与 CI 的输出逐字节一致。

Exit codes: ``0`` 一致/已写入, ``1`` 生成物与当前 OpenAPI 不一致, ``2`` 生成物缺失。
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
from pathlib import Path
from typing import Any

#: 仓库根。插到 sys.path 最前,保证生成的是工作树里的代码而不是别处安装的副本。
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUTPUT = ROOT / "docs" / "api" / "_generated" / "endpoints.md"

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")

_CONSTRAINT_KEYS = (
    ("default", "default"),
    ("minimum", "min"),
    ("maximum", "max"),
    ("exclusiveMinimum", "exclusiveMin"),
    ("exclusiveMaximum", "exclusiveMax"),
    ("minLength", "minLength"),
    ("maxLength", "maxLength"),
    ("pattern", "pattern"),
    ("minItems", "minItems"),
    ("maxItems", "maxItems"),
    ("multipleOf", "multipleOf"),
)


def _cell(value: Any) -> str:
    """Render one Markdown table cell (escape pipes, flatten newlines)."""

    text = str(value).replace("|", "\\|").replace("\n", " ").strip()
    return text or "—"


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def _render_type(schema: Any) -> str:
    """Compact, deterministic type rendering for an OpenAPI schema node."""

    if not isinstance(schema, dict):
        return "—"
    if "$ref" in schema:
        return f"`{_ref_name(schema['$ref'])}`"
    for key, separator in (("anyOf", " | "), ("oneOf", " | "), ("allOf", " & ")):
        members = schema.get(key)
        if isinstance(members, list) and members:
            return separator.join(_render_type(member) for member in members)
    base = str(schema.get("type") or ("object" if "properties" in schema else "any"))
    if schema.get("format"):
        base = f"{base}({schema['format']})"
    if schema.get("type") == "array" or "items" in schema:
        base = f"array<{_render_type(schema.get('items') or {})}>"
    if isinstance(schema.get("enum"), list):
        base += " enum[" + ", ".join(str(item) for item in schema["enum"]) + "]"
    if "const" in schema:
        base += f" const={schema['const']!r}"
    if schema.get("nullable"):
        base += " nullable"
    return base


def _render_constraints(schema: Any) -> str:
    if not isinstance(schema, dict):
        return ""
    parts = [f"{label}={schema[key]!r}" for key, label in _CONSTRAINT_KEYS if key in schema]
    return ", ".join(parts)


def _fenced(text: str) -> str:
    """Fence free-form text safely (fence longer than any backtick run inside)."""

    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text.rstrip()}\n{fence}"


def _code_sort_key(code: str) -> tuple[int, int, str]:
    return (0, int(code), "") if code.isdigit() else (1, 0, code)


def _render_operation(
    method: str,
    path: str,
    path_item: dict[str, Any],
    operation: dict[str, Any],
    role_text: str,
) -> list[str]:
    lines: list[str] = []
    summary = operation.get("summary") or operation.get("operationId") or ""
    heading = f"### `{method} {path}`"
    lines.append(f"{heading} — {summary}" if summary else heading)
    lines.append("")
    lines.append(f"- 角色：{role_text}")
    tags = operation.get("tags") or []
    if tags:
        tag_text = ", ".join(str(tag) for tag in tags)
        lines.append(f"- 标签：{tag_text}")
    if operation.get("deprecated"):
        lines.append("- 已标记 deprecated")
    lines.append("")

    parameters = list(path_item.get("parameters") or []) + list(operation.get("parameters") or [])
    if parameters:
        lines.append("参数：")
        lines.append("")
        lines.append("| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for parameter in parameters:
            schema = parameter.get("schema") or {}
            lines.append(
                "| "
                + " | ".join(
                    [
                        _cell(parameter.get("name", "")),
                        _cell(parameter.get("in", "")),
                        "是" if parameter.get("required") else "否",
                        _cell(_render_type(schema)),
                        _cell(_render_constraints(schema)),
                    ]
                )
                + " |"
            )
        lines.append("")

    body = operation.get("requestBody")
    if isinstance(body, dict):
        required_text = "必填" if body.get("required") else "可选"
        for content_type, media in sorted((body.get("content") or {}).items()):
            schema = (media or {}).get("schema") or {}
            lines.append(f"请求体（{required_text}）：`{content_type}` → {_render_type(schema)}")
        lines.append("")

    responses = operation.get("responses") or {}
    if responses:
        lines.append("响应：")
        lines.append("")
        lines.append("| 状态码 | 描述 | 响应体 |")
        lines.append("| --- | --- | --- |")
        for code in sorted(responses, key=_code_sort_key):
            response = responses[code] or {}
            content = response.get("content") or {}
            if content:
                content_type, media = min(content.items())
                schema = (media or {}).get("schema") or {}
                body_text = f"`{content_type}` → {_render_type(schema)}"
            else:
                body_text = "—"
            lines.append(
                "| "
                + " | ".join(
                    [
                        _cell(code),
                        _cell(response.get("description", "")),
                        _cell(body_text),
                    ]
                )
                + " |"
            )
        lines.append("")

    description = (operation.get("description") or "").strip()
    if description:
        lines.append("说明：")
        lines.append("")
        lines.append(_fenced(description))
        lines.append("")
    return lines


def _render_schemas(schemas: dict[str, Any]) -> list[str]:
    lines = ["## 请求与响应模型", ""]
    lines.append("端点表里的模型引用在这里展开成字段;字段顺序保持模型声明顺序。")
    lines.append("")
    for name in sorted(schemas):
        schema = schemas[name] or {}
        lines.append(f"### `{name}`")
        lines.append("")
        description = (schema.get("description") or "").strip()
        if description:
            lines.append(_fenced(description))
            lines.append("")
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        if properties:
            lines.append("| 字段 | 类型 | 必填 | 约束 / 默认 |")
            lines.append("| --- | --- | --- | --- |")
            for field, field_schema in properties.items():
                field_schema = field_schema or {}
                lines.append(
                    "| "
                    + " | ".join(
                        [
                            _cell(field),
                            _cell(_render_type(field_schema)),
                            "是" if field in required else "否",
                            _cell(_render_constraints(field_schema)),
                        ]
                    )
                    + " |"
                )
            lines.append("")
        else:
            lines.append(f"类型：{_render_type(schema)}")
            lines.append("")
    return lines


def _render_extra_routes(routes: list[tuple[str, str]], required_role: Any) -> list[str]:
    lines = ["## 未进入 OpenAPI 的路由", ""]
    lines.append(
        "以下路由存在于 `app.routes`,但 `include_in_schema=False`(或由 FastAPI 内建),"
        "因此不在 `/openapi.json` 与上面的端点表里;这里只有 method / path / 角色,没有参数与响应 schema。"
        "`/static` 静态挂载不是 API 路由,不列出。"
    )
    lines.append("")
    lines.append("| 方法 | 路径 | 角色 |")
    lines.append("| --- | --- | --- |")
    for method, path in routes:
        role = required_role(method, path)
        role_text = "公开（豁免）" if role is None else f"`{role.value}`"
        lines.append(f"| {method} | `{path}` | {role_text} |")
    lines.append("")
    return lines


def build_markdown() -> str:
    """Render the whole contract document as Markdown text."""

    os.environ.pop("TTS_ERP_EXTERNAL_PREFIX", None)
    from tts_erp_v2.access import required_role
    from tts_erp_v2.app import _walk_v2_routes, build_app

    app = build_app()
    spec = app.openapi()
    paths = spec.get("paths") or {}
    schemas = (spec.get("components") or {}).get("schemas") or {}

    operations: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    for path in sorted(paths):
        path_item = paths[path] or {}
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if isinstance(operation, dict):
                operations.append((method.upper(), path, path_item, operation))

    openapi_ops = {(method, path) for method, path, _, _ in operations}
    extra_routes: list[tuple[str, str]] = []
    for item in _walk_v2_routes(app.routes):
        for method in item["methods"]:
            if (method, item["path"]) not in openapi_ops:
                extra_routes.append((method, item["path"]))
    extra_routes.sort()

    role_counts: dict[str, int] = {}
    rendered: list[str] = []
    for method, path, path_item, operation in operations:
        role = required_role(method, path)
        role_text = "公开（豁免）" if role is None else f"`{role.value}`"
        bucket = "公开" if role is None else role.value
        role_counts[bucket] = role_counts.get(bucket, 0) + 1
        rendered.extend(_render_operation(method, path, path_item, operation, role_text))

    distribution = " / ".join(
        f"{name} {role_counts[name]}"
        for name in ("公开", "readonly", "readwrite", "admin")
        if name in role_counts
    )

    lines: list[str] = [
        "<!-- 生成物:不要手改。python scripts/dump_api_contract.py 重新生成。 -->",
        "",
        "# tts-erp v2 API 端点契约（生成物）",
        "",
        "本文件由 `scripts/dump_api_contract.py` 从 `tts_erp_v2.app.build_app().openapi()` 与",
        "`tts_erp_v2.access.required_role()` 生成，**不要手改**。",
        "",
        "- 重新生成：`python scripts/dump_api_contract.py`",
        "- 一致性检查（CI）：`python scripts/dump_api_contract.py --check`",
        "- 机器权威：`GET /openapi.json`；本文件是它的可读投影",
        "",
        "## 覆盖范围与限制",
        "",
        "- **角色**列是 API 档位门（`readonly` < `readwrite` < `admin`）。页面级门（`page:*`）在",
        "  `tts_erp_v2/accounts/route_pages.py`，不在本表内：同一条端点可能档位只读，但仍需页面权限。",
        "- **状态码**只列 OpenAPI 声明的响应。鉴权（401/403）、限流（429）与进程级错误由中间件产生，",
        "  不在 OpenAPI 里，本表不体现。",
        "- 参数、请求体、响应体按 OpenAPI schema 渲染；模型引用的字段见文末「请求与响应模型」。",
        "- 端点表只含 OpenAPI 声明的操作；`include_in_schema=False` 的路由见「未进入 OpenAPI 的路由」。",
        "- 生成过程不连数据库、不读 `.env`；`TTS_ERP_EXTERNAL_PREFIX` 被清空，输出与部署前缀无关。",
        "",
        "## 概览",
        "",
        "| 项 | 数量 |",
        "| --- | --- |",
        f"| 路径 | {len(paths)} |",
        f"| 操作（method × path） | {len(operations)} |",
        f"| 模型（components.schemas） | {len(schemas)} |",
        f"| 未进入 OpenAPI 的路由 | {len(extra_routes)} |",
        "",
        f"角色分布：{distribution}",
        "",
        "## 端点",
        "",
    ]
    lines.extend(rendered)
    lines.extend(_render_extra_routes(extra_routes, required_role))
    lines.extend(_render_schemas(schemas))
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="只比对,不写入;不一致时 exit 1")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="生成物路径")
    args = parser.parse_args(argv)

    text = build_markdown()
    output: Path = args.output

    if args.check:
        if not output.exists():
            print(f"生成物缺失：{output}", file=sys.stderr)
            print("运行 python scripts/dump_api_contract.py 生成后提交。", file=sys.stderr)
            return 2
        current = output.read_text(encoding="utf-8")
        if current == text:
            print(f"API 契约生成物与当前 OpenAPI 一致：{output}")
            return 0
        diff = difflib.unified_diff(
            current.splitlines(),
            text.splitlines(),
            fromfile=f"{output}（仓库）",
            tofile="（按当前 OpenAPI 重新生成）",
            lineterm="",
        )
        for line in list(diff)[:200]:
            print(line, file=sys.stderr)
        print(
            "生成物与当前 OpenAPI 不一致：运行 python scripts/dump_api_contract.py 重新生成并提交。",
            file=sys.stderr,
        )
        return 1

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8", newline="\n")
    print(f"已写入 {output}（{len(text.encode('utf-8'))} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
