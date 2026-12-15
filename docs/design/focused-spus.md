# 重点关注 SPU

`/v2/pages/focused-spus` 和 `/v2/pages/spu-roi` 是两个授权入口，复用 [React 盈利页面](../../frontend/src/pages/spu-profitability/)。关注页按单店管理集合。普通 ROI 页的临时筛选不会改动关注关系。

## 读写关注集合

1. 选定店铺后，[Selection.tsx](../../frontend/src/pages/spu-profitability/Selection.tsx) 分页请求 `GET /v2/reporting/focused-spus/{shop_pk}`。店铺使用内部主键，商品 ID 保持字符串。
2. 搜索、粘贴或逐项选择时，普通添加保留其他已关注商品。只有明确移除才取消关注。readonly 可读，写入需要 readwrite 及相应页面权限。
3. 对同一路径发 PATCH，提交 `addSpuIds` 与 `removeSpuIds` 差量。切店后丢弃旧请求结果。保存结果不明时先重新读取，核实后再操作。
4. 空关注清单显示空明细。清空日期恢复全部历史，含越南今天。近 7 天、近 30 天及本月均含今天。没有活动的关注商品仍可保留。

## 盈利范围

[请求参数](../../frontend/src/pages/spu-profitability/query.ts)对关注页使用 `profit_basis=model_projection`，标准页使用 `model`。关注清单、搜索与分页只缩小明细范围。关注页经营概览和利润卡取同一 `totals.projected_net_profit`，与相同店铺和日期的标准页 V15 预测对齐。当前净利润和排序继续按原口径。30/90 天样本不改变预计净利润。

验证时分别覆盖空集合、只读用户、切店、保存失败后重读、跨越南零点，以及同店同窗口的两页汇总。金额与估值缺失规则见[盈利契约](../business/spu-profitability.md)，旧 Jinja 与 PageProfile 设计见[历史记录](../archive/2026-12-15/design/focused-spus.md)。
