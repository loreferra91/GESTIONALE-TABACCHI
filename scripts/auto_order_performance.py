"""Offline Auto-Order policy replay and private, read-only API capture.

Replay imports a verified backup into mongomock and invokes the production
Auto-Order functions. It never opens a database connection. API capture makes
only four allowlisted GET requests and refuses redirects. All outputs are
private local JSON files; no order can be submitted by this program.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import os
from pathlib import Path
import ssl
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.request import HTTPSHandler
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ROME = ZoneInfo("Europe/Rome")
READ_PATHS = ("/api/parametri", "/api/auto-order", "/api/auto-order/confronto",
              "/api/auto-order/forniture", "/api/auto-order")
TARGETS = (7, 10, 14, 21)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise ValueError("Read-only capture refuses redirects")


def private_json(path: Path, payload: dict) -> None:
    if path.is_symlink() or path.exists():
        raise ValueError("Output must be a new regular file")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not (path.parent.resolve() == ROOT / "local_analysis" or
            ROOT not in path.resolve().parents):
        raise ValueError("Operational output must be outside tracked repository files")
    data = (json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _read_json(opener, base: str, path: str, auth: str | None) -> object:
    headers = {"Accept": "application/json", "Cache-Control": "no-store"}
    if auth:
        headers["Authorization"] = auth
    request = Request(base + path, headers=headers, method="GET")
    with opener.open(request, timeout=100 if path.endswith("/confronto") else 35) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("Expected a JSON HTTP 200 response")
        body = response.read(12_000_001)
        if len(body) > 12_000_000:
            raise ValueError("Read response exceeded 12 MB")
        return json.loads(body)


def capture(base_url: str) -> dict:
    parsed = urlparse(base_url)
    if (parsed.scheme != "https" or parsed.hostname != "gestionale-tabacchi.onrender.com"
            or parsed.username or parsed.password or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment):
        raise ValueError("Use the authorized Gestionale HTTPS origin without credentials or a path")
    user = os.environ.get("GESTIONALE_READ_USERNAME")
    password = os.environ.get("GESTIONALE_READ_PASSWORD")
    auth = None
    if user and password:
        auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    elif user or password:
        raise ValueError("Both read credentials must be provided through environment variables")
    # macOS Python installations can lack the system CA bundle. Use the
    # maintained certifi roots when installed; never disable verification.
    try:
        import certifi
        tls = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        tls = ssl.create_default_context()
    opener = build_opener(NoRedirect(), HTTPSHandler(context=tls))
    started = datetime.now(timezone.utc)
    results = []
    unavailable = []
    for path in READ_PATHS:
        try:
            results.append(_read_json(opener, base_url.rstrip("/"), path, auth))
        except (HTTPError, URLError) as exc:
            if path != "/api/auto-order/confronto":
                raise
            unavailable.append({"path": path, "error": type(exc).__name__,
                                "status": getattr(exc, "code", None)})
            results.append(None)
    ended = datetime.now(timezone.utc)
    before_params, before, comparison, supplies, after = results
    if not isinstance(before_params, list) or not isinstance(before, dict) or (comparison is not None and not isinstance(comparison, dict)) or not isinstance(supplies, list) or not isinstance(after, dict):
        raise ValueError("Unexpected Auto-Order response shape")
    stable_keys = ("snapshot_key", "inventory_version", "parameters_version", "orders_version", "planning_day")
    changes = [key for key in stable_keys if before.get(key) != after.get(key)]
    persisted = {row.get("nome"): row.get("valore") for row in before_params if isinstance(row, dict)}
    for key, value in (before.get("parametri") or {}).items():
        if key in persisted and persisted[key] != value:
            changes.append(f"parametri:{key}")
    return {
        "kind": "auto_order_read_only_capture_v1", "origin": base_url.rstrip("/"),
        "started_at_utc": started.isoformat(), "ended_at_utc": ended.isoformat(),
        "started_at_rome": started.astimezone(ROME).isoformat(),
        "stable": not changes, "complete": not unavailable,
        "unavailable": unavailable, "changes": sorted(set(changes)),
        "parameters_persisted": persisted, "auto_order": before,
        "comparison": comparison, "supplies": supplies,
        "after_snapshot_key": after.get("snapshot_key"),
        "limitations": ["Sequential GETs do not form a MongoDB transaction.",
                        "Snapshot keys detect listed changes but cannot recreate the first browser draft.",
                        "The latest sale date does not certify CSV coverage."],
    }


def _instant(raw: str) -> datetime:
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Backup timestamp must have a timezone")
    return value.astimezone(ROME)


def _money_cents(value) -> int | None:
    if value is None:
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _rows(ao: dict) -> dict:
    return {str(row["codice"]): row for row in [*(ao.get("righe") or []), *(ao.get("esclusi") or [])]}


def _scenario(ao: dict, comparison: dict, common_end: int | None) -> dict:
    from backend.replenishment.planning import plan_inventory

    old_by_code = _rows(ao)
    rows = {}
    for row in comparison.get("rows") or []:
        code = str(row["codice"])
        old = old_by_code[code]
        net = int(row.get("fabbisogno_netto") or 0)
        calculated = int(row.get("quantita_calcolata_3_1") or 0)
        orderable = int(row.get("quantita_ordinabile_3_1") or 0)
        lot = int(row.get("lotto_ordine") or 1)
        cost = _money_cents(old.get("costo_unitario_acquisto"))
        common_stock = None
        if common_end is not None and row.get("_exact_daily_shop") is not None:
            lead = int(row.get("lead_time") or 0)
            receipts = list(row.get("ricezioni_previste") or [])
            if orderable and lead:
                receipts.append({"data": row["supplier_delivery_date"], "quantita": orderable})
            common = plan_inventory(
                today=datetime.fromisoformat(ao["planning_day"]).date(),
                shop_stock=int(row.get("giacenza_negozio") or 0),
                vending_stock=int(row.get("giacenza_vending") or 0),
                demand_shop=float(row["_exact_daily_shop"]),
                demand_vending=float(row["_exact_daily_vending"]),
                receipts=receipts,
                minimum_shop=max(int(old.get("scorta_minima_negozio_auto_order") or 0),
                                 int(old.get("scorta_riservata") or 0)),
                lead_days=lead, review_days=max(1, common_end - lead), lot=lot,
                safety_factor=float(ao.get("fattore_sicurezza") or 1.15),
                vending_capacity=row.get("_vending_capacity"),
            )
            common_stock = common["expected_inventory_at_horizon"]
        rows[code] = {
            "code": code, "category": old.get("categoria"), "status_2": old.get("stato"),
            "quantity_2": int(old.get("qta_da_ordinare") or 0),
            "forecast_model": row.get("metodo_previsione"),
            "quality": row.get("qualita_previsione"),
            "demand_shop_exact": row.get("_exact_daily_shop"),
            "demand_vending_exact": row.get("_exact_daily_vending"),
            "shop_stock": row.get("giacenza_negozio"), "vending_stock": row.get("giacenza_vending"),
            "shop_minimum": old.get("scorta_minima_negozio_auto_order"),
            "shop_reserve": old.get("scorta_riservata"),
            "vending_capacity": row.get("_vending_capacity"),
            "horizon_days": row.get("protection_period"),
            "delivery_date": row.get("supplier_delivery_date"),
            "safety_stock": row.get("safety_stock"),
            "order_up_to": row.get("order_up_to_level"),
            "relevant_receipts": row.get("relevant_receipts"),
            "receipts": row.get("ricezioni_previste"),
            "net_before_lot": net, "lot": lot, "quantity_calculated": calculated,
            "lot_rounding_addition": max(0, calculated - net),
            "quantity_orderable": orderable,
            "confirmable_31": bool(comparison.get("operational_ready") and orderable),
            "blockers": row.get("motivi_blocco_3_1") or [],
            "risk_before_delivery": row.get("stockout_before_supplier_delivery"),
            "ending_stock_at_own_horizon": (row.get("simulazione_3") or {}).get("ending_stock"),
            "ending_stock_at_common_horizon": common_stock,
            "purchase_cost_cents": cost * orderable if cost is not None else None,
        }
    return {
        "target": int((ao.get("parametri") or {}).get("GIORNI_COPERTURA_TARGET") or 14),
        "policy_2_snapshot_key": ao.get("snapshot_key"),
        "policy_31_snapshot_key": comparison.get("policy_snapshot_key"),
        "planning_day": ao.get("planning_day"),
        "policy_31_operational_ready": comparison.get("operational_ready"),
        "policy_31_blockers": comparison.get("operational_blockers"),
        "ml_applied_after_backtest": comparison.get("ml_enabled_after_backtest"),
        "calendar": comparison.get("delivery_schedule"), "rows": rows,
    }


def _one_lever_sensitivity(ao: dict, comparison: dict, instant: datetime) -> list[dict]:
    """Re-evaluate each 3.1 SKU with one altered input, never as an order proposal."""
    from backend.auto_order_supplier_schedule import friday_delivery_schedule
    from backend.replenishment.planning import plan_inventory

    params = ao.get("parametri") or {}
    baseline_safety = float(ao.get("fattore_sicurezza") or 1.15)
    schedule = friday_delivery_schedule(instant)
    output = []
    for row in comparison.get("rows") or []:
        code = str(row["codice"])
        minimum = max(0, int(_rows(ao)[code].get("scorta_minima_negozio_auto_order") or 0),
                      int(_rows(ao)[code].get("scorta_riservata") or 0))
        lead = int(row.get("lead_time") or 0)
        review = int(row.get("review_interval") or 0)
        lot = int(row.get("lotto_ordine") or 1)
        original = int(row.get("quantita_calcolata_3_1") or 0)
        cases = [
            ("lot_1_diagnostic", 1, baseline_safety, lead, review),
            ("safety_1_15", lot, 1.15, lead, review),
            ("lead_plus_2_days", lot, baseline_safety, lead + 2, review),
            ("friday_calendar_diagnostic", lot, baseline_safety,
             schedule["lead_days"], max(int(params.get("GIORNI_COPERTURA_TARGET") or 7), schedule["review_days"])),
        ]
        for lever, altered_lot, factor, altered_lead, altered_review in cases:
            plan = plan_inventory(
                today=instant.date(), shop_stock=int(row.get("giacenza_negozio") or 0),
                vending_stock=int(row.get("giacenza_vending") or 0),
                demand_shop=float(row["_exact_daily_shop"]),
                demand_vending=float(row["_exact_daily_vending"]),
                receipts=row.get("ricezioni_previste") or [], minimum_shop=minimum,
                lead_days=altered_lead, review_days=altered_review,
                lot=altered_lot, safety_factor=factor,
                vending_capacity=row.get("_vending_capacity"),
            )
            output.append({"code": code, "lever": lever,
                           "baseline_calculated": original,
                           "calculated": plan["order_quantity"],
                           "delta_calculated": plan["order_quantity"] - original,
                           "net_before_lot": plan["net_requirement"],
                           "horizon_days": plan["protection_period"],
                           "risk_before_delivery": plan["stockout_before_supplier_delivery"],
                           "diagnostic_only": True})
    output.sort(key=lambda item: (-abs(item["delta_calculated"]), item["code"], item["lever"]))
    return output


async def replay(backup_path: Path, reference: dict | None = None) -> dict:
    from mongomock_motor import AsyncMongoMockClient
    from scripts.verify_backup_export import inspect_export

    integrity = inspect_export(backup_path)
    payload = json.loads(backup_path.read_text(encoding="utf-8"))
    instant = _instant(payload["created_at"])
    # Importing server constructs a Motor client. Override all connection
    # settings first, then replace it with an in-memory client before use.
    os.environ["MONGO_URL"] = "mongodb://127.0.0.1:27017"
    os.environ["DB_NAME"] = "gestionale_pilot_offline_mock"
    os.environ["ENVIRONMENT"] = "test"
    from backend import server
    prior_client, prior_db = server.client, server.db
    server.client = AsyncMongoMockClient()
    server.db = server.client["gestionale_pilot_offline_mock"]
    for name, documents in payload["collections"].items():
        if documents:
            await server.db[name].insert_many(documents)
    original = await server.auto_order(decision_at=instant)
    original_comparison = await server.auto_order_module["build_comparison"](
        original, decision_at=instant, include_exact_demand=True)
    target = int((original.get("parametri") or {}).get("GIORNI_COPERTURA_TARGET") or 14)
    minimum = int((original.get("parametri") or {}).get("GIORNI_COPERTURA_MIN") or 7)
    accepted = sorted({target, *(value for value in TARGETS if value >= minimum)})
    rejected = {str(value): "below GIORNI_COPERTURA_MIN" for value in TARGETS if value < minimum}
    max_horizon = max(int(row.get("protection_period") or 0)
                      for row in original_comparison.get("rows") or [{}])
    lead = int((original_comparison.get("rows") or [{}])[0].get("lead_time") or 0)
    common_end = lead + max(accepted)
    if max_horizon > common_end:
        common_end = max_horizon
    scenarios = {}
    for value in accepted:
        if value == target:
            ao, comparison = original, original_comparison
        else:
            await server.db.parametri.update_one(
                {"nome": "GIORNI_COPERTURA_TARGET"},
                {"$set": {"nome": "GIORNI_COPERTURA_TARGET", "valore": value}}, upsert=True)
            ao = await server.auto_order(decision_at=instant)
            comparison = await server.auto_order_module["build_comparison"](
                ao, decision_at=instant, include_exact_demand=True)
        scenarios[str(value)] = _scenario(ao, comparison, common_end)
    baseline = scenarios[str(target)]
    parity = {"status": "NOT_VERIFIED", "different_codes": [], "reasons": []}
    if reference:
        if not reference.get("stable"):
            parity["reasons"].append("HTTP capture changed during sequential GETs")
        if not reference.get("complete", True):
            parity["reasons"].append("HTTP comparison unavailable")
        ref_ao = reference.get("auto_order") or {}
        if ref_ao.get("snapshot_key") != original.get("snapshot_key"):
            parity["reasons"].append("2.0 snapshot key differs")
        if ref_ao.get("planning_day") != original.get("planning_day"):
            parity["reasons"].append("Planning day differs")
        baseline_2 = _rows(original)
        for code in set(_rows(ref_ao)) | set(baseline_2):
            current, expected = baseline_2.get(code), _rows(ref_ao).get(code)
            if not current or not expected or any(current.get(key) != expected.get(key) for key in (
                    "qta_da_ordinare", "stato", "quantita_in_arrivo", "quantita_senza_data",
                    "ricezioni_previste", "lotto_ordine")):
                parity["different_codes"].append(code)
        ref_comparison = reference.get("comparison") or {}
        if ref_comparison.get("policy_snapshot_key") != original_comparison.get("policy_snapshot_key"):
            parity["reasons"].append("3.1 policy snapshot key differs")
        if ref_comparison.get("delivery_schedule") != original_comparison.get("delivery_schedule"):
            parity["reasons"].append("Supplier schedule differs")
        by_ref = {str(row.get("codice")): row for row in ref_comparison.get("rows") or []}
        for code, row in baseline["rows"].items():
            ref = by_ref.get(code)
            if not ref or int(ref.get("quantita_calcolata_3_1") or 0) != row["quantity_calculated"] or int(ref.get("quantita_ordinabile_3_1") or 0) != row["quantity_orderable"] or (ref.get("motivi_blocco_3_1") or []) != row["blockers"]:
                parity["different_codes"].append(code)
        parity["different_codes"] = sorted(set(parity["different_codes"]))
        parity["status"] = "VERIFIED" if not parity["reasons"] and not parity["different_codes"] else "FAILED"
    changes = []
    for value, item in scenarios.items():
        if int(value) == target:
            continue
        for code, row in item["rows"].items():
            previous = baseline["rows"].get(code)
            if not previous:
                continue
            delta = row["quantity_orderable"] - previous["quantity_orderable"]
            changes.append({"code": code, "target": int(value), "delta_orderable": delta,
                            "delta_calculated": row["quantity_calculated"] - previous["quantity_calculated"],
                            "crosses_lot": row["quantity_calculated"] != previous["quantity_calculated"],
                            "recommendation_suspended": parity["status"] != "VERIFIED" or bool(row["blockers"])})
    changes.sort(key=lambda item: (-abs(item["delta_orderable"]), -abs(item["delta_calculated"]), item["code"], item["target"]))
    result = {
        "kind": "auto_order_offline_replay_v1", "source": "verified_private_backup",
        "backup_sha256": integrity["file_sha256"], "decision_at_rome": instant.isoformat(),
        "decision_at_utc": instant.astimezone(timezone.utc).isoformat(),
        "baseline_target": target, "minimum_target": minimum,
        "common_horizon_days": common_end, "rejected_targets": rejected,
        "parity": parity, "scenarios": scenarios, "largest_changes": changes,
        "one_lever_sensitivity": _one_lever_sensitivity(original, original_comparison, instant),
        "limitations": ["No production writes or policy changes were made.",
                        "A backup is a point-in-time state, not a physical count.",
                        "The first browser draft and CSV export coverage require separate evidence.",
                        "Alternative orders are hypothetical, not observed outcomes."],
    }
    server.client, server.db = prior_client, prior_db
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    capture_parser = sub.add_parser("capture", help="Allowlisted GET-only capture")
    capture_parser.add_argument("--base-url", required=True)
    capture_parser.add_argument("--output", type=Path, required=True)
    replay_parser = sub.add_parser("replay", help="Run the production planner on a verified private backup")
    replay_parser.add_argument("backup", type=Path)
    replay_parser.add_argument("--reference", type=Path)
    replay_parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "capture":
            result = capture(args.base_url)
        else:
            reference = json.loads(args.reference.read_text()) if args.reference else None
            result = asyncio.run(replay(args.backup, reference))
        private_json(args.output, result)
        print(json.dumps({"status": "saved_private", "kind": result["kind"],
                          "stable": result.get("stable"), "parity": (result.get("parity") or {}).get("status"),
                          "rows": len((result.get("scenarios") or {}).get(str(result.get("baseline_target")), {}).get("rows", {}))}))
        return 0
    except (ValueError, KeyError, OSError, HTTPError, URLError) as exc:
        # Operational payloads and credentials must never reach stdout/stderr.
        print(f"Auto-Order {args.command} failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
