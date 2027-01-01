"""opengrep 规则探针:量出 opengrep 规则与 scripts/check_repo_rules.py 的口径差。

用法::

    python tests/scripts/probe_opengrep_rules.py [--opengrep PATH]
            [--self-test] [--fixtures] [--repo ROOT]

不给模式参数时三个都跑:

  --self-test  验证本脚本自己的断言会变红(不需要 opengrep 二进制)。
  --fixtures   在临时目录造正反例,opengrep 与自制脚本逐行差分;不等价即 exit 1。
  --repo ROOT  扫真实仓库树:只对「opengrep 报错」与「扫描范围不等于自制脚本口径」阻断,
               发现本身只报告(PR 1 报告模式)。

Exit codes: 0 通过;1 断言失败;2 环境不可用(找不到 opengrep)。
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
RULES_CONFIG = REPO_ROOT / ".opengrep" / "repo_rules.yml"
SCOPE_CONFIG = REPO_ROOT / ".opengrep" / "scope_probe.yml"
MIGRATED_RULES = (1, 2, 6, 7)


def _load_custom_rules():
    """按路径加载 scripts/check_repo_rules.py(它不在包路径上,不能直接 import)。

    用 importlib 而不是 sys.path + import:后者让 import 语句出现在语句之后触发 E402,
    加 noqa 又会在 E402 未启用的规则集下变成 RUF100,两条规则会互相打架。
    """
    spec = importlib.util.spec_from_file_location(
        "check_repo_rules", REPO_ROOT / "scripts" / "check_repo_rules.py"
    )
    if spec is None or spec.loader is None:  # pragma: no cover - 只有路径写错才会发生
        raise RuntimeError(f"无法加载 {REPO_ROOT / 'scripts' / 'check_repo_rules.py'}")
    module = importlib.util.module_from_spec(spec)
    # check_repo_rules 用了 dataclass + from __future__ import annotations,
    # dataclasses 会回查 sys.modules[cls.__module__];不先登记会在 exec_module 时炸。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_CUSTOM = _load_custom_rules()


def _src(body: str) -> str:
    """把统一缩进的片段还原成源码。"""
    return textwrap.dedent(body).lstrip("\n")


# 探针 fixture:正例必须被两边同时报出,负例必须两边都为 0。
# 路径要写实 —— 自制脚本按相对路径做豁免与范围判断(tests/、alembic/versions/、
# tts_erp_v2/db/models/、tts_erp_v2/proxy/token_service.py、规则 7 的两个目录)。
FIXTURES: dict[str, str] = {
    # ── 规则 1:正例 3 条 ──
    "tts_erp_v2/api/v2/rule1_bad.py": _src(
        """
        async def handler(session):
            session.execute(text("select 1"))
            psycopg2.connect("dsn")
            SessionLocal()
        """
    ),
    # ── 规则 1:负例(被 await / 嵌套同步 def / lambda / 内部类 / 模块级同步 def)──
    "tts_erp_v2/api/v2/rule1_ok.py": _src(
        """
        async def handler(session):
            await session.execute(text("select 1"))

            def nested():
                return session.execute(text("select 1"))

            run = lambda: session.execute(text("select 1"))

            class Inner:
                def method(self):
                    return session.execute(text("select 1"))

            return run, nested


        def sync_helper(session):
            session.execute(text("select 1"))
            session.commit()
        """
    ),
    # ── 规则 1:嵌套 async def 仍要报(外层跳过,内层自己遍历)──
    "tts_erp_v2/api/v2/rule1_nested_async.py": _src(
        """
        async def outer(session):
            async def inner():
                session.execute(text("select 1"))

            await inner()
        """
    ),
    # ── 规则 2:SQL 文本 + 直接解密 ──
    "tts_erp_v2/api/v2/rule2_bad.py": _src(
        """
        from cryptography.fernet import Fernet


        def leak(session, row):
            rows = session.execute(text("SELECT * FROM oauth_tokens")).all()
            return decrypt(row.ciphertext), rows
        """
    ),
    # ── 规则 2:带引号 schema 的 SQL + 别名(残余)+ from_row ──
    "tts_erp_v2/api/rule2_alias.py": _src(
        """
        from tts_erp_v2.proxy.token_service import CredentialsView as View, decrypt as unwrap
        session.execute(text('SELECT * FROM ONLY "legacy" . "oauth_tokens"'))
        unwrap(row.ciphertext)
        View.from_row(cipher_row)
        service.CredentialsView.from_row(row)
        """
    ),
    # ── 规则 2:名字与属性引用 ──
    "tts_erp_v2/api/rule2_refs.py": _src(
        """
        def q(session):
            return select(oauth_tokens)


        def r(model):
            return model.oauth_tokens
        """
    ),
    # ── 规则 2:自制脚本的四个豁免路径,两边都必须 0 ──
    "tts_erp_v2/proxy/token_service.py": _src(
        """
        from cryptography.fernet import Fernet


        def decrypt(blob):
            return Fernet(key).decrypt(blob)
        """
    ),
    "tts_erp_v2/db/models/integration.py": _src(
        """
        oauth_tokens = "integration.oauth_tokens"


        class Credentials:
            __tablename__ = "oauth_tokens"
        """
    ),
    "alembic/versions/0001_old.py": _src(
        """
        revision = "0001_old"


        def upgrade():
            op.execute("DELETE FROM oauth_tokens")
        """
    ),
    "tests/test_creds.py": _src(
        """
        from cryptography.fernet import Fernet


        def test_x():
            decrypt(b"x")
        """
    ),
    # 根级 tests/ 的豁免不能扩大到嵌套 tests/:自制脚本只豁免 rel.startswith("tests/")。
    "tts_erp_v2/api/tests/test_nested.py": _src(
        """
        def leak(row):
            return decrypt(row.ciphertext)
        """
    ),
    # ── 规则 6(探索)──
    "tts_erp_v2/jobs/tiktok/rule6_bad.py": _src(
        """
        ENDPOINT = "/return_refund/202309/cancellations"
        proxy_call("POST", "/return_refund/202309/returns")
        proxy_call("POST", f"/order/202309/orders/{order_id}/confirm")
        client.post(path="/product/202309/products")
        client.delete(path=f"/product/202309/products/{item_id}")
        TEMPLATE = "/fulfillment/202309/orders/{id}/verify_shipping"
        PRODUCTS = "/product/202309/products"
        proxy_call("POST", PRODUCTS)
        """
    ),
    "tts_erp_v2/jobs/tiktok/rule6_ok.py": _src(
        """
        proxy_call("POST", "/return_refund/202309/cancellations/search")
        proxy_call("POST", "/return_refund/202309/returns/search")
        client.post(path="/product/202309/products/search")
        proxy_call("POST", "/order/202309/orders/search")
        proxy_call("POST", "/order/202309/orders/search?page_size=50")
        client.get(path=f"/fulfillment/202309/orders/{order_id}/tracking")
        proxy("GET", "/finance/202309/statements")
        proxy("GET", f"/product/202309/products/{product_id}")
        client.post(path="/v2/daily-video/claim")
        client.post(path="/v2/orders/TEST_1/cancel")
        """
    ),
    "tests/test_shop.py": _src(
        """
        client.post(path="/product/202309/products")
        """
    ),
    # ── 规则 7 ──
    "tts_erp_v2/api/v2/rule7_bad.py": _src(
        """
        import tts_erp_v2.proxy.exchangerate.client as fx
        from ...proxy.exchangerate import fetch_standard_rates as fetch
        from tts_erp_v2.proxy import exchangerate
        key = os.getenv("EXCHANGERATE_API_KEY")
        url = f"https://v6.exchangerate-api.com/v6/{key}/latest/USD"
        key = settings.EXCHANGERATE_API_KEY
        """
    ),
    "miaoshou/rule7_bad.py": _src(
        """
        from tts_erp_v2.proxy.exchangerate import client
        """
    ),
    "tts_erp_v2/jobs/exchangerate/sync.py": _src(
        """
        from tts_erp_v2.proxy.exchangerate import fetch_standard_rates
        key = os.environ["EXCHANGERATE_API_KEY"]
        """
    ),
    "tts_erp_v2/proxy/exchangerate/client.py": _src(
        """
        HOST = "v6.exchangerate-api.com"
        """
    ),
    "tts_erp_v2/reports/rule7_ok.py": _src(
        """
        "Rates come from v6.exchangerate-api.com"
        from tts_erp_v2.proxy.exchangerate import ExchangeRateAPIError
        from tts_erp_v2.fx.rates import convert


        def read():
            "No EXCHANGERATE_API_KEY required."
        """
    ),
}

# 自制脚本报了、opengrep 表达不了的部分。
# key = (规则编号, 相对路径, 该行源码里必须出现的片段)。
# 探针会检查两件事:少报的每一条都必须在这里登记,否则判红(覆盖缩小);
# 登记了但没用上的条目同样判红(代码或规则变了要重新登记,不能留过期豁免)。
RESIDUALS: dict[tuple[int, str, str], str] = {
    (
        2,
        "tts_erp_v2/api/v2/rule2_bad.py",
        "from cryptography.fernet import Fernet",
    ): "自制脚本按「模块名或导入名里含 fernet」判断,opengrep 模式无法对 import 语句做这种文本匹配",
    # 别名不需要登记:opengrep 会解析 `from x import y as z` 的别名。上一版登记的
    # unwrap(row.ciphertext) / View.from_row(cipher_row) 两条在 run 53010556999 里
    # 被判为「登记没用上」(opengrep 实际报出了这两行),已删除。
    (
        7,
        "tts_erp_v2/api/v2/rule7_bad.py",
        "from ...proxy.exchangerate import",
    ): "相对导入要按文件所在包解析,opengrep 模式里的点号是字面量",
    (
        7,
        "tts_erp_v2/api/v2/rule7_bad.py",
        'os.getenv("EXCHANGERATE_API_KEY")',
    ): "字符串常量里的密钥名:自制脚本显式排除 docstring,opengrep 的字符串匹配分不出 docstring",
    (
        7,
        "tts_erp_v2/api/v2/rule7_bad.py",
        "https://v6.exchangerate-api.com",
    ): "同上(字符串常量里的上游 host)",
}


@dataclass(frozen=True)
class Hit:
    """opengrep 的一条发现。"""

    rule_id: str
    repo_rule: int
    equivalence: str
    rel: str
    line: int
    raw_rule_id: str = ""


@dataclass(frozen=True)
class Scan:
    """一次 opengrep 扫描的结果。"""

    payload: dict
    command: list[str]
    returncode: int
    stderr: str
    problem: str


_HELP_CACHE: dict[str, str] = {}


def _scan_help(opengrep: str) -> str:
    if opengrep not in _HELP_CACHE:
        proc = subprocess.run(
            [opengrep, "scan", "--help"], capture_output=True, text=True, check=False
        )
        _HELP_CACHE[opengrep] = proc.stdout + proc.stderr
    return _HELP_CACHE[opengrep]


def _optional_flags(opengrep: str) -> list[str]:
    """只传 --help 里确实存在的可选标志,不按印象猜。"""
    help_text = _scan_help(opengrep)
    flags: list[str] = []
    if "--metrics" in help_text:
        flags += ["--metrics=off"]
    if "--disable-version-check" in help_text:
        flags += ["--disable-version-check"]
    return flags


def _resolve_opengrep(value: str) -> str | None:
    candidate = pathlib.Path(value)
    if candidate.is_file():
        return str(candidate)
    return shutil.which(value)


def _rel(path: str, root: pathlib.Path) -> str:
    candidate = pathlib.Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return candidate.as_posix()


def _run_scan(
    opengrep: str,
    config: pathlib.Path,
    root: pathlib.Path,
    targets: list[str],
    workdir: pathlib.Path,
) -> Scan:
    """在 root 下按显式文件列表扫描(不走目录发现,免得 gitignore 参与口径)。"""
    out = workdir / f"{config.stem}.json"
    command = [
        opengrep,
        "scan",
        "--config",
        str(config),
        *_optional_flags(opengrep),
        "--json",
        "-o",
        str(out),
        *targets,
    ]
    proc = subprocess.run(
        command, cwd=root, capture_output=True, text=True, check=False
    )
    problem = ""
    payload: dict = {}
    if not out.is_file():
        problem = f"opengrep 没有写出 JSON({out.name}),退出码 {proc.returncode}"
    else:
        try:
            loaded = json.loads(out.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            problem = f"JSON 解析失败:{exc}"
        else:
            if isinstance(loaded, dict):
                payload = loaded
            else:
                problem = "JSON 顶层不是对象"
    return Scan(
        payload=payload,
        command=command,
        returncode=proc.returncode,
        stderr=proc.stderr,
        problem=problem,
    )


def _payload_problems(
    payload: dict,
    expected: set[str],
    root: pathlib.Path,
    *,
    check_scope: bool,
) -> list[str]:
    """断言 JSON 结构与扫描范围。缺键一律算问题 —— 不能用 .get 默认放行成假绿。"""
    problems: list[str] = []
    for key in ("results", "errors", "paths"):
        if key not in payload:
            return [f"JSON 缺顶层键 {key}(实际键:{sorted(payload)})"]
    if not isinstance(payload["results"], list):
        problems.append("results 不是数组")
    errors = payload["errors"]
    if not isinstance(errors, list):
        problems.append("errors 不是数组")
    elif errors:
        problems.append(f"opengrep 报告 {len(errors)} 个错误:{errors[:3]}")
    paths = payload["paths"]
    if not isinstance(paths, dict) or not isinstance(paths.get("scanned"), list):
        problems.append(f"paths.scanned 缺失或不是数组(实际:{str(paths)[:200]})")
        return problems
    if not check_scope:
        return problems
    raw_scanned = [str(item) for item in paths["scanned"]]
    scanned = {_rel(item, root) for item in raw_scanned}
    missing = sorted(expected - scanned)
    extra = sorted(scanned - expected)
    if missing:
        problems.append(
            f"opengrep 漏扫 {len(missing)} 个自制脚本会扫的文件:{missing[:5]}"
            f"(paths.scanned 原始样例:{raw_scanned[:3]})"
        )
    if extra:
        problems.append(
            f"opengrep 多扫 {len(extra)} 个范围外文件:{extra[:5]}"
            f"(paths.scanned 原始样例:{raw_scanned[:3]})"
        )
    return problems


# 允许的退出码:0=无发现,1=有发现。之外的退出码按工具失败阻断,
# 但日志必须带上实际退出码,免得把「有发现」误判成工具故障。
FINDINGS_EXIT_CODES = frozenset({0, 1})


def _scan_problems(
    label: str,
    scan: Scan,
    expected: set[str],
    root: pathlib.Path,
    *,
    check_scope: bool,
) -> list[str]:
    raw: list[str] = []
    results = scan.payload.get("results")
    result_count = len(results) if isinstance(results, list) else "缺失"
    print(f"[{label}] 退出码 {scan.returncode},results {result_count},stderr {len(scan.stderr)} 字节")
    if scan.problem:
        raw.append(scan.problem)
    else:
        if scan.returncode not in FINDINGS_EXIT_CODES:
            raw.append(
                f"opengrep 退出码 {scan.returncode} 不在允许集合 {sorted(FINDINGS_EXIT_CODES)}"
                "(0=无发现,1=有发现);若本版本「有发现」用别的退出码,按本次日志改集合"
            )
        raw += _payload_problems(scan.payload, expected, root, check_scope=check_scope)
    if raw:
        print(f"[{label}] 命令:{' '.join(scan.command)}", file=sys.stderr)
    if scan.stderr:
        # 原文打印、不截尾:skipped rule / 模式解析失败之类的提示通常在开头。
        if len(scan.stderr) <= 20000:
            body = scan.stderr
        else:
            body = (
                f"{scan.stderr[:10000]}\n"
                f"…(中间 {len(scan.stderr) - 20000} 字节省略)…\n"
                f"{scan.stderr[-10000:]}"
            )
        print(f"[{label}] opengrep stderr 原文:\n{body}")
    return [f"[{label}] {item}" for item in raw]


def _resolve_rule_id(rule_id: str, meta: dict[str, tuple[int, str]]) -> tuple[str, int, str]:
    """把 opengrep 的 check_id 还原成配置里的规则 id。

    opengrep 的 check_id 带配置位置前缀(斜杠变点,连配置文件名都可能不在里头),
    前缀随配置路径变化,不能硬编码。这里只认两种形态:等于裸 id,或以 `.<裸 id>` 结尾。
    匹配不到、或同时匹配到多条(歧义)一律返回 unknown,由上层判红。
    """
    if rule_id in meta:
        return rule_id, *meta[rule_id]
    matches = [key for key in meta if rule_id.endswith(f".{key}")]
    if len(matches) == 1:
        key = matches[0]
        return key, *meta[key]
    return rule_id, -1, "unknown"


def _hits(payload: dict, root: pathlib.Path, meta: dict[str, tuple[int, str]]) -> list[Hit]:
    hits: list[Hit] = []
    for item in payload.get("results", []):
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("check_id", ""))
        rule_id, repo_rule, equivalence = _resolve_rule_id(raw_id, meta)
        line = (item.get("start") or {}).get("line", 0)
        hits.append(
            Hit(
                rule_id=rule_id,
                repo_rule=repo_rule,
                equivalence=equivalence,
                rel=_rel(str(item.get("path", "")), root),
                line=line if isinstance(line, int) else 0,
                raw_rule_id=raw_id,
            )
        )
    return hits


def _custom_hits(root: pathlib.Path) -> set[tuple[int, str, int]]:
    """自制脚本规则 1/2/6/7 的全部命中(不吃 allowlist)。"""
    hits: set[tuple[int, str, int]] = set()
    for path, rel in _CUSTOM.iter_python_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        nodes = list(ast.walk(tree))
        findings = (
            *_CUSTOM.rule1_findings(rel, tree),
            *_CUSTOM.rule2_findings(rel, nodes),
            *_CUSTOM.rule6_findings(rel, tree, nodes),
            *_CUSTOM.rule7_findings(rel, nodes),
        )
        for finding in findings:
            hits.add((finding.rule, rel, int(finding.target.rsplit(":", 1)[1])))
    return hits


def _load_config_meta(config: pathlib.Path) -> tuple[dict[str, tuple[int, str]], list[str]]:
    """读规则配置里的 id / metadata,顺便校验配置本身没写错。"""
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - 环境问题,不是规则问题
        return {}, [f"需要 pyyaml 才能读规则配置:{exc}"]
    if not config.is_file():
        return {}, [f"找不到规则配置:{config}"]
    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, list):
        return {}, [f"{config.name} 里没有 rules 数组"]
    problems: list[str] = []
    meta: dict[str, tuple[int, str]] = {}
    for rule in rules:
        if not isinstance(rule, dict):
            problems.append(f"{config.name}: 有规则不是对象")
            continue
        rule_id = rule.get("id")
        rule_meta = rule.get("metadata") or {}
        repo_rule = rule_meta.get("repo_rule")
        equivalence = rule_meta.get("equivalence")
        if not isinstance(rule_id, str):
            problems.append(f"{config.name}: 有规则缺 id")
            continue
        if rule_id in meta:
            problems.append(f"{config.name}: 规则 id 重复:{rule_id}")
        if repo_rule not in MIGRATED_RULES:
            problems.append(f"{config.name}: {rule_id} 的 metadata.repo_rule={repo_rule!r} 不在 {MIGRATED_RULES}")
        if equivalence not in {"asserted", "exploratory"}:
            problems.append(f"{config.name}: {rule_id} 的 metadata.equivalence={equivalence!r} 非法")
        meta[rule_id] = (
            repo_rule if isinstance(repo_rule, int) else -1,
            equivalence if isinstance(equivalence, str) else "unknown",
        )
    return meta, problems


def _residual_key(
    miss: tuple[int, str, int],
    sources: dict[str, str],
    residuals: dict[tuple[int, str, str], str],
) -> tuple[int, str, str] | None:
    rule, rel, line = miss
    lines = sources.get(rel, "").splitlines()
    text = lines[line - 1] if 0 < line <= len(lines) else ""
    for key in residuals:
        if key[0] == rule and key[1] == rel and key[2] in text:
            return key
    return None


def _diff_problems(
    custom: set[tuple[int, str, int]],
    hits: list[Hit],
    sources: dict[str, str],
    meta: dict[str, tuple[int, str]],
    residuals: dict[tuple[int, str, str], str],
) -> tuple[list[str], list[str]]:
    """按规则编号差分。返回 (问题, 记录行)。"""
    problems: list[str] = []
    notes: list[str] = []

    unknown = sorted({hit.rule_id for hit in hits} - set(meta))
    if unknown:
        problems.append(f"结果里出现配置外的规则:{unknown}")

    seen = {hit.rule_id for hit in hits}
    for rule_id in sorted(meta):
        if rule_id not in seen:
            problems.append(f"规则 {rule_id} 在探针里一次都没命中,无法证明它有效")

    asserted_rules = {rule for rule, eq in meta.values() if eq == "asserted"}
    custom_asserted = {item for item in custom if item[0] in asserted_rules}
    for rule in sorted(asserted_rules):
        if not any(item[0] == rule for item in custom_asserted):
            problems.append(f"规则 {rule} 在探针里没有自制脚本正例,0 对 0 不算等价")

    opengrep_asserted = {
        (hit.repo_rule, hit.rel, hit.line) for hit in hits if hit.equivalence == "asserted"
    }
    for extra in sorted(opengrep_asserted - custom_asserted):
        problems.append(f"未批准扩大:opengrep 多报 {extra},自制脚本不报")

    used: set[tuple[int, str, str]] = set()
    for miss in sorted(custom_asserted - opengrep_asserted):
        key = _residual_key(miss, sources, residuals)
        if key is None:
            problems.append(f"覆盖缩小:自制脚本报 {miss},opengrep 没报,且未在 RESIDUALS 登记原因")
            continue
        used.add(key)
        notes.append(f"残余(已登记) {miss}:{residuals[key]}")

    for key, reason in sorted(residuals.items()):
        if key not in used:
            problems.append(f"RESIDUALS 登记没用上(代码或规则变了要重新登记):{key} — {reason}")

    exploratory_rules = {rule for rule, eq in meta.values() if eq == "exploratory"}
    opengrep_expl = {
        (hit.repo_rule, hit.rel, hit.line) for hit in hits if hit.equivalence == "exploratory"
    }
    custom_expl = {item for item in custom if item[0] in exploratory_rules}
    notes.append(f"探索规则命中 {len(opengrep_expl)} 处,自制脚本同口径 {len(custom_expl)} 处")
    for extra in sorted(opengrep_expl - custom_expl):
        notes.append(f"探索规则多报(仅记录):{extra}")
    for miss in sorted(custom_expl - opengrep_expl):
        notes.append(f"探索规则未覆盖(仅记录):{miss}")

    return problems, notes


def _diff_report(
    custom: set[tuple[int, str, int]],
    hits: list[Hit],
    meta: dict[str, tuple[int, str]],
) -> list[str]:
    """只记录差集,不做断言(PR 1 报告模式)。"""
    lines: list[str] = []
    for equivalence in ("asserted", "exploratory"):
        rules = {rule for rule, eq in meta.values() if eq == equivalence}
        found = {(hit.repo_rule, hit.rel, hit.line) for hit in hits if hit.equivalence == equivalence}
        expected = {item for item in custom if item[0] in rules}
        for extra in sorted(found - expected):
            lines.append(f"[{equivalence}] opengrep 多报:{extra}")
        for miss in sorted(expected - found):
            lines.append(f"[{equivalence}] opengrep 少报:{miss}")
    return lines


def _mode_self_test(residuals: dict[tuple[int, str, str], str]) -> list[str]:
    """证明本脚本的断言会变红:喂各种「看起来正常」的坏输入。"""
    problems: list[str] = []
    root = pathlib.Path("/nonexistent-opengrep-selftest")
    expected = {"a.py"}
    good = {"results": [], "errors": [], "paths": {"scanned": ["a.py"], "skipped": []}}
    if _payload_problems(good, expected, root, check_scope=True):
        problems.append("自检失败:正常 payload 被判红")

    cases = {
        "缺 results": {"errors": [], "paths": {"scanned": ["a.py"]}},
        "缺 errors": {"results": [], "paths": {"scanned": ["a.py"]}},
        "缺 paths": {"results": [], "errors": []},
        "paths.scanned 缺失": {"results": [], "errors": [], "paths": {"skipped": []}},
        "errors 非空": {
            "results": [],
            "errors": [{"message": "boom"}],
            "paths": {"scanned": ["a.py"]},
        },
        "漏扫": {"results": [], "errors": [], "paths": {"scanned": [], "skipped": []}},
        "多扫": {
            "results": [],
            "errors": [],
            "paths": {"scanned": ["a.py", "b.py"], "skipped": []},
        },
    }
    for name, payload in cases.items():
        if not _payload_problems(payload, expected, root, check_scope=True):
            problems.append(f"自检失败:{name} 未被判红")

    meta = {"rule-x": (2, "asserted")}
    sources = {"x.py": "decrypt(row)\nunwrap(row)\n"}
    custom = {(2, "x.py", 1)}
    hits = [Hit("rule-x", 2, "asserted", "x.py", 1)]

    baseline, _ = _diff_problems(custom, hits, sources, meta, {})
    if baseline:
        problems.append(f"自检失败:等价输入被判红:{baseline}")

    extra_hits = [*hits, Hit("rule-x", 2, "asserted", "x.py", 2)]
    if not _diff_problems(custom, extra_hits, sources, meta, {})[0]:
        problems.append("自检失败:多报未被判红")

    wider_custom = {(2, "x.py", 1), (2, "x.py", 2)}
    if not _diff_problems(wider_custom, hits, sources, meta, {})[0]:
        problems.append("自检失败:未登记的少报未被判红")

    registered = {(2, "x.py", "unwrap(row)"): "自检用的临时登记"}
    allowed, notes = _diff_problems(wider_custom, hits, sources, meta, registered)
    if allowed:
        problems.append(f"自检失败:已登记残余被误判为红:{allowed}")
    if not any("残余(已登记)" in note for note in notes):
        problems.append("自检失败:已登记残余没有出现在记录里")

    stale = {(2, "x.py", "这段代码不存在"): "自检用的过期登记"}
    if not _diff_problems(custom, hits, sources, meta, stale)[0]:
        problems.append("自检失败:过期残余登记未被判红")

    dead_meta = {"rule-x": (2, "asserted"), "rule-y": (2, "asserted")}
    if not _diff_problems(custom, hits, sources, dead_meta, {})[0]:
        problems.append("自检失败:一次都没命中的规则未被判红")

    # 退出码分类:有发现(1)不许被当成工具失败,异常退出码必须判红。
    findings_payload = {
        "results": [{"check_id": "rule-x", "path": "a.py", "start": {"line": 1}}],
        "errors": [],
        "paths": {"scanned": ["a.py"], "skipped": []},
    }
    findings_scan = Scan(
        payload=findings_payload, command=["fake"], returncode=1, stderr="", problem=""
    )
    if _scan_problems("自检", findings_scan, expected, root, check_scope=True):
        problems.append("自检失败:有发现的退出码 1 被误判为工具失败")
    crash_scan = Scan(
        payload=good, command=["fake"], returncode=2, stderr="boom", problem=""
    )
    if not _scan_problems("自检", crash_scan, expected, root, check_scope=True):
        problems.append("自检失败:异常退出码 2 未被判红")

    # check_id 还原:裸 id、点前缀、歧义、未知四种情况都要判对。
    resolve_meta = {"rule-a": (1, "asserted"), "ns.rule-a": (2, "exploratory")}
    if _resolve_rule_id("rule-a", resolve_meta) != ("rule-a", 1, "asserted"):
        problems.append("自检失败:裸 check_id 没有还原成自身")
    if _resolve_rule_id("home.runner.x..opengrep.rule-a", resolve_meta) != (
        "rule-a",
        1,
        "asserted",
    ):
        problems.append("自检失败:带前缀的 check_id 没有按后缀还原")
    if _resolve_rule_id("x.ns.rule-a", resolve_meta)[2] != "unknown":
        problems.append("自检失败:歧义后缀没有被判成 unknown")
    if _resolve_rule_id("rule-zzz", resolve_meta)[2] != "unknown":
        problems.append("自检失败:未知 check_id 没有被判成 unknown")

    # 根级 tests/ 丢弃:只丢规则 2/6,规则 1 保留,嵌套 tests/ 不动;
    # 自制脚本在根级 tests/ 里若有规则 2/6 命中,必须判红。
    drop_hits = [
        Hit("r2", 2, "asserted", "tests/a.py", 1),
        Hit("r6", 6, "exploratory", "tests/a.py", 2),
        Hit("r1", 1, "exploratory", "tests/a.py", 3),
        Hit("r2", 2, "asserted", "tts_erp_v2/api/tests/b.py", 4),
    ]
    kept, drop_problems, dropped = _drop_root_tests(drop_hits, set())
    if drop_problems:
        problems.append(f"自检失败:自制脚本 0 命中时丢弃不该判红:{drop_problems}")
    if dropped != 2 or [hit.rel for hit in kept] != [
        "tests/a.py",
        "tts_erp_v2/api/tests/b.py",
    ]:
        problems.append("自检失败:根级 tests/ 的丢弃没有按规则号生效")
    if not _drop_root_tests(drop_hits, {(2, "tests/a.py", 9)})[1]:
        problems.append("自检失败:自制脚本在根级 tests/ 有规则 2/6 命中时没有判红")

    if residuals is not RESIDUALS:  # pragma: no cover - 只防误传
        problems.append("自检失败:residuals 应当就是模块级 RESIDUALS")

    # 接线自检:用假扫描桩把两个模式真跑一遍,证明 main 的调用签名没写错
    # (CI 首跑就因为漏传 residuals 炸过 TypeError),同时证明「空结果」会被判红、
    # 「报告模式」不会因为没有发现而阻断。
    def fake_scan(scanned: list[str]):
        def run(opengrep, config, root, targets, workdir):
            payload = {
                "results": [],
                "errors": [],
                "paths": {"scanned": scanned, "skipped": []},
            }
            return Scan(payload=payload, command=["fake"], returncode=0, stderr="", problem="")

        return run

    stub_meta = {
        "stub-rule1": (1, "asserted"),
        "stub-rule2": (2, "asserted"),
        "stub-rule6": (6, "exploratory"),
        "stub-rule7": (7, "asserted"),
    }
    try:
        fixture_problems, _ = _mode_fixtures(
            "fake-opengrep", stub_meta, [], residuals, run_scan=fake_scan(sorted(FIXTURES))
        )
    except TypeError as exc:
        problems.append(f"自检失败:_mode_fixtures 接线错误:{exc!r}")
    else:
        if not any("覆盖缩小" in item for item in fixture_problems):
            problems.append("自检失败:空结果桩没有被判成覆盖缩小")
        if not any("一次都没命中" in item for item in fixture_problems):
            problems.append("自检失败:空结果桩没有触发「规则一次都没命中」")

    with tempfile.TemporaryDirectory(prefix="opengrep-selftest-") as tmp:
        stub_root = pathlib.Path(tmp)
        (stub_root / "a.py").write_text("x = 1\n", encoding="utf-8")
        (stub_root / "b.py").write_text("y = 2\n", encoding="utf-8")
        try:
            repo_problems, _ = _mode_repo(
                "fake-opengrep", stub_root, stub_meta, [], run_scan=fake_scan(["a.py", "b.py"])
            )
        except TypeError as exc:
            problems.append(f"自检失败:_mode_repo 接线错误:{exc!r}")
        else:
            if repo_problems:
                problems.append(f"自检失败:报告模式下空发现不该阻断:{repo_problems}")
        try:
            miss_problems, _ = _mode_repo(
                "fake-opengrep", stub_root, stub_meta, [], run_scan=fake_scan(["a.py"])
            )
        except TypeError as exc:
            problems.append(f"自检失败:_mode_repo 接线错误:{exc!r}")
        else:
            if not any("漏扫" in item for item in miss_problems):
                problems.append("自检失败:漏扫没有被范围断言拦住")

    return problems


# 自制脚本里带根级 tests/ 豁免的规则:规则 2 豁免 rel.startswith("tests/"),
# 规则 6 豁免 tests/ 与 alembic/;规则 1 与规则 7 没有这条豁免。
ROOT_TESTS_EXEMPT_RULES = frozenset({2, 6})


def _drop_root_tests(
    hits: list[Hit], custom: set[tuple[int, str, int]]
) -> tuple[list[Hit], list[str], int]:
    """按自制脚本口径丢掉根级 tests/ 里的规则 2 / 规则 6 命中。

    opengrep 2.3.0 的 paths.exclude 是任意深度匹配(CI 实测 tests/** 与 /tests/** 都把
    tts_erp_v2/api/tests/ 一起排除),表达不了「只在根级」,所以规则文件里不写 tests 排除,
    改由这里按规则号丢;规则 1 与规则 7 的命中不动。

    护栏:自制脚本在根级 tests/ 里若报出规则 2/6 的命中,说明它的豁免口径变了,
    这里的丢弃会掩盖真实发现 —— 直接判红。
    """
    problems: list[str] = []
    hidden = sorted(
        item
        for item in custom
        if item[0] in ROOT_TESTS_EXEMPT_RULES and item[1].startswith("tests/")
    )
    if hidden:
        problems.append(
            f"自制脚本在根级 tests/ 里报出规则 2/6 的命中,探针的丢弃会掩盖它:{hidden[:5]}"
        )
    kept = [
        hit
        for hit in hits
        if not (hit.repo_rule in ROOT_TESTS_EXEMPT_RULES and hit.rel.startswith("tests/"))
    ]
    return kept, problems, len(hits) - len(kept)


def _mode_fixtures(
    opengrep: str,
    meta: dict[str, tuple[int, str]],
    config_problems: list[str],
    residuals: dict[tuple[int, str, str], str],
    run_scan=_run_scan,
) -> tuple[list[str], list[str]]:
    """正反例差分:不等价即失败。"""
    problems = list(config_problems)
    notes: list[str] = []
    with tempfile.TemporaryDirectory(prefix="opengrep-probe-") as tmp:
        workdir = pathlib.Path(tmp)
        root = workdir / "repo"
        for rel, source in FIXTURES.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
        # 自制脚本的口径先算好,避免扫描工具往目录里写东西影响结果。
        custom = _custom_hits(root)
        targets = sorted(FIXTURES)
        scope_scan = run_scan(opengrep, SCOPE_CONFIG, root, targets, workdir)
        problems += _scan_problems("范围探针", scope_scan, set(FIXTURES), root, check_scope=True)
        rules_scan = run_scan(opengrep, RULES_CONFIG, root, targets, workdir)
        problems += _scan_problems("规则扫描", rules_scan, set(FIXTURES), root, check_scope=False)
        if problems:
            return problems, notes
        hits = _hits(rules_scan.payload, root, meta)
        hits, drop_problems, dropped = _drop_root_tests(hits, custom)
        problems += drop_problems
        if dropped:
            notes.append(f"按自制脚本口径丢掉根级 tests/ 里的规则 2/6 命中 {dropped} 处")
        diff_problems, diff_notes = _diff_problems(custom, hits, FIXTURES, meta, residuals)
        problems += diff_problems
        notes += diff_notes
        notes.append("── 各规则命中(还原后的规则 id | 原始 check_id)──")
        grouped: dict[str, list[str]] = {}
        raws: dict[str, set[str]] = {}
        for hit in hits:
            grouped.setdefault(hit.rule_id, []).append(f"{hit.rel}:{hit.line}")
            raws.setdefault(hit.rule_id, set()).add(hit.raw_rule_id)
        for rule_id in sorted(meta):
            lines = sorted(grouped.get(rule_id, []))
            notes.append(f"    {rule_id}: {len(lines)} 处 {lines} | raw={sorted(raws.get(rule_id, set()))}")
        unresolved = sorted({hit.raw_rule_id for hit in hits if hit.equivalence == "unknown"})
        if unresolved:
            notes.append(f"    未能还原的 check_id:{unresolved}")
        skipped = rules_scan.payload.get("paths", {}).get("skipped")
        if isinstance(skipped, list) and skipped:
            notes.append(f"    paths.skipped {len(skipped)} 个:{skipped[:5]}")
        notes.append(f"fixture:{len(FIXTURES)} 个文件,自制脚本 {len(custom)} 处命中")
    return problems, notes


def _mode_repo(
    opengrep: str,
    root: pathlib.Path,
    meta: dict[str, tuple[int, str]],
    config_problems: list[str],
    run_scan=_run_scan,
) -> tuple[list[str], list[str]]:
    """真实树:范围与 errors 阻断,发现只报告。"""
    problems = list(config_problems)
    notes: list[str] = []
    scope = {rel for _, rel in _CUSTOM.iter_python_files(root)}
    custom = _custom_hits(root)
    targets = sorted(scope)
    with tempfile.TemporaryDirectory(prefix="opengrep-repo-") as tmp:
        workdir = pathlib.Path(tmp)
        scope_scan = run_scan(opengrep, SCOPE_CONFIG, root, targets, workdir)
        problems += _scan_problems("范围探针", scope_scan, scope, root, check_scope=True)
        rules_scan = run_scan(opengrep, RULES_CONFIG, root, targets, workdir)
        problems += _scan_problems("规则扫描", rules_scan, scope, root, check_scope=False)
        if problems:
            return problems, notes
        hits = _hits(rules_scan.payload, root, meta)
        hits, drop_problems, dropped = _drop_root_tests(hits, custom)
        problems += drop_problems
        if dropped:
            notes.append(f"按自制脚本口径丢掉根级 tests/ 里的规则 2/6 命中 {dropped} 处")
        notes.append(f"JSON 顶层键:{sorted(rules_scan.payload)}")
        paths = rules_scan.payload.get("paths", {})
        notes.append(
            f"paths.scanned={len(paths.get('scanned', []))} "
            f"paths.skipped={len(paths.get('skipped', []))}"
        )
    unknown = sorted({hit.rule_id for hit in hits} - set(meta))
    if unknown:
        problems.append(f"结果里出现配置外的规则:{unknown}")
    notes.append(f"扫描范围:{len(scope)} 个 .py,与自制脚本口径一致")
    by_rule: dict[int, dict[tuple[str, int], set[str]]] = {}
    for hit in hits:
        label = f"{hit.rule_id}({hit.equivalence})"
        if hit.raw_rule_id and hit.raw_rule_id != hit.rule_id:
            label += f"[raw={hit.raw_rule_id}]"
        by_rule.setdefault(hit.repo_rule, {}).setdefault((hit.rel, hit.line), set()).add(label)
    for rule in MIGRATED_RULES:
        found = by_rule.get(rule, {})
        custom_count = sum(1 for item in custom if item[0] == rule)
        notes.append(f"[规则 {rule}] opengrep {len(found)} 处 / 自制脚本 {custom_count} 处")
        for (rel, line), ids in sorted(found.items()):
            notes.append(f"    {rel}:{line} {', '.join(sorted(ids))}")
    notes.append("── 差分(仅记录,不阻断)──")
    notes += _diff_report(custom, hits, meta)
    notes.append("发现只报告:本次不因 opengrep 的发现而失败。")
    return problems, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--opengrep", default="opengrep", help="opengrep 可执行文件路径或命令名")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--fixtures", action="store_true")
    parser.add_argument("--repo", type=pathlib.Path, default=None)
    args = parser.parse_args(argv)

    run_all = not (args.self_test or args.fixtures or args.repo is not None)
    problems: list[str] = []
    notes: list[str] = []
    opengrep: str | None = None

    if run_all or args.self_test:
        self_problems = _mode_self_test(RESIDUALS)
        problems += [f"[自检] {item}" for item in self_problems]
        print(f"[自检] {'通过' if not self_problems else '失败'}")

    if run_all or args.fixtures or args.repo is not None:
        opengrep = _resolve_opengrep(args.opengrep)
        if opengrep is None:
            print(f"[opengrep] 找不到可执行文件:{args.opengrep}", file=sys.stderr)
            return 2
        version = subprocess.run(
            [opengrep, "--version"], capture_output=True, text=True, check=False
        ).stdout.strip()
        print(f"[opengrep] {version}")
        print(f"[opengrep] 可选标志:{' '.join(_optional_flags(opengrep)) or '(无)'}")
        meta, config_problems = _load_config_meta(RULES_CONFIG)
        if run_all or args.fixtures:
            mode_problems, mode_notes = _mode_fixtures(
                opengrep, meta, config_problems, RESIDUALS
            )
            problems += mode_problems
            notes += mode_notes
        if run_all or args.repo is not None:
            root = (args.repo or REPO_ROOT).resolve()
            mode_problems, mode_notes = _mode_repo(opengrep, root, meta, config_problems)
            problems += mode_problems
            notes += mode_notes

    for note in notes:
        print(note)
    if problems:
        print("── 探针失败 ──", file=sys.stderr)
        for item in problems:
            print(f"  {item}", file=sys.stderr)
        if opengrep is not None:
            print("---- opengrep scan --help(诊断用) ----", file=sys.stderr)
            print(_scan_help(opengrep), file=sys.stderr)
        return 1
    print("探针通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
