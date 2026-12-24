"""Assemble a read-only multi-horizon demand and stock preview.

This module does not compute or persist supplier order quantities. Forecast
sales and simulated unmet demand are different quantities and remain separate.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from .daily_projection import forecast_daily_demand
from .inventory_availability import product_availability
from .inventory_scenario import project_inventory_daily

try:
    from ..auto_order_planning import commercial_day
except ImportError:  # direct ASGI import from backend/
    from auto_order_planning import commercial_day


def build_fabbisogno_preview(*, active: dict, series: dict, evidence: dict,
                             columns: list[dict], movements: list[dict],
                             today: date, giorni: int) -> dict:
    if giorni not in (7, 14, 30):
        raise ValueError("Only 7, 14 and 30 day previews are supported")
    shop_movements = defaultdict(list)
    vending_movements = defaultdict(list)
    for movement in movements:
        if movement.get("location") == "NEGOZIO":
            shop_movements[str(movement.get("location_id") or "")].append(movement)
        elif movement.get("location") == "VENDING":
            vending_movements[str(movement.get("location_id") or "")].append(movement)
    columns_by_code = defaultdict(list)
    for column in columns:
        code, column_id = str(column.get("codice") or ""), str(column.get("id") or "")
        if code and column_id:
            columns_by_code[code].append(column_id)

    rows = []
    summary = {"products": 0, "demand_shop": 0.0, "demand_vending": 0.0,
               "demand_total": 0.0, "unmet_shop": 0.0,
               "unmet_vending": 0.0, "products_at_risk": 0}
    for source in [*(active.get("righe") or []), *(active.get("esclusi") or [])]:
        code = str(source.get("codice") or "")
        if not code:
            continue
        channel_series = series.get(code)
        # NativeSalesAccumulator ends today; today's sales are incomplete and
        # live stock already reflects them. Train on complete days through
        # yesterday and forecast full days beginning tomorrow.
        shop_sales = list((channel_series or {}).get("NEGOZIO") or [0] * 90)[:-1]
        vending_sales = list((channel_series or {}).get("VENDING") or [0] * 90)[:-1]
        if not shop_sales:
            shop_sales = [0]
        if not vending_sales:
            vending_sales = [0]
        history_days = min(len(shop_sales), len(vending_sales))
        shop_sales, vending_sales = shop_sales[-history_days:], vending_sales[-history_days:]
        shop_labels, vending_labels = product_availability(
            code=code, shop_movements=shop_movements.get(code, []),
            vending_movements=vending_movements,
            vending_column_ids=columns_by_code.get(code, []),
            history_end=today.fromordinal(today.toordinal() - 1), days=history_days,
        )
        forecast = forecast_daily_demand(
            history_end=today.fromordinal(today.toordinal() - 1),
            forecast_start=today.fromordinal(today.toordinal() + 1),
            shop_sales=shop_sales, vending_sales=vending_sales,
            shop_availability=shop_labels, vending_availability=vending_labels,
            days=giorni,
        )
        receipts = []
        excluded_receipts = 0
        for item in source.get("ricezioni_previste") or []:
            arrival = commercial_day(item.get("data"))
            quantity = item.get("quantita")
            if arrival and arrival > today and isinstance(quantity, int) and not isinstance(quantity, bool) and quantity > 0:
                receipts.append({"data": arrival.isoformat(), "quantita": quantity})
            else:
                excluded_receipts += 1
        stock_shop = max(0, int(source.get("giacenza_negozio") or 0))
        stock_vending = max(0, int(source.get("giacenza_vending") or 0))
        projection = project_inventory_daily(
            today=today, shop_stock=stock_shop, vending_stock=stock_vending,
            demand=forecast["daily"], receipts=receipts,
        )
        row_totals = projection["totals"]
        row = {
            "codice": code, "descrizione": source.get("descrizione") or code,
            "giacenza_negozio": stock_shop, "giacenza_vending": stock_vending,
            "ricezioni_previste": receipts,
            "quality": {channel: forecast["quality"][channel]["quality"]
                        for channel in ("shop", "vending")},
            "quality_detail": forecast["quality"],
            "availability_coverage": {
                "shop_known_days": sum(label != "unknown" for label in shop_labels),
                "vending_known_days": sum(label != "unknown" for label in vending_labels),
                "history_days": history_days,
            },
            "data_issues": sorted(set((evidence.get(code) or {}).get("issues") or [])),
            "excluded_receipts": excluded_receipts,
            "stock_anomaly": int(source.get("giacenza_negozio") or 0) < 0 or int(source.get("giacenza_vending") or 0) < 0,
            "totals": {key: row_totals[key] for key in (
                "demand_shop", "demand_vending", "demand_total", "unmet_shop", "unmet_vending")},
            "stockout_shop_date": projection["stockout_shop_date"],
            "stockout_vending_date": projection["stockout_vending_date"],
            "daily": projection["daily"],
        }
        rows.append(row)
        summary["products"] += 1
        summary["products_at_risk"] += bool(row["stockout_shop_date"] or row["stockout_vending_date"])
        for key in ("demand_shop", "demand_vending", "demand_total", "unmet_shop", "unmet_vending"):
            summary[key] += row_totals[key]
    rows.sort(key=lambda item: (-item["totals"]["unmet_shop"] - item["totals"]["unmet_vending"], item["codice"]))
    return {
        "mode": "SIMULAZIONE_SOLA_LETTURA", "planning_day": today.isoformat(),
        "giorni": giorni, "forecast_start": rows[0]["daily"][0]["date"] if rows else None,
        "forecast_end": rows[0]["daily"][-1]["date"] if rows else None,
        "model": forecast["model"] if rows else None,
        "operationally_validated": False,
        "summary": {key: round(value, 4) if isinstance(value, float) else value
                    for key, value in summary.items()},
        "rows": rows,
        "notes": [
            "Previsione sperimentale in sola lettura: non crea ordini né modifica il flag ML.",
            "Il fabbisogno previsto è domanda, mentre i pezzi scoperti dipendono dalla scorta corrente e dagli arrivi datati.",
            "La proiezione parte domani; non stima le vendite restanti di oggi.",
            "La fornitura entra nel calcolo all'inizio della data prevista; l'ora effettiva non è nota.",
            "Nessuna ricarica vending futura è presunta; le scorte di negozio e vending restano separate.",
            "La copertura storica della disponibilità deriva solo dal registro noto al sistema; import CSV tardivi possono lasciare giorni non verificabili.",
        ],
    }
