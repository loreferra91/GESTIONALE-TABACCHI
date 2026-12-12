import asyncio
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from typing import Any, Callable, Dict, List

from fastapi import APIRouter, HTTPException


def rome_business_day(instant: datetime | None = None) -> str:
    """Commercial day in Italy; timestamps remain UTC in storage."""
    now = instant or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(ZoneInfo("Europe/Rome")).date().isoformat()


def parse_sale_date(value: Any):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for date_format in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(raw[:10], date_format).date()
        except ValueError:
            continue
    return None


def latest_sale_date(documents: List[Dict[str, Any]]):
    parsed_dates = [parse_sale_date(document.get("data")) for document in documents]
    return max((parsed for parsed in parsed_dates if parsed), default=None)


def parse_utc_datetime(value: Any):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_sale_after_excel_import(
    document: Dict[str, Any], latest_imported_sale: Any, latest_import_created_at: Any
) -> bool:
    import_cutoff = parse_utc_datetime(latest_import_created_at)
    created_at = parse_utc_datetime(document.get("created_at"))
    if import_cutoff and created_at:
        return created_at > import_cutoff
    sale_cutoff = parse_sale_date(latest_imported_sale)
    sale_day = parse_sale_date(document.get("data"))
    return not sale_cutoff or bool(sale_day and sale_day > sale_cutoff)


def is_cash_payment(payment_method: Any) -> bool:
    normalized = (
        unicodedata.normalize("NFKD", str(payment_method or ""))
        .encode("ascii", "ignore")
        .decode()
        .upper()
    )
    return not normalized or "CONTANT" in normalized


def calculate_purchase_breakdown(
    pivot_result: Dict[str, Any],
    post_import_orders: List[Dict[str, Any]],
    latest_import: Dict[str, Any] | None,
    normalize_money: Callable[[Any], float],
    decimal_money: Callable[[Any], Decimal],
) -> Dict[str, Any]:
    """Split cumulative purchases into the migrated base and later receipts.

    Product ``acquistati`` already contains both portions. We therefore
    subtract post-import receipt quantities to reconstruct the Excel base,
    then value those receipts with the price stored on each movement.
    """
    kpi = pivot_result.get("kpi") or {}
    rows = pivot_result.get("righe") or []
    import_created_at = (latest_import or {}).get("created_at")
    aggio = Decimal(str(kpi.get("aggio_pct", 0.10) or 0))
    cost_factor = max(Decimal(0), Decimal(1) - aggio)
    rows_by_code = {str(row.get("codice") or ""): row for row in rows}
    receipt_quantities: Dict[str, int] = {}
    receipt_value = Decimal(0)
    receipt_units = 0

    for order in post_import_orders:
        if order.get("annullato") is True:
            continue
        code = str(order.get("codice") or "").strip()
        quantity = int(order.get("quantita") or 0)
        if not code or quantity <= 0:
            continue
        receipt_quantities[code] = receipt_quantities.get(code, 0) + quantity
        receipt_units += quantity
        recorded_price = decimal_money(order.get("prezzo") or 0)
        if recorded_price <= 0:
            recorded_price = decimal_money((rows_by_code.get(code) or {}).get("prezzo") or 0)
        receipt_value += decimal_money(Decimal(quantity) * recorded_price * cost_factor)

    base_value = Decimal(0)
    base_units = 0
    anomalies = 0
    for row in rows:
        code = str(row.get("codice") or "")
        current_quantity = int(row.get("acq") or 0)
        base_quantity = current_quantity - receipt_quantities.get(code, 0)
        if base_quantity < 0:
            anomalies += 1
            base_quantity = 0
        base_units += base_quantity
        price = decimal_money(row.get("prezzo") or 0)
        base_value += decimal_money(Decimal(base_quantity) * price * cost_factor)

    total_value = base_value + receipt_value
    return {
        "valore_acquistato_base_excel": normalize_money(base_value),
        "valore_acquistato_carico_merce": normalize_money(receipt_value),
        "valore_acquistato": normalize_money(total_value),
        "acquistati_base_excel_pezzi": base_units,
        "acquistati_carico_merce_pezzi": receipt_units,
        "acquisti_excel_data": import_created_at,
        "acquisti_excel_file": (latest_import or {}).get("file"),
        "acquisti_ricostruzione_anomalie": anomalies,
    }


def vending_payment_bucket(payment_method: Any) -> str:
    normalized = (
        unicodedata.normalize("NFKD", str(payment_method or ""))
        .encode("ascii", "ignore")
        .decode()
        .upper()
    )
    normalized = re.sub(r"[^A-Z0-9]+", "", normalized)
    if not normalized or "CONTANT" in normalized:
        return "CONTANTI"
    if "PAGOBANCOMAT" in normalized or normalized in {"BANCOMAT", "PAGOBANCO"}:
        return "PAGOBANCOMAT"
    if "CART" in normalized:
        return "CARTE"
    return "ALTRO_ELETTRONICO"


def create_dashboard_router(
    *,
    get_database: Callable[[], Any],
    normalize_money: Callable[[Any], float],
    decimal_money: Callable[[Any], Decimal],
    sum_money: Callable[[Any], float],
    get_pivot: Callable[[], Any],
    get_latest_accounting_import: Callable[[], Any],
    get_vending_accounting_ledger_summary: Callable[[], Any],
    get_latest_vending_accounting_snapshot: Callable[[], Any],
    get_versamenti_summary: Callable[[], Any],
    get_prelievi_vending_summary: Callable[[], Any],
    get_scontrini_vending_summary: Callable[[], Any],
    get_vending_list: Callable[[], Any],
) -> Dict[str, Any]:
    router = APIRouter()

    async def validated_accounting_baseline() -> Dict[str, Any] | None:
        collection = getattr(get_database(), "accounting_baselines", None)
        if collection is None:
            return None
        document = await collection.find_one({"id": "webapp-opening"}, {"_id": 0})
        if not document or not document.get("validated_at") or not parse_utc_datetime(document.get("effective_at")):
            return None
        if "shop_cash_sales_opening" not in document or "vending_payments_opening" not in document:
            return None
        return document

    def vending_payment_values(documents: List[Dict[str, Any]], legacy_raw: bool) -> List[tuple]:
        values = []
        for document in documents:
            if legacy_raw:
                raw = document.get("raw") or []
                if len(raw) < 12:
                    continue
                contabilizzata = str(raw[15] if len(raw) > 15 else "").strip().upper()
                esito = str(raw[16] if len(raw) > 16 else "").strip().upper()
                if contabilizzata and contabilizzata not in {"SI", "SÌ", "YES", "1", "TRUE"}:
                    continue
                if "ANNULL" in esito:
                    continue
                importo = raw[7]
                pagamento = raw[11]
            else:
                importo = document.get("importo")
                pagamento = document.get("pagamento")
            try:
                amount = normalize_money(importo or 0)
            except (TypeError, ValueError):
                continue
            values.append((amount, str(pagamento or "").strip()))
        return values

    def latest_historical_vending_date(documents: List[Dict[str, Any]]):
        parsed_dates = []
        for document in documents:
            raw = document.get("raw") or []
            value = raw[2] if len(raw) > 2 and raw[2] else (raw[1] if len(raw) > 1 else None)
            parsed = parse_sale_date(value)
            if parsed:
                parsed_dates.append(parsed)
        return max(parsed_dates, default=None)

    def calculate_dashboard_balances(
        vending_payments: List[tuple],
        saldo_cassa: float,
        totale_prelievi_vending: float = 0,
        totale_scontrini: float = 0,
        giacenza_iniziale_vending: float = 0,
    ) -> Dict[str, float]:
        cash = cards = pagobancomat = other_electronic = Decimal(0)
        for amount, payment_method in vending_payments:
            amount = decimal_money(amount)
            bucket = vending_payment_bucket(payment_method)
            if bucket == "CONTANTI":
                cash += amount
            elif bucket == "CARTE":
                cards += amount
            elif bucket == "PAGOBANCOMAT":
                pagobancomat += amount
            else:
                other_electronic += amount

        cash, cards, pagobancomat, other_electronic = map(
            normalize_money, (cash, cards, pagobancomat, other_electronic)
        )
        electronic = sum_money([cards, pagobancomat, other_electronic])
        total = sum_money([cash, electronic])
        saldo_cassa = normalize_money(saldo_cassa or 0)
        prelievo_vending_lordo = normalize_money(totale_prelievi_vending or 0)
        totale_scontrini = normalize_money(totale_scontrini or 0)
        prelievo_vending = sum_money([prelievo_vending_lordo, -totale_scontrini])
        giacenza_iniziale_vending = normalize_money(giacenza_iniziale_vending or 0)
        giacenza_vending = sum_money([giacenza_iniziale_vending, cash, -prelievo_vending_lordo])
        saldo_casse = sum_money([prelievo_vending, saldo_cassa])
        return {
            "saldoVendingTotale": total,
            "venditeVendingContanti": cash,
            "giacenzaInizialeVendingContanti": giacenza_iniziale_vending,
            "giacenzaVendingContanti": giacenza_vending,
            "prelievoVendingLordo": prelievo_vending_lordo,
            "prelievoVendingNetto": prelievo_vending,
            "prelievoVending": prelievo_vending,
            "scontriniVending": totale_scontrini,
            "prelievoDaVending": prelievo_vending,
            "prelieviContantiDaVending": prelievo_vending,
            "prelieviContantiCassaVending": prelievo_vending,
            "cassaVending": giacenza_vending,
            "giacenzaAttualeCassaVending": giacenza_vending,
            "prelieviVending": prelievo_vending,
            "saldoCassaNegozioEVending": saldo_casse,
            "saldoVendingContanti": cash,
            "saldoVendingElettronico": electronic,
            "venditeVendingCarte": cards,
            "venditeVendingPagoBancomat": pagobancomat,
            "venditeVendingAltroElettronico": other_electronic,
            "saldoCassa": saldo_cassa,
            "totalePrelievi": prelievo_vending,
            "differenzaCassaVendingContanti": saldo_casse,
        }

    async def dashboard_balances(
        saldo_cassa: float,
        totale_prelievi_vending: float = 0,
        totale_scontrini: float = 0,
        latest_import_created_at: Any = None,
        giacenza_iniziale_vending: float = 0,
    ) -> Dict[str, float]:
        db = get_database()
        accounting_ledger, accounting_snapshot, baseline = await asyncio.gather(
            get_vending_accounting_ledger_summary(),
            get_latest_vending_accounting_snapshot(),
            validated_accounting_baseline(),
        )
        app_docs = db.vendite.find(
            {"canale": {"$regex": "^VENDING$", "$options": "i"}},
            {"_id": 0, "data": 1, "created_at": 1, "importo": 1,
             "pagamento": 1, "sorgente": 1, "csv_event_key": 1, "csv_file_sha256": 1},
        )
        payment_totals: Dict[str, Decimal] = {}

        def add_payments(values):
            for amount, method in values:
                bucket = vending_payment_bucket(method)
                payment_totals[bucket] = payment_totals.get(bucket, Decimal(0)) + decimal_money(amount)

        def compact_payments():
            return [(amount, bucket) for bucket, amount in payment_totals.items()]

        accounting_source = accounting_ledger or accounting_snapshot
        if accounting_source:
            amounts = accounting_source.get("importi_pagamenti") or {}
            add_payments((float(amount or 0), bucket) for bucket, amount in amounts.items())
            aligned_at = parse_utc_datetime(
                accounting_source.get("ledger_started_at") or accounting_source.get("created_at")
            )
            snapshot_event_keys = set(
                accounting_source.get("csv_event_keys")
                or [
                    *(accounting_source.get("baseline_event_keys") or []),
                    *(accounting_source.get("event_keys") or []),
                ]
            )
            snapshot_file_sha256 = str(accounting_source.get("sha256") or "")
            async for document in app_docs:
                if accounting_ledger and str(document.get("sorgente") or "").upper() == "CSV_VENDING":
                    continue
                event_key = str(document.get("csv_event_key") or "")
                file_sha256 = str(document.get("csv_file_sha256") or "")
                if event_key and event_key in snapshot_event_keys:
                    continue
                if snapshot_file_sha256 and file_sha256 == snapshot_file_sha256:
                    continue
                created_at = parse_utc_datetime(document.get("created_at"))
                if not aligned_at or not created_at or created_at <= aligned_at:
                    continue
                add_payments(vending_payment_values([document], legacy_raw=False))
            result = calculate_dashboard_balances(
                compact_payments(),
                saldo_cassa,
                totale_prelievi_vending,
                totale_scontrini,
                giacenza_iniziale_vending,
            )
            result.update(
                {
                    "fonteVendingContabile": "CSV_VENDING",
                    "fonteVendingFile": accounting_source.get("file_name"),
                    "fonteVendingRighe": accounting_source.get("righe"),
                    "fonteVendingDataDa": accounting_source.get("data_da"),
                    "fonteVendingDataA": accounting_source.get("data_a"),
                    "fonteVendingAllineataIl": accounting_source.get("created_at"),
                }
            )
            return result

        if baseline:
            aligned_at = parse_utc_datetime(baseline["effective_at"])
            add_payments((float(amount or 0), bucket) for bucket, amount in
                         baseline["vending_payments_opening"].items())
            async for document in app_docs:
                created_at = parse_utc_datetime(document.get("created_at"))
                if created_at and created_at > aligned_at:
                    add_payments(vending_payment_values([document], legacy_raw=False))
            result = calculate_dashboard_balances(
                compact_payments(), saldo_cassa, totale_prelievi_vending,
                totale_scontrini, giacenza_iniziale_vending,
            )
            result.update({"fonteVendingContabile": "BASELINE_MONGO",
                           "fonteVendingAllineataIl": baseline["effective_at"]})
            return result

        cutoff = None
        has_historical_docs = False
        async for document in db.db_storico_vending_ext.find({}, {"_id": 0, "raw": 1}):
            has_historical_docs = True
            add_payments(vending_payment_values([document], legacy_raw=True))
            raw = document.get("raw") or []
            value = raw[2] if len(raw) > 2 and raw[2] else (raw[1] if len(raw) > 1 else None)
            day = parse_sale_date(value)
            if day and (cutoff is None or day > cutoff):
                cutoff = day
        async for document in app_docs:
            if has_historical_docs and cutoff is None and not latest_import_created_at:
                continue
            if not is_sale_after_excel_import(document, cutoff, latest_import_created_at):
                continue
            add_payments(vending_payment_values([document], legacy_raw=False))
        return calculate_dashboard_balances(
            compact_payments(),
            saldo_cassa,
            totale_prelievi_vending,
            totale_scontrini,
            giacenza_iniziale_vending,
        )

    async def supplemental_store_cash_sales(
        latest_imported_sale: Any, latest_import_created_at: Any = None,
        baseline: Dict[str, Any] | None = None,
    ) -> float:
        db = get_database()
        cutoff = parse_sale_date(latest_imported_sale)
        total = Decimal(0)
        async for document in db.vendite.find(
            {}, {"_id": 0, "data": 1, "created_at": 1, "canale": 1, "pagamento": 1, "importo": 1}
        ):
            channel = str(document.get("canale") or "NEGOZIO").strip().upper()
            if channel == "VENDING" or not is_cash_payment(document.get("pagamento")):
                continue
            if baseline:
                created_at = parse_utc_datetime(document.get("created_at"))
                if not created_at or created_at <= parse_utc_datetime(baseline["effective_at"]):
                    continue
            elif not is_sale_after_excel_import(document, cutoff, latest_import_created_at):
                continue
            try:
                total += decimal_money(document.get("importo") or 0)
            except (TypeError, ValueError):
                continue
        return normalize_money(total)

    async def vending_cash_accounting_snapshot() -> Dict[str, Any]:
        """Return the physical vending cash derived from accounting sources."""
        db = get_database()
        latest_import, baseline, prelievi, opening_document = await asyncio.gather(
            get_latest_accounting_import(),
            validated_accounting_baseline(),
            get_prelievi_vending_summary(),
            db.parametri.find_one(
                {"nome": "GIACENZA_INIZIALE_CONTANTI_VENDING"},
                {"_id": 0, "valore": 1},
            ),
        )
        latest_imported_sale = None
        if not baseline:
            async for document in db.db_storico_vend.find({}, {"_id": 0, "data": 1}):
                day = parse_sale_date(document.get("data"))
                if day and (latest_imported_sale is None or day > latest_imported_sale):
                    latest_imported_sale = day
        opening_cash = normalize_money((opening_document or {}).get("valore") or 0)
        gross_withdrawals = normalize_money(prelievi.get("totale") or 0)
        balances = await dashboard_balances(
            0,
            gross_withdrawals,
            0,
            baseline.get("effective_at") if baseline else (latest_import or {}).get("created_at"),
            opening_cash,
        )
        return {
            "giacenza": balances["giacenzaVendingContanti"],
            "giacenza_iniziale": opening_cash,
            "vendite_contanti": balances["venditeVendingContanti"],
            "prelievi_lordi": gross_withdrawals,
            "fonte_contabile": balances.get("fonteVendingContabile", "LEGACY_DA_RICONCILIARE"),
            "ultima_vendita_importata": latest_imported_sale.isoformat()
            if latest_imported_sale else None,
        }

    async def shop_sold_accounting_corrections(latest_import_created_at: Any = None) -> float:
        db = get_database()
        cutoff = parse_utc_datetime(latest_import_created_at)
        documents = db.rettifiche_venduti.find(
            {"campo": "venduti_negozio"},
            {"_id": 0, "created_at": 1, "importo_contabile": 1},
        )
        total = Decimal(0)
        async for document in documents:
            created_at = parse_utc_datetime(document.get("created_at"))
            if cutoff and (not created_at or created_at <= cutoff):
                continue
            try:
                total += decimal_money(document.get("importo_contabile") or 0)
            except (TypeError, ValueError):
                continue
        return normalize_money(total)

    async def dashboard_sales_trend(days: int = 30) -> Dict[str, Any]:
        db = get_database()
        totals_by_date: Dict[Any, Decimal] = {}
        async for sale in db.vendite.find({}, {"_id": 0, "data": 1, "importo": 1}):
            parsed_day = parse_sale_date(sale.get("data"))
            if parsed_day is None:
                continue
            try:
                amount = decimal_money(sale.get("importo") or 0)
            except (TypeError, ValueError):
                continue
            totals_by_date[parsed_day] = totals_by_date.get(parsed_day, 0) + amount

        if not totals_by_date:
            return {
                "ultimo_giorno": None,
                "totale_ultimo_giorno": 0,
                "variazione_pct": None,
                "totale_periodo": 0,
                "serie": [],
            }
        end_date = max(totals_by_date)
        start_date = end_date - timedelta(days=days - 1)
        series = [
            {
                "data": (start_date + timedelta(days=offset)).isoformat(),
                "importo": normalize_money(totals_by_date.get(start_date + timedelta(days=offset), 0)),
            }
            for offset in range(days)
        ]
        latest_total = normalize_money(totals_by_date.get(end_date, 0))
        previous_values = [point["importo"] for point in series[:-1]]
        previous_average = sum(previous_values) / len(previous_values) if previous_values else 0
        variation = (
            round(((latest_total - previous_average) / previous_average) * 100, 1)
            if previous_average
            else None
        )
        return {
            "ultimo_giorno": end_date.isoformat(),
            "totale_ultimo_giorno": latest_total,
            "variazione_pct": variation,
            "totale_periodo": sum_money(point["importo"] for point in series),
            "serie": series,
        }

    async def sales_period_report(days: int = 30) -> Dict[str, Any]:
        """Aggregate the latest complete sales period for the printable report."""
        if days not in {7, 30, 365}:
            raise HTTPException(422, "Il periodo deve essere di 7, 30 o 365 giorni")

        db = get_database()
        # A first streaming pass finds the latest VALID sale date, preserving
        # legacy date formats and ignoring invalid amounts/quantities.
        end_date = None
        async for sale in db.vendite.find(
            {}, {"_id": 0, "data": 1, "importo": 1, "quantita": 1},
        ):
            parsed_day = parse_sale_date(sale.get("data"))
            if parsed_day is None:
                continue
            try:
                decimal_money(sale.get("importo") or 0)
                int(sale.get("quantita") or 0)
            except (TypeError, ValueError):
                continue
            if end_date is None or parsed_day > end_date:
                end_date = parsed_day

        if end_date is None:
            return {
                "giorni": days,
                "data_da": None,
                "data_a": None,
                "totale": 0,
                "totale_precedente": 0,
                "variazione_pct": None,
                "pezzi": 0,
                "media_giornaliera": 0,
                "giorni_con_vendite": 0,
                "serie": [],
                "canali": [],
                "pagamenti": [],
                "prodotti": [],
            }

        start_date = end_date - timedelta(days=days - 1)
        previous_start = start_date - timedelta(days=days)
        previous_end = start_date - timedelta(days=1)

        # Restrict canonical ISO rows to the report window while retaining
        # legacy date formats for parsing below.
        window_query = {"$or": [
            {"data": {"$gte": previous_start.isoformat(), "$lt": (end_date + timedelta(days=1)).isoformat()}},
            {"data": {"$not": {"$regex": r"^\d{4}-\d{2}-\d{2}"}}},
        ]}

        # Only materialize the two periods required for the report, rather
        # than the entire database. No historical Excel rows are included.
        parsed_sales = []
        async for sale in db.vendite.find(
            window_query,
            {
                "_id": 0, "data": 1, "codice": 1, "descrizione": 1,
                "quantita": 1, "importo": 1, "canale": 1, "pagamento": 1,
                "created_at": 1,
            },
        ):
            parsed_day = parse_sale_date(sale.get("data"))
            if parsed_day is None or not previous_start <= parsed_day <= end_date:
                continue
            try:
                amount = decimal_money(sale.get("importo") or 0)
                quantity = int(sale.get("quantita") or 0)
            except (TypeError, ValueError):
                continue
            channel = str(sale.get("canale") or "NEGOZIO").strip().upper()
            if channel not in {"NEGOZIO", "VENDING"}:
                channel = "ALTRO"
            payment = str(sale.get("pagamento") or "NON DISPONIBILE").strip().upper()
            parsed_sales.append({
                "data": parsed_day,
                "codice": str(sale.get("codice") or "").strip(),
                "descrizione": str(sale.get("descrizione") or "").strip(),
                "quantita": quantity,
                "importo": amount,
                "canale": channel,
                "pagamento": payment,
                "fonte": "VENDITE",
            })

        current_sales = [sale for sale in parsed_sales if start_date <= sale["data"] <= end_date]
        previous_sales = [
            sale for sale in parsed_sales if previous_start <= sale["data"] <= previous_end
        ]

        def summarize(field: str) -> List[Dict[str, Any]]:
            totals: Dict[str, Dict[str, Any]] = {}
            for sale in current_sales:
                key = sale[field] or "NON DISPONIBILE"
                item = totals.setdefault(key, {"nome": key, "importo": Decimal(0), "pezzi": 0})
                item["importo"] += sale["importo"]
                item["pezzi"] += sale["quantita"]
            return sorted(
                (
                    {
                        "nome": item["nome"],
                        "importo": normalize_money(item["importo"]),
                        "pezzi": item["pezzi"],
                    }
                    for item in totals.values()
                ),
                key=lambda item: (-item["importo"], item["nome"]),
            )

        daily: Dict[Any, Dict[str, Decimal]] = {}
        products: Dict[str, Dict[str, Any]] = {}
        for sale in current_sales:
            day = daily.setdefault(
                sale["data"],
                {"totale": Decimal(0), "negozio": Decimal(0), "vending": Decimal(0)},
            )
            day["totale"] += sale["importo"]
            if sale["canale"] in {"NEGOZIO", "VENDING"}:
                day[sale["canale"].lower()] += sale["importo"]
            code = sale["codice"] or "SENZA CODICE"
            product = products.setdefault(
                code,
                {
                    "codice": code,
                    "descrizione": sale["descrizione"] or code,
                    "importo": Decimal(0),
                    "pezzi": 0,
                },
            )
            if sale["descrizione"] and product["descrizione"] == code:
                product["descrizione"] = sale["descrizione"]
            product["importo"] += sale["importo"]
            product["pezzi"] += sale["quantita"]

        series = []
        for offset in range(days):
            day_value = start_date + timedelta(days=offset)
            values = daily.get(
                day_value,
                {"totale": Decimal(0), "negozio": Decimal(0), "vending": Decimal(0)},
            )
            series.append({
                "data": day_value.isoformat(),
                "totale": normalize_money(values["totale"]),
                "negozio": normalize_money(values["negozio"]),
                "vending": normalize_money(values["vending"]),
            })

        total = sum((sale["importo"] for sale in current_sales), Decimal(0))
        previous_total = sum((sale["importo"] for sale in previous_sales), Decimal(0))
        total_value = normalize_money(total)
        previous_value = normalize_money(previous_total)
        variation = (
            float(round(((total - previous_total) / previous_total) * 100, 1))
            if previous_total
            else None
        )
        top_products = sorted(
            (
                {
                    "codice": item["codice"],
                    "descrizione": item["descrizione"],
                    "importo": normalize_money(item["importo"]),
                    "pezzi": item["pezzi"],
                }
                for item in products.values()
            ),
            key=lambda item: (-item["importo"], item["codice"]),
        )[:10]
        return {
            "giorni": days,
            "data_da": start_date.isoformat(),
            "data_a": end_date.isoformat(),
            "totale": total_value,
            "totale_precedente": previous_value,
            "variazione_pct": variation,
            "pezzi": sum(sale["quantita"] for sale in current_sales),
            "media_giornaliera": normalize_money(total / days),
            "giorni_con_vendite": len(daily),
            "serie": series,
            "canali": summarize("canale"),
            "pagamenti": summarize("pagamento"),
            "prodotti": top_products,
        }

    @router.get("/report/vendite")
    async def report_vendite(giorni: int = 30):
        return await sales_period_report(giorni)

    @router.get("/dashboard")
    async def dashboard():
        db = get_database()
        pivot_result = await get_pivot()
        ultimo_import_contabile, baseline_contabile, storico_ordini = await asyncio.gather(
            get_latest_accounting_import(),
            validated_accounting_baseline(),
            db.storico_ordini.find(
                {"annullato": {"$ne": True}},
                {
                    "_id": 0,
                    "codice": 1,
                    "quantita": 1,
                    "prezzo": 1,
                    "created_at": 1,
                    "annullato": 1,
                },
            ).to_list(5000),
        )
        import_created_at = (ultimo_import_contabile or {}).get("created_at")
        import_cutoff = parse_utc_datetime(import_created_at)
        ordini_successivi = [
            order for order in storico_ordini
            if not import_cutoff
            or (parse_utc_datetime(order.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc))
            > import_cutoff
        ]
        purchase_breakdown = calculate_purchase_breakdown(
            pivot_result,
            ordini_successivi,
            ultimo_import_contabile,
            normalize_money,
            decimal_money,
        )
        pivot_result["kpi"].update(purchase_breakdown)
        ultima_vendita_importata = None
        if not baseline_contabile:
            async for document in db.db_storico_vend.find({}, {"_id": 0, "data": 1}):
                day = parse_sale_date(document.get("data"))
                if day and (ultima_vendita_importata is None or day > ultima_vendita_importata):
                    ultima_vendita_importata = day
        import_totali = (ultimo_import_contabile or {}).get("totali", {})
        venduto_negozio_excel = normalize_money(
            baseline_contabile["shop_cash_sales_opening"] if baseline_contabile
            else import_totali.get("valore_venduto_negozio_excel") or 0
        )
        venduto_vending_excel = normalize_money(
            sum(float(amount or 0) for amount in baseline_contabile["vending_payments_opening"].values())
            if baseline_contabile else import_totali.get("valore_venduto_vending_excel") or 0
        )
        venduto_totale_excel = normalize_money(
            venduto_negozio_excel + venduto_vending_excel if baseline_contabile
            else import_totali.get("valore_venduto_totale_excel") or 0
        )
        pivot_result["kpi"]["valore_venduto_negozio_excel"] = round(venduto_negozio_excel, 2)
        pivot_result["kpi"]["valore_venduto_vending_excel"] = round(venduto_vending_excel, 2)
        pivot_result["kpi"]["valore_venduto_totale_excel"] = round(venduto_totale_excel, 2)
        pivot_result["kpi"]["margine_lordo"] = sum_money(
            [pivot_result["kpi"].get("valore_venduto") or 0, -(pivot_result["kpi"].get("valore_acquistato") or 0)]
        )

        today = rome_business_day()
        today_sales = {"tot": Decimal(0), "pezzi": 0}
        async for sale in db.vendite.find(
            {"data": {"$regex": f"^{today}"}}, {"importo": 1, "quantita": 1}
        ):
            today_sales["tot"] += decimal_money(sale.get("importo") or 0)
            today_sales["pezzi"] += sale.get("quantita") or 0

        (
            versamenti,
            prelievi,
            scontrini,
            giacenza_iniziale_doc,
            venduto_negozio_app_contanti,
            rettifiche_venduto_negozio,
        ) = await asyncio.gather(
            get_versamenti_summary(),
            get_prelievi_vending_summary(),
            get_scontrini_vending_summary(),
            db.parametri.find_one(
                {"nome": "GIACENZA_INIZIALE_CONTANTI_VENDING"},
                {"_id": 0, "valore": 1},
            ),
            supplemental_store_cash_sales(
                ultima_vendita_importata, (ultimo_import_contabile or {}).get("created_at"),
                baseline_contabile,
            ),
            shop_sold_accounting_corrections(
                baseline_contabile["effective_at"] if baseline_contabile
                else (ultimo_import_contabile or {}).get("created_at")
            ),
        )
        giacenza_iniziale_vending = normalize_money((giacenza_iniziale_doc or {}).get("valore") or 0)
        venduto_negozio_contabilizzato = sum_money(
            [venduto_negozio_excel, venduto_negozio_app_contanti, rettifiche_venduto_negozio]
        )
        liquidita_residua = sum_money([venduto_negozio_contabilizzato, -versamenti["totale"]])
        saldi, andamento_vendite = await asyncio.gather(
            dashboard_balances(
                liquidita_residua,
                prelievi["totale"],
                scontrini["totale"],
                (ultimo_import_contabile or {}).get("created_at"),
                giacenza_iniziale_vending,
            ),
            dashboard_sales_trend(),
        )
        vending = await get_vending_list()
        vend_da_caricare = sum(1 for item in vending if (item.get("proposta") or 0) > 0)
        return {
            "kpi": pivot_result["kpi"],
            "vendite_oggi": {
                "importo": normalize_money(today_sales.get("tot") or 0),
                "pezzi": today_sales.get("pezzi") or 0,
            },
            "totale_versamenti": versamenti["totale"],
            "totale_prelievi": prelievi["totale"],
            "totale_scontrini_vending": scontrini["totale"],
            "giacenza_vending_contanti": saldi["giacenzaVendingContanti"],
            "giacenza_iniziale_vending_contanti": giacenza_iniziale_vending,
            "venduto_negozio_excel": round(venduto_negozio_excel, 2),
            "venduto_negozio_app_contanti": venduto_negozio_app_contanti,
            "rettifiche_venduto_negozio": rettifiche_venduto_negozio,
            "venduto_negozio_contabilizzato": venduto_negozio_contabilizzato,
            "liquidita_residua": liquidita_residua,
            "saldo_cassa": liquidita_residua,
            "stato_baseline_contabile": "VALIDATA_MONGO" if baseline_contabile else "LEGACY_DA_RICONCILIARE",
            "saldi": saldi,
            "andamento_vendite": andamento_vendite,
            "vending_da_caricare": vend_da_caricare,
            "vending_totale": len(vending),
        }

    return {
        "router": router,
        "vending_payment_values": vending_payment_values,
        "latest_historical_vending_date": latest_historical_vending_date,
        "calculate_dashboard_balances": calculate_dashboard_balances,
        "dashboard_balances": dashboard_balances,
        "vending_cash_accounting_snapshot": vending_cash_accounting_snapshot,
        "supplemental_store_cash_sales": supplemental_store_cash_sales,
        "shop_sold_accounting_corrections": shop_sold_accounting_corrections,
        "dashboard_sales_trend": dashboard_sales_trend,
        "sales_period_report": sales_period_report,
        "report_vendite": report_vendite,
        "dashboard": dashboard,
    }
