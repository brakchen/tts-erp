"""Exercise real job persistence in an isolated schema with synthetic observations."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.profit_parallel import experiment as exp
from tts_erp_v2.db.models.profit_forecast import ProfitParallelReport
from tts_erp_v2.jobs import profit_parallel as job

pytestmark = [pytest.mark.domain_finance, pytest.mark.layer_integration]

FIRST_AT = datetime(2026, 12, 28, 1, 15, tzinfo=UTC)


def paired(d=exp.FIRST):
    close = datetime.combine(d + timedelta(days=1), datetime.min.time(), tzinfo=exp.VN)
    return SimpleNamespace(
        k=1234567,
        shop="4",
        d=d,
        cutoff=close,
        shadow_pub=close + timedelta(minutes=6),
        published=close + timedelta(minutes=5),
        n=1,
        route="ordinary",
        backfill=False,
        born=d - timedelta(days=5),
        first_confirmed=None,
        actual=None,
        label=None,
        fx0=3500.0,
        stage="SIGNED",
        age=0,
        bucket="unbilled",
        fixed_cost=32.0,
        gmv=100.0,
        signals=[],
        prob=0.1,
        pred=40.0,
        v16=30.0,
    )


def dataset(now, rows):
    headers = {str(row.d): {"batches": 1, "orders": 1} for row in rows}
    return rows, headers, now, ({}, [], set(), set(), {}, {})


def test_snapshot_query_runs_with_read_only_isolation(db_engine):
    with Session(db_engine) as session:
        inputs, old = job._snapshot(session)
        assert inputs[2].tzinfo is not None
        assert not session.in_transaction()
        assert isinstance(old, dict)


def test_server_day_and_replay(db_session):
    row = paired()
    data = dataset(FIRST_AT, [row])
    with db_session.begin():
        assert not job.due(db_session, FIRST_AT - timedelta(seconds=1))
        assert job.due(db_session, FIRST_AT)
    with (
        patch.object(job, "datetime", wraps=datetime) as clock,
        patch.object(job, "_snapshot", return_value=(data, {})) as load,
    ):
        clock.now.return_value = FIRST_AT
        result = job.run(db_session)
        assert result["models"] == 29 and result["locked_days"] == 1
        assert result["new_days"] == 1 and result["scored"] == 0
        assert job.run(db_session)["status"] == "skipped"
        assert load.call_count == 1
    with db_session.begin():
        old = job._locks(db_session)
        report = db_session.scalar(
            select(ProfitParallelReport.report).where(
                ProfitParallelReport.plan_id == exp.PLAN
            )
        )
        assert old[str(exp.FIRST)]["all"] == report["full"]["days"][str(exp.FIRST)]
        assert len(report["original"]["labels"]) == 18
        assert not job.due(db_session, FIRST_AT)
        assert job.due(db_session, FIRST_AT + timedelta(days=1))
    assert job._publish(db_session, FIRST_AT, {}, report, old) is None
    row.first_confirmed = FIRST_AT + timedelta(hours=1)
    row.actual = 42.0
    next_day = paired(exp.FIRST + timedelta(days=1))
    new = dataset(FIRST_AT + timedelta(days=1), [row, next_day])
    new[3][2].add(("4", row.k))
    new[3][3].add(("4", row.born))
    scores, seals = exp.calculate(new, old)
    assert seals[str(exp.FIRST)] == old[str(exp.FIRST)]
    assert scores["full"]["panels"]["all"]["scored"] == 1
    assert scores["full"]["panels"]["all"]["models"]["v15"]["bias"] == -2
    row.pred = 41
    with pytest.raises(ValueError):
        exp.calculate(new, old)


def test_invalid_inputs_leave_no_partial_report(db_session):
    row = paired()
    row.backfill = True
    data = dataset(FIRST_AT, [row])
    with (
        patch.object(job, "datetime", wraps=datetime) as clock,
        patch.object(job, "_snapshot", return_value=(data, {})),
    ):
        clock.now.return_value = FIRST_AT
        with pytest.raises(job.ParallelError, match="IncompleteSnapshot"):
            job.run(db_session)
    with db_session.begin():
        assert job.due(db_session, FIRST_AT)
        assert not job._locks(db_session)
    with pytest.raises(exp.IncompleteSnapshot):
        exp.calculate(dataset(FIRST_AT, []), {})


def test_january_reuses_first_cohort_and_keeps_order_month():
    rows = [paired(exp.FIRST + timedelta(days=i)) for i in range(16)]
    for i, r in enumerate(rows):
        r.k += i
    data = dataset(FIRST_AT + timedelta(days=15), rows)
    report, seals = exp.calculate(data, {})
    assert len(seals) == 16
    assert report["full"]["panels"]["all"]["orders"] == 15
    assert report["january"]["panels"]["all"]["orders"] == 6
    for d, g in report["january"]["days"].items():
        assert seals[d]["all"] == g
    assert exp.calculate(data, seals) == (report, seals)
