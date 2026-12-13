"""Internal bulk import and point-in-time reconciliation. No public ERP authorization here."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from tts_erp_v2.db.base import get_session_factory

from .comparison import COMPARISON_SCOPES, MAX_DAILY_ROWS, compare_forecasts
from .records import Forecast, Observation
from .repository import save_forecast, save_outcomes
from .review import list_runs, order_history, review_run


def _dispatch(args: argparse.Namespace):
    if args.action in {"validate", "record"}:
        batch = Forecast.model_validate_json(args.file.read_bytes())
        expected = sum(
            o.candidates[o.selected_model].expected_cny for o in batch.orders
        )
        exposure = sum(o.gmv_cny for o in batch.orders if o.bucket == "unbilled")
        result = {
            "run_id": batch.run_id,
            "valuation_basis": batch.valuation_basis,
            "order_count": len(batch.orders),
            "shop_count": len({o.shop_pk for o in batch.orders}),
            "expected_cny": expected,
            "stress_cny": expected - exposure * batch.manifest.stress_rate,
        }
        if args.action == "record":
            with get_session_factory().begin() as session:
                result["inserted"] = save_forecast(session, batch)
        return result
    if args.action == "outcomes":
        observations = TypeAdapter(list[Observation]).validate_json(
            args.file.read_bytes()
        )
        with get_session_factory().begin() as session:
            return {"inserted": save_outcomes(session, observations)}
    with get_session_factory()() as session:
        if args.action == "compare":
            return compare_forecasts(
                session, scope=args.scope, shop_pk=args.shop_pk, daily=args.daily
            )
        if args.action == "runs":
            return list_runs(
                session,
                as_of_date=args.date,
                shop_pk=args.shop_pk,
                order_pk=args.order_pk,
            )
        if args.action == "history":
            return order_history(session, args.order_pk, known_at=args.known_at)
        report = review_run(
            session,
            args.run_id,
            known_at=args.known_at,
            shop_pk=args.shop_pk,
            order_pk=args.order_pk,
        )
        if args.summary:
            del report["orders"]
        return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action, description in (
        ("validate", "Validate forecast JSON without a database"),
        ("record", "Append a frozen forecast JSON object"),
        ("outcomes", "Append an array of settlement observations"),
    ):
        commands.add_parser(action, help=description).add_argument("file", type=Path)
    runs = commands.add_parser("runs", help="Find batch IDs")
    runs.add_argument("--date", type=date.fromisoformat)
    compare = commands.add_parser(
        "compare",
        help="Compare official V15 with shadow V16 on paired shop-days",
        description=(
            "All-time V15 (age_half) vs V16 (fresh_guard) accuracy uses only fully "
            "confirmed, nonempty shop-days. In daily details, matched_* covers "
            "confirmed orders only. "
            "A null summary means no paired shop-days."
        ),
    )
    compare.add_argument(
        "--scope",
        choices=COMPARISON_SCOPES,
        default="signed_all",
        help="Defaults to signed_all. signed_d14 selects unbilled orders at signed age 14.",
    )
    compare.add_argument("--shop-pk", type=int, help="One shop (defaults to all shops)")
    compare.add_argument(
        "--daily",
        type=int,
        nargs="?",
        const=20,
        metavar="N",
        help=f"Include newest N shop-days, including pending (default 20, max {MAX_DAILY_ROWS})",
    )
    review = commands.add_parser(
        "review", help="Compare a batch to outcomes known at a given time"
    )
    review.add_argument("--run-id", required=True, type=UUID)
    review.add_argument("--summary", action="store_true")
    history = commands.add_parser(
        "history", help="Show prediction and settlement history of one order"
    )
    history.add_argument("--order-pk", required=True, type=int)
    for command in (history, review):
        command.add_argument("--known-at", required=True, type=datetime.fromisoformat)
    for command in (runs, review):
        command.add_argument("--shop-pk", type=int)
        command.add_argument("--order-pk", type=int)
    try:
        result = _dispatch(parser.parse_args(argv))
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_context=False)[0]
        parser.error(
            f"{exc.error_count()} validation issue(s), first at {error['loc']}: {error['type']}"
        )
    except SQLAlchemyError as exc:
        # Exceptions can embed complete bound parameters, including internal order data.
        parser.error(f"database operation failed ({type(exc).__name__})")
    except (ValueError, LookupError, OSError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
