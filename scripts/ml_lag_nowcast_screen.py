"""Validation-only screen of CSV vending delay correction; never reads holdout.

For each historical forecast, estimate the reporting-delay curve from older
CSV events already imported at that time. Correct only the recent vending
history. This is offline research, not an Auto-Order policy.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.auto_order_planning import ROME, commercial_day, exact_sale_quantity
from backend.forecasting.demand_models import baseline
from scripts.ml_forecast_asof_lab import asof_collections, frozen_cohort
from scripts.ml_forecast_lab import reconciled_sales, score
from scripts.verify_backup_export import inspect_export


def delay_evidence(known_sales: list[dict], origin: date) -> tuple[dict[int, float], dict]:
    """Use keyed CSV rows seen before origin; older ten-day rows form denominator."""
    older: list[tuple[int, int]] = []
    recent = defaultdict(lambda: defaultdict(int))
    seen_keys = set()
    for row in known_sales:
        if str(row.get("sorgente") or "").upper() != "CSV_VENDING":
            continue
        key = str(row.get("csv_event_key") or "")
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        sold = commercial_day(row.get("data"))
        recorded = commercial_day(row.get("created_at"))
        quantity = exact_sale_quantity(row.get("quantita"))
        if sold is None or recorded is None or quantity is None or quantity <= 0:
            continue
        age, lag = (origin - sold).days, (recorded - sold).days
        if age < 1 or lag < 0:
            continue
        if 10 <= age <= 60:
            older.append((lag, quantity))
        elif age <= 7:
            recent[str(row.get("codice") or "").strip()][age] += quantity
    denominator = sum(q for _, q in older)
    fraction = {age: (sum(q for lag, q in older if lag < age) / denominator
                      if denominator else 1.0) for age in range(1, 8)}
    return fraction, recent


def forecasts(history: list[int], csv_by_age: dict[int, int], fraction: dict[int, float]) -> dict:
    base = baseline(history, 7, 30, 1.0)
    prior_mean = sum(history[-30:-7]) / 23
    multiplicative = []
    additive = []
    for age in range(7, 0, -1):
        observed = history[-age]
        csv_observed = csv_by_age.get(age, 0)
        completeness = max(fraction[age], .1)
        corrected = observed + csv_observed * (1 / completeness - 1)
        multiplicative.append(corrected)
        additive.append(corrected + prior_mean * (1 - completeness))
    return {"baseline": base,
            "multiplicative": sum(multiplicative) / 7,
            "additive": sum(additive) / 7}


def wednesday_cutoff_freshness(sales: list[dict], target_end: date, *, weeks: int = 8) -> dict:
    """Count keyed CSV events available strictly before 11:00 Rome on order day."""
    wednesdays = []
    day = target_end
    while len(wednesdays) < weeks:
        if day.weekday() == 2:
            wednesdays.append(day)
        day -= timedelta(days=1)
    seen = set()
    result = {"weeks": weeks, "first_order_day": min(wednesdays).isoformat(),
              "last_order_day": max(wednesdays).isoformat(),
              "keyed_csv_rows_in_prior_seven_days": 0,
              "unavailable_at_midnight": 0,
              "imported_same_day_before_11": 0,
              "unavailable_at_or_after_11": 0,
              "same_day_at_or_after_11": 0,
              "unknown_recorded_at": 0, "keyless_csv_rows_omitted": 0}
    for order_day in wednesdays:
        cutoff = datetime(order_day.year, order_day.month, order_day.day, 11, tzinfo=ROME)
        for row in sales:
            if str(row.get("sorgente") or "").upper() != "CSV_VENDING":
                continue
            sold = commercial_day(row.get("data"))
            if sold is None or not order_day - timedelta(days=7) <= sold < order_day:
                continue
            key = str(row.get("csv_event_key") or "")
            if not key:
                result["keyless_csv_rows_omitted"] += 1
                continue
            if key in seen:
                continue
            seen.add(key)
            result["keyed_csv_rows_in_prior_seven_days"] += 1
            raw = row.get("created_at")
            if not raw:
                result["unknown_recorded_at"] += 1
                continue
            try:
                recorded = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except ValueError:
                result["unknown_recorded_at"] += 1
                continue
            recorded = (recorded.replace(tzinfo=ROME) if recorded.tzinfo is None
                        else recorded.astimezone(ROME))
            if recorded.date() >= order_day:
                result["unavailable_at_midnight"] += 1
            if recorded.date() == order_day and recorded < cutoff:
                result["imported_same_day_before_11"] += 1
            if recorded >= cutoff:
                result["unavailable_at_or_after_11"] += 1
                if recorded.date() == order_day:
                    result["same_day_at_or_after_11"] += 1
    return result


def screen(collections: dict, *, target_end: date, validation_days: int = 14,
           reserved_holdout_days: int = 14) -> dict:
    if validation_days < 7 or reserved_holdout_days < 7 or validation_days + reserved_holdout_days > 40:
        raise ValueError("Invalid validation and reserved holdout windows")
    validation_start = target_end - timedelta(days=validation_days + reserved_holdout_days - 1)
    validation_end = validation_start + timedelta(days=validation_days - 1)
    cohort, _ = frozen_cohort(collections, validation_start, target_end)
    eventual, eventual_evidence, eventual_reconciliation = reconciled_sales(collections, validation_end)
    if eventual_reconciliation["unresolved_rows"] or any(
        (eventual_evidence.get(code) or {}).get("issues") for code, _ in cohort
    ):
        raise ValueError("Validation target reconciliation is incomplete")
    names = ("baseline", "multiplicative", "additive")
    pairs = {name: [] for name in names}
    by_channel = {channel: {name: [] for name in names}
                  for channel in ("NEGOZIO", "VENDING")}
    completeness_age_one = []
    target_start = validation_end - timedelta(days=89)
    for offset in range(validation_days):
        origin = validation_start + timedelta(days=offset)
        known_collections = asof_collections(collections, origin)
        available, evidence, reconciliation = reconciled_sales(known_collections, origin - timedelta(days=1))
        if reconciliation["unresolved_rows"] or any(
            (evidence.get(code) or {}).get("issues") for code, _ in cohort
        ):
            raise ValueError("As-of input reconciliation is incomplete")
        fraction, recent = delay_evidence(known_collections["vendite"], origin)
        completeness_age_one.append(fraction[1])
        target_index = (origin - target_start).days
        for code, channel in cohort:
            actual = (eventual.get(code) or {}).get(channel, [0] * 90)[target_index]
            history = (available.get(code) or {}).get(channel, [0] * 90)
            estimates = forecasts(history, recent[code], fraction) if channel == "VENDING" else {
                name: baseline(history, 7, 30, 1.0) for name in names
            }
            for name in names:
                pair = (estimates[name], actual)
                pairs[name].append(pair)
                by_channel[channel][name].append(pair)
    scores = {name: score(values) for name, values in pairs.items()}
    base = scores["baseline"]
    for name in ("multiplicative", "additive"):
        item = scores[name]
        item["mae_improvement_fraction"] = round(1 - item["mae"] / base["mae"], 6) if base["mae"] else None
        item["validation_threshold_met"] = bool(
            len(cohort) >= 5 and item["n"] >= 100
            and item["mae_improvement_fraction"] is not None
            and item["mae_improvement_fraction"] >= .10
            and item["underestimate_rate"] <= base["underestimate_rate"]
            and item["underestimate_units"] <= base["underestimate_units"]
        )
    return {
        "evaluation_kind": "validation_only_asof_lag_nowcast",
        "validation_start": validation_start.isoformat(),
        "validation_end": validation_end.isoformat(),
        "reserved_holdout_start": (validation_end + timedelta(days=1)).isoformat(),
        "reserved_holdout_end": target_end.isoformat(),
        "holdout_evaluated": False,
        "cohort_series": len(cohort),
        "estimated_age_one_csv_completeness_mean": round(sum(completeness_age_one) / len(completeness_age_one), 4),
        "scores": scores,
        "scores_by_channel": {channel: {name: score(values) for name, values in group.items()}
                              for channel, group in by_channel.items()},
        "any_validation_threshold_met": any(scores[name]["validation_threshold_met"]
                                             for name in ("multiplicative", "additive")),
        "operational_ready": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--settlement-days", type=int, default=10)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.settlement_days < 0:
            raise ValueError("Settlement buffer must be nonnegative")
        integrity = inspect_export(args.backup)
        backup = json.loads(args.backup.read_text(encoding="utf-8"))
        snapshot_day = commercial_day(backup.get("created_at"))
        if snapshot_day is None:
            raise ValueError("Backup creation date is missing")
        result = screen(backup["collections"], target_end=snapshot_day - timedelta(days=1 + args.settlement_days))
        result.update({
            "backup_day": snapshot_day.isoformat(),
            "settlement_buffer_days": args.settlement_days,
            "backup_sha256": integrity["file_sha256"],
            "wednesday_11_freshness": wednesday_cutoff_freshness(
                backup["collections"].get("vendite") or [],
                snapshot_day - timedelta(days=1 + args.settlement_days),
            ),
            "limitations": [
                "Older keyed CSV events are assumed settled after ten days; this is not proved by the backup.",
                "Keyless historical events are excluded from delay-curve estimation.",
                "A late CSV export absent from this backup cannot be measured.",
                "Wednesday freshness uses created_at < 11:00 Europe/Rome; exactly 11:00 is late.",
                "This validation window has already been used for research; no production promotion is possible.",
            ],
        })
        encoded = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            print(encoded, end="")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Offline lag nowcast failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
