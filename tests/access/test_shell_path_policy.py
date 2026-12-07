"""P0 护栏：静态壳路径的 policy 回归入口（P2/P3 才启用）。

方案 §3.2 选定 /tts/app/<pageId> 作为 SPA 路由前缀；壳由 nginx 直接托管，
不进 FastAPI。因此 policy 侧最终必须把 /app/* 与 / 视为「无 tier、无页面语义」。

本阶段**不改行为**：xfail(strict=True) 用例在今天必然失败，P2/P3 落地后
一旦开始通过就会让 CI 变红，提醒把 xfail 去掉并启用真实断言。
P0 现状快照用例（test_p0_snapshot_*）记录今天的行为，P2 改 policy 时必须一起更新。
"""

from __future__ import annotations

import pytest

from tts_erp_v2.access import DeploymentPathInput, Role, canonicalize_path
from tts_erp_v2.access._policy import required_role
from tts_erp_v2.accounts.route_pages import classify

pytestmark = [pytest.mark.layer_unit]


def test_shell_paths_reach_the_policy_layer_without_the_tts_prefix() -> None:
    """policy 看到的是 root_path 相对路径：/tts/app/dashboard -> /app/dashboard。"""

    canonical = canonicalize_path(
        DeploymentPathInput(path="/tts/app/dashboard", raw_path=None, root_path="/tts")
    )
    assert canonical.route_path == "/app/dashboard"
    root = canonicalize_path(
        DeploymentPathInput(path="/tts", raw_path=None, root_path="/tts")
    )
    assert root.route_path == "/"


@pytest.mark.xfail(
    reason="P2 静态壳上线后启用：/app/* 由 nginx 托管，policy 必须 exempt",
    strict=True,
)
def test_app_shell_paths_are_exempt_from_the_tier_matrix() -> None:
    assert required_role("GET", "/app/dashboard") is None


@pytest.mark.xfail(
    reason="P2 静态壳上线后启用：/ 由 nginx 托管，policy 必须 exempt",
    strict=True,
)
def test_root_shell_path_is_exempt_from_the_tier_matrix() -> None:
    assert required_role("GET", "/") is None


@pytest.mark.xfail(
    reason="P2 静态壳上线后启用：route_pages 需要为壳路径登记显式豁免",
    strict=True,
)
def test_shell_paths_have_an_explicit_exemption_rule() -> None:
    assert classify("GET", "/app/dashboard", {}) is not None


def test_p0_snapshot_shell_paths_currently_fall_through_to_default_readwrite() -> None:
    """P0 现状快照：壳路径今天落到「未知路径默认 READWRITE」。"""

    assert required_role("GET", "/app/dashboard") is Role.READWRITE
    assert required_role("GET", "/") is Role.READWRITE
    assert classify("GET", "/app/dashboard", {}) is None
