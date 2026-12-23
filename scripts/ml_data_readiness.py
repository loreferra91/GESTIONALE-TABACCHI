"""Offline aggregate diagnostics for forecast source freshness and stock evidence.

Reads a verified Gestionale backup without connecting to the WebApp or a DB.
Does not print product, customer, operator, or sale-level records.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.auto_order_planning import commercial_day, exact_sale_quantity
from scripts.verify_backup_export import inspect_export


def _percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int((len(ordered) - 1) * fraction + .999999))]


def _lag_bucket(days: int) -> str:
    if days < 0:
        return "negative"
    if days == 0:
        return "same_day"
    if days == 1:
        return "one_day"
    if days <= 3:
        return "two_to_three_days"
    if days <= 7:
        return "four_to_seven_days"
    return "over_seven_days"


def diagnose(collections: dict, snapshot_day: date, *, history_days: int = 90,
             observation_days: int = 28) -> dict:
    end = snapshot_day - timedelta(days=1)
    start = end - timedelta(days=history_days - 1)
    sales = collections.get("vendite") or []
    by_source = defaultdict(lambda: {"rows": 0, "units": 0, "unknown_recorded_at": 0,
                                     "negative_lag_rows": 0, "lags": [], "buckets": Counter()})
    dated_sales = []
    for row in sales:
        sold = commercial_day(row.get("data"))
        if not sold or not start <= sold <= end:
            continue
        source = str(row.get("sorgente") or "LEGACY_UNKNOWN").upper()
        entry = by_source[source]
        entry["rows"] += 1
        units = exact_sale_quantity(row.get("quantita"))
        if units is not None and units > 0:
            entry["units"] += units
        recorded = commercial_day(row.get("created_at"))
        if recorded is None:
            entry["unknown_recorded_at"] += 1
        else:
            lag = (recorded - sold).days
            entry["buckets"][_lag_bucket(lag)] += 1
            if lag < 0:
                entry["negative_lag_rows"] += 1
            else:
                entry["lags"].append(lag)
        dated_sales.append((sold, recorded, max(0, units or 0), source))
    source_summary = {}
    for name, entry in sorted(by_source.items()):
        lags = entry.pop("lags")
        entry["buckets"] = dict(sorted(entry["buckets"].items()))
        entry["lag_days"] = {key: _percentile(lags, fraction) for key, fraction in (
            ("p50", .50), ("p90", .90), ("p95", .95), ("p99", .99), ("max", 1.0),
        )}
        source_summary[name] = dict(entry)

    # Quantify how much final CSV demand was unknown at the start of each
    # evaluated day. This is diagnostic only; final data may still be missing.
    backlog = []
    csv_backlog = []
    first_origin = end - timedelta(days=observation_days - 1)
    for offset in range(observation_days):
        origin = first_origin + timedelta(days=offset)
        first_sale = origin - timedelta(days=7)
        unknown = sum(units for sold, recorded, units, _ in dated_sales
                      if first_sale <= sold < origin
                      and (recorded is None or recorded >= origin))
        csv_unknown = sum(units for sold, recorded, units, source in dated_sales
                          if source == "CSV_VENDING" and first_sale <= sold < origin
                          and (recorded is None or recorded >= origin))
        backlog.append(unknown)
        csv_backlog.append(csv_unknown)

    movements = collections.get("inventory_movements") or []
    movement_days = [day for row in movements
                     if (day := commercial_day(row.get("recorded_at")))]
    locations = {(str(row.get("location")), str(row.get("location_id")))
                 for row in movements if row.get("location_id")}
    stock = {
        "movement_rows": len(movements),
        "locations_with_ledger": len(locations),
        "first_recorded_day": min(movement_days).isoformat() if movement_days else None,
        "last_recorded_day": max(movement_days).isoformat() if movement_days else None,
        "rows_with_recorded_gap": sum(bool(row.get("has_gap")) for row in movements),
        "rows_with_zero_balance_after": sum(row.get("balance_after") == 0 for row in movements),
        "locations_with_continuity_start": len({(row.get("location"), row.get("location_id"))
                                                for row in movements
                                                if row.get("chain_status") == "STARTS_HERE"}),
    }
    csv_state_rows = collections.get("vending_accounting_state") or []
    csv_state = csv_state_rows[0] if len(csv_state_rows) == 1 else {}
    csv_coverage_day = commercial_day(csv_state.get("last_data_a"))
    csv_updated_day = commercial_day(csv_state.get("updated_at"))
    return {
        "snapshot_day": snapshot_day.isoformat(),
        "sales_window": {"start": start.isoformat(), "end": end.isoformat()},
        "sales_by_source": source_summary,
        "last_seven_days_unknown_at_forecast_start": {
            "origins": observation_days,
            "days_with_unknown_units": sum(amount > 0 for amount in backlog),
            "mean_units": round(sum(backlog) / len(backlog), 2) if backlog else 0,
            "maximum_units": max(backlog, default=0),
        },
        "last_seven_days_csv_unknown_at_forecast_start": {
            "origins": observation_days,
            "days_with_unknown_units": sum(amount > 0 for amount in csv_backlog),
            "mean_units": round(sum(csv_backlog) / len(csv_backlog), 2) if csv_backlog else 0,
            "maximum_units": max(csv_backlog, default=0),
        },
        "stock_ledger": stock,
        "csv_export_state": {
            "state_rows": len(csv_state_rows),
            "export_coverage_verified": False,
            "last_sale_day_in_export": csv_coverage_day.isoformat() if csv_coverage_day else None,
            "last_import_day": csv_updated_day.isoformat() if csv_updated_day else None,
            "last_sale_age_days_at_snapshot": (snapshot_day - csv_coverage_day).days if csv_coverage_day else None,
            "last_import_age_days_at_snapshot": (snapshot_day - csv_updated_day).days if csv_updated_day else None,
            "last_export_rows": csv_state.get("last_file_rows"),
        },
        "limits": [
            "A recorded zero balance is not a verified physical stockout.",
            "Late events absent from this backup cannot be counted; observed lag is a lower bound.",
            "The stock ledger covers only dates from its first recorded movement.",
            "Source lag counts are raw sale rows before legacy CSV reconciliation.",
            "The last sale day and import day do not prove export coverage through a no-sale interval.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        integrity = inspect_export(args.backup)
        payload = json.loads(args.backup.read_text(encoding="utf-8"))
        snapshot_day = commercial_day(payload.get("created_at"))
        if snapshot_day is None:
            raise ValueError("Backup creation date is missing")
        report = diagnose(payload["collections"], snapshot_day)
        report["backup_sha256"] = integrity["file_sha256"]
        encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            print(encoded, end="")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Offline data diagnostic failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
