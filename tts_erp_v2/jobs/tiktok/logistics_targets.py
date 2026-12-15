"""Freeze membership once, revalidate only the current slice."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

SNAPSHOT = """
WITH candidate AS (
  SELECT o.shop_pk, o.id AS order_pk, o.status AS order_status,
         o.raw_record_id AS order_record, s.raw_record_id AS shipment_record,
         o.cancelled_at, o.delivered_at AS order_delivered,
         s.id AS shipment_id, s.updated_at AS priority_at, s.status AS ship_status,
         s.shipped_at, s.delivered_at, s.external_package_id
  FROM commerce.sales_orders o
  JOIN fulfillment.shipments s ON s.order_pk = o.id
  WHERE o.shop_pk = :shop_pk
    AND nullif(btrim(s.tracking_number), '') IS NOT NULL
    AND coalesce(s.status, '') NOT IN ('DELIVERED','RETURNED_TO_SELLER')
), marked AS (
  SELECT c.*,
    CASE WHEN c.order_status IN ('CANCELLED','CANCELED')
          AND c.cancelled_at IS NOT NULL AND c.order_delivered IS NULL
          AND c.ship_status = 'AWAITING_PICKUP'
          AND c.shipped_at IS NULL AND c.delivered_at IS NULL
          -- Order sync stores only the first package stub. Inspect two scalar
          -- predicates by linked PK only, never expand or load the archive.
          -- A refreshed order stub invalidates the previous tracking proof.
          AND (c.order_record IS NULL OR (
              c.shipment_record IS DISTINCT FROM c.order_record
              AND (SELECT CASE WHEN jsonb_typeof(r.payload->'packages')='array'
                        THEN jsonb_array_length(r.payload->'packages') <= 1
                        ELSE true END
                   FROM integration.raw_records r WHERE r.id=c.order_record)
              AND (SELECT r.payload @> '[{"action_code": 110101}]'::jsonb
                   FROM integration.raw_records r WHERE r.id=c.shipment_record)
          ))
          AND NOT EXISTS (
            SELECT 1 FROM fulfillment.shipments sibling
            WHERE sibling.order_pk=c.order_pk AND sibling.id<>c.shipment_id
          )
          AND EXISTS (
            SELECT 1 FROM fulfillment.tracking_events t
            WHERE t.shipment_id=c.shipment_id AND t.action_code=110101
              AND t.event_at IS NOT NULL
          )
          AND NOT EXISTS (
            SELECT 1 FROM fulfillment.tracking_events t
            WHERE t.shipment_id=c.shipment_id AND
              (t.action_code IS NULL OR t.action_code NOT IN (10101,20101,110101)
               OR t.event_at IS NULL OR t.event_at > (
                  SELECT max(z.event_at) FROM fulfillment.tracking_events z
                  WHERE z.shipment_id=c.shipment_id AND z.action_code=110101
               ))
          )
         THEN true ELSE false END AS skip_cancel
  FROM candidate c
), ranked AS (
  SELECT m.*, row_number() OVER (
    PARTITION BY m.shop_pk,m.order_pk ORDER BY m.priority_at NULLS FIRST,m.shipment_id
  ) AS rn, count(*) OVER (PARTITION BY m.shop_pk,m.order_pk) AS n_candidates
  FROM marked m
)
SELECT shop_pk,order_pk,shipment_id,priority_at,n_candidates,skip_cancel,
       coalesce(order_status IN ('CANCELLED','CANCELED'),false) AS is_cancelled
FROM ranked WHERE rn=1
ORDER BY priority_at NULLS FIRST,shipment_id,order_pk
"""
_BATCH = SNAPSHOT.replace("WHERE o.shop_pk = :shop_pk",
                          "WHERE o.shop_pk = :shop_pk AND o.id = ANY(:ids)")
_DETAILS = text("""
WITH active AS (""" + _BATCH + """)
SELECT o.id AS order_pk, o.order_id, s.id AS shipment_id, s.status,
       s.external_package_id, s.tracking_number, s.provider_id, s.provider_name,
       a.shipment_id AS active_id, a.skip_cancel
FROM commerce.sales_orders o
JOIN fulfillment.shipments s ON s.order_pk=o.id
LEFT JOIN active a ON a.order_pk=o.id
WHERE o.shop_pk=:shop_pk AND o.id=ANY(:ids) AND s.id=ANY(:shipments)
""")


def freeze(session: Session, shop_pk: int) -> list[dict]:
    return [dict(row) for row in session.execute(
        text(SNAPSHOT), {"shop_pk": shop_pk}
    ).mappings()]


def details(session: Session, shop_pk: int, keys: list[dict]) -> list[dict]:
    if not keys or "shipment_id" not in keys[0]:
        return keys
    rows = session.execute(_DETAILS, {
        "shop_pk": shop_pk, "ids": [k["order_pk"] for k in keys],
        "shipments": [k["shipment_id"] for k in keys],
    }).mappings()
    indexed = {(r["order_pk"], r["shipment_id"]): dict(r) for r in rows}
    result = []
    for key in keys:
        row = indexed.get((key["order_pk"], key["shipment_id"]))
        if not row or not row["order_id"] or not row["external_package_id"]:
            result.append({"invalid": True})
        elif row["status"] in ("DELIVERED", "RETURNED_TO_SELLER"):
            result.append({"reclassified": True} if row["active_id"] is None else {"invalid": True})
        elif not (row["tracking_number"] or "").strip():
            result.append({"invalid": True})
        elif row["skip_cancel"]:
            result.append({"reclassified": True})
        else:
            result.append(row)
    return result
