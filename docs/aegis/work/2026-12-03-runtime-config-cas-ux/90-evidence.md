# 验证证据与边界

## 代码与契约

- 单一持久化出口：`runtime_config/repository.py` 的条件 UPDATE 同时检查配置键、草稿版本、nullable 发布版本和活动状态；以 RETURNING 结果判断是否成功。沿用 SQLAlchemy 2 公开 API及项目已有 OptimisticConflictError。
- 草稿保存、发布、历史重新发布均映射 CAS 失败为 409。发布指针、草稿清理与 revision 保持同一事务。
- `draft_rollout` ORM 映射与无调用参数退休。已有数据库列及历史值未迁移；revision `rollout` 的历史审计和 fail-closed 消费仍保留。
- 前端继续消费双版本并冻结检查候选；网络、5xx 或格式错误写响应保持结果未知闸门，核对后仍须重新检查。

## 自动检查的真相源

[PR #30](https://github.com/brakchen/tts-erp/pull/30) 的 Checks 是正式门禁。此处链接到作业真相源，不复制随后会变化的 CI 运行状态；合并前必须读取该 PR 当前 HEAD 的 lint、frontend 和所有 backend 分片结论。

本机执行并通过：`npm run typecheck`、`npm run build`、变更 Python 的 `ruff check`、`scripts/check_undefined_names.py tts_erp_v2`。本机 Bash 缺少隔离入口所需 flock，未改用其他数据库测试入口；后端回归在 CI PostgreSQL 18 的官方隔离 runner 执行。

行为回归覆盖：V1 编辑者不能替换 V2；不同草稿/发布交错；两个事务读取同版本后同时竞争；通过 API 前置检查后被其他写入抢先；版本未变但配置已停用；失败后的全事务回滚。既有无损 JSON、大整数、历史来源、凭证引用与权限回归保留。

## 浏览器检查

2026-12-03 使用本工作树的 Vite 编译页面、真实 AppShell/HeroUI/JSON 编辑器，在本地模拟 API 数据上检查。1366×768 桌面与390×844 手机编辑时直接可见取消、暂存与检查；手机整页 scrollWidth 等于 viewport width；检查变更没有触发模拟写操作。页面查看、编辑、检查、返回与最终确认使用同一工作区。截图保存在当前聊天的 visualization 目录。

该布局检查不替代数据库事务验证，也不代表生产已部署。生产发布和迁移未在此检查中执行。
