# docs/schema/ — 数据库结构（DDL 快照与数据结构索引）

> 本目录是 **tts-erp 数据结构的唯一文档化出口**：一份由脚本从真实库生成的 DDL 快照
> + 一份人读的数据结构索引。**不手改 SQL**；结构变化走 alembic migration，然后重新生成快照。

## 1. 文件

| 文件 | 是什么 |
| --- | --- |
| [`schema_tts_erp.sql`](schema_tts_erp.sql) | 当前 Alembic head 的 DDL 快照，可对空库重放，含业务 schema、表、视图和 `public.alembic_version`。由 `scripts/regen_schema.py` 生成，**禁止手改** |
| [`schema_storage.sql`](schema_storage.sql) | `procurement.spu_images`（SPU 图片元数据）的补丁式幂等 DDL，不走 ORM；测试在 `tests/api/conftest.py` 会用到它描述的表 |

## 2. 维护规则（怎么保持"是现在的数据结构"）

1. **每个 alembic migration 合入后必须重新生成快照**，与 migration 同一个提交里更新：
   ```bash
   # 只读 pg_dump；用跑完全部迁移的库（推荐模板库，先确认它在 alembic head）
   python3 scripts/regen_schema.py --db-url "postgresql://postgres@localhost/tts_erp_test_template"
   ```
   `scripts/regen_schema.py` 只读不写库，剥掉 `\restrict` 等噪音，保留表、序列、函数和视图。
   快照用于空库，已有库通过迁移升级，以免重建同名视图和约束时报错。
2. **生成源必须在当前 alembic head**（当前 head：`0142_video_search_drive_file_id`）：
   ```bash
   docker exec postgres psql -U postgres -tAc "SELECT version_num FROM alembic_version" -d tts_erp_test_template
   ```
   落后于 head 的库（例如旧的 `tts_erp_v3_test`）会把旧结构写进文档，不要用。
   实例级扩展（如 `pg_stat_statements`）属容器配置，不在快照范围内；`vector` 是 `video_search` 表类型的重放前置条件，快照保留其扩展声明。
3. **结构变化要同步人读索引**（下表 §3）：新表/新列的业务含义写进对应 schema 段落；
   口径类含义写进 [`docs/business/`](../business/)，枚举值写进 [`docs/reference/enums/`](../reference/enums/)。
4. 历史漂移教训（2026-08-25）：手维护的 schema.sql 曾漏 7 张表、列名写错，
   healthz/sync/db 三处互相矛盾——**只有"生成 + 同步"这条路是可靠的**。

## 3. 数据结构索引（截至 migration 0142）

现行模型见 [db/models](../../tts_erp_v2/db/models/)，结构变化见 [Alembic 迁移](../../alembic/versions/)；
「业务概念 ↔ 物理表字段」映射见 [`docs/business/spu-profitability.md`](../business/spu-profitability.md) 附录 A；
枚举值全集见 [`docs/reference/enums/`](../reference/enums/)。命名约定见
[`docs/architecture/adr/0003-commerce-naming-refactor.md`](../architecture/adr/0003-commerce-naming-refactor.md)
（内部主键 `shop_pk` / `spu_pk`；时间双字段约定见 ADR-0001）。

### commerce —— TikTok 商品与销售（6 表）
| 表 | 含义 |
| --- | --- |
| `shops` | 店铺接入事实；`shop_alias` 保存人工维护的别名，与同步的 `account_name` 独立；`shop_code`、`discovered_at`、`plugin_metadata` 记录插件发现信息。业务查询资格由本店 credential、Service ID、App 与 revision 的完整关联决定，不只看 `credential_id` 是否为空 |
| `products_spu` / `products_sku` | 商品维度（SPU / SKU）；`spu_pk` 是全库 ROI、成本、广告关联的枢纽 |
| `sales_orders` / `sales_order_lines` | 订单头 / 订单行；行 GMV = `quantity × unit_price`（客户实付）；窗口归属用 `COALESCE(order_time, paid_at)` |
| `sales_order_line_price_observations` | 订单行价格观测快照（来源版本 + 抓取时间 + 语义哈希去重） |

### finance —— 结算与到账（4 表）
| 表 | 含义 |
| --- | --- |
| `settlement_statements` / `settlement_transactions` | 平台结算单 / 订单级结算交易 |
| `settlement_components` | 结算费用分项：`SETTLEMENT`（卖家实际到账，净收入唯一权威）、`FEE`（平台总扣除，费率分子）、`CUSTOMER_REFUND` 等 |
| `payouts` | 提现记录 |

### finance_next —— 财务中心与费率快照（6 表）

结算单、结算交易、费用分项、分项类型与打款记录。第六张表由 [0127](../../alembic/versions/0127_next_fee_rates.py) 新增，`shop_fee_rate_estimates` 与旧费率快照独立。仓内 SQL 快照尚未包含这张表，核对时以迁移为准。

### fulfillment —— 物流（2 表）
`shipments`（包裹）、`tracking_events`（轨迹）；`action_code` 是海外取消/送达/退回的判定依据
（速查见 [`docs/reference/enums/action-code.md`](../reference/enums/action-code.md)）。

### after_sales —— 售后（9 表）
`cases`（售后单：`RETURN_AND_REFUND` / `REFUND_ONLY` / `CANCELLATION` + 状态机）、
`case_lines`（退货件数和退款额，行级金额可能缺失）。`monitor_events / monitor_changes / monitor_evidence / monitor_ticks / monitor_outbox` 支持[异常监控](../ops/after-sales-v2.md)，`reason_alert_sends / reason_alert_send_cases` 记录通知及关联案件。

### plugin —— Chrome 扩展采集与探活（30 表）
盈利对比的历史观察读取复用 `ad_daily.idx_ad_daily_coverage`；
`ad_raw_log.ix_ad_raw_log_empty_observation` 覆盖 seller/endpoint/kind/day 筛选及
advertiser/campaign 返回字段，仅收录已标记空成功且 campaign 非空的行，不索引正文。
0091 使用并发构建，部署重试会重建本索引遗留的 INVALID 状态；不删除业务行。

`raw_log` 理念已退役，业务表即事实：订单域 `orders / order_lines / order_details / order_timeline`，
物流域 `shipments / tracking_events`，结算域 `settlements / settlement_details`，
售后域 `after_sales / after_sale_items`，广告域 `ad_daily / ad_raw_log / campaign_opt_logs / ad_campaigns`
（`ad_today` 于 2026-12-12 迁移 `0109_retire_ad_today` 退役 DROP），
拦截管理 `intercept_configs / intercept_sessions / intercepted_requests / intercept_sync_cursors`，
观测 `plugin_logs`。协议契约见 [`docs/api/dumps-data-contract.md`](../api/dumps-data-contract.md)。
`ad_campaigns` 以 `(seller_id, advertiser_id, campaign_id)` 为主键保存计划的最新原始状态，
`observed_at` 为源采集时间、`received_at` 为首次接受该观察的入库时间；只接受更新的观察。
它与日级消耗表分开，不按本轮缺失推断删除，也不参与金额计算。
`ad_sync_runs` 记录轮次，`ad_sync_snapshot_parts` 暂存分片，`ad_sync_snapshots` 记录快照，`ad_collection_leases` 管理采集租约。`monitor_health` 仅为旧 ERP 探活遗留表。当前探活由 [Zabbix](../plugins/monitor/zabbix-monitor.md) 接收。

增量采集域：`alibaba_orders / alibaba_order_details / alibaba_refunds` 保存 1688 采购与退款采集，
`buy_assistant_suppliers / buy_assistant_supplier_logs` 保存采购助手供应商台账与变更记录，
`ad_coverage_daily` 保存广告覆盖率的日级物化结果。

### miaoshou —— 妙手采购采集（9 表）
`packages / package_items / package_gift_items`（包裹）、`purchase_prices`（采购价，历史保留，不参与定价）、
`purchase_order_raw_records / package_raw_records`（原始报文，其中 `purchase_order_raw_records` 同时作为采购单关联任务的脱敏 raw 留证）、
`tiktok_purchase_order_links`（1688 采购单 ↔ TikTok 订单关联）、`sync_cursors / sync_issues`。

`tiktok_purchase_order_links` 保存多对多外部关联：`purchase_order_sn` 与 `platform_order_sn` 非空且全局唯一
（跨妙手许可与 `miaoshou_web` 凭据共用一行），`platform_order_sn`、`raw_record_id` 与 `active` 有索引；
`active` / `removed_at` 用于软失效，保留历史行，另有 `first_seen_at` / `last_seen_at` / `synced_at`
与采购上下文快照列（`purchase_platform`、`purchase_order_status`、`relate_status`、`shop_name`、
`source_purchase_at`、`source_endpoint`、`payload_hash`）。`credential_id`（可空）、`raw_record_id`（非空）、
`order_pk`（可空）、`shop_pk`（可空）分别外键引用 `integration.credentials`、
`miaoshou.purchase_order_raw_records`、`commerce.sales_orders` 和 `commerce.shops`；
`shop_pk` / `order_pk` 仅在店铺与订单唯一解析时写入，歧义或订单未同步时留空并在
`miaoshou.sync_issues` 记录 `resource='purchase_order_links'` 的 issue。游标使用
`sync_cursors` 的 `purchase_order_links`（增量日）与 `purchase_order_links_full`（每日全量标记）。
契约与任务行为见 [妙手平台](../reference/miaoshou-platform.md)。

### procurement —— 采购与成本（4 表）
`manual_product_costs`（页面维护及文件导入的采购价历史，`valid_to IS NULL` 为当前有效，是唯一采购价来源；缺价时回退 40 CNY）、
`procurement_products / procurement_accounts`（货源）、`spu_images`（SPU 图片元数据，DDL 见 `docs/schema/schema_storage.sql`）。

### reporting —— 报表与派生快照（8 表、2 视图）
`shop_fee_rate_estimates` 为旧读源的 `fee-v2` 日快照。新读源使用 `finance_next` 下的独立快照。`focused_spus` 保存重点关注集合。
`profit_forecast_purchase_versions`（采购价修订）、`profit_forecast_runs`（批次与版本）、`profit_forecast_orders`（逐单输入和候选预测）、`profit_forecast_outcomes`（历次结算观测）供[未结清利润回溯](../business/profit-forecast-audit.md)使用。

两个普通视图在查询时读取最新结算观测，均只返回汇总值。

- `profit_forecast_comparison_daily` 按越南收盘日、V15 正式批次与 V16 影子批次、店铺和订单范围，列出同批预测、已确认子集及其偏差。整组实际和偏差仅在非空且全部确认时可用。
- `profit_forecast_comparison_summary` 按范围统计各店和跨店的完整、未完整与空样本店铺日数。`shop_pk IS NULL` 表示跨店汇总。误差、胜负和保守值覆盖率只使用同期生成、非空且全部确认的店铺日。补算日的 `is_backfill` 为真，在汇总中只计入 `backfill_shop_days`。

`product_cost_snapshots` / `product_profit_daily` **仅保留历史物理表及数据**：
2026-12-03 已删除相关任务、实现、ORM 和查询 API，不再作为成本或盈利来源。
本次无删表迁移；历史数据清理须另行确认，详见
[`退役范围与验证`](../archive/2026-12-15/plans/2026-12-03-retire-legacy-reporting.md)。

### fx —— 汇率（2 表）
`exchange_rate_snapshots / exchange_rates`；盈利换算的唯一汇率来源（快照缺失 = 结果不可计算）。

### integration —— 上游接入与同步（10 表）
`credentials / tiktok_app_credentials / oauth_states`（凭证，只经 `tts_erp_v2.proxy.token_service`）、
`sync_jobs / sync_cursors / sync_issues`（同步任务/游标/异常）、`raw_records`（原始报文留证）、
`sync_runs / sync_run_cancellations / sync_run_reviews`（同步运行、取消与复核）。

`tiktok_app_credentials` 使用独立 `id` 主键，`shop_pk` 关联店铺，
`(shop_pk, service_id)` 唯一；`revision` 标识本店 App 配置版本，OAuth state
绑定目标店铺、Service ID 和该版本，拒绝过期配置的回调。

### config —— 运行配置（3 表）
`runtime_config_items / runtime_config_revisions / runtime_config_secrets`（旧表 `enum_map` 已于 `0134_drop_enum_map` 迁移删除，线上枚举读取 `ui.enum_map.v1` 已发布版本）
（运行配置下发，见 [`docs/ops/runtime-config-management.md`](../ops/runtime-config-management.md)）。

### security —— 访问控制（7 表）
`api_keys`、`users / roles / permissions / role_permissions / user_roles / user_sessions`
（见 [`docs/design/user-account-authz-design.md`](../design/user-account-authz-design.md)、
[访问策略](../design/access-policy-module.md)）。

### publishing —— TikTok 视频发布（18 表）
`video_publish_tasks` 保存 upload generation/key/PUT-ticket expiry、每轮 execution generation、任务状态、publish/cleanup 双 owner lease、下载副作用前登记的 generation-scoped `spool_path` 与三类资源清理状态；
`video_publish_attempts` 是 append-only publish/verify 审计记录（保留历史 Artemis 提交身份字段），关系/session、Prompt、设备路径/序列号、app package、profile 与 verification level 构成不可变 submission identity；
`video_publish_confirmations` 保存人工“确认已发布”的审计事实（操作者与请求身份、数据库时间、幂等 requestId）；
`worker_heartbeats` 保存发布 Worker 的受控 readiness 与设备探测状态。手工单条视频发布子系统已下线，这四张表结构保留，仅承载既有审计事实；表结构见
[`schema_tts_erp.sql`](schema_tts_erp.sql)。

每日工作流另有 14 张表，与上述历史手工任务表分开：`daily_batches / daily_video_tasks` 保存每日根批次与逐视频身份；
`daily_device_bindings` 保存设备绑定（`deleted_at` 软删除：行保留审计，退出列表、准入和机号占用），`daily_executor_grants / daily_execution_sessions / daily_actions / daily_resource_leases` 保存执行授权、会话、动作及共享资源占用；
`daily_holds / daily_events / daily_event_outbox / daily_commands / daily_notifications` 保存持久阻塞、证据事件、事件 outbox、幂等命令及通知 outbox；
`daily_device_control_leases` 保存浏览器远程操控的单设备人工租约（TTL、generation、强抢来源）。
人工验证码复查、未知提交核验和跨日恢复都延续原台账。详见[每日控制合同](../video-publish/daily/architecture.md)。
`daily_device_presence` 是桥接上报的设备在线状态：每台设备一行，只保留最近一次 ADB 观察（`adb_state` 取 device/offline/unauthorized/unknown），是否在线由 `reported_at` 的新鲜度判断，不做历史留存，也不参与每日发布状态机。

### analytics —— 派生分析物化结果（5 表）
`spu_deterioration_alerts` 仅保留历史决策快照。页面、读取 API 和评估任务均已退役，见[归档说明](../archive/2026-12-15/spu-profit-deterioration/README.md)。
`bi_scope_daily / bi_spu_daily` 保存范围与商品的日级汇总。`bi_business_history` 支持经营历史，版本与回退条件见[驾驶舱设计](../design/bi-cockpit.md)。

`bi_shop_daily`：经营驾驶舱的店铺日级预聚合指标，主键 `(shop_pk, report_day)`，另有 `report_day` 索引。作业对窗口内每一天都写一行（没有业务数据的日期写零值），`has_activity` 记录当天是否真的有订单/广告/净利，读侧据此推导有效起止日；`calculation_version` 是口径版本，读侧任一行版本不符即整窗回退利润引擎。0102 追加五个按天 ROI 的分子分母分量列（`roi_nc_prime_cny` / `roi_spend_cny` / `roi_cogs_kept_cny` / `roi_ad_gmv_cny` / `roi_ad_max_spend_cny`）：比值不能跨店相加，读侧先跨店求和再相除。写入方是 `tts_erp_v2.analytics.bi_preagg`（独立 systemd timer，不进 sync_worker 调度器），`shop_pk` 不加外键。契约见 [`docs/design/bi-cockpit.md`](../design/bi-cockpit.md)。

### media —— 媒体资产库、素材包与数字人（6 表）
`media_assets` 保存图片和视频元数据与对象存储绑定。`is_portrait` 标记形象照，普通素材查询排除这些记录；
`digital_humans` 保存数字人（人设档案）记录，`portrait_asset_id` 指向可选的形象照。素材和档案的卡片列表按 `updated_at` 与 `id` 降序续载；
`digital_human_assets` 是数字人 ↔ 资产多对多链接（资产可无归属，也可同时挂多个数字人）。
`media_packs` 保存包名与创建幂等令牌，`media_pack_videos` 以从 1 开始且包内唯一的 `position` 关联有序视频，`digital_human_packs` 关联数字人与包。
对象字节流不进数据库，浏览器凭预签名 URL 直传对象存储。契约见
[`docs/design/media-asset-library.md`](../design/media-asset-library.md)。

### runninghub —— 换装生成与恢复（9 表）
`workflow_versions` 保存不可变完整工作流、结构检查与 hash；`profiles` 是服务端凭据引用和默认实例/并发配置；
`templates` 固化数字人 A/B/C 六段视频快照；`batches / jobs / attempts` 分别记录计划、稳定 SKU/图片/人物/模板/片段身份与种子、每次提交的云端 ID/脱敏回执/费用和恢复状态；
`quotas` 以凭据指纹共享预留和配置错误派发闸；`asset_uploads` 是凭据范围内的 SHA256 上传缓存；
`artifacts` 保存 raw/final 规格、hash 和对象存储绑定。契约见 [RunningHub 接入](../api/runninghub.md)。

### video_search —— 外部视频向量检索（2 表）

`datasets` 登记向量编码与排序版本，首条数据集为 `sq_v1`（Marqo FashionSigLIP、8 帧整帧均值、768 维 FP32、冻结 ranker v1.0.0）。`videos` 以 `(dataset_id, video_pk)` 对应源 NPY 行号，以 `(dataset_id, aweme_id)` 唯一识别作品；`author_name` 限定同博主候选范围，`sha256` 识别完全相同文件，`embedding vector(768)` 保留单位向量。可空 `drive_file_id` 保存经 Drive 作者索引核实的文件 ID，分享查询不再重复下载作者 CSV，缺失时仍可显式回填且不会覆盖已有不同值。原始/本地路径只用于溯源，源完成时间按原文保留，导入及审计时间使用 UTC。快照、幂等导入与精确查询见[视频向量 pgvector 接入](../design/video-search-pgvector.md)。

### 全库约定
- **FK 策略**：同步镜像表不带外键，写入为幂等 upsert，父行先于子行；仅历史例外已清理。
- **时间**：双时间字段 `created_at` + `updated_at`（ADR-0001），全部 aware UTC。
- **幂等重放**：`CREATE TABLE/INDEX/TRIGGER` 均 `IF NOT EXISTS` / `OR REPLACE`；设计目标是
  "空库干净重放"，不要对已填充的生产库直接重放。
