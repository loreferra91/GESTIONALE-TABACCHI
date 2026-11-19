"""Read-only operational checks; never infer stock or cash from unrelated histories."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json

if __package__:
    from .money import money_decimal
else:
    from money import money_decimal


RECONCILIATION_STATES = {"aperta", "in_verifica", "risolta", "ignorata"}


def _finding_fingerprint(kind, collection, document, values):
    """Identify the same operational finding across repeated read-only scans."""
    reference = str(document.get("id") or document.get("codice") or document.get("_id") or "")
    identity = {
        "tipo": kind,
        "raccolta": collection,
        "riferimento": reference,
        "campo": values.get("campo"),
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


async def reconcile(database, payment_bucket, detail_limit=100, date_from=None, date_to=None, case_states=None):
    findings = []
    counts = Counter()
    state_counts = Counter()
    scanned = Counter()
    case_states = case_states or {}

    def in_date_range(doc):
        if not date_from and not date_to:
            return True
        raw = doc.get("data") or doc.get("created_at") or doc.get("first_seen_at")
        value = str(raw or "")[:10]
        return (not date_from or value >= str(date_from)) and (not date_to or value <= str(date_to))

    def issue(kind, collection, document, message, **values):
        counts[kind] += 1
        fingerprint = _finding_fingerprint(kind, collection, document, values)
        workflow = case_states.get(fingerprint) or {}
        state = workflow.get("stato")
        if state not in RECONCILIATION_STATES:
            state = "aperta"
        state_counts[state] += 1
        if detail_limit is None or len(findings) < detail_limit:
            findings.append({
                "tipo": kind, "raccolta": collection, "gravita": "alta",
                "codice": document.get("codice"),
                "riferimento": str(document.get("id") or document.get("codice") or document.get("_id") or ""),
                "messaggio": message, "fingerprint": fingerprint, "stato": state,
                "nota": str(workflow.get("nota") or ""),
                "aggiornato_il": workflow.get("updated_at"),
                "operatore": workflow.get("operatore"),
                **values,
            })

    def amount(collection, doc, field, signed=False):
        try:
            value = money_decimal(doc.get(field), nonnegative=not signed)
            raw = Decimal(str(doc[field]).strip().replace(",", "."))
            # Ignore harmless binary-double tails, not real fractions of a cent.
            if abs(raw - value) > Decimal("0.000000001"):
                issue("FRAZIONI_CENTESIMO", collection, doc,
                      f"{field}: valore storico con frazioni di centesimo; verificare la fonte.",
                      campo=field, valore=str(doc[field]), normalizzato=float(value))
            return value
        except (ValueError, TypeError):
            issue("IMPORTO_INVALIDO", collection, doc,
                  f"{field}: importo mancante, non numerico, non finito o fuori limite.", campo=field)
            return None

    def stock(collection, doc, field):
        raw = doc.get(field, 0)
        try:
            value = Decimal(str(raw))
            if isinstance(raw, bool) or not value.is_finite() or value < 0 or value != value.to_integral_value():
                raise ValueError()
            return int(value)
        except (ValueError, ArithmeticError):
            issue("GIACENZA_INVALIDA", collection, doc, f"{field}: la giacenza deve essere intera e non negativa.")
            return None

    products = defaultdict(list)
    async for doc in database.prodotti.find({}):
        scanned["prodotti"] += 1
        amount("prodotti", doc, "prezzo")
        stock("prodotti", doc, "giacenza_negozio")
        value = stock("prodotti", doc, "giacenza_vending")
        products[str(doc.get("codice") or "").strip()].append((doc, value))
    for code, candidates in products.items():
        if not code:
            issue("CODICE_MANCANTE", "prodotti", candidates[0][0], "Prodotto senza codice operativo.")
        if len(candidates) > 1:
            issue("CODICE_PRODOTTO_DUPLICATO", "prodotti", candidates[0][0],
                  f"Codice {code} presente in {len(candidates)} prodotti: confronto giacenze non eseguito.")
    columns = defaultdict(list)
    async for doc in database.vending.find({}):
        scanned["vending"] += 1
        value = stock("vending", doc, "giacenza")
        code = str(doc.get("codice") or "").strip()
        capacity = stock("vending", doc, "capacita_max") if "capacita_max" in doc else None
        if value is not None and capacity is not None and value > capacity:
            issue("CAPACITA_VENDING", "vending", doc, "Stock superiore alla capacità della colonna.", differenza=value-capacity)
        if code:
            columns[code].append(value)
            if code not in products:
                issue("COLONNA_ORFANA", "vending", doc, f"Il prodotto {code} associato alla colonna non esiste.")
    compared_products = 0
    for code in products:
        values = columns.get(code, [])
        candidates = products.get(code, [])
        # Ambiguous or malformed data cannot establish an expected quantity.
        if len(candidates) != 1 or None in values or candidates[0][1] is None:
            continue
        doc, saved = candidates[0]
        expected = sum(values)
        compared_products += 1
        if saved != expected:
            issue("GIACENZA_VENDING", "prodotti", doc,
                  f"{code}: giacenza prodotto {saved}, somma colonne {expected}.",
                  registrato=saved, atteso=expected, differenza=saved - expected)

    events = defaultdict(list)
    async for doc in database.vending_accounting_events.find({}):
        if not in_date_range(doc):
            continue
        scanned["vending_accounting_events"] += 1
        value = amount("vending_accounting_events", doc, "importo")
        for field in ("csv_event_key", "csv_accounting_key"):
            if isinstance(doc.get(field), str) and doc[field]:
                key = (field, doc[field])
                if events[key]:
                    issue("IDENTITA_CSV_DUPLICATA", "vending_accounting_events", doc,
                          f"Identità {field} presente in più eventi: confronto ambiguo.")
                events[key].append((doc, value))
    identities = set()
    compared_sales = unmatched_sales = 0
    async for doc in database.vendite.find({}):
        if not in_date_range(doc):
            continue
        scanned["vendite"] += 1
        value = amount("vendite", doc, "importo")
        if str(doc.get("codice") or "").strip() not in products:
            issue("MOVIMENTO_ORFANO", "vendite", doc, "Vendita senza prodotto collegato.")
        identity = doc.get("id")
        if identity and identity in identities:
            issue("VENDITA_DUPLICATA", "vendite", doc, "Identificativo vendita duplicato.")
        identities.add(identity)
        if doc.get("sorgente") != "CSV_VENDING":
            continue
        matches = []
        for field in ("csv_event_key", "csv_accounting_key"):
            if isinstance(doc.get(field), str) and events.get((field, doc[field])):
                matches = events[(field, doc[field])]
                break
        if len(matches) != 1:
            unmatched_sales += 1
            continue
        event, expected = matches[0]
        if value is None or expected is None:
            continue
        compared_sales += 1
        if value != expected or payment_bucket(doc.get("pagamento")) != payment_bucket(event.get("pagamento")):
            issue("IMPORTO_PAGAMENTO_CSV", "vendite", doc,
                  "La vendita e lo stesso evento contabile hanno importo o pagamento diversi.",
                  registrato=float(value), atteso=float(expected), differenza=float(value - expected),
                  pagamento_vendita=doc.get("pagamento"), pagamento_registro=event.get("pagamento"))

    # Only compare explicit POS links. BULK/manual sales do not imply missing cash entries.
    async for batch in database.cassa_rapida_batches.find({"status": "active"}):
        linked_sales = await database.vendite.find({"batch_id": batch.get("id"), "sorgente": "POS"}).to_list(None)
        if (date_from or date_to) and not any(in_date_range(row) for row in linked_sales):
            continue
        cash = await database.cassa.find_one({"id": batch.get("movimento_cassa_id")})
        if not cash:
            issue("INCASSO_POS_MANCANTE", "cassa_rapida_batches", batch, "Movimento cassa esplicitamente collegato non trovato.")
            continue
        cash_amount = amount("cassa", cash, "importo", signed=True)
        try:
            expected = sum((money_decimal(row.get("importo")) for row in linked_sales), Decimal("0.00"))
        except (ValueError, TypeError):
            continue
        if cash_amount is not None and (cash_amount != expected or payment_bucket(cash.get("pagamento")) != payment_bucket(batch.get("pagamento"))):
            issue("INCASSO_POS_DIVERSO", "cassa_rapida_batches", batch,
                  "Incasso collegato diverso dalle vendite POS; non sommare le due rappresentazioni.",
                  registrato=float(cash_amount), atteso=float(expected), differenza=float(cash_amount-expected))

    for collection, key in (("ricezioni_merce", "idempotency_key"), ("storico_ordini", "id")):
        seen = set()
        async for doc in database[collection].find({}):
            if doc.get(key) and doc[key] in seen:
                issue("CARICO_DUPLICATO", collection, doc, f"Identità {key} duplicata.")
            seen.add(doc.get(key))
            if doc.get("codice") and str(doc["codice"]) not in products:
                issue("MOVIMENTO_ORFANO", collection, doc, "Carico senza prodotto collegato.")
    async for batch in database.vendite_bulk_imports.find({"status": {"$in": ["active", "processing", "annulling"]}}):
        count = await database.vendite.count_documents({"batch_id": batch.get("id"), "sorgente": "BULK"})
        if batch.get("status") != "active" or count != batch.get("inseriti"):
            issue("BATCH_INCOMPLETO", "vendite_bulk_imports", batch, "Batch pendente o conteggio vendite incoerente.", registrato=count, atteso=batch.get("inseriti"))

    pending_smart = Counter()
    async for movement in database.smart_venue_movimenti.find({"tipo": "CARICO_IN_ENTRATA", "stato": "PENDENTE"}):
        quantity = stock("smart_venue_movimenti", movement, "quantita")
        if quantity is not None:
            pending_smart[str(movement.get("codice") or "")] += quantity
    async for row in database.smart_venue.find({}):
        code = str(row.get("codice") or "")
        candidates = products.get(code, [])
        if len(candidates) != 1:
            issue("SMART_VENUE_NON_COLLEGATO", "smart_venue", row, "Codice Smart Venue senza prodotto univoco; verificare alias.")
            continue
        product, _ = candidates[0]
        shop = stock("prodotti", product, "giacenza_negozio")
        values = columns.get(code, [])
        smart = stock("smart_venue", {**row, "smart_venue": row.get("smart_venue", row.get("rimanenze_smart", 0))}, "smart_venue")
        if shop is not None and smart is not None and None not in values:
            difference = smart - shop - sum(values)
            if difference + pending_smart[code]:
                issue("SMART_VENUE_DIFFERENZA", "smart_venue", row,
                      "Saldo esterno diverso dallo stock fisico anche considerando carichi pendenti; verificare rettifiche e movimenti, nessuna riparazione automatica.",
                      differenza=difference, carichi_pendenti=pending_smart[code])
    async for line in database.ordini_fornitore_righe.find({}):
        ordered = stock("ordini_fornitore_righe", line, "quantita_ordinata")
        received = stock("ordini_fornitore_righe", line, "quantita_ricevuta")
        if ordered is not None and received is not None and received > ordered:
            issue("RICEZIONE_ECCESSIVA", "ordini_fornitore_righe", line, "Quantità ricevuta superiore a quella ordinata.", differenza=received-ordered)
        if not await database.ordini_fornitore.find_one({"batch_key": line.get("batch_key")}):
            issue("RIGA_ORDINE_ORFANA", "ordini_fornitore_righe", line, "Riferimento ordine non trovato.")

    for name, field, signed in (
        ("versamenti", "importo", False), ("prelievi_vending", "importo", False),
        ("scontrini_vending", "importo", False), ("cassa", "importo", True),
        ("storico_ordini", "prezzo", False), ("listino_adm", "prezzo", False),
        ("rettifiche_venduti", "importo_contabile", True),
        ("db_storico_vend", "importo", True),
    ):
        async for doc in database[name].find({}):
            if not in_date_range(doc):
                continue
            scanned[name] += 1
            if name == "rettifiche_venduti" and field not in doc:
                continue  # Legacy corrections deliberately have no monetary effect.
            amount(name, doc, field, signed)

    async for doc in database.vending_accounting_state.find({}):
        scanned["vending_accounting_state"] += 1
        for bucket, value in (doc.get("baseline_importi_pagamenti") or {}).items():
            amount("vending_accounting_state", {**doc, "importo": value}, "importo")
    async for doc in database.parametri.find({"nome": "GIACENZA_INIZIALE_CONTANTI_VENDING"}):
        scanned["parametri"] += 1
        amount("parametri", doc, "valore")

    return {
        "riconciliazione_storica": {"stato": "NON RICONCILIABILE", "motivo": "Mancano baseline inventariale verificata, cutover attestato e registro completo dei movimenti. Non si deduce lo stock da acquistati meno venduti."},
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "intervallo": {"da": date_from, "a": date_to},
        "esito": "da_verificare" if counts else "nessuna_discrepanza_rilevata",
        "totale_segnalazioni": sum(counts.values()), "conteggi": dict(counts),
        "conteggi_stato": dict(state_counts),
        "totale_da_gestire": state_counts["aperta"] + state_counts["in_verifica"],
        "dettagli": findings, "dettagli_omessi": sum(counts.values()) - len(findings),
        "documenti_esaminati": dict(scanned), "prodotti_confrontati": compared_products,
        "vendite_csv_confrontate": compared_sales, "vendite_csv_non_confrontabili": unmatched_sales,
        "copertura": [
            "Importi di prodotti, listino, vendite, ordini storici, movimenti, rettifiche, storico negozio, baseline contabile e fondo iniziale vending.",
            "Giacenze non negative e intere; cache vending confrontata con le colonne associate.",
            "Importo e pagamento delle vendite CSV con un evento contabile univoco.",
        ],
        "limiti": [
            "Controllo in sola lettura, non certificazione contabile. Ripetere a operazioni ferme: le letture non sono una fotografia transazionale.",
            "Le giacenze vending si confrontano per prodotti univoci, anche senza colonne (atteso zero); nessuna formula acquistati meno venduti.",
            "Vendite CSV senza un evento univoco non sono errori: possono appartenere alla baseline storica. Eventi senza vendita sono ammessi dall'allineamento solo contabile.",
            "Non si confronta la cassa tecnica legacy con i saldi: baseline e copertura temporale non sono equivalenti. Non è un conteggio fisico del contante.",
        ],
    }
