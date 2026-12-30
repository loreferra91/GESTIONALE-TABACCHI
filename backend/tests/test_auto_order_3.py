"""Shadow planner tests: no test connects to an operational MongoDB."""
from datetime import date, timedelta

import pytest

from backend.auto_order_3_service import compare_policies
from backend.forecasting.demand_models import NativeSalesAccumulator, native_daily_series
from backend.forecasting.demand_models import ridge_regression
from backend.forecasting.model_selection import choose_forecast, rolling_backtest, rotation_class, ml_backtest_gate, recent_sales_acceleration
from backend.replenishment.planning import plan_inventory


TODAY = date(2026, 11, 10)


def test_sales_acceleration_uses_complete_days_and_requires_material_change():
    flat = recent_sales_acceleration([1] * 28)
    assert flat["observable"] is True
    assert flat["accelerating"] is False
    assert recent_sales_acceleration([0] * 20)["observable"] is False
    history = [0] * 21 + [2] * 7
    assert recent_sales_acceleration(history)["accelerating"] is True
    active = {
        "planning_day": TODAY.isoformat(),
        "parametri": {"AUTO_ORDER_LEAD_TIME_GG": 2, "AUTO_ORDER_REVIEW_PERIOD_GG": 7},
        "righe": [], "esclusi": [{"codice": "P", "giacenza_negozio": 1,
                                 "giacenza_vending": 0, "lotto_ordine": 1}],
    }
    sales = [{"codice": "P", "data": (TODAY - timedelta(days=day)).isoformat(),
              "canale": "NEGOZIO", "quantita": 2 if day <= 7 else 0}
             for day in range(90)]
    trend = compare_policies(active, sales)["rows"][0]["andamento_vendite"]["NEGOZIO"]
    assert trend["last_7_days"] == 14
    assert trend["previous_21_days"] == 0
    assert trend["accelerating"] is True


def test_new_product_does_not_inherit_other_products_history():
    active = {
        "planning_day": TODAY.isoformat(),
        "parametri": {"AUTO_ORDER_LEAD_TIME_GG": 2, "AUTO_ORDER_REVIEW_PERIOD_GG": 7},
        "righe": [], "esclusi": [{
            "codice": "NEW", "data_creazione_prodotto": TODAY.isoformat(),
            "giacenza_negozio": 0, "giacenza_vending": 0, "lotto_ordine": 1,
        }],
    }
    sales = [
        {"codice": "OLD", "data": (TODAY - timedelta(days=89)).isoformat(),
         "canale": "NEGOZIO", "quantita": 1},
        {"codice": "NEW", "data": TODAY.isoformat(),
         "canale": "NEGOZIO", "quantita": 10},
    ]
    row = compare_policies(active, sales)["rows"][0]
    assert row["giorni_storico_osservabile"] == 1
    assert row["qualita_previsione"] == "STORICO INSUFFICIENTE"
    assert row["quantita_calcolata_3_1"] > 0
    assert row["quantita_suggerita"] == 0


def test_fixed_supplier_review_interval_extends_protection_when_longer_than_target():
    active = {
        "planning_day": TODAY.isoformat(),
        "parametri": {"AUTO_ORDER_LEAD_TIME_GG": 2, "AUTO_ORDER_REVIEW_PERIOD_GG": 7,
                     "GIORNI_COPERTURA_TARGET": 14},
        "righe": [], "esclusi": [{"codice": "P", "giacenza_negozio": 1,
                                  "giacenza_vending": 0, "lotto_ordine": 1}],
    }
    sales = [{"codice": "P", "data": (TODAY - timedelta(days=day)).isoformat(),
              "canale": "NEGOZIO", "quantita": 1} for day in range(90)]
    short = compare_policies(active, sales)
    extended = compare_policies({**active, "parametri": {
        **active["parametri"], "AUTO_ORDER_REVIEW_PERIOD_GG": 28}}, sales)
    assert short["coverage_days_after_delivery"] == 14
    assert extended["coverage_days_after_delivery"] == 28
    assert extended["rows"][0]["quantita_suggerita"] > short["rows"][0]["quantita_suggerita"]


def test_pending_delivery_stockout_is_urgent_even_when_order_quantity_is_zero():
    receipt_day = TODAY + timedelta(days=7)
    active = {
        "planning_day": TODAY.isoformat(),
        "parametri": {"AUTO_ORDER_LEAD_TIME_GG": 7, "AUTO_ORDER_REVIEW_PERIOD_GG": 7,
                     "GIORNI_COPERTURA_TARGET": 7},
        "righe": [], "esclusi": [{
            "codice": "P", "giacenza_negozio": 2, "giacenza_vending": 0,
            "lotto_ordine": 1,
            "ricezioni_previste": [{"data": receipt_day.isoformat(), "quantita": 30}],
        }],
    }
    sales = [{"codice": "P", "data": (TODAY - timedelta(days=day)).isoformat(),
              "canale": "NEGOZIO", "quantita": 1} for day in range(90)]
    result = compare_policies(active, sales)
    row = result["rows"][0]
    assert row["quantita_suggerita"] == 0
    assert row["data_rischio_esaurimento"] < receipt_day.isoformat()
    assert row["rischio_prima_arrivo_pendente"] is True
    assert row["ordine_ordinario_troppo_tardi"] is True
    assert row["stato"] == "CONTROLLO URGENTE"
    assert "Contattare il fornitore" in row["motivazione"]
    assert result["summary"]["urgent_pending_delivery_risk"] == 1
    earlier_ordinary = compare_policies({**active, "parametri": {
        **active["parametri"], "AUTO_ORDER_LEAD_TIME_GG": 2,
    }}, sales)["rows"][0]
    assert earlier_ordinary["rischio_prima_arrivo_pendente"] is True
    assert earlier_ordinary["ordine_ordinario_troppo_tardi"] is False


def test_ridge_training_uses_only_prior_days_and_requires_explicit_promotion():
    history = [2 + (day % 7 == 0) for day in range(90)]
    first = ridge_regression(history)
    assert first >= 0
    assert ridge_regression(history) == first
    assert ridge_regression(history + [100]) != first
    shadow = choose_forecast(history)
    assert "RIDGE REGOLARIZZATA" in shadow["backtest"]
    assert shadow["model"] != "RIDGE REGOLARIZZATA"


def test_ml_promotion_requires_aggregate_backtest_on_enough_series():
    series = {"P1": {"NEGOZIO": [2] * 90, "VENDING": [0] * 90}}
    result = ml_backtest_gate(series, {"P1": {"issues": []}})
    assert result["origins"] == 28
    assert result["series"] == 1
    assert result["favorable"] is False


def plan(**changes):
    values = dict(today=TODAY, shop_stock=10, vending_stock=0,
                  demand_shop=0, demand_vending=0,
                  receipts=[], minimum_shop=60, lead_days=2, review_days=12,
                  lot=10, safety_factor=1.15)
    values.update(changes)
    return plan_inventory(**values)


def test_integrative_order_and_prevention_of_duplicate():
    receipt = [{"data": "2026-11-12", "quantita": 20}]
    result = plan(receipts=receipt)
    assert result["inventory_position"] == 30
    assert result["net_requirement"] == result["order_quantity"] == 30
    sufficient = plan(receipts=[{"data": "2026-11-12", "quantita": 50}])
    assert sufficient["order_quantity"] == 0


def test_late_delivery_does_not_count_as_today_stock_or_prevent_early_warning():
    result = plan(shop_stock=10, minimum_shop=0, demand_shop=4,
                  receipts=[{"data": "2026-11-16", "quantita": 20}],
                  lead_days=5, review_days=7)
    assert result["predicted_stockout_date"] == "2026-11-13"
    assert result["stockout_before_supplier_delivery"] is True
    assert result["next_delivery_date"] == "2026-11-16"
    assert result["order_quantity"] > 0


def test_vending_refill_is_internal_and_cannot_be_double_allocated():
    refill = plan(shop_stock=100, vending_stock=0, minimum_shop=0,
                  demand_vending=2, lead_days=2, review_days=12)
    assert refill["planned_vending_transfer"] == 28
    assert refill["order_quantity"] == 0
    assert refill["inventory_position"] == 100
    bank_empty = plan(shop_stock=0, vending_stock=100, minimum_shop=0,
                      demand_shop=2, lead_days=2, review_days=12)
    assert bank_empty["planned_vending_transfer"] == 0
    assert bank_empty["order_quantity"] >= 30


def test_lot_safety_and_legacy_lead_zero():
    result = plan(shop_stock=0, minimum_shop=0, demand_shop=1,
                  lead_days=0, review_days=14, lot=7)
    assert result["safety_stock"] == 3
    assert result["order_up_to_level"] == 17
    assert result["order_quantity"] == 21
    assert result["supplier_delivery_date"] is None
    assert result["stockout_before_supplier_delivery"] is None
    with pytest.raises(ValueError):
        plan(lot=0)
    with pytest.raises(ValueError):
        plan(lot=2.5)


def test_native_csv_duplicate_and_rome_dates():
    documents = [
        {"codice": "P", "data": "2026-10-25T00:30:00+02:00", "canale": "VENDING",
         "sorgente": "CSV_VENDING", "csv_event_key": "event-1", "quantita": 2},
        {"codice": "P", "data": "2026-10-24T22:30:00Z", "canale": "VENDING",
         "sorgente": "CSV_VENDING", "csv_event_key": "event-1", "quantita": 2},
        {"codice": "P", "data": "25/10/2026", "canale": "NEGOZIO",
         "sorgente": "MANUALE", "quantita": 3},
    ]
    series, evidence = native_daily_series(documents, TODAY, 30)
    assert sum(series["P"]["VENDING"]) == 2
    assert sum(series["P"]["NEGOZIO"]) == 3
    assert evidence["P"]["issues"] == ["CSV_EVENT_KEY_DUPLICATO"]


def test_native_sale_id_duplicate_is_not_counted_twice_and_csv_without_key_is_ambiguous():
    documents = [
        {"id": "sale-1", "codice": "P", "data": "2026-11-10", "canale": "NEGOZIO",
         "quantita": 3},
        {"id": "sale-1", "codice": "P", "data": "2026-11-10", "canale": "NEGOZIO",
         "quantita": 3},
        {"codice": "Q", "data": "2026-11-10", "canale": "VENDING",
         "sorgente": "CSV_VENDING", "quantita": 2},
    ]
    series, evidence = native_daily_series(documents, TODAY, 30)
    assert sum(series["P"]["NEGOZIO"]) == 3
    assert "ID_VENDITA_DUPLICATO" in evidence["P"]["issues"]
    assert "CSV_SENZA_EVENT_KEY" in evidence["Q"]["issues"]


def test_rotation_classes_and_no_invented_new_product_demand():
    assert rotation_class([0] * 30, created_recently=True) == "NUOVO PRODOTTO"
    assert rotation_class([0] * 30) == "SENZA DOMANDA OSSERVATA"
    assert rotation_class([1] + [0] * 29) == "SLOW MOVER"
    assert rotation_class([2, 2, 2] + [0] * 27) == "DOMANDA INTERMITTENTE"
    assert rotation_class([1] * 5 + [0] * 25) == "NORMAL MOVER"
    assert rotation_class([1] * 10 + [0] * 20) == "FAST MOVER"
    forecast = choose_forecast([0] * 90, created_recently=True)
    assert forecast["daily"] == 0
    assert forecast["model"] == "STORICO INSUFFICIENTE"


def test_backtest_uses_only_past_and_avoids_zero_denominator(monkeypatch):
    history = [0] * 60 + [1] * 30
    scores = rolling_backtest(history)
    assert scores["BASELINE 10/30"]["origins"] == 28
    assert scores["BASELINE 10/30"]["wape"] is not None
    zero = rolling_backtest([0] * 90)
    assert all(score["wape"] is None for score in zero.values())
    seen = []
    monkeypatch.setattr("backend.forecasting.model_selection.MODELS",
                        {"PROBE": lambda prefix: (seen.append(tuple(prefix)) or 0)})
    rolling_backtest(history, origins=28)
    assert seen == [tuple(history[:index]) for index in range(62, 90)]


def test_comparison_is_read_only_and_legacy_history_is_not_an_input():
    active = {"planning_day": TODAY.isoformat(), "finestra_breve_gg": 10,
              "finestra_lunga_gg": 30, "peso_breve": .7, "fattore_sicurezza": 1.15,
              "parametri": {"GIORNI_COPERTURA_TARGET": 14},
              "righe": [], "esclusi": [{"codice": "P", "descrizione": "P", "categoria": "ACCESSORI",
                  "giacenza_negozio": 0, "giacenza_vending": 0,
                  "scorta_minima_negozio_auto_order": 0, "lotto_ordine": 1,
                  "prezzo": 3, "qta_da_ordinare": 0}]}
    native = [{"codice": "P", "data": (TODAY - timedelta(days=day)).isoformat(),
               "canale": "NEGOZIO", "sorgente": "MANUALE", "quantita": 1}
              for day in range(30)]
    before = compare_policies(active, native)
    assert before["rows"][0]["quantita_calcolata_3_1"] > 0
    assert before["rows"][0]["quantita_ordinabile_3_1"] == 0
    assert "STORICO INSUFFICIENTE" in before["rows"][0]["motivi_blocco_3_1"]
    assert before["rows"][0]["domanda_prevista_gg"] > 0
    assert active["esclusi"][0]["qta_da_ordinare"] == 0
    assert compare_policies(active, native) == before


def test_policy_comparison_projects_each_quantity_on_the_same_inventory():
    active = {"planning_day": TODAY.isoformat(), "finestra_breve_gg": 10,
              "finestra_lunga_gg": 30, "peso_breve": .7, "fattore_sicurezza": 1.15,
              "parametri": {"AUTO_ORDER_LEAD_TIME_GG": 2,
                           "AUTO_ORDER_REVIEW_PERIOD_GG": 12},
              "righe": [], "esclusi": [{"codice": "P", "descrizione": "P",
                  "categoria": "ACCESSORI", "giacenza_negozio": 5,
                  "giacenza_vending": 0, "lotto_ordine": 1, "qta_da_ordinare": 0}]}
    native = [{"codice": "P", "data": (TODAY - timedelta(days=day)).isoformat(),
               "canale": "NEGOZIO", "quantita": 1}
              for day in range(90)]
    result = compare_policies(active, native)
    row = result["rows"][0]
    assert row["quantita_suggerita"] > 0
    assert row["simulazione_3"]["ending_stock"] > row["simulazione_2"]["ending_stock"]
    assert result["summary"]["forecast_errors_by_class"]["FAST MOVER"]["products"] == 1


def test_invalid_product_lot_suspends_only_that_product():
    active = {"planning_day": TODAY.isoformat(), "parametri": {}, "righe": [],
              "esclusi": [{"codice": "P", "descrizione": "P", "lotto_ordine": 2.5,
                           "giacenza_negozio": 0, "giacenza_vending": 0,
                           "scorta_minima_negozio_auto_order": 10}]}
    row = compare_policies(active, [])["rows"][0]
    assert row["quantita_suggerita"] == 0
    assert "LOTTO_NON_VALIDO" in row["anomalie"]



def test_live_snapshot_does_not_resubtract_full_day_today():
    result = plan(shop_stock=10, minimum_shop=0, demand_shop=4,
                  receipts=[], lead_days=5, review_days=7)
    assert result["forecast_first_full_day"] == "2026-11-11"
    assert result["predicted_stockout_date"] == "2026-11-13"
    assert result["intraday_demand_not_modelled"] is True
    assert result["expected_inventory_at_horizon"] >= 0


def test_vending_can_be_refilled_again_after_supplier_delivery():
    result = plan(shop_stock=0, vending_stock=1, minimum_shop=0,
                  demand_vending=2, lead_days=2, review_days=5,
                  receipts=[{"data": "2026-11-12", "quantita": 20}],
                  vending_capacity=5)
    schedule = result["vending_transfer_schedule"]
    assert len(schedule) >= 2
    assert schedule[0]["data"] == "2026-11-12"
    assert schedule[0]["quantita"] == 5
    assert sum(item["quantita"] for item in schedule) == result["planned_vending_transfer"]
    assert max(item["quantita"] for item in schedule) <= 5
    assert result["vending_capacity_known"] is True
    # The missing vending sale on 11 November is a lost sale, never a
    # fictitious negative inventory to be carried into the next delivery.
    assert result["vending_stockout_date"] == "2026-11-11"


def test_incremental_native_sales_match_batch_aggregation():
    native = [
        {"id": "one", "codice": "P", "data": "2026-11-09", "canale": "NEGOZIO",
         "quantita": 4},
        {"id": "two", "codice": "P", "data": "2026-11-10", "canale": "VENDING",
         "sorgente": "CSV_VENDING", "csv_event_key": "csv-1", "quantita": 2},
        {"id": "two", "codice": "P", "data": "2026-11-10", "canale": "VENDING",
         "sorgente": "CSV_VENDING", "csv_event_key": "csv-1", "quantita": 2},
    ]
    collector = NativeSalesAccumulator(TODAY, 90)
    for event in native:
        collector.add(event)
    old_series, old_evidence = native_daily_series(native, TODAY, 90)
    new_series, new_evidence = collector.finish()
    assert new_series == old_series
    assert new_evidence == old_evidence
    assert collector.first_observed == date(2026, 11, 9)


def test_streamed_vs_materialized_comparison_agree():
    active = {
        "planning_day": TODAY.isoformat(),
        "finestra_breve_gg": 10, "finestra_lunga_gg": 30,
        "peso_breve": .7, "fattore_sicurezza": 1.15,
        "parametri": {"AUTO_ORDER_LEAD_TIME_GG": 3,
                      "AUTO_ORDER_REVIEW_PERIOD_GG": 10},
        "righe": [], "esclusi": [
            {"codice": "P", "descrizione": "P",
             "giacenza_negozio": 5, "giacenza_vending": 0,
             "lotto_ordine": 1, "qta_da_ordinare": 0}
        ],
    }
    native = [
        {"id": str(i), "codice": "P",
         "data": (TODAY - timedelta(days=i)).isoformat(),
         "canale": "NEGOZIO", "quantita": 1}
        for i in range(90)
    ]
    collector = NativeSalesAccumulator(TODAY, 90)
    for event in native:
        collector.add(event)
    assert compare_policies(active, collector) == compare_policies(active, native)


def test_vending_capacity_limits_refills_without_discarding_existing_overstock():
    refill = plan(shop_stock=100, vending_stock=0, minimum_shop=0,
                  demand_vending=2, lead_days=2, review_days=12,
                  vending_capacity=5)
    assert refill["vending_transfer_schedule"][0]["quantita"] == 5
    assert len(refill["vending_transfer_schedule"]) > 1
    assert refill["planned_vending_transfer"] == 28
    overstock = plan(shop_stock=100, vending_stock=8, minimum_shop=0,
                     demand_shop=0, demand_vending=1, lead_days=2, review_days=12,
                     vending_capacity=5)
    assert overstock['inventory_position'] == 108
    assert overstock['vending_transfer_schedule'][0]['data'] == (TODAY + timedelta(days=5)).isoformat()
    stock = 8
    transfers = {r['data']: r['quantita'] for r in overstock['vending_transfer_schedule']}
    for offset in range(15):
        amount = transfers.get((TODAY + timedelta(days=offset)).isoformat(), 0)
        if amount:
            assert stock + amount <= 5
        stock += amount
        if offset:
            stock = max(0, stock - 1)

    active = {
        "planning_day": TODAY.isoformat(), "parametri": {},
        "righe": [], "esclusi": [
            {"codice": "P", "descrizione": "P", "giacenza_negozio": 10,
             "giacenza_vending": 6, "vending_capacity": 5,
             "lotto_ordine": 1, "qta_da_ordinare": 0}
        ],
    }
    row = compare_policies(active, [])["rows"][0]
    assert "CAPACITA_VENDING_INCOERENTE" not in row["anomalie"]
    assert row["giacenza_vending"] == 6
    assert row["quantita_suggerita"] == 0
    for invalid in (-1, 2.5, True):
        active['esclusi'][0]['vending_capacity'] = invalid
        assert 'CAPACITA_VENDING_INCOERENTE' in compare_policies(active, [])['rows'][0]['anomalie']
        with pytest.raises(ValueError):
            plan(vending_capacity=invalid)



def test_incremental_history_no_50000_event_cutoff():
    """Exceed the previous HTTP cap without accumulating raw event documents."""
    collector = NativeSalesAccumulator(TODAY, 90)
    for index in range(50001):
        collector.add({
            "id": f"sale-{index}", "codice": "P",
            "data": TODAY.isoformat(), "canale": "NEGOZIO", "quantita": 1,
        })
    series, evidence = collector.finish()
    assert sum(series["P"]["NEGOZIO"]) == 50001
    assert evidence["P"]["issues"] == []


def test_missing_vending_capacity_blocks_shadow_order():
    active = {
        "planning_day": TODAY.isoformat(), "parametri": {},
        "finestra_breve_gg": 10, "finestra_lunga_gg": 30,
        "righe": [], "esclusi": [
            {"codice": "P", "descrizione": "P", "giacenza_negozio": 20,
             "giacenza_vending": 0, "lotto_ordine": 1,
             "qta_da_ordinare": 0}
        ],
    }
    native = [{
        "id": f"vending-{day}", "codice": "P",
        "data": (TODAY - timedelta(days=day)).isoformat(),
        "canale": "VENDING", "sorgente": "CSV_VENDING",
        "csv_event_key": f"event-{day}", "quantita": 2,
    } for day in range(30)]
    row = compare_policies(active, native)["rows"][0]
    assert "CAPACITA_VENDING_NON_VERIFICATA" in row["anomalie"]
    assert row["quantita_suggerita"] == 0


def test_comparison_separates_mathematical_need_from_csv_quality_block():
    active = {
        "planning_day": TODAY.isoformat(), "parametri": {},
        "righe": [], "esclusi": [{
            "codice": "P", "descrizione": "P", "giacenza_negozio": 0,
            "giacenza_vending": 0, "vending_capacity": 10,
            "lotto_ordine": 10, "qta_da_ordinare": 70,
        }],
    }
    native = [{
        "id": f"shop-{day}", "codice": "P",
        "data": (TODAY - timedelta(days=day)).isoformat(),
        "canale": "NEGOZIO", "sorgente": "MANUALE", "quantita": 1,
    } for day in range(90)]
    native.append({
        "id": "old-csv", "codice": "P", "data": TODAY.isoformat(),
        "canale": "VENDING", "sorgente": "CSV_VENDING", "quantita": 1,
    })
    comparison = compare_policies(active, native)
    row = comparison["rows"][0]
    assert row["quantita_calcolata_3_1"] > 0
    assert row["quantita_ordinabile_3_1"] == row["quantita_suggerita"] == 0
    assert row["motivi_blocco_3_1"] == ["CSV_SENZA_EVENT_KEY"]
    assert comparison["summary"]["pieces_3_calculated"] == row["quantita_calcolata_3_1"]
    assert comparison["summary"]["pieces_3_blocked"] == row["quantita_calcolata_3_1"]
    assert comparison["summary"]["products_3_blocked"] == 1



def test_3_1_planner_respects_global_vending_shop_reserve():
    active = {
        "planning_day": TODAY.isoformat(), "parametri": {},
        "finestra_breve_gg": 10, "finestra_lunga_gg": 30,
        "righe": [], "esclusi": [
            {"codice": "P", "descrizione": "P",
             "giacenza_negozio": 2, "giacenza_vending": 0,
             "vending_capacity": 5, "scorta_riservata": 2,
             "scorta_minima_negozio_auto_order": 0,
             "lotto_ordine": 1, "qta_da_ordinare": 0}
        ],
    }
    native = [{
        "id": f"vending-{day}", "codice": "P",
        "data": (TODAY - timedelta(days=day)).isoformat(),
        "canale": "VENDING", "sorgente": "CSV_VENDING",
        "csv_event_key": f"csv-{day}", "quantita": 2
    } for day in range(30)]
    row = compare_policies(active, native)["rows"][0]
    assert row["planned_vending_transfer"] == 0
    assert row["vending_stockout_date"] is not None
