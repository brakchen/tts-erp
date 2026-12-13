---
name: tiktok-daily-executor
description: 通过 tts-erp 规划每日视频批次，领取、执行和回传手机或挂链动作；用于已批准范围的定时唤醒、断线恢复、验证码处理后复查及证据归档。
---

使用宿主配置的私有 Python 运行 `-m tts_erp_v2.publishing.daily.client_cli`。安装后的全部参考文件在本 skill 内。首次接入 Windows 读 [本机准备](references/windows.md)；日常运行读 [规划与执行](references/execution.md)；导出审计资料读 [证据归档](references/evidence.md)。

规划模式（仅宿主明确指定的规划职责）：ERP 不扫描本机素材目录。每日第一次使用已经批准的店铺、账号和日期素材配置执行 manifest→preview→submit；保存并核对规范正文、publicationMarker 与身份。同 workflow/date 幂等；配置冲突报告宿主，不自行改范围。未建批时领取只会 wait。

执行模式（普通定时唤醒与继续执行）：

1. 只使用本机已批准的 planner/runner/adapter 配置与同一私有 journal；不自行扫描、重建或修改店铺范围。
2. 先跑 `run --print-plan` 核对每台手机的会话声明（资源、操作、店铺）。它不连服务端、不操作设备。
3. 用 `run` 起常驻执行：每台手机一个 execution session，后台领取、执行、回传并写状态文件。同一台手机只允许一个 runner；第二个会被本机锁拒绝。
4. 模型会话每档只负责启动、读状态文件和按 blocked 原因处理人工项；不要在模型 turn 内手工拼 claim/execute 循环，也不要让手机动作阻塞在会话里。
5. 结束后以服务器批次状态为准。runner 退出只表示本机没有更多可领动作，不表示整批发布或挂链成功。

验证码立即报告并保留手机现场。用户“已处理”只触发服务器派发的 `verify_human_resolution`，普通发布、切号、收尾继续受 hold 约束。

断线、崩溃、未知结果：先 `recover` 原 action，并保留 journal；已开始的未知步骤不可重做。服务器决定后续只读核验、补发或人工处理。保持原视频身份、账号、批次日期和重试预算。

每条事件与完成回执引用 journal 内实际观察证据。归档选定回执并执行哈希核验；私有 journal 保留在本机。哈希一致表示内容完整，业务成功仍由 ERP 裁定。

按宿主指定职责使用凭据；规划与执行的角色权限隔离尚未实现，现有 Bearer 角色可能同时允许建批。executor grant 约束执行协议中的资源/操作，不代表限制了该凭据所有 API 能力。policy、暂停与预算调整由宿主明确安排。使用固定 Adapter 和经审核的本机配置，不运行旧整店循环、临时补发脚本或含 create 的通用重试。不同手机各起一个执行线程（`runner.py` 用 `threading.Thread`，同一进程内），只有适配器层（`adapters/bridge.py`）起子进程；所有执行入口共享资源控制。

安装工具仅复制本 skill 包到明确目标，不覆盖已有差异内容；宿主另行配置定时唤醒和真实设备授权。Check、配置 Prepare、安装 skill 都不启动手机任务。
