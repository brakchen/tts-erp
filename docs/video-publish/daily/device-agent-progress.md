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
