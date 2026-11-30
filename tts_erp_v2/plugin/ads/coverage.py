"""plugin.ad_coverage_daily: 入库时固化覆盖判断字段，读路径不再解析 JSON。

字段语义必须与 SQL_COVERAGE_DAILY_RAW 一致（见 repository.py）：
- data: response_body ? 'body' 则 body.data，否则 data
- payload_has_logs_key: data ? 'logs'（键是否存在）
- payload_has_table: jsonb_typeof(data->'table') = 'array'
- payload_logs_is_array: jsonb_typeof(data->'logs') = 'array'
- expected_log_ids: logs 数组每项的 id；不是数组则为空

campaign_id 在 ad_raw_log 可空。本表唯一键把 NULL 写成空字符串 ''，
避免 PostgreSQL UNIQUE 把多个 NULL 当成互不冲突。读路径同样用 ''。

读路径切换：默认仍走 ad_raw_log（避免未回填就切读漏算覆盖）。
回填完成并把环境变量 TTS_ERP_AD_COVERAGE_READ_SOURCE=ad_coverage_daily
后，get_coverage_daily 的 RAW 路径只查本表，不再 LATERAL/解析 JSON。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

CAMPAIGN_OPT_LOG_ENDPOINT = "/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list"

AD_COVERAGE_READ_SOURCE_ENV = "TTS_ERP_AD_COVERAGE_READ_SOURCE"
AD_COVERAGE_READ_SOURCE_TABLE = "ad_coverage_daily"
AD_COVERAGE_READ_SOURCE_RAW = "ad_raw_log"

_SQL_COVERAGE_DAILY_TABLE_FROM = """
FROM plugin.ad_coverage_daily AS cov
WHERE cov.seller_id = :seller_id AND cov.advertiser_id = :advertiser_id
  AND cov.endpoint = :endpoint AND cov.kind = 'daily'
  AND cov.day BETWEEN :start_day AND :end_day
  AND (
    cov.endpoint <> '/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list'
    OR (NOT cov.payload_has_logs_key AND cov.payload_has_table)
    OR (
      cov.payload_logs_is_array
      AND NOT EXISTS (
        SELECT 1
        FROM unnest(cov.expected_log_ids) AS expected(log_id)
        WHERE NOT EXISTS (
          SELECT 1 FROM plugin.campaign_opt_logs AS stored
          WHERE stored.log_id = expected.log_id
            AND stored.seller_id = cov.seller_id
            AND stored.advertiser_id = cov.advertiser_id
        )
      )
    )
  )
"""

SQL_COVERAGE_DAILY_TABLE = (
    "SELECT campaign_id, array_agg(DISTINCT day ORDER BY day) AS days\n"
    + _SQL_COVERAGE_DAILY_TABLE_FROM
    + "GROUP BY campaign_id ORDER BY campaign_id LIMIT :page_size OFFSET :offset"
)

SQL_COVERAGE_DAILY_TABLE_COUNT = (
    "SELECT count(DISTINCT campaign_id) AS total\n" + _SQL_COVERAGE_DAILY_TABLE_FROM
)

# 同一业务键多条归档时，禁止把「现已能通过覆盖判断」的行降级成不能通过的快照。
# 判断与读路径相同，并使用当前事务里已写入的 campaign_opt_logs。
_SQL_COVERAGE_ROW_PASSES = """
(
  {alias}.endpoint <> '/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list'
  OR (NOT {alias}.payload_has_logs_key AND {alias}.payload_has_table)
  OR (
    {alias}.payload_logs_is_array
    AND NOT EXISTS (
      SELECT 1
      FROM unnest({alias}.expected_log_ids) AS expected(log_id)
      WHERE NOT EXISTS (
        SELECT 1 FROM plugin.campaign_opt_logs AS stored
        WHERE stored.log_id = expected.log_id
          AND stored.seller_id = {alias}.seller_id
          AND stored.advertiser_id = {alias}.advertiser_id
      )
    )
  )
)
"""

SQL_UPSERT_COVERAGE_DAILY = f"""
INSERT INTO plugin.ad_coverage_daily (
    seller_id, advertiser_id, endpoint, campaign_id, kind, day,
    payload_has_logs_key, payload_has_table, payload_logs_is_array,
    expected_log_ids
) VALUES (
    :seller_id, :advertiser_id, :endpoint, :campaign_id, :kind, :day,
    :payload_has_logs_key, :payload_has_table, :payload_logs_is_array,
    CAST(:expected_log_ids AS text[])
)
ON CONFLICT ON CONSTRAINT uq_ad_coverage_daily DO UPDATE SET
    payload_has_logs_key = EXCLUDED.payload_has_logs_key,
    payload_has_table = EXCLUDED.payload_has_table,
    payload_logs_is_array = EXCLUDED.payload_logs_is_array,
    expected_log_ids = EXCLUDED.expected_log_ids,
    updated_at = now()
WHERE NOT (
    {_SQL_COVERAGE_ROW_PASSES.format(alias="ad_coverage_daily")}
    AND NOT {_SQL_COVERAGE_ROW_PASSES.format(alias="EXCLUDED")}
)
"""

# 先取本批 raw id 游标（即使 upsert 因防降级全部跳过，也要推进 after_id）。
SQL_BACKFILL_BATCH_CURSOR = """
SELECT COALESCE(max(id), 0) AS max_id, count(*)::int AS n
FROM (
    SELECT id
    FROM plugin.ad_raw_log
    WHERE id > :after_id
      AND day IS NOT NULL
      AND kind IS NOT NULL
    ORDER BY id
    LIMIT :batch_size
) AS batch
"""

# 回填：解析规则与 SQL_COVERAGE_DAILY_RAW 的 LATERAL 完全相同。
# 同一业务键在本批若有多条归档，优先保留已能通过覆盖判断的快照，其次 id 更大的。
SQL_BACKFILL_COVERAGE_RANGE = f"""
WITH batch AS (
    SELECT
        raw.id,
        raw.seller_id,
        raw.advertiser_id,
        raw.endpoint,
        COALESCE(raw.campaign_id, '') AS campaign_id,
        raw.kind,
        raw.day,
        CASE WHEN raw.response_body ? 'body'
             THEN raw.response_body #> '{{body,data}}'
             ELSE raw.response_body->'data' END AS data
    FROM plugin.ad_raw_log AS raw
    WHERE raw.id > :after_id
      AND raw.id <= :max_id
      AND raw.day IS NOT NULL
      AND raw.kind IS NOT NULL
),
parsed AS (
    SELECT
        batch.id,
        batch.seller_id,
        batch.advertiser_id,
        batch.endpoint,
        batch.campaign_id,
        batch.kind,
        batch.day,
        COALESCE(batch.data ? 'logs', false) AS payload_has_logs_key,
        COALESCE(jsonb_typeof(batch.data->'table') = 'array', false) AS payload_has_table,
        COALESCE(jsonb_typeof(batch.data->'logs') = 'array', false) AS payload_logs_is_array,
        CASE WHEN jsonb_typeof(batch.data->'logs') = 'array'
             THEN ARRAY(
                 SELECT elem->>'id'
                 FROM jsonb_array_elements(batch.data->'logs') AS elem
             )
             ELSE ARRAY[]::text[]
        END AS expected_log_ids
    FROM batch
),
ranked AS (
    SELECT
        parsed.*,
        (
          parsed.endpoint <> '/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list'
          OR (NOT parsed.payload_has_logs_key AND parsed.payload_has_table)
          OR (
            parsed.payload_logs_is_array
            AND NOT EXISTS (
              SELECT 1
              FROM unnest(parsed.expected_log_ids) AS expected(log_id)
              WHERE NOT EXISTS (
                SELECT 1 FROM plugin.campaign_opt_logs AS stored
                WHERE stored.log_id = expected.log_id
                  AND stored.seller_id = parsed.seller_id
                  AND stored.advertiser_id = parsed.advertiser_id
              )
            )
          )
        ) AS passes,
        ROW_NUMBER() OVER (
            PARTITION BY
                parsed.seller_id, parsed.advertiser_id, parsed.endpoint,
                parsed.campaign_id, parsed.kind, parsed.day
            ORDER BY
                (
                  parsed.endpoint <> '/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list'
                  OR (NOT parsed.payload_has_logs_key AND parsed.payload_has_table)
                  OR (
                    parsed.payload_logs_is_array
                    AND NOT EXISTS (
                      SELECT 1
                      FROM unnest(parsed.expected_log_ids) AS expected(log_id)
                      WHERE NOT EXISTS (
                        SELECT 1 FROM plugin.campaign_opt_logs AS stored
                        WHERE stored.log_id = expected.log_id
                          AND stored.seller_id = parsed.seller_id
                          AND stored.advertiser_id = parsed.advertiser_id
                      )
                    )
                  )
                ) DESC,
                parsed.id DESC
        ) AS rn
    FROM parsed
)
INSERT INTO plugin.ad_coverage_daily (
    seller_id, advertiser_id, endpoint, campaign_id, kind, day,
    payload_has_logs_key, payload_has_table, payload_logs_is_array,
    expected_log_ids
)
SELECT
    ranked.seller_id,
    ranked.advertiser_id,
    ranked.endpoint,
    ranked.campaign_id,
    ranked.kind,
    ranked.day,
    ranked.payload_has_logs_key,
    ranked.payload_has_table,
    ranked.payload_logs_is_array,
    ranked.expected_log_ids
FROM ranked
WHERE ranked.rn = 1
ON CONFLICT ON CONSTRAINT uq_ad_coverage_daily DO UPDATE SET
    payload_has_logs_key = EXCLUDED.payload_has_logs_key,
    payload_has_table = EXCLUDED.payload_has_table,
    payload_logs_is_array = EXCLUDED.payload_logs_is_array,
    expected_log_ids = EXCLUDED.expected_log_ids,
    updated_at = now()
WHERE NOT (
    {_SQL_COVERAGE_ROW_PASSES.format(alias="ad_coverage_daily")}
    AND NOT {_SQL_COVERAGE_ROW_PASSES.format(alias="EXCLUDED")}
)
"""



@dataclass(frozen=True)
class CoveragePayload:
    has_logs_key: bool
    has_table: bool
    logs_is_array: bool
    expected_log_ids: list[str | None]


def coverage_read_uses_table() -> bool:
    """回填完成前默认 false；仅当显式切换读源后走瘦表。"""
    value = os.environ.get(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_RAW)
    return str(value).strip() == AD_COVERAGE_READ_SOURCE_TABLE


def normalize_coverage_campaign_id(campaign_id: str | None) -> str:
    return "" if campaign_id is None else str(campaign_id)


def extract_coverage_payload(response_body: Any) -> CoveragePayload:
    """Python 等价于 SQL_COVERAGE_DAILY_RAW 里的 data / logs / table 解析。"""
    body_obj = response_body if isinstance(response_body, dict) else None
    if body_obj is not None and "body" in body_obj:
        inner = body_obj.get("body")
        data = inner.get("data") if isinstance(inner, dict) else None
    elif body_obj is not None:
        data = body_obj.get("data")
    else:
        data = None

    data_obj = data if isinstance(data, dict) else None
    has_logs_key = bool(data_obj is not None and "logs" in data_obj)
    has_table = bool(data_obj is not None and isinstance(data_obj.get("table"), list))
    logs_val = data_obj.get("logs") if data_obj is not None else None
    logs_is_array = isinstance(logs_val, list)
    expected: list[str | None] = []
    if logs_is_array:
        for entry in logs_val:
            if isinstance(entry, dict) and "id" in entry and entry["id"] is not None:
                # jsonb ->>'id' 把非空标量写成文本
                expected.append(str(entry["id"]))
            else:
                expected.append(None)
    return CoveragePayload(
        has_logs_key=has_logs_key,
        has_table=has_table,
        logs_is_array=logs_is_array,
        expected_log_ids=expected,
    )


def upsert_ad_coverage_from_archive(
    sess: Session,
    *,
    seller_id: str,
    advertiser_id: str,
    endpoint: str,
    campaign_id: str | None,
    kind: str,
    day: date,
    response_body: Any,
) -> None:
    """在同一事务里解析一次 response_body 并 upsert 瘦表。不自行 commit。"""
    payload = extract_coverage_payload(response_body)
    # text[] 字面量：NULL 元素写成 NULL，文本做单引号转义。
    ids_sql = _text_array_literal(payload.expected_log_ids)
    sess.execute(
        text(SQL_UPSERT_COVERAGE_DAILY),
        {
            "seller_id": seller_id,
            "advertiser_id": advertiser_id,
            "endpoint": endpoint,
            "campaign_id": normalize_coverage_campaign_id(campaign_id),
            "kind": kind,
            "day": day,
            "payload_has_logs_key": payload.has_logs_key,
            "payload_has_table": payload.has_table,
            "payload_logs_is_array": payload.logs_is_array,
            "expected_log_ids": ids_sql,
        },
    )


def _text_array_literal(values: list[str | None]) -> str:
    """编码为 PostgreSQL text[] 字面量，保留 NULL 元素。"""
    parts: list[str] = []
    for item in values:
        if item is None:
            parts.append("NULL")
        else:
            escaped = item.replace("\\", "\\\\").replace('"', '\\"')
            parts.append(f'"{escaped}"')
    return "{" + ",".join(parts) + "}"


def backfill_ad_coverage_daily_batch(
    sess: Session,
    *,
    after_id: int,
    batch_size: int,
) -> tuple[int, int]:
    """回填一批 ad_raw_log。返回 (本批最大 raw id, 本批触及的源行数)。

    若本批没有源行，返回 (after_id, 0)。不自行 commit。
    触及行数是本批 raw 条数（用于进度），不是瘦表变更条数：防降级跳过时游标仍前进。
    """
    cursor = sess.execute(
        text(SQL_BACKFILL_BATCH_CURSOR),
        {"after_id": after_id, "batch_size": batch_size},
    ).one()
    max_id = int(cursor[0] or 0)
    n = int(cursor[1] or 0)
    if n == 0 or max_id <= after_id:
        return after_id, 0
    sess.execute(
        text(SQL_BACKFILL_COVERAGE_RANGE),
        {"after_id": after_id, "max_id": max_id},
    )
    return max_id, n
