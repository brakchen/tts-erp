"""Read models for the finance center. SQL fragments are server constants."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import text

from .queries import Scope, build

VN = timezone(timedelta(hours=7))
STATUS = "CASE WHEN {s} IN ('PAID','FAILED','PROCESSING','UNKNOWN') THEN {s} WHEN {s} IS NULL THEN 'UNKNOWN' ELSE 'OTHER' END"
BASIS = {
    "overview": "MIXED",
    "payouts": "PAID_AT",
    "statements": "STATEMENT_TIME",
    "orders": "ORDER_TIME",
    "components": "STATEMENT_TIME",
    "transactions": "STATEMENT_TIME",
}
SORT = {
    "paidAt": "paid_at",
    "statementTime": "statement_time",
    "orderTime": "order_time",
    "net": "net",
    "settlementAmount": "settlement_amount",
    "delta": "delta",
    "absDelta": "abs(delta)",
    "paidNet": "paid_net",
    "processingNet": "processing_net",
    "selectedAmount": "selected_amount",
    "sourceOrder": "source_order",
    "paid": "paid",
    "processing": "processing",
    "nonzeroCount": "nonzero_count",
}
KEYS = {
    "payouts": "payout_id",
    "statements": "statement_id",
    "orders": "order_id,currency",
    "transactions": "statement_id,transaction_id",
}
DEFAULT = {
    "payouts": "paidAt",
    "statements": "statementTime",
    "orders": "orderTime",
    "transactions": "statementTime",
    "components": "sourceOrder",
}
INCOMPARABLE = "('NO_BILLS','CURRENCY_MISMATCH','MISSING_AMOUNT')"
ISSUES = "('NO_DETAILS','COUNT_MISMATCH','MISSING_AMOUNT','AMOUNT_MISMATCH')"


def camel(key: str) -> str:
    first, *rest = key.split("_")
    return first + "".join(x.title() for x in rest)


def wire(value):
    if isinstance(value, Decimal):
        return format(value, ".4f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def records(scope: Scope, resource: str) -> tuple[str, dict]:
    def source(name):
        return build(name, scope)[0]

    params = build("payouts", scope)[1]
    if resource == "payouts":
        sql = f"""SELECT p.shop_pk,p.external_payout_id payout_id,p.paid_at,p.status raw_status,
          {STATUS.format(s="p.status")} status,p.amount,p.currency,p.settlement_amount,p.settlement_currency,
          c.bill_count,coalesce(c.open_bills,0) open_bills,c.bill_net,c.delta,c.check_state AS "check",p.revision,
          p.before_exchange_amount,p.before_exchange_currency,p.reserve_amount,p.reserve_currency,p.exchange_rate
          FROM ({source("payouts")}) p JOIN ({source("payout_check")}) c USING(id,shop_pk)"""
    elif resource == "statements":
        sql = f"""SELECT b.shop_pk,b.external_statement_id statement_id,b.alias_id,b.statement_time,b.currency,
          b.settlement_amount net,b.payment_status raw_status,{STATUS.format(s="b.payment_status")} status,
          b.link_state link,b.external_payout_id payout_id,c.check_state AS "check",b.details_verified verified,
          c.delta,c.header_formula_delta formula_delta,c.formula_issues,b.revision,b.revenue_amount revenue,
          b.fee_amount fee,b.adjustment_amount adjustment,b.payment_time,c.detail_net,b.detail_count
          FROM ({source("statements")}) b JOIN ({source("statement_check")}) c USING(id,shop_pk)"""
    elif resource == "transactions":
        sql = f"""SELECT t.shop_pk,t.external_statement_id statement_id,t.alias_id AS statement_alias,t.external_transaction_id transaction_id,
          t.statement_time,t.transaction_time,t.order_created_at,t.currency,t.transaction_type type,
          t.external_order_id order_id,t.adjustment_order_id,t.adjustment_id,{STATUS.format(s="t.payment_status")} status,
          t.settlement_amount net,t.revenue_amount revenue,t.fee_amount fee,t.adjustment_amount adjustment,
          t.formula_delta,c.amount selected_amount,t.id tx_pk
          FROM ({source("transactions")}) t LEFT JOIN finance_next.settlement_components c
          ON c.transaction_id=t.id AND c.component_code=:code"""
        params["code"] = None
    elif resource == "orders":
        sql = f"""SELECT shop_pk,external_order_id order_id,cast(order_pk as text) order_pk,currency,
          order_time,paid_count,processing_count,other_count,missing_count,tx_count,paid_net,processing_net,
          all_observed_paid_net,CASE WHEN missing_count>0 THEN 'INCOMPLETE' WHEN other_count>0 THEN 'OTHER'
          WHEN paid_count>0 AND processing_count>0 THEN 'MIXED' WHEN processing_count>0 THEN 'PROCESSING'
          ELSE 'PAID' END status FROM ({source("orders")}) o"""
    else:
        sql = f"""SELECT d.component_code code,d.label_zh label,d.category,d.amount_role role,d.source_order,
          cast(:currency as text) currency,sum(signed_amount) FILTER(WHERE payment_status='PAID') paid,
          sum(signed_amount) FILTER(WHERE payment_status='PROCESSING') processing,
          sum(signed_amount) FILTER(WHERE payment_status IS NULL OR payment_status NOT IN ('PAID','PROCESSING')) other,
          coalesce(sum(present_count),0)::bigint present_count,coalesce(sum(nonzero_count),0)::bigint nonzero_count
          FROM finance_next.component_types d LEFT JOIN ({source("components")}) c
          ON c.component_code=d.component_code AND c.currency=:currency
          GROUP BY d.component_code,d.label_zh,d.category,d.amount_role,d.source_order"""
    return sql, params


EXTRA = {
    "payouts": {
        "before_exchange_amount",
        "before_exchange_currency",
        "reserve_amount",
        "reserve_currency",
        "exchange_rate",
    },
    "statements": {
        "revenue",
        "fee",
        "adjustment",
        "payment_time",
        "detail_net",
        "detail_count",
    },
}


class Reader:
    def __init__(self, session, shops, q, user):
        self.session = session
        self.shops = shops
        self.q = q
        self.scope = Scope(tuple(shops), q["as_of"])
        self.digest = sha256(
            json.dumps(
                [user, sorted(shops), {k: v for k, v in q.items() if k != "cursor"}],
                sort_keys=True,
                default=str,
            ).encode()
        ).hexdigest()
        self.limit = q.get("limit", 20)
        self.offset = 0
        if "cursor" in q:
            token, sep, num = q["cursor"].partition(".")
            if (
                not sep
                or len(token) != 64
                or not num.isascii()
                or not num.isdigit()
                or len(num) > 10
            ):
                raise HTTPException(422, "游标格式错误")
            if token != self.digest:
                raise HTTPException(409, "查询范围已改变")
            self.offset = int(num)

    def rows(self, sql, params):
        return self.session.execute(text(sql), params).mappings().all()

    def item(self, kind, row):
        result = {
            camel(k): wire(v)
            for k, v in row.items()
            if k not in EXTRA.get(kind, set())
            and k not in ("shop_pk", "tx_pk", "source_order", "statement_alias")
        }
        if "shop_pk" in row:
            result["shop"] = self.shops[row["shop_pk"]]
        if kind == "statements" and not result["verified"]:
            result["formulaIssues"] = None
        return result

    def page(self, kind, sql, params, order):
        total = self.rows(f"SELECT count(*) n FROM ({sql}) data", params)[0]["n"]
        rows = self.rows(
            f"SELECT * FROM ({sql}) data ORDER BY {order} LIMIT :size OFFSET :offset",
            {**params, "size": self.limit, "offset": self.offset},
        )
        end = self.offset + len(rows)
        return {
            "items": [self.item(kind, r) for r in rows],
            "total": total,
            "nextCursor": f"{self.digest}.{end}" if end < total else None,
        }

    def listing(self, kind):
        q = self.q
        window = Scope(
            self.scope.shop_pks,
            self.scope.as_of,
            q.get("lo"),
            q.get("hi"),
            payout_id=q.get("payout_id") if q["resource"] == kind else None,
            statement_id=q.get("statement_id") if q["resource"] == kind else None,
        )
        sql, bindings = records(window, kind)
        p = q | bindings
        where = []
        if kind == "payouts" and q.get("currency_basis") != "PAYMENT":
            where.append("coalesce(settlement_currency,currency)=:currency")
        else:
            where.append("currency=:currency")
        if not q.get("all_time") and kind in DEFAULT and kind != "components":
            where.append(
                SORT[DEFAULT[kind]] + " >= :lo AND " + SORT[DEFAULT[kind]] + " < :hi"
            )
        for key in ("status", "type", "link", "category"):
            if key in q:
                where.append(f"{key}=:{key}")
        if "check" in q:
            option = q["check"]
            where.append(
                '"check" '
                + (
                    {
                        "INCOMPARABLE": "IN " + INCOMPARABLE,
                        "BILL_ISSUE": "IN " + ISSUES,
                    }.get(option, "=:check")
                )
            )
        if "q" in q:
            where.append(
                {
                    "orders": "order_id=:q",
                    "transactions": ":q IN (order_id,adjustment_order_id,transaction_id,statement_id,statement_alias)",
                    "payouts": f"(payout_id=:q OR EXISTS (SELECT 1 FROM ({build('statements', self.scope)[0]}) b WHERE b.shop_pk=data.shop_pk AND b.external_payout_id=data.payout_id AND :q IN (b.external_statement_id,b.alias_id)))",
                    "statements": ":q IN (statement_id,alias_id,payout_id)",
                    "components": "strpos(lower(label),lower(:q))>0 OR strpos(lower(code),lower(:q))>0",
                }[kind]
            )
        extra = {}
        if kind == "transactions" and "component_code" in q:
            p["code"] = q["component_code"]
            where.append(
                "selected_amount<>0"
                if q.get("nonzero")
                else "selected_amount IS NOT NULL"
            )
        if kind == "components":
            totals = self.rows(
                f"""SELECT * FROM ({sql}) x WHERE role IN ('NET','BRIDGE')
              ORDER BY array_position(ARRAY['REVENUE','FEE','ADJUSTMENT','SETTLEMENT'],code::text)""",
                p,
            )
            extra["totals"] = [self.item(kind, r) for r in totals]
            if q.get("nonzero", True):
                where.append("nonzero_count>0")
        key = q.get("sort", DEFAULT[kind])
        asc = q.get("direction", "asc" if key == "sourceOrder" else "desc") == "asc"
        order = SORT[key] + (" ASC" if asc else " DESC") + " NULLS LAST,"
        if (
            kind == "payouts"
            and key != "paidAt"
            and q.get("currency_basis") == "PAYMENT"
        ):
            order = "settlement_currency," + order
        order += "code" if kind == "components" else "shop_pk," + KEYS[kind]
        filtered = f"SELECT * FROM ({sql}) data WHERE " + " AND ".join(
            "(" + x + ")" for x in where
        )
        return self.page(kind, filtered, p, order) | extra

    def detail(self, resource):
        kind = resource + "s"
        q = self.q
        sql, p = records(self.scope, kind)
        p.update(q)
        condition = " AND ".join(f"{key}=:{key}" for key in KEYS[kind].split(","))
        if resource == "statement":
            condition = ":statement_id IN (statement_id,alias_id)"
        rows = self.rows(f"SELECT * FROM ({sql}) x WHERE {condition}", p)
        if not rows:
            raise HTTPException(404, "记录不可见")
        row = rows[0]
        result = {"item": self.item(kind, row)}
        fields = {camel(k): wire(row[k]) for k in EXTRA.get(kind, set())}
        if resource == "transaction":
            parts = self.rows(
                """SELECT d.component_code code,d.category,d.amount_role role,d.label_zh label,c.amount
               FROM finance_next.settlement_components c JOIN finance_next.component_types d USING(component_code)
               WHERE c.transaction_id=:pk ORDER BY d.source_order""",
                {"pk": row["tx_pk"]},
            )
            linked = row["order_id"] if row["type"] == "ORDER" else None
            if not linked and row["adjustment_order_id"]:
                orders, args = records(self.scope, "orders")
                match = self.rows(
                    f"SELECT order_id FROM ({orders}) o WHERE order_id=:target AND currency=:ccy",
                    {
                        **args,
                        "target": row["adjustment_order_id"],
                        "ccy": row["currency"],
                    },
                )
                linked = match[0].order_id if match else None
            return result | {
                "parts": [self.item("part", part) for part in parts],
                "linkedOrderId": linked,
            }
        if resource == "payout":
            fields["exchangeRate"] = (
                str(row["exchange_rate"]) if row["exchange_rate"] is not None else None
            )
            result["info"] = fields
            child = "statements"
            where = "payout_id=:payout_id"
            order = "statement_time DESC,statement_id"
        else:
            child = "transactions"
            if resource == "statement":
                result.update(fields)
                if not row["verified"]:
                    return result | {
                        "detailCount": None,
                        "detailNet": None,
                        "items": [],
                        "total": None,
                        "nextCursor": None,
                    }
                q = q | {"statement_id": row["statement_id"]}
                where = "statement_id=:statement_id"
                order = "transaction_id"
            else:
                where = "currency=:currency AND ((type='ORDER' AND order_id=:order_id)"
                if q.get("include_adjustments"):
                    where += " OR adjustment_order_id=:order_id"
                where += ")"
                order = "statement_time DESC,statement_id,transaction_id"
        sql, p = records(self.scope, child)
        return result | self.page(
            child, f"SELECT * FROM ({sql}) x WHERE {where}", p | q, order
        )

    def lookup(self):
        queries = []
        p = dict(self.q)
        for kind, fields in {
            "payouts": "payout_id,NULL,coalesce(settlement_currency,currency),paid_at",
            "statements": "statement_id,NULL,currency,statement_time",
            "transactions": "transaction_id,statement_id,currency,coalesce(transaction_time,statement_time)",
            "orders": "order_id,NULL,currency,order_time",
        }.items():
            entity = kind[:-1].upper()
            if self.q.get("entity", entity) != entity:
                continue
            sql, args = records(self.scope, kind)
            p.update(args)
            match = ":q IN (statement_id,alias_id)" if kind == "statements" else f"{fields.split(',')[0]}=:q"
            queries.append(
                f"""SELECT '{entity}',shop_pk,{fields} FROM ({sql}) data WHERE {match}"""
            )
        sql = (
            "SELECT * FROM ("
            + " UNION ALL ".join(queries)
            + ") x(entity,shop_pk,external_id,statement_id,currency,occurred_at)"
        )
        return self.page(
            "hit", sql, p, "shop_pk,entity,external_id,statement_id,currency"
        )

    def overview(self):
        q = self.q
        window = Scope(self.scope.shop_pks, self.scope.as_of, q.get("lo"), q.get("hi"))
        payouts, p = records(window, "payouts")
        bills, _ = records(window, "statements")
        sql = f"""
        WITH events AS (
          SELECT shop_pk,date(paid_at AT TIME ZONE 'Asia/Ho_Chi_Minh') AS day,
            currency=:currency AND status='PAID' AS paid,amount,false AS billed,NULL::numeric net,
            false AS processing, CASE WHEN coalesce(settlement_currency,currency)=:currency THEN delta END AS delta,
            CASE WHEN coalesce(settlement_currency,currency)=:currency THEN "check" END AS pc,
            NULL::text bc,false AS no_reference,false AS waiting FROM ({payouts}) p
          WHERE ((currency=:currency AND status='PAID') OR coalesce(settlement_currency,currency)=:currency)
          UNION ALL
          SELECT shop_pk,date(statement_time AT TIME ZONE 'Asia/Ho_Chi_Minh'),false,NULL,true,net,
             status='PROCESSING',NULL,NULL,"check",status='PAID' AND link='NO_REFERENCE',link='WAITING'
          FROM ({bills}) b WHERE currency=:currency
        )
        SELECT day,shop_pk,count(*) AS n,
          count(*) FILTER (WHERE paid) paid_count,
          CASE WHEN NOT bool_or(paid AND amount IS NULL) THEN sum(amount) FILTER (WHERE paid) END paid_amount,
          count(*) FILTER (WHERE billed) bill_count,
          CASE WHEN NOT bool_or(billed AND net IS NULL) THEN sum(net) END billed_amount,
          count(*) FILTER (WHERE processing) processing_count,
          CASE WHEN NOT bool_or(processing AND net IS NULL) THEN sum(net) FILTER (WHERE processing) END processing_amount,
          sum(delta) signed_delta,sum(abs(delta)) absolute_delta,
          count(*) FILTER (WHERE pc='AMOUNT_MISMATCH') mismatch_count,
          count(*) FILTER (WHERE pc IN {INCOMPARABLE}) incomparable_count,
          count(*) FILTER (WHERE bc='UNVERIFIED') unverified_count,
          count(*) FILTER (WHERE no_reference) paid_no_reference_count,
          count(*) FILTER (WHERE waiting) pending_link_count,
          count(*) FILTER (WHERE bc IN {ISSUES}) bill_issue_count
        FROM events GROUP BY GROUPING SETS ((),(day),(shop_pk))
        HAVING grouping(day)=1 OR day IS NOT NULL
        """
        results = self.rows(sql, q | p)
        metrics = {
            (r["day"], r["shop_pk"]): {
                camel(k): wire(v)
                for k, v in r.items()
                if k not in ("day", "shop_pk", "n")
            }
            for r in results
            if r["n"]
        }
        totals = metrics.get((None, None))
        if not totals:
            return {"totals": None, "days": [], "byShop": []}
        empty = {k: 0 if k.endswith("Count") else None for k in totals}
        if q.get("all_time"):
            # Undated records contribute to totals, never a fabricated day.
            dates = sorted(day for day, _ in metrics if day is not None)
        else:
            dates = [
                q["start"] + timedelta(days=n)
                for n in range((q["end"] - q["start"]).days + 1)
            ]
        days = [
            {"day": day.isoformat(), "totals": metrics.get((day, None), empty)}
            for day in dates
        ]
        return {
            "totals": totals,
            "days": days,
            "byShop": [
                {"shop": s, "totals": metrics.get((None, k), empty)}
                for k, s in self.shops.items()
            ],
        }

    def metadata(self):
        q = self.q
        basis = BASIS.get(q["resource"], "ALL_TIME")
        scope = self.scope
        if q["resource"] in {"statements", "orders", "transactions", "components"}:
            scope = Scope(
                scope.shop_pks,
                scope.as_of,
                payout_id=q.get("payout_id"),
                statement_id=q.get("statement_id"),
            )
        bills, p = build("statements", scope)
        payouts, _ = build("payouts", self.scope)
        window = basis in ("MIXED", "STATEMENT_TIME")
        predicate = (
            "currency=:currency AND statement_time>=:lo AND statement_time<:hi"
            if window
            else "false"
        )
        if window and q.get("all_time"):
            predicate = "currency=:currency"
        row = self.rows(
            f"""WITH facts AS (
          SELECT shop_pk,published_at,NOT details_verified pending,({predicate}) included FROM ({bills}) b
          UNION ALL SELECT shop_pk,published_at,false,false FROM ({payouts}) p)
          SELECT count(distinct shop_pk) observed,max(published_at) latest,bool_or(pending) pending,
          count(*) FILTER(WHERE included) bills,count(*) FILTER(WHERE included AND NOT pending) verified FROM facts""",
            p | q,
        )[0]
        return {
            "asOf": wire(q["as_of"]),
            "basis": basis,
            "start": wire(q.get("start")),
            "end": wire(q.get("end")),
            "currency": q.get("currency"),
            "selectedShops": len(self.shops),
            "observedShops": row.observed,
            "lastPublishedAt": wire(row.latest),
            "verifiedBills": row.verified if window and row.observed else None,
            "bills": row.bills if window and row.observed else None,
        }, row.pending
