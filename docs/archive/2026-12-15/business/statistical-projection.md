# SPU 旧统计投影（2026-12-13 下线）

原盈利契约第 6 节。现行 V15 预测见[盈利契约](../../../business/spu-profitability.md)。

### 6.1 展示与范围

- 预测仅返回和展示在大盘 `totals`；`items[]` 没有产品意义上的预测内容。
- 预测样本窗口忽略 `w_start` / `w_end`；预测对象、当前基线和预计最终指标跟随 `w_start` / `w_end`。
- 预测跟随 `shop_pk` 和已应用的精确/重点关注 SPU 范围。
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
