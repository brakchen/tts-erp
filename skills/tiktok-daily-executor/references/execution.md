# 规划、执行与恢复

宿主需配置私有 Python、`TTS_ERP_URL`（ERP 根地址，可含 `/tts`）和 `TTS_ERP_EXECUTOR_TOKEN` 环境变量。除 localhost 开发实例外使用 HTTPS。凭据由宿主注入，不写配置、manifest、命令参数或日志。以下 `<python>` 为该私有解释器，`<journal>` 为当前用户私有路径。

规划与执行是操作职责约定，当前没有保证两个角色在所有 API 上互斥。宿主明确分配规划职责后才建批。

## 当日首次规划

1. 使用已批准、已按日期展开的 planner 配置构建 manifest，保存 JSON。完成标准是全部已批准源目录和账号份额均在计划内，源文件 SHA256、正文、caption 来源齐备。
2. 发送 preview，保存返回 JSON；核对数量、账号、正文和每视频 `#tkd...` 精确标记。preview 不发布视频。
3. 将保存的 preview 返回交给 submit。相同 workflow/date、相同计划幂等，冲突需报告宿主。完成标准是服务端返回 batch 身份。

```text
<python> -m tts_erp_v2.publishing.daily.client_cli manifest --config <dated-planner.json> --date YYYY-MM-DD
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> preview --manifest <offline-manifest.json> --key <stable-preview-key>
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> submit --manifest <saved-preview-response.json> --key <stable-submit-key>
```

ERP 不扫描本机目录。若宿主尚未配置当日规划，执行会话遇到 `wait` 应报告未建批，不临时扩大职责。系统不会因安装 skill 而出现定时唤醒。

## 普通执行

```text
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> register --config <dated-runner.json> --key <stable-registration-key>
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> claim --session <id> --key <new-claim-key>
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> execute --session <id> --action-id <id> --config <dated-adapter.json>
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> execute --session <id> --action-id <id> --config <dated-adapter.json> --live
```

先 dry-run 核对服务器返回的 operation、批次、资源和 inputHash。真正执行还需本机 `allowExecution:true` 与服务端逐步许可。每次新 claim 使用新 key；只有响应丢失重试同一个请求才复用 key。注册、preview、submit 也保留各自稳定 key，journal 自动保存其 requestId。

手机资源同时声明 `device:<serial>` 和所有 `account:<stable-id>`；浏览器资源同时声明 `browser:shop:<shopPk>` 与 `link:global`。声明是服务端持久 grant 的子集，客户端不能凭配置获得权限。

手机 prepare→submit→observe 整段占设备，长动作自动续租；挂链只按 read→create_once→verify 执行。客户端退出码 0 只代表协议调用完成，成功以服务端业务状态为准。`wait/hold/done` 使用 reason、retryAfterSeconds 决定等待或汇报，不自行补造动作。

## 失联、未知结果与验证码

```text
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> recover --session <id> --action-id <id>
```

保留同一私有 journal。先 recover 原 action，回放仅限收据/outbox；未知 submit/create 不重做。保持原 batch 日期、publicationKey、账号和 sourceId，等待服务器派发只读核验、补发或人工处理。

验证码立即报告并保留现场。用户交还设备后仍由服务器派发 `verify_human_resolution`；普通发布、切号、收尾继续受 hold 限制。对外归档用 [证据命令](evidence.md)，不发送 journal。
