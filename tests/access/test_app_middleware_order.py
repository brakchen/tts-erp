"""tts_erp_v2/app.py 的中间件顺序必须与模块 docstring 写的一致。

docstring 里曾漏掉 DocsAuthMiddleware, 文档与实际注册栈漂移而无人发现。
本测试直接读 app.py 模块 docstring 的 ``resulting order`` 一行(最外层在前),
与 `app.user_middleware` 的实际顺序逐项比较: 以后再改注册顺序而不更新
docstring(或反过来)会立即失败。
"""

from __future__ import annotations

import re

RESULTING_ORDER = re.compile(r"resulting order\s*=\s*(.+)")


def test_user_middleware_order_matches_app_docstring() -> None:
    import tts_erp_v2.app as app_module

    match = RESULTING_ORDER.search(app_module.__doc__ or "")
    assert match is not None, (
        "tts_erp_v2/app.py 模块 docstring 缺少 'resulting order = ...' 一行"
    )
    documented = [part.strip() for part in match.group(1).split("→") if part.strip()]
    expected = [f"{name}Middleware" for name in documented]

    app = app_module.build_app()
    actual = [middleware.cls.__name__ for middleware in app.user_middleware]

    assert actual == expected, (
        "tts_erp_v2/app.py 模块 docstring 的中间件顺序与实际 user_middleware 不一致:\n"
        f"  docstring: {expected}\n"
        f"  actual   : {actual}\n"
        "请把 docstring 改成实际顺序(不要为此改中间件注册顺序)。"
    )
