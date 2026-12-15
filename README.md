# tts-erp

面向 TikTok Shop 运营团队的 ERP。同步店铺交易和妙手采购数据，接收浏览器插件采集的广告、订单与 1688 数据，提供经营分析、财务核对、售后跟进、内容资产和每日发布工作台。

[页面与数据来源](docs/guides/current-pages.md) · [开发与测试](docs/guides/agent-testing.md) · [API 契约](docs/api/external-api.md) · [部署与恢复](docs/ops/tts-erp.md) · [文档中心](docs/README.md)

## 从哪里开始

| 需求 | 入口与判断依据 |
| --- | --- |
| 看今天的经营情况 | 经营驾驶舱看跨店趋势，SPU ROI 看商品明细，重点关注 SPU 管理店内关注集合。先检查同步进度，再比较相同越南日期范围。 |
| 查一笔钱 | 财务中心从订单追到交易、账单与打款。单独核对 1688 采购退款时进入「1688 退款核对」。 |
| 查售后异常 | 售后管理查看异常、签收批次与证据。跟进记录保存在 ERP。 |
| 维护采购与采集 | 采购工作台维护采购价，广告日明细核查采集，运行配置维护规则，拦截监控查记录。 |
| 排查任务 | 定时任务查看周期、批次、目标和尝试。中断批次按[恢复手册](docs/ops/tts-erp.md#中断批次核查与恢复)核实。 |
| 管理内容 | 资产管理、数字人和换装视频提供素材。每日发布与设备绑定见[执行架构](docs/video-publish/daily/architecture.md)。 |

浏览器从 `/v2/auth/login` 登录，生产入口带 `/tts` 前缀。实际菜单按授权生成。系统允许 ERP 内部写入，店铺侧操作限于已授权的每日发布流程，不提供通用订单、退款或发货写接口。

## 总体架构

React / TypeScript / Vite 前端通过 FastAPI 访问 PostgreSQL。生产应用机运行 Nginx、API 与独立 Sync Worker，生产 PostgreSQL 在云端，MinIO 在 HP desk。运行版本和回退步骤见[部署手册](docs/ops/tts-erp.md)。

### 1. 服务端同步

[任务注册表](tts_erp_v2/sync_worker/registry.py)定义周期、入口和 `queued`。APScheduler 负责调度。排队任务由定时、手动和 CLI 共用提交入口，Worker 领取后在子进程执行。`integration.sync_runs` 记录批次，`integration.sync_jobs` 记录业务尝试。未排队的任务保留独立执行路径。详见[进程与任务架构](docs/architecture/process-architecture.md)。

### 2. Chrome 插件接入

| 接口族 | 数据 | 存储/实现 |
| --- | --- | --- |
| `/v2/analytics/sync/*` | 广告 dump、coverage、plugin logs | `plugin.ad_*`，`tts_erp_v2/plugin/ads/` |
| `/v2/order-sync/*` | 订单、详情、历史、物流、结算、售后 | `plugin.*`，`tts_erp_v2/plugin/orders/intake/` |
| `/v2/alibaba-sync/*` | 1688 订单、详情和退款 | `plugin.alibaba_*` |
| `/v2/intercept/*` | 拦截配置、请求记录、浏览器会话 | `plugin.intercept_*` |

订单 dump 的公开 seam 是 `intake_dump(session, *, request: DumpIntakeRequest) -> DumpIntakeOutcome`。module 内部拥有
六域 dispatch、payload 解释、savepoint、业务落库、health 记录和 commit/rollback 顺序；HTTP
adapter 只处理 wire schema 和响应 envelope。

协议详情见 [`docs/api/dumps-data-contract.md`](docs/api/dumps-data-contract.md) 和
[`docs/design/order-dump-intake-module.md`](docs/design/order-dump-intake-module.md)。

### 3. SPU 盈利分析

`tts_erp_v2.analytics.spu_profitability` 是“SPU 盈利”的唯一权威 module：

```python
read_overview(session, *, scope, view) -> ProfitabilityOverview
explain_spu(session, *, scope, spu_pk, evidence) -> SpuProfitExplanation
```

关键约束：

- 业务口径以 [`docs/business/spu-profitability.md`](docs/business/spu-profitability.md) 为准。当前盈利与 V15 预测分列，未结清订单的盘中和正式批次选择见[预测核对](docs/business/profit-forecast-audit.md)；
- 同一请求的明细、大盘、证据和汇率使用同一个只读一致快照；
- 汇率只读数据库快照，缺失时整页返回 `503 FX_RATE_UNAVAILABLE`；
- 成本优先级为 **当前有效维护采购价 > 已核实历史采购成交价 > 40 CNY/件估算兜底**；
- 前端不得重算净收入、COGS、净利润或 ROI；
- 旧成本快照与粗毛利日报的任务、实现和读 API 已退役；历史物理表仅保留存量数据，不能作为 SPU 盈利来源。

详细决策见
[`docs/design/spu-profitability-technical-design.md`](docs/design/spu-profitability-technical-design.md)。

## 主要 module 与 interface

| Module | Interface / 责任 |
| --- | --- |
| `tts_erp_v2/access/` | `canonicalize_path()`、`evaluate_access()`；部署路径、角色、凭证、模式与 typed decision |
| `tts_erp_v2/plugin/orders/intake/` | `intake_dump()`；订单域 dump 解释、原子落库和 health outcome |
| `tts_erp_v2/analytics/spu_profitability/` | `read_overview()`、`explain_spu()`；当前盈利与 V15 预测、证据和一致快照 |
| `tts_erp_v2/proxy/token_service.py` | 凭证加解密、加载、写入和续期的唯一实现 |
| `tts_erp_v2/proxy/tts_shop/` | TikTok HMAC 签名、分页、shop cipher、token refresh 与 read-through client |
| `tts_erp_v2/sync_worker/` | job 注册、店铺扇出、执行记录和调度 |

架构设计见：

- [`docs/design/access-policy-module.md`](docs/design/access-policy-module.md)
- [`docs/design/order-dump-intake-module.md`](docs/design/order-dump-intake-module.md)
- [`docs/architecture/architecture-overview.md`](docs/architecture/architecture-overview.md)

## HTTP 接口

所有稳定业务接口使用 `/v2`。完整活契约见
[`docs/api/external-api.md`](docs/api/external-api.md)，运行实例可查询 `GET /endpoints`。

| 前缀 | 用途 |
| --- | --- |
| `/v2/commerce/*` | 店铺、SPU/SKU、销售订单和履约读模型 |
| `/v2/reporting/*` | 覆盖率、缺成本商品、采购价、关注清单和广告日明细 |
| `/v2/analytics/spu-roi*` | SPU 盈利主表与订单/结算/售后/广告证据 |
| `/v2/finance/*` | 财务中心只读查询，按订单、交易、账单和打款核对 |
| `/v2/after-sales/*` | 售后异常、签收批次和内部跟进 |
| `/v2/alibaba/refunds` | 1688 退款核对，仅限获授权的站点会话 |
| `/v2/fx/*` | 数据库汇率快照与本地换算 |
| `/v2/sync/status`、`/v2/sync/freshness-overview` | 调度状态与全局数据新鲜度 |
| `/v2/pages/*` | 运营页面 |
| `/v2/auth/*` | 浏览器登录、退出和当前会话 |
| `/v2/oauth/tiktok/*` | 新店授权控制台与 OAuth；`onboard` 为 readonly、`authorize` 为 readwrite，`callback` 为公开回调并执行上游 token exchange |
| `/v2/admin/*` | 本地管理操作；高风险操作同时受 destructive guard 保护 |
| `/v2/tiktok-shop/*` | **例外：实时 read-through TikTok Partner API**，不走本地缓存 |

除 `/v2/tiktok-shop/*` 明确标注的 read-through 接口外，业务读接口默认读取本地 PostgreSQL，
不会在请求链路中临时访问上游。

### 内部主键

多数 v2 过滤器使用内部 `shop_pk` / `spu_pk`，不是外部 `shop_id`。先查内部主键：

```bash
export TTS_ERP_KEY='<readonly-or-higher-key>'

curl -sS -H "Authorization: Bearer $TTS_ERP_KEY" \
  'http://127.0.0.1:9877/v2/commerce/channel-accounts?platform=tiktok' | jq

curl -sS -H "Authorization: Bearer $TTS_ERP_KEY" \
  'http://127.0.0.1:9877/v2/commerce/sales-orders?shop_pk=<shop_pk>&limit=20' | jq

curl -sS -H "Authorization: Bearer $TTS_ERP_KEY" \
  'http://127.0.0.1:9877/v2/analytics/spu-roi?shop_pk=<shop_pk>' | jq
```

## 数据域

SQLAlchemy models 位于 `tts_erp_v2/db/models/`。不要依赖 README 中易漂移的表数量；当前主要
schema 及责任如下：

| Schema | 责任 |
| --- | --- |
| `integration` | 跨数据源凭证和统一 job 运行记录；业务 payload/cursor/issue 由来源 schema 自持 |
| `commerce` | 店铺、渠道商品、订单和订单行 |
| `miaoshou` | 妙手 source-owned 包裹/采购单原文、包裹商品、采购价候选、cursor 和 issue |
| `procurement` | 跨来源采购主档、人工成本和 SPU 图片 |
| `fulfillment` | TikTok/履约域运单、包裹和轨迹（不接收妙手源表投影） |
| `after_sales` | 退货、退款和取消 case |
| `finance` / `finance_next` | 结算、交易、费用组件与打款。财务中心读取版本化账单，盈利读源见[财务契约](docs/api/external-api.md#财务中心) |
| `reporting` | 历史成本快照和粗毛利日报已停止更新，不作为当前盈利来源 |
| `plugin` | Chrome 广告/订单 dump、health log 和 intercept 数据 |
| `fx` | 汇率快照和 rate rows |
| `config` | 业务枚举翻译配置 |
| `security` | API key 哈希、角色和状态 |

时间统一存储为 aware UTC；SPU 盈利和经营驾驶舱使用越南自然日（`Asia/Ho_Chi_Minh`），其他报表见各自契约。

## 鉴权与访问路径

服务固定强制鉴权，已移除鉴权模式开关。支持 API key 的接口接受：

```http
Authorization: Bearer <key>
```

或：

```http
X-API-Key: <key>
```

优先级固定为：**有效 cookie > Bearer > X-API-Key**。角色顺序：

```text
readonly < readwrite < admin
```

角色矩阵未列路径默认要求 `readwrite`。批次核查、确认与补跑要求 `admin`。浏览器使用用户名和密码登录，服务端会话通过
HttpOnly cookie 识别。浏览器写请求还须携带 `X-Requested-With: tts-erp`。

API-key 豁免路径为 `/healthz`、`/endpoints`、`/openapi.json`、`/docs`、`/redoc`、
`/docs/oauth2-redirect`、`/v2/auth/login`、`/v2/auth/logout`、`/v2/auth/me`、
`/v2/oauth/tiktok/callback` 和 `/static/*`。Docs 路径在配置
`TTS_ERP_DOCS_USER` / `TTS_ERP_DOCS_PASSWORD` 后仍受独立 Basic Auth 保护。

`TTS_ERP_EXTERNAL_PREFIX` 是外部部署前缀的单一真相源，当前生产值为 `/tts`。
公网使用 `https://chen.daqiangplatform.com/tts/v2/...`。本地验证实例使用回环地址。
access module 同时兼容代理保留或剥离前缀的请求，并让 Auth 与 Docs Basic Auth
使用相同 route-relative path。

更多细节：

- [`docs/api/external-api.md`](docs/api/external-api.md#authentication)
- [`docs/design/access-policy-module.md`](docs/design/access-policy-module.md)

## 本地环境与启动

本地测试环境按主机判定，脚本在 `scripts/envsetup/`：

| 主机 | 本地测试 | 入口 |
| --- | --- | --- |
| Linux | 支持 | `bash scripts/envsetup/check-local-test-env.sh` / `install-local-test-env.sh` |
| Windows + 已装 WSL | 支持（在 WSL 内跑） | `pwsh scripts/envsetup/check-local-test-env.ps1` / `install-local-test-env.ps1` |
| Windows 没装 WSL、macOS 等 | 不支持，跳过 | 推送分支开 PR，用 GitHub Actions CI |

仓库必须放在 Linux 原生文件系统（WSL 下不要用 `/mnt/<盘>`）；本地统一用宿主机 PostgreSQL 18，并以
`PG_DOCKER=''` 运行隔离入口。临时验证实例绑定 `127.0.0.1`。
[本地测试环境与启动步骤](docs/guides/agent-testing.md#6-本地启动与手动验证)说明判定规则、安装、
构建前端和运行回环实例。

## 测试

Agent 测试的唯一入口是 `scripts/test_isolated.sh`。它从只维护 schema 的
`tts_erp_test_template` 克隆每次运行独占的 `tts_erp_test_*` 临时数据库，注入测试连接，
执行后删除 clone；没有共享数据库或直接底层 runner 的降级路径。

```bash
# 日常验收，target_sha 为精确同步的目标 master SHA
bash scripts/test_baseline.sh --scope auto --base "$target_sha"
bash scripts/test_baseline.sh --scope auto --base "$target_sha" --plan

# 选测、隔离和全局收集基础设施改动的综合回归
bash scripts/test_baseline.sh --scope fast --base "$target_sha"

# 单域 / 单文件
bash scripts/test_isolated.sh api
bash scripts/test_isolated.sh fast tests/api/test_pages.py

# migration/schema 变化时刷新模板并执行本次验收
bash scripts/test_baseline.sh --scope auto --base "$target_sha" --refresh-template
```

安全规则：

- 只使用上面的隔离入口和它创建的 ephemeral clone；
- 不让测试连接 `tts_erp`、`tts_erp_prod` 或其他 production-shaped 数据库；
- 不设置 `TTS_ERP_TEST_OFF=1` 绕过隔离；
- 不选择完整历史、覆盖率或归档 migration 套件；
- 测试数据使用 `TEST_` 前缀。

详见 [`docs/guides/agent-testing.md`](docs/guides/agent-testing.md)。

## 运维

在生产应用机使用 `systemctl status tts-erp.service tts-erp-sync.service` 检查进程，
用 `journalctl -u tts-erp-sync.service -n 50` 查看同步日志。
两个服务的版本检查、发布、回退和日志轮转见 [部署手册](docs/ops/tts-erp.md)。

## 仓库结构

```text
tts_erp_v2/
├── access/                  # deployment path + access policy 深模块
├── analytics/
│   └── spu_profitability/   # 当前盈利与 V15 预测 module
├── api/v2/                  # FastAPI adapters 和稳定 URL
├── db/models/               # SQLAlchemy 多 schema models
├── jobs/                    # TikTok / 妙手 / 汇率 / 报表 jobs
├── middleware/              # ASGI auth/rate-limit/access-log adapters
├── plugin/
│   ├── ads/                 # Chrome 广告 dump persistence
│   └── orders/intake/       # 订单域 dump 深模块
├── proxy/                   # TikTok / 妙手 / 汇率 clients；token_service
├── reporting/               # 采购价、关注清单与报表
├── static/                  # 静态资源
└── sync_worker/             # APScheduler registry 与 runner

frontend/                    # React 页面、共享组件与构建配置
tests/                       # 按业务域和 layer 标记的测试（tests/e2e/ 为需 live 服务的冒烟，默认跳过）
scripts/                     # 运维、探针、一次性和测试入口
docs/                       # 全部专题文档（business/api/reference/architecture/design/plans/guides/ops/schema/handoff/archive）
docs/schema/                # 数据库 DDL 快照与数据结构索引（维护规则见其 README）
└── docs/handoff/ACTIVE.md  # 历史协作入口迁移说明
```

## 重要边界

- 除每日发布的明确授权范围外，禁止写入 TikTok 店铺；不要新增确认、取消、退货或发货写操作。
- `/miaoshou/*` 没有 v2 HTTP surface；妙手是进程内 SDK + scheduled jobs。
- 旧妙手采购单同步已退役；当前采购价通过页面维护或文件导入，统一解析器也可使用已核实的历史采购成交价。
- v1 `/orders/*`、`/finance/*`、`/db/*`、`/sync/*` 等路由已删除。
- TikTok signing 必须保持 `shop_cipher` query、排序签名键和原始 JSON body 语义；见
  [`docs/reference/tiktok-hmac-signing.md`](docs/reference/tiktok-hmac-signing.md)。
- 凭证只能通过 `tts_erp_v2.proxy.token_service`，禁止直接解密 `integration.credentials`。
- destructive HTTP/CLI/migration/job 必须使用 `tts_erp_v2.api.deps` 的对应共享 guard。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [`AGENTS.md`](AGENTS.md) | 仓库安全边界、命令和 agent 工作流 |
| [`docs/architecture/architecture-overview.md`](docs/architecture/architecture-overview.md) | 系统、数据和凭证架构 |
| [`docs/architecture/process-architecture.md`](docs/architecture/process-architecture.md) | 进程与目录地图 |
| [`docs/api/external-api.md`](docs/api/external-api.md) | 外部 API 活契约与角色矩阵 |
| [`docs/api/dumps-data-contract.md`](docs/api/dumps-data-contract.md) | Chrome dump wire/HTTP 契约 |
| [`docs/design/access-policy-module.md`](docs/design/access-policy-module.md) | 访问策略深模块设计与实现 |
| [`docs/design/order-dump-intake-module.md`](docs/design/order-dump-intake-module.md) | 订单 dump intake 设计 |
| [`docs/business/spu-profitability.md`](docs/business/spu-profitability.md) | SPU 盈利与 V15 预测 |
| [`docs/design/fx-exchange-rates.md`](docs/design/fx-exchange-rates.md) | 汇率快照与同步 |
| [`docs/reference/miaoshou-platform.md`](docs/reference/miaoshou-platform.md) | 妙手 SDK 与数据语义 |
| [`docs/guides/agent-safety.md`](docs/guides/agent-safety.md) | 数据库、凭证、生产与 destructive guard |
| [`CHANGELOG.md`](./CHANGELOG.md) | 历史变更 |

## License

Internal use.
