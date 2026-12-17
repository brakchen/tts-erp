# SPU 盈利计算开发契约

> **业务口径权威来源**：飞书《SPU-ROI 计算口径》
> <https://kcn8bg11alpa.feishu.cn/wiki/SNeXwerJHiiNURkCmZwceF7XnSd>
> 本文最近一次对齐飞书文档 revision `246`（2026-10-05）。
>
> **本文职责**：把飞书定义的概念、口径和高层公式展开成可直接指导开发、测试和审查的详细契约，包括时间边界、状态判定、数据库字段、去重、币种、精度、空值、接口范围与兼容要求。本文不重新拥有或改写业务概念；与飞书冲突时以飞书为准，并应先修正文档差异，再改代码。
>
> **目标状态**：当前指标与预测指标分离。下文区分经营窗口、历史风险样本和 V15 估值。§11 单列严格全损判定。

## 标准页的 V15 预测净利润

SPU ROI V2 的全店和关注视图采用与[经营驾驶舱](profit-forecast-audit.md#经营概览的预测净利)相同的订单贡献来源。以下约定适用于 `profit_basis=model`，先说明全店经营，再说明关注名单如何改变汇总范围。

- 单店和全部店铺默认看越南当天。选择「今天」时，起止日均取当前越南日期，广告消耗使用当日已入库的累计值。选择「全部历史」时，不指定日期边界，包含越南当天，销售、广告、成本和利润共用这个范围。手动指定日期时按所选边界查询。订单按越南创建日归属，缺创建时间时使用付款时间。
- 利润卡并列展示当前和预计收支。核对时分别查看对应的货本与广告费。
- 当前净利润 = 当前净收入 − 当前采购成本 − 当前广告消耗。当前净收入含已结算实收和未结算估算，不能当作已到账利润。
- 预计净利润 = 预计净收入 − 预计消耗货本 − 同范围广告消耗。已结算使用实际贡献，未结清优先取越南今日最新 V15 盘中批次，暂无盘中批次时使用昨日正式 V15 批次的客观贡献。若两者均缺，暂用昨日最后一次盘中快照并显示临时标识。订单结清后，创建日的利润随之更新。30/90 天回看只影响历史风险等参考指标，不改变两栏收支。
- 订单贡献已经扣除货本。预计净收入按每笔广告前贡献加回该笔估值扣除的货本汇总，使用同一份结算、预测或补估证据。已收回商品的消耗货本为零，有回收概率的模型按未回收比例计货本。若已知订单贡献但无法核实其货本拆分，保留净利润，预计净收入和预计消耗货本显示「—」。
- 同单涉及多个 SPU 时，按订单行销售额占整单销售额的比例分摊广告前贡献及其货本。同一 SPU 的多行合并计算。若销售额不完整或合计为零，改按件数分摊。权重仍不可用时保留整单已知金额，相关明细显示缺失。多商品订单的 SPU 利润是分摊估值。
- 每个 SPU 只扣本商品的广告费。店铺合计按整店订单贡献减整店广告费计算，不受明细筛选或分页影响。未能关联商品的订单份额及广告费保留在店铺合计中，不能转给其他商品。因此可见明细之和可能与整店合计不同。
- 对已付款且无冻结成本的订单，已知件数但缺失商品关联或采购单价时，按驾驶舱默认单价（当前每件 40 元）估算货本。全损与成功退款核算时，若正式快照有可核实的同单明细采购价，优先使用该成本。缺少件数且无法确认货本时保留缺失。
- 丢件、退款和处理中流水沿用驾驶舱的核算与补估规则。商品和合计均展示覆盖率、补估及未计入笔数。每个商品内按订单去重，跨商品的同单在合计中只计一次。部分缺失时仍汇总可估值的订单，全部订单都无法估值时显示「—」。只有广告消耗的商品显示负广告费，确定的零利润按零显示。

---

## 重点关注 SPU 的 V15 预计净利润

V2 的单店关注视图使用 `report_version=2&view=overview&scope=focused&profit_basis=model`。在同一快照内读取授权店铺完整目录、有效关注名单、明细候选。关注视图按当前名单回看所选越南经营日，默认今天。空名单不执行估值。无活动成员保留，零分母比率为 null。

整单贡献和估值货本先按全体订单行分配，未知商品保留权重。每单合并关注份额后仅记录一次覆盖，再扣范围内商品广告费。未关联消耗留在整店。只有广告时预计净利润为负广告费，命中订单全部缺估值时为 null。缺少成本拆分不抹除可用贡献。

范围订单按主键去重。已完结退款按售后行归属回原订单日，其中退货退款仅含 `RETURN_AND_REFUND`。退款、退货退款、严格全损和国内取消均除以范围总单量。严格全损仍按完整订单证据独立判断，与退款可能重叠。

`profit_basis=model_projection` 仅用于 `scope=focused`（其他范围 422）。它只替换预计净利润，当前净利润仍在 `net_profit`，汇总使用整店范围，不能用于复现 V2 关注大盘。`report_version` 已不切换契约，省略或传 `2` 均按 V2 执行。

切换经营范围保留日期。快捷日期点击时按当时越南日期换算并立即查询：近 7 天、近 30 天、本月均含越南今天（结束日为今天），昨天是上一个完整日，全部历史清空两端。手动指定起止边界时只更新草稿，点「查询」按所选日期查询，清空两端进入全部历史。

## 1. 责任边界与强制不变量

### 1.1 文档分工

| 层级 | 权威内容 | 不应承载 |
| --- | --- | --- |
| 飞书《SPU-ROI 计算口径》 | 业务概念、指标含义、高层公式、产品行为 | SQL、表字段、wire 精度、兼容路径 |
| 本文 | 开发细则、时间算法、状态映射、数据源、聚合、精度、验收约束 | 与飞书竞争的另一套业务定义 |
| `docs/design/spu-profitability-technical-design.md` | deep module 接口、依赖方向、一致性快照 | 重复公式 |
| `docs/api/external-api.md` + `docs/api/_generated/endpoints.md` | HTTP 参数、响应字段和稳定性（前者语义与示例，后者是生成物清单） | 独立发明盈利口径 |
| `docs/archive/` | 历史决策和排障证据 | 现行计算依据 |

发现差异时必须按以下顺序处理：

1. 确认飞书当前版本和用户决定；
2. 更新本文的开发契约；
3. 更新接口文档、实现和测试；
4. 不得为了保持旧实现而在本文增加模糊回退或双重口径。

### 1.2 计算不变量

- 当前经营结果和 V15 都按所选经营日归属。历史风险样本独立回看，30/90 天选项不会改变 V15 预计净利润。
- 全店与关注视图都提供商品及范围汇总的 V15 估值。完整名单决定关注大盘，名单内的明细筛选不改变大盘。

- 订单级数量在大盘范围内按 `order_pk` 全局去重，不能把 SPU 行订单数相加。
- 金额和件数按入选商品行聚合；同一订单含多个入选 SPU 时，订单只计一次，商品行金额各计一次。
- 当前指标只使用截至计算时点已经确认的退款和全损事实；未来损失只进入预测指标。
- 已结算实际到账不得再次扣平台费或预测损失；已经确认的退款不得重复扣除。
- 采购成本和汇率使用计算当天的实时口径，不回溯到经营窗口或历史风险样本窗口。
- 所有计算在同一个只读 `REPEATABLE READ` 快照中完成，并共享 `calculated_at`、汇率和成本依据。
- 前端只渲染服务端结果与说明，不复制业务阈值、状态判定或公式。

### 1.3 统一术语

本文统一使用以下术语：

- **当前指标**：所选经营日期内，截至计算时点已经确认的业务事实，加上明确标识的未结算平台费估算。近期退款和全损尚未成熟时，它不是最终结果。
- **历史风险样本**：避开最近 7 个完整自然日后，向前 30 天或 90 天内有送达/签收证据的已付款订单（含已结算和已送达未结算）。
- **V15 估值范围**：按经营日归属的订单。已结算使用实际贡献，未结清使用可用的核算、补估或预测证据，覆盖缺口单独报告。
- **订单全损率 `p`**：历史风险样本内全损订单数除以已送达样本订单数；全损=已送达全损（终局物流全损或海外/送达后全额退款）+完结退货退款（RETURN_AND_REFUND）。跨境没有海外仓，退货退款无法重新入库销售，视同整单全损。
- **严格全损**：已付款订单的终局物流全损或海外/送达后全额退款；另计已到海外且终局退回的货到付款取消单所损失的货本。国内取消和部分退款不是整单全损。

“成熟”只描述历史风险样本已经跨过观察等待期，不应把近期开单的当前指标称为“已经成熟”。

---

## 2. 查询范围与聚合范围

### 2.1 店铺和 SPU 范围

SPU ROI 支持 `scope=all` 查询全部有权访问的店铺，不能同时传 `shop_pk`。此模式使用统一越南经营日和历史风险样本，在同一个只读快照中计算、汇总、排序和分页；精确 SPU 与重点关注仍须单店。

`shop_pk` 是单店查询的内部主键。V2 的单店全店或多店大盘不随临时选择、搜索、上架状态、投广、排序或分页改变。关注大盘只由当前完整关注名单限定。临时 `spu_ids` 只用于单店全店查询。空关注名单返回空汇总和空明细。

例如同一订单含 A、B 两个商品，按销售额分得广告前贡献 60 元、40 元。A 广告费 8 元，B 广告费 5 元，另有 2 元广告无法关联。若没有其他业务，整店预计净利润为 85 元。只关注 A 时为 52 元，同时关注 A 和 B 时为 87 元，两种关注范围都只计一单。若仅在全店视图搜索 A，整店汇总仍是 85 元。

### 2.2 行级金额与大盘订单去重

- 商品金额、商品件数、货本：按入选 `sales_order_lines` 聚合。
- 订单数、退款订单数、全损订单数、取消订单数、已送达样本数、预测对象订单数：在完整入选关系内 `COUNT(DISTINCT order_pk)`。
- `totals` 不受分页、排序和 `limit/offset` 影响。
- 比率必须使用全局去重后的分子和分母重新计算，不得平均 SPU 行比率。

---

## 3. 四套时间口径

### 3.1 计算时点

`calculated_at` 是本次一致性快照的 UTC 时间。所有结果必须暴露该时间，且同一响应中的订单、结算、售后、物流、广告、成本和汇率不得跨快照拼接。

### 3.2 当前经营窗口

页面通过 `w_start` / `w_end` 选择当前经营窗口：

- 两端均为越南当地日（`Asia/Ho_Chi_Minh`，UTC+7），`w_end` 包含当天；单店、跨店以及店铺 region 缺失时均使用该固定口径；
- SQL 边界转换为 `[start_local_midnight, end_plus_one_local_midnight)` 的 UTC 半开区间；
- 订单、退款、全损、取消和关联证据统一按订单 `COALESCE(order_time, paid_at)` 归属；
- 售后完成日、结算日和物流事件日不改变订单所属经营日；
- 广告日表使用同一组越南日期标签，按 `[w_start, w_end + 1)` 过滤 `day`；
- 报表时区不再由店铺 region 决定，也不在跨店查询时回退 UTC。订单、取消、退款、全损、日级汇总、预测及关联页面展示共用越南日界；底层 UTC 存储与 `calculated_at` 时间戳不变。
- 广告 `day` 是上游采集的日期标签；本次不移动或重写历史日级事实。

### 3.3 历史风险样本

`projection_lookback_days` 是 overview 保留的风险样本参数。可取 30 或 90，默认 30。它与经营日期、模型批次时间独立。旧的样本全损率推算规则见[已下线的统计投影](../archive/2026-12-15/business/statistical-projection.md)。

### 3.4 V15 估值时点

今天的订单可以进入估值。按文首批次顺序选择证据，不把同一订单的多个小时快照相加。正式批次复盘需要固定观测截点，不能用后来发布的账单修订回填当时尚不可见的凭证。详见[预测核对](profit-forecast-audit.md)。

### 3.5 实时估值时点

采购成本和汇率均使用计算当天的最新有效值：

- 采购成本：只取 `procurement.manual_product_costs.valid_to IS NULL` 的人工值；缺价时回退 `40 CNY/件`。`miaoshou.purchase_prices` 仅保留历史数据，不参与定价；
- 汇率：最新可用 `fx.exchange_rate_snapshots` / `fx.exchange_rates` 快照；
- 历史经营窗口也按当天成本和汇率重新估值，结果可随成本或汇率更新而变化；
- 页面必须展示成本来源、汇率 `as_of` 和 `calculated_at`，不得暗示为交易日历史会计值。

---

## 4. 订单生命周期与严格全损判定

### 4.1 已付款订单

已付款白名单来自 `tts_erp_v2.db.constants.PAID_SALES_ORDER_STATUSES`：

```text
AWAITING_SHIPMENT
PARTIAL_SHIPPING
AWAITING_COLLECTION
IN_TRANSIT
DELIVERED
COMPLETED
```

`UNPAID`、`ON_HOLD` 不进入盈利事实。`CANCELLED` 进入取消分类，不进入已付款销售集合。

### 4.2 已完结订单

一个订单满足任一条件即为已完结，集合按 `order_pk` 去重：

1. 存在结算事实；
2. 已确认送达；
3. 国内取消且结果已确定；
4. 已确认终局物流全损。

送达证据按以下任一信号成立：

- `sales_orders.status IN ('DELIVERED', 'COMPLETED')`；
- shipment 状态为 `DELIVERED`；
- `shipments.delivered_at IS NOT NULL`；
- tracking event `action_code = 50101`。

已完结集合只保留为旧 wire 字段（`projection_completed_*` / `completed_full_loss_rate`）的兼容口径，不再驱动预测。历史风险样本只取其中有送达证据的已付款子集：分母包含已结算和已送达未结算订单，不再包含已结算但未送达、国内取消但未送达的订单。

### 4.3 严格全损订单

已付款订单满足任一条件即为严格全损：

```text
is_terminal_logistics_full_loss
OR (
  is_overseas_exposed
  AND order_gmv > 0
  AND final_refund_amount >= order_gmv
)
```

`CANCELLED` 且没有 `paid_at` 的货到付款订单不计入已付款销售。若同时有 `38301` 到达目的国与 `80101` 终局退回事件，货本已暴露，作为严格全损计入订单数、件数与取消单货本；只有其一时不计。该例外不把未收款金额当作销售收入，也不进入未结算预测风险池。

当前结构化证据：

- `action_code = 80101`：退回卖家等终局物流失败信号；
- `action_code = 38301`：已经到达目的国；
- 送达证据见 §4.2；
- `final_refund_amount` 取已结算 `CUSTOMER_REFUND` 绝对值与已完成售后退款金额中的较大值，避免同一退款重复累计。

以下情况不进入严格全损分子：

- 国内取消，即使最终全额退款；
- 部分退款；
- 未付款或挂起订单（上述海外终局退回的货到付款取消单除外）；
- 只有退款申请、尚未完成；
- 没有海外暴露或送达证据的普通退款。

`REFUND_ONLY` 与 `RETURN_AND_REFUND` 不决定是否全损；决定因素是海外暴露/送达、最终全额退款和终局物流证据。

### 4.4 退款订单与全损订单不得混用

- 退款订单：存在已完成退款事实，按订单去重；部分退款也可成为退款订单。
- 严格全损订单：满足 §4.3；部分退款不是整单全损。
- 当前退款率和当前全损率是两个不同指标；预测输入只使用已送达订单全损率 `p`。

---

## 5. 当前指标开发口径

### 5.1 当前订单指标

所有指标均限定在当前经营窗口和业务范围：

| 指标 | 公式 | 说明 |
| --- | --- | --- |
| 总单量 | 已付款订单数 + 取消订单数 | 大盘按订单去重 |
| 有效单量 | 已付款订单数 − 已确认退款订单数 | 负数钳制为 0 |
| 单量有效率 | 有效单量 ÷ 总单量 | 后端按订单口径计算；总单量为 0 时为 null，页面显示 — |
| 有效销售额 | 已付款订单 GMV − 已确认退款金额 | 只扣当前已确认退款 |
| 退款数 | 已确认退款订单数 | 一单多个 case 只计一次 |
| 当前退款率 | 已确认退款订单数 ÷ 总单量 | 当前观察值，不作预测输入 |
| 其中退货退款率 | 已完结退货退款订单数 ÷ 范围总单量 | 按范围内订单去重，分母包含未退款订单 |
| 当前全损量 | 已确认严格全损订单数 | 使用 §4.3 |
| 当前全损率 | 已确认严格全损订单数 ÷ 总单量 | 当前观察值，不作预测输入 |
| 国内取消量 | 国内取消订单数 | 海外/终局全损取消不重复进入 |
| 取消率 | 国内取消订单数 ÷ 总单量 | 与严格全损分子互斥 |

页面将「严格全损单」「严格全损率」简写为「全损单」「全损率」，判定仍使用 §4.3，不改变分子或分母。

近期订单尚未成熟时，当前退款率和当前全损率可能偏低。这是“截至当前观察值”的性质，不得用未来预测补写当前事实。

### 5.2 当前净收入

当前指标不得再使用所选经营窗口自身的退款金额率预测未来退款。

订单行净收入：

```text
已结算行净收入
= 订单实际 SETTLEMENT
  × 行 GMV / 订单 GMV

未结算行费后收入
= 行 GMV × (1 - fee_rate_used)
```

聚合：

```text
current_unsettled_net
= unsettled_sales_after_fee
  - confirmed_unsettled_refund_after_fee

current_net_revenue
= settled_net
  + current_unsettled_net
```

约束：

- 已结算实际到账已经包含平台费用与已反映退款，不再乘平台费率或全损率；
- 未结算只估算平台费，并扣已经确认但尚未反映的退款；
- 不得乘当前经营窗口退款率；
- 不得乘 30/90 天历史风险样本的 `p`；
- 已确认退款只扣一次。

### 5.3 平台费率

`fee_rate_used` 解析优先级：

1. 按[财务读源](../design/finance-direct.md#经营报表切换)选择同版本的店铺快照，使用 7 天内的有效记录。新路径为 `finance_next.shop_fee_rate_estimates`（`fee-next-v1`），旧路径为 `reporting.shop_fee_rate_estimates`（`fee-v2`）。
2. 全局基线 `0.308`。

2026-12-10 用户确认移除页面临时费率及后端覆写路径；此处说明当前未结算估算，已核算贡献和 V15 结果不再额外扣一次平台费。

店铺快照每 24 小时按近 180 天未退款已结算订单计算：

```text
fee_rate
= Σ |FEE| / Σ line_gmv
```

`line_gmv = quantity × unit_price`，是客户实付，不是折扣前挂牌价。退款订单不进入费率样本，避免与预测损失重复。

### 5.4 当前成本、利润与 ROI

逐商品行：

```text
cogs_sold
= paid_quantity × current_unit_cost

strict_full_loss_cancelled_cogs
= strict_full_loss_cancelled_quantity × current_unit_cost

cogs_total
= cogs_sold + strict_full_loss_cancelled_cogs

strict_full_loss_cost
= confirmed_strict_full_loss_quantity × current_unit_cost

current_cogs_kept
= max(cogs_total - strict_full_loss_cost, 0)
```

页面成本卡的“采购成本”对应 `cogs_total`：先按每个 SPU 的当前有效采购单价计算，
再汇总本次完整入选范围，不受列表搜索、排序和分页影响。单价来源、40 CNY/件缺价估算和
历史窗口按当前价估值的规则继续遵守 §3.5；含默认成本时页面明确提示“采购成本含估算”。

`strict_full_loss_qty` 是全部已确认严格全损件数，包含已在 `paid_quantity` 中的
全损件，以及未进入付款销售集合的严格全损取消件。海外全损属于全部全损的子集。
`strict_full_loss_cost` 是 `cogs_total` 中的全损部分，页面显示“其中：全损成本”，
不能在总采购成本或净利润中再次扣除。只对未包含在 `paid_quantity` 中、且符合 §4.3
严格判定的海外取消等全损件补计货本。已付款待发货件计入货本；普通国内取消和未付款件不计入。
退款事实本身不冲减已计入的货本。

例如，同一 SPU 当前采购价为 20 CNY/件，付款销售 100 件；全部已确认严格全损
10 件，其中 7 件已包含在这 100 件中，另 3 件为未进入付款销售集合的海外取消
全损件。计成本数量为 `100 + 3 = 103` 件，也即非全损 93 件加全损 10 件。
采购成本为 `103 × 20 = 2,060 CNY`，其中全损成本为 `10 × 20 = 200 CNY`；
不能把全部全损 10 件再次加到付款销售 100 件上。若 10 件仅指付款销售集合内的全损，
另有 3 件海外取消全损，则全部全损应为 13 件、全损成本 260 CNY，总采购成本仍为 2,060 CNY。

当前利润与 ROI：

```text
current_net_profit
= current_net_revenue - cogs_total - ad_spend

current_nc_prime
= current_net_revenue - strict_full_loss_cost

current_roi
= current_nc_prime / ad_spend

current_breakeven_roi
= current_nc_prime
  / (current_nc_prime - current_cogs_kept)
```

空值规则：

- `ad_spend = 0`：`current_roi = null`；
- 保本分母 `<= 0`：`current_breakeven_roi = null`；
- 有未结算订单时，`net_profit` / ROI 必须标记“含未结算平台费估算”，不得描述为全部已结算实际值。

### 5.5 广告系统当前指标

```text
ad_system_actual_roi
= attributed_ad_gmv / ad_spend

current_max_ad_spend
= current_net_revenue
  - cogs_total
  - structured_additional_costs

ad_system_breakeven_roi
= attributed_ad_gmv / current_max_ad_spend
```

当前没有结构化录入退货运费、提现费、汇兑损失、包装耗材等结算外必要成本，因此：

- 状态返回 `estimated_known_costs`；
- 页面用 `≈` 标记已知成本下限估算；
- 最大可承受广告费 `<= 0` 或无归因 GMV 时返回 `null`。

---

## 6. 大盘预测开发口径

旧 `calculate_projection` 统计投影已下线，原公式见[历史记录](../archive/2026-12-15/business/statistical-projection.md)。`meta.projection` 的离线状态描述旧算法。判断 V15 可用性要检查对应金额和 `forecast_quality`。

| 请求 | 当前读取规则 |
| --- | --- |
| `profit_basis=model` | 全店与关注视图均使用 V15 贡献，行与汇总的 `net_profit`、`projected_net_profit` 走模型结果，`projected_net_revenue` 使用模型预计收入。 |
| `profit_basis=model_projection` | 仅 `scope=focused` 可用。只替换预计净利润，当前净利润与排序保留。汇总使用整店范围。 |
| 历史样本 | `projection_lookback_days` 接受 30 或 90。风险样本与未结算事实仍可读取，不据此重算 V15 金额。 |

具体日期与缺失处理见文首全店与关注视图口径，响应见[外部 API](../api/external-api.md)。

## 7. 数据源与字段映射

### 7.1 目录和范围

| 概念 | 来源 | 规则 |
| --- | --- | --- |
| 店铺 | `commerce.shops` | `shop_pk = id`；盈利报表固定使用越南时区，`region` 不改变日界 |
| SPU | `commerce.products_spu` | `id = spu_pk`；`spu_id` 是平台编号 |
| 商品行 | `commerce.sales_order_lines` | `order_pk`、`spu_pk`、`quantity`、`unit_price` |
| 行 GMV | `quantity × unit_price` | 原生销售币种，VN 店为 VND |

### 7.2 订单、结算、售后和物流

| 概念 | 来源 | 规则 |
| --- | --- | --- |
| 订单状态/时间 | `commerce.sales_orders.status/order_time/paid_at` | 日期归属用 `COALESCE(order_time, paid_at)` |
| 结算交易 | [财务读源](../../tts_erp_v2/analytics/finance/source.py) | 按开关选择旧交易或新版有效交易，统一关联订单 |
| 实际到账 | 对应读源的 `settlement_components.amount`，`component_code='SETTLEMENT'` | 按订单聚合后按行 GMV 比例分摊 |
| 已结算退款 | `component_code='CUSTOMER_REFUND'` | 取绝对值；与售后退款取较大值避免重复 |
| 售后 | `after_sales.cases` + `after_sales.case_lines` | 只使用完成状态；按商品行合并，确认件数不超过原行数量 |
| 完成状态 | `RETURN_OR_REFUND_REQUEST_COMPLETE` / `CANCELLATION_REQUEST_COMPLETE` | 未完成 case 不进入确认事实 |
| shipment | `fulfillment.shipments` | `order_pk` 关联订单 |
| tracking | `fulfillment.tracking_events` | `50101` 送达、`38301` 到达目的国、`80101` 终局退回证据 |

### 7.3 广告

当前 SPU ROI 历史广告金额与归因事实只读取 `plugin.ad_daily`：

| 字段 | 含义 |
| --- | --- |
| `mixed_real_cost` | 广告实际消耗，原生 USD |
| `onsite_roi2_shopping_value` | 广告归因 GMV，原生 USD |
| `onsite_roi2_shopping_sku` | 广告平台归因出单量 |
| `day` | 当前经营窗口的广告日期 |
| `product_id` | 通过店铺 `seller_id` + `spu_id` 关联 SPU |

不得读取 `plugin.ad_today` 拼接历史窗口，也不得把广告赠金混入 `mixed_real_cost`。

**当前广告投放状态（v11）**是独立的行级当前事实，不属于上述历史广告金额与归因指标。它使用
`plugin.ad_daily` 的 campaign→SPU 链接和 `plugin.ad_campaigns` 的最新计划观察，
不受 `w_start` / `w_end` 影响，也不改变历史消耗、归因 GMV、出单量或日明细。

- 每个店铺、广告账户、计划、商品的链接优先取 `available`、`excluded` 中按 `day DESC, updated_at DESC, id DESC` 排序的最新明确状态；
  不以历史补采的写入先后或最新计划列表缺席推断商品已移除。
- 最新 `product_status=excluded` 表示该商品已从对应计划移除，不计入在投；重新变为
  `available` 后恢复按计划状态判定。`unavailable` 不代表从计划移除或重新加入。遇到该值、缺失或未知状态时回看该链接最近明确状态。没有明确状态且最新行为小时数据时按尚未同步处理。只有旧历史日报时兼容原计划判定。
- 单个计划的原始状态只能由 `campaign_status_view` 解释，SPU 聚合只能由
  `spu_ad_delivery_view` 组合；SQL、API adapter 和前端不得复制原始状态映射。
- 商品从某个计划移除不改变计划本身状态，也不影响其他计划或其他商品。未采集到计划
  状态仍按未观察处理，不得根据商品状态补造计划观察。

### 7.4 成本、费率和汇率

| 概念 | 来源 | 规则 |
| --- | --- | --- |
| 当前人工成本 | `procurement.manual_product_costs.unit_cost` | `valid_to IS NULL` |
| 默认成本 | 后端常量 | `40 CNY/件` |
| 店铺费率 | 与财务读源配套的 `shop_fee_rate_estimates` | 表名、版本与基线见 §5.3 |
| 费率基线 | 后端常量 | `0.308` |
| 汇率 | `fx.exchange_rate_snapshots` + `fx.exchange_rates` | 本次快照统一使用最新精确汇率 |


---

## 8. 请求与响应

[技术契约](../design/spu-profitability-technical-design.md)列出可组合参数、响应字段与异常。前端传入 `profit_basis` 后按 §6 区分当前和预计净利润。未显式指定模式的 API 调用与标准页面请求不可直接比较。

## 9. 精度、空值与状态

### 9.1 wire 精度

- CNY 金额：4 位小数字符串；
- 一般 ROI / 比率：2 位小数字符串；
- 费率、预测 `p`、大盘率：4 位小数字符串；
- 实际订单/件数：整数；
- 预计订单/件数：Decimal 字符串，不提前取整；
- `null` 表示数学无解、样本缺失或分母为 0，不等同于 0。

### 9.2 预测状态

用 `forecast_quality` 检查估值覆盖和缺失。部分缺失只汇总有依据的订单。全部订单无法估值时标为不可用，确定为零时显示零。没有订单但有广告消耗时可以出现负利润。旧 `meta.projection.status` 只描述旧统计投影。

## 10. 验收场景

- 以同店、同日期和同批次对比全店与驾驶舱。另按完整关注名单核对关注视图。分清当前净利润和预计净利润。
- 切换关注集合、搜索、翻页和排序，检查全店预测保持不变，关注汇总仅随完整名单变化。用跨商品订单核对分摊、去重及未归属广告费。
- 覆盖越南零点、盘中批次缺失、昨日正式批次未就绪、部分订单缺失、仅有广告消耗和实际结清后的重估。
- 用未付款取消、终局退回、部分退款、全额退款与多次账单修订验证货本和净额只计一次。

## 11. 严格全损当前口径

当前经营窗口与历史风险样本共用 §4.3 的订单级判定：已付款订单出现 80101 终局物流事件，或海外暴露、送达后最终退款金额达到整单 GMV；无 `paid_at` 的货到付款取消单只有同时出现 38301 和 80101 才计全损。部分退款、无终局海外物流证据的未付款取消、仅有 38301 的海外取消均不计全损。

接口只返回 `strict_full_loss_order_count`、`strict_full_loss_qty`、`strict_full_loss_rate`、`strict_full_loss_qty_rate`、`strict_full_loss_cost` 和 `strict_full_loss_cancelled_cogs` 等严格口径字段。大盘订单数按整单去重，SPU 件数按严格全损订单行归属。

## 12. 开发复核

金额与状态由后端计算。新增口径应同时核对 [HTTP 契约](../api/external-api.md)、[页面查询参数](../../frontend/src/pages/spu-profitability/query.ts)、样本及回归测试，保留无数据、缺证据和真实零值的区别。

## 13. 代码与文档锚点

| 类型 | 位置 |
| --- | --- |
| 业务口径权威 | 飞书《SPU-ROI 计算口径》 |
| 本开发契约 | `docs/business/spu-profitability.md` |
| deep module 接口 | `docs/design/spu-profitability-technical-design.md` |
| HTTP 契约 | `docs/api/external-api.md`、`docs/api/_generated/endpoints.md` |
| 领域入口 | `tts_erp_v2/analytics/spu_profitability/__init__.py` |
| 领域类型 | `tts_erp_v2/analytics/spu_profitability/_types.py` |
| PostgreSQL facts | `tts_erp_v2/analytics/spu_profitability/_window_query.py` |
| 纯公式 seam | `tts_erp_v2/analytics/spu_profitability/_formula_v10.py` |
| 一致性快照 | `tts_erp_v2/analytics/spu_profitability/_snapshot.py` |
| HTTP adapter | `tts_erp_v2/analytics/spu_roi.py` |
| 页面展示 | `frontend/src/pages/spu-profitability/`（React；金融计算仍由后端拥有） |
| 历史资料 | `docs/archive/`（非现行计算依据） |
