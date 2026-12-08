# Prompt、skill、memory 切换包

此目录交付可版本化的新指令。开发不会直接覆盖 `C:/Users/Administrator/.minimax` 的运行文件；切换需和旧 cron 排空、执行授权、首个批次验收同时进行，避免两套指令都持有手机控制权。

## Harness 规划与执行 prompt

两种入口分开配置。ERP 不扫描 Windows 素材目录；只有执行轮询、没有首次建批时，会一直返回 wait。规划入口使用已批准的店铺、账号和日期化素材源配置。当前通用角色可能让同一 API 凭据同时建批和执行；用户已明确延期独立权限隔离，本轮的入口分工是操作约定，不能当作权限保证。

每日规划 prompt：

```text
执行 tiktok-daily-executor 的规划模式，业务日期按 Asia/Shanghai 确定。
新流程不需要规划入口：发布机按 prompt 给定的店铺目录本地扫描，发送前逐条占位。历史冻结批次仍可使用已批准的规划配置、离线 manifest、preview 与 submit。
日期化 sourceId 和本机素材映射保持稳定，不覆盖旧批次依赖的目录。
同一天重入查询原批次；丢失响应以同一 journal 请求 key 恢复，不改变清单、分配或 publicationKey 来绕过冲突。
空源、缺文案、配置冲突或结果未知时报告具体原因，不自行缩小范围或生成替代批次。
规划完成仅汇报 batchId 与服务端统计；设备操作交给独立执行入口。
```

定时执行 prompt：

```text
执行 tiktok-daily-executor skill 的一次有界工作循环。
从 ERP 读取当前执行授权与动作；没有工作时按 retryAfterSeconds 结束，等待 harness 下次唤醒。
只执行服务端领取的动作，使用冻结输入、会话 token、ownerGeneration、inputHash 和 controlVersion。
按 skill 的持久 journal 和心跳流程执行；不可逆动作前必须取得步骤许可。
若上次结果不确定，先查询原 action 和 journal，不重复提交发布或挂链创建。
验证码只上报证据并停止该设备，由人工处理。ack 不代表已解决。
人工申请复查后只执行系统返回的 verify_human_resolution；不能凭聊天“好了”自行解锁。
汇报 ERP 返回的逐维度统计、人工事项和下一步；不要把 submitted 算成 publishedVerified。
不要自行改范围、重新分配账号、增加补发次数、重开旧脚本或清理有 hold 的手机。
```

这个定时任务由用户配置在 agent harness。它不绑定旧 conversation ID；新会话读取 ERP 与本地 journal 即可继续。系统不会向已退出的模型强行推送一段“恢复指令”。

当前交付使用这些 CLI 原语由 harness 组合，不另建 ERP 内的规划定时器或常驻执行循环。每次唤醒采用宿主明确的动作数量/最长时长预算，结束时保留 journal 与服务器返回的 retryAfterSeconds；恢复入口先 recover 原动作。执行入口只领取设备租约并本地扫描当天目录，不能因轮询 wait 自动扩大范围，也不能手工构造计划。

## 既有文件的调整

| 对象 | 切换修改 |
|---|---|
| `.minimax` 中每日各店发布 cron prompt | 替换为统一 skill 入口，删除分配/日期/tag/三轮循环/设备恢复的自行决策；先禁用旧直接执行 cron，保留历史 |
| 每日挂链 cron prompt | 领取系统的 scan/link/verify，不按当天目录自行开始整店挂链；已创建结果未知只能查读 |
| 原手机发布 skill | 将可复用单视频动作放入受许可适配器；领取、租约和完成统计归统一 skill/API |
| 原挂链 skill | 保留店铺识别与核对知识，创建操作只允许 create_once；页面读取重试不能包住创建写入 |
| `.minimax/agents/mavis/memory/MEMORY.md` 及真正加载的相关 memory | 删除冲突的调度、设备绑定、运行中状态和恢复轮数副本；只保留系统入口、人工流程及已验证的操作知识 |
| 历史 session、逐日归档与原始日志 | 保留只读，不批量重写成新系统历史，也不把未知项导入为待发 |

## Memory 最小替换段

```text
每日 TikTok 发布与挂链以 tts-erp 每日发布控制台为任务真相源。
执行入口为 tiktok-daily-executor skill；harness 定时唤醒后先查询 ERP。
设备/账号/分配/发布和挂链状态/补发预算/验证码 hold 不在 memory 保存活动副本。
验证码必须人工处理，用户在页面交还控制并请求复查后，由系统允许的复查动作判定。
交接只记录 batchId、incidentId、证据位置和系统页面链接；下次以最新服务器事实为准。
```

永久停用、素材来源、业务规则变更须通过受控配置与新计划反映；不得只修改 prompt 后让新旧执行器产生不同解释。原手工单条发布 prompt 已随该子系统下线移除，每日执行器不继承其人工确认、手动重试或提交后不可取消的合同。

## 实施与验收记录

先按 [rollout.md](rollout.md) 排空旧任务并记录禁用的 cron/job 标识，再安装完整 skill 包和配置两种 harness 入口。线上 `.minimax` 文件、实际加载副本、用户 webhook 与真机验收均是外部步骤；仓库中这些文档不是它们已变更的证据。

长会话交接记录采用 `业务日期 / batchId / 最近核对时间 / 未解决 incidentId / 原 actionId / 私有 journal 位置 / 证据归档位置 / 下一次唤醒条件`。新会话先读取 ERP，再核验本地未回传收据。任务汇报逐项列出计划、提交待确认、平台确认、挂链确认、音乐例外、收尾及人工阻塞；`complete`、`partial`、仍在途分开，不用“程序退出正常”替代业务结论。历史事故的日期、设备、证据和修复版本继续保留在归档中，活动记忆只指向现行合同与未完成事项。
