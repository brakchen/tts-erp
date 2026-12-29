# 同款视频检索页设计

## 目标与主流程

面向已经确认一条同款视频的选品人员，在同博主候选库中继续找素材：

1. 输入作品号，服务端生成同一快照的原排序前 100 条，首屏展示前 20 条。
2. 用户勾选明确同款，提交作品号、快照高水位和确认 ID，服务端重建原榜与反馈榜，用冻结 v1.0.0 逐条动态合并出最终 100 条。
3. 首屏及后续查询共享快照；可切换原排序/冻结版、按 0.99 折叠高度近似视频、复制作品号或打开 Drive 原片总索引。

小候选池（含种子不足 101 个不同文件）返回全部原始排序，不应用反馈模型。确认项不是首屏前 20 条、种子超出快照或数据集不匹配时，请求失败并提示重新检索。

## API

`GET /v2/video-search/seed?awemeId=<作品号>&near=<bool>&datasetId=<数据集>` 与 `POST /v2/video-search/rank` 均为只读操作，要求 `readonly` tier 和 `page:video-search`。`datasetId` 默认 `sq_v1`，POST 不持久化查询或点击。

统一响应：

- `datasetId`、`author`、`throughPk`、`totalWorks`、`distinctFiles`、`candidateCount`、`nearThreshold`、`rankerVersion`、`confirmedCount`、`driveIndexUrl`。
- `items[]`：`rank`、`awemeId`、`videoPk`、`similarity`、`confirmedAllowed`、`replacedByFeedback`。

`confirmedAllowed` 仅首屏前 20 条为真；`replacedByFeedback` 标记冻结合并中由反馈榜补入的作品。作品号按字符串原样返回，相似度仅作展示，模型分数不返回也不解释为同款概率。

错误语义：无效参数 422，作品或数据集不存在 404，快照/确认冲突 409，数据库异常 503。错误文案不包含 SQL、向量或连接信息。

## 服务端组件

- `video_search.repository`：读取种子、作者和快照候选；保持 FP32、SHA-256 去重、负内积与 `video_pk` 稳定排序。
- `video_search.ranker_v1`：冻结包逐字携带 `model.json` 及校验和，实现首屏确认、直接重排、16 特征评分与严格替换规则。近似折叠沿用 seed-first、稳定 0.99 greedy 过滤。
- `api/v2/video_search.py`：参数校验、统一响应和错误映射；同步 psycog/NumPy 工作在线程池中执行，不阻塞 async event loop。
- 权限与导航：`PAGES`、migration、`route_pages`、页面 renderer 和前端 lazy loader 同源登记 `video-search`，admin/operator 默认授权。

## 页面

复用 AppShell、HeroUI、共享 Toast 和 `requestJson/pathFor`。

- 检索区只有作品号、0.99 开关和主按钮；初始说明输入 → 确认 → 生成三步。
- 首屏是 20 张可勾选结果卡，展示名次、完整作品号和种子余弦；支持全选首屏、清空、复制作品号。
- 结果区展示作者、作品数、独立文件数、候选数、快照行号和冻结版本。最终 100 条保留首屏及勾选状态，以标签标出反馈补入项。
- 原排序/冻结版切换只读取本次响应，不发请求；改变确认项后由用户显式重新应用。新作品号或近似设置变化时开启新查询并清除旧确认，防止混榜。
- Drive 链接使用后端返回的原片总索引；逐条提供作品号复制，不虚构单视频 URL。
- 加载、错误、冷却和复制结果统一 Toast。无成功响应时不把空数组描述成“没有同款”。窄屏单列、桌面多列，键盘和触屏均有明确控件名称。

## 验证

- 冻结包自检、Top-100、反馈补入、SHA 去重、稳定 tie、近似折叠、小池回退、快照和非法确认。
- HTTP tier/page 门、404/409/422/503、响应字段与同步调用不进入 async handler。
- 前端初次检索、确认/全选/清空、冻结与原榜切换、过期响应、失败重试、复制和移动布局。
- CI 全量后端与前端检查；合成页面视觉检查覆盖 390、1440、2560 宽度；生产用真实种子完成首屏和确认重排。
