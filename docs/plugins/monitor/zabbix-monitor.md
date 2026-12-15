# Monitor 经 ERP 接入 Zabbix 7.4

## ERP 遥测入口

插件只保存现有 ERP 地址和 API Key。绑定后沿用 `POST /v2/plugin/shops/discover` 自动登记店铺，随后向 `POST /v2/plugin/shops/{shop_id}/telemetry` 提交当前观察值。ERP 验证 readwrite 权限、店铺 scope 和 Monitor 登记，自动创建或匹配 `tts-monitor-<sellerId>` 并链接模板，再通过 Zabbix 官方 Python SDK `zabbix-utils==2.0.4` 转发 `history.push`。SDK 为 MIT 许可证，来源为 [官方仓库](https://github.com/zabbix/python-zabbix-utils)。

上报请求仅有 `items` 数组，每项为 `key` 和 `value`。允许下文的 8 个项键，禁止指定主机、时间、Token 或任意 Zabbix 方法。心跳和活动值只能是数字 0/1，进展值只能是数字 1，店名为不超过 200 字符的文本。重复项键、额外字段和超过 16KiB 的请求被拒绝。ERP 按已鉴权的 Seller ID 构造 Zabbix 主机名。

全部项在 Zabbix 获得逐项成功确认后返回 204。未登记的 Monitor 店铺返回 409，Zabbix 超时、部分拒收或配置缺失返回 503。ERP 对每次 Zabbix API 调用使用 2 秒超时。Monitor 0.4.53 起为整个 ERP 遥测请求预留 10 秒，以覆盖同一次请求里的主机准备和转发。独立心跳仍每 30 秒发送，失败后下一次心跳报告当时的状态。上报失败不参与扫描、规则判断和关停结果。插件诊断日志记录请求耗时和可用的 HTTP 状态码。

Zabbix 继续拥有失联、业务停滞、事件去重、恢复和飞书通知。ERP 不保存心跳或重建告警状态。旧 `POST /v2/plugin/monitor/health` 保持 404。

服务端配置 `TTS_ERP_ZABBIX_URL`，使用 HTTPS 或回环 HTTP 地址。服务凭据通过 `token_service.upsert_credentials` 写入加密凭据库，provider 为 `zabbix`，external_account_id 为 `monitor-relay`。运行时仅通过 `load_credentials` 读取。专用 Zabbix 服务账号需要 Monitor 主机组读写权限、模板组读取权限，以及 `host.get/create/update`、`hostgroup.get`、`template.get`、`history.push` 的 API 权限。已有主机被停用、归属错误或缺少模板时交由运维处理。

模板与飞书动作在服务器配置一次。每家新登记店铺由第一次上报自动建主机，重复请求和并发首次上报复用唯一技术名称。主机显示名使用 `shop_alias`（非空时）或平台店铺名 `account_name`，再附加 ` · Seller ID`；两者均为空时仅显示 Seller ID。显示名按 Zabbix 的 128 字符限制截断名称部分并保留 Seller ID 后缀。别名修改或清空后，下一次遥测请求准备主机时会自动更新已有主机显示名；技术名称和监控归属继续使用 Seller ID。浏览器不再需要 Zabbix Token。上线前需要部署 ERP 转发版本并配置上述服务账号，随后使用新插件传输方式。

正式模板的 `{$TTS.MONITOR.TRAPPER.HOSTS}` 使用 `172.18.0.1,zabbix-web-1`。第一项为当前 Docker 网桥网关，第二项为 Web 容器在专用 Docker 网络中的稳定 DNS 别名，避免容器重建导致 Web IP 变化后拒收。部署时用 `docker exec zabbix-server-1 getent hosts zabbix-web-1` 核对解析；网络重建或服务改名后重新核对网关和别名。Zabbix 官方支持在 [Allowed hosts 中使用 DNS 名称](https://www.zabbix.com/documentation/7.4/en/manual/config/items/itemtypes/trapper)。新建主机及宏更新后，配置缓存可能需要约 60 秒生效，这期间上报返回 503，插件下一次心跳继续尝试。

## 登记与验收

1. 按授权在 Zabbix 导入 [TTS Monitor 模板](zabbix-monitor.yaml)，关闭「删除缺失」。确认服务账号、主机组和允许来源。
2. 通过 `GET /v2/commerce/channel-accounts?view=management&platform=tiktok&source=monitor` 核对登记店铺。首次遥测由 ERP 创建或匹配主机。确认技术名称与 Seller ID 对应。
3. 检查 ERP 返回状态、Zabbix 对应项的接收时间与告警动作。浏览器不配置 Zabbix Token。旧公网直连网关以及 HP desk 上的服务重启步骤见[历史记录](../../archive/2026-12-15/plugins/monitor/zabbix-https-cutover.md)。

## 上报协议

一次 `history.push` 可以包含同一主机的多个项。ERP 在遥测路由开始读取请求时为整批记录接收时间，并为每项附上相同的 `clock` 和 `ns`。Zabbix 按该时间保留历史顺序，延迟转发的旧批次不会成为较新批次之后的最新值。插件请求仍只发送项键和值。Zabbix JSON-RPC 响应必须逐项校验。

| 项键 | 值和发出时机 |
| --- | --- |
| `monitor.heartbeat` | 每 30 秒发 `1`（运行）或 `0`（主动停止），状态变化时也立即尝试上报。 |
| `monitor.shop.name` | 文本店名。使用 Seller ID 匹配主机，店名变化不改变归属。 |
| `monitor.stage.activity[<stage>]` | `0` 表示无需观察。首次进入观察或有真实进展时发 `1`。阶段为 `scan`、`evaluate` 或 `close`。重复开始、失败和定时心跳不发送此项。 |
| `monitor.stage.progress[<stage>]` | 同一阶段有真实进展或完成时发 `1`，供已触发事件判断恢复。首次开始不发送。 |

阶段状态和计时由同一项更新。真实进展时发送活动值和进展脉冲。完成时同批结束观察并发送进展脉冲。预期阶段变化、失败重试、停止和恢复由插件报告原有业务事件产生，心跳独立于扫描和关停队列。上报失败不阻塞业务，历史心跳不重放。

## 启用与验收告警

在 Zabbix 建独立的触发器告警动作，同时筛选 `TTS Monitor shops` 主机组和事件标签 `service=tts-monitor`。问题动作仅执行一步，恢复动作发送一次，均使用现有 Feishu 媒介和指定收件组。故障消息展示主机显示名及阶段。

- 心跳初次收件后才具备失联基线。失联窗口为 135 秒，给 Zabbix 的 30 秒评估周期和飞书投递留时间。端到端 180 秒目标以现场收件验证为准。
- 业务阶段连续 180 秒无真实进展时判异常。主动停止期间仅检查失联。已打开的业务故障只有在插件运行且同一阶段收到近期真实进展时才发送恢复通知。
- 用测试店铺验证四类场景：关闭浏览器后失联，在线时扫描卡住，主动停止后仅保留失联检查，收到真实进展后发送恢复。验证正常换阶段、重复开始及普通心跳都不会把故障误报为恢复。还应验证错误店铺凭据和非上报 API 方法被拒绝。
- 验证公网 HTTPS、同一故障的通知去重和恢复消息后，再将动作应用到已登记的真实店铺。扫描周期超过 180 秒的配置须先检查，以免正常等待被判为无进展。

## 旧直连方案的隔离验证记录（仅作历史参考）

2026-11-05 在 HP Desk 上使用独立的 Zabbix 7.4.15 数据库和 Docker 网络完成验证。受限 Token 可写所属店铺并持久化中文店名，越权店铺和其他 API 方法被拒绝。扫描保持在线但停滞时，195 秒后送达一条告警。主动停止后停止心跳，161 秒后送达一条失联告警。重新发送停止心跳只恢复失联事件，重新运行也不提前恢复扫描事件。扫描收到真实进展后才恢复。两个故障各送达一次告警和一次恢复，接收端为隔离网络内的测试 Webhook。

参考 [Zabbix 模板导入](https://www.zabbix.com/documentation/7.4/en/manual/xml_export_import/templates)、[上报 API](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/history/push) 和 [恢复动作](https://www.zabbix.com/documentation/7.4/en/manual/config/notifications/action/recovery_operations)。
