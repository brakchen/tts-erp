-- ============================================================================
-- tts-erp 测试基线 schema(base_schema.sql)
--
-- 用途:从零构建 tts_erp_test_template,使测试不再依赖生产库可达性
--       (CI / GitHub Actions / 干净开发机)。构建流程:
--         createdb tts_erp_test_template
--         psql -d tts_erp_test_template -f alembic/base_schema.sql
--         alembic upgrade head        # 应用本文件之后的增量迁移
--         python -m tts_erp_v2.accounts.cli sync-permissions
--
-- 来源:生产库 pg_dump --schema-only --no-owner --no-privileges(含 COMMENT ON)
--       (PostgreSQL 18.6),已剔除 \restrict / \unrestrict(兼容旧版 psql)。
-- 基线 alembic 版本:0085_device_devices_operator(见文件末尾 INSERT)
-- 生成日期:2026-12-01
--
-- 只含结构,不含任何业务数据与密钥。需要刷新基线时由运维重跑:
--   bash scripts/envsetup/dump-base-schema.sh
-- ============================================================================

--
-- PostgreSQL database dump
--

\restrict MJMYaogKnqBh6GS0eb0TLLOemU0VSGeRaXQh4HiVtNn4kPp0wcyI2uBoQ4LqAsF

-- Dumped from database version 18.6 (Debian 18.6-1.pgdg13+2)
-- Dumped by pg_dump version 18.6 (Debian 18.6-1.pgdg13+2)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: after_sales; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA after_sales;


--
-- Name: analytics; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA analytics;


--
-- Name: commerce; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA commerce;


--
-- Name: config; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA config;


--
-- Name: finance; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA finance;


--
-- Name: fulfillment; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA fulfillment;


--
-- Name: fx; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA fx;


--
-- Name: integration; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA integration;


--
-- Name: media; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA media;


--
-- Name: miaoshou; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA miaoshou;


--
-- Name: plugin; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA plugin;


--
-- Name: procurement; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA procurement;


--
-- Name: publishing; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA publishing;


--
-- Name: reporting; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA reporting;


--
-- Name: runninghub; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA runninghub;


--
-- Name: security; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA security;


--
-- Name: pg_stat_statements; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_stat_statements WITH SCHEMA public;


--
-- Name: EXTENSION pg_stat_statements; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pg_stat_statements IS 'track planning and execution statistics of all SQL statements executed';


--
-- Name: fn_touch_intercept_configs_updated_at(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_touch_intercept_configs_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $$;


--
-- Name: fn_touch_intercept_sync_cursors_updated_at(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_touch_intercept_sync_cursors_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $$;


--
-- Name: fn_touch_updated_at(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_touch_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  NEW.updated_at := clock_timestamp();
  RETURN NEW;
END;
$$;


--
-- Name: FUNCTION fn_touch_updated_at(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_touch_updated_at() IS 'BEFORE UPDATE trigger: 自动把 NEW.updated_at 设为 clock_timestamp()(真实当前时间,不是事务开始时间,所有 v2 表统一通过此函数维护最近一次修改时间,per ADR-0001)。';


--
-- Name: fn_immutable_video_publish_attempt_identity(); Type: FUNCTION; Schema: publishing; Owner: -
--

CREATE FUNCTION publishing.fn_immutable_video_publish_attempt_identity() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF NEW.task_id IS DISTINCT FROM OLD.task_id
               OR NEW.sequence_no IS DISTINCT FROM OLD.sequence_no
               OR NEW.kind IS DISTINCT FROM OLD.kind
               OR NEW.related_attempt_id IS DISTINCT FROM OLD.related_attempt_id
               OR NEW.artemis_session_id IS DISTINCT FROM OLD.artemis_session_id
               OR NEW.prompt_version IS DISTINCT FROM OLD.prompt_version
               OR NEW.prompt_snapshot IS DISTINCT FROM OLD.prompt_snapshot
               OR NEW.device_serial IS DISTINCT FROM OLD.device_serial
               OR NEW.device_path IS DISTINCT FROM OLD.device_path
               OR NEW.target_app_package IS DISTINCT FROM OLD.target_app_package
               OR NEW.artemis_profile IS DISTINCT FROM OLD.artemis_profile
               OR NEW.artemis_verification_level IS DISTINCT FROM OLD.artemis_verification_level THEN
                RAISE EXCEPTION
                    'video publish attempt identity fields are immutable'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END
        $$;


--
-- Name: fn_validate_video_publish_related_attempt(); Type: FUNCTION; Schema: publishing; Owner: -
--

CREATE FUNCTION publishing.fn_validate_video_publish_related_attempt() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        DECLARE related_task_id bigint;
        DECLARE related_kind text;
        BEGIN
            IF NEW.kind = 'verify' THEN
                SELECT task_id, kind INTO related_task_id, related_kind
                FROM publishing.video_publish_attempts
                WHERE id = NEW.related_attempt_id;
                IF related_task_id IS NULL
                   OR related_task_id <> NEW.task_id
                   OR related_kind <> 'publish' THEN
                    RAISE EXCEPTION
                        'verify related attempt must reference a publish attempt in the same task'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END
        $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: case_lines; Type: TABLE; Schema: after_sales; Owner: -
--

CREATE TABLE after_sales.case_lines (
    id bigint NOT NULL,
    case_id bigint NOT NULL,
    sales_order_line_id bigint NOT NULL,
    external_case_line_id text,
    quantity numeric(20,4),
    refund_amount numeric(20,4),
    currency text,
    should_replenish_stock boolean,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN case_lines.id; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.id IS '主键。';


--
-- Name: COLUMN case_lines.case_id; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.case_id IS '所属售后单;FK。';


--
-- Name: COLUMN case_lines.sales_order_line_id; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.sales_order_line_id IS '关联原始订单行;FK。';


--
-- Name: COLUMN case_lines.external_case_line_id; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.external_case_line_id IS '文本字段。';


--
-- Name: COLUMN case_lines.quantity; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.quantity IS '售后件数。';


--
-- Name: COLUMN case_lines.refund_amount; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.refund_amount IS '金额字段(numeric(20,4) 避免浮点,币种见 currency 列)。';


--
-- Name: COLUMN case_lines.currency; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.currency IS 'ISO 4217 货币代码(VND/USD/THB 等)。';


--
-- Name: COLUMN case_lines.should_replenish_stock; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.should_replenish_stock IS '布尔字段。';


--
-- Name: COLUMN case_lines.created_at; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.created_at IS '创建时间。';


--
-- Name: COLUMN case_lines.updated_at; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.case_lines.updated_at IS '最近修改。';


--
-- Name: case_lines_id_seq; Type: SEQUENCE; Schema: after_sales; Owner: -
--

ALTER TABLE after_sales.case_lines ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME after_sales.case_lines_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: cases; Type: TABLE; Schema: after_sales; Owner: -
--

CREATE TABLE after_sales.cases (
    id bigint NOT NULL,
    shop_pk bigint CONSTRAINT cases_channel_account_id_not_null NOT NULL,
    order_pk bigint CONSTRAINT cases_sales_order_id_not_null NOT NULL,
    external_case_id text NOT NULL,
    case_type text NOT NULL,
    status text,
    reason_code text,
    reason_text text,
    created_at_source timestamp with time zone,
    updated_at_source timestamp with time zone,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    refund_amount numeric(20,4),
    currency text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN cases.id; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.id IS '主键 bigint identity。';


--
-- Name: COLUMN cases.shop_pk; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.shop_pk IS '所属 TikTok shop;FK。';


--
-- Name: COLUMN cases.order_pk; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.order_pk IS '关联原始订单;FK(可空,可能售后单没关联订单)。';


--
-- Name: COLUMN cases.external_case_id; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.external_case_id IS 'TikTok 售后单 ID;联合 channel_account_id 唯一。';


--
-- Name: COLUMN cases.case_type; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.case_type IS '售后类型:REFUND / RETURN / EXCHANGE / COMPLAINT。';


--
-- Name: COLUMN cases.status; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.status IS '状态:OPEN / PROCESSING / CLOSED_APPROVED / CLOSED_REJECTED / CANCELLED。';


--
-- Name: COLUMN cases.reason_code; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.reason_code IS '文本字段。';


--
-- Name: COLUMN cases.reason_text; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.reason_text IS '文本描述/详情字段(free-form,长文本)。';


--
-- Name: COLUMN cases.created_at_source; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.created_at_source IS '时间戳字段。';


--
-- Name: COLUMN cases.updated_at_source; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.updated_at_source IS '时间戳字段。';


--
-- Name: COLUMN cases.raw_record_id; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.raw_record_id IS '关联 raw_records。';


--
-- Name: COLUMN cases.synced_at; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN cases.refund_amount; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.refund_amount IS '退款金额。';


--
-- Name: COLUMN cases.currency; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.currency IS '退款币种。';


--
-- Name: COLUMN cases.updated_at; Type: COMMENT; Schema: after_sales; Owner: -
--

COMMENT ON COLUMN after_sales.cases.updated_at IS '最近修改。';


--
-- Name: cases_id_seq; Type: SEQUENCE; Schema: after_sales; Owner: -
--

ALTER TABLE after_sales.cases ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME after_sales.cases_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: spu_deterioration_alerts; Type: TABLE; Schema: analytics; Owner: -
--

CREATE TABLE analytics.spu_deterioration_alerts (
    id bigint NOT NULL,
    shop_pk bigint NOT NULL,
    spu_pk bigint NOT NULL,
    anchor_date date NOT NULL,
    window_days smallint NOT NULL,
    layer text NOT NULL,
    severity text NOT NULL,
    state text NOT NULL,
    sample_status text NOT NULL,
    prior_roi numeric(24,12),
    current_roi numeric(24,12),
    roi_decline numeric(24,12),
    prior_net_profit_cny numeric(24,6),
    current_net_profit_cny numeric(24,6),
    net_profit_decline numeric(24,12),
    previous_spend_cny numeric(24,6),
    current_spend_cny numeric(24,6),
    previous_order_count integer,
    current_order_count integer,
    previous_ad_orders integer,
    current_ad_orders integer,
    effective_config_source text NOT NULL,
    effective_config_version integer,
    effective_config_updated_at timestamp with time zone,
    effective_config_updated_by text,
    config_payload_hash text NOT NULL,
    basis_calculated_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT spu_deterioration_alerts_layer_check CHECK ((layer = ANY (ARRAY['fast'::text, 'confirmation'::text]))),
    CONSTRAINT spu_deterioration_alerts_sample_status_check CHECK ((sample_status = ANY (ARRAY['sufficient'::text, 'sample_insufficient'::text, 'unavailable'::text]))),
    CONSTRAINT spu_deterioration_alerts_severity_check CHECK ((severity = ANY (ARRAY['none'::text, 'warning'::text, 'critical'::text]))),
    CONSTRAINT spu_deterioration_alerts_window_days_check CHECK ((window_days = ANY (ARRAY[1, 3, 7])))
);


--
-- Name: spu_deterioration_alerts_id_seq; Type: SEQUENCE; Schema: analytics; Owner: -
--

ALTER TABLE analytics.spu_deterioration_alerts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME analytics.spu_deterioration_alerts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: shops; Type: TABLE; Schema: commerce; Owner: -
--

CREATE TABLE commerce.shops (
    id bigint CONSTRAINT channel_accounts_id_not_null NOT NULL,
    platform text CONSTRAINT channel_accounts_platform_not_null NOT NULL,
    shop_id text CONSTRAINT channel_accounts_external_account_id_not_null NOT NULL,
    account_name text,
    region text,
    seller_type text,
    status text,
    credential_id bigint,
    source_updated_at timestamp with time zone,
    synced_at timestamp with time zone DEFAULT now() CONSTRAINT channel_accounts_synced_at_not_null NOT NULL,
    updated_at timestamp with time zone DEFAULT now() CONSTRAINT channel_accounts_updated_at_not_null NOT NULL,
    opened_date date,
    service_id text,
    shop_code text,
    discovered_at timestamp with time zone,
    plugin_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    shop_alias text
);


--
-- Name: COLUMN shops.id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.id IS '主键,系统内部 bigint identity。';


--
-- Name: COLUMN shops.platform; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.platform IS '渠道平台标识:''tiktok'' | ''miaoshou''(单表存所有平台,多未来)。';


--
-- Name: COLUMN shops.shop_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.shop_id IS 'TikTok shop_id(数字字符串)或 miaoshou licenseId;对外唯一。';


--
-- Name: COLUMN shops.account_name; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.account_name IS '店铺展示名(便于人工识别,不会用作程序逻辑)。';


--
-- Name: COLUMN shops.region; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.region IS '店铺地区代码:TikTok 是 ISO 国家码(VN/TH/PH 等),miaoshou 是空。';


--
-- Name: COLUMN shops.seller_type; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.seller_type IS 'TikTok 卖家类型:local / cross_border / mall / brand 等。';


--
-- Name: COLUMN shops.status; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.status IS '店铺授权/激活状态:active | suspended | closed;OAuth callback 时写入。';


--
-- Name: COLUMN shops.credential_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.credential_id IS '关联 integration.credentials;NULL 表示已解绑但历史订单保留。';


--
-- Name: COLUMN shops.source_updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.source_updated_at IS 'TikTok/miaoshou 上游 API 返回的最近一次店铺元信息更新时间。';


--
-- Name: COLUMN shops.synced_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.synced_at IS '本地 tts-erp 首次落地此账号记录的时间(INSERT 时赋值,不再变)。';


--
-- Name: COLUMN shops.updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.shops.updated_at IS '此行最近一次修改时间(BEFORE UPDATE trigger 自动维护,per ADR-0001)。';


--
-- Name: channel_accounts_id_seq; Type: SEQUENCE; Schema: commerce; Owner: -
--

ALTER TABLE commerce.shops ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME commerce.channel_accounts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: products_sku; Type: TABLE; Schema: commerce; Owner: -
--

CREATE TABLE commerce.products_sku (
    id bigint CONSTRAINT channel_product_variants_id_not_null NOT NULL,
    spu_pk bigint CONSTRAINT channel_product_variants_channel_product_id_not_null NOT NULL,
    sku_id text CONSTRAINT channel_product_variants_external_variant_id_not_null NOT NULL,
    seller_sku text,
    variant_name text,
    attributes jsonb,
    image_url text,
    status text,
    source_updated_at timestamp with time zone,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() CONSTRAINT channel_product_variants_synced_at_not_null NOT NULL,
    updated_at timestamp with time zone DEFAULT now() CONSTRAINT channel_product_variants_updated_at_not_null NOT NULL
);


--
-- Name: COLUMN products_sku.id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.id IS '主键,系统 bigint identity。';


--
-- Name: COLUMN products_sku.spu_pk; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.spu_pk IS '所属 SPU;FK 到 channel_products。';


--
-- Name: COLUMN products_sku.sku_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.sku_id IS 'TikTok SKU ID;联合 channel_product_id 唯一。';


--
-- Name: COLUMN products_sku.seller_sku; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.seller_sku IS '卖家自定义 SKU 编码(可空,平台可不填)。';


--
-- Name: COLUMN products_sku.variant_name; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.variant_name IS '变体名称(如 ''红色/M'');可空。';


--
-- Name: COLUMN products_sku.attributes; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.attributes IS '变体属性 JSON:颜色/尺码/材质等键值对;NULL 表示无属性。';


--
-- Name: COLUMN products_sku.image_url; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.image_url IS '变体图 URL;空字符串或 NULL 时回退到 SPU 主图。';


--
-- Name: COLUMN products_sku.status; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.status IS '变体上下架状态(同 SPU 状态)。';


--
-- Name: COLUMN products_sku.source_updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.source_updated_at IS 'TikTok 上游的 SKU 最近更新时间。';


--
-- Name: COLUMN products_sku.raw_record_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.raw_record_id IS '关联 raw_records,FK。';


--
-- Name: COLUMN products_sku.synced_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.synced_at IS '本地首次落地时间(INSERT 时赋值)。';


--
-- Name: COLUMN products_sku.updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_sku.updated_at IS '最近修改时间(trigger 自动维护)。';


--
-- Name: channel_product_variants_id_seq; Type: SEQUENCE; Schema: commerce; Owner: -
--

ALTER TABLE commerce.products_sku ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME commerce.channel_product_variants_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: products_spu; Type: TABLE; Schema: commerce; Owner: -
--

CREATE TABLE commerce.products_spu (
    id bigint CONSTRAINT channel_products_id_not_null NOT NULL,
    shop_pk bigint CONSTRAINT channel_products_channel_account_id_not_null NOT NULL,
    spu_id text CONSTRAINT channel_products_external_product_id_not_null NOT NULL,
    title text,
    category_id text,
    status text,
    main_image_url text,
    source_created_at timestamp with time zone,
    source_updated_at timestamp with time zone,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() CONSTRAINT channel_products_synced_at_not_null NOT NULL,
    updated_at timestamp with time zone DEFAULT now() CONSTRAINT channel_products_updated_at_not_null NOT NULL,
    mirror_object_key text
);


--
-- Name: COLUMN products_spu.id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.id IS '系统内部 bigint identity;外部用 external_product_id。';


--
-- Name: COLUMN products_spu.shop_pk; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.shop_pk IS '所属 TikTok shop;FK 到 channel_accounts。';


--
-- Name: COLUMN products_spu.spu_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.spu_id IS 'TikTok SPU ID(数字字符串),跟 channel_account_id 联合唯一。';


--
-- Name: COLUMN products_spu.title; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.title IS '商品标题(可能含 unicode / 多语言 / emoji;长度不限制)。';


--
-- Name: COLUMN products_spu.category_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.category_id IS 'TikTok 商品类目 ID(数字字符串);用于类目过滤 / 类目属性补全。';


--
-- Name: COLUMN products_spu.status; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.status IS '商品上下架状态:available / unavailable / draft / deleted;由 TikTok 决定。';


--
-- Name: COLUMN products_spu.main_image_url; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.main_image_url IS '商品主图 URL(TikTok CDN,带签名 token,会过期)。';


--
-- Name: COLUMN products_spu.source_created_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.source_created_at IS 'TikTok 上游的 SPU 创建时间(店铺侧首次上架时间)。';


--
-- Name: COLUMN products_spu.source_updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.source_updated_at IS 'TikTok 上游的 SPU 最近一次更新时间(标题/价格/状态变化等)。';


--
-- Name: COLUMN products_spu.raw_record_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.raw_record_id IS '关联 integration.raw_records(此行由哪条上游 API 响应解析得到);FK 关联。';


--
-- Name: COLUMN products_spu.synced_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.synced_at IS '本地 tts-erp 首次落地此 SPU 的时间(INSERT 时赋值)。';


--
-- Name: COLUMN products_spu.updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.products_spu.updated_at IS '此行最近一次修改时间(trigger 自动维护,per ADR-0001)。';


--
-- Name: channel_products_id_seq; Type: SEQUENCE; Schema: commerce; Owner: -
--

ALTER TABLE commerce.products_spu ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME commerce.channel_products_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sales_order_line_price_observations; Type: TABLE; Schema: commerce; Owner: -
--

CREATE TABLE commerce.sales_order_line_price_observations (
    id bigint NOT NULL,
    shop_pk bigint NOT NULL,
    order_pk bigint NOT NULL,
    external_line_id text NOT NULL,
    raw_record_id bigint NOT NULL,
    source_endpoint text NOT NULL,
    source_payload_hash text CONSTRAINT sales_order_line_price_observation_source_payload_hash_not_null NOT NULL,
    semantic_observation_hash text CONSTRAINT sales_order_line_price_obser_semantic_observation_hash_not_null NOT NULL,
    source_order_version_at timestamp with time zone,
    source_captured_at timestamp with time zone NOT NULL,
    spu_pk bigint,
    raw_quantity numeric(20,8),
    effective_quantity numeric(20,8),
    quantity_status text NOT NULL,
    line_status_raw text,
    parent_payment_status text CONSTRAINT sales_order_line_price_observati_parent_payment_status_not_null NOT NULL,
    gift_status text NOT NULL,
    original_price_native numeric(28,10),
    paid_price_native numeric(28,10),
    currency text,
    original_price_status text CONSTRAINT sales_order_line_price_observati_original_price_status_not_null NOT NULL,
    paid_price_status text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_solpo_effective_quantity_positive CHECK (((effective_quantity IS NULL) OR (effective_quantity > (0)::numeric))),
    CONSTRAINT ck_solpo_original_price_nonnegative CHECK (((original_price_native IS NULL) OR (original_price_native >= (0)::numeric))),
    CONSTRAINT ck_solpo_paid_price_nonnegative CHECK (((paid_price_native IS NULL) OR (paid_price_native >= (0)::numeric))),
    CONSTRAINT ck_solpo_source_endpoint CHECK ((source_endpoint = ANY (ARRAY['ORDER_SEARCH'::text, 'ORDER_DETAIL'::text])))
);


--
-- Name: sales_order_line_price_observations_id_seq; Type: SEQUENCE; Schema: commerce; Owner: -
--

ALTER TABLE commerce.sales_order_line_price_observations ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME commerce.sales_order_line_price_observations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sales_order_lines; Type: TABLE; Schema: commerce; Owner: -
--

CREATE TABLE commerce.sales_order_lines (
    id bigint NOT NULL,
    order_pk bigint CONSTRAINT sales_order_lines_sales_order_id_not_null NOT NULL,
    external_line_id text NOT NULL,
    spu_pk bigint,
    sku_pk bigint,
    external_product_id_snapshot text,
    external_variant_id_snapshot text,
    product_name_snapshot text,
    variant_name_snapshot text,
    image_url_snapshot text,
    quantity numeric(20,4),
    unit_price numeric(20,4),
    currency text,
    line_status text,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN sales_order_lines.id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.id IS '主键,系统 bigint identity。';


--
-- Name: COLUMN sales_order_lines.order_pk; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.order_pk IS '所属订单头;FK 到 sales_orders。';


--
-- Name: COLUMN sales_order_lines.external_line_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.external_line_id IS 'TikTok 订单行 ID;联合 sales_order_id 唯一。';


--
-- Name: COLUMN sales_order_lines.spu_pk; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.spu_pk IS '关联的 SPU;FK,**nullable** — 产品未同步时行先到,后补。';


--
-- Name: COLUMN sales_order_lines.sku_pk; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.sku_pk IS '关联的 SKU;FK,可空(同上)。';


--
-- Name: COLUMN sales_order_lines.external_product_id_snapshot; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.external_product_id_snapshot IS '下单时 TikTok SPU ID 的快照(产品被删除后仍可溯源)。';


--
-- Name: COLUMN sales_order_lines.external_variant_id_snapshot; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.external_variant_id_snapshot IS '下单时 TikTok SKU ID 的快照。';


--
-- Name: COLUMN sales_order_lines.product_name_snapshot; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.product_name_snapshot IS '下单时商品名称快照(防止后改商品标题后历史失真)。';


--
-- Name: COLUMN sales_order_lines.variant_name_snapshot; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.variant_name_snapshot IS '下单时变体名称快照。';


--
-- Name: COLUMN sales_order_lines.image_url_snapshot; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.image_url_snapshot IS '下单时商品图快照。';


--
-- Name: COLUMN sales_order_lines.quantity; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.quantity IS '购买件数,numeric(20,4) 兼容小数(如 0.5 公斤)。';


--
-- Name: COLUMN sales_order_lines.unit_price; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.unit_price IS '下单单价(原始货币,未含优惠/税)。';


--
-- Name: COLUMN sales_order_lines.currency; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.currency IS 'ISO 4217 货币代码(可能与订单头不同,如跨境多币种)。';


--
-- Name: COLUMN sales_order_lines.line_status; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.line_status IS '订单行状态:NORMAL / CANCELLED / RETURNED。';


--
-- Name: COLUMN sales_order_lines.raw_record_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.raw_record_id IS '关联 raw_records,FK。';


--
-- Name: COLUMN sales_order_lines.synced_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.synced_at IS '本地首次入库时间(INSERT 时赋值)。';


--
-- Name: COLUMN sales_order_lines.updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_order_lines.updated_at IS '最近一次修改时间(trigger 自动维护)。';


--
-- Name: sales_order_lines_id_seq; Type: SEQUENCE; Schema: commerce; Owner: -
--

ALTER TABLE commerce.sales_order_lines ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME commerce.sales_order_lines_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sales_orders; Type: TABLE; Schema: commerce; Owner: -
--

CREATE TABLE commerce.sales_orders (
    id bigint NOT NULL,
    shop_pk bigint CONSTRAINT sales_orders_channel_account_id_not_null NOT NULL,
    order_id text CONSTRAINT sales_orders_external_order_id_not_null NOT NULL,
    status text,
    currency text,
    payment_amount numeric(20,4),
    total_amount numeric(20,4),
    fulfillment_type text,
    order_time timestamp with time zone,
    order_modify_time timestamp with time zone,
    paid_at timestamp with time zone,
    shipped_at timestamp with time zone,
    delivered_at timestamp with time zone,
    cancelled_at timestamp with time zone,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN sales_orders.id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.id IS '系统内部主键 bigint identity。';


--
-- Name: COLUMN sales_orders.shop_pk; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.shop_pk IS '所属 TikTok shop;FK。';


--
-- Name: COLUMN sales_orders.order_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.order_id IS 'TikTok 订单 ID;联合 channel_account_id 唯一。';


--
-- Name: COLUMN sales_orders.status; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.status IS '订单状态(枚举):AWAITING_SHIPMENT / AWAITING_COLLECTION / IN_TRANSIT / DELIVERED / COMPLETED / CANCELLED。';


--
-- Name: COLUMN sales_orders.currency; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.currency IS 'ISO 4217 货币代码:VND / THB / PHP / USD 等。';


--
-- Name: COLUMN sales_orders.payment_amount; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.payment_amount IS '买家实付金额(含运费,不含优惠);numeric(20,4) 避免浮点。';


--
-- Name: COLUMN sales_orders.total_amount; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.total_amount IS '订单总金额(payment + 平台优惠 + 折扣);通常 = payment_amount 但可能有差异。';


--
-- Name: COLUMN sales_orders.fulfillment_type; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.fulfillment_type IS '履约方式:TikTok shipping / seller shipping / cross_border。';


--
-- Name: COLUMN sales_orders.order_time; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.order_time IS 'TikTok 上游订单创建时间(买家下单时刻)。';


--
-- Name: COLUMN sales_orders.order_modify_time; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.order_modify_time IS 'TikTok 上游订单最近一次状态/字段变化时间。';


--
-- Name: COLUMN sales_orders.paid_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.paid_at IS '买家付款完成时间(关键 SLA 指标)。';


--
-- Name: COLUMN sales_orders.shipped_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.shipped_at IS '包裹出库时间(用于计算物流时效)。';


--
-- Name: COLUMN sales_orders.delivered_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.delivered_at IS '签收完成时间。';


--
-- Name: COLUMN sales_orders.cancelled_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.cancelled_at IS '取消时间(可与 status=CANCELLED 一起用作 SLA 分析)。';


--
-- Name: COLUMN sales_orders.raw_record_id; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.raw_record_id IS '关联 raw_records,FK。';


--
-- Name: COLUMN sales_orders.synced_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.synced_at IS '本地首次入库时间(INSERT 时赋值,UPDATE 不再变 — per ADR-0001 §2.1)。';


--
-- Name: COLUMN sales_orders.updated_at; Type: COMMENT; Schema: commerce; Owner: -
--

COMMENT ON COLUMN commerce.sales_orders.updated_at IS '此订单最近一次修改时间(trigger 自动维护,反映 sync 实际活跃度)。';


--
-- Name: sales_orders_id_seq; Type: SEQUENCE; Schema: commerce; Owner: -
--

ALTER TABLE commerce.sales_orders ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME commerce.sales_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: enum_map; Type: TABLE; Schema: config; Owner: -
--

CREATE TABLE config.enum_map (
    id integer NOT NULL,
    enum_type character varying(64) NOT NULL,
    enum_value character varying(128) NOT NULL,
    label_zh character varying(256) NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE enum_map; Type: COMMENT; Schema: config; Owner: -
--

COMMENT ON TABLE config.enum_map IS 'SPU ROI 钻取面板枚举值中文化映射表';


--
-- Name: COLUMN enum_map.enum_type; Type: COMMENT; Schema: config; Owner: -
--

COMMENT ON COLUMN config.enum_map.enum_type IS '枚举分类：order_status/case_type/case_status/settle_component/cost_source/shipment_status/column_header';


--
-- Name: COLUMN enum_map.enum_value; Type: COMMENT; Schema: config; Owner: -
--

COMMENT ON COLUMN config.enum_map.enum_value IS '原始英文枚举值';


--
-- Name: COLUMN enum_map.label_zh; Type: COMMENT; Schema: config; Owner: -
--

COMMENT ON COLUMN config.enum_map.label_zh IS '中文显示标签';


--
-- Name: enum_map_id_seq; Type: SEQUENCE; Schema: config; Owner: -
--

CREATE SEQUENCE config.enum_map_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: enum_map_id_seq; Type: SEQUENCE OWNED BY; Schema: config; Owner: -
--

ALTER SEQUENCE config.enum_map_id_seq OWNED BY config.enum_map.id;


--
-- Name: runtime_config_items; Type: TABLE; Schema: config; Owner: -
--

CREATE TABLE config.runtime_config_items (
    config_key character varying(128) NOT NULL,
    display_name character varying(256) NOT NULL,
    json_schema jsonb NOT NULL,
    draft_payload jsonb,
    draft_rollout jsonb DEFAULT '[]'::jsonb NOT NULL,
    draft_version integer DEFAULT 0 NOT NULL,
    published_version integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    retired_at timestamp with time zone,
    retired_by character varying(128),
    CONSTRAINT ck_runtime_config_draft_version_nonnegative CHECK ((draft_version >= 0)),
    CONSTRAINT ck_runtime_config_published_version_positive CHECK (((published_version IS NULL) OR (published_version > 0)))
);


--
-- Name: runtime_config_revisions; Type: TABLE; Schema: config; Owner: -
--

CREATE TABLE config.runtime_config_revisions (
    id bigint NOT NULL,
    config_key character varying(128) NOT NULL,
    version integer NOT NULL,
    payload jsonb NOT NULL,
    rollout jsonb DEFAULT '[]'::jsonb NOT NULL,
    comment text,
    created_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_runtime_config_revision_positive CHECK ((version > 0))
);


--
-- Name: runtime_config_revisions_id_seq; Type: SEQUENCE; Schema: config; Owner: -
--

CREATE SEQUENCE config.runtime_config_revisions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: runtime_config_revisions_id_seq; Type: SEQUENCE OWNED BY; Schema: config; Owner: -
--

ALTER SEQUENCE config.runtime_config_revisions_id_seq OWNED BY config.runtime_config_revisions.id;


--
-- Name: runtime_config_secrets; Type: TABLE; Schema: config; Owner: -
--

CREATE TABLE config.runtime_config_secrets (
    name character varying(128) NOT NULL,
    encrypted_value bytea NOT NULL,
    fingerprint character varying(32) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    retired_at timestamp with time zone,
    retired_by character varying(128)
);


--
-- Name: payouts; Type: TABLE; Schema: finance; Owner: -
--

CREATE TABLE finance.payouts (
    id bigint NOT NULL,
    shop_pk bigint CONSTRAINT payouts_channel_account_id_not_null NOT NULL,
    external_payout_id text NOT NULL,
    status text,
    currency text,
    amount numeric(20,4),
    source_created_at timestamp with time zone,
    source_updated_at timestamp with time zone,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN payouts.id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.id IS '主键。';


--
-- Name: COLUMN payouts.shop_pk; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.shop_pk IS '所属 TikTok shop;FK。';


--
-- Name: COLUMN payouts.external_payout_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.external_payout_id IS 'TikTok 打款单号;联合 channel_account_id 唯一。';


--
-- Name: COLUMN payouts.status; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.status IS '状态:PENDING / PAID / FAILED。';


--
-- Name: COLUMN payouts.currency; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.currency IS '币种。';


--
-- Name: COLUMN payouts.amount; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.amount IS '打款总金额。';


--
-- Name: COLUMN payouts.source_created_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.source_created_at IS '时间戳字段(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN payouts.source_updated_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.source_updated_at IS '时间戳字段(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN payouts.raw_record_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.raw_record_id IS '关联 raw_records。';


--
-- Name: COLUMN payouts.synced_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN payouts.updated_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.payouts.updated_at IS '最近修改。';


--
-- Name: payouts_id_seq; Type: SEQUENCE; Schema: finance; Owner: -
--

ALTER TABLE finance.payouts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME finance.payouts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: settlement_components; Type: TABLE; Schema: finance; Owner: -
--

CREATE TABLE finance.settlement_components (
    id bigint NOT NULL,
    transaction_id bigint NOT NULL,
    component_code text NOT NULL,
    amount numeric(20,4) NOT NULL,
    currency text NOT NULL,
    source_order integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN settlement_components.id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.id IS '主键。';


--
-- Name: COLUMN settlement_components.transaction_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.transaction_id IS '外键,引用 transaction.id(级联策略见 ALTER TABLE) NOT NULL。';


--
-- Name: COLUMN settlement_components.component_code; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.component_code IS '文本字段 NOT NULL。';


--
-- Name: COLUMN settlement_components.amount; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.amount IS '金额(可正可负)。';


--
-- Name: COLUMN settlement_components.currency; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.currency IS '币种。';


--
-- Name: COLUMN settlement_components.source_order; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.source_order IS '整数字段。';


--
-- Name: COLUMN settlement_components.created_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.created_at IS '创建时间。';


--
-- Name: COLUMN settlement_components.updated_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_components.updated_at IS '最近修改。';


--
-- Name: settlement_components_id_seq; Type: SEQUENCE; Schema: finance; Owner: -
--

ALTER TABLE finance.settlement_components ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME finance.settlement_components_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: settlement_statements; Type: TABLE; Schema: finance; Owner: -
--

CREATE TABLE finance.settlement_statements (
    id bigint NOT NULL,
    payout_id bigint,
    external_statement_id text NOT NULL,
    statement_time timestamp with time zone,
    period_start date,
    period_end date,
    currency text,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN settlement_statements.id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.id IS '主键。';


--
-- Name: COLUMN settlement_statements.payout_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.payout_id IS '外键,引用 payout.id(级联策略见 ALTER TABLE) NOT NULL。';


--
-- Name: COLUMN settlement_statements.external_statement_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.external_statement_id IS 'TikTok 结算单号。';


--
-- Name: COLUMN settlement_statements.statement_time; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.statement_time IS '时间戳字段(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN settlement_statements.period_start; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.period_start IS '结算周期开始(包含)。';


--
-- Name: COLUMN settlement_statements.period_end; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.period_end IS '结算周期结束(包含)。';


--
-- Name: COLUMN settlement_statements.currency; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.currency IS '币种。';


--
-- Name: COLUMN settlement_statements.raw_record_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.raw_record_id IS '关联 raw_records。';


--
-- Name: COLUMN settlement_statements.synced_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN settlement_statements.updated_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_statements.updated_at IS '最近修改。';


--
-- Name: settlement_statements_id_seq; Type: SEQUENCE; Schema: finance; Owner: -
--

ALTER TABLE finance.settlement_statements ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME finance.settlement_statements_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: settlement_transactions; Type: TABLE; Schema: finance; Owner: -
--

CREATE TABLE finance.settlement_transactions (
    id bigint NOT NULL,
    settlement_statement_id bigint NOT NULL,
    external_transaction_id text NOT NULL,
    order_pk bigint,
    sales_order_line_id bigint,
    after_sales_case_id bigint,
    transaction_time timestamp with time zone,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN settlement_transactions.id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.id IS '主键。';


--
-- Name: COLUMN settlement_transactions.settlement_statement_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.settlement_statement_id IS '所属结算单;FK。';


--
-- Name: COLUMN settlement_transactions.external_transaction_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.external_transaction_id IS 'TikTok 结算明细号。';


--
-- Name: COLUMN settlement_transactions.order_pk; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.order_pk IS '关联订单;FK,SET NULL(订单删除保留结算)。';


--
-- Name: COLUMN settlement_transactions.sales_order_line_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.sales_order_line_id IS '外键,引用 sales_order_line.id(级联策略见 ALTER TABLE)。';


--
-- Name: COLUMN settlement_transactions.after_sales_case_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.after_sales_case_id IS '外键,引用 after_sales_case.id(级联策略见 ALTER TABLE)。';


--
-- Name: COLUMN settlement_transactions.transaction_time; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.transaction_time IS '时间戳字段(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN settlement_transactions.raw_record_id; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.raw_record_id IS '关联 raw_records。';


--
-- Name: COLUMN settlement_transactions.synced_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN settlement_transactions.updated_at; Type: COMMENT; Schema: finance; Owner: -
--

COMMENT ON COLUMN finance.settlement_transactions.updated_at IS '最近修改。';


--
-- Name: settlement_transactions_id_seq; Type: SEQUENCE; Schema: finance; Owner: -
--

ALTER TABLE finance.settlement_transactions ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME finance.settlement_transactions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: shipments; Type: TABLE; Schema: fulfillment; Owner: -
--

CREATE TABLE fulfillment.shipments (
    id bigint NOT NULL,
    order_pk bigint CONSTRAINT shipments_sales_order_id_not_null NOT NULL,
    external_package_id text NOT NULL,
    tracking_number text,
    provider_id text,
    provider_name text,
    status text,
    shipped_at timestamp with time zone,
    delivered_at timestamp with time zone,
    raw_record_id bigint,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN shipments.id; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.id IS '主键。';


--
-- Name: COLUMN shipments.order_pk; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.order_pk IS '关联订单;FK。';


--
-- Name: COLUMN shipments.external_package_id; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.external_package_id IS '文本字段 NOT NULL。';


--
-- Name: COLUMN shipments.tracking_number; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.tracking_number IS '物流单号(由 carrier 分配,可能 NULL = 还没发货)。';


--
-- Name: COLUMN shipments.provider_id; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.provider_id IS '外键,引用 provider.id(级联策略见 ALTER TABLE)。';


--
-- Name: COLUMN shipments.provider_name; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.provider_name IS '文本字段。';


--
-- Name: COLUMN shipments.status; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.status IS '运单状态:CREATED / PICKED_UP / IN_TRANSIT / DELIVERED / EXCEPTION / RETURNED。';


--
-- Name: COLUMN shipments.shipped_at; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.shipped_at IS '出库时间。';


--
-- Name: COLUMN shipments.delivered_at; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.delivered_at IS '签收时间(可能 NULL)。';


--
-- Name: COLUMN shipments.raw_record_id; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.raw_record_id IS '关联 raw_records。';


--
-- Name: COLUMN shipments.synced_at; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN shipments.updated_at; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.shipments.updated_at IS '最近修改。';


--
-- Name: shipments_id_seq; Type: SEQUENCE; Schema: fulfillment; Owner: -
--

ALTER TABLE fulfillment.shipments ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME fulfillment.shipments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tracking_events; Type: TABLE; Schema: fulfillment; Owner: -
--

CREATE TABLE fulfillment.tracking_events (
    id bigint NOT NULL,
    shipment_id bigint NOT NULL,
    external_event_key text NOT NULL,
    action_code integer,
    event_at timestamp with time zone,
    description text,
    location text,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN tracking_events.id; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.id IS '主键。';


--
-- Name: COLUMN tracking_events.shipment_id; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.shipment_id IS '所属运单;FK。';


--
-- Name: COLUMN tracking_events.external_event_key; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.external_event_key IS '文本字段 NOT NULL。';


--
-- Name: COLUMN tracking_events.action_code; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.action_code IS '整数字段。';


--
-- Name: COLUMN tracking_events.event_at; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.event_at IS '时间戳字段(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN tracking_events.description; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.description IS '事件描述(自由文本)。';


--
-- Name: COLUMN tracking_events.location; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.location IS '事件发生地点(自由文本,如 ''深圳宝安转运中心'')。';


--
-- Name: COLUMN tracking_events.synced_at; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN tracking_events.updated_at; Type: COMMENT; Schema: fulfillment; Owner: -
--

COMMENT ON COLUMN fulfillment.tracking_events.updated_at IS '最近修改。';


--
-- Name: tracking_events_id_seq; Type: SEQUENCE; Schema: fulfillment; Owner: -
--

ALTER TABLE fulfillment.tracking_events ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME fulfillment.tracking_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: exchange_rate_snapshots; Type: TABLE; Schema: fx; Owner: -
--

CREATE TABLE fx.exchange_rate_snapshots (
    id bigint NOT NULL,
    base_code text NOT NULL,
    upstream_last_update timestamp with time zone NOT NULL,
    next_update_at timestamp with time zone,
    fetched_at timestamp with time zone DEFAULT now() NOT NULL,
    rates_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: exchange_rate_snapshots_id_seq; Type: SEQUENCE; Schema: fx; Owner: -
--

ALTER TABLE fx.exchange_rate_snapshots ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME fx.exchange_rate_snapshots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: exchange_rates; Type: TABLE; Schema: fx; Owner: -
--

CREATE TABLE fx.exchange_rates (
    id bigint NOT NULL,
    snapshot_id bigint NOT NULL,
    base_code text NOT NULL,
    target_code text NOT NULL,
    rate numeric(20,8) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: exchange_rates_id_seq; Type: SEQUENCE; Schema: fx; Owner: -
--

ALTER TABLE fx.exchange_rates ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME fx.exchange_rates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: credentials; Type: TABLE; Schema: integration; Owner: -
--

CREATE TABLE integration.credentials (
    id bigint NOT NULL,
    provider text NOT NULL,
    external_account_id text NOT NULL,
    account_label text,
    ciphertext bytea NOT NULL,
    expires_at timestamp with time zone,
    granted_scopes jsonb,
    company_secret_ciphertext bytea,
    extra jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    service_id text
);


--
-- Name: COLUMN credentials.id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.id IS '主键 bigint identity。';


--
-- Name: COLUMN credentials.provider; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.provider IS 'OAuth 提供方:''tiktok'' | ''miaoshou''。';


--
-- Name: COLUMN credentials.external_account_id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.external_account_id IS 'TikTok shop_id 或 miaoshou licenseId;联合 provider 唯一。';


--
-- Name: COLUMN credentials.account_label; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.account_label IS '人工可读标签(如 ''VN 旗舰店'');仅展示用,不影响逻辑。';


--
-- Name: COLUMN credentials.ciphertext; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.ciphertext IS 'Fernet 加密的 access_token;密文,plaintext 只在 process memory(per AGENTS.md §4)。';


--
-- Name: COLUMN credentials.expires_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.expires_at IS 'access_token 过期时间(ISO 8601);null 表示永不过期或未指定。';


--
-- Name: COLUMN credentials.granted_scopes; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.granted_scopes IS '授权 scope 列表(仅 TikTok):[''product.write'' 等]。';


--
-- Name: COLUMN credentials.company_secret_ciphertext; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.company_secret_ciphertext IS 'Miaoshou companySecret 的 Fernet 密文(仅 miaoshou 用)。';


--
-- Name: COLUMN credentials.extra; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.extra IS '平台特定扩展字段(Miaoshou license meta、TikTok 店铺元信息等),JSON 灵活存。';


--
-- Name: COLUMN credentials.created_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.created_at IS '凭证首次入库时间(insert 时赋值,等同首次 OAuth callback 成功时间)。';


--
-- Name: COLUMN credentials.updated_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.credentials.updated_at IS '凭证最近一次更新(token 刷新 / scope 重授权);trigger 自动维护。';


--
-- Name: credentials_id_seq; Type: SEQUENCE; Schema: integration; Owner: -
--

ALTER TABLE integration.credentials ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME integration.credentials_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: oauth_states; Type: TABLE; Schema: integration; Owner: -
--

CREATE TABLE integration.oauth_states (
    id bigint NOT NULL,
    provider text NOT NULL,
    state_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    extra jsonb
);


--
-- Name: oauth_states_id_seq; Type: SEQUENCE; Schema: integration; Owner: -
--

ALTER TABLE integration.oauth_states ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME integration.oauth_states_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: raw_records; Type: TABLE; Schema: integration; Owner: -
--

CREATE TABLE integration.raw_records (
    id bigint NOT NULL,
    credential_id bigint,
    endpoint text NOT NULL,
    external_id text,
    captured_at timestamp with time zone DEFAULT now() NOT NULL,
    payload jsonb NOT NULL,
    payload_hash character varying(64),
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN raw_records.id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.id IS '主键 bigint identity,所有规范化表的外键指向此 id。';


--
-- Name: COLUMN raw_records.credential_id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.credential_id IS '关联 credentials.id;FK;**use_alter=True** 因为凭证可能延迟插入。';


--
-- Name: COLUMN raw_records.endpoint; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.endpoint IS '上游 API 端点路径(如 ''tiktok.order.search'');用于查询和路由。';


--
-- Name: COLUMN raw_records.external_id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.external_id IS '上游资源 ID(订单 ID / 商品 ID);用 payload_hash 兜底(上游可能不返回 ID)。';


--
-- Name: COLUMN raw_records.captured_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.captured_at IS 'Chrome 扩展 / sync worker 抓取上游 response 的时刻(应用本地时钟)。';


--
-- Name: COLUMN raw_records.payload; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.payload IS '上游 API 完整 JSON 响应(jsonb 原样存,server 不做字段过滤 — per dump-architecture)。';


--
-- Name: COLUMN raw_records.payload_hash; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.payload_hash IS 'payload 的 sha256 哈希(64 字符 hex),用于幂等去重。';


--
-- Name: COLUMN raw_records.synced_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.synced_at IS '本地入库时刻(由 trigger/maintain 维护,主要供 ORM 使用)。';


--
-- Name: COLUMN raw_records.updated_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.raw_records.updated_at IS '最近一次访问/重写时间(trigger 自动维护)。';


--
-- Name: raw_records_id_seq; Type: SEQUENCE; Schema: integration; Owner: -
--

ALTER TABLE integration.raw_records ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME integration.raw_records_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sync_cursors; Type: TABLE; Schema: integration; Owner: -
--

CREATE TABLE integration.sync_cursors (
    id bigint NOT NULL,
    job_name text NOT NULL,
    scope text NOT NULL,
    cursor_value text,
    cursor_epoch_ms bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN sync_cursors.id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_cursors.id IS '主键 bigint identity。';


--
-- Name: COLUMN sync_cursors.job_name; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_cursors.job_name IS '作业名(同 sync_jobs.job_name 命名)。';


--
-- Name: COLUMN sync_cursors.scope; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_cursors.scope IS '游标作用域:通常是 shop_id,某些作业用 ''all'' / ''daily'' 等聚合 key。';


--
-- Name: COLUMN sync_cursors.cursor_value; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_cursors.cursor_value IS '字符串类型游标(API 文档指明的 opaque token / next_page_url);空表示首次。';


--
-- Name: COLUMN sync_cursors.cursor_epoch_ms; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_cursors.cursor_epoch_ms IS '数值类型游标(通常 = 上次 max(source_updated_at) epoch ms);用于增量同步。';


--
-- Name: COLUMN sync_cursors.updated_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_cursors.updated_at IS '游标最近一次推进时间(注意:per ADR-0001 §3.2 现状,旧 schema 此字段只在 INSERT 写;本次加 trigger 后会变正确)。';


--
-- Name: COLUMN sync_cursors.created_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_cursors.created_at IS '游标行创建时间(通常是该 (job, scope) 首次 sync 的时刻)。';


--
-- Name: sync_cursors_id_seq; Type: SEQUENCE; Schema: integration; Owner: -
--

ALTER TABLE integration.sync_cursors ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME integration.sync_cursors_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sync_issues; Type: TABLE; Schema: integration; Owner: -
--

CREATE TABLE integration.sync_issues (
    id bigint NOT NULL,
    job_name text NOT NULL,
    issue_type text NOT NULL,
    external_id text,
    details jsonb,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN sync_issues.id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.id IS '主键 bigint identity。';


--
-- Name: COLUMN sync_issues.job_name; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.job_name IS '出 issue 的作业名(同 sync_jobs.job_name)。';


--
-- Name: COLUMN sync_issues.issue_type; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.issue_type IS 'issue 类型枚举:TOKEN_REFRESH_FAILED / STATEMENT_PAYMENT_ID_MISSING / UNKNOWN_ORDER / SCHEMA_INVALID 等。';


--
-- Name: COLUMN sync_issues.external_id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.external_id IS '上游资源 ID(如缺失 payment_id 的 statement_id);null 表示作业级 issue。';


--
-- Name: COLUMN sync_issues.details; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.details IS 'issue 详情 JSON(payload 截断、错误码、上游响应等,便于排障)。';


--
-- Name: COLUMN sync_issues.detected_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.detected_at IS '检测到 issue 的时间(第一次出现时刻)。';


--
-- Name: COLUMN sync_issues.resolved_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.resolved_at IS '解决时间(同 issue_type 重新跑且不再出现的时刻);null = 未解决。';


--
-- Name: COLUMN sync_issues.created_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.created_at IS '行创建时间(通常 = detected_at 第一次)。';


--
-- Name: COLUMN sync_issues.updated_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_issues.updated_at IS '最近一次状态变化时间(新建或解决时刷新,trigger 自动维护)。';


--
-- Name: sync_issues_id_seq; Type: SEQUENCE; Schema: integration; Owner: -
--

ALTER TABLE integration.sync_issues ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME integration.sync_issues_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sync_jobs; Type: TABLE; Schema: integration; Owner: -
--

CREATE TABLE integration.sync_jobs (
    id bigint NOT NULL,
    job_name text NOT NULL,
    credential_id bigint,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    status text DEFAULT 'running'::text NOT NULL,
    rows_total integer DEFAULT 0 NOT NULL,
    rows_inserted integer DEFAULT 0 NOT NULL,
    rows_updated integer DEFAULT 0 NOT NULL,
    rows_failed integer DEFAULT 0 NOT NULL,
    error_message text,
    extra jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN sync_jobs.id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.id IS '主键 bigint identity。';


--
-- Name: COLUMN sync_jobs.job_name; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.job_name IS '作业名:''tiktok.orders'' / ''tiktok.finance.statements'' / ''miaoshou.collect_box'' 等(per sync_worker/scheduler.py)。';


--
-- Name: COLUMN sync_jobs.credential_id; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.credential_id IS '本次作业用的凭证;FK,SET NULL(凭证解绑不丢历史)。';


--
-- Name: COLUMN sync_jobs.started_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.started_at IS '作业开始执行时间(本地时钟)。';


--
-- Name: COLUMN sync_jobs.finished_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.finished_at IS '作业结束时间(succeeded/failed 时由代码显式写,无默认值 — per ADR-0001 §2.1)。';


--
-- Name: COLUMN sync_jobs.status; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.status IS '作业状态:''running'' | ''succeeded'' | ''failed'';运行时 → 终态。';


--
-- Name: COLUMN sync_jobs.rows_total; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.rows_total IS '本次作业扫描到的上游记录总数(含已存在的,新+旧+失败)。';


--
-- Name: COLUMN sync_jobs.rows_inserted; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.rows_inserted IS '本次新插入到目标表(sales_orders 等)的行数。';


--
-- Name: COLUMN sync_jobs.rows_updated; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.rows_updated IS '本次 UPDATE 已存在行的次数(ON CONFLICT DO UPDATE 触发)。';


--
-- Name: COLUMN sync_jobs.rows_failed; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.rows_failed IS '本次失败的行数(写入 sync_issues 但不阻断作业)。';


--
-- Name: COLUMN sync_jobs.error_message; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.error_message IS '失败时作业级错误(不是行级,行级错在 sync_issues);前 1024 字符。';


--
-- Name: COLUMN sync_jobs.extra; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.extra IS '作业特定扩展(API 配额、限流重试次数、店铺 ID 列表等)JSON 存。';


--
-- Name: COLUMN sync_jobs.created_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.created_at IS '行创建时间(通常 = started_at)。';


--
-- Name: COLUMN sync_jobs.updated_at; Type: COMMENT; Schema: integration; Owner: -
--

COMMENT ON COLUMN integration.sync_jobs.updated_at IS '最近一次状态变化时间(由 trigger 自动维护 — 反映作业真正结束时刻)。';


--
-- Name: sync_jobs_id_seq; Type: SEQUENCE; Schema: integration; Owner: -
--

ALTER TABLE integration.sync_jobs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME integration.sync_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tiktok_app_credentials; Type: TABLE; Schema: integration; Owner: -
--

CREATE TABLE integration.tiktok_app_credentials (
    service_id text NOT NULL,
    app_key text NOT NULL,
    app_secret_ciphertext bytea NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL,
    shop_pk bigint,
    revision integer DEFAULT 1 NOT NULL
);


--
-- Name: tiktok_app_credentials_id_seq; Type: SEQUENCE; Schema: integration; Owner: -
--

ALTER TABLE integration.tiktok_app_credentials ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME integration.tiktok_app_credentials_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: digital_human_assets; Type: TABLE; Schema: media; Owner: -
--

CREATE TABLE media.digital_human_assets (
    id bigint NOT NULL,
    digital_human_id bigint NOT NULL,
    asset_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: digital_human_assets_id_seq; Type: SEQUENCE; Schema: media; Owner: -
--

ALTER TABLE media.digital_human_assets ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME media.digital_human_assets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: digital_human_packs; Type: TABLE; Schema: media; Owner: -
--

CREATE TABLE media.digital_human_packs (
    digital_human_id bigint NOT NULL,
    pack_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: digital_humans; Type: TABLE; Schema: media; Owner: -
--

CREATE TABLE media.digital_humans (
    id bigint NOT NULL,
    name text NOT NULL,
    description text,
    status text DEFAULT 'active'::text NOT NULL,
    created_by text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    portrait_asset_id bigint,
    CONSTRAINT digital_human_status_check CHECK ((status = ANY (ARRAY['active'::text, 'archived'::text])))
);


--
-- Name: digital_humans_id_seq; Type: SEQUENCE; Schema: media; Owner: -
--

ALTER TABLE media.digital_humans ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME media.digital_humans_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: media_assets; Type: TABLE; Schema: media; Owner: -
--

CREATE TABLE media.media_assets (
    id bigint NOT NULL,
    kind text NOT NULL,
    filename text NOT NULL,
    content_type text NOT NULL,
    size_bytes bigint NOT NULL,
    bucket text NOT NULL,
    object_key text NOT NULL,
    status text DEFAULT 'awaiting_upload'::text NOT NULL,
    failure_reason text,
    description text,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    uploaded_by_key_id text,
    uploaded_by_prefix text,
    uploaded_at timestamp with time zone,
    deleted_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    is_portrait boolean DEFAULT false NOT NULL,
    CONSTRAINT media_asset_kind_check CHECK ((kind = ANY (ARRAY['image'::text, 'video'::text]))),
    CONSTRAINT media_asset_size_check CHECK ((size_bytes > 0)),
    CONSTRAINT media_asset_status_check CHECK ((status = ANY (ARRAY['awaiting_upload'::text, 'ready'::text, 'failed'::text])))
);


--
-- Name: media_assets_id_seq; Type: SEQUENCE; Schema: media; Owner: -
--

ALTER TABLE media.media_assets ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME media.media_assets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: media_pack_videos; Type: TABLE; Schema: media; Owner: -
--

CREATE TABLE media.media_pack_videos (
    pack_id bigint NOT NULL,
    asset_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: media_packs; Type: TABLE; Schema: media; Owner: -
--

CREATE TABLE media.media_packs (
    id bigint NOT NULL,
    name text NOT NULL,
    creation_token uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: media_packs_id_seq; Type: SEQUENCE; Schema: media; Owner: -
--

ALTER TABLE media.media_packs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME media.media_packs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: package_gift_items; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.package_gift_items (
    id bigint NOT NULL,
    package_id bigint NOT NULL,
    external_gift_item_id text NOT NULL,
    goods_id text,
    goods_sku_id text,
    goods_name text,
    item_num text,
    sku_name text,
    goods_sku_outer_id text,
    quantity numeric(20,4),
    original_price numeric(20,4),
    discounted_price numeric(20,4),
    image_url text,
    raw_payload jsonb NOT NULL,
    active boolean DEFAULT true NOT NULL,
    removed_at timestamp with time zone,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: package_gift_items_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.package_gift_items ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.package_gift_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: package_items; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.package_items (
    id bigint NOT NULL,
    package_id bigint NOT NULL,
    external_package_item_id text NOT NULL,
    external_order_item_id text,
    platform_order_item_index text,
    platform_product_id text,
    platform_sku_id text,
    platform_item_num text,
    platform_outer_sku_id text,
    title text,
    sku_name text,
    quantity numeric(20,4),
    original_price numeric(20,4),
    discounted_price numeric(20,4),
    image_url text,
    original_image_url text,
    raw_payload jsonb NOT NULL,
    active boolean DEFAULT true NOT NULL,
    removed_at timestamp with time zone,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: package_items_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.package_items ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.package_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: package_raw_records; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.package_raw_records (
    id bigint NOT NULL,
    credential_id bigint,
    external_package_id text,
    endpoint text NOT NULL,
    payload jsonb NOT NULL,
    payload_hash text NOT NULL,
    captured_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: package_raw_records_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.package_raw_records ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.package_raw_records_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: packages; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.packages (
    id bigint NOT NULL,
    credential_id bigint NOT NULL,
    external_package_id text NOT NULL,
    raw_record_id bigint NOT NULL,
    source_endpoint text NOT NULL,
    platform text,
    site text,
    shop_id text,
    shop_name text,
    shop_nick text,
    app_package_no text,
    app_package_status text,
    app_package_status_text text,
    platform_package_status text,
    fulfillment_type text,
    platform_order_sn text,
    platform_order_status text,
    currency text,
    logistics_no text,
    logistics_company text,
    logistics_product_id text,
    logistics_product_name text,
    source_created_at timestamp with time zone,
    source_updated_at timestamp with time zone,
    shipped_at timestamp with time zone,
    order_info jsonb,
    consignee_info jsonb,
    logistics_info jsonb,
    last_mile_info jsonb,
    raw_payload jsonb NOT NULL,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: packages_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.packages ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.packages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: purchase_order_raw_records; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.purchase_order_raw_records (
    id bigint NOT NULL,
    credential_id bigint,
    external_purchase_order_id text NOT NULL,
    endpoint text NOT NULL,
    payload jsonb NOT NULL,
    payload_hash text NOT NULL,
    captured_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: purchase_order_raw_records_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.purchase_order_raw_records ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.purchase_order_raw_records_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: purchase_prices; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.purchase_prices (
    id bigint NOT NULL,
    credential_id bigint NOT NULL,
    miaoshou_shop_id text NOT NULL,
    shop_name text,
    shop_pk bigint,
    spu_id text NOT NULL,
    unit_cost numeric(20,4) NOT NULL,
    currency text DEFAULT 'CNY'::text NOT NULL,
    source_purchase_order_sn text NOT NULL,
    source_item_id text NOT NULL,
    source_purchase_at timestamp with time zone,
    source_status text,
    calculation_method text DEFAULT 'quantity_weighted_mean'::text NOT NULL,
    calculation_version text DEFAULT 'purchase-price-v1'::text NOT NULL,
    resolution_status text NOT NULL,
    evidence jsonb NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_miaoshou_purchase_price_positive CHECK ((unit_cost > (0)::numeric))
);


--
-- Name: purchase_prices_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.purchase_prices ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.purchase_prices_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sync_cursors; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.sync_cursors (
    id bigint NOT NULL,
    credential_id bigint NOT NULL,
    resource text NOT NULL,
    cursor_value text,
    cursor_epoch_ms bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: sync_cursors_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.sync_cursors ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.sync_cursors_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sync_issues; Type: TABLE; Schema: miaoshou; Owner: -
--

CREATE TABLE miaoshou.sync_issues (
    id bigint NOT NULL,
    credential_id bigint NOT NULL,
    resource text NOT NULL,
    issue_type text NOT NULL,
    external_id text,
    details jsonb,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: sync_issues_id_seq; Type: SEQUENCE; Schema: miaoshou; Owner: -
--

ALTER TABLE miaoshou.sync_issues ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME miaoshou.sync_issues_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ad_campaigns; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.ad_campaigns (
    seller_id text NOT NULL,
    advertiser_id text NOT NULL,
    campaign_id text NOT NULL,
    campaign_name text,
    raw_primary_status text,
    raw_status text,
    raw_opt_status text,
    raw_data jsonb NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    received_at timestamp with time zone NOT NULL,
    source_endpoint text NOT NULL,
    snapshot_id text NOT NULL
);


--
-- Name: ad_coverage_daily; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.ad_coverage_daily (
    id bigint NOT NULL,
    seller_id text NOT NULL,
    advertiser_id text NOT NULL,
    endpoint text NOT NULL,
    campaign_id text DEFAULT ''::text NOT NULL,
    kind text NOT NULL,
    day date NOT NULL,
    payload_has_logs_key boolean NOT NULL,
    payload_has_table boolean NOT NULL,
    payload_logs_is_array boolean NOT NULL,
    expected_log_ids text[] DEFAULT '{}'::text[] NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE ad_coverage_daily; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.ad_coverage_daily IS '广告覆盖查询瘦表：入库时固化 response_body 中的 logs/table/log id，读覆盖不再解析 ad_raw_log JSON。campaign_id 空值存空字符串。';


--
-- Name: ad_coverage_daily_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.ad_coverage_daily ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.ad_coverage_daily_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ad_daily; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.ad_daily (
    id bigint NOT NULL,
    seller_id text NOT NULL,
    advertiser_id text NOT NULL,
    campaign_id text NOT NULL,
    product_id text NOT NULL,
    endpoint text NOT NULL,
    day date NOT NULL,
    mixed_real_cost numeric(20,4),
    onsite_roi2_shopping_sku bigint,
    onsite_roi2_shopping_value numeric(20,4),
    onsite_mixed_real_roi2_shopping numeric(20,4),
    metrics_extra jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: ad_daily_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.ad_daily ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.ad_daily_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ad_raw_log; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.ad_raw_log (
    id bigint NOT NULL,
    seller_id text NOT NULL,
    advertiser_id text NOT NULL,
    endpoint text NOT NULL,
    campaign_id text,
    product_id text,
    kind text NOT NULL,
    day date,
    request_url text NOT NULL,
    request_method text NOT NULL,
    request_body jsonb,
    response_status integer,
    response_body jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    request_id text,
    source text DEFAULT 'tiktok-shop-data-sync'::text
);


--
-- Name: ad_raw_log_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.ad_raw_log ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.ad_raw_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ad_today; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.ad_today (
    id bigint NOT NULL,
    seller_id text NOT NULL,
    advertiser_id text NOT NULL,
    campaign_id text NOT NULL,
    product_id text NOT NULL,
    endpoint text NOT NULL,
    day date NOT NULL,
    mixed_real_cost numeric(20,4),
    onsite_roi2_shopping_sku bigint,
    onsite_roi2_shopping_value numeric(20,4),
    onsite_mixed_real_roi2_shopping numeric(20,4),
    metrics_extra jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: ad_today_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.ad_today ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.ad_today_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: after_sale_items; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.after_sale_items (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    cancel_id text NOT NULL,
    line_item_id text NOT NULL,
    order_line_item_id text,
    sku_id text,
    product_id text,
    quantity numeric(20,4),
    refund_amount numeric(20,4),
    currency text,
    raw_payload jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: after_sale_items_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.after_sale_items ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.after_sale_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: after_sales; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.after_sales (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    cancel_id text NOT NULL,
    cancel_type text NOT NULL,
    cancel_status text NOT NULL,
    main_order_id text,
    reason text,
    request_time timestamp with time zone,
    complete_time timestamp with time zone,
    raw_payload jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: after_sales_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.after_sales ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.after_sales_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: alibaba_order_details; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.alibaba_order_details (
    id bigint NOT NULL,
    account_id text NOT NULL,
    order_id text NOT NULL,
    gmt_create timestamp with time zone,
    gmt_payment timestamp with time zone,
    gmt_goods_send timestamp with time zone,
    carriage_cents bigint,
    to_area text,
    logistics_bill_no text,
    logistics_company text,
    out_trade_value text,
    buyer_login_id text,
    seller_info jsonb,
    raw_payload jsonb,
    captured_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE alibaba_order_details; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.alibaba_order_details IS 'alibaba-collector 插件采集的 1688 买家订单详情（queryorder 响应）';


--
-- Name: alibaba_order_details_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.alibaba_order_details ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.alibaba_order_details_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: alibaba_orders; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.alibaba_orders (
    id bigint NOT NULL,
    account_id text NOT NULL,
    order_id text NOT NULL,
    status text,
    status_label text,
    trade_status text,
    gmt_create timestamp with time zone,
    gmt_payment timestamp with time zone,
    sum_payment_cents bigint,
    sum_product_payment_cents bigint,
    carriage_cents bigint,
    seller_info jsonb,
    buyer_info jsonb,
    order_entries jsonb,
    raw_payload jsonb,
    captured_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE alibaba_orders; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.alibaba_orders IS 'alibaba-collector 插件采集的 1688 买家订单头（金额单位为分）';


--
-- Name: alibaba_orders_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.alibaba_orders ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.alibaba_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: alibaba_refunds; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.alibaba_refunds (
    id bigint NOT NULL,
    account_id text NOT NULL,
    refund_id text NOT NULL,
    order_id text,
    dispute_type text,
    title_type text,
    detail_url text,
    raw_payload jsonb,
    captured_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE alibaba_refunds; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.alibaba_refunds IS 'alibaba-collector 插件采集的 1688 退款单（refundList cardBlocks）';


--
-- Name: alibaba_refunds_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.alibaba_refunds ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.alibaba_refunds_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: buy_assistant_refunds; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.buy_assistant_refunds (
    id bigint NOT NULL,
    order_no text NOT NULL,
    returned boolean DEFAULT false NOT NULL,
    source text DEFAULT 'manual'::text NOT NULL,
    created_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_buy_assistant_refunds_order_no_length CHECK (((length(order_no) >= 1) AND (length(order_no) <= 64))),
    CONSTRAINT ck_buy_assistant_refunds_source CHECK ((source = ANY (ARRAY['hook'::text, 'manual'::text])))
);


--
-- Name: TABLE buy_assistant_refunds; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.buy_assistant_refunds IS 'buy-assistant 插件退款管理台账（运营手工维护，全站共享一份列表）';


--
-- Name: buy_assistant_refunds_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.buy_assistant_refunds ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.buy_assistant_refunds_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: campaign_opt_logs; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.campaign_opt_logs (
    id bigint NOT NULL,
    seller_id text NOT NULL,
    advertiser_id text NOT NULL,
    log_id text NOT NULL,
    campaign_id text NOT NULL,
    "user" text,
    opt_time timestamp with time zone NOT NULL,
    object_type text,
    object_raw_type text,
    activity_details jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: campaign_opt_logs_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.campaign_opt_logs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.campaign_opt_logs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: intercept_configs; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.intercept_configs (
    id bigint NOT NULL,
    domain text NOT NULL,
    endpoint text NOT NULL,
    capture_headers boolean DEFAULT true,
    capture_body boolean DEFAULT true,
    description text,
    tags jsonb DEFAULT '[]'::jsonb,
    enabled boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    mode text DEFAULT 'whitelist'::text NOT NULL,
    CONSTRAINT intercept_configs_mode_check CHECK ((mode = ANY (ARRAY['whitelist'::text, 'blacklist'::text])))
);


--
-- Name: COLUMN intercept_configs.mode; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.intercept_configs.mode IS 'whitelist = 仅记录匹配请求; blacklist = 完全跳过不上传';


--
-- Name: intercept_configs_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.intercept_configs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.intercept_configs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: intercept_sessions; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.intercept_sessions (
    id bigint NOT NULL,
    session_id text NOT NULL,
    tab_id integer,
    tab_url text,
    user_agent text,
    total_requests integer DEFAULT 0,
    whitelisted_requests integer DEFAULT 0,
    metadata_only_requests integer DEFAULT 0,
    started_at timestamp with time zone NOT NULL,
    last_request_at timestamp with time zone,
    ended_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: intercept_sessions_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.intercept_sessions ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.intercept_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: intercept_sync_cursors; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.intercept_sync_cursors (
    id bigint NOT NULL,
    cursor_key text NOT NULL,
    last_synced_id bigint,
    last_synced_at timestamp with time zone,
    total_synced integer DEFAULT 0,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: intercept_sync_cursors_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.intercept_sync_cursors ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.intercept_sync_cursors_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: intercepted_requests; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.intercepted_requests (
    id bigint NOT NULL,
    request_id text NOT NULL,
    trace_id text,
    session_id text NOT NULL,
    method text NOT NULL,
    url text NOT NULL,
    url_hash text NOT NULL,
    endpoint_path text NOT NULL,
    endpoint_host text NOT NULL,
    is_whitelisted boolean NOT NULL,
    matched_config_id bigint,
    request_headers jsonb,
    request_body jsonb,
    response_status integer,
    response_status_text text,
    response_headers jsonb,
    response_body jsonb,
    duration_ms integer,
    error_type text,
    error_message text,
    seller_id text,
    advertiser_id text,
    business_context jsonb,
    pagination jsonb,
    captured_at timestamp with time zone NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: intercepted_requests_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.intercepted_requests ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.intercepted_requests_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: monitor_health; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.monitor_health (
    shop_id character varying(128) NOT NULL,
    shop_name character varying(200) NOT NULL,
    state jsonb NOT NULL
);


--
-- Name: order_details; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.order_details (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    order_id text NOT NULL,
    create_time timestamp with time zone,
    payment_time timestamp with time zone,
    pay_method text,
    sale_region text,
    fulfillment_type integer,
    latest_rts_time timestamp with time zone,
    latest_tts_time timestamp with time zone,
    close_sla_time timestamp with time zone,
    sub_total numeric(20,4),
    grand_total numeric(20,4),
    shipping_fee numeric(20,4),
    platform_discount numeric(20,4),
    seller_discount numeric(20,4),
    origin_sale_price numeric(20,4),
    shipping_origin_fee numeric(20,4),
    shipping_fee_discount_seller numeric(20,4),
    shipping_fee_discount_platform numeric(20,4),
    currency text,
    promotion_infos jsonb,
    buyer_nickname text,
    buyer_address jsonb,
    reverse_status integer,
    reverse_type integer,
    reverse_reason text,
    reverse_order_id text,
    cancelled_time timestamp with time zone,
    tracking_number text,
    warehouse_id text,
    warehouse_name text,
    warehouse_region text,
    buyer_region text,
    logistics_service_name text,
    logistics_service_level text,
    carrier_name text,
    carrier_id text,
    weight_value text,
    weight_unit integer,
    dimension_length text,
    dimension_width text,
    dimension_height text,
    dimension_unit integer,
    main_order_status integer,
    main_sub_order_status integer,
    sku_display_status integer,
    raw_payload jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: order_details_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.order_details ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.order_details_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: order_lines; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.order_lines (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    order_id text NOT NULL,
    sku_id text NOT NULL,
    product_id text,
    product_name text,
    variant_name text,
    image_url text,
    quantity numeric(20,4),
    unit_price numeric(20,4),
    currency text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    total_price numeric(20,4),
    main_order_status integer,
    sku_display_status integer
);


--
-- Name: TABLE order_lines; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.order_lines IS 'Chrome 扩展同步的 TikTok 订单行（SKU 级），来自 order/list 的 sku_module/fulfill_line_module';


--
-- Name: COLUMN order_lines.id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.id IS '自增主键';


--
-- Name: COLUMN order_lines.shop_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.shop_id IS 'TikTok 外部店铺 ID';


--
-- Name: COLUMN order_lines.order_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.order_id IS '关联 chrome_sync.orders.order_id';


--
-- Name: COLUMN order_lines.sku_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.sku_id IS 'TikTok sku_id，同订单内唯一';


--
-- Name: COLUMN order_lines.product_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.product_id IS 'TikTok product_id';


--
-- Name: COLUMN order_lines.product_name; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.product_name IS '商品名称快照';


--
-- Name: COLUMN order_lines.variant_name; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.variant_name IS 'SKU 名称快照';


--
-- Name: COLUMN order_lines.image_url; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.image_url IS 'SKU 图片 URL 快照';


--
-- Name: COLUMN order_lines.quantity; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.quantity IS '购买数量';


--
-- Name: COLUMN order_lines.unit_price; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.unit_price IS 'SKU 单价（sale_price.amount）';


--
-- Name: COLUMN order_lines.currency; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.currency IS 'SKU 币种，ISO 4217';


--
-- Name: COLUMN order_lines.created_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.created_at IS '数据入库时间';


--
-- Name: COLUMN order_lines.updated_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.order_lines.updated_at IS '最后更新时间';


--
-- Name: order_lines_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.order_lines ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.order_lines_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: order_timeline; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.order_timeline (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    order_id text NOT NULL,
    event_index integer NOT NULL,
    description text,
    event_at timestamp with time zone,
    detail text,
    raw_payload jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: order_timeline_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.order_timeline ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.order_timeline_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: orders; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.orders (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    order_id text NOT NULL,
    currency text,
    payment_amount numeric(20,4),
    total_amount numeric(20,4),
    order_time timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    main_order_status integer,
    sku_display_status integer,
    fulfillment_type integer,
    pay_method text,
    sale_region text,
    update_time timestamp with time zone,
    latest_rts_time timestamp with time zone,
    latest_tts_time timestamp with time zone,
    buyer_nickname text
);


--
-- Name: TABLE orders; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.orders IS 'Chrome 扩展同步的 TikTok 订单头，来自 order/list 响应';


--
-- Name: COLUMN orders.id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.id IS '自增主键';


--
-- Name: COLUMN orders.shop_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.shop_id IS 'TikTok 外部店铺 ID';


--
-- Name: COLUMN orders.order_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.order_id IS 'TikTok main_order_id';


--
-- Name: COLUMN orders.currency; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.currency IS '订单币种，ISO 4217（待实测确认字段路径）';


--
-- Name: COLUMN orders.payment_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.payment_amount IS '买家实付金额（待实测确认字段路径）';


--
-- Name: COLUMN orders.total_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.total_amount IS '订单总金额（待实测确认字段路径）';


--
-- Name: COLUMN orders.order_time; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.order_time IS '下单时间（待实测确认字段路径）';


--
-- Name: COLUMN orders.created_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.created_at IS '数据入库时间';


--
-- Name: COLUMN orders.updated_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.orders.updated_at IS '最后更新时间';


--
-- Name: orders_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.orders ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: plugin_logs; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.plugin_logs (
    id bigint NOT NULL,
    seller_id text NOT NULL,
    advertiser_id text NOT NULL,
    plugin_version text NOT NULL,
    level text NOT NULL,
    message text NOT NULL,
    context jsonb,
    occurred_at timestamp with time zone NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    plugin_name text DEFAULT ''::text NOT NULL,
    CONSTRAINT plugin_logs_level_check CHECK ((level = ANY (ARRAY['info'::text, 'warn'::text, 'error'::text])))
);


--
-- Name: plugin_logs_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.plugin_logs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.plugin_logs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: settlement_details; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.settlement_details (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    statement_id text NOT NULL,
    statement_version integer DEFAULT 0 NOT NULL,
    sku_detail_id text NOT NULL,
    trade_order_id text,
    sku_id text,
    product_name text,
    sku_name text,
    quantity numeric(20,4),
    settlement_status text,
    placed_time timestamp with time zone,
    settlement_amount numeric(20,4),
    earning_amount numeric(20,4),
    fees_amount numeric(20,4),
    currency text,
    fee_components jsonb,
    seller_web_cut_flow boolean,
    seller_app_cut_flow boolean,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE settlement_details; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.settlement_details IS 'Chrome 扩展同步的 SKU 级结算明细 + 费用拆分，来自 statement/transaction/detail';


--
-- Name: COLUMN settlement_details.id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.id IS '自增主键';


--
-- Name: COLUMN settlement_details.shop_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.shop_id IS 'TikTok 外部店铺 ID';


--
-- Name: COLUMN settlement_details.statement_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.statement_id IS '关联 chrome_sync.settlements.statement_id（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.statement_version; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.statement_version IS '关联 chrome_sync.settlements.statement_version（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.sku_detail_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.sku_detail_id IS 'TikTok statement_sku_detail_id（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.trade_order_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.trade_order_id IS 'TikTok trade_order_id（✅ 实测确认，与 main_order_id 映射关系待验证）';


--
-- Name: COLUMN settlement_details.sku_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.sku_id IS 'TikTok sku_id（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.product_name; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.product_name IS '商品名称（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.sku_name; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.sku_name IS 'SKU 名称（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.quantity; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.quantity IS '购买数量（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.settlement_status; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.settlement_status IS '结算状态（✅ 实测确认，int → TEXT）';


--
-- Name: COLUMN settlement_details.placed_time; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.placed_time IS '下单时间（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.settlement_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.settlement_amount IS '结算金额（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.earning_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.earning_amount IS '收入金额（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.fees_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.fees_amount IS '费用总金额（✅ 实测确认: fees.amount）';


--
-- Name: COLUMN settlement_details.currency; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.currency IS '币种，ISO 4217（✅ 实测确认）';


--
-- Name: COLUMN settlement_details.fee_components; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.fee_components IS '递归展开后的扁平费用列表 [{code, amount, currency}]（✅ 实测确认: in_come.fee_list + out_come.fee_list）';


--
-- Name: COLUMN settlement_details.seller_web_cut_flow; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.seller_web_cut_flow IS '卖家网页端扣款流程标记（✅ 实测确认，顶层字段）';


--
-- Name: COLUMN settlement_details.seller_app_cut_flow; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.seller_app_cut_flow IS '卖家 APP 端扣款流程标记（✅ 实测确认，顶层字段）';


--
-- Name: COLUMN settlement_details.created_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.created_at IS '数据入库时间';


--
-- Name: COLUMN settlement_details.updated_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlement_details.updated_at IS '最后更新时间';


--
-- Name: settlement_details_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.settlement_details ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.settlement_details_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: settlements; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.settlements (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    statement_id text NOT NULL,
    statement_version integer DEFAULT 0 NOT NULL,
    bill_period text,
    period_start date,
    period_end date,
    settlement_time timestamp with time zone,
    settlement_id text,
    payment_id text,
    payment_status text,
    statement_type integer,
    payment_pending_reason integer,
    settle_amount numeric(20,4),
    earning_amount numeric(20,4),
    fee_amount numeric(20,4),
    adjust_amount numeric(20,4),
    payable_amount numeric(20,4),
    shipping_amount numeric(20,4),
    total_reserve_amount numeric(20,4),
    currency text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE settlements; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.settlements IS 'Chrome 扩展同步的 TikTok 结算单头，来自 statement/list/detail';


--
-- Name: COLUMN settlements.id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.id IS '自增主键';


--
-- Name: COLUMN settlements.shop_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.shop_id IS 'TikTok 外部店铺 ID';


--
-- Name: COLUMN settlements.statement_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.statement_id IS 'TikTok statement_id（✅ 实测确认）';


--
-- Name: COLUMN settlements.statement_version; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.statement_version IS '结算版本号（✅ 实测确认）';


--
-- Name: COLUMN settlements.bill_period; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.bill_period IS '账期原始文本（✅ 实测确认），如 2026-09-01~2026-09-07';


--
-- Name: COLUMN settlements.period_start; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.period_start IS '账期起始日（从 bill_period 解析派生）';


--
-- Name: COLUMN settlements.period_end; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.period_end IS '账期结束日（从 bill_period 解析派生）';


--
-- Name: COLUMN settlements.settlement_time; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.settlement_time IS '结算时间（✅ 实测确认）';


--
-- Name: COLUMN settlements.settlement_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.settlement_id IS 'TikTok settlement_id（✅ 实测确认）';


--
-- Name: COLUMN settlements.payment_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.payment_id IS 'TikTok payment_id（✅ 实测确认）';


--
-- Name: COLUMN settlements.payment_status; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.payment_status IS '打款状态（✅ 实测确认，int → TEXT）：PENDING / PAID / FAILED';


--
-- Name: COLUMN settlements.statement_type; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.statement_type IS '结算单类型（✅ 实测确认）';


--
-- Name: COLUMN settlements.payment_pending_reason; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.payment_pending_reason IS '打款待处理原因（✅ 实测确认）';


--
-- Name: COLUMN settlements.settle_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.settle_amount IS '结算金额（✅ 实测确认）';


--
-- Name: COLUMN settlements.earning_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.earning_amount IS '收入金额（✅ 实测确认）';


--
-- Name: COLUMN settlements.fee_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.fee_amount IS '费用金额（✅ 实测确认）';


--
-- Name: COLUMN settlements.adjust_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.adjust_amount IS '调整金额（✅ 实测确认）';


--
-- Name: COLUMN settlements.payable_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.payable_amount IS '应付金额（✅ 实测确认）';


--
-- Name: COLUMN settlements.shipping_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.shipping_amount IS '运费金额（✅ 实测确认）';


--
-- Name: COLUMN settlements.total_reserve_amount; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.total_reserve_amount IS '预留金额（✅ 实测确认）';


--
-- Name: COLUMN settlements.currency; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.currency IS '币种，ISO 4217（✅ 实测确认）';


--
-- Name: COLUMN settlements.created_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.created_at IS '数据入库时间';


--
-- Name: COLUMN settlements.updated_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.settlements.updated_at IS '最后更新时间';


--
-- Name: settlements_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.settlements ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.settlements_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: shipments; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.shipments (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    order_id text NOT NULL,
    package_id text NOT NULL,
    tracking_number text,
    carrier_name text,
    status text,
    shipped_at timestamp with time zone,
    delivered_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE shipments; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.shipments IS 'Chrome 扩展同步的 TikTok 物流包裹，来自 logistic_detail/list 的 package_list[]';


--
-- Name: COLUMN shipments.id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.id IS '自增主键';


--
-- Name: COLUMN shipments.shop_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.shop_id IS 'TikTok 外部店铺 ID';


--
-- Name: COLUMN shipments.order_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.order_id IS '关联 chrome_sync.orders.order_id';


--
-- Name: COLUMN shipments.package_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.package_id IS 'TikTok package_id';


--
-- Name: COLUMN shipments.tracking_number; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.tracking_number IS '运单号（tracking_no）';


--
-- Name: COLUMN shipments.carrier_name; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.carrier_name IS '物流服务商（logistic_supplier）';


--
-- Name: COLUMN shipments.status; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.status IS '最新轨迹状态（track_list 最后一条）';


--
-- Name: COLUMN shipments.shipped_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.shipped_at IS '发货时间（首条轨迹时间）';


--
-- Name: COLUMN shipments.delivered_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.delivered_at IS '签收时间（仅 status 含 delivered 时填入）';


--
-- Name: COLUMN shipments.created_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.created_at IS '数据入库时间';


--
-- Name: COLUMN shipments.updated_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.shipments.updated_at IS '最后更新时间';


--
-- Name: shipments_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.shipments ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.shipments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tracking_events; Type: TABLE; Schema: plugin; Owner: -
--

CREATE TABLE plugin.tracking_events (
    id bigint NOT NULL,
    shop_id text NOT NULL,
    package_id text NOT NULL,
    event_key text NOT NULL,
    event_at timestamp with time zone,
    description text,
    location text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    action_code integer
);


--
-- Name: TABLE tracking_events; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON TABLE plugin.tracking_events IS 'Chrome 扩展同步的物流轨迹事件，来自 logistic_detail/list 的 track_list[]';


--
-- Name: COLUMN tracking_events.id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.id IS '自增主键';


--
-- Name: COLUMN tracking_events.shop_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.shop_id IS 'TikTok 外部店铺 ID';


--
-- Name: COLUMN tracking_events.package_id; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.package_id IS '关联 chrome_sync.shipments.package_id';


--
-- Name: COLUMN tracking_events.event_key; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.event_key IS '合成唯一键，如 {package_id}_{index}';


--
-- Name: COLUMN tracking_events.event_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.event_at IS '轨迹发生时间';


--
-- Name: COLUMN tracking_events.description; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.description IS '轨迹描述原文（track_status）';


--
-- Name: COLUMN tracking_events.location; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.location IS '轨迹地点';


--
-- Name: COLUMN tracking_events.created_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.created_at IS '数据入库时间';


--
-- Name: COLUMN tracking_events.updated_at; Type: COMMENT; Schema: plugin; Owner: -
--

COMMENT ON COLUMN plugin.tracking_events.updated_at IS '最后更新时间';


--
-- Name: tracking_events_id_seq; Type: SEQUENCE; Schema: plugin; Owner: -
--

ALTER TABLE plugin.tracking_events ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME plugin.tracking_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: manual_product_costs; Type: TABLE; Schema: procurement; Owner: -
--

CREATE TABLE procurement.manual_product_costs (
    id bigint NOT NULL,
    spu_pk bigint CONSTRAINT manual_product_costs_channel_product_id_not_null NOT NULL,
    unit_cost numeric(20,4) NOT NULL,
    currency text NOT NULL,
    valid_from timestamp with time zone DEFAULT now() NOT NULL,
    valid_to timestamp with time zone,
    note text,
    created_by text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN manual_product_costs.id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.id IS '主键。';


--
-- Name: COLUMN manual_product_costs.spu_pk; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.spu_pk IS '外键,引用 channel_product.id(级联策略见 ALTER TABLE) NOT NULL。';


--
-- Name: COLUMN manual_product_costs.unit_cost; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.unit_cost IS '手工覆盖的进货单价(优先级高于妙手拉取的实时值)。';


--
-- Name: COLUMN manual_product_costs.currency; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.currency IS '币种。';


--
-- Name: COLUMN manual_product_costs.valid_from; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.valid_from IS '时间戳字段 NOT NULL(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN manual_product_costs.valid_to; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.valid_to IS '时间戳字段(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN manual_product_costs.note; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.note IS '文本描述/详情字段(free-form,长文本)。';


--
-- Name: COLUMN manual_product_costs.created_by; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.created_by IS '创建人 username。';


--
-- Name: COLUMN manual_product_costs.created_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.created_at IS '创建时间。';


--
-- Name: COLUMN manual_product_costs.updated_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.manual_product_costs.updated_at IS '最近修改。';


--
-- Name: manual_product_costs_id_seq; Type: SEQUENCE; Schema: procurement; Owner: -
--

ALTER TABLE procurement.manual_product_costs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME procurement.manual_product_costs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: procurement_accounts; Type: TABLE; Schema: procurement; Owner: -
--

CREATE TABLE procurement.procurement_accounts (
    id bigint NOT NULL,
    provider text NOT NULL,
    external_account_id text NOT NULL,
    account_name text,
    status text,
    credential_id bigint,
    source_updated_at timestamp with time zone,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN procurement_accounts.id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.id IS '主键。';


--
-- Name: COLUMN procurement_accounts.provider; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.provider IS '数据来源标识(自由文本,用于追溯 NOT NULL)。';


--
-- Name: COLUMN procurement_accounts.external_account_id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.external_account_id IS '内部采购账号 ID;unique(用于登录/鉴权)。';


--
-- Name: COLUMN procurement_accounts.account_name; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.account_name IS '账号展示名。';


--
-- Name: COLUMN procurement_accounts.status; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.status IS '账号状态:active / suspended / closed。';


--
-- Name: COLUMN procurement_accounts.credential_id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.credential_id IS '关联 integration.credentials。';


--
-- Name: COLUMN procurement_accounts.source_updated_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.source_updated_at IS '上游(妙手等)账号信息最近更新时间。';


--
-- Name: COLUMN procurement_accounts.synced_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN procurement_accounts.updated_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_accounts.updated_at IS '最近修改。';


--
-- Name: procurement_accounts_id_seq; Type: SEQUENCE; Schema: procurement; Owner: -
--

ALTER TABLE procurement.procurement_accounts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME procurement.procurement_accounts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: procurement_products; Type: TABLE; Schema: procurement; Owner: -
--

CREATE TABLE procurement.procurement_products (
    id bigint NOT NULL,
    procurement_account_id bigint NOT NULL,
    external_product_id text NOT NULL,
    product_type text,
    title text,
    source_platform text,
    source_item_id text,
    source_item_url text,
    status text,
    raw_record_id bigint,
    source_updated_at timestamp with time zone,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    source_unit_cost numeric(20,4),
    source_min_unit_cost numeric(20,4),
    source_max_unit_cost numeric(20,4)
);


--
-- Name: COLUMN procurement_products.id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.id IS '主键。';


--
-- Name: COLUMN procurement_products.procurement_account_id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.procurement_account_id IS '所属采购账号;FK。';


--
-- Name: COLUMN procurement_products.external_product_id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.external_product_id IS '妙手/平台商品 ID;联合 procurement_account_id 唯一。';


--
-- Name: COLUMN procurement_products.product_type; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.product_type IS '文本字段。';


--
-- Name: COLUMN procurement_products.title; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.title IS '商品名(中文为主,可能含 emoji)。';


--
-- Name: COLUMN procurement_products.source_platform; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.source_platform IS '文本字段。';


--
-- Name: COLUMN procurement_products.source_item_id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.source_item_id IS '外键,引用 source_item.id(级联策略见 ALTER TABLE)。';


--
-- Name: COLUMN procurement_products.source_item_url; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.source_item_url IS 'URL 字段(可能含 CDN 签名 token,会过期)。';


--
-- Name: COLUMN procurement_products.status; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.status IS '商品状态:active / inactive / delisted。';


--
-- Name: COLUMN procurement_products.raw_record_id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.raw_record_id IS '关联 raw_records。';


--
-- Name: COLUMN procurement_products.source_updated_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.source_updated_at IS '上游商品最近更新时间。';


--
-- Name: COLUMN procurement_products.synced_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.synced_at IS '本地首次入库时间。';


--
-- Name: COLUMN procurement_products.updated_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.procurement_products.updated_at IS '最近修改。';


--
-- Name: procurement_products_id_seq; Type: SEQUENCE; Schema: procurement; Owner: -
--

ALTER TABLE procurement.procurement_products ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME procurement.procurement_products_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: spu_images; Type: TABLE; Schema: procurement; Owner: -
--

CREATE TABLE procurement.spu_images (
    id bigint NOT NULL,
    shop_pk bigint CONSTRAINT spu_images_channel_account_id_not_null NOT NULL,
    spu_pk bigint CONSTRAINT spu_images_channel_product_id_not_null NOT NULL,
    object_key text NOT NULL,
    filename text NOT NULL,
    content_type text NOT NULL,
    size_bytes bigint NOT NULL,
    status text DEFAULT 'awaiting_upload'::text NOT NULL,
    uploaded_at timestamp with time zone DEFAULT now() NOT NULL,
    uploaded_by_key_id bigint,
    uploaded_by_prefix text,
    deleted_at timestamp with time zone,
    failure_reason text,
    raw_metadata jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT spu_images_size_bytes_check CHECK (((size_bytes > 0) AND (size_bytes <= 8388608))),
    CONSTRAINT spu_images_status_check CHECK ((status = ANY (ARRAY['awaiting_upload'::text, 'ready'::text, 'failed'::text])))
);


--
-- Name: COLUMN spu_images.id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.id IS '主键。';


--
-- Name: COLUMN spu_images.shop_pk; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.shop_pk IS '外键,引用 channel_account.id(级联策略见 ALTER TABLE) NOT NULL。';


--
-- Name: COLUMN spu_images.spu_pk; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.spu_pk IS '外键,引用 channel_product.id(级联策略见 ALTER TABLE) NOT NULL。';


--
-- Name: COLUMN spu_images.object_key; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.object_key IS 'URL/资源标识 NOT NULL。';


--
-- Name: COLUMN spu_images.filename; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.filename IS 'URL/资源标识 NOT NULL。';


--
-- Name: COLUMN spu_images.content_type; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.content_type IS 'URL/资源标识 NOT NULL。';


--
-- Name: COLUMN spu_images.size_bytes; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.size_bytes IS '整数字段 NOT NULL。';


--
-- Name: COLUMN spu_images.status; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.status IS '状态字段(枚举值见业务文档,默认/约束见 CHECK) NOT NULL。';


--
-- Name: COLUMN spu_images.uploaded_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.uploaded_at IS '时间戳字段 NOT NULL(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN spu_images.uploaded_by_key_id; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.uploaded_by_key_id IS '外键,引用 uploaded_by_key.id(级联策略见 ALTER TABLE)。';


--
-- Name: COLUMN spu_images.uploaded_by_prefix; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.uploaded_by_prefix IS '文本字段。';


--
-- Name: COLUMN spu_images.deleted_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.deleted_at IS '时间戳字段。';


--
-- Name: COLUMN spu_images.failure_reason; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.failure_reason IS '文本字段。';


--
-- Name: COLUMN spu_images.raw_metadata; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.raw_metadata IS 'JSON 结构化字段(jsonb 原样存,不做规范化)。';


--
-- Name: COLUMN spu_images.created_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.created_at IS '创建时间。';


--
-- Name: COLUMN spu_images.updated_at; Type: COMMENT; Schema: procurement; Owner: -
--

COMMENT ON COLUMN procurement.spu_images.updated_at IS '最近修改。';


--
-- Name: spu_images_id_seq; Type: SEQUENCE; Schema: procurement; Owner: -
--

ALTER TABLE procurement.spu_images ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME procurement.spu_images_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: daily_actions; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_actions (
    id uuid NOT NULL,
    batch_id uuid NOT NULL,
    video_task_id uuid,
    logical_key text NOT NULL,
    operation text NOT NULL,
    shop_pk bigint NOT NULL,
    device_serial text,
    resources jsonb NOT NULL,
    input jsonb NOT NULL,
    input_hash text NOT NULL,
    status text NOT NULL,
    execution_session_id uuid,
    owner_generation integer NOT NULL,
    lease_expires_at timestamp with time zone,
    control_version integer NOT NULL,
    last_sequence integer NOT NULL,
    write_intent boolean NOT NULL,
    permits jsonb NOT NULL,
    result jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    CONSTRAINT daily_action_status_check CHECK ((status = ANY (ARRAY['queued'::text, 'leased'::text, 'inflight'::text, 'settled'::text, 'blocked'::text, 'orphaned'::text, 'cancelled'::text])))
);


--
-- Name: daily_batches; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_batches (
    id uuid NOT NULL,
    workflow_key text NOT NULL,
    business_date date NOT NULL,
    timezone text NOT NULL,
    policy_version text NOT NULL,
    policy jsonb NOT NULL,
    phase text NOT NULL,
    revision integer NOT NULL,
    row_version integer NOT NULL,
    control_version integer NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT daily_batch_phase_check CHECK ((phase = ANY (ARRAY['planned'::text, 'publishing'::text, 'linking'::text, 'complete'::text, 'partial'::text])))
);


--
-- Name: daily_commands; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_commands (
    id uuid NOT NULL,
    actor text NOT NULL,
    operation text NOT NULL,
    request_id text NOT NULL,
    payload_hash text NOT NULL,
    response jsonb NOT NULL
);


--
-- Name: daily_device_bindings; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_device_bindings (
    device_serial text NOT NULL,
    shop_pk bigint NOT NULL,
    machine_label text NOT NULL,
    machine_index integer NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT daily_device_binding_index_check CHECK ((machine_index >= 1)),
    CONSTRAINT daily_device_binding_serial_check CHECK ((device_serial ~ '^[A-Za-z0-9]{4,64}$'::text))
);


--
-- Name: TABLE daily_device_bindings; Type: COMMENT; Schema: publishing; Owner: -
--

COMMENT ON TABLE publishing.daily_device_bindings IS '店铺与店机设备的权威绑定：device_serial 为硬件 ro.serialno（非网络地址），一店多机；建批与执行授权按本表校验，换绑/退役不删行。';


--
-- Name: daily_events; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_events (
    id bigint NOT NULL,
    batch_id uuid,
    action_id uuid,
    incident_id uuid,
    event_key text NOT NULL,
    sequence integer,
    kind text NOT NULL,
    actor text NOT NULL,
    payload jsonb NOT NULL,
    notification_state text NOT NULL,
    notification_retry_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: daily_events_id_seq; Type: SEQUENCE; Schema: publishing; Owner: -
--

ALTER TABLE publishing.daily_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME publishing.daily_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: daily_execution_sessions; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_execution_sessions (
    id uuid NOT NULL,
    actor text NOT NULL,
    request_id text NOT NULL,
    token_hash text NOT NULL,
    client_instance text NOT NULL,
    protocol_version text NOT NULL,
    resources jsonb NOT NULL,
    operations jsonb NOT NULL,
    shop_pks jsonb NOT NULL,
    grant_version integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: daily_executor_grants; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_executor_grants (
    actor text NOT NULL,
    resources jsonb NOT NULL,
    operations jsonb NOT NULL,
    shop_pks jsonb NOT NULL,
    enabled boolean NOT NULL,
    version integer NOT NULL
);


--
-- Name: daily_holds; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_holds (
    id uuid NOT NULL,
    batch_id uuid,
    source_action_id uuid,
    kind text NOT NULL,
    scope_type text NOT NULL,
    scope_key text NOT NULL,
    status text NOT NULL,
    version integer NOT NULL,
    recheck_action_id uuid,
    created_by text NOT NULL,
    acknowledged_by text,
    requested_by text,
    resolved_by text,
    facts jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone
);


--
-- Name: daily_notifications; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_notifications (
    id uuid NOT NULL,
    event_id bigint NOT NULL,
    incident_id uuid NOT NULL,
    channel_id text NOT NULL,
    config_version text NOT NULL,
    dedupe_key text NOT NULL,
    status text NOT NULL,
    attempt_count integer NOT NULL,
    next_attempt_at timestamp with time zone,
    lease_owner text,
    lease_expires_at timestamp with time zone,
    last_error text,
    payload jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    delivered_at timestamp with time zone,
    last_attempt_at timestamp with time zone
);


--
-- Name: daily_recovery_rounds; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_recovery_rounds (
    id uuid NOT NULL,
    batch_id uuid NOT NULL,
    device_serial text NOT NULL,
    round_no integer NOT NULL,
    video_ids jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT daily_recovery_round_check CHECK (((round_no >= 1) AND (round_no <= 3)))
);


--
-- Name: daily_resource_leases; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_resource_leases (
    resource_key text NOT NULL,
    action_id uuid,
    execution_session_id uuid,
    generation integer NOT NULL,
    state text NOT NULL,
    lease_expires_at timestamp with time zone,
    CONSTRAINT daily_resource_state_check CHECK ((state = ANY (ARRAY['idle'::text, 'leased'::text, 'quarantined'::text])))
);


--
-- Name: daily_store_plans; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_store_plans (
    id uuid NOT NULL,
    batch_id uuid NOT NULL,
    shop_pk bigint NOT NULL,
    manifest_hash text NOT NULL,
    snapshot jsonb NOT NULL,
    original_count integer NOT NULL,
    revision integer NOT NULL
);


--
-- Name: daily_video_tasks; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.daily_video_tasks (
    id uuid NOT NULL,
    batch_id uuid NOT NULL,
    plan_id uuid NOT NULL,
    shop_pk bigint NOT NULL,
    publication_key text NOT NULL,
    device_serial text NOT NULL,
    account_id text NOT NULL,
    product_id text NOT NULL,
    snapshot jsonb NOT NULL,
    publish_status text NOT NULL,
    link_status text NOT NULL,
    music_status text NOT NULL,
    recovery_round integer NOT NULL,
    platform_video_id text,
    submitted_at timestamp with time zone,
    verified_at timestamp with time zone,
    last_error text,
    CONSTRAINT daily_video_round_check CHECK (((recovery_round >= 0) AND (recovery_round <= 3)))
);


--
-- Name: video_publish_attempts; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.video_publish_attempts (
    id bigint NOT NULL,
    task_id bigint NOT NULL,
    sequence_no integer NOT NULL,
    kind text NOT NULL,
    related_attempt_id bigint,
    artemis_session_id uuid NOT NULL,
    status text DEFAULT 'created'::text NOT NULL,
    prompt_version text NOT NULL,
    prompt_snapshot text NOT NULL,
    device_serial text NOT NULL,
    device_path text,
    artemis_output jsonb,
    artemis_error text,
    steps_count integer,
    submit_retry_count integer DEFAULT 0 NOT NULL,
    last_polled_at timestamp with time zone,
    retry_classification text,
    retry_safe boolean,
    submitted_at timestamp with time zone,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    target_app_package text DEFAULT 'com.zhiliaoapp.musically'::text NOT NULL,
    artemis_profile text,
    artemis_verification_level text,
    CONSTRAINT video_publish_attempt_active_snapshot_check CHECK (((status <> ALL (ARRAY['created'::text, 'submitting'::text, 'queued'::text, 'running'::text, 'unknown'::text])) OR ((NULLIF(btrim(artemis_profile), ''::text) IS NOT NULL) AND (NULLIF(btrim(artemis_verification_level), ''::text) IS NOT NULL)))),
    CONSTRAINT video_publish_attempt_kind_check CHECK ((kind = ANY (ARRAY['publish'::text, 'verify'::text]))),
    CONSTRAINT video_publish_attempt_related_check CHECK ((((kind = 'publish'::text) AND (related_attempt_id IS NULL)) OR ((kind = 'verify'::text) AND (related_attempt_id IS NOT NULL)))),
    CONSTRAINT video_publish_attempt_status_check CHECK ((status = ANY (ARRAY['created'::text, 'submitting'::text, 'queued'::text, 'running'::text, 'success'::text, 'failed'::text, 'rejected'::text, 'cancelled'::text, 'unknown'::text])))
);


--
-- Name: video_publish_attempts_id_seq; Type: SEQUENCE; Schema: publishing; Owner: -
--

ALTER TABLE publishing.video_publish_attempts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME publishing.video_publish_attempts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: video_publish_confirmations; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.video_publish_confirmations (
    id bigint NOT NULL,
    task_id bigint NOT NULL,
    action text NOT NULL,
    from_status text NOT NULL,
    to_status text NOT NULL,
    operator_user_id bigint,
    operator_key_hash text,
    request_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: video_publish_confirmations_id_seq; Type: SEQUENCE; Schema: publishing; Owner: -
--

ALTER TABLE publishing.video_publish_confirmations ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME publishing.video_publish_confirmations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: video_publish_tasks; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.video_publish_tasks (
    id bigint NOT NULL,
    public_id uuid DEFAULT gen_random_uuid() NOT NULL,
    client_request_id uuid NOT NULL,
    created_by_user_id bigint,
    caption text NOT NULL,
    original_filename text NOT NULL,
    content_type text NOT NULL,
    size_bytes bigint NOT NULL,
    object_bucket text NOT NULL,
    object_key text NOT NULL,
    object_etag text,
    object_sha256 text,
    object_uploaded_at timestamp with time zone,
    object_deleted_at timestamp with time zone,
    status text DEFAULT 'pending'::text NOT NULL,
    stage text DEFAULT 'awaiting_upload'::text NOT NULL,
    attempt_count integer DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone,
    lease_owner text,
    lease_expires_at timestamp with time zone,
    heartbeat_at timestamp with time zone,
    row_version integer DEFAULT 1 NOT NULL,
    target_device_serial text NOT NULL,
    target_app_package text NOT NULL,
    device_path text,
    last_error_code text,
    last_error_message text,
    device_cleanup_status text DEFAULT 'not_started'::text NOT NULL,
    device_cleanup_error text,
    spool_cleanup_status text DEFAULT 'not_started'::text NOT NULL,
    spool_cleanup_error text,
    object_cleanup_status text DEFAULT 'not_started'::text NOT NULL,
    object_cleanup_error text,
    queued_at timestamp with time zone,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    device_cleanup_attempts integer DEFAULT 0 NOT NULL,
    device_cleanup_next_attempt_at timestamp with time zone,
    object_cleanup_attempts integer DEFAULT 0 NOT NULL,
    object_cleanup_next_attempt_at timestamp with time zone,
    spool_cleanup_attempts integer DEFAULT 0 NOT NULL,
    spool_cleanup_next_attempt_at timestamp with time zone,
    created_by_key_hash text,
    cleanup_intent text DEFAULT 'none'::text NOT NULL,
    cleanup_lease_owner text,
    cleanup_lease_expires_at timestamp with time zone,
    cleanup_heartbeat_at timestamp with time zone,
    stage_started_at timestamp with time zone DEFAULT now() NOT NULL,
    publish_budget_used integer DEFAULT 0 NOT NULL,
    object_filename text DEFAULT 'video.mp4'::text NOT NULL,
    spool_path text,
    object_generation uuid DEFAULT gen_random_uuid() NOT NULL,
    object_upload_expires_at timestamp with time zone,
    execution_generation uuid,
    prompt_override text,
    params_locked_at timestamp with time zone,
    confirmed_at timestamp with time zone,
    confirmed_by_user_id bigint,
    confirmed_by_key_hash text,
    last_verify_verdict text,
    cancel_requested boolean DEFAULT false NOT NULL,
    CONSTRAINT video_publish_task_budget_check CHECK (((attempt_count >= 0) AND (publish_budget_used >= 0) AND (publish_budget_used <= attempt_count))),
    CONSTRAINT video_publish_task_cleanup_intent_check CHECK ((cleanup_intent = ANY (ARRAY['none'::text, 'finalize_success'::text, 'requeue_publish'::text, 'preserve_state'::text]))),
    CONSTRAINT video_publish_task_cleanup_owner_check CHECK ((((cleanup_intent = 'none'::text) AND (cleanup_lease_owner IS NULL) AND (cleanup_lease_expires_at IS NULL) AND (((status = 'running'::text) AND (lease_owner IS NOT NULL) AND (stage = ANY (ARRAY['downloading'::text, 'staging_device'::text, 'dispatching_artemis'::text, 'waiting_artemis'::text, 'verifying'::text])) AND (object_cleanup_status <> ALL (ARRAY['pending'::text, 'failed'::text]))) OR ((device_cleanup_status <> ALL (ARRAY['pending'::text, 'failed'::text])) AND (spool_cleanup_status <> ALL (ARRAY['pending'::text, 'failed'::text])) AND (object_cleanup_status <> ALL (ARRAY['pending'::text, 'failed'::text]))))) OR ((cleanup_intent = 'finalize_success'::text) AND (status = 'succeeded'::text) AND (stage = 'done'::text)) OR ((cleanup_intent = 'requeue_publish'::text) AND (status = 'pending'::text) AND (stage = ANY (ARRAY['queued'::text, 'waiting_device'::text])) AND (object_cleanup_status <> ALL (ARRAY['pending'::text, 'failed'::text]))) OR ((cleanup_intent = 'preserve_state'::text) AND (status = ANY (ARRAY['succeeded'::text, 'failed'::text, 'needs_review'::text, 'cancelled'::text])) AND (stage = 'done'::text)))),
    CONSTRAINT video_publish_task_cleanup_status_check CHECK (((device_cleanup_status = ANY (ARRAY['not_started'::text, 'pending'::text, 'succeeded'::text, 'failed'::text])) AND (spool_cleanup_status = ANY (ARRAY['not_started'::text, 'pending'::text, 'succeeded'::text, 'failed'::text])) AND (object_cleanup_status = ANY (ARRAY['not_started'::text, 'pending'::text, 'succeeded'::text, 'failed'::text])))),
    CONSTRAINT video_publish_task_size_check CHECK ((size_bytes > 0)),
    CONSTRAINT video_publish_task_stage_check CHECK ((stage = ANY (ARRAY['awaiting_upload'::text, 'queued'::text, 'waiting_device'::text, 'downloading'::text, 'staging_device'::text, 'dispatching_artemis'::text, 'waiting_artemis'::text, 'verifying'::text, 'cleaning'::text, 'done'::text]))),
    CONSTRAINT video_publish_task_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'running'::text, 'succeeded'::text, 'failed'::text, 'needs_review'::text, 'cancelled'::text]))),
    CONSTRAINT video_publish_task_status_stage_check CHECK ((((status = 'pending'::text) AND (stage = ANY (ARRAY['awaiting_upload'::text, 'queued'::text, 'waiting_device'::text]))) OR ((status = 'running'::text) AND (stage = ANY (ARRAY['downloading'::text, 'staging_device'::text, 'dispatching_artemis'::text, 'waiting_artemis'::text, 'verifying'::text]))) OR ((status = ANY (ARRAY['succeeded'::text, 'failed'::text, 'needs_review'::text, 'cancelled'::text])) AND (stage = 'done'::text))))
);


--
-- Name: video_publish_tasks_id_seq; Type: SEQUENCE; Schema: publishing; Owner: -
--

ALTER TABLE publishing.video_publish_tasks ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME publishing.video_publish_tasks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: worker_heartbeats; Type: TABLE; Schema: publishing; Owner: -
--

CREATE TABLE publishing.worker_heartbeats (
    instance_id text NOT NULL,
    hostname text NOT NULL,
    pid integer NOT NULL,
    status text NOT NULL,
    version text,
    started_at timestamp with time zone NOT NULL,
    heartbeat_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    device_status text DEFAULT 'unknown'::text NOT NULL,
    device_message text,
    CONSTRAINT worker_heartbeat_device_status_check CHECK ((device_status = ANY (ARRAY['ready'::text, 'busy'::text, 'offline'::text, 'locked'::text, 'unknown'::text]))),
    CONSTRAINT worker_heartbeat_status_check CHECK ((status = ANY (ARRAY['starting'::text, 'ready'::text, 'stopping'::text])))
);


--
-- Name: focused_spus; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.focused_spus (
    shop_pk bigint NOT NULL,
    spu_id text NOT NULL,
    active boolean DEFAULT true NOT NULL,
    added_by text,
    removed_by text,
    removed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_focused_spus_spu_id_length CHECK (((length(spu_id) >= 1) AND (length(spu_id) <= 128)))
);


--
-- Name: TABLE focused_spus; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON TABLE reporting.focused_spus IS '店铺级重点关注 SPU 当前状态；active=false 为软移除，非完整事件历史';


--
-- Name: product_cost_snapshots; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.product_cost_snapshots (
    id bigint NOT NULL,
    spu_pk bigint CONSTRAINT product_cost_snapshots_channel_product_id_not_null NOT NULL,
    cost_method text NOT NULL,
    unit_cost numeric(20,4) NOT NULL,
    currency text NOT NULL,
    valid_from timestamp with time zone DEFAULT now() NOT NULL,
    valid_to timestamp with time zone,
    calculation_version integer DEFAULT 1 NOT NULL,
    calculated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN product_cost_snapshots.id; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.id IS '主键。';


--
-- Name: COLUMN product_cost_snapshots.spu_pk; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.spu_pk IS 'TikTok SPU;FK;unique(snapshop 时段+SPU 唯一)。';


--
-- Name: COLUMN product_cost_snapshots.cost_method; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.cost_method IS '文本字段 NOT NULL。';


--
-- Name: COLUMN product_cost_snapshots.unit_cost; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.unit_cost IS '生效的单位进货价(从 purchase_order_lines 取最新)。';


--
-- Name: COLUMN product_cost_snapshots.currency; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.currency IS '币种(与 purchase_order_lines.unit_cost 一致)。';


--
-- Name: COLUMN product_cost_snapshots.valid_from; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.valid_from IS '时间戳字段 NOT NULL(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN product_cost_snapshots.valid_to; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.valid_to IS '时间戳字段(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN product_cost_snapshots.calculation_version; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.calculation_version IS '整数字段 NOT NULL。';


--
-- Name: COLUMN product_cost_snapshots.calculated_at; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.calculated_at IS '时间戳字段 NOT NULL(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN product_cost_snapshots.created_at; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.created_at IS '首次快照时间。';


--
-- Name: COLUMN product_cost_snapshots.updated_at; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_cost_snapshots.updated_at IS '最近重算时间(每 6h 刷一次)。';


--
-- Name: product_cost_snapshots_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

ALTER TABLE reporting.product_cost_snapshots ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME reporting.product_cost_snapshots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: product_profit_daily; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.product_profit_daily (
    id bigint NOT NULL,
    spu_pk bigint CONSTRAINT product_profit_daily_channel_product_id_not_null NOT NULL,
    profit_date date NOT NULL,
    units_sold numeric(20,4),
    gross_revenue numeric(20,4),
    estimated_cogs numeric(20,4),
    platform_fees numeric(20,4),
    shipping_cost numeric(20,4),
    refunds numeric(20,4),
    estimated_gross_profit numeric(20,4),
    currency text,
    cost_method text,
    calculation_version integer DEFAULT 1 NOT NULL,
    calculated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN product_profit_daily.id; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.id IS '主键。';


--
-- Name: COLUMN product_profit_daily.spu_pk; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.spu_pk IS 'TikTok SPU;FK;unique(SPU+day)。';


--
-- Name: COLUMN product_profit_daily.profit_date; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.profit_date IS '字段 NOT NULL。';


--
-- Name: COLUMN product_profit_daily.units_sold; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.units_sold IS '当日销售件数(distinct 订单行 quantity 求和)。';


--
-- Name: COLUMN product_profit_daily.gross_revenue; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.gross_revenue IS '总 GMV(未扣平台费)。';


--
-- Name: COLUMN product_profit_daily.estimated_cogs; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.estimated_cogs IS '数值字段(numeric/decimal)。';


--
-- Name: COLUMN product_profit_daily.platform_fees; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.platform_fees IS '平台抽佣 + 支付费。';


--
-- Name: COLUMN product_profit_daily.shipping_cost; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.shipping_cost IS '数值字段(numeric/decimal)。';


--
-- Name: COLUMN product_profit_daily.refunds; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.refunds IS '退款金额(负数)。';


--
-- Name: COLUMN product_profit_daily.estimated_gross_profit; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.estimated_gross_profit IS '数值字段(numeric/decimal)。';


--
-- Name: COLUMN product_profit_daily.currency; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.currency IS '币种。';


--
-- Name: COLUMN product_profit_daily.cost_method; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.cost_method IS '文本字段。';


--
-- Name: COLUMN product_profit_daily.calculation_version; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.calculation_version IS '整数字段 NOT NULL。';


--
-- Name: COLUMN product_profit_daily.calculated_at; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.calculated_at IS '时间戳字段 NOT NULL(per ADR-0001 双时间字段约定)。';


--
-- Name: COLUMN product_profit_daily.created_at; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.created_at IS '首次写入。';


--
-- Name: COLUMN product_profit_daily.updated_at; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.product_profit_daily.updated_at IS '最近重算(每 1h 跑一次)。';


--
-- Name: product_profit_daily_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

ALTER TABLE reporting.product_profit_daily ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME reporting.product_profit_daily_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: shop_fee_rate_estimates; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.shop_fee_rate_estimates (
    id bigint NOT NULL,
    shop_pk bigint NOT NULL,
    calculated_on date NOT NULL,
    lookback_days integer NOT NULL,
    fee_rate numeric(8,6) NOT NULL,
    kept_order_count integer CONSTRAINT shop_fee_rate_estimates_eligible_order_count_not_null NOT NULL,
    kept_line_gmv numeric(20,4) CONSTRAINT shop_fee_rate_estimates_line_gmv_covered_not_null NOT NULL,
    window_line_gmv numeric(20,4) CONSTRAINT shop_fee_rate_estimates_line_gmv_total_not_null NOT NULL,
    kept_share numeric(8,6) CONSTRAINT shop_fee_rate_estimates_coverage_ratio_not_null NOT NULL,
    total_fee numeric(20,4) NOT NULL,
    currency text NOT NULL,
    calculation_version text DEFAULT 'fee-v2'::text NOT NULL,
    calculated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_shop_fee_rate_est_kept_share CHECK (((kept_share >= (0)::numeric) AND (kept_share <= (1)::numeric))),
    CONSTRAINT ck_shop_fee_rate_est_rate CHECK (((fee_rate >= (0)::numeric) AND (fee_rate <= (1)::numeric)))
);


--
-- Name: TABLE shop_fee_rate_estimates; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON TABLE reporting.shop_fee_rate_estimates IS '店铺级平台抽成费率日快照（analytics.shop_fee_rate 任务每 24h 按近 N 天已结算订单 Σ|FEE|/Σline_gmv 重算）；无快照或快照过期 = 回退全局基线 0.308';


--
-- Name: COLUMN shop_fee_rate_estimates.fee_rate; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.shop_fee_rate_estimates.fee_rate IS '未退款(kept)订单的 GMV 加权平台抽成率 = sum(|FEE|) / sum(line_gmv)；line_gmv = 订单行 quantity*unit_price = 客户实付。只统计无客户退款的订单 —— 退款效应由页面公式的 (1-退款率) 单独扣，此处重复计入会高估未结算净收入';


--
-- Name: COLUMN shop_fee_rate_estimates.kept_order_count; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.shop_fee_rate_estimates.kept_order_count IS '参与费率计算的订单数（有 FEE 分项且无客户退款）';


--
-- Name: COLUMN shop_fee_rate_estimates.kept_line_gmv; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.shop_fee_rate_estimates.kept_line_gmv IS '费率分母：未退款且可观测(有 FEE)订单的 line_gmv 合计';


--
-- Name: COLUMN shop_fee_rate_estimates.window_line_gmv; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.shop_fee_rate_estimates.window_line_gmv IS '窗口内全部已结算订单的 line_gmv 合计（仅作上下文对比，不参与费率）';


--
-- Name: COLUMN shop_fee_rate_estimates.kept_share; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.shop_fee_rate_estimates.kept_share IS 'kept_line_gmv / window_line_gmv。余量 = 退款订单 + 缺 FEE 分项的订单；仅供观测，不作门槛';


--
-- Name: COLUMN shop_fee_rate_estimates.calculation_version; Type: COMMENT; Schema: reporting; Owner: -
--

COMMENT ON COLUMN reporting.shop_fee_rate_estimates.calculation_version IS 'fee-v2 = kept-only rate; fee-v1-legacy = ambiguous pre-v2 snapshot, retained for forensics but ignored by readers';


--
-- Name: shop_fee_rate_estimates_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

ALTER TABLE reporting.shop_fee_rate_estimates ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME reporting.shop_fee_rate_estimates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: artifacts; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.artifacts (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    attempt_id text NOT NULL,
    kind text NOT NULL,
    bucket text NOT NULL,
    object_key text NOT NULL,
    sha256 text NOT NULL,
    spec jsonb NOT NULL,
    CONSTRAINT artifacts_kind_check CHECK ((kind = ANY (ARRAY['raw'::text, 'final'::text])))
);


--
-- Name: asset_uploads; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.asset_uploads (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    quota_id text NOT NULL,
    sha256 text NOT NULL,
    file_name text NOT NULL,
    uploaded_at timestamp with time zone NOT NULL
);


--
-- Name: attempts; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.attempts (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    job_id text NOT NULL,
    number integer NOT NULL,
    quota_id text NOT NULL,
    reserved boolean NOT NULL,
    task_id text,
    cloud_status text,
    request_hash text,
    receipt jsonb NOT NULL,
    usage jsonb,
    error text,
    asset_hashes jsonb NOT NULL,
    lease_token text,
    lease_until timestamp with time zone,
    next_poll_at timestamp with time zone,
    last_polled_at timestamp with time zone,
    poll_failures integer NOT NULL,
    resolution jsonb
);


--
-- Name: batches; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.batches (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    request_hash text NOT NULL,
    mode text NOT NULL,
    status text NOT NULL,
    error text,
    config jsonb NOT NULL,
    created_by text,
    CONSTRAINT batches_mode_check CHECK ((mode = ANY (ARRAY['dry-run'::text, 'live'::text])))
);


--
-- Name: jobs; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.jobs (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    batch_id text NOT NULL,
    identity text NOT NULL,
    inputs jsonb NOT NULL,
    seed bigint NOT NULL,
    status text NOT NULL,
    error text,
    current_attempt_id text,
    CONSTRAINT jobs_seed_check CHECK (((seed >= 0) AND (seed <= '9007199254640991'::bigint)))
);


--
-- Name: profiles; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.profiles (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    credential_ref text NOT NULL,
    workflow_id text NOT NULL,
    instance_type text NOT NULL,
    concurrency integer NOT NULL,
    workflow_version_id text,
    CONSTRAINT profiles_concurrency_check CHECK (((concurrency >= 1) AND (concurrency <= 5))),
    CONSTRAINT profiles_instance_type_check CHECK ((instance_type = ANY (ARRAY['default'::text, 'plus'::text, 'ultra'::text])))
);


--
-- Name: quotas; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.quotas (
    id text NOT NULL,
    limit_count integer NOT NULL,
    paused_reason text,
    CONSTRAINT quotas_limit_count_check CHECK (((limit_count >= 1) AND (limit_count <= 5)))
);


--
-- Name: templates; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.templates (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    human_id bigint NOT NULL,
    name text NOT NULL,
    clips jsonb NOT NULL,
    CONSTRAINT templates_name_check CHECK ((name = ANY (ARRAY['A'::text, 'B'::text, 'C'::text])))
);


--
-- Name: workflow_versions; Type: TABLE; Schema: runninghub; Owner: -
--

CREATE TABLE runninghub.workflow_versions (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    workflow_id text NOT NULL,
    content_hash text NOT NULL,
    graph jsonb NOT NULL,
    validation jsonb NOT NULL
);


--
-- Name: api_keys; Type: TABLE; Schema: security; Owner: -
--

CREATE TABLE security.api_keys (
    id bigint NOT NULL,
    key_hash text NOT NULL,
    key_prefix text NOT NULL,
    name text,
    role text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone,
    rotated_to_key_hash text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN api_keys.id; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.id IS '主键。';


--
-- Name: COLUMN api_keys.key_hash; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.key_hash IS '文本字段 NOT NULL。';


--
-- Name: COLUMN api_keys.key_prefix; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.key_prefix IS 'API key 字符串前缀(明文),用于人工识别(整 key 哈希存储)。';


--
-- Name: COLUMN api_keys.name; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.name IS '人工可读名称(例如 ''BI dashboard'')。';


--
-- Name: COLUMN api_keys.role; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.role IS '角色:readonly < readwrite < admin,per middleware/auth.py::required_role()。';


--
-- Name: COLUMN api_keys.status; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.status IS '状态字段(枚举值见业务文档,默认/约束见 CHECK) NOT NULL。';


--
-- Name: COLUMN api_keys.created_at; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.created_at IS '创建时间。';


--
-- Name: COLUMN api_keys.last_used_at; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.last_used_at IS '最近一次使用时间(每次 auth 中间件更新)。';


--
-- Name: COLUMN api_keys.rotated_to_key_hash; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.rotated_to_key_hash IS '文本字段。';


--
-- Name: COLUMN api_keys.updated_at; Type: COMMENT; Schema: security; Owner: -
--

COMMENT ON COLUMN security.api_keys.updated_at IS '最近修改(例如修改 scopes / role 时刷新)。';


--
-- Name: api_keys_id_seq; Type: SEQUENCE; Schema: security; Owner: -
--

ALTER TABLE security.api_keys ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME security.api_keys_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: permissions; Type: TABLE; Schema: security; Owner: -
--

CREATE TABLE security.permissions (
    code text NOT NULL,
    kind text DEFAULT 'page'::text NOT NULL,
    name text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT permissions_kind_check CHECK ((kind = 'page'::text))
);


--
-- Name: role_permissions; Type: TABLE; Schema: security; Owner: -
--

CREATE TABLE security.role_permissions (
    role_code text NOT NULL,
    permission_code text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: roles; Type: TABLE; Schema: security; Owner: -
--

CREATE TABLE security.roles (
    code text NOT NULL,
    name text NOT NULL,
    description text,
    api_tier text DEFAULT 'readwrite'::text NOT NULL,
    is_builtin boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT roles_api_tier_check CHECK ((api_tier = ANY (ARRAY['readonly'::text, 'readwrite'::text, 'admin'::text])))
);


--
-- Name: user_roles; Type: TABLE; Schema: security; Owner: -
--

CREATE TABLE security.user_roles (
    user_id bigint NOT NULL,
    role_code text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: user_sessions; Type: TABLE; Schema: security; Owner: -
--

CREATE TABLE security.user_sessions (
    id bigint NOT NULL,
    token_hash bytea NOT NULL,
    user_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    last_seen_at timestamp with time zone,
    revoked_at timestamp with time zone,
    ip text,
    user_agent text
);


--
-- Name: user_sessions_id_seq; Type: SEQUENCE; Schema: security; Owner: -
--

ALTER TABLE security.user_sessions ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME security.user_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: users; Type: TABLE; Schema: security; Owner: -
--

CREATE TABLE security.users (
    id bigint NOT NULL,
    username text NOT NULL,
    display_name text NOT NULL,
    password_hash text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_login_at timestamp with time zone,
    password_changed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT users_status_check CHECK ((status = ANY (ARRAY['active'::text, 'disabled'::text])))
);


--
-- Name: users_id_seq; Type: SEQUENCE; Schema: security; Owner: -
--

ALTER TABLE security.users ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME security.users_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: enum_map id; Type: DEFAULT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.enum_map ALTER COLUMN id SET DEFAULT nextval('config.enum_map_id_seq'::regclass);


--
-- Name: runtime_config_revisions id; Type: DEFAULT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.runtime_config_revisions ALTER COLUMN id SET DEFAULT nextval('config.runtime_config_revisions_id_seq'::regclass);


--
-- Name: case_lines case_lines_pkey; Type: CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.case_lines
    ADD CONSTRAINT case_lines_pkey PRIMARY KEY (id);


--
-- Name: cases cases_pkey; Type: CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.cases
    ADD CONSTRAINT cases_pkey PRIMARY KEY (id);


--
-- Name: case_lines uq_case_lines_case_ext; Type: CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.case_lines
    ADD CONSTRAINT uq_case_lines_case_ext UNIQUE (case_id, external_case_line_id);


--
-- Name: cases uq_cases_account_ext; Type: CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.cases
    ADD CONSTRAINT uq_cases_account_ext UNIQUE (shop_pk, external_case_id);


--
-- Name: spu_deterioration_alerts spu_deterioration_alerts_pkey; Type: CONSTRAINT; Schema: analytics; Owner: -
--

ALTER TABLE ONLY analytics.spu_deterioration_alerts
    ADD CONSTRAINT spu_deterioration_alerts_pkey PRIMARY KEY (id);


--
-- Name: spu_deterioration_alerts uq_spu_deterioration_alert_anchor; Type: CONSTRAINT; Schema: analytics; Owner: -
--

ALTER TABLE ONLY analytics.spu_deterioration_alerts
    ADD CONSTRAINT uq_spu_deterioration_alert_anchor UNIQUE (shop_pk, spu_pk, anchor_date, window_days, layer);


--
-- Name: shops channel_accounts_pkey; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.shops
    ADD CONSTRAINT channel_accounts_pkey PRIMARY KEY (id);


--
-- Name: products_sku channel_product_variants_pkey; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_sku
    ADD CONSTRAINT channel_product_variants_pkey PRIMARY KEY (id);


--
-- Name: products_spu channel_products_pkey; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_spu
    ADD CONSTRAINT channel_products_pkey PRIMARY KEY (id);


--
-- Name: sales_order_line_price_observations sales_order_line_price_observations_pkey; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_line_price_observations
    ADD CONSTRAINT sales_order_line_price_observations_pkey PRIMARY KEY (id);


--
-- Name: sales_order_lines sales_order_lines_pkey; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_lines
    ADD CONSTRAINT sales_order_lines_pkey PRIMARY KEY (id);


--
-- Name: sales_orders sales_orders_pkey; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_orders
    ADD CONSTRAINT sales_orders_pkey PRIMARY KEY (id);


--
-- Name: shops uq_channel_accounts_platform_ext; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.shops
    ADD CONSTRAINT uq_channel_accounts_platform_ext UNIQUE (platform, shop_id);


--
-- Name: products_spu uq_channel_products_account_ext; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_spu
    ADD CONSTRAINT uq_channel_products_account_ext UNIQUE (shop_pk, spu_id);


--
-- Name: products_sku uq_channel_variants_product_ext; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_sku
    ADD CONSTRAINT uq_channel_variants_product_ext UNIQUE (spu_pk, sku_id);


--
-- Name: sales_order_lines uq_sales_order_lines_order_ext; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_lines
    ADD CONSTRAINT uq_sales_order_lines_order_ext UNIQUE (order_pk, external_line_id);


--
-- Name: sales_orders uq_sales_orders_account_ext; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_orders
    ADD CONSTRAINT uq_sales_orders_account_ext UNIQUE (shop_pk, order_id);


--
-- Name: sales_order_line_price_observations uq_solpo_line_semantic; Type: CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_line_price_observations
    ADD CONSTRAINT uq_solpo_line_semantic UNIQUE (shop_pk, order_pk, external_line_id, semantic_observation_hash);


--
-- Name: enum_map enum_map_pkey; Type: CONSTRAINT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.enum_map
    ADD CONSTRAINT enum_map_pkey PRIMARY KEY (id);


--
-- Name: runtime_config_items runtime_config_items_pkey; Type: CONSTRAINT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.runtime_config_items
    ADD CONSTRAINT runtime_config_items_pkey PRIMARY KEY (config_key);


--
-- Name: runtime_config_revisions runtime_config_revisions_pkey; Type: CONSTRAINT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.runtime_config_revisions
    ADD CONSTRAINT runtime_config_revisions_pkey PRIMARY KEY (id);


--
-- Name: runtime_config_secrets runtime_config_secrets_pkey; Type: CONSTRAINT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.runtime_config_secrets
    ADD CONSTRAINT runtime_config_secrets_pkey PRIMARY KEY (name);


--
-- Name: enum_map uq_enum_map_type_value; Type: CONSTRAINT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.enum_map
    ADD CONSTRAINT uq_enum_map_type_value UNIQUE (enum_type, enum_value);


--
-- Name: runtime_config_revisions uq_runtime_config_revision; Type: CONSTRAINT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.runtime_config_revisions
    ADD CONSTRAINT uq_runtime_config_revision UNIQUE (config_key, version);


--
-- Name: payouts payouts_pkey; Type: CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.payouts
    ADD CONSTRAINT payouts_pkey PRIMARY KEY (id);


--
-- Name: settlement_components settlement_components_pkey; Type: CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_components
    ADD CONSTRAINT settlement_components_pkey PRIMARY KEY (id);


--
-- Name: settlement_statements settlement_statements_pkey; Type: CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_statements
    ADD CONSTRAINT settlement_statements_pkey PRIMARY KEY (id);


--
-- Name: settlement_transactions settlement_transactions_pkey; Type: CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_transactions
    ADD CONSTRAINT settlement_transactions_pkey PRIMARY KEY (id);


--
-- Name: payouts uq_payouts_account_ext; Type: CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.payouts
    ADD CONSTRAINT uq_payouts_account_ext UNIQUE (shop_pk, external_payout_id);


--
-- Name: settlement_components uq_settlement_components_txn_code; Type: CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_components
    ADD CONSTRAINT uq_settlement_components_txn_code UNIQUE (transaction_id, component_code);


--
-- Name: settlement_transactions uq_settlement_txn_stmt_ext; Type: CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_transactions
    ADD CONSTRAINT uq_settlement_txn_stmt_ext UNIQUE (settlement_statement_id, external_transaction_id);


--
-- Name: shipments shipments_pkey; Type: CONSTRAINT; Schema: fulfillment; Owner: -
--

ALTER TABLE ONLY fulfillment.shipments
    ADD CONSTRAINT shipments_pkey PRIMARY KEY (id);


--
-- Name: tracking_events tracking_events_pkey; Type: CONSTRAINT; Schema: fulfillment; Owner: -
--

ALTER TABLE ONLY fulfillment.tracking_events
    ADD CONSTRAINT tracking_events_pkey PRIMARY KEY (id);


--
-- Name: shipments uq_shipments_order_ext; Type: CONSTRAINT; Schema: fulfillment; Owner: -
--

ALTER TABLE ONLY fulfillment.shipments
    ADD CONSTRAINT uq_shipments_order_ext UNIQUE (order_pk, external_package_id);


--
-- Name: tracking_events uq_tracking_events_shipment_key; Type: CONSTRAINT; Schema: fulfillment; Owner: -
--

ALTER TABLE ONLY fulfillment.tracking_events
    ADD CONSTRAINT uq_tracking_events_shipment_key UNIQUE (shipment_id, external_event_key);


--
-- Name: exchange_rate_snapshots exchange_rate_snapshots_pkey; Type: CONSTRAINT; Schema: fx; Owner: -
--

ALTER TABLE ONLY fx.exchange_rate_snapshots
    ADD CONSTRAINT exchange_rate_snapshots_pkey PRIMARY KEY (id);


--
-- Name: exchange_rates exchange_rates_pkey; Type: CONSTRAINT; Schema: fx; Owner: -
--

ALTER TABLE ONLY fx.exchange_rates
    ADD CONSTRAINT exchange_rates_pkey PRIMARY KEY (id);


--
-- Name: exchange_rates uq_fx_rates_snapshot_target; Type: CONSTRAINT; Schema: fx; Owner: -
--

ALTER TABLE ONLY fx.exchange_rates
    ADD CONSTRAINT uq_fx_rates_snapshot_target UNIQUE (snapshot_id, target_code);


--
-- Name: exchange_rate_snapshots uq_fx_snapshots_base_update; Type: CONSTRAINT; Schema: fx; Owner: -
--

ALTER TABLE ONLY fx.exchange_rate_snapshots
    ADD CONSTRAINT uq_fx_snapshots_base_update UNIQUE (base_code, upstream_last_update);


--
-- Name: credentials credentials_pkey; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.credentials
    ADD CONSTRAINT credentials_pkey PRIMARY KEY (id);


--
-- Name: oauth_states oauth_states_pkey; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.oauth_states
    ADD CONSTRAINT oauth_states_pkey PRIMARY KEY (id);


--
-- Name: raw_records raw_records_pkey; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.raw_records
    ADD CONSTRAINT raw_records_pkey PRIMARY KEY (id);


--
-- Name: sync_cursors sync_cursors_pkey; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.sync_cursors
    ADD CONSTRAINT sync_cursors_pkey PRIMARY KEY (id);


--
-- Name: sync_issues sync_issues_pkey; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.sync_issues
    ADD CONSTRAINT sync_issues_pkey PRIMARY KEY (id);


--
-- Name: sync_jobs sync_jobs_pkey; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.sync_jobs
    ADD CONSTRAINT sync_jobs_pkey PRIMARY KEY (id);


--
-- Name: tiktok_app_credentials tiktok_app_credentials_pkey; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.tiktok_app_credentials
    ADD CONSTRAINT tiktok_app_credentials_pkey PRIMARY KEY (id);


--
-- Name: credentials uq_credentials_provider_account; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.credentials
    ADD CONSTRAINT uq_credentials_provider_account UNIQUE (provider, external_account_id);


--
-- Name: oauth_states uq_oauth_states_hash; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.oauth_states
    ADD CONSTRAINT uq_oauth_states_hash UNIQUE (state_hash);


--
-- Name: sync_cursors uq_sync_cursors_job_scope; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.sync_cursors
    ADD CONSTRAINT uq_sync_cursors_job_scope UNIQUE (job_name, scope);


--
-- Name: tiktok_app_credentials uq_tiktok_shop_app_service; Type: CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.tiktok_app_credentials
    ADD CONSTRAINT uq_tiktok_shop_app_service UNIQUE (shop_pk, service_id);


--
-- Name: digital_human_assets digital_human_assets_pkey; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_human_assets
    ADD CONSTRAINT digital_human_assets_pkey PRIMARY KEY (id);


--
-- Name: digital_human_packs digital_human_packs_pkey; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_human_packs
    ADD CONSTRAINT digital_human_packs_pkey PRIMARY KEY (digital_human_id, pack_id);


--
-- Name: digital_humans digital_humans_pkey; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_humans
    ADD CONSTRAINT digital_humans_pkey PRIMARY KEY (id);


--
-- Name: media_assets media_assets_pkey; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.media_assets
    ADD CONSTRAINT media_assets_pkey PRIMARY KEY (id);


--
-- Name: media_pack_videos media_pack_videos_pkey; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.media_pack_videos
    ADD CONSTRAINT media_pack_videos_pkey PRIMARY KEY (pack_id, asset_id);


--
-- Name: media_packs media_packs_pkey; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.media_packs
    ADD CONSTRAINT media_packs_pkey PRIMARY KEY (id);


--
-- Name: digital_human_assets uq_digital_human_assets_pair; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_human_assets
    ADD CONSTRAINT uq_digital_human_assets_pair UNIQUE (digital_human_id, asset_id);


--
-- Name: media_packs uq_media_packs_creation_token; Type: CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.media_packs
    ADD CONSTRAINT uq_media_packs_creation_token UNIQUE (creation_token);


--
-- Name: package_gift_items package_gift_items_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_gift_items
    ADD CONSTRAINT package_gift_items_pkey PRIMARY KEY (id);


--
-- Name: package_items package_items_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_items
    ADD CONSTRAINT package_items_pkey PRIMARY KEY (id);


--
-- Name: package_raw_records package_raw_records_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_raw_records
    ADD CONSTRAINT package_raw_records_pkey PRIMARY KEY (id);


--
-- Name: packages packages_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.packages
    ADD CONSTRAINT packages_pkey PRIMARY KEY (id);


--
-- Name: purchase_order_raw_records purchase_order_raw_records_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.purchase_order_raw_records
    ADD CONSTRAINT purchase_order_raw_records_pkey PRIMARY KEY (id);


--
-- Name: purchase_prices purchase_prices_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.purchase_prices
    ADD CONSTRAINT purchase_prices_pkey PRIMARY KEY (id);


--
-- Name: sync_cursors sync_cursors_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.sync_cursors
    ADD CONSTRAINT sync_cursors_pkey PRIMARY KEY (id);


--
-- Name: sync_issues sync_issues_pkey; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.sync_issues
    ADD CONSTRAINT sync_issues_pkey PRIMARY KEY (id);


--
-- Name: package_gift_items uq_miaoshou_package_gifts_package_external; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_gift_items
    ADD CONSTRAINT uq_miaoshou_package_gifts_package_external UNIQUE (package_id, external_gift_item_id);


--
-- Name: package_items uq_miaoshou_package_items_package_external; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_items
    ADD CONSTRAINT uq_miaoshou_package_items_package_external UNIQUE (package_id, external_package_item_id);


--
-- Name: packages uq_miaoshou_packages_credential_external; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.packages
    ADD CONSTRAINT uq_miaoshou_packages_credential_external UNIQUE (credential_id, external_package_id);


--
-- Name: purchase_prices uq_miaoshou_purchase_price_credential_shop_spu; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.purchase_prices
    ADD CONSTRAINT uq_miaoshou_purchase_price_credential_shop_spu UNIQUE (credential_id, miaoshou_shop_id, spu_id);


--
-- Name: purchase_order_raw_records uq_miaoshou_purchase_raw_credential_order_hash; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.purchase_order_raw_records
    ADD CONSTRAINT uq_miaoshou_purchase_raw_credential_order_hash UNIQUE (credential_id, external_purchase_order_id, payload_hash);


--
-- Name: sync_cursors uq_miaoshou_sync_cursors_credential_resource; Type: CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.sync_cursors
    ADD CONSTRAINT uq_miaoshou_sync_cursors_credential_resource UNIQUE (credential_id, resource);


--
-- Name: ad_campaigns ad_campaigns_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_campaigns
    ADD CONSTRAINT ad_campaigns_pkey PRIMARY KEY (seller_id, advertiser_id, campaign_id);


--
-- Name: ad_coverage_daily ad_coverage_daily_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_coverage_daily
    ADD CONSTRAINT ad_coverage_daily_pkey PRIMARY KEY (id);


--
-- Name: ad_daily ad_daily_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_daily
    ADD CONSTRAINT ad_daily_pkey PRIMARY KEY (id);


--
-- Name: ad_raw_log ad_raw_log_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_raw_log
    ADD CONSTRAINT ad_raw_log_pkey PRIMARY KEY (id);


--
-- Name: ad_today ad_today_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_today
    ADD CONSTRAINT ad_today_pkey PRIMARY KEY (id);


--
-- Name: after_sale_items after_sale_items_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.after_sale_items
    ADD CONSTRAINT after_sale_items_pkey PRIMARY KEY (id);


--
-- Name: after_sales after_sales_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.after_sales
    ADD CONSTRAINT after_sales_pkey PRIMARY KEY (id);


--
-- Name: alibaba_order_details alibaba_order_details_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.alibaba_order_details
    ADD CONSTRAINT alibaba_order_details_pkey PRIMARY KEY (id);


--
-- Name: alibaba_orders alibaba_orders_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.alibaba_orders
    ADD CONSTRAINT alibaba_orders_pkey PRIMARY KEY (id);


--
-- Name: alibaba_refunds alibaba_refunds_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.alibaba_refunds
    ADD CONSTRAINT alibaba_refunds_pkey PRIMARY KEY (id);


--
-- Name: buy_assistant_refunds buy_assistant_refunds_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.buy_assistant_refunds
    ADD CONSTRAINT buy_assistant_refunds_pkey PRIMARY KEY (id);


--
-- Name: campaign_opt_logs campaign_opt_logs_log_id_key; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.campaign_opt_logs
    ADD CONSTRAINT campaign_opt_logs_log_id_key UNIQUE (log_id);


--
-- Name: campaign_opt_logs campaign_opt_logs_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.campaign_opt_logs
    ADD CONSTRAINT campaign_opt_logs_pkey PRIMARY KEY (id);


--
-- Name: ad_raw_log ck_ad_raw_log_kind; Type: CHECK CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE plugin.ad_raw_log
    ADD CONSTRAINT ck_ad_raw_log_kind CHECK ((kind = ANY (ARRAY['daily'::text, 'today'::text, 'campaignSnapshot'::text]))) NOT VALID;


--
-- Name: intercept_configs intercept_configs_domain_endpoint_unique; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercept_configs
    ADD CONSTRAINT intercept_configs_domain_endpoint_unique UNIQUE (domain, endpoint);


--
-- Name: intercept_configs intercept_configs_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercept_configs
    ADD CONSTRAINT intercept_configs_pkey PRIMARY KEY (id);


--
-- Name: intercept_sessions intercept_sessions_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercept_sessions
    ADD CONSTRAINT intercept_sessions_pkey PRIMARY KEY (id);


--
-- Name: intercept_sessions intercept_sessions_session_id_key; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercept_sessions
    ADD CONSTRAINT intercept_sessions_session_id_key UNIQUE (session_id);


--
-- Name: intercept_sync_cursors intercept_sync_cursors_cursor_key_key; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercept_sync_cursors
    ADD CONSTRAINT intercept_sync_cursors_cursor_key_key UNIQUE (cursor_key);


--
-- Name: intercept_sync_cursors intercept_sync_cursors_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercept_sync_cursors
    ADD CONSTRAINT intercept_sync_cursors_pkey PRIMARY KEY (id);


--
-- Name: intercepted_requests intercepted_requests_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercepted_requests
    ADD CONSTRAINT intercepted_requests_pkey PRIMARY KEY (id);


--
-- Name: intercepted_requests intercepted_requests_request_id_key; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.intercepted_requests
    ADD CONSTRAINT intercepted_requests_request_id_key UNIQUE (request_id);


--
-- Name: monitor_health monitor_health_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.monitor_health
    ADD CONSTRAINT monitor_health_pkey PRIMARY KEY (shop_id);


--
-- Name: order_details order_details_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.order_details
    ADD CONSTRAINT order_details_pkey PRIMARY KEY (id);


--
-- Name: order_lines order_lines_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.order_lines
    ADD CONSTRAINT order_lines_pkey PRIMARY KEY (id);


--
-- Name: order_timeline order_timeline_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.order_timeline
    ADD CONSTRAINT order_timeline_pkey PRIMARY KEY (id);


--
-- Name: orders orders_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.orders
    ADD CONSTRAINT orders_pkey PRIMARY KEY (id);


--
-- Name: plugin_logs plugin_logs_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.plugin_logs
    ADD CONSTRAINT plugin_logs_pkey PRIMARY KEY (id);


--
-- Name: settlement_details settlement_details_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.settlement_details
    ADD CONSTRAINT settlement_details_pkey PRIMARY KEY (id);


--
-- Name: settlements settlements_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.settlements
    ADD CONSTRAINT settlements_pkey PRIMARY KEY (id);


--
-- Name: shipments shipments_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.shipments
    ADD CONSTRAINT shipments_pkey PRIMARY KEY (id);


--
-- Name: tracking_events tracking_events_pkey; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.tracking_events
    ADD CONSTRAINT tracking_events_pkey PRIMARY KEY (id);


--
-- Name: ad_coverage_daily uq_ad_coverage_daily; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_coverage_daily
    ADD CONSTRAINT uq_ad_coverage_daily UNIQUE (seller_id, advertiser_id, endpoint, campaign_id, kind, day);


--
-- Name: ad_daily uq_ad_daily; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_daily
    ADD CONSTRAINT uq_ad_daily UNIQUE (seller_id, advertiser_id, endpoint, campaign_id, product_id, day);


--
-- Name: ad_today uq_ad_today; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.ad_today
    ADD CONSTRAINT uq_ad_today UNIQUE (seller_id, advertiser_id, endpoint, campaign_id, product_id, day);


--
-- Name: after_sale_items uq_after_sale_items_shop_line; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.after_sale_items
    ADD CONSTRAINT uq_after_sale_items_shop_line UNIQUE (shop_id, line_item_id);


--
-- Name: after_sales uq_after_sales_shop_cancel; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.after_sales
    ADD CONSTRAINT uq_after_sales_shop_cancel UNIQUE (shop_id, cancel_id);


--
-- Name: alibaba_order_details uq_alibaba_order_details_account_order; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.alibaba_order_details
    ADD CONSTRAINT uq_alibaba_order_details_account_order UNIQUE (account_id, order_id);


--
-- Name: alibaba_orders uq_alibaba_orders_account_order; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.alibaba_orders
    ADD CONSTRAINT uq_alibaba_orders_account_order UNIQUE (account_id, order_id);


--
-- Name: alibaba_refunds uq_alibaba_refunds_account_refund; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.alibaba_refunds
    ADD CONSTRAINT uq_alibaba_refunds_account_refund UNIQUE (account_id, refund_id);


--
-- Name: buy_assistant_refunds uq_buy_assistant_refunds_order_no; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.buy_assistant_refunds
    ADD CONSTRAINT uq_buy_assistant_refunds_order_no UNIQUE (order_no);


--
-- Name: order_details uq_order_details_shop_order; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.order_details
    ADD CONSTRAINT uq_order_details_shop_order UNIQUE (shop_id, order_id);


--
-- Name: order_lines uq_order_lines_order_sku; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.order_lines
    ADD CONSTRAINT uq_order_lines_order_sku UNIQUE (shop_id, order_id, sku_id);


--
-- Name: order_timeline uq_order_timeline_shop_order_idx; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.order_timeline
    ADD CONSTRAINT uq_order_timeline_shop_order_idx UNIQUE (shop_id, order_id, event_index);


--
-- Name: orders uq_orders_shop_order; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.orders
    ADD CONSTRAINT uq_orders_shop_order UNIQUE (shop_id, order_id);


--
-- Name: settlement_details uq_settlement_details_shop_sku; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.settlement_details
    ADD CONSTRAINT uq_settlement_details_shop_sku UNIQUE (shop_id, sku_detail_id);


--
-- Name: settlements uq_settlements_shop_stmt; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.settlements
    ADD CONSTRAINT uq_settlements_shop_stmt UNIQUE (shop_id, statement_id, statement_version);


--
-- Name: shipments uq_shipments_shop_pkg; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.shipments
    ADD CONSTRAINT uq_shipments_shop_pkg UNIQUE (shop_id, package_id);


--
-- Name: tracking_events uq_tracking_events_pkg_key; Type: CONSTRAINT; Schema: plugin; Owner: -
--

ALTER TABLE ONLY plugin.tracking_events
    ADD CONSTRAINT uq_tracking_events_pkg_key UNIQUE (shop_id, package_id, event_key);


--
-- Name: manual_product_costs manual_product_costs_pkey; Type: CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.manual_product_costs
    ADD CONSTRAINT manual_product_costs_pkey PRIMARY KEY (id);


--
-- Name: procurement_accounts procurement_accounts_pkey; Type: CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.procurement_accounts
    ADD CONSTRAINT procurement_accounts_pkey PRIMARY KEY (id);


--
-- Name: procurement_products procurement_products_pkey; Type: CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.procurement_products
    ADD CONSTRAINT procurement_products_pkey PRIMARY KEY (id);


--
-- Name: spu_images spu_images_object_key_key; Type: CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.spu_images
    ADD CONSTRAINT spu_images_object_key_key UNIQUE (object_key);


--
-- Name: spu_images spu_images_pkey; Type: CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.spu_images
    ADD CONSTRAINT spu_images_pkey PRIMARY KEY (id);


--
-- Name: procurement_accounts uq_procurement_accounts_provider_ext; Type: CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.procurement_accounts
    ADD CONSTRAINT uq_procurement_accounts_provider_ext UNIQUE (provider, external_account_id);


--
-- Name: procurement_products uq_procurement_products_account_ext; Type: CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.procurement_products
    ADD CONSTRAINT uq_procurement_products_account_ext UNIQUE (procurement_account_id, external_product_id);


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: daily_actions daily_actions_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_actions
    ADD CONSTRAINT daily_actions_pkey PRIMARY KEY (id);


--
-- Name: daily_batches daily_batches_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_batches
    ADD CONSTRAINT daily_batches_pkey PRIMARY KEY (id);


--
-- Name: daily_commands daily_commands_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_commands
    ADD CONSTRAINT daily_commands_pkey PRIMARY KEY (id);


--
-- Name: daily_device_bindings daily_device_bindings_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_device_bindings
    ADD CONSTRAINT daily_device_bindings_pkey PRIMARY KEY (device_serial);


--
-- Name: daily_events daily_events_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_events
    ADD CONSTRAINT daily_events_pkey PRIMARY KEY (id);


--
-- Name: daily_execution_sessions daily_execution_sessions_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_execution_sessions
    ADD CONSTRAINT daily_execution_sessions_pkey PRIMARY KEY (id);


--
-- Name: daily_executor_grants daily_executor_grants_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_executor_grants
    ADD CONSTRAINT daily_executor_grants_pkey PRIMARY KEY (actor);


--
-- Name: daily_holds daily_holds_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_holds
    ADD CONSTRAINT daily_holds_pkey PRIMARY KEY (id);


--
-- Name: daily_notifications daily_notifications_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_notifications
    ADD CONSTRAINT daily_notifications_pkey PRIMARY KEY (id);


--
-- Name: daily_recovery_rounds daily_recovery_rounds_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_recovery_rounds
    ADD CONSTRAINT daily_recovery_rounds_pkey PRIMARY KEY (id);


--
-- Name: daily_resource_leases daily_resource_leases_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_resource_leases
    ADD CONSTRAINT daily_resource_leases_pkey PRIMARY KEY (resource_key);


--
-- Name: daily_store_plans daily_store_plans_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_store_plans
    ADD CONSTRAINT daily_store_plans_pkey PRIMARY KEY (id);


--
-- Name: daily_video_tasks daily_video_tasks_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_video_tasks
    ADD CONSTRAINT daily_video_tasks_pkey PRIMARY KEY (id);


--
-- Name: daily_actions uq_daily_action_logical; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_actions
    ADD CONSTRAINT uq_daily_action_logical UNIQUE (logical_key);


--
-- Name: daily_commands uq_daily_command_request; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_commands
    ADD CONSTRAINT uq_daily_command_request UNIQUE (actor, operation, request_id);


--
-- Name: daily_device_bindings uq_daily_device_binding_machine; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_device_bindings
    ADD CONSTRAINT uq_daily_device_binding_machine UNIQUE (shop_pk, machine_index);


--
-- Name: daily_events uq_daily_event_key; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_events
    ADD CONSTRAINT uq_daily_event_key UNIQUE (event_key);


--
-- Name: daily_events uq_daily_event_sequence; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_events
    ADD CONSTRAINT uq_daily_event_sequence UNIQUE (action_id, sequence);


--
-- Name: daily_notifications uq_daily_notification_dedupe; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_notifications
    ADD CONSTRAINT uq_daily_notification_dedupe UNIQUE (dedupe_key);


--
-- Name: daily_recovery_rounds uq_daily_recovery_round; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_recovery_rounds
    ADD CONSTRAINT uq_daily_recovery_round UNIQUE (batch_id, device_serial, round_no);


--
-- Name: daily_execution_sessions uq_daily_session_request; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_execution_sessions
    ADD CONSTRAINT uq_daily_session_request UNIQUE (actor, request_id);


--
-- Name: daily_store_plans uq_daily_store_plan; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_store_plans
    ADD CONSTRAINT uq_daily_store_plan UNIQUE (batch_id, shop_pk);


--
-- Name: daily_video_tasks uq_daily_video_intent; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_video_tasks
    ADD CONSTRAINT uq_daily_video_intent UNIQUE (plan_id, publication_key);


--
-- Name: video_publish_attempts uq_video_publish_attempt_task_seq; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_attempts
    ADD CONSTRAINT uq_video_publish_attempt_task_seq UNIQUE (task_id, sequence_no);


--
-- Name: video_publish_confirmations uq_video_publish_confirmation_request_id; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_confirmations
    ADD CONSTRAINT uq_video_publish_confirmation_request_id UNIQUE (request_id);


--
-- Name: video_publish_tasks uq_video_publish_execution_generation; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_tasks
    ADD CONSTRAINT uq_video_publish_execution_generation UNIQUE (execution_generation);


--
-- Name: video_publish_tasks uq_video_publish_object_generation; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_tasks
    ADD CONSTRAINT uq_video_publish_object_generation UNIQUE (object_generation);


--
-- Name: video_publish_attempts video_publish_attempts_artemis_session_id_key; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_attempts
    ADD CONSTRAINT video_publish_attempts_artemis_session_id_key UNIQUE (artemis_session_id);


--
-- Name: video_publish_attempts video_publish_attempts_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_attempts
    ADD CONSTRAINT video_publish_attempts_pkey PRIMARY KEY (id);


--
-- Name: video_publish_confirmations video_publish_confirmations_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_confirmations
    ADD CONSTRAINT video_publish_confirmations_pkey PRIMARY KEY (id);


--
-- Name: video_publish_tasks video_publish_tasks_client_request_id_key; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_tasks
    ADD CONSTRAINT video_publish_tasks_client_request_id_key UNIQUE (client_request_id);


--
-- Name: video_publish_tasks video_publish_tasks_object_key_key; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_tasks
    ADD CONSTRAINT video_publish_tasks_object_key_key UNIQUE (object_key);


--
-- Name: video_publish_tasks video_publish_tasks_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_tasks
    ADD CONSTRAINT video_publish_tasks_pkey PRIMARY KEY (id);


--
-- Name: video_publish_tasks video_publish_tasks_public_id_key; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_tasks
    ADD CONSTRAINT video_publish_tasks_public_id_key UNIQUE (public_id);


--
-- Name: worker_heartbeats worker_heartbeats_pkey; Type: CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.worker_heartbeats
    ADD CONSTRAINT worker_heartbeats_pkey PRIMARY KEY (instance_id);


--
-- Name: focused_spus pk_focused_spus; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.focused_spus
    ADD CONSTRAINT pk_focused_spus PRIMARY KEY (shop_pk, spu_id);


--
-- Name: product_cost_snapshots product_cost_snapshots_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.product_cost_snapshots
    ADD CONSTRAINT product_cost_snapshots_pkey PRIMARY KEY (id);


--
-- Name: product_profit_daily product_profit_daily_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.product_profit_daily
    ADD CONSTRAINT product_profit_daily_pkey PRIMARY KEY (id);


--
-- Name: shop_fee_rate_estimates shop_fee_rate_estimates_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.shop_fee_rate_estimates
    ADD CONSTRAINT shop_fee_rate_estimates_pkey PRIMARY KEY (id);


--
-- Name: product_cost_snapshots uq_cost_snapshots_pivot_version; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.product_cost_snapshots
    ADD CONSTRAINT uq_cost_snapshots_pivot_version UNIQUE (spu_pk, valid_from, calculation_version);


--
-- Name: product_profit_daily uq_profit_daily_pivot_version; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.product_profit_daily
    ADD CONSTRAINT uq_profit_daily_pivot_version UNIQUE (spu_pk, profit_date, calculation_version);


--
-- Name: shop_fee_rate_estimates uq_shop_fee_rate_est_shop_day; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.shop_fee_rate_estimates
    ADD CONSTRAINT uq_shop_fee_rate_est_shop_day UNIQUE (shop_pk, calculated_on);


--
-- Name: artifacts artifacts_attempt_id_kind_key; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.artifacts
    ADD CONSTRAINT artifacts_attempt_id_kind_key UNIQUE (attempt_id, kind);


--
-- Name: artifacts artifacts_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.artifacts
    ADD CONSTRAINT artifacts_pkey PRIMARY KEY (id);


--
-- Name: asset_uploads asset_uploads_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.asset_uploads
    ADD CONSTRAINT asset_uploads_pkey PRIMARY KEY (id);


--
-- Name: asset_uploads asset_uploads_quota_id_sha256_key; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.asset_uploads
    ADD CONSTRAINT asset_uploads_quota_id_sha256_key UNIQUE (quota_id, sha256);


--
-- Name: attempts attempts_job_id_number_key; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.attempts
    ADD CONSTRAINT attempts_job_id_number_key UNIQUE (job_id, number);


--
-- Name: attempts attempts_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.attempts
    ADD CONSTRAINT attempts_pkey PRIMARY KEY (id);


--
-- Name: attempts attempts_task_id_key; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.attempts
    ADD CONSTRAINT attempts_task_id_key UNIQUE (task_id);


--
-- Name: batches batches_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.batches
    ADD CONSTRAINT batches_pkey PRIMARY KEY (id);


--
-- Name: jobs jobs_batch_id_identity_key; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.jobs
    ADD CONSTRAINT jobs_batch_id_identity_key UNIQUE (batch_id, identity);


--
-- Name: jobs jobs_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.jobs
    ADD CONSTRAINT jobs_pkey PRIMARY KEY (id);


--
-- Name: profiles profiles_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.profiles
    ADD CONSTRAINT profiles_pkey PRIMARY KEY (id);


--
-- Name: quotas quotas_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.quotas
    ADD CONSTRAINT quotas_pkey PRIMARY KEY (id);


--
-- Name: templates templates_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.templates
    ADD CONSTRAINT templates_pkey PRIMARY KEY (id);


--
-- Name: workflow_versions workflow_versions_pkey; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.workflow_versions
    ADD CONSTRAINT workflow_versions_pkey PRIMARY KEY (id);


--
-- Name: workflow_versions workflow_versions_workflow_id_content_hash_key; Type: CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.workflow_versions
    ADD CONSTRAINT workflow_versions_workflow_id_content_hash_key UNIQUE (workflow_id, content_hash);


--
-- Name: api_keys api_keys_pkey; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.api_keys
    ADD CONSTRAINT api_keys_pkey PRIMARY KEY (id);


--
-- Name: api_keys ix_api_keys_key_hash; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.api_keys
    ADD CONSTRAINT ix_api_keys_key_hash UNIQUE (key_hash);


--
-- Name: permissions permissions_pkey; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.permissions
    ADD CONSTRAINT permissions_pkey PRIMARY KEY (code);


--
-- Name: role_permissions role_permissions_pkey; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.role_permissions
    ADD CONSTRAINT role_permissions_pkey PRIMARY KEY (role_code, permission_code);


--
-- Name: roles roles_pkey; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.roles
    ADD CONSTRAINT roles_pkey PRIMARY KEY (code);


--
-- Name: user_roles user_roles_pkey; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.user_roles
    ADD CONSTRAINT user_roles_pkey PRIMARY KEY (user_id, role_code);


--
-- Name: user_sessions user_sessions_pkey; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.user_sessions
    ADD CONSTRAINT user_sessions_pkey PRIMARY KEY (id);


--
-- Name: user_sessions user_sessions_token_key; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.user_sessions
    ADD CONSTRAINT user_sessions_token_key UNIQUE (token_hash);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: users users_username_key; Type: CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.users
    ADD CONSTRAINT users_username_key UNIQUE (username);


--
-- Name: ix_case_lines_sales_order_line; Type: INDEX; Schema: after_sales; Owner: -
--

CREATE INDEX ix_case_lines_sales_order_line ON after_sales.case_lines USING btree (sales_order_line_id);


--
-- Name: ix_cases_case_type_status; Type: INDEX; Schema: after_sales; Owner: -
--

CREATE INDEX ix_cases_case_type_status ON after_sales.cases USING btree (case_type, status);


--
-- Name: ix_cases_sales_order; Type: INDEX; Schema: after_sales; Owner: -
--

CREATE INDEX ix_cases_sales_order ON after_sales.cases USING btree (order_pk);


--
-- Name: ix_spu_deterioration_alert_latest; Type: INDEX; Schema: analytics; Owner: -
--

CREATE INDEX ix_spu_deterioration_alert_latest ON analytics.spu_deterioration_alerts USING btree (anchor_date, severity);


--
-- Name: ix_spu_deterioration_alert_severity; Type: INDEX; Schema: analytics; Owner: -
--

CREATE INDEX ix_spu_deterioration_alert_severity ON analytics.spu_deterioration_alerts USING btree (severity, window_days);


--
-- Name: ix_spu_deterioration_alert_shop; Type: INDEX; Schema: analytics; Owner: -
--

CREATE INDEX ix_spu_deterioration_alert_shop ON analytics.spu_deterioration_alerts USING btree (shop_pk, anchor_date);


--
-- Name: ix_channel_accounts_status; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_channel_accounts_status ON commerce.shops USING btree (status);


--
-- Name: ix_channel_products_status; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_channel_products_status ON commerce.products_spu USING btree (status);


--
-- Name: ix_channel_variants_seller_sku; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_channel_variants_seller_sku ON commerce.products_sku USING btree (seller_sku);


--
-- Name: ix_sales_order_lines_channel_product; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_sales_order_lines_channel_product ON commerce.sales_order_lines USING btree (spu_pk);


--
-- Name: ix_sales_order_lines_channel_variant; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_sales_order_lines_channel_variant ON commerce.sales_order_lines USING btree (sku_pk);


--
-- Name: ix_sales_order_lines_spu_order; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_sales_order_lines_spu_order ON commerce.sales_order_lines USING btree (spu_pk, order_pk) INCLUDE (id, quantity, unit_price);


--
-- Name: ix_sales_orders_paid_at; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_sales_orders_paid_at ON commerce.sales_orders USING btree (paid_at);


--
-- Name: ix_sales_orders_status; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_sales_orders_status ON commerce.sales_orders USING btree (status);


--
-- Name: ix_solpo_line_version; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_solpo_line_version ON commerce.sales_order_line_price_observations USING btree (shop_pk, order_pk, external_line_id, source_order_version_at, source_captured_at, semantic_observation_hash);


--
-- Name: ix_solpo_spu_capture; Type: INDEX; Schema: commerce; Owner: -
--

CREATE INDEX ix_solpo_spu_capture ON commerce.sales_order_line_price_observations USING btree (shop_pk, spu_pk, source_captured_at);


--
-- Name: ix_enum_map_type; Type: INDEX; Schema: config; Owner: -
--

CREATE INDEX ix_enum_map_type ON config.enum_map USING btree (enum_type);


--
-- Name: ix_runtime_config_items_active; Type: INDEX; Schema: config; Owner: -
--

CREATE INDEX ix_runtime_config_items_active ON config.runtime_config_items USING btree (config_key) WHERE (retired_at IS NULL);


--
-- Name: ix_runtime_config_revisions_key_version; Type: INDEX; Schema: config; Owner: -
--

CREATE INDEX ix_runtime_config_revisions_key_version ON config.runtime_config_revisions USING btree (config_key, version DESC);


--
-- Name: ix_runtime_config_secrets_active; Type: INDEX; Schema: config; Owner: -
--

CREATE INDEX ix_runtime_config_secrets_active ON config.runtime_config_secrets USING btree (name) WHERE (retired_at IS NULL);


--
-- Name: ix_payouts_status; Type: INDEX; Schema: finance; Owner: -
--

CREATE INDEX ix_payouts_status ON finance.payouts USING btree (status);


--
-- Name: ix_settlement_components_code; Type: INDEX; Schema: finance; Owner: -
--

CREATE INDEX ix_settlement_components_code ON finance.settlement_components USING btree (component_code);


--
-- Name: ix_settlement_statements_statement_time; Type: INDEX; Schema: finance; Owner: -
--

CREATE INDEX ix_settlement_statements_statement_time ON finance.settlement_statements USING btree (statement_time);


--
-- Name: ix_settlement_txn_case; Type: INDEX; Schema: finance; Owner: -
--

CREATE INDEX ix_settlement_txn_case ON finance.settlement_transactions USING btree (after_sales_case_id);


--
-- Name: ix_settlement_txn_order_line; Type: INDEX; Schema: finance; Owner: -
--

CREATE INDEX ix_settlement_txn_order_line ON finance.settlement_transactions USING btree (sales_order_line_id);


--
-- Name: ix_settlement_txn_sales_order; Type: INDEX; Schema: finance; Owner: -
--

CREATE INDEX ix_settlement_txn_sales_order ON finance.settlement_transactions USING btree (order_pk);


--
-- Name: uq_settlement_statements_ext; Type: INDEX; Schema: finance; Owner: -
--

CREATE UNIQUE INDEX uq_settlement_statements_ext ON finance.settlement_statements USING btree (external_statement_id);


--
-- Name: ix_shipments_status; Type: INDEX; Schema: fulfillment; Owner: -
--

CREATE INDEX ix_shipments_status ON fulfillment.shipments USING btree (status);


--
-- Name: ix_shipments_tracking_number; Type: INDEX; Schema: fulfillment; Owner: -
--

CREATE INDEX ix_shipments_tracking_number ON fulfillment.shipments USING btree (tracking_number);


--
-- Name: ix_tracking_events_event_at; Type: INDEX; Schema: fulfillment; Owner: -
--

CREATE INDEX ix_tracking_events_event_at ON fulfillment.tracking_events USING btree (event_at);


--
-- Name: ix_tracking_events_shipment_action; Type: INDEX; Schema: fulfillment; Owner: -
--

CREATE INDEX ix_tracking_events_shipment_action ON fulfillment.tracking_events USING btree (shipment_id, action_code);


--
-- Name: ix_fx_snapshots_base_id; Type: INDEX; Schema: fx; Owner: -
--

CREATE INDEX ix_fx_snapshots_base_id ON fx.exchange_rate_snapshots USING btree (base_code, id);


--
-- Name: ix_credentials_provider; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_credentials_provider ON integration.credentials USING btree (provider);


--
-- Name: ix_credentials_service_id; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_credentials_service_id ON integration.credentials USING btree (service_id) WHERE (service_id IS NOT NULL);


--
-- Name: ix_oauth_states_created_at; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_oauth_states_created_at ON integration.oauth_states USING btree (created_at);


--
-- Name: ix_raw_records_captured_at; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_raw_records_captured_at ON integration.raw_records USING btree (captured_at);


--
-- Name: ix_raw_records_endpoint_account; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_raw_records_endpoint_account ON integration.raw_records USING btree (endpoint, credential_id);


--
-- Name: ix_raw_records_external_id; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_raw_records_external_id ON integration.raw_records USING btree (external_id);


--
-- Name: ix_sync_issues_job_resolved; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_sync_issues_job_resolved ON integration.sync_issues USING btree (job_name, resolved_at);


--
-- Name: ix_sync_jobs_name_started; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_sync_jobs_name_started ON integration.sync_jobs USING btree (job_name, started_at);


--
-- Name: ix_sync_jobs_name_status_started_id; Type: INDEX; Schema: integration; Owner: -
--

CREATE INDEX ix_sync_jobs_name_status_started_id ON integration.sync_jobs USING btree (job_name, status, started_at DESC, id DESC);


--
-- Name: ix_digital_human_assets_asset; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_digital_human_assets_asset ON media.digital_human_assets USING btree (asset_id);


--
-- Name: ix_digital_human_packs_pack; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_digital_human_packs_pack ON media.digital_human_packs USING btree (pack_id);


--
-- Name: ix_digital_humans_live_recent; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_digital_humans_live_recent ON media.digital_humans USING btree (updated_at DESC, id DESC) WHERE (deleted_at IS NULL);


--
-- Name: ix_digital_humans_name; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_digital_humans_name ON media.digital_humans USING btree (name);


--
-- Name: ix_digital_humans_portrait_asset; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_digital_humans_portrait_asset ON media.digital_humans USING btree (portrait_asset_id) WHERE (portrait_asset_id IS NOT NULL);


--
-- Name: ix_digital_humans_status; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_digital_humans_status ON media.digital_humans USING btree (status);


--
-- Name: ix_media_assets_created; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_media_assets_created ON media.media_assets USING btree (created_at DESC, id DESC);


--
-- Name: ix_media_assets_live_recent; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_media_assets_live_recent ON media.media_assets USING btree (updated_at DESC, id DESC) WHERE ((deleted_at IS NULL) AND (is_portrait IS FALSE));


--
-- Name: ix_media_assets_status; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_media_assets_status ON media.media_assets USING btree (status);


--
-- Name: ix_media_pack_videos_asset; Type: INDEX; Schema: media; Owner: -
--

CREATE INDEX ix_media_pack_videos_asset ON media.media_pack_videos USING btree (asset_id);


--
-- Name: ix_miaoshou_package_items_product; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_package_items_product ON miaoshou.package_items USING btree (platform_product_id);


--
-- Name: ix_miaoshou_package_items_sku; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_package_items_sku ON miaoshou.package_items USING btree (platform_sku_id);


--
-- Name: ix_miaoshou_package_raw_captured; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_package_raw_captured ON miaoshou.package_raw_records USING btree (captured_at);


--
-- Name: ix_miaoshou_package_raw_external; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_package_raw_external ON miaoshou.package_raw_records USING btree (credential_id, external_package_id);


--
-- Name: ix_miaoshou_packages_order; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_packages_order ON miaoshou.packages USING btree (platform_order_sn);


--
-- Name: ix_miaoshou_packages_source_updated; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_packages_source_updated ON miaoshou.packages USING btree (source_updated_at);


--
-- Name: ix_miaoshou_packages_status; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_packages_status ON miaoshou.packages USING btree (app_package_status);


--
-- Name: ix_miaoshou_purchase_price_shop; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_purchase_price_shop ON miaoshou.purchase_prices USING btree (shop_pk);


--
-- Name: ix_miaoshou_purchase_price_source_at; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_purchase_price_source_at ON miaoshou.purchase_prices USING btree (source_purchase_at);


--
-- Name: ix_miaoshou_purchase_price_status; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_purchase_price_status ON miaoshou.purchase_prices USING btree (resolution_status);


--
-- Name: ix_miaoshou_purchase_raw_captured; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_purchase_raw_captured ON miaoshou.purchase_order_raw_records USING btree (captured_at);


--
-- Name: ix_miaoshou_purchase_raw_order; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_purchase_raw_order ON miaoshou.purchase_order_raw_records USING btree (credential_id, external_purchase_order_id);


--
-- Name: ix_miaoshou_sync_issues_resource_resolved; Type: INDEX; Schema: miaoshou; Owner: -
--

CREATE INDEX ix_miaoshou_sync_issues_resource_resolved ON miaoshou.sync_issues USING btree (resource, resolved_at);


--
-- Name: idx_ad_coverage_daily_coverage; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_ad_coverage_daily_coverage ON plugin.ad_coverage_daily USING btree (seller_id, advertiser_id, endpoint, kind, day);


--
-- Name: idx_ad_daily_coverage; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_ad_daily_coverage ON plugin.ad_daily USING btree (seller_id, advertiser_id, endpoint, campaign_id, day);


--
-- Name: idx_ad_daily_product_day; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_ad_daily_product_day ON plugin.ad_daily USING btree (product_id, day);


--
-- Name: idx_ad_raw_log_day; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_ad_raw_log_day ON plugin.ad_raw_log USING btree (day);


--
-- Name: idx_ad_raw_log_request_id; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_ad_raw_log_request_id ON plugin.ad_raw_log USING btree (request_id);


--
-- Name: idx_ad_today_coverage; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_ad_today_coverage ON plugin.ad_today USING btree (seller_id, advertiser_id, endpoint, campaign_id, day);


--
-- Name: idx_campaign_opt_logs_campaign; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_campaign_opt_logs_campaign ON plugin.campaign_opt_logs USING btree (campaign_id);


--
-- Name: idx_campaign_opt_logs_seller_time; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_campaign_opt_logs_seller_time ON plugin.campaign_opt_logs USING btree (seller_id, opt_time);


--
-- Name: idx_intercept_configs_domain; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercept_configs_domain ON plugin.intercept_configs USING btree (domain) WHERE (enabled = true);


--
-- Name: idx_intercept_configs_domain_endpoint; Type: INDEX; Schema: plugin; Owner: -
--

CREATE UNIQUE INDEX idx_intercept_configs_domain_endpoint ON plugin.intercept_configs USING btree (domain, endpoint);


--
-- Name: idx_intercept_configs_mode; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercept_configs_mode ON plugin.intercept_configs USING btree (mode) WHERE (enabled = true);


--
-- Name: idx_intercepted_requests_captured_at; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercepted_requests_captured_at ON plugin.intercepted_requests USING btree (captured_at);


--
-- Name: idx_intercepted_requests_config; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercepted_requests_config ON plugin.intercepted_requests USING btree (matched_config_id) WHERE (matched_config_id IS NOT NULL);


--
-- Name: idx_intercepted_requests_endpoint; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercepted_requests_endpoint ON plugin.intercepted_requests USING btree (endpoint_host, endpoint_path);


--
-- Name: idx_intercepted_requests_seller; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercepted_requests_seller ON plugin.intercepted_requests USING btree (seller_id) WHERE (seller_id IS NOT NULL);


--
-- Name: idx_intercepted_requests_session; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercepted_requests_session ON plugin.intercepted_requests USING btree (session_id, captured_at);


--
-- Name: idx_intercepted_requests_url_hash; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercepted_requests_url_hash ON plugin.intercepted_requests USING btree (url_hash);


--
-- Name: idx_intercepted_requests_whitelisted; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_intercepted_requests_whitelisted ON plugin.intercepted_requests USING btree (is_whitelisted, captured_at);


--
-- Name: idx_plugin_logs_level; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_plugin_logs_level ON plugin.plugin_logs USING btree (level, occurred_at DESC);


--
-- Name: idx_plugin_logs_plugin_name; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_plugin_logs_plugin_name ON plugin.plugin_logs USING btree (plugin_name);


--
-- Name: idx_plugin_logs_seller_time; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX idx_plugin_logs_seller_time ON plugin.plugin_logs USING btree (seller_id, occurred_at DESC);


--
-- Name: ix_ad_daily_roi_seller_product_day; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_ad_daily_roi_seller_product_day ON plugin.ad_daily USING btree (seller_id, product_id, day) INCLUDE (campaign_id, mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value) WHERE (endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'::text);


--
-- Name: ix_after_sale_items_shop_cancel; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_after_sale_items_shop_cancel ON plugin.after_sale_items USING btree (shop_id, cancel_id);


--
-- Name: ix_after_sale_items_shop_order_line; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_after_sale_items_shop_order_line ON plugin.after_sale_items USING btree (shop_id, order_line_item_id);


--
-- Name: ix_after_sales_shop_order; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_after_sales_shop_order ON plugin.after_sales USING btree (shop_id, main_order_id);


--
-- Name: ix_alibaba_order_details_account; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_alibaba_order_details_account ON plugin.alibaba_order_details USING btree (account_id);


--
-- Name: ix_alibaba_orders_account; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_alibaba_orders_account ON plugin.alibaba_orders USING btree (account_id);


--
-- Name: ix_alibaba_orders_created; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_alibaba_orders_created ON plugin.alibaba_orders USING btree (gmt_create);


--
-- Name: ix_alibaba_orders_status; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_alibaba_orders_status ON plugin.alibaba_orders USING btree (status);


--
-- Name: ix_alibaba_refunds_account; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_alibaba_refunds_account ON plugin.alibaba_refunds USING btree (account_id);


--
-- Name: ix_alibaba_refunds_order; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_alibaba_refunds_order ON plugin.alibaba_refunds USING btree (account_id, order_id);


--
-- Name: ix_buy_assistant_refunds_created; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_buy_assistant_refunds_created ON plugin.buy_assistant_refunds USING btree (created_at DESC);


--
-- Name: ix_order_details_shop; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_order_details_shop ON plugin.order_details USING btree (shop_id);


--
-- Name: ix_order_timeline_shop_order; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_order_timeline_shop_order ON plugin.order_timeline USING btree (shop_id, order_id);


--
-- Name: ix_orders_main_order_status; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_orders_main_order_status ON plugin.orders USING btree (main_order_status);


--
-- Name: ix_orders_shop; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_orders_shop ON plugin.orders USING btree (shop_id);


--
-- Name: ix_settlement_details_stmt; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_settlement_details_stmt ON plugin.settlement_details USING btree (shop_id, statement_id);


--
-- Name: ix_settlements_shop; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_settlements_shop ON plugin.settlements USING btree (shop_id);


--
-- Name: ix_shipments_order; Type: INDEX; Schema: plugin; Owner: -
--

CREATE INDEX ix_shipments_order ON plugin.shipments USING btree (shop_id, order_id);


--
-- Name: ix_manual_costs_channel_product_valid; Type: INDEX; Schema: procurement; Owner: -
--

CREATE INDEX ix_manual_costs_channel_product_valid ON procurement.manual_product_costs USING btree (spu_pk, valid_from);


--
-- Name: ix_procurement_accounts_status; Type: INDEX; Schema: procurement; Owner: -
--

CREATE INDEX ix_procurement_accounts_status ON procurement.procurement_accounts USING btree (status);


--
-- Name: ix_procurement_products_product_type; Type: INDEX; Schema: procurement; Owner: -
--

CREATE INDEX ix_procurement_products_product_type ON procurement.procurement_products USING btree (product_type);


--
-- Name: ix_procurement_products_status; Type: INDEX; Schema: procurement; Owner: -
--

CREATE INDEX ix_procurement_products_status ON procurement.procurement_products USING btree (status);


--
-- Name: ix_spu_images_account_uploaded; Type: INDEX; Schema: procurement; Owner: -
--

CREATE INDEX ix_spu_images_account_uploaded ON procurement.spu_images USING btree (shop_pk, uploaded_at DESC) WHERE (deleted_at IS NULL);


--
-- Name: ix_spu_images_product_status; Type: INDEX; Schema: procurement; Owner: -
--

CREATE INDEX ix_spu_images_product_status ON procurement.spu_images USING btree (spu_pk, status) WHERE (deleted_at IS NULL);


--
-- Name: uq_manual_costs_one_open; Type: INDEX; Schema: procurement; Owner: -
--

CREATE UNIQUE INDEX uq_manual_costs_one_open ON procurement.manual_product_costs USING btree (spu_pk) WHERE (valid_to IS NULL);


--
-- Name: ix_publishing_daily_actions_batch_id; Type: INDEX; Schema: publishing; Owner: -
--

CREATE INDEX ix_publishing_daily_actions_batch_id ON publishing.daily_actions USING btree (batch_id);


--
-- Name: ix_publishing_daily_video_tasks_batch_id; Type: INDEX; Schema: publishing; Owner: -
--

CREATE INDEX ix_publishing_daily_video_tasks_batch_id ON publishing.daily_video_tasks USING btree (batch_id);


--
-- Name: ix_video_publish_attempt_status; Type: INDEX; Schema: publishing; Owner: -
--

CREATE INDEX ix_video_publish_attempt_status ON publishing.video_publish_attempts USING btree (status, updated_at) WHERE (status = ANY (ARRAY['created'::text, 'submitting'::text, 'queued'::text, 'running'::text, 'unknown'::text]));


--
-- Name: ix_video_publish_attempt_task_seq; Type: INDEX; Schema: publishing; Owner: -
--

CREATE INDEX ix_video_publish_attempt_task_seq ON publishing.video_publish_attempts USING btree (task_id, sequence_no DESC);


--
-- Name: ix_video_publish_cleanup_queue; Type: INDEX; Schema: publishing; Owner: -
--

CREATE INDEX ix_video_publish_cleanup_queue ON publishing.video_publish_tasks USING btree (cleanup_lease_expires_at, id) WHERE ((cleanup_intent <> 'none'::text) AND ((device_cleanup_status = ANY (ARRAY['pending'::text, 'failed'::text])) OR (spool_cleanup_status = ANY (ARRAY['pending'::text, 'failed'::text])) OR (object_cleanup_status = ANY (ARRAY['pending'::text, 'failed'::text]))));


--
-- Name: ix_video_publish_history; Type: INDEX; Schema: publishing; Owner: -
--

CREATE INDEX ix_video_publish_history ON publishing.video_publish_tasks USING btree (created_at DESC, id DESC);


--
-- Name: ix_video_publish_queue; Type: INDEX; Schema: publishing; Owner: -
--

CREATE INDEX ix_video_publish_queue ON publishing.video_publish_tasks USING btree (next_attempt_at, queued_at, id) WHERE ((status = 'pending'::text) AND (stage = ANY (ARRAY['queued'::text, 'waiting_device'::text])));


--
-- Name: uq_daily_active_hold; Type: INDEX; Schema: publishing; Owner: -
--

CREATE UNIQUE INDEX uq_daily_active_hold ON publishing.daily_holds USING btree (kind, scope_type, scope_key) WHERE (status <> 'resolved'::text);


--
-- Name: uq_daily_batch_day; Type: INDEX; Schema: publishing; Owner: -
--

CREATE UNIQUE INDEX uq_daily_batch_day ON publishing.daily_batches USING btree (workflow_key, business_date) WHERE (deleted_at IS NULL);


--
-- Name: uq_daily_platform_publication; Type: INDEX; Schema: publishing; Owner: -
--

CREATE UNIQUE INDEX uq_daily_platform_publication ON publishing.daily_video_tasks USING btree (account_id, platform_video_id) WHERE (platform_video_id IS NOT NULL);


--
-- Name: uq_daily_session_active_slot; Type: INDEX; Schema: publishing; Owner: -
--

CREATE UNIQUE INDEX uq_daily_session_active_slot ON publishing.daily_actions USING btree (execution_session_id) WHERE (status = ANY (ARRAY['leased'::text, 'inflight'::text]));


--
-- Name: uq_video_publish_confirm_once; Type: INDEX; Schema: publishing; Owner: -
--

CREATE UNIQUE INDEX uq_video_publish_confirm_once ON publishing.video_publish_confirmations USING btree (task_id) WHERE ((action = 'confirm_published'::text) AND (to_status = 'succeeded'::text));


--
-- Name: uq_video_publish_one_running_per_device; Type: INDEX; Schema: publishing; Owner: -
--

CREATE UNIQUE INDEX uq_video_publish_one_running_per_device ON publishing.video_publish_tasks USING btree (target_device_serial) WHERE (status = 'running'::text);


--
-- Name: uq_video_publish_task_active_attempt; Type: INDEX; Schema: publishing; Owner: -
--

CREATE UNIQUE INDEX uq_video_publish_task_active_attempt ON publishing.video_publish_attempts USING btree (task_id) WHERE (status = ANY (ARRAY['created'::text, 'submitting'::text, 'queued'::text, 'running'::text, 'unknown'::text]));


--
-- Name: ix_cost_snapshots_method; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_cost_snapshots_method ON reporting.product_cost_snapshots USING btree (cost_method);


--
-- Name: ix_focused_spus_active_membership; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_focused_spus_active_membership ON reporting.focused_spus USING btree (shop_pk, spu_id) WHERE (active IS TRUE);


--
-- Name: ix_focused_spus_active_updated; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_focused_spus_active_updated ON reporting.focused_spus USING btree (shop_pk, updated_at DESC, spu_id) WHERE (active IS TRUE);


--
-- Name: ix_profit_daily_profit_date; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_profit_daily_profit_date ON reporting.product_profit_daily USING btree (profit_date);


--
-- Name: ix_shop_fee_rate_est_shop_calc_at; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_shop_fee_rate_est_shop_calc_at ON reporting.shop_fee_rate_estimates USING btree (shop_pk, calculated_at);


--
-- Name: ix_rh_attempts_quota; Type: INDEX; Schema: runninghub; Owner: -
--

CREATE INDEX ix_rh_attempts_quota ON runninghub.attempts USING btree (quota_id, reserved);


--
-- Name: ix_rh_jobs_dispatch; Type: INDEX; Schema: runninghub; Owner: -
--

CREATE INDEX ix_rh_jobs_dispatch ON runninghub.jobs USING btree (status, created_at);


--
-- Name: ix_api_keys_role; Type: INDEX; Schema: security; Owner: -
--

CREATE INDEX ix_api_keys_role ON security.api_keys USING btree (role);


--
-- Name: ix_user_sessions_active; Type: INDEX; Schema: security; Owner: -
--

CREATE INDEX ix_user_sessions_active ON security.user_sessions USING btree (user_id, expires_at);


--
-- Name: ix_user_sessions_user; Type: INDEX; Schema: security; Owner: -
--

CREATE INDEX ix_user_sessions_user ON security.user_sessions USING btree (user_id);


--
-- Name: ix_users_username; Type: INDEX; Schema: security; Owner: -
--

CREATE INDEX ix_users_username ON security.users USING btree (username);


--
-- Name: case_lines trg_after_sales_case_lines_touch; Type: TRIGGER; Schema: after_sales; Owner: -
--

CREATE TRIGGER trg_after_sales_case_lines_touch BEFORE UPDATE ON after_sales.case_lines FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: cases trg_after_sales_cases_touch; Type: TRIGGER; Schema: after_sales; Owner: -
--

CREATE TRIGGER trg_after_sales_cases_touch BEFORE UPDATE ON after_sales.cases FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: shops trg_commerce_channel_accounts_touch; Type: TRIGGER; Schema: commerce; Owner: -
--

CREATE TRIGGER trg_commerce_channel_accounts_touch BEFORE UPDATE ON commerce.shops FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: products_sku trg_commerce_channel_product_variants_touch; Type: TRIGGER; Schema: commerce; Owner: -
--

CREATE TRIGGER trg_commerce_channel_product_variants_touch BEFORE UPDATE ON commerce.products_sku FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: products_spu trg_commerce_channel_products_touch; Type: TRIGGER; Schema: commerce; Owner: -
--

CREATE TRIGGER trg_commerce_channel_products_touch BEFORE UPDATE ON commerce.products_spu FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sales_order_line_price_observations trg_commerce_sales_order_line_price_observations_touch; Type: TRIGGER; Schema: commerce; Owner: -
--

CREATE TRIGGER trg_commerce_sales_order_line_price_observations_touch BEFORE UPDATE ON commerce.sales_order_line_price_observations FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sales_order_lines trg_commerce_sales_order_lines_touch; Type: TRIGGER; Schema: commerce; Owner: -
--

CREATE TRIGGER trg_commerce_sales_order_lines_touch BEFORE UPDATE ON commerce.sales_order_lines FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sales_orders trg_commerce_sales_orders_touch; Type: TRIGGER; Schema: commerce; Owner: -
--

CREATE TRIGGER trg_commerce_sales_orders_touch BEFORE UPDATE ON commerce.sales_orders FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: enum_map trg_enum_map_updated_at; Type: TRIGGER; Schema: config; Owner: -
--

CREATE TRIGGER trg_enum_map_updated_at BEFORE UPDATE ON config.enum_map FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: runtime_config_items trg_runtime_config_items_updated_at; Type: TRIGGER; Schema: config; Owner: -
--

CREATE TRIGGER trg_runtime_config_items_updated_at BEFORE UPDATE ON config.runtime_config_items FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: runtime_config_secrets trg_runtime_config_secrets_updated_at; Type: TRIGGER; Schema: config; Owner: -
--

CREATE TRIGGER trg_runtime_config_secrets_updated_at BEFORE UPDATE ON config.runtime_config_secrets FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: payouts trg_finance_payouts_touch; Type: TRIGGER; Schema: finance; Owner: -
--

CREATE TRIGGER trg_finance_payouts_touch BEFORE UPDATE ON finance.payouts FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: settlement_components trg_finance_settlement_components_touch; Type: TRIGGER; Schema: finance; Owner: -
--

CREATE TRIGGER trg_finance_settlement_components_touch BEFORE UPDATE ON finance.settlement_components FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: settlement_statements trg_finance_settlement_statements_touch; Type: TRIGGER; Schema: finance; Owner: -
--

CREATE TRIGGER trg_finance_settlement_statements_touch BEFORE UPDATE ON finance.settlement_statements FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: settlement_transactions trg_finance_settlement_transactions_touch; Type: TRIGGER; Schema: finance; Owner: -
--

CREATE TRIGGER trg_finance_settlement_transactions_touch BEFORE UPDATE ON finance.settlement_transactions FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: shipments trg_fulfillment_shipments_touch; Type: TRIGGER; Schema: fulfillment; Owner: -
--

CREATE TRIGGER trg_fulfillment_shipments_touch BEFORE UPDATE ON fulfillment.shipments FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: tracking_events trg_fulfillment_tracking_events_touch; Type: TRIGGER; Schema: fulfillment; Owner: -
--

CREATE TRIGGER trg_fulfillment_tracking_events_touch BEFORE UPDATE ON fulfillment.tracking_events FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: exchange_rate_snapshots trg_fx_exchange_rate_snapshots_touch; Type: TRIGGER; Schema: fx; Owner: -
--

CREATE TRIGGER trg_fx_exchange_rate_snapshots_touch BEFORE UPDATE ON fx.exchange_rate_snapshots FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: exchange_rates trg_fx_exchange_rates_touch; Type: TRIGGER; Schema: fx; Owner: -
--

CREATE TRIGGER trg_fx_exchange_rates_touch BEFORE UPDATE ON fx.exchange_rates FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: credentials trg_integration_credentials_touch; Type: TRIGGER; Schema: integration; Owner: -
--

CREATE TRIGGER trg_integration_credentials_touch BEFORE UPDATE ON integration.credentials FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: oauth_states trg_integration_oauth_states_touch; Type: TRIGGER; Schema: integration; Owner: -
--

CREATE TRIGGER trg_integration_oauth_states_touch BEFORE UPDATE ON integration.oauth_states FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: raw_records trg_integration_raw_records_touch; Type: TRIGGER; Schema: integration; Owner: -
--

CREATE TRIGGER trg_integration_raw_records_touch BEFORE UPDATE ON integration.raw_records FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sync_cursors trg_integration_sync_cursors_touch; Type: TRIGGER; Schema: integration; Owner: -
--

CREATE TRIGGER trg_integration_sync_cursors_touch BEFORE UPDATE ON integration.sync_cursors FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sync_issues trg_integration_sync_issues_touch; Type: TRIGGER; Schema: integration; Owner: -
--

CREATE TRIGGER trg_integration_sync_issues_touch BEFORE UPDATE ON integration.sync_issues FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sync_jobs trg_integration_sync_jobs_touch; Type: TRIGGER; Schema: integration; Owner: -
--

CREATE TRIGGER trg_integration_sync_jobs_touch BEFORE UPDATE ON integration.sync_jobs FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: tiktok_app_credentials trg_integration_tiktok_app_credentials_touch; Type: TRIGGER; Schema: integration; Owner: -
--

CREATE TRIGGER trg_integration_tiktok_app_credentials_touch BEFORE UPDATE ON integration.tiktok_app_credentials FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: digital_human_assets trg_digital_human_assets_touch; Type: TRIGGER; Schema: media; Owner: -
--

CREATE TRIGGER trg_digital_human_assets_touch BEFORE UPDATE ON media.digital_human_assets FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: digital_human_packs trg_digital_human_packs_touch; Type: TRIGGER; Schema: media; Owner: -
--

CREATE TRIGGER trg_digital_human_packs_touch BEFORE UPDATE ON media.digital_human_packs FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: digital_humans trg_digital_humans_touch; Type: TRIGGER; Schema: media; Owner: -
--

CREATE TRIGGER trg_digital_humans_touch BEFORE UPDATE ON media.digital_humans FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: media_assets trg_media_assets_touch; Type: TRIGGER; Schema: media; Owner: -
--

CREATE TRIGGER trg_media_assets_touch BEFORE UPDATE ON media.media_assets FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: media_pack_videos trg_media_pack_videos_touch; Type: TRIGGER; Schema: media; Owner: -
--

CREATE TRIGGER trg_media_pack_videos_touch BEFORE UPDATE ON media.media_pack_videos FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: media_packs trg_media_packs_touch; Type: TRIGGER; Schema: media; Owner: -
--

CREATE TRIGGER trg_media_packs_touch BEFORE UPDATE ON media.media_packs FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: package_gift_items trg_miaoshou_package_gift_items_touch; Type: TRIGGER; Schema: miaoshou; Owner: -
--

CREATE TRIGGER trg_miaoshou_package_gift_items_touch BEFORE UPDATE ON miaoshou.package_gift_items FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: package_items trg_miaoshou_package_items_touch; Type: TRIGGER; Schema: miaoshou; Owner: -
--

CREATE TRIGGER trg_miaoshou_package_items_touch BEFORE UPDATE ON miaoshou.package_items FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: packages trg_miaoshou_packages_touch; Type: TRIGGER; Schema: miaoshou; Owner: -
--

CREATE TRIGGER trg_miaoshou_packages_touch BEFORE UPDATE ON miaoshou.packages FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: purchase_prices trg_miaoshou_purchase_prices_touch; Type: TRIGGER; Schema: miaoshou; Owner: -
--

CREATE TRIGGER trg_miaoshou_purchase_prices_touch BEFORE UPDATE ON miaoshou.purchase_prices FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sync_cursors trg_miaoshou_sync_cursors_touch; Type: TRIGGER; Schema: miaoshou; Owner: -
--

CREATE TRIGGER trg_miaoshou_sync_cursors_touch BEFORE UPDATE ON miaoshou.sync_cursors FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: sync_issues trg_miaoshou_sync_issues_touch; Type: TRIGGER; Schema: miaoshou; Owner: -
--

CREATE TRIGGER trg_miaoshou_sync_issues_touch BEFORE UPDATE ON miaoshou.sync_issues FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: ad_daily trg_analytics_ad_daily_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_analytics_ad_daily_touch BEFORE UPDATE ON plugin.ad_daily FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: ad_raw_log trg_analytics_ad_raw_log_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_analytics_ad_raw_log_touch BEFORE UPDATE ON plugin.ad_raw_log FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: ad_today trg_analytics_ad_today_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_analytics_ad_today_touch BEFORE UPDATE ON plugin.ad_today FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: plugin_logs trg_analytics_plugin_logs_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_analytics_plugin_logs_touch BEFORE UPDATE ON plugin.plugin_logs FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: intercept_configs trg_intercept_configs_updated_at; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_intercept_configs_updated_at BEFORE UPDATE ON plugin.intercept_configs FOR EACH ROW EXECUTE FUNCTION public.fn_touch_intercept_configs_updated_at();


--
-- Name: intercept_sync_cursors trg_intercept_sync_cursors_updated_at; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_intercept_sync_cursors_updated_at BEFORE UPDATE ON plugin.intercept_sync_cursors FOR EACH ROW EXECUTE FUNCTION public.fn_touch_intercept_sync_cursors_updated_at();


--
-- Name: ad_coverage_daily trg_plugin_ad_coverage_daily_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_plugin_ad_coverage_daily_touch BEFORE UPDATE ON plugin.ad_coverage_daily FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: alibaba_order_details trg_plugin_alibaba_order_details_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_plugin_alibaba_order_details_touch BEFORE UPDATE ON plugin.alibaba_order_details FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: alibaba_orders trg_plugin_alibaba_orders_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_plugin_alibaba_orders_touch BEFORE UPDATE ON plugin.alibaba_orders FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: alibaba_refunds trg_plugin_alibaba_refunds_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_plugin_alibaba_refunds_touch BEFORE UPDATE ON plugin.alibaba_refunds FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: buy_assistant_refunds trg_plugin_buy_assistant_refunds_touch; Type: TRIGGER; Schema: plugin; Owner: -
--

CREATE TRIGGER trg_plugin_buy_assistant_refunds_touch BEFORE UPDATE ON plugin.buy_assistant_refunds FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: manual_product_costs trg_procurement_manual_product_costs_touch; Type: TRIGGER; Schema: procurement; Owner: -
--

CREATE TRIGGER trg_procurement_manual_product_costs_touch BEFORE UPDATE ON procurement.manual_product_costs FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: procurement_accounts trg_procurement_procurement_accounts_touch; Type: TRIGGER; Schema: procurement; Owner: -
--

CREATE TRIGGER trg_procurement_procurement_accounts_touch BEFORE UPDATE ON procurement.procurement_accounts FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: procurement_products trg_procurement_procurement_products_touch; Type: TRIGGER; Schema: procurement; Owner: -
--

CREATE TRIGGER trg_procurement_procurement_products_touch BEFORE UPDATE ON procurement.procurement_products FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: spu_images trg_procurement_spu_images_touch; Type: TRIGGER; Schema: procurement; Owner: -
--

CREATE TRIGGER trg_procurement_spu_images_touch BEFORE UPDATE ON procurement.spu_images FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: daily_device_bindings trg_publishing_daily_device_bindings_touch; Type: TRIGGER; Schema: publishing; Owner: -
--

CREATE TRIGGER trg_publishing_daily_device_bindings_touch BEFORE UPDATE ON publishing.daily_device_bindings FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: video_publish_attempts trg_video_publish_attempt_identity; Type: TRIGGER; Schema: publishing; Owner: -
--

CREATE TRIGGER trg_video_publish_attempt_identity BEFORE UPDATE OF task_id, sequence_no, kind, related_attempt_id, artemis_session_id, prompt_version, prompt_snapshot, device_serial, device_path, target_app_package, artemis_profile, artemis_verification_level ON publishing.video_publish_attempts FOR EACH ROW EXECUTE FUNCTION publishing.fn_immutable_video_publish_attempt_identity();


--
-- Name: video_publish_attempts trg_video_publish_attempt_related; Type: TRIGGER; Schema: publishing; Owner: -
--

CREATE TRIGGER trg_video_publish_attempt_related BEFORE INSERT OR UPDATE OF kind, task_id, related_attempt_id ON publishing.video_publish_attempts FOR EACH ROW EXECUTE FUNCTION publishing.fn_validate_video_publish_related_attempt();


--
-- Name: video_publish_attempts trg_video_publish_attempts_touch; Type: TRIGGER; Schema: publishing; Owner: -
--

CREATE TRIGGER trg_video_publish_attempts_touch BEFORE UPDATE ON publishing.video_publish_attempts FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: video_publish_tasks trg_video_publish_tasks_touch; Type: TRIGGER; Schema: publishing; Owner: -
--

CREATE TRIGGER trg_video_publish_tasks_touch BEFORE UPDATE ON publishing.video_publish_tasks FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: worker_heartbeats trg_worker_heartbeats_touch; Type: TRIGGER; Schema: publishing; Owner: -
--

CREATE TRIGGER trg_worker_heartbeats_touch BEFORE UPDATE ON publishing.worker_heartbeats FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: focused_spus trg_reporting_focused_spus_touch; Type: TRIGGER; Schema: reporting; Owner: -
--

CREATE TRIGGER trg_reporting_focused_spus_touch BEFORE UPDATE ON reporting.focused_spus FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: product_cost_snapshots trg_reporting_product_cost_snapshots_touch; Type: TRIGGER; Schema: reporting; Owner: -
--

CREATE TRIGGER trg_reporting_product_cost_snapshots_touch BEFORE UPDATE ON reporting.product_cost_snapshots FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: product_profit_daily trg_reporting_product_profit_daily_touch; Type: TRIGGER; Schema: reporting; Owner: -
--

CREATE TRIGGER trg_reporting_product_profit_daily_touch BEFORE UPDATE ON reporting.product_profit_daily FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: shop_fee_rate_estimates trg_reporting_shop_fee_rate_estimates_touch; Type: TRIGGER; Schema: reporting; Owner: -
--

CREATE TRIGGER trg_reporting_shop_fee_rate_estimates_touch BEFORE UPDATE ON reporting.shop_fee_rate_estimates FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: permissions trg_permissions_touch; Type: TRIGGER; Schema: security; Owner: -
--

CREATE TRIGGER trg_permissions_touch BEFORE UPDATE ON security.permissions FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: role_permissions trg_role_permissions_touch; Type: TRIGGER; Schema: security; Owner: -
--

CREATE TRIGGER trg_role_permissions_touch BEFORE UPDATE ON security.role_permissions FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: roles trg_roles_touch; Type: TRIGGER; Schema: security; Owner: -
--

CREATE TRIGGER trg_roles_touch BEFORE UPDATE ON security.roles FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: api_keys trg_security_api_keys_touch; Type: TRIGGER; Schema: security; Owner: -
--

CREATE TRIGGER trg_security_api_keys_touch BEFORE UPDATE ON security.api_keys FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: user_roles trg_user_roles_touch; Type: TRIGGER; Schema: security; Owner: -
--

CREATE TRIGGER trg_user_roles_touch BEFORE UPDATE ON security.user_roles FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: user_sessions trg_user_sessions_touch; Type: TRIGGER; Schema: security; Owner: -
--

CREATE TRIGGER trg_user_sessions_touch BEFORE UPDATE ON security.user_sessions FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: users trg_users_touch; Type: TRIGGER; Schema: security; Owner: -
--

CREATE TRIGGER trg_users_touch BEFORE UPDATE ON security.users FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: case_lines case_lines_case_id_fkey; Type: FK CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.case_lines
    ADD CONSTRAINT case_lines_case_id_fkey FOREIGN KEY (case_id) REFERENCES after_sales.cases(id) ON DELETE CASCADE;


--
-- Name: case_lines case_lines_sales_order_line_id_fkey; Type: FK CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.case_lines
    ADD CONSTRAINT case_lines_sales_order_line_id_fkey FOREIGN KEY (sales_order_line_id) REFERENCES commerce.sales_order_lines(id) ON DELETE RESTRICT;


--
-- Name: cases cases_channel_account_id_fkey; Type: FK CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.cases
    ADD CONSTRAINT cases_channel_account_id_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: cases cases_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.cases
    ADD CONSTRAINT cases_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: cases cases_sales_order_id_fkey; Type: FK CONSTRAINT; Schema: after_sales; Owner: -
--

ALTER TABLE ONLY after_sales.cases
    ADD CONSTRAINT cases_sales_order_id_fkey FOREIGN KEY (order_pk) REFERENCES commerce.sales_orders(id) ON DELETE RESTRICT;


--
-- Name: spu_deterioration_alerts fk_spu_deterioration_alert_shop; Type: FK CONSTRAINT; Schema: analytics; Owner: -
--

ALTER TABLE ONLY analytics.spu_deterioration_alerts
    ADD CONSTRAINT fk_spu_deterioration_alert_shop FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: spu_deterioration_alerts fk_spu_deterioration_alert_spu; Type: FK CONSTRAINT; Schema: analytics; Owner: -
--

ALTER TABLE ONLY analytics.spu_deterioration_alerts
    ADD CONSTRAINT fk_spu_deterioration_alert_spu FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE RESTRICT;


--
-- Name: shops channel_accounts_credential_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.shops
    ADD CONSTRAINT channel_accounts_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE SET NULL;


--
-- Name: products_sku channel_product_variants_channel_product_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_sku
    ADD CONSTRAINT channel_product_variants_channel_product_id_fkey FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE RESTRICT;


--
-- Name: products_sku channel_product_variants_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_sku
    ADD CONSTRAINT channel_product_variants_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: products_spu channel_products_channel_account_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_spu
    ADD CONSTRAINT channel_products_channel_account_id_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: products_spu channel_products_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.products_spu
    ADD CONSTRAINT channel_products_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: sales_order_line_price_observations sales_order_line_price_observations_order_pk_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_line_price_observations
    ADD CONSTRAINT sales_order_line_price_observations_order_pk_fkey FOREIGN KEY (order_pk) REFERENCES commerce.sales_orders(id) ON DELETE RESTRICT;


--
-- Name: sales_order_line_price_observations sales_order_line_price_observations_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_line_price_observations
    ADD CONSTRAINT sales_order_line_price_observations_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE RESTRICT;


--
-- Name: sales_order_line_price_observations sales_order_line_price_observations_shop_pk_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_line_price_observations
    ADD CONSTRAINT sales_order_line_price_observations_shop_pk_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: sales_order_line_price_observations sales_order_line_price_observations_spu_pk_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_line_price_observations
    ADD CONSTRAINT sales_order_line_price_observations_spu_pk_fkey FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE SET NULL;


--
-- Name: sales_order_lines sales_order_lines_channel_product_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_lines
    ADD CONSTRAINT sales_order_lines_channel_product_id_fkey FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE SET NULL;


--
-- Name: sales_order_lines sales_order_lines_channel_product_variant_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_lines
    ADD CONSTRAINT sales_order_lines_channel_product_variant_id_fkey FOREIGN KEY (sku_pk) REFERENCES commerce.products_sku(id) ON DELETE SET NULL;


--
-- Name: sales_order_lines sales_order_lines_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_lines
    ADD CONSTRAINT sales_order_lines_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: sales_order_lines sales_order_lines_sales_order_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_order_lines
    ADD CONSTRAINT sales_order_lines_sales_order_id_fkey FOREIGN KEY (order_pk) REFERENCES commerce.sales_orders(id) ON DELETE RESTRICT;


--
-- Name: sales_orders sales_orders_channel_account_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_orders
    ADD CONSTRAINT sales_orders_channel_account_id_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: sales_orders sales_orders_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: commerce; Owner: -
--

ALTER TABLE ONLY commerce.sales_orders
    ADD CONSTRAINT sales_orders_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: runtime_config_revisions runtime_config_revisions_config_key_fkey; Type: FK CONSTRAINT; Schema: config; Owner: -
--

ALTER TABLE ONLY config.runtime_config_revisions
    ADD CONSTRAINT runtime_config_revisions_config_key_fkey FOREIGN KEY (config_key) REFERENCES config.runtime_config_items(config_key) ON DELETE CASCADE;


--
-- Name: payouts payouts_channel_account_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.payouts
    ADD CONSTRAINT payouts_channel_account_id_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: payouts payouts_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.payouts
    ADD CONSTRAINT payouts_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: settlement_components settlement_components_transaction_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_components
    ADD CONSTRAINT settlement_components_transaction_id_fkey FOREIGN KEY (transaction_id) REFERENCES finance.settlement_transactions(id) ON DELETE CASCADE;


--
-- Name: settlement_statements settlement_statements_payout_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_statements
    ADD CONSTRAINT settlement_statements_payout_id_fkey FOREIGN KEY (payout_id) REFERENCES finance.payouts(id) ON DELETE RESTRICT;


--
-- Name: settlement_statements settlement_statements_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_statements
    ADD CONSTRAINT settlement_statements_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: settlement_transactions settlement_transactions_after_sales_case_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_transactions
    ADD CONSTRAINT settlement_transactions_after_sales_case_id_fkey FOREIGN KEY (after_sales_case_id) REFERENCES after_sales.cases(id) ON DELETE SET NULL;


--
-- Name: settlement_transactions settlement_transactions_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_transactions
    ADD CONSTRAINT settlement_transactions_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: settlement_transactions settlement_transactions_sales_order_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_transactions
    ADD CONSTRAINT settlement_transactions_sales_order_id_fkey FOREIGN KEY (order_pk) REFERENCES commerce.sales_orders(id) ON DELETE SET NULL;


--
-- Name: settlement_transactions settlement_transactions_sales_order_line_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_transactions
    ADD CONSTRAINT settlement_transactions_sales_order_line_id_fkey FOREIGN KEY (sales_order_line_id) REFERENCES commerce.sales_order_lines(id) ON DELETE SET NULL;


--
-- Name: settlement_transactions settlement_transactions_settlement_statement_id_fkey; Type: FK CONSTRAINT; Schema: finance; Owner: -
--

ALTER TABLE ONLY finance.settlement_transactions
    ADD CONSTRAINT settlement_transactions_settlement_statement_id_fkey FOREIGN KEY (settlement_statement_id) REFERENCES finance.settlement_statements(id) ON DELETE RESTRICT;


--
-- Name: shipments shipments_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: fulfillment; Owner: -
--

ALTER TABLE ONLY fulfillment.shipments
    ADD CONSTRAINT shipments_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: shipments shipments_sales_order_id_fkey; Type: FK CONSTRAINT; Schema: fulfillment; Owner: -
--

ALTER TABLE ONLY fulfillment.shipments
    ADD CONSTRAINT shipments_sales_order_id_fkey FOREIGN KEY (order_pk) REFERENCES commerce.sales_orders(id) ON DELETE RESTRICT;


--
-- Name: tracking_events tracking_events_shipment_id_fkey; Type: FK CONSTRAINT; Schema: fulfillment; Owner: -
--

ALTER TABLE ONLY fulfillment.tracking_events
    ADD CONSTRAINT tracking_events_shipment_id_fkey FOREIGN KEY (shipment_id) REFERENCES fulfillment.shipments(id) ON DELETE CASCADE;


--
-- Name: exchange_rates exchange_rates_snapshot_id_fkey; Type: FK CONSTRAINT; Schema: fx; Owner: -
--

ALTER TABLE ONLY fx.exchange_rates
    ADD CONSTRAINT exchange_rates_snapshot_id_fkey FOREIGN KEY (snapshot_id) REFERENCES fx.exchange_rate_snapshots(id) ON DELETE CASCADE;


--
-- Name: raw_records raw_records_credential_id_fkey; Type: FK CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.raw_records
    ADD CONSTRAINT raw_records_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE SET NULL;


--
-- Name: sync_jobs sync_jobs_credential_id_fkey; Type: FK CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.sync_jobs
    ADD CONSTRAINT sync_jobs_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE SET NULL;


--
-- Name: tiktok_app_credentials tiktok_app_credentials_shop_pk_fkey; Type: FK CONSTRAINT; Schema: integration; Owner: -
--

ALTER TABLE ONLY integration.tiktok_app_credentials
    ADD CONSTRAINT tiktok_app_credentials_shop_pk_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE CASCADE;


--
-- Name: digital_human_assets digital_human_assets_asset_id_fkey; Type: FK CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_human_assets
    ADD CONSTRAINT digital_human_assets_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES media.media_assets(id) ON DELETE CASCADE;


--
-- Name: digital_human_assets digital_human_assets_digital_human_id_fkey; Type: FK CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_human_assets
    ADD CONSTRAINT digital_human_assets_digital_human_id_fkey FOREIGN KEY (digital_human_id) REFERENCES media.digital_humans(id) ON DELETE CASCADE;


--
-- Name: digital_human_packs digital_human_packs_digital_human_id_fkey; Type: FK CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_human_packs
    ADD CONSTRAINT digital_human_packs_digital_human_id_fkey FOREIGN KEY (digital_human_id) REFERENCES media.digital_humans(id) ON DELETE CASCADE;


--
-- Name: digital_human_packs digital_human_packs_pack_id_fkey; Type: FK CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_human_packs
    ADD CONSTRAINT digital_human_packs_pack_id_fkey FOREIGN KEY (pack_id) REFERENCES media.media_packs(id) ON DELETE CASCADE;


--
-- Name: digital_humans fk_digital_humans_portrait_asset; Type: FK CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.digital_humans
    ADD CONSTRAINT fk_digital_humans_portrait_asset FOREIGN KEY (portrait_asset_id) REFERENCES media.media_assets(id);


--
-- Name: media_pack_videos media_pack_videos_asset_id_fkey; Type: FK CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.media_pack_videos
    ADD CONSTRAINT media_pack_videos_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES media.media_assets(id) ON DELETE CASCADE;


--
-- Name: media_pack_videos media_pack_videos_pack_id_fkey; Type: FK CONSTRAINT; Schema: media; Owner: -
--

ALTER TABLE ONLY media.media_pack_videos
    ADD CONSTRAINT media_pack_videos_pack_id_fkey FOREIGN KEY (pack_id) REFERENCES media.media_packs(id) ON DELETE CASCADE;


--
-- Name: package_gift_items package_gift_items_package_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_gift_items
    ADD CONSTRAINT package_gift_items_package_id_fkey FOREIGN KEY (package_id) REFERENCES miaoshou.packages(id) ON DELETE CASCADE;


--
-- Name: package_items package_items_package_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_items
    ADD CONSTRAINT package_items_package_id_fkey FOREIGN KEY (package_id) REFERENCES miaoshou.packages(id) ON DELETE CASCADE;


--
-- Name: package_raw_records package_raw_records_credential_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.package_raw_records
    ADD CONSTRAINT package_raw_records_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE SET NULL;


--
-- Name: packages packages_credential_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.packages
    ADD CONSTRAINT packages_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE RESTRICT;


--
-- Name: packages packages_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.packages
    ADD CONSTRAINT packages_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES miaoshou.package_raw_records(id) ON DELETE RESTRICT;


--
-- Name: purchase_order_raw_records purchase_order_raw_records_credential_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.purchase_order_raw_records
    ADD CONSTRAINT purchase_order_raw_records_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE SET NULL;


--
-- Name: purchase_prices purchase_prices_credential_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.purchase_prices
    ADD CONSTRAINT purchase_prices_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE CASCADE;


--
-- Name: purchase_prices purchase_prices_shop_pk_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.purchase_prices
    ADD CONSTRAINT purchase_prices_shop_pk_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE SET NULL;


--
-- Name: sync_cursors sync_cursors_credential_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.sync_cursors
    ADD CONSTRAINT sync_cursors_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE CASCADE;


--
-- Name: sync_issues sync_issues_credential_id_fkey; Type: FK CONSTRAINT; Schema: miaoshou; Owner: -
--

ALTER TABLE ONLY miaoshou.sync_issues
    ADD CONSTRAINT sync_issues_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE CASCADE;


--
-- Name: manual_product_costs manual_product_costs_channel_product_id_fkey; Type: FK CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.manual_product_costs
    ADD CONSTRAINT manual_product_costs_channel_product_id_fkey FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE RESTRICT;


--
-- Name: procurement_accounts procurement_accounts_credential_id_fkey; Type: FK CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.procurement_accounts
    ADD CONSTRAINT procurement_accounts_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES integration.credentials(id) ON DELETE SET NULL;


--
-- Name: procurement_products procurement_products_procurement_account_id_fkey; Type: FK CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.procurement_products
    ADD CONSTRAINT procurement_products_procurement_account_id_fkey FOREIGN KEY (procurement_account_id) REFERENCES procurement.procurement_accounts(id) ON DELETE RESTRICT;


--
-- Name: procurement_products procurement_products_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.procurement_products
    ADD CONSTRAINT procurement_products_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES integration.raw_records(id) ON DELETE SET NULL;


--
-- Name: spu_images spu_images_channel_account_id_fkey; Type: FK CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.spu_images
    ADD CONSTRAINT spu_images_channel_account_id_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: spu_images spu_images_channel_product_id_fkey; Type: FK CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.spu_images
    ADD CONSTRAINT spu_images_channel_product_id_fkey FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE RESTRICT;


--
-- Name: spu_images spu_images_uploaded_by_key_id_fkey; Type: FK CONSTRAINT; Schema: procurement; Owner: -
--

ALTER TABLE ONLY procurement.spu_images
    ADD CONSTRAINT spu_images_uploaded_by_key_id_fkey FOREIGN KEY (uploaded_by_key_id) REFERENCES security.api_keys(id) ON DELETE SET NULL;


--
-- Name: daily_actions daily_actions_batch_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_actions
    ADD CONSTRAINT daily_actions_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES publishing.daily_batches(id) ON DELETE RESTRICT;


--
-- Name: daily_actions daily_actions_execution_session_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_actions
    ADD CONSTRAINT daily_actions_execution_session_id_fkey FOREIGN KEY (execution_session_id) REFERENCES publishing.daily_execution_sessions(id) ON DELETE RESTRICT;


--
-- Name: daily_actions daily_actions_video_task_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_actions
    ADD CONSTRAINT daily_actions_video_task_id_fkey FOREIGN KEY (video_task_id) REFERENCES publishing.daily_video_tasks(id) ON DELETE RESTRICT;


--
-- Name: daily_device_bindings daily_device_bindings_shop_pk_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_device_bindings
    ADD CONSTRAINT daily_device_bindings_shop_pk_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: daily_events daily_events_action_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_events
    ADD CONSTRAINT daily_events_action_id_fkey FOREIGN KEY (action_id) REFERENCES publishing.daily_actions(id) ON DELETE RESTRICT;


--
-- Name: daily_events daily_events_batch_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_events
    ADD CONSTRAINT daily_events_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES publishing.daily_batches(id) ON DELETE RESTRICT;


--
-- Name: daily_events daily_events_incident_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_events
    ADD CONSTRAINT daily_events_incident_id_fkey FOREIGN KEY (incident_id) REFERENCES publishing.daily_holds(id) ON DELETE RESTRICT;


--
-- Name: daily_holds daily_holds_batch_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_holds
    ADD CONSTRAINT daily_holds_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES publishing.daily_batches(id) ON DELETE RESTRICT;


--
-- Name: daily_holds daily_holds_recheck_action_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_holds
    ADD CONSTRAINT daily_holds_recheck_action_id_fkey FOREIGN KEY (recheck_action_id) REFERENCES publishing.daily_actions(id) ON DELETE RESTRICT;


--
-- Name: daily_holds daily_holds_source_action_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_holds
    ADD CONSTRAINT daily_holds_source_action_id_fkey FOREIGN KEY (source_action_id) REFERENCES publishing.daily_actions(id) ON DELETE RESTRICT;


--
-- Name: daily_notifications daily_notifications_event_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_notifications
    ADD CONSTRAINT daily_notifications_event_id_fkey FOREIGN KEY (event_id) REFERENCES publishing.daily_events(id) ON DELETE RESTRICT;


--
-- Name: daily_notifications daily_notifications_incident_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_notifications
    ADD CONSTRAINT daily_notifications_incident_id_fkey FOREIGN KEY (incident_id) REFERENCES publishing.daily_holds(id) ON DELETE RESTRICT;


--
-- Name: daily_recovery_rounds daily_recovery_rounds_batch_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_recovery_rounds
    ADD CONSTRAINT daily_recovery_rounds_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES publishing.daily_batches(id) ON DELETE RESTRICT;


--
-- Name: daily_resource_leases daily_resource_leases_action_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_resource_leases
    ADD CONSTRAINT daily_resource_leases_action_id_fkey FOREIGN KEY (action_id) REFERENCES publishing.daily_actions(id) ON DELETE RESTRICT;


--
-- Name: daily_resource_leases daily_resource_leases_execution_session_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_resource_leases
    ADD CONSTRAINT daily_resource_leases_execution_session_id_fkey FOREIGN KEY (execution_session_id) REFERENCES publishing.daily_execution_sessions(id) ON DELETE RESTRICT;


--
-- Name: daily_store_plans daily_store_plans_batch_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_store_plans
    ADD CONSTRAINT daily_store_plans_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES publishing.daily_batches(id) ON DELETE RESTRICT;


--
-- Name: daily_video_tasks daily_video_tasks_batch_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_video_tasks
    ADD CONSTRAINT daily_video_tasks_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES publishing.daily_batches(id) ON DELETE RESTRICT;


--
-- Name: daily_video_tasks daily_video_tasks_plan_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.daily_video_tasks
    ADD CONSTRAINT daily_video_tasks_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES publishing.daily_store_plans(id) ON DELETE RESTRICT;


--
-- Name: video_publish_confirmations fk_video_publish_confirmation_task_id; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_confirmations
    ADD CONSTRAINT fk_video_publish_confirmation_task_id FOREIGN KEY (task_id) REFERENCES publishing.video_publish_tasks(id) ON DELETE RESTRICT;


--
-- Name: video_publish_attempts video_publish_attempts_related_attempt_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_attempts
    ADD CONSTRAINT video_publish_attempts_related_attempt_id_fkey FOREIGN KEY (related_attempt_id) REFERENCES publishing.video_publish_attempts(id) ON DELETE RESTRICT;


--
-- Name: video_publish_attempts video_publish_attempts_task_id_fkey; Type: FK CONSTRAINT; Schema: publishing; Owner: -
--

ALTER TABLE ONLY publishing.video_publish_attempts
    ADD CONSTRAINT video_publish_attempts_task_id_fkey FOREIGN KEY (task_id) REFERENCES publishing.video_publish_tasks(id) ON DELETE RESTRICT;


--
-- Name: focused_spus fk_focused_spus_product; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.focused_spus
    ADD CONSTRAINT fk_focused_spus_product FOREIGN KEY (shop_pk, spu_id) REFERENCES commerce.products_spu(shop_pk, spu_id) ON DELETE RESTRICT;


--
-- Name: focused_spus fk_focused_spus_shop; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.focused_spus
    ADD CONSTRAINT fk_focused_spus_shop FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE RESTRICT;


--
-- Name: product_cost_snapshots product_cost_snapshots_channel_product_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.product_cost_snapshots
    ADD CONSTRAINT product_cost_snapshots_channel_product_id_fkey FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE RESTRICT;


--
-- Name: product_profit_daily product_profit_daily_channel_product_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.product_profit_daily
    ADD CONSTRAINT product_profit_daily_channel_product_id_fkey FOREIGN KEY (spu_pk) REFERENCES commerce.products_spu(id) ON DELETE RESTRICT;


--
-- Name: shop_fee_rate_estimates shop_fee_rate_estimates_shop_pk_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.shop_fee_rate_estimates
    ADD CONSTRAINT shop_fee_rate_estimates_shop_pk_fkey FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE CASCADE;


--
-- Name: artifacts artifacts_attempt_id_fkey; Type: FK CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.artifacts
    ADD CONSTRAINT artifacts_attempt_id_fkey FOREIGN KEY (attempt_id) REFERENCES runninghub.attempts(id);


--
-- Name: asset_uploads asset_uploads_quota_id_fkey; Type: FK CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.asset_uploads
    ADD CONSTRAINT asset_uploads_quota_id_fkey FOREIGN KEY (quota_id) REFERENCES runninghub.quotas(id);


--
-- Name: attempts attempts_job_id_fkey; Type: FK CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.attempts
    ADD CONSTRAINT attempts_job_id_fkey FOREIGN KEY (job_id) REFERENCES runninghub.jobs(id);


--
-- Name: attempts attempts_quota_id_fkey; Type: FK CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.attempts
    ADD CONSTRAINT attempts_quota_id_fkey FOREIGN KEY (quota_id) REFERENCES runninghub.quotas(id);


--
-- Name: jobs jobs_batch_id_fkey; Type: FK CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.jobs
    ADD CONSTRAINT jobs_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES runninghub.batches(id);


--
-- Name: profiles profiles_workflow_version_id_fkey; Type: FK CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.profiles
    ADD CONSTRAINT profiles_workflow_version_id_fkey FOREIGN KEY (workflow_version_id) REFERENCES runninghub.workflow_versions(id);


--
-- Name: templates templates_human_id_fkey; Type: FK CONSTRAINT; Schema: runninghub; Owner: -
--

ALTER TABLE ONLY runninghub.templates
    ADD CONSTRAINT templates_human_id_fkey FOREIGN KEY (human_id) REFERENCES media.digital_humans(id);


--
-- Name: role_permissions role_permissions_permission_code_fkey; Type: FK CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.role_permissions
    ADD CONSTRAINT role_permissions_permission_code_fkey FOREIGN KEY (permission_code) REFERENCES security.permissions(code) ON DELETE CASCADE;


--
-- Name: role_permissions role_permissions_role_code_fkey; Type: FK CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.role_permissions
    ADD CONSTRAINT role_permissions_role_code_fkey FOREIGN KEY (role_code) REFERENCES security.roles(code) ON DELETE CASCADE;


--
-- Name: user_roles user_roles_role_code_fkey; Type: FK CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.user_roles
    ADD CONSTRAINT user_roles_role_code_fkey FOREIGN KEY (role_code) REFERENCES security.roles(code) ON DELETE CASCADE;


--
-- Name: user_roles user_roles_user_id_fkey; Type: FK CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.user_roles
    ADD CONSTRAINT user_roles_user_id_fkey FOREIGN KEY (user_id) REFERENCES security.users(id) ON DELETE CASCADE;


--
-- Name: user_sessions user_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: security; Owner: -
--

ALTER TABLE ONLY security.user_sessions
    ADD CONSTRAINT user_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES security.users(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--

\unrestrict MJMYaogKnqBh6GS0eb0TLLOemU0VSGeRaXQh4HiVtNn4kPp0wcyI2uBoQ4LqAsF


-- ── 基线 alembic 版本戳(由生成脚本写入;upgrade head 从此之后应用增量)──
INSERT INTO public.alembic_version (version_num) VALUES ('0085_device_devices_operator');
