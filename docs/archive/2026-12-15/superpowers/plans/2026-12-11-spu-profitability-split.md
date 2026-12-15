# 拆解 spu_profitability/_implementation.py（3164 行）实施计划

日期：2026-12-11。分支：`refactor/spu-profitability-split`（worktree `E:\tts-erp\.worktrees\master-latest`，基点 master `eb6caa42`）。

## 目标

将 `tts_erp_v2/analytics/spu_profitability/_implementation.py` 按职责拆为 6 个新模块，
最终**删除** `_implementation.py`，`__init__.py`、`_listing.py`、`_daily.py` 与相关测试
改为直接引用属主模块，不留兼容垫片（用户已拍板方案 B）。

## Global Constraints（每个任务都必须遵守）

1. **纯代码移动，零行为变化**。所有 SQL 字符串逐字不变（含拼接表达式、拼接顺序、
   注释）；函数体、签名、dataclass 定义逐字不变。只允许新增/调整 import 与模块
   docstring，以及把模块内对其他名字的引用改为属主模块的 import。
2. `_implementation.py` 在 Task 7 之前保持存在且命名空间稳定：移走的名字在
   `_implementation.py` 里用显式 `from ._xxx import name` 再导出，保证既有
   `impl._*` 访问（含测试）继续工作。
3. 每个任务完成后的验证（本机无 `.env.test`，**不能**跑 pytest；正式测试门禁是 PR CI
   的 `backend` job，任何报告不得声称本地测试通过）：
   - `.venv/bin/python -m ruff check tts_erp_v2 tests`（至少对变更文件零新增告警）
   - `.venv/bin/python scripts/check_undefined_names.py tts_erp_v2` 必须为零
   - import smoke：`.venv/bin/python -c "import tts_erp_v2.analytics.spu_profitability"` 及
     任务指定的等价性断言（例如 `str(impl._SQL_ROI_SALES) == str(_sql._SQL_ROI_SALES)`）
   - `git status` 干净（除计划文件与本任务产物），stage 用显式文件路径
4. commit message：`refactor: spu_profitability ...` 简洁中文描述。
5. Python 模块带 `from __future__ import annotations`；新模块 docstring 说明职责。
6. 禁止破坏性 git 命令；禁止触碰 `plugins/`、`uiautomator2/`。

## 目标模块划分（依赖单向无环）

包内新增模块（均在 `tts_erp_v2/analytics/spu_profitability/`）：

| 模块 | 内容（从 _implementation.py 移入） | 依赖 |
| --- | --- | --- |
| `_sql.py` | 全部 `_SQL_*` 常量（含片段与 text() 组装）、`_AD_DELIVERY_NONE`、`_SQL_SHOP_DAILY_REVENUE/_FULL_LOSS/_PROJECTION`、`_RESOLVED_SHOP_FACTS` | sqlalchemy.text、`_shop_sales_lines.with_resolved_shop_lines`、`plugin.ads.campaign_status.spu_ad_delivery_view` |
| `_context.py` | `K1_DEFAULT_CNY`、`FEE_RATE_BASELINE`、`_RATE_Q8`、`_CASE_COMPLETED_STATUSES`、`_TRACK_ACTION_CODE_*`、`_DELIVERY_TERMINAL_*`、`MAX_ESTIMATE_AGE_DAYS`；`_resolve_fx_basis`、`_vnd_per_cny`、`_resolve_conversion_rates`、`_shop_reporting_timezone`、`_window_dates`、`_ad_window_dates`、`_spu_pk_exists`、`_load_shop_fee_estimates`、`_fee_estimates_from_rows`、`_resolve_shop_fee`、`_resolve_costs_batch`、`_costs_from_prices` | `_sql`、`_types`、`_calendar`、`commerce.shop_access`、`db.constants`、`fx.rates`、`reporting.purchase_cost` |
| `_projection_scope.py` | `_PROJECTION_SCOPE_COUNT_COLUMNS`、`_projection_scope_counts`、`_projection_scope_aggregate` | `_assembly`（assemble_projection、row_int）、`_formula_v10`、`_types` |
| `_shop_daily.py` | `ShopDailyProfitInputs`、`shop_daily_profit_inputs`、`_shop_daily_forecasts` | `_sql`、`_context`、`_daily`、`_query_reader`、`_assembly`、`_formula_v10`、`_projection_scope`、`_types`、`_calendar`、`reporting.purchase_cost` |
| `_daily_facts.py` | `_DailyFacts`、`_DailyAggregates`、`_read_daily_facts`、`_daily_aggregates`、`_daily_profit_rows`、`_read_daily_profit_and_roi`、`_read_daily_net_profit`、`_read_daily_roi`、`read_wide_catalog`、`read_daily_scope_catalog`、`_read_spu_daily_facts`、`_read_shop_daily_scope_counts`、`_read_formula_constants` | `_daily`、`_sql`、`_context`、`_query_reader`、`_selection`、`_types`、`_assembly`、`_formula_v10`、`_calendar` |
| `_window_query.py` | `_query_spu_roi`、`_scope_catalog_flags` | `_sql`、`_context`、`_projection_scope`、`_assembly`、`_formula_v10`、`_price_stats`、`_projection`、`_selection`、`_types`、`commerce.shop_access`、`db.constants`、`plugin.ads.campaign_status`、`reporting.purchase_cost` |

注意点：
- `_daily_facts.py` 中原 impl 的 5 个模块级别名（`_scope_reporting_timezone =
  _daily.scope_reporting_timezone` 等）**不搬进新模块**：新模块直接用 `_daily.xxx`。
  `_implementation.py` 保留这些别名直到 Task 7。
- `_query_spu_roi` 内的嵌套函数（如排序 `_key`）保持嵌套，不进一步提取。
- `_implementation.py` 的 `log = logging.getLogger(__name__)`：新模块各自建自己的 log。

## 现状风险点（已探明）

- `_daily.py` 与 `_implementation.py` 存在循环 import（靠 import 顺序维持）。Task 2 把
  `_daily.py` 对 `impl._*` 的引用全部改为属主模块直接 import，顺带解环。
- `tests/analytics/test_spu_roi_catalog_alignment.py` monkeypatch `impl._query_spu_roi`；
  Task 7 改为 patch `_window_query._query_spu_roi`，且 `__init__.py` 调用处必须保持
  模块属性访问形式 `_window_query._query_spu_roi(...)`（不能 from-import 后直调）。
- `tests/support/spu_projection_scope_counts.py` 是窗口版 scope 计数 SQL 的逐字副本，
  其 docstring 提到 `_implementation.py`，Task 7 更新文本。
- `tests/api/test_spu_roi_query_efficiency.py` 用字符串枚举 `_SQL_ROI_*` 名字，import 源
  改变后字符串可保留。

---

## Task 1: 抽取 _sql.py

**做什么**：新建 `_sql.py`，把 `_implementation.py` 中全部 SQL 文本常量与
`_AD_DELIVERY_NONE`、`_SQL_SHOP_DAILY_*`、`_RESOLVED_SHOP_FACTS` 原样移入（含全部注释）。
`_implementation.py` 删除这些定义，改为 `from tts_erp_v2.analytics.spu_profitability._sql import (...)`
显式再导出全部移走的名字。

**范围**：仅 `_sql.py`（新增）与 `_implementation.py`。不改任何其他文件。

**验证**：
- ruff + check_undefined_names 通过
- `.venv/bin/python -c` 断言：`_implementation` 与 `_sql` 中所有 `_SQL_*` 名字集合相同，
  且每个 `str()` 值逐字相等；`impl._AD_DELIVERY_NONE == _sql._AD_DELIVERY_NONE`

**commit**：`refactor: spu_profitability 抽取 SQL 常量到 _sql.py`

## Task 2: 抽取 _context.py + _daily.py 解环

**做什么**：新建 `_context.py`，移入上表所列全部业务常量与上下文/费率/成本解析函数。
`_implementation.py` 改为 import 再导出。`_daily.py` 删除 `import _implementation as impl`，
所有 `impl._*` 引用改为属主模块直接 import（`_context`、`_selection`、`_assembly.row_int`），
更新其模块 docstring 中「constants stay in _implementation」的描述。

**范围**：`_context.py`（新增）、`_implementation.py`、`_daily.py`。

**验证**：ruff + check_undefined_names + 包 import smoke + `_daily` 单独 import smoke
（`.venv/bin/python -c "import tts_erp_v2.analytics.spu_profitability._daily"` 在干净进程中先
于包内其他模块导入也应成功——解环验证）。

**commit**：`refactor: spu_profitability 抽取上下文解析到 _context.py 并解除 _daily 循环依赖`

## Task 3: 抽取 _projection_scope.py

**做什么**：新建 `_projection_scope.py`，移入 `_PROJECTION_SCOPE_COUNT_COLUMNS`、
`_projection_scope_counts`、`_projection_scope_aggregate`。`_implementation.py` import 再导出。

**范围**：`_projection_scope.py`（新增）、`_implementation.py`。

**验证**：ruff + check_undefined_names + import smoke + 函数对象同一性断言
（`impl._projection_scope_aggregate is _projection_scope._projection_scope_aggregate`）。

**commit**：`refactor: spu_profitability 抽取投影 scope 聚合到 _projection_scope.py`

## Task 4: 抽取 _shop_daily.py

**做什么**：新建 `_shop_daily.py`，移入 `ShopDailyProfitInputs`、`shop_daily_profit_inputs`、
`_shop_daily_forecasts`（含函数内 `from ._formula_v10 import unsettled_net` 的局部 import 原样
保留）。`_implementation.py` import 再导出。

**范围**：`_shop_daily.py`（新增）、`_implementation.py`。

**验证**：ruff + check_undefined_names + import smoke + 对象同一性断言。

**commit**：`refactor: spu_profitability 抽取店铺日利润输入到 _shop_daily.py`

## Task 5: 抽取 _daily_facts.py

**做什么**：新建 `_daily_facts.py`，移入上表所列日事实读取全部内容（dataclass、读取函数、
聚合函数）。5 个 `_daily` 别名不搬，新模块直接用 `_daily.xxx`；`_implementation.py` 保留
别名并 import 再导出移走的函数与 dataclass。

**范围**：`_daily_facts.py`（新增）、`_implementation.py`。

**验证**：ruff + check_undefined_names + import smoke + 对象同一性断言。

**commit**：`refactor: spu_profitability 抽取日事实读取到 _daily_facts.py`

## Task 6: 抽取 _window_query.py

**做什么**：新建 `_window_query.py`，移入 `_query_spu_roi` 与 `_scope_catalog_flags`。
`_implementation.py` 此时只剩 docstring、import 再导出与 `_daily` 别名；import 再导出
这两个名字。

**范围**：`_window_query.py`（新增）、`_implementation.py`。

**验证**：ruff + check_undefined_names + import smoke + 对象同一性断言。

**commit**：`refactor: spu_profitability 抽取窗口主查询到 _window_query.py`

## Task 7: 重接线调用方与测试，删除 _implementation.py

**做什么**：
1. `__init__.py`：`from ... import _implementation` 改为对 `_window_query`、`_daily_facts`、
   `_context`、`_shop_daily` 的模块级 import；所有 `_implementation.xxx` 调用点改为对应模块
   属性访问（尤其 `_query_spu_roi` 必须是 `_window_query._query_spu_roi(...)` 形式）。
   公开 API（`__all__` 与导出签名）不变。
2. `_listing.py`：`impl._*` 引用改为 `_sql`/`_context` 等属主模块 import。
3. 测试：全部 `impl.X` / `profitability_impl.X` 引用改为从属主模块 import 或模块属性访问；
   monkeypatch `impl._query_spu_roi` 改为 patch `_window_query._query_spu_roi`；
   经 impl 间接访问兄弟模块的（`selected_spu_query`、`ReadQuery`、`calculate` 等）改为从
   真正属主模块 import。
4. 删除 `_implementation.py`；更新 `tests/support/spu_projection_scope_counts.py` docstring。
5. 全仓 grep 确认无 `_implementation` 残留引用（除本计划/历史文档）。

**验证**：ruff 全量 + check_undefined_names 零错误 + 包 import smoke +
`git grep -n "_implementation" tts_erp_v2 tests` 无结果。

**commit**：`refactor: spu_profitability 调用方与测试直连新模块，删除 _implementation.py`

## Task 8: 推送、PR 与 CI 门禁

推送分支、开 PR 到 master，等待 lint/frontend/backend 全绿。CI 结果才是正式测试结论。
合并不在本次任务内（合并即自动部署生产）。
