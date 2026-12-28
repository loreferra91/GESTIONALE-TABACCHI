import asyncio

from mongomock_motor import AsyncMongoMockClient

from backend.inventory_ledger import append_movement, reconcile_location


def test_ledger_reconciles_current_stock_and_detects_unrecorded_changes():
    db = AsyncMongoMockClient()["ledger_test"]

    async def exercise():
        await db.vending.insert_one({"id": "c1", "colonna": "F02", "codice": "P1", "giacenza": 4, "capacita_max": 6})
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "STORICO_NON_AVVIATO"
        first = await append_movement(db, source="VENDITA_CSV", source_id="s1", location="VENDING", location_id="c1", code="P1", column="F02", delta=-1, before=5)
        assert first["chain_status"] == "STARTS_HERE"
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "COERENTE"
        second = await append_movement(db, source="VENDITA_CSV", source_id="s2", location="VENDING", location_id="c1", code="P1", column="F02", delta=-1, before=5)
        assert second["chain_status"] == "UNRECORDED_CHANGE"
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "LACUNA_STORICA"
        third = await append_movement(db, source="VENDITA_CSV", source_id="s3", location="VENDING", location_id="c1", code="P1", column="F02", delta=-1, before=4)
        assert third["chain_status"] == "CONTINUOUS"
        await db.vending.update_one({"id": "c1"}, {"$set": {"giacenza": 3}})
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "LACUNA_STORICA"
        await db.vending.update_one({"id": "c1"}, {"$set": {"giacenza": 2}})
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "SALDO_DIVERGENTE"
        assert await db.inventory_movements.count_documents({}) == 3
    asyncio.run(exercise())


def test_ledger_rejects_duplicate_source_and_negative_balance():
    db = AsyncMongoMockClient()["ledger_duplicate_test"]

    async def exercise():
        await append_movement(db, source="VENDITA_MANUALE", source_id="s1", location="NEGOZIO", location_id="P1", code="P1", delta=-1, before=2)
        try:
            await append_movement(db, source="VENDITA_MANUALE", source_id="s1", location="NEGOZIO", location_id="P1", code="P1", delta=-1, before=2)
        except Exception:
            pass
        else:
            raise AssertionError("duplicate movement accepted")
        try:
            await append_movement(db, source="VENDITA_MANUALE", source_id="s2", location="NEGOZIO", location_id="P1", code="P1", delta=-2, before=1)
        except ValueError:
            pass
        else:
            raise AssertionError("negative balance accepted")
    asyncio.run(exercise())


def test_completed_full_vending_refill_reanchors_current_stock_after_old_gap():
    db = AsyncMongoMockClient()["ledger_full_refill_test"]

    async def exercise():
        await db.vending.insert_one({"id": "c1", "colonna": "C11", "codice": "AMMS632", "giacenza": 4, "capacita_max": 5})
        await append_movement(db, source="VENDITA_CSV", source_id="s1", location="VENDING",
                              location_id="c1", code="AMMS632", delta=-1, before=5)
        await append_movement(db, source="VENDITA_CSV", source_id="s2", location="VENDING",
                              location_id="c1", code="AMMS632", delta=-1, before=5)
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "LACUNA_STORICA"
        await db.vending.update_one({"id": "c1"}, {"$set": {"giacenza": 5}})
        await append_movement(db, source="RICARICA_COMPLETA", source_id="refill", location="VENDING",
                              location_id="c1", code="AMMS632", delta=1, before=4)
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "LACUNA_STORICA"
        await db.vending_operations.insert_one({"idempotency_key": "refill", "status": "completed",
                                                "operation": "RICARICA_COMPLETA"})
        check = await reconcile_location(db, location="VENDING", location_id="c1")
        assert check["status"] == "COERENTE_DA_RICARICA_COMPLETA"
        assert check["historical_gap_before_full_refill"] is True
        assert check["full_refill_at"]
        await db.vending.update_one({"id": "c1"}, {"$set": {"giacenza": 4}})
        await append_movement(db, source="VENDITA_CSV", source_id="s3", location="VENDING",
                              location_id="c1", code="AMMS632", delta=-1, before=5)
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "COERENTE_DA_RICARICA_COMPLETA"
        await append_movement(db, source="VENDITA_CSV", source_id="s4", location="VENDING",
                              location_id="c1", code="AMMS632", delta=-1, before=5)
        assert (await reconcile_location(db, location="VENDING", location_id="c1"))["status"] == "LACUNA_STORICA"

    asyncio.run(exercise())
