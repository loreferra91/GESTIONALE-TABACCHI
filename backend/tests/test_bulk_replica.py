"""Real transactions: explicitly gated, loopback-only, disposable database."""
import asyncio
import os
import uuid
from urllib.parse import urlsplit
import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from backend import server


def test_bulk_real_concurrency_and_undo(monkeypatch):
    uri = os.environ.get('CERT_MONGO_URL')
    if not uri:
        pytest.skip('requires local disposable CERT_MONGO_URL')
    assert urlsplit(uri).hostname in {'127.0.0.1', 'localhost', '::1'}
    async def scenario():
        client = AsyncIOMotorClient(uri)
        name = 'gestionale_cert_bulk_' + uuid.uuid4().hex
        db = client[name]
        monkeypatch.setattr(server, 'db', db)
        try:
            assert (await client.admin.command('hello')).get('setName')
            await db.prodotti.insert_one({'codice': 'P1', 'giacenza_negozio': 20, 'venduti_negozio': 0})
            await db.vendite_bulk_imports.create_index('idempotency_key', unique=True, sparse=True)
            await db.vendite_storni.create_index('id', unique=True)
            body = server.BulkVenditaIn(idempotency_key='replica-bulk-key', righe=[{'codice': 'P1', 'quantita': 2, 'importo': 10}])
            results = await asyncio.gather(*(server.bulk_vendite(body) for _ in range(4)))
            assert len({r['batch_id'] for r in results}) == 1
            assert await db.vendite.count_documents({}) == 1
            assert (await db.prodotti.find_one({'codice': 'P1'}))['giacenza_negozio'] == 18
            # Intentional identical operation with another stable key remains possible.
            distinct = await server.bulk_vendite(body.model_copy(update={'idempotency_key': 'replica-second-key'}))
            assert distinct['batch_id'] != results[0]['batch_id']
            batch_id = results[0]['batch_id']
            outcomes = await asyncio.gather(*(server.annulla_bulk_vendite(batch_id) for _ in range(2)), return_exceptions=True)
            assert sum(isinstance(r, dict) for r in outcomes) == 1
            assert any(isinstance(r, HTTPException) and r.status_code == 404 for r in outcomes)
            assert (await db.prodotti.find_one({'codice': 'P1'}))['giacenza_negozio'] == 18
            assert await db.vendite_storni.count_documents({'batch_id': batch_id}) == 1
            assert await db.vendite.count_documents({'batch_id': distinct['batch_id']}) == 1
            # A write then raised exception must roll back through the real wrapper.
            async def abort(session):
                await db.prodotti.update_one({'codice': 'P1'}, {'$inc': {'giacenza_negozio': -7}}, session=session)
                raise RuntimeError('injected abort')
            with pytest.raises(RuntimeError, match='injected abort'):
                await server._run_transactionally(abort)
            assert (await db.prodotti.find_one({'codice': 'P1'}))['giacenza_negozio'] == 18
        finally:
            await client.drop_database(name)
            client.close()
    asyncio.run(scenario())
