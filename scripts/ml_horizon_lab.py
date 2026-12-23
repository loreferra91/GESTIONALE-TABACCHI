"""Offline as-of forecast comparison for demand protection horizons.

Targets in validation and holdout do not share calendar days. No operational
order quantity or stockout is inferred from this demand-only experiment.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.auto_order_planning import commercial_day
from backend.forecasting.demand_models import baseline
from scripts.ml_forecast_asof_lab import asof_collections, frozen_cohort
from scripts.ml_forecast_lab import reconciled_sales, score
from scripts.verify_backup_export import inspect_export


ROME = ZoneInfo("Europe/Rome")
WEEKLY_LEAD_DAYS = {9: 2, 16: 9}
WEEKLY_REVIEW_DAYS = 7


def weekly_cycle(origin: date, horizon: int) -> dict:
    """Dates for a timely Wednesday order, separate from demand protection."""
    if origin.weekday() != 2 or horizon not in WEEKLY_LEAD_DAYS:
        raise ValueError("Expected a Wednesday origin and a declared weekly scenario")
    lead = WEEKLY_LEAD_DAYS[horizon]
    return {
        "order_date": origin.isoformat(),
        "assumed_delivery_date": (origin + timedelta(days=lead)).isoformat(),
        "order_to_delivery_days": lead,
        "review_period_days": WEEKLY_REVIEW_DAYS,
        "protection_horizon_days": lead + WEEKLY_REVIEW_DAYS,
        "next_review_date": (origin + timedelta(days=WEEKLY_REVIEW_DAYS)).isoformat(),
        "next_assumed_delivery_date": (origin + timedelta(days=lead + WEEKLY_REVIEW_DAYS)).isoformat(),
        "arrival_assumption": ("ordinary_same_week_friday" if horizon == 9
                               else "persistent_one_week_delay_stress_counterfactual"),
        "lead_assumed_for_subsequent_orders": lead,
        "delay_notice_on_friday_modeled": False,
    }


def asof_before_cutoff(collections: dict, origin: date, hour: int = 11) -> dict:
    """Keep imports recorded before the Wednesday order deadline in Rome."""
    cutoff = datetime.combine(origin, time(hour=hour), tzinfo=ROME)

    def recorded_before(row: dict, field: str) -> bool:
        value = row.get(field)
        if not value:
            return True  # legacy unknown timestamp, disclosed in limitations
        try:
            recorded = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return False
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=ROME)
        return recorded.astimezone(ROME) < cutoff

    return {**collections,
            "vendite": [row for row in collections.get("vendite") or []
                        if recorded_before(row, "created_at")],
            "vending_accounting_events": [
                row for row in collections.get("vending_accounting_events") or []
                if recorded_before(row, "first_seen_at")],
            }


def origin_windows(target_end: date, horizon: int, origins_per_window: int = 7) -> dict:
    if horizon < 1 or origins_per_window < 2:
        raise ValueError("Invalid horizon or origin count")
    # The operational planner starts full-day demand TOMORROW.
    holdout_last = target_end - timedelta(days=horizon)
    holdout_first = holdout_last - timedelta(days=origins_per_window - 1)
    validation_last = holdout_first - timedelta(days=horizon)
    validation_first = validation_last - timedelta(days=origins_per_window - 1)
    return {
        "validation": [validation_first + timedelta(days=n) for n in range(origins_per_window)],
        "holdout": [holdout_first + timedelta(days=n) for n in range(origins_per_window)],
    }


def wednesday_windows(target_end: date, horizon: int = 9,
                      origins_per_window: int = 2) -> dict:
    """Use Wednesday decisions with nonoverlapping stage target calendars."""
    if horizon not in WEEKLY_LEAD_DAYS or origins_per_window < 1:
        raise ValueError("Invalid weekly decision schedule")
    last_possible = target_end - timedelta(days=horizon)
    holdout_last = last_possible - timedelta(days=(last_possible.weekday() - 2) % 7)
    holdout = [holdout_last - timedelta(days=7 * n)
               for n in reversed(range(origins_per_window))]
    last_validation_possible = holdout[0] - timedelta(days=horizon)
    validation_last = last_validation_possible - timedelta(
        days=(last_validation_possible.weekday() - 2) % 7,
    )
    validation = [validation_last - timedelta(days=7 * n)
                  for n in reversed(range(origins_per_window))]
    return {"validation": validation, "holdout": holdout}


def fixed_models(horizon: int):
    reference = lambda history: horizon * baseline(history, 7, 30, 1.0)
    return {
        "baseline_7_scaled": reference,
        "mean_3_scaled": lambda history: horizon * sum(history[-3:]) / 3,
        "mean_14_scaled": lambda history: horizon * sum(history[-14:]) / 14,
        "recent_horizon_block": lambda history: sum(history[-horizon:]),
        "two_horizon_blocks": lambda history: sum(history[-2 * horizon:]) / 2,
    }


def _stage(collections: dict, cohort: list[tuple[str, str]], truth: dict,
           truth_start: date, origins: list[date], horizon: int, models: dict) -> dict:
    pairs = {name: [] for name in models}
    channels = {channel: {name: [] for name in models} for channel in ("NEGOZIO", "VENDING")}
    for origin in origins:
        available_sources = (asof_before_cutoff(collections, origin)
                             if horizon in WEEKLY_LEAD_DAYS else asof_collections(collections, origin))
        known, evidence, reconciliation = reconciled_sales(
            available_sources, origin - timedelta(days=1),
        )
        if reconciliation["unresolved_rows"] or any(
            (evidence.get(code) or {}).get("issues") for code, _ in cohort
        ):
            raise ValueError("As-of input reconciliation is incomplete")
        index = (origin - truth_start).days + 1
        if not (0 <= index and index + horizon <= 90):
            raise ValueError("Target horizon outside reconciled history")
        for code, channel in cohort:
            history = (known.get(code) or {}).get(channel, [0] * 90)
            actual = sum((truth.get(code) or {}).get(channel, [0] * 90)[index:index + horizon])
            for name, predict in models.items():
                pair = (predict(history), actual)
                pairs[name].append(pair)
                channels[channel][name].append(pair)
    return {
        "all": {name: score(values) for name, values in pairs.items()},
        "channels": {channel: {name: score(values) for name, values in models.items()}
                     for channel, models in channels.items()},
    }


def _safe(candidate: dict, reference: dict) -> bool:
    return (candidate["mae"] is not None and reference["mae"] is not None
            and candidate["underestimate_rate"] <= reference["underestimate_rate"]
            and candidate["underestimate_units"] <= reference["underestimate_units"])


def _channels_safe(stage: dict, selected: str) -> bool:
    return all(_safe(models[selected], models["baseline_7_scaled"])
               for models in stage["channels"].values() if models["baseline_7_scaled"]["n"])


def evaluate(collections: dict, *, target_end: date, horizon: int,
             origins_per_window: int | None = None) -> dict:
    if horizon not in (7, 9, 14, 16):
        raise ValueError("Only the predeclared 7/9/14/16-day scenarios are supported")
    origins_per_window = origins_per_window or (2 if horizon in WEEKLY_LEAD_DAYS else 7)
    windows = (wednesday_windows(target_end, horizon, origins_per_window)
               if horizon in WEEKLY_LEAD_DAYS else origin_windows(target_end, horizon, origins_per_window))
    cohort, cohort_metadata = frozen_cohort(collections, windows["validation"][0], target_end)
    truth, evidence, reconciliation = reconciled_sales(collections, target_end)
    if reconciliation["unresolved_rows"] or any(
        (evidence.get(code) or {}).get("issues") for code, _ in cohort
    ):
        raise ValueError("Target reconciliation is incomplete")
    truth_start = target_end - timedelta(days=89)
    models = fixed_models(horizon)
    validation = _stage(collections, cohort, truth, truth_start, windows["validation"],
                        horizon, models)
    reference = validation["all"]["baseline_7_scaled"]
    safe = [name for name, metrics in validation["all"].items()
            if name != "baseline_7_scaled" and _safe(metrics, reference)
            and _channels_safe(validation, name)
            and metrics["mae"] < reference["mae"] - 1e-6]
    selected = min(safe, key=lambda name: (validation["all"][name]["mae"], name)) if safe else None
    holdout_models = {name: models[name] for name in ("baseline_7_scaled", selected) if name}
    holdout = _stage(collections, cohort, truth, truth_start, windows["holdout"],
                     horizon, holdout_models)
    candidate = holdout["all"].get(selected) if selected else None
    baseline_result = holdout["all"]["baseline_7_scaled"]
    improvement = (1 - candidate["mae"] / baseline_result["mae"]
                   if candidate and baseline_result["mae"] else None)
    validation_improvement = (1 - validation["all"][selected]["mae"] / reference["mae"]
                              if selected and reference["mae"] else None)
    passes = bool(selected and len(cohort) >= 5 and baseline_result["n"] >= 100
                  and origins_per_window >= 4
                  and validation_improvement is not None and validation_improvement >= .10
                  and improvement is not None and improvement >= .10
                  and _safe(candidate, baseline_result)
                  and _channels_safe(holdout, selected))
    return {
        "horizon_days": horizon,
        "origins_per_window": origins_per_window,
        "windows": {
            "validation_origins": [windows["validation"][0].isoformat(), windows["validation"][-1].isoformat()],
            "validation_target_start": (windows["validation"][0] + timedelta(days=1)).isoformat(),
            "validation_target_end": (windows["validation"][-1] + timedelta(days=horizon)).isoformat(),
            "holdout_origins": [windows["holdout"][0].isoformat(), windows["holdout"][-1].isoformat()],
            "holdout_target_start": (windows["holdout"][0] + timedelta(days=1)).isoformat(),
            "holdout_target_end": (windows["holdout"][-1] + timedelta(days=horizon)).isoformat(),
        },
        "cohort_series": len(cohort),
        "cohort_exclusions": cohort_metadata["excluded"],
        "selected_on_validation": selected,
        "validation": validation,
        "holdout": holdout,
        "validation_mae_improvement_fraction": round(validation_improvement, 6) if validation_improvement is not None else None,
        "holdout_mae_improvement_fraction": round(improvement, 6) if improvement is not None else None,
        "passes_horizon_research_threshold": passes,
        "validation_channel_safety_passed": _channels_safe(validation, selected) if selected else None,
        "holdout_channel_safety_passed": _channels_safe(holdout, selected) if selected else None,
        "historical_stockout_risk_evaluable": False,
        "scenario_only": horizon != 9,
        "decision_schedule": "Wednesday before 11:00 Europe/Rome; input cut off at 11:00" if horizon in WEEKLY_LEAD_DAYS else "hypothetical daily origin",
        "weekly_cycle": weekly_cycle(windows["holdout"][-1], horizon) if horizon in WEEKLY_LEAD_DAYS else None,
        "independent_order_dates_sufficient": origins_per_window >= 4,
    }


def run(path: Path, *, settlement_days: int = 10) -> dict:
    if settlement_days < 0:
        raise ValueError("Settlement buffer must be nonnegative")
    integrity = inspect_export(path)
    backup = json.loads(path.read_text(encoding="utf-8"))
    snapshot_day = commercial_day(backup.get("created_at"))
    if snapshot_day is None:
        raise ValueError("Backup creation date is missing")
    target_end = snapshot_day - timedelta(days=1 + settlement_days)
    parameters = {row.get("nome"): row.get("valore")
                  for row in backup["collections"].get("parametri") or []}
    scenarios = {str(horizon): evaluate(backup["collections"], target_end=target_end,
                                       horizon=horizon) for horizon in (7, 9, 14, 16)}
    return {
        "evaluation_kind": "hypothetical_order_horizon_asof",
        "backup_day": snapshot_day.isoformat(),
        "backup_sha256": integrity["file_sha256"],
        "settlement_days": settlement_days,
        "target_end": target_end.isoformat(),
        "supplier_settings": {key: parameters.get(key) for key in (
            "AUTO_ORDER_LEAD_TIME_GG", "AUTO_ORDER_REVIEW_PERIOD_GG", "AUTO_ORDER_WEEKLY_FRIDAY",
            "GIORNI_COPERTURA_TARGET",
        )},
        "scenarios": scenarios,
        "operational_ready": False,
        "limitations": [
            "Ordinary Wednesday-before-11 orders are assumed to arrive Friday of the same week (2-day lead). With a 7-day review period this gives a 9-day demand protection horizon; day 9 is not the shipment arrival date. Supplier lead/review parameters are not configured in this backup.",
            "The 16-day scenario is a retrospective stress counterfactual assuming both the timely Wednesday order and the next weekly order have a 9-day lead. A single delayed batch does not establish a 16-day operational protection horizon: the next order might still arrive on its ordinary Friday. A delay announced only on the ordinary Friday requires replanning from the notice date; this lab does not simulate that replan or an observed receipt.",
            "Seven and fourteen days are hypothetical sensitivity horizons, not confirmed supplier cycles.",
            "Wednesday inputs include only imports recorded before 11:00 Europe/Rome; same-day sales are not used in prior-day demand history.",
            "Overlapping product targets within each seven-origin window are correlated, despite disjoint validation and holdout calendar days.",
            "Underestimated demand is a proxy, not observed stockout risk; verified historical stock and receipts are unavailable for these dates.",
            "The 10-day settlement buffer does not prove that all late CSV imports have arrived.",
            "This horizon metric differs from the one-day ML promotion gate and cannot enable ML.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--settlement-days", type=int, default=10)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = run(args.backup, settlement_days=args.settlement_days)
        encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            print(encoded, end="")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Horizon evaluation failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
