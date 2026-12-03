# 运行配置：数据库并发保护与操作精简

用户于 2026-12-03 确认开发。前序已说明 tower-do 不可用，本次获准在独立分支开发；不建立替代任务登记系统。

- 工作树：`C:/Users/chen/.codex/worktrees/runtime-config-cas-ux/tts-erp`。
- 分支：`codex/runtime-config-cas-ux`，基线 `origin/master` `045f85a332e4e90a41b8cbd43592ea74740cc33d`。
- TaskStartSnapshot：原检出 `E:/tts-erp` 位于 `feat/spu-ad-delivery-flag` `efd9bdb7`；仅已有 `plugins/ads-data-sync` 改动，保持原样。新工作树由应用原生 create_worktree 创建，初始干净，无未完成 Git 操作。
- 目标：最终数据库写入原子核对配置键、草稿版本、发布版本及未停用状态。旧版本或并发输家返回 409，保留胜方数据；发布、清稿、不可变 revision 同事务。
- 前端：同一配置工作区保留查看、编辑、检查。编辑工具折叠，单一主操作与局部返回，手机入口直接可达；保留历史、凭证、离开保护与未知结果核对。
- 清理：删除无调用者的 `draft_rollout` ORM 映射与校验参数；保留物理历史数据、默认值及有消费者的 revision `rollout`。不新增迁移。
- 依据：根 AGENTS；agent-safety、agent-testing；frontend-development、frontend-progressive-migration；runtime-config-management、external-api；本次批准的交互方案。
- Change Necessity / Decision: code-change。仅 Python 前置比较不能约束同时通过检查的请求；在既有 repository 统一条件 UPDATE，不另设版本系统。复杂度边界：小型持久化 helper，API 只接线并映射 409，前端沿用现有组件与命令 owner。
- ArchitectureReviewRequired：需要在完成前检查事务、版本语义、凭证锁顺序与现有消费者；不新增服务、表或依赖。
- TDD Mode: off / Decision: skipped；不声称严格 RED/GREEN。新增行为回归，正式门禁为 PR CI。
- 验证：隔离 runner 的 API/并发测试、受影响历史配置消费者、前端组件/类型/构建；以真实编译产物检查桌面与手机布局。SQLAlchemy UPDATE RETURNING 与 HeroUI Dropdown/Select 使用公开 API。
- 完成边界：代码和文档完成、目标检查通过、提交推送并开 PR、观察 CI。生产迁移和生产数据修改不在范围内。
