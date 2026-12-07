#!/usr/bin/env python
"""前端发布产物体积基线（P0 护栏，只报告不阻断）。

为什么需要
----------
完全前后端分离的收益主要在「跨页导航不再重新解析 eager 闭包」（方案 §8.2）。
要判断 P2/P3 之后收益是否兑现，必须先有一份**可复跑**的体积基线：同一份
构建产物每次跑出同一组数字，阶段之间才能对照。

口径（与方案 §2.5 一致）
------------------------
- eager 闭包 = entry + 传递 imports（每次导航都要解析/执行的部分）
- lazy 闭包 = entry 出发经 imports + dynamicImports 可达的全部 chunk，减去 eager
- gzip 用 level 9（生产 nginx 是 level 4，线上传输会比这里大，见方案 §2.5 注）

用法::

    python scripts/frontend_size_baseline.py                 # 读 release.json 指向的 release
    python scripts/frontend_size_baseline.py --dist frontend/dist
    python scripts/frontend_size_baseline.py --json out.json --markdown summary.md

退出码：找到产物并输出报告 → 0；找不到产物 → 0（打印 SKIPPED，CI 不阻断）；
意外异常 → 1（CI 侧仍配 continue-on-error，保证只报告不阻断）。
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RELEASE_ROOT = ROOT / "tts_erp_v2" / "static" / "frontend"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _entry_key(manifest: dict[str, Any]) -> str:
    for key, record in manifest.items():
        if isinstance(record, dict) and record.get("isEntry") is True:
            return key
    for candidate in ("index.html", "src/main.tsx"):
        if candidate in manifest:
            return candidate
    raise ValueError("manifest has no isEntry chunk")


def _closure(manifest: dict[str, Any], start: str, follow: tuple[str, ...]) -> list[str]:
    seen: list[str] = []
    visited: set[str] = set()
    pending = [start]
    while pending:
        key = pending.pop()
        if key in visited or key not in manifest:
            continue
        visited.add(key)
        seen.append(key)
        record = manifest[key]
        if not isinstance(record, dict):
            continue
        for field in follow:
            value = record.get(field) or []
            if isinstance(value, list):
                pending.extend(item for item in value if isinstance(item, str))
    return seen


def _sizes(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    return len(data), len(gzip.compress(data, 9))


def _collect(
    release_dir: Path, manifest: dict[str, Any], keys: list[str]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key in keys:
        record = manifest[key]
        if not isinstance(record, dict):
            continue
        for kind, names in (
            ("js", [record.get("file")]),
            ("css", record.get("css") or []),
            ("assets", record.get("assets") or []),
        ):
            for name in names:
                if not isinstance(name, str) or not name:
                    continue
                target = release_dir / name
                if not target.is_file():
                    continue
                raw, gz = _sizes(target)
                rows.append(
                    {"chunk": key, "kind": kind, "file": name, "raw": raw, "gzip": gz}
                )
    return rows


def _totals(rows: list[dict[str, Any]]) -> dict[str, int]:
    out = {
        "js_raw": 0,
        "js_gzip": 0,
        "css_raw": 0,
        "css_gzip": 0,
        "total_raw": 0,
        "total_gzip": 0,
    }
    for row in rows:
        if row["kind"] == "js":
            out["js_raw"] += row["raw"]
            out["js_gzip"] += row["gzip"]
        elif row["kind"] == "css":
            out["css_raw"] += row["raw"]
            out["css_gzip"] += row["gzip"]
        out["total_raw"] += row["raw"]
        out["total_gzip"] += row["gzip"]
    return out


def build_report(release_dir: Path) -> dict[str, Any]:
    manifest = _read_json(release_dir / ".vite" / "manifest.json")
    entry = _entry_key(manifest)
    eager_keys = _closure(manifest, entry, ("imports",))
    all_keys = _closure(manifest, entry, ("imports", "dynamicImports"))
    eager_set = set(eager_keys)
    lazy_keys = [key for key in all_keys if key not in eager_set]

    eager_rows = _collect(release_dir, manifest, eager_keys)
    lazy_rows = _collect(release_dir, manifest, lazy_keys)
    return {
        "releaseDir": str(release_dir),
        "entry": entry,
        "eager": {"chunks": len(eager_keys), "files": eager_rows, **_totals(eager_rows)},
        "lazy": {"chunks": len(lazy_keys), "files": lazy_rows, **_totals(lazy_rows)},
    }


def render_text(report: dict[str, Any]) -> str:
    lines = [
        f"前端产物体积基线  release={report['releaseDir']}",
        f"entry = {report['entry']}",
        "",
        "eager 闭包（每次导航都要解析/执行）:",
    ]
    for row in report["eager"]["files"]:
        lines.append(
            f"  {row['kind']:<6} {row['file']:<52} "
            f"raw={row['raw']:>9,} gzip9={row['gzip']:>9,}"
        )
    eager = report["eager"]
    lazy = report["lazy"]
    lines += [
        "",
        (f"  eager 合计: chunks={eager['chunks']} "
        f"JS raw={eager['js_raw']:,} gzip9={eager['js_gzip']:,} "
        f"CSS raw={eager['css_raw']:,} gzip9={eager['css_gzip']:,} "
        f"total raw={eager['total_raw']:,} gzip9={eager['total_gzip']:,}"),
        "",
        (f"lazy 闭包: chunks={lazy['chunks']} "
        f"JS raw={lazy['js_raw']:,} gzip9={lazy['js_gzip']:,} "
        f"total raw={lazy['total_raw']:,} gzip9={lazy['total_gzip']:,}"),
        "",
        "lazy 最大 8 个 chunk（raw / gzip9）:",
    ]
    biggest = sorted(lazy["files"], key=lambda row: row["raw"], reverse=True)[:8]
    for row in biggest:
        lines.append(
            f"  {row['file']:<52} raw={row['raw']:>9,} gzip9={row['gzip']:>9,}"
        )
    return "\n".join(lines)


def render_markdown(report: dict[str, Any]) -> str:
    eager = report["eager"]
    lazy = report["lazy"]
    entry = report["entry"]
    return "\n".join(
        [
            "### 前端产物体积基线（只报告，不阻断）",
            "",
            f"- entry: {entry}",
            (f"- eager 闭包: {eager['chunks']} chunks，"
            f"JS raw {eager['js_raw']:,} / gzip9 {eager['js_gzip']:,}，"
            f"CSS raw {eager['css_raw']:,} / gzip9 {eager['css_gzip']:,}，"
            f"合计 raw {eager['total_raw']:,} / gzip9 {eager['total_gzip']:,}"),
            (f"- lazy 闭包: {lazy['chunks']} chunks，"
            f"合计 raw {lazy['total_raw']:,} / gzip9 {lazy['total_gzip']:,}"),
            "",
            "| 集合 | chunks | JS raw | JS gzip9 | CSS raw | CSS gzip9 | 合计 raw | 合计 gzip9 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
            (f"| eager | {eager['chunks']} | {eager['js_raw']:,} | {eager['js_gzip']:,} | "
            f"{eager['css_raw']:,} | {eager['css_gzip']:,} | "
            f"{eager['total_raw']:,} | {eager['total_gzip']:,} |"),
            (f"| lazy | {lazy['chunks']} | {lazy['js_raw']:,} | {lazy['js_gzip']:,} | "
            f"{lazy['css_raw']:,} | {lazy['css_gzip']:,} | "
            f"{lazy['total_raw']:,} | {lazy['total_gzip']:,} |"),
            "",
            "> 口径：gzip level 9；生产 nginx 用 level 4，线上传输更大（方案 §2.5）。",
        ]
    )


def resolve_release_dir(dist: str | None, release_dir: str | None) -> Path | None:
    if release_dir:
        candidate = Path(release_dir)
        return candidate if (candidate / ".vite" / "manifest.json").is_file() else None
    if dist:
        candidate = Path(dist)
        return candidate if (candidate / ".vite" / "manifest.json").is_file() else None
    pointer = DEFAULT_RELEASE_ROOT / "release.json"
    if not pointer.is_file():
        return None
    release_id = _read_json(pointer).get("releaseId")
    if not isinstance(release_id, str):
        return None
    candidate = DEFAULT_RELEASE_ROOT / release_id
    return candidate if (candidate / ".vite" / "manifest.json").is_file() else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", help="Vite dist 目录（含 .vite/manifest.json）")
    parser.add_argument("--release-dir", help="已打包的 release 目录")
    parser.add_argument("--json", dest="json_path", help="把完整报告写到该 JSON 文件")
    parser.add_argument("--markdown", dest="markdown_path", help="把摘要写到该 Markdown 文件")
    args = parser.parse_args()

    release_dir = resolve_release_dir(args.dist, args.release_dir)
    if release_dir is None:
        print("SKIPPED: 未找到前端构建产物（先跑 bash scripts/build_frontend.sh）")
        return 0

    report = build_report(release_dir)
    print(render_text(report))
    if args.json_path:
        Path(args.json_path).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.markdown_path:
        Path(args.markdown_path).write_text(
            render_markdown(report) + "\n", encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as error:  # report-only step must not crash CI
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1) from error
