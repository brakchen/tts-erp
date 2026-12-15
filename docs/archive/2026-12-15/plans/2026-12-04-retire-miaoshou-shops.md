# 退役 miaoshou.shops

## 范围与起点

用户在用途评估后明确授权下线 `miaoshou.shops`。PR #39 已合并；本任务从 `origin/master@cde2bc1f` 建立独立分支 `chore/retire-miaoshou-shops`。TaskStartSnapshot：原分支 `chore/retire-source-listing-price@9831ec5f` 干净，新分支起点干净，无预先暂存或未跟踪修改。

任务只维护妙手 shopId 级店铺目录，其直接业务消费者是已不注册的采购价清洗任务。其他妙手任务通过 `_common.resolve_miaoshou_context` 自行初始化许可级采购账号，文件导入与盈利采用现行统一采购价链路。

## 必要性及保留边界

Change Necessity：仅停用开关仍保留手动触发、重新启用和专用实现；因此删除注册及模块，不新增禁用名单、兼容执行壳或第二个调度 owner。ArchitectureReviewRequired：否，不新建 owner、schema 或公开业务接口；删除已有任务标识，沿用通用 unknown-job/404 行为。

Anti-Entropy Declaration：类别为内部 code-retirement；退役对象为 `miaoshou.shops` 注册、专用实现和正向测试。任务模块无其他合法职责，删除；共享 `_common`、SDK 与采购账号表有独立合法职责，完整保留。对外可观察变化仅为管理列表少一个任务、旧任务触发/启用返回 404。无持久数据删除，无需数据库迁移或追加数据删除授权。

- 保留 `procurement.procurement_accounts` 表、现有 shopId/许可账号行、原始响应和任务/控制历史。
- 保留 `_common`、SDK 店铺接口、其他妙手任务及采购价/盈利解析，不顺手清理 `purchase_price_clean`。
- 任务数 15→14，其他任务定义、周期和顺序不变。
- 不修改部署或自动迁移策略，不运行生产 SQL、迁移、重启或部署。
- 本次先交付已验证的本地提交；未获本任务推送指令前不自动更新已合并的 PR #39。

## 执行与证据计划

TDD Route：Mode auto / Decision strict / Authority recorded auto decision。删除会影响调度入口和管理操作，先验证退役契约 RED，再做最小删除，最后验证共享能力与其他任务未受影响。

1. 新增退役测试：不可注册、执行、触发或启用；管理列表不可见；专用模块消失。持久化旧开关不能复活任务。验证账号表/数据保留及公共许可初始化仍可独立使用。
2. 删除任务注册、模块与专用正向测试；移除只针对该任务的网络事务分支，保留其余任务事务测试；调整调度数量和活跃说明。删除整个已长期 skipped、只剩失效 v1 调用和悬空 v2 指引的 `tests/miaoshou/test_sync_shops.py`；SDK 模型的有效检查已由现有 `test_regression_guards.py` / `test_round3_bugfixes.py` 覆盖，不恢复旧持久化或 HTTP 路径。共享 runner 只替换过时示例，并机械统一 5 处 `datetime.now(UTC)` 拼写以满足变更文件 Ruff；时间语义不变。
3. 通过 `scripts/test_isolated.sh` 运行 RED、目标 GREEN，再运行全部 Sync Worker、妙手共享任务、采购价导入/解析和相关 API 回归；Ruff、未定义名、LSP、diff-check 和注册表 AST 比对。
4. 按明确路径本地提交并核对分支、SHA 和工作区；正式交付门禁仍以 PR CI 为准。保留任务分支待后续推送指令。

## 验证结果与当前检查点

- RED：原实现上 6 项退役契约失败，1 项共享账号表/数据保留检查通过。失败原因确为任务仍注册、模块存在、旧开关仍可启用、触发/启用返回 200 和列表仍可见，不是测试前提错误。日志 `/tmp/tts-shops-retire-red.log`。
- 目标 GREEN：104 项通过，覆盖新增退役契约、既有参考价/旧报表退役契约、妙手共享任务、许可级账号初始化、SDK 模型回归与系统任务分派。日志 `/tmp/tts-shops-retire-green.log`。
- 最终关联回归：通过 `scripts/test_isolated.sh --template-db tts_erp_test_template_shops_retire fast` 显式选择退役契约、商品 API、采购价导入/维护/缺价、统一采购价、ROI、全部 Sync Worker、妙手共享任务及 SDK 回归，584 passed、1 deselected、102 个既有弃用警告。日志 `/tmp/tts-shops-retire-regression.log`。只使用专用测试模板与 ephemeral clone，clone 已由 runner 清理。
- 变更 Python 文件 Ruff、生产树未定义名、diff-check 通过；变更 Markdown 相对链接可解析。注册表 AST 证明只移除 shops，其他 14 个任务定义和顺序完全相同。
- runner 函数 AST 经等价 UTC 拼写/文档规范化后与主线一致；`datetime.UTC is datetime.timezone.utc` 已验证。共享 `_common`、SDK、ORM、schema、历史迁移、采购价与盈利实现、部署脚本/工作流均无 diff。Alembic head 仍为 `0090_retire_source_prices`，没有新增数据库迁移。
- 主动 LSP 未在本次新增测试、注册表与 runner 等 8 个变更文件报告问题，但结果为 silent/inconclusive，不能据此称全部类型检查 clean。事务测试另有 6 项既有类型问题；所属函数已与 `origin/master@cde2bc1f` 做 AST 比对确认完全相同，并标记 defer，不扩改令牌或图片逻辑。

实现与本地验证已完成，按明确路径本地提交。证据等级 B：正式 PR CI 尚未运行，生产启用状态、执行记录及仓库外消费者没有查询；不把代码退役表述为已经在线停用。当前未推送、未合并或部署；任务分支保留供后续评审与推送。
