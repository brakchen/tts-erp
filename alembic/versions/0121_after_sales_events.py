"""Internal after-sales events, evidence, audit and delivery reservations."""

import json

from sqlalchemy import text

from alembic import op

revision = "0121_after_sales_events"
down_revision = "0120_sync_runs"
branch_labels = None
depends_on = None


def upgrade():
    reasons = [
        "wrong",
        "fit",
        "description",
        "wrong_product",
        "variation",
        "pickup_timeout",
        "size",
    ]
    payload = {
        "enabled": False,
        "previewOnly": True,
        "freqShop": 5,
        "freqSpu": 3,
        "dailyLimit": 2,
        "owner": "",
        "reasons": reasons,
    }
    schema = {
        "type": "object",
        "required": list(payload),
        "additionalProperties": False,
        "properties": {
            "enabled": {"type": "boolean"},
            "previewOnly": {"type": "boolean"},
            "owner": {"type": "string"},
            "freqShop": {"type": "integer", "minimum": 1},
            "freqSpu": {"type": "integer", "minimum": 1},
            "dailyLimit": {"type": "integer", "minimum": 1, "maximum": 2},
            "reasons": {"type": "array", "items": {"type": "string", "enum": reasons}},
        },
    }
    op.get_bind().execute(
        text("""INSERT INTO config.runtime_config_items
       (config_key,display_name,json_schema,draft_payload,draft_rollout,draft_version,published_version)
       VALUES ('after_sales.reason_alert.v2','售后异常监控 V2',cast(:schema as jsonb),cast(:payload as jsonb),'[]'::jsonb,1,NULL)
       ON CONFLICT(config_key) DO NOTHING"""),
        {"schema": json.dumps(schema), "payload": json.dumps(payload)},
    )

    op.execute("""
    CREATE TABLE after_sales.monitor_events(
      id bigint generated always as identity primary key,
      group_key text not null, scope text not null, shop_pk bigint not null, spu_pk bigint,
      reason_group text not null,cycle integer not null, state text not null default 'OPEN',
      owner text,subtype text,note text,review_on date,actor text,last_change text,
      opened_at timestamptz not null default now(),last_new_order_at timestamptz not null,
      closed_at timestamptz,updated_at timestamptz not null default now(),
      version integer not null default 1, rule_version integer not null,close_suggested boolean not null default false,
      unique(group_key,cycle),
      check((scope='shop' and spu_pk is null) or (scope='spu' and spu_pk is not null)),
      check(state in ('OPEN','IN_PROGRESS','OBSERVING','CLOSED')));
    CREATE UNIQUE INDEX monitor_shop_open ON after_sales.monitor_events(shop_pk,reason_group) WHERE spu_pk is null and state!='CLOSED';
    CREATE UNIQUE INDEX monitor_spu_open ON after_sales.monitor_events(shop_pk,spu_pk,reason_group) WHERE spu_pk is not null and state!='CLOSED';
    CREATE TABLE after_sales.monitor_changes(id bigint generated always as identity primary key,event_id bigint references after_sales.monitor_events,actor text not null,payload jsonb not null,created_at timestamptz default now());
    CREATE TABLE after_sales.monitor_evidence(event_id bigint references after_sales.monitor_events,case_pk bigint,order_pk bigint not null,snapshot jsonb not null,primary key(event_id,case_pk));
    CREATE TABLE after_sales.monitor_outbox(
      token text primary key,shop_pk bigint not null,reason text not null,level integer not null,
      orders bigint[] not null,status text not null, reserved_at timestamptz not null,sent_at timestamptz, message text not null);
    CREATE INDEX monitor_recent ON after_sales.monitor_outbox(shop_pk,reason,reserved_at DESC);
    CREATE TABLE after_sales.monitor_ticks(shop_pk bigint primary key,version integer not null,watermark text not null,unchanged integer not null,updated_at timestamptz not null);
    """)

    for table in (
        "monitor_events",
        "monitor_changes",
        "monitor_evidence",
        "monitor_ticks",
        "monitor_outbox",
    ):
        if table != "monitor_changes":
            op.execute(
                f"ALTER TABLE after_sales.{table} ADD COLUMN created_at timestamptz NOT NULL DEFAULT now()"
            )
        if table not in ("monitor_events", "monitor_ticks"):
            op.execute(
                f"ALTER TABLE after_sales.{table} ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now()"
            )
        op.execute(
            f"CREATE TRIGGER trg_after_sales_{table}_touch BEFORE UPDATE ON after_sales.{table} FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()"
        )


def downgrade():
    op.execute(
        "DROP TABLE after_sales.monitor_ticks, after_sales.monitor_outbox, after_sales.monitor_evidence, after_sales.monitor_changes, after_sales.monitor_events"
    )
