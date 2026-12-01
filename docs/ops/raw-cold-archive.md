# Raw 冷库归档（指针 + 异步归档器）

本阶段只落地代码，不在生产建桶、不跑 Alembic、不上传、不抽空 payload。

## 范围

五张表增加冷库指针列。本分支迁移 ``0088_raw_cold_archive_ptr``（25 字符）的
``down_revision`` 已接开发推到 origin 的短 id ``0087_ad_raw_empty_success``。
本分支不复制 0087 文件；必须等空成功日 PR 先合入 master，再合本分支，避免 alembic 断链。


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

归档器按 id 一次只取 50–100 行元数据（不含整表 jsonb），再按这批 id 读取正文，gzip 后上传。上传在 PG 事务外；成功后再写指针。失败则正文留在热库，下轮按同一 key 覆盖重试（幂等）。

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

同步 Worker 任务名：`raw.cold_archive`（系统级，无店铺扇出），间隔 1800 秒。只做上传和写指针，**不会**抽空正文。应跑在 API/Worker 机，不要跑在 PG 主机。

手动上传：

```bash
python -m tts_erp_v2.jobs.raw_cold_archive upload
python -m tts_erp_v2.jobs.raw_cold_archive upload --table raw_records --batch-size 50 --max-rows 500
```

可选环境变量：`RAW_COLD_ARCHIVE_BATCH_SIZE`（默认 50，最大 100）、`RAW_COLD_ARCHIVE_MAX_ROWS`（默认每轮 500）。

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
