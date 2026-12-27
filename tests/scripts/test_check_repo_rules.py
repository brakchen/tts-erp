"""仓库规则静态门禁必须能抓出新违规、且不误报存量。

每条规则都覆盖两个方向：合成 fixture 里造一个违规必须 exit 1；合规写法
（含白名单允许的存量与嵌套 def/lambda 豁免）必须 exit 0。最后一条用真实
仓库树验证只允许 baseline 白名单内的发现。全部用临时目录造文件，不连库。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from check_repo_rules import main


def _make_repo(
    tmp_path: Path,
    *,
    agents: str = "",
    allowlist: str = "",
    files: dict[str, str] | None = None,
) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "alembic" / "versions").mkdir(parents=True)
    (root / "tts_erp_v2").mkdir(parents=True)
    (root / "AGENTS.md").write_text(agents, encoding="utf-8")
    (root / "scripts" / "repo_rules_allowlist.txt").write_text(allowlist, encoding="utf-8")
    for rel, content in (files or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


# ─── 规则 1：async 内同步数据库调用 ───────────────────────────────────


def test_rule1_flags_sync_db_calls_inside_async(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/api/v2/bad.py": (
                "async def handler(session):\n"
                "    session.execute(text('select 1'))\n"
                "    psycopg2.connect('dsn')\n"
                "    SessionLocal()\n"
            )
        },
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "[规则 1]" in out
    assert "tts_erp_v2/api/v2/bad.py:2" in out
    assert "tts_erp_v2/api/v2/bad.py:3" in out
    assert "tts_erp_v2/api/v2/bad.py:4" in out
    assert "新增违规 3 条" in out


def test_rule1_ignores_awaited_calls_nested_defs_and_sync_defs(
    tmp_path: Path, capsys
) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/api/v2/ok.py": (
                "async def handler(session):\n"
                "    await session.execute(text('select 1'))\n"
                "    def nested():\n"
                "        return session.execute(text('select 1'))\n"
                "    run = lambda: session.execute(text('select 1'))\n"
                "    return run, nested\n"
                "\n"
                "def sync_helper(session):\n"
                "    session.execute(text('select 1'))\n"
                "    session.commit()\n"
            )
        },
    )
    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    assert "新增违规 0 条" in out


# ─── 规则 2：凭证访问 ──────────────────────────────────────────────────


def test_rule2_flags_oauth_tokens_and_direct_decrypt(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/api/v2/creds.py": (
                "from cryptography.fernet import Fernet\n"
                "\n"
                "def leak(session, row):\n"
                "    rows = session.execute(text('SELECT * FROM oauth_tokens')).all()\n"
                "    return decrypt(row.ciphertext), rows\n"
            )
        },
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "[规则 2]" in out
    assert "tts_erp_v2/api/v2/creds.py:1" in out
    assert "tts_erp_v2/api/v2/creds.py:4" in out
    assert "tts_erp_v2/api/v2/creds.py:5" in out


def test_rule2_blocks_quoted_legacy_sql_and_decryption_aliases(
    tmp_path: Path, capsys
) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/api/creds.py": (
                "from tts_erp_v2.proxy.token_service import CredentialsView as View, decrypt as unwrap\n"
                "session.execute(text('SELECT * FROM ONLY \"legacy\" . \"oauth_tokens\"'))\n"
                "unwrap(row.ciphertext)\n"
                "View.from_row(row)\n"
                "service.CredentialsView.from_row(row)\n"
            ),
        },
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    for line in (2, 3, 4, 5):
        assert f"tts_erp_v2/api/creds.py:{line}" in out


def test_rule2_allows_token_service_models_migrations_and_tests(
    tmp_path: Path, capsys
) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/api/creds.py": (
                "from tts_erp_v2.proxy.token_service import load_credentials\n"
                "view = load_credentials(session, 'tiktok', shop_id)\n"
                "session.execute(text('SELECT id FROM integration.credentials'))\n"
                "Shipment.from_row(row)\n"
            ),
            "tts_erp_v2/proxy/token_service.py": (
                "from cryptography.fernet import Fernet\n"
                "\n"
                "def decrypt(blob):\n"
                "    return Fernet(key).decrypt(blob)\n"
            ),
            "tts_erp_v2/db/models/integration.py": (
                "class Credentials:\n"
                "    __tablename__ = 'oauth_tokens'\n"
            ),
            "alembic/versions/0001_old.py": (
                "revision = '0001_old'\n"
                "\n"
                "def upgrade():\n"
                "    op.execute('DELETE FROM oauth_tokens')\n"
            ),
            "tests/test_creds.py": (
                "from cryptography.fernet import Fernet\n"
                "\n"
                "def test_x():\n"
                "    decrypt(b'x')\n"
            ),
        },
    )
    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    assert "新增违规 0 条" in out


# ─── 规则 3：scripts/*.py 命名 ────────────────────────────────────────


def test_rule3_flags_unprefixed_script(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "scripts/bad_tool.py": "print('x')\n",
            "scripts/oneoff_good.py": "print('x')\n",
        },
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "[规则 3]" in out
    assert "scripts/bad_tool.py" in out
    assert "scripts/oneoff_good.py" not in out


def test_rule3_allows_prefixes_and_allowlisted_scripts(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        allowlist="3  scripts/legacy_tool.py  # 既有常驻脚本\n",
        files={
            "scripts/oneoff_a.py": "",
            "scripts/probe_b.py": "",
            "scripts/smoke_c.py": "",
            "scripts/dump_d.py": "",
            "scripts/__init__.py": "",
            "scripts/legacy_tool.py": "",
        },
    )
    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    assert "新增违规 0 条" in out
    assert "allowlist 命中 1 条" in out


# ─── 规则 4：AGENTS.md 引用的 docs 路径存在 ───────────────────────────


def test_rule4_flags_missing_docs_path(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        agents="先读 \u0060docs/guides/missing.md\u0060。\n",
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "[规则 4]" in out
    assert "docs/guides/missing.md" in out
    assert "AGENTS.md:1" in out


def test_rule4_ignores_existing_dir_and_plain_markdown_links(
    tmp_path: Path, capsys
) -> None:
    root = _make_repo(
        tmp_path,
        agents=(
            "先读 \u0060docs/guides/existing.md\u0060 和 \u0060docs/archive/\u0060；"
            "普通链接 [x](docs/not-backticked.md) 不在检查范围。\n"
        ),
        files={
            "docs/guides/existing.md": "ok\n",
            "docs/archive/.keep": "",
        },
    )
    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    assert "新增违规 0 条" in out


# ─── 规则 5：alembic revision id 长度 ────────────────────────────────


def test_rule5_flags_overlong_revision_id(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "alembic/versions/0001_long.py": "revision = '" + "a" * 33 + "'\n",
        },
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "[规则 5]" in out
    assert "alembic/versions/0001_long.py" in out
    assert "长度 33" in out


def test_rule5_accepts_revision_up_to_32(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "alembic/versions/0001_ok.py": "revision = '" + "a" * 32 + "'\n",
            "alembic/versions/0002_short.py": "revision: str = '0002_short'\n",
        },
    )
    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    assert "新增违规 0 条" in out


def test_rule6_rejects_shop_mutations(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/jobs/tiktok/bad.py": (
                "ENDPOINT = '/return_refund/202309/cancellations'\n"
                "proxy_call('POST', '/return_refund/202309/returns')\n"
                "proxy_call('POST', f'/order/202309/orders/{order_id}/confirm')\n"
                "client.post(path='/product/202309/products')\n"
                "client.delete(path=f'/product/202309/products/{item_id}')\n"
                "TEMPLATE = '/fulfillment/202309/orders/{id}/verify_shipping'\n"
                "PRODUCTS = '/product/202309/products'\n"
                "proxy_call('POST', PRODUCTS)\n"
            ),
        },
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "[规则 6]" in out
    for line in (1, 2, 3, 4, 5, 6, 8):
        assert f"tts_erp_v2/jobs/tiktok/bad.py:{line}" in out


def test_rule6_allows_reads_and_non_shop_routes(tmp_path: Path) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/jobs/tiktok/read.py": (
                "proxy_call('POST', '/return_refund/202309/cancellations/search')\n"
                "proxy_call('POST', '/return_refund/202309/returns/search')\n"
                "client.post(path='/product/202309/products/search')\n"
                "proxy_call('POST', '/order/202309/orders/search')\n"
                "proxy_call('POST', '/order/202309/orders/search?page_size=50')\n"
                "client.get(path=f'/fulfillment/202309/orders/{order_id}/tracking')\n"
                "proxy('GET', '/finance/202309/statements')\n"
                "proxy('GET', f'/product/202309/products/{product_id}')\n"
                "client.post(path='/v2/daily-video/claim')\n"
                "client.post(path='/v2/orders/TEST_1/cancel')\n"
            ),
            "tests/test_shop.py": "client.post(path='/product/202309/products')\n",
        },
    )
    assert main([str(root)]) == 0


def test_rule7_rejects_direct_fx_calls_and_key_access(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/api/v2/quotes.py": (
                "import tts_erp_v2.proxy.exchangerate.client as fx\n"
                "from ...proxy.exchangerate import fetch_standard_rates as fetch\n"
                "from tts_erp_v2.proxy import exchangerate\n"
                "key = os.getenv('EXCHANGERATE_API_KEY')\n"
                "url = f'https://v6.exchangerate-api.com/v6/{key}/latest/USD'\n"
                "key = settings.EXCHANGERATE_API_KEY\n"
            ),
            "miaoshou/quotes.py": "from tts_erp_v2.proxy.exchangerate import client\n",
        },
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "[规则 7]" in out
    assert "miaoshou/quotes.py:1" in out
    for line in range(1, 7):
        assert f"tts_erp_v2/api/v2/quotes.py:{line}" in out


def test_rule7_allows_fx_sync_metadata_and_docs(tmp_path: Path) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "tts_erp_v2/jobs/exchangerate/sync.py": (
                "from tts_erp_v2.proxy.exchangerate import fetch_standard_rates\n"
                "key = os.environ['EXCHANGERATE_API_KEY']\n"
            ),
            "tts_erp_v2/proxy/exchangerate/client.py": "HOST = 'v6.exchangerate-api.com'\n",
            "tts_erp_v2/reports/quotes.py": (
                "'Rates come from v6.exchangerate-api.com'\n"
                "from tts_erp_v2.proxy.exchangerate import ExchangeRateAPIError\n"
                "from tts_erp_v2.fx.rates import convert\n"
                "def read():\n"
                "    'No EXCHANGERATE_API_KEY required.'\n"
            ),
        },
    )
    assert main([str(root)]) == 0


def test_only_root_reports_is_excluded(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        files={
            "reports/snapshot.py": "not Python!",
            "tts_erp_v2/reports/quotes.py": "url = 'https://v6.exchangerate-api.com/v6'\n",
        },
    )
    assert main([str(root)]) == 1
    assert "tts_erp_v2/reports/quotes.py:1" in capsys.readouterr().out


# ─── allowlist 格式与读取失败 ─────────────────────────────────────────


def test_allowlist_entry_without_reason_is_rejected(tmp_path: Path, capsys) -> None:
    root = _make_repo(
        tmp_path,
        allowlist="3  scripts/legacy_tool.py\n",
        files={"scripts/legacy_tool.py": ""},
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "缺少原因" in out


def test_allowlist_entry_with_bad_target_format_is_rejected(
    tmp_path: Path, capsys
) -> None:
    root = _make_repo(
        tmp_path,
        allowlist="2  tts_erp_v2/api/v2/creds.py  # 行号目标必须带行号\n",
    )
    assert main([str(root)]) == 1
    out = capsys.readouterr().out
    assert "目标必须是 文件:行号" in out


def test_missing_required_files_return_2(tmp_path: Path, capsys) -> None:
    root = _make_repo(tmp_path)
    (root / "scripts" / "repo_rules_allowlist.txt").unlink()
    assert main([str(root)]) == 2
    capsys.readouterr()
    (root / "scripts" / "repo_rules_allowlist.txt").write_text("", encoding="utf-8")
    # AGENTS.md 缺失同样返回 2。
    root2 = _make_repo(tmp_path / "second")
    (root2 / "AGENTS.md").unlink()
    assert main([str(root2)]) == 2


# ─── 真实仓库树 ───────────────────────────────────────────────────────


def test_real_repository_tree_passes_with_only_baseline_allowlist(
    capsys,
) -> None:
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "新增违规 0 条" in out
