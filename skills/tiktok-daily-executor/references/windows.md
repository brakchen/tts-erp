# Windows 本机准备

本 skill 依赖已安装 `tts-erp` 的私有 Python 3.13+、固定版本旧手机动作树，以及执行者实际需要的 ADB、Node、紫鸟 CLI。读取本文件不授予真实设备操作权限。

从已审核的 ERP checkout 执行准备脚本，路径由宿主提供。`Check` 只查本机包元数据；`DryRun` 只显示计划；`Apply` 在明确的私有 venv 安装该 checkout 与旧动作树要求的 `uiautomator2==3.7.0`。不复制旧 venv，不使用全局 pip，不安装浏览器、不启动 ADB、不修改 `.minimax`、cron 或凭据。

```powershell
& '<repo>/scripts/envsetup/prepare-daily-video-windows.ps1' -Mode DryRun -Python '<base-python.exe>' -VenvDirectory '<private-node>/venv' -RepositoryRoot '<repo>'
& '<repo>/scripts/envsetup/prepare-daily-video-windows.ps1' -Mode Apply -Python '<base-python.exe>' -VenvDirectory '<private-node>/venv' -RepositoryRoot '<repo>'
& '<repo>/scripts/envsetup/prepare-daily-video-windows.ps1' -Mode Check -VenvDirectory '<private-node>/venv' -RepositoryRoot '<repo>'
```

以下 `$python` 为 `<private-node>/venv/Scripts/python.exe`。复制 [配置模板](../assets/node.example.json) 到私有工作目录后，将全部 TEST/REPLACE_ME 值替换为已批准值。`planner`、`runner`、`adapter` 必须使用同一稳定账号、店铺和设备 identity。模板不含密钥，`allowExecution:false` 是初始状态。

```powershell
& $python -m tts_erp_v2.publishing.daily.client_cli pin-phone --root '<reviewed-phone-tree>'
& $python -m tts_erp_v2.publishing.daily.node_setup check --config '<approved-node.json>' --date 2026-11-30
& $python -m tts_erp_v2.publishing.daily.node_setup prepare --config '<approved-node.json>' --date 2026-11-30 --output '<private-node>/configs'
& $python -m tts_erp_v2.publishing.daily.node_setup prepare --config '<approved-node.json>' --date 2026-11-30 --output '<private-node>/configs' --apply
```

审核 `pin-phone` 结果后填入 `legacyPhoneHashes`；检查过程只读文件和哈希，不导入旧手机模块。版本变化须重新审核，不能在失败后自动重新 pin。Check 的 `ok` 仅表示本机依赖检查通过，不证明店铺登录、手机在线、服务器 grant 或平台兼容。

PowerShell 可加 `-PrivateDataDirectory '<private-node>/private'`。Apply 仅对它新建的目录关闭 ACL 继承并给当前用户、SYSTEM、Administrators 完全控制；已有目录只读核验，不修写未知 ACL。目标必须在 venv 父目录内且与 venv 分开，驱动器根、文件、reparse 路径均拒绝。Check/Apply 确认该目录后返回 `ntfsAclVerified:true`，将 journal 放在此目录下。没有该参数或仅使用跨平台 node_setup 时返回 `ntfsAclVerified:false`、`privacyStatus:operator_configuration_required`；宿主应先确认 ACL 再注入凭据。目录名字含 private、位于 AppData 或 chmod 0600 都不能代替 Windows ACL 验证。

配置准备默认 dry-run。`--apply` 生成 `<output>/<date>/{planner,runner,adapter,node}.json` 与根目录 `source-bindings.json`。每个日期的配置不可静默覆盖；相同输入重复执行无变化。只有 `{businessDate}` 会展开。sourceId 必须含日期，目录名等于业务日期。新日期 adapter 保留旧 source 映射，旧 batch 完成前保留原素材；同一个 sourceId 换路径会报错。首次准备不自动扫描视频、不建 ERP 批次。

`nodeExecutable` 配完整 Node 路径。Windows `ziniaoExecutable` 应是原生 `.exe`，npm `.cmd/.ps1` 不适用。也可配置 `ziniaoNodeScript` 为管理员审核的绝对 `.js/.cjs/.mjs` 路径，让固定 Node 执行；二者选一。商家 `storeId/expectedName` 仍需与当前紫鸟店铺实际身份一致。

原生进程树验收使用 ERP checkout 的 `scripts/probe_daily_video_process_tree.py`：按该工具 `--help` 运行 dummy 子孙进程测试，确认 Windows Job 关闭可终止整棵树。它不操作设备或平台，必须与本机依赖检查分开记录。真实动作另走受控验收。

安装 skill 到宿主明确指定的新目录：

```powershell
& $python -m tts_erp_v2.publishing.daily.node_setup install-skill --source '<repo>/skills/tiktok-daily-executor' --destination '<host-skills>/tiktok-daily-executor'
& $python -m tts_erp_v2.publishing.daily.node_setup install-skill --source '<repo>/skills/tiktok-daily-executor' --destination '<host-skills>/tiktok-daily-executor' --apply
```

相同内容重复安装返回 unchanged；已有不同内容则停止，交由宿主选择新版本目录。安装器校验所有 Markdown 本地引用均在包内，复制 references 与 assets，不依赖仓库相对路径。不会创建任何 harness 计划。

工具复用官方 [venv](https://docs.python.org/3/library/venv.html)、[pip 本地项目安装](https://pip.pypa.io/en/stable/topics/local-project-installs/) 与 [uiautomator2 3.7.0](https://pypi.org/project/uiautomator2/3.7.0/)；Python stdlib 使用 PSF 许可，uiautomator2 使用 MIT 许可。没有另写包管理器或设备驱动。
