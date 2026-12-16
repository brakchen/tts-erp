# TTS 设备助手 x64

本目录只含设备助手。保留原桥接，禁止让两个上报源同时管理同一部设备。发行前由组织独立核对安装脚本、签名和外部校验值。DEVELOPMENT 表示未签名，仅限隔离测试。包内无 ERP Key、配对码、机器身份或管理员密码。首次使用时粘贴读写或管理员 API Token，点击「连接 ERP」。ERP 自动按注册时的 Token 权限确定店铺范围。请在 ERP 后台管理手机与店铺绑定。后续使用独立的主机凭证。首次连接需先更新 ERP 服务端。

## 自动上报与排查

从 2.0.14 起，助手自动上报本机 ADB 已授权且在线的手机序列号与状态。新发现的手机默认不允许远控。仅在专用电脑上使用，避免连接私人设备。选择「管理设备」取消「上报到 ERP」并保存即可排除，之前手动排除的设备仍会排除。自动上报不会代替 ERP 店铺绑定和远控审批。每次最多上报 200 台，优先已手动配置的设备。请避免多台助手同时连接同一台手机，否则 ERP 会暂停该设备的远控，解除冲突后需管理员重新确认归属。

管理员打开「运行日志」查看最近的扫描、心跳、配置与回执变化。详细事件仅保留本次服务运行期间最近 80 条，重启服务前请导出诊断。Windows 导出到 %ProgramData%\TtsDeviceAgent\diagnostics.json，重复导出覆盖同名文件。配置拉取出现 POLICY_UNAVAILABLE 时请在 ERP 客户机详情核对已发布的策略和指派状态。

## Windows

安装向导使用系统自带的 Windows PowerShell 5.1 x64，无需安装 PowerShell 7。需要允许执行安装脚本的系统策略和管理员权限。设备助手使用 Windigo 原生 Windows 控件，无需额外安装浏览器运行时。交互安装时保存未提交的设置，按提示关闭旧托盘。静默调用需先退出托盘。在解压目录运行 powershell.exe -NoProfile -File ./setup.ps1 -TrustedThumbprint 受信发布者指纹。正式包需验证安装脚本 Authenticode、可信证书链和 SHA256SUMS.p7s 分离签名。测试包使用 -AllowDevelopment 代替指纹，仅限测试机。

默认打开安装确认窗口。静默参数 -Mode DryRun、Apply、Check、Repair、Rollback 或 Uninstall。安装目录为 Program Files 下的 TtsDeviceAgent，身份位于 ProgramData，卸载保留身份和操作员组。交互安装和更新在服务健康检查后通过桌面启动托盘，EXE 可取消登录启动和安装后打开窗口。未注册时同账户提权可直接进入管理窗口，也可稍后注册。静默 Apply 默认不打开桌面，需要时显式传 -LaunchTray。交互安装或更新默认将当前桌面用户加入本机 TtsDeviceAgentUsers，无需单独确认。静默安装未指定 -LaunchTray 时不自动授权。服务启动时读取直接用户成员，若组无法枚举或使用嵌套组，需重新登录。组成员变动后重启服务并重新登录以刷新访问权限。操作员能查看、暂停和断开。管理操作需右键托盘并选「以管理员身份打开管理窗口」，使用结束后关闭该窗口。

## Linux

需要 systemd、bash、coreutils、util-linux 和 glibc x64。解压到仅管理员可写的目录。正式包使用预先独立部署的 /etc/tts-device-agent-publisher.gpg 与 SHA256SUMS.sig，先独立验证脚本签名。执行 sudo bash install-device-agent.sh dry-run，再用 apply、check、repair、rollback 或 uninstall。仅在隔离开发机可显式使用 sudo ALLOW_DEVELOPMENT=1 bash install-device-agent.sh apply。保留 /var/lib/tts-device-agent 和专用账户。CLI 操作见 linux.md。

## 离线组件

平台工具 37.0.3 的 adb、所需库和 NOTICE 位于 platform-tools。只使用本机 ADB 服务，已有共享服务不重启。设备需在服务账户下完成 USB 授权，或配置经授权内网 IP 的 5555 端口。不要把 ADB 端口暴露到公网。scrcpy-server 3.3.3 位于 assets，许可证及 Go 依赖许可位于 licenses。离线不要求 Go、Node 或外部下载。保留各组件的使用和再分发条款，正式交付前须完成许可审查。

## 安卓端准备

已授权的 Magisk 测试机可参阅[ADB Wi-Fi 自启检查、安装和卸载](../../../docs/video-publish/daily/adb-wifi.md)。管理工具独立于开发包。

### 自动上报与排查

从 2.0.14 起，助手自动上报本机 ADB 已授权且在线的手机序列号与状态。新发现的手机默认不允许远控。仅在专用电脑上使用，避免连接私人设备。选择「管理设备」取消「上报到 ERP」并保存即可排除，之前手动排除的设备仍会排除。自动上报不会代替 ERP 店铺绑定和远控审批。每次最多上报 200 台，优先已手动配置的设备。请避免多台助手同时连接同一台手机，否则 ERP 会暂停该设备的远控，解除冲突后需管理员重新确认归属。

管理员打开「运行日志」查看最近的扫描、心跳、配置与回执变化。详细事件仅保留本次服务运行期间最近 80 条，重启服务前请导出诊断。Windows 导出到 %ProgramData%\TtsDeviceAgent\diagnostics.json，重复导出覆盖同名文件。配置拉取出现 POLICY_UNAVAILABLE 时请在 ERP 客户机详情核对已发布的策略和指派状态。

## Windows 自选位置
首次安装在向导中选择“浏览”，选定本机 NTFS 固定磁盘上的父目录，查看最终路径后再确认。默认 C:\Program Files\TtsDeviceAgent。选择 D:\应用 后将使用 D:\应用\TtsDeviceAgent。选择磁盘根目录也会自动追加专用文件夹。避免可由非管理员替换的父目录。脚本安装使用 -InstallDir 指定含 TtsDeviceAgent 末级的完整绝对路径。路径最长 135 字符，拒绝重解析点、共享路径和不安全的已有目录。
升级、检查、回退及卸载使用已注册的服务路径。更换位置时先保存修改，点击“浏览”选择新目录，点击“迁移并更新”确认。脚本需显式传 -Relocate 和 -InstallDir。新目录保留上个版本用于回退，原目录文件作为备份保留，卸载只处理当前目录。卸载前会验证各版本清单；如有未知文件会中止，避免误删。身份和配对配置保留在 ProgramData。

安装文件先在目标磁盘临时目录完成校验，随后切换。首次注册失败后重试会复核残留版本。更新时自动退出空闲托盘，远控中、服务状态不明或窗口打开时需确认，其他登录会话中的实例需单独退出。文件被占用时会中止卸载并尝试恢复服务，不主动终止共享 ADB。
