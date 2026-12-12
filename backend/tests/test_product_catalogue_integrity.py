"""Regression checks for catalogue edits that must preserve operational history."""
import asyncio
import os

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

from backend import server
from backend.products_router import catalogue_token


def isolated_db(monkeypatch):
    database = AsyncMongoMockClient()["product_catalogue_integrity"]
    monkeypatch.setattr(server, "db", database)
    return database


def test_catalogue_edit_preserves_purchases_and_rejects_stale_version(monkeypatch):
    db = isolated_db(monkeypatch)

    async def scenario():
        await db.prodotti.insert_one({
            "id": "p1", "codice": "P1", "descrizione": "Originale", "categoria": "ACCESSORI",
            "prezzo": 1, "acquistati": 12, "giacenza_negozio": 5,
        })
        original_token = catalogue_token(await db.prodotti.find_one({"id": "p1"}))
        first = await server.update_prodotto("p1", server.ProdottoIn(
            codice="P1", descrizione="Aggiornato", prezzo=2,
            giacenza_negozio=5, giacenza_attesa=5, versione=0,
            catalogo_versione=original_token,
        ))
        with pytest.raises(HTTPException) as stale:
            await server.update_prodotto("p1", server.ProdottoIn(
                codice="P1", descrizione="Modifica concorrente", prezzo=3,
                giacenza_negozio=5, giacenza_attesa=5, versione=0,
                catalogo_versione=original_token,
            ))
        return first, stale.value, await db.prodotti.find_one({"id": "p1"}, {"_id": 0})

    first, error, stored = asyncio.run(scenario())
    assert first["versione"] == stored["versione"] == 1
    assert stored["acquistati"] == 12
    assert stored["descrizione"] == "Aggiornato"
    assert error.status_code == 409


def test_catalogue_edit_requires_version(monkeypatch):
    db = isolated_db(monkeypatch)

    async def scenario():
        await db.prodotti.insert_one({"id": "p1", "codice": "P1", "descrizione": "Uno"})
        with pytest.raises(HTTPException) as caught:
            await server.update_prodotto("p1", server.ProdottoIn(codice="P1", descrizione="Due"))
        return caught.value, await db.prodotti.find_one({"id": "p1"}, {"_id": 0})

    error, stored = asyncio.run(scenario())
    assert error.status_code == 409
    assert stored["descrizione"] == "Uno"


def test_code_change_rejects_historical_sale_without_stock(monkeypatch):
    db = isolated_db(monkeypatch)

    async def scenario():
        await db.prodotti.insert_one({"id": "p1", "codice": "OLD", "descrizione": "Uno", "giacenza_negozio": 0})
        await db.vendite.insert_one({"id": "s1", "codice": "OLD", "quantita": 1})
        with pytest.raises(HTTPException) as caught:
            await server.update_prodotto("p1", server.ProdottoIn(
                codice="NEW", descrizione="Uno", giacenza_negozio=0,
                giacenza_attesa=0, versione=0,
                catalogo_versione=catalogue_token(await db.prodotti.find_one({"id": "p1"})),
            ))
        return caught.value, await db.prodotti.find_one({"id": "p1"}, {"_id": 0})

    error, stored = asyncio.run(scenario())
    assert error.status_code == 409
    assert stored["codice"] == "OLD"


def test_catalogue_edit_rejects_stock_changed_by_sale(monkeypatch):
    db = isolated_db(monkeypatch)

    async def scenario():
        await db.prodotti.insert_one({
            "id": "p1", "codice": "P1", "descrizione": "Uno",
            "giacenza_negozio": 4, "versione": 0,
        })
        with pytest.raises(HTTPException) as caught:
            await server.update_prodotto("p1", server.ProdottoIn(
                codice="P1", descrizione="Due", giacenza_negozio=5,
                giacenza_attesa=5, versione=0,
                catalogo_versione=catalogue_token(await db.prodotti.find_one({"id": "p1"})),
            ))
        return caught.value, await db.prodotti.find_one({"id": "p1"}, {"_id": 0})

    error, stored = asyncio.run(scenario())
    assert error.status_code == 409
    assert stored["giacenza_negozio"] == 4
    assert stored["descrizione"] == "Uno"


def test_catalogue_edit_rejects_price_changed_by_fit_sync(monkeypatch):
    db = isolated_db(monkeypatch)

    async def scenario():
        await db.prodotti.insert_one({
            "id": "p1", "codice": "P1", "descrizione": "Uno",
            "categoria": "ACCESSORI", "prezzo": 1, "giacenza_negozio": 0,
        })
        old_token = catalogue_token(await db.prodotti.find_one({"id": "p1"}))
        await db.prodotti.update_one({"id": "p1"}, {"$set": {"prezzo": 2}})
        with pytest.raises(HTTPException) as caught:
            await server.update_prodotto("p1", server.ProdottoIn(
                codice="P1", descrizione="Due", prezzo=1,
                giacenza_negozio=0, giacenza_attesa=0, versione=0,
                catalogo_versione=old_token,
            ))
        return caught.value, await db.prodotti.find_one({"id": "p1"}, {"_id": 0})

    error, stored = asyncio.run(scenario())
    assert error.status_code == 409
    assert stored["prezzo"] == 2
    assert stored["descrizione"] == "Uno"


def test_catalogue_edit_cas_rejects_price_change_between_read_and_write(monkeypatch):
    db = isolated_db(monkeypatch)

    async def scenario():
        await db.prodotti.insert_one({
            "id": "p1", "codice": "P1", "descrizione": "Uno",
            "categoria": "ACCESSORI", "prezzo": 1, "giacenza_negozio": 0,
        })
        token = catalogue_token(await db.prodotti.find_one({"id": "p1"}))
        collection_type = type(db.prodotti)
        original_update = collection_type.update_one
        injected = False

        async def change_price_before_catalogue_write(collection, query, update, *args, **kwargs):
            nonlocal injected
            if collection.name == "prodotti" and not injected:
                injected = True
                await original_update(collection, {"id": "p1"}, {"$set": {"prezzo": 2}})
            return await original_update(collection, query, update, *args, **kwargs)

        monkeypatch.setattr(collection_type, "update_one", change_price_before_catalogue_write)
        with pytest.raises(HTTPException) as caught:
            await server.update_prodotto("p1", server.ProdottoIn(
                codice="P1", descrizione="Due", prezzo=1,
                giacenza_negozio=0, giacenza_attesa=0, versione=0,
                catalogo_versione=token,
            ))
        return caught.value, await db.prodotti.find_one({"id": "p1"}, {"_id": 0})

    error, stored = asyncio.run(scenario())
    assert error.status_code == 409
    assert stored["prezzo"] == 2
    assert stored["descrizione"] == "Uno"


@pytest.mark.parametrize("dependency", ["stock", "history"])
def test_delete_rejects_products_with_operational_dependency(monkeypatch, dependency):
    db = isolated_db(monkeypatch)

    async def scenario():
        product = {"id": "p1", "codice": "P1", "descrizione": "Uno", "giacenza_negozio": 0}
        if dependency == "stock":
            product["giacenza_negozio"] = 2
        await db.prodotti.insert_one(product)
        if dependency == "history":
            await db.storico_ordini.insert_one({"id": "o1", "codice": "P1", "quantita": 1})
        with pytest.raises(HTTPException) as caught:
            await server.delete_prodotto("p1")
        return caught.value, await db.prodotti.count_documents({"id": "p1"})

    error, count = asyncio.run(scenario())
    assert error.status_code == 409
    assert count == 1


def test_delete_unused_product_and_legacy_version_in_list(monkeypatch):
    db = isolated_db(monkeypatch)

    async def scenario():
        await db.prodotti.insert_many([
            {"id": "unused", "codice": "U1", "descrizione": "Unused", "giacenza_negozio": 0},
            {"id": "legacy", "codice": "L1", "descrizione": "Legacy", "giacenza_negozio": 0},
        ])
        listed = await server.list_prodotti()
        deleted = await server.delete_prodotto("unused")
        return listed, deleted, await db.prodotti.count_documents({"id": "unused"})

    listed, deleted, count = asyncio.run(scenario())
    assert {row["versione"] for row in listed} == {0}
    assert deleted == {"ok": True}
    assert count == 0
