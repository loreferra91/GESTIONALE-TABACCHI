import asyncio
import os

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from starlette.requests import Request

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

import backend.server as server
from backend.products_router import catalogue_token


def request_with_operator():
    request = Request({"type": "http", "method": "PATCH", "path": "/", "headers": []})
    request.state.authenticated_user = "test-operatore"
    return request


def isolated_db(monkeypatch):
    database = AsyncMongoMockClient()["sold_correction_test"]
    monkeypatch.setattr(server, "db", database)
    return database


def test_update_changes_shop_sold_stock_and_writes_audit(monkeypatch):
    database = isolated_db(monkeypatch)

    async def exercise():
        original = {
            "id": "product-1",
            "codice": "AMMS395",
            "descrizione": "MARLBORO KS*AST20",
            "prezzo": 6.80,
            "venduti_negozio": 100,
            "venduti_vending": 5,
            "giacenza_negozio": 32,
            "giacenza_vending": 4,
        }
        await database.prodotti.insert_one(original)
        response = await server.update_venduti_negozio(
            "product-1",
            server.VendutiNegozioIn(venduti_negozio=120, valore_atteso=100),
            request_with_operator(),
        )
        product = await database.prodotti.find_one({"id": "product-1"}, {"_id": 0})
        audit = await database.rettifiche_venduti.find_one({}, {"_id": 0})
        return response, product, audit

    response, product, audit = asyncio.run(exercise())

    assert response["venduti_negozio"] == 120
    assert response["venduti_totale"] == 125
    assert product["venduti_negozio"] == 120
    assert product["venduti_vending"] == 5
    assert response["giacenza_negozio"] == 12
    assert product["giacenza_negozio"] == 12
    assert product["giacenza_vending"] == 4
    assert audit["valore_precedente"] == 100
    assert audit["valore_nuovo"] == 120
    assert audit["delta_quantita"] == 20
    assert audit["prezzo_unitario"] == 6.8
    assert audit["importo_contabile"] == 136.0
    assert audit["delta_giacenza_negozio"] == -20
    assert audit["giacenza_precedente"] == 32
    assert audit["giacenza_nuova"] == 12
    assert audit["operatore"] == "test-operatore"


def test_sold_correction_cannot_make_shop_stock_negative(monkeypatch):
    database = isolated_db(monkeypatch)

    async def exercise():
        await database.prodotti.insert_one({"id": "p1", "codice": "P1", "venduti_negozio": 3, "giacenza_negozio": 1})
        with pytest.raises(HTTPException) as exc:
            await server.update_venduti_negozio(
                "p1", server.VendutiNegozioIn(venduti_negozio=5, valore_atteso=3),
                request_with_operator(),
            )
        assert exc.value.status_code == 409
        assert (await database.prodotti.find_one({"id": "p1"}))["giacenza_negozio"] == 1
        assert await database.rettifiche_venduti.count_documents({}) == 0
    asyncio.run(exercise())


def test_decrease_writes_negative_accounting_correction(monkeypatch):
    database = isolated_db(monkeypatch)

    async def exercise():
        await database.prodotti.insert_one({
            "id": "product-1",
            "codice": "AMMS395",
            "prezzo": 6.80,
            "venduti_negozio": 100,
            "venduti_vending": 5,
            "giacenza_negozio": 12,
            "giacenza_vending": 4,
        })
        response = await server.update_venduti_negozio(
            "product-1",
            server.VendutiNegozioIn(venduti_negozio=97, valore_atteso=100),
            request_with_operator(),
        )
        product = await database.prodotti.find_one({"id": "product-1"}, {"_id": 0})
        audit = await database.rettifiche_venduti.find_one({}, {"_id": 0})
        return response, product, audit

    response, product, audit = asyncio.run(exercise())

    assert response["giacenza_negozio"] == 15
    assert product["giacenza_negozio"] == 15
    assert product["giacenza_vending"] == 4
    assert audit["delta_quantita"] == -3
    assert audit["importo_contabile"] == -20.4
    assert audit["delta_giacenza_negozio"] == 3
    assert audit["giacenza_precedente"] == 12
    assert audit["giacenza_nuova"] == 15


def test_update_rejects_stale_value_without_overwriting(monkeypatch):
    database = isolated_db(monkeypatch)

    async def exercise():
        await database.prodotti.insert_one({
            "id": "product-1",
            "codice": "AMMS395",
            "venduti_negozio": 101,
            "venduti_vending": 5,
        })
        with pytest.raises(HTTPException) as exc_info:
            await server.update_venduti_negozio(
                "product-1",
                server.VendutiNegozioIn(venduti_negozio=120, valore_atteso=100),
                request_with_operator(),
            )
        product = await database.prodotti.find_one({"id": "product-1"}, {"_id": 0})
        audits = await database.rettifiche_venduti.count_documents({})
        return exc_info.value, product, audits

    error, product, audits = asyncio.run(exercise())

    assert error.status_code == 409
    assert product["venduti_negozio"] == 101
    assert audits == 0


def test_update_rejects_negative_values_before_database_write():
    with pytest.raises(ValueError):
        server.VendutiNegozioIn(venduti_negozio=-1, valore_atteso=0)


def test_regular_product_update_preserves_both_sold_counters(monkeypatch):
    database = isolated_db(monkeypatch)

    async def exercise():
        await database.prodotti.insert_one({
            "id": "product-1",
            "codice": "10",
            "descrizione": "ACCENDINI",
            "categoria": "ACCESSORI",
            "prezzo": 1,
            "venduti_negozio": 373,
            "venduti_vending": 29,
            "giacenza_negozio": 78,
            "giacenza_vending": 4,
        })
        await server.update_prodotto("product-1", server.ProdottoIn(
            codice="10",
            descrizione="ACCENDINI NUOVI",
            categoria="ACCESSORI",
            prezzo=1.20,
            giacenza_negozio=78,
            versione=0,
            giacenza_attesa=78,
            catalogo_versione=catalogue_token(await database.prodotti.find_one({"id": "product-1"})),
        ))
        return await database.prodotti.find_one({"id": "product-1"}, {"_id": 0})

    product = asyncio.run(exercise())

    assert product["descrizione"] == "ACCENDINI NUOVI"
    assert product["venduti_negozio"] == 373
    assert product["venduti_vending"] == 29


def test_product_code_change_rejects_assigned_vending_column(monkeypatch):
    database = isolated_db(monkeypatch)

    async def exercise():
        await database.prodotti.insert_one({
            "id": "product-1", "codice": "OLD", "descrizione": "Prodotto",
            "giacenza_negozio": 0, "giacenza_vending": 4,
        })
        await database.vending.insert_one({
            "id": "column-1", "colonna": "A01", "codice": "OLD", "giacenza": 4,
        })
        with pytest.raises(HTTPException) as error:
            await server.update_prodotto("product-1", server.ProdottoIn(
                codice="NEW", descrizione="Prodotto", giacenza_negozio=0,
                versione=0,
                giacenza_attesa=0,
                catalogo_versione=catalogue_token(await database.prodotti.find_one({"id": "product-1"})),
            ))
        return error.value, await database.prodotti.find_one({"id": "product-1"})

    error, product = asyncio.run(exercise())
    assert error.status_code == 409
    assert product["codice"] == "OLD"


def test_legacy_product_without_shop_stock_can_be_updated(monkeypatch):
    database = isolated_db(monkeypatch)

    async def exercise():
        await database.prodotti.insert_one({
            "id": "legacy-product", "codice": "P1", "descrizione": "Legacy",
        })
        await server.update_prodotto("legacy-product", server.ProdottoIn(
            codice="P1", descrizione="Updated", giacenza_negozio=0,
            versione=0,
            giacenza_attesa=0,
            catalogo_versione=catalogue_token(await database.prodotti.find_one({"id": "legacy-product"})),
        ))
        return await database.prodotti.find_one({"id": "legacy-product"})

    product = asyncio.run(exercise())
    assert product["descrizione"] == "Updated"
    assert product["giacenza_negozio"] == 0


@pytest.mark.parametrize("field", ["acquistati", "venduti_negozio", "venduti_vending", "giacenza_negozio", "giacenza_vending"])
def test_product_input_rejects_negative_inventory_values(field):
    with pytest.raises(ValueError):
        server.ProdottoIn(codice="P1", descrizione="Prodotto", **{field: -1})
