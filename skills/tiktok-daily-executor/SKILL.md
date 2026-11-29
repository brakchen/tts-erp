---
name: tiktok-daily-executor
description: 通过 tts-erp 每日视频执行协议领取、执行和回传单个手机或挂链动作；适用于定时唤醒、继续已授权批次、验证码处理后复查和执行状态对账。
---

使用仓库内 `python -m tts_erp_v2.publishing.daily.client_cli`。先读
[接入合同](../../docs/video-publish/daily/skill-integration.md)，按宿主已配置的执行凭据、资源和操作范围工作。

规划模式（仅宿主明确指定的规划身份）：ERP 不扫描本机素材目录。每日第一次需用已经批准的店铺/账号/源目录配置运行离线 `manifest`，再 `preview --manifest ... --key ...` 核对服务端规范正文和身份，保存返回 JSON，最后 `submit --manifest <preview结果> --key ...`。同 workflow/date 幂等；配置冲突必须报告，不自行缩小或扩大范围。规划身份与普通执行身份分开，未建批时定时领取只会 wait。

执行模式（普通定时唤醒与继续执行）：

1. 只建立或恢复 execution session，保留同一私有 journal；不自行扫描、重建或修改店铺范围。
2. 原子 `claim`。每次新领取使用新 request key；仅响应丢失重试原请求时复用原 key。`wait/hold/done` 按服务器原因和 retryAfterSeconds 等待或汇报；没有执行者时任务不会自动推进。
3. 对返回的 action 先 dry-run 核对 operation、批次、设备、账号和内容。使用受控 `execute --live` 执行已授权动作；客户端自动续租，每个关键步骤取得许可，并耐久记录结果。
4. 结束后以服务器 finish 返回的业务状态为准，再领取下一动作。CLI 正常退出只表示协议请求完成，不表示整批发布或挂链成功。

验证码立即报告并保留手机现场。用户“已处理”只触发服务器派发的 `verify_human_resolution`，普通发布、切号、收尾继续受 hold 约束。

断线、崩溃、未知结果：先 `recover` 原 action，并保留 journal；已开始的未知步骤不可重做。服务器决定后续只读核验、补发或人工处理。保持原视频身份、账号、批次日期和重试预算。

每条事件与完成回执都引用 journal 内实际观察证据；用 `export-evidence --ref ...` 导出核对，不生成空引用来通过验收。

执行凭据不授权修改 policy、清除用户暂停或提升预算。使用固定 Adapter 和本机经审核的配置，不运行旧整店循环、临时补发脚本或含 create 的通用重试。不同手机的 Python 全局变量由独立子进程隔离；所有执行入口共享资源控制。

本 skill 随仓库交付；安装、线上定时唤醒和真实设备授权由部署流程分别配置，读取本文件不会启动任务。
