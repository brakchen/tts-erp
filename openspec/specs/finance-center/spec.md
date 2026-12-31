# 财务中心与财务直查

## Purpose

规定财务中心页面与 /v2/finance/ 查询的数据来源、核验状态、访问权限、时间轴、窗口交互、范围联动与账单归并规则。

## Requirements

### Requirement: 财务读源与双写

财务中心 MUST 直接读取 finance_next，不自动回退旧表；新表双写恒开，每次同步同时写入新旧表；TTS_ERP_FINANCE_NEXT_READ=1 只决定经营报表读源并在进程启动时生效，与双写无关；页面不会切换老表或启动回填。（来源：docs/design/finance-direct.md「先区分三个入口」「经营报表切换」）

#### Scenario: 页面不回退旧表
- **WHEN** finance_next 中没有可观察数据
- **THEN** 页面提示检查授权与采集进度，不查询旧表也不启动回填

#### Scenario: 读开关不影响双写
- **WHEN** TTS_ERP_FINANCE_NEXT_READ 未设为 1
- **THEN** 经营报表读取旧读源，新表双写照常进行

### Requirement: 核验状态限制查询范围

历史导入的账单 MUST 标为 UNVERIFIED：账单头可核对，但未核验账单的交易、订单与费用查询不得使用，只有完整重新拉取过的版本才进入流水、订单与费用；完整采集成功后即使金额没有变化也生成已核实版本；缺口按店记录未核实数量及排除原因；新采集账单与交易原文使用 finance_next/{shop_pk} 前缀。（来源：docs/design/finance-direct.md「采集与版本」）

#### Scenario: 未核验账单不入明细
- **WHEN** 账单状态为 UNVERIFIED
- **THEN** 其交易、订单结算与费用不出现在流水、订单、费用查询中

#### Scenario: 完整重拉后核验
- **WHEN** 对同一账单完整重新拉取成功，即使金额没有变化
- **THEN** 生成已核实版本，可进入交易、订单与费用查询

### Requirement: 财务中心访问权限

财务中心页面 MUST 登记权限点 page:finance（只预置给 admin），页面与 /v2/finance/ 下的 GET 还要求有效登录会话，单独使用 API 密钥返回 403「无财务权限」；该权限覆盖所有仍有平台授权的 TikTok 店，不能用来只允许看部分店铺；撤权遵循现有会话权限生效机制。（来源：docs/design/finance-direct.md「财务中心」、tts_erp_v2/api/v2/finance.py require_finance）

#### Scenario: 仅持 API 密钥被拒
- **WHEN** 请求只带 API 密钥且没有站点会话用户
- **THEN** /v2/finance/ 返回 403「无财务权限」

#### Scenario: 有 page:finance 的会话用户
- **WHEN** 已登录用户拥有 page:finance 且路由档位满足
- **THEN** 财务中心只读查询通过权限检查

### Requirement: 各视图时间轴与币种

查询 MUST 按视图使用各自时间轴：payouts 与 payout_check 按付款时间；statements、statement_check、transactions、components 按账单时间；orders 按 ERP 订单时间、付款时间、上游订单创建时间依次取值；日期左闭右开；as_of 限定已发布版本；订单净额只汇总 SETTLEMENT 并按付款状态分列，赔付独立追踪；跨币种不得合计；金额由服务端投影为人民币并保留原始币种与业务键；不能把打款等同于某日净利润。（来源：docs/design/finance-direct.md「采集与版本」「财务中心」）

#### Scenario: 打款与账单按各自时间轴
- **WHEN** 一笔打款对应账单的出账日期与付款日期不同
- **THEN** 打款按付款日、账单按出账日分别归入对应查询

#### Scenario: 跨币种不合计
- **WHEN** 查询结果包含不同币种的金额
- **THEN** 服务端分币种展示，不把不同币种相加为同一合计

### Requirement: 查询截点与首次加载

页面 MUST 先读取 bootstrap 获取 as_of 与可见店铺；后续查询复用同一 as_of，只有错误重试或重新打开页面才更换截点；没有可用店或未观察到新表数据时页面检查平台授权与双写采集进度，不切换老表也不启动回填。（来源：docs/design/finance-direct.md「财务中心」）

#### Scenario: 连续查询复用同一截点
- **WHEN** 页面 bootstrap 后连续发起多次查询
- **THEN** 所有查询使用 bootstrap 返回的同一 as_of

#### Scenario: 覆盖为空
- **WHEN** bootstrap 返回覆盖状态 NO_SHOPS 或 NO_ROWS
- **THEN** 页面提示检查授权与采集进度

### Requirement: 首屏窗口与日期交互

财务中心首屏 MUST 使用越南最近 7 天（今天及之前 6 天，包含今天），自定义区间须为 1–93 天，超出返回 422「日期范围须为 1–93 天」；手工日期只更新草稿，点「查询」才应用；快捷日期（昨日、近7天、近30天、本月、上月、全部）点击时按当时越南日期换算并立即应用、强制重读：近7天、近30天、本月结束日为今天，昨日和上月保留各自日历区间，且只替换日期条件、沿用其他已生效筛选；「全部」使用 all_time=true 不传 start 与 end，趋势只显示有记录的日期。（来源：docs/design/finance-direct.md「财务中心」、tts_erp_v2/api/v2/finance.py）

#### Scenario: 手工日期未查询不生效
- **WHEN** 用户修改开始或结束日期但未点「查询」
- **THEN** 已生效的查询条件不变

#### Scenario: 快捷日期立即生效
- **WHEN** 用户点击「昨日」
- **THEN** 开始与结束日期取上一个完整越南日并立即发起查询

#### Scenario: 区间超限
- **WHEN** 自定义区间超过 93 天
- **THEN** 接口返回 422「日期范围须为 1–93 天」

### Requirement: 打款差额与费用口径

打款差额 MUST 按同一店铺下关联账单合计减打款结算币金额计算；概览同时展示有符号合计与绝对差额，不得与同期账单总额相减；未核验明细不进入流水、订单、费用；费用只统计非零项并以非零交易笔数判断，不能用费用总和代替。（来源：docs/design/finance-direct.md「财务中心」）

#### Scenario: 打款差额公式
- **WHEN** 某打款的关联账单合计为 S，打款结算币金额为 P
- **THEN** 打款差额为 S − P，概览同时展示有符号合计与绝对差额

#### Scenario: 零金额费用项不计数
- **WHEN** 某个费用项下的交易金额均为 0
- **THEN** 该费用项不计入非零交易笔数

### Requirement: 范围参数与校验

范围查询 MUST 通过显式请求参数约束服务端：statements 接受 payout_id；orders、transactions、components 接受互斥的 payout_id 或 statement_id；父级参数必须搭配已授权的 shop_pk，缺少店铺或同时指定两个父级返回 422；statement_id 使用详情响应中保留交易明细的标准 statementId，不是 aliasId；父级条件与日期、币种及普通过滤取交集，订单仍按下单日、其余沿用各自日期轴；范围内统计只描述当前范围；「查看全部」退出范围并重置分页，浏览器后退恢复进入前状态。（来源：docs/design/finance-direct.md「打款与账单范围联动」）

#### Scenario: 缺少店铺主键
- **WHEN** 请求传 payout_id 或 statement_id 但没有 shop_pk
- **THEN** 返回 422

#### Scenario: 同时指定两个父级
- **WHEN** 请求同时传 payout_id 与 statement_id
- **THEN** 返回 422

### Requirement: 运费分列账单归并

财务中心 MUST 把同时满足下列条件的同店同币两张账单归并为同一笔结算：出账时间与账期相同；收入、净销售额、调整额、结算额分别相等且单列非零运费加费用等于另一张费用；两边均完成采集；只做一对一归并，多重匹配保留原记录；正常配对要求付款状态及打款号一致；关联打款须在归并后整组对平，原本已平的账单组不扣减金额；源表和历史版本不变，其他经营分析模块不采用此推断。（来源：docs/design/finance-direct.md「运费分列期间的账单核对」）

#### Scenario: 符合条件的账单归并
- **WHEN** 两张账单满足同店同币、同出账时间与账期、四项金额相等且运费分列条件，并各自完成采集
- **THEN** 归并为一笔结算展示

#### Scenario: 多重匹配不归并
- **WHEN** 一张账单匹配到多张候选账单
- **THEN** 保留原记录，不做归并

### Requirement: 归并后的编号与展示状态

归并后的账单 MUST 保留明细所属的 statementId，未归并时为原编号；账单接口的 aliasId 返回运费单列账单号，未归并时为 null，两个编号均支持查单；有明细的账单仍在处理中时，仅在较晚采集的已付账单有同店同币的已付打款佐证时更新展示状态；归并结果用于打款核对、账单、流水、费用及订单结算。（来源：docs/design/finance-direct.md「运费分列期间的账单核对」）

#### Scenario: aliasId 指向运费单列账单号
- **WHEN** 两张账单归并后查询账单详情
- **THEN** statementId 保留为有明细账单的编号，aliasId 返回运费单列账单号；未归并时 aliasId 为 null

### Requirement: 账单快照发布与重复编号

账单抓取 MUST 按店铺和编号串行发布：最新摘要相同则跳过，交易减少时拒绝发布，失败以 FINANCE_SNAPSHOT_DEFERRED 记入 integration.sync_issues；某编号首次出现时，若同店已有出账时间、币种和六项金额完全一致的另一张账单，付款编号不冲突且两边交易编号集合一致，则写成那张账单的新修订而不新开账单；只有账单头、没有明细的重复编号不覆盖已存明细；修订摘要不包含账单编号。（来源：docs/design/finance-direct.md「采集与版本」）

#### Scenario: 交易减少拒绝发布
- **WHEN** 新抓取的账单交易数量少于已发布版本
- **THEN** 拒绝发布，并以 FINANCE_SNAPSHOT_DEFERRED 记入 integration.sync_issues

#### Scenario: 重复编号写成新修订
- **WHEN** 同店重复编号的账单在出账时间、币种、六项金额与交易编号集合上一致，付款编号不冲突
- **THEN** 写成原账单的新修订，不新增账单

### Requirement: 列表排序与趋势展示

财务列表可排序列 MUST 使用服务端排序：金额项按字典序先升序，其他可排序列先降序，再次点击反向，第三次恢复默认；更新 sort 或 direction 后必须从新结果第一页开始，不能沿用旧查询的游标；从详情返回时核对日期、筛选与页码；每日趋势展示账单结算额（出账日）与平台已打款（付款日）两条序列，有记录但金额不可用的日期画灰色基线短柱并标注「金额暂不可用」，无记录的日期不画柱；金额文本使用服务端返回的字符串格式化。（来源：docs/design/finance-direct.md「每日趋势」「查看列表与排序」）

#### Scenario: 排序切换重置分页
- **WHEN** 用户点击表头改变 sort 或 direction
- **THEN** 查询从新结果第一页开始，不复用旧游标

#### Scenario: 金额不可用的日期
- **WHEN** 某天有记录但金额不可用
- **THEN** 趋势图在该日画灰色基线短柱并标注「金额暂不可用」
