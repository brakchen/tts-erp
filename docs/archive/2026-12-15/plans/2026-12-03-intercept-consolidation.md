# 拦截配置与监控页面整合

> 状态：已实施，见 [PR #35](https://github.com/brakchen/tts-erp/pull/35)；尚未合并或上线。2026-12-03 用户确认本聊天中的设计并授权开发。正式质量状态以该 PR 最新提交的 CI checks 为准。

## 目标与边界

运行配置增加业务配置、拦截配置两个页签；数据工具只保留一个拦截监控入口，统计与请求明细共用筛选。保留配置 CRUD、导入导出、批量操作、发布生命周期、完整请求详情和原页面授权。旧 URL 只负责重定向，不保留第二套页面实现。无数据库迁移、生产数据操作或插件变更。

技术栈继续使用 React / TypeScript / HeroUI 3.2.6、现有 uPlot、FastAPI 和 PostgreSQL。复用现有组件和客户端；不新增依赖。HeroUI Tabs 的公开组合 API：https://heroui.com/en/docs/react/components/tabs （MIT）；FastAPI 查询依赖：https://fastapi.tiangolo.com/tutorial/dependencies/ （MIT）。

依据：`AGENTS.md`、`docs/guides/frontend-development.md`、`docs/plans/frontend-progressive-migration.md`、`docs/guides/agent-safety.md`、`docs/guides/agent-testing.md`、`docs/api/external-api.md`、`docs/design/user-account-authz-design.md`、`docs/ops/runtime-config-management.md`。页面合并不自动合并授权；已有四个权限点继续表达原功能范围。

## 架构与兼容

- `accounts/pages.py` 继续作为权限目录和导航唯一 owner，提供合并入口及服务端功能投影；合并页接受其任一原页面权限，原 URL 仍先检查原权限。
- `access/_access.py` 消费该 owner 的页面权限集合，不改中间件顺序、不改变 API key 和 auth off 的语义。
- `frontend_pages.py` 注入可见区域提示，前端不根据角色名推断页面权限。普通配置与拦截配置的最低档位继续为 readwrite。
- 运行配置页签使用 URL 的 `section`，保留原工作流与输入保护；拦截配置组件继续拥有现有规则 API 和结果核对。
- 监控页由统一筛选、统计、请求列表及详情组成；沿用 `/v2/pages/intercept-stats` 为规范 URL，旧记录 URL 跳到记录区域。
- 统计和列表复用一个后端过滤条件构造，统计增加与列表相同的条件、错误筛选和显式不限时间；旧统计默认最近 7 天、旧字段别名保持兼容。UTC 技术日志日期与完整截止日一致解释；今日数明确独立于日期范围。
- 报错、重试和等待使用项目 toast；两个读取区域独立失败，不冒充零数据。列表保持元数据读取，详情按需获取大字段。

## 实施任务

1. 页面注册与权限：合并导航、功能提示、OR 页面 gate、旧 URL 重定向、控制台快捷入口；覆盖统计独有、记录独有、两者都有及无权限，配置页同理，含 `/tts` 前缀。
2. 后端筛选：从现有拦截查询中抽出同一条件 owner，统计与列表消费；覆盖时间边界、错误语义、组合筛选、分页与授权店铺范围。
3. 运行配置页签：复用工作区与拦截规则内容，去掉无效搜索；未保存/结果未知/提交中不能丢失输入或重放写入。
4. 拦截监控：拆分原统计和记录内容，接入统一查询、URL 状态、分布钻取、独立刷新与完整详情。退役原独立页面的加载入口，复用图表和详情逻辑。
5. 同步 API、权限、运维及产品入口文档；提交、推送、创建 PR，并等待 CI 的 lint/frontend/backend 通过。合并和生产发布不作为默认动作。

## 验证与风险

变更必要性：单改导航不能形成共享查询和保留独立权限，必须同时改页面 owner、渲染投影、鉴权集合与拦截查询。改动限制在这些接缝；`intercept.py` 只提取读取条件，不扩展同步/写入职责。

TDD Route：off / skipped（用户未要求严格测试先行）；在实现后补充权限、数据口径和交互回归。测试遵守隔离 runner，最终质量结论以 PR CI 为准。静态检查、构建、读写契约和真实布局分别记录，不互相替代。

主要风险：合并页授权意外扩大；页签切换丢失未保存输入或未知提交；两套筛选范围不一致；旧链接丢失前缀/查询；异步旧响应覆盖新查询；全量请求体拖慢列表。相应回归覆盖这些边界。

## 当前检查点

- 基线：`origin/master` = `972491aafd94271ab8fb6f4d42c07f940109d1c5`。
- 工作区：Codex managed worktree `intercept-monitor-configs`，分支 `codex/intercept-monitor-configs`；创建时无本任务前置改动，原 checkout 的插件修改未触碰。
- 执行：同一 agent 顺序实施，避免权限、页面投影和前端契约并行漂移。
- 已完成：权限/导航整合、旧链接重定向、共享后端筛选、运行配置页签、监控页面与组件/API 回归更新，以及对应契约文档。
- 交付：[PR #35](https://github.com/brakchen/tts-erp/pull/35)，保留任务分支供评审；CI 完成后交付，合并与生产发布另行执行。
- 验证结果：本地 TypeScript、Vite 构建、变更 Python 文件 Ruff、生产树未定义名检查通过。未启动本地数据库测试（Docker/Podman 服务未运行且无隔离测试连接配置），正式数据/组件验证交由仓库 CI；未访问生产数据进行写入验证。
- 人工布局：使用当轮编译产物、loopback 只读 fixture，查看 393/1440/2560 宽度的监控页、业务配置和拦截配置截图；修正统计区域作为 grid 子项的固有宽度约束，确认整页无横向溢出，图表随容器缩放，宽表仅局部滚动。截图位于本机临时目录 `TEST_intercept_layout`，不是生产现场或真实数据库验收。
- 输入保护：在该候选 fixture 输入拦截规则草稿并关闭弹窗，确认跨页签导航触发离开保护，取消离开后恢复原输入；明确放弃本地草稿后可切到业务配置。组件回归覆盖提交/结果核对中禁切页签，既有业务配置发布测试完整保留。
- 2026-12-04 发布前同步：保留主干枚举映射迁入运行配置的新编辑器、深链接与工作流；同时修复复评确认的相对日期跨 UTC 午夜冻结、计数卡与反向筛选冲突、路径字符被当作通配符三个边界，并补充回归。新提交需通过 CI 后才合并发布。
