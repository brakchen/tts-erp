"""Append-only TikTok financial snapshots and component dictionary."""
from alembic import op

revision = "0119_finance_direct"
down_revision = "0118_bi_business_daily"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE SCHEMA finance_next""")
    op.execute("""SET LOCAL search_path = finance_next, pg_catalog""")
    op.execute("""CREATE DOMAIN money_value AS numeric(20,4)
  CHECK (VALUE NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))""")
    op.execute("""CREATE DOMAIN currency_code AS text CHECK (VALUE ~ '^[A-Z]{3}$')""")
    op.execute("""CREATE DOMAIN source_key AS text CHECK (VALUE <> '' AND VALUE = btrim(VALUE))""")
    op.execute("""CREATE TABLE payouts (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  shop_pk bigint NOT NULL REFERENCES commerce.shops(id),
  external_payout_id source_key NOT NULL,
  revision integer NOT NULL CHECK (revision>0),
  status source_key NOT NULL,
  amount money_value, currency currency_code,
  settlement_amount money_value, settlement_currency currency_code,
  before_exchange_amount money_value, before_exchange_currency currency_code,
  reserve_amount money_value, reserve_currency currency_code,
  exchange_rate numeric(30,12) CHECK (exchange_rate > 0 AND exchange_rate < 'Infinity'::numeric),
  source_created_at timestamptz, source_updated_at timestamptz, paid_at timestamptz,
  raw_record_id bigint NOT NULL REFERENCES integration.raw_records(id),
  observed_at timestamptz NOT NULL,
  published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  source_digest text NOT NULL CHECK (source_digest ~ '^[a-f0-9]{64}$'),
  UNIQUE(shop_pk,external_payout_id,revision),
  CHECK ((amount IS NULL)=(currency IS NULL)),
  CHECK ((settlement_amount IS NULL)=(settlement_currency IS NULL)),
  CHECK ((before_exchange_amount IS NULL)=(before_exchange_currency IS NULL)),
  CHECK ((reserve_amount IS NULL)=(reserve_currency IS NULL)),
  CHECK (observed_at<=published_at)
)""")
    op.execute("""CREATE INDEX payouts_shop_paid ON payouts(shop_pk,paid_at DESC)""")
    op.execute("""CREATE TABLE settlement_statements (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  shop_pk bigint NOT NULL REFERENCES commerce.shops(id),
  external_statement_id source_key NOT NULL, revision integer NOT NULL CHECK (revision>0),
  external_payout_id source_key, payment_status source_key,
  statement_time timestamptz NOT NULL, payment_time timestamptz,
  period_start date, period_end date,
  currency currency_code NOT NULL,
  settlement_amount money_value, revenue_amount money_value, fee_amount money_value,
  adjustment_amount money_value, net_sales_amount money_value, shipping_cost_amount money_value,
  details_verified boolean NOT NULL DEFAULT false,
  detail_count integer NOT NULL CHECK (detail_count>=0),
  shop_evidence text NOT NULL CHECK (shop_evidence IN ('SYNC_SCOPE','ORDER','PAYOUT','VERIFIED')),
  raw_record_id bigint NOT NULL REFERENCES integration.raw_records(id),
  observed_at timestamptz NOT NULL,
  published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  source_digest text NOT NULL CHECK (source_digest ~ '^[a-f0-9]{64}$'),
  UNIQUE(shop_pk,external_statement_id,revision),
  UNIQUE(id,currency),
  CHECK (period_end>=period_start),
  CHECK (observed_at<=published_at)
)""")
    op.execute("""CREATE INDEX stmt_shop_day ON settlement_statements(shop_pk,statement_time DESC)""")
    op.execute("""CREATE INDEX stmt_payout ON settlement_statements(shop_pk,external_payout_id)
  WHERE external_payout_id IS NOT NULL""")
    op.execute("""CREATE TABLE settlement_transactions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  statement_version_id bigint NOT NULL,
  external_transaction_id source_key NOT NULL, transaction_type source_key NOT NULL,
  external_order_id source_key, adjustment_order_id source_key, adjustment_id source_key,
  transaction_time timestamptz, order_created_at timestamptz,
  currency currency_code NOT NULL,
  raw_record_id bigint NOT NULL REFERENCES integration.raw_records(id),
  FOREIGN KEY(statement_version_id,currency) REFERENCES settlement_statements(id,currency),
  UNIQUE(statement_version_id,external_transaction_id),
  UNIQUE(id,currency)
)""")
    op.execute("""CREATE INDEX txn_order ON settlement_transactions(external_order_id,statement_version_id)
  WHERE external_order_id IS NOT NULL""")
    op.execute("""CREATE INDEX txn_adjust_order ON settlement_transactions(adjustment_order_id)
  WHERE adjustment_order_id IS NOT NULL""")
    op.execute("""CREATE TABLE component_types (
  component_code text PRIMARY KEY CHECK (component_code ~ '^[A-Z0-9_]+$'),
  source_field text NOT NULL UNIQUE, label_zh text NOT NULL,
  category text NOT NULL, amount_role text NOT NULL
    CHECK (amount_role IN ('NET','BRIDGE','DETAIL')),
  source_order smallint NOT NULL UNIQUE CHECK (source_order>=0),
  CHECK (component_code=upper(regexp_replace(source_field,'_amount$',''))),
  CHECK ((amount_role='NET')=(component_code='SETTLEMENT')),
  CHECK ((amount_role='BRIDGE')=(component_code IN ('REVENUE','FEE','ADJUSTMENT')))
)""")
    op.execute("""CREATE TABLE settlement_components (
  transaction_id bigint NOT NULL,
  component_code text NOT NULL REFERENCES component_types(component_code),
  amount money_value NOT NULL, currency currency_code NOT NULL,
  PRIMARY KEY(transaction_id,component_code),
  FOREIGN KEY(transaction_id,currency) REFERENCES settlement_transactions(id,currency)
)""")
    op.execute("""CREATE INDEX component_by_code ON settlement_components(component_code,transaction_id) INCLUDE (amount)""")
    op.execute("""COMMENT ON TABLE settlement_components IS '只存来源明确给出的金额，含显式零。禁止跨费用码直接相加。'""")
    op.execute("""COMMENT ON COLUMN settlement_statements.detail_count IS '当前抓取的明细数，完整性另看 details_verified。'""")
    op.execute("""COMMENT ON COLUMN settlement_statements.external_payout_id IS '平台原始引用。同店同编号动态匹配，允许打款晚到。'""")
    op.execute("""COMMENT ON COLUMN settlement_transactions.transaction_time IS '仅存上游真实交易时间，不用订单创建时间代填。'""")
    op.execute("""COMMENT ON COLUMN payouts.amount IS '平台打款金额，按打款币种记录。不能代表银行流水已到账。'""")
    op.execute("""INSERT INTO finance_next.component_types
(component_code,source_field,label_zh,category,amount_role,source_order) VALUES
('ACTUAL_RETURN_SHIPPING_FEE','actual_return_shipping_fee_amount','实际退件运费','物流履约','DETAIL',0),
('ACTUAL_SHIPPING_FEE','actual_shipping_fee_amount','实际运费','物流履约','DETAIL',1),
('ADJUSTMENT','adjustment_amount','调整金额','调整','BRIDGE',2),
('AFFILIATE_ADS_COMMISSION','affiliate_ads_commission_amount','联盟广告佣金','费用佣金','DETAIL',3),
('AFFILIATE_COMMISSION','affiliate_commission_amount','联盟佣金','费用佣金','DETAIL',4),
('AFFILIATE_COMMISSION_BEFORE_PIT','affiliate_commission_before_pit','税前联盟佣金','费用佣金','DETAIL',5),
('AFFILIATE_PARTNER_COMMISSION','affiliate_partner_commission_amount','联盟合伙人佣金','费用佣金','DETAIL',6),
('AFTER_SELLER_DISCOUNTS_SUBTOTAL','after_seller_discounts_subtotal_amount','卖家折扣后小计','收入','DETAIL',7),
('CUSTOMER_ORDER_REFUND','customer_order_refund_amount','客户订单退款','退款','DETAIL',8),
('CUSTOMER_PAID_SHIPPING_FEE','customer_paid_shipping_fee_amount','客户已付运费','物流履约','DETAIL',9),
('CUSTOMER_PAID_SHIPPING_FEE_REFUND','customer_paid_shipping_fee_refund_amount','客户已付运费退款','退款','DETAIL',10),
('CUSTOMER_PAYMENT','customer_payment_amount','买家支付金额','收入','DETAIL',11),
('CUSTOMER_REFUND','customer_refund_amount','客户退款','退款','DETAIL',12),
('CUSTOMER_SHIPPING_FEE','customer_shipping_fee_amount','客户应付运费','物流履约','DETAIL',13),
('CUSTOMER_SHIPPING_FEE_OFFSET','customer_shipping_fee_offset_amount','客户运费抵扣','物流履约','DETAIL',14),
('FBM_SHIPPING_COST','fbm_shipping_cost_amount','FBM 物流成本','物流履约','DETAIL',15),
('FBT_FULFILLMENT_FEE','fbt_fulfillment_fee_amount','FBT 履约费','物流履约','DETAIL',16),
('FBT_FULFILLMENT_FEE_REIMBURSEMENT','fbt_fulfillment_fee_reimbursement_amount','FBT 履约费补偿','物流履约','DETAIL',17),
('FBT_SHIPPING_COST','fbt_shipping_cost_amount','FBT 物流成本','物流履约','DETAIL',18),
('FEE','fee_amount','平台费用合计','费用佣金','BRIDGE',19),
('GROSS_SALES','gross_sales_amount','商品销售总额','收入','DETAIL',20),
('GROSS_SALES_REFUND','gross_sales_refund_amount','GMV 退款','退款','DETAIL',21),
('ISR_INCOME_TAX','isr_income_tax_amount','ISR 所得税','税费','DETAIL',22),
('IVA_VAT','iva_vat_amount','IVA 增值税','税费','DETAIL',23),
('NET_SALES','net_sales_amount','净销售额','收入','DETAIL',24),
('PIT','pit_amount','个人所得税','税费','DETAIL',25),
('PLATFORM_COMMISSION','platform_commission_amount','平台佣金','费用佣金','DETAIL',26),
('PLATFORM_DISCOUNT','platform_discount_amount','平台折扣','折扣','DETAIL',27),
('PLATFORM_DISCOUNT_REFUND','platform_discount_refund_amount','平台折扣退款','退款','DETAIL',28),
('PLATFORM_REFUND_SUBSIDY','platform_refund_subsidy_amount','平台退款补贴','退款','DETAIL',29),
('PLATFORM_SHIPPING_FEE_DISCOUNT','platform_shipping_fee_discount_amount','平台运费折扣','物流履约','DETAIL',30),
('PROMO_SHIPPING_INCENTIVE','promo_shipping_incentive_amount','促销运费激励','物流履约','DETAIL',31),
('REFERRAL_FEE','referral_fee_amount','推荐费','费用佣金','DETAIL',32),
('REFUND_ADMINISTRATION_FEE','refund_administration_fee_amount','退款管理费','退款','DETAIL',33),
('REFUND_SHIPPING_COST_DISCOUNT','refund_shipping_cost_discount_amount','退款物流成本折扣','退款','DETAIL',34),
('RETAIL_DELIVERY_FEE','retail_delivery_fee_amount','零售配送费','物流履约','DETAIL',35),
('RETAIL_DELIVERY_FEE_PAYMENT','retail_delivery_fee_payment_amount','零售配送费实付','物流履约','DETAIL',36),
('RETAIL_DELIVERY_FEE_REFUND','retail_delivery_fee_refund_amount','零售配送费退款','退款','DETAIL',37),
('RETURN_SHIPPING_FEE','return_shipping_fee_amount','退件运费','物流履约','DETAIL',38),
('REVENUE','revenue_amount','收入合计','收入','BRIDGE',39),
('SALES_TAX','sales_tax_amount','销售税','税费','DETAIL',40),
('SALES_TAX_PAYMENT','sales_tax_payment_amount','销售税实付','税费','DETAIL',41),
('SALES_TAX_REFUND','sales_tax_refund_amount','销售税退款','税费','DETAIL',42),
('SELLER_DISCOUNT','seller_discount_amount','卖家折扣','折扣','DETAIL',43),
('SELLER_DISCOUNT_REFUND','seller_discount_refund_amount','卖家折扣退款','退款','DETAIL',44),
('SETTLEMENT','settlement_amount','结算净额','结算','NET',45),
('SHIPPING_COST','shipping_cost_amount','物流成本','物流履约','DETAIL',46),
('SHIPPING_COST_DISCOUNT','shipping_cost_discount_amount','物流成本折扣','物流履约','DETAIL',47),
('SHIPPING_FEE','shipping_fee_amount','运费','物流履约','DETAIL',48),
('SHIPPING_FEE_SUBSIDY','shipping_fee_subsidy_amount','运费补贴','物流履约','DETAIL',49),
('SHIPPING_INSURANCE_FEE','shipping_insurance_fee_amount','运费保险','物流履约','DETAIL',50),
('SIGNATURE_CONFIRMATION_FEE','signature_confirmation_fee_amount','签收确认费','物流履约','DETAIL',51),
('TRANSACTION_FEE','transaction_fee_amount','交易费','费用佣金','DETAIL',52)""")
    op.execute("SET LOCAL search_path TO DEFAULT")


def downgrade() -> None:
    raise RuntimeError("Retain finance snapshots. Disable the parallel writer instead.")
