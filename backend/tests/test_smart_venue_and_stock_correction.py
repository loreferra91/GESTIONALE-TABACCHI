import asyncio
import hashlib
import os
import re
from types import SimpleNamespace

import pytest
import openpyxl
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from mongomock_motor import AsyncMongoMockClient

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

import backend.server as server


def previewed_bulk(text):
    return server.SmartVenueBulkIn(
        testo=text,
        preview_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def test_smart_venue_import_requires_matching_preview(monkeypatch):
    isolated_db(monkeypatch)
    text = "111 - PRODOTTO - 2982 - Sigarette\t5.30\t2\t10.60"

    async def scenario():
        preview = await server.preview_smart_venue_bulk(server.SmartVenueBulkIn(testo=text))
        with pytest.raises(HTTPException) as missing:
            await server.import_smart_venue_bulk(server.SmartVenueBulkIn(testo=text))
        with pytest.raises(HTTPException) as changed:
            await server.import_smart_venue_bulk(server.SmartVenueBulkIn(
                testo=text + "\n", preview_sha256=preview["preview_sha256"],
            ))
        return preview, missing.value, changed.value

    preview, missing, changed = asyncio.run(scenario())
    assert preview["preview_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert missing.status_code == changed.status_code == 409


def test_manual_order_cancellation_compensates_stock_purchase_and_smart_venue(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_one({
            "id": "p1", "codice": "P1", "descrizione": "Prodotto",
            "giacenza_negozio": 10, "acquistati": 30,
        })
        await database.smart_venue.insert_one({"id": "sv1", "codice": "P1", "smart_venue": 4})
        created = await server.add_ordine(server.OrdineIn(
            data="2026-10-19", codice="P1", descrizione="Prodotto",
                quantita=3, prezzo=5, idempotency_key="manual-order-cancel-001",
        ))
        cancelled = await server.del_ordine(created["id"])
        repeated = await server.del_ordine(created["id"])
        return (
            cancelled,
            repeated,
            await database.prodotti.find_one({"codice": "P1"}, {"_id": 0}),
            await database.smart_venue.find_one({"codice": "P1"}, {"_id": 0}),
            await database.storico_ordini.find_one({"id": created["id"]}, {"_id": 0}),
            await database.storico_ordini.count_documents({"annullato": {"$ne": True}}),
        )

    cancelled, repeated, product, smart, order, active_orders = asyncio.run(scenario())

    assert cancelled == {"ok": True, "gia_annullato": False, "id": order["id"]}
    assert repeated == {"ok": True, "gia_annullato": True, "id": order["id"]}
    assert product["giacenza_negozio"] == 10
    assert product["acquistati"] == 30
    assert smart["smart_venue"] == 4
    assert order["annullato"] is True
    assert active_orders == 0


def test_bulk_text_parser_groups_multiple_barcodes_by_adm_code():
    text = (
        "4033100045844 - BENSON BLUE - 02982 - Sigarette\n"
        "5.30\n2\n10.60\n"
        "80919599 - BENSON BLUE AST20 - 02982 - Sigarette\n"
        "5.30\n3\n15.90\n"
    )

    parsed = server._parse_smart_venue_bulk_text(text)

    assert parsed["errori"] == []
    assert parsed["record"] == 2
    assert parsed["righe"] == [{
        "codice": "AMMS2982",
        "descrizione": "BENSON BLUE",
        "categoria": "Sigarette",
        "smart_venue": 5,
        "barcodes": ["4033100045844", "80919599"],
        "righe_sorgente": [1, 2],
        "avvisi": [],
    }]


@pytest.mark.parametrize("separator", ["\t", "  ", "\n"])
def test_bulk_text_parser_accepts_browser_table_and_legacy_copies(separator):
    records = [
        ["40235029 - DIANA ROSSA KS*AST20 (nuove) (Conf. astuccio da 20 pezzi) - 223 - Sigarette", "5.50", "78", "429.00"],
        ["4033100045844 - BENSON & HEDGES BLUE (Conf. astuccio da 20 pezzi) - 02982 - Sigarette", "5.30", "0", "0.00"],
        ["80919599 - BENSON & HEDGES BLUE (Conf. astuccio in colorazione blu da 20 pezzi) - 2982 - Sigarette", "5.30", "25", "132.50"],
        ["42302292 - GOLDEN BLEND S VIRGINIA*40GR (Conf. da 40 gr) - 1538 - Tabacco da fiuto o da mastico", "10,70", "9", "96,30"],
        ["87248258 - MARLBORO GOLD 100S (Conf. astuccio da 20 pezzi) - 00651 - Sigarette", "0.00", "40", "0.00"],
    ]
    text = "\r\n".join(separator.join(record) for record in records)

    parsed = server._parse_smart_venue_bulk_text(text)

    assert parsed["errori"] == []
    assert parsed["record"] == 5
    by_code = {row["codice"]: row for row in parsed["righe"]}
    assert {code: row["smart_venue"] for code, row in by_code.items()} == {
        "AMMS223": 78, "AMMS2982": 25, "AMMS1538": 9, "AMMS651": 40,
    }
    assert by_code["AMMS2982"]["barcodes"] == ["4033100045844", "80919599"]
    assert by_code["AMMS2982"]["righe_sorgente"] == [2, 3]
    assert by_code["AMMS1538"]["categoria"] == "Tabacco da fiuto o da mastico"
    assert all(not row["avvisi"] for row in parsed["righe"])


def test_bulk_text_parser_accepts_mixed_formats_and_preserves_value_warnings():
    parsed = server._parse_smart_venue_bulk_text(
        "111 - PRODOTTO - CON TRATTINO - 02982 - Sigarette\t5.30\t2\t10.60\n\n"
        "222 - PRODOTTO - 2982 - Sigarette\n5.30\n3\n15.90\n"
        "333 - PRODOTTO - 2982 - Sigarette  5,30  1  6,00\n"
    )

    assert parsed["errori"] == []
    assert parsed["record"] == 3
    row, = parsed["righe"]
    assert row["smart_venue"] == 6
    assert row["descrizione"] == "PRODOTTO - CON TRATTINO"
    assert row["righe_sorgente"] == [1, 2, 3]
    assert len(row["avvisi"]) == 1


@pytest.mark.parametrize("invalid", [
    "111 - PRODOTTO - 2982 - Sigarette\t5.30\t2",
    "111 - PRODOTTO - 2982 - Sigarette\t5.30\t2\t",
    "111 - PRODOTTO - 2982 - Sigarette\t5.30\t\t10.60",
    "111 - PRODOTTO - 2982 - Sigarette\t5.30\t2\t10.60\textra",
    "111 - PRODOTTO - 2982 - Sigarette\tERRATO\t2\t10.60",
    "111 - PRODOTTO - 2982 - Sigarette\t5.30\t-1\t0.00",
    "111 - PRODOTTO - 2982 - Sigarette\t5.30\t1.5\t7.95",
    "111 - PRODOTTO - 2982 - Sigarette\t5.30\tNaN\t0.00",
    "111 - PRODOTTO - 2982 - Sigarette\n5.30\n2",
])
def test_bulk_text_parser_keeps_errors_local_and_rejects_partial_save(monkeypatch, invalid):
    isolated_db(monkeypatch)
    text = "\n" + invalid + "\n222 - ALTRO - 223 - Sigarette\t5.50\t78\t429.00"
    parsed = server._parse_smart_venue_bulk_text(text)

    assert len(parsed["errori"]) == 1
    assert parsed["errori"][0]["riga"] == 2
    assert [(row["codice"], row["smart_venue"]) for row in parsed["righe"]] == [("AMMS223", 78)]

    async def unexpected_write(*_args, **_kwargs):
        pytest.fail("Invalid bulk must be rejected before backup or write")

    monkeypatch.setattr(server, "create_backup_snapshot", unexpected_write)
    monkeypatch.setattr(server, "_bulk_upsert", unexpected_write)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.import_smart_venue_bulk(previewed_bulk(text)))
    assert exc.value.status_code == 422


def test_smart_venue_resolves_old_codes_and_collapses_duplicate_snapshots(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_compare():
        await database.prodotti.insert_many([
            {
                "id": "sunset", "codice": "AMMS20933",
                "descrizione": "ISENZIA SUNSET CORAL CRUSH", "giacenza_negozio": 8,
            },
            {
                "id": "evo", "codice": "AMMS21601",
                "descrizione": "EVO AMBER STICKS", "giacenza_negozio": 22,
            },
            {
                "id": "diana", "codice": "AMMS233",
                "descrizione": "DIANA ROSSA KS*AST20", "giacenza_negozio": 77,
            },
        ])
        await database.vending.insert_one({
            "id": "H2", "codice": "AMMS233", "giacenza": 4,
        })
        return await server._smart_venue_bulk_comparison([
            {"codice": "AMMS20933", "descrizione": "ISENZIA SUNSET CORAL CRUSH", "smart_venue": 8},
            {"codice": "AMMS21000", "descrizione": "ISENZIA SUNSET CORAL CRUSH (Conf. astuccio da 20 pezzi)", "smart_venue": 8},
            {"codice": "AMMS20697", "descrizione": "EVO AMBER STICKS*20PZ (Conf. astuccio da 20 pezzi)", "smart_venue": 22},
            {"codice": "AMMS21601", "descrizione": "EVO AMBER STICKS", "smart_venue": 22},
            {"codice": "AMMS223", "descrizione": "DIANA ROSSA KS*AST20 (nuove) (Conf. astuccio da 20 pezzi)", "smart_venue": 81},
            {"codice": "AMMS233", "descrizione": "DIANA ROSSA KS (Conf. astuccio da 20 pezzi)", "smart_venue": 0},
        ])

    rows = asyncio.run(seed_and_compare())

    assert [(row["codice"], row["smart_venue"], row["stato"]) for row in rows] == [
        ("AMMS20933", 8, "ALLINEATO"),
        ("AMMS21601", 22, "ALLINEATO"),
        ("AMMS233", 81, "ALLINEATO"),
    ]
    assert rows[0]["codici_sorgente"] == ["AMMS20933", "AMMS21000"]
    assert rows[1]["codici_sorgente"] == ["AMMS20697", "AMMS21601"]
    assert rows[2]["codici_sorgente"] == ["AMMS223", "AMMS233"]


def test_smart_venue_save_uses_one_bulk_write(monkeypatch):
    database = isolated_db(monkeypatch)
    bulk_sizes = []

    async def fake_backup(*_args, **_kwargs):
        return {"id": "backup-1"}

    async def fake_bulk(_collection, operations, batch_size=1000):
        bulk_sizes.append((len(operations), batch_size))
        return {"inseriti": len(operations), "aggiornati": 0, "errori": 0}

    async def fake_history(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(server, "create_backup_snapshot", fake_backup)
    monkeypatch.setattr(server, "_bulk_upsert", fake_bulk)
    monkeypatch.setattr(server, "record_import_history", fake_history)

    async def seed_and_save():
        await database.prodotti.insert_one({
            "id": "evo", "codice": "AMMS21601",
            "descrizione": "EVO AMBER STICKS", "giacenza_negozio": 22,
        })
        return await server.import_smart_venue_bulk(previewed_bulk((
            "80824947 - EVO AMBER STICKS*20PZ (Conf. astuccio da 20 pezzi) - 20697 - Sigarette\n"
            "4.50\n22\n99.00\n"
            "99999999 - EVO AMBER STICKS - 21601 - Sigarette\n"
            "4.50\n22\n99.00\n"
        )))

    response = asyncio.run(seed_and_save())

    assert response["ok"] is True
    assert bulk_sizes == [(1, 1000)]


@pytest.mark.parametrize("separator", ["\n", "\t", "  "])
def test_smart_venue_control_save_preserves_manually_managed_barcodes(monkeypatch, separator):
    database = AsyncMongoMockClient()["smart_venue_barcode_preservation_test"]
    monkeypatch.setattr(server, "db", database)

    async def fake_backup(*_args, **_kwargs):
        return {"id": "backup-1"}

    async def fake_bulk(collection, operations, batch_size=1000):
        for operation in operations:
            await collection.update_one(
                operation._filter,
                operation._doc,
                upsert=operation._upsert,
            )
        return {"inseriti": 0, "aggiornati": len(operations), "errori": 0}

    async def fake_history(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(server, "create_backup_snapshot", fake_backup)
    monkeypatch.setattr(server, "_bulk_upsert", fake_bulk)
    monkeypatch.setattr(server, "record_import_history", fake_history)

    async def seed_and_save():
        await database.prodotti.insert_one({
            "id": "product-1", "codice": "AMMS2982",
            "descrizione": "BENSON BLUE", "giacenza_negozio": 3,
        })
        await database.smart_venue.insert_one({
            "id": "smart-venue:AMMS2982", "codice": "AMMS2982",
            "descrizione": "BENSON BLUE", "smart_venue": 2,
            "barcode": "MANUALE-PRINCIPALE",
            "barcodes": ["MANUALE-PRINCIPALE", "MANUALE-SECONDARIO"],
            "origine": "MANUALE",
        })
        await server.import_smart_venue_bulk(previewed_bulk(separator.join([
            "BARCODE-DAL-CONTROLLO - BENSON BLUE - 02982 - Sigarette",
            "5.30", "5", "26.50",
        ])))
        return await database.smart_venue.find_one(
            {"codice": "AMMS2982"}, {"_id": 0}
        )

    saved = asyncio.run(seed_and_save())

    assert saved["smart_venue"] == 5
    assert saved["barcode"] == "MANUALE-PRINCIPALE"
    assert saved["barcodes"] == ["MANUALE-PRINCIPALE", "MANUALE-SECONDARIO"]


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    def sort(self, key, direction):
        self.documents.sort(key=lambda row: row.get(key), reverse=direction < 0)
        return self

    async def to_list(self, length):
        return self.documents[:length] if length is not None else self.documents


class FakeCollection:
    def __init__(self, documents=None):
        self.documents = [dict(document) for document in (documents or [])]

    @staticmethod
    def _matches(document, query):
        for key, value in query.items():
            current = document.get(key)
            if isinstance(value, dict):
                if "$in" in value and current not in value["$in"]:
                    return False
                if "$ne" in value:
                    if isinstance(current, list) and value["$ne"] in current:
                        return False
                    if not isinstance(current, list) and current == value["$ne"]:
                        return False
                if "$regex" in value and not re.search(value["$regex"], str(current or "")):
                    return False
            elif isinstance(current, list):
                if value not in current:
                    return False
            elif current != value:
                return False
        return True

    async def insert_one(self, document):
        self.documents.append(dict(document))

    async def insert_many(self, documents):
        self.documents.extend(dict(document) for document in documents)

    async def delete_many(self, query):
        self.documents = [row for row in self.documents if not self._matches(row, query)] if query else []

    async def delete_one(self, query):
        for index, row in enumerate(self.documents):
            if self._matches(row, query):
                self.documents.pop(index)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    def find(self, query=None, _projection=None):
        query = query or {}
        return FakeCursor([dict(row) for row in self.documents if self._matches(row, query)])

    async def find_one(self, query, _projection=None):
        return next((dict(row) for row in self.documents if self._matches(row, query)), None)

    async def update_one(self, query, update, upsert=False):
        for row in self.documents:
            if self._matches(row, query):
                row.update(update.get("$set", {}))
                for key, value in update.get("$inc", {}).items():
                    row[key] = row.get(key, 0) + value
                for key, value in update.get("$addToSet", {}).items():
                    if value not in row.setdefault(key, []):
                        row[key].append(value)
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            self.documents.append({**query, **update.get("$set", {})})
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id="fake-id")
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def update_many(self, query, update, upsert=False):
        matched = modified = 0
        for row in self.documents:
            if self._matches(row, query):
                matched += 1
                row.update(update.get("$set", {}))
                modified += 1
        return SimpleNamespace(matched_count=matched, modified_count=modified)

    async def count_documents(self, query):
        return sum(1 for row in self.documents if self._matches(row, query))

    async def bulk_write(self, operations, ordered=True):
        matched = 0
        for operation in operations:
            result = await self.update_one(operation._filter, operation._doc)
            matched += result.matched_count
        return SimpleNamespace(matched_count=matched)


def isolated_db(monkeypatch):
    mongo_stub = AsyncMongoMockClient()["stock_correction_test"]
    database = SimpleNamespace(
        smart_venue=FakeCollection(),
        smart_venue_hidden=FakeCollection(),
        smart_venue_values=FakeCollection(),
        smart_venue_movimenti=FakeCollection(),
        vending=FakeCollection(),
        prodotti=FakeCollection(),
        storico_ordini=FakeCollection(),
        app_migrations=FakeCollection(),
        ricezioni_merce=FakeCollection(),
        rettifiche_inventario=FakeCollection(),
        audit_events=FakeCollection(),
        inventory_movements=mongo_stub.inventory_movements,
        operation_locks=mongo_stub.operation_locks,
    )
    monkeypatch.setattr(server, "db", database)
    async def fake_backup(*_args, **_kwargs):
        return {"id": "backup-test"}
    monkeypatch.setattr(server, "create_backup_snapshot", fake_backup)
    return database


def test_bulk_receipt_creates_pending_smart_venue_movement_without_changing_balance(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_receive():
        await database.prodotti.insert_many([
            {"codice": "P1", "descrizione": "Prodotto Smart", "acquistati": 10, "giacenza_negozio": 5},
            {"codice": "P2", "descrizione": "Prodotto normale", "acquistati": 4, "giacenza_negozio": 2},
        ])
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "smart_venue": 8,
        })
        response = await server.bulk_carico(server.BulkOrdineIn(
            file_sorgente="TEST",
            data="2026-10-14T00:00:00+00:00",
            righe=[
                {"codice": "P1", "descrizione": "Prodotto Smart", "quantita": 3, "prezzo": 5},
                {"codice": "P2", "descrizione": "Prodotto normale", "quantita": 2, "prezzo": 4},
            ],
        ))
        return (
            response,
            await database.prodotti.find_one({"codice": "P1"}),
            await database.prodotti.find_one({"codice": "P2"}),
            await database.smart_venue.find_one({"codice": "P1"}),
        )

    response, smart_product, normal_product, smart_row = asyncio.run(seed_and_receive())

    assert response["caricate"] == 2
    assert smart_product["giacenza_negozio"] == 8
    assert smart_product["acquistati"] == 13
    assert smart_row["smart_venue"] == 8
    assert len(database.smart_venue_movimenti.documents) == 1
    assert database.smart_venue_movimenti.documents[0]["stato"] == "PENDENTE"
    assert database.smart_venue_movimenti.documents[0]["quantita"] == 3
    assert normal_product["giacenza_negozio"] == 4
    assert count_rows_for_code(database.smart_venue.documents, "P2") == 0


def test_bulk_receipt_can_be_annulled_before_smart_venue_confirmation(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_many([
            {"codice": "P1", "descrizione": "Prodotto Smart", "acquistati": 10, "giacenza_negozio": 5},
            {"codice": "P2", "descrizione": "Prodotto normale", "acquistati": 4, "giacenza_negozio": 2},
        ])
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "smart_venue": 8,
        })
        receipt = await server.bulk_carico(server.BulkOrdineIn(
            file_sorgente="Auto-Order Excel · ordine-non-arrivato.xlsx",
            righe=[
                {"codice": "P1", "quantita": 3, "prezzo": 5},
                {"codice": "P2", "quantita": 2, "prezzo": 4},
            ],
        ))
        cancelled = await server.annulla_bulk_carico(receipt["batch_id"])
        repeated = await server.annulla_bulk_carico(receipt["batch_id"])
        return (
            receipt,
            cancelled,
            repeated,
            await database.prodotti.find_one({"codice": "P1"}),
            await database.prodotti.find_one({"codice": "P2"}),
            await database.ricezioni_merce.find_one({"id": receipt["batch_id"]}),
        )

    receipt, cancelled, repeated, smart_product, normal_product, batch = asyncio.run(scenario())

    assert cancelled["righe_annullate"] == 2
    assert cancelled["pezzi_annullati"] == 5
    assert repeated["gia_annullato"] is True
    assert smart_product["giacenza_negozio"] == 5
    assert smart_product["acquistati"] == 10
    assert normal_product["giacenza_negozio"] == 2
    assert normal_product["acquistati"] == 4
    assert batch["status"] == "annulled"
    assert awaitable_count(database.storico_ordini.documents, receipt["batch_id"], True) == 2
    assert database.smart_venue_movimenti.documents[0]["stato"] == "ANNULLATO"


def awaitable_count(rows, batch_id, annulled):
    return sum(
        1 for row in rows
        if row.get("batch_id") == batch_id and row.get("annullato") is annulled
    )


def test_bulk_receipt_annulment_is_blocked_after_external_confirmation(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_one({
            "codice": "P1", "descrizione": "Prodotto Smart", "acquistati": 10, "giacenza_negozio": 5,
        })
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "smart_venue": 8,
        })
        receipt = await server.bulk_carico(server.BulkOrdineIn(
            file_sorgente="TEST",
            righe=[{"codice": "P1", "quantita": 3, "prezzo": 5}],
        ))
        await server.conferma_carico_smart_venue(receipt["movimenti"][0]["id"])
        with pytest.raises(HTTPException) as exc:
            await server.annulla_bulk_carico(receipt["batch_id"])
        return exc.value, await database.prodotti.find_one({"codice": "P1"})

    error, product = asyncio.run(scenario())

    assert error.status_code == 409
    assert "compensazione esterna" in error.detail
    assert product["giacenza_negozio"] == 8


def count_rows_for_code(rows, code):
    return sum(1 for row in rows if row.get("codice") == code)


def test_single_receipt_creates_pending_smart_venue_movement(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_receive():
        await database.prodotti.insert_one({
            "codice": "P1", "descrizione": "Prodotto Smart", "acquistati": 10, "giacenza_negozio": 5,
        })
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "smart_venue": 8,
        })
        await server.add_ordine(server.OrdineIn(
            data="2026-10-14T00:00:00+00:00",
            file_sorgente="TEST",
            codice="P1",
            descrizione="Prodotto Smart",
            quantita=2,
            prezzo=5,
                idempotency_key="manual-order-smart-001",
        ))
        return await database.smart_venue.find_one({"codice": "P1"})

    smart_row = asyncio.run(seed_and_receive())

    assert smart_row["smart_venue"] == 8
    assert database.smart_venue_movimenti.documents[0]["stato"] == "PENDENTE"


def test_confirming_pending_load_increments_smart_venue_once(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_one({"codice": "P1", "descrizione": "Prodotto", "acquistati": 1, "giacenza_negozio": 1})
        await database.smart_venue.insert_one({"id": "smart-venue:P1", "codice": "P1", "smart_venue": 8})
        receipt = await server.bulk_carico(server.BulkOrdineIn(file_sorgente="TEST", righe=[{"codice": "P1", "quantita": 3, "prezzo": 5}]))
        order_id = receipt["movimenti"][0]["id"]
        first = await server.conferma_carico_smart_venue(order_id)
        second = await server.conferma_carico_smart_venue(order_id)
        return first, second, await database.smart_venue.find_one({"codice": "P1"}), database.smart_venue_movimenti.documents[0]

    first, second, smart, movement = asyncio.run(scenario())
    assert first["gia_confermato"] is False
    assert second["gia_confermato"] is True
    assert smart["smart_venue"] == 11
    assert movement["stato"] == "CONFERMATO"


def test_smart_venue_confirmation_failure_restores_pending_balance(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_one({"codice": "P1", "descrizione": "Prodotto", "acquistati": 1, "giacenza_negozio": 1})
        await database.smart_venue.insert_one({"id": "sv1", "codice": "P1", "smart_venue": 8})
        receipt = await server.bulk_carico(server.BulkOrdineIn(
            file_sorgente="TEST", righe=[{"codice": "P1", "quantita": 3, "prezzo": 5}],
        ))
        order_id = receipt["movimenti"][0]["id"]
        original_update = database.storico_ordini.update_one

        async def fail_confirmation(query, update, **kwargs):
            if update.get("$set", {}).get("caricato_smart_venue") is True:
                raise RuntimeError("write failed")
            return await original_update(query, update, **kwargs)

        database.storico_ordini.update_one = fail_confirmation
        with pytest.raises(RuntimeError, match="write failed"):
            await server.conferma_carico_smart_venue(order_id)
        database.storico_ordini.update_one = original_update
        after_failure = (
            await database.smart_venue.find_one({"codice": "P1"}),
            await database.smart_venue_movimenti.find_one({"ordine_id": order_id}),
        )
        retry = await server.conferma_carico_smart_venue(order_id)
        return after_failure, retry, await database.smart_venue.find_one({"codice": "P1"})

    (smart, movement), retry, final_smart = asyncio.run(scenario())
    assert smart["smart_venue"] == 8
    assert movement["stato"] == "PENDENTE"
    assert retry["gia_confermato"] is False
    assert final_smart["smart_venue"] == 11


def test_bulk_receipt_replay_without_explicit_date(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_one({"codice": "P1", "descrizione": "Prodotto", "acquistati": 0, "giacenza_negozio": 0})
        payload = server.BulkOrdineIn(idempotency_key="receipt-date-replay", righe=[{"codice": "P1", "quantita": 2, "prezzo": 1}])
        first = await server.bulk_carico(payload)
        second = await server.bulk_carico(payload)
        return first, second, await database.prodotti.find_one({"codice": "P1"})

    first, second, product = asyncio.run(scenario())
    assert second["gia_registrato"] is True
    assert second["batch_id"] == first["batch_id"]
    assert product["giacenza_negozio"] == 2


def test_bulk_receipt_replays_legacy_timestamp_fingerprint(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_one({"codice": "P1", "descrizione": "Prodotto", "acquistati": 0, "giacenza_negozio": 0})
        payload = server.BulkOrdineIn(idempotency_key="receipt-legacy-replay", righe=[{"codice": "P1", "quantita": 2, "prezzo": 1}])
        first = await server.bulk_carico(payload)
        batch = await database.ricezioni_merce.find_one({"idempotency_key": "receipt-legacy-replay"})
        from backend.orders_router import _canonical_fingerprint
        await database.ricezioni_merce.update_one(
            {"id": batch["id"]},
            {"$set": {"request_fingerprint": _canonical_fingerprint({
                "data": batch["data"], "file_sorgente": payload.file_sorgente,
                "supplier_order_batch_key": None,
                "righe": [{"codice": "P1", "quantita": 2, "prezzo": "1.0", "descrizione": ""}],
            })}},
        )
        return first, await server.bulk_carico(payload)

    first, replay = asyncio.run(scenario())
    assert replay["gia_registrato"] is True
    assert replay["batch_id"] == first["batch_id"]


def test_failed_bulk_receipt_can_retry_same_key(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.prodotti.insert_one({"codice": "P1", "descrizione": "Prodotto", "acquistati": 0, "giacenza_negozio": 0})
        payload = server.BulkOrdineIn(idempotency_key="receipt-failed-retry", righe=[{"codice": "P1", "quantita": 2, "prezzo": 1}])
        original_update = database.prodotti.update_one
        failed_once = False

        async def fail_once(query, update, **kwargs):
            nonlocal failed_once
            if not failed_once:
                failed_once = True
                raise RuntimeError("temporary failure")
            return await original_update(query, update, **kwargs)

        database.prodotti.update_one = fail_once
        with pytest.raises(RuntimeError, match="temporary failure"):
            await server.bulk_carico(payload)
        database.prodotti.update_one = original_update
        failed = await database.ricezioni_merce.find_one({"idempotency_key": "receipt-failed-retry"})
        retry = await server.bulk_carico(payload)
        return failed, retry, await database.prodotti.find_one({"codice": "P1"})

    failed, retry, product = asyncio.run(scenario())
    assert failed["status"] == "failed"
    assert retry["gia_registrato"] is False
    assert product["giacenza_negozio"] == 2


def test_historical_metadata_migration_is_dry_run_then_idempotent(monkeypatch):
    database = isolated_db(monkeypatch)

    async def scenario():
        await database.app_migrations.insert_one({"id": server.SMART_VENUE_AUTO_ORDER_REPAIR_ID, "pezzi_ripristinati": 810})
        await database.storico_ordini.insert_many([{"id": f"o-{code}", "data": "2026-10-12T00:00:00+00:00", "file_sorgente": "da auto-order (modificato)", "codice": code, "quantita": quantity} for code, quantity in server.SMART_VENUE_AUTO_ORDER_REPAIR_EXPECTED.items()])
        await database.smart_venue.insert_many([{"codice": code, "riparazioni_applicate": [server.SMART_VENUE_AUTO_ORDER_REPAIR_ID]} for code in server.SMART_VENUE_AUTO_ORDER_REPAIR_EXPECTED])
        preview = await server.historical_smart_venue_metadata_migration()
        applied = await server.historical_smart_venue_metadata_migration(dry_run=False)
        repeated = await server.historical_smart_venue_metadata_migration(dry_run=False)
        return preview, applied, repeated

    preview, applied, repeated = asyncio.run(scenario())
    assert preview["ok"] is True and preview["dry_run"] is True and preview["modifiche_previste"] == 27
    assert applied["righe_aggiornate"] == 27 and applied["pezzi_verificati"] == 810
    assert repeated["gia_applicata"] is True


def test_verified_auto_order_repair_totals_27_rows_and_810_pieces():
    rows = [
        {"codice": code, "quantita": quantity}
        for code, quantity in server.SMART_VENUE_AUTO_ORDER_REPAIR_EXPECTED.items()
    ]

    assert server._receipt_quantities_by_code(rows) == server.SMART_VENUE_AUTO_ORDER_REPAIR_EXPECTED
    assert len(rows) == 27
    assert sum(row["quantita"] for row in rows) == 810


def test_verified_auto_order_repair_is_backed_up_and_idempotent(monkeypatch):
    database = isolated_db(monkeypatch)
    backup_calls = []

    async def fake_backup(*args):
        backup_calls.append(args)
        return {"id": "backup-before-repair"}

    monkeypatch.setattr(server, "create_backup_snapshot", fake_backup)

    async def seed_and_repair_twice():
        await database.storico_ordini.insert_many([
            {
                "data": "2026-10-12T00:00:00+00:00",
                "file_sorgente": "da auto-order (modificato)",
                "codice": code,
                "quantita": quantity,
            }
            for code, quantity in server.SMART_VENUE_AUTO_ORDER_REPAIR_EXPECTED.items()
        ])
        await database.smart_venue.insert_many([
            {"codice": code, "smart_venue": 5}
            for code in server.SMART_VENUE_AUTO_ORDER_REPAIR_EXPECTED
        ])
        first = await server.repair_smart_venue_auto_order_2026_10_12()
        after_first = {
            row["codice"]: row["smart_venue"] for row in database.smart_venue.documents
        }
        second = await server.repair_smart_venue_auto_order_2026_10_12()
        after_second = {
            row["codice"]: row["smart_venue"] for row in database.smart_venue.documents
        }
        return first, second, after_first, after_second

    first, second, after_first, after_second = asyncio.run(seed_and_repair_twice())

    assert first["gia_applicata"] is False
    assert first["pezzi_ripristinati"] == 810
    assert second["gia_applicata"] is True
    assert backup_calls == [(
        "Prima riparazione Smart Venue carico Auto-Order 12/10/2026",
        "riparazione-smart-venue-carico",
        ["smart_venue", "storico_ordini"],
    )]
    assert after_second == after_first
    assert after_first == {
        code: 5 + quantity
        for code, quantity in server.SMART_VENUE_AUTO_ORDER_REPAIR_EXPECTED.items()
    }


def test_smart_venue_uses_product_acquired_and_stock_with_excel_smart_value(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_list():
        await database.prodotti.insert_one({
            "id": "prod-1", "codice": "P1", "descrizione": "Descrizione prodotto",
            "acquistati": 10, "giacenza_negozio": 25, "giacenza_vending": 4,
        })
        await database.smart_venue.insert_many([
            {
                "id": "smart-venue:P1", "codice": "P1", "descrizione": "Descrizione Excel",
                "acquistati": 1080, "smart_venue": 43, "codice_smart": "0012345",
            },
            {"id": "smart-venue:P2", "codice": "P2", "descrizione": "Prodotto nascosto"},
        ])
        await database.smart_venue_hidden.insert_one({"product_id": "smart-venue:P2"})
        return await server.list_smart_venue()

    rows = asyncio.run(seed_and_list())

    assert len(rows) == 1
    assert rows[0]["codice"] == "P1"
    assert rows[0]["descrizione"] == "Descrizione Excel"
    assert rows[0]["acquistati"] == 10
    assert rows[0]["rimanenze"] == 25
    assert rows[0]["smart_venue"] == 43
    assert rows[0]["barcode"] == "0012345"
    assert rows[0]["differenza"] == 18


def test_smart_venue_import_uses_column_f_and_preserves_manual_rows(monkeypatch):
    database = isolated_db(monkeypatch)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "(SMART VENUE)"
    sheet.append([])
    sheet.append(["Codice", "Descrizione", "ACQ.", "RIMANENZE", "codice2", "RIMANENZE4"])
    sheet.append(["AMMS9", "MARLBORO GOLD", 1080, 29, "87248265", 43])

    async def seed_and_import():
        await database.smart_venue.insert_one({
            "id": "smart-venue:MAN1", "codice": "MAN1", "descrizione": "Manuale",
            "smart_venue": 7, "origine": "MANUALE",
        })
        result = await server._import_smart_venue(sheet)
        rows = await database.smart_venue.find({}).to_list(5000)
        return result, {row["codice"]: row for row in rows}

    result, rows = asyncio.run(seed_and_import())

    assert result["inseriti"] == 1
    assert result["aggiornati"] == 0
    assert result["righe_elaborate"] == 1
    assert rows["AMMS9"]["smart_venue"] == 43
    assert rows["AMMS9"]["barcode"] == "87248265"
    assert rows["AMMS9"]["origine"] == "EXCEL"
    assert rows["MAN1"]["smart_venue"] == 7


def test_smart_venue_importing_only_column_e_preserves_existing_column_f(monkeypatch):
    database = isolated_db(monkeypatch)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "(SMART VENUE)"
    sheet.append([])
    sheet.append(["Codice", "Descrizione", "ACQ.", "RIMANENZE", "codice2", "RIMANENZE4"])
    sheet.append(["AMMS9", "MARLBORO GOLD", None, None, "NUOVO-BARCODE", None])

    async def seed_and_import():
        await database.smart_venue.insert_one({
            "id": "smart-venue:AMMS9", "codice": "AMMS9",
            "descrizione": "MARLBORO GOLD", "smart_venue": 43,
            "barcode": "VECCHIO-BARCODE", "origine": "EXCEL",
        })
        await server._import_smart_venue(sheet)
        return await database.smart_venue.find_one({"codice": "AMMS9"}, {"_id": 0})

    row = asyncio.run(seed_and_import())

    assert row["barcode"] == "NUOVO-BARCODE"
    assert row["smart_venue"] == 43


def test_smart_venue_barcode_mode_ignores_populated_column_f_and_reads_first_row(monkeypatch):
    database = isolated_db(monkeypatch)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "(SMART VENUE)"
    sheet.append(["P1", "Primo prodotto", None, None, "NUOVO-1", 999])
    sheet.append(["P2", "Secondo prodotto", None, None, "NUOVO-2", 888])

    async def seed_and_import():
        await database.smart_venue.insert_many([
            {"id": "smart-venue:P1", "codice": "P1", "descrizione": "Descrizione esistente", "smart_venue": 10, "barcode": "VECCHIO-1"},
            {"id": "smart-venue:P2", "codice": "P2", "smart_venue": 20, "barcode": "VECCHIO-2"},
            {"id": "smart-venue:P3", "codice": "P3", "smart_venue": 30, "barcode": "VECCHIO-3"},
        ])
        result = await server._import_smart_venue(sheet, "barcode")
        rows = await database.smart_venue.find({}, {"_id": 0}).to_list(5000)
        return result, {row["codice"]: row for row in rows}

    result, rows = asyncio.run(seed_and_import())

    assert result["righe_elaborate"] == 2
    assert rows["P1"]["barcode"] == "NUOVO-1"
    assert rows["P1"]["smart_venue"] == 10
    assert rows["P1"]["descrizione"] == "Descrizione esistente"
    assert rows["P2"]["barcode"] == "NUOVO-2"
    assert rows["P2"]["smart_venue"] == 20
    assert rows["P3"]["smart_venue"] == 30


def test_can_add_new_smart_venue_product_with_preset_category(monkeypatch):
    database = isolated_db(monkeypatch)

    async def create_and_read():
        response = await server.create_smart_venue_product(server.SmartVenueProductIn(
            codice="new1",
            descrizione="Nuovo prodotto",
            barcode="00998877",
            categoria="SIGARI",
            prezzo=5.5,
            acquistati=10,
            giacenza_negozio=3,
            giacenza_vending=2,
            smart_venue=8,
        ))
        product = await database.prodotti.find_one({"codice": "NEW1"})
        smart_row = await database.smart_venue.find_one({"codice": "NEW1"})
        return response, product, smart_row

    response, product, smart_row = asyncio.run(create_and_read())

    assert product["categoria"] == "SIGARI"
    assert product["acquistati"] == 10
    assert smart_row["origine"] == "MANUALE"
    assert smart_row["barcode"] == "00998877"
    assert response["barcode"] == "00998877"
    assert response["rimanenze"] == 3
    assert response["smart_venue"] == 8
    assert response["differenza"] == 5


def test_new_smart_venue_product_response_is_json_serializable_with_mongo_ids(monkeypatch):
    database = AsyncMongoMockClient()["smart_venue_json_test"]
    monkeypatch.setattr(server, "db", database)

    response = asyncio.run(server.create_smart_venue_product(server.SmartVenueProductIn(
        codice="NEW2",
        descrizione="Nuovo prodotto serializzabile",
        smart_venue=4,
    )))

    assert jsonable_encoder(response)["smart_venue"] == 4
    assert "_id" not in response


def test_legacy_smart_venue_confirmation_is_retired(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_confirm():
        await database.prodotti.insert_one({
            "id": "prod-1", "codice": "P1", "giacenza_negozio": 7, "giacenza_vending": 3,
        })
        await database.vending.insert_one({
            "id": "v1", "codice": "P1", "giacenza": 3,
        })
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "smart_venue": 14,
        })
        with pytest.raises(HTTPException) as error:
            await server.confirm_smart_venue_difference("smart-venue:P1", {})
        return error.value, await database.smart_venue.find_one({"id": "smart-venue:P1"})

    error, stored = asyncio.run(seed_and_confirm())

    assert error.status_code == 410
    assert "conferma-uscita" in error.detail
    assert stored["smart_venue"] == 14


def test_smart_venue_barcode_can_be_edited_and_cleared(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_edit_and_clear():
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "codice_smart": "OLD-BARCODE",
        })
        edited = await server.update_smart_venue_barcode(
            "smart-venue:P1", server.SmartVenueBarcodeIn(barcode="  NEW-BARCODE  ")
        )
        cleared = await server.update_smart_venue_barcode(
            "smart-venue:P1", server.SmartVenueBarcodeIn(barcode="")
        )
        rows = await server.list_smart_venue()
        return edited, cleared, rows

    edited, cleared, rows = asyncio.run(seed_edit_and_clear())

    assert edited["barcode"] == "NEW-BARCODE"
    assert cleared["barcode"] == ""
    assert rows[0]["barcode"] == ""


def test_smart_venue_exit_decreases_smart_value(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_confirm():
        await database.prodotti.insert_one({
            "id": "prod-1", "codice": "P1", "giacenza_negozio": 7, "giacenza_vending": 3,
        })
        await database.vending.insert_one({
            "id": "v-exit", "codice": "P1", "giacenza": 3,
        })
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "smart_venue": 20,
        })
        return await server.confirm_smart_venue_exit(
            "smart-venue:P1",
            server.SmartVenueExitIn(
                codice="P1", quantita=3, motivazione="uscita test",
                idempotency_key="exit-test", saldo_atteso=20,
                differenza_attesa=10,
            ),
        )

    confirmed = asyncio.run(seed_and_confirm())

    assert confirmed["quantita"] == 3
    assert confirmed["smart_venue"] == 17
    assert confirmed["differenza"] == 7


def test_manual_vending_stock_correction_updates_product_total_without_shop_movement(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_update():
        await database.vending.insert_many([
            {"id": "v1", "colonna": "A01", "codice": "P1", "giacenza": 2, "capacita_max": 5},
            {"id": "v2", "colonna": "A02", "codice": "P1", "giacenza": 1, "capacita_max": 5},
        ])
        await database.prodotti.insert_one({"codice": "P1", "giacenza_negozio": 9, "giacenza_vending": 3})
        response = await server.update_vending_giacenza("v1", {"giacenza": 4})
        product = await database.prodotti.find_one({"codice": "P1"}, {"_id": 0})
        vending = await database.vending.find_one({"id": "v1"}, {"_id": 0})
        return response, product, vending

    response, product, vending = asyncio.run(seed_and_update())

    assert response["giacenza_precedente"] == 2
    assert response["giacenza"] == 4
    assert vending["giacenza_sorgente"] == "CORREZIONE_MANUALE"
    assert product["giacenza_vending"] == 5
    assert product["giacenza_negozio"] == 9


def test_manual_vending_stock_correction_rejects_value_above_capacity(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_update():
        await database.vending.insert_one(
            {"id": "v1", "colonna": "A01", "codice": "P1", "giacenza": 2, "capacita_max": 5}
        )
        await server.update_vending_giacenza("v1", {"giacenza": 6})

    with pytest.raises(HTTPException) as exc:
        asyncio.run(seed_and_update())

    assert exc.value.status_code == 422
    assert "capacità" in exc.value.detail


def test_delete_smart_venue_row(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_delete():
        await database.smart_venue.insert_one({"id": "smart-venue:P1", "codice": "P1"})
        response = await server.delete_smart_venue_row("smart-venue:P1")
        smart_row = await database.smart_venue.find_one({"id": "smart-venue:P1"})
        hidden = await database.smart_venue_hidden.find_one({"product_id": "smart-venue:P1"})
        return response, smart_row, hidden

    response, smart_row, hidden = asyncio.run(seed_and_delete())

    assert response == {"ok": True, "id": "smart-venue:P1"}
    assert smart_row["codice"] == "P1"
    assert hidden["product_id"] == "smart-venue:P1"


def test_receipt_is_idempotent_and_external_confirmation_does_not_increment_stock(monkeypatch):
    database = isolated_db(monkeypatch)

    async def receive_twice_and_confirm_twice():
        await database.prodotti.insert_one({
            "codice": "P1", "descrizione": "WINSTON BLUE",
            "acquistati": 150, "giacenza_negozio": 150,
        })
        await database.smart_venue.insert_one({
            "id": "smart-venue:P1", "codice": "P1", "smart_venue": 150,
        })
        payload = server.BulkOrdineIn(
            file_sorgente="BOLLA-1",
            data="2026-10-15T08:00:00+00:00",
            idempotency_key="receipt-once",
            righe=[{"codice": "P1", "descrizione": "WINSTON BLUE", "quantita": 150, "prezzo": 5}],
        )
        first = await server.bulk_carico(payload)
        second = await server.bulk_carico(payload)
        movement_id = first["movimenti"][0]["id"]
        confirmed = await server.conferma_carico_smart_venue(movement_id)
        confirmed_again = await server.conferma_carico_smart_venue(movement_id)
        return (
            first,
            second,
            confirmed,
            confirmed_again,
            await database.prodotti.find_one({"codice": "P1"}),
            await database.smart_venue.find_one({"codice": "P1"}),
        )

    first, second, confirmed, confirmed_again, product, smart_row = asyncio.run(receive_twice_and_confirm_twice())

    assert first["gia_registrato"] is False
    assert second["gia_registrato"] is True
    assert product["giacenza_negozio"] == 300
    assert smart_row["smart_venue"] == 300
    assert confirmed["caricato_smart_venue"] is True
    assert confirmed_again["gia_confermato"] is True
    assert count_rows_for_code(database.storico_ordini.documents, "P1") == 1


def test_real_stock_adjustment_records_history_without_creating_sales(monkeypatch):
    database = isolated_db(monkeypatch)
    database.vendite = FakeCollection()

    async def seed_adjust_and_read():
        await database.prodotti.insert_one({
            "id": "prod-1", "codice": "P1", "descrizione": "WINSTON BLUE",
            "giacenza_negozio": 150, "giacenza_vending": 3,
        })
        await database.vending.insert_many([
            {"id": "v1", "colonna": "A01", "codice": "P1", "giacenza": 2, "capacita_max": 5},
            {"id": "v2", "colonna": "A02", "codice": "P1", "giacenza": 1, "capacita_max": 5},
        ])
        response = await server.update_giacenza_reale(
            "P1",
            server.GiacenzaRealeIn(
                giacenza_negozio=148,
                giacenza_vending=5,
                attesa_giacenza_negozio=150,
                attesa_giacenza_vending=3,
                motivazione="Conteggio fisico",
            ),
        )
        rows = await server.list_giacenze_reali()
        return response, rows

    response, rows = asyncio.run(seed_adjust_and_read())

    assert response["giacenza_totale"] == 153
    assert rows[0]["giacenza_negozio"] == 148
    assert rows[0]["giacenza_vending"] == 5
    assert rows[0]["giacenza_totale"] == 153
    assert [(row["ubicazione"], row["differenza"]) for row in database.rettifiche_inventario.documents] == [
        ("NEGOZIO", -2),
        ("VENDING", 2),
    ]
    assert database.vendite.documents == []


def test_real_stock_adjustment_rejects_stale_concurrent_values(monkeypatch):
    database = isolated_db(monkeypatch)

    async def seed_and_update():
        await database.prodotti.insert_one({
            "id": "prod-1", "codice": "P1", "descrizione": "WINSTON BLUE",
            "giacenza_negozio": 149, "giacenza_vending": 0,
        })
        await server.update_giacenza_reale(
            "P1",
            server.GiacenzaRealeIn(
                giacenza_negozio=148,
                giacenza_vending=0,
                attesa_giacenza_negozio=150,
                attesa_giacenza_vending=0,
            ),
        )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(seed_and_update())

    assert exc.value.status_code == 409


def test_real_stock_adjustment_response_remains_json_serializable_with_mongo_ids(monkeypatch):
    database = AsyncMongoMockClient()["real_stock_json_test"]
    monkeypatch.setattr(server, "db", database)

    async def seed_and_update():
        await database.prodotti.insert_one({
            "id": "prod-1", "codice": "P1", "descrizione": "WINSTON BLUE",
            "giacenza_negozio": 150, "giacenza_vending": 0,
        })
        return await server.update_giacenza_reale(
            "P1",
            server.GiacenzaRealeIn(
                giacenza_negozio=148,
                giacenza_vending=0,
                attesa_giacenza_negozio=150,
                attesa_giacenza_vending=0,
                motivazione="Conteggio fisico",
            ),
        )

    response = asyncio.run(seed_and_update())

    assert jsonable_encoder(response)["rettifiche"][0]["differenza"] == -2
    assert "_id" not in response["rettifiche"][0]


def test_existing_over_capacity_vending_stock_does_not_block_shop_only_correction():
    columns = [{"id": "v1", "colonna": "A01", "giacenza": 6, "capacita_max": 5}]

    assert server._plan_vending_inventory(columns, 6) == []
    with pytest.raises(HTTPException) as exc:
        server._plan_vending_inventory(columns, 7)

    assert exc.value.status_code == 422
