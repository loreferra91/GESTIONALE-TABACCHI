"""Guarded Auto-Order 3.1 operational bridge.

Pure validation helpers. Never accept client-computed quantities/forecast as
authoritative; always rebuild the 3.1 comparison against live MongoDB.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from fastapi import HTTPException


POLICY_2 = "AUTO_ORDER_2"
POLICY_31 = "AUTO_ORDER_3_1"


def readiness(ao: dict, comparison: dict) -> dict:
    params = ao.get("parametri") or {}
    reasons = []
    if int(params.get("AUTO_ORDER_3_1_ENABLED") or 0) != 1:
        reasons.append("Attivare esplicitamente AUTO_ORDER_3_1_ENABLED=1 nei Parametri.")
    weekly_friday = int(params.get("AUTO_ORDER_WEEKLY_FRIDAY") or 0) == 1
    if not weekly_friday:
        if int(params.get("AUTO_ORDER_LEAD_TIME_GG") or 0) <= 0:
            reasons.append("Configurare il lead time reale del fornitore (giorni > 0).")
        if int(params.get("AUTO_ORDER_REVIEW_PERIOD_GG") or 0) <= 0:
            reasons.append("Configurare il periodo reale tra revisioni ordine (giorni > 0).")
    elif not comparison.get("delivery_schedule"):
        reasons.append("Calendario consegne del venerdì non disponibile.")
    if ao.get("data_quality") != "DATI_AFFIDABILI":
        reasons.append("Verificare la qualità delle vendite e delle forniture operative.")
    if int(comparison.get("native_history_days") or 0) < 60:
        reasons.append("Occorrono almeno 60 giorni di storico nativo osservabile.")
    # A per-product quality guard can suppress a 3.1 quantity while the global
    # 2.0 data-quality banner remains green. Do not make that incomplete draft
    # the default order when it would omit a needed or at-risk product.
    unverified_needs = [
        row for row in comparison.get("rows") or []
        if (
            int(row.get("quantita_2") or 0) > 0
            or float(row.get("fabbisogno_netto") or 0) > 0
            or bool(row.get("data_rischio_esaurimento"))
        )
        and (row.get("anomalie") or row.get("qualita_previsione") != "OSSERVABILE")
    ]
    if unverified_needs:
        examples = ", ".join(str(row.get("codice")) for row in unverified_needs[:3])
        reasons.append(
            f"{len(unverified_needs)} articoli con fabbisogno o rischio non certificabili in 3.1"
            f" (es. {examples}). Verificare le anomalie e usare Auto-Order 2.0 nel frattempo."
        )
    eligible = sum(
        1 for row in comparison.get("rows") or []
        if int(row.get("quantita_suggerita") or 0) > 0
        and row.get("qualita_previsione") == "OSSERVABILE"
        and not row.get("anomalie")
    )
    return {
        "operational_ready": not reasons,
        "operational_blockers": reasons,
        "unverified_needed_products": len(unverified_needs),
        "eligible_products": eligible,
        "active_policy": POLICY_31 if not reasons else POLICY_2,
    }


def policy_snapshot(ao: dict, comparison: dict) -> str:
    """Hash the fresh 2.0 inventory snapshot and forecast-affecting 3.1 data."""
    params = ao.get("parametri") or {}
    rows = sorted(({
        "codice": row.get("codice"),
        "quantita_suggerita": row.get("quantita_suggerita"),
        "qualita_previsione": row.get("qualita_previsione"),
        "anomalie": row.get("anomalie"),
        "domanda_prevista_gg": row.get("domanda_prevista_gg"),
        "giacenza_negozio": row.get("giacenza_negozio"),
        "giacenza_vending": row.get("giacenza_vending"),
        "ordini_pendenti": row.get("ordini_pendenti"),
        "ricezioni_previste": row.get("ricezioni_previste"),
        "vending_transfer_schedule": row.get("vending_transfer_schedule"),
        "vending_capacity_known": row.get("vending_capacity_known"),
        "lotto_ordine": row.get("lotto_ordine"),
        "metodo_negozio": row.get("metodo_negozio"),
        "metodo_vending": row.get("metodo_vending"),
    } for row in comparison.get("rows") or []), key=lambda row: str(row["codice"]))
    payload = {
        "policy": POLICY_31,
        "active_snapshot": ao["snapshot_key"],
        "enabled": int(params.get("AUTO_ORDER_3_1_ENABLED") or 0),
        "lead": int(params.get("AUTO_ORDER_LEAD_TIME_GG") or 0),
        "review": int(params.get("AUTO_ORDER_REVIEW_PERIOD_GG") or 0),
        "coverage_days_after_delivery": int(params.get("GIORNI_COPERTURA_TARGET") or 14),
        "ml_enabled": int(params.get("AUTO_ORDER_ML_ENABLED") or 0),
        "weekly_friday": int(params.get("AUTO_ORDER_WEEKLY_FRIDAY") or 0),
        "delivery_schedule": comparison.get("delivery_schedule"),
        "quality": ao.get("data_quality"),
        "history": comparison.get("native_history_days"),
        "legacy_vending_reconciliation": comparison.get("legacy_vending_reconciliation"),
        "rows": rows,
    }
    return "auto-order-3-1:" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def select_operational_rows(
    ao: dict,
    comparison: dict,
    requested: list,
    multiply_money: Callable[[Any, Any], float],
    allow_excess: bool = False,
) -> list[dict]:
    """Derive persisted order lines from live server data."""
    if not requested:
        raise HTTPException(422, "Selezionare almeno un articolo per l'ordine 3.1.")
    baseline = {row["codice"]: row for row in [*(ao.get("righe") or []), *(ao.get("esclusi") or [])]}
    proposals = {row["codice"]: row for row in comparison.get("rows") or []}
    seen = set()
    result = []
    for item in requested:
        code = str(item.codice).strip()
        if code in seen:
            raise HTTPException(422, f"Articolo duplicato nella selezione: {code}")
        seen.add(code)
        old = baseline.get(code)
        candidate = proposals.get(code)
        manual = bool(item.aggiunto_manualmente)
        if not old or (not candidate and not manual):
            raise HTTPException(422, f"Articolo non riconosciuto nella proposta 3.1: {code}")
        if (old.get("anomalia") or old.get("anomalie_riconciliazione")
            or old.get("anomalie_forniture") or int(old.get("quantita_senza_data") or 0)):
            raise HTTPException(409, f"Anomalie operative da risolvere per {code}")
        if candidate and (candidate.get("anomalie") or (not manual and candidate.get("qualita_previsione") != "OSSERVABILE")):
            raise HTTPException(409, f"Previsione 3.1 non certificabile per {code}")
        maximum = int(candidate.get("quantita_suggerita") or 0) if candidate else 0
        lot = int(old.get("lotto_ordine") or 1)
        quantity = int(item.quantita)
        if not (lot > 0 and quantity > 0 and quantity % lot == 0 and
                (manual or (maximum > 0 and (quantity <= maximum or allow_excess)))):
            raise HTTPException(422, f"Quantità 3.1 per {code} non valida (lotto {lot}, massimo {maximum})")
        if manual and int(old.get("quantita_in_arrivo") or 0) > 0:
            raise HTTPException(422, f"Fornitura già in arrivo per {code}: aggiunta manuale non disponibile")
        result.append({
            **old,
            "stato": "ORDINA ORA",
            "qta_da_ordinare": quantity,
            "totale": multiply_money(old.get("prezzo") or 0, quantity),
            "totale_costo_stimato": (
                multiply_money(old.get("costo_unitario_acquisto"), quantity)
                if old.get("costo_unitario_acquisto") is not None else None
            ),
            "motivo": (candidate or {}).get("motivazione") or "Aggiunto manualmente all'ordine 3.1",
            "policy_version": POLICY_31,
            "quantita_3_1_massima": maximum,
            "quantita_superiore_confermata": bool(not manual and quantity > maximum and allow_excess),
            "aggiunto_manualmente": manual,
            "modello_negozio": (candidate or {}).get("metodo_negozio"),
            "modello_vending": (candidate or {}).get("metodo_vending"),
        })
    return result
