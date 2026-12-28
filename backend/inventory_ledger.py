"""Append-only evidence for stock changes made by operational routes.

Existing stock remains authoritative at rollout. The first entry for a
location records its observed opening balance; it does not invent history.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException


def movement_id(source: str, source_id: str, location: str, location_id: str) -> str:
    return f"{source}:{source_id}:{location}:{location_id}"


async def append_movement(
    db: Any, *, source: str, source_id: str, location: str,
    location_id: str, code: str, delta: int, before: int,
    column: str | None = None, occurred_at: str | None = None,
    reverses: str | None = None, reason: str | None = None,
    operator: str | None = None, session: Any = None,
) -> dict:
    """Record one stock mutation within the caller's transaction.

    The caller must use a compare-and-swap stock update against ``before``.
    The deterministic ID rejects retries that would otherwise double count.
    """
    if not source or not source_id or not location_id or not code:
        raise ValueError("Movimento scorta senza riferimento")
    if location not in {"NEGOZIO", "VENDING"} or not isinstance(delta, int) or delta == 0:
        raise ValueError("Movimento scorta non valido")
    if not isinstance(before, int) or before < 0 or before + delta < 0:
        raise ValueError("Saldo scorta non valido")
    kwargs = {"session": session} if session is not None else {}
    last = await db.inventory_movements.find_one(
        {"location": location, "location_id": location_id},
        {"_id": 0, "balance_after": 1, "has_gap": 1},
        sort=[("recorded_at", -1), ("_id", -1)], **kwargs,
    )
    document = {
        "_id": movement_id(source, source_id, location, location_id),
        "id": movement_id(source, source_id, location, location_id),
        "source": source, "source_id": source_id,
        "location": location, "location_id": location_id,
        "column": column, "code": code, "delta": delta,
        "balance_before": before, "balance_after": before + delta,
        "occurred_at": occurred_at,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "reverses": reverses,
        "reason": reason,
        "operator": operator,
        "previous_balance_after": last.get("balance_after") if last else None,
        "chain_status": (
            "STARTS_HERE" if last is None else
            "CONTINUOUS" if last["balance_after"] == before else
            "UNRECORDED_CHANGE"
        ),
        "has_gap": bool(last and (last.get("has_gap") or last["balance_after"] != before)),
    }
    await db.inventory_movements.insert_one(document, **kwargs)
    return document


async def remove_movement(db: Any, document: dict | None) -> None:
    """Local-only compensation after a later operation fails without sessions."""
    if document:
        await db.inventory_movements.delete_one({"id": document["id"]})


async def verified_full_vending_refill(db: Any, *, location_id: str, code: str, capacity: int) -> dict | None:
    """Find a completed full refill followed only by continuous movements.

    Earlier ledger gaps remain recorded. A full column is a new stock anchor
    only when the refill completed and no later movement breaks its chain.
    """
    if capacity <= 0:
        return None
    anchor = await db.inventory_movements.find_one(
        {"location": "VENDING", "location_id": location_id, "code": code,
         "source": "RICARICA_COMPLETA", "balance_after": capacity},
        {"_id": 0, "id": 1, "source_id": 1, "recorded_at": 1, "balance_after": 1},
        sort=[("recorded_at", -1), ("_id", -1)],
    )
    if not anchor:
        return None
    operation = await db.vending_operations.find_one(
        {"idempotency_key": anchor.get("source_id"), "status": "completed",
         "operation": "RICARICA_COMPLETA"},
        {"_id": 1},
    )
    if not operation:
        return None
    cursor = db.inventory_movements.find(
        {"location": "VENDING", "location_id": location_id,
         "recorded_at": {"$gte": anchor["recorded_at"]}},
        {"_id": 0, "id": 1, "code": 1, "balance_before": 1,
         "balance_after": 1, "chain_status": 1},
    ).sort([("recorded_at", 1), ("_id", 1)])
    found = False
    balance = capacity
    async for movement in cursor:
        if not found:
            if movement.get("id") == anchor.get("id"):
                found = True
            continue
        if (movement.get("code") != code or movement.get("chain_status") != "CONTINUOUS"
                or movement.get("balance_before") != balance):
            return None
        balance = movement.get("balance_after")
    return anchor if found else None


async def reconcile_location(db: Any, *, location: str, location_id: str) -> dict:
    """Compare current stock with the newest recorded movement, without changing data."""
    if location == "VENDING":
        current = await db.vending.find_one({"id": location_id}, {"_id": 0, "id": 1, "colonna": 1, "codice": 1, "giacenza": 1, "capacita_max": 1})
        stock = int(current.get("giacenza", 0) or 0) if current else None
    elif location == "NEGOZIO":
        current = await db.prodotti.find_one({"codice": location_id}, {"_id": 0, "codice": 1, "giacenza_negozio": 1})
        stock = int(current.get("giacenza_negozio", 0) or 0) if current else None
    else:
        raise ValueError("Ubicazione non valida")
    newest = await db.inventory_movements.find_one(
        {"location": location, "location_id": location_id},
        {"_id": 0, "recorded_at": 1, "balance_after": 1, "chain_status": 1, "has_gap": 1, "code": 1},
        sort=[("recorded_at", -1), ("_id", -1)],
    )
    rebaseline = None
    if (location == "VENDING" and current and newest and newest.get("has_gap")
            and newest.get("code") == current.get("codice")
            and stock == newest.get("balance_after")):
        rebaseline = await verified_full_vending_refill(
            db, location_id=location_id, code=str(current.get("codice") or ""),
            capacity=int(current.get("capacita_max") or 0),
        )
    if not current:
        status = "UBICAZIONE_ASSENTE"
    elif location == "VENDING" and int(current.get("capacita_max") or 0) > 0 and stock > int(current["capacita_max"]):
        status = "OLTRE_CAPACITA"
    elif not newest:
        status = "STORICO_NON_AVVIATO"
    elif newest["code"] != current.get("codice"):
        status = "PRODOTTO_CAMBIATO"
    elif stock != newest["balance_after"]:
        status = "SALDO_DIVERGENTE"
    elif rebaseline:
        status = "COERENTE_DA_RICARICA_COMPLETA"
    elif newest.get("has_gap") or newest["chain_status"] == "UNRECORDED_CHANGE":
        status = "LACUNA_STORICA"
    else:
        status = "COERENTE"
    return {
        "location": location, "location_id": location_id,
        "column": current.get("colonna") if current else None,
        "code": current.get("codice") if current else newest.get("code") if newest else None,
        "stock": stock,
        "last_recorded_balance": newest.get("balance_after") if newest else None,
        "last_recorded_at": newest.get("recorded_at") if newest else None,
        "capacity": current.get("capacita_max") if current and location == "VENDING" else None,
        "status": status,
        "historical_gap_before_full_refill": bool(rebaseline),
        "full_refill_at": rebaseline.get("recorded_at") if rebaseline else None,
    }


def create_inventory_ledger_router(get_database):
    router = APIRouter()

    @router.get("/inventario/movimenti")
    async def inventory_movements(location: str, location_id: str, limit: int = 100):
        if location not in {"NEGOZIO", "VENDING"} or not location_id.strip():
            raise HTTPException(422, "Ubicazione non valida")
        if not 1 <= limit <= 500:
            raise HTTPException(422, "Limite non valido")
        db = get_database()
        rows = await db.inventory_movements.find(
            {"location": location, "location_id": location_id},
            {"_id": 0, "source": 1, "source_id": 1, "code": 1, "column": 1,
             "delta": 1, "balance_before": 1, "balance_after": 1,
             "recorded_at": 1, "occurred_at": 1, "reverses": 1,
             "chain_status": 1, "reason": 1, "operator": 1},
        ).sort([("recorded_at", -1), ("_id", -1)]).to_list(limit)
        return {"reconciliation": await reconcile_location(db, location=location, location_id=location_id), "movements": rows}

    return router
