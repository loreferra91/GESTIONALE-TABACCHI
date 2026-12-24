"""Pure, availability-aware daily demand forecasts for offline order scenarios.

Sales on an out-of-stock day are a lower bound, not a full demand observation.
Current inventory never enters the demand estimate; it belongs to the separate
inventory simulation. Unknown historic availability remains explicitly reported.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta


MODEL = "SHRUNK_WEEKDAY_RECENT_RATE_V1"
AVAILABILITY = frozenset({"in_stock", "out_of_stock", "unknown"})


def _validate_series(sales: list[int], availability: list[str] | None) -> list[str]:
    if not isinstance(sales, list) or not sales or len(sales) > 365:
        raise ValueError("Sales history must contain 1-365 daily values")
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in sales):
        raise ValueError("Daily sales must be nonnegative integers")
    if availability is None:
        return ["unknown"] * len(sales)
    if not isinstance(availability, list) or len(availability) != len(sales):
        raise ValueError("Availability must match daily sales history")
    if any(label not in AVAILABILITY for label in availability):
        raise ValueError("Unknown availability label")
    return availability[:]


def _window_rate(sales: list[int], labels: list[str], window: int) -> tuple[float, int]:
    observed = [(value, label) for value, label in zip(sales[-window:], labels[-window:])
                if label != "out_of_stock"]
    return ((sum(value for value, _ in observed) / len(observed)) if observed else 0.0,
            len(observed))


def _channel(sales: list[int], labels: list[str], history_end: date,
             forecast_start: date, days: int) -> tuple[list[float], dict]:
    observed_days = sum(label != "out_of_stock" for label in labels)
    if not observed_days:
        raise ValueError("Demand cannot be estimated from stockout-only history")

    available_windows = []
    for window, weight, minimum in ((7, .45, 3), (28, .35, 7), (56, .20, 14)):
        rate, count = _window_rate(sales, labels, window)
        if count >= min(minimum, len(sales)):
            available_windows.append((rate, weight))
    if available_windows:
        weight_sum = sum(weight for _, weight in available_windows)
        recent_rate = sum(rate * weight for rate, weight in available_windows) / weight_sum
    else:
        recent_rate = sum(value for value, label in zip(sales, labels)
                          if label != "out_of_stock") / observed_days

    month_rate, month_count = _window_rate(sales, labels, 28)
    if month_count >= 7 and month_rate > 0:
        # A few unusually busy days must not multiply a small item's forecast.
        recent_rate = min(max(recent_rate, month_rate * .6), month_rate * 1.4)

    tail_start = max(0, len(sales) - 56)
    weekday_sum = [0] * 7
    weekday_count = [0] * 7
    for index in range(tail_start, len(sales)):
        if labels[index] == "out_of_stock":
            continue
        weekday = (history_end - timedelta(days=len(sales) - index - 1)).weekday()
        weekday_sum[weekday] += sales[index]
        weekday_count[weekday] += 1
    eligible_sales = sum(weekday_sum)
    use_weekday = sum(weekday_count) >= 28 and eligible_sales >= 14 and all(weekday_count)
    factors = [1.0] * 7
    if use_weekday:
        mean = eligible_sales / sum(weekday_count)
        # Four virtual observations per weekday shrink noisy 8-week patterns.
        raw = [(weekday_sum[day] + 4 * mean) / (weekday_count[day] + 4) / mean
               for day in range(7)]
        raw = [min(1.35, max(.65, value)) for value in raw]
        normalization = sum(raw) / 7
        factors = [value / normalization for value in raw]

    projected = [round(recent_rate * factors[(forecast_start + timedelta(days=offset)).weekday()], 6)
                 for offset in range(days)]
    uncertain = sum(label == "unknown" for label in labels)
    censored = sum(label == "out_of_stock" for label in labels)
    quality = ("SPARSE" if sum(sales[-28:]) < 10 else
               "AVAILABILITY_UNVERIFIED" if uncertain else "OBSERVED")
    return projected, {
        "quality": quality,
        "observed_days": observed_days,
        "known_in_stock_days": sum(label == "in_stock" for label in labels),
        "unknown_availability_days": uncertain,
        "censored_stockout_days": censored,
        "weekday_pattern_used": use_weekday,
        "estimated_daily_mean": round(recent_rate, 6),
        "observed_sales_lower_bound": sum(sales),
    }


def forecast_daily_demand(*, history_end: date, shop_sales: list[int],
                          vending_sales: list[int], days: int = 30,
                          shop_availability: list[str] | None = None,
                          vending_availability: list[str] | None = None,
                          forecast_start: date | None = None) -> dict:
    """Forecast daily shop/vending demand from sales ending on ``history_end``.

    ``out_of_stock`` days are censored and excluded from rate/weekday fitting.
    ``unknown`` days retain their observed sales but lower forecast confidence;
    the function never claims to reconstruct unseen lost sales. Output has a
    daily path and cumulative totals for applicable 7/14/30-day horizons.
    """
    if not isinstance(history_end, date) or isinstance(history_end, datetime):
        raise ValueError("history_end must be a commercial date")
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 30:
        raise ValueError("days must be an integer from 1 to 30")
    forecast_start = forecast_start or history_end + timedelta(days=1)
    if not isinstance(forecast_start, date) or isinstance(forecast_start, datetime):
        raise ValueError("forecast_start must be a commercial date")
    if not 1 <= (forecast_start - history_end).days <= 2:
        raise ValueError("Forecast must start one or two days after history ends")
    if not isinstance(shop_sales, list) or not isinstance(vending_sales, list):
        raise ValueError("Sales history must be a daily list")
    if len(shop_sales) != len(vending_sales):
        raise ValueError("Shop and vending sales must cover the same dates")
    shop_labels = _validate_series(shop_sales, shop_availability)
    vending_labels = _validate_series(vending_sales, vending_availability)
    shop, shop_quality = _channel(shop_sales, shop_labels, history_end, forecast_start, days)
    vending, vending_quality = _channel(vending_sales, vending_labels, history_end, forecast_start, days)
    daily = [{"date": (forecast_start + timedelta(days=index)).isoformat(),
              "shop": shop[index], "vending": vending[index],
              "total": round(shop[index] + vending[index], 6)}
             for index in range(days)]
    totals = {}
    for horizon in sorted({days, 7, 14, 30}):
        if horizon > days:
            continue
        shop_total = round(sum(shop[:horizon]), 6)
        vending_total = round(sum(vending[:horizon]), 6)
        totals[str(horizon)] = {"shop": shop_total, "vending": vending_total,
                                "total": round(shop_total + vending_total, 6)}
    return {"model": MODEL, "history_end": history_end.isoformat(),
            "forecast_start": forecast_start.isoformat(),
            "unmodelled_gap_days": (forecast_start - history_end).days - 1,
            "history_days": len(shop_sales), "days": days,
            "daily": daily, "totals": totals,
            "quality": {"shop": shop_quality, "vending": vending_quality},
            "operationally_validated": False}
