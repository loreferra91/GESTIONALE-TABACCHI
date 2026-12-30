"""Rolling-origin evaluation; every prediction sees only preceding days."""
from __future__ import annotations

from .demand_models import MODELS, baseline


def rotation_class(history: list[int], created_recently: bool = False) -> str:
    recent = history[-30:]
    total = sum(recent)
    if total <= 0:
        return "NUOVO PRODOTTO" if created_recently else "SENZA DOMANDA OSSERVATA"
    if total <= 2:
        return "SLOW MOVER"
    active = sum(value > 0 for value in recent)
    if active < 4:
        return "DOMANDA INTERMITTENTE"
    if total >= 8:
        return "FAST MOVER"
    return "NORMAL MOVER"


def recent_sales_acceleration(history: list[int]) -> dict:
    """Describe a material change in complete-day sales without predicting lost sales."""
    if len(history) < 28:
        return {"observable": False, "accelerating": False}
    recent = sum(history[-7:])
    previous = sum(history[-28:-7])
    recent_rate = recent / 7
    previous_rate = previous / 21
    accelerating = (
        recent >= 5 and recent_rate - previous_rate >= 0.5
        and (previous_rate == 0 or recent_rate >= previous_rate * 1.75)
    )
    return {"observable": True, "accelerating": accelerating,
            "last_7_days": recent, "previous_21_days": previous,
            "recent_daily_rate": round(recent_rate, 3),
            "previous_daily_rate": round(previous_rate, 3)}


def rolling_backtest(history: list[int], *, min_train: int = 30, origins: int = 28,
                     short: int = 10, long: int = 30, weight: float = .7) -> dict:
    end = len(history)
    first = max(min_train, end - origins)
    if end - first < 14:
        return {}
    actual = history[first:]
    denominator = sum(actual)
    result = {}
    for name, model in MODELS.items():
        predicted = [(baseline(history[:index], short, long, weight) if name == "BASELINE 10/30"
                      else model(history[:index])) for index in range(first, end)]
        errors = [forecast - observed for forecast, observed in zip(predicted, actual)]
        result[name] = {
            "mae": round(sum(abs(error) for error in errors) / len(errors), 4),
            "wape": round(sum(abs(error) for error in errors) / denominator, 4) if denominator else None,
            "bias": round(sum(errors) / len(errors), 4),
            "underestimate_rate": round(sum(error < 0 for error in errors) / len(errors), 4),
            "origins": len(errors),
        }
    return result


def ml_backtest_gate(series: dict, evidence: dict, *, short: int = 10,
                     long: int = 30, weight: float = .7) -> dict:
    """Require aggregate real-history improvement before ML can affect orders."""
    totals = {name: {"mae": 0.0, "underestimate_rate": 0.0}
              for name in ("BASELINE 10/30", "RIDGE REGOLARIZZATA")}
    origins = 0
    included = 0
    for code, channels in series.items():
        if (evidence.get(code) or {}).get("issues"):
            continue
        for channel in ("NEGOZIO", "VENDING"):
            history = channels.get(channel) or []
            if len(history) < 60 or sum(history[-30:]) < 10:
                continue
            scores = rolling_backtest(history, short=short, long=long, weight=weight)
            base, ml = scores.get("BASELINE 10/30"), scores.get("RIDGE REGOLARIZZATA")
            if not base or not ml or base["origins"] != ml["origins"]:
                continue
            count = base["origins"]
            origins += count
            included += 1
            for name, score in (("BASELINE 10/30", base), ("RIDGE REGOLARIZZATA", ml)):
                totals[name]["mae"] += score["mae"] * count
                totals[name]["underestimate_rate"] += score["underestimate_rate"] * count
    result = {name: {metric: round(value / origins, 4) if origins else None
                     for metric, value in values.items()}
              for name, values in totals.items()}
    favorable = (origins >= 100 and included >= 5 and
                 result["RIDGE REGOLARIZZATA"]["mae"] <=
                 .9 * result["BASELINE 10/30"]["mae"] and
                 result["RIDGE REGOLARIZZATA"]["underestimate_rate"] <=
                 result["BASELINE 10/30"]["underestimate_rate"])
    return {"favorable": favorable, "origins": origins, "series": included,
            "scores": result,
            "note": "Proxy di sottostima; gli esaurimenti reali richiedono giacenze storiche."}


def choose_forecast(history: list[int], *, short: int = 10, long: int = 30,
                    weight: float = .7, created_recently: bool = False,
                    allow_ml: bool = False) -> dict:
    category = rotation_class(history, created_recently)
    base = baseline(history, short, long, weight)
    if sum(history) <= 0:
        return {"daily": 0.0, "model": "STORICO INSUFFICIENTE", "class": category,
                "quality": "NESSUNA DOMANDA OSSERVATA", "backtest": {}}
    if len(history) < max(long, 60):
        return {"daily": base, "model": "BASELINE 10/30", "class": category,
                "quality": "STORICO INSUFFICIENTE", "backtest": {}}
    scores = rolling_backtest(history, short=short, long=long, weight=weight)
    base_score = scores.get("BASELINE 10/30")
    if not base_score or sum(history[-28:]) < 10:
        return {"daily": base, "model": "BASELINE 10/30", "class": category,
                "quality": "DOMANDA RARA O VALUTAZIONE LIMITATA", "backtest": scores}
    alternatives = [(name, score) for name, score in scores.items() if name != "BASELINE 10/30"
                    and (allow_ml or name != "RIDGE REGOLARIZZATA")
                    and score["mae"] <= base_score["mae"] * .90
                    and abs(score["bias"]) <= abs(base_score["bias"]) + .05
                    and score["underestimate_rate"] <= base_score["underestimate_rate"] + .05]
    if not alternatives:
        return {"daily": base, "model": "BASELINE 10/30", "class": category,
                "quality": "VALIDATA SU STORICO", "backtest": scores}
    name, _ = min(alternatives, key=lambda item: (item[1]["mae"], item[0]))
    return {"daily": MODELS[name](history), "model": name, "class": category,
            "quality": "PREVISIONE ADATTIVA", "backtest": scores}
