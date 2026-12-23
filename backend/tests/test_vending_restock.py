import asyncio
from io import BytesIO
import os
from types import SimpleNamespace

import openpyxl
import pytest
from fastapi import HTTPException, UploadFile
from mongomock_motor import AsyncMongoMockClient

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

import backend.server as server


def test_vending_import_reconciles_product_stock_from_real_columns(monkeypatch):
    database = AsyncMongoMockClient()["vending_import_reconciliation_test"]
    monkeypatch.setattr(server, "db", database)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append([])
    sheet.append([])
    sheet.append([])
    sheet.append(["F02", "AMMS20154", "TEREA TOURQUOISE", 0, 5, 2])

    async def import_and_read():
        await database.prodotti.insert_one({
            "codice": "AMMS20154",
            "giacenza_negozio": 0,
            "giacenza_vending": -5,
        })
        result = await server._import_vending(sheet)
        product = await database.prodotti.find_one(
            {"codice": "AMMS20154"}, {"_id": 0}
        )
        return result, product

    result, product = asyncio.run(import_and_read())

    assert result["prodotti_riconciliati"] == 1
    assert product["giacenza_negozio"] == 0
    assert product["giacenza_vending"] == 0


class FakeCollection:
    def __init__(self, document=None):
        self.document = document
        self.updates = []

    async def find_one(self, query):
        return self.document

    async def update_one(self, query, update):
        self.updates.append((query, update))
        return SimpleNamespace(matched_count=1)


class FakeListCursor:
    def __init__(self, documents):
        self.documents = documents

    def sort(self, *_args):
        return self

    async def to_list(self, _length):
        return self.documents


class FakeListCollection:
    def __init__(self, documents):
        self.documents = documents

    def find(self, *_args, **_kwargs):
        return FakeListCursor(self.documents)


class FakeMutableCollection(FakeListCollection):
    @staticmethod
    def _matches(document, query):
        for key, expected in query.items():
            actual = document.get(key)
            if isinstance(expected, dict) and "$in" in expected:
                if actual not in expected["$in"]:
                    return False
            elif isinstance(expected, dict) and "$gte" in expected:
                if actual < expected["$gte"]:
                    return False
            elif actual != expected:
                return False
        return True

    def find(self, query=None, *_args, **_kwargs):
        query = query or {}
        return FakeListCursor([d for d in self.documents if self._matches(d, query)])

    async def update_one(self, query, update):
        for document in self.documents:
            if not self._matches(document, query):
                continue
            for key, value in update.get("$inc", {}).items():
                document[key] = document.get(key, 0) + value
            return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


def fake_db(vending, prodotti, reserve=2):
    parametri = FakeListCollection([
        {"nome": "SCORTA_MINIMA_NEGOZIO_VENDING", "valore": reserve},
    ])
    database = AsyncMongoMockClient()["vending_test"]
    return SimpleNamespace(
        vending=vending, prodotti=prodotti, parametri=parametri,
        vending_images=FakeListCollection([]),
        vending_operations=database.vending_operations,
        inventory_movements=database.inventory_movements,
    )


def test_vending_image_is_shared_by_product_code(monkeypatch):
    database = AsyncMongoMockClient()["vending_image_test"]
    monkeypatch.setattr(server, "db", database)
    put_image = next(route.endpoint for route in server.api.routes
                     if route.path == "/api/vending/immagini/{code}" and "PUT" in route.methods)
    get_image = next(route.endpoint for route in server.api.routes
                     if route.path == "/api/vending/immagini/{code}" and "GET" in route.methods)

    async def scenario():
        await database.prodotti.insert_one({"codice": "AMMS123"})
        for column in ("A01", "A02"):
            await database.vending.insert_one({"colonna": column, "codice": "AMMS123", "giacenza": 0})
        uploaded = await put_image("AMMS123", UploadFile(file=BytesIO(b"\xff\xd8\xffimage"), filename="pack.jpg"))
        rows = await server.list_vending()
        response = await get_image("AMMS123")
        return uploaded, rows, response

    uploaded, rows, response = asyncio.run(scenario())
    assert uploaded["immagine_versione"]
    assert all(row["immagine_versione"] == uploaded["immagine_versione"] for row in rows)
    assert response.body == b"\xff\xd8\xffimage"
    assert response.media_type == "image/jpeg"


def restock_body(quantity, suffix="default"):
    return {"quantita": quantity, "idempotency_key": f"restock-test-{suffix}"}


def test_vending_proposals_respect_warehouse_availability(monkeypatch):
    vending = FakeListCollection([
        {"id": "v1", "colonna": "A01", "codice": "P1", "giacenza": 0, "capacita_max": 5, "soglia_minima": 2},
        {"id": "v2", "colonna": "A02", "codice": "P2", "giacenza": 0, "capacita_max": 5, "soglia_minima": 2},
        {"id": "v3", "colonna": "A03", "codice": "P3", "giacenza": 2, "capacita_max": 4, "soglia_minima": 2},
    ])
    prodotti = FakeListCollection([
        {"codice": "P1", "giacenza_negozio": 0},
        {"codice": "P2", "giacenza_negozio": 3},
        {"codice": "P3", "giacenza_negozio": 2},
    ])
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    result = asyncio.run(server.list_vending())

    assert result[0]["proposta"] == 0
    assert result[0]["esito"] == "SCORTA NEGOZIO"
    assert result[1]["fabbisogno"] == 5
    assert result[1]["proposta"] == 1
    assert result[1]["esito"] == "CARICO PARZIALE"
    assert result[2]["fabbisogno"] == 2
    assert result[2]["proposta"] == 0
    assert result[2]["esito"] == "SCORTA NEGOZIO"


def test_vending_proposal_fills_to_capacity_and_leaves_shop_stock(monkeypatch):
    vending = FakeListCollection([
        {"id": "v1", "colonna": "B01", "codice": "P1", "giacenza": 2, "capacita_max": 4, "soglia_minima": 2},
    ])
    prodotti = FakeListCollection([
        {"codice": "P1", "giacenza_negozio": 5},
    ])
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    result = asyncio.run(server.list_vending())

    assert result[0]["fabbisogno"] == 2
    assert result[0]["proposta"] == 2
    assert result[0]["giacenza_magazzino"] == 5
    assert result[0]["esito"] == "DA CARICARE"


def test_vending_proposal_never_consumes_shop_reserve(monkeypatch):
    vending = FakeListCollection([
        {"id": "v1", "colonna": "C01", "codice": "P1", "giacenza": 1, "capacita_max": 5, "soglia_minima": 2},
    ])
    prodotti = FakeListCollection([
        {"codice": "P1", "giacenza_negozio": 5, "giacenza_vending": 1},
    ])
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti, reserve=2))

    result = asyncio.run(server.list_vending())

    assert result[0]["fabbisogno"] == 4
    assert result[0]["proposta"] == 3
    assert result[0]["scorta_minima_negozio"] == 2
    assert result[0]["giacenza_caricabile"] == 3
    assert result[0]["esito"] == "CARICO PARZIALE"


def test_vending_proposals_share_available_stock_between_columns(monkeypatch):
    vending = FakeListCollection([
        {"id": "v1", "colonna": "A01", "codice": "P1", "giacenza": 1, "capacita_max": 5, "soglia_minima": 2},
        {"id": "v2", "colonna": "A02", "codice": "P1", "giacenza": 1, "capacita_max": 5, "soglia_minima": 2},
    ])
    prodotti = FakeListCollection([
        {"codice": "P1", "giacenza_negozio": 7},
    ])
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti, reserve=2))

    result = asyncio.run(server.list_vending())

    assert [row["proposta"] for row in result] == [4, 1]
    assert sum(row["proposta"] for row in result) == 5


def test_restock_rejects_quantity_above_column_capacity(monkeypatch):
    vending = FakeCollection({
        "id": "v1",
        "colonna": "A01",
        "codice": "P1",
        "giacenza": 4,
        "capacita_max": 5,
    })
    prodotti = FakeCollection({"codice": "P1", "giacenza_negozio": 10})
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.ricarica_vending("v1", restock_body(10, "capacity")))

    assert exc.value.status_code == 422
    assert "al massimo 1" in exc.value.detail
    assert vending.updates == []
    assert prodotti.updates == []


def test_restock_fills_to_capacity_and_leaves_remaining_shop_stock(monkeypatch):
    vending = FakeCollection({
        "id": "v1",
        "colonna": "B01",
        "codice": "P1",
        "giacenza": 2,
        "capacita_max": 4,
    })
    prodotti = FakeCollection({"codice": "P1", "giacenza_negozio": 5})
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    result = asyncio.run(server.ricarica_vending("v1", restock_body(2, "fill")))

    assert result["quantita_caricata"] == 2
    assert result["nuova_giacenza"] == 4
    assert result["giacenza_magazzino_residua"] == 3
    assert vending.updates[0][0] == {"id": "v1", "giacenza": 2, "capacita_max": 4}
    assert vending.updates[0][1]["$inc"] == {"giacenza": 2}
    assert vending.updates[0][1]["$set"]["giacenza_sorgente"] == "RICARICA"
    assert vending.updates[0][1]["$set"]["giacenza_aggiornata_il"]
    assert prodotti.updates == [
            ({"codice": "P1", "giacenza_negozio": 5}, {"$inc": {"giacenza_negozio": -2, "giacenza_vending": 2}})
    ]


def test_restock_rejects_when_warehouse_cannot_fill_capacity(monkeypatch):
    vending = FakeCollection({
        "id": "v1",
        "colonna": "A01",
        "codice": "P1",
        "giacenza": 0,
        "capacita_max": 5,
    })
    prodotti = FakeCollection({"codice": "P1", "giacenza_negozio": 3})
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.ricarica_vending("v1", restock_body(5, "reserve")))

    assert exc.value.status_code == 409
    assert "Scorta negozio protetta" in exc.value.detail
    assert vending.updates == []
    assert prodotti.updates == []


def test_restock_rejects_quantity_that_would_consume_shop_reserve(monkeypatch):
    vending = FakeCollection({
        "id": "v1",
        "colonna": "C01",
        "codice": "P1",
        "giacenza": 1,
        "capacita_max": 5,
    })
    prodotti = FakeCollection({"codice": "P1", "giacenza_negozio": 5, "giacenza_vending": 1})
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti, reserve=2))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.ricarica_vending("v1", restock_body(4, "consume-reserve")))

    assert exc.value.status_code == 409
    assert "caricabili 3" in exc.value.detail
    assert vending.updates == []
    assert prodotti.updates == []


def test_restock_accepts_partial_manual_quantity(monkeypatch):
    vending = FakeCollection({
        "id": "v1",
        "colonna": "A01",
        "codice": "P1",
        "giacenza": 2,
        "capacita_max": 5,
    })
    prodotti = FakeCollection({"codice": "P1", "giacenza_negozio": 10})
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    result = asyncio.run(server.ricarica_vending("v1", restock_body(1, "partial")))

    assert result["quantita_caricata"] == 1
    assert result["nuova_giacenza"] == 3
    assert vending.updates[0][0] == {"id": "v1", "giacenza": 2, "capacita_max": 5}
    assert vending.updates[0][1]["$inc"] == {"giacenza": 1}
    assert vending.updates[0][1]["$set"]["giacenza_sorgente"] == "RICARICA"
    assert vending.updates[0][1]["$set"]["giacenza_aggiornata_il"]
    assert prodotti.updates == [
            ({"codice": "P1", "giacenza_negozio": 10}, {"$inc": {"giacenza_negozio": -1, "giacenza_vending": 1}})
    ]


def test_capacity_edit_rejects_restock_that_arrives_after_validation(monkeypatch):
    database = AsyncMongoMockClient()["capacity_edit_race"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.vending.insert_one({
            "id": "v1", "colonna": "A01", "codice": "P1",
            "giacenza": 2, "capacita_max": 5, "soglia_minima": 2,
        })
        collection_type = type(database.vending)
        original_update = collection_type.update_one
        injected = False

        async def concurrent_restock(collection, query, update, *args, **kwargs):
            nonlocal injected
            if collection.name == "vending" and update.get("$set", {}).get("capacita_max") == 3 and not injected:
                injected = True
                await original_update(collection, {"id": "v1"}, {"$inc": {"giacenza": 3}})
            return await original_update(collection, query, update, *args, **kwargs)

        monkeypatch.setattr(collection_type, "update_one", concurrent_restock)
        with pytest.raises(HTTPException) as caught:
            await server.update_vending("v1", {"capacita_max": 3})
        return caught.value, await database.vending.find_one({"id": "v1"})

    error, column = asyncio.run(scenario())
    assert error.status_code == 409
    assert column["giacenza"] == 5
    assert column["capacita_max"] == 5


@pytest.mark.parametrize("complete", [False, True])
def test_restock_rejects_capacity_change_after_validation(monkeypatch, complete):
    database = AsyncMongoMockClient()[f"restock_capacity_race_{complete}"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.vending.insert_one({
            "id": "v1", "colonna": "A01", "codice": "P1",
            "giacenza": 2, "capacita_max": 5, "soglia_minima": 2,
        })
        await database.prodotti.insert_one({
            "codice": "P1", "giacenza_negozio": 10, "giacenza_vending": 2,
        })
        collection_type = type(database.vending)
        original_update = collection_type.update_one
        injected = False

        async def concurrent_capacity_edit(collection, query, update, *args, **kwargs):
            nonlocal injected
            if collection.name == "vending" and "$inc" in update and not injected:
                injected = True
                await original_update(collection, {"id": "v1"}, {"$set": {"capacita_max": 3}})
            return await original_update(collection, query, update, *args, **kwargs)

        monkeypatch.setattr(collection_type, "update_one", concurrent_capacity_edit)
        with pytest.raises(HTTPException) as caught:
            if complete:
                await server.ricarica_vending_completa({
                    "idempotency_key": "capacity-race-complete",
                    "righe": [{"id": "v1", "quantita": 3}],
                })
            else:
                await server.ricarica_vending("v1", restock_body(3, "capacity-race"))
        return (
            caught.value,
            await database.vending.find_one({"id": "v1"}),
            await database.prodotti.find_one({"codice": "P1"}),
        )

    error, column, product = asyncio.run(scenario())
    assert error.status_code == 409
    assert column["giacenza"] == 2
    assert column["capacita_max"] == 3
    assert product["giacenza_negozio"] == 10
    assert product["giacenza_vending"] == 2


def test_restock_rejects_when_warehouse_is_empty(monkeypatch):
    vending = FakeCollection({
        "id": "v1",
        "colonna": "A01",
        "codice": "P1",
        "giacenza": 0,
        "capacita_max": 5,
    })
    prodotti = FakeCollection({"codice": "P1", "giacenza_negozio": 0})
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.ricarica_vending("v1", restock_body(5, "empty")))

    assert exc.value.status_code == 409
    assert vending.updates == []
    assert prodotti.updates == []


@pytest.mark.parametrize("quantita", [0, -1, 1.5, "1.5", "non-numerica"])
def test_restock_rejects_non_positive_or_invalid_quantity(quantita):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.ricarica_vending("v1", restock_body(quantita, f"invalid-{quantita}")))
    assert exc.value.status_code == 422


def test_complete_restock_applies_manual_and_proposed_quantities(monkeypatch):
    vending = FakeMutableCollection([
        {"id": "v1", "colonna": "A01", "codice": "P1", "giacenza": 2, "capacita_max": 5},
        {"id": "v2", "colonna": "A02", "codice": "P2", "giacenza": 1, "capacita_max": 5},
    ])
    prodotti = FakeMutableCollection([
        {"codice": "P1", "giacenza_negozio": 10, "giacenza_vending": 2},
        {"codice": "P2", "giacenza_negozio": 8, "giacenza_vending": 1},
    ])
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    result = asyncio.run(server.ricarica_vending_completa({
        "idempotency_key": "bulk-restock-success",
        "righe": [
            {"id": "v1", "quantita": 1},
            {"id": "v2", "quantita": 4},
        ],
    }))

    assert result["colonne_caricate"] == 2
    assert result["pezzi_caricati"] == 5
    assert vending.documents[0]["giacenza"] == 3
    assert vending.documents[1]["giacenza"] == 5
    assert prodotti.documents[0]["giacenza_negozio"] == 9
    assert prodotti.documents[0]["giacenza_vending"] == 3
    assert prodotti.documents[1]["giacenza_negozio"] == 4
    assert prodotti.documents[1]["giacenza_vending"] == 5


def test_complete_restock_validates_all_rows_before_updates(monkeypatch):
    vending = FakeMutableCollection([
        {"id": "v1", "colonna": "A01", "codice": "P1", "giacenza": 2, "capacita_max": 5},
        {"id": "v2", "colonna": "A02", "codice": "P2", "giacenza": 4, "capacita_max": 5},
    ])
    prodotti = FakeMutableCollection([
        {"codice": "P1", "giacenza_negozio": 10, "giacenza_vending": 2},
        {"codice": "P2", "giacenza_negozio": 10, "giacenza_vending": 4},
    ])
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.ricarica_vending_completa({
            "idempotency_key": "bulk-restock-invalid",
            "righe": [
                {"id": "v1", "quantita": 2},
                {"id": "v2", "quantita": 2},
            ],
        }))

    assert exc.value.status_code == 422
    assert "Colonna A02" in exc.value.detail
    assert vending.documents[0]["giacenza"] == 2
    assert vending.documents[1]["giacenza"] == 4
    assert prodotti.documents[0]["giacenza_negozio"] == 10
    assert prodotti.documents[1]["giacenza_negozio"] == 10


def test_complete_restock_preserves_shop_reserve(monkeypatch):
    vending = FakeMutableCollection([
        {"id": "v1", "colonna": "C01", "codice": "P1", "giacenza": 1, "capacita_max": 5},
    ])
    prodotti = FakeMutableCollection([
        {"codice": "P1", "giacenza_negozio": 5, "giacenza_vending": 1},
    ])
    monkeypatch.setattr(server, "db", fake_db(vending, prodotti, reserve=2))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.ricarica_vending_completa({
            "idempotency_key": "bulk-restock-reserve",
            "righe": [{"id": "v1", "quantita": 4}],
        }))

    assert exc.value.status_code == 409
    assert "caricabili 3" in exc.value.detail
    assert vending.documents[0]["giacenza"] == 1
    assert prodotti.documents[0]["giacenza_negozio"] == 5


def test_create_vending_product_moves_initial_stock_and_preserves_reserve(monkeypatch):
    database = AsyncMongoMockClient()["vending_create_test"]
    monkeypatch.setattr(server, "db", database)

    async def create():
        await database.parametri.insert_one({
            "nome": "SCORTA_MINIMA_NEGOZIO_VENDING",
            "valore": 2,
        })
        await database.prodotti.insert_one({
            "codice": "P1",
            "descrizione": "Prodotto uno",
            "giacenza_negozio": 5,
            "giacenza_vending": 1,
        })
        response = await server.create_vending_column(server.VendingCreateIn(
            colonna="c01",
            codice="P1",
            capacita_max=5,
            soglia_minima=2,
            giacenza_iniziale=3,
        ))
        product = await database.prodotti.find_one({"codice": "P1"}, {"_id": 0})
        column = await database.vending.find_one({"colonna": "C01"}, {"_id": 0})
        return response, product, column

    response, product, column = asyncio.run(create())

    assert response["colonna"] == "C01"
    assert response["giacenza"] == 3
    assert response["giacenza_magazzino"] == 2
    assert product["giacenza_negozio"] == 2
    assert product["giacenza_vending"] == 4
    assert column["descrizione"] == "Prodotto uno"


def test_create_vending_product_rejects_initial_stock_that_consumes_reserve(monkeypatch):
    database = AsyncMongoMockClient()["vending_create_reserve_test"]
    monkeypatch.setattr(server, "db", database)

    async def create():
        await database.parametri.insert_one({
            "nome": "SCORTA_MINIMA_NEGOZIO_VENDING",
            "valore": 2,
        })
        await database.prodotti.insert_one({
            "codice": "P1",
            "descrizione": "Prodotto uno",
            "giacenza_negozio": 5,
            "giacenza_vending": 1,
        })
        return await server.create_vending_column(server.VendingCreateIn(
            colonna="C01",
            codice="P1",
            capacita_max=5,
            soglia_minima=2,
            giacenza_iniziale=4,
        ))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(create())

    assert exc.value.status_code == 409
    assert "caricabili 3" in exc.value.detail
    assert asyncio.run(database.vending.count_documents({})) == 0


def test_create_vending_product_rejects_duplicate_column(monkeypatch):
    database = AsyncMongoMockClient()["vending_create_duplicate_test"]
    monkeypatch.setattr(server, "db", database)

    async def create():
        await database.parametri.insert_one({
            "nome": "SCORTA_MINIMA_NEGOZIO_VENDING",
            "valore": 2,
        })
        await database.prodotti.insert_one({
            "codice": "P1",
            "descrizione": "Prodotto uno",
            "giacenza_negozio": 5,
            "giacenza_vending": 1,
        })
        await database.vending.insert_one({"id": "existing", "colonna": "C01"})
        return await server.create_vending_column(server.VendingCreateIn(
            colonna="C01",
            codice="P1",
        ))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(create())

    assert exc.value.status_code == 409
    assert "già presente" in exc.value.detail
