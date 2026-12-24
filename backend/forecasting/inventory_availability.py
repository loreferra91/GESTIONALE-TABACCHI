"""Conservative daily availability labels from the append-only stock ledger.

A missing movement is not evidence that stock existed. Only a continuous,
gap-free chain with a prior observed balance can label a complete day. Delayed
CSV sales make the interval between sale and import unknown retrospectively.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")


def _rome_day(value) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(ROME).date()


def location_availability(movements: list[dict], *, code: str,
                          history_end: date, days: int) -> list[str]:
    """Return in_stock/out_of_stock/unknown for one physical location.

    A day with any recorded movement cannot prove whole-day zero stock, so it
    is at most ``in_stock`` when a known opening balance and every recorded
    balance are positive. The first ledger day remains unknown.
    """
    start = history_end - timedelta(days=days - 1)
    by_day: dict[date, list[dict]] = defaultdict(list)
    uncertain: set[date] = set()
    for row in movements:
        recorded = _rome_day(row.get("recorded_at"))
        if recorded is None or recorded > history_end:
            continue
        by_day[recorded].append(row)
        if row.get("source") == "VENDITA_CSV":
            occurred = _rome_day(row.get("occurred_at"))
            if occurred is None:
                uncertain.add(recorded)
            elif occurred < recorded:
                for offset in range((recorded - occurred).days + 1):
                    uncertain.add(occurred + timedelta(days=offset))
    labels = []
    known_balance = None
    for offset in range(days):
        day = start + timedelta(days=offset)
        day_rows = sorted(by_day.get(day, []), key=lambda row: (
            str(row.get("recorded_at") or ""), str(row.get("id") or "")))
        opening = known_balance
        valid = True
        all_positive = opening is not None and opening > 0
        for row in day_rows:
            before, after = row.get("balance_before"), row.get("balance_after")
            if (row.get("code") != code or row.get("has_gap")
                or row.get("chain_status") not in {"STARTS_HERE", "CONTINUOUS"}
                or isinstance(before, bool) or not isinstance(before, int) or before < 0
                or isinstance(after, bool) or not isinstance(after, int) or after < 0
                or (known_balance is not None and before != known_balance)):
                valid = False
            known_balance = after if valid else None
            all_positive = all_positive and before > 0 and after > 0
        if day in uncertain or not valid or opening is None:
            labels.append("unknown")
        elif not day_rows and opening == 0:
            labels.append("out_of_stock")
        elif all_positive:
            labels.append("in_stock")
        else:
            labels.append("unknown")
    return labels


def product_availability(*, code: str, shop_movements: list[dict],
                         vending_movements: dict[str, list[dict]],
                         vending_column_ids: list[str], history_end: date,
                         days: int) -> tuple[list[str], list[str]]:
    shop = location_availability(shop_movements, code=code,
                                 history_end=history_end, days=days)
    columns = [location_availability(vending_movements.get(column_id, []), code=code,
                                     history_end=history_end, days=days)
               for column_id in vending_column_ids]
    vending = []
    for index in range(days):
        states = [column[index] for column in columns]
        vending.append(
            "in_stock" if "in_stock" in states else
            "out_of_stock" if states and all(state == "out_of_stock" for state in states) else
            "unknown"
        )
    return shop, vending
