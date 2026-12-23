"""Screen fixed demand candidates on an as-of validation window only.

This is research, not a promotion gate. It never evaluates the later holdout.
Only aggregate scores and backup identity are emitted.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.auto_order_planning import commercial_day
from backend.forecasting.demand_models import (
    baseline, croston_sba, exponential_smoothing, ridge_regression,
)
from scripts.ml_forecast_asof_lab import asof_collections, frozen_cohort
from scripts.ml_forecast_lab import reconciled_sales, score
from scripts.verify_backup_export import inspect_export


def fixed_candidates():
    """Fixed definitions; adding a candidate starts a new research round."""
    base = lambda h, channel: baseline(h, 7, 30, 1.0)
    mean3 = lambda h, channel: sum(h[-3:]) / 3
    return {
        "baseline_7": base,
        "mean_3": mean3,
        "mean_5": lambda h, channel: sum(h[-5:]) / 5,
        "exp_03": lambda h, channel: exponential_smoothing(h, .3),
        "ridge": lambda h, channel: ridge_regression(h),
        "croston_sba": lambda h, channel: croston_sba(h),
        "weekday_4": lambda h, channel: sum(h[-7 * j] for j in (1, 2, 3, 4)) / 4,
        "median_7": lambda h, channel: sorted(h[-7:])[3],
        "lower_of_baseline_mean3": lambda h, channel: min(base(h, channel), mean3(h, channel)),
        "low_velocity_mean3": lambda h, channel: mean3(h, channel) if sum(h[-7:]) < 10 else base(h, channel),
        "vending_mean3": lambda h, channel: mean3(h, channel) if channel == "VENDING" else base(h, channel),
    }


def screen(collections: dict, *, target_end: date, validation_days: int = 14,
           reserved_holdout_days: int = 14) -> dict:
    if validation_days < 7 or reserved_holdout_days < 7 or validation_days + reserved_holdout_days > 40:
        raise ValueError("Invalid validation and reserved holdout windows")
    validation_start = target_end - timedelta(days=validation_days + reserved_holdout_days - 1)
    validation_end = validation_start + timedelta(days=validation_days - 1)
    cohort, cohort_metadata = frozen_cohort(collections, validation_start, target_end)
    if not cohort:
        raise ValueError("No eligible product-channel series before validation")
    # Targets end at validation_end. Holdout targets and predictions are never read.
    eventual, eventual_evidence, eventual_reconciliation = reconciled_sales(
        collections, validation_end,
    )
    if eventual_reconciliation["unresolved_rows"] or any(
        (eventual_evidence.get(code) or {}).get("issues") for code, _ in cohort
    ):
        raise ValueError("Validation target reconciliation is incomplete")
    models = fixed_candidates()
    pairs = {name: [] for name in models}
    pairs_by_channel = {channel: {name: [] for name in models}
                        for channel in ("NEGOZIO", "VENDING")}
    target_start = validation_end - timedelta(days=89)
    for offset in range(validation_days):
        origin = validation_start + timedelta(days=offset)
        available, evidence, reconciliation = reconciled_sales(
            asof_collections(collections, origin), origin - timedelta(days=1),
        )
        if reconciliation["unresolved_rows"] or any(
            (evidence.get(code) or {}).get("issues") for code, _ in cohort
        ):
            raise ValueError("As-of input reconciliation is incomplete")
        target_index = (origin - target_start).days
        for code, channel in cohort:
            history = (available.get(code) or {}).get(channel, [0] * 90)
            actual = (eventual.get(code) or {}).get(channel, [0] * 90)[target_index]
            for name, predict in models.items():
                pair = (predict(history, channel), actual)
                pairs[name].append(pair)
                pairs_by_channel[channel][name].append(pair)
    scores = {name: score(values) for name, values in pairs.items()}
    reference = scores["baseline_7"]
    for name, item in scores.items():
        item["mae_improvement_fraction"] = (
            round(1 - item["mae"] / reference["mae"], 6)
            if reference["mae"] and item["mae"] is not None else None
        )
        item["underforecast_constraints_met"] = bool(
            item["underestimate_rate"] <= reference["underestimate_rate"]
            and item["underestimate_units"] <= reference["underestimate_units"]
        )
        item["validation_threshold_met"] = bool(
            name != "baseline_7" and len(cohort) >= 5 and item["n"] >= 100
            and item["mae_improvement_fraction"] is not None
            and item["mae_improvement_fraction"] >= .10
            and item["underforecast_constraints_met"]
        )
    safe = [name for name, item in scores.items()
            if name != "baseline_7" and item["underforecast_constraints_met"]]
    best_safe = min(safe, key=lambda name: (scores[name]["mae"], name)) if safe else None
    return {
        "evaluation_kind": "validation_only_asof_screen",
        "validation_start": validation_start.isoformat(),
        "validation_end": validation_end.isoformat(),
        "reserved_holdout_start": (validation_end + timedelta(days=1)).isoformat(),
        "reserved_holdout_end": target_end.isoformat(),
        "holdout_evaluated": False,
        "cohort_series": len(cohort),
        "cohort_exclusions": cohort_metadata["excluded"],
        "legacy_reconciliation": {key: eventual_reconciliation[key] for key in (
            "legacy_rows", "matched_rows", "canonical_events", "duplicate_copies", "unresolved_rows",
        )},
        "scores": scores,
        "scores_by_channel": {channel: {name: score(values) for name, values in models.items()}
                              for channel, models in pairs_by_channel.items()},
        "best_safe_on_validation": best_safe,
        "any_validation_threshold_met": any(item["validation_threshold_met"] for item in scores.values()),
        "operational_ready": False,
    }


def run(path: Path, *, settlement_days: int = 10,
        validation_days: int = 14, reserved_holdout_days: int = 14) -> dict:
    if settlement_days < 0:
        raise ValueError("Settlement buffer must be nonnegative")
    integrity = inspect_export(path)
    backup = json.loads(path.read_text(encoding="utf-8"))
    snapshot_day = commercial_day(backup.get("created_at"))
    if snapshot_day is None:
        raise ValueError("Backup creation date is missing")
    target_end = snapshot_day - timedelta(days=1 + settlement_days)
    result = screen(backup["collections"], target_end=target_end,
                    validation_days=validation_days,
                    reserved_holdout_days=reserved_holdout_days)
    result.update({
        "backup_day": snapshot_day.isoformat(),
        "settlement_buffer_days": settlement_days,
        "backup_sha256": integrity["file_sha256"],
        "limitations": [
            "Screening uses a previously explored validation window.",
            "A 10-day settlement buffer does not prove complete late imports.",
            "Legacy sales without recorded_at remain timing-ambiguous.",
            "Observed sales may hide stockouts.",
            "This result cannot enable the WebApp ML feature.",
        ],
    })
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--settlement-days", type=int, default=10)
    parser.add_argument("--validation", type=int, default=14)
    parser.add_argument("--reserved-holdout", type=int, default=14)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = run(args.backup, settlement_days=args.settlement_days,
                     validation_days=args.validation, reserved_holdout_days=args.reserved_holdout)
        encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            print(encoded, end="")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Candidate screen failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
