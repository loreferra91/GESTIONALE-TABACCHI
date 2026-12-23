"""Offline lab guards against choosing a model from its held-out results."""
from datetime import date, timedelta

from scripts.ml_forecast_lab import candidates, eligible_series, evaluate


def test_model_choice_is_unchanged_when_holdout_sales_change():
    models = candidates(7, 30, 1.0)
    histories = [[2 + (day % 7 == 0) for day in range(90)] for _ in range(5)]
    initial = evaluate(histories, models)
    changed = evaluate([history[:-14] + [10] * 14 for history in histories], models)
    assert initial["selected_on_validation"] == changed["selected_on_validation"]
    assert initial["validation"] == changed["validation"]


def test_research_gate_requires_improvement_and_enough_series():
    models = candidates(7, 30, 1.0)
    histories = [[1] * 90 for _ in range(4)]
    result = evaluate(histories, models)
    assert result["passes_research_threshold"] is False
    assert result["series"] == 4
    assert result["holdout"]["baseline"]["n"] == 56


def test_product_recreation_does_not_erase_earlier_sales():
    end = date(2026, 12, 22)
    collections = {
        "prodotti": [{"codice": "P", "created_at": (end - timedelta(days=40)).isoformat()}],
        "vendite": [
            {"id": "first", "codice": "P", "canale": "NEGOZIO", "quantita": 1,
             "data": (end - timedelta(days=80)).isoformat(), "sorgente": "MANUALE"},
            {"id": "second", "codice": "P", "canale": "NEGOZIO", "quantita": 10,
             "data": (end - timedelta(days=50)).isoformat(), "sorgente": "MANUALE"},
        ],
    }
    series, exclusions, _ = eligible_series(collections, end)
    assert len(series) == 1
    assert len(series[0]) == 81
    assert exclusions["quality_issue_series"] == 0
