"""Offline, read-only experiment for Auto-Order demand forecasts.

Select one fixed candidate on a validation window, then evaluate it once on
later held-out days. No database or WebApp access is used. Output is aggregate
only; the backup and individual sales never enter the report.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.auto_order_planning import commercial_day
from backend.adm_router import adm_numeric_code
from backend.csv_vending import create_csv_vending_parser
from backend.dashboard_router import vending_payment_bucket
from backend.forecasting.demand_models import (
    NativeSalesAccumulator, baseline, croston_sba, moving_average, ridge_regression,
)
from backend.forecasting.legacy_vending import LegacyVendingReconciler
from backend.money import money_sum, nonnegative_money
from scripts.verify_backup_export import inspect_export


def candidates(short: int, long: int, weight: float):
    """Fixed list, declared before reading any outcomes."""
    reference = lambda h: baseline(h, short, long, weight)
    return {
        "baseline": reference,
        "ridge": ridge_regression,
        "moving_14": lambda h: moving_average(h, 14),
        "moving_30": lambda h: moving_average(h, 30),
        "croston_sba": croston_sba,
        "blend_ridge_25": lambda h: .75 * reference(h) + .25 * ridge_regression(h),
        "blend_ridge_50": lambda h: .5 * reference(h) + .5 * ridge_regression(h),
        "blend_ridge_75": lambda h: .25 * reference(h) + .75 * ridge_regression(h),
    }


def score(pairs: list[tuple[float, int]]) -> dict:
    n = len(pairs)
    if not n:
        return {"n": 0, "mae": None, "underestimate_rate": None,
                "underestimate_units": None, "bias": None}
    errors = [prediction - actual for prediction, actual in pairs]
    return {
        "n": n,
        "mae": round(sum(abs(e) for e in errors) / n, 6),
        "underestimate_rate": round(sum(e < 0 for e in errors) / n, 6),
        "underestimate_units": round(sum(-e for e in errors if e < 0), 4),
        "bias": round(sum(errors) / n, 6),
    }


def _product_code_text(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value or "").strip().upper()


def reconciled_sales(collections: dict, end: date, *, days: int = 90):
    """Use the production read-only legacy CSV evidence rules on a backup."""
    sales = collections.get("vendite") or []
    parser = create_csv_vending_parser(
        normalize_nonnegative_money=nonnegative_money, sum_money=money_sum,
        payment_bucket=vending_payment_bucket, product_code_text=_product_code_text,
        adm_numeric_code=adm_numeric_code,
    )
    collector = NativeSalesAccumulator(end, days)
    legacy = [row for row in sales if str(row.get("sorgente") or "").upper() == "CSV_VENDING"
              and not row.get("csv_event_key")]
    reconciler = LegacyVendingReconciler(
        collector, parser["csv_vending_compatibility_key"], legacy,
    )
    for row in sales:
        reconciler.add(row)
    reconciliation = reconciler.finish(collections.get("vending_accounting_events") or [],
                                        collections.get("vending") or [])
    series, evidence = collector.finish()
    summary = {key: reconciliation[key] for key in (
        "legacy_rows", "matched_rows", "canonical_events", "duplicate_copies",
        "unresolved_rows", "evidence_digest",
    )}
    return series, evidence, summary


def eligible_series(collections: dict, end: date, *, days: int = 90,
                    evaluation_days: int = 28):
    sales = collections.get("vendite") or []
    series, evidence, reconciliation = reconciled_sales(collections, end, days=days)
    first_observed = min((day for row in sales
                          if (day := commercial_day(row.get("data"))) and day <= end),
                         default=None)
    first_by_code = {}
    for row in sales:
        code = str(row.get("codice") or "").strip()
        day = commercial_day(row.get("data"))
        if code and day and day <= end:
            first_by_code[code] = min(first_by_code.get(code, day), day)
    products = {str(p.get("codice") or ""): p for p in collections.get("prodotti") or []}
    selected = []
    exclusions = {"quality_issue_series": 0, "short_history_series": 0,
                  "low_demand_series": 0}
    for code, channels in series.items():
        if evidence[code]["issues"]:
            exclusions["quality_issue_series"] += 2
            continue
        created = commercial_day((products.get(code) or {}).get("created_at"))
        earliest_sale = first_by_code.get(code)
        # A product record can be recreated after real sales. Never erase
        # observed sales merely because created_at is later than the sale.
        observed_start = min((day for day in (created, earliest_sale)
                              if day and day <= end), default=None)
        for channel in ("NEGOZIO", "VENDING"):
            values = channels[channel]
            if first_observed:
                values = values[-min(days, (end - first_observed).days + 1):]
            if observed_start:
                values = values[-min(days, (end - observed_start).days + 1):]
            # Eligibility must use only facts available before validation.
            training = values[:-evaluation_days]
            if len(values) < 60 or len(training) < 30:
                exclusions["short_history_series"] += 1
            elif sum(training[-30:]) < 10:
                exclusions["low_demand_series"] += 1
            else:
                selected.append(values)
    return selected, exclusions, reconciliation


def evaluate(series: list[list[int]], models: dict, *, holdout: int = 14,
             validation: int = 14) -> dict:
    if holdout < 7 or validation < 7 or holdout + validation > 40:
        raise ValueError("Use 7-40 total evaluation days, with at least 7 per window")
    validation_pairs = {name: [] for name in models}
    for history in series:
        for origin in range(len(history) - holdout - validation, len(history) - holdout):
            previous = history[:origin]
            for name, model in models.items():
                validation_pairs[name].append((model(previous), history[origin]))
    validation_results = {name: score(values) for name, values in validation_pairs.items()}
    reference = validation_results["baseline"]
    valid = [name for name, item in validation_results.items()
             if name != "baseline" and item["mae"] is not None
             and item["underestimate_rate"] <= reference["underestimate_rate"]]
    selected = min(valid, key=lambda name: (validation_results[name]["mae"], name)) if valid else None
    holdout_pairs = {name: [] for name in ("baseline", selected) if name}
    for history in series:
        for origin in range(len(history) - holdout, len(history)):
            previous = history[:origin]
            for name in holdout_pairs:
                holdout_pairs[name].append((models[name](previous), history[origin]))
    holdout_results = {name: score(values) for name, values in holdout_pairs.items()}
    holdout_ref = holdout_results["baseline"]
    holdout_candidate = holdout_results.get(selected) if selected else None
    improvement = (1 - holdout_candidate["mae"] / holdout_ref["mae"]
                   if holdout_candidate and holdout_ref["mae"] else None)
    passed = bool(selected and len(series) >= 5 and holdout_ref["n"] >= 100
                  and improvement is not None and improvement >= .10
                  and holdout_candidate["underestimate_rate"] <= holdout_ref["underestimate_rate"])
    return {
        "series": len(series), "selected_on_validation": selected,
        "validation": validation_results, "holdout": holdout_results,
        "holdout_improvement_fraction": round(improvement, 6) if improvement is not None else None,
        "passes_research_threshold": passed,
    }


def run(path: Path, *, short: int, long: int, weight: float, holdout: int,
        validation: int) -> dict:
    integrity = inspect_export(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    snapshot_day = commercial_day(payload.get("created_at"))
    if snapshot_day is None:
        raise ValueError("Backup creation date is missing")
    # A backup taken during business hours contains only a partial final day.
    end = snapshot_day - timedelta(days=1)
    series, exclusions, reconciliation = eligible_series(
        payload["collections"], end, evaluation_days=holdout + validation,
    )
    outcome = evaluate(series, candidates(short, long, weight), holdout=holdout,
                       validation=validation)
    outcome.update({
        "evaluation_kind": "retrospective_sale_date_exploration",
        "operational_ready": False,
        "backup_day": snapshot_day.isoformat(), "last_complete_day": end.isoformat(),
        "backup_sha256": integrity["file_sha256"],
        "parameters": {"short_days": short, "long_days": long, "short_weight": weight},
        "windows": {"validation_start": (end - timedelta(days=holdout + validation - 1)).isoformat(),
                    "validation_end": (end - timedelta(days=holdout)).isoformat(),
                    "holdout_start": (end - timedelta(days=holdout - 1)).isoformat(),
                    "holdout_end": end.isoformat()},
        "exclusions": exclusions,
        "legacy_vending_reconciliation": reconciliation,
        "limitations": ["Historical forecasts use final sale-date history, including late imports that were not yet known at the forecast origin.",
                        "Observed sales can hide stockouts; inventory history is not validated here.",
                        "This research result does not enable ML in the WebApp.",
                        "Re-run on a newer independent backup before considering deployment."],
    })
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path, help="Downloaded Gestionale JSON backup; read only")
    parser.add_argument("--short", type=int, default=7)
    parser.add_argument("--long", type=int, default=30)
    parser.add_argument("--weight", type=float, default=1.0)
    parser.add_argument("--validation", type=int, default=14)
    parser.add_argument("--holdout", type=int, default=14)
    parser.add_argument("--output", type=Path, help="Write aggregate JSON report here")
    args = parser.parse_args()
    if not 1 <= args.short <= args.long <= 90 or not 0 <= args.weight <= 1:
        parser.error("Expected 1 <= short <= long <= 90 and 0 <= weight <= 1")
    try:
        result = run(args.backup, short=args.short, long=args.long, weight=args.weight,
                     holdout=args.holdout, validation=args.validation)
        encoded = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            print(encoded, end="")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Offline evaluation failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
