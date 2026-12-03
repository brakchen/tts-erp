# 枚举映射迁入运行配置

状态：实施中。用户于 2026-12-03 认可迁移设计并授权开始开发。

- Outcome：运行配置内表格管理 `ui.enum_map.v1`，统一草稿/发布/历史；旧业务读取兼容，旧写入口退役。
- Scope：配置校验与读取投影、表格工作副本、深链接、导航与旧地址权限、一次导入、测试和契约文档、任务分支 PR。
- Non-goals：生产数据导入、生产迁移/重启、物理删除旧表、业务财务算法、插件子模块。
- Change Necessity：独立 CRUD 即时生效不符合统一发布需求；仅改导航不能统一数据源和写入口，因此需要代码改动。
- ArchitectureReviewRequired：yes，读取/发布/权限兼容边界需要独立复核；复用现有 repository、CAS、Schema、工作副本与 HeroUI，不新增通用框架或依赖。
- TDD：Mode off / Decision skipped / Strict authority none；补充必要契约和交互回归，交付以 CI 为准。
- Complexity：`config.py` 只接线；枚举规则放独立小模块；`ConfigWorkspace` 只选择页面内编辑器；单一工作副本，不新增第二套发布状态。
- Baseline：AGENTS.md、agent-safety.md、agent-testing.md、frontend-development.md、runtime-config-management.md、external-api.md；已读取架构与前端迁移规范。上游参考：HeroUI3 Table 官方文档、SQLAlchemy2 Session 官方文档。无需新增依赖。
- Compatibility：readonly 映射接口保留；仅已发布内容生效；原始值 fallback 保留；旧写接口 410；旧页面权限映射目的地，不扩大自定义角色权限。
- Safety：生产导入需人工在冻结旧写窗口操作；代码上线前准备 v1；旧表保留快照且无运行时 fallback。

TaskStartSnapshot：原分支 `feat/spu-ad-delivery-flag`，HEAD `efd9bdb7`；已存在未暂存改动仅 `plugins/ads-data-sync`，暂存区无改动，无任务源码改动。既有多个 worktree 均保留。本轮复用 E:/tts-erp checkout，fetch 后从最新 origin/master `972491aafd94271ab8fb6f4d42c07f940109d1c5` 建 `codex/enum-map-runtime`；不触碰原插件改动。无活动 merge/rebase。
