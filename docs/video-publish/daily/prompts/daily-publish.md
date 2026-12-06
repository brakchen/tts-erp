# 每日视频发布 · 操作 Prompt（发布机自述）

> 适用版本：系统不做计划、不冻结逐视频清单；发布机按店铺目录自行决定发什么，
> 发送前向系统占位、发送后回传事实。这份 prompt 只写"每档模型会话要做什么"。
> 素材目录、设备绑定、并发、防重、补发轮次、收尾都由系统与 runner 承担，
> **不要在 prompt 里重写这些规则**。

---

## 硬约束（每档都先读）

1. **只通过 `client_cli` 与 `/v2/daily-video` API 工作**。不直接连库、不改设备绑定、不手工切号、不写点击脚本。
2. **不在模型 turn 里执行手机动作**。手机动作单条 5–15 分钟，由本机 runner 后台跑；模型只负责起停和读结果。
3. **不重复发布**。已占位/已发出的视频由服务端按 `(日期, 店铺, 视频 hash)` 拒绝第二次；出现 `pending` 一律先当"已发出、待核"。
4. **系统不存计划**：没有"应发 N 品 M 条"的基线。素材数由 runner 扫描后写进状态文件（`lastFacts.scanned`），报告引用它。
5. 凭据只在环境变量里（`TTS_ERP_URL`、`TTS_ERP_EXECUTOR_TOKEN`），不写进命令、文件或记忆。

---

## 第 1 段：起 runner（每档）

产出：本机所有手机各自进入领取循环，或明确说明为什么不能起。

```text
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> run \
  --planner <planner.json> --runner <runner.json> --adapter <adapter.json> \
  --status-dir <状态目录>
```

- `planner.json` 声明**店铺 → 素材目录**与**店铺 → 设备**：
  `sources[].directory` 可以是品类根目录（如 `D:/素材/7店/老品`），runner 会自动补
  `/<业务日期>`；也可以直接写带日期的目录。多品类就写多个 source。

```json
{"stores":[{"shopPk":7,
  "sources":[{"sourceId":"7-old","directory":"D:/素材/7店/老品","allowedRoot":"D:/素材/7店"},
             {"sourceId":"7-new","directory":"D:/素材/7店/新品","allowedRoot":"D:/素材/7店"}],
  "accounts":[{"deviceSerial":"<硬件序列号>","enabled":true}]}]}
```
- `runner.json` 只声明可打印范围的超集（资源、操作、店铺）；`adapter.json` 是手机侧私有配置。
- 每台手机一个 execution session，互相独立；**不要**自己写 claim 循环。
- 同一台机已有 runner 时新进程返回 `DEVICE_ALREADY_RUNNING`，这是正常的。
- 停止用状态目录下的 `stop` 文件，**不要强杀**。

批次不需要手工创建：runner 启动时先宣告当天（`POST /batches {businessDate, selfReported:true}`），
重复宣告不会建第二个；只有带 `selfReported` 的批次才会派生发布运行。

### runner 内部做了什么（模型不需要重复）

1. 领取 `publish_device`（设备租约）→ 预检（屏幕/验证码/退登）；
2. 扫描 planner 指定目录，按 SPU 连续分块，只保留本机那一份；
3. 逐条：向服务端**占位**（`(日期,店铺,视频hash)`，状态 `sending`）→ 手机发布 → 回传结果；
   占位返回 `posted/pending/failed_limit` 的条目直接跳过，不重复发布；
4. 一批跑完后回传汇总（`scanned/published/skipped/failed/unknown`）；
5. 服务端按失败数决定是否再跑一轮（最多 3 轮），最后派收尾（关 TikTok、回桌面）。

---

## 第 2 段：每 15 分钟读状态

`<状态目录>/<serial>.json`：

```json
{"state":"executing|idle|blocked|busy|error","operation":"publish_device",
 "done":1,"blocked":0,"reason":null,"lastError":null,
 "lastResult":"settled","lastFacts":{"scanned":21,"published":20,"skipped":1,"failed":0,"unknown":0}}
```

判读：

| state / reason | 含义 | 动作 |
|---|---|---|
| `executing` | 正在跑某条动作 | 等 |
| `idle` + `NO_ELIGIBLE_WORK` | 今天这台机没活了 | 等，或让 runner 自然退出 |
| `blocked` + `HOLD:captcha` | 手机出验证码 | 人工在手机处理 → 页面"已处理，请检查" |
| `blocked` + `STORE_PRECONDITION_NOT_PASSED` | 本机预检没过 | 报告是哪台机；等它恢复 |
| `blocked` + `RESOURCE_QUARANTINED` | 上次执行者失联、设备被隔离 | 需人工 reconcile，不要自己领 |
| `blocked` + `PUBLISH_WINDOW_CLOSED` | 已过截止 | 正常收尾，进入第 3 段 |
| `error` + `lastError` | 会话/授权/协议错误 | 按错误码处理，见第 4 段 |
| `busy` | 同机已有 runner | 不要重复启动 |

何时结束这一档：

- 所有状态文件都不再是 `executing`，且 runner 进程已退出 → 进入第 3 段；
- 或到达本档时间上限（例如 1 小时）→ 记录进度后退出，下一档继续；
- runner 自然退出：连续 `--idle-exit-seconds`（默认 30 分钟）没活、`done`、`stop` 文件。

---

## 第 3 段：汇报

产出：一段简报（写回会话，不另建文件）。

数据源：

- 状态文件里的 `lastFacts`：本次扫描条数、已发、跳过、失败、未知；
- `GET /v2/daily-video/batches/<batchId>`：`phase` 与 `counts{planned, sending, publishedVerified, submittedUnconfirmed, failedUnsubmitted, blocked, unknown}`；
  **`planned` 现在是"今天已占位登记的视频数"，不是应发基线**；
- `GET /v2/daily-video/batches/<batchId>/videos`：逐条的 `videoHash`、`videoPath`、设备、提交时间、失败原因；
- `GET /v2/daily-video/resources`：每台设备状态与最近心跳。

必须写清楚：

1. 这家店今天发成没有；没发成要写原因（未连接 / 没素材 / 自由猫闸门 / 预检 / 其它）。
2. 逐台机：serial、状态、最近心跳、扫描条数、已发 / 跳过 / 失败 / 未知。
3. 跳过与未发的逐条说明：`posted` 是重复跳过，`pending` 是"已占位但结果未定"，`failed_limit` 是补救轮次用完。
4. 失败条目：`videoPath` + 设备 + 报错串。
5. 收尾：批次 `closeout` 是否"收尾已核实"（手机已关 TikTok 并回桌面）。
6. 平台作品身份：`publishedVerified` 才有平台 ID；`submittedUnconfirmed` 是"已发出、待标记扫描确认"，不要当成没发。

---

## 第 4 段：异常处理（按严重度）

| 现象 | 处理 |
|---|---|
| `CLAIM_CONTENTION` / `RESOURCE_BUSY` | 正常并发，runner 会自动重试；不要手工干预 |
| `ACTION_OWNER_MISMATCH` / `LEASE_LOST` | runner 重启后自愈（recover + reconcile）；等下一档 |
| `EXECUTOR_GRANT_REVOKED` | 管理员改了执行授权；runner 会自动重新注册。若持续失败，报告授权需要恢复 |
| `PUBLICATION_IN_PROGRESS` | 同一条正在另一台机/另一会话发；不要重发 |
| `PUBLICATION_UNRESOLVED` | 上次结果未知；等标记扫描或人工核对，**不要**重新点发布 |
| `ADAPTER_RESULT_MISSING` / `ADAPTER_TIMEOUT` | 手机动作没有回执，按"结果未知"处理：**不重发**，等 `verify_submission` 或标记扫描 |
| 手机掉线 | 报告 serial；它那份留着，不要转给别的机 |
| 验证码 | 人工处理，系统保持 hold，处理完走"已处理，请检查" |
| 账号退登（`ACCOUNT_LOGGED_OUT`） | 人工重新登录；系统不切号 |

---

## 不要做的事

- 不要手工调用 `claim` / `execute` 去"补一条"——补发轮次由服务端按失败数决定。
- 不要为了跑起来去改 `businessDate`、重建批次、或释放占位。
- 不要修改设备绑定、执行授权、店铺归属来"让流程通"。
- 不要把 `pending` 当失败重发，也不要删作品。
- 不要在手机上人工点"发布"——那会绕开占位与证据链。

---

## 一句话版本

> 每档：起 runner → 每 15 分钟读状态 → 按表处理阻塞；收档：读 `lastFacts` 与批次明细写简报。
> 素材由发布机按 prompt 给定的店铺目录自行扫描；系统只记设备租约、发送占位与发送事实，不再维护计划。
