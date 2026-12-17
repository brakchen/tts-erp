"""Pure v10 SPU profitability formula.

No SQL, HTTP, formatting, or clock access belongs here.  Keeping the formula pure
makes the business rubric independently testable while the enclosing deep module
retains ownership of facts and persistence details.
"""


from __future__ import annotations

from ._calculate import calculate as calculate
from ._facts import FxBasis as FxBasis
from ._facts import Iterable as Iterable
from ._facts import SpuDailyFacts as SpuDailyFacts
from ._facts import SpuFormulaConstants as SpuFormulaConstants
from ._facts import calculate_order_metrics as calculate_order_metrics
from ._facts import defaultdict as defaultdict
from ._facts import formula_input_from_sums as formula_input_from_sums
from ._facts import order_rate as order_rate
from ._facts import scope_rows as scope_rows
from ._facts import spu_enters_scope as spu_enters_scope
from ._facts import sum_spu_daily_facts as sum_spu_daily_facts
from ._models import Decimal as Decimal
from ._models import FormulaInput as FormulaInput
from ._models import FormulaOutput as FormulaOutput
from ._models import OrderMetrics as OrderMetrics
from ._models import ProjectionInput as ProjectionInput
from ._models import ProjectionOutput as ProjectionOutput
from ._models import ProjectionStatus as ProjectionStatus
from ._models import SpuDailySums as SpuDailySums
from ._models import annotations as annotations
from ._models import dataclass as dataclass
from ._projection import calculate_projection as calculate_projection
from ._ratios import ScopeOverallRatios as ScopeOverallRatios
from ._ratios import daily_roi_ratios as daily_roi_ratios
from ._ratios import scope_overall_ratios as scope_overall_ratios
from ._ratios import unsettled_net as unsettled_net
