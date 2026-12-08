import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

import backend.server as server


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    async def to_list(self, _length):
        return self.documents


class FakeOperationLocks:
    def __init__(self):
        self.docs = {}

    async def insert_one(self, document):
        key = document["_id"]
        if key in self.docs:
            raise DuplicateKeyError("duplicate lock")
        self.docs[key] = dict(document)

    async def delete_one(self, query):
        key = query["_id"]
        if self.docs.get(key, {}).get("token") == query.get("token"):
            self.docs.pop(key)
            return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)


class FakeProducts:
    def __init__(self, documents):
        self.documents = documents
        self.updates = []

    def find(self, *_args, **_kwargs):
        return FakeCursor(self.documents)

    async def update_one(self, *args, **kwargs):
        self.updates.append((args, kwargs))


class FakeAggregateCollection:
    def __init__(self, aggregate_results=None, latest_date="2026-09-28T00:00:00"):
        self.aggregate_results = list(aggregate_results or [])
        self.latest_date = latest_date

    def aggregate(self, _pipeline):
        rows = self.aggregate_results.pop(0) if self.aggregate_results else []
        return FakeCursor(rows)

    async def find_one(self, *_args, **_kwargs):
        return {"data": self.latest_date} if self.latest_date else None


class FakeBatchCollection:
    def __init__(self):
        self.docs = {}
        self.deleted = []

    async def find_one(self, query, *_args, **_kwargs):
        return self.docs.get(query["batch_key"])

    async def insert_one(self, doc):
        self.docs[doc["batch_key"]] = dict(doc)

    async def update_one(self, query, update):
        for document in self.docs.values():
            if all(document.get(key) == value for key, value in query.items()):
                document.update(update["$set"])
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)

    async def delete_one(self, query):
        self.deleted.append(query)
        for key, document in list(self.docs.items()):
            if all(document.get(field) == value for field, value in query.items()):
                self.docs.pop(key)


class MutatingFakeBatchCollection(FakeBatchCollection):
    async def insert_one(self, doc):
        await super().insert_one(doc)
        doc["_id"] = object()


class FakeRowsCollection:
    def __init__(self, fail_on=None):
        self.docs = []
        self.deleted = []
        self.fail_on = fail_on

    async def insert_one(self, doc):
        if self.fail_on is not None and len(self.docs) + 1 == self.fail_on:
            raise RuntimeError("row insert failed")
        self.docs.append(dict(doc))

    async def delete_many(self, query):
        self.deleted.append(query)
        ids = set(query.get("id", {}).get("$in", []))
        self.docs = [d for d in self.docs if d.get("id") not in ids and ("batch_id" not in query or d.get("batch_id") != query["batch_id"])]


def base_params(**overrides):
    params = {
        "SOGLIA_ALLERT_PCT": 0.35,
        "GIORNI_COPERTURA_MIN": 7,
        "GIORNI_COPERTURA_TARGET": 14,
        "AUTO_ORDER_FINESTRA_BREVE_GG": 10,
        "AUTO_ORDER_FINESTRA_LUNGA_GG": 30,
        "AUTO_ORDER_PESO_BREVE": 0.7,
        "AUTO_ORDER_MIN_VENDUTO_BREVE": 2,
        "AUTO_ORDER_MIN_VENDUTO_LUNGO": 4,
        "AUTO_ORDER_FATTORE_SICUREZZA": 1.0,
        "LOTTO_ACCESSORI": 1,
        "LOTTO_SIGARETTE": 10,
        "LOTTO_ELETTRONICHE": 5,
    }
    params.update(overrides)
    return params


def product(codice, **overrides):
    doc = {
        "codice": codice,
        "descrizione": codice,
        "categoria": "ACCESSORI",
        "prezzo": 1.0,
        "acquistati": 0,
        "venduti_negozio": 0,
        "venduti_vending": 0,
        "giacenza_negozio": 0,
        "giacenza_vending": 0,
    }
    doc.update(overrides)
    return doc


def run_auto_order(monkeypatch, products, params=None, app_sales=None, imported_sales=None, orders=None):
    async def fake_get_params():
        return params or base_params()

    monkeypatch.setattr(server, "get_params", fake_get_params)
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            prodotti=FakeProducts(products),
            vendite=FakeAggregateCollection(app_sales or [[], []]),
            db_storico_vend=FakeAggregateCollection(imported_sales or [[], []], latest_date=None),
            storico_ordini=FakeAggregateCollection([orders or []], latest_date=None),
        ),
    )
    return asyncio.run(server.auto_order())


def test_excel_remaining_stock_is_normalized_once():
    assert server.physical_shop_stock_from_excel(20, 5, 3) == 12
    assert server.physical_shop_stock_from_excel(4, 5, 0) == -1


def test_zero_params_are_not_replaced_by_defaults(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("ZERO", giacenza_negozio=0)],
        params=base_params(AUTO_ORDER_PESO_BREVE=0, AUTO_ORDER_MIN_VENDUTO_BREVE=0, AUTO_ORDER_MIN_VENDUTO_LUNGO=0),
        app_sales=[[], [{"_id": "ZERO", "tot": 30}]],
    )

    row = next(r for r in result["righe"] if r["codice"] == "ZERO")
    assert row["domanda_gg"] == 1
    assert row["qta_da_ordinare"] == 14


def test_short_only_weight_falls_back_to_any_long_demand(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("AMMS451", categoria="SIGARETTE", giacenza_negozio=0)],
        params=base_params(
            AUTO_ORDER_FINESTRA_BREVE_GG=7,
            AUTO_ORDER_PESO_BREVE=1,
            AUTO_ORDER_MIN_VENDUTO_LUNGO=999,
            AUTO_ORDER_FATTORE_SICUREZZA=1.3,
        ),
        app_sales=[[], [{"_id": "AMMS451", "tot": 36}]],
    )

    row = next(r for r in result["righe"] if r["codice"] == "AMMS451")
    assert row["venduto_breve"] == 0
    assert row["venduto_lungo"] == 36
    assert row["domanda_gg"] == 1.2
    assert row["domanda_fallback_lunga"] is True
    assert row["copertura_gg"] == 0
    assert row["qta_da_ordinare"] == 30
    assert "DOMANDA DA 30GG" in row["motivo"]


@pytest.mark.parametrize("stock", [0, 9])
def test_no_sales_below_order_lot_requires_manual_check(monkeypatch, stock):
    result = run_auto_order(
        monkeypatch,
        [product("NO_SALES", categoria="SIGARETTE", giacenza_negozio=stock)],
    )

    row = next(r for r in result["esclusi"] if r["codice"] == "NO_SALES")
    assert row["stato"] == "CONTROLLO MANUALE"
    assert row["qta_da_ordinare"] == 0
    assert "NESSUNA VENDITA" in row["motivo"]
    assert "LOTTO 10" in row["motivo"]


def test_no_sales_at_order_lot_does_not_require_manual_check(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("NO_SALES_OK", categoria="SIGARETTE", giacenza_negozio=10)],
    )

    row = next(r for r in result["esclusi"] if r["codice"] == "NO_SALES_OK")
    assert row["stato"] == "NESSUN ORDINE"
    assert row["qta_da_ordinare"] == 0


def test_single_long_sale_is_analyzed_even_below_legacy_threshold(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("ONE_SALE", categoria="SIGARETTE", giacenza_negozio=0)],
        params=base_params(AUTO_ORDER_PESO_BREVE=1, AUTO_ORDER_MIN_VENDUTO_LUNGO=999),
        app_sales=[[], [{"_id": "ONE_SALE", "tot": 1}]],
    )

    row = next(r for r in result["righe"] if r["codice"] == "ONE_SALE")
    assert row["venduto_lungo"] == 1
    assert row["domanda_gg"] > 0
    assert row["stato"] == "ORDINA ORA"
    assert row["qta_da_ordinare"] == 10


def test_anomaly_with_sufficient_sales_is_excluded(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("NEG", giacenza_negozio=-1)],
        app_sales=[[{"_id": "NEG", "tot": 10}], [{"_id": "NEG", "tot": 30}]],
    )

    assert not any(r["codice"] == "NEG" for r in result["righe"])
    row = next(r for r in result["esclusi"] if r["codice"] == "NEG")
    assert row["stato"] == "ANOMALIA"
    assert row["qta_da_ordinare"] == 0


def test_restock_then_auto_order_does_not_double_subtract_vending(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("RESTOCK", giacenza_negozio=6, giacenza_vending=5, venduti_vending=10)],
        app_sales=[[{"_id": "RESTOCK", "tot": 10}], [{"_id": "RESTOCK", "tot": 30}]],
    )

    row = next(r for r in result["righe"] if r["codice"] == "RESTOCK")
    assert row["magazzino_reale"] == 6
    assert row["magazzino_reale_lordo"] == 6
    assert row["qta_da_ordinare"] == 5
    assert row["scorta_riservata"] == 2
    assert row["posizione_inventariale"] == 11


def test_excel_history_never_overrides_native_sales(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("SRC", giacenza_negozio=0)],
        params=base_params(AUTO_ORDER_PESO_BREVE=0, AUTO_ORDER_MIN_VENDUTO_BREVE=99, AUTO_ORDER_MIN_VENDUTO_LUNGO=4),
        app_sales=[[{"_id": "SRC", "tot": 99}], [{"_id": "SRC", "tot": 99}]],
        imported_sales=[[], [{"_id": "SRC", "tot": 30}]],
    )

    row = next(r for r in [*result["righe"], *result["esclusi"]] if r["codice"] == "SRC")
    assert row["fonte_domanda"] == "VENDITE"
    assert row["venduto_breve"] == 99
    assert row["venduto_lungo"] == 99


def test_configurable_windows_and_compat_fields(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("WIN", giacenza_negozio=0)],
        params=base_params(AUTO_ORDER_FINESTRA_BREVE_GG=5, AUTO_ORDER_FINESTRA_LUNGA_GG=20),
        app_sales=[[{"_id": "WIN", "tot": 5}], [{"_id": "WIN", "tot": 20}]],
    )

    row = next(r for r in result["righe"] if r["codice"] == "WIN")
    assert result["finestra_breve_gg"] == 5
    assert result["finestra_lunga_gg"] == 20
    assert row["venduto_breve"] == row["venduto_10gg"] == 5
    assert row["venduto_lungo"] == row["venduto_30gg"] == 20


def test_recent_demand_surge_is_flagged_without_changing_weighted_formula(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("SURGE", giacenza_negozio=0)],
        app_sales=[[{"_id": "SURGE", "tot": 90}], [{"_id": "SURGE", "tot": 150}]],
    )
    row = next(row for row in result["righe"] if row["codice"] == "SURGE")
    assert row["domanda_precedente_gg"] == 3
    assert row["anomalia_domanda"] is True
    assert row["domanda_gg"] == 7.8
    assert "DOMANDA IN FORTE AUMENTO" in row["motivo"]


def test_configured_lead_and_review_period_trigger_inventory_position_reorder(monkeypatch):
    result = run_auto_order(
        monkeypatch,
        [product("LEAD", giacenza_negozio=30)],
        params=base_params(AUTO_ORDER_LEAD_TIME_GG=10, AUTO_ORDER_REVIEW_PERIOD_GG=7),
        app_sales=[[{"_id": "LEAD", "tot": 30}], [{"_id": "LEAD", "tot": 90}]],
    )
    row = next(row for row in result["righe"] if row["codice"] == "LEAD")
    assert row["modalita_pianificazione"] == "LEAD_TIME"
    assert row["punto_riordino"] == 51
    assert row["qta_da_ordinare"] == 21


async def fake_ao_two_rows():
    return {
        "righe": [
            {"codice": "A", "descrizione": "A", "categoria": "ACCESSORI", "stato": "ORDINA ORA", "anomalia": False, "qta_da_ordinare": 2, "prezzo": 3, "totale": 6, "motivo": "TEST"},
            {"codice": "B", "descrizione": "B", "categoria": "ACCESSORI", "stato": "ORDINA ORA", "anomalia": False, "qta_da_ordinare": 1, "prezzo": 4, "totale": 4, "motivo": "TEST"},
        ],
        "esclusi": [
            {"codice": "X", "descrizione": "X", "categoria": "ACCESSORI", "stato": "ANOMALIA", "anomalia": True, "qta_da_ordinare": 0, "prezzo": 9, "totale": 0, "motivo": "TEST"},
            {"codice": "Y", "descrizione": "Y", "categoria": "ACCESSORI", "stato": "NESSUN ORDINE", "anomalia": False, "qta_da_ordinare": 0, "prezzo": 2, "totale": 0, "motivo": "TEST"},
            {"codice": "U", "descrizione": "U", "categoria": "ACCESSORI", "stato": "CONTROLLO MANUALE", "anomalia": False, "qta_da_ordinare": 0, "quantita_senza_data": 1, "prezzo": 2, "totale": 0, "motivo": "FORNITURA SENZA DATA"},
            {"codice": "P", "descrizione": "P", "categoria": "ACCESSORI", "stato": "ORDINE IN ARRIVO", "anomalia": False, "qta_da_ordinare": 0, "prezzo": 2, "totale": 0, "motivo": "FORNITURA PENDENTE"},
        ],
        "totale": 10,
        "parametri": {},
        "data_riferimento_domanda": "2026-09-28",
        "snapshot_key": "snapshot-1",
    }


def test_confirmation_idempotency_and_no_stock_increment(monkeypatch):
    batches = FakeBatchCollection()
    rows = FakeRowsCollection()
    products = FakeProducts([])
    monkeypatch.setattr(server, "auto_order", fake_ao_two_rows)
    monkeypatch.setattr(server, "db", SimpleNamespace(ordini_fornitore=batches, ordini_fornitore_righe=rows, prodotti=products,
                                                       operation_locks=FakeOperationLocks()))

    first = asyncio.run(server.conferma_auto_order(server.AutoOrderConfermaIn(idempotency_key="key-1")))
    second = asyncio.run(server.conferma_auto_order(server.AutoOrderConfermaIn(idempotency_key="key-1")))

    assert first["ordinati"] == 2
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert len(rows.docs) == 2
    assert products.updates == []


def test_partial_confirmation_failure_rolls_back(monkeypatch):
    batches = FakeBatchCollection()
    rows = FakeRowsCollection(fail_on=2)
    monkeypatch.setattr(server, "auto_order", fake_ao_two_rows)
    locks = FakeOperationLocks()
    monkeypatch.setattr(server, "db", SimpleNamespace(ordini_fornitore=batches, ordini_fornitore_righe=rows, prodotti=FakeProducts([]),
                                                       operation_locks=locks))

    with pytest.raises(HTTPException):
        asyncio.run(server.conferma_auto_order(server.AutoOrderConfermaIn(idempotency_key="key-rollback")))

    assert batches.docs == {}
    assert rows.docs == []
    assert len(batches.deleted) == 1
    assert batches.deleted[0]["status"] == "PROCESSING"
    assert rows.deleted
    assert locks.docs == {}


def test_confirmation_uses_custom_quantities_and_allows_safe_excluded_rows(monkeypatch):
    batches = FakeBatchCollection()
    rows = FakeRowsCollection()
    monkeypatch.setattr(server, "auto_order", fake_ao_two_rows)
    monkeypatch.setattr(server, "db", SimpleNamespace(
        ordini_fornitore=batches,
        ordini_fornitore_righe=rows,
        prodotti=FakeProducts([]),
        operation_locks=FakeOperationLocks(),
    ))

    body = server.AutoOrderConfermaIn(snapshot_key="snapshot-1", righe=[
        server.AutoOrderRigaIn(codice="A", quantita=5),
        server.AutoOrderRigaIn(codice="Y", quantita=3),
    ])
    result = asyncio.run(server.conferma_auto_order(body))

    assert result["ordinati"] == 2
    assert result["totale"] == 21
    assert [(row["codice"], row["quantita"], row["totale"]) for row in rows.docs] == [
        ("A", 5, 15),
        ("Y", 3, 6),
    ]


@pytest.mark.parametrize("code", ["X", "U", "P"])
def test_confirmation_rejects_anomalous_manual_row(monkeypatch, code):
    monkeypatch.setattr(server, "auto_order", fake_ao_two_rows)
    monkeypatch.setattr(server, "db", SimpleNamespace(
        ordini_fornitore=FakeBatchCollection(),
        ordini_fornitore_righe=FakeRowsCollection(),
        prodotti=FakeProducts([]),
        operation_locks=FakeOperationLocks(),
    ))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.conferma_auto_order(server.AutoOrderConfermaIn(snapshot_key="snapshot-1",
            righe=[server.AutoOrderRigaIn(codice=code, quantita=1)]
        )))

    assert exc.value.status_code == 422


def test_confirmation_response_is_not_mutated_by_mongo_insert(monkeypatch):
    batches = MutatingFakeBatchCollection()
    monkeypatch.setattr(server, "auto_order", fake_ao_two_rows)
    monkeypatch.setattr(server, "db", SimpleNamespace(
        ordini_fornitore=batches,
        ordini_fornitore_righe=FakeRowsCollection(),
        prodotti=FakeProducts([]),
        operation_locks=FakeOperationLocks(),
    ))

    result = asyncio.run(server.conferma_auto_order(server.AutoOrderConfermaIn(snapshot_key="snapshot-1",
        righe=[server.AutoOrderRigaIn(codice="A", quantita=2)]
    )))

    assert "_id" not in result
