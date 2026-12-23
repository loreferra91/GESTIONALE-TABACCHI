"""Data-readiness metrics must use complete days and recorded timestamps."""
from datetime import date

from scripts.ml_data_readiness import diagnose


def test_lag_and_unknown_sales_are_aggregated_without_partial_backup_day():
    collections = {
        "vendite": [
            {"data": "2026-12-08", "created_at": "2026-12-10T09:00:00+01:00",
             "sorgente": "CSV_VENDING", "quantita": 2},
            {"data": "2026-12-09", "created_at": "2026-12-09T15:00:00+01:00",
             "sorgente": "BULK", "quantita": 3},
            {"data": "2026-12-10", "created_at": "2026-12-10T08:00:00+01:00",
             "sorgente": "CSV_VENDING", "quantita": 100},
        ],
        "inventory_movements": [
            {"location": "VENDING", "location_id": "A01",
             "recorded_at": "2026-12-07T10:00:00+01:00",
             "chain_status": "STARTS_HERE", "has_gap": False, "balance_after": 0},
        ],
    }
    report = diagnose(collections, date(2026, 12, 10), history_days=5,
                      observation_days=2)
    assert report["sales_window"] == {"start": "2026-12-05", "end": "2026-12-09"}
    csv = report["sales_by_source"]["CSV_VENDING"]
    assert csv["rows"] == 1
    assert csv["units"] == 2
    assert csv["lag_days"]["max"] == 2
    assert csv["buckets"] == {"two_to_three_days": 1}
    unknown = report["last_seven_days_unknown_at_forecast_start"]
    assert unknown == {"origins": 2, "days_with_unknown_units": 1,
                       "mean_units": 1.0, "maximum_units": 2}
    assert report["stock_ledger"]["first_recorded_day"] == "2026-12-07"
    assert report["stock_ledger"]["rows_with_zero_balance_after"] == 1


def test_unknown_recording_time_is_not_mislabeled_as_same_day():
    report = diagnose({"vendite": [
        {"data": "2026-12-09", "sorgente": "CSV_VENDING", "quantita": 1},
    ]}, date(2026, 12, 10), history_days=5, observation_days=1)
    csv = report["sales_by_source"]["CSV_VENDING"]
    assert csv["unknown_recorded_at"] == 1
    assert csv["lag_days"]["p50"] is None


def test_csv_import_day_and_last_sale_day_are_separate_signals():
    report = diagnose({"vending_accounting_state": [{
        "updated_at": "2026-12-10T09:00:00+01:00",
        "last_data_a": "2026-12-08T22:00:00",
        "last_file_rows": 2000,
    }]}, date(2026, 12, 10), history_days=5, observation_days=1)
    state = report["csv_export_state"]
    assert state["last_import_age_days_at_snapshot"] == 0
    assert state["last_sale_age_days_at_snapshot"] == 2
    assert state["last_export_rows"] == 2000
