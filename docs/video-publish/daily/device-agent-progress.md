# 安卓设备助手 1.0 · feature/astra
## T01 PASS 本地基线 be37aaee84ff2e8ebec113a71a988d8e929f8847
仅新增本文件。工作树初始干净，未引入凭证。head 0121_after_sales_events。无 schema、旧数据、权限或生成物变化。CI bridge/backend 保持原样。
旧 scripts/envsetup/build-device-bridge-package.ps1 参数 OutputDirectory Version SkipAdb PlatformToolsZip。/v2/daily-video 下 GET/PUT device-bindings 与 POST batch-delete 属 daily-video-devices，POST device-presence、device-control/session 及 /{session_id}/heartbeat、release、token 属 daily-video。两页最低 readwrite，保留 cookie CSRF 和 API key 路径。
E01 部分。交付包 python -B check.py 7 通过。tools/device_bridge 下 go vet ./...、go test -count=1 ./... 一包通过，amd64 Windows go build -trimpath -ldflags "-s -w -H=windowsgui" -o "$env:TEMP/astra-bridge.exe" . 和 Linux go build -o "$env:TEMP/astra-bridge-linux" . 均成功。cmd/agent 和 agentctl 尚不存在。
WSL ~/astra-be37 同 SHA 归档，PG_DOCKER='' bash scripts/test_isolated.sh fast tests/publishing_daily/test_device_{presence,control,bindings}.py tests/api/test_{runtime_config,middleware}.py 全部通过（66，~/astra-test.log）。未做真实重连或远端 CI。下一卡 T02。

## T02 WAIT-HW · 基线 T01 af865b20
scripts/probe_agent_adb.ps1（pwsh 7.3+）默认 Check，直读已有监听器，不启停 ADB，不复制密钥。./scripts/smoke_agent_adb.ps1 五种模拟通过，-DryRun 通过，桌面 Check 5037 incomplete，授权数 0。T01 Go 命令复跑通过（go test ./...）。未改变旧包。
E09 待在授权 Windows 实验机以桌面与服务身份分别执行 -Check，现场比对 Account、Owner、Port，注销、冷启动未登录时重测，确认同两台已授权手机和 runner 连续性。账户名不入仓。下一卡 T03。

## T03 WAIT-HW · 基线 a602a195
tools/device_bridge/lab_test.go 仅测试。沿用 Genymobile scrcpy-server 3.3.3 SHA256 7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0 与网页 AdbScrcpyOptionsLatest、WebCodecsVideoDecoder（audio false，maxSize 1024，4 Mbps）。T01 Go 命令通过（go test ./...）。六组合成向量覆盖参数、关键、增量、截断、负时间戳、类型错配，空来源与 B 均拒绝。仅模拟报文，不扩展客户接口。
E12 待授权实验机 A/B 合成页面，用 Go 固定 A 读取锁定版本实际 SPS/PPS、IDR 和首帧时间，验证 WebCodecs 解码、旋转尺寸、返回键、拔 A 后不转 B。未接真机采集，T26/T27 不得据此宣告通过。下一卡 T04。

## T04 PASS 本地 · T03 cf4f4af4
alembic/versions/0122_device_agents.py、tts_erp_v2/db/models/{device_agents,__init__}.py、tests/device_agents/test_schema.py。新增主机、店铺范围、观测、配对四表。无回填、权限或 API 变化。旧路径无需切换，回退应用保留表。
WSL ~/astra-be37，PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra fast tests/device_agents tests/publishing_daily/test_device_{presence,control,bindings}.py，35 通过（~/astra4.log）。独立模板建库，另在事务独立 schema 重放升级并检查旧绑定；验证同串跨节点、重复、状态及负序号。Ruff 已检查。远端 CI 未运行。
用户补充覆盖 01 USB 限制。T02/T03/T16/T19/T22/T23/T26 须同时支持 USB 和明确授权的 Wi-Fi ADB（默认 5555），同机两链路按硬件 serial 去重，地址不得充当绑定主键。Windows 两个 ADB Interface，5037 仅一条 offline。待补真机。下一卡 T05。

## T05 PASS 本地 · T04 a820c626
0123_device_routes 增量迁移，models/device_routes.py、__init__.py、publishing_daily.py，tests/device_agents/test_routes.py。凭证部分唯一索引、请求、路由、策略、版本、回执、票和事件；旧租约只加四个可空字段。无权限和接口变更。前进式回退关闭新入口，保留表和审计，授权确认后恢复旧路径。
WSL 首次 PostgreSQL 启动未就绪，重试 PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/publishing_daily/test_device_{presence,control,bindings}.py 36 通过（~/astra5.log）。含并发连接竞争同一路由、重复凭证、两版历史和旧租约。Ruff 检查通过。下一卡 T06，依赖 T04/T05。CI 未跑。

## T06 PASS 本地 · T05 6c4e775d · feature/astra
app.py、access/_policy.py、accounts/route_pages.py、api/v2/device_agents.py 和 docs/api/_generated/endpoints.md 登记 POST /v2/device-agents/enrollments。限 admin cookie + page:daily-video-devices + CSRF，按实例管理员权限逐店校验。假定同名且授权店铺集合相同即同一授权，再次签发令旧未用码过期。仅返回一次 192 位随机码，存 device-enrollment:v1: 前缀摘要。无表改动。
E02/E03 部分。tests/device_agents/test_enrollments.py 先红后绿。WSL ~/astra-be37，PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/api/test_middleware.py tests/access/test_policy.py tests/access/test_route_page_coverage.py 38 通过（~/astra6.log），ruff check、scripts/dump_api_contract.py --check 通过。未跑远端 CI。origin/master 新增 0122_finance_page 与本分支分叉，集成前必须协调迁移链并重生成契约，未合并。下一卡 T07。

## T07 PASS 本地 · T06 81785bc5
tts_erp_v2/device_agents/{app,auth,enroll,__init__}.py、tests/device_agents/test_auth.py、tests/api/test_device_agent_boundary.py、device-agent-api.md。独立入口默认禁用，锁行兑换及同请求重取，凭证哈希校验。限速暂定每分钟 IP 30、码 10、节点 180，单 worker。无 ERP OpenAPI 或迁移变化。
E02/E03 部分。WSL PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/api/test_device_agent_boundary.py tests/api/test_middleware.py tests/access/test_policy.py tests/access/test_route_page_coverage.py 42 通过（~/astra7.log），含真实并发事务、摘要拒绝、过期、Cookie、限流与 413。Ruff 通过。未联调反代和远程 CI。下一卡 T08。

## T08 PASS 本地 · T07 d3c46c5e
device_agents/{boots,app}.py、api/v2/device_agents.py、access/_policy.py、accounts/route_pages.py、tests/device_agents/test_lifecycle.py、API 说明和 endpoints.md。主机行锁分配代次，重试不激活旧代；事务换证、吊销、通道清理与事件。ERP 新管理前缀只允许管理员，未触碰旧远控。
E02/E03 同 T07 命令 44 通过（~/astra8final.log），含过期、并发、丢响应、重复吊销、带 If-None-Match 的已撤销请求 403。Ruff 和契约 --check 通过。T13 再以真实配置 ETag 验证，网关断开待 T29–32。下一卡 T09。

## T09 PASS 本地 · T08 db17715c
device_agents/{app,heartbeat}.py、tests/device_agents/test_heartbeat.py、device-agent-api.md。先校验整批再鉴权锁主机，按代次序号更新，last_reply_json 保存响应和失败码。未写旧表、未改 ERP 路由。T12 接入发布源重算，当前读取策略目标版本。
E04/E05 部分。交付包 python -B check.py 7 通过，Ruff 通过，WSL 同 T07 命令加 tests/publishing_daily/test_device_presence.py 48 通过（~/astra9final.log）。两节点、空、失败保留观测、重放、乱序、超量、地址拒绝通过。89/90 秒待状态读取验证。下一卡 T10。

## T10 PASS 本地 · T09 59740150
device_agents/{routes,heartbeat}.py、api/v2/device_agents.py、access/_policy.py、accounts/route_pages.py、tests/device_agents/test_approval.py、API 说明和 endpoints.md。管理分页与详情、显式批准、冲突交集和提交后独立事务标记。详情补充 bindingVersion 供版本校验。回退旧路由仍需独立受控运维。未联调 UI。
E03/E05/E06/E13 部分。WSL 同 T07 加 tests/publishing_daily/test_device_{presence,control,bindings}.py，80 通过（~/astra10final.log），含 89/90 和 29/30 边界、越界隔离、冲突、占用、旧版本与移机。Ruff、契约 --check 通过。下一卡 T11。

## T11 PASS 本地 · T10 e12a869d
api/v2/daily_video.py、publishing/daily/{service,repository,device_control}.py、device_agents/readiness.py、tests/device_agents/test_readiness.py。GET /v2/daily-video/device-bindings 保留原字段，增加 transport、routeState、主机和网关状态、canControl、controlReason、canForce。仅匹配范围且有控制权限返回节点信息。旧路由继续用 presence_wire，新路由在 T28 接入前拒发旧票，force 不绕过。
E01/E05/E13 部分。同 T10 命令 81 通过（~/astra11final.log），100 行查询 ≤14，含离线禁回退、状态与禁控优先级；交付包 check.py 7 通过，Ruff 通过。T12 需校验实时配置源。下一卡 T12。

## T12 PASS 本地 · T11 8337489f
runtime_config/{validation,repository}.py、api/v2/{config,device_agents}.py、device_agents/{policy,heartbeat,readiness}.py、tests/api/test_device_policy.py、tests/device_agents/test_readiness.py、首份 draft JSON、接口说明和生成物。复用配置中心创建/发布/回滚。首份草稿仅在隔离库创建，未变更生产。发布事务标记不可用并发事件，按主机锁物化，旧分发不覆盖。
E07/E08 服务端部分。同 T10 增加 tests/api/test_device_policy.py tests/api/test_runtime_config.py 共 93 通过（~/astra12final.log），含并发、同版换模板、归档恢复、回滚。Ruff、契约 --check 通过。下一卡 T13。

## T13 PASS 本地 · T12 f2334a31
device_agents/{app,config,routes}.py、tests/device_agents/test_config.py、device-agent-api.md。单节点 GET、条件请求、回执去重、历史隔离、管理端 lastAppliedAt。未挂 ERP 公共路由，无迁移。E07/E08 服务器部分。
交付包 check.py 7 通过。WSL ~/astra-be37，PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/publishing_daily/test_device_presence.py tests/publishing_daily/test_device_control.py tests/publishing_daily/test_device_bindings.py tests/api/test_device_agent_boundary.py tests/api/test_device_policy.py tests/api/test_runtime_config.py tests/api/test_middleware.py tests/access/test_policy.py tests/access/test_route_page_coverage.py 94 通过（~/astra13final.log）。Ruff 通过。未验实际调度，T17–18 必须接入。下一卡 T14 基于 T01。主线迁移分叉未整合，未合并、发布或运行远端 CI。

## T14 PASS 本地 · T13 ffa040eb，依赖 T01 af865b20
tools/device_bridge/{presence.go,go.mod,internal/adb,internal/agent,cmd/agent}、ci.yml。独立命令、共享可取消 ADB 查询、系统文件锁、context 和 HTTP 超时、slog；沿用 x/sys v0.13.0。Windows 本机重复启动、无密钥等待、取消 TLS HTTP 与释放锁通过。根包旧入口不变。
在 tools/device_bridge 运行 go vet ./...、go test -count=1 ./...、go test ./...，根包和内核通过。T01 Windows 根构建，GOOS=windows、linux GOARCH=amd64 go build -o 相应临时路径 ./cmd/agent 均通过。未实跑 Linux，远端 CI 未跑。下一卡 T15。

## T15 PASS 本地 · T14 aa3c5509
tools/device_bridge/cmd/agent、internal/{agent/runtime,credential,enroll,erp}。先落盘再兑换；Windows 当前身份 DPAPI，Linux 权限和属主检查。保留 /tts、禁重定向，响应丢失重试，临时换证双凭证探测，重启沿用安装身份，明确吊销后须管理员重新配对（新身份需重新批准路由）。注册操作由 T19 接本机管理。
T14 vet/test 和双平台构建通过；go test -c GOOS=linux 后 WSL 执行 credential、enroll、agent 三包 5 项通过。模拟 TLS，未验真实服务账户 DPAPI、ACL 和生产网络。下一卡 T16，需双链路。

## T16 PASS 模拟 · T15 ffc5b7cd
internal/adb/{list,scan,scan_test}.go、internal/agent/{report,report_test,runtime}.go。USB 和 Wi-Fi 5555 同时枚举，无线通过限定 transport 读取 ro.serialno 去重，优先在线 USB。自动连接仅限本机管理员列出的内网 IPv4 默认端口，不扫描网段。未能确认硬件身份的离线无线地址不绑定。按白名单全量上报，单在途、秒级合并、失败时只传未知原因，退避后取最新状态。local.dat 由 T19 管理。
E04/E05 模拟双路径、两台→空→失败、429、未纳管过滤、格式损坏。T14 vet/test、双平台构建通过，交付包 check.py 7 通过。5037 仍仅 offline，真机待验证。下一卡 T17。

## T17 PASS 模拟 · T16 2ffc4014
internal/agentconfig/{pull,pull_test}.go、internal/agent/{runtime,connected_test}.go。移植单节点解析与验收，启动、周期、心跳提示、手动及推送共用容量一的 Trigger；手动入口与信令待 T19/T29。无全量快照路径。首次无缓存 304 强制重拉一次，失败不前推，429 延迟。
交付包 check.py 7 通过，T14 vet/test 和三构建通过。TLS 实际 connected 循环发 GET /tts/v2/device-agents/me/config，100 并发触发合并、冲突和降级拒绝。下一卡 T18 接完整应用、缓存和回执。

## T18 PASS 模拟 · T17 1c0df5e9
internal/agent/{delivery,delivery_test,runtime,connected_test}.go。按基址和主机隔离原子缓存，重启先恢复采集，在线核对及回执确认后才允许远控。本地暂停、断连钩子由 T19 和流组件接线。配置 GET、实际调度、POST config-acks 与心跳版本通过模拟 TLS 验证。
E07/E08 假时钟发送时间 0、30、46、61 秒（31 秒切换），磁盘满、准备失败、同版恢复、回执丢失重启同请求重发、归档和缓存隔离通过。T14 vet/test、三构建、交付包 check.py 7 项通过。未与真实 ERP 联调，T25 仍需端到端。下一卡 T19。真机 T02、T03 仍 WAIT-HW。

## T19 PASS 本地模拟 · T18 c1397ad9
cmd/agentctl、internal/localapi、internal/agent/{controller,controller_test,report,runtime}.go、internal/enroll/manager.go、go.mod/sum、CI 增 Linux CLI。Windows 复用 https://github.com/Microsoft/go-winio v0.6.2（MIT，兼容 Go 1.24，拒绝远程连接），组 TtsDeviceAgentUsers 与管理员，管道客户端身份校验。Linux 0660 套接字由服务组控制，SO_PEERCRED 验 root。写入版本化，注册和设备参数用 stdin，移除先触发停止再唤醒快照。日志仅含受控本地事件，诊断固定文件。ADB 目录仅允许随包 platform-tools，查询使用本机端口，不重启共享 ADB。
T14 vet/test 和三构建加 GOOS=linux GOARCH=amd64 go build -o 临时文件 ./cmd/agentctl 均通过。Windows 实际临时管道取身份和非法写测试，WSL 交叉编译测试二进制 localapi、agent、adb、agentconfig 12 项通过。真实安装账户矩阵、服务断开及活动流停止仍待验证。下一卡 T20 软件部分，T02 真机门未过。

## T20 WAIT-HW · T19 df3e2993，T02 待真机
cmd/agent、internal/service、internal/agent/{controller,runtime}.go、internal/localapi/pipe_windows.go 和 scripts/envsetup/install-device-agent.ps1。SCM 自动启动、服务虚拟账户与 ACL、恢复间隔 10/30/60 秒、15 秒停止超时，旧任务不动。
E09/E10 模拟 SCM Stop/Shutdown、异常返回通过。T19 vet/test 与四构建通过。pwsh -File scripts/envsetup/install-device-agent.ps1 -Mode Check 返回 1（AGENT_NOT_INSTALLED、SERVICE_MISSING、DATA_MISSING），-DryRun 返回 0。未 Apply、重启或修改系统。待干净 Windows 验 DPAPI、断网冷启、服务身份双机、主动停服与崩溃恢复。下一卡 T21 软件部分。

## T21 WAIT-HW · T20 da0cdefa
cmd/tray、internal/tray、go.mod/sum、ci.yml、install-device-agent.ps1。独立会话互斥体、通知区、重建、窗口收起和双击、登录启动、运行时修复提示。仅允许内嵌页面，禁用外部导航和新窗口。复用 https://github.com/wailsapp/go-webview2 v1.0.23（MIT，edge 封装，生成的 webview2 包在 Go 1.27 初始化失败，改用相同 ABI 的导航事件），https://github.com/lxn/win a377121e959e（BSD）及 x/sys v0.27.0。
TTS_AGENT_TRAY_SMOKE=1 go test -timeout 20s -v ./internal/tray 本机真实隐藏 WebView2 初始化和状态优先级通过。DryRun 通过，T19 命令另加 Windows GUI ./cmd/tray 构建通过。未实测登录、Explorer 重启、签名、托盘跨会话和真实服务。下一卡 T22。

## T22 WAIT-HW · feature/astra · T21 49df3a39
internal/tray/{index.html,check_ui.py}、internal/agent/{controller,controller_test,delivery,runtime}.go。接入本机服务并持久化最近服务器回执。go vet ./...、TTS_AGENT_TRAY_SMOKE=1 go test -count=1 ./...、T21 五构建通过。python internal/tray/check_ui.py 在 Edge 模拟 100/125/150% 通过，覆盖键盘、策略锁定、待授权、冲突、拒绝、离线、空表。Go 测试覆盖本地越权拒绝。尚待安装服务后真机双通道、重开、系统 DPI 和远控中断验证。下一卡 T23。

## T23 WAIT-HW · feature/astra · T22 72f706b6
.gitattributes、tools/device_bridge/deploy、scripts/envsetup/install-device-agent.sh，复用 T19 agentctl。go vet ./...、go test -count=1 ./...、T21 五构建通过。WSL bash -n、dry-run 成功，check 如期报未安装。隔离挂载 bash tools/device_bridge/deploy/check-headless.sh <agent> <agentctl> 实跑无 DISPLAY、非 root、未授权用户拒绝、强杀后手动重启保留暂停、SIGTERM 通过。模拟 systemctl 和账户后二次安装、检查和移除保留身份通过。未在宿主安装。待干净 VM 验 systemd 实际拉起、重启和 USB 授权。下一卡 T24。

## T24 PASS · feature/astra · T23 5078ca5d
frontend/src/pages/daily-video-devices/{index,index.test,AgentsPanel}.tsx、api.ts 和 frontend/scripts/check-agents-mobile.py。客户机分页、详情、配对、审批移机和撤销。npm ci 后 npm run typecheck、npm run test:unit（88 文件 949 通过，含设备页 10 项）、npm run build 通过（分包大小提示）。python scripts/check-agents-mobile.py 用 Edge 375×812 模拟触控检查七步无溢出。管理员、只读、跨店、冲突、超时、空态、一次性码、原绑定增停删均为模拟 API，未接生产。下一卡 T25。

## T25 PASS · feature/astra · T24 4cdbde1d
frontend/src/pages/daily-video-devices、tests/device_agents/test_policy_loop.py、internal/agent/policy_loop_test.go、device-agent-policy-loop.md。已接模板指派、配置入口、回执和禁用原因。npm run typecheck、npm run build、npm run test:unit（88 文件 950 项）、python scripts/check-agents-mobile.py、go vet ./...、go test -count=1 ./...、T21 五构建通过。隔离 fast 参数及脱敏结果见同目录 device-agent-policy-loop.md，95 项通过。两 Go 进程模拟时钟及设备，ASGI 和数据库实际写回。未验证真实公网或真机。下一卡 T26。

## T26 WAIT-HW · feature/astra · T25 c44d7f9f
tools/device_bridge/{config,fetch_server}.go、go.mod/sum、internal/control。复用锁定 scrcpy 3.3.3 及 T03 哈希，按 https://github.com/Genymobile/scrcpy/blob/v3.3.3/doc/develop.md 协议固定 transport ID；SPS 用 https://github.com/bluenviron/mediacommon v2.4.3（MIT）。go vet ./...、go test -count=1 ./...、T21 五构建通过。FFmpeg libx264 合成横竖屏 640×360、360×640，异常长度、截断、参数切换、USB/Wi-Fi 目标替换及断开清理模拟通过。adb devices -l 仍仅一条 offline。未实测推送与自动清理、首帧、旋转、连续播放和双机拔线。下一卡 T27。

## T27 WAIT-HW · feature/astra · T26 9ccca9a8
internal/control/{session,input,input_test}.go、internal/agent/{stream,stream_test,runtime,controller}.go、internal/tray/index.html。输入格式参照 https://github.com/Genymobile/scrcpy/blob/v3.3.3/app/src/control_msg.c 。go vet ./...、go test -count=1 ./... 和 T21 五构建通过。模拟锁定会话、三按键白名单、单指坐标、旋转取消、关闭丢弃、超时不可续活及六类终止。未验证 A/B 真机触控与物理拔线。下一卡 T28。

## T28 PASS · feature/astra · T27 15b992e7
publishing/daily/device_control.py、device_agents/tickets.py、tests/device_agents/test_readiness.py、device-agent-leases.md。三入口加锁、单次摘要票、续租续票复查、过期与迟到释放拒绝、事务提交后可见的抢占事件。复用既有 daily_video.call 和权限，无 schema 变更。python -B check.py 7 通过、dump_api_contract.py --check 一致、ruff check 通过。scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast 使用 T25 联调记录相同完整参数，95 通过，含旧桥接、强抢、hold、授权和代次。未连真实网关。下一卡 T29。

## T29 PASS · feature/astra · T28 b4361346
device_agents/{gateway,app}.py、tests/device_agents/test_gateway.py、internal/channel、internal/agent/{runtime,controller}.go 和 internal/enroll/manager.go。单实例持有信令表，独立 Bearer、连接 ID 条件清理、配置提示与 WSS 重连。隔离 fast 同 T25 完整参数，96 通过。首次并发共用测试事务导致跨节点检查失败，测试夹具串行化单连接并保护断线清理，复跑两次通过，含新 ASGI 实例重连。Go 本地 TLS 模拟重连及 go vet ./...、go test -count=1 ./... 和 T21 五构建通过。未测公网和宿主崩溃，异常退出健康陈旧最多 30 秒。下一卡 T30。

## T30 PASS 模拟 · feature/astra · T29 cc955596
device_agents/{relay,gateway,app}.py、tests/device_agents/{test_gateway,test_readiness}.py、internal/channel、internal/agent/runtime.go。单实例双端流、严格 Origin 与 Host、8 KiB 输入、4 MiB 单帧及 8 MiB 队列、心跳续租、事件水位和批量权限复查、短断线清理。TTS_ERP_DEVICE_AGENT_ORIGINS 为逗号分隔的 HTTPS Origin 白名单。隔离 fast 同 T25 完整参数 98 通过，含同时换票、中途断线、错误绑定、迟到流、越权输入、队列过载。Go TLS 假设备双向流及 go vet ./...、go test -count=1 ./...、T21 五构建通过。未接真实手机与公网。下一卡 T31。

## T31 WAIT-HW · feature/astra · T30 c4d763f0
frontend/src/shared/device-control/{AgentStream.ts,AgentStream.test.tsx,DeviceControlDialog.tsx,websocket-adb.ts}、daily-video-devices/{contracts.ts,index.tsx} 和 scripts/check-agent-playback.py。Agent WSS 首帧认证、WebCodecs、触控与三键、退避换票、终止码和 pagehide 释放。旧 Tango 路径保留。npm run typecheck、npm run build、npm run test:unit（89 文件 952 项）通过，最终关闭逻辑另复跑 src/shared/device-control 7 项通过。python scripts/check-agent-playback.py 在 Edge 触控视口实际解码 FFmpeg 合成横竖屏、中心触控、释放通过。未测真机长播、物理拔线和公网。下一卡 T32。

## T32 WAIT-HW · feature/astra · T31 1b72d8ea
tests/device_agents/{test_gateway,test_matrix}.py、frontend/src/pages/daily-video/index.test.tsx、frontend/scripts/check-agent-playback.py。隔离 fast 同 T25 完整参数，在 fast 后加 -s；首轮测试事务竞争与 UUID 类型错误修正后重跑，无失败。go vet ./...、go test -count=1 ./...、T21 五构建、npm run typecheck、npm run build、npm run test:unit 89 文件 954 项通过。
E12–14 模拟时间线（2026-12-15 18:06，变更发起到浏览器关闭，单位秒）A1 暂停 4003/0.472 → 单机禁用 4003/0.465 → 拔线 4004/0.468 → 绑定停用 4003/0.470 → 强抢 4001/0.464 → 撤销 4003/0.461。每次独立重申请，拒绝旧释放，强抢后可按新身份释放。B1 同时在线，逐次核对六个 home 序号，未收到 A1 的 back。A2、B2 无租约。网关新实例更换 ID，旧节点过期拒绝。每日发布事件/资源入口测试、设备页 python scripts/check-agent-playback.py 返回键与旋转通过。合成截图保存在工作区 outputs/astra-evidence/E12-synthetic-{640x360,360x640}.png。
真机栏：adb devices -l 仅一条 offline。未做两主机四手机、真机断网、网关进程崩溃、生产发布。下一卡 T33。

## T33 WAIT-HW · feature/astra · T32 8f39a0f8
scripts/envsetup/{build-device-agent-package.ps1,install-device-agent.sh}、deploy/{setup.ps1,PACKAGE.md,check-headless.sh}、internal/agent/{adb_start,runtime}.go 和 ci.yml。保留旧包。pwsh -File scripts/envsetup/build-device-agent-package.ps1 -Offline -OutputDirectory <T33> -CacheDirectory <cache>，含中文空格路径。开发包在工作区 outputs/astra-evidence/开发 包/T33，Windows c9b38f5c9109f3799f33f0cc8cd8b22216027148840049453c83d2df6477d62e，Linux 95febef2fc1ffd33bdc60ec2afdea1b8ebeeb113df5b846dea9e8d9214d26d97。ADB 37.0.3，scrcpy 3.3.3，离线许可随包。Windows 需 pwsh 7.2+ 与 WebView2，缺运行时提示离线安装。
解压后 Windows/Linux 两端开发模式 DryRun 通过，默认未签名拒绝（1/2），离线缺件拒绝（1）。WSL 隔离挂载模拟重装、注入重启失败恢复 PREVIOUS_RESTORED，卸载保留身份。go vet ./...、go test -count=1 ./...、T21 五构建通过。仅开发包，未安装宿主，未验正式签名、全新 VM、真实 SCM/systemd、升级和 ADB 冷启动。下一卡 T34。

## T34 WAIT-HW · feature/astra · T33 3fd66490 · CI 待验 WAIT-CI
基线 be37aaee。tools/device_bridge/deploy/{tts-device-gateway.service,nginx-device-gateway.conf}.example、tts_erp_v2/device_agents/app.py、tts_erp_v2/publishing/daily/device_control.py、tests/device_agents/test_pilot.py、docs/api/device-agents.md 和本目录 operations、device-control、device-agent-pilot、进度。网关默认关闭，新增回环探针和匿名计数。首轮显式回退失败 DEVICE_CONTROL_OCCUPIED，缺网关地址时写租约过早，改为先校验地址再占用或抢占。

隔离 WSL 原生副本，Linux loop.test 来自 T25。重跑 101 项通过，临时数据库清理成功。覆盖 schema、权限、旧租约、策略、WS、两节点重连与显式回退。实际参数如下。

~~~bash
ASTRA_LOOP_BIN=$PWD/loop.test PG_DOCKER= bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/publishing_daily/test_device_presence.py tests/publishing_daily/test_device_control.py tests/publishing_daily/test_device_bindings.py tests/api/test_device_agent_boundary.py tests/api/test_device_policy.py tests/api/test_runtime_config.py tests/api/test_middleware.py tests/access/test_policy.py tests/access/test_route_page_coverage.py
.venv/bin/python scripts/dump_api_contract.py --check
ruff check tts_erp_v2/device_agents/app.py tests/device_agents/test_pilot.py
~~~

生成物与 Ruff 通过。tools/device_bridge 的 go vet ./...、go test -count=1 ./... 与 T21 五构建通过。frontend 的 npm run typecheck、npm run build、npm run test:unit 通过（89 文件 954 项）。Edge 基于 scripts/check-agents-mobile.py 通过 stdin 临时替换宽度 390/1366/1920，桌面改 click，七步无横向溢出。Get-FileHash 复核两份 T33 开发包一致。WSL 解包 nginx-core 1.18.0，nginx -t 使用临时证书，443 无权限后改 127.0.0.1:24443 通过（默认日志目录缺失告警）。systemd-analyze verify 样例部署路径未安装，临时替换为隔离副本路径后无该单元诊断，未实际启动。

E12–16 模拟与缺项见[试点表](device-agent-pilot.md)。adb devices -l 仍仅一条 offline。未做双主机物理断网、四机真控、干净虚机、正式签名、24 小时、远端 CI、真实部署或合并。下一卡无。后续补 WAIT 项，集成前协调 0122_finance_page 并行迁移并复测。T34 实际 SHA 由 git log -1 --format=%H -- tests/device_agents/test_pilot.py 查询，外部交接文件同步记录。

## T16 补验 IPv6 · feature/astra · 基线 47db062c · WAIT-HW
internal/adb/scan.go 与 scan_test.go，支持私有 IPv6 与带本机数字接口索引的链路本地地址，限 5555。go test ./internal/adb -run TestIPv6Endpoint 先失败，修复后 go test -count=1 ./... 与 go vet ./... 通过。开发包未重打。独立 ADB 15037 三轮实测两台 USB offline，拔一台后三轮一台 offline。当前 WLAN 2 禁用 IPv6，待手机地址与网络条件就绪后验证无线连接及双通道去重。

## T16 补充 · ADB Wi-Fi 开机管理 · feature/astra · 基线 6c895a80 · WAIT-HW
scripts/envsetup/adb_wifi.py、scripts/smoke_adb_wifi.py、adb-wifi.md 和 deploy/PACKAGE.md。独立管理工具，不改变已交付包和旧桥接。python -B scripts/smoke_adb_wifi.py 六项模拟通过（临时路径断言已修正），ruff check 两文件通过，--install --dry-run 通过。
2026-12-15 Windows 两个 USB 接口正常。A 机 --check、--post-boot 核实 Magisk 31100、既有外部脚本、本次启动记录和 5555 监听；独立 ADB 15037 --verify 私网 IPv4 身份一致。B 机独立 LIBUSB 与默认后端仅 offline，定向重连后仍未上线。未改手机脚本、重启手机或共享 ADB。待 B 机上线复查；新模板安装、真实重启和卸载仍需空白测试机。工具命令与回退见 [安卓自启说明](adb-wifi.md)。

## T16 双机 USB 与 Wi-Fi 补验 · feature/astra · b15d46c1
2026-12-15 重新插拔后两台 MI 6 均在线。python -B scripts/envsetup/adb_wifi.py --serial <USB> --post-boot 及 --verify <WLAN_IP> 各两次均通过。两机 Magisk 31100，认证开启，既有脚本摘要一致，本次 boot_id 匹配，5555 监听，Wi-Fi 身份逐台匹配。adb devices -l 显示四条在线连接，tools/device_bridge 下 go test -overlay <证据目录>/mixed_overlay.json -count=1 -v -run TestRealMixedUSB ./internal/adb 连续三轮只返回两台，均优先 USB。证据在工作区 outputs/astra-evidence/mixed-real.log。已断开两条测试 Wi-Fi 连接并复核双 USB 仍在线。未改手机，未验证新模板安装与重启、USB 拔线切换或服务账户。

## T26 补验 · feature/astra · b9a7ef13 · E12 部分通过
2026-12-15 两台 MI 6 走无线，B 已拔 USB，A 仍有 Windows USB 接口但 ADB 仅无线。工作区 outputs/astra-evidence 中 live_video_test.go 经 go test -overlay <video_overlay.json> -c -o <live_video.exe> ./internal/control 构建，执行 live_video.exe -test.run=TestLiveWiFiVideo -test.v。首轮 A/B 的 Open 到 H.264 首帧 1.170/1.004 秒，定向断开 B 的 ADB TCP 会话后重新启动测试，Scanner 自动重连 B，A 连接代次不变，二轮 0.875/1.111 秒。两轮均为逐台 576×1024，反向错配硬件号均拒绝，关闭后未发现 tts-*.jar 或 scrcpy 进程。仅保存计时元数据 live-video-first.log、live-video.log。不含物理断网、常驻进程重连、ERP 浏览器端到端播放、触控或双主机并发。

## T25/T26/T27/T31 补验 · feature/astra · 9fa06c29
2026-12-15 E12 部分真机。工作区 outputs/astra-evidence 的 pipe、license、rotate 三组临时 Go overlay 由 tools/device_bridge 下 go test -overlay <name>_overlay.json -c -o <name>.exe ./internal/control 构建。frontend 下 python play_live.py 在 Edge ERP 构建页分别解码两机各 8 包，576×1024。python license.py 在 B 机 Android 许可页转发网页点击，独立构造滑动序列后内容区摘要变化，网页返回退出到 Wi-Fi 设置页（未直接回桌面）。点击无独立状态断言。python rotate.py 验证同一会话画布 576×1024 → 1024×576 → 576×1024。已恢复 B 机旋转原值 1/0 和桌面，未留存屏幕图像。python scripts/check-agent-playback.py 合成回归通过。页面接口和 WebSocket 使用本机测试替身，未覆盖完整网关链路。

配置隔离测试使用 policy_overlay.json 替换 TestPolicyLoop 的空扫描为两台真实 Wi-Fi 手机身份核对，Windows Go 进程由 WSL 隔离测试驱动。ASTRA_LOOP_BIN=<policy_real.exe> PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents/test_policy_real_tmp.py。首次 60 秒限制超时，测试进程改 240 秒后 1 项通过，调用 49.59 秒。虚拟调度时间、模拟心跳发送及断网，实际拉取与进程配置应用、ASGI 回执、PostgreSQL 校验，A 周期 30→15→30，B 保持 20。未验证双物理主机、真实网络分区、长期运行或正式安装。下次应补齐隔离网关全链路。

## T30–T32 补验 · feature/astra · 6b5fbe8c · E12/E14 部分真机
2026-12-15。工作区 outputs/astra-evidence，tools/device_bridge 运行 go test -overlay <gateway_overlay.json> -c -o <gateway_real.exe> ./internal/channel。WSL 原生副本与工作树 gateway、relay、app、tickets、device_control 源码比对相同。测试文件 gateway_tmp.py 放在隔离副本 tests/device_agents/test_live_tmp.py，LAB_PATH 指向证据目录，PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast -s tests/device_agents/test_live_tmp.py 通过 1 项，测试执行 22.671 秒，临时库已清理。首次端口未就绪，随后浏览器拦截模拟首页到本机的连接，改为等待回环就绪并由 Uvicorn 同源 HTTPS 提供首页后通过，临时证书按公钥固定。未改系统信任库或生产服务。
真实 Go 信令与流客户端、ADB、scrcpy、Uvicorn 网关三个 WSS 路径、Edge ERP 构建页 WebCodecs、PostgreSQL 租约和一次性票据。单台电脑两个手机逐台接入，均显示 576×1024。A 主动关闭，B 在隔离库将 local_remote_allowed 置为 false 后浏览器 0.279 秒收到 4003。两次均复查释放后无租约。结束后两机无线在线，未发现临时 jar 及 scrcpy 进程。证据 real-gateway-summary.log。Go 测试入口将测试标识映射到已知设备，禁用输入。浏览器列表与会话 HTTP 用适配器，真实 issue_session/release 由测试进程调用。未覆盖登录、真实反代、托盘暂停、网关转发触控或双主机并发。
另在 tools/device_bridge 运行 go test -overlay <two_online_overlay.json> -count=1 -v -run TestTwoOnline ./internal/adb，60 秒共 13 轮双机身份均匹配，141–300 ms，见 two_online.log。E16 24 小时仍待验证。下一步在隔离环境补齐 ERP HTTP 与安装服务路径。

## T31–34 补验 · feature/astra · 87be69d6
2026-12-15。按用户最新意向本轮暂缓双物理主机并发与 E16 连续 24 小时，不计通过。单机双手机无线在线。工作区 outputs/astra-evidence 下 http_test.go 和 http_overlay.json，tools/device_bridge 中 go test -overlay <http_overlay.json> -c -o <http_live.exe> ./internal/channel。http_tmp.py 置于 WSL 原生副本 tests/device_agents/test_http_tmp.py，LAB_PATH 指向证据目录，PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast -s tests/device_agents/test_http_tmp.py。1 项通过，41.504 秒，临时库清理完成，摘要 http-final.log。
Edge 请求真实 ERP 登录 API、Cookie 与设备控制 API，未登录 401，临时管理员登录 200，缺防伪请求头 403，正常申请 200，核实租约用户。真实 WSS 连接 B 机，限制输入为许可页中部与返回。点击及滑动前后分别比较屏幕内容摘要，返回后窗口变化。HTTP 续租 200，Go 会话确认续租成功，关闭 release 200 且 released=true，查库确认无租约。未存画面，已恢复桌面。首次误将退出整个多层许可页作为返回条件，改验单次返回对应窗口变化。测试适配器最初未映射续租序列号，修复后重测。登录用接口，页面引导与绑定列表为夹具，单进程测试分流，非实际客户部署。
pwsh -File scripts/envsetup/build-device-agent-package.ps1 -Offline -OutputDirectory <verify-87be69d6> -CacheDirectory <cache>，新版包含 IPv6 解析，Windows SHA256 7c2cab274c41482804d23735f1562aa3e78745739f8be31e7e6cd6bec01c3b58，Linux 36368db7fbcb74e73f8d0671839cda52d5dafeae06115df25a8289914ef2fd10。解包后 setup.ps1 -Mode DryRun -AllowDevelopment 和 ALLOW_DEVELOPMENT=1 bash install-device-agent.sh dry-run 通过。install-device-agent.ps1 -DryRun 确认本机未安装。Get-VM 权限不足，未在干净 VM 实装或验证开机启动。仍为未签名开发包，待 CI、迁移协调与发行审查。

## T25/T32 补验 · Windows + WSL2 双节点 · feature/astra · aaa7706c
2026-12-15。按用户追加要求进行同一物理机双系统测试。Windows AMD64 ADB 5037 与 Ubuntu WSL2 AMD64 ADB 15937 独立密钥，分别一部 MI 6，用户核对授权。两端运行 Go 测试进程，采集真实硬件号映射到 TESTPHONE 别名。工作区 outputs/astra-evidence，tools/device_bridge 使用 go test -overlay <name>_overlay.json -c -o <对应测试二进制> ./internal/channel（dual、register）或 ./internal/agent（policy_dual），分别构建 Windows / Linux。
在 WSL 原生隔离副本使用 PG_DOCKER='' bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast -s，四轮共 6 项通过，临时库均回收。
- tests/device_agents/test_dual_tmp.py（dual_tmp.py、reverse_tmp.py 分别运行）。同一真实 Uvicorn WSS 网关，两路独立 Edge 画布并发解码。停 Linux 节点到其会话关闭 4004 用时 0.016 秒；反向停 Windows 为 0.048 秒。各轮另一端连接及租约存续，重启节点后新通道重新出帧，旧释放被拒绝。进程退出为受控停止，重启由测试驱动。页面列表和会话 HTTP 仍用测试适配器，真实服务函数签票，禁用并发输入。
- tests/device_agents/test_dual_policy_tmp.py tests/device_agents/test_approval.py。双端扫描真机，两条独立策略，Windows 上报周期 30→15→30 秒，Linux 保持 20 秒，读回 applied。调度时间与离线注入模拟。
- tests/device_agents/test_reg_tmp.py。独立注册、启动及真实 HTTPS 心跳，报告设备数 [1,1]→[2,1]→[1,1]，相同硬件双报触发 conflict；恢复单源后原属 Linux 且仍要求审批。
证据 dual-{gateway,reverse,config,conflict}-summary.log。已关闭测试 ADB 15937、移除临时密钥，恢复 Windows 两台 Wi-Fi 在线，未留采集 jar。未验证两台物理主机、两台 Windows、物理断网、正式服务安装或同时输入，24 小时按用户意向暂缓。无生产变更。

## T33 补充 · Windows 单文件内部测试安装向导 · feature/astra · d826bb00
新增 tools/device_bridge/deploy/SetupTest.cs、scripts/envsetup/build-device-agent-test-exe.ps1、scripts/smoke_device_agent_exe.ps1。使用 Windows .NET Framework x64 csc，嵌入已核验的 87be69d6 开发 ZIP，不改原签名策略。运行 build-device-agent-test-exe.ps1 -Package <win.zip> -ExpectedSHA256 7c2cab274c41482804d23735f1562aa3e78745739f8be31e7e6cd6bec01c3b58 -OutputDirectory <Windows-EXE>，支持 -DryRun。工作区 outputs/astra-evidence/Windows-EXE，2.0.0 EXE SHA256 7c081a2252a93dace192185496fdcb8e4cf90e7835a6eab0ad5f7e5fff902d0a。未签名，未对外发送。
smoke_device_agent_exe.ps1 -Installer <exe> 中文空格路径、缺确认 / 非法参数 / 预检 / 损坏副本退出码分别为 2、2、0、3。错误输入摘要拒绝，向导进程初始化通过，24 项清单校验通过，adb.exe 与 SDK 原件一致。需管理员、默认路径 PowerShell 7.2+ 及 WebView2。未实际安装、升级或卸载。仍需签名及清洁 VM 验收后才能正式分发。

### 2026-12-15 · T33 补充验收 · Windows 自选安装目录
- 基于 7311ea20，2.0.1 TEST 首装可选本机 NTFS 固定盘父目录，提权保留选择。升级、检查、回滚及卸载识别原服务路径。默认目录调用兼容 2.0.0 的旧脚本。换盘先卸载，保留 ProgramData 身份和配置。
- 离线构建通过。Windows-EXE-2.0.1-b 下 EXE SHA-256 为 7a3ae7ef56006d1eb644f890c91899ccee2dfe4ffc8219d032cd975b4e044833。scripts/smoke_device_agent_exe.ps1 返回 2、2、0、3，摘要核对通过。scripts/smoke_device_agent_location.ps1 对解包目录模拟首装、中文空格、盘根、升级识别、跨目录冲突、服务账户冲突及非法路径通过。编译后向导路径函数和本机已安装 2.0.0 的 DryRun 均通过。
- 未改动本机运行服务。仍待隔离干净 Windows 实际提权安装、服务启动、升级回滚和换盘卸载重装验证。未签名，仅限内部隔离测试，未合并或部署。

### 2026-12-15 · T33 补充验收 · 取消目标机 PowerShell 7 依赖
- 基于 a06df6f2，2.0.2 TEST 安装 EXE 直接使用系统 Windows PowerShell 5.1 x64 和内置模块，构建机仍用 7.x。保留目录、校验与服务流程，切回旧程序时调用本次已验证的兼容安装脚本。无需改系统执行策略，策略阻止时请联系管理员。
- Windows-EXE-2.0.2-b 最终 EXE SHA-256 为 1d009514b2590f24fd21fbd8febe9a1c18f8fc18504661d515a182e8832faec1。旧包 5.1 失败已复现，新包目录模拟在 5.1 和 7 通过，EXE 入口确认系统 powershell.exe，中文路径冒烟返回 2、2、0、3。仅给子进程 Windows 与 System32 的 PATH 并设置无效继承模块目录后，EXE 检查返回 0。5.1 服务检查识别本机运行中的 2.0.0，非管理员未验证数据 ACL。
- 仅内部未签名测试版。未修改本机服务，仍待未装 PowerShell 7 的干净 Windows 真正提权安装、服务启动、升级、回滚、卸载验证。未合并或部署。

### T33 补充验收 · 2.0.3 交互安装后启动托盘与注册
- 基于 bf2f39ac。交互向导在服务健康检查成功后通过当前 Windows 桌面启动已验证版本的 tray.exe --background，检查同一会话与路径。保留登录自启，静默 Apply 默认不弹窗。升级前请退出旧托盘。
- 按 status.data.register 决定是否显示管理员注册窗口，允许稍后配对。复用 agentctl enroll 标准输入提交，不记录注册码。保留管理员与操作员权限边界。桌面启动或配对失败单独提示，不回退健康服务。
- Windows-EXE-2.0.3 下 EXE SHA-256 为 6597f98934933a3781f5001539fa34362441aea20c01648a5b472b2815560433。最终解包后在 Windows PowerShell 5.1 运行 smoke_device_agent_desktop.ps1 -InteractiveTest，通过桌面调用测试替身、真实 WinForms 表单模拟提交及标准输入检查，已配对、跳过、故障分支通过。目录回归通过。EXE 状态提示及入口 2、2、0、3 通过。
- 未改动本机服务，未提交实际注册。仍待干净 Windows 实际提权安装与升级、真实图标及 ERP 配对验证。仅限未签名内部隔离测试，未合并或部署。

### T33 补充验收 · 2.0.4 已安装时可浏览并迁移
- 基于 4e21c3c3。已安装时开放浏览，提权保留选择，迁移确认显示原址与新址。使用显式 -Relocate 和已验证的源版本，复制回退版本到目标，启动失败尝试切回原目录。原文件保留，当前目录以外的备份不随卸载删除。保留 ProgramData 与托盘流程。
- Windows-EXE-2.0.4 EXE SHA-256 fd57bc3ab3c03d0a46c54638a5d52fc6bee6880a756d44c26a9bb41a13d8fcba。已安装 2.0.0 环境下 smoke_device_agent_browse.ps1 实际触发编译后浏览按钮并检测到子对话框，取消后退出。5.1 最终包 D 盘中文路径迁移 DryRun 通过。smoke_device_agent_location.ps1 目录保护及模拟迁移成功、失败恢复通过。EXE 冒烟 2、2、0、3 通过。
- 本机未改路径、未停服务；仍待隔离 Windows 提权跨盘切换、真实失败回滚及托盘配对。未签名内部测试版，未合并或部署。

### T33 补充验收 · 2.0.5 配对地址预填
- 基于 453b76d1。安装注册窗口与托盘表单预填 https://chen.daqiangplatform.com/tts，可编辑。向导聚焦一次性注册码。仍需主动核对确认，不修改已配对身份。
- Windows-EXE-2.0.5 EXE SHA-256 f7b244a5a966d4c06e240b46bdfe17b286321dddadc15f8148bb7cdcdf479b3b。安装包校验、编译后托盘内嵌地址、5.1 WinForms 测试替身、Edge 100/125/150% 及 Go enroll/channel/tray 测试通过。未发起生产注册、安装、合并或部署。仍为未签名内部测试版。

### Windows 托盘白屏修复 · 2.0.6
- 基于 c97379c1，本机 2.0.4 正在运行。真实 WebView2 复现 NavigateToString 的初始 data URI 被拒，5 秒未收到任何 UI 请求。仅允许与内嵌 HTML 完全匹配的初始文档，消息来源仍限 about:blank，外部导航、篡改内容与弹窗仍阻止。拒绝连接时区分权限不足与离线。
- 隔离 WebView2 缓存，实际运行消息循环并验证 status、devices、config.show 请求和 DOM 中的页头及状态或诊断反馈。TTS_AGENT_TRAY_SMOKE=1 下 go test -count=1 ./...、go vet ./...、Edge 三种缩放、EXE 2/2/0/3 通过。Windows-EXE-2.0.6 中 EXE SHA-256 95bbac2201f2b160a484300a469bc88018d05ee4fd9d3b434cd3faeb7aeece55。
- 服务运行中，本机普通令牌管道拒绝，操作员组无成员。未调整权限，未覆盖本机安装，仍待授权用户升级和联机验证。仅限未签名内部测试，未合并、未部署。

- T16 补充修复（基线 44d5cc07）隔离 Wi-Fi 故障并补齐配对前扫描与限频恢复。agent/adb 测试通过，模拟单台失败不影响 USB，未操作共享 ADB。下一项 T18。

- T18 补充修复（基线 d30a2e95）持久化首次拒绝回执并区分周期调整与禁控。重启保留请求号，拒绝与存储失败禁控，agent 和 agentconfig 测试通过。下一项 T19。

- T19 补充修复（基线 aea2b724）仅授予本地操作员组直接成员访问权限并返回实际管理能力。服务启动读取本机组，管理操作仍核验管理员令牌。Windows 管道和授权边界测试通过。下一项 T21。

- T21 补充修复（基线 fa2460c4）区分普通托盘与显式管理员窗口。按能力显示菜单，独立管理窗口关闭即退出。WebView2 隔离进程连测两次通过，UAC 实际交互待验。下一项 T22。

- T22 补充修复（基线 edcc1946）隔离日志错误并保留设置草稿。按权限禁用管理操作，三档 Edge 缩放和 WebView2 渲染通过。下一项 T26。

- T26 补充修复（基线 548b0828）静止画面由租约与传输关闭管理。保留首帧和半帧读取超时，control 和 channel 测试通过。下一项 T30。

- T30 补充修复（基线 eb766431）网关静帧等待保留租约与断线机制。独立模拟静止 21 秒后恢复视频并断开通过，Ruff、Go vet/test 通过，WSL scripts/test_isolated.sh fast tests/device_agents/test_gateway.py 排队待回收。下一项 T33。

### 2.0.7 · T33 与审查清单回归
- feature/astra 在基线 44d5cc07 上依次提交 T16 d30a2e95、T18 aea2b724、T19 fa2460c4、T21 edcc1946、T22 548b0828、T26 eb766431、T30 9baad3da。T33 新增桌面账户确认、托盘退出确认、初装补偿、残留核验、卸载占用预检、分阶段复制及版本注入。未签名内部测试 EXE 在 Windows-EXE-2.0.7，SHA-256 1374694d524a8262795c82a0ac9394c06f3f1cdd1f75bb256631c6f69c02ff14。
- T30 回收 WSL ~/astra-review-207 隔离测试，PG_DOCKER 为空，ASTRA_LOOP_BIN 指向本次交叉编译的 Linux internal/agent 测试程序。bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/publishing_daily/test_device_presence.py tests/publishing_daily/test_device_control.py tests/publishing_daily/test_device_bindings.py 通过 55 项。初次缺测试程序跳过一项，补编译并等本机 PG 就绪后整组重跑通过。双进程拉取、应用、回执、隔离与恢复已执行，临时数据库已回收。证据 package-2.0.7/isolated.log。
- Go vet、TTS_AGENT_TRAY_SMOKE=1 go test -count=1 ./...、三档 Edge UI、Ruff 检查通过。Windows/Linux agent --version 均为 2.0.7。EXE、安装路径、浏览、交互表单替身、迁移失败、首次安装失败及成员回退模拟、临时文件占用、无服务且现有版本残留预检通过。桌面用户识别、临时管道读写与授权边界通过。
- 实机为两台 Wi-Fi 手机，未配对逻辑连续 3 次均识别 2 台，禁止远控。USB 混合异常用模拟验证。独立视频测试模拟 17 秒静止、续租恢复、过期断开，网关模拟静止 21 秒恢复通过。
- 下一步 WAIT-HW/CI：干净 Windows 真正 UAC、账户授权、SCM 安装与卸载、故障回滚，完整客户端与新版网关真机复核，正式签名与远端 CI。未改本机现有安装、未合并、未部署。双物理主机及 24 小时稳定性仍未执行。

- 2.0.8 T15 待配对重试可更正、重放校时、代次诊断，Go enroll erp agent 通过，下一项 T16。

- 2.0.8 T16 限并发探测、未完成扫描禁止覆盖全量，Go adb agent 通过，下一项 T18。

- 2.0.8 T18 连续发布 100 秒心跳不断、回执生效，Go agent agentconfig 通过，下一项 T19。

- 2.0.8 T19 暂停只收紧、并发改名仍生效、写失败内存禁控，Go agent localapi 通过，下一项 T21。

- 2.0.8 T21 快捷操作回显、移除重复释放、修正 WebView 提示，Go tray 通过，下一项 T22。

- 2.0.8 T22 展示实际受信目录、异常诊断、Edge 三档，Go agent tray 通过，下一项 T27。

- 2.0.8 T27 分机占用与断开、兼容旧状态字段，Go agent control tray 通过，下一项 T29。

- 2.0.8 T29 网关数据库时钟校准、原单调时钟到期，Go channel control 通过，下一项 T30。
 - 2.0.8 T30 旧流优先关闭、失败信令、断网保留、仅既有租约校验周期变化。正常关闭回归发现误保留，修正后 WSL 隔离库 device_agents 和 daily 三组回归、Ruff、Go channel/agent 通过，下一项 T33。
- 2.0.8 T33 安装冷启动模拟第 16 次就绪，迁移和更新取消在复制前停止，保留中断目录并允许重试，下一项 T34。
- 2.0.8 T34 本地验证，feature/astra 基线 a0b29309。go vet ./...、TTS_AGENT_TRAY_SMOKE=1 go test -count=1 ./...、三档 Edge、ruff check、WSL scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/publishing_daily/test_device_presence.py tests/publishing_daily/test_device_control.py tests/publishing_daily/test_device_bindings.py 全部通过，55 项含本次 Linux 回执闭环。证据 outputs/astra-evidence/package-2.0.8。
- 双机探测发现 USB 和 5555 为同一真机。三次去重优先 USB，再分别指定同机 USB、Wi-Fi 走 OpenStream，关键帧、续租和关闭通过，未发送输入。第 2 台旧地址超时。修复命令行迁移检查参数后，Windows PowerShell 5.1 默认及中文空格路径 EXE 检查通过，Windows/Linux 开发包构建通过。最终 Windows-EXE-2.0.8 安装包 SHA256 e43e566a1be2ad748bd0d1a9b2c429b10e1221850e945e176a62bd0a6ec03668。
- 下一项 T34 WAIT-HW/CI。第二台接回后运行 package-2.0.8/probe208.exe -test.run TestReviewPhysical208 -test.v -test.timeout=65s。双机并发、新网关浏览器真机联调、干净 Windows UAC 安装回滚卸载、签名、远程 CI 和长稳未验收。未覆盖已安装版本或部署。
### T34 双 Wi-Fi 真机补验 · 2.0.8
- feature/astra 4382d182。已确认两台独立小米 6，均走 Wi-Fi ADB 5555。3 次扫描去重正常。未更改安装包或本机服务。
- 在 outputs/astra-evidence/package-2.0.8 运行 probe208.exe '-test.run=TestReviewPhysical208' '-test.v' '-test.timeout=65s' 和 dual208.exe '-test.run=TestDualLease208' '-test.v' '-test.timeout=140s' 均通过。证据 dual.log、dual-lease.log。后者使用同版 Go 控制器与真实 scrcpy，102.51 秒，两路分别收到 317、480 帧。交叉身份输入被拒绝，20/40/60/80 秒各本地续租，第 93 秒后两机按键分别验证前台变化、恢复和另一台不变。断开第一路后第二路再次操作通过，最终全部关闭。
- 已补齐单 Windows 主机双真机本地开流及输入。续租由测试程序注入，未走线上 ERP。下一项 T34 WAIT-HW/CI 仍含浏览器与网关完整链路、干净 Windows 安装回退、签名、CI、双物理主机及长稳。
### 2.0.8 T34 双机浏览器与网关实测
- feature/astra 5842f710，设备功能基线 4382d182。WSL 临时副本运行 scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents/test_live208.py，临时库已回收。证据 outputs/astra-evidence/package-2.0.8/e2e/verification.log。最初页面误经节点鉴权的测试挂载已改正。
- 本地临时证书、测试账号与绑定、临时节点身份，挂载 ERP 构建资源及测试页面外壳，非控制辅助数据用替身。两个 Edge 标签页走真实登录、设备绑定查询、领票、WSS 网关、ERP 心跳和释放。Windows Go 测试进程用 runConnected，注入临时 TLS 信任与日志，执行节点启动、配置拉取回执、ADB 发现、真实控制和续租。无手工续租和时钟推进。
- 2 个会话，10 次心跳 HTTP 200，两个节点端会话各成功续租 5 次。数据库按时点采样到两路各 4、5 次延期，首路第 5 次后先关闭。第 94 秒同一 sid 和代次剩余约 73、75 秒，均能按键且对方前台不变。单路释放后另一台仍可操作。两条租约均清理，手机仍保持 ADB Wi-Fi 连接。未改生产或安装包。
- 下一步仍为 T34 的 Windows 干净虚机安装回退、CI、签名和长稳等未验收项，本次不覆盖生产反向代理或已安装 SCM 服务。
### T33 2.0.9 桌面账户默认授权
- feature/astra 基线 1696908d。交互安装和更新默认授予当前桌面账户操作员权限，保留失败回退、管理员操作边界和静默模式。注册契约未变。PowerShell 函数替身测试首次、重复、静默及无法识别桌面通过。go test ./internal/localapi ./internal/enroll ./internal/agent 和离线构建、EXE --check --allow-development 通过。Windows-EXE-2.0.9 未签名测试包 SHA256 a1c4223152fc018ba1f9aeb1bd168a45fa35b974e57e0074063c9a0f6e54bd80。下一项 T34 干净机 UAC 与账户组写入实测，未变更本机安装。
- 2.0.10 T06 新增管理员 API Token 注册与显式店铺范围，隔离数据库测试通过，沿用 T07 旧接口，下一项 T15。
- 2.0.10 T15 注册只持久化设备凭证和重放标识，Go TLS 模拟失败后重启重试、凭证隔离、禁止覆盖通过，下一项 T19。
- 2.0.10 T19 管理管道与 CLI 接入店铺列表和令牌注册，Go agent/localapi/agentctl 通过，下一项 T21。
- 2.0.10 T21 原生托盘与按需窗口分离，关闭窗口退出 WebView 宿主，Windows 隐藏渲染与托盘测试通过，下一项 T22。
- 2.0.10 T22 注册界面改用 API Token 与授权店铺，清除输入和超时限制，Edge 三档及托盘通过，下一项 T24。
- 2.0.10 T24 ERP 配对入口引导客户端直接注册，11 项组件测试与 typecheck 通过，下一项 T25。
- 2.0.10 T25 隔离 ERP 与 Windows 节点 TLS 直连测试通过，shops 200、register 201、独立启动与网关连接、配置 v1 applied 回执通过。证据 package-2.0.10/e2e/run.log，下一项 T33。
- 2.0.10 T33 单页安装与可选登录启动，默认授予桌面操作权限，按需打开注册窗口。新装及更新表单、迁移切换、模拟注册表开关四次通过，EXE 默认和中文路径预检 0，UNC 与缺参数拒绝。下一项 T34。
- 2.0.10 T34 内部测试包校验通过，Windows x64 EXE SHA256 95f89775636b12fc98494426a09063b174d2fe05fe46a16c86ce5b9d02083866。Go vet、全测和三档缩放、隔离库 56 项及 T25 通过。隐藏窗口测试托盘进程树专用内存 45.7 → 261.3 → 47 MiB，WebView2 数量 0 → 6 → 0。证据 package-2.0.10。待独立 Windows 机器验证 UAC 安装、升级、登录与卸载，需配套 ERP 后端。未覆盖本机服务、未合并部署。
- 2.0.11 T21 Windigo 原生窗口外壳，移除 HTML 与浏览器依赖，保留后台托盘和单实例，三档隐藏控件创建、Go vet/test、Windows 与 Linux 编译通过。下一项 T22 填充页面。
- 2.0.11 T22 迁移注册、设备和多路会话、配置回执、日志及诊断页面，原生消息测试三档缩放与全量 Go 测试、vet、双平台构建通过。隔离 Controller 使用 adb.Scanner 识别两台 Wi-Fi 真机，配置写入与回读、暂停恢复及导出通过，回执为测试输入。现有服务返回 FORBIDDEN，拒绝提示正确，未变更权限。证据 package-2.0.11/native.log。下一项 T33。
- 2.0.11 T33 安装预检去除浏览器运行时检查并验证 Windigo 许可，2.0.11 EXE 11785216 字节，tray.exe 3387392 字节。离线打包、Go 全测及 vet、双端编译、ZIP 全条目 CRC 与默认和中文路径预检通过，UNC 与缺参数被拒。WAIT-HW 干净系统实际升级回退卸载。下一项 T34。
- 2.0.11 T34 验收与交付记录，feature/astra T21 d53b56a3、T22 c1c05a33、T33 f095534c。未签名 EXE SHA256 6878cb4e37a5bfa2d096b62cd07fc26331167c81b41638c2c404bc39ede9a27f。隐藏窗口进程树专用内存 45.6 / 92.9 / 46.9 MiB，浏览器进程 0。成品后台启动退出通过。隔离 fast tests/device_agents 与 publishing_daily 的 device_presence、device_control、device_bindings 共 56 项通过。frontend typecheck 和 build 通过，test:unit 首跑 952/954，page-loader 两项超时，原阈值单文件复跑 11/11 通过。证据 package-2.0.11/report.md 与测试日志。后续为干净 Windows 安装及有权服务双机联调，未执行 24h、未合并部署。
### 2.0.11 T34 本机覆盖安装与双 Wi-Fi 续租复验
- feature/astra 94f8c3a2。用户授权本机 2.0.4 → 2.0.11，使用原目录和 EXE 的 UAC Apply 更新入口，退出 0。25 项安装文件与 ZIP 一致，保留旧版回退目录，服务自动启动、托盘进程与登录项、操作员读取正常，未重新登录。服务显示 UNPAIRED，2 台在线、0 台纳管，未接入线上 ERP。
- WSL scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents/test_live211.py -s 通过。2.0.11 Windows 测试节点使用临时 TLS、身份和日志，Edge 两个标签页加载当前 ERP 构建与测试页面外壳，使用真实登录、租约、网关、ADB 和两台手机，非控制辅助请求使用替身。90 秒初始期限后，第 94 秒同会话和代次剩余 71.5/75.0 秒，配置 v1 applied，10 次心跳成功，节点各续租 5 次，按键互不干扰，两路先后正常释放，临时数据库已回收。
- 证据 outputs/astra-evidence/package-2.0.11/dual/upgrade.json、verification.json、run.log。后续待本机完成授权注册后验证实际 Windows 服务与线上 ERP。未合并、未部署。
- 2.0.12 T06 服务端按管理员 API Token 自动继承当前可用店铺，旧客户端仅允许授权子集，重试不扩权。隔离库 test_api_registration 与 ruff 通过，下一项 T15。
- 2.0.12 T15 注册仅发送一次 POST，不查询或存储店铺列表。enroll 测试覆盖失败重放、不保存 ERP Token 和已注册保护。下一项 T19 更新调用端。
- 2.0.12 T19 删除本机管道和 CLI 读取店铺命令，保留管理员鉴权和原配对兼容。agent、localapi 与 agentctl 检查通过，下一项 T22。
- 2.0.12 T22 原生界面改为填 Token 一次连接，移除授权店铺、二次确认与未配对代码显示。原生控件三档布局、Token 自动清理、单击请求测试通过，下一项 T24。
- 2.0.12 T24 ERP 后台统一引导连接和绑定，设备页 11 项测试、typecheck、build 通过，下一项 T25。
- 2.0.12 T25 单次注册 TLS 集成通过，register 201，无 shops 请求，临时库继承授权、独立凭证启动、网关连接、配置 v1 applied 及回执成功。证据 package-2.0.12/e2e/run.log。下一项 T33。
- 2.0.12 T33 离线生成 Windows x64 EXE 和 Linux 包，Go vet、全测与两端编译通过。摘要、ZIP CRC、原目录与中文路径预检通过，拒绝 UNC 与缺参数，未覆盖本机。下一项 T34。
- 2.0.12 T34 单步连接验收通过，feature/astra T06 9f717989、T15 a80a796e、T19 47fc7a62、T22 1f953dda、T24 528d0218、T25 78507bd7、T33 8f5df8df。隔离库设备回归 56 项、前端 test:unit --testTimeout=30000 共 954 项、typecheck、build、Windows 消息与两台 Wi-Fi 手机读取通过。证据 package-2.0.12。未签名 EXE SHA256 3645377adedc2e1da67282540e84d56e56fd2d23b8967726ed3f085abeaab522。待发布配套服务端后复验线上首次连接，未合并、部署或覆盖本机。
