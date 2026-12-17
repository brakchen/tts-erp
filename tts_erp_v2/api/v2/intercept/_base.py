"""拦截模块协议常量、日志配置与 router 定义。"""


from __future__ import annotations

import logging
import sys

from fastapi import APIRouter

# ─── Config ───────────────────────────────────────────────────────────

PROTOCOL_VERSION = 1


SUPPORTED_PROTOCOL_VERSIONS = {1}


# ─── Logger ──────────────────────────────────────────────────────────

log = logging.getLogger("tts_erp_v2.intercept")


log.setLevel(logging.INFO)


if not any(
    isinstance(h, logging.StreamHandler) and h.stream is sys.stdout
    for h in log.handlers
):
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_handler)


# ─── Router ──────────────────────────────────────────────────────────

router = APIRouter(prefix="/v2/intercept", tags=["intercept"])
