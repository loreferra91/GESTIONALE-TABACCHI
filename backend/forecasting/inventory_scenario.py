"""Read-only daily inventory projection for a requested forecast horizon.

This never creates orders or stock movements. Receipts enter shop stock on
their scheduled date; their actual hour is unknown. Internal vending refills
are intentionally not assumed to have happened.
"""
from __future__ import annotations

from datetime import date, timedelta
import math

try:
    from ..auto_order_planning import commercial_day
except ImportError:  # direct ASGI import from backend/
    from auto_order_planning import commercial_day


def project_inventory_daily(*, today: date, shop_stock: int, vending_stock: int,
                            demand: list[dict], receipts: list[dict] | None = None) -> dict:
    """Project observed stock against daily demand, keeping unmet demand separate.

    ``demand`` dates must be consecutive full days beginning tomorrow. Negative
    projected stock is never carried forward as a fictitious backorder.
    """
    if not isinstance(today, date) or isinstance(today, bool):
        raise ValueError("Invalid planning date")
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0
           for value in (shop_stock, vending_stock)):
        raise ValueError("Invalid current stock")
    if not demand:
        raise ValueError("At least one forecast day is required")
    arrival_by_day: dict[date, int] = {}
    for receipt in receipts or []:
        day = commercial_day(receipt.get("data"))
        amount = receipt.get("quantita")
        if day is None or day <= today or isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("Invalid dated receipt")
        arrival_by_day[day] = arrival_by_day.get(day, 0) + amount

    shop = float(shop_stock)
    vending = float(vending_stock)
    stockout_shop_date = stockout_vending_date = None
    days = []
    totals = {key: 0.0 for key in (
        "demand_shop", "demand_vending", "demand_total",
        "unmet_shop", "unmet_vending", "receipts_shop",
    )}
    for offset, forecast in enumerate(demand, 1):
        day = today + timedelta(days=offset)
        if commercial_day(forecast.get("date")) != day:
            raise ValueError("Forecast dates must be consecutive from tomorrow")
        demand_shop = forecast.get("shop")
        demand_vending = forecast.get("vending")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or value < 0
               for value in (demand_shop, demand_vending)):
            raise ValueError("Invalid forecast demand")
        receipt_shop = arrival_by_day.get(day, 0)
        shop += receipt_shop
        unmet_shop = max(0.0, demand_shop - shop)
        unmet_vending = max(0.0, demand_vending - vending)
        shop = max(0.0, shop - demand_shop)
        vending = max(0.0, vending - demand_vending)
        if unmet_shop > 0 and stockout_shop_date is None:
            stockout_shop_date = day.isoformat()
        if unmet_vending > 0 and stockout_vending_date is None:
            stockout_vending_date = day.isoformat()
        item = {
            "date": day.isoformat(), "demand_shop": round(demand_shop, 4),
            "demand_vending": round(demand_vending, 4),
            "demand_total": round(demand_shop + demand_vending, 4),
            "receipt_shop": receipt_shop,
            "stock_shop_end": round(shop, 4),
            "stock_vending_end": round(vending, 4),
            "unmet_shop": round(unmet_shop, 4),
            "unmet_vending": round(unmet_vending, 4),
        }
        days.append(item)
        for key in totals:
            totals[key] += item[key if key != "receipts_shop" else "receipt_shop"]
    return {
        "daily": days,
        "totals": {key: round(value, 4) for key, value in totals.items()},
        "stockout_shop_date": stockout_shop_date,
        "stockout_vending_date": stockout_vending_date,
    }
