"""Product catalogue routes and audited shop-sales corrections."""
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

try:
    from .money import NonNegativeMoney
    from .inventory_ledger import append_movement, remove_movement
except ImportError:  # pragma: no cover - direct module execution compatibility
    from money import NonNegativeMoney
    from inventory_ledger import append_movement, remove_movement


class Prodotto(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    codice: str
    descrizione: str
    categoria: str = "ACCESSORI"
    prezzo: NonNegativeMoney = 0
    acquistati: int = 0
    venduti_negozio: int = 0
    venduti_vending: int = 0
    giacenza_negozio: int = 0
    giacenza_vending: int = 0
    colonna_vending: Optional[str] = None
    versione: int = 0
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ProdottoIn(BaseModel):
    codice: str
    descrizione: str
    categoria: str = "ACCESSORI"
    prezzo: NonNegativeMoney = 0
    acquistati: int = Field(default=0, ge=0)
    venduti_negozio: int = Field(default=0, ge=0)
    venduti_vending: int = Field(default=0, ge=0)
    giacenza_negozio: int = Field(default=0, ge=0)
    giacenza_vending: int = Field(default=0, ge=0)
    colonna_vending: Optional[str] = None
    versione: Optional[int] = Field(default=None, ge=0)
    giacenza_attesa: Optional[int] = Field(default=None, ge=0)
    catalogo_versione: Optional[str] = Field(default=None, min_length=64, max_length=64)


class VendutiNegozioIn(BaseModel):
    venduti_negozio: int = Field(ge=0)
    valore_atteso: int = Field(ge=0)


PRODUCT_CATEGORIES = {
    "SIGARETTE",
    "SIGARI",
    "SIGARETTI",
    "FIUTO E MASTICO",
    "TRINCIATI PER SIGARETTA",
    "ALTRI TABACCHI DA FUMO",
    "PRODOTTI DA INALAZIONE SENZA COMBUSTIONE",
    "PRODOTTI DA INALAZIONE SENZA COMBUSTIONE ELETTRONICA",
    "ACCESSORI",
}


CATALOGUE_FIELDS = ("codice", "descrizione", "categoria", "prezzo")


def catalogue_token(document: Dict[str, Any]) -> str:
    fields = {name: document.get(name) for name in CATALOGUE_FIELDS}
    payload = json.dumps(fields, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def create_products_router(
    *,
    get_database,
    query_regex,
    cap_limit,
    vending_stock_by_code,
    apply_vending_stock,
    product_code_text,
    adm_numeric_code,
    adm_local_code,
    adm_alias_index,
    canonical_product_code,
    request_operator,
    session_kwargs,
    run_transactionally,
    normalize_money,
    multiply_money,
):
    router = APIRouter()

    @router.get("/prodotti")
    async def list_prodotti(
        q: Optional[str] = None,
        categoria: Optional[str] = None,
        limit: int = 500,
    ):
        filt: Dict[str, Any] = {}
        if categoria:
            filt["categoria"] = categoria
        if q:
            rx = query_regex(q)
            filt["$or"] = [{"codice": rx}, {"descrizione": rx}]
        capped_limit = cap_limit(limit)
        database = get_database()
        docs, vending_totals = await asyncio.gather(
            database.prodotti.find(filt, {"_id": 0}).sort("codice", 1).limit(
                capped_limit
            ).to_list(capped_limit),
            vending_stock_by_code(),
        )
        for document in docs:
            document.setdefault("versione", 0)
            document["catalogo_versione"] = catalogue_token(document)
        return apply_vending_stock(docs, vending_totals)

    async def canonical_manual_product_payload(product: ProdottoIn) -> Dict[str, Any]:
        payload = product.model_dump()
        raw_code = product_code_text(payload["codice"])
        numeric = adm_numeric_code(raw_code)
        listino = await get_database().listino_adm.find(
            {"$or": [
                {"codice": adm_local_code(numeric)},
                {"adm_codice": numeric},
            ]},
            {"_id": 0},
        ).to_list(20) if numeric else []
        payload["codice"] = canonical_product_code(
            raw_code,
            payload["descrizione"],
            adm_alias_index(listino),
        )
        return payload

    @router.post("/prodotti")
    async def create_prodotto(product: ProdottoIn):
        payload = await canonical_manual_product_payload(product)
        payload.pop("versione", None)
        payload.pop("giacenza_attesa", None)
        payload.pop("catalogo_versione", None)
        # Vending stock changes exclusively through vending-column workflows.
        payload["giacenza_vending"] = 0
        database = get_database()
        if await database.prodotti.find_one({"codice": payload["codice"]}):
            raise HTTPException(409, f"Codice prodotto già presente: {payload['codice']}")
        document = Prodotto(**payload).model_dump()
        response = dict(document)
        response["catalogo_versione"] = catalogue_token(document)
        await database.prodotti.insert_one(document)
        if int(document.get("giacenza_negozio") or 0) > 0:
            try:
                await append_movement(
                    database, source="CREAZIONE_PRODOTTO", source_id=document["id"],
                    location="NEGOZIO", location_id=document["codice"],
                    code=document["codice"], delta=int(document["giacenza_negozio"]), before=0,
                )
            except Exception:
                await database.prodotti.delete_one({"id": document["id"]})
                raise
        return response

    async def first_dependency(database, code, product_id, kwargs):
        references = (
            ("vending", {"codice": code}),
            ("vendite", {"codice": code}),
            ("vendite_storni", {"codice": code}),
            ("db_storico_vend", {"codice": code}),
            ("storico_ordini", {"codice": code}),
            ("ordini_fornitore_righe", {"codice": code}),
            ("ordini_fornitore", {"righe.codice": code}),
            ("inventory_movements", {"code": code}),
            ("rettifiche_inventario", {"codice": code}),
            ("rettifiche_venduti", {"prodotto_id": product_id}),
            ("smart_venue", {"codice": code}),
            ("smart_venue_hidden", {"product_id": product_id}),
            ("smart_venue_movimenti", {"codice": code}),
        )
        for name, query in references:
            if await database[name].count_documents(query, limit=1, **kwargs):
                return name
        return None

    @router.put("/prodotti/{prod_id}")
    async def update_prodotto(prod_id: str, product: ProdottoIn):
        if product.versione is None or product.giacenza_attesa is None or product.catalogo_versione is None:
            raise HTTPException(409, "Stato atteso del prodotto mancante: ricarica e riprova")
        payload = await canonical_manual_product_payload(product)
        # Dedicated workflows own vending stock and sold counters.
        payload.pop("versione", None)
        payload.pop("giacenza_attesa", None)
        payload.pop("catalogo_versione", None)
        payload.pop("acquistati", None)
        payload.pop("giacenza_vending", None)
        payload.pop("venduti_negozio", None)
        payload.pop("venduti_vending", None)
        database = get_database()
        collision = await database.prodotti.find_one({
            "codice": payload["codice"],
            "id": {"$ne": prod_id},
        })
        if collision:
            raise HTTPException(409, f"Codice prodotto già presente: {payload['codice']}")

        async def persist(session):
            kwargs = session_kwargs(session)
            current = await database.prodotti.find_one({"id": prod_id}, {"_id": 0}, **kwargs)
            if not current:
                raise HTTPException(404, "Prodotto non trovato")
            if int(current.get("versione") or 0) != product.versione:
                raise HTTPException(409, "Prodotto modificato nel frattempo: ricarica e riprova")
            if catalogue_token(current) != product.catalogo_versione:
                raise HTTPException(409, "Listino prodotto modificato nel frattempo: ricarica e riprova")
            before = int(current.get("giacenza_negozio") or 0)
            if before != product.giacenza_attesa:
                raise HTTPException(409, "Giacenza modificata nel frattempo: ricarica e riprova")
            after = int(payload.get("giacenza_negozio") or 0)
            if payload["codice"] != current["codice"]:
                if any(int(current.get(field) or 0) for field in (
                    "acquistati", "venduti_negozio", "venduti_vending", "giacenza_negozio", "giacenza_vending",
                )) or after or await first_dependency(database, current["codice"], prod_id, kwargs):
                    raise HTTPException(409, "Codice non modificabile dopo movimenti o riferimenti storici")
            delta = after - before
            version_filter = current["versione"] if "versione" in current else {"$exists": False}
            result = await database.prodotti.update_one(
                {"id": prod_id, "giacenza_negozio": current.get("giacenza_negozio"), "versione": version_filter,
                 **{name: current.get(name) for name in CATALOGUE_FIELDS}},
                {"$set": payload, "$inc": {"versione": 1}}, **kwargs,
            )
            if result.matched_count != 1:
                raise HTTPException(409, "Prodotto modificato nel frattempo: ricarica e riprova")
            movement = None
            try:
                if delta:
                    movement = await append_movement(
                        database, source="MODIFICA_PRODOTTO", source_id=str(uuid.uuid4()),
                        location="NEGOZIO", location_id=payload["codice"],
                        code=payload["codice"], delta=delta, before=before, session=session,
                    )
            except Exception:
                if session is None:
                    await database.prodotti.update_one(
                        {"id": prod_id, "giacenza_negozio": after, "versione": product.versione + 1},
                        {"$set": {**current, "versione": product.versione}},
                    )
                    await remove_movement(database, movement)
                raise
        await run_transactionally(persist)
        document = await database.prodotti.find_one({"id": prod_id}, {"_id": 0})
        document["catalogo_versione"] = catalogue_token(document)
        vending_totals = await vending_stock_by_code() or {}
        document["giacenza_vending"] = vending_totals.get(
            str(document.get("codice") or ""), 0
        )
        return document

    @router.patch("/prodotti/{prod_id}/venduti-negozio")
    async def update_venduti_negozio(
        prod_id: str,
        body: VendutiNegozioIn,
        request: Request,
    ):
        operator = request_operator(request)

        async def persist_correction(session):
            kwargs = session_kwargs(session)
            database = get_database()
            product = await database.prodotti.find_one(
                {"id": prod_id}, {"_id": 0}, **kwargs
            )
            if not product:
                raise HTTPException(404, "Prodotto non trovato")

            current_value = int(product.get("venduti_negozio", 0) or 0)
            if current_value != body.valore_atteso:
                raise HTTPException(
                    409,
                    "Il valore dei venduti negozio è cambiato nel frattempo. Ricarica e riprova.",
                )

            if current_value != body.venduti_negozio:
                quantity_delta = body.venduti_negozio - current_value
                unit_price = normalize_money(product.get("prezzo", 0) or 0)
                accounting_amount = multiply_money(unit_price, quantity_delta)
                previous_stock = int(product.get("giacenza_negozio", 0) or 0)
                new_stock = previous_stock - quantity_delta
                if new_stock < 0:
                    raise HTTPException(409, "Scorta negozio insufficiente per la rettifica")
                result = await database.prodotti.update_one(
                    {"id": prod_id, "venduti_negozio": current_value, "giacenza_negozio": product.get("giacenza_negozio")},
                    {"$set": {
                        "venduti_negozio": body.venduti_negozio,
                        "giacenza_negozio": new_stock,
                    }},
                    **kwargs,
                )
                if result.matched_count != 1:
                    raise HTTPException(
                        409,
                        "Il valore dei venduti negozio è cambiato nel frattempo. Ricarica e riprova.",
                    )
                correction_id = str(uuid.uuid4())
                movement = None
                try:
                    await database.rettifiche_venduti.insert_one({
                        "id": correction_id,
                        "prodotto_id": prod_id,
                        "codice": product.get("codice", ""),
                        "campo": "venduti_negozio",
                        "valore_precedente": current_value,
                        "valore_nuovo": body.venduti_negozio,
                        "delta_quantita": quantity_delta,
                        "prezzo_unitario": unit_price,
                        "importo_contabile": accounting_amount,
                        "delta_giacenza_negozio": -quantity_delta,
                        "giacenza_precedente": previous_stock,
                        "giacenza_nuova": new_stock,
                        "operatore": operator,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }, **kwargs)
                    movement = await append_movement(
                        database, source="RETTIFICA_VENDUTI", source_id=correction_id,
                        location="NEGOZIO", location_id=product["codice"],
                        code=product["codice"], delta=-quantity_delta, before=previous_stock,
                        operator=operator, session=session,
                    )
                except Exception:
                    if session is None:
                        await database.rettifiche_venduti.delete_one({"id": correction_id})
                        await remove_movement(database, movement)
                        await database.prodotti.update_one(
                            {"id": prod_id, "venduti_negozio": body.venduti_negozio},
                            {"$set": {
                                "venduti_negozio": current_value,
                                "giacenza_negozio": previous_stock,
                            }},
                        )
                    raise

            product["venduti_negozio"] = body.venduti_negozio
            product["giacenza_negozio"] = int(
                product.get("giacenza_negozio", 0) or 0
            ) - (body.venduti_negozio - current_value)
            product["venduti_totale"] = body.venduti_negozio + int(
                product.get("venduti_vending", 0) or 0
            )
            return product

        return await run_transactionally(persist_correction)

    @router.delete("/prodotti/{prod_id}")
    async def delete_prodotto(prod_id: str):
        database = get_database()
        async def persist(session):
            kwargs = session_kwargs(session)
            current = await database.prodotti.find_one({"id": prod_id}, {"_id": 0}, **kwargs)
            if not current:
                raise HTTPException(404, "Prodotto non trovato")
            if any(int(current.get(field) or 0) for field in (
                "acquistati", "venduti_negozio", "venduti_vending", "giacenza_negozio", "giacenza_vending",
            )):
                raise HTTPException(409, "Prodotto con scorte o movimenti: non può essere eliminato")
            if await first_dependency(database, current["codice"], prod_id, kwargs):
                raise HTTPException(409, "Prodotto con riferimenti storici: non può essere eliminato")
            version_filter = current["versione"] if "versione" in current else {"$exists": False}
            result = await database.prodotti.delete_one({
                "id": prod_id, "codice": current["codice"],
                "giacenza_negozio": current.get("giacenza_negozio"),
                "versione": version_filter,
            }, **kwargs)
            if result.deleted_count != 1:
                raise HTTPException(409, "Prodotto modificato nel frattempo: ricarica e riprova")
        await run_transactionally(persist)
        return {"ok": True}

    return {
        "router": router,
        "list_prodotti": list_prodotti,
        "canonical_manual_product_payload": canonical_manual_product_payload,
        "create_prodotto": create_prodotto,
        "update_prodotto": update_prodotto,
        "update_venduti_negozio": update_venduti_negozio,
        "delete_prodotto": delete_prodotto,
    }
