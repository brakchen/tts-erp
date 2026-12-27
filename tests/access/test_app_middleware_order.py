"""入口先记录请求，再鉴权，最后按已鉴权的身份限流。"""

from __future__ import annotations

import re

RESULTING_ORDER = re.compile(r"resulting order\s*=\s*(.+)")


def test_request_middleware_order() -> None:
    from fastapi.middleware.cors import CORSMiddleware

    from tts_erp_v2.app import DocsAuthMiddleware, build_app
    from tts_erp_v2.middleware.access_log import AccessLogMiddleware
    from tts_erp_v2.middleware.auth import AuthMiddleware
    from tts_erp_v2.middleware.rate_limit import RateLimitMiddleware

    assert [layer.cls for layer in build_app().user_middleware] == [
        AccessLogMiddleware,
        CORSMiddleware,
        DocsAuthMiddleware,
        AuthMiddleware,
        RateLimitMiddleware,
    ]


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
