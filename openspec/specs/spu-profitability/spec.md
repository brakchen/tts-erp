# SPU 盈利口径

## Purpose

规定 SPU ROI 报表（GET /v2/analytics/spu-roi）的盈利计算口径：经营日归属、订单与严格全损判定、当前净收入与成本、利润与 ROI、广告系统指标、V15 预计净利润及范围汇总。

## Requirements

### Requirement: 经营日按越南日界归属

当前经营窗口与 V15 都 MUST 按所选经营日归属：窗口两端为越南当地日（Asia/Ho_Chi_Minh），结束日包含当天；订单、退款、全损、取消与关联证据统一按 COALESCE(order_time, paid_at) 归属；SQL 边界用 [start_local_midnight, end_plus_one_local_midnight) 的 UTC 半开区间；广告日表用同一组越南日期标签 [w_start, w_end+1)；店铺 region 缺失时也使用越南日界。（来源：docs/business/spu-profitability.md §3.2）

#### Scenario: 跨越南零点订单归属
- **WHEN** 订单在越南时间 23:30 下单，另一单在次日 00:30 下单
- **THEN** 两单分别归入各自的越南经营日

#### Scenario: 售后与结算日期不改变归属
- **WHEN** 售后完成、结算或物流事件发生在订单所属经营日之后
- **THEN** 仍按订单的 COALESCE(order_time, paid_at) 归属原经营日

### Requirement: 一致性快照与计算时点

一次请求的订单、结算、售后、物流、广告、成本与汇率 MUST 在同一个只读 REPEATABLE READ 快照内读取并共享 calculated_at；响应必须暴露 calculated_at；当前指标只使用截至计算时点已确认的退款与全损事实；采购成本与汇率使用计算当天最新有效口径，历史窗口也按当天值重估，不回溯到经营窗口。（来源：docs/business/spu-profitability.md §1.2、§3.1、§3.5）

#### Scenario: 响应带计算时点
- **WHEN** 请求 SPU ROI 报表
- **THEN** 响应包含本次快照的 calculated_at

#### Scenario: 历史窗口按当前成本与汇率重估
- **WHEN** 查询历史经营窗口且采购成本或汇率快照已更新
- **THEN** 结果使用计算当天的最新成本与汇率重新估值

### Requirement: 已付款、退款与严格全损分类

盈利事实 MUST 只把 PAID_SALES_ORDER_STATUSES（AWAITING_SHIPMENT、PARTIAL_SHIPPING、AWAITING_COLLECTION、IN_TRANSIT、DELIVERED、COMPLETED）计为已付款；UNPAID、ON_HOLD 不进入盈利事实，CANCELLED 进入取消分类。严格全损 MUST 满足终局物流全损（如 80101 事件）或已海外暴露且整单已全额退款（order_gmv > 0 且 final_refund_amount >= order_gmv）；国内取消、部分退款、未付款或挂起订单（海外终局退回的货到付款取消单除外）不计严格全损；退款订单与全损订单不得混用。（来源：docs/business/spu-profitability.md §4.1、§4.3、§4.4）

#### Scenario: 国内取消全额退款不计严格全损
- **WHEN** 已付款订单国内取消并全额退款，没有海外暴露或终局物流全损证据
- **THEN** 不计入严格全损

#### Scenario: 部分退款是退款订单但不是全损
- **WHEN** 订单只有部分退款
- **THEN** 计入退款订单，不计入严格全损

#### Scenario: 海外取消的货到付款单
- **WHEN** 无 paid_at 的 CANCELLED 货到付款单同时有 38301 到达目的国与 80101 终局退回事件
- **THEN** 计入严格全损订单数与取消单货本，但不计为销售收入

### Requirement: 当前净收入

当前净收入 MUST 由已结算实际到账与未结算估算组成：已结算行净收入 = 订单实际 SETTLEMENT × 行 GMV / 订单 GMV；未结算行费后收入 = 行 GMV × (1 − fee_rate_used)；current_unsettled_net = unsettled_sales_after_fee − confirmed_unsettled_refund_after_fee；current_net_revenue = settled_net + current_unsettled_net。已结算到账不得再乘平台费率或全损率；未结算只估平台费并扣已确认但尚未反映的退款；不得乘当前退款率或历史样本 p；已确认退款只扣一次。（来源：docs/business/spu-profitability.md §5.2）

#### Scenario: 已结算订单不再扣费率
- **WHEN** 订单已有实际 SETTLEMENT 结算事实
- **THEN** 已结算净收入直接取实际到账，不再乘平台费率或全损率

#### Scenario: 未结算只估平台费
- **WHEN** 订单尚未结算
- **THEN** 未结算净收入 = 行 GMV × (1 − fee_rate_used) 减去已确认未结算退款，不乘当前退款率或全损率

### Requirement: 平台费率来源

未结算估算使用的 fee_rate_used MUST 先按财务读源选择同版本店铺快照（新路径 finance_next.shop_fee_rate_estimates 版本 fee-next-v1，旧路径 reporting.shop_fee_rate_estimates 版本 fee-v2），限 7 天内的有效记录，无可用快照时回退全局基线 0.308；店铺快照每 24 小时按近 180 天未退款已结算订单用 Σ|FEE| / Σ line_gmv 计算；已核算贡献与 V15 结果不再额外扣平台费。（来源：docs/business/spu-profitability.md §5.3）

#### Scenario: 优先使用 7 天内店铺快照
- **WHEN** 与当前财务读源同版本的店铺费率快照在 7 天有效期内
- **THEN** fee_rate_used 取该快照的店铺费率

#### Scenario: 无快照回退基线
- **WHEN** 没有可用的 7 天内有效快照
- **THEN** fee_rate_used 取全局基线 0.308

### Requirement: 成本与全损货本

采购成本 MUST 按当前有效人工采购价（procurement.manual_product_costs.valid_to IS NULL）计算：cogs_total = 付款销售件数 × 单价 + 未进入销售集合的严格全损取消件数 × 单价；缺价回退默认 40 CNY/件并在页面提示「采购成本含估算」；miaoshou.purchase_prices 不参与定价；strict_full_loss_cost 是 cogs_total 中的全损部分，不得在总采购成本或净利润中再次扣除；退款事实不冲减已计入货本；普通国内取消与未付款件不计成本。（来源：docs/business/spu-profitability.md §3.5、§5.4）

#### Scenario: 全损成本不重复扣
- **WHEN** 同一 SPU 付款销售 100 件，严格全损 10 件（7 件在付款集合内，3 件为海外取消全损），单价 20 CNY
- **THEN** 计成本 103 件 = 2,060 CNY，其中全损成本 200 CNY，净利润不再重复扣全损成本

#### Scenario: 缺少采购价回退默认 40 CNY
- **WHEN** 商品没有 valid_to IS NULL 的人工采购价
- **THEN** 按 40 CNY/件估算并在页面提示「采购成本含估算」

### Requirement: 当前利润、ROI 与空值

当前利润与 ROI MUST 按以下定义：current_net_profit = current_net_revenue − cogs_total − ad_spend；current_nc_prime = current_net_revenue − strict_full_loss_cost；current_roi = current_nc_prime / ad_spend；current_breakeven_roi = current_nc_prime / (current_nc_prime − current_cogs_kept)。ad_spend = 0 时 current_roi MUST 为 null；保本分母 ≤ 0 时为 null；有未结算订单时 net_profit 与 ROI 必须标记「含未结算平台费估算」；null 表示无解、样本缺失或分母为 0，不等同于 0。（来源：docs/business/spu-profitability.md §5.4、§9.1）

#### Scenario: 无广告消耗时 ROI 为空
- **WHEN** ad_spend = 0
- **THEN** current_roi 返回 null

#### Scenario: 仅有广告消耗
- **WHEN** 窗口内没有可估值的订单但有广告消耗
- **THEN** 利润为负广告费；命中订单全部缺估值时预计净利润为 null

### Requirement: 广告系统指标与估算状态

广告系统指标 MUST 独立于财务实际 ROI 计算：ad_system_actual_roi = attributed_ad_gmv / ad_spend；current_max_ad_spend = current_net_revenue − cogs_total − structured_additional_costs；ad_system_breakeven_roi = attributed_ad_gmv / current_max_ad_spend；历史广告金额与归因只读 plugin.ad_daily，不得读 plugin.ad_today 或把广告赠金混入 mixed_real_cost；缺少结算外必要成本时状态返回 estimated_known_costs 并以 ≈ 标示，最大可承受广告费 ≤ 0 或无归因 GMV 时返回 null。（来源：docs/business/spu-profitability.md §5.5、§7.3）

#### Scenario: 保本 ROI 的估算标记
- **WHEN** ad_system_breakeven_roi 可计算
- **THEN** 状态为 estimated_known_costs，页面以 ≈ 标示为已知成本下限估算

#### Scenario: 分母非正时为空
- **WHEN** current_max_ad_spend ≤ 0 或无归因 GMV
- **THEN** ad_system_breakeven_roi 返回 null

### Requirement: V15 预计净利润与回退

profit_basis=model 时全店与关注视图 MUST 使用 V15 订单贡献：预计净利润 = 预计净收入 − 预计消耗货本 − 同范围广告消耗；已结算用实际贡献；未结清优先取越南今日最新 V15 盘中批次，缺盘中批次用昨日正式批次，均缺时用昨日最后一次盘中快照并显示临时标识；已知订单贡献但无法核实货本拆分时保留净利润，预计净收入和预计消耗货本显示「—」；订单结清后创建日利润随之更新。（来源：docs/business/spu-profitability.md 文首「标准页的 V15 预测净利润」）

#### Scenario: 盘中批次缺失回退昨日正式批次
- **WHEN** 越南今日暂无 V15 盘中批次
- **THEN** 未结清订单使用昨日正式 V15 批次估值

#### Scenario: 均缺时使用盘后快照
- **WHEN** 今日盘中批次与昨日正式批次都缺失
- **THEN** 使用昨日最后一次盘中快照并显示临时标识

### Requirement: 范围汇总、分摊与去重

范围汇总 MUST 由后端按业务范围聚合并对订单去重：临时 spu_ids、搜索、排序与分页只改变明细，不改变整店或关注大盘；关注大盘只由当前完整关注名单限定，空名单返回空汇总与空明细；多商品订单按订单行销售额占比分摊广告前贡献及货本，销售额不完整或合计为零时改按件数；每个 SPU 只扣本商品广告费，未关联商品的订单份额与广告费保留在店铺合计，明细之和可能与整店不同；比率必须用全局去重后的分子分母重新计算。（来源：docs/business/spu-profitability.md §1.2、§2.1、§2.2）

#### Scenario: 跨商品订单的分摊与范围
- **WHEN** 同一订单含 A、B 两商品，按销售额分得广告前贡献 60 与 40 元，A 广告费 8 元、B 5 元、未关联广告费 2 元
- **THEN** 整店预计净利润 85 元，只关注 A 为 52 元，关注 A 与 B 为 87 元，搜索 A 时整店仍为 85 元

#### Scenario: 分页不改变汇总
- **WHEN** 改变 limit 或 offset
- **THEN** totals 保持不变

### Requirement: 请求参数与兼容契约

GET /v2/analytics/spu-roi MUST 使用 profit_basis=model 与 view=overview（默认）；report_version 省略或传 2 按 V2 执行，其他值返回 422；scope=all 与 shop_pk 互斥，scope=focused 必须带 shop_pk；临时 spu_ids 只用于单店全店明细且不得与 q 同传；through_yesterday 已移除，全部历史包含越南当天；默认按 roi_real 升序，limit 默认 100 最大 500；参数冲突返回 422；旧 view=table 返回 422；profit_basis=model_projection 仅 scope=focused 可用，其他范围返回 422；通用汇率缺失返回 503 FX_RATE_UNAVAILABLE。（来源：docs/design/spu-profitability-technical-design.md「复现页面请求」）

#### Scenario: 互斥参数冲突
- **WHEN** 请求同时传 scope=all 与 shop_pk，或 scope=focused 不传 shop_pk
- **THEN** 返回 422

#### Scenario: 旧契约被拒绝
- **WHEN** 请求 view=table 或 report_version=1
- **THEN** 返回 422

#### Scenario: model_projection 只允许关注视图
- **WHEN** scope 不是 focused 却传 profit_basis=model_projection
- **THEN** 返回 422
