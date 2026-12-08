# 每日执行 skill / CLI 接入

客户端入口为 `python -m tts_erp_v2.publishing.daily.client_cli --help`。不启动常驻节点；每次 live action 的客户端在后台线程续租，外部动作通过每设备独立 Python 子进程或固定 Node worker 执行。

素材在发布机磁盘上，系统不保存计划：按店铺配置的目录在发布机本地扫描，发送前向服务端占位，发送后回传事实。执行入口只需注册/恢复 session → claim → 执行 → 回传；每台手机领取到的是 `publish_device` 租约，内部逐条调用 `/executor/actions/<run>/publication` 占位并执行 `publish_one`。`manifest`/`preview`/`submit` 仍保留为历史冻结批次的兼容入口，新流程不使用。每次新的 claim 使用新的 key；网络响应丢失时才以原 key 重试。已成功响应的 key 会返回原始缓存结果，不能用作下一次轮询。

## 配置与入口

环境变量 `TTS_ERP_URL` 指向 ERP 根地址（可含 `/tts` 前缀），`TTS_ERP_EXECUTOR_TOKEN` 为现有 Bearer/API 访问凭据。执行协议另受服务端 executor grant 限定资源/操作；该 grant 不收窄凭据在其他普通 API 上的角色权限。用户已延期规划/执行凭据的独立权限隔离，当前只能按实际角色保管凭据，不能宣称执行身份无法建批。除 localhost 开发实例外强制 HTTPS。凭据不放 CLI 参数、manifest 或 skill memory。

所有控制命令加 `--journal <私有本地JSON路径>`；该文件含 execution session secret 和待回传事件，应使用当前用户私有目录。它是收据和 outbox，不是业务数据库。确认后也保留历史，至少覆盖数据库备份恢复窗口；当前客户端不自动删除 journal。

```text
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> preview --manifest <offline-manifest.json> --key <preview-key>
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> submit --manifest <saved-preview-response.json> --key <submit-key>
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> register --config <runner-config> --key <stable-registration-key>
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> claim --session <id> --key <stable-claim-key>
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> execute --session <id> --action-id <id> --config <adapter-config>
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> execute --session <id> --action-id <id> --config <adapter-config> --live
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> recover --session <id> --action-id <id>
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> run --planner <planner> --runner <runner> --adapter <adapter> [--devices <serial,...>] [--once] [--print-plan]
python -m tts_erp_v2.publishing.daily.client_cli --journal <journal> export-evidence --ref <evidence-ref>
```

`run` 是本机常驻执行入口：从 planner 的设备列表推导每台机一个 execution session，并发领取、执行、回传，并把状态写进 `--status-dir`（缺省为 journal 同级 `status/`）的 `<serial>.json`。同一台机第二个 runner 被本机锁拒绝；`stop` 文件是优雅停止方式。原子命令保留给排查与单步恢复。模型会话不应在 turn 内手工循环 claim/execute：手机动作单条耗时数分钟，会话退出会中断执行。

preview/submit 使用普通 readwrite 角色授权；同一 API 凭据可能同时满足建批和 executor 请求的角色条件。宿主仍须明确区分规划入口与执行入口，执行模式只领取和回报。先保存并审阅 preview 返回的规范 manifest，再 submit；客户端移除 preview 的 serverTime/plannedCount。素材扫描的 sourceManifestHash 仅用于本地对账；权威 manifestHash 由服务端规范化后返回。两个命令的请求 ID 均在发送前持久保存，超时重用同一 key，不手写重建 HTTP 请求。

注册配置包含 `clientInstance, resources, operations, shopPks`；这些只是能力声明，必须全部属于管理员持久授权的子集，越界返回 `EXECUTOR_SCOPE_FORBIDDEN`。注册请求生成随机 sessionToken，后续 POST 通过请求体传递；GET recover 通过 `X-Daily-Session-Token` 头传递，token 不进入 URL 或输出。

手机执行者只需声明 `device:<硬件序列号>`；账号不是身份维度（一机一号由运营保证）。挂链不在本模块，执行者不声明浏览器/挂链资源。例如同一 Windows 节点处理店铺4的一台手机：

```json
{"clientInstance":"windows-daily-01","resources":["device:hardware-serial"],"shopPks":[4],"operations":["publish_device","precheck_device","publish_one","verify_submission","closeout_device","verify_human_resolution"]}
```

资源键和操作名必须与管理员 grant、冻结计划及本机 adapter 配置一致；此示例本身不会授予权限。

## Windows 节点准备

使用 `scripts/envsetup/prepare-daily-video-windows.ps1` 的 `-Mode Check|DryRun|Apply`，显式指定 `-Python <base-python.exe>`、`-VenvDirectory <私有venv>`，需要时指定 `-RepositoryRoot`。Apply 仅在指定 venv 安装仓库及固定 `uiautomator2==3.7.0`，不安装 skill、不修改 harness、不调用设备。Check/DryRun 的通过不等于已完成真机验收。

节点配置入口为 `python -m tts_erp_v2.publishing.daily.node_setup`：

```text
check --config <node-template.json> --date YYYY-MM-DD
prepare --config <node-template.json> --date YYYY-MM-DD --output <node-config-root>
prepare --config <node-template.json> --date YYYY-MM-DD --output <node-config-root> --apply
install-skill --source <repo>/skills/tiktok-daily-executor --destination <新skill目录>
install-skill --source <repo>/skills/tiktok-daily-executor --destination <新skill目录> --apply
```

prepare 默认只预览；Apply 产出 `<root>/<date>/{planner,runner,adapter,node}.json`。旧 sourceId 禁止改址，adapter 保留历史源映射以便旧动作恢复。install-skill 默认只检查，有差异拒绝覆盖；它复制独立安装包及 references，不修改现有手工发布 skill。安装完成后再由用户配置 harness 两个入口，不能仅复制 SKILL.md 后假设跨目录引用仍可读。

## 素材 manifest

`manifest --config <file> --date YYYY-MM-DD` 只读取素材，不连接 ERP/设备。配置示例：

```json
{"policyVersion":"v1","stores":[{"shopPk":4,"sources":[{"sourceId":"store4-old","directory":"D:/materials/4店/老品","allowedRoot":"D:/materials/4店"}],"accounts":[{"accountId":"account-stable-id","accountName":"shop_user","deviceSerial":"hardware-serial","enabled":true}]}]}
```

批次只做发布、核验与收尾；挂链由独立链路处理，不读取本模块的批次状态。

复用旧 batch_plan 的日期/SPU/MP4层级、两类文案文件及整 SPU 连续均分规则，但不导入手机树里会探测设备的模块。按设备去重、按设备连续均分，临时离线份额保留。每视频包含 sourceId、相对路径、SHA256、大小、文案/文案来源与计划设备。禁止把多视频总文案静默当每条文案；不能确定对应时拒绝。重复导入保持 publicationKey；素材变化保留身份并由服务器检测计划冲突。符号链接逃出源目录、缺目录、空源、缺文案均失败。

新批次冻结 `publicationMarker = #tkd<publicationKey去连字符32hex>`，追加到实际发布 caption，原文保存在 sourceCaption。预览显示含标记的完整正文；源文案包含其他视频的标记时拒绝。平台扫描只提交原始 caption、username、platformAccountId、createdAt 和完整分页证据；服务端按精确标记、提交时间窗与唯一候选裁定，不能用日期/SPU或单候选猜测归属。

## 受控 Adapter

本机可信 adapter 配置使用 `allowExecution:true`、`lockDirectory`、`actionTimeoutSeconds`（上限3600），并选择所需工具配置。API action 中的命令、脚本、工作目录或可执行路径从不被执行。

Windows 的紫鸟配置优先使用 `ziniaoExecutable=<node_modules>/@ziniao-open/cli/bin/ziniao-cli.exe`，避开旧 npm wrapper 的 `windowsHide:false` 行为。兼容配置 `ziniaoNodeScript` 接受已审核的绝对 `.js/.cjs/.mjs` 路径（例如包内 `scripts/run.js`），由当前 Node 直接运行；它与 `ziniaoExecutable` 二选一。Windows 下 `ziniaoExecutable` 仅接受 `.exe`，npm 的 `.cmd/.ps1` 包装器不能作为直接可执行文件。两种方式均不通过 shell 拼接命令。

- 手机：`legacyPhoneRoot` 指向现有手机动作树，子进程只固定导入该树的唯一对外入口 `phone_api`，不执行 API 提供的任何代码。导入后先比对 `phone_api.API_VERSION` 与本子进程的 `PHONE_API_VERSION`，不一致直接拒绝，不进入任何步骤。`phone_api` 负责适配器安装、设备 profile、无线手机的实时地址与两处许可回调；ERP 侧不再导入 `run_tk_post_win` / `publish_pipeline`，也不再替换该树的任何类方法。`node_setup check` 只读 `phone_api.py` 里的版本声明，不导入手机模块，也不维护手机模块文件清单；手机树自身缺模块时由它在导入那一刻失败，不再由节点侧清单提前拦截。子进程使用启动 CLI 的同一 Python，该环境必须同时安装 ERP 客户端与手机动作依赖；设置 legacyPhoneRoot 不会自动切换到旧虚拟环境。`sources` 映射 sourceId 到素材日期目录；建议使用含日期的 sourceId，旧批次完成前保留原映射和文件，不得把昨天的 sourceId 重新绑定今天的目录。手机树与 ERP 必须同窗口更换：新的 `phone_worker` 只认 `phone_api.py`，旧的手机树没有该文件时子进程启动即失败。
- Node：`nodeExecutable`、`ziniaoExecutable` 为本机管理员配置的完整路径；`stores` 将 shopPk 映射为 `{storeId,expectedName}`。每次 read/create/verify 前以只读 `store list --all` 实际回包 `data.items` 核对唯一 storeId、精确 storeName 和 TikTok 平台。只使用该店已打开且域名为 seller.tiktokshopglobalselling.com 的 ads-creation 页面；未打开或身份不符返回阻断，不自行打开别的店铺。平台模板固定在 worker 内部，数据以 JSON 传入；不接受任意 JS。固定前端 bundle 不兼容时停止，不能当空池。

每台手机先领取 `publish_device`（当天租约），runner 扫描本地目录后逐条向 `/executor/actions/<run>/publication` 声明 `(店铺, 设备, 视频 hash, 路径, 文案)`：服务端以 `(日期, 店铺, 视频 hash)` 占位并返回一个已租给本会话的 `publish_one` 动作，重复声明返回 `posted`/`pending` 而不新建。手机 publish_one 分成 prepare、点击前 submit、观察前 observe 许可，占有设备。原 CLI 的提交标记保护保留。发布动作报告 submitted；后续 UI 核验若给出 posted 证据，可报告 published_verified 观察，即使平台 ID 暂缺。服务端此时仍保持身份未确认，必须等精确标记扫描。

分页沿用旧 `fetch_all2.tpl.js` 已使用的 `pagination.total` 与 200 条页大小。完整性要求结束页不足 200，且去重后数量不少于各页所报 total 的最大值；兼容明确的非负整数字符串，缺元数据/截断/到达页数上限都返回未完整。测试以本地 fake module 验证，不访问浏览器。

预检读取账号列表并保存屏幕原值（`screenOriginals:{timeout,stayOn}`，Android 的显式 `null` 保存成字符串，读取失败不当成 null）。收尾先检查验证码，再恢复设置并读回、关闭 App 并查进程、返回默认 launcher 并查前台 Activity、发送单向 SLEEP 并读取电源状态；任一证据缺失都不能报告 closed_out。人工复查还要求服务端冻结的 noInFlight 证明和当前界面的明确账号，单凭无验证码页面不解除 hold。

服务端不能把 blocked/unknown 当完成。手机 UI 回执通常没有平台作品 ID，平台只读扫描仍需服务端裁定精确候选；不由本客户端选 canonical。部署前须通过真机受控验收；默认 dry-run 不触发外部进程，也不 finish 成功。

## 协议和恢复

固定前缀 `/v2/daily-video/executor`：sessions、claim、actions/{id}/heartbeat、authorize-step、events、finish。POST 都有耐久 requestId；同请求 key 同 body 重放，冲突拒绝。inputHash 为 UTF-8、排序键、无额外空格的 JSON SHA256。长动作心跳失败即停止新步骤；已在途副作用保留未知，数据库租约不能撤销它。

`ActionContext.step` 在授权后、调用工具前先 fsync started 标记；崩溃后相同步骤拒绝重做。身份包括 actionId、ownerGeneration、stepId；仅服务端明确重新排队的新 generation 可以获得新许可，历史 sequence 延续。工具返回后先保存结果再上报；网络重传复用 eventId/sequence。recover 只重传待确认 events/finish，再查询服务端；不执行工具或旧许可。

events/finish 的 evidenceRefs 指向实际写入 journal 的观察 JSON（动作、代际、inputHash、事实与 SHA256），不是仅生成一个文件名。`export-evidence` 可离线导出并验证内容哈希，不需要 API 凭据。完整原始平台 rows、手机动作返回事实均在此保存；引用不等于已把原始截图上传到 ERP。旧手机截图仍由固定版 CLI 存于其 run 目录，跨机审阅需部署流程另行配置证据归档。

跨机归档使用同一 `client_cli --journal <journal> archive-evidence --ref <引用> --output <zip>`；`--ref` 可重复，截图附件另用 `--evidence-root <批准目录> --attachments <json>`。归档只收录选定的 hash 核验回执；命中私密字段或已知 journal token 时拒绝导出，不改写原文后冒称原 hash。截图路径必须在批准目录且实际 SHA256 匹配，人工 sidecar 明确标为非原回执声明。接收方用 `client_cli verify-evidence --archive <zip>` 离线验证，不需要凭据或 journal。归档文件仍可能含业务正文和截图，必须由部署者确定私有存储、访问和保留期；复制整份 journal 不是证据交接。

子进程缺少合法结果、非零退出或超时都不是安全未执行证明。发送配置/许可前，Windows worker 先加入 kill-on-close Job，POSIX worker 使用独立进程组；退出时终止所属后代进程。Windows 容器建立失败时不执行业务。终止进程树不能撤销已发出的平台请求或手机操作，服务器仍须保持未知资源隔离直至核验。手机/店铺资源还使用本机OS锁，但绕过本客户端的工具不受该锁自动约束；切流前须完成共同资源协议接入。

验证码事件耐久保存、即时回传；服务器登记 hold/人工待办/通知。执行 CLI 不提供直接解除 hold 或调用通知 webhook 的命令；这项操作边界不等于 API 凭据已完成独立权限隔离。未知或验证码现场不执行清理；恢复后仍查询原 action。

已在隔离手机进程内替换旧音乐 sheet 的 `_restore_editor` 恢复出口：每次 back/close 前先检查验证码，发现时用专用中断跳出旧代码的广泛异常捕获并回传。该补丁不修改旧脚本文件；不能据此假定未经审查的其他旧版本清理代码也安全，版本哈希变化必须重新审核。

验收通过仓库 isolated runner 使用 MockTransport/Fake Adapter，覆盖领取回执丢失、授权拒绝、执行中续租、写后异常不重做、manifest身份/越界、固定命令与本机资源锁。真实 ADB/浏览器/投稿不是健康检查；本交付不修改线上skill或cron。

只读运维检查见 [operations.md](operations.md#只读健康检查与预检)；部署、停旧 cron、首次受控实发和回退须逐项记录 [rollout.md](rollout.md)。未完成的外部步骤保持“待人工”，不得以代码验收代替上线。
