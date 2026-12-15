# SPU 盈利计算开发契约

> **业务口径权威来源**：飞书《SPU-ROI 计算口径》
> <https://kcn8bg11alpa.feishu.cn/wiki/SNeXwerJHiiNURkCmZwceF7XnSd>
> 本文最近一次对齐飞书文档 revision `246`（2026-10-05）。
>
> **本文职责**：把飞书定义的概念、口径和高层公式展开成可直接指导开发、测试和审查的详细契约，包括时间边界、状态判定、数据库字段、去重、币种、精度、空值、接口范围与兼容要求。本文不重新拥有或改写业务概念；与飞书冲突时以飞书为准，并应先修正文档差异，再改代码。
>
> **目标状态**：当前指标与预测指标分离。本文描述已确认的目标口径；现有实现尚未完全符合的地方集中列在 §11，不能把旧代码行为反向解释为业务口径。

## 标准页的 V15 预测净利润

2026-12-13 起，SPU ROI 标准页的预计最终收支采用与[经营驾驶舱](profit-forecast-audit.md#经营概览的预测净利)相同的订单贡献。以下约定适用于 `profit_basis=model`。当前收支、ROI、历史风险样本及原接口默认值沿用原口径。

- 单店和全部店铺默认看越南当天。选择「今天」时，起止日均取当前越南日期，广告消耗使用当日已入库的累计值。选择「全部历史」时，不指定日期边界，包含越南当天，销售、广告、成本和利润共用这个范围。手动指定日期时按所选边界查询。订单按越南创建日归属，缺创建时间时使用付款时间。
- 利润卡沿用「重点关注 SPU」的双栏布局。左栏依次显示净利润、净收入，右栏依次显示预计净利润、预计净收入。点击卡片右上角的「？」可核对两栏扣除的货本和广告费。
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

范围订单按主键去重。已完结退款按售后行归属回原订单日，其中退货退款仅含 RETURN_AND_REFUND。退款、退货退款、严格全损和国内取消均除以范围总单量。严格全损仍按完整订单证据独立判断，与退款可能重叠。

无版本的 model_projection 仅用于旧客户端，保留整店汇总，要求整店授权。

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

- 当前事实/预测对象与预测样本是两套时间模型；页面经营日期不得被复用为预测样本窗口。
- 当前指标和预测最终指标都跟随店铺、已应用的 SPU 范围和页面经营日期；独立 30/90 天成熟样本只提供预测风险率。
- 预测只属于大盘 `totals`；单个 SPU 行没有产品意义上的预测内容。
- 订单级数量在大盘范围内按 `order_pk` 全局去重，不能把 SPU 行订单数相加。
- 金额和件数按入选商品行聚合；同一订单含多个入选 SPU 时，订单只计一次，商品行金额各计一次。
- 当前指标只使用截至计算时点已经确认的退款和全损事实；未来损失只进入预测指标。
- 已结算实际到账不得再次扣平台费或预测损失；已经确认的退款不得重复扣除。
- 采购成本和汇率使用计算当天的实时口径，不回溯到经营窗口或预测样本窗口。
- 所有计算在同一个只读 `REPEATABLE READ` 快照中完成，并共享 `calculated_at`、汇率和成本依据。
- 前端只渲染服务端结果与说明，不复制业务阈值、状态判定或公式。

### 1.3 统一术语

本文统一使用以下术语：

- **当前指标**：所选经营日期内，截至计算时点已经确认的业务事实，加上明确标识的未结算平台费估算。近期退款和全损尚未成熟时，它不是最终结果。
- **预测样本**：避开最近 7 个完整自然日后，向前 30 天或 90 天内有送达/签收证据的已付款订单（含已结算和已送达未结算）。
- **预测对象**：所选经营日期内，截至最新完整数据日仍未结算、未送达且尚未确认终局全损的订单。
- **订单全损率 `p`**：预测样本内全损订单数除以已送达样本订单数；全损=已送达全损（终局物流全损或海外/送达后全额退款）+完结退货退款（RETURN_AND_REFUND）。跨境没有海外仓，退货退款无法重新入库销售，视同整单全损。
- **严格全损**：已付款订单的终局物流全损或海外/送达后全额退款；另计已到海外且终局退回的货到付款取消单所损失的货本。国内取消和部分退款不是整单全损。

“成熟”只描述预测样本已经跨过观察等待期，不应把近期开单的当前指标称为“已经成熟”。

---

## 2. 查询范围与聚合范围

### 2.1 店铺和 SPU 范围

SPU ROI 支持 `scope=all` 查询全部有权访问的店铺，不能同时传 `shop_pk`。此模式使用统一越南经营日和预测样本，在同一个只读快照中计算、汇总、排序和分页；精确 SPU 与重点关注仍须单店。

`shop_pk` 是单店查询的内部主键。SPU 范围由以下选择之一确定：

1. 默认活动范围 `ActivitySelection`；
2. 精确 `spu_ids` 范围；
3. 重点关注 `FocusedSelection`。

V2 的单店全店或多店大盘不随临时选择、搜索、状态、投广、排序或分页改变。关注大盘只由当前完整关注名单限定。

预测虽然不展示单 SPU 行，但用户选择部分 SPU 后，预测大盘只聚合这些 SPU 对应的订单和商品行。空 SPU 集合返回空结果，不得回退整店。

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

### 3.3 预测样本窗口

设：

- `A`：越南时区的最新完整数据日，当前定义为计算日 `T` 的前一日，即 `A = T - 1`；
- `G`：成熟等待期，固定为 `7` 个完整自然日；
- `D`：预测回看天数，只允许 `30` 或 `90`，默认 `30`。

首尾均包含：

```text
sample_end   = A - G
sample_start = sample_end - (D - 1)
```

因此：

```text
D = 30: [A - 36, A - 7]
D = 90: [A - 96, A - 7]
```

若用今天 `T` 表示且 `A = T - 1`：

```text
30 天: [T - 37, T - 8]
90 天: [T - 97, T - 8]
```

约束：

- 页面只能切换 30 天和 90 天，不提供自定义预测样本日期；
- 不自动从 30 天回退到 90 天；
- 切换只改变预测样本和预测结果，不改变当前指标；
- 样本订单仍按 `COALESCE(order_time, paid_at)` 归属；
- 样本结果按 `calculated_at` 时已经确认的最终状态判断。

### 3.4 预测对象时点

预测对象使用与当前事实相同的 `w_start` / `w_end` 经营窗口，但预测风险率仍来自 §3.3 的独立成熟样本：

```text
订单归属日在所选经营窗口内
AND 订单归属日 <= A
AND 已付款
AND 未结算
AND 未送达
AND 尚未确认终局全损
AND 命中当前店铺/SPU 业务范围
```

未选择经营日期时，目标范围为截至 `A` 的全部历史风险订单；今天 `T` 的未完整数据不进入目标池。

### 3.5 实时估值时点

采购成本和汇率均使用计算当天的最新有效值：

- 采购成本：优先取 `procurement.manual_product_costs.valid_to IS NULL` 的人工值，其次取店铺和 SPU 已核实匹配的 `miaoshou.purchase_prices` 最新 CNY 采购成交价；两者均缺失时回退 `40 CNY/件`；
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

已完结集合只保留为旧 wire 字段（`projection_completed_*` / `completed_full_loss_rate`）的兼容口径，不再驱动预测。预测样本（§6.2）只取其中有送达证据的已付款子集：分母包含已结算和已送达未结算订单，不再包含已结算但未送达、国内取消但未送达的订单。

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
- 不得乘 30/90 天预测样本的 `p`；
- 已确认退款只扣一次。

### 5.3 平台费率

`fee_rate_used` 解析优先级：

1. 7 天内的 `reporting.shop_fee_rate_estimates` `fee-v2` 店铺快照；
2. 全局基线 `0.308`。

2026-12-10 用户确认移除页面临时费率及后端覆写路径；当前与预测均使用同一店铺费率解析器。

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

> **2026-12-13 统计投影下线（逻辑保留待恢复）：** 经用户确认，本节定义的统计投影（`calculate_projection`：基于 30/90 天成熟样本全损率 `p` 的未来损益预测）已从主流程解耦。实现整体注释保留在 `tts_erp_v2/analytics/spu_profitability/_window_query.py`，恢复时解注释并把行级/totals 的 `projection_*` / `projected_*` 键还原为活值即可。当前行为：
>
> - 接口仍返回全部 `projection_*` / `projected_*` 字段键，但值均为 `null`；例外：`profit_basis=model` 时 totals 与行级 `projected_net_profit` 仍输出模型预测值（§标准页的 V15 预测净利润）。
> - `items[]` 与 `totals` 的 basis 计数键（如 `projection_completed_basis_order_count`、`projection_delivered_basis_order_count`）与未结算/风险敞口当前事实键仍输出活值（空范围为 0）。
> - `meta.projection` 固定返回 `{"status": "offline", "note": "统计投影已下线，逻辑保留待恢复"}`。
> - `projection_lookback_days` 仍接受 `30|90` 并执行 422 校验，但对统计投影不再产生作用；前端已隐藏预测状态、预计金额与历史预测依据展示。
>
> 以下小节内容为下线前的原口径，供恢复时对照。

### 6.1 展示与范围

- 预测仅返回和展示在大盘 `totals`；`items[]` 没有产品意义上的预测内容。
- 预测样本窗口忽略 `w_start` / `w_end`；预测对象、当前基线和预计最终指标跟随 `w_start` / `w_end`。
- 预测跟随 `shop_pk` 和完整经营范围。
- `q`、分页和排序不得改变预测大盘。
- 页面默认 30 天，可切换 90 天；不提供自定义预测日期。

建议新增独立参数：

```text
projection_lookback_days = 30 | 90
默认 30
```

该参数不得复用 `w_start` / `w_end`。

### 6.2 预测样本与比例

样本必须同时满足：

- 订单归属日在 §3.3 样本窗口内；
- 已付款（含已付款后取消）；
- 截至 `calculated_at` 具备 §4.2 列出的任一送达/签收证据；
- 命中当前店铺和 SPU 业务范围。

分子是与分母同一送达样本中的全损订单：严格全损（§4.3），或完结退货退款（RETURN_AND_REFUND，跨境无海外仓，无法重新入库销售，视同全损）。

```text
delivered_full_loss_rate p
= delivered_full_loss_order_count
  / delivered_order_count
```

状态：

- `delivered_order_count = 0`：`insufficient_sample`，`p` 和预测结果为 `null`；
- `1 <= delivered_order_count < 10`：允许计算，但增加 `projection_low_sample` warning；
- `delivered_order_count >= 10`：正常计算；
- 不得把无样本解释成 `0%`；
- 30 天样本不足时不得自动使用 90 天，必须由用户切换。

### 6.3 预测对象

```text
risk_order
= paid
  AND unsettled
  AND not delivered
  AND not confirmed_terminal_full_loss
  AND order_day <= A
```

已送达未结算订单只存在结算滞后，不再暴露于未来拒收/配送失败风险；其预计到账按费后收入减已确认退款计算，不乘 `p`。

### 6.4 预计未来全损

预测对象已经排除确认终局全损，因此：

```text
projected_future_full_loss_order_count
= risk_order_count × p

projected_future_full_loss_qty
= risk_qty × p

projected_future_full_loss_cost
= Σ(risk_qty × p × current_unit_cost)
```

大盘成本必须逐 SPU 计算后聚合，不得用一个混合平均成本替代各 SPU 当前成本。

```text
projected_terminal_full_loss_cost
= strict_full_loss_cost
  + projected_future_full_loss_cost
```

预测件数为期望值，可带小数；wire 层不得为展示提前取整。

### 6.5 预计净收入与净利润

```text
delivered_unsettled_expected_net
= delivered_unsettled_sales_after_fee
  - delivered_confirmed_unreflected_refund_after_fee

risk_expected_net
= risk_sales_after_fee × (1 - p)

projected_net_revenue
= settled_actual_net
  + delivered_unsettled_expected_net
  + risk_expected_net
  - remaining_confirmed_unreflected_refund_after_fee

projected_net_profit
= projected_net_revenue
  - cogs_total
  - ad_spend

= current_net_profit
  + (projected_unsettled_net - current_unsettled_net)
```

页面“预计净利润”展示上述**最终值**，不是仅展示未来损益调整；不得再把该值与当前净利润相加。

约束：

- 已确认退款只扣一次；
- 付款订单货本已经进入 `cogs_total`，预测未来全损不得再次加入 COGS；
- 未来全损先通过预计收入减少影响利润；
- 海外取消等当前已经发生但未包含在 paid quantity 的严格全损货本，继续进入 `strict_full_loss_cancelled_cogs`。

### 6.6 预计 ROI 与预计保本 ROI

```text
projected_nc_prime
= projected_net_revenue
  - projected_terminal_full_loss_cost

projected_cogs_kept
= max(cogs_total - projected_terminal_full_loss_cost, 0)

projected_roi
= projected_nc_prime / ad_spend

projected_breakeven_roi
= projected_nc_prime
  / (projected_nc_prime - projected_cogs_kept)
```

- `ad_spend = 0`：预计 ROI 为 `null`；
- 保本分母 `<= 0`：预计保本 ROI 为 `null`；
- 样本不足：所有依赖 `p` 的预计结果为 `null`。

### 6.7 预计广告系统 ROI

当前没有订单级广告归因映射，因此预测不得把 `p` 乘到全部广告归因 GMV：

```text
projected_ad_gmv
= current_attributed_ad_gmv

projected_ad_system_roi
= projected_ad_gmv / ad_spend

projected_max_ad_spend
= projected_net_revenue
  - cogs_total
  - structured_additional_costs

projected_ad_system_breakeven_roi
= projected_ad_gmv / projected_max_ad_spend
```

结算外必要成本未结构化时继续返回 `estimated_known_costs`。

---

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
| 结算交易 | `finance.settlement_transactions` | 通过 `order_pk` 关联 |
| 实际到账 | `finance.settlement_components.amount`，`component_code='SETTLEMENT'` | 按订单聚合后按行 GMV 比例分摊 |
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
| 店铺费率 | `reporting.shop_fee_rate_estimates` | 最新 `fee-v2`，超过 7 天回退 |
| 费率基线 | 后端常量 | `0.308` |
| 汇率 | `fx.exchange_rate_snapshots` + `fx.exchange_rates` | 本次快照统一使用最新精确汇率 |


---

## 8. 目标领域接口与 HTTP 契约

### 8.1 领域边界

当前指标范围和预测政策必须在领域层分开表达，禁止继续用一个日期范围同时控制两者。目标形状：

```python
ProfitScope(
    shop_pk=...,
    start_date=...,
    end_date=...,
    selection=...,
)

ProjectionPolicy(
    lookback_days=30,       # Literal[30, 90]
    maturity_lag_days=7,
)
```

`read_overview()` 在一个快照中读取当前大盘与预测大盘，但两者各自解析时间范围。

### 8.2 HTTP 参数

| 参数 | 作用范围 | 约束 |
| --- | --- | --- |
| `shop_pk` | 当前 + 预测 | 预测页面必填 |
| `spu_ids` / `scope=focused` | 当前 + 预测 | 精确业务范围 |
| `q` | 行展示 | 不改变 totals |
| `w_start` / `w_end` | 当前指标、证据、预测对象与预计最终指标 | 越南自然日，结束日包含；不改变预测样本窗口 |
| `projection_lookback_days` | 预测样本与未来损益调整 | `30` 或 `90`，默认 `30` |

`fee_rate` / `include_all` 已移除，旧请求参数不再影响计算。默认活动范围排除无活动行，精确 SPU 与关注范围保留无活动行。

### 8.3 响应边界

- `items[]`：当前指标与当前证据，不新增产品可见的 SPU 预测含义；
- `items[].ad_delivery`：v11 行级当前广告投放状态，包含：
  - `code` / `label`：`active`（投放中）、`inactive`（未投放）、`unobserved`（尚未同步）、
    `none`（无投放记录）；
  - `activeCampaignCount` / `linkedCampaignCount` / `observedCampaignCount`；
  - `detail` / `observedAt` / `isStale`；
- `totals`：当前大盘 + 大盘预测；
- `meta.projection` 至少返回：
  - `as_of`；
  - `lookback_days`；
  - `maturity_lag_days`；
  - `sample_start` / `sample_end`；
  - `basis_order_count`（已送达样本订单数）；
  - `basis_full_loss_order_count`（送达样本中全损订单数：已送达全损+完结退货退款）；
  - `delivered_full_loss_rate`；
  - `completed_full_loss_rate`（旧已完结口径兼容字段，不参与预测）；
  - `scope` 说明；
  - 状态和 warning；
- `meta.fx` 返回汇率值、snapshot id 与 `as_of`；
- `meta.fee` 返回实际费率来源、逐店费率和降级原因；
- `meta.presentation` 返回页面说明和告警文案。

`items[]` 可以返回行级预测诊断；产品预测仅在 `totals` 展示。全损字段按 §4.3 的严格口径输出。

`ad_delivery` 按 SPU 关联计划聚合：任一未被移除的关联计划为 `active`，整体即为
`active`；没有关联计划为 `none`；有关联计划但全部没有状态观察为 `unobserved`；
其余情况为 `inactive`，并可通过 `detail` 展示已暂停、已删除、已移除等分类计数。
`observedAt` 取最新计划观察时间，`isStale` 沿用统一状态解释器的过期判定。
前端仅在 `code=active` 时展示“投广中”标签，其余状态不展示该标签。

---

## 9. 精度、空值与状态

### 9.1 wire 精度

- CNY 金额：4 位小数字符串；
- 一般 ROI / 比率：2 位小数字符串；
- 费率、预测 `p`、大盘率：4 位小数字符串；
- 实际订单/件数：整数；
- 预计订单/件数：Decimal 字符串，不提前取整；
- `null` 表示数学无解、样本缺失或分母为 0，不等同于 0。

### 9.2 预测状态

| 状态 | 条件 | 结果 |
| --- | --- | --- |
| `available` | 有预测对象且样本分母 > 0 | 返回预测结果 |
| `no_unsettled_orders` | 当前范围没有待完结风险订单 | 未来新增全损为 0；预计结果与当前结果一致 |
| `insufficient_sample` | 有预测对象但样本分母为 0 | 依赖 `p` 的字段为 null |

warning：

- `projection_low_sample`：样本 1–9 单；
- `projection_insufficient_sample`：样本 0 单；
- `default_unit_cost_used`：存在默认 40 CNY 成本；
- `fee_rate_baseline_used`：费率回退 0.308；
- `estimated_known_costs`：广告保本线缺结算外成本。

---

## 10. 测试与验收矩阵

实现变更必须覆盖以下场景：

1. 改变 `w_start/w_end`：当前指标、预测对象和预计最终结果改变，预测样本范围与样本率不变；
2. 改变店铺或已应用 SPU 集合：当前指标和预测大盘同时改变；
3. 仅改变 `q`、分页或排序：大盘当前值和预测值都不变；
4. 默认 30 天，切换 90 天后只改变预测；非法值和自定义日期返回 422；
5. 30 天样本为空不自动读取 90 天，状态为 `insufficient_sample`；
6. 样本 1–9 单仍计算，但返回 `projection_low_sample`；
7. 国内取消无送达证据时不进入已送达样本分母，也不进入严格全损分子；取消但已有送达证据的订单进入送达样本分母；
8. 部分仅退款（REFUND_ONLY）进入退款指标、不进入整单全损分子；完结退货退款（RETURN_AND_REFUND）订单进入预测全损分子，但不进入严格全损；
9. 已到海外/已送达后的最终全额退款进入严格全损分子；
10. 已送达未结算订单不进入预测风险池；
11. 当前未结算净收入不乘页面经营窗口退款率，也不乘预测 `p`；
12. 已确认退款只扣一次，已结算到账不再折减；
13. 预测新增全损不重复加入 `cogs_total`；
14. 多 SPU 同订单的大盘订单数全局去重；
15. 当前有效成本或最新汇率改变时，历史经营窗口金额按新估值变化；
16. 广告消耗为 0、保本分母 <= 0、样本为空时分别返回 null；
17. items 不展示单 SPU 预测，totals 返回大盘预测；
18. 同一响应所有 basis 共享同一个 `calculated_at`；
19. 同一计划观察快照下，改变 `w_start/w_end` 不改变 `ad_delivery`，历史广告金额仍按窗口计算；
20. `ad_delivery` 正确区分 active、inactive、unobserved、none，并在任一未移除关联计划在投时聚合为 active；
21. 最新商品状态为 excluded 时不计入在投，重新 available 后恢复；缺失或未知商品状态优先回看最近明确状态，小时数据无依据时不确认在投，历史消耗不回溯删除；
22. 仅 `ad_delivery.code=active` 展示“投广中”标签，聚合计数、详情、观察时间和过期标记与服务端统一解释一致。

数据库测试只能通过 `bash scripts/test_isolated.sh ...` 运行；禁止直接调用 pytest 或生产形状数据库。

---

## 11. 严格全损当前口径

当前经营窗口与成熟预测样本共用 §4.3 的订单级判定：已付款订单出现 80101 终局物流事件，或海外暴露、送达后最终退款金额达到整单 GMV；无 `paid_at` 的货到付款取消单只有同时出现 38301 和 80101 才计全损。部分退款、无终局海外物流证据的未付款取消、仅有 38301 的海外取消均不计全损。

接口只返回 `strict_full_loss_order_count`、`strict_full_loss_qty`、`strict_full_loss_rate`、`strict_full_loss_qty_rate`、`strict_full_loss_cost` 和 `strict_full_loss_cancelled_cogs` 等严格口径字段。订单钻取标记为 `strict_full_loss`。大盘订单数按整单去重，SPU 件数按严格全损订单行归属。

预测样本独立于经营日期范围，风险池与当前值跟随经营日期、店铺和 SPU 筛选；预测样本 1–9 单返回 `projection_low_sample`，0 单返回 `projection_insufficient_sample`。

---

## 12. 开发复核清单

提交实现前逐项确认：

- [ ] 飞书业务口径版本已读取并记录；
- [x] 当前窗口和预测窗口使用不同参数；
- [x] 预测在 totals 展示，items 的行级诊断不参与大盘决策；
- [x] 30/90 天公式、7 天成熟等待期和本地时区边界有测试；
- [x] 当前净收入未使用当前窗口退款率预测未来；
- [x] 严格全损与普通退款分开；
- [x] 国内取消、部分退款、已送达未结算分类正确；
- [x] 80101 终局证据对已付款订单生效；无 `paid_at` 的海外货到付款取消单须同时有 38301 与 80101；
- [x] v11 当前广告投放状态由统一解释器聚合，excluded 链接不计入在投，前端仅对 active 打标；
- [ ] 订单级事实全局去重，金额按商品行聚合；
- [ ] 成本和汇率使用计算当天快照，并暴露依据；
- [ ] 已确认退款、平台费、货本和预测损失均未重复扣除；
- [ ] 预计件数保留 Decimal，不为显示提前取整；
- [ ] 无样本、零广告、无效保本分母返回 null 而不是 0；
- [ ] 前端没有复制后端阈值、状态或公式；
- [ ] 相关 API 文档、测试和 UI 说明与本文一致。

---

## 13. 代码与文档锚点

| 类型 | 位置 |
| --- | --- |
| 业务口径权威 | 飞书《SPU-ROI 计算口径》 |
| 本开发契约 | `docs/business/spu-profitability.md` |
| deep module 接口 | `docs/design/spu-profitability-technical-design.md` |
| HTTP 契约 | `docs/api/external-api.md`、`docs/api/_generated/endpoints.md` |
| 领域入口 | `tts_erp_v2/analytics/spu_profitability/__init__.py` |
| 领域类型 | `tts_erp_v2/analytics/spu_profitability/_types.py` |
| PostgreSQL facts | `tts_erp_v2/analytics/spu_profitability/_implementation.py` |
| 纯公式 seam | `tts_erp_v2/analytics/spu_profitability/_formula_v10.py` |
| 一致性快照 | `tts_erp_v2/analytics/spu_profitability/_snapshot.py` |
| HTTP adapter | `tts_erp_v2/analytics/spu_roi.py` |
| 页面展示 | `frontend/src/pages/spu-profitability/`（React；金融计算仍由后端拥有） |
| 历史资料 | `docs/archive/`（非现行计算依据） |
