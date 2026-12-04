# 盈利对比观察读取性能优化

目标：减少完整历史广告观察的数据库往返，为空成功查询提供覆盖索引；保持所有历史日期、三态标记、店铺/端点筛选、3/7 天范围及只读一致快照不变。

## 起点与复用

TaskStartSnapshot：2026-12-04，origin/master=6a954859；任务分支 codex/spu-comparison-read-performance。预先存在的修改仅为 plugins/ads-data-sync 子模块，保留且不 stage。ArchitectureReviewRequired：否，继续使用现有 availability owner、SQLAlchemy streaming 和 Alembic，不新增接口、依赖或计算出口。

Change Necessity：code-change。仅修改说明无法消除 500 行批次产生的 123 次 FETCH 或 ad_raw_log 的约 800 MB 扫描；最小边界为两处元数据流式批次、一个覆盖索引迁移、模型及契约验证。

TDD Route：mode=off，decision=skipped；用户未要求严格 TDD。实施后通过唯一隔离入口验证真实查询结果和索引行为，最终以 PR CI 为交付门禁。

已搜索仓库、官方文档、SQLAlchemy 官方 GitHub/PyPI。复用 SQLAlchemy yield_per（现有 sqlalchemy>=2.0，MIT，无新增依赖）和 0051 的并发建索引模式。已有 idx_ad_daily_coverage 包含日观察所需全部字段，优先复用，不增加重复日事实索引。

## 实施步骤

1. 对同一生产只读快照做 500/5000 行批次对照，核对完整结果摘要、FETCH 次数和内存；正文不进入查询或报告。
2. availability.py 两处窄元数据查询统一使用 5000 行批次，保留流式消费、完整历史和现有筛选，不使用 all()。
3. 添加 0091，接在 0090_retire_source_prices：为 ad_raw_log 新增 B-tree 覆盖索引，键为 seller_id/endpoint/kind/day，INCLUDE advertiser_id/campaign_id，谓词仅为 empty_table_success IS TRUE AND campaign_id IS NOT NULL。endpoint/kind 保持键列，以支持预备语句的 generic plan。
4. 索引使用 CREATE INDEX CONCURRENTLY；复用现有 Alembic autocommit_block。若前次并发构建遗留本索引的 INVALID 状态，只移除该无效索引并重建；不删除事实或其他索引。有效同名索引保持幂等。
5. 同步模型、人读 schema 说明和技术契约。SQL 快照仅通过 regen_schema.py 从已到 head 的隔离测试库生成，禁止手改。
6. 补充跨批次历史观察回归、实际索引定义、强制 generic plan 下的 index-only 能力及失败并发索引重试验证；经 test_isolated.sh 执行相关回归。检查格式、未定义名、显式路径提交，推送 PR，等待正式 CI。

## 验证与发布边界

批次对照只验证取数策略，不宣称覆盖索引已在线生效。覆盖索引效果先在隔离 PostgreSQL 中验证；索引能否避免 heap fetch 仍取决于可见性图。索引增加写入维护成本，已有日事实覆盖索引保留。

生产迁移由合并后的部署流水线自动执行，agent 不手动执行生产 Alembic、建索引、数据回填或重启。PR 阶段保留本分支供审阅；合并/部署后的整页复测与当前实现验证分开报告。

参考：[SQLAlchemy streaming](https://docs.sqlalchemy.org/en/20/core/connections.html#streaming-with-a-fixed-buffer-via-yield-per)、[官方游标实现](https://github.com/sqlalchemy/sqlalchemy/blob/main/lib/sqlalchemy/engine/cursor.py)、[PyPI](https://pypi.org/project/SQLAlchemy/)、[PostgreSQL 18 CREATE INDEX](https://www.postgresql.org/docs/18/sql-createindex.html)、[partial indexes](https://www.postgresql.org/docs/18/indexes-partial.html)、[index-only scans](https://www.postgresql.org/docs/18/indexes-index-only-scans.html)。

## 批次对照结果

2026-12-04，在应用机的独立只读进程、同一 REPEATABLE READ 快照中，按 500/5000/5000/500
顺序读取同一组 60,474 条去重元数据并构建观察集合，四次完整结果摘要一致。

| 批次 | FETCH 次数 | 完成读取与构建集合 | Python 跟踪内存峰值 |
| --- | ---: | ---: | ---: |
| 500 | 123 | 28.519 s | 5.42 MiB |
| 5000 | 15 | 11.816 s | 7.61 MiB |
| 5000 | 15 | 9.864 s | 7.61 MiB |
| 500 | 123 | 24.347 s | 5.39 MiB |

这是开启 tracemalloc 的单一元数据路径对照，内存不是整进程 RSS，耗时也不是完整 HTTP
请求或新索引上线后的收益。5000 批次减少 108 次 FETCH，跟踪峰值增加约 2.2 MiB；
仍逐批消费，不将正文放入内存。生产未写入、建索引或安装候选代码。

## 隔离验证记录

在 HP desk 的独立源码目录执行唯一入口（PGTZ=UTC、TZ=UTC），模板为
`tts_erp_test_template_comparison_perf`；模板由 base_schema.sql 重建，迁移到 0091，
每次运行克隆并清理独占 tts_erp_test_* 数据库。未读取生产数据作为测试数据。

第一组范围：索引测试、盈利对比 API、空成功 helper、广告 repository、campaign snapshot、
历史回填脚本测试。跨批次历史、参数化 generic plan 和失败索引重试均通过；唯一失败是
新测试使用了 SQLAlchemy 2.1 已移除的反射别名 include_columns。改用规范的
`dialect_options.postgresql_include` 后，最小索引测试集 3 passed（0.56 s）。

`ruff check`、生产树未定义名检查和 `git diff --check` 通过。SQL 快照由标准
`regen_schema.py` 从已到 0091 的隔离模板只读生成，差异仅新增该索引。
正式交付状态以本分支 PR CI 的 lint/frontend/backend 为准；此记录不宣称索引已在生产生效。

正式 CI 首轮的新增失败只有两条页面契约断言：主干 #43 已移除 warn 状态，
旧断言仍要求四态。仅同步 tests/api/test_pages.py 的这条期望为现行三态，
未修改页面代码、业务状态或失败基线；唯一隔离入口最小复跑两项均通过（1.81 s）。
原优化的索引及历史观察测试未出现在新增失败列表。后续以修正提交的 CI 为准。
