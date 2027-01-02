"""Synthetic replay and isolated pilot-ledger regression checks."""
from datetime import datetime, date, timedelta
import asyncio
import hashlib
import json
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

import pytest

from backend.auto_order_3_service import compare_policies
from backend.auto_order_supplier_schedule import friday_delivery_schedule
from backend.replenishment.planning import plan_inventory
from scripts.auto_order_pilot import import_capture, import_first_draft, open_ledger, record, report
from scripts.auto_order_performance import capture, replay
from scripts.verify_backup_export import BACKUP_COLLECTIONS


ROME = ZoneInfo("Europe/Rome")


def test_weekly_wednesday_mandatory_lot_boundary():
    now = datetime(2026, 11, 11, 10, 30, tzinfo=ROME)
    schedule = friday_delivery_schedule(now)
    assert schedule["lead_days"] == 2
    cases = []
    for target in (7, 14):
        plan = plan_inventory(today=now.date(), shop_stock=8, vending_stock=0,
                              demand_shop=1, demand_vending=0, receipts=[], minimum_shop=0,
                              lead_days=schedule["lead_days"], review_days=max(target, schedule["review_days"]),
                              safety_factor=1.15, lot=10)
        cases.append((plan["protection_period"], plan["order_up_to_level"],
                      plan["net_requirement"], plan["order_quantity"]))
    assert cases == [(9, 11, 3, 10), (16, 19, 11, 20)]
    assert cases[1][2] - cases[0][2] == 8
    assert (cases[1][3] - cases[1][2]) - (cases[0][3] - cases[0][2]) == 2
    assert [plan_inventory(today=now.date(), shop_stock=8, vending_stock=0,
                           demand_shop=1, demand_vending=0, receipts=[], minimum_shop=0,
                           lead_days=2, review_days=target, safety_factor=1.15, lot=1)["order_quantity"]
            for target in (7, 14)] == [3, 11]


@pytest.mark.parametrize("hour,minute,lead", [(10, 59, 2), (11, 0, 9)])
def test_weekly_cutoff(hour, minute, lead):
    assert friday_delivery_schedule(datetime(2026, 11, 11, hour, minute, tzinfo=ROME))["lead_days"] == lead


def test_insufficient_data_calculation_remains_blocked():
    now = datetime(2026, 11, 11, 10, 30, tzinfo=ROME)
    active = {"planning_day": now.date().isoformat(),
              "parametri": {"AUTO_ORDER_WEEKLY_FRIDAY": 1, "GIORNI_COPERTURA_TARGET": 14},
              "fattore_sicurezza": 1.15, "finestra_breve_gg": 7,
              "finestra_lunga_gg": 30, "peso_breve": 1,
              "righe": [], "esclusi": [{"codice": "P", "giacenza_negozio": 8,
                                           "giacenza_vending": 0, "lotto_ordine": 10}]}
    sales = [{"codice": "P", "data": (now.date() - timedelta(days=i)).isoformat(),
              "canale": "NEGOZIO", "quantita": 1} for i in range(5)]
    row = compare_policies(active, sales, now=now)["rows"][0]
    assert row["quantita_calcolata_3_1"] > 0
    assert row["quantita_ordinabile_3_1"] == 0
    assert row["motivi_blocco_3_1"]


def test_pilot_retry_and_correction_are_audited(tmp_path):
    with open_ledger(tmp_path / "pilot.sqlite") as db:
        base = {"cycle_id": "2027-W01", "revision_id": "r0", "code": "P",
                "channel": "SHOP", "occurred_at": "2027-01-01T10:00:00+01:00"}
        first = {**base, "event_id": "e1", "kind": "physical_check", "payload": {"state": "0", "quantity": 0}}
        assert record(db, first) == "recorded"
        assert record(db, first) == "duplicate_ignored"
        with pytest.raises(ValueError):
            record(db, {**first, "payload": {"state": "ND"}})
        correction = {**base, "event_id": "e2", "revision_id": "r1", "kind": "correction",
                      "supersedes": "e1", "payload": {"corrected_kind": "physical_check", "state": "POSITIVE", "quantity": 2}}
        assert record(db, correction) == "recorded"
        result = report(db, "2027-W01")
        assert result["event_count"] == 2
        assert result["current_event_count"] == 1
        assert result["by_item_channel"]["P"]["SHOP"]["zero_checks"] == 0


def test_offline_replay_with_verified_synthetic_backup(tmp_path):
    collections = {name: [] for name in BACKUP_COLLECTIONS}
    collections["prodotti"] = [{"id": "P", "codice": "P", "descrizione": "Synthetic",
                                "categoria": "SIGARETTE", "prezzo": 5,
                                "giacenza_negozio": 8}]
    collections["vendite"] = [{"id": f"s-{i}", "codice": "P",
                               "data": (date(2026, 11, 11) - timedelta(days=i)).isoformat(),
                               "quantita": 1, "canale": "NEGOZIO", "sorgente": "MANUALE"}
                              for i in range(90)]
    collections["parametri"] = [
        {"nome": "GIORNI_COPERTURA_TARGET", "valore": 7},
        {"nome": "GIORNI_COPERTURA_MIN", "valore": 7},
        {"nome": "AUTO_ORDER_LEAD_TIME_GG", "valore": 3},
        {"nome": "AUTO_ORDER_REVIEW_PERIOD_GG", "valore": 2},
    ]
    checksums = {}
    for name, documents in collections.items():
        digest = hashlib.sha256()
        for document in documents:
            digest.update(json.dumps(document, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode() + b"\n")
        checksums[name] = digest.hexdigest()
    backup = tmp_path / "synthetic.json"
    backup.write_text(json.dumps({"format": "gestionale-tabacchi-backup", "version": 1,
                                  "created_at": "2026-11-11T09:30:00+00:00",
                                  "collections": collections, "checksums": checksums,
                                  "counts": {name: len(docs) for name, docs in collections.items()}}))
    result = asyncio.run(replay(backup))
    assert result["parity"]["status"] == "NOT_VERIFIED"
    assert set(result["scenarios"]) == {"7", "10", "14", "21"}
    assert len({scenario["rows"]["P"]["quantity_2"] for scenario in result["scenarios"].values()}) == 1
    assert result["scenarios"]["14"]["rows"]["P"]["quantity_calculated"] >= result["scenarios"]["7"]["rows"]["P"]["quantity_calculated"]
    assert {item["lever"] for item in result["one_lever_sensitivity"]} == {
        "lot_1_diagnostic", "safety_1_15", "lead_plus_2_days", "friday_calendar_diagnostic"}


def test_capture_records_partial_comparison_and_rechecks_snapshot(monkeypatch):
    import scripts.auto_order_performance as performance
    responses = iter([
        [{"nome": "GIORNI_COPERTURA_TARGET", "valore": 7}],
        {"snapshot_key": "k", "inventory_version": "i", "parameters_version": "p",
         "orders_version": "o", "planning_day": "2027-01-01",
         "parametri": {"GIORNI_COPERTURA_TARGET": 7}},
        HTTPError("https://example.invalid", 503, "Unavailable", {}, None),
        [],
        {"snapshot_key": "k", "inventory_version": "i", "parameters_version": "p",
         "orders_version": "o", "planning_day": "2027-01-01"},
    ])

    def fake_read(*_args):
        value = next(responses)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(performance, "_read_json", fake_read)
    result = capture("https://gestionale-tabacchi.onrender.com")
    assert result["stable"] is True
    assert result["complete"] is False
    assert result["comparison"] is None
    assert result["unavailable"][0]["status"] == 503


def test_pilot_imports_capture_and_first_draft_idempotently(tmp_path):
    codes = [f"P{i}" for i in range(8)]
    capture_path = tmp_path / "capture.json"
    cohort_path = tmp_path / "cohort.json"
    draft_path = tmp_path / "draft.json"
    cohort_path.write_text(json.dumps(codes))
    capture_path.write_text(json.dumps({"kind": "auto_order_read_only_capture_v1",
                                        "complete": False, "stable": True,
                                        "auto_order": {"snapshot_key": "auto-order:1234567890123456",
                                                       "created_at": "2027-01-01T10:00:00+00:00",
                                                       "righe": [{"codice": "P0", "qta_da_ordinare": 10}],
                                                       "esclusi": [{"codice": code, "qta_da_ordinare": 0}
                                                                   for code in codes[1:]]}}))
    draft_path.write_text(json.dumps({"kind": "auto_order_first_draft_v1",
                                      "captured_at": "2027-01-01T11:01:00+01:00",
                                      "snapshot_key": "auto-order:1234567890123456",
                                      "selected_policy": "AUTO_ORDER_2",
                                      "rows": [{"code": "P0", "quantity": 10}],
                                      "alerts": [{"codice": "P1", "reasons": ["check"]}]}))
    with open_ledger(tmp_path / "pilot.sqlite") as db:
        assert import_capture(db, capture_path, cohort_path, "C1")["recorded"] == 8
        assert import_capture(db, capture_path, cohort_path, "C1")["duplicate_ignored"] == 8
        assert import_first_draft(db, draft_path, "C1")["recorded"] == 2
        assert import_first_draft(db, draft_path, "C1")["duplicate_ignored"] == 2
        assert report(db, "C1")["event_count"] == 10
