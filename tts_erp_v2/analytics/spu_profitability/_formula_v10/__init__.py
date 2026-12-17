"""Pure v10 SPU profitability formula.

No SQL, HTTP, formatting, or clock access belongs here.  Keeping the formula pure
makes the business rubric independently testable while the enclosing deep module
retains ownership of facts and persistence details.
"""


from __future__ import annotations


from ._calculate import calculate as calculate
from ._facts import (
    FxBasis as FxBasis,
    Iterable as Iterable,
    SpuDailyFacts as SpuDailyFacts,
    SpuFormulaConstants as SpuFormulaConstants,
    calculate_order_metrics as calculate_order_metrics,
    defaultdict as defaultdict,
    formula_input_from_sums as formula_input_from_sums,
    order_rate as order_rate,
    scope_rows as scope_rows,
    spu_enters_scope as spu_enters_scope,
    sum_spu_daily_facts as sum_spu_daily_facts,
)
from ._models import (
    Decimal as Decimal,
    FormulaInput as FormulaInput,
    FormulaOutput as FormulaOutput,
    OrderMetrics as OrderMetrics,
    ProjectionInput as ProjectionInput,
    ProjectionOutput as ProjectionOutput,
    ProjectionStatus as ProjectionStatus,
    SpuDailySums as SpuDailySums,
    annotations as annotations,
    dataclass as dataclass,
)
from ._projection import calculate_projection as calculate_projection
from ._ratios import (
    ScopeOverallRatios as ScopeOverallRatios,
    daily_roi_ratios as daily_roi_ratios,
    scope_overall_ratios as scope_overall_ratios,
    unsettled_net as unsettled_net,
)
