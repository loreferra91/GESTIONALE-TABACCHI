from datetime import date

from scripts import ml_lag_nowcast_screen as lab


def test_delay_curve_uses_only_old_keyed_csv_events():
    origin = date(2026, 12, 10)
    rows = [
        {"codice": "P", "sorgente": "CSV_VENDING", "csv_event_key": "a",
         "data": "2026-11-29", "created_at": "2026-11-29", "quantita": 1},
        {"codice": "P", "sorgente": "CSV_VENDING", "csv_event_key": "b",
         "data": "2026-11-28", "created_at": "2026-11-29", "quantita": 1},
        {"codice": "P", "sorgente": "CSV_VENDING", "csv_event_key": "c",
         "data": "2026-12-09", "created_at": "2026-12-09", "quantita": 1},
        {"codice": "P", "sorgente": "CSV_VENDING", "data": "2026-11-29",
         "created_at": "2026-11-29", "quantita": 50},
    ]
    fraction, recent = lab.delay_evidence(rows, origin)
    assert fraction[1] == .5
    assert fraction[2] == 1
    assert recent["P"][1] == 1


def test_nowcast_screen_never_reads_reserved_holdout(monkeypatch):
    seen_ends = []
    monkeypatch.setattr(lab, "frozen_cohort", lambda *args: (
        [("P", "VENDING")], {}))
    monkeypatch.setattr(lab, "asof_collections", lambda collections, origin: collections)

    def fake_reconcile(collections, end):
        seen_ends.append(end)
        return ({"P": {"NEGOZIO": [0] * 90, "VENDING": [1] * 90}},
                {"P": {"issues": []}}, {"unresolved_rows": 0})

    monkeypatch.setattr(lab, "reconciled_sales", fake_reconcile)
    result = lab.screen({"vendite": []}, target_end=date(2026, 12, 12),
                        validation_days=7, reserved_holdout_days=7)
    assert result["holdout_evaluated"] is False
    assert max(seen_ends) < date.fromisoformat(result["reserved_holdout_start"])


def test_wednesday_cutoff_is_strictly_before_11_rome():
    rows = [
        {"sorgente": "CSV_VENDING", "csv_event_key": "early", "data": "2026-12-08",
         "created_at": "2026-12-09T10:59:59+01:00"},
        {"sorgente": "CSV_VENDING", "csv_event_key": "exact", "data": "2026-12-08",
         "created_at": "2026-12-09T10:00:00+00:00"},
        {"sorgente": "CSV_VENDING", "csv_event_key": "later", "data": "2026-12-08",
         "created_at": "2026-12-09T11:01:00+01:00"},
    ]
    result = lab.wednesday_cutoff_freshness(rows, date(2026, 12, 12), weeks=1)
    assert result["keyed_csv_rows_in_prior_seven_days"] == 3
    assert result["unavailable_at_midnight"] == 3
    assert result["imported_same_day_before_11"] == 1
    assert result["unavailable_at_or_after_11"] == 2
    assert result["same_day_at_or_after_11"] == 2
