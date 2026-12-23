"""Capture and later score a read-only Wednesday Auto-Order forecast.

Capture writes a local, product-level frozen snapshot. Score writes aggregate
metrics only. Neither mode connects to or changes the operational WebApp.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.auto_order_planning import commercial_day, is_orderable_product
from backend.forecasting.demand_models import baseline
from scripts.ml_forecast_lab import reconciled_sales, score
from scripts.ml_horizon_lab import asof_before_cutoff
from scripts.verify_backup_export import inspect_export


ROME = ZoneInfo("Europe/Rome")
REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE = {"AUTO_ORDER_FINESTRA_BREVE_GG": 7.0,
            "AUTO_ORDER_FINESTRA_LUNGA_GG": 30.0,
            "AUTO_ORDER_PESO_BREVE": 1.0}


def _digest(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _implementation_digest() -> str:
    digest = hashlib.sha256()
    for path in (Path(__file__), REPO_ROOT / "backend/forecasting/demand_models.py"):
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _snapshot_time(raw: str) -> datetime:
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, AttributeError) as exc:
        raise ValueError("Backup timestamp is invalid") from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=ROME)
    return value.astimezone(ROME)


def validate_capture_time(raw: str) -> datetime:
    taken = _snapshot_time(raw)
    if taken.weekday() != 2 or taken.time() >= time(11, 0):
        raise ValueError("Capture requires a Wednesday backup before 11:00 Europe/Rome")
    return taken


def _parameters(collections: dict) -> dict:
    params = {str(row.get("nome")): row.get("valore")
              for row in collections.get("parametri") or []}
    for key, expected in BASELINE.items():
        try:
            actual = float(params[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Current baseline parameters are unavailable") from exc
        if actual != expected:
            raise ValueError("Current baseline differs from frozen 7/30/100% protocol")
    return {key: params.get(key) for key in (
        *BASELINE, "AUTO_ORDER_LEAD_TIME_GG", "AUTO_ORDER_REVIEW_PERIOD_GG",
        "AUTO_ORDER_WEEKLY_FRIDAY", "AUTO_ORDER_ML_ENABLED",
    )}


def capture(backup_path: Path, *, delayed_arrival: bool = False) -> dict:
    integrity = inspect_export(backup_path)
    backup = json.loads(backup_path.read_text(encoding="utf-8"))
    taken = validate_capture_time(backup.get("created_at"))
    origin = taken.date()
    # Wednesday's ordinary shipment arrives this Friday (+2). A delayed
    # shipment may arrive the following Friday (+9). The seven-day review
    # interval extends the protection period beyond either delivery date.
    lead_days = 9 if delayed_arrival else 2
    horizon = lead_days + 7
    collections = backup["collections"]
    params = _parameters(collections)
    available = asof_before_cutoff(collections, origin)
    series, evidence, reconciliation = reconciled_sales(available, origin - timedelta(days=1))
    if reconciliation["unresolved_rows"]:
        raise ValueError("CSV reconciliation is incomplete at capture time")
    products = {str(row.get("codice") or ""): row
                for row in collections.get("prodotti") or []}
    first_by_code = {}
    for row in available.get("vendite") or []:
        code = str(row.get("codice") or "").strip()
        day = commercial_day(row.get("data"))
        if code and day and day < origin:
            first_by_code[code] = min(first_by_code.get(code, day), day)
    rows = []
    excluded = {"not_orderable_series": 0, "quality_issue_series": 0,
                "short_history_series": 0, "low_demand_series": 0}
    history_end = origin - timedelta(days=1)
    for code, channels in sorted(series.items()):
        product = products.get(code)
        if not product or not is_orderable_product(product):
            excluded["not_orderable_series"] += 2
            continue
        if (evidence.get(code) or {}).get("issues"):
            excluded["quality_issue_series"] += 2
            continue
        created = commercial_day(product.get("created_at"))
        first_sale = first_by_code.get(code)
        first = min((day for day in (created, first_sale) if day and day <= history_end),
                    default=None)
        for channel in ("NEGOZIO", "VENDING"):
            history = channels[channel]
            if first:
                history = history[-min(90, (history_end - first).days + 1):]
            if len(history) < 60:
                excluded["short_history_series"] += 1
                continue
            if sum(history[-30:]) < 10:
                excluded["low_demand_series"] += 1
                continue
            rows.append({
                "code": code, "channel": channel,
                "baseline_total": round(horizon * baseline(history, 7, 30, 1.0), 6),
                "candidate_total": round(sum(history[-2 * horizon:]) / 2, 6),
            })
    if not rows:
        raise ValueError("No quality-eligible product/channel series")
    snapshot = {
        "kind": "weekly_shadow_v2", "decision_day": origin.isoformat(),
        "captured_at_rome": taken.isoformat(),
        "target_start": (origin + timedelta(days=1)).isoformat(),
        "target_end": (origin + timedelta(days=horizon)).isoformat(),
        "ordinary_delivery_day": (origin + timedelta(days=2)).isoformat(),
        "scenario_delivery_day": (origin + timedelta(days=lead_days)).isoformat(),
        "next_review_day": (origin + timedelta(days=7)).isoformat(),
        "delivery_scenario": "hypothetical_persistent_next_friday_delay" if delayed_arrival else "ordinary_same_week_friday",
        "scenario_is_hypothetical": delayed_arrival,
        "lead_days": lead_days, "review_days": 7,
        "protection_horizon_days": horizon,
        "source_backup_sha256": integrity["file_sha256"],
        "parameters": params, "series_count": len(rows),
        "exclusions": excluded,
        "legacy_reconciliation": {key: reconciliation[key] for key in (
            "legacy_rows", "matched_rows", "canonical_events", "duplicate_copies",
            "unresolved_rows",
        )},
        "model": "mean_previous_2h_days_scaled_to_h_v2",
        "model_implementation_sha256": _implementation_digest(),
        "supplier_config_matches_calendar": (not delayed_arrival and (
            float(params.get("AUTO_ORDER_WEEKLY_FRIDAY") or 0) == 1
            or (float(params.get("AUTO_ORDER_LEAD_TIME_GG") or 0) == 2
                and float(params.get("AUTO_ORDER_REVIEW_PERIOD_GG") or 0) == 7)
        )),
        "csv_export_coverage_verified": False,
        "rows": rows,
        "note": "Local research snapshot. H16 assumes the nine-day lead persists for the next order; one delayed batch alone does not establish H16. target_end is not the shipment arrival. A backup captured before 11:00 may miss imports made later before the real order cutoff. Not an order proposal or ML promotion.",
        "prospective_witness_required": True,
        "witness_instruction": "Before target outcomes, record only snapshot_sha256 in a signed commit or append-only timestamped log; keep product rows private.",
    }
    snapshot["snapshot_sha256"] = _digest(snapshot)
    return snapshot


def score_snapshot(snapshot: dict, later_backup_path: Path) -> dict:
    expected = snapshot.get("snapshot_sha256")
    kind = snapshot.get("kind")
    if kind not in ("weekly_h9_shadow_v1", "weekly_shadow_v2") or not isinstance(expected, str):
        raise ValueError("Unsupported frozen snapshot")
    if _digest({key: value for key, value in snapshot.items() if key != "snapshot_sha256"}) != expected:
        raise ValueError("Frozen snapshot hash mismatch")
    model = ("mean_previous_18_days_scaled_to_9_v1" if kind == "weekly_h9_shadow_v1"
             else "mean_previous_2h_days_scaled_to_h_v2")
    if snapshot.get("model") != model:
        raise ValueError("Frozen model identifier is unsupported")
    if not all(float((snapshot.get("parameters") or {}).get(key, -1)) == value
               for key, value in BASELINE.items()):
        raise ValueError("Frozen baseline parameters are inconsistent")
    if not all(re.fullmatch(r"[0-9a-f]{64}", str(snapshot.get(key) or ""))
               for key in ("source_backup_sha256", "model_implementation_sha256")):
        raise ValueError("Frozen source or model digest is invalid")
    rows = snapshot.get("rows")
    if not isinstance(rows, list) or not rows or snapshot.get("series_count") != len(rows):
        raise ValueError("Frozen series count is inconsistent")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Frozen row is invalid")
        code, channel = row.get("code"), row.get("channel")
        if not isinstance(code, str) or not code or channel not in ("NEGOZIO", "VENDING"):
            raise ValueError("Frozen product or channel is invalid")
        if (code, channel) in seen:
            raise ValueError("Frozen product/channel is duplicated")
        seen.add((code, channel))
        fields = (("baseline_h9", "candidate_h9") if kind == "weekly_h9_shadow_v1"
                  else ("baseline_total", "candidate_total"))
        for field in fields:
            try:
                value = float(row[field])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("Frozen forecast is invalid") from exc
            if not math.isfinite(value) or value < 0:
                raise ValueError("Frozen forecast is invalid")
    captured_at = validate_capture_time(snapshot["captured_at_rome"])
    origin = date.fromisoformat(snapshot["decision_day"])
    if captured_at.date() != origin:
        raise ValueError("Frozen capture time and decision day differ")
    target_start = date.fromisoformat(snapshot["target_start"])
    target_end = date.fromisoformat(snapshot["target_end"])
    if kind == "weekly_h9_shadow_v1":
        horizon = 9
        lead_days = 2
    else:
        scenario = snapshot.get("delivery_scenario")
        if scenario not in ("ordinary_same_week_friday", "hypothetical_persistent_next_friday_delay"):
            raise ValueError("Frozen delivery scenario is invalid")
        delayed = scenario == "hypothetical_persistent_next_friday_delay"
        lead_days = 9 if delayed else 2
        horizon = lead_days + 7
        expected_calendar = {
            "ordinary_delivery_day": (origin + timedelta(days=2)).isoformat(),
            "scenario_delivery_day": (origin + timedelta(days=lead_days)).isoformat(),
            "next_review_day": (origin + timedelta(days=7)).isoformat(),
            "lead_days": lead_days, "review_days": 7,
            "protection_horizon_days": horizon,
            "scenario_is_hypothetical": delayed,
        }
        if any(snapshot.get(key) != value for key, value in expected_calendar.items()):
            raise ValueError("Frozen delivery calendar is inconsistent")
    if target_start != origin + timedelta(days=1) or target_end != origin + timedelta(days=horizon):
        raise ValueError("Frozen target dates are inconsistent")
    integrity = inspect_export(later_backup_path)
    backup = json.loads(later_backup_path.read_text(encoding="utf-8"))
    later_day = _snapshot_time(backup.get("created_at")).date()
    if later_day < target_end + timedelta(days=11):
        raise ValueError("Target needs ten complete settlement days before scoring")
    truth, evidence, reconciliation = reconciled_sales(backup["collections"], target_end)
    if reconciliation["unresolved_rows"] or any(
        (evidence.get(row["code"]) or {}).get("issues") for row in rows
    ):
        raise ValueError("Target reconciliation is incomplete")
    first = target_end - timedelta(days=89)
    left = (target_start - first).days
    right = (target_end - first).days + 1
    pairs = {channel: {"baseline": [], "candidate": []}
             for channel in ("NEGOZIO", "VENDING")}
    for row in rows:
        channel = row["channel"]
        if channel not in pairs:
            raise ValueError("Frozen channel is invalid")
        actual = sum((truth.get(row["code"]) or {}).get(channel, [0] * 90)[left:right])
        pairs[channel]["baseline"].append((float(row[fields[0]]), actual))
        pairs[channel]["candidate"].append((float(row[fields[1]]), actual))
    by_channel = {channel: {name: score(values) for name, values in models.items()}
                  for channel, models in pairs.items()}
    aggregate = {name: score([pair for models in pairs.values() for pair in models[name]])
                 for name in ("baseline", "candidate")}
    improvement = (1 - aggregate["candidate"]["mae"] / aggregate["baseline"]["mae"]
                   if aggregate["baseline"]["mae"] else None)
    return {
        "kind": "weekly_h9_shadow_score_v1" if kind == "weekly_h9_shadow_v1" else "weekly_shadow_score_v2",
        "decision_day": origin.isoformat(),
        "target_start": target_start.isoformat(), "target_end": target_end.isoformat(),
        "ordinary_delivery_day": (origin + timedelta(days=2)).isoformat(),
        "scenario_delivery_day": (origin + timedelta(days=lead_days)).isoformat(),
        "protection_horizon_days": horizon,
        "delivery_scenario": "legacy_ordinary_same_week_friday" if kind == "weekly_h9_shadow_v1" else snapshot["delivery_scenario"],
        "snapshot_sha256": expected, "later_backup_sha256": integrity["file_sha256"],
        "later_backup_day": later_day.isoformat(), "series_count": len(rows),
        "target_reconciliation": {key: reconciliation[key] for key in (
            "legacy_rows", "canonical_events", "duplicate_copies", "unresolved_rows",
        )},
        "aggregate": aggregate, "by_channel": by_channel,
        "mae_improvement_fraction": round(improvement, 6) if improvement is not None else None,
        "weekly_decisions_scored": 1, "operational_ready": False,
        "prospective_provenance_verified": False,
        "prospective_witness_required": True,
        "model_implementation_sha256": snapshot["model_implementation_sha256"],
        "limitations": ["The delivery scenario is a frozen assumption, not a verified shipment receipt or ex-post replan.",
                        "One weekly decision is insufficient for ML promotion.",
                        "Ten settled days reduce but do not prove target completeness.",
                        "Underforecast metrics are proxies, not observed stockouts.",
                        "Zero later sales may reflect discontinuation or unavailable stock; assortment and stock must be reviewed.",
                        "A self-hash does not prove the snapshot existed before outcomes; an independently timestamped digest witness is required."],
    }


def _write_new(path: Path, payload: dict) -> None:
    try:
        relative = path.parent.resolve().relative_to(REPO_ROOT)
    except ValueError:
        relative = None
    if relative is not None and (not relative.parts or relative.parts[0] != "local_analysis"):
        raise ValueError("Inside the repository, private output must be under ignored local_analysis/")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise ValueError("Output already exists; choose a new local filename") from exc
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(encoded)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    capture_command = sub.add_parser("capture")
    capture_command.add_argument("backup", type=Path)
    capture_command.add_argument("--output", type=Path, required=True)
    capture_command.add_argument("--hypothetical-next-friday-delay", action="store_true",
                                 help="Freeze H16 persistent-delay stress scenario before outcomes; not a known delivery promise")
    score_command = sub.add_parser("score")
    score_command.add_argument("snapshot", type=Path)
    score_command.add_argument("backup", type=Path)
    score_command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.mode == "capture":
            result = capture(args.backup, delayed_arrival=args.hypothetical_next_friday_delay)
        else:
            result = score_snapshot(json.loads(args.snapshot.read_text(encoding="utf-8")),
                                    args.backup)
        _write_new(args.output, result)
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Weekly shadow failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
