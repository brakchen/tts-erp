# tts-erp CHANGELOG

## 2026-12-19 — 驾驶舱店铺列单元格不再被最大宽度截断

- 现象（生产实测，修复前）：驾驶舱店铺列的表头比数据单元格宽。390px 下「整批结算复盘」表头 171px、单元格 128px（差 43px）；2560px 下「整批结算复盘」266/192、「部分确认批次 · 仅核对已确认订单」228/192、「已签收订单」266/192、「店铺经营对比」160/144，「各店预计最终利润」160/160 一致。1024 与 1440 实测全部一致。
- 根因（源码）：`ForecastTables.tsx` 店铺列单元格带 `max-w-32`（128px）与 `sm:max-w-48`（192px，仅 ≥640px 生效），而列宽由虚拟化布局决定（该表 390px 下 171px）；单元格被 `max-width` 截到 128px，填不满列外壳。`ShopComparison.tsx` 店铺列单元格带 `max-w-36`（144px）、列最小宽 136px，列更宽时会出现同样的不一致。
- 修复：两处店铺列单元格去掉 `max-w-*`，保留 `truncate`；单元格宽度跟随列布局，店名仍在列宽处截断。
- 验证：PR CI 全绿（前端单测含店铺列单元格不带 `max-w-*` 的回归断言）；部署后 390 / 1024 / 1440 / 2560 复检实测结果见交付说明。

## 2026-12-19 — SPU 管理表格固定列贴左、压在数据之上并补齐勾选列

- 现象：SPU 管理「商品经营明细」横向右滑后，商品列停在表格左边缘往右 75px 的原位不动，数据列从它下面滚过去并盖住商品 ID、标题、店铺名；表头「商品」块压住相邻表头；勾选列滚出可视区后被虚拟化器卸载，左侧留白。
- 根因（源码）：虚拟化器给每个单元格包一层等宽的绝对定位外壳，单元格自身的 `position: sticky` 不生效；原实现给单元格加 `transform: translateX(滚动距离)`，位置钉在原位而不是表格左边缘；数据单元格外壳同样是 `z-index: 1` 且 DOM 靠后，于是盖住固定列；勾选列不是 sticky 列，滚出可视区即被卸载（`TableLayout.buildCollection` 只把 `isStickyColumn` 或行表头列加入常驻集合）。
- 修复：`ProfitabilityTable.tsx` 增加 `PinnedColumnsLayout extends TableLayout`，`isStickyColumn` 对勾选列与商品列返回 true（常驻 + 外壳 `z-index: 2`）；`profitability.css` 把这些外壳改回绝对定位并按 `--spu-scroll-x` 平移、单元格撑满外壳；勾选列补 `minWidth={44}` 去掉 31px 空隙；删除无效的单元格 `position: sticky`。
- 验证：部署后 1440 / 390 右滑到 50% 与 100% 实测，另有交付说明。

## 2026-12-19 — 表头与首行之间的空带消除

- 现象：390px 视口下几乎所有宽表，以及财务「每日趋势数据」、驾驶舱「每日经营趋势数据」「每日 ROI 数据」（1440px 也有），表头与首行之间有一条空带（多数 16px，售后与驾驶舱对比表 26–28px）。
- 根因（源码）：`react-stately@3.51.0` 的 `TableLayout.buildColumn` 用 `getEstimatedHeight(node, width, this.headingHeight ?? this.rowHeight, this.estimatedHeadingHeight ?? this.estimatedRowHeight)` 取表头单元格高度；`VirtualizedTable` 只传 `estimatedRowHeight`（`DEFAULT_ESTIMATED_ROW_HEIGHT = 64`），表头单元格没有已测量的布局节点时取 64px 并标记 `estimatedSize`（宽度变化后仍沿用估算值），`buildHeaderRow` 取各单元格最大值作为表头行高度。表头单元格 DOM 按内容只有 48px（紧凑表头 36–38px），容器比单元格高，之间就留出空带。实测观察（不是源码结论）：出现空带的是 390px 下比视口宽的表，以及财务、驾驶舱先隐藏后显示的等价数据表。
- 修复：`tables.css` 增加 `[data-erp-virtual-table] [role="columnheader"] { min-height: 100%; }`，表头单元格至少撑满容器；用 `min-height` 不用 `height`，内容更高时仍能撑开。桌面端唯一变化是同一行表头单元格高度拉齐（广告日明细 48/61 → 61，驾驶舱对比表 32/36 → 36）。
- 新增源契约测试 `tests/frontend/test_source_contracts.py::test_virtual_table_header_cells_fill_header_box`。
- 验证：生产页面注入该规则实测，390 全部表格空带归零、无单元格溢出；1440 仅上述等高变化。

## 2026-12-19 — 窄屏宽表空态块不再被行体裁掉

- 现象：390px 视口下，凭证元数据、店铺清单进度、拦截记录三张比视口宽的空表，空态块整体下移 16px，底边被裁掉 16px，文字偏离垂直居中（上方 67px / 下方 36px，正常为 51 / 52）。
- 根因（源码）：与上一条同源——表头容器按 64px 布局（表头单元格实际 48px），空表网格 `min-height: 168px` 里行体只剩 104px，而 `.erp-table-empty` 固定 `min-height: 120px`，底边被行体裁掉 16px。实测观察（不是源码结论）：受影响的凭证元数据、店铺清单进度、拦截记录三张表在 390px 下都比视口宽、有列被虚拟化卸载。
- 修复：`tables.css` 增加 `[data-erp-virtual-table] .erp-table-empty { height: 100%; min-height: 0; }`，空态块在虚拟表格内跟随行体高度；表格外单独使用的 `erp-table-empty`（1688 无记录提示、设备绑定窄屏卡片）仍保留 120px 最小高度。768 / 1024 / 1440 与窄表的空态尺寸不变。
- 新增源契约测试 `tests/frontend/test_source_contracts.py::test_virtual_table_empty_block_follows_row_body_height`。
- 验证：生产页面注入该规则实测，390 三处裁剪消失、其余宽度数值不变；PR CI 与部署后复检另见交付说明。

## 2026-12-19 — 虚拟化表格空态文字保持在可见区域内

- 回归修复：空态统一为 `erp-table-empty` 居中后，宽表在窄视口下文字被居中到整张表的中部、超出可见区域（390 与 1024 下「无匹配用户」「没有符合条件的可见店铺。」看不到）。这是 PR #369 引入的。
- `VirtualizedTable` 把横向滚动区的可见宽度写成 `--erp-scroll-width`（ResizeObserver 监听；`tables.css` 在 `.erp-table-scroll` 上声明默认值 `100%`，覆盖没有 ResizeObserver 的环境）；`tables.css` 让 `.erp-table-empty` 的宽度取该变量并 `max-width: 100%`，空态文字在可见区域内居中。
- `VirtualizedTable.test.tsx` 新增用例，断言滚动区发布 `--erp-scroll-width`。

## 2026-12-19 — 虚拟化表格空态统一与每日视频设备区限高

- 用户页与店铺清单进度的空态改为共享样式块 `<div className="erp-table-empty">…</div>`。原先直接返回字符串或 `<p>`，文字没有留白、贴着表头左对齐，与其他表的空态不一致。
- 新增源契约测试 `tests/frontend/test_source_contracts.py::test_virtual_table_empty_states_use_shared_class`，要求 `frontend/src/pages` 下所有 `Table.Body` 的 `renderEmptyState` 都使用 `erp-table-empty`。
- 每日视频「设备状态」卡片区加 `max-h-[70vh] overflow-y-auto`：接口不分页返回全部设备（144 台），页面高度在 390px 约 68,815px、1440px 约 20,810px；现在在卡片区内滚动。
- `docs/guides/frontend-development.md` §2.3 补充空态写法约定。

## 2026-12-19 — 虚拟化表格第二轮修复：1688 单元格对齐、财务趋势表头与空表高度

- 1688 退款核对：去掉 `.ar-panel .erp-table-cell` 的 `min-width: 6rem`。虚拟化后单元格宽度由列宽决定，`min-width` 把「同单」「操作」两列的数据格撑到 96px，比表头宽 12px/4px 并叠到相邻列。
- 财务中心每日趋势「等价数据表」：按实测表头给三列设置 `minWidth`（日期 108、两个金额列各 160）并把网格最小宽设为 444px，修复 390px 视口下「账单结算额（出账日）」「平台已打款（付款日）」表头溢出（clientWidth 104/105，scrollWidth 129）。
- 空表：`tables.css` 对含空态行的虚拟化网格（`[data-erp-virtual-table] .erp-table-content:has([role="rowheader"][aria-colspan])`）设 `min-height: 168px`。react-aria `TableLayout` 在 0 行时把行体高度取为视口高度，空网格自身高度又来自内容，高度被算成 0，导致表头和「暂无…」空态都被裁掉（凭证管理、店铺清单进度、用户等空表均受影响）。规范补充到 `docs/guides/frontend-development.md` §2.3。
- 验证：PR CI 与生产部署后的 Playwright 复检结果另见交付说明；本地未安装前端依赖，未在本地跑测试套件。
## 2026-12-18 — 全系统虚拟化表格按实测内容补齐列最小宽度

- 根因：`TableLayout` 默认按 `1fr` 均分列宽、每列默认 `minWidth` 只有 75px，不按内容自适应；宽表的长 ID、时间戳、金额、表头与操作按钮被压到 100–180px，`overflow-wrap: anywhere` 把内容在词中间折成多行，行高升到 140–366px，部分操作列被裁掉、财务打款表表头溢出。另有单元格内 `w-36`/`w-44`/`w-48`/`w-52` 等固定宽度大于列内容区，导致必然折行。
- 修复：用真实浏览器测量 18 个页面与各子视图每个表头、单元格的不折行内容宽度，按列设置 `Table.Column` 的 `minWidth`，并让网格 `contentClassName`/样式最小宽不小于各列最小宽之和（留出滚动条余量）。覆盖广告日明细、店铺接入、定时任务、用户/角色/会话、设备绑定、每日视频批次与视频明细、店铺清单进度、售后案例/核查清单/签收批次/原因矩阵、人工成本两张表、1688 退款、运行配置/发布历史/凭证/枚举映射、拦截配置/拦截记录、财务各明细表（含概览店铺明细）、控制台同步状态、头部同步新鲜度弹层、批次记录、bi-cockpit 店铺对比与预测表。
- 长文本列（售后原因、1688 商品与商家、配置发布说明等）只设上限宽度，保留换行；标识、时间戳、金额、徽标和按钮列按单行给足宽度。
- 测试：`ad-daily`、`after-sales` 补更宽视口桩；`manual-costs`、`users` 更新网格最小宽断言并加强列宽断言；`runtime-configs`、`sync-jobs`、`intercept-requests`、`daily-video-devices` 更新窄视口桩与列最小宽断言。规范补充到 `docs/guides/frontend-development.md` §2.3。
- 验证状态：PR CI 与生产部署后的 Playwright 复检另见交付说明；本地未安装前端依赖，未在本地跑测试套件。
## 2026-12-18 — 人工成本与用户页的原始 ISO 时间戳列不再折行

- 人工成本「SPU 采购价工作台」的创建 / 更新时间、「最近提交记录」的生效 / 结束与提交时间，用户页「用户列表」的最后登录、「用户会话」的创建 / 到期 / 最后活跃 / 吊销时间，全部加 `minWidth: 264`（真实浏览器实测：带微秒的 ISO 时间戳单行需要 259px）。时间戳仍按后端返回值原样展示，不改格式。
- 网格最小宽同步加宽，避免把其它列挤窄：人工成本两张表 `105rem → 117rem / 118rem`，用户会话表 `72rem → 118rem`；用户列表保持 `74rem`，桌面端不新增横向滚动。
- 可见变化：用户会话表在桌面端全程横向滚动（1888px）；窄屏下用户列表的「状态」「活跃会话数」两列为 96px，内容与表头仍放得下。已知：用户会话的「会话 ID」在窄屏仍会折行（单行需 190px，列宽 152px），本次未改。
- 测试：`frontend/src/test/virtual-table-size-stub.ts` 增加可选 `viewportWidth`（同时放宽 jsdom 窗口），否则比默认 1200px 视口更宽的表不会挂载右侧列；两个列宽测试文件改用 1600px 视口并补网格最小宽断言。
## 2026-12-18 — 除 SPU ROI 外全部表格改为 React Aria 虚拟化

- 新增共享组件 `frontend/src/shared/table/VirtualizedTable.tsx`：基于 `react-aria-components@1.22.1`（新增显式依赖）的 `Virtualizer` + `TableLayout`，只负责虚拟化滚动容器、sticky 表头和行高实测；页面继续拥有 `Table.Header / Column / Body / Row / Cell`、列定义、数据与业务交互。18 个页面与共享的同步新鲜度表格全部改用该组件，SPU ROI（`frontend/src/pages/spu-profitability/`）按要求不动。
- 表格 DOM 不再是 `<table>/<thead>/<tbody>/<tr>/<td>`，改为 div + `role="grid" / row / rowheader / gridcell / columnheader`；只有可视窗口内的行在 DOM 里，`aria-rowcount` 给出总行数。页面 CSS 与 `tests/e2e/` 的选择器同步改为 role 选择器。
- 可见变化：
  - 列宽改由表格布局计算，原先的百分比列宽失效：shops、runtime-configs 等表改为等宽列。
  - 窄屏「行转卡片」布局删除（after-sales、runtime-configs、alibaba-refunds），窄屏改为表格内横向滚动。
  - 首列横向 sticky 固定取消（bi-cockpit 店铺对比与预测、finance、sync-freshness）：虚拟化后每列由虚拟化器绝对定位，无法等价实现首列固定，只保留底色、换行与 title 提示。
  - 列最小宽度让部分表在窄屏与桌面端比原先更宽，改为表格内横向滚动而不是挤压内容。
  - 已知：原始 ISO 时间戳列（如人工成本的创建 / 更新时间、用户会话的四个时间列）在桌面端会折成两行；加宽这些列会把用户会话表推到约 1600px，本次未改。
- 列最小宽度：虚拟化表格按 `1fr` 均分列宽，不换行的表头、按钮、数字与徽标会被压到溢出；按真实浏览器实测（390 / 1440）给列加 `minWidth`、给网格加最小宽度，覆盖广告日明细、售后三张表、bi-cockpit 预测与店铺对比、拦截记录 / 统计 / 配置、定时任务、人工成本、用户与角色、运行配置、批次记录与设备绑定，并新增 10 个列宽测试文件。
- 测试：新增按需尺寸桩 `frontend/src/test/virtual-table-size-stub.ts`（只给 `VirtualizedTable` 子树装 `clientWidth/clientHeight/scrollWidth/scrollHeight`，由需要断言虚拟化窗口的测试文件自己调用；`frontend/src/test/setup.ts` 与 master 保持一致，全局桩会让自带虚拟化器的 SPU 表格走进打桩分支）；共享组件与各页面测试补充「只渲染窗口内行 + `aria-rowcount`」断言。规范见 `docs/guides/frontend-development.md` §2.3。
## 2026-12-14 — 增加「今天」快捷日期，补齐 T+0 商品状态和源 ROI

- SPU ROI、重点关注 SPU 和经营驾驶舱的「经营概览」均可一键查看越南当天的数据。SPU ROI 默认今天，驾驶舱最近 7 日、重点关注全部历史及各滚动范围均含今天。驾驶舱的单日 ROI 趋势用标记显示有效数据点。
- `ads-data-sync` 0.1.267 在每小时的商品明细请求中增加 `product_status` 和 `onsite_mixed_real_roi2_shopping`，沿用现有存储字段。小时轮次合并请求计划状态与计划指标，继续按 10 分钟刷新计划状态。汇总 ROI 公式不变。
- 商品投放采用同店、同账户、同计划、同商品最近明确的状态。已移除的商品不计入该计划在投数，商品上架状态不作移除依据，历史消耗保留。

## 2026-12-14 — 修复 freshness `stale_48h` 误报「已超过 48 小时」

- `GET /v2/sync/freshness` 各来源的 `stale_48h` 曾直接取 `severity == "crit"`，
  与判灯阈值耦合：广告消耗 T+0 上线后用独立 2 小时判灯，广告只要滞后 2~48h
  就被标 `stale_48h=true`，SPU ROI 页面随即弹出「已超过 48 小时未同步」的
  持久提醒，属于误报。
- 恢复契约字面口径：`stale_48h` 固定按 `server_time - synced_at > 48h` 判定，
  与各来源自己的 severity 阈值解耦；各源判灯行为（订单/物流/妙手 48h 可配、
  广告 2 小时）不变。回归测试覆盖广告 1h/3h/49h 三档。
- 契约同步：`docs/api/external-api.md` freshness 行补充广告 T+0 轮次取数口径、
  广告独立 2 小时阈值与 `stale_48h` 解耦说明。

## 2026-12-13 — 广告 T+0 小时级快照同步

- 新增 `0115_ads_t0_hourly_sync`：`plugin.ad_daily` 增加 `observed_at/source_kind/snapshot_id`，
  新增 `plugin.ad_sync_snapshots`、`plugin.ad_sync_runs` 和
  `plugin.ad_sync_snapshot_parts`。T+0 与 T-1 按自然键保存最新观察，商品 Coverage
  只统计 `source_kind='daily'`，不恢复已退役的 `ad_today`。
- `/v2/analytics/sync/dumps` 的 `kind=today` 支持完整快照、2 MiB 分片暂存与组装、
  重放/冲突/乱序处理；新增 `/v2/analytics/sync/today-runs` 及 complete 端点，
  只有全部选中计划到齐才完成轮次，零选中计划也可完成。
- 广告日明细增加来源元数据；广告消耗新鲜度优先读取 completed 轮次的最大源观察时间，
  使用独立 2 小时阈值。设计见 `docs/design/ads-t0-hourly-sync.md`。
- `ads-data-sync` 升至 0.1.263：每小时只查店铺当地今天，计划列表和商品明细均使用
  `page_size=100`，Outbox 升级至 schema v4，支持 stream FIFO、T+0 优先、分片恢复、
  raw-only 旧轮次终止与新快照重采。插件 60 个测试文件、852 个测试通过；后端隔离
  pytest 仍需在具备项目 Python/WSL/PostgreSQL 的环境及 PR CI 验证。

## 2026-12-12 — 删除 v1→v2 切换期脚本目录 `prod-switch`

- `prod-switch/` 的 6 个脚本（preflight / switch-to-v2 / rollback / postswitch-smoke /
  install-sync-worker / observe-archive）是 2026-08-30 v1→v2 切换的一次性运维脚本。
  路径与运行方式（`/home/schan/tts-erp`、`systemctl --user`、`docker exec postgres`）
  已与当前生产（`/opt/tts-erp`、系统级 unit、云 PostgreSQL）不符；
  `observe-archive.sh` 的 `ALTER SCHEMA public RENAME` 在当前布局下会搬走
  `public.fn_touch_updated_at()`，使 v2 的 `updated_at` 触发器失效。目录整体删除，
  脚本内容保留在 git 历史。
- 引用同步：`tts_erp_v2/api/v2/llm_context.py` §8 改为如实描述（`public.*` 已于
  2026-09-05 归档删除，`public` 只剩 `alembic_version` 与 `fn_touch_updated_at()`）；
  `docs/guides/commands-reference.md`、`docs/plans/plugin-arch-cleanup-plan.md`、
  `docs/architecture/linkage-retirement.md` 改用 `bash scripts/prod_deploy.sh --verify-only`。
- 生产机 `/opt/tts-erp/prod-switch` 的副本不随部署清理（`scripts/deploy_remote_apply.sh`
  只做覆盖），已移出原路径待删除。

## 2026-12-10 — buy-assistant 支揽率台账 7 天有效，过期软删

- 支揽率是动态履约指标，长期不刷新的记录会误导采购；服务器经常重启导致
  插件查询偶发失败（插件侧已加本地缓存兜底），服务端侧对台账有效期做硬约束。
- 迁移 `0105_supplier_soft_delete`：`plugin.buy_assistant_suppliers` 新增
  `deleted_at`（NULL=有效）与清扫部分索引
  `ix_buy_assistant_suppliers_stale (updated_at) WHERE deleted_at IS NULL`。
  软删而非硬删：行保留（含 `seller_identity` 唯一键占位），
  `buy_assistant_supplier_logs` 的快照审计链不随 FK CASCADE 丢失。
- 新定时任务 `buy_assistant.supplier_retention`（每小时）把 `updated_at`
  超过 7 天未刷新的有效行标记软删；`GET /v2/buy-assistant/suppliers`
  只返回有效记录；插件重新上报同一身份时自动复活（`deleted_at` 置 NULL，
  计入 `updated`，值未变不写日志），有效期重新开始。
- 软删 UPDATE 同样触发 `fn_touch_updated_at()`，被软删行的 `updated_at`
  会刷新为删除时间，属预期行为。
- 每次接受的上报（含值未变的同值上报）都刷新 `updated_at`：保留期从最近
  一次上报起算，避免插件持续正常上报的记录被误清扫；同值上报仍计
  `unchanged`、不写日志。
- GET 查询按 `updated_at` 保留期过滤兜底：清扫是每小时一次，清扫间隙内
  已过期未清扫的记录也不返回给插件展示。
- 上报对已存在行加 `SELECT ... FOR UPDATE`（按主键顺序），与清扫按行锁
  序列化：清扫先提交时上报重读到 `deleted_at` 走复活；上报先持锁时
  清扫被阻塞，待上报提交后按刷新后的 `updated_at` 重评估并跳过该行。
  清扫同样先按主键升序 SELECT FOR UPDATE 锁定过期行再 UPDATE，两边
  加锁顺序一致，杜绝双向持锁死锁；UPDATE 走 `id = ANY(BIGINT[])`
  整体绑定，避免 IN 列表展开参数超过 PostgreSQL 65535 上限。

## 2026-12-05 — buy-assistant 支揽率台账身份键改为稳定卖家身份

- 1688 图搜自然结果卡的 `data-renderkey`（如 `1_3_normal_aijockjock_1046755512150`）
  只有店铺登录名，解析不出数字 sellerUserId；buy-assistant 1.14.2 起这类卡片
  也注入按钮并上报。原表 `seller_user_id NOT NULL` + 唯一键会拒绝入库。
- 迁移 `0092_supplier_identity`：`seller_user_id` 改为可空，
  `seller_member_id` 用 userId 回填后置为非空；新增生成列 `seller_identity`
  （有数字 userId 用 `user:<userId>`，否则 `member:<登录名>`）与唯一索引，
  广告位记录的 `b2b-...` 随机后缀变化时不会再新建一行。
- `POST /v2/buy-assistant/suppliers`：`sellerMemberId` 必填（老客户端只带
  `sellerUserId` 时沿用它作身份），数字 userId 可选；结果列表仍优先返回数字
  userId，登录名身份回退 memberId。
- `GET /v2/buy-assistant/suppliers`：同一店铺名出现登录名 / `b2b-...` 两行时
  只返回最新一行。
- 上线顺序：先发服务端迁移与 API，再发 buy-assistant 1.14.2；降级部署不跑迁移，
  旧版插件（带数字 userId）行为不变。

## 2026-10-03 — 结算表「分摊比」改名「本 SPU 占单比」

- 「分摊比」放在结算表里易被误读成“分摊多少钱给平台”（2026-10-03 用户反馈）。
  改名「**本 SPU 占单比**」：本 SPU 行金额 ÷ 整单金额，即这笔订单里属于本 SPU 的
  金额份额；结算金额按它归到本 SPU（应得结算 = 结算金额 × 占单比），与给平台
  分摊多少钱无关。提示文案同步改写，测试契约锁死新名、旧名不得回归。

## 2026-10-03 — 结算钻取中文化/可读性 + 已结算判定口径复核（维持现状）

- **结算钻取表头中文化**：`SETTLEMENT` →「结算金额(CNY)」（TikTok 对账单 SETTLEMENT
  组件：平台实际结算入账金额，VND 已换算 CNY），`statement` →「对账单时间」（结算
  流水出账时间，UTC）；均为中文表头 + 口径提示，不再直出原始枚举/字段名。
- **分摊比口径提示**改为「本 SPU 行金额 ÷ 整单金额；结算金额 × 分摊比 = 本 SPU 应得
  结算额；整单只有本 SPU 时为 1.0000」，不再用 line_gmv/order_gmv 原始公式直出。
- **结算表加订单状态列**（enum-map 中文翻译），0 元流水标注「已取消/冲销」（取消单）
  或「无入账」（其余），消除「取消单对账流水显示 0.00」的误导。
- **已结算判定口径复核（finding f-71e76e93-71b，结论：维持现状）**：只读核查生产数据发现
  0 元 SETTLEMENT 流水 209 条全部落在取消单上（不进白名单），有效单流水 SETTLEMENT
  均非 0；「SETTLEMENT=0 + CUSTOMER_REFUND≠0」是已结算全额退款单的正常形态（fixture
  有意钉死）。若改为按金额判定，会把这类已退款单重新估成未结算收入、虚增净收入，
  故维持「有结算流水即已结算」口径；新增 `test_spu_roi_zero_net_settlement_with_refund_
  stays_settled` 钉死该语义防回归。

## 2026-10-03 — 利润构成货本行改为「件数 × 单价 = 金额」表达

- 钻取「利润构成」瀑布的**货本**层（售出件 / 全损取消件）从裸金额改为直接展示
  成本构成：`6 件 × 50.00 = 300.00`（保留减项前缀）；件数取后端行字段
  `units_sold` / `full_loss_cancelled_qty`，单价取 `unit_cost_used`（人工采购成本，
  缺成本时为 40 CNY 默认值），前端只格式化不重算。缺件数/单价时回退裸金额。
  修复「只看到 −300.00 不知是几件 × 多少钱」的表达不清问题。
- 测试契约：新增 `test_spu_roi_pnl_cogs_rows_show_qty_times_unit_cost`，锁死
  货本两行的表达式样式与后端行字段来源。

## 2026-10-03 — SPU 明细大盘与整体大盘对齐：同组同指标、去预测内容

- pages/spu-roi（含重点关注 SPU 共用 kernel）行内钻取的**明细大盘**改为与页首
  **整体大盘**完全同组同口径：总览 / 有效 / 退款 / 全损 / 国内取消 / 利润 / ROI
  七组共 15 个指标逐格对应，分组卡片复用整体大盘的 `op-counter-*` 样式；
  口径提示（data-tip）经 `summaryHint` 复用页首同一份文案（HTML 是唯一事实源），
  两处口径不再漂移。
- **预测内容不再在明细大盘展示**（2026-10-03 用户拍板）：原明细大盘里的预测依据 /
  未结算预测对象 / 预计 三组（预测状态、已完结样本、已完结订单全损率、未结算与
  风险池、预计收入/利润/ROI 等）整体移除；页首整体大盘的预测区保持不变。
- 测试契约同步：`test_spu_roi_drill_summary_matches_actual_dashboard_metrics`
  改为断言同组同指标 + 口径提示逐格对齐；`..._displays_projection_separately` 改写为
  `test_spu_roi_drill_summary_excludes_projection_metrics`（断言预测字段/标签不再出现）；
  `test_spu_roi_page_uses_bootstrap_responsive_layout` 的钻取网格断言同步为整体大盘
  同一栅格类。

## 2026-10-03 — SPU ROI 主表与筛选面板左右对齐

- `.op-table-wrap` 补上与 `#toolbar` / `#summaries` / `.op-pager` 一致的水平内缩
  （Bootstrap 工具类 `px-3 px-lg-4`），容器同时补通栏 `background: var(--paper)`：
  修复主表列比上方筛选面板、大盘卡片、底部分页左右外凸 22.5px（lg 断点）的
  「表格没对齐」问题。内缩只用工具类、不在 `spu-roi.css` 里手写断点（该文件禁止
  `@media`，见响应式布局回归测试）。
- 新增回归测试 `test_spu_roi_table_wrap_content_insets_match_toolbar`，并附只读探针
  `scripts/probe_spu_table_alignment.js`（渲染页 + mock 接口，度量表头/表体与各分区间距）。
## 2026-10-03 — e2e 测试归位 tests/e2e/；schema 快照迁入 docs/schema/ 并对准当前结构

- **散落的 e2e 脚本归位**：根目录 `test_e2e.py` / `test_e2e_finance.py` 迁入 `tests/e2e/`，
  改造为 pytest 用例（`requires_service` + `domain_e2e` 标记，被 fast 默认排除，
  `bash scripts/test_isolated.sh e2e` 显式跑），保留手动冒烟价值。两者原打的 v1 路由
  （`/shops` `/token/*` `/db/*` `/finance/*` `/sync/*`）已随 v1 退役，改为校验现存只读端点：
  `/healthz`、`/endpoints`（含"清单里不得出现 v1 路径"断言）、`/v2/fx/latest`、
  `/v2/reporting/{coverage,profit-daily,cost-snapshots}`。基址/密钥可用
  `TTS_ERP_E2E_BASE`、`TTS_ERP_SERVICE_KEY` 覆盖，默认读仓库根 `.env`。
  注：`miaoshou/endpoints/test_tools.py` 不是测试（SDK 的 TestEndpoint 辅助类，`__test__ = False`），保持原位。
- **schema 快照迁入 `docs/schema/`**：`schema_tts_erp.sql` → `docs/schema/schema_tts_erp.sql`，
  `tts_erp_v2/storage/schema_storage.sql` → `docs/schema/schema_storage.sql`；
  `scripts/regen_schema.py` 输出路径同步，且不再把实例级扩展（`pg_stat_statements`）写进快照。
- **按当前数据结构重新生成快照**（生成源 `tts_erp_test_template` @ alembic head `0052_user_accounts`，
  只读 pg_dump）：旧快照确实漂移——补上了 `security.*` 六表（用户/角色/权限/会话）、
  `config.runtime_config_*` 三表、0051 索引等（+351 行），并更新了 `ad_raw_log` 的 kind 约束（含 monthly）。
- **新增 `docs/schema/README.md`**：维护规则（每个 migration 合入后必须 regen、生成源必须在
  alembic head、结构变化同步人读索引）+ 13 个 schema / 69 张表的数据结构索引（逐表业务含义），
  并链接领域模型、口径映射、枚举参考。
- 文档同步：`docs/guides/commands-reference.md`（e2e 与 regen 命令）、`docs/guides/test-domains.md`
  （tests/e2e 映射）、`README.md` 结构图、全仓 `schema_tts_erp.sql` 路径引用改写。
  `scripts/test_isolated.sh fast` 全绿。

## 2026-10-03 — 文档统一收敛到 `docs/`，口径文档唯一化

- **顶层 `tech-doc/`、`biz-doc/`、`setup/`、`handoff/` 四个目录全部撤销**，存量文档
  `git mv` 进 `docs/` 子目录（保留历史）：`business/`（口径与业务语义）、`api/`（端点/协议契约）、
  `reference/`（枚举/目录手册）、`architecture/`（架构/数据模型/ADR）、`design/`（已落地方案）、
  `plans/`（待实施提案）、`guides/`（流程/排障）、`ops/`（部署/运维/事故）、`handoff/`（lane 登记）、
  `archive/`（归档）。目录职责与旧→新映射见 `docs/README.md`。
- **口径计算类文档唯一化**：盈利/ROI/费率口径合并为唯一事实文档
  `docs/business/spu-profitability.md`（v10）。`biz-doc/analytics/spu-roi-data-sources.md`
  并入附录 A；`tech-doc/analytics/shop-fee-rate-definition-gap.md` 的定案结论与反证并入附录 B；
  `roi-calc-prompt.md` 的避坑/复核清单并入附录 C；旧 M1–M19 码对照（含 M17 含 fee_est 的
  废弃公式）并入附录 D。其余口径旧文档（含 `spu-real-roi-dashboard.md`、v7/v8 方案、
  `spu-roi-full-loss-rubric.md`）移入 `docs/archive/`，并在 `docs/archive/README.md` 逐条记录归档原因。
  `tech-doc/analytics/spu-profitability-module-decisions.md` 裁掉口径复述后保留为
  `docs/design/spu-profitability-module.md`（只含接口与实现决策）。
- **过时/错误引导内容归档**：v3 区间聚合系列、已实施完成的方案、评审过程记录、被取代的设计稿
  等 20+ 篇进 `docs/archive/`（含原 `tech-doc/_archive/` 平铺迁入）；归档区 README 明确
  “归档 ≠ 删除，不得作为当前依据”，冻结代码（migrate-v1-to-v2、sync-cron-legacy）禁止执行。
- **全仓引用同步改写**：`AGENTS.md`（§9 指向表）、`README.md`、`tests/`、`alembic/`、`scripts/`、
  `tts_erp_v2/` 中的旧路径字符串与 Markdown 链接全部改写到新位置（断链复查通过）；已删除的
  `intercept-plugin-canonical.md` 引用统一指向 `docs/api/dumps-data-contract.md`。
  `CONTEXT.md` → `docs/business/domain-language.md`；`handoff.md` / `SYNC_CRON_LEGACY.md` /
  `scripts/MIGRATE_V1_TO_V2_ARCHIVED.md` 进 `docs/archive/`。
- 纯文档/路径字符串改动，不改任何运行时行为；测试入口不变（`bash scripts/test_isolated.sh fast`）。

## 2026-10-03 — 环境准备/安装脚本归置到 `scripts/envsetup/`

- 新建 `scripts/envsetup/` 作为**环境准备 / 安装类脚本**的统一归置目录，
  与 `scripts/oneoff_*`（一次性数据脚本）、`setup/*.md`（部署文档）划清边界；
  约定写入 `AGENTS.md` §6。
- `setup/install.sh` → `scripts/envsetup/install.sh`（一键安装/部署）；
  `setup/install-test-deps.sh` → `scripts/envsetup/install-test-deps.sh`
  （测试前置依赖体检/安装：PostgreSQL 客户端、pytest、`.env.test`）。
  均用 `git mv` 保留历史。`setup/` 现只保留部署文档。
- 修复移动带来的隐性破坏：两脚本的 `REPO` 路径解析原为 `dirname/..`，
  目录层级变深后会指向错误位置，已改为 `/../..`；全仓 7 个文件的旧路径
  引用同步更新，`setup/install*.sh` 残留为 0。

### 测试入口与环境坑（同一工作流）

- **`scripts/test_isolated.sh` 定为唯一标准测试入口**；直接调 `scripts/test.sh`
  的 shared-DB 回退路径**已弃用**（不克隆临时库、直写常驻 `tts_erp_v3_test`，
  并发时互删 `TEST_` 行）。`AGENTS.md` / `docs/guides/agent-testing.md` /
  `docs/guides/commands-reference.md` 已同步。
- **新建 worktree 必须补 `.env` 只读副本**（`cp ../../.env .env && chmod u-w .env`）。
  `tests/conftest.py::_load_env()` 读的是 worktree 根目录的 `.env`；缺失时
  `TTS_ERP_FERNET_KEY` / `TIKTOK_SERVICE_ID` 等配置不会加载，会表现为
  `test_oauth_api` / `test_spu_images` 六个用例失败，看起来像代码回归实则不是。
- 令牌外置到 `tokens.css` 后，3 处测试契约同步改写（断言从渲染 HTML 改为
  断言 `tokens.css` 内容 + 页面链接顺序）。

## 2026-10-03 — UI 设计体系统一（暖纸编辑体）

- 重构前 11 个页面各自维护一份 `:root`，衍生出 4 套令牌命名体系
  （暖纸编辑体 / 灰蓝 `--bg`-`--card`-`--border`-`--text` / `--rc-*` / `--signal*`）、
  3 种圆角规范、2 套字体栈、2 套强调色。现收敛为一套。
- 新增 `tts_erp_v2/static/css/tokens.css` 作为**唯一** `:root` 令牌来源
  （纸面/墨/界线/语义色/字体/形状，含 `--radius: 0` 直角基准）。
- 新增 `tts_erp_v2/static/css/common.css` 抽出公共基础层与 `op-*` 组件族
  （页头、表格、工具条、徽标、按钮），11 个模板净减 363 行重复样式。
- `enum-map` / `users` 的靛蓝 `#5b6abf` → 陶土橙 `#B8390E`，圆角 3/4px → 0；
  `ad-daily.css` 的 `--signal*`（青蓝）→ `--accent`（陶土橙），硬编码色 22 种 → 4 种；
  `runtime-configs.css` 的 `--rc-*` 命名空间、`sync-jobs.css` 的重复 `:root` 一并去掉；
  `spu-roi.css` 的 `--bs-*` Bootstrap 桥接保留（功能性）。
- surface 色用 `color-mix()` 从规范令牌派生，不再新增并行色板。
- 详见当时的 `docs/design/ui-style-system.md`（令牌表、组件规范值取舍、页面接入 checklist；该文档已于 2026-11-12 归档至 `docs/archive/ui-style-system.md`，现行色板以 `tts_erp_v2/static/css/tokens.css` 为准）。
## 2026-10-02 — 广告日明细页接入全局侧边栏

- 广告日明细页此前用独立 HTML 壳渲染，是全站唯一没有共享侧边栏（主导航）
  的页面：从侧边栏点进该页后整条导航消失。现复用 `pages.py` 的
  `_sidebar`/`_sidebar_css` 注入共享侧边栏并高亮“广告日明细”入口。
- 页面顶栏居中计算由 `100vw` 改为 `100%`，避免侧边栏占位后内容整体偏移。

## 2026-10-02 — 广告日明细页避开广告拦截隐藏

- 广告日明细页的 CSS 类名前缀由 `ad-` 全量改为 `mld-`（路由、静态文件名与
  `plugin.ad_daily` 不变）。EasyList / AdGuard Base 的 `##.ad-masthead`、
  `##.ad-summary`、`##.ad-table` 等 cosmetic 规则会把类名以 `ad-` 开头的
  标题栏、汇总条和整个表格直接隐藏，导致“查询明细后无数据显示”但接口
  与分页状态正常。新前缀在两个规则库中均无命中。

## 2026-10-02 — SPU ROI 主表铺满容器宽度

- SPU ROI / 重点关注 SPU 主表 Tabulator 布局由默认 `fitData` 改为 `fitColumns`：
  宽屏下表体不再只占内容宽度、右侧留大片空白；商品列 `widthGrow: 3`
  承接主要余量，数字列保持紧凑。修复“表格嵌入容器不对”的视觉问题。

## 2026-09-30 — SPU ROI 未结算订单预计终局

- `GET /v2/analytics/spu-roi` 在保留全部当前字段语义的基础上，新增已结算样本、
  未结算待确认对象、预计全损件数、预计终局收入/利润/财务 ROI 字段及
  `available / no_unsettled_orders / insufficient_sample` 状态。
- 预测样本和目标沿用订单 `COALESCE(order_time, paid_at)` 日期归属；已确认未结算
  退款/全损不重复预测，预计新增全损不重复加入当前采购成本。
- `spu-roi` 与 `focused-spus` 共用的大盘及 SPU 明细大盘新增明确标注的预计终局展示，
  不覆盖或冒充当前实际指标。

## 2026-09-30 — 删除未接通的 linkage schema

- migration `0044_drop_linkage_schema` 删除 6 张 linkage 表和
  `effective_product_links` view；生产归档与人工执行顺序见
  `docs/architecture/linkage-retirement.md`。
- 下线全部 `/v2/linkage/*` API、ORM、计算代码和关联枚举。
- 妙手 move-collect 保留 `integration.raw_records` 原始审计；不再写死端 evidence。
- 报表采购成本改用 `products_spu.spu_id = procurement_products.external_product_id`
  直接匹配；coverage 由 `linked_spus` 改为实际 `costed_spus`。

## 2026-09-29 — SPU ROI Bootstrap 批量多选筛选

- 页面将旧的单值模糊搜索框替换为 Bootstrap 5 风格的标签式多选：原生
  `<select multiple>` 由自托管 Tom Select 2.6.2 Bootstrap 5 主题增强，支持
  下拉搜索、单项删除和中英文逗号批量粘贴；选择后点击「查询」统一应用。
- 新增只读 `GET /v2/commerce/channel-product-options`，按店铺提供轻量
  `{spu_id,title,status}` 选项并支持搜索/精确列表解析。
- `GET /v2/analytics/spu-roi` 新增 `spu_ids` 精确 scope；表格、匹配数和
  全部 totals 使用同一 SPU 集合，跨 SPU 订单仍全局去重，分页不改变大盘。
- 旧 `q` 参数保持展示层兼容语义，但与 `spu_ids` 同传返回 422，避免范围歧义。

## 2026-09-15 — biz-doc：消除与 rubric 的循环引用

`spu-roi-profit-calculation.md` 头部「底层权威 = rubric」改为「本文档 = 利润口径唯一
truth source（计算依据）；rubric = 历史演进与实测档案（非计算依据）」。
rubric 头部本就以 biz-doc 为基准文档，方向不变——权威指向现在单向。

## 2026-09-15 — biz-doc：撤掉版本历史与实测快照（防干扰 agent 计算）

`spu-roi-profit-calculation.md`：删除 §六版本历史表 + §七实测验证点——旧版规则/数字与
时点快照（655 件、−$1,230.45 等）和当前口径并排出现，其他 agent 取数时可能抓错行。
内容无丢失：版本历史与实测数字本就在 `docs/archive/spu-roi-full-loss-rubric.md` 有副本；
唯二缺口的 95.4% 已结算比例 / 35.9% 实测扣费已补进 rubric 参数表（标注时点快照）。
原文档 §六改为文档关系节，新增指针说明。

## 2026-09-15 — biz-doc：v9 提升为文档整体口径

`spu-roi-profit-calculation.md`：header 明写「当前口径版本：v9 —— 本文档所有章节共同构成
v9 口径整体，不存在子口径」；去掉节级「（v9 口径）」「（v9 修正）」标签（避免误读为
只有该节是 v9）；版本历史表标注 v9 = 当前，并加注「仅为历史演进记录」。

## 2026-09-15 — biz-doc 术语改名：全损退款率 → 全损率

`spu-roi-profit-calculation.md`：「全损退款率」改名「全损率」，定义明写分子全程含
退货退款件 + 海外取消两部分（旧名易被误读为只含退款）。口径公式不变。
⚠ 页面列名（`pages.py` 「全损退款率%」）与 tech-doc 引用暂仍为旧名，待随 UI 改名同步。

## 2026-09-15 — biz-doc 名词归类修正：采购成本（单价）挪入金额层

`spu-roi-profit-calculation.md`：「采购成本（单价，unit_cost）」从 §1.2 数量层概念挪到
§1.3 金额层概念——单价是价格不是数量，原归类不当。数量层现只剩有效件数 / 全损件数。

## 2026-09-15 — biz-doc 术语改名：单位成本 → 采购成本（单价）

`docs/business/spu-profitability.md`：「单位成本」改名「采购成本（单价）」；
原指合计金额的「采购成本」改名「采购成本合计」消歧（净利润公式减项同步更新）。
纯术语改动，口径与公式数值不变。

## 2026-09-15 — biz-doc 拆分：利润口径（纯概念）与数据源映射分离

**问题**：`docs/business/spu-profitability.md` 混杂了两层内容——
业务概念/公式定义（理论上与数据源无关）和物理表/字段/SQL（数据源绑定）。
且随 v8.1 实现切换与 migration 0020 删视图，文中 `ad_product_links.real_cost_total`
等取数引用已过时。

**改动**（docs-only，无代码变动）：
- `spu-roi-profit-calculation.md` 重写为纯口径文档：只含名词定义（§一）+ 公式（§二）+
  分类矩阵 / 参数 / Prompt / 版本历史，不再出现任何表名、字段名、SQL。
- 新增 `docs/business/spu-profitability.md`：概念 → 物理表/字段/枚举映射，
  分 **API 数据源**（commerce/finance/fulfillment/after_sales，含状态枚举、
  action_code 速查、case_type 完结枚举）与 **plugin 数据源**（plugin.*，含
  main_order_status 100–104 码值表、cancel_type 枚举、settlement_details.trade_order_id
  关联键、tracking_events 无 action_code 列等已知缺口）两部分；广告/汇率/采购
  两路共用部分单列。
- `docs/README.md` 目录清单更新；`ad-product-links-view.md` 标注为历史档案
  （视图已被 migration 0020 删除）。

## 2026-09-15 — SPU ROI 广告消耗按日期切片 v8.1（v8 选错源修正）

**v8 失误**：v8 上线时看 ad_daily last_update 停在 2026-09-13 23:15（merge job
被禁用后的表身 last_update），推断“ad_daily 冻结、ad_today 是新生产
源”，把 `_SQL_ROI_AD` / `_SQL_DETAIL_ADS` / `_SQL_ROI_WINDOW` 改读
`ad_today`。但 2026-09-15 17:20 现场反馈“八月广告消耗只有 $25”
调试发现 ad_daily last_update 实际是 2026-09-14 17:22:48——merge job
禁用只防了 ad_today→ad_daily 跨天清理，没停 ad_daily 写入口；Chrome 扩
展 kind=daily dumps 仍走 `upsert_daily_rows` 写 ad_daily。用户选择“主要看
ad_daily 的数据”，v8.1 回切到 ad_daily。

**改动**：
- **后端**（`tts_erp_v2/analytics/spu_roi.py`）：
  - `_SQL_ROI_AD` / `_SQL_DETAIL_ADS` / `_SQL_ROI_WINDOW` 3 处都改回读
    `plugin.ad_daily`（v7 源）；保留 v8 加的 `day BETWEEN :ws AND :we` 裁剪。
  - 注释从“v8: ad_today 单源”改为“v8.1: ad_daily 单源；ad_today 为临时表”。
- **测试**（`tests/api/test_spu_roi_api.py`）：
  - `_seed_ad_dump` 夹具从写 ad_today 改回写 ad_daily（v7 行为）。
  - 既有 v8 行为测试（`test_spu_roi_date_window_clips_ad` /
    `test_spu_roi_ad_window_single_side_only`）不变——SQL 语义同 v8，只是
    数据源调换，裁剪逻辑仍有效。
- **设计文档**（`docs/archive/spu-roi-v8-ad-window.md`）：§1.4 重写
  为“ad_daily / ad_today 现状（v8.1 修正）”，明写 v8 选错源原因与 v8.1
  选 ad_daily 依据。

**表状态**（2026-09-15 17:25）：

| 表 | 行数 | 日期范围 | 判 |
| --- | ---: | --- | --- |
| `plugin.ad_daily` | 25,471 | 2026-07-10 ~ 09-14 | 生产主源（v8.1 读） |
| `plugin.ad_today` | 1,142 | 2026-09-13 ~ 09-15 | 重复写入临时表 |

**遗留**：ad_today 9-13~9-15 1,142 行未回填 ad_daily（Chrome 扩展
kind=today 仍在写）。见 `docs/archive/spu-roi-v8-ad-window.md`
§10.1。

## 2026-09-15 — SPU ROI 广告消耗按日期切片（v8）

**背景**：v7 上线起 `pages/spu-roi` 的"广告消耗"始终为全窗口累计（`ad_daily ∪ ad_today`
全表），与销售/退款可随日期裁剪不对称——选起始/截止日后 spend / gmv_ad / ad_count
都不变，被用户反复报为“广告消耗不随日期变”。同期 `plugin.ad_merge_today2daily`
自 2026-09-13 被禁用（UTC 跨天延迟归因调查），`ad_daily` 已冻结，历史数据需回填
才能完整覆盖——本改动不包含回填。

**改动**：

- **后端**（`tts_erp_v2/analytics/spu_roi.py`）：
  - `_SQL_ROI_AD` / `_SQL_DETAIL_ADS` 删 `ad_daily` UNION ALL，仅读 `plugin.ad_today`；
    加 `day BETWEEN :ws AND :we` 过滤（与销售/退款同语义）。
  - `/v2/analytics/spu-roi/{spu_pk}/ads` 端点新增 `w_start` / `w_end` query 参数
    （原端点不接受窗口）。
  - `_SQL_ROI_WINDOW` 改为只查 `ad_today`，`meta.window.first_day/last_day`
    现仅反映 ad_today 当前覆盖范围。
  - `window_note` 文案改为“ad 同窗口裁剪（v8）”，删“ad=视图全窗口累计”说明。
- **前端**（`pages/spu-roi`）：
  - 结余带“广告消耗”格 tooltip、表头 tooltip、钻取面板 HINT 同步改“随选中日期窗口裁剪”。
  - 日期框 tooltip 改“销售/退款/广告同口径裁剪”。
- **测试**（`tests/api/test_spu_roi_api.py`）：
  - 删除 v7 `test_spu_roi_date_window_does_not_clip_ad`（v7“全窗口累计”护栏与 v8 行为反向，留存只会误导）。
  - 新增 `test_spu_roi_date_window_clips_ad`（v8 行为护栏：窗外 ad 被裁，窗内 ad 留下）。
  - `_seed_ad_dump` 夹具改为写 `plugin.ad_today`（v8 后 ad_daily 不在取数路径）。
- **文档**（`docs/archive/spu-roi-v7-refactor.md`）：
  - §6.2 / §6.3 / §6.4 / §8.13 同步 v8 口径；`ad_today` 是 ROI 主源说明。

**数据库**：`plugin.ad_today` 仍是主源；`plugin.ad_daily` 仍在表上但不再被读。
历史广告数据（2026-07-10 ~ 2026-09-12）需另起 migration 从 `ad_daily` 回填到 `ad_today`
（不在本 lane）。回填前选更早日期范围会出现“广告消耗归零”现象。

## 2026-09-12 — 修正结算版本覆盖查询

- `/v2/order-sync/has-data` 支持可选 `versions`，结算域按 `statement_id + statement_version`
  判断是否已同步，避免旧版本遮蔽新版本。
- 未携带 `versions` 的旧插件继续按 `statement_id` 查询，保持协议兼容。

## 2026-09-11 — 插件数据收敛到 `plugin` schema（chrome_sync / analytics → plugin）

**背景**：广告 dump 没有 server-side 同步（JOBS 里无 ad job），唯一入口是 Chrome 插件
POST dumps；但 `api-managed` 守卫（commit `ae843a1`）把 `data_source='api'` 店铺的 dumps
**全域静默吞掉** → 广告数据永远进不来。而守卫要防的「API/插件双写」在广告侧根本不存在。

**方向**：api 同步数据（`commerce.*` 等）与插件 dump 数据（`plugin.*`）按 schema
**物理隔离**，不再需要判定来源；`commerce.shops.data_source` 随之删除（lane 4）。

- **migration `0023_chrome_sync_to_plugin`**：`ALTER SCHEMA chrome_sync RENAME TO plugin`
  —— 7 张订单/物流/结算表 + 6 个 FK + 7 个 IDENTITY 序列随迁；数据一行不动。
- **migration `0024_analytics_to_plugin`**：`ALTER TABLE analytics.{ad_today,ad_daily,
  ad_monthly,ad_raw_log,plugin_logs} SET SCHEMA plugin` + `DROP SCHEMA analytics`
  —— 广告/日志 5 张表并入同一 namespace，仍是零行级 DML。
- **代码/包**：`tts_erp_v2/chrome_sync/` → `plugin/orders/`；`analytics/{domain,repository}.py`
  → `plugin/ads/`；`db/models/{chrome_sync,analytics}.py` 合并为 `db/models/plugin.py`（12 表）。
  ROI 看板读侧 `analytics/spu_roi.py` 留原位，只改 SQL 的 schema 名。
- **job 改名**：`analytics.solidify` → **`plugin.ad_merge_today2daily`**
  （模块 `jobs/ad_merge_today2daily.py`；`solidify_yesterday` → `merge_today_into_daily`）。
- **工具**：`scripts/regen_schema.py` 新增 `--db-url`/`TTS_ERP_DB_URL` 覆盖（原硬编码读
  `.env`=prod），使 `docs/schema/schema_tts_erp.sql` 可在不碰 prod 的前提下从 test 库再生成；
  同时修掉 `\unrestrict` 随机 token（修后 regen 幂等）。
- 端点路径**不变**（`/v2/analytics/sync/*` 仍是插件侧 stable 契约）。

## 2026-09-11 — 删除 v3 遗留对象（migration 0020）

- **DROP** `analytics.ad_product_links`（视图）、`analytics.ad_raw`、
  `analytics.ad_sync_audit` —— migration `0020_drop_v3_analytics_leftovers`。
- 引用面审计（删前完成）：生产 Python **零引用**该视图；SPU ROI 的 `_SQL_ROI_AD`
  直接读 `ad_daily ∪ ad_today` 并自行 JOIN `commerce`。`ad_raw` 自 v4 上线即冻结
  （只写 `ad_raw_log`），最后真实写入 2026-09-09。
- 配套：删 `tests/analytics/test_ad_product_links_view.py`（9 用例）；
  `docs/schema/schema_tts_erp.sql` 重生成；`models/analytics.py` 注释更新；
  一批现行文档同步（`external-api.md` / `docs/ops/analytics-sync.md` /
  `spu-real-roi-dashboard.md` 等），历史设计记录加废弃标注。
- 备份：`/home/schan/backups/analytics_ad_raw_20260911_0118.sql.gz`（1467 行）、
  `analytics_ad_sync_audit_20260911_0120.sql.gz`（2287 行）。

## 2026-09-07 (refactor) — pages/spu-roi v7 重构（rubric v8 / D1-D8 全拍板）

设计稿 `docs/archive/spu-roi-v7-refactor.md` 落地。生产库实测 v8 新基线：
净利 −$911.23 / 盈利 14 SPU / 全损 127 件（rubric v7 旧 -$2,266.87 / 盈利 25 SPU 失效）。

- **D3 后端模块抽取**：`tts_erp_v2/analytics/spu_roi.py` 新建（1,464 行），含常量、9 条
  SQL、`_query_spu_roi`、成本链、`_resolve_fx_rates`、4 个钻取端点 handler；
  `api/v2/analytics.py` ROI 段全删，瘦身 892 行，仅 re-export。
- **D2 数据层零值落库**（先行 lane：feat/settlement-zero-components）：
  `_write_components` 删 amount==0 跳过；历史回填 2,339 行；「有交易必有
  SETTLEMENT 行」实测成立（605/605）。
- **D1 历史成本口径**：当时的成本链设计已归档；现行采购价以统一解析器为准。
- **D4 M13b 切 38301 全损口径**：`return_loss = full_loss_qty × cost`（含已出海
  取消件），不再用完结退货件数口径。
- **D5 已结/未结分层**：已结算按 SETTLEMENT 实到账分摊，未结算按
  `gmv × (1−0.308) × (1−SPU退款率)` 估算；M19 缩为信息列。
- **D6 钻取端点懒加载**：每 tab 一端点（orders/settlements/cases/ads），主表
  筛选变化清缓存。
- **D7 行内 accordion 钻取面板**：5 tab（利润构成/订单·物流/结算/售后/广告）。
- **D8 主表精简 6 列**：广告消耗 / 有效GMV / 有效出单量 / 取消率 / 全损退款率% /
  净利润；⚙ 列开关组全部取消；红绿判据简化为亏损=红字。
- **API 契约新增 7 字段**：`net_revenue / settled_sales / unsettled_sales /
  settled_order_count / full_loss_qty / full_loss_cancelled_qty / full_loss_rate`。
- **文档同步**：rubric 升 v8；dashboard §5.2/§5.3、external-api.md spu-roi 段升 v8。
- **测试**：`tests/api/test_spu_roi_api.py` 33 个测试通过；新增 4 个钻取端点测试。
- **结余带别名**：原"全损退款" → "全损货损\$"（金额口径），主列同名指标改为
  "全损退款率%"（件数率口径）。

## 2026-09-07 (feature) — analytics 区间聚合同步（protocol v3, Design A）

服务端落地 `docs/archive/range-aggregate-history-sync.md`（与 Chrome 扩展
v3 同窗口发布）：

- **schema**（migration 0012/0013/0014）：`analytics.ad_raw` 从「一行=一天」升级
  为 `kind(history/today/daily) + [day_start..day_end]`；live 行按
  (seller,advertiser,endpoint,campaign,kind) partial-unique，daily 行保留旧
  5 元组唯一；新增 `analytics.ad_sync_audit` 元数据审计表；
  `ad_product_links` 视图改读 live 快照（未转换 campaign 回退 daily 保口径）。
- **/dumps**：protocolVersion 3（kind/dayStart/dayEnd）；status 扩展
  `updated` / `stale_ignored`（capturedAt 单调守卫防旧覆盖新）；v3 history 写入
  同事务折叠被覆盖的 legacy daily 行 + 写审计。v2 旧客户端仍兼容（daily）。
- **/cursor**：新增 v3 coverage 模式（kind + campaignId → 返回 live 行
  hasRow/dayStart/dayEnd/capturedAt）；legacy has-data 改为覆盖语义（daily 或
  live 区间含该日）。`has_data_cache` 只缓存 live 行（无 stale-true）。
- 测试：`tests/analytics/*`（37）+ `tests/api/test_analytics_v3_range.py`（12）
  新增/适配；analytics 相关全量 111 passed。

## 2026-09-06 (fix) — SPU 实际 ROI 看板 fee_rate 量级上限

- **fee_rate 量级上限 → 422**：`GET /v2/analytics/spu-roi` 的 `fee_rate` 增加 `|fee_rate| > 1e6` 校验（用 `Decimal.copy_abs()`，避开默认算术 context 对超大指数的 Overflow），与既有非有限值/负值校验并列，杜绝 `1e9999999` 这类值穿透到 quantize 造成 500；`tests/api/test_spu_roi_api.py` 补充 `fee_rate=1e9999999 → 422` 断言。

## 2026-09-06 (fix) — SPU 实际 ROI 看板终审（3 项低级别）

review 终审回修（低级别），口径仍以 `docs/archive/spu-real-roi-dashboard.md` §4/§5/§7 为准：

- **fee_rate 非有限值 → 422**：`GET /v2/analytics/spu-roi` 传 `NaN`/`Infinity` 时与 0 比较不报错，会穿透到 `_fmt_money` quantize 造成 500 → 在 `list_spu_roi` 入口统一按 422 拒掉（`fee_rate must be a finite decimal`）。
- **异常状态退款进未归属**：白名单外且非 CANCELLED 的异常订单状态（UNPAID/ON_HOLD 等）的已完结退款行不进任何 refund_* 金额桶，按 §4.2 rule 0 防御性计入 `meta.unattributed_refund_lines` 显式上报（不静默丢，页脚提示）。
- **spec §7.5 GMV 可见性一致**：平台 GMV 列由“⚙ 默认折叠”改为**默认显示**（对齐 §7.1 定稿骨架，行内与 ROI₀ 同组对照）；⚙ 默认折叠项改为平台出单量(ad_orders)/单订单成本(cpa)。
- 测试：`tests/api/test_spu_roi_api.py` 24 → 25（新增 UNPAID 退款未归属计数用例）。

## 2026-09-05 (fix) — SPU 实际 ROI 看板 code review 第 2 轮（2 项低级别）

review 回修（第 2 轮，低级别），口径仍以 `docs/archive/spu-real-roi-dashboard.md` §4/§5/§7 为准：

- **页面工具条新增店铺/日期筛选**（§7.1 `[店铺▾][日期▾]`）：`#filter-shop` 下拉默认“全部店铺”，选项由 JS 从 `GET /v2/commerce/channel-accounts`（readonly，cookie 会话，401→login）拉取，显示 account_name、值为内部 shop_pk；`#filter-w-start` / `#filter-w-end` 为 `type=date` 输入（空 = 不限）；变化时仅把非空 shop_pk / w_start / w_end（yyyy-mm-dd）并入请求 query，保持“不传 = 全历史”语义；加载失败只留占位项不阻塞主表。
- **去重注释**：`analytics.py` 排序注释重复两行 → 保留带 §7.6 引用的一行。
- 测试：`tests/api/test_spu_roi_api.py` 23 → 24（新增工具栏控件 id 契约）。

## 2026-09-05 (fix) — SPU 实际 ROI 看板 code review 修复（6 findings）

review 回修，口径仍以 `docs/archive/spu-real-roi-dashboard.md` §4/§5/§7 为准：

- **排序白名单扩全**：`GET /v2/analytics/spu-roi` 的 `sort` 从 5 列扩到页面可排序的全部纯数值列（+`ad_count/gmv_ad/order_count/units_sold/refund_net_amount/return_loss/roi_breakeven`），列头点击不再 422；同值次级键 spend DESC 保持可复现。商品/ROI₀ 表头改为不可点。
- **totals.roi_real（服务端单点真相）**：结余带整体 ROI 改为消费端点 `totals.roi_real`（服务端 Σ(net_cash−return_loss)/Σspend，原生 VND 合计后一次换算 USD，2 位小数串；Σspend=0 → null），页面删除客户端除法；新增原生值对账测试。
- **时间窗口参数 `w_start`/`w_end`**（可选 ISO 日期）：提供时销售按 `paid_at`、退款按 `updated_at_source` 裁剪（含 w_end 当日）；**不传 = 全历史累计**；`meta.window` 改为如实注记（ad=视图全窗口累计供参考 + note 明示销售/退款是否裁剪）。spec §4.5/§5.1-6 措辞同步。
- **include_all 限 ACTIVE**：include_all 分支目录查询加 `cp.status ILIKE 'activate'`，DEACTIVATE/DELETED 等不再拉入（§5.1-7）。
- **页面 UI 补齐（§7）**：结余带补“全损货损”格；广告数=0 行显示“无投放”；新增 ⚙ 列开关（仅退/退货拆分、已付被取消、平台佣金三组默认折叠可显隐）；标色补全 §7.2（ROI<1.0 深红红底 / ≥保本<1.5 浅橙 / 退款率>30% ⚠+红字）。
- **操作员身份修复**：`spu-roi.js` 改用 `/v2/auth/me` 的 `authenticated===true` + role 显示操作员身份（原恒显“登录”），退出走 POST /v2/auth/logout。
- 测试：`tests/api/test_spu_roi_api.py` 14 → 23（新增排序白名单/窗口裁剪/include_all ACTIVE/totals ROI 原生对账/页面与 JS 契约断言）。

## 2026-09-05 (feat) — SPU 实际 ROI 看板（只读端点 + 账页式页面）

按 `docs/archive/spu-real-roi-dashboard.md`（§4/§5/§7 口径）实施：

- **端点 `GET /v2/analytics/spu-roi`**（role=readonly，`_READONLY_EXACT`）：每 SPU 一行的广告消耗 / 有效销售 / 退款分桶 / 净利润 / 实际 ROI / 保本线主表。查询 `q`(spu_id 子串)、`sort`(roi_real|spend|refund_rate|net_profit|sales)、`order`、`limit/offset`、`include_all`、`shop_pk`、`fee_rate`(费率覆写)；返回 `{items,total,totals,meta}`（money 4 位小数串 / 比率 2 位串 / null 语义）。
- **固定常量口径**：USD→VND=26,330、CNY→USD=0.14774、K1=30 CNY/件（DEFAULT_K1 / MANUAL 两分支）、平台佣金基线 0.1156（D9/D4/D10）；退款按 case 完结状态分桶（净额桶进净利润，已付被取消桶 = 信息列 + 缺失行数上报）。
- **页面 `GET /v2/pages/spu-roi` + `static/js/spu-roi.js`**：账页式 UI（结余带/搜索/每页条数/列头排序/上一页下一页/401→login；实际 ROI<保本或净利润<0 → 红边红字；DEFAULT_K1 → 标题旁 ⚠）。
- **测试** `tests/api/test_spu_roi_api.py`（14 个：auth / 单 SPU 口径精确断言 / MANUAL 成本 / include_all / 分页排序 / totals 加总一致 / meta / 页面契约）。
- **文档**：external-api.md TL;DR + 正文一节 + Stability matrix（stable 只读）。

## 2026-09-05 (ops) — v1 `oauth_receiver` 库整体废弃并 DROP（提前 21 天结束 4 周观察期）

凭证单源已完全收口到 `integration.credentials`（2 行：tiktok/7494763368967603447 Bridge nook +
miaoshou/ak_... 均已就位且 scope 齐全），v1 oauth_receiver 库失去回滚价值，按 owner 决策
**提前结束观察期**（AGENTS.md 原计划保留至 ~2026-09-26，本次 2026-09-05 即清理）。

### 执行步骤（先 dump 后拆引用再 DROP）

- **dump 归档**：`backups/oauth_receiver_v1_legacy_20260905T134439Z.sql.gz`（3.1KB，
  gz 校验通过，含 `DROP TABLE IF EXISTS public.oauth_tokens` + `CREATE TABLE` —
  可完整恢复到 fresh DB）。
- **systemd unit**：`oauth-receiver.service` 在 v2 切流后已 inactive/disabled，删
  `~/.config/systemd/user/oauth-receiver.service` + `daemon-reload`，unit 文件已不存在。
  源仓库 `/home/schan/oauth-receiver/`（独立 v1 git repo）按 AGENTS.md 「v1 代码留在
  git history」策略保留。
- **`.env`**：删 `OAUTH_DB_URL` / `OAUTH_DB_ENCRYPTION_KEY` 两行（v2 canonical
  `TTS_ERP_FERNET_KEY` 是同一 Fernet key，保留不动；备份 `.env.bak.<ts>` 留存）。
- **`scripts/regen_schema.py`**：去掉 oauth 段，单库化为只生成 `docs/schema/schema_tts_erp.sql`。
  删除 `schema_oauth.sql`。
- **`DROP DATABASE`**：`DROP DATABASE IF EXISTS oauth_receiver WITH (FORCE)` 成功；
  验证 tts_erp 库 40 张表（含 alembic_version + 2 view）完好。
- **文档**：`AGENTS.md` §1/§2/§4.1/§6/§8 移除 oauth-receiver 引用，保留 §4.1/§6 的
  「直连 oauth_tokens 表 / 自己解密 integration.credentials」踩坑教训并指向备份路径；
  `docs/ops/tts-erp.md` 进程托管段移除；`docs/archive/reorg-plan.md` §5.8
  标注 schema_oauth.sql 已删；`docs/design/api-key-auth-design.md` §10 移除
  oauth-receiver 鉴权前瞻项。
- **CHANGELOG 老条目 / `docs/archive/` / `docs/architecture/adr/`** 历史记录**不动**——
  按惯例历史日志只追加不修改，归档区只读不恢复。

### 风险披露

- AGENTS.md §1/§8 此前明确「4 周观察期（~2026-09-26）保留」，本次提前 21 天收口。
- 若 v2 凭证单源（integration.credentials + token_service）出问题要回滚 v1，需：
  1. `gunzip backups/oauth_receiver_v1_legacy_20260905T134439Z.sql.gz | docker exec -i postgres psql -U postgres -d postgres`（先 CREATE DATABASE oauth_receiver）
  2. 跑 `docs/archive/migrate-v1-to-v2-2026-08-29/scripts/re_encrypt_credentials.py` 把 legacy 格式转回 v2 envelope
  3. 恢复 oauth-receiver.service unit + .env 的 OAUTH_* 两行

## 2026-09-06 (feat) — 新店授权控制台页 `GET /v2/oauth/tiktok/onboard`（浏览器 UI）

- 操作台页（readonly 壳页 + 内联 JS）：未登录浏览器 302 → 登录页；`/v2/auth/me`
  探测角色，非 admin 显示角色门槛。点「生成授权链接」按需调
  `GET /v2/oauth/tiktok/authorize?format=json`（admin 闸不变）→ 每次生成全新链接
  （单次使用 state、45min TTL、不缓存），一键复制 / 新窗口打开，附到期时间与操作步骤。
- `middleware/auth.py` `_READONLY_EXACT` 增 `/v2/oauth/tiktok/onboard`（页面只读；授权动作仍 admin）。
- 契约测试：未登录 302→login、readonly 可见壳、admin 同壳（tests/api/test_oauth_api.py +3）。

## 2026-09-06 (fix) — oauth 回调两段式落库：Get Authorized Shops 枚举店铺（真实上游验证）

真实授权首跑实测：service_id 流 token/get 返回**用户级 token**（data 无 shop_id/shop_cipher，
Authorization overview 字段表在此准确），原假设「token/get 直给店铺身份」不成立 → 补第二段调用：

- `proxy/tiktok_auth.py` 新增 `fetch_authorized_shops`：HMAC 签名 GET
  `{TIKTOK_API_HOST}/authorization/202309/shops`（app_key+timestamp 签名、无 shop_cipher，
  同 v1 生产 fetch_shops；`x-tts-access-token` 头），容错解析
  `id|shop_id / cipher|shop_cipher / name|shop_name / region|shop_region`，raw keys 记日志
- `complete_tiktok_authorization` 改两段式：token/get（用户级）→ Get Authorized Shops →
  **每店** upsert credentials + commerce.shops（共享用户 token + 每店 cipher）；多店 seller
  自动逐店落库；新增 `kind=no_authorized_shop`；店铺条目缺 id/cipher → missing_shop_id /
  missing_shop_cipher 显式失败不落半残行（错误附 raw keys）
- 成功结果改 `{"shops":[...]}`（HTML 逐店渲染 / JSON 数组）
- 单测：fetch_authorized_shops HTTP 5 例 + flow 多店/空店列表/条目缺字段 + api 契约适配
- spec：`docs/api/tiktok-shop-oauth.md`「上游契约确认」节按实测定稿
- 附带：oauth 回调全路径结构化日志（kind/upstream_code/成功逐店），真实授权失败可当场定位

## 2026-09-06 (feat) — 新店 TikTok seller 授权流程上线（Lane E 收尾合入部署）

Lane E 的 `/v2/oauth/tiktok/*`（v1 oauth-receiver `/authorize`+`/callback` 职责迁入 v2）收尾合入并部署
（承接 2026-09-05 已落地的 out-of-band migration：live `integration.oauth_states` 表当日已建，本次以
alembic **0011_oauth_states** 重编号接入 0007→0009→0010 链并 stamp，docs/schema/schema_tts_erp.sql 重新 regen）。

- **端点**：`GET /v2/oauth/tiktok/authorize`（admin；注册一次性 CSRF state + 返回授权链接）、
  `GET /v2/oauth/tiktok/callback`（**public** 豁免；校验 state → `token/get` 换 token → 落库）
- **新模块** `proxy/tiktok_oauth.py`：`register_state`/`pop_state`（sha256 存储、原子单次消费、
  45min TTL）＋ `complete_tiktok_authorization`（user_type ∈ {0,4,5} 校验、shop_id/shop_cipher 必填
  ——缺失显式失败不落半残行，错误附上游 data keys、credentials + commerce.shops 双行幂等 upsert）
- **`proxy/tiktok_auth.py` 扩展**：`exchange_auth_code`（grant_type=authorized_code，兼容
  `expires_in` 秒 / `access_token_expire_in` 绝对时间戳两种过期形态）＋ `build_authorize_url`
  （默认 ROW 域 services.tiktokshop.com，`TIKTOK_AUTHORIZE_HOST` 可覆盖 US）
- **schema**：`integration.oauth_states` 新表（alembic 0011；live 已存在同构表 → `alembic stamp`）
- **env**：`TIKTOK_SERVICE_ID`（Partner Center App & Service 页，人类填）+ 可选 `TIKTOK_AUTHORIZE_HOST`
- **公网回调**：Redirect URL 必须带外部前缀 `/tts`（nginx 仅把 `/tts/*` 转给 API；无前缀落在
  ProfitLens 前端 404）→ `http://daqiang.nat100.top/tts/v2/oauth/tiktok/callback`
- 契约/文档：`docs/api/tiktok-shop-oauth.md`（single-source spec；shop_id/shop_cipher 已由 v1
  生产同款 token/get 读取验证，见 spec「上游契约确认」节）+ external-api.md TL;DR
- 测试：proxy HTTP 单测 + DB 编排集成 + API 契约共 31 个新用例
- 已知边界：授权到期/取消的 webhook 接收未做（见 spec 生命周期备注），续期=重走本流程（幂等）

## 2026-09-05 (refactor) — commerce 域命名重构上线（ADR-0003，live 已应用 migration 0007）

按 ADR-0003 §2.6 + D1 拍板实施，**live 库已 ALTER 并验证**：

- **表改名**：`commerce.channel_accounts→shops`、`channel_products→products_spu`、`channel_product_variants→products_sku`
- **FK 列 `_pk` 化（全库统一）**：`shop_pk`×6（含 after_sales.cases / finance.payouts / linkage.account_links / procurement.spu_images）、`order_pk`×4（order_lines / cases / shipments / settlement_transactions）、`spu_pk`×9、`sku_pk`×2
- **上游文本 id**：`external_account_id→shop_id`、`external_product_id→spu_id`、`external_variant_id→sku_id`、`external_order_id→order_id`
- **sales_orders 时间列（D1，仅此表）**：`source_created_at→order_time`、`source_updated_at→order_modify_time`
- **API（D2/D3）**：响应字段同步（shop_id/spu_id/sku_id/order_id/order_time/order_modify_time）；路径参数 `{account_id}/{product_id}/{order_id}→{shop_pk}/{spu_pk}/{order_pk}`（by-external→`{shop_id}`）；external-api.md 活契约已同步
- **视图重建**：`linkage.effective_product_links` / `analytics.ad_product_links`（source 引用+输出列）
- **保留**：procurement/miaoshou/credentials 同名词、快照列 external_**snapshot、SPU 等 scope-A 的 source**、DB 对象名（约束/索引）不变
- 验证：rename-scratch + live 全量 fast 912 passed / 0 fail；备份 `backups/tts_erp_pre_commerce_rename_20260905T210856Z.sql.gz`

## 2026-09-05 (fix) — 全量测试稳定性：修两个顺序/残留依赖 bug

修复导致 `scripts/test.sh fast` 偶发红的问题（均与本次 ops 无关的预存问题）：

- `tests/jobs_tiktok/test_after_sales_job.py::test_after_sales_unknown_order_dedup_across_ticks`：
  select 未按 external_id 过滤，会把生产真实未解决的 UNKNOWN_ORDER 行（sync worker 写入）算进计数 →
  断言 3≠1 误挂。改为只查自己那行（`external_id == "R_DUP"`）。
- `tests/api/conftest.py`：确定性 TEST_ key 改 **PostgreSQL upsert（ON CONFLICT DO UPDATE）**。
  残留 key（run 被 kill 等导致 teardown wipe 未跑）会让后续所有 api 测试的 key fixture 撞
  `ix_api_keys_key_hash` 唯一约束 → 401 级联全 api 域（曾观察到 ObjectDeletedError / 单次 run 50+ 失败）。
  幂等覆盖后自愈；验证：手工插入残留 key 后测试照常通过。

## 2026-09-05 (ops) — v1 legacy `public.*` 归档删除（19 张业务表 DROP）

v2 切流的 v1 数据回查窗口提前收口：按 `docs/archive/refactor-tech-plan-v2.md` §7.1 step 5 流程
（先 dump 归档 → 再 DROP）删除 v1 遗留层。**只删 legacy 数据表，不动 v2 基础设施**。

- DROP 19 张 `public` v1 业务表：orders / order_items / order_shippings / payments / shops /
  returns / cancellations / statements / statement_transactions / logistics_tracking(_events|_targets) /
  miaoshou_shops / miaoshou_price_templates / miaoshou_collect_box_details / miaoshou_move_collect_tasks /
  sync_log / api_keys / alembic_version（+ 附属索引、2 个 standalone 序列）。
- 同步清理 3 个仅服务 v1 表的孤儿函数：`touch_updated_at`、`trg_sync_log_retention_fn`、`cleanup_sync_log`。
- **保留** `public` schema 与 `public.fn_touch_updated_at()`——migration 0001 的 updated_at 自动维护
  触发器函数，41 个 v2 表触发器依赖（`tests/db/test_time_fields_convention.py` 锁定）。
- 归档：`/home/schan/backups/tts_erp_public_v1_legacy_20260905T110814Z.sql.gz`（schema+data 1.2MB，可完整恢复）。
  oauth_receiver（独立 DB）未动。
- `scripts/regen_schema.py` 重生成 `docs/schema/schema_tts_erp.sql`（-839 行，public 遗留段落移除）。
- 验证：DROP 后 public 业务表 0 残留、`fn_touch_updated_at` 在、41 触发器完好、相关测试 0 fail。

## 2026-09-05 (refactor) — analytics schema reorg（migration 0007，删 4 张僵尸表 + 审计改文件日志）

依据 `docs/archive/reorg-plan.md`（2026-09-05），analytics schema 从「5 表 + 1 view」收成「1 表 + 1 view」：

### Schema / migration

- `alembic/versions/0007_analytics_reorg_drop_dead_tables.py`：
  - DROP `analytics.ad_records`（生产零 SELECT,与 ad_raw.response.body 重复存同一 payload）
  - DROP `analytics.ad_daily_completeness`（has-data 已查 ad_raw,该表不参与协议,仅第三次写放大）
  - DROP `analytics.ad_shop_timezones`（生产读写路径均死：fetch_timezone 仅测试调用,
    4 条 SQL 常量都是未执行死 SQL,_today_in_tz 无调用方）
  - DROP `analytics.ad_audit_log`（审计改文件日志，见下）
- 保留 `analytics.ad_raw`（source-of-truth,5 元组 unique 幂等 upsert）与
  `analytics.ad_product_links` VIEW（不变,仅读 ad_raw）

### 代码改动

- `tts_erp_v2/db/models/analytics.py`：删 4 个类（AdRecord / AdDailyCompleteness /
  AdShopTimezone / AdAuditLog）,仅留 AdRaw;`db/models/__init__.py` 同步
- `tts_erp_v2/analytics/repository.py`：删 9 条死 SQL 常量 + `write_audit()` /
  `purge_expired()` / `fetch_timezone()`;`upsert_dump()` 缩为**单表写**
  (只 INSERT ad_raw, ON CONFLICT 5 元组 DO UPDATE, RETURNING xmax=0 判
  inserted/duplicate)
- `tts_erp_v2/api/v2/analytics.py`:删全部 `write_audit` 调用与 import;新增
  `tts_erp_v2.analytics.ingest` logger,get_cursor/post_dumps 的成功与错误
  路径各打一条 key=value 单行（字段 1:1 对齐原 ad_audit_log 列）。
  `_audit_and_error` 仍写 stderr（2026-08-30 事故回归守护点）+ 同一份
  消毒 message 进 logger。HTTP 响应契约逐字节不变。
- `tts_erp_v2/jobs/analytics_retention.py`:整文件删除（4 张表 drop 后无对象可 purge）
- `tts_erp_v2/sync_worker/scheduler.py`:JOBS 摘除 `analytics.retention`
  条目及注释段（JOBS 数 13 → 12）

### 审计迁移语义

- 旧 audit 表职责迁出到 `tts_erp_v2.analytics.ingest` logger,与
  `middleware/access_log.py` 全站请求日志同源（stderr/stdout → logs/ 下文件）
- 成功路径也补一条 log（旧 audit 表只写 success path 但 ops 用得不多;
  现在 records 计数可从 log 看到）
- 历史 54,786 行 ad_audit_log 随 drop 丢失（已接受;如需留底,部署前
  SELECT 导出到日志文件）

### 测试

- `tests/analytics/test_repository.py`:删 fetch_timezone 3 个 + write_audit 2 个 +
  purge_expired 2 个 +_add_days /_subtract_days 6 个测试（共 13 删）;
  cleanup 从 5 张表缩为 1 张（ad_raw）。upsert_dump 行为测试保留并
  加注释说明「派生表已 drop,新代码只写 ad_raw」
- `tests/api/test_analytics_v2_contract.py`:`test_v2_dumps_audit_log_written`
  改写为 `test_v2_dumps_emits_ingest_log_line`（caplog 断言 logger 单行）;
  cleanup 从 5 张表缩为 1 张
- `tests/api/test_analytics_v2_errors.py`:`test_schema_invalid_persists_error_message_in_audit_log`
  改写为 `test_schema_invalid_persists_message_in_ingest_log`（caplog
  断言 logger.warning 行,消毒契约保留）;`_cleanup_audit_rows` fixture 删
- `tests/sync_worker/test_analytics_retention.py`:整文件删除
- `tests/sync_worker/test_scheduler_jobs_coverage.py`:`EXPECTED_JOB_INTERVALS`
  删 `analytics.retention`;`len(JOBS)` 断言 13 → 12
- `tests/sync_worker/test_main.py`:`_fmt_duration` parametrized fixture
  中删除 analytics.retention 注释行;`test_print_jobs_renders_table_without_db`
  去掉 retention 断言

### 文档

- `docs/archive/dump-architecture.md`:新增 D5「schema 3 → 1」决策;
  §3.1 数据流图（写 3 表 → 1 表）;§10 上线清单（监控项调整）
- `docs/archive/reorg-plan.md`:实施依据
- `AGENTS.md` §8 目录地图:analytics schema 标注「仅 ad_raw 1 表」
- `docs/ops/analytics-sync.md`:表清单/retention 段落同步;文件树注释更新

### 范围外（明确未做,另记未决）

- `ad_raw` append-only 语义改造
- typed 事实表(`ad_product_daily` 等)
- view 改为基于事实表 / 加窗口参数
- Chrome 扩展协议变更

## 2026-09-05 (feature) — analytics.ad_product_links 视图（广告×商品关联 + 出单量/消耗，migration 0006）

从 `analytics.ad_raw` 的 `post_product_list` 原始 dump 派生「广告(计划) ↔ 商品(SPU)」关联视图。

### Storage / schema（alembic `0006_ad_product_links_view.py`）

- 新 DB 层视图 `analytics.ad_product_links`（无 HTTP 端点，同 `linkage.effective_product_links` 模式）：
  粒度 = (seller_id, advertiser_id, campaign_id, product_id) 一行，跨 ad_raw 已捕获全部 day 聚合。
- 指标：出单量合计 `order_sku_total`（SUM onsite_roi2_shopping_sku，TikTok Orders(SKU) 口径，
  含自然归因单）、广告消耗合计 `real_cost_total`（SUM mixed_real_cost）、出单 GMV 合计
  `order_value_total`；窗口元数据 observed_days/first_day/last_day；商品名/状态取最后观测日。
- ERP 富化：LEFT JOIN commerce.shops（external_account_id=seller_id）/ products_spu
  （external_product_id=SPU）带出内部 shop_pk / spu_pk（目录外为 NULL）。
- 健壮性：JSON 数值字符串先正则校验再 cast（脏值→NULL→0）；修复前无业绩字段的旧 dump
  保留关联行、业绩为 0。
- 语义/口径/查询示例：`docs/archive/ad-product-links-view.md`；测试
  `tests/analytics/test_ad_product_links_view.py`（5 tests）。验证：视图合计 vs ad_raw 直接
  求和 1207.17 / 139 完全一致；当前 337 对（228 广告计划 / 111 SPU）。

# tts-erp CHANGELOG

## 2026-09-02 (feature) — Analytics ingest dump architecture（migration 0005）

设计文档：`docs/archive/dump-architecture.md`（4 个 lock-in 决策）。配套 Chrome
扩展端（`tk-adv-cost-monitor`）同步 release（插件 repo commits 3d7ddb7 → 8975e4e）。

### 协议（breaking，随扩展同窗口发布）

- `POST /v2/analytics/sync/batches`（批量 records[]）→ **`POST /v2/analytics/sync/dumps`**：
  body 单 dump object（`{protocolVersion, requestId, scope, dump:{endpoint, method, day,
  campaignId, request, response, capturedAt}}`），严禁批量。响应 `data:{idempotencyKey, status}`。
- `GET /v2/analytics/sync/cursor` 从 work-list（`items[]/nextRequiredDay/pageSize/cursor/timezone`）
  降级为 **has-data 预检**：`?sellerId&advertiserId&endpoint&day[&campaignId]` →
  `data:{day, endpoint, storageKey, hasData}`（查 `ad_raw` existence）。
- `protocolVersion ∈ {1,2}`（2 = dump 单 object 形状）；idempotency key 算法不变（6 字段，page 固定 1）。

### Storage / schema（alembic `0005_ad_raw_per_unit_day.py`）

- 新 `analytics.ad_raw`：source-of-truth，1 dump 1 行完整 HTTP 交换（request/response JSONB）；
  UNIQUE `(seller_id, advertiser_id, endpoint, day, campaign_id)`；无 FK 到派生表；retention 不 purge。
- drop `ad_daily_pages`（page bitmap）、`ad_cursors`（cursor work-list 状态）。
- `ad_records` 去 `page` / `expected_page_count` 列；唯一约束改 5 元组
  `uq_analytics_records_unit_day`；`ad_daily_completeness` 只留 `captured_at`
  （existence 语义 = has-data 查 ad_raw）。
- `tts_erp_v2/db/models/analytics.py` 对齐 5 表现状（删 AdDailyPage/AdCursor，加 AdRaw；
  AdRecord/AdDailyCompleteness 去 page/expected/is_complete 列）。

### Code

- `tts_erp_v2/api/v2/analytics.py`：`post_dumps`（含 size 闸 2MB/256KB、storage_key 由
  `STORAGE_KEY_BY_PATH` 推导、SCHEMA_INVALID structured errors[]）+ `get_cursor` has-data。
- `tts_erp_v2/analytics/domain.py`：删 Record.page/expected_page_count/CursorEntry/CursorPage；
  新增 DumpPayload/DumpResult/HasDataResult。
- `tts_erp_v2/analytics/repository.py`：raw SQL（SQL_INSERT_RAW / SQL_INSERT_DERIVED /
  SQL_UPSERT_COMPLETENESS）+ `has_data()` + `upsert_dump()`；`STORAGE_KEY_BY_PATH` 常量。
- `tts_erp_v2/jobs/analytics_retention.py`：ad_raw 永久保留语义（docstring 同步）。

### Tests

- `tests_v2/api/test_analytics_v2_contract.py` 重写：cursor has-data（before/after dump）、
  `/dumps` 单 dump insert+duplicate、v1 404、unknown endpoint 400、audit log、envelope。
- `tests_v2/api/test_analytics_v2_errors.py`：payload 形状 records[] → dump 单 object；
  structured errors loc `['records',0,·]` → `['dump',·]`。
- `tests_v2/api/test_endpoints_index.py`：`/batches` 断言 → `/dumps`。

### Docs

- `docs/archive/dump-architecture.md` 新增（★ 事实源）；旧 5 文档（analytics-sync.md /
  architecture.md / compatibility.md / plugin-integration.md / openapi.yaml）加 superseded banner。
- `docs/api/external-api.md`：analytics 节重写（/cursor has-data + /dumps 协议/示例/错误表/矩阵）。
- `docs/ops/analytics-sync.md` v0.5.0 → v0.6.0 全量重写 dump 版。
- `AGENTS.md` §3 端点表 `/batches` → `/dumps` + 「已拆除」加 /batches 404 + ad_daily_pages/ad_cursors drop。

## 2026-09-02 (feature) — Analytics ingest v2 化 + /v2 路径硬切

设计文档：`docs/analytics-v2-migration-plan.md`（4 个决策）。迁移实战见
`docs/analytics/`（原 `analytics_sync/docs/` 整包迁入）。

### Storage / schema

- 新 schema：`analytics`（原 `public.analytics_*` 6 表整包 `SET SCHEMA` + `RENAME` → `ad_*`，零拷贝）；
  alembic migration `0004_analytics_ad_schema.py`（dual-path：老库迁移 / 全新建表）。
- 新 SQLAlchemy 模型：`tts_erp_v2/db/models/analytics.py`（6 个表映射 `ad_records` / `ad_daily_pages` /
  `ad_daily_completeness` / `ad_cursors` / `ad_shop_timezones` / `ad_audit_log`）。
- 新 SQLAlchemy repository：`tts_erp_v2/analytics/repository.py`（语义与原 `analytics_sync/pg_repositories.py` 完全一致；
  `FOR UPDATE` → `with_for_update()`，`ON CONFLICT DO NOTHING` → `pg_insert().on_conflict_do_nothing()`）。
- 新 sync-worker daily job `analytics.retention`（`tts_erp_v2/jobs/analytics_retention.py`）：
  删 `analytics.ad_records` `received_at < 90d` + `analytics.ad_audit_log` `created_at < 30d`（env 可调）。
- `tts_erp_v2/db/base.py::SCHEMAS` += `"analytics"`。

### API

- 新路由：`tts_erp_v2/api/v2/analytics.py`（`APIRouter(prefix="/v2/analytics/sync")`），
  handler `get_cursor` / `post_batches`；协议 envelope 与响应形态与 v1 byte-equivalent。
- `tts_erp_v2/app.py`：用新 `analytics.router` 替换原 `analytics_sync_router` 挂载。
- `tts_erp_v2/middleware/auth.py`：路径分类 `/v1/analytics/sync/*` → `/v2/analytics/sync/*`（readwrite）。
- **硬切**：无 `/v1` 别名（单挂载决策）；`/v1/analytics/sync/*` 同 release 下线为 404。
  Chrome 扩展必须同窗口发布只改 path 后缀的更新，否则 404。

### Tests

- 新 `tests_v2/api/test_analytics_v2_contract.py`（11 契约测试：auth 矩阵 401/403/200、
  `/v1` 404、`sellerId/advertiserId` 回显、inserted/duplicate/mismatch 三态）。
- 新 `tests_v2/api/test_analytics_v2_errors.py`（从 `test_analytics_sync_errors.py` 移植并改 /v2）；
  删 autouse `ALTER TABLE` fixture（alembic 单轨接管 schema）。
- 删 `tests_v2/api/test_analytics_sync_mount.py` + `tests_v2/api/test_analytics_sync_errors.py`。
- `tests_v2/api/test_endpoints_index.py` + `scripts/demo_analytics_sync_client.py` 路径改 /v2。

### 拆除

- 删 `analytics_sync/` 包（README / app.py / domain.py / pg_repositories.py / schema.sql / migration_v2.sql / retention.sql）。
- `scripts/demo_analytics_sync_client.py` 路径引用：`analytics_sync/docs/...` → `docs/analytics/...`。
- `api_keys.py --scopes` help 文本：「analytics_sync per-seller restriction」 → 「analytics ingest per-seller restriction」。

### Docs

- `AGENTS.md` §3 端点表加 `/v2/analytics/sync/{cursor,batches}` 行 + §3「已拆除」加 /v1 404 条 + §9.5 更新 + §6 文件表加 `tts_erp_v2/analytics/` 行 + `docs/analytics/` 引用。
- `docs/api/external-api.md` §3 analytics 节全段 /v2 化（mount/路径/env var/curl/稳定性矩阵）。
- `docs/ops/analytics-sync.md` v0.4.0 → v0.5.0 重写头部 + 状态表 + 文件布局 + 表清单 + 端点列表。
- `docs/analytics/`（原 `analytics_sync/docs/`）5 文件 `/v1` → `/v2`、表名 `analytics_*` → `analytics.ad_*`、
`层架构引用更新、`cron` retention → `sync-worker job`。

## 2026-08-31 (feature) — Procurement console redesign + SPU image storage（branch `feature/procurement-ui`）

设计文档：`docs/archive/procurement-ui-redesign.md`（design tokens + API contracts）。

### Backend — MinIO + `/v2/spu-images/*`

- 新 `tts_erp_v2/storage/minio_client.py`：`MinioClient.from_env()` 包装 minio SDK
  （presigned PUT/GET、bucket 自举、head/stat）；配置走 `.env` `MINIO_*` 块。
- 新 `tts_erp_v2/api/v2/spu_images.py`：
  - `POST /v2/spu-images/upload-url`（readwrite）— 签发 presigned PUT，落 `awaiting_upload` 行
  - `POST /v2/spu-images/{id}/confirm`（readwrite）— head 校验对象存在后置 `ready`
  - `GET /v2/spu-images[?spu_pk=]`（readonly）— ready 列表 + presigned GET URL
  - `DELETE /v2/spu-images/{id}`（readwrite）— 软删
  - Cookie 会话下的 mutation 带 CSRF guard（与 manual-costs POST 同款）
- 新 `docs/schema/schema_storage.sql`：`procurement.spu_images` 表。
- **fix**: `GET /v2/spu-images` 不带 filter 时 `CAST(:cp_id AS bigint)` 修
  `AmbiguousParameter` 500（回归测试 `test_list_without_spu_pk_returns_all_ready`）。
- `pyproject.toml`：补 `[project]` 依赖清单（含 `minio>=7.2`），uv/pip 可解析。

### Frontend — operator console 重做

- `tts_erp_v2/api/v2/pages.py` 重写：`/v2/pages/manual-costs` 改为壳页面
  （shop switcher + 三 tab 工作台：Needs cost / Needs photo / Recently filed）。
- 新 `tts_erp_v2/static/{css/console.css,js/console.js}`：`/static/` 挂载
  （readonly 级 auth，匿名 401；浏览器走 cookie 登录流）。
- `middleware/auth.py`：`/static/` 归 readonly 前缀；`/v2/spu-images*` 按
  GET=readonly / mutation=readwrite 分类。

### 顺带修复

- **`/endpoints` 懒加载路由**：FastAPI ≥0.141 `include_router` 变 lazy，
  `app.routes` 里是 `_IncludedRouter` 占位符导致 introspection 丢路由/出 `None` path；
  本分支初版用 `_iter_resolved_routes()`，merge 时统一到 master 的
  `_walk_v2_routes()`（前缀拼回 + 递归，2026-08-30 fix 条目）。

### 测试

- 新 `tests_v2/storage/test_minio_client.py`（mock MinIO）、
  `tests_v2/api/test_spu_images.py`（20 tests，fake MinIO + 真 PG）、
  `tests_v2/api/test_manual_costs_page_v2.py`、`test_missing_cost_photos.py`。
- `tests_v2/api/test_pages.py` 适配新壳页面 + `/endpoints` 懒加载回归。

## 2026-08-30 (fix) — analytics_sync 400 SCHEMA_INVALID 盲区的可观测性修复 + 客户端协议错配定位

### 事故

2026-08-30 17:39 ~ 19:18 UTC，Chrome 扩展真实流量（key_prefix
`c8b767dafb9432b6` / `af2690c861ab0385`，seller `7494763368967603447`）
`POST /v1/analytics/sync/batches` **100% 返回 400 SCHEMA_INVALID**；
cursor GET 同期全部 200。audit 表只有 error_code 没有 Pydantic message，
access log 只有 body 字节数 → 服务端无法定位是哪个字段校验失败。

### 根因（客户端协议错配）

客户端 `chrome-plugins/ads-data-sync/src/core/analytics-sync-v2.ts` 的
`AnalyticsSyncRecord` 只发 `{idempotencyKey, storageKey, campaignId, day,
page, expectedPageCount, payload}`；服务端 `RecordIn` 另外要求
`endpoint / method / response / source / capturedAt` 五个 required 字段。
`BatchRequest.model_validate()` 抛 5×"Field required" → 400。
字节数吻合：客户端结构 385 B + 真实 payload ≈ 194 B = 观测到的 579 B。
另发现 cursor 协议同样错配：客户端 `parseCursor` 要求 items 元素含
sellerId/advertiserId，服务端 items 只含
`{storageKey, campaignId, latestCompletedDay, nextRequiredDay}` →
客户端永远拿到 null cursor（不导致 400，但导致永远全量重采）。

### 修复（本次提交）

- **`analytics_sync/app.py::_audit_and_error`**：所有 4xx/413 拒绝额外写一行
  stderr 诊断（`[analytics-sync] reject status=… code=… request_id=…
  key_prefix=… message=<截断 500 字符的 Pydantic message>`）。message 只含
  字段名 + Pydantic input_value 截断值，不回显 body / Authorization。
- **新增 `tests_v2/api/test_analytics_sync_errors.py`**（5 个用例）：
  SCHEMA_INVALID / MALFORMED_JSON / UNSUPPORTED_PROTOCOL_VERSION /
  PAYLOAD_TOO_LARGE 都写 stderr；且不泄露 token / body。

### 后续（部分已落地）

- ~~cursor items 需补 sellerId/advertiserId~~：**已于 2026-08-30 修复**
  （`get_cursor` items 每行回显请求 scope；测试
  `test_cursor_items_include_scope_fields` 锁定契约；客户端 parseCursor
  保持严格校验不放宽）。
- 客户端 record schema 对齐在 `chrome-plugins/ads-data-sync` **0.2.0**
  落地：上传完整 RecordIn 字段（endpoint/method/requestBody/response/
  source/capturedAt/schemaVersion），旧本地记录（仅有 payload）标记
  LOCAL_RECORD_INVALID 不再重试，等待重采覆盖。

## 2026-08-30 (refactor) — analytics_sync 统一到 tts-erp v2：standalone :9878 退役

把 Chrome 扩展 (`tk-adv-cost-monitor`) 上传 / cursor 后端从独立 FastAPI 进程
(:9878, `uvicorn analytics_sync.app:app`) 合并到 tts-erp v2 进程 (:9877)，
统一鉴权 + 限流 + 访问日志，简化部署 / 调试 / 监控。

### 触发事故

- 2026-08-30 14:59:29 ~ 15:00:25 UTC（56 秒窗口）Chrome 扩展发起 54 次
  `GET /v1/analytics/sync/cursor`，**全部 404**。nginx access.log 显示
  `up="-"` `rt=0.000`，落到了 daqiangcn 静态站 fallback → 912 字节 HTML。
- 根因：`nginx services.conf` 缺 `/v1/analytics/sync/` location；
  即使补上 nginx 转发到 :9878，standalone 进程的 nginx 反代也不存在。
- 客户端 syncBaseUrl 一直是 `http://daqiang.nat100.top/v1/analytics/sync/cursor`
  （按 `:9878` 直连的 standalone 设计填的），**nginx 没接管 = 100% 失败**。

### 修复

- **`tts_erp_v2/app.py`**：`include_router(analytics_sync_router, prefix="/v1/analytics/sync")`，
  router + handlers 从 `analytics_sync/app.py` 导入。v2 `AuthMiddleware` /
  `RateLimitMiddleware` / `AccessLogMiddleware` 统一接管。
- **`setup/nginx/conf.d/services.conf`**：新增 `location /v1/analytics/sync/`
  → `proxy_pass http://127.0.0.1:9877`（无尾 `/`，URI 原样透传避免前缀被剥）。
- **e2e 验证**：公网 `http://daqiang.nat100.top/v1/analytics/sync/cursor?...`
  带 admin token 三种 storageKey 全部 HTTP 200，envelope 标准。

### 退役内容

- **进程**：standalone :9878 (PID 3269937, `uvicorn analytics_sync.app:app`)
  kill，端口释放。
- **模块**：
  - `analytics_sync/auth.py`（`SyncAuthMiddleware` + 5 个 helper）删除
  - `analytics_sync/rate_limit.py`（`SyncRateLimitMiddleware` + sliding window helper）整文件删除
  - `analytics_sync/app.py:736-789`（`app = _FastAPI(...)` + 独立 `/healthz` + `/endpoints` + standalone 中间件挂载）删除
- **测试**：`analytics_sync/tests/`（9 文件 + conftest.py）整目录删除
  —— 测试对象是已死的 standalone app + 中间件。新 `tests_v2/api/test_analytics_sync_mount.py`
  （7/7 passed）覆盖挂载 + 鉴权契约，handler 业务逻辑靠真实 Chrome 扩展流量验证。
- **孤儿**：`pytest.ini`、`conftest.py`（无 tests/ 后无引用）、`.pytest_cache/`、`.ruff_cache/` 删除。
- **文档**：`docs/ops/analytics-sync.md` 顶部 + "当前状态" + "文件布局" 重写；
  `analytics_sync/README.md` 全量重写；
  `analytics_sync/docs/analytics-sync.md` "## 7. Curl examples" + "## 10. Deployment" 重写。
- **DB schema 不动**：5 张 `analytics_*` 表（`analytics_records` /
  `analytics_cursors` / `analytics_shop_timezones` / `api_keys` /
  `analytics_audit_log`）继续被路由使用。

### 不变项

- DB 表、5 张表结构、API 契约（`/v1/analytics/sync/cursor` GET + `/batches` POST）、
  鉴权语义（Bearer / X-API-Key，api_keys 表，readwrite 角色）、限流策略
  （每 key 100/min）、错误 envelope（`{code, message, requestId, retryable}`）、
  Chrome 扩展 syncBaseUrl、nginx 公网入口 —— 全部不变。
- v2 的 AuthMiddleware 早就知道 `/v1/analytics/sync/*` 是 readwrite
  （`tts_erp_v2/middleware/auth.py:91`），无需改鉴权分类。

### 客户端

- Chrome 扩展 **零改动**。原 syncBaseUrl
  `http://daqiang.nat100.top/v1/analytics/sync/cursor` 现在直接 200。
- nginx 上**保留** `/tts/v1/analytics/sync/` 兜底（走 `/tts/` 旧 location，
  剥离前缀后转 `/v1/analytics/sync/cursor` 给 :9877）—— 给任何习惯了
  tts-erp 命名空间的老脚本。

## 2026-08-30 (fix) — v2 `GET /endpoints` 递归修：暴露 `_IncludedRouter` 子路由

`tts_erp_v2.app:build_app()` 通过 `include_router()` 挂载 7 个业务子路由
（commerce / linkage / reporting / pages / llm_context / auth / analytics_sync）。
FastAPI 0.141 把每个 `include_router` 子包成一个 lazy `_IncludedRouter`，
其上没有 `path` 属性——原 `endpoints_index` 用 `for r in app.routes: if not path: continue`
扁平遍历，**静默丢掉所有业务路由**，只返 FastAPI 元端点（`/docs`,
`/openapi.json`, `/healthz`, `/endpoints` 等 6 条，count=6）。运维
通过 `GET /endpoints` 看到的"v2 API 表面"完全是误导：以为挂了 v2 路由
实际一个都没列出来。

### 修复

- **`tts_erp_v2/app.py`**：抽出 `_walk_v2_routes(routes, prefix="")` 纯 helper，
  递归进入 `_IncludedRouter.original_router.routes`，并从
  `_IncludedRouter.include_context.prefix` 拼回 `include_router(prefix=...)`
  传的 prefix —— FastAPI 0.141 在子 APIRoute 上**不** 应用 prefix，
  prefix 只存在 `_IncludedRouter.include_context`。`endpoints_index` 改为
  `sorted(_walk_v2_routes(app.routes), key=lambda x: x["path"])`。
- **`tests_v2/api/test_endpoints_index.py`**：6 个测试覆盖
  - 200 status
  - v2 业务路由在返回中（commerce / linkage / reporting / pages / llm / auth）
  - **analytics_sync 在返回中**（`/v1/analytics/sync/cursor`、
    `/v1/analytics/sync/batches`，regression guard）
  - 含 path-param 的路由（`{order_id}`、`{issue_id}/resolve`）
  - `count == len(endpoints)` 内部一致性 + `count > 6` 防止倒退
  - 排除无 path 的内部 entry

### 验证

- 修后 `GET /tts/endpoints` 返 `count: 34`，含 7 个 analytics_sync / v2
  路由 + 全部含 `{param}` 的路由。
- v2 api 测试套件 69 passed（63 原有 + 6 新 endpoints_index），无回归。

## 2026-08-27 (fix) — Review remediation Waves 1-4（可用性 / 数据正确性 / schema / 测试基建）

按 `plans/review-remediation-2026-08.md` 执行的三路 review 修复：

### Wave 1 — 止血（commit `ec9bf77`）

- **auth**: `lookup_role` 移出 event loop（`anyio.to_thread`）；无效 key 负缓存（20s）；
  PG down fail-closed 503；被拒请求计入限流桶（暴力枚举不再免限流）。
- **analytics_sync**: `post_batches` 不再在 event loop 上跑同步 psycopg；`nextCursor`
  在真分页落地前恒 null（之前是假分页，客户端会死循环）；`fetch_timezone` 改 read-first。
- **persist_shop**: 不再把明文 `shop_cipher` 落库（凭证单源在 oauth-receiver）。
- **_get_creds**: `TokenError.status` 透传（404=店铺未授权 vs 502=上游故障）；
  意外错误返回固定文案 502，内部细节只进日志。
- **sync_cron**: `http_json` 补捕 `TimeoutError/OSError`（一次慢调用不再炸整轮）；
  oauth DB down 退出码 4（之前静默 exit 0）；物流 plan 分批 ≤80 单/次；`flock` 防重叠。
- **tts_business**: payments/statements 中途分页失败置 `error`（窗口不再越过缺口前进）；
  裸 `int()` 全部改 `_body_int`/`_body_int_opt`（脏输入不再 500）。
- **sync_logistics_tracking**: PG advisory lock（重叠返 409）+ `max_per_run` 硬上限 100 + jitter。

### Wave 2 — Schema housekeeping（commit `aa53b9d`）

- 删重复/冗余索引 ×4；`idx_logistics_tracking_overseas` 改部分索引。
- 新增 `idx_orders_shop_ct`（/db/orders 分页走 Index-Only-Scan）、
  `idx_order_shippings_tracking`（cron 每 10 分钟热路径不再全表扫）、
  `idx_orders_status`、`idx_stmt_txns_type`。
- `DROP TABLE logistics_events`（死表，零写入方）；`DROP COLUMN shops.shop_cipher`。
- 清理两库互灌：tts_erp 库的空 `oauth_tokens` + oauth_receiver 库的 23 张空业务表。
- `sync_log` retention 单一入口（trigger 委托 `cleanup_sync_log(60)`）。
- crontab 挂上 analytics_records(90d) / analytics_audit_log(30d) 每日清理。
- `regen_schema.py` 拆成 `schema_oauth.sql` + `docs/schema/schema_tts_erp.sql`（不再一文件灌两库）。
- `order_shippings.raw` 只存物流子集（不再复制整单 JSON）。

### Wave 3 — 结构性（commits `0566571`, `8af34f9`, `ed81fc5`）

- **连接池**：`db_connect()` 走 `psycopg_pool.ConnectionPool`（min 1 / max 10），
  同步批次不再每查询一次 connect/close。
- **tiktok_request**：429/5xx/网络错误有界重试（指数退避+jitter，上限 2 次）；
  4xx 立即返回不浪费配额。
- **/sync/order/{id}**：从 501 变为实现（body.shop_id → 本地 orders 表 → 404）。
- **_invoke_legacy_sync**：`getattr` + 501 兑底（legacy 方法被删时不再 KeyError→500）。
- 删 `PlainHttpClient`（生产零引用）。

### Wave 4 — 杂项 + 测试基建

- **miaoshou**：`_call` 的 HTTP 错误透传真实状态码（`http.client` 不抛异常，
  之前 CDN 502 被误报为 code=0 "无法解析响应"）。
- **analytics_sync scope_grants**：同维度多值改 OR 语义；未知 scope 前缀 fail-closed。
- **DEFAULT_TIMEZONE** 移到 `analytics_sync/domain.py` 单一来源。
- **oauth state**：`not_registered`/`mismatched` 仍放行的行为加了 WARNING 日志 +
  注释说明（若需严格 CSRF 拦截，改 `handle_callback` 一处即可）。
- **测试基建**：修 `test_oa_uath_receiver_url_removed.py` 弹 sys.modules 不恢复
  导致的 pytest session fixture 级联崩溃（tdd/ 从 129 passed + 372 errors 修复为
  491 passed + 0 errors）。

## 2026-08-27 (feat) — analytics_sync protocolVersion 2：页级完整性 cursor

### 问题

v1 协议下，客户端某天只传了第 1 页（共 3 页）时，服务端也会把该日标记为 complete
并推进 cursor —— 多页数据尚未收齐就错误推进每日 cursor，后续页永远丢失。

### 修复（v2 协议）

- **每日数据单元** = `sellerId + advertiserId + storageKey + campaignId + day`。
  仅当 `analytics_daily_pages` 中 `1..expectedPageCount` 全部页码齐后才标记 complete。
- 新表 `analytics_daily_pages`（页级证据）+ `analytics_daily_completeness`
  （每日聚合状态，避免 cursor 查询扫原始 JSON）；`analytics_records` 加
  `expected_page_count` 列；`analytics_cursors` 加 `first_seen_day` 锚点列。
- `latestCompletedDay` 只能是连续完整日期前缀的最后一天，不允许跳过较早缺失日期；
  `nextRequiredDay` 为服务端权威值（latest+1 / first_seen / bootstrap 三段式）。
- 页数冲突（同一单元同日 expectedPageCount 不一致，批内或跨批）→ 逐条 rejected
  `PAGE_COUNT_CONFLICT`，`retryable=false`，cursor 不动。
- 记录写入 + 完整性标记 + cursor 推进在**同一事务**内完成。
- **v1 兼容**：v1 请求继续接受，每条记录视为 implicit `expectedPageCount=1`（单页日），
  行为与旧版一致；v1 记录无法把 v2 声明的多页日错误标记为 complete（会撞
  PAGE_COUNT_CONFLICT）。幂等键算法不变（expectedPageCount 不入键）。

### Files changed

- `analytics_sync/migration_v2.sql` (new) — 幂等迁移 + 存量数据回填
- `analytics_sync/schema.sql` — 新表 + 新列 + 六列组合索引
- `analytics_sync/domain.py` — Record 加 `expected_page_count` / `protocol_version`
- `analytics_sync/pg_repositories.py` — upsert 重写：页跟踪 + 完整性重算 + 连续前缀 cursor
- `analytics_sync/app.py` — 接受 protocolVersion 1/2，v2 校验，`result.rejected` 合并
  （修复仓库层 rejected 被静默丢弃的 bug）
- `analytics_sync/tests/test_protocol_v2.py` (new) — 19 个 v2 验收测试（含并发）
- `analytics_sync/tests/test_batches.py` / `test_concurrency.py` — 适配新签名与连续前缀语义
- `analytics_sync/docs/openapi.yaml` / `analytics-sync.md` / `plugin-integration.md`
  / `compatibility.md` — v2 契约与 v1↔v2 兼容策略文档
- `tdd/test_analytics_sync_integration.py` — unsupported-version 测试改用 99

## 2026-08-25 (fix) — /healthz 撒谎 + tts_erp.shops 空 + schema.sql 严重过时

### 三件据 drift 被发现（读 /db/orders 时磕到）

1. **`/healthz` 报 `oauth_receiver.token_count: 0`，但 `oauth_tokens` 表实际有 2 行。**
   - 根因：`oauth_receiver_router._oauth_receiver_section()` 用了 `len(oc._token_history)`（进程内 deque，记最近 N 次 token-exchange），不是 DB 行数。重启后 deque 为空 → 监控永远错报。
   - 修复：加 `oauth_receiver_core.db_count_shops()` 走 `SELECT COUNT(*)`，healthz 改用这个。

2. **`tts_erp.shops` 表 0 行，但 `oauth_receiver.oauth_tokens` 有 2 行（Bridge nook VN + MOCK_SHOP_12345 US）。**
   - 根因：legacy `tts_erp.py._proxy_order` 每个订单详情 GET 后会调 `persist_shop`。FastAPI 接管订单路由后**完全没继承这一步**——shops 表从未被回写。
   - 修复：
     - `tdd/_backfill.py` 加 `backfill_shops_from_oauth()`（幂等）
     - FastAPI startup lifespan 自动跑一次
     - `POST /admin/shops/backfill`（admin 角色）手动触发
     - `_tiktok_proxy` 在 `persist_order_on_get=True` 路径上**也调** `persist_shop`（双保险）

3. **`schema.sql` 严重过时**：实际 DB 有 **24 张表**（schema.sql 只列了 16），缺 `analytics_*/logistics_*/statement_transactions` 等 7 张；`orders` 表列名是 `order_status_name`（AGENTS.md 写的 `order_status` 是错的）。
   - 根因：手写 schema.sql，没人维护。
   - 修复：`scripts/regen_schema.py` 从真实 PG 拉 schema，自动转 IF NOT EXISTS 幂等化、剔 \restrict 串、合并双 DB dump。
   - 验证：fresh DB clean apply 0 errors；二次 apply 报错都是 "already exists"（PG 限制 ADD CONSTRAINT 不支持 IF NOT EXISTS，header 已说明）。

### Files changed

- `tdd/oauth_receiver_core.py` — 加 `db_count_shops()`
- `tdd/oauth_receiver_router.py` — healthz 用 `db_count_shops()`
- `tdd/_backfill.py` (new) — `backfill_shops_from_oauth()` + `run_startup_backfill_if_configured()`
- `tdd/tts_erp_fastapi.py` — lifespan hook + `POST /admin/shops/backfill` + `_tiktok_proxy` 补 `persist_shop`
- `scripts/regen_schema.py` (new) — schema.sql 重新生成脚本
- `schema.sql` — 重新生成（1143 行，含两个 DB 的全部 24 张表）
- `tdd/test_healthz_token_count_fix.py` (new) — 4 个 healthz 测试
- `tdd/test_shops_backfill.py` (new) — 3 个 backfill 测试
- `tdd/test_tts_erp_routes.py` — 路由计数 54→55

## 2026-08-24 (fix) — sync_cron 每 10 分钟死循环 2h9min (Wave 3 Slice 2 遗留 bug)

### Symptom

`cron.service` 状态、`*/10 * * * *` crontab、`run_sync_cron.sh` wrapper 全部正常,服务也在跑,**但 `sync_log` 2 小时 9 分钟没新条目**。cron 每轮都死于第一步:

```
discover_shops failed: /shops failed: {'_http_status': 404, '_error': True, 'detail': 'Not Found'}
```

`/healthz` / `/endpoints` / `/db/*` 都 200,只有 `sync_log` 停摆——**外部不可见**。

### Root cause

Wave 3 Slice 2 (2026-08-18 批次) 删除了 `GET /shops`、`/shops/<id>`、`/token/<id>` 三个 oauth-receiver 代理路由,改为 in-process 调 `oauth_receiver_core.db_list_shops()`。**`sync_cron.py:discover_shops()` 没跟着改**——还在调 HTTP `/shops`。路由不存在 → 404 → cron 异常退出。

### Fixed

- **`sync_cron.py:discover_shops(base_url, api_key)` → `discover_shops(provider="tiktok")`**：直接 in-process 调 `oauth_receiver_core.db_list_shops(provider="tiktok")`,与 FastAPI app 走相同代码路径。`is_db_ok()` 为 False 时返 `[]`(不抛异常)。
- **`sync_cron.py` top imports**: 加 `tdd` 到 `sys.path`(让 `oauth_receiver_core` 可导入)+ 模块加载前注入 `OAUTH_DB_URL/OAUTH_DB_ENCRYPTION_KEY/OAUTH_DB_TABLE` 到 `os.environ`(否则 oauth_receiver_core 的 module-load `db_init()` 拿到空 env → `_db_ok=False` → `db_list_shops` 返 [])
- **`sync_cron.py` `main()`**: 调 `discover_shops()`(不再传 `base_url, api_key`)
- **`tdd/tts_erp_fastapi.py` `/endpoints` 文档**: 把误导的 `passthrough: [GET /shops, /shops/<id>, /token/<id>]` 改为 `passthrough_removed`, 指向 `oauth_receiver_core` 的 in-process 函数(这三条路由自 Wave 3 Slice 2 起就不存在,文档残留至今才暴露)

### Tests

- `pytest tdd/test_sync_cron_discover.py` → **6 passed** (新增测试,锁定 `discover_shops` 不发 HTTP、走 oauth_receiver_core,过滤 provider,DB 不可达返 [])
- 手动 `python3 sync_cron.py`: discovered **2 shops** (`MOCK_SHOP_12345` + `7494763368967603447`), 7 个 sync plan (orders/payments/statements/returns/cancellations/logistics/stmt_txns) 全部执行完毕, `sync_log` 新增 20+ 条 `status=ok` 行
- `bash restart.sh` + `curl /healthz` → `db_ok: true, last_sync_at: 1787570517` ✓
- `curl /endpoints | jq '.passthrough_removed'` → 3 行迁移说明 ✓

### Notes

- **Cron 调度本身无需改**:`*/10 * * * *` + `run_sync_cron.sh` 调 `python3 sync_cron.py`,下个 tick 自动 pick up 新代码,**无需 restart 任何服务**
- 下一次 cron 触发后, `logs/tts-erp-cron.log` 应该出现 `discovered N shop(s)` 而不是 `discover_shops failed: /shops failed: 404`
- `MOCK_SHOP_12345` 同步仍然 502 `Invalid shop_cipher`(预期内, mock shop 在 oauth_tokens 里没真正 token)
- 同样路径(`oauth_receiver_core` in-process)的 FastAPI app 一直 OK, 因为它在 cwd=`tdd/` 下启动且 `EnvironmentFile` 自动注入所有 `OAUTH_*` env; cron 需手动 `setdefault`,详见 commit diff

## 2026-08-24 (chore) — 妙手/万师傅 命名统一 + pyrightconfig.json 修复

### Changed

- **统一称呼为「妙手」**（消除项目里的「万师傅」残留，与 `miaoshou/` 目录名对齐）：
  - `miaoshou/__init__.py` / `miaoshou/miaoshou_client.py` / `miaoshou/miaoshou_signing.py` / `miaoshou/endpoints/__init__.py`：docstring + 注释中的「万师傅」→「妙手」
  - `tdd/tts_erp_fastapi.py`：§miaoshou 区段注释
  - `AGENTS.md`：§10 章节标题（"万师傅 / 妙手开放平台" → "妙手开放平台"）+ §6 文件清单表行
- **`pyrightconfig.json`**：`include` 列表里的 `"wanshifu"` → `"miaoshou"`（**功能性 bug 修复**：之前指向不存在的目录，pyright 完全没扫 miaoshou 包，顺 import 链也没扫 `tdd/tts_erp_fastapi.py`）

### Notes

- `wanshifu` 仅保留在合法上游 URL（`openapi.wanshifu.com` / `user.wanshifu.com` / `test-user.wanshifu.com`）
- AGENTS.md §10 line 355 的自指注释（"不再 `wanshifu`"）保留 —— 它说的是历史重命名本身

## 2026-08-24 (fix) — tts_erp_fastapi.py 3 处 latent bug

修 pyrightconfig.json 后 pi-lens 终于扫到了 `tdd/tts_erp_fastapi.py`，暴露了 3 个先前被遮蔽的问题。

### Fixed

- **`TTS_ERP_PORT = int(os.environ.get(...))` (L118)** — 加 try/except ValueError fallback 到 `9877`，env 配错不再让启动崩溃
- **`_encode_cursor` (L447)** — `int(create_time)` + `json.dumps()` 包 try/except `(TypeError, ValueError)` → 返 None，cursor 编码失败不再 500
- **`_invoke_legacy_sync` (L1419)** — 签名 `-> dict` 改为 `-> dict | JSONResponse`，error 路径返 `JSONResponse(500, ...)` 而非 `{"_error": ...}`

### Behavior change（明确告知）

- **5 个 miaoshou sync/db 端点**的 error 响应从 `200 + {"_error": "..."}` 改为 `500 + {"_error": "..."}`：
  `/sync/miaoshou_shops`、`/sync/miaoshou_price_templates`、`/sync/miaoshou_collect_box_details`、`/sync/miaoshou_move_collect_tasks`、`/db/miaoshou_shops`
- 之前 200+_error 是 bug（应返 4xx/5xx），现在 500 是诚实表达。已通过 restart.sh + 烟雾测验证。

### Tests

- `pytest tests/miaoshou/` → **179 passed**
- `pytest tdd/test_tts_erp_routes.py tdd/test_miaoshou_routes.py tdd/test_auth.py` → **59 passed, 1 skipped**（已知限制，AGENTS.md 已记）
- `restart.sh` + `GET /healthz` → OK
- 烟雾测：`GET /db/miaoshou_shops`、`POST /sync/miaoshou_shops`、`GET /db/orders?cursor=...` → 200

## 2026-08-23 (doc fix) — analytics_sync 幂等键参考向量勘误

### Fixed

- **plugin-integration.md 和 docs/ops/analytics-sync.md 的 idempotencyKey 参考向量从 `ce1ba2e1...` 改为 `73b716cc...`**（原是手抄错误，算法从未产出过 `ce1ba2...`）
- **domain.py**: `canonical_json_for_key` 和 `compute_idempotency_key` 接受 `page: int | str`（`1` 和 `"1"` 同等），更贴近插件端实际行为
- **domain.py**: `import hashlib` / `import json` 移到文件顶部
- **tests/test_idempotency.py**: 新增 6 条锁住正确算法的回归测试（reference vector、page int/str 等价、单字段变化、trim 幂等）

### Added

- `test_reference_canonical_json_is_locked` —— 锁住 canonical JSON 字节串
- `test_reference_hash_is_locked` —— 锁住标准输入下 sha256 = `73b716cc...`，并反向断言不是 `ce1ba2...`（防意外回滚）
- `test_page_int_and_string_produce_same_hash` —— `page=1` ≡ `page="1"`
- `test_page_changes_produce_different_hashes` —— 分页键必须随 page 变
- `test_each_field_change_produces_different_hash` —— 5 个字段任一变化都改 hash（防止静默忽略）
- `test_string_fields_are_trimmed_before_hashing` —— 首尾空格不影响 hash

### Migration

- **不需要迁移**：算法从未变过，只是文档里手抄的参考值错了。没有生产数据使用错 hash。协议版本无需升级。

## 2026-08-23 (refactor) — analytics_sync 鉴权统一到 api_keys

### Changed

- **删除 `analytics_sync_tokens` 表**（2026-08-23 早上刚加的，现在不用了）；Chrome 扩展的 sync token 直接走 tts-erp 的 `api_keys` 表
- **`api_keys` 表加 `scopes TEXT[]` 列**（`NOT NULL DEFAULT '{}'`），保留空的 scope 表示无限制；Chrome 扩展用 `--scopes "seller:<id>"` 拿受限 token
- **`api_keys.py` CLI 加 `--scopes` flag**；`rotate` 默认拷贝老 key 的 scopes
- **`tdd/auth.py::lookup_role` 返回值改为 `(role_level, scopes_tuple)`**，在 `scope["api_key_scopes"]` 暴露给下游；Cache key/value shape 同步调整
- **`tdd/auth.py::required_role`**：analytics_sync 路径要求 `readwrite`（默认 fallback 是 admin，太严）
- **`analytics_sync/auth.py`** 重写：从 `tdd.auth.lookup_role` 读 api_keys；保留 scope_grants / X-Sync-Token 兼容
- **`analytics_sync/app.py`** 的所有 handler 改用 `request.scope["api_key_scopes"]` 做 per-seller 校验
- **路由挂载策略**：保留 analytics_sync 独立 FastAPI 进程（端口 9878），不再尝试 mount 到 tts_erp_fastapi（后者当前未跑通，跨进程共享 auth 中间件成本高，独立进程 + 共享 api_keys 表 已足够达到"统一鉴权"）

### Removed

- `analytics_sync/analytics_sync_tokens.py` CLI（用 `api_keys.py create` 替代，文档里说明 `--scopes` 用法）
- `analytics_sync_tokens` 表的所有引用

### Tests

- 63/63 仍通过：所有 fixture 改为向 `api_keys` 插 readwrite 临时 token

## 2026-08-23 — analytics_sync 后端服务（Chrome 插件替代 CloudBase）

### Added

- **`analytics_sync/` 包**：独立 FastAPI 后端，端口 9878，替代已退役的 CloudBase 分析上传路径。插件（`tk-adv-cost-monitor`）每日拉 cursor 决定补传区间，批量上传分析明细
- **2 个端点**：
  - `GET /v1/analytics/sync/cursor?sellerId=&advertiserId=&storageKey=&campaignId=&pageSize=` — 返回每个 `(storageKey, campaignId)` 的 `latestCompletedDay` / 权威 `nextRequiredDay`（空时返回 bootstrap 日期 = today - 30 天）
  - `POST /v1/analytics/sync/batches` — 幂等批量上传，最多 100 条 / 2 MB；accepted/rejected 部分成功
- **Schema（5 张表，幂等 CREATE IF NOT EXISTS）**：
  - `analytics_records` — raw 响应 JSON + 规范化字段，`UNIQUE(idempotency_key)`
  - `analytics_cursors` — `(seller, advertiser, storageKey, campaignId)` → `latest_completed_day`，原子 UPSERT + `GREATEST()` 防回退
  - `analytics_shop_timezones` — 每店铺 IANA 时区，默认 `Asia/Shanghai`
  - `analytics_sync_tokens` — Bearer token 只存 SHA-256 + 16 字符前缀
  - `analytics_audit_log` — requestId 审计轨迹，无密钥
- **鉴权 / 限流 / Scope 校验**：
  - `auth.py`：Bearer / X-Sync-Token，中间件 + 60s 缓存；scope 语法 `seller:<id>` / `advertiser:<id>` / `*`，空 scopes 默认无限制
  - `rate_limit.py`：每 token prefix 滑窗 60s 限流（默认 100/min），429 带 `Retry-After`
- **CLI `analytics_sync_tokens.py`**：create / list / revoke / rotate（仿 `api_keys.py`）
- **错误契约**：400/401/403/413/429/5xx 全部带 `{code, message, requestId, retryable}`，永不回显 token / cookie / header
- **OpenAPI 3.1 正式规范**：`analytics_sync/docs/openapi.yaml`
- **设计文档**：`analytics_sync/docs/architecture.md`（架构 + 14 个协议歧义解决）/ `plugin-integration.md`（插件对接说明）/ `compatibility.md`（版本演进 + 保留策略）/ `analytics-sync.md`（API 契约 + curl 示例）
- **保留策略**：`analytics_sync/retention.sql`（90 天 records / 30 天 audit log）
- **测试 63 个全过**：canonical key 推导（10）+ auth（7）+ batches（12）+ cursor（6）+ 并发去重（2）+ 跨店隔离（3）+ 错误路径（6：413 / 5xx / audit / 信息泄露防护）+ 限流（5）+ scope 校验（12）

### Notes

- 端口 9878（区别于 tts-erp 的 9877 和 oauth-receiver 的 9876）
- PG 数据库沿用 `tts_erp`，表名前缀 `analytics_*` 隔离
- 启动命令：`uvicorn analytics_sync.app:app --host 0.0.0.0 --port 9878`
- 协议文档（任务输入）位于 conversation 记录；正式 OpenAPI 在 `docs/openapi.yaml`

## 2026-08-18 — 财务明细切换接口数据源，Excel 数据全量删除

### Added

- **`statement_transactions` 表 + `POST /sync/statement_transactions` + `GET /db/statement_transactions`**：账单内逐交易明细，数据源 `GET /finance/202309/statements/{id}/statement_transactions`（2026-08-18 `probe_finance_txns.py` 实测，58 字段/条含 order_id，`sort_field` 只接受 `order_create_time`）。52 个金额字段全建 NUMERIC 显式列 + raw jsonb
- cron 第 7 个同步计划 `stmt_txns`（statement_time_ge 时间窗口，与 statements 同机制）
- TDD：`tdd/test_sync_statement_transactions.py` 9 用例（persist 4 + business 5，fake http/repo）
- 顺带探明的 Finance API 面：`withdrawals?types=WITHDRAW` 可用（未接）；`transactions/unsettled` 全版本 404；`202501` 只开放两个 statement_transactions 端点（SKU 级 fee_tax_breakdown 比 202309 更细，未接）

### 对账验证（删除前的放行条件）

- 全量回填 189 条（25 个账单 / 33 页），逐单抽查 10/10：`customer_payment`/`fee_amount` 与 Excel **分毫不差**
- 佣金/实际运费/商家运费逐项一致；增值税/交易手续费/订单处理手续费 API 对 VN 店铺**不拆分**（含在 fee_amount 里，对应字段为 0）
- Excel 自身费用纵表对不上账（单行 total_fee -194,753 ≠ fee 行合计 -220,053），所谓独有细分质量存疑 → 实际信息损失≈0

### Removed（用户确认）

- **Excel 数据全删**：6 张表（sku/erp_orders/erp_order_items/return_items/financial_lines/fee_lines）+ 5 张表的 75 个 xls_ 列 + `v_order_recon` 视图 + `/db/finance/*` 4 端点 + `merge_tiktok.sh/sql` + `tdd/test_finance_merge.py`
- **`schan_db.tiktok` schema 一并 DROP CASCADE**（同日早些时候还用它做过对账源）
- 唯一不可再生数据：financial_lines 的 estimated_settle/unsettle_reason（接口 unsettled 端点不存在）；源头 Excel 在 Windows 工作站，要恢复需重跑 ETL
- schema.sql 同步移除全部 Excel DDL（重放 0 错误）

### Notes

- pytest：152 passed（149 + 9 新增 − 6 删除）
- final_smoke：8 条 sync 路由，`/db/statement_transactions` 冒烟替换 finance 冒烟

## 2026-08-17（晚二）— 物流追踪 bug 修复 + cron 接入物流同步

### Fixed

- **`persist_logistics_tracking` first/last 事件写反**（tts_erp.py）：TikTok 返回的 tracking 列表是**最新事件在前**，旧实现取 `events[0]`/`events[-1]` 当 first/last，导致 `logistics_tracking` 汇总表 `first_event_at`/`last_event_at`/`last_action_code`/`last_description` 全部写反（last_description 恒为 "Order placed."）。改为按 `update_time_millis` 排序后取首尾；既有 18 行已用 `logistics_tracking_events` 明细回填修正
- TDD：`tdd/test_logistics_tracking.py` 3 个用例（最新在前 / 最旧在前 / 缺时间戳容错）

### Added

- **cron 接入物流同步**（sync_cron.py 第 6 个 plan）：之前 `/sync/logistics_tracking` 端点存在但**从不在 cron 里**，只手动跑过 2 次（8-16 晚），导致 8-15 起的新订单（有运单号）一直没有物流数据
- 目标选择 `logistics_target_ids()`：有运单号、且（未同步过物流 OR final_status 非终态）的订单；终态 = `DELIVERED`/`RETURNED_TO_SELLER`，单轮上限 300

### Notes

- pytest：149 passed（新增 3）

## 2026-08-17（晚）— API key 鉴权系统上线（shadow 阶段）

按 `docs/design/api-key-auth-design.md` 实施（TDD：先 test_auth.py 15 个用例，后 auth.py）。

### Added

- **`tdd/auth.py`**：`AuthMiddleware`，Bearer key 鉴权，三级角色 readonly/readwrite/admin，路径规则默认拒绝（未分类路径=admin 级），60s 进程内缓存，`last_used_at` 1h 节流更新
- **`api_keys` 表**（schema.sql）：只存 SHA-256 哈希 + prefix；**`api_keys.py` CLI**：create/list/revoke/rotate，完整 key 只在创建时打印一次
- **三档模式** `.env TTS_ERP_AUTH_MODE=off|shadow|enforce`；当前部署为 **shadow**（放行 + 记 would-deny 日志）
- 调用方全部带 key：`sync_cron.py`（读 `.env TTS_ERP_SERVICE_KEY`）、`final_smoke.py`、`regression_check.py`、`test_e2e.py`；enforce 模式下 smoke 会断言无 key 请求 401
- 已建 key：`cron-sync`（readwrite，在 .env）、`schan-admin`（admin，人工持有）

### 切换 enforce 的步骤（观察期后执行）

1. 观察 `grep would-deny logs/stderr.log` 应只剩历史记录、无新增合法调用被拒
2. `.env` 改 `TTS_ERP_AUTH_MODE=enforce` → `bash restart.sh`
3. `python3 final_smoke.py`（末尾会断言无 key 401）+ 等一轮 cron 实测
4. 回滚：`.env` 改回 `shadow` 或 `off` → restart（30 秒级）

## 2026-08-17 — Excel 财务数据融合（schan_db.tiktok → tts_erp.public）

### Added

- **schan_db.tiktok 全量融合进 public schema**（`merge_tiktok.sh` + `merge_tiktok.sql`，幂等可重跑）：
  - 冲突表只补 `xls_` 前缀列（不覆盖 API 同步列）：orders(+29 列, 270 行)、order_items(+12 列, 278 源行)、payments(+9 列, 5 行)、statements(+7 列, 25 行)、returns(+14 列, 11 行)
  - 新建 6 张 Excel 独有表：sku(152)、erp_orders(230)、erp_order_items(230)、return_items(11)、financial_lines(267)、fee_lines(1375)，ID 统一转 TEXT 遵循 tts_erp 惯例，不设指向既有表的 FK（保证可重跑）
  - `v_order_recon` 视图：API 实时订单 × Excel 财务行，订单级 实结/预计 对账
- **4 个只读端点**：`GET /db/finance/lines`（order_id/statement_id/source 过滤）、`GET /db/finance/fees`（支持 `aggregate=true` 按费用名聚合）、`GET /db/finance/sku`（q 模糊搜索）、`GET /db/finance/recon`
- `tdd/test_finance_merge.py`：6 tests（TEST_ 哨兵数据，模块自清）
- schema.sql 回写欠账：logistics_tracking / logistics_tracking_events / logistics_sync_targets 3 张 Phase 5 表

### Notes

- tiktok.orders 里 2 行 `stub:` 调整单占位行**未**并入 orders（非真实订单）
- 刷新路径：Windows 工作站重新 ETL 到 schan_db.tiktok 后跑 `bash merge_tiktok.sh`
- 回滚：DROP 6 张新表 + v_order_recon + 各表 xls_列（merge_tiktok.sh 末尾有模板）
- pytest：131 passed（新增 6）

### Removed（同日）

- **删除 `POST /returns` 和 `POST /cancellations` 两个 501 占位端点**（用户确认）：原本恒返 501 的护栏桩，现整个移除，调用得到无路由 404。AGENTS.md §4 的禁令从「不要写转发逻辑」改为「不要接（端点已删除）」
- `final_smoke.py` 的「501 protection」段替换为 `/db/finance` 冒烟
- 注意：`POST /sync/order/<id>` 的 501 桩保留（那是未移植功能，与 CREATE 护栏无关）

## 2026-08-16 — FastAPI migration + TDD coverage

### Changed

- **tts_erp 服务从 stdlib BaseHTTPRequestHandler 迁移到 FastAPI**（uvicorn）
  - 30 端点全部 FastAPI 化，URL 路径完全兼容
  - restart.sh 改启 `uvicorn tts_erp_fastapi:app` 而非 `python3 tts_erp.py`
  - 旧 `tts_erp.py` 保留在仓库，回滚 1 行命令即可
- **业务逻辑从 handler 抽出**到 `tdd/tts_business.py`（纯函数）
- **DI 抽象**：HttpClient / TokenProvider / Repository 5 个 protocol
- **真实实现**：`http_client.py`（TikTokHttpClient / PlainHttpClient）、`token_provider.py`（OAuthReceiverTokenProvider）、`pg_repositories.py`（5 个 Pg*Repository）

### Added

- **TDD 完整覆盖**：111 tests passing
  - 17 tests: tts_signing.py HMAC 契约
  - 11 tests: compute_window 增量窗口
  - 9 tests: sync_log 60 天 retention (PL/pgSQL + trigger)
  - 15 tests: sync_orders 业务函数
  - 12 tests: sync_payments 业务函数
  - 9 tests: sync_statements 业务函数
  - 13 tests: sync_returns + sync_cancellations
  - 5 tests: TikTokHttpClient 真实实现
  - 7 tests: OAuthReceiverTokenProvider 真实实现
  - 13 tests: Pg*Repository 真实实现
- **sync_cron.py**：每 10 分钟同步 5 类数据（5 个 /sync/* 端点，自动发现 shop，增量窗口）
- **60 天 retention trigger + cleanup function** + 每天 0:30 兜底 crontab

### Fixed

- **tts_erp._sync_returns / _sync_cancellations 类型校验 bug**：
  - 原来把 `create_time_ge` 放 query string（被 str(int(...)) 转成 string）
  - TikTok 严格类型校验返回 `actual type:string, expected type:int64`
  - 修：移到 POST body（json int），参考 `_sync_orders` 成熟 pattern
- **/db/returns / /db/cancellations 字段名错误**（columns are `return_status` / `cancel_status`, not `status`）

### Backups

- `tts_erp.py.bak.phase0_prefastapi` — Phase 0 时的 stdlib 版本
- `tts_erp.py.bak.20260816_210500` — returns/cancellations body fix 后版本
- `tts_erp.py` 保留在仓库（不再被 restart.sh 启动）

### Verification

- `python3 -m pytest` → 111 passed in 0.94s
- `python3 final_smoke.py` → 全过（5 sync + 5 db read + 501 保护 + endpoints schema）
- `python3 test_e2e.py` → 全过（7 步骤：shops / token / sync / db / sync_log / endpoints）
- `python3 regression_check.py` → 全过（5 类 sync 都有 entries）
- `bash run_sync_cron.sh` → 22:18 手动跑全过，*/10 cron 也会自动跑

### Architecture

Before:

```
tts_erp.py (1500+ lines BaseHTTPRequestHandler)
├── inline tiktok_request calls
├── inline _require_shop_token
├── inline db_connect in every persist_*
├── inline SQL everywhere
└── no tests
```

After:

```
tts-erp/
├── tts_erp.py                       # legacy stdlib, kept for rollback
├── tts_signing.py                   # HMAC + raw HTTP (unchanged)
├── schema.sql                       # PG schema (unchanged)
├── sync_cron.py                     # cron 同步脚本 (unchanged)
├── restart.sh                       # now starts uvicorn
├── tdd/                             # new: TDD workspace
│   ├── conftest.py                  # pytest fixtures + env loader
│   ├── domain.py                    # SyncResult / Creds / protocols
│   ├── repositories.py              # 5 Repository protocols
│   ├── tts_business.py              # 5 sync business fns (pure)
│   ├── http_client.py               # TikTokHttpClient + PlainHttpClient
│   ├── token_provider.py            # OAuthReceiverTokenProvider
│   ├── pg_repositories.py           # 5 Pg*Repository implementations
│   ├── tts_erp_fastapi.py           # FastAPI app + 30 routes
│   └── test_*.py                    # 9 test files, 111 tests
└── ...
```

### Out-of-TDD-Scope (documented in conftest.py)

- TikTok API real responses
- HMAC acceptance by TikTok server
- PG trigger concurrency
- PG connection pool / network jitter
- oauth-receiver token renewal
- PG schema DDL migration
- TikTok rate-limit backoff
- systemd / container deployment
- BaseHTTPRequestHandler routing (irrelevant now)
- HTTP frame format

### Known limitations

- `POST /sync/order/<order_id>` (single order detail sync) returns 501
- `tts_erp._last_syncs` deque is in-memory; lost on restart
  (sync history still queryable from PG `sync_log` table)
- All persist_* functions open their own DB connection (50 conns for 50-order sync)
  Future: accept connection in repo constructor for connection pooling
