"""Offline as-of-origin check of a fixed 3-day demand candidate.

No database or WebApp access. The backup is read only; the report contains
aggregate metrics, never individual sales or product identifiers.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, timedelta
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.auto_order_planning import commercial_day
from backend.forecasting.demand_models import baseline
from scripts.ml_forecast_lab import reconciled_sales, score
from scripts.verify_backup_export import inspect_export


def asof_collections(collections: dict, origin: date) -> dict:
    """Keep only transactions and CSV ledger events recorded before origin.

Sales with no created_at are legacy rows whose recording time is unknown.
Their sale day is still bounded by the forecast origin in reconciled_sales.
The count of such rows is disclosed in the report.
    """
    return {
        **collections,
        "vendite": [row for row in collections.get("vendite") or []
                    if not row.get("created_at") or
                    ((recorded := commercial_day(row.get("created_at"))) is not None
                     and recorded < origin)],
        "vending_accounting_events": [
            row for row in collections.get("vending_accounting_events") or []
            if not row.get("first_seen_at") or
            ((recorded := commercial_day(row.get("first_seen_at"))) is not None
             and recorded < origin)
        ],
    }


def frozen_cohort(collections: dict, validation_start: date, target_end: date) -> tuple[list[tuple[str, str]], dict]:
    """Fix product/channel eligibility using data available before validation."""
    earlier = validation_start - timedelta(days=1)
    asof = asof_collections(collections, validation_start)
    observed, evidence, reconciliation = reconciled_sales(
        asof, earlier,
    )
    products = {str(row.get("codice") or ""): row
                for row in collections.get("prodotti") or []}
    first_observed = min((day for row in asof.get("vendite") or []
                          if (day := commercial_day(row.get("data"))) and day <= earlier),
                         default=None)
    first_sale_by_code = {}
    for row in asof.get("vendite") or []:
        code = str(row.get("codice") or "")
        day = commercial_day(row.get("data"))
        if code and day and day <= earlier:
            first_sale_by_code[code] = min(day, first_sale_by_code.get(code, day))
    cohort = []
    excluded = {"quality_issue_series": 0, "short_history_series": 0,
                "low_demand_series": 0}
    for code, channels in observed.items():
        if evidence[code]["issues"]:
            excluded["quality_issue_series"] += 2
            continue
        created = commercial_day((products.get(code) or {}).get("created_at"))
        # A product record may have been recreated after its first native
        # sale. The sale proves earlier availability; do not erase it merely
        # because the catalog's created_at is later.
        first_sale = first_sale_by_code.get(code)
        if first_sale and created and first_sale < created:
            created = first_sale
        first = max((day for day in (first_observed, created) if day and day <= earlier),
                    default=earlier)
        for channel in ("NEGOZIO", "VENDING"):
            history = channels[channel][-min(90, (earlier - first).days + 1):]
            # At validation start, require enough actual past for the baseline
            # and an eventual 60-day window at target end. Neither check uses
            # sales from validation or holdout days.
            if len(history) < 30 or (target_end - first).days + 1 < 60:
                excluded["short_history_series"] += 1
            elif sum(history[-30:]) < 10:
                excluded["low_demand_series"] += 1
            else:
                cohort.append((code, channel))
    return cohort, {"excluded": excluded, "legacy_reconciliation": {
        key: reconciliation[key] for key in (
            "legacy_rows", "matched_rows", "canonical_events",
            "duplicate_copies", "unresolved_rows",
        )}}


def summarize(pairs: list[tuple[float, int]], reference: dict | None = None) -> dict:
    result = score(pairs)
    if reference and result["n"] and reference["mae"]:
        result["mae_improvement_fraction"] = round(1 - result["mae"] / reference["mae"], 6)
    return result


def passes_threshold(reference: dict, candidate: dict) -> bool:
    return bool(reference["n"] >= 100 and candidate["n"] == reference["n"]
                and candidate.get("mae_improvement_fraction", 0) >= .10
                and candidate["underestimate_rate"] <= reference["underestimate_rate"]
                and candidate["underestimate_units"] <= reference["underestimate_units"])


def evaluate(collections: dict, *, target_end: date, validation_days: int = 14,
             holdout_days: int = 14) -> dict:
    if validation_days < 7 or holdout_days < 7 or validation_days + holdout_days > 40:
        raise ValueError("Evaluation requires 7-40 days total, at least 7 per window")
    validation_start = target_end - timedelta(days=validation_days + holdout_days - 1)
    holdout_start = target_end - timedelta(days=holdout_days - 1)
    cohort, cohort_metadata = frozen_cohort(collections, validation_start, target_end)
    eventual, eventual_evidence, eventual_reconciliation = reconciled_sales(
        collections, target_end,
    )
    if eventual_reconciliation["unresolved_rows"] or any(
        (eventual_evidence.get(code) or {}).get("issues") for code, _ in cohort
    ):
        raise ValueError("Eventual sales reconciliation is incomplete for the cohort")
    target_series_start = target_end - timedelta(days=89)
    pairs = {stage: {channel: {"baseline": [], "mean_3_days": []}
                     for channel in ("NEGOZIO", "VENDING")}
             for stage in ("validation", "holdout")}
    excluded_origins = defaultdict(int)
    stale_previous_day = 0
    for offset in range(validation_days + holdout_days):
        origin = validation_start + timedelta(days=offset)
        stage = "validation" if origin < holdout_start else "holdout"
        available, evidence, reconciliation = reconciled_sales(
            asof_collections(collections, origin), origin - timedelta(days=1),
        )
        if reconciliation["unresolved_rows"]:
            # Do not let a partial legacy CSV reconstruction influence a
            # forecast, even if a product-level issue was not attached.
            raise ValueError("As-of legacy vending reconciliation is incomplete")
        target_index = (origin - target_series_start).days
        for code, channel in cohort:
            if (evidence.get(code) or {}).get("issues"):
                excluded_origins["asof_quality_issue"] += 1
                continue
            actual = (eventual.get(code) or {}).get(channel, [0] * 90)[target_index]
            history = (available.get(code) or {}).get(channel, [0] * 90)
            prior_day = (eventual.get(code) or {}).get(channel, [0] * 90)[target_index - 1]
            stale_previous_day += prior_day != history[-1]
            pairs[stage][channel]["baseline"].append((baseline(history, 7, 30, 1.0), actual))
            pairs[stage][channel]["mean_3_days"].append((sum(history[-3:]) / 3, actual))
    summaries = {}
    for stage, channels in pairs.items():
        both = {model: [pair for channel in channels.values() for pair in channel[model]]
                for model in ("baseline", "mean_3_days")}
        base = summarize(both["baseline"])
        challenger = summarize(both["mean_3_days"], base)
        summaries[stage] = {
            "all": {"baseline": base, "mean_3_days": challenger},
            "channels": {},
        }
        for channel, models in channels.items():
            channel_base = summarize(models["baseline"])
            summaries[stage]["channels"][channel] = {
                "baseline": channel_base,
                "mean_3_days": summarize(models["mean_3_days"], channel_base),
            }
    return {
        "candidate": "mean_3_days_fixed_before_evaluation",
        "target_end": target_end.isoformat(),
        "windows": {
            "validation_start": validation_start.isoformat(),
            "validation_end": (holdout_start - timedelta(days=1)).isoformat(),
            "holdout_start": holdout_start.isoformat(),
            "holdout_end": target_end.isoformat(),
        },
        "cohort_series": len(cohort),
        "cohort_exclusions": cohort_metadata["excluded"],
        "cohort_legacy_reconciliation": cohort_metadata["legacy_reconciliation"],
        "target_legacy_reconciliation": {key: eventual_reconciliation[key]
                                         for key in ("legacy_rows", "canonical_events",
                                                     "duplicate_copies", "unresolved_rows")},
        "excluded_product_origins": dict(excluded_origins),
        "stale_previous_day_product_origins": stale_previous_day,
        "scores": summaries,
        "passes_research_threshold": bool(len(cohort) >= 5 and
            passes_threshold(summaries["validation"]["all"]["baseline"],
                             summaries["validation"]["all"]["mean_3_days"]) and
            passes_threshold(summaries["holdout"]["all"]["baseline"],
                             summaries["holdout"]["all"]["mean_3_days"])),
    }


def run(path: Path, *, settlement_days: int = 10,
        validation_days: int = 14, holdout_days: int = 14,
        independent_after: date | None = None) -> dict:
    if settlement_days < 0:
        raise ValueError("Settlement buffer must be nonnegative")
    integrity = inspect_export(path)
    backup = json.loads(path.read_text(encoding="utf-8"))
    snapshot_day = commercial_day(backup.get("created_at"))
    if snapshot_day is None:
        raise ValueError("Backup creation date is missing")
    last_complete_day = snapshot_day - timedelta(days=1)
    target_end = last_complete_day - timedelta(days=settlement_days)
    result = evaluate(backup["collections"], target_end=target_end,
                      validation_days=validation_days, holdout_days=holdout_days)
    validation_start = date.fromisoformat(result["windows"]["validation_start"])
    independent = independent_after is not None and validation_start > independent_after
    result.update({
        "backup_day": snapshot_day.isoformat(),
        "last_complete_day": last_complete_day.isoformat(),
        "settlement_buffer_days": settlement_days,
        "backup_sha256": integrity["file_sha256"],
        "independent_after": independent_after.isoformat() if independent_after else None,
        "full_window_independent": independent,
        "evidence_ready_for_review": independent and result["passes_research_threshold"],
        "unverifiable_recording_time_rows": sum(
            not row.get("created_at") for row in backup["collections"].get("vendite") or []
        ),
        "limitations": [
            "The settlement buffer reduces but cannot prove completeness of late CSV imports.",
            "Legacy sales without created_at have an unverifiable recording time.",
            "Observed sales may hide stockouts; historical inventory is not validated here.",
            "The held-out dates have already been inspected in research; use future independent data for certification.",
            "This offline result never changes the WebApp ML parameter.",
        ],
    })
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--settlement-days", type=int, default=10)
    parser.add_argument("--validation", type=int, default=14)
    parser.add_argument("--holdout", type=int, default=14)
    parser.add_argument("--independent-after", type=date.fromisoformat,
                        help="Last date already inspected during model research (YYYY-MM-DD)")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = run(args.backup, settlement_days=args.settlement_days,
                     validation_days=args.validation, holdout_days=args.holdout,
                     independent_after=args.independent_after)
        encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            print(encoded, end="")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Offline as-of evaluation failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
