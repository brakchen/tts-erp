# 变更风险核对

| 核对对象 | 可执行依据 |
| --- | --- |
| 数据库目标与测试隔离 | [库名分类](../../tts_erp_v2/db_safety.py)、[隔离入口](../../scripts/test_isolated.sh)、[运行绑定](../../tests/test_test_run_binding.py) |
| 破坏性入口 | [HTTP 与脚本保护](../../tts_erp_v2/api/deps.py)、[拒绝用例](../../tests/api/test_destructive_guard.py)、[清理预演](../../tests/api/test_admin_purge.py) |
| 迁移与回退 | [破坏性迁移检查](../../scripts/check_destructive_migrations.py)、[生产发布](../ops/tts-erp.md#发布与回退) |
| 凭据与外部请求 | [凭据生命周期](../../tests/proxy/test_token_service.py)、[静态门禁](../../scripts/check_repo_rules.py) |
| 访问控制 | [路由策略](../../tests/access/test_policy.py)、[中间件顺序](../../tests/access/test_app_middleware_order.py) |

人工复核范围包括动态构造的 SQL 和上游路径、操作授权、日志脱敏及已发生但回执未知的副作用。预演成功不授予执行权限。真实店铺写入不属于授权范围。每日视频仅限[现有协议](../video-publish/daily/architecture.md)。

单条媒体资产的软删除是已批准的特例。资产仍被公共素材包引用时拒绝删除，解除引用后才可删除。变更这一边界需另行确认。
