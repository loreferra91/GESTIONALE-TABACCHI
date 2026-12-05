import asyncio
import os

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from starlette.requests import Request

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

from backend.local_ai_actions import LocalActionPlanner
from backend import server


def test_stock_proposal_is_read_only_until_one_time_confirmation():
    database = AsyncMongoMockClient()["ai_action_stock"]

    async def scenario():
        await database.prodotti.insert_one({
            "codice": "A", "descrizione": "Prodotto A",
            "giacenza_negozio": 3, "giacenza_vending": 2,
        })
        await database.vending.insert_one({
            "id": "col-a", "colonna": "A1", "codice": "A",
            "giacenza": 2, "capacita_max": 5,
        })
        applied = []

        async def apply_stock(code, body, request):
            applied.append((code, body, request))
            await database.prodotti.update_one({"codice": code}, {"$set": {"giacenza_negozio": body.giacenza_negozio}})
            return {"ok": True}

        planner = LocalActionPlanner(
            get_database=lambda: database, apply_stock=apply_stock,
            apply_minimum=lambda *_: None,
        )
        proposal = await planner.propose("stock_adjustment", {
            "codice": "A", "giacenza_negozio": 4,
            "giacenza_vending": 3, "motivazione": "Conteggio fisico",
        }, "desktop")
        assert proposal["requires_confirmation"] is True
        assert proposal["changes"] == [
            {"label": "Negozio", "before": 3, "after": 4},
            {"label": "Vending", "before": 2, "after": 3},
        ]
        assert proposal["columns"] == [{"column": "A1", "before": 2, "after": 3}]
        assert (await database.prodotti.find_one({"codice": "A"}))["giacenza_negozio"] == 3
        assert not applied

        with pytest.raises(HTTPException) as wrong_user:
            await planner.confirm(proposal["id"], "another-user", object())
        assert wrong_user.value.status_code == 403
        result = await planner.confirm(proposal["id"], "desktop", object())
        assert result["applied"] is True
        assert applied[0][1].attesa_giacenza_negozio == 3
        assert applied[0][1].attesa_giacenza_vending == 2
        assert applied[0][1].motivazione.startswith("Assistente locale:")
        assert (await database.prodotti.find_one({"codice": "A"}))["giacenza_negozio"] == 4
        with pytest.raises(HTTPException) as reused:
            await planner.confirm(proposal["id"], "desktop", object())
        assert reused.value.status_code == 404

    asyncio.run(scenario())


def test_minimum_stock_preview_preserves_business_version():
    database = AsyncMongoMockClient()["ai_action_minimum"]

    async def scenario():
        await database.prodotti.insert_one({
            "codice": "B", "descrizione": "Prodotto B",
            "scorta_minima_negozio_auto_order": 3, "auto_order_version": 7,
        })
        applied = []

        async def apply_minimum(code, body):
            applied.append((code, body))
            return {"codice": code, "minimo": body.minimo}

        planner = LocalActionPlanner(
            get_database=lambda: database,
            apply_stock=lambda *_: None,
            apply_minimum=apply_minimum,
        )
        proposal = await planner.propose("minimum_stock", {"codice": "B", "minimo": 6}, "desktop")
        assert proposal["changes"] == [{"label": "Scorta minima", "before": 3, "after": 6}]
        assert (await database.prodotti.find_one({"codice": "B"}))["scorta_minima_negozio_auto_order"] == 3
        await planner.confirm(proposal["id"], "desktop", object())
        assert applied[0][1].minimo == 6
        assert applied[0][1].version == 7

    asyncio.run(scenario())


def test_order_preview_requires_reliable_snapshot_and_explicit_confirmation():
    database = AsyncMongoMockClient()["ai_action_order"]
    applied = []
    snapshot = {
        "data_quality": "DATI_AFFIDABILI", "snapshot_key": "snapshot-1",
        "righe": [{"codice": "A", "descrizione": "Prodotto A", "qta_da_ordinare": 4}],
    }

    async def get_auto_order():
        return snapshot

    def select_order_rows(ao, requested):
        if requested:
            return [{**ao["righe"][0], "qta_da_ordinare": requested[0].quantita}]
        return ao["righe"]

    async def apply_order(body):
        applied.append(body)
        return {"ok": True}

    planner = LocalActionPlanner(
        get_database=lambda: database, apply_stock=lambda *_: None,
        apply_minimum=lambda *_: None, get_auto_order=get_auto_order,
        select_order_rows=select_order_rows, apply_order=apply_order,
    )

    async def scenario():
        proposal = await planner.propose("order_draft", {"codice": "A", "quantita": 6}, "desktop")
        assert proposal["changes"] == [{"label": "A · Prodotto A", "before": "—", "after": 6}]
        assert proposal["confirm_label"] == "Conferma e crea ordine locale"
        assert not applied
        result = await planner.confirm(proposal["id"], "desktop", object())
        assert result["applied"] is True
        assert applied[0].snapshot_key == "snapshot-1"
        assert applied[0].righe[0].quantita == 6
        assert applied[0].idempotency_key.startswith("ai-local:")
        with pytest.raises(HTTPException) as reused:
            await planner.confirm(proposal["id"], "desktop", object())
        assert reused.value.status_code == 404
        snapshot["data_quality"] = "DATI_PARZIALI"
        with pytest.raises(ValueError):
            await planner.propose("order_draft", {}, "desktop")

    asyncio.run(scenario())


def test_changed_vending_column_invalidates_preview():
    database = AsyncMongoMockClient()["ai_action_stale"]

    async def scenario():
        await database.prodotti.insert_one({"codice": "A", "giacenza_negozio": 2})
        await database.vending.insert_one({
            "id": "col-a", "colonna": "A1", "codice": "A",
            "giacenza": 1, "capacita_max": 5,
        })
        applied = []

        async def apply_stock(*args):
            applied.append(args)

        planner = LocalActionPlanner(
            get_database=lambda: database, apply_stock=apply_stock,
            apply_minimum=lambda *_: None,
        )
        proposal = await planner.propose("stock_adjustment", {
            "codice": "A", "giacenza_vending": 2,
            "motivazione": "Conteggio fisico",
        }, "desktop")
        await database.vending.update_one({"id": "col-a"}, {"$set": {"giacenza": 2}})
        with pytest.raises(HTTPException) as stale:
            await planner.confirm(proposal["id"], "desktop", object())
        assert stale.value.status_code == 409
        assert not applied

    asyncio.run(scenario())


def test_proposals_reject_invalid_or_ambiguous_values():
    database = AsyncMongoMockClient()["ai_action_invalid"]

    async def scenario():
        await database.prodotti.insert_one({"codice": "A", "giacenza_negozio": 1})
        planner = LocalActionPlanner(
            get_database=lambda: database,
            apply_stock=lambda *_: None,
            apply_minimum=lambda *_: None,
        )
        for kind, args in (
            ("stock_adjustment", {"codice": "A", "giacenza_negozio": True, "motivazione": "Conteggio fisico"}),
            ("stock_adjustment", {"codice": "A", "giacenza_negozio": -1, "motivazione": "Conteggio fisico"}),
            ("stock_adjustment", {"codice": "A", "giacenza_negozio": 2, "motivazione": "x"}),
            ("minimum_stock", {"codice": "A", "minimo": 100001}),
            ("unsupported", {"codice": "A"}),
        ):
            with pytest.raises(ValueError):
                await planner.propose(kind, args, "desktop")

    asyncio.run(scenario())


def test_confirmed_stock_action_uses_existing_adjustment_and_audit(monkeypatch):
    database = AsyncMongoMockClient()["ai_action_business_route"]
    monkeypatch.setattr(server, "db", database)
    monkeypatch.delenv("GESTIONALE_DESKTOP_STRICT_MODE", raising=False)

    async def scenario():
        await database.prodotti.insert_one({
            "id": "product-a", "codice": "A", "descrizione": "Prodotto A",
            "giacenza_negozio": 2, "giacenza_vending": 1,
        })
        await database.vending.insert_one({
            "id": "column-a", "colonna": "A1", "codice": "A",
            "giacenza": 1, "capacita_max": 5,
        })
        planner = LocalActionPlanner(
            get_database=lambda: database,
            apply_stock=server.update_giacenza_reale,
            apply_minimum=server.auto_order_module["update_scorta_minima"],
        )
        preview = await planner.propose("stock_adjustment", {
            "codice": "A", "giacenza_negozio": 3,
            "motivazione": "Conteggio fisico",
        }, "desktop")
        request = Request({"type": "http", "headers": []})
        request.state.authenticated_user = "desktop"
        result = await planner.confirm(preview["id"], "desktop", request)
        assert result["applied"] is True
        assert (await database.prodotti.find_one({"codice": "A"}))["giacenza_negozio"] == 3
        adjustment = await database.rettifiche_inventario.find_one({"codice": "A"})
        assert adjustment["quantita_precedente"] == 2
        assert adjustment["quantita_nuova"] == 3
        assert adjustment["motivazione"].startswith("Assistente locale:")
        assert await database.audit_events.count_documents({}) >= 1

    asyncio.run(scenario())
