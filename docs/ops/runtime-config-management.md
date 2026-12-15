# 运行配置与凭证管理

## 目的与边界

运行配置用于把可安全热更新的 JSON 下发给本服务内的调用方，例如功能开关、阈值和上游端点选择。它不是 `.env` 替代品：数据库地址、Fernet 主密钥、服务 API key 等进程启动密钥仍由 systemd 凭证或环境配置管理。

普通配置存放在 `config.runtime_config_items` / `config.runtime_config_revisions`；通用凭证存放在 `config.runtime_config_secrets`。现有 TikTok OAuth 凭证继续只能经 `tts_erp_v2.proxy.token_service` 和 `integration.credentials` 管理。

## 发布模型

- 配置键有一个可变草稿和零到多个不可变已发布 revision。
- 保存草稿和发布都必须携带 `expectedDraftVersion`，冲突返回 `409`，客户端必须重载。最终写入以条件 UPDATE 原子核对草稿版本、发布版本与活动状态；不能只依靠写入前的内存检查。发布与并发 ERP 草稿暂存互不丢更新，revision 唯一约束继续兜底。
- 页面主流程为“编辑 → 检查并发布 → 确认发布”；“暂存草稿”是中途保存选项。检查不写入，最后一次确认将候选内容直接发布为不可变 revision，不先提交中间草稿。
- 发布会创建递增版本号；历史版本绝不修改或删除。
- 恢复不是倒退版本号：`rollback` 把目标 revision 的内容复制后发布为更高的新版本。
- `GET /v2/config/runtime/snapshot` 只返回每个未归档配置项的已发布默认 payload 与 version，并以版本映射生成 ETag；支持 `If-None-Match`。
- 配置项和 secret 均为软归档：`POST .../retire` 停止使用但保留审计历史，`POST .../restore` 恢复。归档 secret 前服务会拒绝仍被活动配置或草稿引用的操作。
- 配置项归档后其引用不再阻止 secret 归档；此时再恢复配置项会被拒绝（`409`），直到被引用的 secret 重新启用。

## 页面操作与候选发布

列表、配置概览、编辑、检查、历史、新建和凭证管理分别显示。概览默认显示当前生效内容，有草稿时明确提示另有未发布草稿；Schema 默认折叠。暂存不保存发布说明，暂存成功也不会影响当前发布版本。

2026-12-03 精简：配置名称直接打开工作区，手机条目保留全部状态与更新时间且无需横移找操作。移除宣传页头及重复返回入口；查看状态保留配置选项，编辑状态底部只保留“取消编辑 / 暂存草稿 / 检查变更”，检查状态只保留“返回修改 / 确认发布”。编辑器用一个中文显示方式选择器切换代码、树形、纯文本，格式化与压缩归入工具菜单；只读内容不显示编辑工具。长段未变内容折叠，完整旧/新内容可展开。暂存草稿不能保存发布说明，因此仅说明发生变化时离开不提供“暂存并离开”。请求与错误提示复用全局 Toast，未知提交的事实核对流程保留在当前工作区。

`POST /v2/config/runtime/items/{config_key}/preview` 用于只读检查：请求包含 `expectedDraftVersion`、显式提供的 `expectedPublishedVersion`（未发布为 `null`）、对象 `payload` 和可选 `sourceRevisionVersion`。返回 `configKey`、两个当前版本、服务端判断的 `hasChanges`、只读规范化文本 `publishedText`/`candidateText` 和历史来源。未发布时 `publishedText=null`。对象键顺序和排版不构成变化，数组顺序保留，布尔与数字严格区分，非有限数字拒绝。

同一个 `/publish` 接口支持候选模式：在上述请求中添加可选 `comment`，服务端重新核对两个版本、Schema、业务约束和历史 sidecar；最终用同时包含配置键、草稿版本、发布版本和未停用状态的条件 UPDATE 原子更新指针，与 revision 一次事务提交。引用凭证仍使用与归档配对的行锁。失败不改变原草稿或发布指针。已有发布内容与候选相同时返回 `409`，不创建重复 revision。

旧客户端只发送 `expectedDraftVersion` / `comment` 时，仍发布服务器草稿，普通未知附加字段仍忽略；退役 `rollout` / `draftRollout` 请求字段明确返回 `422`。新模式不能省略 `expectedPublishedVersion`，`payload=null` 非法。旧模式若显式携带发布版本，也必须通过版本检查。

新检查/候选发布的校验错误返回 HTTP `422` 和受控 `detail.code`：`runtime_schema_invalid`、`runtime_business_invalid`、`runtime_secret_unavailable`、`runtime_source_rollout_invalid`、`runtime_number_invalid`。页面映射为可修正的静态提示，不显示原始异常或凭证。旧草稿发布保留原字符串错误契约。

页面“使用历史内容”先带入编辑，允许修复旧字段或凭证引用，再走同一检查发布出口。暂存历史工作副本前也检查来源，防止绕过历史 sidecar 护栏；原 `/rollback` API 仍保留直接重新发布语义。

页面内离开未保存编辑时可暂存、明确放弃或继续编辑；凭证明文和未创建表单不作为普通配置草稿保存。刷新/关闭使用浏览器原生离开确认，不跨刷新恢复明文。网络中断导致写入结果未知时保留输入、要求手动核对并重新检查，不自动重发。发布成功响应已确认但后续重读失败时保留成功事实，读取最新详情后才能继续编辑该项。

“暂存并离开”从历史来源预检查到保存完成期间禁止关闭弹窗、放弃或重复提交；失败原因及未知结果核对在该弹窗内展示。版本冲突时可继续编辑并核对最新内容。只读失败的“重试读取”绑定原读取/检查操作，不重放写入；更改输入或离开相关视图后清除旧重试。核对提交结果只在原配置仍处于当前工作区时刷新该配置，不能跳入此前访问的其他配置。发布成功后的临时内容展示使用服务端已检查的 `candidateText`，刷新失败不撤销成功提示或声称没有写入。

凭证新增与更新入口分开；更新锁定名称并说明对现有引用的影响。底层 PUT 仍是 upsert，页面名称检查不构成服务端只创建不覆盖保证。配置历史不会恢复凭证旧明文。

## 灰度已退役

通用灰度（rollout）曾是发布模型的一部分：有序的基点规则数组 + `subject` 分桶选择。**该能力已退役**：

- 请求体不再接受 `rollout` / `draftRollout`，响应不再返回 `draftRollout` / `publishedRollout` / `rolloutRuleIndex`，页面也不再提供灰度规则编辑器。
- `GET /v2/config/runtime/snapshot` 只返回每个未归档配置项的**已发布默认 payload 与 version**，请求按 `subject` 区分的行为已移除（遗留 `subject` 查询参数被忽略）；ETag 只由版本映射生成。
- `resolve_runtime_config()` / `select_payload()` 等通用 resolver 导出已删除，不恢复通用明文解密入口；受控业务消费者见下方 Secret 引用。
- `config.runtime_config_items.draft_rollout` 已退出 ORM 和无调用者的草稿校验参数；已有物理列、默认值及历史数据保留，未新增删除列迁移。`config.runtime_config_revisions.rollout` 仍由历史审计和读取侧安全护栏使用，不能作为无消费者字段删除。新 revision 固定写 `[]`，不执行灰度行为。
- SPU 利润劣化告警已于 2026-12-11 退役；旧配置记录保留，但不再有专用运行时消费者或校验分支。

## Secret 引用

页面/API 只接受和展示 `secret://<name>`，不会回读明文。保存 secret 时使用 `token_service.encrypt()` 加密；列表仅返回引用、截短 fingerprint 和更新时间。HTTP snapshot 同样保持引用；HTTP 端点和通用 resolver 均不返回 secret 明文。

先保存 secret，再在配置草稿或 payload 中引用它。发布时服务验证所有引用均存在且未归档；`secret://` 后必须是非空的小写名称（字母、数字、点、下划线或短横线）。

校验与归档**串行化**：发布/恢复会对被引用的 secret 行加锁，与 secret 归档所用的行锁互斥，因此任何交错顺序都不可能发布出一个指向已归档 secret 的 revision。

## 服务端使用

服务端按 `config_key` + `published_version` 直接读取已发布 revision。对外读取一律使用 snapshot 端点。

ERP 已退役 Monitor 健康告警。历史 `plugin.monitor_health.v1` 配置已无运行时消费者。

## 权限与页面

- 所有 `/v2/config/runtime/*` endpoint：`readwrite`。
- `GET /v2/pages/runtime-configs`：`readwrite`；未满足角色时由浏览器会话跳转至登录页。

页面入口为 Dashboard「运行配置」卡片及侧边栏「基础设置 → 运行配置」。

页面分为「业务配置」「拦截配置」两个页签。业务配置和凭证管理继续使用本文的草稿/发布契约；拦截规则继续使用 `/v2/intercept/configs`，保存后由插件按现有拉取时机获取，不进入运行配置 revision 或 snapshot。「数据工具 → 拦截配置」入口已合并，旧 `/v2/pages/intercept-configs` 地址在校验原权限后跳至 `runtime-configs?section=intercept`。

原 `page:runtime-configs` 与 `page:intercept-configs` 权限分别控制两个页签。容器接受任一权限且要求 readwrite；不自动授予另一页签，API 档位与删除护栏保持原约束。切换页签经完整页面导航，使用当前编辑器的未保存输入离开提示；提交中或结果未确认时禁止切换。

## 采购助手：`buy.assistant`

采购助手（独立插件仓库 `plugins/buy-assistant`，1.6.0 起）复用本页维护全团队共享的商家/货代规则。无新配置表、后端路由或迁移；只有已发布且未归档的配置会出现在 snapshot 中。

### 首次初始化

1. 在配置最完整的设备上用采购助手「导出配置」保存 JSON 备份。插件不自动上传任何业务配置，也不进行多台设备配置合并。
2. 管理员进入「基础设置 → 运行配置」，创建配置键 **`buy.assistant`**，将导出文件中的对象粘贴到 JSON payload。应同时有 `suppliers` 与 `addressRules` 两个数组；旧文件若没有地址规则，人工补入正确的 `addressRules`，不要误用空数组清空原规则。
3. 检查并确认发布。后续团队修改可在本页编辑/发布，或用1.8.0插件的手动上传入口；历史仍统一在本服务记录。首次初始化仍在 ERP 完成，插件不创建新配置键。
4. 每台设备在插件填写服务器地址和有 `readwrite` 权限的 API Key；服务器配置 Key 默认 `buy.assistant`。这是配置标识，不是鉴权凭据；连接设置仅留在本机。旧采购助手退款同步已停用。采购退款现由 1688 采集插件提供，见[页面索引](../guides/current-pages.md)。

载荷示意（不要直接发布示例商家；用实际备份替换）：

```json
{
  "suppliers": [
    {"name": "示例商家（请替换）", "blacklisted": true, "shippingTime": "48小时发货"}
  ],
  "addressRules": [
    {"forwarder": "义乌", "origins": ["义乌", "金华"]}
  ]
}
```

插件严格校验两数组、非空商家名称/货代特征、布尔黑名单、文本发货时间、文本数组 `origins`；错误不会退化成空配置覆盖。合法空数组允许发布，插件按首次绑定确认、已绑定版本优先与覆盖前备份的同一规则处理。可以在创建时提供固定 Schema，也可沿用运行配置的初始草稿推断；通用编辑器不代替插件消费者格式校验。

### 下发与恢复边界

- 插件默认勾选「使用服务器配置」。自动读取仍只用 `GET /v2/config/runtime/snapshot`；1.8.0新增明确点击的上传入口，复用 GET详情、POST preview和POST publish，不创建配置或写ERP草稿。仍要求现有readwrite鉴权，不新增端点/角色/表/迁移。
- **打开弹窗立即检查，存活期间每3秒检查，关闭停止。**没有手动拉取按钮；连接字段离开输入框自动保存，本地模式不请求。编辑、保存、请求、上传或确认时暂停轮询，不叠加；不自动上传、不由采购页面/休眠worker定时拉取。浏览器挂起可延迟。
- 已绑定服务器vN后首次修改产生本机vN+1草稿，继续修改不加号；仅点击上传才发布。服务器版本低则保留本机，服务器更高则先持久化备份再采用；同版本异内容冲突，不自动升号强传。冲突区可看两方JSON，导出备份、明确采用服务器后重新编辑。
- 首次默认启用、重新启用和切换来源仍须确认绑定，不用旧cache充当新授权；初次取消/Esc保留独立本地配置并退出模式。取消冲突采纳则保留模式/草稿。自动覆盖先备份，备份失败不应用；提供版本备份导出，无API Key。
- 手动上传只允许真实popup发起，worker固定授权HTTPS和路径，严格校验原基准+1及双方版本；ERP已有未发布草稿则提示处理，不能清掉它。上传与自动读取串行；未知提交结果先只读核对，不由定时器重发。服务器已确认成功但本机缓存失败时保留成功事实及草稿，不声称服务器发布失败。
- 取消勾选恢复独立 `suppliers`/`addressRules` 并停止请求；模式/来源/鉴权变化把未提交草稿保留为本机版本备份，不写独立本地数据。不改业务数据或凭据到对方来源；旧cache不能作为后来重新启用的覆盖授权。采购页面只在本机响应草稿/缓存变更，其它设备等发布后更新。
- 服务器配置不存在、未发布、已归档、401/403、超时、网络错误或载荷无效时，插件保留现有数据并显示失败，弹窗内后续轮询自动重试，也可切换本地。没有成功读取/确认，不得声称已使用最新服务器配置。
- 采购助手配置不包含退款记录。发布历史保留完整配置、作者/时间/说明，发布检查有当前/候选diff；没有新增任意历史两版本专门对比页面。
- 插件当前 host_permissions 只允许 `https://chen.daqiangplatform.com`，默认根路径 `/tts`；修改域名需按插件独立仓库流程修改授权并发布。

## Schema

创建配置键时可选择携带固定的 JSON Schema 子集，或省略它并由初始草稿自动推断。推断保留对象字段的已观测类型、同构数组的元素类型及 `secret://` 的 `secret-reference` 格式；对象默认不设 `required` 且允许新增字段，避免首次草稿冻结未来配置。支持 `type`、`properties`、`required`、`additionalProperties`、`items`、`enum`、`format: "secret-reference"` 和基础长度/数值约束。创建、保存草稿、发布前都会校验 payload；标记为 `secret-reference` 的字段只能接收 `secret://<name>`，Schema 创建后不可修改，以保证历史版本可解释。


## 并发写入约束

`expectedDraftVersion` 与 `expectedPublishedVersion` 分别保护草稿和发布基线，不能因页面精简而删除。发布成功会递增草稿版本并创建不可变 revision；已发布 V2 后，基于 V1 的候选检查和发布返回 409，不改变 V2。

草稿保存、发布及历史重新发布的最终写入都检查数据库中的原始版本与有效状态；两个请求即使同时通过 Python 校验，也只有匹配当前版本的写入能成功。条件不匹配返回 409，保留其他操作者已提交的数据，不自动更新版本或重放请求。

## 枚举映射 `ui.enum_map.v1`

枚举映射纳入同一草稿/发布模型，配置名称为「枚举映射」。内容为
`{"entries":[{"enumType":"order_status","enumValue":"AWAITING_SHIPMENT","labelZh":"待发货","sortOrder":0}]}`。
创建时使用 `tts_erp_v2.runtime_config.enum_map.ENUM_MAP_SCHEMA` 固定 Schema；四个字段必填，不接受额外字段，分类/原始值/标签长度上限分别为 64/128/256，排序为 0–2147483647 的整数，分类与原始值的组合必须唯一。分类不限定为现有七类。字符串按原样保存，此键中的 `secret://` 文本是普通文字，不引用或解密凭证。

运行配置工作区默认以分类表格展示该键，可搜索原始值与中文标签。概览仅显示当前发布内容；修改时编辑服务器草稿或当前发布内容。行操作「应用到草稿」仅修改浏览器工作副本，「暂存草稿」保存服务器草稿，「检查变更 → 确认发布」才生效。筛选不改变完整配置；移除映射在当前工作副本内可撤销，历史内容仍可恢复为更高版本。完整 JSON 仅供查看，未新增第二套可编辑状态。

深链接为 `/v2/pages/runtime-configs?configKey=ui.enum_map.v1`，遵循 `root_path`。独立枚举菜单和编辑器已退役；旧 `/v2/pages/enum-map` 返回 303 到该深链接，按目的地 `page:runtime-configs` 和 readwrite 检查权限。旧权限记录保留，但不会赋予整个运行配置管理权；只有旧枚举权限的自定义角色应由管理员重新安排职责。

业务读取保留 `GET /v2/config/enum-map` 的 readonly 权限和 `{分类:{原始值:中文标签}}` 结构，从该键当前已发布 revision 投影，绝不暴露草稿或其他键。缺失、从未发布、Schema/内容非法或发布指针损坏返回 503；明确停用或合法空 `entries` 返回 `{}`，页面回显原始值。新请求看到新发布版本，已打开的业务页沿用既有刷新操作。不存在旧表 fallback。旧 `/enum-map/list`、PUT `/enum-map` 与 DELETE `/enum-map/{id}` 经过现有授权（写请求包括 CSRF）后返回 410，不能继续写旧表，也不隐式创建版本。

### 一次性导入与发布顺序

无需 Alembic 或新表。人工使用 `scripts/oneoff_migrate_enum_map_runtime.py`，默认 dry-run。工具从 `config.enum_map` 按原查询顺序生成候选与源摘要，校验全部字段与读取投影；实际导入需显式 apply 与匹配的源摘要，复用现有发布事务创建 v1。重复执行仅在目标活动、无草稿、内容完全一致时报告无需变更；既有草稿、不同发布内容或停用状态均拒绝覆盖。旧表原样保留，不执行清空、删除或写回。

切换步骤：

1. 在任务分支完成隔离验证与 PR CI，合并前由运维安排准备窗口。合并 master 会自动部署，不能等代码上线后再准备 v1。
2. 运维冻结全部旧枚举写入入口（包括旧服务实例和内部写入方），保持旧只读服务可用。
3. 在生产应用机以本次已审核代码运行 dry-run，核对源摘要，再人工执行 apply；不得由 agent 执行生产数据迁移。工具的 `--help` 给出确认参数，不使用旧 `deploy_enum_i18n.sh`。
4. 比较源快照与新发布投影，包括所有分类、原始值、标签和排序；失败保留当前程序并解除冻结。
5. v1 已准备且核对通过后合并，由标准流水线同包切换前后端。验证只读映射、旧入口 410、深链接与正常草稿发布，再结束维护窗口。

配置错误优先带入历史内容并重新发布。旧表只是切换时快照，迁移后回退到读取旧表的程序包会遗漏新发布修改；不能把旧程序回退当成配置数据回滚，更不能静默覆盖新发布事实。

## 飞书通知渠道 `notification.feishu.v1`

迁移 `0110_feishu_notify_channels` 播种该键（默认空草稿，未发布）。飞书自定义机器人 webhook 按通知类型维护的 KV：键是通知类型（如 `afterSalesReasonAlert`），值是 `{"url": "https://open.feishu.cn/open-apis/bot/v2/hook/…", "signKey": "…"}`，`signKey` 仅在机器人开启「签名校验」时填。url/signKey 以明文保存在已发布配置中——运行配置的读写均要求 readwrite 角色，直接维护省去逐类型建 secret 的步骤；接入凭证类配置仍使用 secret:// 引用。读取侧校验类型键格式、字段白名单与 webhook 地址（https + `open.feishu.cn` + 自定义机器人路径，与发送侧 `validate_destination` 同一口径），配置或渠道未发布时消费者记 skipped，不算失败。

## 售后通知版本选择

`after_sales.reason_alert.v2` 只有在已发布、`enabled=true` 且 `previewOnly=false` 时接管发送。接管后未选原因组不回退至 V1。关闭或仅预览时 V1 仍按其发布配置运行。切换前检查[共同水位、试算和回退](after-sales-v2.md)。两版复用通知渠道，中文标签单独配置。

### V1 售后原因飞书通知 `after_sales.reason_alert.v1`

迁移 `0107_after_sales_reason_alert` 播种该键（默认 `enabled=false`，仅草稿，未发布）；迁移 `0110` 起 webhook 渠道移出本键，改由 `notification.feishu.v1` 的 `afterSalesReasonAlert` 类型提供。sync-worker 作业 `after_sales.reason_alert`（15 分钟）按已发布内容，把命中原因、未处理且未通知的售后案例按 (店铺, SPU, 原因码) 分组，达到阈值后发一条飞书自定义机器人文本消息并落 `after_sales.reason_alert_sends` 台账。迁移 `0111` 起，无法归因 SPU 的案例不再排除，按 (店铺, 原因码) 落入店铺级组（台账 `spu_pk` 为 NULL），阈值与日限规则相同、按店铺独立计数。

字段：`enabled`；`reasonCodes`（1–50 个原因码，与 `after_sales.cases.reason_code` 不区分大小写精确匹配）；`hitThreshold`（1–1000，同一 (SPU, 原因) 累计命中几次发一条，发完该批归档重新计数）；`maxSendsPerDay`（1–100，同一 (SPU, 原因) 每个 UTC+7 日最多发送条数）。

启用顺序：先在 `notification.feishu.v1` 草稿新增 `afterSalesReasonAlert` 类型的 `url`（需要时含 `signKey`）并发布，再编辑本键草稿填入真实原因码、`enabled=true` 并发布。未发布、`enabled=false` 或渠道类型缺失时作业记 skipped，不算失败。售后管理页标记「已处理」的案例立即退出命中计数与通知。

消息文案：店铺名取 `shops.shop_alias`（空时回退 `account_name`）；SPU 行只展示 SPU id（多语言标题过长不入正文）；原因行优先展示 `after_sales.reason_labels.v1` 收录的中文标签（不区分大小写匹配），未收录回退英文 reason_text，括号内始终带英文原因码。

## 售后原因中文转译 `after_sales.reason_labels.v1`

迁移 `0112_after_sales_reason_labels` 播种该键（草稿已带现行 reason_code → 中文标签映射，未发布）。负载为扁平 KV：键是 `after_sales.cases.reason_code` 原文（区分大小写精确匹配，生产码含大小写混合如 `_SEA` 后缀），值是售后管理页展示的中文标签。

发布后，售后管理页查询（`GET /v2/after-sales/cases`）为每个案例注入 `reasonLabelZh`，页面主行展示中文标签、次行小字展示英文 reason code；未收录的码或配置未发布时 `reasonLabelZh` 为 null，页面回退展示英文原文。转译只是展示增强：已发布负载形状异常时读取侧降级为无转译，重新发布合法草稿即恢复，不影响查询主流程。出现新 reason_code 时，在该键草稿补一条映射并发布即可。
