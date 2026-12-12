"""Offline release check, scoring frozen inputs without opening an ERP session."""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from tts_erp_v2.analytics.forecast_audit.records import Forecast
from tts_erp_v2.analytics.forecast_audit.serving import Bundle, load_bundle, score


def verify(bundle: Bundle, reference: Forecast) -> dict[str, object]:
    if (
        not reference.orders
        or bundle.version != reference.model_version
        or bundle.strategy != reference.strategy
        or bundle.stress_rate != reference.manifest.stress_rate
    ):
        raise ValueError("incompatible model or reference")
    total = exposure = Decimal(0)
    largest = Decimal(0)
    for row in reference.orders:
        # Supply the precomputed features only. No amount, probability or route
        # from the reference candidates participates in scoring.
        result = score(
            bundle,
            day=reference.as_of_date,
            shop_pk=row.shop_pk,
            order_pk=row.order_pk,
            features=row.features,
            stage=row.stage,
            signed_age=row.signed_age,
            gmv_cny=row.gmv_cny,
            cost_cny=row.cost_cny,
            fx=row.fx_vnd_per_cny,
            statement_vnd=row.features.parameters.get("statement_net_vnd"),
        )
        if result.selected_model != row.selected_model or result.bucket != row.bucket:
            raise ValueError("routing mismatch")
        for name in ("v14", "cat", "age_half", row.selected_model):
            current = result.candidates[name]
            previous = row.candidates[name]
            delta = abs(current.expected_cny - previous.expected_cny)
            largest = max(largest, delta)
            if delta > Decimal("1e-7"):
                raise ValueError("candidate profit mismatch")
            a, b = current.loss_probability, previous.loss_probability
            if (a is None) != (b is None) or abs((a or 0) - (b or 0)) > Decimal("1e-9"):
                raise ValueError("loss probability mismatch")
        total += result.candidates[result.selected_model].expected_cny
        if row.bucket == "unbilled":
            exposure += row.gmv_cny
    return {
        "orders": len(reference.orders),
        "shops": len({r.shop_pk for r in reference.orders}),
        "expected_cny": total,
        "stress_cny": total - exposure * bundle.stress_rate,
        "max_absolute_difference_cny": largest,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        model = load_bundle(args.bundle, args.sha256)
        frozen = Forecast.model_validate_json(args.reference.read_bytes())
        report = verify(model, frozen)
    except ValidationError as exc:
        parser.error(f"invalid model or reference ({exc.error_count()} issues)")
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, default=str))


if __name__ == "__main__":
    main()
