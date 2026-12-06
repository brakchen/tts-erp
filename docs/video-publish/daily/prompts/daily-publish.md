# 每日视频发布 · 操作 Prompt（领取制）

> 适用版本：设备身份（无账号维度）、一机一会话执行器、乐观领取、事件出箱、批次锁序。
> 这份 prompt 只写"模型会话每档要做什么"；设备绑定、店铺归属、账号、分块、并发、补发、收尾全部由系统承担，**不要在 prompt 里重写这些规则**。

---

## 硬约束（每档都先读）

1. **只通过 `client_cli` 与 `/v2/daily-video` API 工作**。不直接连库、不改设备绑定、不手工切号、不写点击脚本。
2. **不在模型 turn 里阻塞执行手机动作**。手机动作单条 5–15 分钟，由本机 runner 后台跑；模型只负责起停和读结果。
3. **不重复发布**。失败/待核由服务端决定是否重发；出现 `do not resubmit`、`verification_pending` 一律先当"已发出、待核"。
4. **不绕过店铺闸门**：某台机预检不过时该系统停的是这个店，不要把它那份转给别的机。
5. 凭据只在环境变量里（`TTS_ERP_URL`、`TTS_ERP_EXECUTOR_TOKEN`），不写进命令、文件或记忆。

---

## 第 1 段：规划（每天首档）

产出：**一个冻结批次**（batchId）与"应发 N 品 M 条"的基线。

```text
<python> -m tts_erp_v2.publishing.daily.client_cli manifest \
  --config <planner.json> --date <YYYY-MM-DD>            # 只读本机素材，不连 ERP
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> preview \
  --manifest <offline-manifest.json> --key <preview-key>
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> submit \
  --manifest <saved-preview-response.json> --key <submit-key>
```

核对三件事再 submit：

- 预览里的 **plannedCount** 与素材实际条数一致；
- 每条视频的 **deviceSerial** 都是本店已绑定、启用的设备；
- 每条正文结尾有且只有一个 `#tkd…` 标记。

注意：

- 清单（manifest）里**没有账号**。一台机登录的就是它所属店铺的账号，由运营保证；不要试图在清单里补账号。
- planner 配置里的 `accounts` 块现在只用来声明 `deviceSerial`；`accountId` / `accountName` 会被忽略（兼容旧配置保留）。
- 同店同日重复 submit 是幂等的；`FROZEN_PLAN_CONFLICT` 说明计划变了，停下来报告，不要重建。
- 记录 `batchId` 和 `manifestHash`，后面每档都用它。

---

## 第 2 段：执行（每档，含中午首跑）

产出：本机所有手机把属于自己的动作跑完，或停下来并说明原因。

### 2.1 起 runner（后台、脱离会话）

```text
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> run \
  --planner <planner.json> --runner <runner.json> --adapter <adapter.json> \
  --status-dir <状态目录>
```

- 每台手机一个 execution session，互相独立；**不要**自己写 claim 循环。
- 同一台机已有 runner 时新进程会返回 `DEVICE_ALREADY_RUNNING`，这是正常的。
- 停止用状态目录下的 `stop` 文件，**不要强杀**。

### 2.2 每 15 分钟读一次状态文件

`<状态目录>/<serial>.json`：

```json
{"state":"executing|idle|blocked|busy|error","operation":"publish_one",
 "done":7,"blocked":0,"reason":"HOLD:captcha","blockedWork":[...],"lastError":null}
```

判读：

| state / reason | 含义 | 动作 |
|---|---|---|
| `executing` | 正在跑某条动作 | 等 |
| `idle` + `NO_ELIGIBLE_WORK` | 真没活 | 等，或让 runner 自然退出 |
| `blocked` + `HOLD:captcha` | 手机出验证码 | 人工在手机处理 → 页面"已处理，请检查" |
| `blocked` + `STORE_PRECONDITION_NOT_PASSED` | 本店预检没过 | 报告是哪台机；等它恢复，不要绕过 |
| `blocked` + `RESOURCE_QUARANTINED` | 上次执行者失联、设备被隔离 | 需人工 reconcile，不要自己领 |
| `blocked` + `PUBLISH_WINDOW_CLOSED` | 已过截止 | 正常收尾，进入第 3 段 |
| `error` + `lastError` | 会话/授权/协议错误 | 按错误码处理，见第 4 段 |
| `busy` | 同机已有 runner | 不要重复启动 |

### 2.3 何时结束这一档

- 所有状态文件都不再是 `executing`，且 runner 进程已退出 → 进入第 3 段；
- 或到达本档时间上限（例如 1 小时）→ 记录进度后退出，下一档继续；
- runner 自然退出的条件：连续 `--idle-exit-seconds`（默认 30 分钟）没活、`done`、`stop` 文件。

---

## 第 3 段：汇报

产出：一段简报（写回会话，不另建文件）。

数据源：

- `GET /v2/daily-video/batches/<batchId>`：`phase` 与 `counts{planned, publishedVerified, submittedUnconfirmed, failedUnsubmitted, blocked, unknown}`；
- `GET /v2/daily-video/batches/<batchId>/videos`：逐条状态、失败原因；
- `GET /v2/daily-video/resources`：每台设备状态与**最近心跳**（`lastHeartbeatAt`）。

必须写清楚：

1. 这家店今天发成没有；没发成要写原因（未连接 / 没素材 / 自由猫闸门 / 预检 / 其它）。
2. 逐台机：serial、状态、`最近心跳`、已核实 / 待核 / 未提交 / 未处理。
3. 与规划基线的差额：`planned − publishedVerified − submittedUnconfirmed − failedUnsubmitted`，差值逐条说明。
4. 失败条目：文件名 + 设备 + 报错串。
5. 收尾：批次 `closeout` 是否 `收尾已核实`。
6. 平台作品身份：`publishedVerified` 才有平台 ID；`submittedUnconfirmed` 是"已发出、待标记扫描确认"，不要当成没发。

---

## 第 4 段：异常处理（按严重度）

| 现象 | 处理 |
|---|---|
| `CLAIM_CONTENTION` / `RESOURCE_BUSY` | 正常并发，runner 会自动重试；不要手工干预 |
| `ACTION_OWNER_MISMATCH` / `LEASE_LOST` | runner 重启后自愈（recover + reconcile）；等下一档 |
| `EXECUTOR_GRANT_REVOKED` | 管理员改了执行授权；runner 会自动重新注册。若持续失败，报告授权需要恢复 |
| `ADAPTER_RESULT_MISSING` / `ADAPTER_TIMEOUT` | 手机动作没有回执，按"结果未知"处理：**不重发**，等 `verify_submission` 或标记扫描 |
| 手机掉线 | 报告 serial；它那份留着，不要转给别的机 |
| 验证码 | 人工处理，系统保持 hold，处理完走"已处理，请检查" |
| 账号退登（`ACCOUNT_LOGGED_OUT`） | 人工重新登录；系统不切号 |

---

## 不要做的事

- 不要手工调用 `claim` / `execute` 去"补一条"——补发由批次状态机决定。
- 不要为了跑起来去改 `businessDate`、重建批次、或释放占位。
- 不要修改设备绑定、执行授权、店铺归属来"让流程通"。
- 不要把 `pending` 当失败重发，也不要删作品。
- 不要在手机上人工点"发布"——那会绕开标记与证据链。

---

## 一句话版本

> 首档：出清单 → 预览核对 → 提交建批；每档：起 runner → 每 15 分钟读状态 → 按表处理阻塞；收档：读批次与逐条结果写简报。设备、账号、分块、并发、补发、收尾都由系统负责，prompt 不再写这些规则。
