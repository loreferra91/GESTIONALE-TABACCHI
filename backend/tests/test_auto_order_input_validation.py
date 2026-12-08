"""Auto-Order inputs must fail visibly when legacy values are malformed."""
import asyncio
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import openpyxl
import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

from backend import server
from backend.auto_order_planning import reconcile_sales
from backend.forecasting.demand_models import NativeSalesAccumulator
from backend.parameters_router import validate_parameter_set


def test_persisted_auto_order_parameters_are_checked_without_rounding():
    with pytest.raises(ValueError, match="LOTTO_SIGARETTE.*intero"):
        validate_parameter_set({"LOTTO_SIGARETTE": 10.5}, auto_order_only=True)
    with pytest.raises(ValueError, match="AUTO_ORDER_FINESTRA_LUNGA_GG.*almeno"):
        validate_parameter_set({"AUTO_ORDER_FINESTRA_BREVE_GG": 30,
                                "AUTO_ORDER_FINESTRA_LUNGA_GG": 7}, auto_order_only=True)
    with pytest.raises(ValueError, match="GIORNI_COPERTURA_TARGET.*almeno"):
        validate_parameter_set({"GIORNI_COPERTURA_MIN": 30}, auto_order_only=True)
    with pytest.raises(ValueError, match="AUTO_ORDER_FINESTRA_LUNGA_GG.*almeno"):
        validate_parameter_set({"AUTO_ORDER_FINESTRA_LUNGA_GG": 7}, auto_order_only=True)


def test_parameter_put_rejects_fractional_and_inverted_values(monkeypatch):
    database = AsyncMongoMockClient()["input_validation"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.parametri.insert_many([
            {"nome": "GIORNI_COPERTURA_MIN", "valore": 7},
            {"nome": "GIORNI_COPERTURA_TARGET", "valore": 14},
            {"nome": "AUTO_ORDER_FINESTRA_BREVE_GG", "valore": 10},
            {"nome": "AUTO_ORDER_FINESTRA_LUNGA_GG", "valore": 30},
        ])
        for name, value in (("LOTTO_SIGARETTE", 10.5),
                            ("AUTO_ORDER_FINESTRA_BREVE_GG", 10.5),
                            ("AUTO_ORDER_FINESTRA_BREVE_GG", 31),
                            ("GIORNI_COPERTURA_MIN", 15)):
            with pytest.raises(HTTPException) as error:
                await server.update_parametro(name, server.ParametroIn(valore=value))
            assert error.value.status_code == 422
        assert await database.parametri.find_one({"nome": "LOTTO_SIGARETTE"}) is None
        assert (await database.parametri.find_one({"nome": "GIORNI_COPERTURA_MIN"}))["valore"] == 7

    asyncio.run(scenario())


def test_legacy_excel_import_rejects_invalid_auto_order_configuration(monkeypatch):
    database = AsyncMongoMockClient()["input_validation_excel"]
    monkeypatch.setattr(server, "db", database)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["nome", "valore"])
    sheet.append(["AUTO_ORDER_FINESTRA_BREVE_GG", 30])
    sheet.append(["AUTO_ORDER_FINESTRA_LUNGA_GG", 7])

    async def scenario():
        await database.parametri.insert_many([
            {"nome": "AUTO_ORDER_FINESTRA_BREVE_GG", "valore": 10},
            {"nome": "AUTO_ORDER_FINESTRA_LUNGA_GG", "valore": 30},
        ])
        with pytest.raises(HTTPException, match="import annullato"):
            await server._import_parametri(sheet)
        assert (await database.parametri.find_one({"nome": "AUTO_ORDER_FINESTRA_BREVE_GG"}))["valore"] == 10
        sheet.cell(3, 2).value = 30
        sheet.cell(2, 2).value = 10.5
        with pytest.raises(HTTPException, match="import annullato"):
            await server._import_parametri(sheet)
        assert (await database.parametri.find_one({"nome": "AUTO_ORDER_FINESTRA_BREVE_GG"}))["valore"] == 10

    asyncio.run(scenario())


def test_fractional_native_sales_are_quality_anomalies():
    day = date(2026, 11, 10)
    collector = NativeSalesAccumulator(day, 30)
    collector.add({"id": "fraction", "codice": "P", "data": day.isoformat(),
                   "canale": "NEGOZIO", "quantita": 1.9})
    totals, evidence = collector.finish()
    assert sum(totals["P"]["NEGOZIO"]) == 0
    assert evidence["P"]["issues"] == ["QUANTITA_NON_VALIDA"]
    row = reconcile_sales([{"_id": {"codice": "P", "day": day.isoformat(),
                                    "canale": "NEGOZIO", "sorgente": "MANUALE"},
                            "tot": 1.9}], day, 10, 30)["P"]
    assert row["venduto_lungo"] == 0
    assert row["qualita_dati"] == "DATI_PARZIALI"
    assert row["anomalie_riconciliazione"] == ["QUANTITA_NON_VALIDA"]


def test_aggregated_fractional_or_negative_sales_do_not_hide_in_integer_sum():
    day = date(2026, 11, 10)
    rows = [
        {"_id": {"codice": "P", "day": day.isoformat(), "canale": "NEGOZIO"},
         "tot": 2, "raw_quantities": [1.5, 0.5]},
        {"_id": {"codice": "N", "day": day.isoformat(), "canale": "NEGOZIO"},
         "tot": 3, "raw_quantities": [-1, 4]},
    ]
    reconciled = reconcile_sales(rows, day, 10, 30)
    assert reconciled["P"]["venduto_lungo"] == 0
    assert reconciled["P"]["anomalie_riconciliazione"] == ["QUANTITA_NON_VALIDA"]
    assert reconciled["N"]["venduto_lungo"] == 0
    assert reconciled["N"]["anomalie_riconciliazione"] == ["VENDITE_NEGATIVE_O_RETTIFICHE"]


def test_persisted_invalid_auto_order_configuration_blocks_proposal(monkeypatch):
    database = AsyncMongoMockClient()["invalid_legacy_auto_order"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.parametri.insert_one({"nome": "LOTTO_SIGARETTE", "valore": 10.5})
        with pytest.raises(HTTPException, match="LOTTO_SIGARETTE") as error:
            await server.auto_order()
        assert error.value.status_code == 422
        await database.parametri.update_one(
            {"nome": "LOTTO_SIGARETTE"}, {"$set": {"valore": 10}}
        )
        await database.parametri.insert_one({"nome": "GIORNI_COPERTURA_MIN", "valore": 30})
        with pytest.raises(HTTPException, match="GIORNI_COPERTURA_TARGET") as error:
            await server.auto_order()
        assert error.value.status_code == 422
        await database.parametri.update_one(
            {"nome": "LOTTO_SIGARETTE"}, {"$set": {"valore": "n/a"}}
        )
        with pytest.raises(HTTPException, match="LOTTO_SIGARETTE") as error:
            await server.auto_order()
        assert error.value.status_code == 422

    asyncio.run(scenario())


def test_unrelated_malformed_legacy_parameter_does_not_block_auto_order(monkeypatch):
    database = AsyncMongoMockClient()["malformed_non_auto_order_parameter"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.parametri.insert_one({"nome": "VENDITE_GIORNALIERE_MESE", "valore": "n/a"})
        proposal = await server.auto_order()
        assert proposal["data_quality"] == "DATI_PARZIALI"
        assert "VENDITE_GIORNALIERE_MESE" not in await server.get_params()

    asyncio.run(scenario())


def test_parameter_put_rejects_partial_inverted_configuration(monkeypatch):
    database = AsyncMongoMockClient()["partial_parameter_put"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        for name, value in (("GIORNI_COPERTURA_MIN", 30),
                            ("AUTO_ORDER_FINESTRA_LUNGA_GG", 7)):
            with pytest.raises(HTTPException, match="deve essere almeno") as error:
                await server.update_parametro(name, server.ParametroIn(valore=value))
            assert error.value.status_code == 422
            assert await database.parametri.find_one({"nome": name}) is None

    asyncio.run(scenario())


def test_future_sales_do_not_advance_watermark_or_quality(monkeypatch):
    database = AsyncMongoMockClient()["future_sale_watermark"]
    monkeypatch.setattr(server, "db", database)
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def scenario():
        await database.prodotti.insert_one({
            "codice": "P", "descrizione": "P", "categoria": "SIGARETTE",
            "prezzo": 5, "giacenza_negozio": 1,
        })
        await database.vendite.insert_one({
            "codice": "P", "data": (today + timedelta(days=5)).isoformat() + "T12:00:00",
            "quantita": 10, "canale": "NEGOZIO", "sorgente": "MANUALE",
        })
        proposal = await server.auto_order()
        assert proposal["data_quality"] == "DATI_PARZIALI"
        assert proposal["source_watermarks"]["ultima_vendita_nativa"] is None
        assert proposal["source_watermarks"]["ultima_vendita_csv_vending"] is None
        assert [*proposal["righe"], *proposal["esclusi"]][0]["venduto_lungo"] == 0

    asyncio.run(scenario())


def test_future_sale_does_not_override_valid_recent_watermark(monkeypatch):
    database = AsyncMongoMockClient()["future_and_valid_sale_watermark"]
    monkeypatch.setattr(server, "db", database)
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def scenario():
        await database.prodotti.insert_one({
            "codice": "P", "descrizione": "P", "categoria": "SIGARETTE",
            "prezzo": 5, "giacenza_negozio": 1,
        })
        await database.vendite.insert_many([
            {"codice": "P", "data": today.isoformat() + "T12:00:00",
             "quantita": 2, "canale": "NEGOZIO", "sorgente": "MANUALE"},
            {"codice": "P", "data": (today + timedelta(days=5)).isoformat() + "T12:00:00",
             "quantita": 20, "canale": "NEGOZIO", "sorgente": "MANUALE"},
        ])
        proposal = await server.auto_order()
        assert proposal["source_watermarks"]["ultima_vendita_nativa"] == today.isoformat() + "T12:00:00"
        assert proposal["data_quality"] == "DATI_AFFIDABILI"
        assert [*proposal["righe"], *proposal["esclusi"]][0]["venduto_lungo"] == 2

    asyncio.run(scenario())


def test_negative_raw_vending_stock_blocks_auto_order(monkeypatch):
    database = AsyncMongoMockClient()["negative_vending_auto_order"]
    monkeypatch.setattr(server, "db", database)
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def scenario():
        await database.prodotti.insert_one({
            "codice": "P", "descrizione": "P", "categoria": "SIGARETTE",
            "prezzo": 5, "giacenza_negozio": 1,
        })
        await database.vending.insert_one({"colonna": "A1", "codice": "P", "giacenza": -2})
        await database.vendite.insert_one({
            "codice": "P", "data": today.isoformat() + "T12:00:00",
            "quantita": 10, "canale": "VENDING", "sorgente": "CSV_VENDING",
            "csv_event_key": "event-1",
        })
        proposal = await server.auto_order()
        assert proposal["righe"] == []
        row = proposal["esclusi"][0]
        assert row["giacenza_vending"] == 0  # aggregation still clamps the physical cache
        assert row["anomalia"] is True
        assert row["stato"] == "ANOMALIA"
        assert "STOCK VENDING FISICO NEGATIVO" in row["motivo"]
        assert proposal["n_anomalie_stock"] == 1

    asyncio.run(scenario())
