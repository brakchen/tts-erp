# 采购助手服务器配置

> 当前批准范围：下方「1.8.0 版本控制上传」取代旧版“永不上传/服务器只读”约束。1.6/1.7 章节保留为演进记录；当前业务版本以服务器不可变发布 revision 为唯一权威。

> 2026-12-15 更新。旧退款台账、退款连接开关及对应权限已退役。当前采购退款入口为[1688 退款核对](../../../guides/current-pages.md)。以下旧版验收记录中的退款操作仅供追溯，供应商接口和版本化配置仍独立运行。

## 历史范围与实施边界

2026-12-03 用户批准：全团队共享配置；插件增加默认勾选的“使用服务器配置”；配置键默认 `buy.assistant`，可在插件修改；业务配置只允许 ERP → 插件，任何模式下插件均不上传业务配置；本地与服务端不同时必须提示备份并在确认后覆盖；取消使用本地配置；服务端模式业务编辑区只读；ERP 统一维护配置。退款台账及其连接开关保持独立。

Change Necessity: code-change。现有导入/导出不能跨设备读取 ERP，最小变更是插件配置来源模块、GET-only background 代理和 popup/content 消费接线。ArchitectureReviewRequired: yes（来源权威与缓存边界），结论：复用现有运行配置，不新增表、迁移、后端 API 或管理页面。

## TaskStartSnapshot

- ERP：`origin/master` / `8b1857e599c93afef901a7ea07dc2b046750b860`；原 master 工作区仅有无关 `plugins/ads-data-sync` 指针差异，不动它。
- 插件：`origin/master` / `ef61ef5d026f8980c1bd7e2de125496e8de6bcff`；干净、子模块 detached HEAD。任务使用独立插件 worktree，不在 `plugins/` stage 文件。
- ERP worktree：`/home/schan/tts-erp/.worktrees/buy-assistant-server-config`；插件 worktree：`/home/schan/pi-workspace/buy-assistant-config-01a23a31`。
- 创建原因：仓库要求任务隔离，并保留主工作区与子模块现有检出。交付保留分支用于人工/PR 集成；验证和集成结束后才移除任务 worktree。

## 基线与复用

已读根 AGENTS、安全及测试指南、架构概览、`docs/ops/runtime-config-management.md`、`api/v2/config.py:runtime_config_snapshot`、插件 README、background、popup、content 与退款适配器。ERP 普通配置有已发布 revision、历史、冲突保护和运行配置页面。

- 插件读取 `GET /v2/config/runtime/snapshot`，选择 `items[configKey].payload` 及 `version`；只接受已发布、未归档项。接口使用现有 readwrite API Key，不改变角色矩阵。
- 管理员在“基础设置 → 运行配置”建立/编辑 `buy.assistant`，手动粘贴完整设备导出的 JSON 并发布。插件不提供上传或发布入口。
- 载荷只含 `suppliers`（name/blacklisted/shippingTime）与 `addressRules`（forwarder/origins）；缺失、错误类型不转换成空配置，不覆盖现有值。合法空数组允许清空，但仍需覆盖确认。
- 使用原生 `chrome.storage`、MV3 service worker fetch、HTML dialog 和 Node 内建测试，无新依赖。Chrome 官方参考：<https://developer.chrome.com/docs/extensions/reference/api/storage>、<https://developer.chrome.com/docs/extensions/develop/concepts/network-requests>。复用平台 API，无复制第三方实现/许可证变更。

## 来源与交互契约

1. 原 `suppliers`/`addressRules` 保留为独立本地配置；服务器数据存专用 cache，包含来源 URL、配置键和已发布版本，不含 API Key。content 只消费来源模块选出的有效业务配置。
2. 连接与开关使用独立本机设置；默认服务器模式、默认 `buy.assistant`，未配置时保留现有本地效果并明确提示尚未使用服务器。退款连接/退款数据不被此开关修改。
3. 用户后续选择 A（1.7.0 修订）：移除手动拉取，只在 popup 打开时立即检查并每 3 秒检查已发布配置，关闭停止。连接字段 change 后自动保存；服务器模式立即检查，本地模式不请求。编辑连接、请求进行中或确认框打开时跳过周期检查，不堆积。不同仍展示可导出当前配置的覆盖确认 dialog，只有确认才更新 cache；取消保留业务数据并退出服务器模式。默认首次启用同样须确认，不增加采购页面或常驻 worker 轮询。
4. 取消开关不发配置网络请求，立即使用独立本地配置并恢复编辑；重新勾选或更换 key 后重新读取、比较、确认，不把本地数据上传。
5. 请求失败、配置不存在/未发布/归档、非法载荷、连接变更或读取期间切到本地：保留本地与已确认缓存，不应用失败/过期结果。服务器模式只读，提示缓存或待确认状态并允许重试/切本地。
6. 对比按字段结构规范化，忽略对象键顺序，保留数组顺序。API Key 不放进业务配置、备份文件、content 页 DOM 或日志。网络请求固定 GET snapshot，拒绝不在现有 host_permissions 的地址；原退款 API 行为保持不变。

## 实施任务与验收

TDD Route: strict；mode auto；authority 为本轮已记录的风险路由；先红后绿。配置覆盖/存储/跨消费者行为需要失败测试。Node 用内建 node:test + VM 注入 Chrome mock，不新增测试依赖。

1. 写配置来源与 worker 契约测试并验证 RED：默认值、GET-only、合法/非法数据、同/异配置、拒绝覆盖、独立本地恢复、失败保留、source/key 变化、读取时关闭、凭据不入载荷。
2. 实现独立 `common/config-source.js`，小范围接入 worker、popup、content；popup 只读/备份/确认/取消/错误恢复走真实控件；插件升级 1.6.0，同步 README。
3. 浏览器回归实际 popup 及原有 popup/refund 测试页，验证导出、差异确认/取消、空配置、断网/授权错误、本地切换、退款不受影响；补 Node race/格式测试并执行语法和 diff 检查。
4. 同步 ERP 运维文档，说明初始化、key、权限、已发布版本、刷新时机及未配置状态。主仓库不提交 gitlink；分别保留明确文件的提交，交付报告注明 CI/生产/真实妙手页面未验证。

复杂度边界：不把来源状态机塞入已有 400+ 行 popup；新增模块承担数据规范化与缓存选择，popup 只组织交互。无通用同步框架、双写、自动上传、默认业务数据、灰度或 migrations。既有本地业务数据与退款路径刻意保留，各自职责不重叠。

## 实现约束与本地验证（2026-12-03）

- 设置的 `generation` 只在模式、来源或鉴权连接改变时递增；已确认 cache 必须匹配同一来源和 generation 才可使用。pull 只写 cache，不回写开关或凭据，避免最后一刻关闭模式被异步 cache 写入反向重新开启。
- 本地表单脏状态独立于防抖 timer；持久化失败及重复尝试切换时保留输入、不发送配置请求，可导出备份。请求超时覆盖 headers 与 JSON body 读取。
- `node --test common/config-source.test.cjs`：14/14 通过，含 GET-only、确认边界、旧cache重新启用、来源切换、最后一刻关闭模式、超时、原退款代理。
- `node test/run-browser.cjs`：5 页通过，服务器 popup 25 个断言；原 popup 导入/导出与退款操作、退款远程适配器、退款捕获和采购 mock 服务器/本地标记切换均通过。CDP pipe 使用真实时间，避免虚拟时间漏发原生 dialog close 事件。
- 6 个 JavaScript 文件 `node --check` 和两个 worktree 的 `git diff --check` 通过。主动 LSP 探测无已报告诊断，但 4 文件均未确认（超时/push-only），不作为类型检查通过证据。
- 上述初次本地验证使用 Chrome API/ERP 模拟响应，不等同于生产联调或 CI 全绿。后续经用户单独授权已初始化生产 `buy.assistant` v1，并完成真实 API 响应至实际 MV3 popup 的字段/交互核对；因运行环境禁止 Chrome socket，该轮仅转发真实 HTTPS 传输，原生 Chrome 联网及真实登录妙手页面仍未验证。业务配置 JSON 和凭据不入仓。

## 弹窗周期检查修订（1.7.0）

Change Necessity: code-change；ArchitectureReviewRequired: no。本轮用户明确选择仅 popup 存活时检查，复用既有来源/审批所有者，不新增同步模块、缓存、依赖、API、权限、后台常驻或生产操作。起点为插件 `a0289e2` / ERP 文档 `265d9f4c`，两独立任务 worktree 干净，沿用原任务分支。

1. 严格 TDD：先补 3000ms 定时器契约并观察缺少定时器失败，再修改 popup 调度和按钮；保留既有本地保存失败、重试、备份及退款回归。
2. 只新增一个 popup interval 和页面销毁清理；原 busy 状态覆盖网络请求和确认框，不重叠。轮询不反复播报相同状态，编辑连接时不抢焦点。本地模式零配置请求。
3. 连接字段 change 取代原按钮的保存职责，允许本地模式预先配置连接而不请求服务器。默认 key 和单向读取契约不变。
4. `server-config-test.html` 42 项断言通过；除确定性计时，还用全新 iframe 的 Chrome 原生计时验证立即检查及约 3000ms 周期，销毁后等待 3300ms 无新请求。旧写死的 510px 视口断言改为比较真实 `scrollWidth/clientWidth`，避免删除按钮后垂直滚动条消失导致误报；不改产品 CSS。
5. 最终运行 Node 契约、5 页 Chrome 回归、语法和差异检查，分别提交/推送插件与文档分支；不提交子模块指针、不合并 master、不部署或修改生产配置。正式 CI 和真实设备验收仍须单独完成。

## 1.8.0 版本控制上传（用户已批准）

### 范围、权威与任务起点

用户已批准自动拉取、手动上传、基于服务器版本的本地待上传草稿以及并发/未知结果处理，并明确要求开发。本轮不改 ERP 历史页；已有不可变发布历史及当前/候选 diff，任意两个历史版本专门对比不在本轮实现范围。不访问生产或凭据，不迁移、不合并 master。两任务分支从新 master 创建：ERP `045f85a332e4e90a41b8cbd43592ea74740cc33d` → `feature/buy-assistant-versioned-upload`（`.worktrees/buy-assistant-versioned-upload`）；插件 `132cbbbabd28d8d59e0bfa02bd5f4c07e7815c88` → `feature/versioned-upload`（`/home/schan/pi-workspace/buy-assistant-upload-01a23a31`）。共享目录的 reporting 退役 WIP、旧安装 worktree、子模块指针完全不动。

Change Necessity: code-change。旧模块禁止编辑/上传且不按版本裁决；仅更改文案不足。ArchitectureReviewRequired: yes，范围内结论为复用 config-source、MV3 worker 和现有 runtime 发布出口，不新建版本表、通用同步框架或后端路由。草稿是待提交工作副本，不是第二发布权威；独立本地模式继续使用原 suppliers/addressRules，退款不变。标准能力复用 Chrome storage/messaging/Web Locks 和 SQLAlchemy 条件 UPDATE/RETURNING（https://docs.sqlalchemy.org/en/20/orm/queryguide/dml.html），无新依赖。

### 已批准行为与失败恢复

- 弹窗存活期间立即/每3秒拉取，不自动上传；编辑中、保存中、上传/请求/确认中跳过重复操作。
- 首次接入/切换来源仍须确认绑定，旧本地没有配置版本，不能伪装成高版本。已绑定后服务器更高：先持久化覆盖前备份，再应用；备份失败不得覆盖。备份不含密钥，可导出。低服务器版本不覆盖本地，同版同内容同步，同版异内容明确冲突并保留草稿。
- 本地服务器模式首次编辑创建 basePublishedVersion+1 草稿，同一批继续修改不重复加号。待上传草稿与原独立本地数据隔离。来源/模式/鉴权变更将未提交工作副本保留到备份，不沿用旧授权。编辑允许暂时不完整，上传前严格校验。
- 上传只允许插件自身 popup 发起，worker 固定已授权 HTTPS 域名、配置键路径、GET详情/只读POST preview/POST publish；禁止调用方任意 URL/method。提交携带原基准发布版本和新读取的 draftVersion，发布成功由服务器分配版本。已有 ERP 未发布草稿时提示先处理，不默默清除它。
- 服务端发布、暂存草稿都需原子版本条件更新，版本失败409；revision唯一约束继续兜底。一事务更新指针并记录历史，回滚不留下半成品，不能只做 SELECT 后的内存比较。既有 API/envelope/权限不变。
- 同版冲突不自动升号强传；用户可查看双方内容、导出备份，明确采用服务器后重新编辑。上传失败保留输入；结果未知不由轮询重发写入，先读回核对。相同目标版本/内容只报告“已同步”，不伪称该设备一定发布成功。显式重试仍固定原基准并重新校验，不偷偷跳版本。
- 共享 storage 写入使用平台 Web Locks 串行化，最终写入前重核来源/generation与草稿标记；网络与确认期间不持 storage 锁。迟到响应/保存失败/另一 popup 编辑不得删除新草稿或重新启用模式。成功发布但本地来源改变时保留服务端成功事实，不回写设置。

### 执行任务与证据

TDD Route: strict；mode auto；authority=已记录风险路由；持久化/CAS/上传行为先观察 RED 再实现 GREEN。直接执行，不委派。

1. 后端：在现有 runtime 测试增加发布与草稿交错的真实 PostgreSQL stale-read/409/原子回滚测试；在 repository 原子条件更新中统一冲突类型，API 映射409；涵盖旧草稿发布、候选发布、rollback及归档边界。只经 `scripts/test_isolated.sh` 的独立测试库运行。
2. 插件来源/worker：先补本地版本、版本顺序、同版冲突、备份失败、保存/模式/来源竞态、手动上传、未知响应与worker权限/GET-preview-publish的失败测试；实现当前来源模块和固定代理。复用平台锁，无自制跨进程锁。
3. Popup：放开已绑定配置编辑，显示当前/待上传版本、上传/冲突采纳/备份入口；保留每3秒、连接自动保存、导入导出与退款。真实DOM浏览器覆盖编辑→上传→同步、双客户端冲突、自动高版本覆盖及备份、失败保留、模式恢复。
4. 更新插件版本1.8.0/README及本运维文档；执行Node、Chrome、语法、主动LSP、隔离后端相关回归与选择计划，检查差异、密钥/工作区范围；显式路径提交并推送两个任务分支，交付时区分本地证据、正式CI与真实设备/生产未验证范围。暂不执行正式合并或生产写入。

### 本地实现证据与保留边界（2026-12-03）

- 实际交错先证实发布会擦掉ERP后保存草稿、陈旧暂存会覆盖并发发布两个RED，初版条件UPDATE经隔离PostgreSQL相关回归62项通过。交付同步master时发现上游PR30（`972491aa`）已合入等价且更完整的CAS；**已撤去本分支重复CAS与异常别名，完整复用上游repository/workflow/API和共享OptimisticConflictError**，保留两项独立交错回归。最终PR不另改这三个生产模块，不引入第二持久化权威；已在合并后新基线重新执行隔离相关API回归，**76项通过**（含上游双线程竞争/停用及本分支两种交错），ruff与生产undefined-names通过。
- Node29项、6页Chrome通过：原轮询42断言（原生间隔约3秒）、上传35断言、导入导出、退款及采购页面标记回归。另观察并修复迟到storage读取抢掉新输入、409核对吞掉ERP草稿原因、服务器已确认发布却因本机缓存失败被报失败的RED。
- 真实Chrome155加载1.8.0 MV3，验证worker importScripts/Web Locks、真实popup→runtime→固定GET/preview/publish→真实storage、双版本请求及非popup发送者403。该探针用TEST载荷在网络发出前拦截全部3个响应，**不是生产HTTPS/真实ERP联调证据**。
- 6份JS语法、变更Python的ruff、生产树undefined-names与diff检查通过。主动LSP未声称全绿：既有测试前缀仍有10项可空记录诊断，插件有原有alert及风格提示，部分文件检查未确认；新增race测试已显式断言记录非空。原测试前缀与起点完全一致。
- 复杂度保留理由：独立本地模式是用户明确要求的离线/退出模式；本机备份是未发布工作副本，不替代服务器不可变历史。候选/旧草稿发布均走同一CAS出口，后台与popup复用同一normalize/上传校验。无新依赖、API、迁移、历史对比页面或轮询所有者。
- 正式CI以PR checks为准；正常用户主机的原生HTTPS、真实登录妙手及生产上传尚未验收。仅交付任务分支/PR，不授权合并、部署或生产配置写入。
