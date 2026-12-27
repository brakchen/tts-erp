# 每日视频控制系统：分支验收记录（2026-11-29）

交付分支为 `feature/daily-video-control`。应用代码验证到 `ce2dde1b`，已合入主线
`4f7a836bf5be2b2339f99d7c2fe170a477cf9317`；本记录仅补充文档。
本次交付未合入 master、未部署生产、未操作真实手机、未发送真实 webhook，
也未替换已安装的 `.minimax` prompt、skill、memory 或定时任务。

## 已验证范围

所有执行均经仓库隔离测试入口，数据库使用临时克隆，结束后销毁。
验证目录为 `home-server:/home/schan/.codex-tests/daily-video-control-20261129`。

- 每日核心与原手工发布相关检查首轮 123 项通过；覆盖资源互斥、租约、持久等待、恢复及 API 合同。
- 完整后端运行收集 3,694 项，完成后报告 19 项失败。修正本次缺陷和过时的测试合同后，只复测最小相关集合，没有反复执行全量。
- 最后合同集合 14 项通过，包含实际 SDK/API/PostgreSQL 两种合法核验顺序、生成的 schema、页面支持及就绪检查。另 8 项入口/SPU 页面合同/物流回填检查通过。
- 原手工成本页面组件 18 项通过；通过真实表格键盘导航验证弹窗关闭后的焦点返回，未保留试探性的产品组件改动。
- 每日页面人工接手、交还控制、只读访问和结果未知后的只查询交互通过。390/768/1440px 详情布局与键盘操作通过。
- 最终共享页头和每日布局浏览器集合 7 项通过；375/1440px 实际文字边界无重叠，并人工查看最终截图。样式 token 检查另 7 项通过。前端构建和类型检查通过。
- 生产 Python 未定义名称检查为 0，`git diff --check` 通过。

## 保留的主线既有失败

完整回归并非全绿。以下 7 项最小复测仍失败，均在
[主线采购成本验收记录](../testing/spu-roi-purchase-total-2026-11-27.md)中已有原主线复现证据：

```text
tests/api/test_commerce.py::test_list_products_spu_includes_cost_and_image_fields
tests/api/test_llm_context.py::test_llm_context_markdown_contains_required_business_rules
tests/scripts/test_frontend_remaining_catalogue_queries_live.py::test_one_canonical_write_is_read_back_with_exact_decimals[root]
tests/scripts/test_frontend_remaining_catalogue_queries_live.py::test_one_canonical_write_is_read_back_with_exact_decimals[tts]
tests/sync_worker/test_reporting_cov.py::test_run_cost_snapshots_uses_purchase_order_lookup
tests/sync_worker/test_scheduler_miaoshou_reporting.py::test_run_cost_snapshots_writes_seeded_spu
tests/sync_worker/test_spu_deterioration_alert_job.py::test_real_canonical_queries_batch_more_than_500_scope
```

这些断言仍依赖旧采购成本来源、文字或 SQL 参数合同。本次没有修改采购成本业务计算来消除失败，
也未重新生成主线 baseline 掩盖结果。正式门禁先在已提交分支运行，后续仅执行失败分类及受修改影响的窄检查；
最终合入 master 时仍须遵守集成锁下 prospective merge 的验证流程。

## 证据位置

以下日志位于验证机 `/home/schan/.codex-tests/`，不是生产日志：

| 证据 | 文件 |
|---|---|
| 完整后端门禁 | `daily-video-control-20261129/.git/test-runs/run.ZArDjB51/backend.log` |
| 既有失败最小复测 | `daily-existing-failures-rerun.log` |
| 最后 14 项合同检查 | `daily-video-finish-contracts.log` |
| 最后 8 项合同修正检查 | `daily-video-contracts-final.log` |
| 原手工页面键盘组件检查 | `daily-video-keyboard-final.log` |
| 每日详情布局检查 | `daily-video-layout-final.log` |
| 最终页头及布局检查 | `daily-video-header-final.log` |
| 最终样式检查 | `daily-video-styles-fast.log` |

## 上线前仍需验收

按[执行接入说明](../video-publish/daily/skill-integration.md)及
[指令迁移说明](https://github.com/brakchen/tts-erp/blob/30710f84afeaf6218748b6feb17b1c7b873de10b/docs/video-publish/daily/instruction-migration.md)进行受控切换：

1. 人工完成生产迁移、服务发布、执行者授权及通知配置；启动独立通知投递进程。
2. 在 Windows 节点验收原手机适配器绑定、ADB 与 Job Object 子进程退出、单条发布及核验、现有作品挂链及核验。
3. 验收真实验证码现场保留、webhook 到达、人工交还、下一次 harness 唤醒领取复查，以及复查成功后的恢复。
4. 验收断网/执行者退出后的 journal 恢复、未知写入只核验不重发，以及预算耗尽后的部分完成与设备收尾。
5. 先停用并排空旧直接执行定时任务，再安装统一 skill 和替换 prompt/memory；harness 定时唤醒由用户配置。

上述真实环境验收不能用隔离测试通过替代，历史 session 也不能批量转换成已确认发布事实。
