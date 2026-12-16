# 安卓设备助手开发与自动更新发布规范

从 v2.0.19 起，交付 Windows x64 安卓设备助手的开发任务包括合并、签名、ERP 发布和更新验收。执行开发的 agent 在同一任务内完成，不等用户另发“打包”或“上线”。如果他人负责合并，交接时指定发布执行人和合并 SHA。

## 哪些改动需要发布

| 合并内容 | 处理 |
| --- | --- |
| 服务、托盘、agentctl、更新器、Windows 安装器、打包依赖或签入包内的运行文件 | 每次合并自动加一个补丁版本 |
| 同时改了 ERP、网关或协议 | 先验证旧助手仍能连接，确认生产 ERP 和独立网关都已支持新协议，再发布助手 |
| 只有文档、测试、发布编排、Linux 专属实现、旧桥接或普通 ERP 功能 | 跳过助手发布，不占版本号 |
| 用户明确要求暂不发布 | 保留合并 SHA，说明尚未投放，不擅自恢复已撤回的版本 |

正式版本由 [发布脚本](../../scripts/envsetup/stage-device-agent-release.ps1) 根据 Git 主线历史计算。基线为合并提交 `742c02ab` 对应的 `2.0.19`。此后每个影响 Windows 包的主线提交计一次，一个 PR 中的多个开发提交只计一次。下一次为 `2.0.20`。同一个 SHA 重跑版本不变，撤回不复用旧号。主次版本调整时同步修改基线和测试。

新增包内组件或切换打包入口时同步维护脚本的 `$inputs` 和排除项。用 `pwsh -NoProfile -File tests/scripts/device-agent-release.ps1` 在临时 Git 历史中验证跳过、递增和重试；CI 的 bridge 任务也执行这项检查。`internal/enroll/manager.go` 的 `Version` 是开发构建默认值。正式构建通过 `-Version` 和 Go 链接参数注入，不为改版本再提交一次。不要用独立开发包或 TEST 安装器投放。

## 1. 开发与合并

1. 按 [仓库工作流](../../AGENTS.md) 创建独立工作树，在 `tools/device_bridge` 执行 `go test -count=1 ./...` 和 `go vet ./...`。安装器改动还须覆盖 Windows PowerShell 5.1 无窗口、中文代码页、旧开发版迁移和失败恢复。读取 agentctl JSON 时显式使用 UTF-8。
2. PR 检查通过后合并。记录 GitHub 返回的完整合并 SHA，在同一干净工作树取回 `origin/master` 并 `git switch --detach <合并 SHA>`。保持主仓分支不变。等待该提交在 master 上的 `ci.yml` 成功。
3. `deploy.yml` 负责 ERP 服务部署。助手由执行任务的 agent 在持有签名证书的 Windows 电脑上继续发布。GitHub 托管 runner 不持有证书、ERP 会话或桌面权限。仅合并 PR 而没有执行后续步骤不会向手机管理电脑推送新版本。

## 2. 自动编号、签名和上传

在合并提交的工作树根目录用 PowerShell 7.2+ 执行。需要完整 Git 历史、gh、Go、SSH 别名 `tts-erp-prod`、本机当前用户的签名证书及其私钥。证书须匹配 `internal/updates/publisher.b64`。首次下载依赖需联网，已有缓存时可传 `-CacheDirectory` 和 `-Offline`。

```powershell
./scripts/envsetup/stage-device-agent-release.ps1 -DryRun
./scripts/envsetup/stage-device-agent-release.ps1
```

| 脚本结果 | 下一步 |
| --- | --- |
| `SKIP` | 核对改动属于排除项后结束，不发布历史版本 |
| `PLAN` | 只显示合并 SHA、目标版本和输出目录，不签名或上传 |
| `STAGED` | 记录目标版本、SHA、ZIP 的 SHA-256 和安装包路径，立即继续 ERP 发布 |
| 报错 | 停止投放并修复具体失败阶段。禁止跳过签名、关闭校验或覆盖已存在的版本 |

脚本复用正式构建入口，生成内部签名的 Windows x64 EXE、全量 ZIP、签名清单和摘要，运行安装预检与真实包验签、解压、篡改拒绝测试。默认输出在 `$HOME/Documents/ChatGPT/tts-erp/outputs/Windows-EXE-<版本>`，可指定 `-OutputDirectory` 指向持久化的工作树外目录。私钥留在签名机，禁止写入仓库、CI 或服务器。

远端目录为 `/srv/tts-device-releases/`。先校验并存放 `<SHA256>.zip`，再原子创建 `<版本>.json`。重跑复用原件。若另一版本已合并，改用最新影响客户端的合并提交。若本地丢失原件而远端已存在清单，核验远端签名、提交和摘要，找回同一份制品。不要重签同号包。

## 3. 通过 ERP 发布

1. 由 agent 使用现有管理员会话进入 [设备绑定](https://chen.daqiangplatform.com/tts/v2/pages/daily-video-devices) → 客户机 → 软件更新，刷新版本。会话失效时仅请用户在登录页完成登录，继续原任务，不索取密码、Cookie 或 Token。
2. 对照 `STAGED` 结果，仅点击对应版本的「发布更新」。再次刷新，确认「正在发布 v目标版本」和「撤回 v目标版本」。已经发布则直接验收。页面版本不一致或请求结果未知时先刷新核实，禁止盲目重发、直接写库或绕过管理员校验。
3. 只使用全量发布和撤回。v2.0.18 起已装好更新任务的助手复用原连接，后台检查、下载、验签，连续空闲 60 秒且获得维护许可后自动切换。新装或更早的客户端需要一次引导安装。不要中断远控、强制关闭有草稿的窗口、重置暂停状态或替用户重新绑定设备。

## 4. 验收与失败恢复

在本机已有助手时，可用下面的只读状态检查和一次提前检查缩短等待。`update.check` 仅触发客户端检查，安装仍由更新器完成。切换后重新解析路径。

```powershell
function Get-InstalledAgentCtl {
    $service = Get-CimInstance Win32_Service -Filter "Name='TtsDeviceAgent'"
    Join-Path (Split-Path $service.PathName.Trim('"')) 'agentctl.exe'
}
& (Get-InstalledAgentCtl) update.check
& (Get-InstalledAgentCtl) status
```

- 对照发布前后的主机身份、服务与托盘版本、心跳、手机上报、远控通道、暂停和排除设置。刷新 ERP，确认主机实际版本与「已更新」回执，检查维护已结束。离线或忙碌的主机单列为待升级；无在线主机时只能确认已发布。
- 发现异常立即核对版本并在 ERP 撤回问题发布，确认不再投放。撤回只停止尚未开始的安装。启动失败由更新器恢复旧版，已升级的健康主机使用更高版本修复。保留安装日志和失败原因，禁止覆盖同号包或循环重试。
- 最终回复给出 PR、合并 SHA、版本、ERP 发布状态、实机验收结果和备用安装包链接。记录尚未确认的主机或失败原因后再清理本次工作树。
