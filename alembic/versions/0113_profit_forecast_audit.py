"""Keep profit forecast snapshots and all subsequent outcome observations."""

from __future__ import annotations

from alembic import op

revision: str = "0113_profit_forecast_audit"
down_revision: str = "0112_after_sales_reason_labels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The cleaning job refreshes synced_at even for identical prices. Keep
    # changes only, in the same transaction as the source write. The initial
    # copy never backdates the latest known price to the original row creation.
    op.execute("""
        CREATE TABLE reporting.profit_forecast_purchase_versions (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            purchase_pk BIGINT NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            shop_pk BIGINT,
            spu_id TEXT NOT NULL,
            source_purchase_at TIMESTAMPTZ,
            unit_cost NUMERIC(20,4) NOT NULL,
            currency TEXT NOT NULL,
            resolution_status TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE INDEX ix_pf_purchase_latest ON reporting.profit_forecast_purchase_versions
            (purchase_pk, observed_at DESC, id DESC)
    """)
    op.execute("""
        CREATE FUNCTION reporting.fn_pf_capture_purchase()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' AND
                (OLD.shop_pk, OLD.spu_id, OLD.source_purchase_at, OLD.unit_cost,
                 OLD.currency, OLD.resolution_status) IS NOT DISTINCT FROM
                (NEW.shop_pk, NEW.spu_id, NEW.source_purchase_at, NEW.unit_cost,
                 NEW.currency, NEW.resolution_status) THEN
                RETURN NULL;
            END IF;
            IF TG_OP = 'DELETE' THEN
                INSERT INTO reporting.profit_forecast_purchase_versions
                    (purchase_pk, observed_at, spu_id, unit_cost, currency, resolution_status)
                VALUES (OLD.id, clock_timestamp(), OLD.spu_id, OLD.unit_cost, OLD.currency, 'removed');
            ELSE
                INSERT INTO reporting.profit_forecast_purchase_versions
                    (purchase_pk, observed_at, shop_pk, spu_id, source_purchase_at,
                     unit_cost, currency, resolution_status)
                VALUES (NEW.id, GREATEST(clock_timestamp(), NEW.synced_at, NEW.created_at),
                        NEW.shop_pk, NEW.spu_id, NEW.source_purchase_at, NEW.unit_cost,
                        NEW.currency, NEW.resolution_status);
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_pf_capture_purchase AFTER INSERT OR UPDATE OR DELETE
        ON miaoshou.purchase_prices FOR EACH ROW EXECUTE FUNCTION reporting.fn_pf_capture_purchase()
    """)
    op.execute("""
        INSERT INTO reporting.profit_forecast_purchase_versions
            (purchase_pk, observed_at, shop_pk, spu_id, source_purchase_at,
             unit_cost, currency, resolution_status)
        SELECT id, GREATEST(created_at, synced_at, updated_at), shop_pk, spu_id,
               source_purchase_at, unit_cost, currency, resolution_status
          FROM miaoshou.purchase_prices
    """)
    op.execute("""
        CREATE TABLE reporting.profit_forecast_runs (
            run_id UUID PRIMARY KEY,
            as_of_date DATE NOT NULL,
            cutoff_at TIMESTAMPTZ NOT NULL,
            model_version TEXT NOT NULL,
            strategy TEXT NOT NULL,
            valuation_basis TEXT NOT NULL,
            cost_as_of TIMESTAMPTZ NOT NULL,
            input_hash TEXT NOT NULL,
            manifest JSONB NOT NULL,
            order_count INTEGER NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_pf_run_count CHECK (order_count >= 0),
            CONSTRAINT ck_pf_run_hash CHECK (input_hash ~ '^[0-9a-fA-F]{64}$'),
            CONSTRAINT ck_pf_run_manifest CHECK (jsonb_typeof(manifest) = 'object'),
            CONSTRAINT ck_pf_run_cutoff CHECK (
                cutoff_at = (CAST(as_of_date + 1 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh')
            ),
            CONSTRAINT ck_pf_run_basis CHECK (
                valuation_basis IN ('as_of', 'restated')
                AND (valuation_basis = 'restated' OR cost_as_of <= cutoff_at)
            )
        )
    """)
    op.create_index(
        "ix_pf_runs_date_created",
        "profit_forecast_runs",
        ["as_of_date", "created_at"],
        schema="reporting",
    )
    op.execute("""
        CREATE TABLE reporting.profit_forecast_orders (
            run_id UUID NOT NULL REFERENCES reporting.profit_forecast_runs(run_id) ON DELETE RESTRICT,
            order_pk BIGINT NOT NULL REFERENCES commerce.sales_orders(id) ON DELETE RESTRICT,
            shop_pk BIGINT NOT NULL REFERENCES commerce.shops(id) ON DELETE RESTRICT,
            stage TEXT NOT NULL,
            bucket TEXT NOT NULL,
            signed_age INTEGER NOT NULL,
            gmv_cny NUMERIC NOT NULL,
            cost_cny NUMERIC NOT NULL,
            fx_vnd_per_cny NUMERIC NOT NULL,
            expected_cny NUMERIC NOT NULL,
            stress_cny NUMERIC NOT NULL,
            loss_probability NUMERIC,
            selected_model TEXT NOT NULL,
            features JSONB NOT NULL,
            candidates JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, order_pk),
            CONSTRAINT ck_pf_order_age CHECK (signed_age >= -1),
            CONSTRAINT ck_pf_order_values CHECK (
                gmv_cny >= 0 AND gmv_cny < 'Infinity'
                AND cost_cny >= 0 AND cost_cny < 'Infinity'
                AND fx_vnd_per_cny > 0 AND fx_vnd_per_cny < 'Infinity'
                AND stress_cny > '-Infinity' AND stress_cny <= expected_cny
                AND expected_cny < 'Infinity'
            ),
            CONSTRAINT ck_pf_order_risk CHECK (
                (bucket = 'unbilled' AND loss_probability IS NOT NULL
                    AND loss_probability BETWEEN 0 AND 1)
                OR (bucket = 'processing' AND loss_probability IS NULL)
            ),
            CONSTRAINT ck_pf_order_trace CHECK (
                jsonb_typeof(features) = 'object' AND jsonb_typeof(candidates) = 'object'
            )
        )
    """)
    op.create_index(
        "ix_pf_orders_shop_run",
        "profit_forecast_orders",
        ["shop_pk", "run_id"],
        schema="reporting",
    )
    op.create_index(
        "ix_pf_orders_order_run",
        "profit_forecast_orders",
        ["order_pk", "run_id"],
        schema="reporting",
    )
    op.execute("""
        CREATE TABLE reporting.profit_forecast_outcomes (
            order_pk BIGINT NOT NULL REFERENCES commerce.sales_orders(id) ON DELETE RESTRICT,
            observed_at TIMESTAMPTZ NOT NULL,
            shop_pk BIGINT NOT NULL REFERENCES commerce.shops(id) ON DELETE RESTRICT,
            status TEXT NOT NULL,
            outcome TEXT,
            net_vnd NUMERIC,
            cost_cny NUMERIC,
            fx_vnd_per_cny NUMERIC,
            evidence JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (order_pk, observed_at),
            CONSTRAINT ck_pf_outcome_status CHECK (
                status IN ('pending', 'provisional', 'confirmed')
            ),
            CONSTRAINT ck_pf_outcome_label CHECK (
                outcome IN ('sale', 'partial', 'full_loss', 'recovered')
            ),
            CONSTRAINT ck_pf_outcome_confirmed CHECK (
                status <> 'confirmed' OR (
                    outcome IS NOT NULL AND net_vnd IS NOT NULL
                    AND cost_cny IS NOT NULL AND fx_vnd_per_cny IS NOT NULL
                )
            ),
            CONSTRAINT ck_pf_outcome_values CHECK (
                (net_vnd IS NULL OR (net_vnd > '-Infinity' AND net_vnd < 'Infinity'))
                AND (cost_cny IS NULL OR (cost_cny >= 0 AND cost_cny < 'Infinity'))
                AND (fx_vnd_per_cny IS NULL OR (fx_vnd_per_cny > 0 AND fx_vnd_per_cny < 'Infinity'))
            ),
            CONSTRAINT ck_pf_outcome_evidence CHECK (jsonb_typeof(evidence) = 'object')
        )
    """)
    op.create_index(
        "ix_pf_outcomes_shop_seen",
        "profit_forecast_outcomes",
        ["shop_pk", "observed_at"],
        schema="reporting",
    )

    # A correction is a new run or observation. Reject overwriting the evidence
    # before the regular timestamp trigger can touch an existing row.
    op.execute("""
        CREATE FUNCTION reporting.fn_profit_forecast_append_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'profit forecast records are append-only'
                USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in (
        "profit_forecast_purchase_versions",
        "profit_forecast_runs",
        "profit_forecast_orders",
        "profit_forecast_outcomes",
    ):
        op.execute(
            f"CREATE TRIGGER trg_reporting_{table}_append_only "
            f"BEFORE UPDATE OR DELETE ON reporting.{table} FOR EACH ROW "
            "EXECUTE FUNCTION reporting.fn_profit_forecast_append_only()"
        )
        op.execute(
            f"CREATE TRIGGER trg_reporting_{table}_touch "
            f"BEFORE UPDATE ON reporting.{table} FOR EACH ROW "
            "EXECUTE FUNCTION public.fn_touch_updated_at()"
        )


def downgrade() -> None:
    raise NotImplementedError(
        "Retain the original forecasts and outcome history on rollback."
    )
