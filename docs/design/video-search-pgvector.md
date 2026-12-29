# 视频向量 pgvector 接入

## 数据契约

首个数据集为 `sq_v1`，源目录是 `D:\douzy_vector\sq_v1`：

- `index.sqlite3.videos` 是已提交作品的权威索引；`video_pk` 从 0 连续递增，作品号 `aweme_id` 唯一。
- `emb/video_sq.npy` 的行号等于 `video_pk`，每行是 768 维 little-endian FP32 单位向量。
- 编码器为 `Marqo/marqo-fashionSigLIP`；8 帧归一化后取均值并再次归一化，冻结 ranker 为 v1.0.0。
- `author_name` 限定同博主候选范围，SHA-256 识别完全相同文件。原始和本地路径用于溯源；原片播放地址从 Drive 索引关联。
- 源 `completed_at` 不含时区，目标以 `source_completed_at` 原文保存。`imported_at`、`created_at`、`updated_at` 使用 aware UTC。

迁移 `0140_video_search_pgvector` 创建 `video_search.datasets` 和 `video_search.videos`。向量保留 `vector(768)` FP32 与 `STORAGE PLAIN`，不使用 halfvec。按博主和快照的 B-tree 精确扫描保持冻结基线的召回语义；HNSW/IVFFlat 需要另做召回与延迟对照。迁移 `0142_video_search_drive_file_id` 追加可空 `drive_file_id`，保存经 Drive 作者明细索引验证的文件 ID；现有 `(dataset_id, aweme_id)` 唯一键直接支持分享查询。

2026-12-29 只读预检：生产 PostgreSQL 18.6 已安装 `vector 0.8.7`，当前角色有创建扩展权限。CI 使用 `pgvector/pgvector:0.8.7-pg18-trixie`。

## 1. 生成自包含快照

在源 Windows 机器的已部署代码环境执行：

```powershell
python -m tts_erp_v2.video_search snapshot `
  --source D:\douzy_vector\sq_v1 `
  --destination D:\douzy_vector\pgvector-export\sq-v1-20261229 `
  --dataset-id sq_v1
```

快照包含：

| 文件 | 内容 |
| --- | --- |
| `index.sqlite3` | SQLite backup API 生成的一致性索引，包含备份时已在 WAL 提交的记录 |
| `video_sq.npy` | 从备份读取高水位后截取的已提交向量前缀，带一致 NPY 头 |
| `manifest.json` | 数据集、编码器、维度、dtype、行数、高水位、创建时间及两个文件的 SHA-256 |

生成过程逐行检查作品号、作者、哈希、文件大小、状态、行号连续性，并检查所有向量的维度、有限值和 `|norm-1| <= 0.001`。目标目录必须不存在，失败时只清理由本次调用新建的未完成目录。

## 2. 上传并 dry-run

把三个文件上传到生产机代码树外的独立目录，例如 `/var/lib/tts-erp/video-search/sq-v1-20261229/`。生产机需要容纳快照及导入临时开销，云数据库需要容纳向量、元数据和索引。

导入器从 `TTS_ERP_DB_URL` 读取连接串，也可用 `--db-url` 显式传入。凭据不写入快照或日志。

```bash
python -m tts_erp_v2.video_search import \
  --snapshot /var/lib/tts-erp/video-search/sq-v1-20261229
```

默认 dry-run 会校验清单哈希和全部源记录，不写数据库。`planned` 是快照行数。

## 3. 显式确认导入

确认 dry-run 的维度、行数和目标环境后执行：

```bash
python -m tts_erp_v2.video_search import \
  --snapshot /var/lib/tts-erp/video-search/sq-v1-20261229 \
  --batch-size 512 \
  --confirm
```

每批在一个事务中完成：

1. 用 psycopg 二进制 `COPY` 写入 `ON COMMIT DROP` 临时表。
2. `INSERT ... ON CONFLICT DO NOTHING` 写入正式表。
3. 回读整批，逐项核对元数据和 FP32 向量字节。

任一 `video_pk` 或作品号对应不同内容时，该批回滚并报错。`inserted` 是本次新增数，`verified` 是已存在且字节一致的重放行数；完整重放应得到 `inserted=0`、`verified=planned`。数据集登记信息也必须完全一致。

## 4. 状态与验收

```bash
python -m tts_erp_v2.video_search status \
  --snapshot /var/lib/tts-erp/video-search/sq-v1-20261229
```

输出源/目标的行数、高水位、作者数和独立哈希数。目标高水位大于源快照表示目标已接收更新快照；重放旧快照不会回退数据。

验收至少覆盖：

- `sourceRows == targetRows`、源/目标高水位一致，作者数及独立哈希数一致。
- 抽样回读向量的 FP32 字节与源一致，所有导入时间为 aware UTC。
- 对重复哈希、相同相似度、小作者池和大作者池比较原排序 Top-100。
- 对大作者执行只读 `EXPLAIN (ANALYZE, BUFFERS)`，记录精确扫描延迟、表和索引体积。

## 5. Drive fileId 回填

先运行 dry-run，再显式确认写入。脚本读取 Drive 总索引及各作者明细 CSV，只填充 `drive_file_id IS NULL` 的行；相同映射计为 `verified`，已有不同映射计为 `conflicts`，确认模式下遇冲突中止且不写入部分结果。

```bash
python -m tts_erp_v2.video_search backfill-drive --dataset-id sq_v1
python -m tts_erp_v2.video_search backfill-drive --dataset-id sq_v1 --confirm
```

`planned` 是可新增或已一致的映射数，`updated` 是本次填充数，`verified` 是已有相同映射数。上传新原片并生成新作者索引后可重复执行；缺失行保持 NULL，不阻止向量导入或检索。分享接口只直接读取该列，不再为每次点击下载作者 CSV。

## 6. 后端精确查询

`tts_erp_v2.video_search.repository.base_candidates` 提供同步查询适配：

```python
rows = base_candidates(
    db_url,
    dataset_id="sq_v1",
    aweme_id="7627984850598792475",
    through_pk=340650,
    limit=100,
)
```

查询从种子解析博主，使用相同 `through_pk` 固定首屏及后续快照，排除种子及相同 SHA-256，以 pgvector 负内积 `<#>` 计算点积，按相似度降序和 `video_pk` 升序稳定去重排序。返回的作品号、行号、哈希、向量和相似度可直接作为冻结 ranker 的输入。`limit` 为 1–100。

测试及验收以原 `app/search.py` / `ranker_v1` 的 Top-100 为对照；若浮点累加顺序造成名单差异，最终排序路径需保持原冻结结果。

面向用户的同款检索页使用 `rank_candidates` 和 `GET /v2/video-search/seed`、`POST /v2/video-search/rank`，完整首屏确认、冻结合并与页面契约见[同款视频检索页设计](video-search-page.md)。

上传图片/视频使用 `vector_candidates` 和 `POST /v2/video-search/upload`：对全库按 pgvector 负内积精确排序，先取 1000 个候选并在 Python 按 SHA-256 去重，不足目标数量时扩大范围。该路径避免全库按哈希分组排序；生产真实查询需记录候选耗时。现场编码由本机 GPU Worker 完成，见[部署手册](../ops/tts-erp.md#上传检索-gpu-worker)。

生产迁移只经标准部署流水线执行。回填完成后核对服务健康和上述只读指标，再清理本次上传的临时快照。
