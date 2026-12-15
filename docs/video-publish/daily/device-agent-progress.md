# 安卓设备助手 1.0 · feature/astra
## T01 PASS 本地基线 be37aaee84ff2e8ebec113a71a988d8e929f8847
仅新增本文件。工作树初始干净，未引入凭证。head 0121_after_sales_events。无 schema、旧数据、权限或生成物变化。CI bridge/backend 保持原样。
旧 scripts/envsetup/build-device-bridge-package.ps1 参数 OutputDirectory Version SkipAdb PlatformToolsZip。/v2/daily-video 下 GET/PUT device-bindings 与 POST batch-delete 属 daily-video-devices，POST device-presence、device-control/session 及 /{session_id}/heartbeat、release、token 属 daily-video。两页最低 readwrite，保留 cookie CSRF 和 API key 路径。
E01 部分。交付包 python -B check.py 7 通过。tools/device_bridge 下 go vet ./...、go test -count=1 ./... 一包通过，amd64 Windows go build -trimpath -ldflags "-s -w -H=windowsgui" -o "$env:TEMP/astra-bridge.exe" . 和 Linux go build -o "$env:TEMP/astra-bridge-linux" . 均成功。cmd/agent 和 agentctl 尚不存在。
WSL ~/astra-be37 同 SHA 归档，PG_DOCKER='' bash scripts/test_isolated.sh fast tests/publishing_daily/test_device_{presence,control,bindings}.py tests/api/test_{runtime_config,middleware}.py 全部通过（66，~/astra-test.log）。未做真实重连或远端 CI。下一卡 T02。
