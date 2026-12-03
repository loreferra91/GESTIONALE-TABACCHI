"""Import online JSON exports into an isolated desktop database only."""
import asyncio
import hashlib
import io
import json

import pytest
from fastapi import HTTPException, UploadFile
from mongomock_motor import AsyncMongoMockClient
from motor.motor_asyncio import AsyncIOMotorClient
from uuid import uuid4

from backend.backup_router import BACKUP_COLLECTIONS, OPTIONAL_BACKUP_COLLECTIONS, create_backup_router
from backend.tests.test_desktop_sale_replica import _safe_url


def export_payload(*, omit=()):
    collections = {
        name: ([{"id": "online-product", "nome": "Test"}] if name == "prodotti" else [])
        for name in BACKUP_COLLECTIONS if name not in omit
    }
    checksums = {}
    for name, documents in collections.items():
        digest = hashlib.sha256()
        for doc in documents:
            digest.update(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode())
            digest.update(b"\n")
        checksums[name] = digest.hexdigest()
    return {
        "format": "gestionale-tabacchi-backup", "version": 1,
        "created_at": "2026-12-03T10:00:00+00:00",
        "collections": collections,
        "counts": {name: len(docs) for name, docs in collections.items()},
        "checksums": checksums,
    }


def local_router(database):
    async def read_capped(file, max_bytes):
        assert max_bytes == 100 * 1024 * 1024
        return await file.read()

    async def run_transactionally(operation):
        return await operation(None)

    return create_backup_router(
        get_database=lambda: database, session_kwargs=lambda _session: {},
        run_transactionally=run_transactionally, read_capped=read_capped,
        desktop_strict_mode=lambda: True,
    )


def test_desktop_import_replaces_local_copy_and_clears_old_optional_data():
    database = AsyncMongoMockClient()["desktop_import_disposable"]
    router = local_router(database)
    omitted = next(iter(OPTIONAL_BACKUP_COLLECTIONS))
    payload = export_payload(omit={omitted})

    async def scenario():
        await database.prodotti.insert_one({"id": "local-product"})
        await database[omitted].insert_one({"id": "stale-local"})
        file = UploadFile(filename="online.json", file=io.BytesIO(json.dumps(payload).encode()))
        result = await router["backup_restore_file"](file)
        products = await database.prodotti.find({}, {"_id": 0}).to_list(None)
        stale = await database[omitted].count_documents({})
        old = await database.backup_snapshot_items.find_one({
            "snapshot_id": result["pre_restore_backup"], "collection": "prodotti",
        })
        return result, products, stale, old

    result, products, stale, old = asyncio.run(scenario())
    assert result["ok"] and result["restored_docs"] == 1
    assert products == [{"id": "online-product", "nome": "Test"}]
    assert stale == 0
    assert old["doc"]["id"] == "local-product"


@pytest.mark.parametrize("damage", ["missing_checksum", "bad_checksum", "missing_collection"])
def test_desktop_import_rejects_bad_file_without_changing_local_data(damage):
    database = AsyncMongoMockClient()["desktop_import_rejected"]
    router = local_router(database)
    payload = export_payload()
    if damage == "missing_checksum":
        payload["checksums"].pop("prodotti")
    elif damage == "bad_checksum":
        payload["checksums"]["prodotti"] = "0" * 64
    else:
        payload["collections"].pop("prodotti")

    async def scenario():
        await database.prodotti.insert_one({"id": "local-product"})
        file = UploadFile(filename="invalid.json", file=io.BytesIO(json.dumps(payload).encode()))
        with pytest.raises(HTTPException) as error:
            await router["backup_restore_file"](file)
        assert error.value.status_code == 422
        assert await database.prodotti.count_documents({"id": "local-product"}) == 1
        assert await database.backup_snapshots.count_documents({}) == 0

    asyncio.run(scenario())


@pytest.mark.certification
def test_desktop_import_commits_on_disposable_replica_set():
    url = _safe_url()

    async def scenario():
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=4000)
        name = "gestionale_cert_desktop_import_" + uuid4().hex
        database = client[name]
        try:
            hello = await client.admin.command("hello")
            if hello.get("setName") != "rsDesktopCert" or not hello.get("isWritablePrimary"):
                pytest.fail("Expected disposable rsDesktopCert before any write")

            async def read_capped(file, max_bytes):
                assert max_bytes == 100 * 1024 * 1024
                return await file.read()

            async def run_transactionally(operation):
                async with await client.start_session() as session:
                    return await session.with_transaction(operation)

            router = create_backup_router(
                get_database=lambda: database,
                session_kwargs=lambda session: {"session": session} if session else {},
                run_transactionally=run_transactionally,
                read_capped=read_capped,
                desktop_strict_mode=lambda: True,
            )
            await database.prodotti.insert_one({"id": "before"})
            payload = export_payload()
            file = UploadFile(filename="online.json", file=io.BytesIO(json.dumps(payload).encode()))
            result = await router["backup_restore_file"](file)
            assert result["ok"]
            assert await database.prodotti.count_documents({"id": "online-product"}) == 1
            old = await database.backup_snapshot_items.find_one({
                "snapshot_id": result["pre_restore_backup"], "collection": "prodotti",
            })
            assert old["doc"]["id"] == "before"
        finally:
            await client.drop_database(name)
            client.close()

    asyncio.run(scenario())
