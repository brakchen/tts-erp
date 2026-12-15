# Raw JSON 归档内存限制与广告查询字段化

> 状态：归档内存限制已实现，见[冷归档运维](../ops/raw-cold-archive.md)。下文广告查询字段化属于提案，实际表结构见[数据库索引](../schema/README.md)。

## 需求与边界

用户要求：加固后台 raw JSON 归档，避免大正文造成内存失控；广告查询先给出字段化方案。
归档需要改代码：减少批次行数无法限制单条大小，也无法消除完整序列化、压缩副本。
归档 owner 仍为 `storage/raw_archive.py`，定时任务仍使用现有 worker 子进程。
保留 raw-v1 对象键、文档、校验和与成功上传后写指针的顺序，不改变清理入口及其确认守卫。
广告查询本次只设计，不实施。

基线：`docs/ops/raw-cold-archive.md`、`docs/architecture/process-architecture.md`、
`docs/guides/agent-safety.md`、`docs/guides/agent-testing.md`。
起点：`origin/master` 的 `854c86ba`；原检出目录有其他前端与插件修改，未带入独立工作区。

## 归档实施

1. 元数据仍分页读取；正文改为一次一条。SQL 在同一语句/快照中计算各正文列
   `octet_length(column::text)` 总和，通过 CASE 阻止超限正文返回 Python。
   不用 `pg_column_size` 估算解压后大小。
2. 单条未压缩正文默认限制 8 MiB，可配置，硬上限 16 MiB。
   超限不上传、不写指针、不清空热库，计为失败并记录表、id、字节数及限制。
   这是安全容量边界，不能声称能自动归档任意大小的单条数据。
3. 使用 Python 标准库 `JSONEncoder.iterencode`，分块计算 fields SHA-256，
   同时写入 gzip 临时文件；fields 只序列化一次。文档保持原有 canonical JSON 字节语义。
   复用现有 `MinioClient.put_stream` 上传已知长度文件，避免完整 JSON 和压缩 bytes 副本。
   临时文件通过上下文管理器关闭清理；临时磁盘错误按记录失败处理。
4. 元数据使用 id 游标；失败记录本轮只尝试一次，后续记录继续，下轮从头重试。
   多表按元数据批次轮流处理，避免第一张表的持续积压阻止其他表。
5. 维持每轮总行数硬上限；补充大小配置、超限恢复、临时目录、磁盘和内存局限的运维说明。

验证采用风险驱动回归（未要求严格 TDD）：保留既有上传/重试/清理守卫测试，补充
正文超限不返回、失败记录不阻塞、逐条释放、多表轮转、流式字节/校验兼容、临时文件清理，
以及大正文的峰值分配验证。测试只经 `scripts/test_isolated.sh` 的独立测试库。
正式交付门禁仍为 PR CI 的 lint/frontend/backend；不手工迁移或在生产运行新归档代码。

限制：JSON 解码后的 Python 对象仍比文本大，字节上限不是精确 RSS 上限；
还需通过稠密对象样本检查放大系数。临时目录应位于容量足够的磁盘，不能把 tmpfs 当成零内存成本。

## 广告查询字段化方案

### 现状与字段所有者

`plugin.ad_campaigns` 已有需要的独立字段，无需从 raw_data 回填，也无需新增迁移：

| 字段 | 含义/类型 | 查询用途 |
| --- | --- | --- |
| seller_id, advertiser_id, campaign_id | text，复合主键 | 精确关联与存在性判断 |
| raw_primary_status | text，可空 | 当前主状态原码 |
| raw_status | text，可空 | 当前状态原码 |
| raw_opt_status | text，可空 | 当前操作状态原码 |
| observed_at | timestamptz，非空 | 上游观察时间及陈旧判定 |
| received_at | timestamptz，非空 | 本系统接收时间及陈旧判定 |

上述 raw_*_status 是标量列，名称中的 raw 表示原始状态码，不是 JSON。
入库 owner 为 `plugin/ads/campaign_status.py::upsert_campaign_snapshot`，已经在入库时提取这些列，
并只接受更新的 observed_at，保持当前态与日报历史费用的语义分离。

### 改动点

1. `api/v2/ad_daily.py::_STMT_LIST_SQL`：删除 `to_jsonb(campaign)`，显式选择上表五个状态/时间列，
   外加 `campaign.campaign_id AS observed_campaign_id`。
2. `analytics/spu_profitability/_implementation.py::_SQL_DETAIL_ADS`：同样改为字段投影。
   SPU 主表 `_SQL_ROI_AD_STATUS` 已按需投影，无需扩大改动范围。
3. 行映射时通过 observed_campaign_id 区分 LEFT JOIN 未命中，未命中仍向
   `campaign_status_view` 传 None；命中时由字段构造小 Mapping。
   继续复用唯一的状态解释器，不在 SQL 或前端复制分类和陈旧判定。
4. `raw_data` 继续只作审计证据保存。业务查询不选择整行、不用 `SELECT *`、
   `to_jsonb(campaign)` 或 raw_data JSON 路径提取。将来确需新查询值时，先在入库模型中增加
   有类型的字段，再选择字段；不能在报表查询时临时解析历史证据。

### 兼容、索引与验收

- JSON 响应结构与 campaignStatus 语义保持不变，日期范围、费用聚合及分页也保持不变。
- 现有复合主键已覆盖关联等值条件；本次方案不为状态列盲目增加索引。
  将来增加状态筛选/排序，再用实际 EXPLAIN 评估专用索引。
- 覆盖未观察、active、paused、deleted、unknown、stale、原码为 null 等情况；
  用相同记录对比旧映射和新映射的 campaignStatus。
- 增加 SQL 投影约束，确认两个查询不含 raw_data、整行 JSON 转换；
  用含大 raw_data 的测试记录确认正文不进入结果集，分页条数和 totals 一致。
- 验证数据库耗时、返回字节数和 Python 分配；当前 100 条抽样整行最大约 845 字节，
  因此只能承诺消除正文依赖，不能承诺显著缩短 SPU 主表的 19–25 秒耗时。

另有广告覆盖率旧原始 JSON 分支，生产开关已指向 ad_coverage_daily。
彻底删除该旧分支应单独核对所有部署环境及覆盖表完整性；不混入本次两处 campaign 投影方案。

## 复用依据

直接复用 Python 3.13 标准库 json/tempfile/gzip/hashlib（PSF）和现有 MinIO SDK >=7.2（Apache-2.0），
不引入新的 JSON 解析器或对象存储依赖。

- https://docs.python.org/3.13/library/json.html#json.JSONEncoder.iterencode
- https://docs.python.org/3.13/library/tempfile.html#tempfile.TemporaryFile
- https://github.com/minio/minio-py/blob/master/minio/api.py
