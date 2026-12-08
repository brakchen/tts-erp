"""预聚合作业 journal 脱敏（``bi_preagg._sanitize``）：纯函数契约测试。

journal 会把异常消息与 traceback 写进事件里，凭据不能留在里面。这些用例
不连数据库。

覆盖：
* 连接串（任何 scheme://... 形式）整体替换；
* SQLAlchemy 的 ``[parameters: ...]`` 整体替换；
* password / secret / token / api_key / authorization 键值对——引号成对的值、
  带空格的值（``Authorization: Bearer <token>``）与 JSON 形状的键值对。
"""

from __future__ import annotations

import pytest

from tts_erp_v2.analytics.bi_preagg import _sanitize

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]


def test_connection_strings_are_removed() -> None:
    """任何 scheme://... 形式的连接串整体替换。"""

    assert (
        _sanitize("connect postgresql://erp:secret@db/prod failed")
        == "connect <redacted-url> failed"
    )


def test_sqlalchemy_parameters_are_removed() -> None:
    """SQLAlchemy 的参数回显整体丢弃。"""

    assert (
        _sanitize("query [parameters: {'password': 'x'}] failed")
        == "query [parameters redacted] failed"
    )


def test_plain_credential_pairs_are_removed() -> None:
    """password / secret / token / api_key 的裸值键值对。"""

    assert _sanitize("password=hunter2") == "password=<redacted>"
    assert _sanitize("secret: hunter2") == "secret=<redacted>"
    assert _sanitize("token=hunter2") == "token=<redacted>"
    assert _sanitize("api_key=hunter2") == "api_key=<redacted>"
    assert _sanitize("apikey=hunter2") == "apikey=<redacted>"


def test_bearer_authorization_is_removed_whole() -> None:
    """``Authorization: Bearer <token>``：值带空格，token 不能留在 journal 里。"""

    sanitized = _sanitize("Authorization: Bearer abc.def.ghi")
    assert "abc.def.ghi" not in sanitized
    assert sanitized == "Authorization=<redacted>"


def test_quoted_values_with_spaces_are_removed_whole() -> None:
    """引号成对的值整段吃掉，值里的空格不能让尾部漏出去。"""

    assert _sanitize("password='p@ss w0rd'") == "password=<redacted>"
    assert _sanitize('password="p@ss w0rd"') == "password=<redacted>"
    assert "w0rd" not in _sanitize("password='p@ss w0rd'")


def test_json_shaped_credentials_are_removed() -> None:
    """JSON 形状的键值对（键后带引号）同样要脱敏。"""

    sanitized = _sanitize('{"password": "hunter2", "user": "bob"}')
    assert "hunter2" not in sanitized
    assert sanitized == '{"password=<redacted>, "user": "bob"}'


def test_unrelated_text_is_kept() -> None:
    """没有键值对形态的普通文本不动它。"""

    assert _sanitize("no credentials here") == "no credentials here"
