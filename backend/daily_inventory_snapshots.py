"""One observed stock reading per location and Italian business day.

These are observations at the first daily backup activity, not closing stock
or evidence of the exact supplier delivery time. One compact document per day
keeps Atlas storage small and a deterministic key makes retries safe.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any
from pymongo.errors import DuplicateKeyError


def _stock(value: Any) -> tuple[int | None, str]:
    if isinstance(value, bool):
        return None, "INVALID"
    try:
        amount = int(value)
    except (TypeError, ValueError):
        return None, "INVALID"
    if amount < 0 or value is None or float(value) != amount:
        return None, "INVALID"
    return amount, "OBSERVED"


async def capture_daily_inventory(db: Any, *, day: str, captured_at: datetime) -> dict:
    """Record first observed shop and vending-column balances for ``day``.

    A retry never changes the first complete reading of the day. Missing or
    invalid values are recorded as unknown, never as zero stock.
    """
    if captured_at.tzinfo is None:
        raise ValueError("capture timestamp must be timezone aware")
    captured = captured_at.isoformat()
    locations = [
        ("NEGOZIO", db.prodotti, "codice", "codice", "giacenza_negozio"),
        ("VENDING", db.vending, "id", "codice", "giacenza"),
    ]
    entries = []
    invalid = 0
    for location, collection, identity_field, code_field, stock_field in locations:
        cursor = collection.find({}, {"_id": 0, identity_field: 1, code_field: 1, stock_field: 1})
        async for row in cursor:
            identity = str(row.get(identity_field) or "").strip()
            code = str(row.get(code_field) or "").strip()
            if not identity or not code:
                continue
            stock, quality = _stock(row.get(stock_field))
            entries.append({"location": location, "location_id": identity,
                            "code": code, "stock": stock, "quality": quality,
                            "captured_at": captured})
            invalid += quality != "OBSERVED"
    document = {"id": day, "day": day,
                "captured_at": captured, "source": "FIRST_DAILY_ACTIVITY",
                "locations": entries, "entry_count": len(entries),
                "invalid_count": invalid}
    try:
        result = await db.daily_inventory_snapshots.update_one(
            {"id": day}, {"$setOnInsert": document}, upsert=True,
        )
        created = bool(result.upserted_id)
    except DuplicateKeyError:
        # Another process won the first-observation race; its reading stays.
        created = False
    return {"day": day, "seen": len(entries), "created": created,
            "invalid": invalid, "captured_at": captured}
