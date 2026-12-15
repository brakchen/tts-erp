"""SPU 售后原因命中告警：配置、候选查询与发送决策。

配置经运行配置键 ``after_sales.reason_alert.v1`` 发布（"运行配置"页维护）：
启用开关、命中原因码清单、命中阈值、每日上限。飞书 webhook 渠道不在本键
维护——按固定通知类型 ``NOTIFY_TYPE`` 从共享渠道键
``notification.feishu.v1`` 读取（见 ``notify.feishu_channels``）。

命中语义（与发送台账 ``after_sales.reason_alert_sends`` 配合）：

- 候选 = 原因码命中（不区分大小写精确匹配）+ 未人工标记已处理 + 未在同
  层级的任何 ``sent`` 台账中出现过；可归因 SPU（case line 的订单行带
  ``spu_pk``）的案例按 (店铺, SPU, 原因) 分组，无法归因 SPU 的案例按
  (店铺, 原因) 归入店铺级组（台账 ``spu_pk`` 为 NULL）；
- 同组候选数 ≥ ``hitThreshold`` → 发一条，
  并把该组全部候选案例关联赛结（每攒满一批发一条，发完重新计数）；
- ``maxSendsPerDay`` 按 (spu, 原因) 或 (店铺, 原因) 计，日界 UTC+7（与报表口径一致）。

SQL 遵循 ``reporting/after_sales.py`` 的固定语句约定：原因码清单用
``= ANY(:reason_codes)`` 绑定数组，无动态拼接。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.runtime_config.repository import published_revision

ALERT_CONFIG_KEY = "after_sales.reason_alert.v1"

# 本告警在共享飞书渠道键（notification.feishu.v1）中的通知类型。
NOTIFY_TYPE = "afterSalesReasonAlert"

# 每日上限的日界：UTC+7 固定偏移（bridge nook 越南时间，与仓库报表口径一致；
# 固定偏移避免依赖系统 tzdata）。
ALERT_DAY_TIMEZONE = timezone(timedelta(hours=7))

_FIELDS = {
    "enabled",
    "reasonCodes",
    "hitThreshold",
    "maxSendsPerDay",
}


@dataclass(frozen=True, slots=True)
class ReasonAlertConfig:
    enabled: bool
    reason_codes: frozenset[str]  # lowercased
    hit_threshold: int
    max_sends_per_day: int
    version: int | None = None


def validate_alert_config(
    payload: Any, *, version: int | None = None
) -> ReasonAlertConfig:
    """Validate one published payload into a typed config."""
    if not isinstance(payload, dict):
        raise TypeError("alert payload must be an object")
    unknown = set(payload) - _FIELDS
    if unknown:
        raise ValueError(f"alert payload has unexpected fields: {sorted(unknown)}")
    enabled = payload.get("enabled")
    if type(enabled) is not bool:
        raise ValueError("enabled must be boolean")
    reason_codes_raw = payload.get("reasonCodes")
    if (
        not isinstance(reason_codes_raw, list)
        or not 1 <= len(reason_codes_raw) <= 50
        or any(
            not isinstance(code, str) or not code.strip() or len(code) > 128
            for code in reason_codes_raw
        )
    ):
        raise ValueError("reasonCodes must be 1-50 non-empty strings")
    reason_codes = frozenset(code.strip().lower() for code in reason_codes_raw)
    hit_threshold = payload.get("hitThreshold")
    max_sends_per_day = payload.get("maxSendsPerDay")
    if (
        not isinstance(hit_threshold, int)
        or isinstance(hit_threshold, bool)
        or not 1 <= hit_threshold <= 1000
    ):
        raise ValueError("hitThreshold must be an integer in [1, 1000]")
    if (
        not isinstance(max_sends_per_day, int)
        or isinstance(max_sends_per_day, bool)
        or not 1 <= max_sends_per_day <= 100
    ):
        raise ValueError("maxSendsPerDay must be an integer in [1, 100]")
    return ReasonAlertConfig(
        enabled,
        reason_codes,
        hit_threshold,
        max_sends_per_day,
        version,
    )


def load_alert_config(session: Session) -> ReasonAlertConfig | None:
    """Load the published config; ``None`` when absent/retired/unpublished."""
    item = session.get(RuntimeConfigItem, ALERT_CONFIG_KEY)
    if item is None or item.retired_at is not None or item.published_version is None:
        return None
    revision = published_revision(session, item)
    if revision is None:
        return None
    return validate_alert_config(revision.payload, version=revision.version)


@dataclass(frozen=True, slots=True)
class AlertCaseFact:
    case_pk: int
    external_case_id: str
    order_id: str
    reason_text: str | None
    refund_amount: Decimal | None
    currency: str | None
    created_at_source: datetime | None


@dataclass(frozen=True, slots=True)
class AlertCandidateGroup:
    """All unhandled, un-notified hits of one (shop, SPU, reason).

    ``spu_pk`` 为 None 表示店铺级组：案例没有任何可归因 SPU 的订单行。
    """

    shop_pk: int
    shop_name: str | None
    spu_pk: int | None
    spu_id: str | None
    reason_code: str
    cases: list[AlertCaseFact] = field(default_factory=list)

    @property
    def hit_count(self) -> int:
        return len(self.cases)


# 同一案例可能有多行、且多行可归因不同 SPU：子查询先按 (case, spu) 去重，
# 外层再取案例事实。LEFT JOIN 让没有任何 SPU 归因行的案例以 spu_pk NULL
# 落入店铺级组。NOT EXISTS 只排除该 (spu, 原因) 或同 (店铺, 原因) 店铺级
# 已 sent 的案例（NULL 安全比较）。
_SQL_HITS = text(
    """
    SELECT c.shop_pk,
           COALESCE(NULLIF(shop.shop_alias, ''), shop.account_name) AS shop_name,
           line_spus.spu_pk,
           spu.spu_id,
           lower(c.reason_code) AS reason_code,
           c.id AS case_pk,
           c.external_case_id,
           o.order_id,
           c.reason_text,
           c.refund_amount,
           c.currency,
           c.created_at_source
    FROM after_sales.cases c
    LEFT JOIN (
        SELECT DISTINCT cl.case_id, sol.spu_pk
        FROM after_sales.case_lines cl
        JOIN commerce.sales_order_lines sol ON sol.id = cl.sales_order_line_id
        WHERE sol.spu_pk IS NOT NULL
    ) line_spus ON line_spus.case_id = c.id
    LEFT JOIN commerce.products_spu spu ON spu.id = line_spus.spu_pk
    JOIN commerce.sales_orders o ON o.id = c.order_pk
    JOIN commerce.shops shop ON shop.id = c.shop_pk
    WHERE c.handled_at IS NULL
      AND lower(c.reason_code) = ANY(:reason_codes)
      AND NOT EXISTS (
          SELECT 1
          FROM after_sales.reason_alert_send_cases sc
          JOIN after_sales.reason_alert_sends snd ON snd.id = sc.send_id
          WHERE sc.case_id = c.id
            AND snd.spu_pk IS NOT DISTINCT FROM line_spus.spu_pk
            AND lower(snd.reason_code) = lower(c.reason_code)
            AND snd.status = 'sent'
      )
    ORDER BY c.shop_pk, line_spus.spu_pk NULLS LAST, reason_code,
             c.created_at_source NULLS LAST, c.id
    """
)

# 店铺级组 spu_pk 为 NULL，必须同时按店铺过滤，否则跨店共用同一个日限桶。
_SQL_SENDS_TODAY = text(
    """
    SELECT count(*)
    FROM after_sales.reason_alert_sends
    WHERE shop_pk = :shop_pk
      AND spu_pk IS NOT DISTINCT FROM :spu_pk
      AND lower(reason_code) = :reason_code
      AND status = 'sent'
      AND sent_at >= :day_start
      AND sent_at < :day_end
    """
)


def find_alert_candidates(
    session: Session, config: ReasonAlertConfig
) -> list[AlertCandidateGroup]:
    """Group unhandled, un-notified hits by (shop, SPU, reason)."""
    groups: dict[tuple[int, int, str], AlertCandidateGroup] = {}
    rows = session.execute(
        _SQL_HITS, {"reason_codes": sorted(config.reason_codes)}
    ).mappings()
    for row in rows:
        key = (row["shop_pk"], row["spu_pk"], row["reason_code"])
        group = groups.get(key)
        if group is None:
            group = AlertCandidateGroup(
                shop_pk=row["shop_pk"],
                shop_name=row["shop_name"],
                spu_pk=row["spu_pk"],
                spu_id=row["spu_id"],
                reason_code=row["reason_code"],
            )
            groups[key] = group
        group.cases.append(
            AlertCaseFact(
                case_pk=row["case_pk"],
                external_case_id=row["external_case_id"],
                order_id=row["order_id"],
                reason_text=row["reason_text"],
                refund_amount=row["refund_amount"],
                currency=row["currency"],
                created_at_source=row["created_at_source"],
            )
        )
    return [group for group in groups.values() if group.hit_count > 0]


def alert_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    """UTC+7 calendar-day bounds (aware UTC) containing ``now``."""
    local = now.astimezone(ALERT_DAY_TIMEZONE)
    day_start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = day_start_local.astimezone(UTC)
    return day_start, day_start + timedelta(days=1)


def sends_today(
    session: Session,
    *,
    shop_pk: int,
    spu_pk: int | None,
    reason_code: str,
    now: datetime,
) -> int:
    day_start, day_end = alert_day_bounds(now)
    return int(
        session.execute(
            _SQL_SENDS_TODAY,
            {
                "shop_pk": shop_pk,
                "spu_pk": spu_pk,
                "reason_code": reason_code.lower(),
                "day_start": day_start,
                "day_end": day_end,
            },
        ).scalar_one()
    )


def decide_alert_groups(
    session: Session,
    config: ReasonAlertConfig,
    candidates: list[AlertCandidateGroup],
    *,
    now: datetime,
) -> list[AlertCandidateGroup]:
    """Filter candidates to groups that should send one notification now."""
    due: list[AlertCandidateGroup] = []
    for group in candidates:
        if group.hit_count < config.hit_threshold:
            continue
        sent = sends_today(
            session,
            shop_pk=group.shop_pk,
            spu_pk=group.spu_pk,
            reason_code=group.reason_code,
            now=now,
        )
        if sent >= config.max_sends_per_day:
            continue
        due.append(group)
    return due


def _money(amount: Decimal | None, currency: str | None) -> str:
    if amount is None:
        return "—"
    return f"{amount:,.2f} {currency or ''}".strip()


def build_alert_message(
    group: AlertCandidateGroup,
    config: ReasonAlertConfig,
    reason_labels: Mapping[str, str] | None = None,
) -> str:
    """Plain-text Feishu custom-bot message for one alert group.

    ``reason_labels`` 是售后原因中文转译（``after_sales_reason_labels``），
    键必须是小写 reason_code（告警匹配与 ``group.reason_code`` 均已小写化）：
    命中时原因行展示中文标签，未命中回退 reason_text 英文原文。
    """
    shop = group.shop_name or f"shop_pk={group.shop_pk}"
    if group.spu_pk is None:
        scope = "范围：店铺级（以下售后未能归因到具体 SPU）"
    else:
        # 只展示 SPU id：title 过长（多语言全文描述）会淹没告警正文。
        scope = f"SPU：{group.spu_id}"
    reason_display = (
        (reason_labels or {}).get(group.reason_code)
        or group.cases[0].reason_text
        or group.reason_code
    )
    lines = [
        f"售后原因预警｜{shop}",
        scope,
        f"原因：{reason_display}（{group.reason_code}）",
        f"累计命中：{group.hit_count} 次（阈值 {config.hit_threshold}）",
        "最近案例：",
    ]
    for fact in group.cases[-5:]:
        when = (
            fact.created_at_source.astimezone(ALERT_DAY_TIMEZONE).strftime(
                "%m-%d %H:%M"
            )
            if fact.created_at_source
            else "—"
        )
        lines.append(
            f"- {fact.external_case_id} 订单 {fact.order_id} "
            f"退款 {_money(fact.refund_amount, fact.currency)} {when}"
        )
    lines.append("请前往 ERP「售后管理」页处理并标记已处理；已处理案例不再提醒。")
    return "\n".join(lines)


V2_KEY = "after_sales.reason_alert.v2"


def load_v2(session):
    item = session.get(RuntimeConfigItem, V2_KEY)
    if not item or item.retired_at or not item.published_version:
        return None
    rev = published_revision(session, item)
    if not rev or rev.payload.get("enabled") is not True:
        return None
    return dict(rev.payload, version=rev.version)
