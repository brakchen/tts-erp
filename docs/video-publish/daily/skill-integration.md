# 每日视频执行器接入

## Windows 节点准备

[准备脚本](../../../scripts/envsetup/prepare-daily-video-windows.ps1)安装私有 Python 环境。[节点工具](../../../tts_erp_v2/publishing/daily/node_setup.py)负责检查、生成配置和可选安装。以 [Windows 样例](../../../skills/tiktok-daily-executor/assets/node.example.json)为起点，分别核对设备、店铺、素材目录及旧动作保留的来源映射。私有 journal 和凭据只留在授权主机。

```text
python -m tts_erp_v2.publishing.daily.node_setup --help
python -m tts_erp_v2.publishing.daily.node_setup install-skill --source skills/tiktok-daily-executor --destination <新目录>
python -m tts_erp_v2.publishing.daily.client_cli run --help
```

`install-skill` 默认预览，显式 `--apply` 从离线样例生成宿主入口和配置索引。保留已安装的不同版本。安装与 `run --print-plan` 均不授予设备权限，实发前另行核对[切换条件](rollout.md)和[绑定](architecture.md#设备绑定)。

## 协议和恢复

核对原动作、会话和 journal，再使用 [recover](../../../tests/publishing_daily/test_execution_client.py) 对账。结果未知时保留现场，验证码由人工接手。只有服务器能决定下一步。机器空闲和客户端退出均不足以确认批次完成。

跨机交付只选经审阅的回执及附件。使用 [archive-evidence 与 verify-evidence](../../../tests/publishing_daily/test_evidence_archive.py) 离线归档和核验。摘要可证明内容完整，无法确认平台实际发布结果。截图中的敏感信息需要人工核对。详见[操作与恢复](operations.md)。
