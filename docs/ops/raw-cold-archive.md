# Raw 冷库归档（指针 + 异步归档器）

主干已注册 `raw.cold_archive`。任务只上传并写入指针。是否已启用须核对运行配置、任务审计和实际对象。热库正文清理是独立的受保护操作，本页不构成执行授权。

## 范围

迁移 `0088_raw_cold_archive_ptr` 为以下五张表增加冷库指针列。

- `integration.raw_records`
- `plugin.ad_raw_log`
- `plugin.intercepted_requests`
- `miaoshou.package_raw_records`
- `miaoshou.purchase_order_raw_records`

指针列：`cold_object_key`、`cold_etag`、`cold_bytes`、`cold_uploaded_at`。
大字段在迁移中改为可空（目前模型里仅三张表的 `payload` 仍是 NOT NULL；`ad_raw_log` / `intercepted_requests` 的正文列已经可空）。

## 对象键与日期列

格式：`raw-v1/{table}/{yyyy}/{mm}/{dd}/{id}.json.gz`

| 表 | 日期来源（UTC 日） |
| --- | --- |
| `raw_records` | `captured_at` |
| `intercepted_requests` | `captured_at` |
| `ad_raw_log` | 优先 `day`，缺则 `created_at` |
| `package_raw_records` | `captured_at`（与 raw_records 同义的采集时间，且已有索引；不用 `created_at`） |
| `purchase_order_raw_records` | 同上，`captured_at` |

归档器按 id 分页读取元数据（默认 50、最大 100 行），正文一次只读取一条，上传在 PG 事务外；成功后再写指针。
失败则正文留在热库。上传前先查对象，只有确认不存在才上传。已有对象与新上传对象均需核对压缩长度、非空 ETag、表名、行 ID 和 fields-sha256 元数据。匹配时登记指针，查询异常或不一致时记失败，不覆盖原对象。每轮使用 id 游标跳过已经尝试的记录，失败不阻塞后续分页；多张表按元数据批次轮流推进。

### 内存与临时磁盘限制

- 加载正文的同一条 SQL 先计算各 JSONB 列 `octet_length(column::text)` 总和，再用 CASE 只返回大小合规的正文。
  超限只返回元数据与字节数，不把正文交给驱动解码。不能使用可能被 TOAST 压缩的 `pg_column_size` 作为未压缩大小。
- 单条正文默认上限 **8 MiB**，硬上限 **16 MiB**；多列记录按所有正文/请求头列的字节数之和计算。
  这是输入文本预算，Python dict/list/str 的实际占用会更大，不等同于整个 worker 的 RSS 上限。
- 通过 `JSONEncoder.iterencode` 分块编码 fields，同时计算原有 SHA-256 并写 gzip 文件；fields 只编码一次，
  不再同时持有完整文档 bytes 与完整 gzip bytes。raw-v1 文档、checksum 与对象键兼容原实现。
- gzip 使用级别 6。压缩结果通过现有 MinIO 流式上传接口发送，固定 5 MiB 分片、单个并发上传，限制 SDK 的分片缓冲。
- 每次仅一个上下文管理的临时文件，成功和异常都会关闭清理。
  `RAW_COLD_ARCHIVE_TMPDIR` 可指定专用目录，默认 Python 系统临时目录。应配置容量充足、worker 可写的磁盘目录；
  若该目录位于 tmpfs，临时文件本身仍占用内存。不会自动创建目录或记录正文/文件内容到日志。

超限记录会输出 `raw archive payload too large; retained hot`，日志只含表、id、字节数和限制；
该记录计入 `rows_failed`，不上传、不写指针、不抽空热库。本轮继续处理后续记录，下轮重试。
存在失败记录的定时任务审计状态为 `failed`，并保留成功/失败计数。监控应同时检查 `rows_failed` 和归档积压，不能仅看任务进程是否正常退出。
需要更大容量时先按日志中的 id 只读调查正文与内存放大系数，在受控环境调整限制；
超过 16 MiB 的记录需要单独的流式导出方案，不能通过无限提高限制掩盖风险。
临时磁盘满、序列化或上传失败也按记录计失败，源数据保留，任务仍受每轮扫描行数上限约束。

## 桶

- 默认私有桶名：`tts-erp-raw-archive`
- 可用环境变量 `RAW_ARCHIVE_MINIO_BUCKET` 覆盖
- 复用现有 `MINIO_*` 端点与凭据，经 `MinioClient.from_env().with_bucket(...)` 绑定新桶
- **不要**写入 `MINIO_BUCKET` / `MEDIA_MINIO_BUCKET` / `TIKTOK_PUBLISH_MINIO_BUCKET` / `RUNNINGHUB_MINIO_BUCKET`
- **不要**给 raw 对象签发长期公开 URL 或 presign
- 建桶脚本（默认 dry-run，需 `--execute` 才会真正建桶）：

```bash
python scripts/ensure_raw_archive_bucket.py
# 仅在明确允许的环境执行：
python scripts/ensure_raw_archive_bucket.py --execute
```

本阶段不要对生产执行上述 `--execute`。

## 调度

同步 Worker 任务名为 `raw.cold_archive`（系统级，无店铺扇出），间隔 1800 秒。只做上传和写指针，**不会**抽空正文。应跑在 API/Worker 机，不要跑在 PG 主机。

手动上传：

```bash
python -m tts_erp_v2.jobs.raw_cold_archive upload
python -m tts_erp_v2.jobs.raw_cold_archive upload --table raw_records --batch-size 50 --max-rows 500
```

可选环境变量：`RAW_COLD_ARCHIVE_BATCH_SIZE`（默认 50，最大 100）、`RAW_COLD_ARCHIVE_MAX_ROWS`（默认每轮 500）。

`RAW_COLD_ARCHIVE_MAX_PAYLOAD_BYTES` 默认 `8388608`、最大 `16777216`，也可在 upload 命令指定：

```bash
python -m tts_erp_v2.jobs.raw_cold_archive upload --max-payload-bytes 8388608
```

`--batch-size` 和 `--max-rows` 未传时使用对应环境配置。单轮最多尝试 1000 行，失败记录也计入扫描预算。
这些上传内存限制不授权执行 purge，也不改变 purge 的确认条件；独立 purge 路径仍读取完整候选与归档对象进行校验，不能当成同样受限的流式工具使用。

## 抽空 payload（单独步骤，默认关闭）

仅当同时满足以下条件才允许把大字段置 NULL：

1. 冷库指针已写入
2. 对象内容 hash 与当前热库正文 hash 一致（并核对 etag / 对象元数据）
3. 已离开热窗口：raw_records / ad_raw_log / 两张妙手表 14 天，intercept 7 天

必须显式确认，以下全部缺一不可：

- `--confirm-purge-payloads`
- `--confirm-phrase PURGE_HOT_PAYLOADS`
- 环境变量 `RAW_COLD_ARCHIVE_ALLOW_PURGE=CONFIRM`
- 与其他 oneoff 相同的 prod-shape 防护：`ALLOW_PROD_DESTRUCTIVE=1`（`require_destructive_script_guard`）。upload 不加此守卫。

`RAW_COLD_ARCHIVE_MAX_ROWS` 默认 500，硬上限 1000。

```bash
RAW_COLD_ARCHIVE_ALLOW_PURGE=CONFIRM \
ALLOW_PROD_DESTRUCTIVE=1 \
  python -m tts_erp_v2.jobs.raw_cold_archive purge \
    --confirm-purge-payloads \
    --confirm-phrase PURGE_HOT_PAYLOADS
```

本阶段只实现该命令，不要在生产执行。

## 队列与发布验收

定时和管理页只提交一个 system 目标，Worker 调用原 run_scheduled。默认每轮最多扫描 500 行，五表轮转。归档 CLI 的直接上传命令不受队列互斥保护，避免与 Worker 同时执行。不要运行清空正文的命令。

按 queue_run_id 与 queue_attempt 关联审计。没有失败行时批次成功。成功登记和失败并存时，原审计保留 failed，批次为 partial，页面显示一个部分完成目标，两个目标计数均为零。只有失败而无成功登记时批次失败。扫描后已不再待处理的行不计入登记量。计数不可信时保留待核查，勿直接重跑。管理员核实部分完成需要已结束的关联失败审计及有效的登记和失败计数，核查动作记录 failed，证据中的 outcome 为 partial。

上线前后分别连续 24 小时按半小时记录五表新增、成功登记、最老待处理时间及失败率。待处理沿用 pending_meta_sql 的指针和正文条件。按采集时间统计，ad_raw_log 用 created_at。采集时间不等同入库时间，不从截断样本推断净增。按日志中的表名分组，核对业务审计总量，区分跨窗口执行和日志缺失。抽查指针与对象的大小、ETag、表名、行 ID 和摘要。记录数据库活跃连接、锁等待、读块和临时文件增量，及 system 批次从 queued_at 到 started_at 的等待时间。新增对象查询会增加存储请求，若其他系统任务等待上升，先评审限流或资源隔离。扩批单独提交。

回滚先暂停触发，排空队列并核对待核查批次，再回退 API、Worker 和页面。保留历史审计、对象、指针和原始正文，不清空或重置。
