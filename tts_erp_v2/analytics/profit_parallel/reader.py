"""Read all paired daily features and their independent settlement evidence in one snapshot."""

from sqlalchemy import text

PAIRS = """with pairs as (
select r.run_id, r.as_of_date as d, r.cutoff_at as cutoff, r.created_at as published,
       r.order_count as n, v.run_id as shadow_id, v.created_at as shadow_pub,
       v.manifest->'data_flags' ? 'shadow_backfill' as backfill
from reporting.profit_forecast_runs r
left join reporting.profit_forecast_runs v on v.as_of_date=r.as_of_date
 and v.cutoff_at=r.cutoff_at and v.cost_as_of=r.cost_as_of and v.order_count=r.order_count
 and v.manifest->'shop_pks'=r.manifest->'shop_pks'
 and v.manifest->'data_flags' ? ('baseline:'||r.run_id::text)
 and v.model_version='stage-eb-v16' and v.strategy='fresh_guard'
 and v.valuation_basis='as_of' and v.manifest->'data_flags' ? 'shadow_v16' and v.created_at<=now()
where r.manifest->'data_flags' ? 'production_daily' and r.model_version='stage-eb-v15'
 and r.strategy='age_half' and r.valuation_basis='as_of'
 and r.as_of_date between :start and least(CURRENT_DATE-1, :stop) and r.created_at<=now()
), latest as (
select distinct on (shop_pk,order_pk) shop_pk,order_pk,observed_at,status,outcome,
 min(observed_at) filter(where status='confirmed') over(partition by shop_pk,order_pk) as first_confirmed,
 net_vnd,fx_vnd_per_cny,cost_cny, evidence->'reason_codes' as reasons
from reporting.profit_forecast_outcomes where observed_at<=now()
order by shop_pk,order_pk,observed_at desc
)
 , invoices as (
 select distinct on (shop_pk,external_statement_id) id,shop_pk,statement_time,payment_status,published_at,details_verified
 from finance_next.settlement_statements where published_at<=now()
 order by shop_pk,external_statement_id,revision desc
), issued as (
 select ord.id k,bool_and(s.payment_status='PAID') as paidonly,sum(amount) as net
 from invoices s join finance_next.settlement_transactions t on t.statement_version_id=s.id and t.currency='VND' and t.transaction_type='ORDER'
 join commerce.sales_orders ord on ord.shop_pk=s.shop_pk and ord.order_id=t.external_order_id
 left join finance_next.settlement_components z on z.transaction_id=t.id and z.component_code='SETTLEMENT'
 where s.details_verified and s.statement_time<=now()
 group by ord.id
)
select r.d, r.cutoff,r.published,r.n,r.backfill,r.shadow_pub, p.order_pk as k,
    p.fx_vnd_per_cny fx0,p.cost_cny fixed_cost, p.features->'signals' signals,
 o.first_confirmed, v.features->>'routing_reason' route,
 left(h.shop_alias,1) shop, so.order_time::date as order_day,p.bucket,p.stage,p.signed_age as age,
 t.paidonly, t.net, o.net_vnd as obs_net, r.d-(p.features->>'day_age')::int as born,p.gmv_cny as gmv,
 p.expected_cny as pred,p.loss_probability as prob,v.expected_cny as v16,o.outcome as label,
 case when o.status='confirmed' and o.observed_at>=r.cutoff then
 o.net_vnd/o.fx_vnd_per_cny - case when o.outcome='recovered' then 0 else o.cost_cny end end as actual
from pairs r join reporting.profit_forecast_orders p on p.run_id=r.run_id
join commerce.shops h on h.id=p.shop_pk
left join commerce.sales_orders so on so.shop_pk=p.shop_pk and so.id=p.order_pk
left join reporting.profit_forecast_orders v on v.run_id=r.shadow_id and v.order_pk=p.order_pk
 and v.shop_pk=p.shop_pk and v.stage=p.stage and v.signed_age=p.signed_age and v.bucket=p.bucket
 and v.cost_cny=p.cost_cny and v.fx_vnd_per_cny=p.fx_vnd_per_cny and v.gmv_cny=p.gmv_cny
left join issued t on t.k=p.order_pk
left join latest o on o.order_pk=p.order_pk and o.shop_pk=p.shop_pk
order by r.d,p.shop_pk,p.order_pk
"""

HEADERS = """
select as_of_date d,count(*) batches,sum(order_count) orders from reporting.profit_forecast_runs
where manifest->'data_flags' ? 'production_daily' and model_version='stage-eb-v15'
and strategy='age_half' and valuation_basis='as_of' and created_at<=now()
and as_of_date between :start and least(CURRENT_DATE-1, :stop) group by 1
"""

# First usable event, including the platform source time of THAT event, not a
# subsequently imported case with an earlier request date. All shops and outcomes
# are represented, including unresolved requests and orders without a forecast.
CLAIMS = """
with observed as (
  select left(h.shop_alias,1) shop, o.id k, c.created_at_source requested_at,
         greatest(c.created_at_source,c.synced_at,raw.captured_at,raw.synced_at) known_at
  from commerce.sales_orders o
  join commerce.shops h on h.id=o.shop_pk
  join after_sales.cases c on c.order_pk=o.id and c.shop_pk=o.shop_pk
  join integration.raw_records raw on raw.external_id=c.external_case_id
     and raw.endpoint='/return_refund/202309/returns/search'
     and coalesce(raw.payload->>'order_id',raw.payload->>'related_order_id',
                  raw.payload->'order'->>'order_id')=o.order_id
  where h.platform='tiktok' and h.shop_alias ~ '^[3-8]店'
    and o.order_time<:stamp
    and c.synced_at<:stamp and c.created_at_source<:stamp
    and raw.synced_at<:stamp and raw.captured_at<:stamp
    and c.case_type in ('RETURN_AND_REFUND','REFUND_ONLY')
)
select distinct on (shop,k) shop,k,known_at,requested_at,known_at::date known_day,requested_at::date requested_day
from observed order by shop,k,known_at,requested_at
"""

# Same whole-day cohort as the December audit. Check the latest revision of each
# statement, with non-order transactions included in the statement reconciliation.
# Reject missing components, repeated transactions, invalid currencies, partial
# statements, invisible payments, and disagreement with the confirmed outcome.
LEDGER = """
with h as (
 select distinct on(shop_pk,external_statement_id) id,shop_pk,statement_time,settlement_amount,
        currency,payment_status,payment_time,details_verified,detail_count
 from finance_next.settlement_statements where published_at<=:stamp
 order by shop_pk,external_statement_id,revision desc
), net as (
 select h.id,count(t.id)=h.detail_count and count(distinct t.external_transaction_id)=h.detail_count
 and count(t.id)=count(c.amount)
 and bool_and((c.currency=h.currency and t.currency=h.currency) is true)
 and sum(c.amount)=h.settlement_amount as reconciled
 from h join finance_next.settlement_transactions t on t.statement_version_id=h.id
 left join finance_next.settlement_components c on c.transaction_id=t.id and c.component_code='SETTLEMENT'
 group by h.id,h.detail_count,h.settlement_amount
), fact as (
 select o.id k,o.shop_pk,left(h.shop_alias,1) shop,o.order_time::date born,o.order_id,o.order_time
 from commerce.sales_orders o join commerce.shops h on h.id=o.shop_pk
 where h.platform='tiktok' and h.shop_alias ~ '^[3-8]店'
   and o.order_time>=:earliest and o.order_time<:stamp
), bills as (
 select o.k,
 bool_and((h.payment_status='PAID' and h.details_verified and net.reconciled is true
          and h.currency='VND' and (h.payment_time is not null or h.settlement_amount=0)
          and greatest(h.statement_time,h.payment_time)<=:stamp
          and greatest(h.statement_time,h.payment_time)>=o.order_time) is true) ok,
 sum(c.amount) amount
 from fact o join finance_next.settlement_transactions t on t.external_order_id=o.order_id and t.transaction_type='ORDER'
 join h on h.shop_pk=o.shop_pk and t.statement_version_id=h.id and h.statement_time<=:stamp
 join net on net.id=h.id
 left join finance_next.settlement_components c on c.transaction_id=t.id and c.component_code='SETTLEMENT'
 group by o.k
), outcome as (
 select distinct on (shop_pk,order_pk) shop_pk,order_pk,status,net_vnd
 from reporting.profit_forecast_outcomes where observed_at<=:stamp
 order by shop_pk,order_pk,observed_at desc
)
select o.k,o.shop,o.born,(b.ok and u.status='confirmed' and b.amount=u.net_vnd) is true verified
from fact o left join bills b on b.k=o.k
left join outcome u on u.shop_pk=o.shop_pk and u.order_pk=o.k
"""

# Keep reversals and corrected versions. Statement time may be backdated; the
# first published version captures when the ERP could actually see the order.
ISSUED = """
select left(shop.shop_alias,1) shop,o.id k,min(h.published_at) first_published
from finance_next.settlement_statements h
join finance_next.settlement_transactions t on t.statement_version_id=h.id
    and t.transaction_type='ORDER'
join commerce.sales_orders o on o.shop_pk=h.shop_pk and o.order_id=t.external_order_id
join commerce.shops shop on shop.id=o.shop_pk
where h.published_at<=:stamp and shop.platform='tiktok' and shop.shop_alias ~ '^[3-8]店'
 and o.order_time>=:earliest and o.order_time<:stamp
group by 1,2
"""


def _evidence(s, now, rows, start):
    from collections import Counter
    from datetime import date

    # Cover the full original order day even if an older order is still open.
    earliest = min(
        date(2026, 10, 1),
        start,
        min((r.order_day for r in rows if r.order_day is not None), default=start),
    )
    params = {"stamp": now, "earliest": earliest}
    after = {}
    requested = {}
    counts = Counter()
    for r in s.execute(text(CLAIMS), params):
        pos = (r.shop, r.k)
        if pos in after or not r.known_at < now or r.requested_day > r.known_day:
            raise ValueError("Invalid refund evidence")
        after[pos] = r.known_at
        requested[pos] = r.requested_at
        counts[
            r.shop,
            (r.known_day - date(2026, 7, 1)).days,
            (r.known_day - r.requested_day).days,
        ] += 1
    feed = [(*key, n) for key, n in sorted(counts.items())]
    paid = {}
    complete = set()
    blocked = set()
    for r in s.execute(text(LEDGER), params):
        day = (r.shop, r.born)
        if r.verified:
            paid[r.shop, r.k] = r.born
            complete.add(day)
        else:
            blocked.add(day)
    paid_ok = {
        (r.shop, r.k)
        for r in rows
        if r.born is not None
        and paid.get((r.shop, r.k)) == r.born == r.order_day
        and r.paidonly
        and r.obs_net is not None
        and r.net == r.obs_net
    }
    issued_visible = {
        (r.shop, r.k): r.first_published for r in s.execute(text(ISSUED), params)
    }
    return after, feed, paid_ok, complete - blocked, issued_visible, requested


def inputs(session, start, stop):
    """Require a consistent, read-only session before loading any order-level data."""
    if session.scalar(text("SHOW transaction_read_only")) != "on":
        raise RuntimeError("Read-only transaction required")
    session.execute(text("SET LOCAL statement_timeout = '45s'"))
    session.execute(text("SET LOCAL TIME ZONE 'Asia/Ho_Chi_Minh'"))
    now = session.scalar(text("select now()"))
    params = {"start": start, "stop": stop}
    rows = session.execute(text(PAIRS), params).all()
    headers = {
        str(r.d): {"batches": r.batches, "orders": r.orders}
        for r in session.execute(text(HEADERS), params)
    }
    return rows, headers, now, _evidence(session, now, rows, start)
