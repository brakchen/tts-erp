# tts-erp

面向 TikTok Shop 运营团队的 ERP。同步店铺交易和妙手采购数据，接收浏览器插件采集的广告、订单与 1688 数据，提供经营分析、财务核对、售后跟进、内容资产和每日发布工作台。

[页面与数据来源](docs/guides/current-pages.md) · [开发与测试](docs/guides/agent-testing.md) · [API 契约](docs/api/external-api.md) · [部署与恢复](docs/ops/tts-erp.md) · [文档中心](docs/README.md)

## 从哪里开始

| 需求 | 入口与判断依据 |
| --- | --- |
| 看今天的经营情况 | 经营驾驶舱看跨店趋势，在 SPU ROI 内切换「全店经营」和「重点关注」，查看商品明细并维护关注名单。先检查同步进度，再比较相同越南日期范围。 |
| 查一笔钱 | 财务中心从订单追到交易、账单与打款。单独核对 1688 采购退款时进入「1688 退款核对」。 |
| 查售后异常 | 售后管理查看异常、签收批次与证据。跟进记录保存在 ERP。 |
| 维护采购与采集 | 采购工作台维护采购价，广告日明细核查采集，运行配置维护规则，拦截监控查记录。 |
| 排查任务 | 定时任务查看周期、批次、目标和尝试。中断批次按[恢复手册](docs/ops/tts-erp.md#中断批次核查与恢复)核实。 |
| 管理内容 | 资产管理、数字人和换装视频提供素材。每日发布与设备绑定见[执行架构](docs/video-publish/daily/architecture.md)。 |

登录[生产工作台](https://chen.daqiangplatform.com/tts/v2/auth/login)后，服务端按权限生成菜单。下文路径均相对服务根地址，公网带 `/tts` 前缀，本地示例使用未配置前缀的回环实例。查看全部入口、权限和数据来源请读[页面索引](docs/guides/current-pages.md)。

## 数据如何到达页面

| 生产者 | 写入与处理 | 页面怎样使用 |
| --- | --- | --- |
| Sync Worker | TikTok Shop 的订单、物流、售后与财务，妙手包裹和采购价，汇率、费率与预测 | 驾驶舱、SPU、售后和财务按不同日期与覆盖范围读取 |
| Chrome 扩展 | 广告、订单、1688 和拦截数据通过独立接入接口写入 `plugin` | 广告明细核对快照，1688 核对采购退款。插件订单与平台订单保留各自的来源 |
| 运营人员 | 在 ERP 内维护采购价、关注集合、授权、配置和跟进记录 | 页面同时受角色和功能权限约束。提交跟进不会对店铺发起退款 |
| 内容服务与设备 | 媒体文件存入 MinIO，RunningHub 处理生成任务，授权设备领取每日发布任务 | [资产库](docs/design/media-asset-library.md)、[换装视频](docs/api/runninghub.md)和[每日发布](docs/video-publish/daily/architecture.md)各有自己的任务与状态 |

生产应用机运行 Nginx、FastAPI 和独立 Sync Worker。Nginx 提供版本化前端资源，业务数据存入云 PostgreSQL，MinIO 位于同一云主机。前端、API 和 Worker 的运行版本按[部署手册](docs/ops/tts-erp.md)核实。

### 对账前先确定三个范围

1. **时间。** SPU 和驾驶舱按越南自然日归属订单，日期区间包含结束日。今天的数据会更新。驾驶舱概览默认最近 7 日，包含今天。财务中心首屏看最近 7 个完整日，账单按出账时间、打款按付款时间。跨期查单请保留店铺和订单编号。
2. **金额。** 当前净利润、V15 预计净利润、账单结算额和打款金额回答不同问题。整店预测扣整店广告费，包含未归属商品的消耗。关注视图按当前完整名单回看所选日期，汇总只扣名单内商品的广告费。搜索和翻页只改变明细。成本只取有效维护价（`procurement.manual_product_costs` 当前记录），缺失时按 40 CNY/件估算。详见[盈利公式](docs/business/spu-profitability.md)和[财务数据来源](docs/design/finance-direct.md)。
3. **完整性。** 先看全局同步进度，再查对应来源。广告看[已完成轮次](docs/ops/analytics-sync.md)，售后先看[参与统计的店铺](docs/api/external-api.md#售后签收统计覆盖范围)，再核对[订单、物流和售后共同水位](docs/ops/after-sales-v2.md)，财务查已核实的账单版本。服务健康或任务成功本身不能证明某店的数据已齐。

## 本地快速开始

后端需要 Python 3.13+。本地隔离测试使用 PostgreSQL 18，前端使用 Node.js 22 和 npm。Linux 或 Windows 的 WSL 中在 Linux 原生文件系统上执行。其他环境可提交 PR 使用 CI。独立插件和手机执行器是 Git 子模块，按需初始化，见 [.gitmodules](.gitmodules)。

### 只跑测试

在仓库根目录先做体检。缺少依赖时按[本地环境指南](docs/guides/agent-testing.md#5-本地测试环境可选)安装，重新体检通过后再运行测试。Windows 主机可先执行 `pwsh scripts/envsetup/check-local-test-env.ps1`。

```bash
bash scripts/envsetup/check-local-test-env.sh
export PG_DOCKER=''
bash scripts/test_isolated.sh fast tests/accounts/test_passwords.py
```

隔离入口读取测试配置，从 `tts_erp_test_template` 为每轮创建临时库。禁止把测试指向生产、共享库或把模板库用作应用库。按改动选测与刷新模板见[命令参考](docs/guides/commands-reference.md)。

### 看页面和接口

本地回环实例另需可用的开发库、独立的 `.env` 和调试账号。[登录准备（§6.3）](AGENTS.md)和[本地启动步骤](docs/guides/agent-testing.md#62-跑回环实例页面与接口手动验证)说明所需配置。仅有 `.env.test` 时可以先跑隔离测试。不要复制生产连接串或把密钥写入仓库。

```bash
npm ci --include=dev --prefix frontend
bash scripts/build_frontend.sh
.venv/bin/python -m uvicorn tts_erp_v2.app:app --host 127.0.0.1 --port 9877
```

访问 [健康检查](http://127.0.0.1:9877/healthz) 确认服务响应，再打开[登录页](http://127.0.0.1:9877/v2/auth/login)。启动 API 不会启动同步 Worker，也不会自动填充业务数据。

## 调用 API

脚本可在支持密钥的接口使用 Bearer 或 `X-API-Key`。浏览器使用服务端会话，写请求还须带 `X-Requested-With: tts-erp`。[密钥管理](docs/design/api-key-auth-design.md)说明本地密钥的创建、保存和失效。有效会话优先于 Bearer，Bearer 优先于 `X-API-Key`。财务中心与 1688 退款核对需要相应页面权限的站点会话，单独用 API key 无法访问。

在新终端安全注入本地只读密钥。`TTS_ERP_KEY` 仅是本例的客户端变量。先查询店铺列表，将目标店铺的 `id` 赋给 `SHOP_PK`。这是接口参数 `shop_pk` 所需的内部主键，平台 `shop_id` 另有用途。

```bash
base=http://127.0.0.1:9877
curl -fsS -H "Authorization: Bearer ${TTS_ERP_KEY:?请设置本地只读密钥}" \
  "$base/v2/commerce/channel-accounts?platform=tiktok"

# 将 SHOP_PK 设为上一步返回的目标店铺内部主键
curl -fsS -H "Authorization: Bearer $TTS_ERP_KEY" \
  "$base/v2/commerce/sales-orders?shop_pk=${SHOP_PK:?请选择店铺}&limit=20"
curl -fsS -H "Authorization: Bearer $TTS_ERP_KEY" \
  "$base/v2/analytics/spu-roi?report_version=2&view=overview&profit_basis=model&shop_pk=$SHOP_PK&limit=20"
```

| 现象 | 先查什么 |
| --- | --- |
| 401 或跳回登录页 | 会话是否过期、请求是否带有效凭据、本地 HTTP 的 Cookie 配置 |
| 403 | 角色、页面权限、是否仅支持会话，以及写请求的 CSRF 头。生成清单中的角色只覆盖路由策略 |
| 422 | 参数组合，例如 `scope=all` 和 `shop_pk` 互斥。关注报表在上面的 V2 单店请求后追加 `&scope=focused` |
| 503 或空白指标 | 核对错误码、汇率快照、数据水位和估值覆盖。缺失值不能填零 |
| 手动触发后数据没变 | 先看任务是否仅被受理。按批次号查目标和业务尝试，再核对实际数据时间。遇到 409 先刷新，避免重复提交 |

`/v2` 是 API 路径前缀，SPU 报表固定 V2 契约：`report_version=2` 可传可不传（其他值 422），但仅有 `page:focused-spus` 的会话读取关注报表必须带上。核对结果时先看 `meta.reportScope`，详见[范围与权限](docs/api/external-api.md#spu-roi-报表-v2)。

参数表见[生成的端点清单](docs/api/_generated/endpoints.md)，访问限制、分页、错误和示例见[外部 API](docs/api/external-api.md)。运行实例的 `GET /endpoints` 可核对已挂载的路由。

## 维护入口

| 要改什么 | 从哪里读起 |
| --- | --- |
| 页面、菜单与角色 | [前端工程](frontend/README.md)、[页面注册与导航](tts_erp_v2/accounts/pages.py)、[接口与页面映射](tts_erp_v2/accounts/route_pages.py)、[访问策略](tts_erp_v2/access/_policy.py) |
| 同步与恢复 | [任务注册表](tts_erp_v2/sync_worker/registry.py)定义周期和 `queued`。定时、API 和 CLI 共用排队入口，`integration.sync_runs` 记批次，`integration.sync_jobs` 记业务尝试。详见[进程架构](docs/architecture/process-architecture.md) |
| 广告、订单、1688、拦截采集 | [插件契约](docs/api/dumps-data-contract.md)与[外部 API](docs/api/external-api.md)。对应前缀为 `/v2/analytics/sync`、`/v2/order-sync`、`/v2/alibaba-sync`、`/v2/intercept` |
| 盈利与财务 | [SPU 请求与计算](docs/design/spu-profitability-technical-design.md)、[V15 核对](docs/business/profit-forecast-audit.md)、[财务切换观察项](docs/ops/rollout-followups.md) |
| 数据结构、凭证和生产安全 | [数据库索引](docs/schema/README.md)、[安全指南](docs/guides/agent-safety.md)、[店铺授权](docs/api/tiktok-shop-oauth.md)。凭证统一经过 `tts_erp_v2.proxy.token_service` |
| 测试、提交、发布 | [AGENTS.md](AGENTS.md)、[测试指南](docs/guides/agent-testing.md)、[部署与回退](docs/ops/tts-erp.md)。仅 `docs/**` 的改动跳过主 CI，根目录 README 仍会触发检查 |

系统以读取店铺数据和内部运营为主。对外写入仅限已授权的每日发布范围，不新增通用店铺订单、取消、退款或发货操作。生产迁移由部署流水线处理。

## License

Internal use.
