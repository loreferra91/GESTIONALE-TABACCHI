"""Behavioral checks for the pure daily shop/vending demand forecaster."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend.forecasting.daily_projection import forecast_daily_demand
from backend.forecasting.demand_preview import build_fabbisogno_preview
from backend.forecasting.inventory_scenario import project_inventory_daily
from backend.forecasting.inventory_availability import location_availability


END = date(2026, 12, 22)


def test_constant_sales_remain_stable_and_aggregate_requested_horizons():
    result = forecast_daily_demand(
        history_end=END, shop_sales=[2] * 90, vending_sales=[1] * 90,
        shop_availability=["in_stock"] * 90,
        vending_availability=["in_stock"] * 90,
    )
    assert len(result["daily"]) == 30
    assert result["daily"][0] == {"date": "2026-12-23", "shop": 2.0,
                                   "vending": 1.0, "total": 3.0}
    assert result["totals"] == {
        "7": {"shop": 14.0, "vending": 7.0, "total": 21.0},
        "14": {"shop": 28.0, "vending": 14.0, "total": 42.0},
        "30": {"shop": 60.0, "vending": 30.0, "total": 90.0},
    }
    assert result["quality"]["shop"]["quality"] == "OBSERVED"
    assert result["operationally_validated"] is False


def test_stockout_zeros_are_censored_and_not_learned_as_zero_demand():
    sales = [2] * 83 + [0] * 7
    censored = forecast_daily_demand(
        history_end=END, shop_sales=sales, vending_sales=[0] * 90,
        shop_availability=["in_stock"] * 83 + ["out_of_stock"] * 7,
        vending_availability=["in_stock"] * 90, days=14,
    )
    treated_as_available = forecast_daily_demand(
        history_end=END, shop_sales=sales, vending_sales=[0] * 90,
        shop_availability=["in_stock"] * 90,
        vending_availability=["in_stock"] * 90, days=14,
    )
    assert censored["totals"]["14"]["shop"] > treated_as_available["totals"]["14"]["shop"]
    assert censored["quality"]["shop"]["censored_stockout_days"] == 7


def test_weekday_pattern_changes_daily_shape_without_changing_sales_channels():
    # Eight complete weeks; shop sells mainly on Saturdays, vending steadily.
    values = [8 if (END - timedelta(days=55 - index)).weekday() == 5 else 1
              for index in range(56)]
    result = forecast_daily_demand(
        history_end=END, shop_sales=values, vending_sales=[2] * 56,
        shop_availability=["in_stock"] * 56,
        vending_availability=["in_stock"] * 56, days=7,
    )
    saturday = next(row for row in result["daily"] if date.fromisoformat(row["date"]).weekday() == 5)
    weekday = next(row for row in result["daily"] if date.fromisoformat(row["date"]).weekday() == 0)
    assert saturday["shop"] > weekday["shop"]
    assert saturday["vending"] == weekday["vending"] == 2.0
    assert result["quality"]["shop"]["weekday_pattern_used"] is True


def test_sparse_and_unknown_availability_are_disclosed():
    result = forecast_daily_demand(history_end=END, shop_sales=[0] * 90,
                                   vending_sales=[0] * 90, days=7)
    assert result["totals"]["7"]["total"] == 0
    assert result["quality"]["shop"]["quality"] == "SPARSE"
    assert result["quality"]["shop"]["unknown_availability_days"] == 90
    assert result["quality"]["shop"]["known_in_stock_days"] == 0


def test_partial_current_day_is_skipped_when_forecast_starts_tomorrow():
    result = forecast_daily_demand(
        history_end=END, forecast_start=date(2026, 12, 24),
        shop_sales=[2] * 90, vending_sales=[1] * 90, days=7,
    )
    assert result["daily"][0]["date"] == "2026-12-24"
    assert result["unmodelled_gap_days"] == 1
    assert result["totals"]["7"]["total"] == 21


def test_preview_keeps_shop_and_vending_stock_separate_and_receipts_dated():
    today = date(2026, 12, 23)
    preview = build_fabbisogno_preview(
        active={"righe": [{"codice": "P", "descrizione": "Prodotto",
                            "giacenza_negozio": 1, "giacenza_vending": 0,
                            "ricezioni_previste": [{"data": "2026-12-25", "quantita": 10}]}],
                "esclusi": []},
        series={"P": {"NEGOZIO": [1] * 90, "VENDING": [1] * 90}},
        evidence={}, columns=[], movements=[], today=today, giorni=7,
    )
    row = preview["rows"][0]
    assert preview["mode"] == "SIMULAZIONE_SOLA_LETTURA"
    assert row["daily"][0]["date"] == "2026-12-24"
    assert row["daily"][0]["receipt_shop"] == 0
    assert row["daily"][1]["receipt_shop"] == 10
    assert row["totals"]["unmet_vending"] > 0
    assert row["totals"]["unmet_shop"] == 0
    assert row["availability_coverage"]["shop_known_days"] == 0


def test_inventory_projection_does_not_carry_unmet_sales_as_backorders():
    today = date(2026, 12, 23)
    demand = [{"date": (today + timedelta(days=n)).isoformat(),
               "shop": 2.0, "vending": 0.0} for n in range(1, 4)]
    result = project_inventory_daily(today=today, shop_stock=0, vending_stock=0,
                                     demand=demand, receipts=[{"data": "2026-12-25", "quantita": 4}])
    assert result["daily"][0]["unmet_shop"] == 2
    assert result["daily"][1]["stock_shop_end"] == 2
    assert result["daily"][2]["unmet_shop"] == 0


def test_ledger_labels_only_days_after_known_opening_and_marks_late_csv_unknown():
    movements = [
        {"id": "start", "code": "P", "source": "CARICO_BATCH",
         "recorded_at": "2026-12-20T10:00:00+01:00", "occurred_at": None,
         "balance_before": 0, "balance_after": 2,
         "chain_status": "STARTS_HERE", "has_gap": False},
        {"id": "sale", "code": "P", "source": "VENDITA_CSV",
         "recorded_at": "2026-12-23T10:00:00+01:00",
         "occurred_at": "2026-12-21T10:00:00+01:00",
         "balance_before": 2, "balance_after": 1,
         "chain_status": "CONTINUOUS", "has_gap": False},
    ]
    assert location_availability(movements, code="P", history_end=END + timedelta(days=1), days=4) == [
        "unknown", "unknown", "unknown", "unknown",
    ]


def test_stockout_only_history_fails_closed():
    with pytest.raises(ValueError, match="stockout-only"):
        forecast_daily_demand(history_end=END, shop_sales=[0] * 30,
                              vending_sales=[0] * 30,
                              shop_availability=["out_of_stock"] * 30)


@pytest.mark.parametrize("change", [
    {"days": 0},
    {"shop_sales": [1, -1]},
    {"shop_sales": [1, 2], "vending_sales": [0]},
    {"shop_sales": [1, 2], "vending_sales": [0, 0],
     "shop_availability": ["in_stock", "maybe"]},
])
def test_invalid_inputs_are_rejected(change):
    kwargs = {"history_end": END, "shop_sales": [1] * 30,
              "vending_sales": [0] * 30}
    kwargs.update(change)
    with pytest.raises(ValueError):
        forecast_daily_demand(**kwargs)
