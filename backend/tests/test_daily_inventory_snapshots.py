"""Daily stock observation is compact, idempotent and keeps unknown stock unknown."""
import asyncio
from datetime import datetime, timezone

from mongomock_motor import AsyncMongoMockClient

from backend.daily_inventory_snapshots import capture_daily_inventory
from backend import backup_router as backup_module
from backend import server


def test_one_document_per_day_preserves_first_observation_and_location_identity():
    db = AsyncMongoMockClient()["daily_stock_capture"]

    async def scenario():
        await db.prodotti.insert_many([
            {"codice": "P", "giacenza_negozio": 3},
            {"codice": "Q", "giacenza_negozio": None},
        ])
        await db.vending.insert_one({"id": "column-1", "codice": "P", "giacenza": 2})
        first = await capture_daily_inventory(
            db, day="2026-12-24", captured_at=datetime(2026, 12, 24, 8, tzinfo=timezone.utc),
        )
        await db.prodotti.update_one({"codice": "P"}, {"$set": {"giacenza_negozio": 1}})
        second = await capture_daily_inventory(
            db, day="2026-12-24", captured_at=datetime(2026, 12, 24, 12, tzinfo=timezone.utc),
        )
        saved = await db.daily_inventory_snapshots.find_one({"id": "2026-12-24"}, {"_id": 0})
        count = await db.daily_inventory_snapshots.count_documents({})
        return first, second, saved, count

    first, second, saved, count = asyncio.run(scenario())
    assert first["created"] is True
    assert second["created"] is False
    assert count == 1
    assert saved["entry_count"] == 3
    observed = {(row["location"], row["location_id"]): row for row in saved["locations"]}
    assert observed[("NEGOZIO", "P")]["stock"] == 3
    assert observed[("NEGOZIO", "Q")]["stock"] is None
    assert observed[("NEGOZIO", "Q")]["quality"] == "INVALID"
    assert observed[("VENDING", "column-1")]["stock"] == 2
    assert saved["captured_at"].startswith("2026-12-24T08:00:00")

    # Export omits Mongo's _id. The stable id survives restore and prevents
    # a later capture from replacing the historical observation.
    restored_db = AsyncMongoMockClient()["restored_daily_stock_capture"]

    async def restore_and_retry():
        await restored_db.daily_inventory_snapshots.insert_one(dict(saved))
        await restored_db.prodotti.insert_one({"codice": "P", "giacenza_negozio": 99})
        await capture_daily_inventory(restored_db, day="2026-12-24",
                                      captured_at=datetime(2026, 12, 24, 18, tzinfo=timezone.utc))
        return await restored_db.daily_inventory_snapshots.find_one({"id": "2026-12-24"}, {"_id": 0})

    assert asyncio.run(restore_and_retry())["locations"] == saved["locations"]


def test_capture_runs_when_daily_backup_already_exists(monkeypatch):
    db = AsyncMongoMockClient()["daily_stock_after_backup"]
    monkeypatch.setattr(server, "db", db)

    async def scenario():
        await db.prodotti.insert_one({"codice": "P", "giacenza_negozio": 4})
        await db.backup_snapshots.insert_one({
            "id": "prior-backup", "reason": server.DAILY_BACKUP_REASON,
            "backup_day": "2026-12-24", "status": "READY",
        })
        result = await server.schedule_daily_backup(datetime(2026, 12, 24, 8, tzinfo=timezone.utc))
        for _ in range(30):
            await asyncio.sleep(0)
            snapshot = await db.daily_inventory_snapshots.find_one({"id": "2026-12-24"})
            if snapshot:
                return result, snapshot
        return result, None

    result, snapshot = asyncio.run(scenario())
    assert result["created_now"] is False
    assert snapshot is not None
    assert snapshot["locations"][0]["stock"] == 4


def test_capture_failure_does_not_block_daily_backup(monkeypatch):
    db = AsyncMongoMockClient()["daily_stock_failure"]
    monkeypatch.setattr(server, "db", db)

    async def fail_capture(*_args, **_kwargs):
        raise RuntimeError("test failure")

    monkeypatch.setattr(backup_module, "capture_daily_inventory", fail_capture)

    async def scenario():
        result = await server.schedule_daily_backup(datetime(2026, 12, 25, 8, tzinfo=timezone.utc))
        for _ in range(80):
            await asyncio.sleep(0)
            backup = await db.backup_snapshots.find_one({
                "reason": server.DAILY_BACKUP_REASON,
                "backup_day": "2026-12-25", "status": "READY",
            })
            if backup:
                return result, backup
        return result, None

    result, backup = asyncio.run(scenario())
    assert result["inventory_capture"]["captured"] is False
    assert backup is not None
