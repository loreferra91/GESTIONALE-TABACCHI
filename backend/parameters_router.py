"""Parameter routes, bounds validation, and parameter lookup helpers."""
import math

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


class ParametroIn(BaseModel):
    valore: float


PARAM_BOUNDS = {
    # nome: (min_incl, max_excl, descrizione)
    "AGGIO_PCT": (0.0, 1.0, "0 ≤ AGGIO_PCT < 1"),
    "SOGLIA_ALLERT_PCT": (0.0, 1.0, "0 ≤ SOGLIA_ALLERT_PCT < 1"),
    "GIORNI_COPERTURA_MIN": (1.0, 365.0, "1 ≤ giorni ≤ 365"),
    "GIORNI_COPERTURA_TARGET": (1.0, 365.0, "1 ≤ giorni ≤ 365"),
    "AUTO_ORDER_ML_ENABLED": (0.0, 2.0, "0 = riferimento attuale; 1 = ML validato"),
    "AUTO_ORDER_FINESTRA_GG": (3.0, 31.0, "3 ≤ giorni ≤ 30"),
    "AUTO_ORDER_FINESTRA_BREVE_GG": (3.0, 31.0, "3 ≤ giorni ≤ 30"),
    "AUTO_ORDER_FINESTRA_LUNGA_GG": (7.0, 91.0, "7 ≤ giorni ≤ 90"),
    "AUTO_ORDER_PESO_BREVE": (0.0, 1.01, "0 ≤ peso ≤ 1"),
    "AUTO_ORDER_MIN_VENDUTO_BREVE": (0.0, 10000.0, "0 ≤ soglia"),
    "AUTO_ORDER_MIN_VENDUTO_LUNGO": (0.0, 10000.0, "0 ≤ soglia"),
    "AUTO_ORDER_FATTORE_SICUREZZA": (1.0, 5.0, "1 ≤ fattore < 5"),
    "AUTO_ORDER_LEAD_TIME_GG": (0.0, 366.0, "0 ≤ giorni ≤ 365"),
    "AUTO_ORDER_REVIEW_PERIOD_GG": (0.0, 366.0, "0 ≤ giorni ≤ 365"),
    "AUTO_ORDER_3_1_ENABLED": (0.0, 2.0, "0=disabilitato, 1=abilitato"),
    "AUTO_ORDER_WEEKLY_FRIDAY": (0.0, 2.0, "0=lead time fisso, 1=consegne venerdì con cutoff mercoledì ore 11"),
    "AUTO_ORDER_MAX_ETA_IMPORT_GG": (0.0, 366.0, "0 ≤ giorni ≤ 365"),
    "PERIODO_VENDUTI_GG": (1.0, 3650.0, "1 ≤ giorni ≤ 3650"),
    "SLOW_TARGET_FACTOR": (0.0, 5.0, "0 ≤ SLOW_TARGET_FACTOR ≤ 5"),
    "FATT_SETTIMANALE": (0.0, 10.0, "0 ≤ FATT_SETTIMANALE ≤ 10"),
    "GIORNI_STORICO_VEND": (1.0, 365.0, "1 ≤ giorni ≤ 365"),
    "GIORNI_SETTIMANA": (1.0, 31.0, "1 ≤ giorni ≤ 31"),
    "VENDITE_GIORNALIERE_MESE": (1.0, 100.0, "1 ≤ divisore ≤ 100"),
    "FAST_VENDUTO30_MIN": (0.0, 10000.0, "0 ≤ soglia"),
    "SLOW_VENDUTO30_MAX": (0.0, 10000.0, "0 ≤ soglia"),
    "SCORTA_MINIMA_NEGOZIO_VENDING": (0.0, 10000.0, "0 ≤ scorta minima"),
    "GIACENZA_INIZIALE_CONTANTI_VENDING": (0.0, 1000000.0, "0 ≤ giacenza iniziale < 1.000.000"),
    "LOTTO_SIGARETTE": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_SIGARI": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_SIGARETTI": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_FIUTO_E_MASTICO": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_TRINCIATI_PER_SIGARETTA": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_ALTRI_TABACCHI_DA_FUMO": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_INALAZIONE_SENZA_COMBUSTIONE": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_ELETTRONICHE": (1.0, 10000.0, "1 ≤ lotto"),
    "LOTTO_ACCESSORI": (1.0, 10000.0, "1 ≤ lotto"),
}


INTEGER_PARAMETERS = {
    "GIORNI_COPERTURA_MIN", "GIORNI_COPERTURA_TARGET",
    "AUTO_ORDER_FINESTRA_GG", "AUTO_ORDER_FINESTRA_BREVE_GG",
    "AUTO_ORDER_FINESTRA_LUNGA_GG", "AUTO_ORDER_LEAD_TIME_GG",
    "AUTO_ORDER_REVIEW_PERIOD_GG", "AUTO_ORDER_MAX_ETA_IMPORT_GG",
    "SCORTA_MINIMA_NEGOZIO_VENDING",
} | {name for name in PARAM_BOUNDS if name.startswith("LOTTO_")}

FLAG_PARAMETERS = {
    "AUTO_ORDER_3_1_ENABLED", "AUTO_ORDER_WEEKLY_FRIDAY", "AUTO_ORDER_ML_ENABLED",
}
AUTO_ORDER_PARAMETERS = {
    name for name in PARAM_BOUNDS
    if name.startswith("AUTO_ORDER_") or name.startswith("LOTTO_")
} | {"GIORNI_COPERTURA_MIN", "GIORNI_COPERTURA_TARGET", "SCORTA_MINIMA_NEGOZIO_VENDING"}
AUTO_ORDER_PARAMETERS |= {"FAST_VENDUTO30_MIN", "SLOW_VENDUTO30_MAX"}

# These are the defaults consumed by auto_order() when a document is absent.
AUTO_ORDER_PAIR_DEFAULTS = {
    "GIORNI_COPERTURA_MIN": 7.0,
    "GIORNI_COPERTURA_TARGET": 14.0,
    "AUTO_ORDER_FINESTRA_BREVE_GG": 10.0,
    "AUTO_ORDER_FINESTRA_LUNGA_GG": 30.0,
}


def validate_parameter_value(name: str, value: float) -> float:
    """Validate one stored/API/import value without silently rounding it."""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} deve essere un numero finito") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} deve essere un numero finito")
    bounds = PARAM_BOUNDS.get(name)
    if bounds is not None:
        lower, upper, message = bounds
        if not lower <= value < upper:
            raise ValueError(f"{name} fuori range consentito ({message}). Ricevuto: {value}")
    if name in INTEGER_PARAMETERS and not value.is_integer():
        raise ValueError(f"{name} deve essere un numero intero")
    if name == "AUTO_ORDER_PESO_BREVE" and value > 1:
        raise ValueError("AUTO_ORDER_PESO_BREVE deve essere tra 0 e 1")
    if name in FLAG_PARAMETERS and value not in (0, 1):
        raise ValueError(f"{name} deve essere 0 oppure 1")
    return value


def validate_parameter_set(params: dict, *, auto_order_only: bool = False) -> dict:
    """Validate a proposed configuration or a persisted Auto-Order snapshot."""
    checked = {}
    for name, value in params.items():
        if not auto_order_only or name in AUTO_ORDER_PARAMETERS:
            checked[name] = validate_parameter_value(name, value)
    effective = {**(AUTO_ORDER_PAIR_DEFAULTS if auto_order_only else {}), **checked}
    for lower_name, upper_name in (
        ("GIORNI_COPERTURA_MIN", "GIORNI_COPERTURA_TARGET"),
        ("AUTO_ORDER_FINESTRA_BREVE_GG", "AUTO_ORDER_FINESTRA_LUNGA_GG"),
    ):
        if lower_name in effective and upper_name in effective and effective[lower_name] > effective[upper_name]:
            raise ValueError(f"{upper_name} deve essere almeno {lower_name}")
    return checked


def create_parameters_router(
    *,
    get_database,
    make_parameter,
    normalize_nonnegative_money,
    sum_money,
    adjust_cash_balance,
    record_audit_event,
):
    router = APIRouter()

    async def get_params():
        docs = await get_database().parametri.find({}, {"_id": 0}).to_list(1000)
        params = {}
        for document in docs:
            name = document["nome"]
            try:
                params[name] = float(document["valore"])
            except (TypeError, ValueError, OverflowError) as exc:
                if name in AUTO_ORDER_PARAMETERS:
                    raise ValueError(f"{name} deve essere un numero finito") from exc
                # Other consumers keep their existing fallback when unrelated
                # legacy data cannot be interpreted as a numeric parameter.
        return params

    @router.get("/parametri")
    async def list_parametri():
        return await get_database().parametri.find(
            {}, {"_id": 0}
        ).sort("nome", 1).to_list(200)

    @router.put("/parametri/{nome}")
    async def update_parametro(nome: str, body: ParametroIn):
        try:
            value = (
                normalize_nonnegative_money(body.valore)
                if nome == "GIACENZA_INIZIALE_CONTANTI_VENDING"
                else body.valore
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        database = get_database()
        try:
            value = validate_parameter_value(nome, value)
            if nome in AUTO_ORDER_PARAMETERS:
                current = await get_params()
                validate_parameter_set({**current, nome: value}, auto_order_only=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        previous = await database.parametri.find_one(
            {"nome": nome}, {"_id": 0, "valore": 1}
        )
        previous_value = float((previous or {}).get("valore") or 0)
        result = await database.parametri.update_one(
            {"nome": nome}, {"$set": {"valore": value}}
        )
        if result.matched_count == 0:
            await database.parametri.insert_one(make_parameter(nome, value))

        if nome == "GIACENZA_INIZIALE_CONTANTI_VENDING":
            delta = sum_money([value, -previous_value])
            if delta:
                await adjust_cash_balance(delta)

        document = await database.parametri.find_one({"nome": nome}, {"_id": 0})
        if previous_value != float(value):
            await record_audit_event(
                "MODIFICATO",
                "PARAMETRO",
                nome,
                prima={"valore": previous_value},
                dopo={"valore": float(value)},
            )
        return document

    return router, get_params, list_parametri, update_parametro
