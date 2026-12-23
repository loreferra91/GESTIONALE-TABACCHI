"""Vending column catalogue, availability proposals, and manual corrections."""
import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import re
import uuid
from typing import Any, Dict

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

if __package__:
    from .inventory_ledger import append_movement, remove_movement
else:
    from inventory_ledger import append_movement, remove_movement


class _VendingOperationCollision(Exception):
    """Duplicate idempotency key detected after transaction abort."""


def _operation_fingerprint(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class VendingColonna(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    colonna: str
    codice: str = ""
    descrizione: str = ""
    giacenza: int = 0
    capacita_max: int = 5
    soglia_minima: int = 2


class VendingCreateIn(BaseModel):
    colonna: str
    codice: str
    capacita_max: int = 5
    soglia_minima: int = 2
    giacenza_iniziale: int = 0


def create_vending_router(
    *,
    get_database,
    get_params,
    param_value,
    product_code_text,
    session_kwargs,
    run_transactionally=None,
):
    router = APIRouter()

    if run_transactionally is None:
        async def run_transactionally(operation):
            return await operation(None)

    def replay_operation(existing, fingerprint):
        if existing.get("request_fingerprint") != fingerprint:
            raise HTTPException(409, "Chiave idempotente già usata con dati differenti")
        if existing.get("status") != "completed" or not existing.get("response"):
            raise HTTPException(409, "Operazione già in elaborazione")
        return {**existing["response"], "gia_registrato": True}

    @router.post("/vending")
    async def create_vending_column(payload: VendingCreateIn):
        column = payload.colonna.strip().upper()
        code = product_code_text(payload.codice)
        if not re.fullmatch(r"[A-Z]\d+", column):
            raise HTTPException(422, "La colonna deve avere un formato come A01")
        if payload.capacita_max <= 0:
            raise HTTPException(422, "La capacità deve essere maggiore di zero")
        if payload.soglia_minima < 0 or payload.soglia_minima > payload.capacita_max:
            raise HTTPException(
                422,
                "La soglia deve essere compresa tra zero e la capacità",
            )
        if payload.giacenza_iniziale < 0 or payload.giacenza_iniziale > payload.capacita_max:
            raise HTTPException(
                422,
                "La giacenza iniziale deve essere compresa tra zero e la capacità",
            )

        database = get_database()
        existing, product, params = await asyncio.gather(
            database.vending.find_one({"colonna": column}),
            database.prodotti.find_one({"codice": code}),
            get_params(),
        )
        if existing:
            raise HTTPException(409, f"Colonna vending già presente: {column}")
        if not product:
            raise HTTPException(404, f"Prodotto non trovato: {code}")

        reserve = max(
            0,
            int(param_value(params, "SCORTA_MINIMA_NEGOZIO_VENDING", 2)),
        )
        available = max(0, int(product.get("giacenza_negozio", 0) or 0))
        loadable = max(0, available - reserve)
        if payload.giacenza_iniziale > loadable:
            raise HTTPException(
                409,
                f"Scorta negozio protetta: giacenza iniziale {payload.giacenza_iniziale}, "
                f"caricabili {loadable} (disponibili {available}, riserva {reserve})",
            )

        now = datetime.now(timezone.utc).isoformat()
        document = VendingColonna(
            colonna=column,
            codice=code,
            descrizione=str(product.get("descrizione") or code),
            giacenza=payload.giacenza_iniziale,
            capacita_max=payload.capacita_max,
            soglia_minima=payload.soglia_minima,
        ).model_dump()
        document.update({
            "created_at": now,
            "giacenza_aggiornata_il": now,
            "giacenza_sorgente": "INSERIMENTO_MANUALE",
        })

        product_updated = False
        inserted_column = False
        movements = []
        try:
            if payload.giacenza_iniziale:
                result = await database.prodotti.update_one(
                    {
                        "codice": code,
                        "giacenza_negozio": available,
                    },
                    {"$inc": {
                        "giacenza_negozio": -payload.giacenza_iniziale,
                        "giacenza_vending": payload.giacenza_iniziale,
                    }},
                )
                if result.matched_count == 0:
                    raise RuntimeError("la disponibilità negozio è cambiata")
                product_updated = True
            if await database.vending.find_one({"colonna": column}):
                raise RuntimeError(
                    f"la colonna {column} è stata creata nel frattempo"
                )
            await database.vending.insert_one(dict(document))
            inserted_column = True
            if payload.giacenza_iniziale:
                movements.append(await append_movement(
                    database, source="CREAZIONE_COLONNA", source_id=document["id"],
                    location="NEGOZIO", location_id=code, code=code,
                    delta=-payload.giacenza_iniziale, before=available,
                ))
                movements.append(await append_movement(
                    database, source="CREAZIONE_COLONNA", source_id=document["id"],
                    location="VENDING", location_id=document["id"], code=code,
                    column=column, delta=payload.giacenza_iniziale, before=0,
                ))
        except Exception as exc:
            for movement in reversed(movements):
                await remove_movement(database, movement)
            if inserted_column:
                await database.vending.delete_one({"id": document["id"]})
            if product_updated:
                await database.prodotti.update_one(
                    {"codice": code},
                    {"$inc": {
                        "giacenza_negozio": payload.giacenza_iniziale,
                        "giacenza_vending": -payload.giacenza_iniziale,
                    }},
                )
            raise HTTPException(409, f"Inserimento vending annullato: {exc}")

        return {
            **document,
            "giacenza_magazzino": available - payload.giacenza_iniziale,
            "scorta_minima_negozio": reserve,
            "giacenza_caricabile": loadable - payload.giacenza_iniziale,
        }

    @router.get("/vending")
    async def list_vending():
        database = get_database()
        documents, products, params, images = await asyncio.gather(
            database.vending.find({}, {"_id": 0}).sort("colonna", 1).to_list(500),
            database.prodotti.find(
                {}, {"_id": 0, "codice": 1, "giacenza_negozio": 1}
            ).to_list(5000),
            get_params(),
            database.vending_images.find({}, {"_id": 0, "codice": 1, "updated_at": 1}).to_list(5000),
        )
        image_versions = {image["codice"]: image["updated_at"] for image in images}
        reserve = max(
            0,
            int(param_value(params, "SCORTA_MINIMA_NEGOZIO_VENDING", 2)),
        )
        available_by_code = {
            product.get("codice"): max(
                0, int(product.get("giacenza_negozio", 0) or 0)
            )
            for product in products
            if product.get("codice")
        }
        remaining_loadable = {
            code: max(0, available - reserve)
            for code, available in available_by_code.items()
        }
        output = []
        for document in documents:
            capacity = document.get("capacita_max")
            capacity = 5 if capacity is None else int(capacity)
            stock = document.get("giacenza", 0) or 0
            threshold = document.get("soglia_minima")
            threshold = 2 if threshold is None else int(threshold)
            needed = max(0, capacity - stock)
            below_threshold = stock <= threshold
            code = document.get("codice")
            available = available_by_code.get(code, 0)
            total_loadable = max(0, available - reserve)
            residual = remaining_loadable.get(code, 0)
            proposal = (
                min(needed, residual)
                if below_threshold and needed > 0
                else 0
            )
            if proposal:
                remaining_loadable[code] = residual - proposal
            if stock >= capacity:
                outcome = "PIENO" if stock == capacity else "OLTRE CAPACITA"
            elif below_threshold and needed > 0:
                if proposal <= 0:
                    outcome = "SCORTA NEGOZIO"
                elif proposal < needed:
                    outcome = "CARICO PARZIALE"
                else:
                    outcome = "DA CARICARE"
            else:
                outcome = "OK"
            document.update({
                "immagine_versione": image_versions.get(code),
                "giacenza_magazzino": available,
                "scorta_minima_negozio": reserve,
                "giacenza_caricabile": total_loadable,
                "fabbisogno": needed,
                "proposta": proposal,
                "esito": outcome,
            })
            output.append(document)
        return output

    @router.get("/vending/immagini/{code}")
    async def get_vending_image(code: str):
        image = await get_database().vending_images.find_one(
            {"codice": product_code_text(code)}, {"_id": 0, "data": 1, "media_type": 1}
        )
        if not image:
            raise HTTPException(404, "Immagine non trovata")
        return Response(
            content=base64.b64decode(image["data"]),
            media_type=image["media_type"],
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    @router.put("/vending/immagini/{code}")
    async def put_vending_image(code: str, file: UploadFile = File(...)):
        code = product_code_text(code)
        database = get_database()
        if not await database.prodotti.find_one({"codice": code}, {"_id": 1}):
            raise HTTPException(404, "Prodotto non trovato")
        content = await file.read(250_001)
        if not content or len(content) > 250_000 or await file.read(1):
            raise HTTPException(413, "Immagine troppo grande (massimo 250 KB)")
        signatures = (
            (b"\xff\xd8\xff", "image/jpeg"),
            (b"\x89PNG\r\n\x1a\n", "image/png"),
            (b"RIFF", "image/webp"),
        )
        media_type = next((kind for signature, kind in signatures if content.startswith(signature)), None)
        if media_type == "image/webp" and content[8:12] != b"WEBP":
            media_type = None
        if media_type is None:
            raise HTTPException(422, "Usa un'immagine JPEG, PNG o WebP")
        updated_at = datetime.now(timezone.utc).isoformat()
        await database.vending_images.update_one(
            {"codice": code},
            {"$set": {
                "codice": code,
                "data": base64.b64encode(content).decode("ascii"),
                "media_type": media_type,
                "updated_at": updated_at,
            }},
            upsert=True,
        )
        return {"codice": code, "immagine_versione": updated_at}

    @router.delete("/vending/immagini/{code}")
    async def delete_vending_image(code: str):
        await get_database().vending_images.delete_one({"codice": product_code_text(code)})
        return {"ok": True}

    async def sync_product_vending_stock(code: str, session=None) -> None:
        if not code:
            return
        database = get_database()
        kwargs = session_kwargs(session)
        columns = await database.vending.find(
            {"codice": code}, {"_id": 0, "giacenza": 1}, **kwargs
        ).to_list(None)
        total = sum(
            max(0, int(row.get("giacenza", 0) or 0)) for row in columns
        )
        result = await database.prodotti.update_one(
            {"codice": code}, {"$set": {"giacenza_vending": total}}, **kwargs
        )
        if result.matched_count != 1:
            raise HTTPException(409, "Prodotto vending non trovato: riconciliazione bloccata")

    @router.put("/vending/{column_id}/giacenza")
    async def update_vending_giacenza(
        column_id: str, body: Dict[str, Any], request: Request = None,
    ):
        """Atomically correct the column, product total and immutable audit.

        A repeated PUT for the already-recorded quantity is a no-op. All
        cross-document writes share the same Mongo transaction in Atlas.
        """
        raw_value = body.get("giacenza")
        try:
            stock = int(raw_value)
        except (TypeError, ValueError):
            raise HTTPException(422, "Giacenza non valida")
        if isinstance(raw_value, bool) or (
            isinstance(raw_value, float) and not raw_value.is_integer()
        ):
            raise HTTPException(422, "La giacenza deve essere un numero intero")
        if isinstance(raw_value, str) and not re.fullmatch(
            r"[+-]?\d+", raw_value.strip()
        ):
            raise HTTPException(422, "La giacenza deve essere un numero intero")
        if stock < 0:
            raise HTTPException(422, "La giacenza non può essere negativa")

        database = get_database()
        async def correct(session):
            kwargs = session_kwargs(session)
            current = await database.vending.find_one({"id": column_id}, **kwargs)
            if not current:
                raise HTTPException(404, "Colonna vending non trovata")
            capacity = int(current.get("capacita_max", 0) or 0)
            if capacity > 0 and stock > capacity:
                raise HTTPException(
                    422, f"La giacenza supera la capacità della colonna ({capacity})"
                )
            old_value = int(current.get("giacenza", 0) or 0)
            response = {
                "ok": True,
                "id": column_id,
                "colonna": current.get("colonna"),
                "giacenza_precedente": old_value,
                "giacenza": stock,
            }
            code = str(current.get("codice") or "")
            if not code or not await database.prodotti.find_one(
                {"codice": code}, **kwargs
            ):
                raise HTTPException(409, "Prodotto vending non trovato: correzione bloccata")
            if old_value == stock:
                return response
            result = await database.vending.update_one(
                {"id": column_id, "giacenza": current.get("giacenza", 0)},
                {"$set": {
                    "giacenza": stock,
                    "giacenza_aggiornata_il": datetime.now(timezone.utc).isoformat(),
                    "giacenza_sorgente": "CORREZIONE_MANUALE",
                }},
                **kwargs,
            )
            if result.matched_count != 1:
                raise HTTPException(
                    409, "La giacenza è cambiata nel frattempo: aggiorna la pagina e riprova"
                )
            movement = None
            try:
                movement = await append_movement(
                    database, source="CORREZIONE_COLONNA", source_id=str(uuid.uuid4()),
                    location="VENDING", location_id=column_id, code=code,
                    column=current.get("colonna"), delta=stock - old_value,
                    before=old_value, session=session,
                )
                await sync_product_vending_stock(code, session=session)
                operator = (
                    str(getattr(request.state, "authenticated_user", "operatore-locale"))
                    if request is not None else "operatore-locale"
                )
                await database.audit_events.insert_one({
                    "id": str(uuid.uuid4()),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "azione": "GIACENZA_CORRETTA",
                    "entita": "VENDING_COLONNA",
                    "entita_id": str(column_id),
                    "operatore": operator,
                    "prima": {"codice": code, "giacenza": old_value},
                    "dopo": {"codice": code, "giacenza": stock},
                    "idempotency_key": None,
                    "batch_id": None,
                }, **kwargs)
            except Exception:
                if session is None:
                    await remove_movement(database, movement)
                    await database.vending.update_one(
                        {"id": column_id, "giacenza": stock},
                        {"$set": {
                            "giacenza": old_value,
                            "giacenza_aggiornata_il": current.get("giacenza_aggiornata_il"),
                            "giacenza_sorgente": current.get("giacenza_sorgente"),
                        }},
                    )
                    await sync_product_vending_stock(code)
                raise
            return response

        return await run_transactionally(correct)

    @router.put("/vending/{column_id}")
    async def update_vending(column_id: str, body: Dict[str, Any]):
        if "giacenza" in body:
            raise HTTPException(
                422,
                "Per correggere la giacenza usa l'endpoint dedicato /giacenza",
            )
        if "codice" in body:
            raise HTTPException(
                422,
                "Il codice prodotto della colonna può essere modificato solo tramite import controllato",
            )
        allowed = {
            key: body[key]
            for key in ("descrizione", "capacita_max", "soglia_minima")
            if key in body
        }
        database = get_database()
        current = await database.vending.find_one({"id": column_id})
        if not current:
            raise HTTPException(404, "not found")
        raw_capacity = allowed.get(
            "capacita_max", current.get("capacita_max", 5)
        )
        raw_threshold = allowed.get(
            "soglia_minima", current.get("soglia_minima", 2)
        )
        try:
            capacity = int(raw_capacity)
            threshold = int(raw_threshold)
        except (TypeError, ValueError):
            raise HTTPException(
                422,
                "Capacità e soglia devono essere numeri interi",
            )
        for value in (raw_capacity, raw_threshold):
            if isinstance(value, bool) or (
                isinstance(value, float) and not value.is_integer()
            ):
                raise HTTPException(
                    422,
                    "Capacità e soglia devono essere numeri interi",
                )
            if isinstance(value, str) and not re.fullmatch(
                r"[+-]?\d+", value.strip()
            ):
                raise HTTPException(
                    422,
                    "Capacità e soglia devono essere numeri interi",
                )
        if capacity <= 0:
            raise HTTPException(422, "La capacità deve essere maggiore di zero")
        if threshold < 0 or threshold > capacity:
            raise HTTPException(
                422,
                "La soglia deve essere compresa tra zero e la capacità",
            )
        if int(current.get("giacenza", 0) or 0) > capacity:
            raise HTTPException(
                422,
                "La capacità non può essere inferiore alla giacenza attuale",
            )
        if "capacita_max" in allowed:
            allowed["capacita_max"] = capacity
        if "soglia_minima" in allowed:
            allowed["soglia_minima"] = threshold
        result = await database.vending.update_one(
            {
                "id": column_id,
                "giacenza": current.get("giacenza"),
                "capacita_max": current.get("capacita_max"),
            },
            {"$set": allowed},
        )
        if result.matched_count == 0:
            raise HTTPException(409, "La colonna è cambiata nel frattempo: aggiorna la pagina e riprova")
        return await database.vending.find_one({"id": column_id}, {"_id": 0})

    @router.post("/vending/{column_id}/ricarica")
    async def ricarica_vending(column_id: str, body: Dict[str, Any]):
        idempotency_key = str(body.get("idempotency_key") or "").strip()
        if not 10 <= len(idempotency_key) <= 160:
            raise HTTPException(422, "idempotency_key non valida")
        raw_quantity = body.get("quantita", 0)
        try:
            quantity = int(raw_quantity)
        except (TypeError, ValueError):
            raise HTTPException(422, "quantita non valida")
        if isinstance(raw_quantity, bool) or (
            isinstance(raw_quantity, float) and not raw_quantity.is_integer()
        ):
            raise HTTPException(422, "La quantità deve essere un numero intero")
        if isinstance(raw_quantity, str) and not re.fullmatch(
            r"[+-]?\d+", raw_quantity.strip()
        ):
            raise HTTPException(422, "La quantità deve essere un numero intero")
        if quantity <= 0:
            raise HTTPException(422, "quantita deve essere maggiore di zero")

        database = get_database()
        fingerprint = _operation_fingerprint({
            "tipo": "RICARICA_SINGOLA", "column_id": column_id,
            "quantita": quantity,
        })
        existing = await database.vending_operations.find_one(
            {"idempotency_key": idempotency_key}, {"_id": 0}
        )
        if existing:
            return replay_operation(existing, fingerprint)

        async def operation(session):
            kwargs = session_kwargs(session)
            try:
                await database.vending_operations.insert_one({
                    "id": str(uuid.uuid4()),
                    "idempotency_key": idempotency_key,
                    "request_fingerprint": fingerprint,
                    "status": "processing",
                    "operation": "RICARICA_SINGOLA",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }, **kwargs)
            except DuplicateKeyError as exc:
                raise _VendingOperationCollision from exc

            column = await database.vending.find_one({"id": column_id}, **kwargs)
            params = await get_params()
            if not column:
                raise HTTPException(404, "not found")
            reserve = max(0, int(param_value(params, "SCORTA_MINIMA_NEGOZIO_VENDING", 2)))
            stock = int(column.get("giacenza", 0) or 0)
            capacity = int(column.get("capacita_max", 0) or 0)
            code = column.get("codice")
            product = await database.prodotti.find_one({"codice": code}, **kwargs) if code else None
            available = max(0, int((product or {}).get("giacenza_negozio", 0) or 0))
            needed = max(0, capacity - stock)
            if needed <= 0:
                raise HTTPException(409, "Colonna già alla capacità massima")
            if quantity > needed:
                raise HTTPException(422, f"La quantità supera la capacità della colonna: puoi caricare al massimo {needed} pezzi")
            loadable = max(0, available - reserve)
            if quantity > loadable:
                raise HTTPException(409, f"Scorta negozio protetta: richiesti {quantity} pezzi, caricabili {loadable} (disponibili {available}, riserva {reserve})")

            new_stock = stock + quantity
            updated_at = datetime.now(timezone.utc).isoformat()
            vending_result = await database.vending.update_one(
                {"id": column_id, "giacenza": column.get("giacenza"),
                 "capacita_max": column.get("capacita_max")},
                {"$inc": {"giacenza": quantity}, "$set": {
                    "giacenza_aggiornata_il": updated_at,
                    "giacenza_sorgente": "RICARICA",
                }}, **kwargs,
            )
            if vending_result.matched_count == 0:
                raise HTTPException(409, "La colonna è cambiata nel frattempo: aggiorna la pagina e riprova")
            try:
                product_result = await database.prodotti.update_one(
                    {"codice": code, "giacenza_negozio": available},
                    {"$inc": {"giacenza_negozio": -quantity, "giacenza_vending": quantity}},
                    **kwargs,
                )
                if product_result.matched_count == 0:
                    raise RuntimeError("la disponibilità negozio è cambiata")
            except Exception:
                if session is None:
                    await database.vending.update_one(
                        {"id": column_id, "giacenza": new_stock},
                        {"$inc": {"giacenza": -quantity}, "$set": {
                            "giacenza_aggiornata_il": column.get("giacenza_aggiornata_il"),
                            "giacenza_sorgente": column.get("giacenza_sorgente"),
                        }},
                    )
                raise
            response = {
                "ok": True, "colonna": column["colonna"],
                "nuova_giacenza": new_stock, "quantita_caricata": quantity,
                "giacenza_magazzino_residua": available - quantity,
                "scorta_minima_negozio": reserve, "gia_registrato": False,
            }
            movements = []
            try:
                movements.append(await append_movement(
                    database, source="RICARICA_SINGOLA", source_id=idempotency_key,
                    location="NEGOZIO", location_id=code, code=code,
                    delta=-quantity, before=available, session=session,
                ))
                movements.append(await append_movement(
                    database, source="RICARICA_SINGOLA", source_id=idempotency_key,
                    location="VENDING", location_id=column_id, code=code,
                    column=column["colonna"], delta=quantity, before=stock,
                    session=session,
                ))
                completed = await database.vending_operations.update_one(
                    {"idempotency_key": idempotency_key, "status": "processing"},
                    {"$set": {"status": "completed", "response": response,
                              "completed_at": datetime.now(timezone.utc).isoformat()}},
                    **kwargs,
                )
                if completed.matched_count != 1:
                    raise RuntimeError("stato idempotente della ricarica cambiato")
            except Exception:
                if session is None:
                    for movement in reversed(movements):
                        await remove_movement(database, movement)
                    await database.prodotti.update_one(
                        {"codice": code},
                        {"$inc": {"giacenza_negozio": quantity, "giacenza_vending": -quantity}},
                    )
                    await database.vending.update_one(
                        {"id": column_id, "giacenza": new_stock},
                        {"$inc": {"giacenza": -quantity}, "$set": {
                            "giacenza_aggiornata_il": column.get("giacenza_aggiornata_il"),
                            "giacenza_sorgente": column.get("giacenza_sorgente"),
                        }},
                    )
                raise
            return response

        try:
            return await run_transactionally(operation)
        except _VendingOperationCollision:
            existing = await database.vending_operations.find_one(
                {"idempotency_key": idempotency_key}, {"_id": 0}
            )
            if existing:
                return replay_operation(existing, fingerprint)
            raise HTTPException(409, "Ricarica già in elaborazione")
        except Exception:
            await database.vending_operations.delete_one({
                "idempotency_key": idempotency_key, "status": "processing",
            })
            raise

    @router.post("/vending/ricarica-completa")
    async def ricarica_vending_completa(body: Dict[str, Any]):
        idempotency_key = str(body.get("idempotency_key") or "").strip()
        if not 10 <= len(idempotency_key) <= 160:
            raise HTTPException(422, "idempotency_key non valida")
        input_rows = body.get("righe")
        if not isinstance(input_rows, list) or not input_rows:
            raise HTTPException(422, "Nessuna riga da caricare")
        if len(input_rows) > 500:
            raise HTTPException(
                422, "Sono consentite al massimo 500 righe per caricamento"
            )

        quantities_by_id: Dict[str, int] = {}
        for row in input_rows:
            if not isinstance(row, dict):
                raise HTTPException(422, "Formato riga non valido")
            column_id = str(row.get("id") or "").strip()
            if not column_id:
                raise HTTPException(422, "ID colonna mancante")
            if column_id in quantities_by_id:
                raise HTTPException(
                    422, f"Colonna duplicata nel caricamento: {column_id}"
                )
            raw_quantity = row.get("quantita", 0)
            try:
                quantity = int(raw_quantity)
            except (TypeError, ValueError):
                raise HTTPException(
                    422, f"Quantità non valida per la colonna {column_id}"
                )
            if isinstance(raw_quantity, bool) or (
                isinstance(raw_quantity, float) and not raw_quantity.is_integer()
            ):
                raise HTTPException(
                    422,
                    f"La quantità della colonna {column_id} deve essere un numero intero",
                )
            if isinstance(raw_quantity, str) and not re.fullmatch(
                r"[+-]?\d+", raw_quantity.strip()
            ):
                raise HTTPException(
                    422,
                    f"La quantità della colonna {column_id} deve essere un numero intero",
                )
            if quantity <= 0:
                raise HTTPException(
                    422,
                    f"La quantità della colonna {column_id} deve essere maggiore di zero",
                )
            quantities_by_id[column_id] = quantity

        database = get_database()
        canonical_rows = [
            {"id": column_id, "quantita": quantities_by_id[column_id]}
            for column_id in sorted(quantities_by_id)
        ]
        fingerprint = _operation_fingerprint({
            "tipo": "RICARICA_COMPLETA", "righe": canonical_rows,
        })
        existing = await database.vending_operations.find_one(
            {"idempotency_key": idempotency_key}, {"_id": 0}
        )
        if existing:
            return replay_operation(existing, fingerprint)
        ids = list(quantities_by_id)
        columns, params = await asyncio.gather(
            database.vending.find({"id": {"$in": ids}}).to_list(500),
            get_params(),
        )
        reserve = max(
            0,
            int(param_value(params, "SCORTA_MINIMA_NEGOZIO_VENDING", 2)),
        )
        columns_by_id = {str(document.get("id")): document for document in columns}
        missing = [column_id for column_id in ids if column_id not in columns_by_id]
        if missing:
            raise HTTPException(
                404, f"Colonne vending non trovate: {', '.join(missing)}"
            )

        codes = sorted({document.get("codice") for document in columns if document.get("codice")})
        products = await database.prodotti.find(
            {"codice": {"$in": codes}}
        ).to_list(5000)
        products_by_code = {
            str(document.get("codice")): document for document in products
        }
        prepared = []
        requested_by_code: Dict[str, int] = {}
        for column_id in ids:
            column = columns_by_id[column_id]
            quantity = quantities_by_id[column_id]
            stock = int(column.get("giacenza", 0) or 0)
            capacity = int(column.get("capacita_max", 0) or 0)
            needed = max(0, capacity - stock)
            code = str(column.get("codice") or "")
            column_name = str(column.get("colonna") or column_id)
            if needed <= 0:
                raise HTTPException(
                    409, f"Colonna {column_name} già alla capacità massima"
                )
            if quantity > needed:
                raise HTTPException(
                    422,
                    f"Colonna {column_name}: puoi caricare al massimo {needed} pezzi",
                )
            if not code or code not in products_by_code:
                raise HTTPException(
                    409, f"Prodotto non trovato per la colonna {column_name}"
                )
            prepared.append({
                "id": column_id,
                "colonna": column_name,
                "codice": code,
                "giacenza": stock,
                "capacita_max": column.get("capacita_max"),
                "quantita": quantity,
            })
            requested_by_code[code] = requested_by_code.get(code, 0) + quantity

        for code, requested in requested_by_code.items():
            available = max(
                0,
                int(products_by_code[code].get("giacenza_negozio", 0) or 0),
            )
            loadable = max(0, available - reserve)
            if requested > loadable:
                raise HTTPException(
                    409,
                    f"Scorta negozio protetta per {code}: richiesti {requested} pezzi, "
                    f"caricabili {loadable} (disponibili {available}, riserva {reserve})",
                )

        async def operation(session):
            kwargs = session_kwargs(session)
            try:
                await database.vending_operations.insert_one({
                    "id": str(uuid.uuid4()), "idempotency_key": idempotency_key,
                    "request_fingerprint": fingerprint, "status": "processing",
                    "operation": "RICARICA_COMPLETA",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }, **kwargs)
            except DuplicateKeyError as exc:
                raise _VendingOperationCollision from exc

            applied_columns = []
            applied_products = []
            updated_at = datetime.now(timezone.utc).isoformat()
            try:
                for item in prepared:
                    original = columns_by_id[item["id"]]
                    item["giacenza_aggiornata_il"] = original.get("giacenza_aggiornata_il")
                    item["giacenza_sorgente"] = original.get("giacenza_sorgente")
                    result = await database.vending.update_one(
                        {"id": item["id"], "giacenza": item["giacenza"],
                         "capacita_max": item["capacita_max"]},
                        {"$inc": {"giacenza": item["quantita"]}, "$set": {
                            "giacenza_aggiornata_il": updated_at,
                            "giacenza_sorgente": "RICARICA_COMPLETA",
                        }}, **kwargs,
                    )
                    if result.matched_count == 0:
                        raise RuntimeError(f"La colonna {item['colonna']} è cambiata durante il caricamento")
                    applied_columns.append(item)

                for code, quantity in requested_by_code.items():
                    before_shop = int(products_by_code[code].get("giacenza_negozio") or 0)
                    result = await database.prodotti.update_one(
                        {"codice": code, "giacenza_negozio": before_shop},
                        {"$inc": {"giacenza_negozio": -quantity, "giacenza_vending": quantity}},
                        **kwargs,
                    )
                    if result.matched_count == 0:
                        raise RuntimeError(f"La disponibilità di {code} è cambiata durante il caricamento")
                    applied_products.append((code, quantity))
            except Exception as exc:
                if session is None:
                    for code, quantity in reversed(applied_products):
                        await database.prodotti.update_one(
                            {"codice": code}, {"$inc": {
                                "giacenza_negozio": quantity, "giacenza_vending": -quantity,
                            }},
                        )
                    for item in reversed(applied_columns):
                        await database.vending.update_one(
                            {"id": item["id"]}, {"$inc": {"giacenza": -item["quantita"]}, "$set": {
                                "giacenza_aggiornata_il": item.get("giacenza_aggiornata_il"),
                                "giacenza_sorgente": item.get("giacenza_sorgente"),
                            }},
                        )
                raise HTTPException(409, f"Caricamento annullato: {exc}")

            response = {
                "ok": True, "colonne_caricate": len(prepared),
                "pezzi_caricati": sum(item["quantita"] for item in prepared),
                "scorta_minima_negozio": reserve, "gia_registrato": False,
                "righe": [{
                    "id": item["id"], "colonna": item["colonna"],
                    "quantita_caricata": item["quantita"],
                    "nuova_giacenza": item["giacenza"] + item["quantita"],
                } for item in prepared],
            }
            movements = []
            try:
                for code, quantity in requested_by_code.items():
                    movements.append(await append_movement(
                        database, source="RICARICA_COMPLETA", source_id=idempotency_key,
                        location="NEGOZIO", location_id=code, code=code,
                        delta=-quantity,
                        before=int(products_by_code[code].get("giacenza_negozio") or 0),
                        session=session,
                    ))
                for item in prepared:
                    movements.append(await append_movement(
                        database, source="RICARICA_COMPLETA", source_id=idempotency_key,
                        location="VENDING", location_id=item["id"],
                        code=item["codice"], column=item["colonna"],
                        delta=item["quantita"], before=item["giacenza"],
                        session=session,
                    ))
                completed = await database.vending_operations.update_one(
                    {"idempotency_key": idempotency_key, "status": "processing"},
                    {"$set": {"status": "completed", "response": response,
                              "completed_at": datetime.now(timezone.utc).isoformat()}},
                    **kwargs,
                )
                if completed.matched_count != 1:
                    raise RuntimeError("stato idempotente del caricamento cambiato")
            except Exception as exc:
                if session is None:
                    for movement in reversed(movements):
                        await remove_movement(database, movement)
                    for code, quantity in reversed(applied_products):
                        await database.prodotti.update_one(
                            {"codice": code}, {"$inc": {
                                "giacenza_negozio": quantity, "giacenza_vending": -quantity,
                            }},
                        )
                    for item in reversed(applied_columns):
                        await database.vending.update_one(
                            {"id": item["id"]}, {"$inc": {"giacenza": -item["quantita"]}, "$set": {
                                "giacenza_aggiornata_il": item.get("giacenza_aggiornata_il"),
                                "giacenza_sorgente": item.get("giacenza_sorgente"),
                            }},
                        )
                raise HTTPException(409, f"Caricamento annullato: {exc}")
            return response

        try:
            return await run_transactionally(operation)
        except _VendingOperationCollision:
            existing = await database.vending_operations.find_one(
                {"idempotency_key": idempotency_key}, {"_id": 0}
            )
            if existing:
                return replay_operation(existing, fingerprint)
            raise HTTPException(409, "Caricamento già in elaborazione")
        except Exception:
            await database.vending_operations.delete_one({
                "idempotency_key": idempotency_key, "status": "processing",
            })
            raise

    @router.get("/vending/ricarica-pdf")
    async def vending_ricarica_pdf():
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

        rows = await list_vending()
        to_load = sorted(
            (row for row in rows if row.get("proposta", 0) > 0),
            key=lambda row: row["colonna"],
        )
        total_pieces = sum(row.get("proposta", 0) for row in to_load)
        buffer = io.BytesIO()
        document = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=15 * mm,
            rightMargin=15 * mm,
            topMargin=15 * mm,
            bottomMargin=15 * mm,
        )
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "t", parent=styles["Heading1"], fontName="Helvetica-Bold",
            fontSize=18, textColor=colors.HexColor("#0F172A"), spaceAfter=2,
        )
        subtitle_style = ParagraphStyle(
            "s", parent=styles["Normal"], fontName="Helvetica", fontSize=9,
            textColor=colors.HexColor("#64748B"), spaceAfter=12,
        )
        story = [Paragraph("RICARICA VENDING — DA CARICARE", title_style)]
        now = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M")
        story.append(Paragraph(
            f"Data: <b>{now}</b> &nbsp;·&nbsp; Colonne da caricare: "
            f"<b>{len(to_load)}</b> &nbsp;·&nbsp; Pezzi totali: <b>{total_pieces}</b>",
            subtitle_style,
        ))
        if not to_load:
            story.append(Paragraph(
                "Nessuna colonna necessita ricarica.", styles["Normal"]
            ))
        else:
            data = [[
                "COLONNA", "CODICE", "ARTICOLO", "VENDING",
                "NEGOZIO (RIS.)", "CAPACITÀ", "DA CARICARE",
            ]]
            for row in to_load:
                data.append([
                    row["colonna"], row.get("codice", ""),
                    (row.get("descrizione") or "")[:45],
                    str(row.get("giacenza", 0)),
                    f"{row.get('giacenza_magazzino', 0)} ({row.get('scorta_minima_negozio', 0)})",
                    str(row.get("capacita_max", 0)), str(row.get("proposta", 0)),
                ])
            data.append(["", "", "", "", "", "TOTALE", str(total_pieces)])
            table = Table(
                data,
                colWidths=[20*mm, 25*mm, 60*mm, 20*mm, 22*mm, 20*mm, 23*mm],
                repeatRows=1,
            )
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8),
                ("ALIGN", (0, 0), (-1, 0), "LEFT"),
                ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
                ("FONTNAME", (0, 1), (-1, -2), "Helvetica"),
                ("FONTSIZE", (0, 1), (-1, -1), 9),
                ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#F8FAFC")]),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#F1F5F9")),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(table)
        document.build(story)
        buffer.seek(0)
        filename = f"ricarica_vending_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}.pdf"
        return StreamingResponse(
            buffer,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    @router.get("/vending/giacenza-pdf")
    async def vending_giacenza_pdf():
        """Print the current physical stock in each vending column only."""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

        rows = sorted(await list_vending(), key=lambda row: row["colonna"])
        total_pieces = sum(max(0, int(row.get("giacenza", 0) or 0)) for row in rows)
        buffer = io.BytesIO()
        document = SimpleDocTemplate(
            buffer, pagesize=A4,
            leftMargin=15 * mm, rightMargin=15 * mm,
            topMargin=15 * mm, bottomMargin=15 * mm,
        )
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "vending-stock-title", parent=styles["Heading1"],
            fontName="Helvetica-Bold", fontSize=18,
            textColor=colors.HexColor("#0F172A"), spaceAfter=2,
        )
        subtitle_style = ParagraphStyle(
            "vending-stock-subtitle", parent=styles["Normal"],
            fontName="Helvetica", fontSize=9,
            textColor=colors.HexColor("#64748B"), spaceAfter=12,
        )
        now = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M")
        story = [
            Paragraph("GIACENZA ATTUALE VENDING", title_style),
            Paragraph(
                f"Fotografia al: <b>{now}</b> &nbsp;·&nbsp; Colonne: "
                f"<b>{len(rows)}</b> &nbsp;·&nbsp; Pezzi totali: <b>{total_pieces}</b>",
                subtitle_style,
            ),
        ]
        if not rows:
            story.append(Paragraph("Nessuna colonna vending configurata.", styles["Normal"]))
        else:
            data = [["COLONNA", "CODICE", "ARTICOLO", "GIACENZA", "CAPACITÀ"]]
            for row in rows:
                data.append([
                    row.get("colonna", ""), row.get("codice", ""),
                    (row.get("descrizione") or "")[:55],
                    str(max(0, int(row.get("giacenza", 0) or 0))),
                    str(max(0, int(row.get("capacita_max", 0) or 0))),
                ])
            data.append(["", "", "", "TOTALE", str(total_pieces)])
            table = Table(
                data, colWidths=[25 * mm, 28 * mm, 87 * mm, 25 * mm, 25 * mm],
                repeatRows=1,
            )
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8),
                ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
                ("FONTNAME", (0, 1), (-1, -2), "Helvetica"),
                ("FONTSIZE", (0, 1), (-1, -1), 9),
                ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#F8FAFC")]),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#F1F5F9")),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(table)
        document.build(story)
        buffer.seek(0)
        filename = f"giacenza_vending_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}.pdf"
        return StreamingResponse(
            buffer,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    return {
        "router": router,
        "create_vending_column": create_vending_column,
        "list_vending": list_vending,
        "sync_product_vending_stock": sync_product_vending_stock,
        "update_vending_giacenza": update_vending_giacenza,
        "update_vending": update_vending,
        "ricarica_vending": ricarica_vending,
        "ricarica_vending_completa": ricarica_vending_completa,
        "vending_ricarica_pdf": vending_ricarica_pdf,
        "vending_giacenza_pdf": vending_giacenza_pdf,
    }
