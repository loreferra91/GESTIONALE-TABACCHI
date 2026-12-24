import asyncio
import hashlib
import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile
from fastapi import Request
from fastapi.responses import Response
from mongomock_motor import AsyncMongoMockClient

from backend import server
from backend import backup_router as backup_module


class _Cursor:
    async def to_list(self, _limit):
        return [{"id": "doc-1", "value": 1}]


class _SourceCollection:
    def find(self, *_args, **_kwargs):
        return _Cursor()


class _ItemsCollection:
    async def delete_many(self, _query):
        return None

    async def insert_many(self, _documents):
        return None


class _SnapshotsCollection:
    def __init__(self):
        self.saved = None

    async def insert_one(self, document):
        self.saved = document
        # PyMongo/Motor aggiunge ObjectId direttamente al dizionario ricevuto.
        document["_id"] = object()
        return SimpleNamespace(inserted_id=document["_id"])


class _BackupDb:
    def __init__(self):
        self.backup_snapshot_items = _ItemsCollection()
        self.backup_snapshots = _SnapshotsCollection()
        self.sources = {name: _SourceCollection() for name in server.BACKUP_COLLECTIONS}

    def __getitem__(self, name):
        return self.sources[name]


def test_backup_snapshot_response_does_not_leak_mongo_object_id(monkeypatch):
    fake_db = _BackupDb()
    monkeypatch.setattr(server, "db", fake_db)

    result = asyncio.run(server.create_backup_snapshot("Backup test"))

    assert "_id" not in result
    assert "_id" in fake_db.backup_snapshots.saved
    assert result["total_docs"] == len(server.BACKUP_COLLECTIONS)
    assert result["partial"] is False
    assert "vendite" in server.BACKUP_COLLECTIONS
    assert "cassa" in server.BACKUP_COLLECTIONS


def test_backup_uses_one_snapshot_session_for_every_collection(monkeypatch):
    fake_db = _BackupDb()
    session = SimpleNamespace(end_session=None)
    ended = []

    async def end_session():
        ended.append(True)

    session.end_session = end_session

    class Admin:
        async def command(self, name):
            assert name == "hello"
            return {"setName": "rs0", "maxWireVersion": 21}

    class Client:
        admin = Admin()

        async def start_session(self, *, snapshot):
            assert snapshot is True
            return session

    fake_db.client = Client()
    seen = []
    for source in fake_db.sources.values():
        original_find = source.find

        def find(*args, _original=original_find, **kwargs):
            seen.append(kwargs.get("session"))
            return _original(*args, **kwargs)

        source.find = find
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setenv("ENVIRONMENT", "production")

    result = asyncio.run(server.create_backup_snapshot("Snapshot coerente"))

    assert result["read_consistency"] == "snapshot"
    assert len(seen) == len(server.BACKUP_COLLECTIONS)
    assert all(value is session for value in seen)
    assert ended == [True]


def test_deployed_backup_refuses_database_without_snapshot_reads(monkeypatch):
    fake_db = _BackupDb()
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setenv("ENVIRONMENT", "production")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.create_backup_snapshot("Snapshot non disponibile"))

    assert exc.value.status_code == 503
    assert fake_db.backup_snapshots.saved is None


def test_local_real_standalone_backup_fails_closed(monkeypatch):
    fake_db = _BackupDb()

    class Admin:
        async def command(self, name):
            assert name == "hello"
            return {"maxWireVersion": 21}

    class Client:
        admin = Admin()

        async def start_session(self, *, snapshot):
            raise AssertionError("Standalone must not use snapshot sessions")

    fake_db.client = Client()
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setenv("ENVIRONMENT", "development")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.create_backup_snapshot("Backup locale"))

    assert exc.value.status_code == 503
    assert fake_db.backup_snapshots.saved is None


def test_backup_snapshot_can_be_limited_to_changed_collections(monkeypatch):
    fake_db = _BackupDb()
    monkeypatch.setattr(server, "db", fake_db)

    result = asyncio.run(server.create_backup_snapshot(
        "Backup SmartVenue",
        "pre-import-smart-venue-bulk",
        ["smart_venue", "smart_venue_hidden", "smart_venue_values"],
    ))

    assert result["counts"] == {
        "smart_venue": 1,
        "smart_venue_hidden": 1,
        "smart_venue_values": 1,
    }
    assert result["total_docs"] == 3
    assert result["partial"] is True


def test_backup_retention_keeps_three_recent_snapshots_and_frees_old_items(monkeypatch):
    database = AsyncMongoMockClient()["backup_retention_test"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        for index in range(5):
            snapshot_id = f"backup-{index}"
            await database.backup_snapshots.insert_one({
                "id": snapshot_id,
                "status": "READY",
                "created_at": f"2026-10-{index + 1:02d}T10:00:00+00:00",
                "label": snapshot_id,
                "reason": "test",
                "total_docs": 2,
            })
            await database.backup_snapshot_items.insert_many([
                {"snapshot_id": snapshot_id, "collection": "prodotti", "doc": {"id": 1}},
                {"snapshot_id": snapshot_id, "collection": "prodotti", "doc": {"id": 2}},
            ])
        preview = await server.backup_retention_preview(3)
        result = await server.prune_backup_snapshots(3)
        remaining = await database.backup_snapshot_items.count_documents({})
        pruned = await database.backup_snapshots.count_documents({"status": "PRUNED"})
        return preview, result, remaining, pruned

    preview, result, remaining, pruned = asyncio.run(scenario())

    assert preview["snapshot_da_svuotare"] == 2
    assert preview["documenti_da_eliminare_stimati"] == 4
    assert result["documenti_eliminati"] == 4
    assert remaining == 6
    assert pruned == 2


def test_backup_retention_keeps_complete_and_sector_snapshots_separately(monkeypatch):
    database = AsyncMongoMockClient()["backup_retention_by_type"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        for partial in (False, True):
            for index in range(4):
                snapshot_id = f"{'sector' if partial else 'full'}-{index}"
                await database.backup_snapshots.insert_one({
                    "id": snapshot_id,
                    "status": "READY",
                    "partial": partial,
                    "created_at": f"2026-10-{index + 1:02d}T10:00:00+00:00",
                    "label": snapshot_id,
                    "reason": "test",
                    "total_docs": 1,
                })
                await database.backup_snapshot_items.insert_one({
                    "snapshot_id": snapshot_id,
                    "collection": "prodotti",
                    "doc": {"id": snapshot_id},
                })
        preview = await server.backup_retention_preview(2, 3)
        result = await server.prune_backup_snapshots(2, 3)
        remaining = await database.backup_snapshots.find(
            {"status": "READY"}, {"_id": 0, "partial": 1}
        ).to_list(None)
        return preview, result, remaining

    preview, result, remaining = asyncio.run(scenario())

    assert preview["snapshot_da_svuotare"] == 3
    assert result["documenti_eliminati"] == 3
    assert sum(not row["partial"] for row in remaining) == 2
    assert sum(row["partial"] for row in remaining) == 3


def test_daily_backup_is_created_once_per_business_day(monkeypatch):
    database = AsyncMongoMockClient()["daily_backup"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.operation_locks.insert_one({
            "_id": "daily-backup:2026-10-20",
            "token": "stale",
            "expires_at": datetime(2026, 10, 20, 4, 0, tzinfo=timezone.utc),
        })
        first = await server.ensure_daily_backup(
            datetime(2026, 10, 20, 5, 30, tzinfo=timezone.utc)
        )
        second = await server.ensure_daily_backup(
            datetime(2026, 10, 20, 20, 30, tzinfo=timezone.utc)
        )
        following_day = await server.ensure_daily_backup(
            datetime(2026, 10, 21, 5, 30, tzinfo=timezone.utc)
        )
        count = await database.backup_snapshots.count_documents({
            "reason": server.DAILY_BACKUP_REASON,
            "status": "READY",
        })
        return first, second, following_day, count

    first, second, following_day, count = asyncio.run(scenario())

    assert first["created_now"] is True
    assert second["created_now"] is False
    assert second["id"] == first["id"]
    assert following_day["created_now"] is True
    assert count == 2


def test_daily_backup_can_continue_after_status_response(monkeypatch):
    database = AsyncMongoMockClient()["scheduled_daily_backup"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        instant = datetime(2026, 10, 22, 5, 30, tzinfo=timezone.utc)
        scheduled = await server.schedule_daily_backup(instant)
        for _ in range(20):
            await asyncio.sleep(0)
            ready = await database.backup_snapshots.find_one({
                "reason": server.DAILY_BACKUP_REASON,
                "backup_day": "2026-10-22",
            })
            if ready:
                break
        status = await server.schedule_daily_backup(instant)
        return scheduled, status

    scheduled, status = asyncio.run(scenario())

    assert scheduled["backup_day"] == "2026-10-22"
    assert scheduled["in_progress"] is True
    assert scheduled["inventory_capture"]["day"] == "2026-10-22"
    assert status["in_progress"] is False
    assert status["status"] == "READY"


def test_backup_file_validation_requires_every_operational_collection():
    collections = {name: [] for name in server.BACKUP_COLLECTIONS}
    collections["vendite"] = [{"id": "sale-1", "importo": 5.8}]
    payload = {
        "format": server.BACKUP_FILE_FORMAT,
        "version": server.BACKUP_FILE_VERSION,
        "collections": collections,
    }

    assert server._validate_backup_file(payload)["vendite"][0]["id"] == "sale-1"

    del collections["vendite"]
    try:
        server._validate_backup_file(payload)
    except server.HTTPException as exc:
        assert exc.status_code == 422
        assert "vendite" in exc.detail
    else:
        raise AssertionError("Un backup privo delle vendite deve essere rifiutato")


def test_backup_snapshot_does_not_truncate_after_25000_documents(monkeypatch):
    database = AsyncMongoMockClient()["backup_over_25000"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.prodotti.insert_many([
            {"id": f"p-{index}", "codice": f"P{index}"}
            for index in range(25_001)
        ])
        snapshot = await server.create_backup_snapshot(
            "Backup grande", collection_names=["prodotti"]
        )
        stored = await database.backup_snapshot_items.count_documents({
            "snapshot_id": snapshot["id"], "collection": "prodotti",
        })
        return snapshot, stored

    snapshot, stored = asyncio.run(scenario())
    assert snapshot["counts"]["prodotti"] == 25_001
    assert stored == 25_001
    assert snapshot["checksums"]["prodotti"]


def test_backup_validation_rejects_checksum_mismatch():
    collections = {name: [] for name in server.BACKUP_COLLECTIONS}
    collections["prodotti"] = [{"id": "p1", "codice": "P1"}]
    payload = {
        "format": server.BACKUP_FILE_FORMAT,
        "version": server.BACKUP_FILE_VERSION,
        "counts": {name: len(docs) for name, docs in collections.items()},
        "checksums": {"prodotti": hashlib.sha256(b"alterato").hexdigest()},
        "collections": collections,
    }

    with pytest.raises(HTTPException, match="Checksum") as caught:
        server._validate_backup_file(payload)

    assert caught.value.status_code == 422


def test_backup_checksum_round_trip_uses_stable_document_order(monkeypatch):
    database = AsyncMongoMockClient()["backup_checksum_roundtrip"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.prodotti.insert_many([
            {"id": "p2", "codice": "P2"},
            {"id": "p1", "codice": "P1"},
        ])
        snapshot = await server.create_backup_snapshot(
            "Checksum", collection_names=["prodotti"]
        )
        stored = await server._backup_documents(snapshot["id"], ["prodotti"])
        collections = {name: [] for name in server.BACKUP_COLLECTIONS}
        collections["prodotti"] = stored["prodotti"]
        payload = {
            "format": server.BACKUP_FILE_FORMAT,
            "version": server.BACKUP_FILE_VERSION,
            "counts": {name: len(docs) for name, docs in collections.items()},
            "checksums": snapshot["checksums"],
            "collections": collections,
        }
        return server._validate_backup_file(payload)

    validated = asyncio.run(scenario())
    assert [doc["id"] for doc in validated["prodotti"]] == ["p2", "p1"]


def test_restore_lock_rejects_concurrent_restore(monkeypatch):
    database = AsyncMongoMockClient()["restore_lock"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.operation_locks.insert_one({"_id": "backup-restore", "token": "other"})
        with pytest.raises(HTTPException) as caught:
            async with server._restore_lock():
                pass
        return caught.value

    error = asyncio.run(scenario())
    assert error.status_code == 409


def test_restore_waits_for_admitted_write_and_blocks_new_writes(monkeypatch):
    database = AsyncMongoMockClient()["restore_write_gate"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        restore_entered = asyncio.Event()
        finish_restore = asyncio.Event()

        async def restore():
            async with server._restore_lock():
                restore_entered.set()
                await finish_restore.wait()

        async with server.backup["mutation_gate"]():
            task = asyncio.create_task(restore())
            await asyncio.sleep(0.05)
            assert not restore_entered.is_set()
        await asyncio.wait_for(restore_entered.wait(), 2)
        with pytest.raises(HTTPException) as caught:
            async with server.backup["mutation_gate"]():
                pass
        assert caught.value.status_code == 503
        finish_restore.set()
        await task
        async with server.backup["mutation_gate"]():
            pass

    asyncio.run(scenario())


def test_restore_middleware_blocks_mutation_but_allows_restore(monkeypatch):
    database = AsyncMongoMockClient()["restore_http_gate"]
    monkeypatch.setattr(server, "db", database)
    monkeypatch.setenv("ENVIRONMENT", "production")

    async def scenario():
        async def call_next(_request):
            return Response(status_code=204)

        async with server._restore_lock():
            mutation = Request({"type": "http", "method": "POST", "path": "/api/prodotti"})
            blocked = await server.pause_mutations_during_restore(mutation, call_next)
            assert blocked.status_code == 503
            restore = Request({"type": "http", "method": "POST", "path": "/api/backup/restore-file"})
            allowed = await server.pause_mutations_during_restore(restore, call_next)
            assert allowed.status_code == 204

    asyncio.run(scenario())


def test_official_restore_file_accepts_more_than_old_twenty_mib_limit(monkeypatch):
    database = AsyncMongoMockClient()["restore_large_file"]
    monkeypatch.setattr(server, "db", database)
    payload = {
        "format": server.BACKUP_FILE_FORMAT,
        "version": server.BACKUP_FILE_VERSION,
        "collections": {name: [] for name in server.BACKUP_COLLECTIONS},
    }
    raw = json.dumps(payload).encode() + b" " * (20 * 1024 * 1024)

    async def scenario():
        file = UploadFile(file=io.BytesIO(raw), filename="backup.json")
        return await server.backup_restore_file(file)

    result = asyncio.run(scenario())
    assert result["ok"] is True


def test_export_refuses_file_larger_than_import_limit(monkeypatch):
    database = AsyncMongoMockClient()["backup_export_cap"]
    monkeypatch.setattr(server, "db", database)
    monkeypatch.setattr(backup_module, "MAX_BACKUP_FILE_BYTES", 512)

    async def scenario():
        await database.prodotti.insert_one({"id": "p1", "codice": "P1", "descrizione": "A" * 1024})
        snapshot = await server.create_backup_snapshot("Backup limitato")
        with pytest.raises(HTTPException) as caught:
            await server.backup_download(snapshot["id"])
        return caught.value

    error = asyncio.run(scenario())
    assert error.status_code == 413


def test_restore_recovers_expired_write_lease(monkeypatch):
    database = AsyncMongoMockClient()["expired_write_lease"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.operation_locks.insert_one({
            "_id": backup_module.BACKUP_WRITE_GATE_ID,
            "writers": {"interrupted_worker": "2000-01-01T00:00:00+00:00"},
            "restoring": False,
        })
        async with server._restore_lock():
            gate = await database.operation_locks.find_one({"_id": backup_module.BACKUP_WRITE_GATE_ID})
            assert gate["restoring"] is True
            assert gate["writers"] == {}

    asyncio.run(scenario())


def test_restore_uses_selected_backup_even_when_pre_restore_prunes_it(monkeypatch):
    database = AsyncMongoMockClient()["restore_retention"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        snapshots = []
        for index in range(3):
            await database.prodotti.delete_many({})
            await database.prodotti.insert_one({"id": f"product-{index}"})
            snapshots.append(await server.create_backup_snapshot(f"Backup {index}"))
        await database.app_migrations.insert_one({"id": server.BACKUP_RETENTION_POLICY_ID})

        result = await server.backup_restore(snapshots[0]["id"])
        products = await database.prodotti.find({}, {"_id": 0}).to_list(None)
        selected = await database.backup_snapshots.find_one({"id": snapshots[0]["id"]})
        return result, products, selected

    result, products, selected = asyncio.run(scenario())
    assert result["ok"] is True
    assert products == [{"id": "product-0"}]
    assert selected["status"] == "PRUNED"


def test_restore_rejects_missing_snapshot_items_before_changing_data(monkeypatch):
    database = AsyncMongoMockClient()["restore_incomplete"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.prodotti.insert_one({"id": "old-product"})
        snapshot = await server.create_backup_snapshot("Backup originale")
        await database.prodotti.delete_many({})
        await database.prodotti.insert_one({"id": "current-product"})
        await database.backup_snapshot_items.delete_many({
            "snapshot_id": snapshot["id"], "collection": "prodotti",
        })
        with pytest.raises(HTTPException) as caught:
            await server.backup_restore(snapshot["id"])
        products = await database.prodotti.find({}, {"_id": 0}).to_list(None)
        pre_restore_count = await database.backup_snapshots.count_documents({
            "reason": "pre-restore",
        })
        return caught.value, products, pre_restore_count

    error, products, pre_restore_count = asyncio.run(scenario())
    assert error.status_code == 409
    assert "prodotti" in error.detail
    assert products == [{"id": "current-product"}]
    assert pre_restore_count == 0


def test_restore_collections_compensates_standalone_failure(monkeypatch):
    database = AsyncMongoMockClient()["restore_compensation"]

    class FailingParametersCollection:
        def __init__(self, collection):
            self.collection = collection

        def find(self, *args, **kwargs):
            return self.collection.find(*args, **kwargs)

        async def delete_many(self, *args, **kwargs):
            return await self.collection.delete_many(*args, **kwargs)

        async def insert_many(self, documents, **kwargs):
            if any(document.get("nome") == "NEW_PARAM" for document in documents):
                raise RuntimeError("simulated insert failure")
            return await self.collection.insert_many(documents, **kwargs)

    class RestoreDatabase:
        def __getitem__(self, name):
            if name == "parametri":
                return FailingParametersCollection(database.parametri)
            return database[name]

    monkeypatch.setattr(server, "db", RestoreDatabase())

    async def scenario():
        await database.prodotti.insert_one({"id": "old-product", "codice": "OLD"})
        await database.parametri.insert_one({"nome": "OLD_PARAM", "valore": 1})

        with pytest.raises(RuntimeError, match="simulated insert failure"):
            await server._restore_collections({
                "prodotti": [{"id": "new-product", "codice": "NEW"}],
                "parametri": [{"nome": "NEW_PARAM", "valore": 2}],
            })
        return (
            await database.prodotti.find({}, {"_id": 0}).to_list(None),
            await database.parametri.find({}, {"_id": 0}).to_list(None),
        )

    products, parameters = asyncio.run(scenario())

    assert products == [{"id": "old-product", "codice": "OLD"}]
    assert parameters == [{"nome": "OLD_PARAM", "valore": 1}]


def test_restore_cannot_leave_active_ledger_with_older_stock_snapshot(monkeypatch):
    database = AsyncMongoMockClient()["restore_ledger_guard"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.prodotti.insert_one({"id": "p1", "codice": "P1", "giacenza_negozio": 3})
        await database.inventory_movements.insert_one({"id": "m1", "location": "NEGOZIO", "location_id": "P1"})
        with pytest.raises(HTTPException) as caught:
            await server._restore_collections({"prodotti": [{"id": "p1", "codice": "P1", "giacenza_negozio": 5}]})
        product = await database.prodotti.find_one({"id": "p1"}, {"_id": 0})
        return caught.value, product

    error, product = asyncio.run(scenario())
    assert error.status_code == 409
    assert product["giacenza_negozio"] == 3


def test_full_backup_restores_stock_and_movement_identity_together(monkeypatch):
    database = AsyncMongoMockClient()["restore_ledger_roundtrip"]
    monkeypatch.setattr(server, "db", database)

    async def scenario():
        await database.prodotti.insert_one({"id": "p1", "codice": "P1", "giacenza_negozio": 3})
        await database.inventory_movements.insert_one({"_id": "m1", "id": "m1", "location": "NEGOZIO", "location_id": "P1", "balance_after": 3})
        snapshot = await server.create_backup_snapshot("Ledger completo")
        await database.prodotti.update_one({"id": "p1"}, {"$set": {"giacenza_negozio": 1}})
        await database.inventory_movements.insert_one({"_id": "m2", "id": "m2", "location": "NEGOZIO", "location_id": "P1", "balance_after": 1})
        await server.backup_restore(snapshot["id"])
        return (await database.prodotti.find_one({"id": "p1"}, {"_id": 0}),
                await database.inventory_movements.find({}, {"_id": 0}).to_list(None))

    product, movements = asyncio.run(scenario())
    assert product["giacenza_negozio"] == 3
    assert [movement["id"] for movement in movements] == ["m1"]


def test_csv_preview_preserves_payment_types_and_normalizes_dates():
    raw = (
        "Data;Nome prodotto;Prezzo;Colonna;Codice AAMS;Categoria;Pagamento\n"
        "03/10/2026 05:52;WINSTON RED 100s;5,8;1-B02;1783;Sigarette;Contanti\n"
        "03-10-2026 02:49:46;TEREA AZURE;5,5;1-F04;20659;Tabacchi;PagoBancomat\n"
        "2026-10-03T01:20:00;ACQUA;1,0;1-A01;;Bevande;Carte\n"
    )

    parsed = server._parse_csv_vending(raw)

    assert [row["pagamento"] for row in parsed["righe"]] == ["CONTANTI", "PAGOBANCOMAT", "CARTE"]
    assert [row["colonna"] for row in parsed["righe"]] == ["B02", "F04", "A01"]
    assert all(row["data"].startswith("2026-10-03T") for row in parsed["righe"])
    assert parsed["errori"] == []
    assert parsed["saltati"] == 0


def test_csv_preview_accepts_vending_dates_with_two_digit_years():
    raw = (
        "Data;Nome prodotto;Prezzo;Colonna;Codice AAMS;Categoria;Pagamento\n"
        "11/10/26 02:33;CAMEL BLUE SOFT;5,80;1-C11;632;Sigarette;Contanti\n"
        "10-10-26 22:17:05;MARLBORO RED;6,80;1-E09;395;Sigarette;Carte\n"
        "18/7/26 15:48;TEREA AZURE;5,50;1-F04;20659;Tabacchi;PagoBancomat\n"
    )

    summary = server._summarize_vending_csv(server._parse_csv_vending(raw))

    assert summary["righe"] == 3
    assert summary["errori"] == []
    assert summary["importi_pagamenti"] == {
        "CONTANTI": 5.8,
        "CARTE": 6.8,
        "PAGOBANCOMAT": 5.5,
    }
    assert summary["data_da"] == "2026-07-18T15:48:00"
    assert summary["data_a"] == "2026-10-11T02:33:00"


def test_accounting_csv_summary_matches_payment_totals_without_stock_changes():
    raw = (
        "Data;Nome prodotto;Prezzo;Colonna;Codice AAMS;Categoria;Pagamento\n"
        "02/08/2026 05:34;A;10,00;1-A01;1;Tabacchi;Contanti\n"
        "07/10/2026 06:56;B;5,50;1-A02;2;Tabacchi;Carte\n"
        "07/10/2026 06:57;C;4,50;1-A03;3;Tabacchi;PagoBancomat\n"
    )

    summary = server._summarize_vending_csv(server._parse_csv_vending(raw))

    assert summary["righe"] == 3
    assert summary["pagamenti"] == {"CONTANTI": 1, "CARTE": 1, "PAGOBANCOMAT": 1}
    assert summary["importi_pagamenti"] == {
        "CONTANTI": 10.0,
        "CARTE": 5.5,
        "PAGOBANCOMAT": 4.5,
    }
    assert summary["totale_elettronici"] == 10.0
    assert summary["totale"] == 20.0
    assert summary["data_da"] == "2026-08-02T05:34:00"
    assert summary["data_a"] == "2026-10-07T06:57:00"


def test_csv_preview_filters_rows_after_latest_excel_vending_timestamp():
    rows = [
        {"data": "2026-10-02T07:58:00", "nome": "Gia presente"},
        {"data": "2026-10-02T10:27:00", "nome": "Nuova stesso giorno"},
        {"data": "2026-10-03T05:52:00", "nome": "Nuova giorno dopo"},
    ]
    historical = [{"raw": ["id", "2026-10-02 07:58:00", "2026-10-02"]}]

    filtered, cutoff = server._filter_new_csv_vending_rows(rows, historical)

    assert cutoff == server.datetime(2026, 10, 2, 7, 58)
    assert [row["nome"] for row in filtered] == ["Nuova stesso giorno", "Nuova giorno dopo"]


def test_csv_preview_keeps_every_valid_row_without_excel_history():
    rows = [{"data": "2026-10-03T05:52:00", "nome": "Vendita"}]

    filtered, cutoff = server._filter_new_csv_vending_rows(rows, [])

    assert filtered == rows
    assert cutoff is None


def test_vending_column_normalization_preserves_internal_codes():
    assert server._normalize_vending_column("1-B02") == "B02"
    assert server._normalize_vending_column(" 1-f04 ") == "F04"
    assert server._normalize_vending_column("A07") == "A07"


def test_backup_includes_operational_idempotency_ledgers():
    from backend.backup_router import BACKUP_COLLECTIONS, OPTIONAL_BACKUP_COLLECTIONS

    for collection in ("vendite_bulk_imports", "cassa_rapida_batches", "vending_operations", "accounting_baselines"):
        assert collection in BACKUP_COLLECTIONS
        # Backups created before these collections existed remain restorable.
        assert collection in OPTIONAL_BACKUP_COLLECTIONS
