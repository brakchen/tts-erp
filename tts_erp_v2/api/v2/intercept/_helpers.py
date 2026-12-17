"""拦截配置 / 请求的纯辅助：序列化、JSONB 参数、URL 哈希与 seller id 提取、端点匹配与消息清洗。"""


from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

# ─── Helpers ─────────────────────────────────────────────────────────


def _serialize_datetime(obj: Any) -> Any:
    """序列化 datetime 对象为 ISO 格式字符串"""
    if isinstance(obj, datetime):
        return obj.isoformat()
    return obj


def _serialize_config(config: dict) -> dict:
    """序列化配置对象"""
    return {
        k: _serialize_datetime(v)
        for k, v in config.items()
    }


def _jsonb_parameter(value: Any) -> str | None:
    """Serialize JSONB values without dropping valid falsey values."""
    return None if value is None else json.dumps(value)


def _compute_url_hash(url: str) -> str:
    """计算 URL 的 SHA-256 哈希"""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


# TikTok OEC SDK (i18n_ecom_shop, aid=6556) 在所有 JSON API URL 的 query string 里
# 都带这两个 key 作为客户端身份。Manifest V3 下的扩展侧 webRequest API 默认拿不到
# Cookie / Authorization (见 §7.3)，所以即使 request_headers 只有 1~2 个 key，
# 也能从 URL 里把卖家 / 广告主 id 捡回来。优先 oec_seller_id（更稳定）。
_URL_SELLER_ID_KEYS = ("oec_seller_id", "seller_id")


def _extract_seller_id_from_url(url: str) -> str | None:
    """从 URL query string 里提取卖家 id。

    优先 ``oec_seller_id``，fallback 到 ``seller_id``；两者都取不到返回 None。
    只取第一个值（OEC SDK 总是单值），不入库为多值列表。
    """
    try:
        qs = parse_qs(urlparse(url).query, keep_blank_values=False)
    except (ValueError, TypeError):
        return None
    for key in _URL_SELLER_ID_KEYS:
        values = qs.get(key)
        if values:
            value = values[0].strip()
            if value:
                return value[:128]
    return None


def _match_endpoint_pattern(path: str, pattern: str) -> bool:
    """匹配 endpoint 模式（支持 * 通配符）"""
    if "*" not in pattern:
        return path == pattern

    # 将模式转换为正则表达式
    escaped = re.escape(pattern)
    regex_pattern = escaped.replace(r"\*", "[^/]*")
    regex_pattern = f"^{regex_pattern}(/.*)?$"

    return bool(re.match(regex_pattern, path))


def _endpoint_specificity(endpoint: str) -> int:
    """计算 endpoint 的具体程度（路径段数）"""
    return len([s for s in endpoint.split("/") if s])


def _sanitize_message(message: Any) -> str:
    """清理消息文本"""
    return " ".join(str(message).split())[:500]
