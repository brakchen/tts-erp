# 前端设计取舍

[页面清单](current-pages.md) · [应用骨架](../../frontend/src/app/AppShell.tsx) · [静态检查](../../frontend/scripts/check-boundaries.mjs) · [布局巡检](../../.github/workflows/visual.yml)

## 组件与布局

优先组合[免费开源 HeroUI](https://github.com/heroui-inc/heroui) 的公开组件和默认样式。旧布局需要大幅覆盖库样式时，先调整布局，保留业务操作、确认与键盘交互。导航、页头和全局页脚归应用骨架，页面提供内容和操作。两个页面的交互和业务语义一致时再抽取共享组件。

## 表格与反馈

- [虚拟表格](../../frontend/src/shared/table/VirtualizedTable.tsx)已有滚动与边界，避免再套装饰卡片。按实际最长 ID、时间、金额和操作设置列宽。窄屏留出横滚空间，空态在可见区域内居中。SPU 表格另有固定列和范围选择。
- 一次操作只显示一条提示。分阶段任务原位更新[加载提示](../../frontend/src/shared/read-toast.tsx)，持续状态解除时关闭。写入结果未知时保留输入，先核对服务端状态，避免重复提交。
- 筛选草稿与已应用条件分开。快捷日期只替换已应用的日期，重复点击也要重读，其他未提交条件留在草稿。参见[查询用例](../../frontend/src/pages/spu-profitability/index.test.tsx)。

## 数据与验收

业务金额、合计、判定、查询范围和权限归服务端。前端仅格式化或比较展示值，区分缺失、零和负分母。采集、覆盖与时间文案须核对处理器和本次响应。失败、预览或旧查询都不足以判空，正文和提示也不能给出相反结论。

[组件测试](../../frontend/src/shared/table/VirtualizedTable.test.tsx)和[离线巡检](../../scripts/visual/check.py)之外，人工复核慢请求切换、键盘与触屏、窄屏末列、超宽屏密度。正文不随提示跳动，触控目标至少 44 × 44 CSS px。关键信息能聚焦或点击查看，图表提供同源文字或语义表格。

SPU 提示层的[按需兼容代码](../../frontend/src/pages/spu-profitability/native-hint.ts)使用 [interestfor 1.0.14](https://github.com/mfreed7/interestfor)、[popover-polyfill 0.7.3](https://github.com/oddbird/popover-polyfill) 和 [css-anchor-positioning 0.11.0](https://github.com/oddbird/css-anchor-positioning)，均为 BSD-3-Clause。
