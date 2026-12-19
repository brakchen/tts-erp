# 经营驾驶舱趋势图与每日 ROI

[经营概览](bi-cockpit.md)并行读取两条曲线的数据。切换店铺和经营日期后，用相同参数核对两份响应。刷新 ROI 可单独重读该序列。

## 曲线与缺失值

- [利润趋势](../../frontend/src/pages/bi-cockpit/CockpitTrend.tsx)读取 `GET /v2/bi/business`。金额使用人民币，订单数使用独立纵轴。预测净利按订单创建日归集，部分覆盖时显示提示，全部无法估值时断线。检查 `forecast_quality` 和 `sources` 后再比较金额。
- [四个 ROI](../../frontend/src/pages/bi-cockpit/roi-option.ts)读取 `GET /v2/bi/roi-daily`。四条线共用一个无量纲纵轴，广告系统保本 ROI 带估算标记。无解的比率保留 null。

## 按日计算

| ROI | 公式 | 无解条件（返回 `null`） |
| --- | --- | --- |
| 实际 ROI `roi_real` | (净收入 − 严格全损成本) ÷ 广告消耗 | Σ广告消耗 = 0 |
| 实际保本 ROI `roi_breakeven` | (净收入 − 严格全损成本) ÷ ((净收入 − 严格全损成本) − 保留货本) | Σ广告消耗 = 0 或 分母 ≤ 0 |
| 广告系统实际 ROI `ad_system_actual_roi` | 广告归因 GMV ÷ 广告消耗 | Σ广告消耗 = 0 |
| 广告系统保本 ROI `ad_system_breakeven_roi` | 广告归因 GMV ÷ (净收入 − 全部货本) | 分母 ≤ 0 或 Σ归因 GMV ≤ 0 |

聚合规则与窗口 `totals` 同构（[日级计算](../../tts_erp_v2/analytics/spu_profitability/_daily.py)）：**先按天汇总分子与分母，再相除**；不得对各 SPU 的 ROI 求平均。

[盈利公式](../business/spu-profitability.md)给出成本与收入定义。单日核对时使用同一店铺、同一越南日期、同一份成本及广告事实。多日窗口须重新汇总分子与分母。预聚合和实时读取的差别见[驾驶舱设计](bi-cockpit.md#历史汇总和实时回退)。

## 图表操作和验证

[共享缩放配置](../../frontend/src/pages/bi-cockpit/chart-zoom.ts)为横轴日期和左侧纵轴提供滚轮与滑块。金额或 ROI 纵轴缩放保留全部数据点，订单数右轴独立。缩放和隐藏图例只改变显示范围，页面筛选条件不变。

验收覆盖单日、多日、全历史、纯广告日、零分母、部分覆盖、窄屏滚动与分区刷新。[早期方案与实测](../archive/2026-12-15/design/bi-cockpit-zoom-and-roi-trend.md)记录了原聚合接口和旧布局。
