# 2026-12-04 公共采集箱参考价链路退役记录

> 历史退役记录，不是当前产品或采价方案。旧方案保存在本目录，仅供查历史，不得恢复执行。

## 已批准范围与基线

用户要求下线公共采集箱参考价的任务、逻辑、对外字段和数据库列，并清理活跃资料；旧技术方案归档。基线为 `origin/master@606c1a01`。TaskStartSnapshot：原分支 `style/python-formatting-cleanup@1c087c04` 干净；fetch 后新建任务分支 `chore/retire-source-listing-price`，起点 `606c1a01`，无预先暂存或未跟踪修改。

迁移策略以最新主线为准，**不修改**部署流水线或其自动迁移策略。此前助手把“确认旧人工迁移规则是否已删除”误读为改部署策略的授权，已在任何文件修改前撤销该扩展。不得执行生产 SQL、迁移、服务重启、推送、合并或部署。

## 必要性与保留边界

ArchitectureReviewRequired：是，涉及公开 DTO、任务执行入口与持久化结构。代码删除是必要的：只禁用定时开关无法关闭手动运行、旧脚本、API 参考字段及回填 SQL。

- 删除 `miaoshou.common_collect_box` 与 `miaoshou.sync_source_cost_to_master` 注册和实现，注册数 17→15。
- 删除专用 oneoff、两个任务的专用测试及根目录旧 `spu_daily.py` 探针。该探针内置旧公式和参考价 fallback，不再作为独立计算入口保留。
- 移除商品列表/详情的 `source_unit_cost` 查询与公开字段；不保留兼容字段或隐藏执行壳。用户已经明确要求删除对外接口字段，未知仓库外客户端会受此破坏性变更影响。
- 删除 `procurement.procurement_products` 的 `source_unit_cost`、`source_min_unit_cost`、`source_max_unit_cost` 三列 ORM 与实际存储列。添加增量 migration，沿用 Alembic 环境的共享破坏性护栏。不删除整张表、原始响应或执行历史。
- 保留共享商品采集与 SDK 能力、`source_item_id`/链接等合法非价格字段；不因共享字段曾与价格共存就删除其其他职责。
- 保留 `reporting.purchase_cost`：有效文件导入/维护值优先，再取已核实历史采购成交价；缺价时 ROI 仍为 40 CNY 估算。
- 从所有活跃资料与接口自描述移除该功能。纯旧指南/枚举方案整体归档；仍有其他现行职责的技术设计先完整归档旧版，再保留去除旧参考价的当前版本。历史迁移、base schema、Git 历史不重写；当前 DDL 快照从隔离测试库重新生成。

## 实施与验证计划

1. TDD Route：Mode auto / Decision strict / Authority recorded auto decision。公开契约、跨模块删除与物理删列存在明显回归风险。新增负面契约测试，在原实现观察 RED：任务不可注册/手动执行/启用，专用模块消失，API/OpenAPI 与 ORM 不含列，物理列消失且共享表和采购价表保留。
2. 最小删除任务、DTO/SQL/ORM、专用脚本及失效断言；保留相关通用事务与其他任务的完整测试；添加 migration 的真实迁移/保留数据检查。
3. 归档旧资料，更新存活资料和索引；检查所有残留引用及相对链接。当前活动文档不得推广旧链路。
4. 仅经 `scripts/test_isolated.sh` 用专用测试模板和 ephemeral clone 验证；先目标测试，再 scheduler/API/导入/采购价/盈利回归。静态 ruff、未定义名、LSP、diff-check、注册表 AST 比对与公开契约检查。
5. 所有核查通过后按明确文件路径本地提交，正式 CI 未运行则如实披露。不推送、不合并、不操作生产。

## 发布注意

同一版本应更新 API 和 Sync Worker；物理删列前必须停止旧版本 Worker 与旧代码的所有读写路径。代码先部署（不读写旧列）与物理迁移分阶段发布的具体时间由运维决定。当前主线发布流水线可自动迁移；本次不运行或修改它。

删列会丢失三个参考字段现存值；downgrade 只能恢复空列结构，不能恢复值。真实恢复依赖迁移前备份。原始响应、任务审计、共享商品行、维护采购价与历史成交价保留。

## 验证结果与当前检查点

- RED：最初 12 项退役负面契约在旧实现上全部失败，记录 `/tmp/tts-source-retire-red.log`。补充真实迁移往返与共享商品数据保留测试后，目标集 70 项通过。
- 最终隔离回归：`scripts/test_isolated.sh --template-db tts_erp_test_template_source_retire fast`，显式选择商品 API、退役负面契约、导入/维护/缺价、统一采购价、ROI、妙手共享任务与全部 Sync Worker 测试；570 passed、1 deselected（runner 排除的 marker）、109 个已有弃用警告。日志 `/tmp/tts-source-retire-final-regression.log`。只使用专用测试模板及 ephemeral clone，clone 已由 runner 回收。
- 文件导入的真实 API 回归同时验证生效采购价历史、商品列表和详情；删除参考字段后仍返回导入后的统一采购价，旧公开字段不存在。
- 前端采购价组件回归 17/17 通过，TypeScript 检查通过。宿主继承 `NODE_ENV=production` 导致首次 Vitest 使用生产 React 并报 `React.act is not a function`；明确 `NODE_ENV=test` 后同一测试通过，未修改产品实现绕过测试。
- 变更 Python 文件 Ruff、生产树未定义名检查、`git diff --check` 通过。为满足 CI 的变更文件级 Ruff，机械清理同文件既有 lint；FastAPI `Depends` 沿用本模块已有 `noqa: B008` 约定，不改 handler 签名或运行策略。中间件注册顺序未改。
- LSP 主动探测 17 个变更 Python 文件：5 个确认 clean，9 个 silent/inconclusive，1 个因超 5000 行未覆盖；另外 2 个文件报告 8 项既有类型问题，其所属函数已与 `origin/master` 做 AST 对比确认未引入变化（合并等价 `with` 只做规范化比较）。不据此声称全量静态检查无问题。
- 注册表 AST 对比确认：其余 15 个任务的定义、参数及顺序未改。所有活跃资料、原型、运行代码与当前 schema 快照无旧字段、旧任务或参考价概念残留；变更及新增 Markdown 的相对文件链接均可解析。
- `docs/schema/schema_tts_erp.sql` 经 `scripts/regen_schema.py` 从上述 head 测试模板只读生成。除三列删除外，快照也补齐既有 `0088_raw_cold_archive_ptr` 冷存字段；其余是 pg_dump 格式/外键排序变化，未添加额外业务迁移或手工改 DDL 快照。
- Alembic 仅一个 head：`0090_retire_source_prices`。`AGENTS.md`、安全规则、部署脚本与部署工作流无 diff；未执行生产 SQL、迁移、重启、推送、合并或部署。

证据等级 B：目标和关联本地回归通过；正式 GitHub Actions 三项门禁尚未运行，仓库外消费者、生产版本切换与迁移前备份未在本任务验证。删列及旧 Worker 的发布风险仍按上文处理。本分支保留供后续人工检查与决定是否推送。
