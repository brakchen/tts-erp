# RunningHub 换装视频

入口 `/v2/pages/runninghub`，由现有 React/HeroUI 应用壳展示。API 前缀 `/v2/runninghub`；公网部署沿用应用的 root_path（如 `/tts`）。本功能不调用 TikTok 写接口，也不自动发布视频。

## 配置与上线

1. 人工按现行迁移流程应用 `0074_runninghub`，新增 `runninghub` schema 的 9 张表及 `page:runninghub` 权限（admin、operator）。迁移只新增对象；审计事实不提供破坏性 downgrade。开发验证仅由隔离 runner 升级测试模板。 在 HP desk 上运行 [`bash scripts/oneoff_migrate_0074_runninghub.sh`](../../scripts/oneoff_migrate_0074_runninghub.sh)，核对版本后输入 `tts_erp` 确认。
2. 在服务端私有环境中配置 [.env.example](../../.env.example) 的 RunningHub 项、已有 PostgreSQL 和 MinIO 配置。Key 不经过前端。`credentialRef` 默认 `env:RUNNINGHUB_API_KEY`，也支持 `env:RUNNINGHUB_<NAME>_API_KEY` 或 `integration:<external_account_id>`；后者通过既有 token_service 加载 provider=runninghub 的 access_token。不要修改或查询旧 oauth_tokens。
3. 准备私有临时目录和磁盘空间。原素材快照和云端原始视频存入独立 MinIO bucket `tts-erp-runninghub`；无需安装本地媒体处理工具。
4. readwrite 操作者检查账户、读取并校验官方完整工作流，或离线导入完整 API 图。启用的是不可变版本，旧批次保持原版本。当前只接受已映射的 `2111762608670990337`，plus=48GB 显存；不推断 GPU 型号，不开放任意帧率。
5. 人工安装/启动 [Worker unit](../../scripts/systemd/tts-erp-runninghub.service)，按实际部署覆盖 WorkingDirectory、EnvironmentFile、ExecStart；生产代码在 `/opt/tts-erp`，不能原样套用 HP desk 的用户目录。Worker 入口 `python -m tts_erp_v2.runninghub.worker`，`--once` 处理一个阶段后退出。API 不在 lifespan 启动队列，也不改变中间件顺序。

本次开发不执行生产迁移、生产服务重启或付费联调。真实模式只能由操作者创建 live 批次，再提交 `confirmPaid=true` 主动启动。

## 操作流程与接口

页面左侧选择服装图片和人物模板，右侧显示生成计划，下方可查看、启动、暂停或归档批次。「新建模板」位于人物模板区的标题旁。选择人物后可以逐段加入、移除和调整其就绪参考视频，至少选一段，零段时可跳转数字人素材库。页面创建真实模式的批次，启动、恢复或续跑时须确认付费，API 仍支持离线演练。

参考视频来自人物关联的素材包及其原有单条关联，同一资产只显示一次。已保存模板引用自己的视频快照。

浏览器写操作需要现有 cookie + `X-Requested-With: tts-erp`；API Key 仍用既有 Bearer/X-API-Key。会话还需 `page:runninghub`。读取 readonly，计划/批次/模板/恢复/重生成/配置更新/账户/工作流检查/提交核对均 readwrite。没有匿名入口。

| 方法与后缀 | 行为 |
| --- | --- |
| `GET /config`、`PUT /config` | 无密钥配置；workflowId/实例/concurrency 1..5/凭据引用 |
| `POST /account` | 只检查账户，不生成任务 |
| `POST /dispatch/resume` | readwrite 操作者在修复凭据/余额/工作流后以 `{confirmPaid:true}` 恢复当前凭据的新派发；保留全部在途与不确定任务的配额 |
| `POST /workflow/check` | `{graph:null}` 从官方读取；`{graph:{...}}` 离线检查并启用新版本，响应只含版本/hash/规格 |
| `GET /templates`、`POST /templates` | 人物 A/B/C 模板，按 `assetIds` 保存一段或多段不同的已挂载就绪视频；每次保存生成独立版本，列表优先展示新版 |
| `POST /plan` | 校验 `images`、`templateIds`、`single`，返回本次生成数量 `total`、完整数量 `fullTotal`、分组数及本次的归档路径；不复制素材、不生成 |
| `POST /batches` | 加 `requestId`、`mode`（默认 dry-run）、可选 `instructions`（173/174/185）；保存完整计划/素材快照/工作流版本/种子，不自动启动 |
| `GET /batches[/{id}]` | 状态计数、每组完成数、十进制费用及未知项 |
| `POST /batches/{id}/start`、`/pause`、`/resume` | JSON `{confirmPaid:false}`；live 的启动/恢复要求 true；暂停不取消已受理云端任务 |
| `POST /batches/{id}/continue` | 从 `FIRST_CLIP_READY` 继续生成同批次的所有待续跑片段；live 必须提交 `{"confirmPaid":true}`，并发或重复请求至多放行一次 |
| `POST /batches/{id}/terminate` | readwrite，以 `{"confirmTerminate":true}` 终止派发并交给 Worker 处理云端任务；返回当前批次状态，重复请求返回现状 |
| `GET /batches/{id}/jobs`、`GET /jobs/{id}` | 单任务与所有 Attempt；状态、hash、脱敏回执和费用 |
| `POST /jobs/{id}/resolve` | readwrite 操作者提供 `taskId`，或 `confirmedNotCreated:true`，二选一；必须有核对说明 `note` |
| `POST /jobs/{id}/recover` | 已知 ID 的查询/下载/后处理恢复，不创建新生成任务 |
| `POST /jobs/{id}/retry` | 仅明确失败/素材准备失败可重新安排，生成新 Attempt，保留旧 ID/费用；没有“重试所有” |
| `GET /jobs/{id}/artifacts` | raw/final 规格、hash 与短期预签名预览/下载 URL；签名 URL 不写普通日志 |
| `GET /batches/{id}/export` | 仅全部完成时开放「打包下载 ZIP」。服务器从 MinIO 读取已校验成片，在临时磁盘打包，按款式/模板/人物/原图片名和模板顺序归档 |

列表使用 limit/offset：模板最大500（默认100）、批次最大100（默认30）、任务最大500（默认100）。图片输入示例：

```json
{
  "requestId": "operator-generated-stable-request-id",
  "mode": "dry-run",
  "single": true,
  "images": [{"source":"media","assetId":"123","style":"STYLE-1","skuId":"SKU-1"}],
  "templateIds": ["template-version-id"]
}
```

`source=media` 选择全局素材库图片；`source=spu` 使用已有 SPU 图片 ID（服务端验证店铺授权），无需再次上传。`skuLabel` 可选，默认保留原图片名去扩展名；真实 skuId 与文件名独立保存。页面当前从素材库选择图片，SPU 图片可通过同一 API 输入。普通批次按每个已选模板实际包含的片段数生成，完整计划受 `RUNNINGHUB_MAX_BATCH_JOBS` 限制。同一人物同名的多个版本同时入批次时，归档目录与文件名附加版本号，避免覆盖。

`single=true` 只允许一张图和一个模板。批次保存时冻结完整计划，首段可派发，剩余任务为 `DEFERRED`，不会申请云端并发。首段成片通过校验后可在原批次预览，批次为 `FIRST_CLIP_READY`，需要单独确认才派发后续片段。续跑沿用已保存的任务、素材、顺序、种子和工作流快照。只有一段的模板直接完成。历史已保存的批次按原有任务集合继续处理，已有六段模板可直接使用。已应用 `0074_runninghub` 的环境只需更新应用和 Worker。

模板和批次创建会按对象 ETag 条件复制素材到任务 bucket，后续源库整理不破坏运行批次。每个 Attempt 在 Worker 准备阶段读取固定素材，保存 SHA256；同凭据 hash 的上传缓存保守使用20小时，明确失败的新 Attempt 会重传素材。路径清理后碰撞即报错，不覆盖或混合不同图片。

## 恢复、调度与完成语义

数据库 quota 行锁和唯一约束控制同凭据的提交预留/排队/运行/不确定窗口总计最多5个；较低配置优先，本地下载/归档另以数据库锁限2个。每轮优先恢复已有任务，多个 Worker 可并行工作。新单独 Worker 进程不是第二套应用；复用 PostgreSQL 的现有持久化模式，不引入 Redis/Celery。

create 前提交 SUBMITTING 意图，HTTP 发送一次，不透明重试。收到 taskId 立即单独提交，之后再处理 promptTips。超时/无法解析/Worker 在提交中崩溃进入 SUBMISSION_UNKNOWN，配额保留。只能管理员查平台任务列表后关联 ID 或确认未创建。提交中的15分钟 lease 过期不会重提。已受理任务轮询间隔10秒；查询错误按20..300秒退避，12次连续错误或整体1小时等待转 TRACKING_INTERRUPTED，仍保留 taskId/配额并可主动恢复。未知云状态保存并暂停新派发，不当成功。

官方 SUCCESS/FAILED 或取消成功回执可释放受理任务的云端配额。SUCCESS 后进入 DOWNLOADING/FINALIZING。查询或下载使用原 taskId；过期 URL 重新查原 ID，取不回时明确失败，不自动再生成。优先选择节点150的唯一视频输出；没有节点150时仅接受唯一无节点视频输出，节点188不当成片。多个候选报错，不再通过解码判断主视频。下载结果必须非空。

批次详情中的「终止批次」会立即停止派发，未提交任务标记为 TERMINATED，已完成成片和费用记录保留。批次在 TERMINATING 期间继续处理已提交任务。Worker 用原批次凭据查询原 taskId，若云端已完成则按查询结果结算，否则逐个调用官方 [取消任务](https://www.runninghub.cn/runninghub-api-doc-cn/api-425749015.md) `POST /task/openapi/cancel`，发送 Bearer 与 JSON `apiKey`、`taskId`。成功回执为整数 `code: 0`，允许 `data: null`。拒绝（包括 807）或响应不明时保留配额，退避后继续核对，达到上限可在单任务详情恢复跟踪。提交时尚无 taskId 的任务需管理员核对后处理。云端结果明确且在途本地处理结束后进入 TERMINATED。终止后的批次禁止恢复派发和重新生成，原任务的下载和后处理仍可恢复。已安装 0074 的环境只需同步应用与 Worker 版本。

云端输出按原始字节保存，不再在本地解码素材、探测媒体规格、裁剪、转码或生成演练视频；视频规格由云端工作流负责，本地不保证时长、分辨率、帧率或音轨。`FINALIZING` 仅执行归档完整性校验和登记，`raw` 与 `final` 记录指向同一持久对象，`spec` 为空对象；历史 raw 也可按此规则恢复归档。下载或归档失败保留对应失败状态，recover 仅恢复原任务的该阶段。只有原始视频存储和归档登记成功后 SUCCEEDED。默认 dry-run 使用冻结的参考视频走同一个 raw/final/存储链路，不联网 RunningHub，也不代表生成结果或质量验证。

费用按唯一云 taskId（含历史 Attempt）用 Decimal 汇总顶层 usage；轮询和下载链接刷新共用回执记录出口，合并实际出现的字段，避免后一次部分响应丢掉已观测值。RH币与钱包币种分开，显式null保持未知，不与taskUsageList重复相加；完整可选列表保留在脱敏诊断中，不猜测未定义结构的金额。并发限制只覆盖本功能；accountStatus 的其他活动是观察值，不是远端配额预留。

官方错误码804/813表示已运行/已排队：有taskId则继续跟踪，没有ID保留额度待核对，禁止当作失败重生成。416/812余额、802/811凭据、380/803/810工作流等配置错误会暂停该凭据所有批次的新派发，仍跟踪已受理任务；修复后由readwrite操作者主动恢复。普通云终态失败只暂停所属批次。较低并发配置优先；要提高曾降低的账户配额，需要操作者明确保存新配置（仍不能超过5）。

## 上游与依赖依据

2026-11-07 已读取官方 [账户](https://www.runninghub.cn/runninghub-api-doc-cn/api-425748943.md)、[工作流](https://www.runninghub.cn/runninghub-api-doc-cn/api-425749014.md)、[上传](https://www.runninghub.cn/runninghub-api-doc-cn/api-425749007.md)、[高级任务](https://www.runninghub.cn/runninghub-api-doc-cn/api-425749013.md)、[V2查询](https://www.runninghub.cn/runninghub-api-doc-cn/api-425767306.md)。区别：账户 body 使用 `apikey`，工作流/创建使用 `apiKey`，V2查询直接读取顶层 status/results。multipart读取fileName，完整workflow发送JSON字符串。上传有效期一天是上游说明；20小时缓存是本系统保守策略。

检索了仓库、官方 GitHub 示例和 PyPI；没有适合替代本项目持久化语义的官方 SDK。沿用已安装的 httpx>=0.27（BSD-3-Clause，[传输配置](https://www.python-httpx.org/advanced/transports/)）、SQLAlchemy>=2（MIT）、MinIO>=7.2（Apache-2.0）、HeroUI3.2.6（MIT）；不新增运行时 Python/npm 依赖。媒体只做原始字节存储与完整性校验，不依赖外部媒体处理程序，不复制用户参考脚本或单机文件队列。
