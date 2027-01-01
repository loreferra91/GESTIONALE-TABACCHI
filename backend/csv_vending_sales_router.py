import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict
from zoneinfo import ZoneInfo

from fastapi import APIRouter, File, HTTPException, UploadFile
from pymongo import ReturnDocument

if __package__:
    from .inventory_ledger import append_movement, remove_movement, movement_id
else:
    from inventory_ledger import append_movement, remove_movement, movement_id


def create_csv_vending_sales_router(
    *,
    get_database: Callable[[], Any],
    read_capped: Callable[[UploadFile], Any],
    prepare_csv_vending_import: Callable[..., Any],
    parse_csv_vending: Callable[..., Dict[str, Any]],
    summarize_vending_csv: Callable[[Dict[str, Any]], Dict[str, Any]],
    sum_money: Callable[[Any], float],
    is_cash_payment: Callable[[Any], bool],
    session_kwargs: Callable[[Any], Dict[str, Any]],
    sync_product_vending_stock: Callable[..., Any],
    product_code_text: Callable[[Any], str],
    adm_local_code: Callable[[Any], str],
    sale_model: Any,
    run_transactionally: Callable[[Any], Any],
    ensure_vending_cash_balance: Callable[..., Any],
    adjust_vending_cash_balance: Callable[..., Any],
    get_store_vending_accounting_snapshot: Callable[..., Any],
    accounting_state_id: str,
    create_backup_snapshot: Callable[..., Any],
) -> Dict[str, Any]:
    router = APIRouter()

    async def restock_reconciliation(parsed, content, pagamento):
        """Offer a no-debit import only for one sale covered by a recorded refill count."""
        stock = parsed["stock"]
        blocked = [row for row in parsed["righe"] if row.get("giacenza_motivo") == "RIFERIMENTO_GIACENZA_NON_FISICO"]
        if (parsed["errori"] or len(blocked) != 1
                or stock["colonne_riferimento_giacenza_ambiguo"] != [blocked[0]["colonna"]]
                or stock["colonne_non_trovate"] or stock["colonne_senza_riferimento_giacenza"]
                or stock["colonne_vendite_precedenti_alla_giacenza"] or stock["errori_giacenza"]):
            return None
        row = blocked[0]
        db = get_database()
        column = await db.vending.find_one({"colonna": row["colonna"]}, {"_id": 0})
        if not column or column.get("giacenza_sorgente") not in {"RICARICA", "RICARICA_COMPLETA"}:
            return None
        movement = await db.inventory_movements.find_one(
            {"location": "VENDING", "location_id": column.get("id"),
             "source": {"$in": ["RICARICA_SINGOLA", "RICARICA_COMPLETA"]}},
            {"_id": 0}, sort=[("recorded_at", -1)],
        )
        if not movement or movement.get("source") != ("RICARICA_SINGOLA" if column["giacenza_sorgente"] == "RICARICA" else "RICARICA_COMPLETA"):
            return None
        before, added = movement.get("balance_before"), movement.get("delta")
        if (type(before) is not int or before < 0 or type(added) is not int or added <= 0
                or movement.get("balance_after") != before + added
                or movement.get("code") != column.get("codice")):
            return None
        try:
            sale_at = datetime.fromisoformat(row["data"]).replace(tzinfo=ZoneInfo("Europe/Rome"))
            refill_at = datetime.fromisoformat(str(column["giacenza_aggiornata_il"]))
            recorded_at = datetime.fromisoformat(str(movement["recorded_at"]))
            if refill_at.tzinfo is None:
                return None
            if not (sale_at < refill_at and abs((recorded_at - refill_at).total_seconds()) <= 300):
                return None
        except (ValueError, KeyError, TypeError):
            return None
        evidence = ["REFILL_COUNT_NO_DEBIT_V1", hashlib.sha256(content).hexdigest(),
                    pagamento, row["csv_event_key"], row["giacenza_versione"],
                    row["giacenza_attuale"], movement["id"], before, added]
        token = hashlib.sha256(json.dumps(evidence, separators=(",", ":")).encode()).hexdigest()
        return {"token": token, "colonna": row["colonna"], "event_key": row["csv_event_key"],
                "presenti_prima": before, "pezzi_caricati": added, "movement_id": movement["id"]}

    def physical_count_override_shortages(parsed):
        """Check total pending debits, including the warned physical-count rows."""
        if not parsed["stock"]["colonne_vendite_precedenti_alla_giacenza"]:
            return []
        required = {}
        balances = {}
        for row in parsed["righe"]:
            if row["giacenza_motivo"] not in {
                "VENDITA_PRECEDENTE_AL_CONTEGGIO_FISICO",
                "VENDITA_SUCCESSIVA_ALLA_GIACENZA",
            }:
                continue
            column = row["colonna"]
            required[column] = required.get(column, 0) + 1
            balances[column] = row.get("giacenza_attuale")
        return [
            {"colonna": column, "giacenza": balances[column],
             "vendite_da_scalare": quantity}
            for column, quantity in sorted(required.items())
            if type(balances[column]) is not int or balances[column] < quantity
        ]

    def physical_count_override_token(parsed, content, pagamento):
        """Bind explicit consent to this file, pending events and observed stock."""
        stock = parsed["stock"]
        if (parsed["errori"] or not stock["colonne_vendite_precedenti_alla_giacenza"]
                or stock["colonne_non_trovate"] or stock["colonne_senza_riferimento_giacenza"]
                or stock["colonne_riferimento_giacenza_ambiguo"] or stock["errori_giacenza"]
                or physical_count_override_shortages(parsed)):
            return None
        rows = parsed["righe"]
        if any(type(row.get("giacenza_attuale")) is not int or row["giacenza_attuale"] < 0
               for row in rows):
            return None
        evidence = [
            [row["csv_event_key"], row["giacenza_motivo"],
             row["giacenza_versione"], row["giacenza_attuale"]]
            for row in rows
        ]
        payload = ["DEBIT_ALL_PENDING_V1", hashlib.sha256(content).hexdigest(), pagamento, evidence]
        return hashlib.sha256(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).hexdigest()

    def ambiguous_columns_reconciliation(parsed, content, pagamento):
        """Allow an explicit, per-column decision for sales older than nonphysical stock."""
        stock = parsed["stock"]
        if (parsed["errori"] or not stock["colonne_riferimento_giacenza_ambiguo"]
                or stock["colonne_non_trovate"] or stock["colonne_senza_riferimento_giacenza"]
                or stock["colonne_vendite_precedenti_alla_giacenza"] or stock["errori_giacenza"]):
            return None
        columns = []
        evidence = []
        for code in stock["colonne_riferimento_giacenza_ambiguo"]:
            blocked = [row for row in parsed["righe"] if row["colonna"] == code
                       and row["giacenza_motivo"] == "RIFERIMENTO_GIACENZA_NON_FISICO"]
            if not blocked:
                return None
            sample = blocked[0]
            if type(sample.get("giacenza_attuale")) is not int or sample["giacenza_attuale"] < 0:
                return None
            columns.append({"colonna": code, "vendite": len(blocked),
                            "giacenza": sample["giacenza_attuale"],
                            "riferimento": sample.get("giacenza_rilevata_il")})
        for row in parsed["righe"]:
            evidence.append([row["csv_event_key"], row["giacenza_motivo"],
                             row["giacenza_versione"], row["giacenza_attuale"],
                             row.get("giacenza_sorgente")])
        payload = ["RECONCILE_AMBIGUOUS_COLUMNS_V1", hashlib.sha256(content).hexdigest(),
                   pagamento, evidence]
        token = hashlib.sha256(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        return {"token": token, "colonne": columns}

    @router.post("/vendite/preview-csv-vending")
    async def preview_csv_vending(
        file: UploadFile = File(...), pagamento: str = "CONTANTI"
    ):
        content = await read_capped(file)
        raw = content.decode("utf-8-sig", errors="replace")
        parsed, cutoff, file_rows = await prepare_csv_vending_import(raw, pagamento)
        accounting_summary = summarize_vending_csv(parse_csv_vending(raw, pagamento))
        payment_counts: Dict[str, int] = {}
        payment_amounts: Dict[str, float] = {}
        total = 0.0
        for row in parsed["righe"]:
            method = row["pagamento"]
            payment_counts[method] = payment_counts.get(method, 0) + 1
            payment_amounts[method] = sum_money(
                [payment_amounts.get(method, 0), row["prezzo"]]
            )
            total = sum_money([total, row["prezzo"]])
        dates = [row["data"][:10] for row in parsed["righe"]]
        return {
            "righe": len(parsed["righe"]),
            "saltati": parsed["saltati"],
            "errori": parsed["errori"],
            "delimitatore": parsed["delimitatore"],
            "pagamenti": payment_counts,
            "importi_pagamenti": payment_amounts,
            "totale": round(total, 2),
            "data_da": min(dates, default=None),
            "data_a": max(dates, default=None),
            "righe_file": file_rows,
            "righe_gia_presenti": file_rows - len(parsed["righe"]),
            "righe_storico_excel": parsed["righe_storico_excel"],
            "righe_csv_gia_importate": parsed["righe_csv_gia_importate"],
            "ultima_vendita_excel": cutoff.isoformat() if cutoff else None,
            "file_sha256": hashlib.sha256(content).hexdigest(),
            **parsed["stock"],
            "importabile": parsed["stock"]["importabile"] and not parsed["errori"],
            "conferma_giacenza_token": physical_count_override_token(parsed, content, pagamento),
            "riconcilia_ricarica": await restock_reconciliation(parsed, content, pagamento),
            "riconcilia_colonne": ambiguous_columns_reconciliation(parsed, content, pagamento),
            "errori_giacenza_conferma": physical_count_override_shortages(parsed),
            "contabilita_csv": accounting_summary,
            "vendite": parsed["righe"],
        }

    async def rollback_csv_import_sales(batch_id: str, session=None, *, reversal: bool = False) -> Dict[str, Any]:
        db = get_database()
        kwargs = session_kwargs(session)
        sales = await db.vendite.find(
            {"batch_id": batch_id, "sorgente": "CSV_VENDING"},
            {"_id": 0},
            **kwargs,
        ).to_list(None)
        removed = 0
        cash_total = 0.0
        touched_codes = set()
        for sale in sales:
            undo_meta = sale.get("undo_meta") or {}
            codice = str(sale.get("codice") or "")
            if undo_meta.get("product_stock_adjusted"):
                await db.prodotti.update_one(
                    {"codice": codice},
                    {"$inc": {"venduti_vending": -int(sale.get("quantita") or 0)}},
                    **kwargs,
                )
            elif undo_meta.get("product_created"):
                product = await db.prodotti.find_one(
                    {"id": undo_meta.get("product_id")}, {"_id": 0}, **kwargs
                )
                can_delete = product and product.get("created_from_csv_batch") == batch_id and all(
                    int(product.get(field) or 0) == expected
                    for field, expected in {
                        "acquistati": 0,
                        "venduti_negozio": 0,
                        "venduti_vending": 1,
                        "giacenza_negozio": 0,
                        "giacenza_vending": 0,
                    }.items()
                )
                if can_delete:
                    await db.prodotti.delete_one(
                        {"id": product["id"], "created_from_csv_batch": batch_id}, **kwargs
                    )
                else:
                    await db.prodotti.update_one(
                        {"codice": codice}, {"$inc": {"venduti_vending": -1}}, **kwargs
                    )
            if undo_meta.get("vending_stock_decremented"):
                column = await db.vending.find_one({"id": undo_meta.get("vending_column_id")}, {"_id": 0}, **kwargs)
                if not column:
                    raise RuntimeError("Colonna vending della vendita non trovata durante l'annullo")
                before = int(column.get("giacenza") or 0)
                result = await db.vending.update_one(
                    {"id": undo_meta.get("vending_column_id"), "giacenza": before},
                    {"$inc": {"giacenza": int(sale.get("quantita") or 0)}},
                    **kwargs,
                )
                if result.modified_count != 1:
                    raise RuntimeError("Giacenza vending cambiata durante l'annullamento CSV")
                original_id = movement_id("VENDITA_CSV", str(sale.get("id")), "VENDING", str(column["id"]))
                if reversal:
                    await append_movement(
                        db, source="ANNULLAMENTO_CSV", source_id=str(sale.get("id")),
                        location="VENDING", location_id=str(column["id"]),
                        code=codice, column=sale.get("colonna"),
                        delta=int(sale.get("quantita") or 0), before=before,
                        reverses=original_id, session=session,
                    )
                else:
                    await db.inventory_movements.delete_one({"_id": original_id}, **kwargs)
            if codice:
                touched_codes.add(codice)
            if is_cash_payment(sale.get("pagamento")):
                cash_total = sum_money([cash_total, sale.get("importo") or 0])
            deletion = await db.vendite.delete_one(
                {"id": sale.get("id"), "batch_id": batch_id}, **kwargs
            )
            if deletion.deleted_count != 1:
                raise RuntimeError(
                    "Rollback CSV incompleto: una vendita non è stata eliminata"
                )
            removed += 1
        for codice in touched_codes:
            await sync_product_vending_stock(codice, session)
        return {"rimossi": removed, "contanti": round(cash_total, 2)}

    @router.post("/vendite/import-csv-vending")
    async def import_csv_vending(
        file: UploadFile = File(...), pagamento: str = "CONTANTI",
        conferma_giacenza_token: str | None = None,
        riconcilia_ricarica_token: str | None = None,
        presenti_prima_ricarica: int | None = None,
        riconcilia_colonne_token: str | None = None,
        riconcilia_colonne_scelte: str | None = None,
    ):
        db = get_database()
        content = await read_capped(file)
        raw = content.decode("utf-8-sig", errors="replace")
        parsed, cutoff, file_rows = await prepare_csv_vending_import(raw, pagamento)
        if parsed["errori"]:
            raise HTTPException(
                422,
                f"Il CSV contiene {len(parsed['errori'])} righe non valide: "
                "correggile prima dell'importazione",
            )
        stock_summary = parsed["stock"]
        override_rows = []
        reconciled = None
        if sum(value is not None for value in (conferma_giacenza_token, riconcilia_ricarica_token,
                                               riconcilia_colonne_token)) > 1:
            raise HTTPException(422, "Scegli una sola modalità di riconciliazione")
        column_decisions = {}
        if riconcilia_colonne_token is not None:
            candidate = ambiguous_columns_reconciliation(parsed, content, pagamento)
            if not candidate or candidate["token"] != riconcilia_colonne_token:
                raise HTTPException(409, "Anteprima o giacenza cambiata: ricaricare il CSV")
            try:
                column_decisions = json.loads(riconcilia_colonne_scelte or "")
            except (ValueError, TypeError):
                raise HTTPException(422, "Scelte di riconciliazione non valide")
            if (not isinstance(column_decisions, dict)
                    or set(column_decisions) != {item["colonna"] for item in candidate["colonne"]}
                    or any(value not in ("GIA_COMPRESA", "DA_SCALARE")
                           for value in column_decisions.values())):
                raise HTTPException(422, "Indicare per ogni colonna se le vendite sono già comprese o da scalare")
            required = {}
            available = {}
            for row in parsed["righe"]:
                code = row["colonna"]
                if row["scala_giacenza"] or (row["giacenza_motivo"] == "RIFERIMENTO_GIACENZA_NON_FISICO"
                                               and column_decisions.get(code) == "DA_SCALARE"):
                    required[code] = required.get(code, 0) + 1
                available[code] = row["giacenza_attuale"]
            if any(available[code] < count for code, count in required.items()):
                raise HTTPException(409, "Giacenza insufficiente per le vendite da scalare")
            for row in parsed["righe"]:
                if row["giacenza_motivo"] != "RIFERIMENTO_GIACENZA_NON_FISICO":
                    continue
                if column_decisions[row["colonna"]] == "DA_SCALARE":
                    row["scala_giacenza"] = True
                    row["giacenza_motivo"] = "RICONCILIAZIONE_OPERATORE_CON_SCARICO"
                else:
                    row["giacenza_motivo"] = "GIA_COMPRESA_NELLA_GIACENZA_CONFERMATA"
            stock_summary = {**stock_summary, "importabile": True,
                             "colonne_riferimento_giacenza_ambiguo": [],
                             "righe_da_scalare": sum(row["scala_giacenza"] for row in parsed["righe"]),
                             "righe_gia_comprese_nella_giacenza": sum(
                                 row["giacenza_motivo"] == "GIA_COMPRESA_NELLA_GIACENZA_CONFERMATA"
                                 for row in parsed["righe"])}
        if riconcilia_ricarica_token is not None:
            candidate = await restock_reconciliation(parsed, content, pagamento)
            if (not candidate or candidate["token"] != riconcilia_ricarica_token
                    or presenti_prima_ricarica != candidate["presenti_prima"]):
                raise HTTPException(409, "Conteggio prima della ricarica non valido o giacenza cambiata: ricaricare il CSV")
            reconciled = candidate
            for row in parsed["righe"]:
                if row["csv_event_key"] == candidate["event_key"]:
                    row["giacenza_motivo"] = "GIA_COMPRESA_PRIMA_RICARICA"
            stock_summary = {**stock_summary, "importabile": True,
                             "colonne_riferimento_giacenza_ambiguo": [],
                             "righe_gia_comprese_nella_giacenza": 1}
        if conferma_giacenza_token is not None and not stock_summary["importabile"]:
            expected = physical_count_override_token(parsed, content, pagamento)
            if not expected or expected != conferma_giacenza_token:
                raise HTTPException(409, "Conferma giacenza non valida o anteprima cambiata: ricaricare il CSV")
            for row in parsed["righe"]:
                if row["giacenza_motivo"] == "VENDITA_PRECEDENTE_AL_CONTEGGIO_FISICO":
                    override_rows.append(row["csv_event_key"])
                    row["giacenza_motivo"] = "CONFERMA_OPERATORE_CON_SCARICO"
                    row["scala_giacenza"] = True
            stock_summary = {
                **stock_summary,
                "importabile": True,
                "righe_da_scalare": stock_summary["righe_da_scalare"] + len(override_rows),
                "righe_confermate_con_scarico": len(override_rows),
            }
        if not stock_summary["importabile"]:
            details = []
            if stock_summary.get("colonne_non_trovate"):
                details.append(
                    "colonne non configurate: "
                    + ", ".join(stock_summary["colonne_non_trovate"])
                )
            if stock_summary["colonne_senza_riferimento_giacenza"]:
                details.append(
                    "riferimento giacenza mancante per "
                    + ", ".join(stock_summary["colonne_senza_riferimento_giacenza"])
                )
            if stock_summary.get("colonne_riferimento_giacenza_ambiguo"):
                details.append(
                    "ricarica o ripristino non dimostra che le vendite precedenti siano già "
                    "scalate: verificare la giacenza fisica di "
                    + ", ".join(stock_summary["colonne_riferimento_giacenza_ambiguo"])
                )
            if stock_summary.get("colonne_vendite_precedenti_alla_giacenza"):
                details.append(
                    "vendite precedenti al conteggio fisico: riconciliare prima la "
                    "giacenza di " + ", ".join(stock_summary["colonne_vendite_precedenti_alla_giacenza"])
                )
            if stock_summary["errori_giacenza"]:
                details.append("vendite superiori alla giacenza disponibile")
            raise HTTPException(409, "Import CSV bloccato: " + "; ".join(details))

        # Initialize the operational cache before inserting the new sales, so
        # the same batch cannot be counted both by derivation and by its delta.
        await ensure_vending_cash_balance()

        backup = await create_backup_snapshot(
            "Prima dell'import vendite vending",
            "pre-import-vendite-vending",
            [
                "prodotti", "vending", "vendite", "vendite_bulk_imports",
                "cassa_vending_stato", "vending_accounting_snapshots",
                "vending_accounting_state", "vending_accounting_events",
            ],
        )

        batch_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        file_sha256 = hashlib.sha256(content).hexdigest()
        inserted = 0
        imported_cash = 0.0
        errors = list(parsed["errori"])
        payment_counts: Dict[str, int] = {}
        payment_amounts: Dict[str, float] = {}
        expected_balances = {}
        for csv_row in parsed["righe"]:
            undo_meta: Dict[str, Any] = {}
            codice = ""
            movement = None
            row_sale_id = None
            try:
                codice = csv_row["codice"]
                nome = csv_row["nome"]
                price = csv_row["prezzo"]
                data_iso = csv_row["data"]
                colonna = csv_row["colonna"]
                payment = csv_row["pagamento"]

                product = None
                if codice:
                    raw_code = product_code_text(codice)
                    candidates = [raw_code]
                    if raw_code.isdigit() or raw_code.startswith("AMMS"):
                        candidates.append(adm_local_code(raw_code))
                    product = await db.prodotti.find_one(
                        {"codice": {"$in": list(dict.fromkeys(candidates))}}
                    )
                    if product:
                        codice = product["codice"]
                if not codice and nome:
                    product = await db.prodotti.find_one(
                        {
                            "descrizione": {
                                "$regex": f"^{re.escape(nome)}$",
                                "$options": "i",
                            }
                        }
                    )
                    if product:
                        codice = product["codice"]
                if not codice:
                    raise ValueError(
                        f"prodotto non riconosciuto: {nome or 'senza nome'}"
                    )

                if colonna:
                    column = await db.vending.find_one({"colonna": colonna})
                    if column and not column.get("id"):
                        # Legacy Excel imports could create columns without an ID.
                        # Keep the ID chosen by a concurrent import, if any.
                        column_key = {"_id": column["_id"]}
                        column = await db.vending.find_one_and_update(
                            {**column_key, "id": column.get("id")},
                            {"$set": {"id": str(uuid.uuid4())}},
                            return_document=ReturnDocument.AFTER,
                        ) or await db.vending.find_one(column_key)
                        if not column or not column.get("id"):
                            raise ValueError(f"colonna {colonna} non più disponibile")
                    if column:
                        confirmed_with_debit = (csv_row["csv_event_key"] in override_rows or
                                                csv_row.get("giacenza_motivo") == "RICONCILIAZIONE_OPERATORE_CON_SCARICO")
                        if not csv_row.get("scala_giacenza") and csv_row.get("giacenza_motivo") not in {
                                "GIA_COMPRESA_PRIMA_RICARICA", "GIA_COMPRESA_NELLA_GIACENZA_CONFERMATA"}:
                            raise ValueError(f"vendita {colonna} priva di scarico giacenza")
                        if column.get("giacenza_aggiornata_il") != csv_row.get("giacenza_versione"):
                            raise ValueError(f"giacenza della colonna {colonna} cambiata dopo la verifica CSV")
                        if codice and column.get("codice") and str(column.get("codice")) != codice:
                            raise ValueError(
                                f"colonna {colonna} associata a {column.get('codice')}, "
                                f"CSV indica {codice}"
                            )
                        undo_meta["vending_column_id"] = column["id"]
                        undo_meta["vending_stock_decremented"] = False
                        undo_meta["vending_stock_skip_reason"] = csv_row.get("giacenza_motivo")
                        if column_decisions.get(colonna):
                            undo_meta["stock_override"] = {
                                "confirmed_at": created_at,
                                "mode": "RECONCILE_AMBIGUOUS_COLUMNS",
                                "decision": column_decisions[colonna],
                                "stock_reference_at": csv_row.get("giacenza_rilevata_il"),
                                "observed_stock": csv_row.get("giacenza_attuale"),
                                "confirmation_token": riconcilia_colonne_token,
                            }
                        if confirmed_with_debit:
                            undo_meta["stock_override"] = {
                                "confirmed_at": created_at,
                                "mode": "DEBIT_ALL_PENDING",
                                "stock_reference_at": csv_row.get("giacenza_rilevata_il"),
                                "observed_stock": csv_row.get("giacenza_attuale"),
                                "confirmation_token": conferma_giacenza_token,
                            }
                        if reconciled and csv_row["csv_event_key"] == reconciled["event_key"]:
                            undo_meta["stock_override"] = {
                                "confirmed_at": created_at,
                                "mode": "NO_ADDITIONAL_DEBIT_AFTER_REFILL_COUNT",
                                "refill_movement_id": reconciled["movement_id"],
                                "presenti_prima": reconciled["presenti_prima"],
                                "pezzi_caricati": reconciled["pezzi_caricati"],
                            }
                        if csv_row.get("scala_giacenza") or column_decisions:
                            before = int(column.get("giacenza") or 0)
                            if override_rows or column_decisions:
                                expected = expected_balances.setdefault(colonna, csv_row["giacenza_attuale"])
                                if type(column.get("giacenza")) is not int or before != expected:
                                    raise ValueError(f"giacenza della colonna {colonna} cambiata dopo la conferma CSV")
                        if csv_row.get("scala_giacenza"):
                            if before < 1:
                                raise ValueError(f"giacenza insufficiente nella colonna {colonna}")
                            result = await db.vending.update_one(
                                {"id": column["id"], "codice": codice,
                                 "giacenza_aggiornata_il": csv_row.get("giacenza_versione"),
                                 "giacenza": before},
                                {"$inc": {"giacenza": -1}},
                            )
                            if result.modified_count != 1:
                                raise ValueError(
                                    f"giacenza insufficiente nella colonna {colonna}"
                                )
                            undo_meta["vending_stock_decremented"] = True
                            if override_rows or column_decisions:
                                expected_balances[colonna] = before - 1
                product = product or await db.prodotti.find_one({"codice": codice})
                if product:
                    await db.prodotti.update_one(
                        {"codice": codice}, {"$inc": {"venduti_vending": 1}}
                    )
                    undo_meta["product_stock_adjusted"] = True
                    if colonna:
                        await sync_product_vending_stock(codice)
                else:
                    raise ValueError(f"prodotto non trovato: {codice}")

                sale = sale_model(
                    data=data_iso,
                    codice=codice,
                    descrizione=nome,
                    quantita=1,
                    importo=price,
                    canale="VENDING",
                    pagamento=payment,
                    sorgente="CSV_VENDING",
                    colonna=colonna or None,
                    batch_id=batch_id,
                    undo_meta=undo_meta,
                )
                sale_doc = sale.model_dump()
                sale_doc.update(
                    {
                        "csv_event_key": csv_row["csv_event_key"],
                        "csv_event_occurrence": csv_row["csv_event_occurrence"],
                        "csv_event_compatibility_key": csv_row[
                            "csv_event_compatibility_key"
                        ],
                        "csv_accounting_occurrence": csv_row[
                            "csv_accounting_occurrence"
                        ],
                        "csv_accounting_key": csv_row["csv_accounting_key"],
                        "csv_file_sha256": file_sha256,
                        "stock_effect_applied": bool(
                            undo_meta.get("vending_stock_decremented")
                        ),
                        "stock_effect_reason": csv_row.get("giacenza_motivo"),
                    }
                )
                await db.vendite.insert_one(sale_doc)
                row_sale_id = sale_doc["id"]
                if undo_meta.get("vending_stock_decremented"):
                    movement = await append_movement(
                        db, source="VENDITA_CSV", source_id=sale_doc["id"],
                        location="VENDING", location_id=str(column["id"]),
                        code=codice, column=colonna, delta=-1, before=before,
                        occurred_at=data_iso,
                        reason=csv_row.get("giacenza_motivo") if confirmed_with_debit else None,
                    )
                inserted += 1
                payment_counts[payment] = payment_counts.get(payment, 0) + 1
                payment_amounts[payment] = sum_money(
                    [payment_amounts.get(payment, 0), price]
                )
                if is_cash_payment(payment):
                    imported_cash = sum_money([imported_cash, price])
            except Exception as exc:
                await remove_movement(db, movement)
                if row_sale_id:
                    await db.vendite.delete_one({"id": row_sale_id, "batch_id": batch_id})
                if undo_meta.get("product_stock_adjusted"):
                    await db.prodotti.update_one(
                        {"codice": codice}, {"$inc": {"venduti_vending": -1}}
                    )
                elif undo_meta.get("product_created"):
                    await db.prodotti.delete_one(
                        {
                            "id": undo_meta.get("product_id"),
                            "created_from_csv_batch": batch_id,
                        }
                    )
                if undo_meta.get("vending_stock_decremented"):
                    await db.vending.update_one(
                        {"id": undo_meta.get("vending_column_id")},
                        {"$inc": {"giacenza": 1}},
                    )
                if codice:
                    await sync_product_vending_stock(codice)
                errors.append({"riga": csv_row["riga"], "errore": str(exc)})

        if errors:
            await run_transactionally(
                lambda session: rollback_csv_import_sales(batch_id, session)
            )
            raise HTTPException(
                409,
                detail={
                    "message": "Import CSV rifiutato: nessuna vendita registrata",
                    "errori": errors,
                },
            )

        previous_accounting_state = await db.vending_accounting_state.find_one(
            {"id": accounting_state_id}, {"_id": 0}
        )
        cash_adjusted = False
        try:
            if imported_cash:
                await adjust_vending_cash_balance(imported_cash)
                cash_adjusted = True
            accounting_snapshot, _ = await get_store_vending_accounting_snapshot(
                content,
                file.filename or "vendite-vending.csv",
                source_batch_id=batch_id if inserted else None,
            )
            if inserted:
                await db.vendite_bulk_imports.insert_one(
                    {
                        "id": batch_id,
                        "created_at": created_at,
                        "sorgente": "CSV_VENDING",
                        "canale": "VENDING",
                        "pagamento": pagamento,
                        "inseriti": inserted,
                        "saltati": parsed["saltati"],
                        "file_sha256": file_sha256,
                        "file_name": Path(
                            file.filename or "vendite-vending.csv"
                        ).name,
                        "accounting_snapshot_id": accounting_snapshot["id"],
                        "previous_accounting_snapshot_id": accounting_snapshot.get(
                            "previous_snapshot_id"
                        ),
                        "righe_file": file_rows,
                        "righe_storico_excel": parsed["righe_storico_excel"],
                        "righe_csv_gia_importate": parsed[
                            "righe_csv_gia_importate"
                        ],
                        **stock_summary,
                        **({"stock_override": {"mode": "DEBIT_ALL_PENDING",
                                               "confirmed_at": created_at,
                                               "event_keys": override_rows,
                                               "confirmation_token": conferma_giacenza_token}}
                           if override_rows else {}),
                        **({"restock_reconciliation": {"mode": "NO_ADDITIONAL_DEBIT_AFTER_REFILL_COUNT",
                                                      "event_key": reconciled["event_key"],
                                                      "refill_movement_id": reconciled["movement_id"],
                                                      "presenti_prima": reconciled["presenti_prima"],
                                                      "pezzi_caricati": reconciled["pezzi_caricati"]}}
                           if reconciled else {}),
                        **({"column_reconciliation": {"mode": "RECONCILE_AMBIGUOUS_COLUMNS",
                                                      "decisions": column_decisions,
                                                      "confirmation_token": riconcilia_colonne_token,
                                                      "confirmed_at": created_at}}
                           if column_decisions else {}),
                        "status": "active",
                    }
                )
        except Exception as exc:
            if inserted:
                await db.vending_accounting_events.delete_many(
                    {"source_batch_id": batch_id}
                )
                await db.vendite_bulk_imports.delete_one({"id": batch_id})
            if previous_accounting_state is None:
                await db.vending_accounting_state.delete_one({"id": accounting_state_id})
            else:
                await db.vending_accounting_state.replace_one(
                    {"id": accounting_state_id},
                    previous_accounting_state,
                    upsert=True,
                )
            if cash_adjusted:
                await adjust_vending_cash_balance(-imported_cash)
            await run_transactionally(
                lambda session: rollback_csv_import_sales(batch_id, session)
            )
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(500, f"Import CSV annullato: {exc}") from exc

        return {
            "inseriti": inserted,
            "saltati": parsed["saltati"],
            "errori": errors,
            "delimitatore": parsed["delimitatore"],
            "pagamenti": payment_counts,
            "importi_pagamenti": payment_amounts,
            "contanti_aggiunti_giacenza": round(imported_cash, 2),
            "righe_file": file_rows,
            "righe_gia_presenti": file_rows - len(parsed["righe"]),
            "righe_storico_excel": parsed["righe_storico_excel"],
            "righe_csv_gia_importate": parsed["righe_csv_gia_importate"],
            "ultima_vendita_excel": cutoff.isoformat() if cutoff else None,
            "file_sha256": file_sha256,
            **stock_summary,
            "batch_id": batch_id if inserted else None,
            "created_at": created_at if inserted else None,
            "sorgente": "CSV_VENDING",
            "contabilita_allineata": True,
            "contabilita_snapshot_id": accounting_snapshot["id"],
            "contabilita_importi_pagamenti": accounting_snapshot.get(
                "importi_pagamenti", {}
            ),
            "contabilita_totale": accounting_snapshot.get("totale", 0),
            "backup_id": backup["id"],
        }

    @router.get("/vendite/csv/ultimo")
    async def ultimo_csv_vending():
        db = get_database()
        return await db.vendite_bulk_imports.find_one(
            {"status": "active", "sorgente": "CSV_VENDING"},
            {"_id": 0},
            sort=[("created_at", -1)],
        )

    @router.post("/vendite/csv/{batch_id}/annulla")
    async def annulla_csv_vending(batch_id: str):
        db = get_database()
        claim = await db.vendite_bulk_imports.update_one(
            {"id": batch_id, "status": "active", "sorgente": "CSV_VENDING"},
            {"$set": {"status": "annulling"}},
        )
        if claim.modified_count != 1:
            raise HTTPException(404, "Caricamento CSV non trovato o già annullato")
        batch = await db.vendite_bulk_imports.find_one({"id": batch_id}, {"_id": 0})

        async def capture_standalone_state():
            """Keep the batch's local state recoverable when Mongo has no transactions."""
            sales = await db.vendite.find(
                {"batch_id": batch_id, "sorgente": "CSV_VENDING"}
            ).to_list(None)
            codes = sorted({str(sale.get("codice")) for sale in sales if sale.get("codice")})
            column_ids = sorted({
                str((sale.get("undo_meta") or {}).get("vending_column_id"))
                for sale in sales if (sale.get("undo_meta") or {}).get("vending_column_id")
            })
            movement_ids = []
            for sale in sales:
                column_id = str((sale.get("undo_meta") or {}).get("vending_column_id") or "")
                if column_id:
                    movement_ids.extend([
                        movement_id(source, str(sale.get("id")), "VENDING", column_id)
                        for source in ("VENDITA_CSV", "ANNULLAMENTO_CSV")
                    ])
            snapshot_ids = [str((batch or {}).get("accounting_snapshot_id") or "")]
            current_snapshot = await db.vending_accounting_snapshots.find_one(
                {"id": snapshot_ids[0]}
            ) if snapshot_ids[0] else None
            if current_snapshot and current_snapshot.get("previous_snapshot_id"):
                snapshot_ids.append(str(current_snapshot["previous_snapshot_id"]))
            selectors = {
                "vendite": {"batch_id": batch_id, "sorgente": "CSV_VENDING"},
                "prodotti": {"codice": {"$in": codes}},
                "vending": {"id": {"$in": column_ids}},
                "inventory_movements": {"id": {"$in": movement_ids}},
                "cassa_vending_stato": {"id": "saldo"},
                "vending_accounting_events": {"source_batch_id": batch_id},
                "vending_accounting_state": {"id": accounting_state_id},
                "vending_accounting_snapshots": {"id": {"$in": snapshot_ids}},
            }
            return {
                name: (selector, await getattr(db, name).find(selector).to_list(None))
                for name, selector in selectors.items()
            }

        async def restore_standalone_state(snapshot):
            for name, (selector, documents) in snapshot.items():
                collection = getattr(db, name)
                original_ids = {document["_id"] for document in documents}
                current = await collection.find(selector, {"_id": 1}).to_list(None)
                for document in current:
                    if document["_id"] not in original_ids:
                        await collection.delete_one({"_id": document["_id"]})
                for document in documents:
                    await collection.replace_one(
                        {"_id": document["_id"]}, document, upsert=True
                    )

        standalone_snapshot = None

        async def operation(session):
            nonlocal standalone_snapshot
            if session is None:
                # Whole-document compensation can overwrite concurrent writes.
                # It is safe only in the isolated in-memory test database.
                delegate = getattr(db, "delegate", None)
                if not type(delegate).__module__.startswith("mongomock"):
                    raise HTTPException(
                        503,
                        "Annullamento CSV disponibile solo con transazioni MongoDB: riprova dopo averle abilitate",
                    )
                standalone_snapshot = await capture_standalone_state()
            kwargs = session_kwargs(session)
            rollback = await rollback_csv_import_sales(batch_id, session, reversal=True)
            cash_to_restore = float(rollback["contanti"])
            if cash_to_restore:
                await adjust_vending_cash_balance(-cash_to_restore, session)

            accounting_restored = False
            ledger_deletion = await db.vending_accounting_events.delete_many(
                {"source_batch_id": batch_id}, **kwargs
            )
            if int(getattr(ledger_deletion, "deleted_count", 0) or 0):
                accounting_restored = True
                await db.vending_accounting_state.update_one(
                    {"id": accounting_state_id},
                    {
                        "$set": {
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                            "last_undo_batch_id": batch_id,
                        }
                    },
                    **kwargs,
                )
            snapshot_id = (batch or {}).get("accounting_snapshot_id")
            if snapshot_id and snapshot_id != accounting_state_id:
                snapshot = await db.vending_accounting_snapshots.find_one(
                    {"id": snapshot_id, "status": "active"}, {"_id": 0}, **kwargs
                )
                if snapshot:
                    reverted_at = datetime.now(timezone.utc).isoformat()
                    await db.vending_accounting_snapshots.update_one(
                        {"id": snapshot_id, "status": "active"},
                        {"$set": {"status": "reverted", "reverted_at": reverted_at}},
                        **kwargs,
                    )
                    previous_id = snapshot.get("previous_snapshot_id")
                    if previous_id:
                        await db.vending_accounting_snapshots.update_one(
                            {"id": previous_id, "status": "superseded"},
                            {
                                "$set": {
                                    "status": "active",
                                    "reactivated_at": reverted_at,
                                }
                            },
                            **kwargs,
                        )
                    accounting_restored = True
            await db.vendite_bulk_imports.update_one(
                {"id": batch_id, "status": "annulling"},
                {
                    "$set": {
                        "status": "annulled",
                        "annulled_at": datetime.now(timezone.utc).isoformat(),
                        "rimossi": rollback["rimossi"],
                    }
                },
                **kwargs,
            )
            return {
                "removed": rollback["rimossi"],
                "cash": cash_to_restore,
                "accounting_restored": accounting_restored,
            }

        try:
            result = await run_transactionally(operation)
        except Exception as exc:
            if standalone_snapshot is not None:
                await restore_standalone_state(standalone_snapshot)
            await db.vendite_bulk_imports.update_one(
                {"id": batch_id, "status": "annulling"},
                {"$set": {"status": "active"}},
            )
            if isinstance(exc, HTTPException) and exc.status_code == 503:
                raise
            raise HTTPException(500, f"Impossibile annullare il CSV: {exc}") from exc
        return {
            "ok": True,
            "batch_id": batch_id,
            "rimossi": result["removed"],
            "contanti_rimossi_giacenza": round(result["cash"], 2),
            "contabilita_ripristinata": result["accounting_restored"],
        }

    return {
        "router": router,
        "preview_csv_vending": preview_csv_vending,
        "rollback_csv_import_sales": rollback_csv_import_sales,
        "import_csv_vending": import_csv_vending,
        "ultimo_csv_vending": ultimo_csv_vending,
        "annulla_csv_vending": annulla_csv_vending,
    }
