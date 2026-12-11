"""SPU 售后原因命中告警：配置、候选查询与发送决策。

配置经运行配置键 ``after_sales.reason_alert.v1`` 发布（"运行配置"页维护）：
webhook 以 ``secret://`` 引用、命中原因码清单、命中阈值、每日上限。

命中语义（与发送台账 ``after_sales.reason_alert_sends`` 配合）：

- 候选 = 原因码命中（不区分大小写精确匹配）+ 可归因 SPU（case line 的
  订单行带 ``spu_pk``）+ 未人工标记已处理 + 未在该 (spu, 原因) 的任何
  ``sent`` 台账中出现过；
- 某 (shop_pk, spu_pk, reason_code) 候选数 ≥ ``hitThreshold`` → 发一条，
  并把该组全部候选案例关联赛结（每攒满一批发一条，发完重新计数）；
- ``maxSendsPerDay`` 按 (spu, 原因) 计，日界 UTC+7（与报表口径一致）。

SQL 遵循 ``reporting/after_sales.py`` 的固定语句约定：原因码清单用
``= ANY(:reason_codes)`` 绑定数组，无动态拼接。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.runtime_config.repository import published_revision
from tts_erp_v2.runtime_config.validation import is_secret_reference

ALERT_CONFIG_KEY = "after_sales.reason_alert.v1"

# 每日上限的日界：UTC+7 固定偏移（bridge nook 越南时间，与仓库报表口径一致；
# 固定偏移避免依赖系统 tzdata）。
ALERT_DAY_TIMEZONE = timezone(timedelta(hours=7))

_FIELDS = {
    "enabled",
    "webhookUrlRef",
    "signingSecretRef",
    "reasonCodes",
    "hitThreshold",
    "maxSendsPerDay",
}


@dataclass(frozen=True, slots=True)
class ReasonAlertConfig:
    enabled: bool
    webhook_url_ref: str | None
    signing_secret_ref: str | None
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
    webhook_url_ref = payload.get("webhookUrlRef")
    signing_secret_ref = payload.get("signingSecretRef")
    for name, ref in (
        ("webhookUrlRef", webhook_url_ref),
        ("signingSecretRef", signing_secret_ref),
    ):
        if ref is not None and not is_secret_reference(ref):
            raise ValueError(f"{name} must be a secret:// reference")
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
        webhook_url_ref,
        signing_secret_ref,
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
    """All unhandled, un-notified hits of one (shop, SPU, reason)."""

    shop_pk: int
    shop_name: str | None
    spu_pk: int
    spu_id: str
    spu_title: str | None
    reason_code: str
    cases: list[AlertCaseFact] = field(default_factory=list)

    @property
    def hit_count(self) -> int:
        return len(self.cases)


# 同一案例可能有多行、且多行可归因不同 SPU：子查询先按 (case, spu) 去重，
# 外层再取案例事实。NOT EXISTS 只排除该 (spu, 原因) 已 sent 的案例。
_SQL_HITS = text(
    """
    SELECT c.shop_pk,
           shop.account_name AS shop_name,
           spu.id AS spu_pk,
           spu.spu_id,
           spu.title AS spu_title,
           lower(c.reason_code) AS reason_code,
           c.id AS case_pk,
           c.external_case_id,
           o.order_id,
           c.reason_text,
           c.refund_amount,
           c.currency,
           c.created_at_source
    FROM after_sales.cases c
    JOIN (
        SELECT DISTINCT cl.case_id, sol.spu_pk
        FROM after_sales.case_lines cl
        JOIN commerce.sales_order_lines sol ON sol.id = cl.sales_order_line_id
        WHERE sol.spu_pk IS NOT NULL
    ) line_spus ON line_spus.case_id = c.id
    JOIN commerce.products_spu spu ON spu.id = line_spus.spu_pk
    JOIN commerce.sales_orders o ON o.id = c.order_pk
    JOIN commerce.shops shop ON shop.id = c.shop_pk
    WHERE c.handled_at IS NULL
      AND lower(c.reason_code) = ANY(:reason_codes)
      AND NOT EXISTS (
          SELECT 1
          FROM after_sales.reason_alert_send_cases sc
          JOIN after_sales.reason_alert_sends snd ON snd.id = sc.send_id
          WHERE sc.case_id = c.id
            AND snd.spu_pk = line_spus.spu_pk
            AND lower(snd.reason_code) = lower(c.reason_code)
            AND snd.status = 'sent'
      )
    ORDER BY c.shop_pk, spu_pk, reason_code, c.created_at_source NULLS LAST, c.id
    """
)

_SQL_SENDS_TODAY = text(
    """
    SELECT count(*)
    FROM after_sales.reason_alert_sends
    WHERE spu_pk = :spu_pk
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
                spu_title=row["spu_title"],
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
    spu_pk: int,
    reason_code: str,
    now: datetime,
) -> int:
    day_start, day_end = alert_day_bounds(now)
    return int(
        session.execute(
            _SQL_SENDS_TODAY,
            {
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
            session, spu_pk=group.spu_pk, reason_code=group.reason_code, now=now
        )
        if sent >= config.max_sends_per_day:
            continue
        due.append(group)
    return due


def _money(amount: Decimal | None, currency: str | None) -> str:
    if amount is None:
        return "—"
    return f"{amount:,.2f} {currency or ''}".strip()


def build_alert_message(group: AlertCandidateGroup, config: ReasonAlertConfig) -> str:
    """Plain-text Feishu custom-bot message for one alert group."""
    shop = group.shop_name or f"shop_pk={group.shop_pk}"
    lines = [
        f"售后原因预警｜{shop}",
        f"SPU：{group.spu_id} {group.spu_title or ''}".rstrip(),
        f"原因：{group.cases[0].reason_text or group.reason_code}（{group.reason_code}）",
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
