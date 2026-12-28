"""3.1 live order policy: authorization, snapshot, bounds and native integration.

All MongoDB operations use mongomock-motor; never open production connections.
"""
import asyncio
import io
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

from backend import server
from backend.auto_order_3_operational import (
    POLICY_2, POLICY_31, apply_stock_register_drifts, policy_snapshot, readiness, select_operational_rows,
)
from backend.auto_order_router import AutoOrderConfermaIn, AutoOrderRigaIn


def test_31_excess_requires_explicit_confirmation_and_is_recorded():
    ao = fixture_ao(righe=[{
        "codice": "P", "descrizione": "P", "prezzo": 5, "lotto_ordine": 10,
        "giacenza_negozio": 0, "qta_da_ordinare": 10,
    }], esclusi=[])
    comparison = {"rows": [{
        "codice": "P", "quantita_suggerita": 20,
        "qualita_previsione": "OSSERVABILE", "anomalie": [],
    }]}
    requested = [AutoOrderRigaIn(codice="P", quantita=30)]
    with pytest.raises(HTTPException) as blocked:
        select_operational_rows(ao, comparison, requested, lambda price, qty: price * qty)
    assert blocked.value.status_code == 422
    rows = select_operational_rows(ao, comparison, requested, lambda price, qty: price * qty,
                                   allow_excess=True)
    assert rows[0]["qta_da_ordinare"] == 30
    assert rows[0]["quantita_3_1_massima"] == 20
    assert rows[0]["quantita_superiore_confermata"] is True
    with pytest.raises(HTTPException):
        select_operational_rows(ao, comparison, [AutoOrderRigaIn(codice="P", quantita=25)],
                                lambda price, qty: price * qty, allow_excess=True)


def fixture_ao(**changes):
    base = {
        "snapshot_key": "auto-order:old",
        "data_quality": "DATI_AFFIDABILI",
        "parametri": {
            "AUTO_ORDER_3_1_ENABLED": 1,
            "AUTO_ORDER_LEAD_TIME_GG": 2,
            "AUTO_ORDER_REVIEW_PERIOD_GG": 12,
        },
        "righe": [],
        "esclusi": [{
            "codice": "P", "descrizione": "P", "prezzo": 5,
            "stato": "MONITORA", "giacenza_negozio": 2,
            "lotto_ordine": 10, "quantita_in_arrivo": 20,
            "quantita_senza_data": 0, "auto_order_version": 0,
        }],
    }
    base.update(changes)
    return base


def fixture_comparison(**changes):
    result = {
        "native_history_days": 90,
        "rows": [{
            "codice": "P", "quantita_suggerita": 30,
            "qualita_previsione": "OSSERVABILE", "anomalie": [],
            "domanda_prevista_gg": 3, "lotto_ordine": 10,
            "motivazione": "Fabbisogno netto 30",
            "metodo_negozio": "BASELINE 10/30", "metodo_vending": "NESSUNA DOMANDA",
        }],
    }
    result.update(changes)
    return result


def test_readiness_needs_explicit_opt_in_real_supplier_schedule_and_native_history():
    ao = fixture_ao()
    comparison = fixture_comparison()
    assert readiness(ao, comparison)["operational_ready"] is True
    assert readiness(ao, comparison)["eligible_products"] == 1
    no_opt_in = fixture_ao(parametri={**ao["parametri"], "AUTO_ORDER_3_1_ENABLED": 0})
    assert readiness(no_opt_in, comparison)["operational_ready"] is False
    no_lead = fixture_ao(parametri={**ao["parametri"], "AUTO_ORDER_LEAD_TIME_GG": 0})
    assert readiness(no_lead, comparison)["operational_ready"] is False
    no_review = fixture_ao(parametri={**ao["parametri"], "AUTO_ORDER_REVIEW_PERIOD_GG": 0})
    assert readiness(no_review, comparison)["operational_ready"] is False
    assert readiness(ao, fixture_comparison(native_history_days=30))["operational_ready"] is False
    assert readiness(fixture_ao(data_quality="DATI_PARZIALI"), comparison)["operational_ready"] is False


def test_readiness_rejects_31_when_quality_suppresses_a_needed_product():
    ao = fixture_ao()
    comparison = fixture_comparison(rows=[
        {"codice": "SAFE", "quantita_suggerita": 30, "quantita_2": 20,
         "qualita_previsione": "OSSERVABILE", "anomalie": []},
        {"codice": "AMMS2214", "quantita_suggerita": 0, "quantita_2": 70,
         "fabbisogno_netto": 61, "data_rischio_esaurimento": "2026-11-11",
         "qualita_previsione": "DATI_AMBIGUI", "anomalie": ["CSV_SENZA_EVENT_KEY"]},
    ])
    result = readiness(ao, comparison)
    assert result["operational_ready"] is False
    assert result["active_policy"] == POLICY_2
    assert result["unverified_needed_products"] == 1
    assert "AMMS2214" in result["operational_blockers"][-1]

    comparison["rows"][1].update(
        quantita_2=0, fabbisogno_netto=0, data_rischio_esaurimento=None
    )
    assert readiness(ao, comparison)["operational_ready"] is True


def test_late_stock_drift_suspends_quantity_and_explains_blocker():
    comparison = fixture_comparison(rows=[{
        "codice": "AMMS632", "quantita_2": 0, "fabbisogno_netto": 12,
        "quantita_calcolata_3_1": 20, "quantita_ordinabile_3_1": 20,
        "quantita_suggerita": 20, "qualita_previsione": "OSSERVABILE",
        "anomalie": [], "motivi_blocco_3_1": [], "ordini_pendenti": 0,
        "costo_acquisto_stimato": None, "valore_listino": 116,
        "simulazione_3": {"stockout_date": None, "ending_stock": 8},
        "predicted_stockout_date": "2027-01-02", "expected_inventory_at_horizon": -12,
        "stato": "ORDINA", "motivazione": "Fabbisogno netto 12.",
    }], summary={
        "pieces_3": 20, "pieces_3_blocked": 0, "products_3_blocked": 0,
        "supplementary_orders": 0, "known_purchase_cost": 0,
        "missing_purchase_costs": 1, "simulated_stockouts_3": 0,
        "mean_positive_ending_stock_3": 8,
    })
    apply_stock_register_drifts(comparison, {"AMMS632": ["NEGOZIO:AMMS632:SALDO_DIVERGENTE"]})
    row = comparison["rows"][0]
    assert row["quantita_calcolata_3_1"] == 20
    assert row["quantita_ordinabile_3_1"] == row["quantita_suggerita"] == 0
    assert row["motivi_blocco_3_1"] == row["anomalie"]
    assert comparison["summary"]["pieces_3"] == 0
    assert comparison["summary"]["pieces_3_blocked"] == 20
    assert comparison["summary"]["products_3_blocked"] == 1
    assert comparison["summary"]["missing_purchase_costs"] == 0
    assert comparison["summary"]["simulated_stockouts_3"] == 1
    assert not readiness(fixture_ao(), comparison)["operational_ready"]
    assert "SALDO_DIVERGENTE" in readiness(fixture_ao(), comparison)["operational_blockers"][-1]


def test_31_selector_allows_verified_supplementary_order_not_unbounded_override():
    ao, comparison = fixture_ao(), fixture_comparison()
    rows = select_operational_rows(
        ao, comparison, [AutoOrderRigaIn(codice="P", quantita=20)],
        lambda price, q: price * q,
    )
    assert rows[0]["qta_da_ordinare"] == 20
    assert rows[0]["quantita_3_1_massima"] == 30
    assert rows[0]["policy_version"] == POLICY_31
    for quantity in (31, 40, 7):
        with pytest.raises(HTTPException) as err:
            select_operational_rows(ao, comparison, [AutoOrderRigaIn(codice="P", quantita=quantity)], lambda p, q: p*q)
        assert err.value.status_code == 422


def test_31_selector_allows_explicit_manual_product_without_forecast_quantity():
    ao = fixture_ao(esclusi=[{**fixture_ao()["esclusi"][0], "quantita_in_arrivo": 0}])
    comparison = fixture_comparison(rows=[{**fixture_comparison()["rows"][0], "quantita_suggerita": 0}])
    with pytest.raises(HTTPException):
        select_operational_rows(ao, comparison, [AutoOrderRigaIn(codice="P", quantita=10)], lambda p, q: p*q)
    rows = select_operational_rows(
        ao, comparison, [AutoOrderRigaIn(codice="P", quantita=20, aggiunto_manualmente=True)],
        lambda p, q: p*q,
    )
    assert rows[0]["qta_da_ordinare"] == 20
    assert rows[0]["aggiunto_manualmente"] is True
    comparison["rows"][0]["qualita_previsione"] = "STORICO INSUFFICIENTE"
    assert select_operational_rows(ao, comparison, [AutoOrderRigaIn(codice="P", quantita=10, aggiunto_manualmente=True)], lambda p, q: p*q)[0]["qta_da_ordinare"] == 10
    assert select_operational_rows(ao, {"rows": []}, [AutoOrderRigaIn(codice="P", quantita=10, aggiunto_manualmente=True)], lambda p, q: p*q)[0]["qta_da_ordinare"] == 10
    with pytest.raises(HTTPException):
        select_operational_rows(ao, comparison, [AutoOrderRigaIn(codice="P", quantita=7, aggiunto_manualmente=True)], lambda p, q: p*q)


def test_31_selector_rejects_anomalies_low_quality_and_duplicate_products():
    ao, forecast = fixture_ao(), fixture_comparison()
    with pytest.raises(HTTPException) as err:
        select_operational_rows(ao, forecast, [AutoOrderRigaIn(codice="P", quantita=10)] * 2, lambda p, q: p*q)
    assert err.value.status_code == 422
    forecast["rows"][0]["anomalie"] = ["CSV_SENZA_EVENT_KEY"]
    with pytest.raises(HTTPException) as err:
        select_operational_rows(ao, forecast, [AutoOrderRigaIn(codice="P", quantita=10)], lambda p, q: p*q)
    assert err.value.status_code == 409
    forecast["rows"][0]["anomalie"] = []
    forecast["rows"][0]["qualita_previsione"] = "STORICO INSUFFICIENTE"
    with pytest.raises(HTTPException):
        select_operational_rows(ao, forecast, [AutoOrderRigaIn(codice="P", quantita=10)], lambda p, q: p*q)
    ao["esclusi"][0]["quantita_senza_data"] = 20
    forecast["rows"][0]["qualita_previsione"] = "OSSERVABILE"
    with pytest.raises(HTTPException):
        select_operational_rows(ao, forecast, [AutoOrderRigaIn(codice="P", quantita=10)], lambda p, q: p*q)


def test_31_snapshot_changes_with_stock_forecast_policy_and_pending_supply():
    ao, result = fixture_ao(), fixture_comparison()
    initial = policy_snapshot(ao, result)
    assert policy_snapshot(ao, result) == initial
    assert policy_snapshot(fixture_ao(snapshot_key="other"), result) != initial
    assert policy_snapshot(ao, fixture_comparison(rows=[{**result["rows"][0], "quantita_suggerita": 40}])) != initial
    assert policy_snapshot(ao, fixture_comparison(rows=[{**result["rows"][0], "vending_transfer_schedule": [{"data": "2026-11-12", "quantita": 3}]}])) != initial
    changed = fixture_ao(parametri={**ao["parametri"], "AUTO_ORDER_3_1_ENABLED": 0})
    assert policy_snapshot(changed, result) != initial


@pytest.fixture
def isolated_database(monkeypatch):
    database = AsyncMongoMockClient()["auto_order_live_test"]
    monkeypatch.setattr(server, "db", database)
    return database


def test_fabbisogno_preview_is_read_only_and_respects_requested_period(isolated_database):
    db = isolated_database
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def seed():
        await db.prodotti.insert_one({
            "id": "P", "codice": "P", "descrizione": "Prodotto P",
            "categoria": "SIGARETTE", "prezzo": 5, "giacenza_negozio": 10,
        })
        await db.parametri.insert_one({"nome": "GIORNI_COPERTURA_TARGET", "valore": 7})
        await db.vendite.insert_many([
            {"id": f"p-{n}", "codice": "P", "data": (today - timedelta(days=n)).isoformat(),
             "quantita": 1, "canale": "NEGOZIO", "sorgente": "MANUALE"}
            for n in range(1, 61)
        ])

    asyncio.run(seed())
    client = TestClient(server.app)
    response = client.get("/api/auto-order/fabbisogno", params={"giorni": 14})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "SIMULAZIONE_SOLA_LETTURA"
    assert body["giorni"] == 14
    assert body["forecast_start"] == (today + timedelta(days=1)).isoformat()
    assert len(body["rows"][0]["daily"]) == 14
    assert client.get("/api/auto-order/fabbisogno", params={"giorni": 15}).status_code == 422

    async def unchanged():
        assert await db.ordini_fornitore.count_documents({}) == 0
        assert (await db.parametri.find_one({"nome": "GIORNI_COPERTURA_TARGET"}))["valore"] == 7

    asyncio.run(unchanged())


@pytest.mark.parametrize("format", ["pdf", "excel"])
def test_31_draft_export_preserves_selection_without_saving_order(isolated_database, format):
    import openpyxl
    db = isolated_database
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def seed():
        await db.prodotti.insert_many([
            {"id": code, "codice": code, "descrizione": "Prodotto " + code,
             "categoria": "SIGARETTE", "prezzo": 5, "giacenza_negozio": 0}
            for code in ("P", "Q")
        ])
        await db.parametri.insert_many([
            {"nome": "AUTO_ORDER_3_1_ENABLED", "valore": 1},
            {"nome": "AUTO_ORDER_LEAD_TIME_GG", "valore": 2},
            {"nome": "AUTO_ORDER_REVIEW_PERIOD_GG", "valore": 12},
        ])
        await db.vendite.insert_many([
            {"id": f"{code}-{n}", "codice": code,
             "data": (today - timedelta(days=n)).isoformat() + "T12:00:00",
             "quantita": 2, "canale": "NEGOZIO", "sorgente": "MANUALE"}
            for code in ("P", "Q") for n in range(90)
        ])
        ao = await server.auto_order()
        comparison = await server.auto_order_module["build_comparison"](ao)
        assert comparison["operational_ready"]
        return ao, comparison, await db.prodotti.find({}, {"_id": 0}).to_list(None)

    ao, comparison, original_products = asyncio.run(seed())
    maximum = next(r["quantita_suggerita"] for r in comparison["rows"] if r["codice"] == "P")
    assert maximum >= 10
    params = {"policy_version": POLICY_31, "snapshot_key": ao["snapshot_key"],
              "policy_snapshot_key": comparison["policy_snapshot_key"],
              "selezione": json.dumps([{"codice": "P", "quantita": 10}])}
    client = TestClient(server.app)
    url = f"/api/auto-order/{format}"
    exported = client.get(url, params=params)
    assert exported.status_code == 200, exported.text
    if format == "excel":
        book = openpyxl.load_workbook(io.BytesIO(exported.content), data_only=True)
        assert book["Ordine fornitore"]["C5"].value == 10
        assert book["Ordine fornitore"]["A5"].value == "P"
        assert "Q" not in [row[0] for row in book["Ordine fornitore"].values]
        metadata = dict(list(book["Metadati Auto-Order"].values)[1:])
        assert metadata["stato"] == "BOZZA"
        assert metadata["policy_version"] == POLICY_31
        assert not metadata["batch_key"]
    else:
        assert exported.content.startswith(b"%PDF")

    for changed, status in [
        ({"snapshot_key": "stale"}, 409),
        ({"policy_snapshot_key": "stale"}, 409),
        ({"policy_snapshot_key": ""}, 422),
        ({"policy_version": "unknown"}, 422),
        ({"selezione": "[]"}, 422),
        ({"selezione": "invalid"}, 422),
        ({"selezione": json.dumps([{"codice": "P", "quantita": maximum + 10}])}, 422),
        ({"selezione": json.dumps([{"codice": "P", "quantita": 7}])}, 422),
    ]:
        assert client.get(url, params={**params, **changed}).status_code == status

    async def unchanged():
        assert await db.ordini_fornitore.count_documents({}) == 0
        assert await db.ordini_fornitore_righe.count_documents({}) == 0
        assert await db.prodotti.find({}, {"_id": 0}).to_list(None) == original_products
    asyncio.run(unchanged())


def test_31_end_to_end_shadow_to_confirm_replay_and_server_revalidation(isolated_database):
    db = isolated_database
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def exercise():
        await db.ordini_fornitore.create_index("batch_key", unique=True)
        await db.prodotti.insert_one({
            "id": "test-product", "codice": "P", "descrizione": "P",
            "categoria": "SIGARETTE", "prezzo": 5,
            "giacenza_negozio": 0, "scorta_minima_negozio_auto_order": 0,
        })
        await db.parametri.insert_many([
            {"nome": "AUTO_ORDER_3_1_ENABLED", "valore": 1},
            {"nome": "AUTO_ORDER_LEAD_TIME_GG", "valore": 2},
            {"nome": "AUTO_ORDER_REVIEW_PERIOD_GG", "valore": 12},
        ])
        await db.vendite.insert_many([
            {"id": f"native-{n}", "codice": "P",
             "data": (today - timedelta(days=n)).isoformat() + "T12:00:00",
             "quantita": 2, "canale": "NEGOZIO", "sorgente": "MANUALE"}
            for n in range(90)
        ])
        ao = await server.auto_order()
        comp = await server.auto_order_module["build_comparison"](ao)
        assert comp["operational_ready"] is True, comp["operational_blockers"]
        row = next(r for r in comp["rows"] if r["codice"] == "P")
        assert row["quantita_suggerita"] > 0
        amount = int(row["quantita_suggerita"])
        assert amount % 10 == 0

        request = AutoOrderConfermaIn(
            policy_version=POLICY_31,
            snapshot_key=ao["snapshot_key"],
            policy_snapshot_key=comp["policy_snapshot_key"],
            righe=[AutoOrderRigaIn(codice="P", quantita=amount)],
            idempotency_key="operational-31-idempotent",
            data_consegna_prevista=today + timedelta(days=3),
        )
        too_many = request.model_copy(update={"idempotency_key": "too-many",
            "righe": [AutoOrderRigaIn(codice="P", quantita=amount + 10)]})
        with pytest.raises(HTTPException) as excess:
            await server.conferma_auto_order(too_many)
        assert excess.value.status_code == 422

        stale = request.model_copy(update={"idempotency_key": "stale-31",
                                           "policy_snapshot_key": "not-the-forecast"})
        with pytest.raises(HTTPException) as bad_snapshot:
            await server.conferma_auto_order(stale)
        assert bad_snapshot.value.status_code == 409

        result = await server.conferma_auto_order(request)
        repeat = await server.conferma_auto_order(request)
        line = await db.ordini_fornitore_righe.find_one({"batch_key": result["batch_key"]}, {"_id": 0})
        product = await db.prodotti.find_one({"codice": "P"}, {"_id": 0})
        return result, repeat, line, product

    result, repeat, line, product = asyncio.run(exercise())
    assert result["status"] == "COMPLETED" and result["policy_version"] == POLICY_31
    assert repeat["duplicate"] is True
    assert line["policy_version"] == POLICY_31
    assert line["quantita"] == line["quantita_3_1_massima"]
    assert product["giacenza_negozio"] == 0
    assert product["auto_order_version"] == 1



@pytest.mark.parametrize("custom_delivery", [False, True])
def test_friday_calendar_default_or_supplier_override_is_saved(isolated_database, custom_delivery):
    """The ordinary Friday is a default; a supplier's Thursday is accepted."""
    db = isolated_database
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def exercise():
        await db.ordini_fornitore.create_index("batch_key", unique=True)
        await db.prodotti.insert_one({
            "id": "test-product-weekly", "codice": "P", "descrizione": "P",
            "categoria": "SIGARETTE", "prezzo": 5,
            "giacenza_negozio": 0, "scorta_minima_negozio_auto_order": 0,
        })
        await db.parametri.insert_many([
            {"nome": "AUTO_ORDER_WEEKLY_FRIDAY", "valore": 1},
            {"nome": "AUTO_ORDER_3_1_ENABLED", "valore": 1},
            # No fixed lead time or review interval necessary for Friday calendar.
            {"nome": "AUTO_ORDER_LEAD_TIME_GG", "valore": 0},
            {"nome": "AUTO_ORDER_REVIEW_PERIOD_GG", "valore": 0},
        ])
        await db.vendite.insert_many([
            {"id": f"weekly-{n}", "codice": "P",
             "data": (today - timedelta(days=n)).isoformat() + "T12:00:00",
             "quantita": 2, "canale": "NEGOZIO", "sorgente": "MANUALE"}
            for n in range(90)
        ])
        ao = await server.auto_order()
        comparison = await server.auto_order_module["build_comparison"](ao)
        assert comparison["operational_ready"] is True, comparison["operational_blockers"]
        expected = comparison["delivery_schedule"]["delivery_date"]
        row = next(x for x in comparison["rows"] if x["codice"] == "P")
        assert row["quantita_suggerita"] > 0
        body = AutoOrderConfermaIn(
            policy_version=POLICY_31,
            snapshot_key=ao["snapshot_key"],
            policy_snapshot_key=comparison["policy_snapshot_key"],
            righe=[AutoOrderRigaIn(codice="P", quantita=int(row["quantita_suggerita"]))],
            idempotency_key="friday-auto-date",
        )
        selected_date = (date.fromisoformat(expected) - timedelta(days=1)).isoformat() if custom_delivery else expected
        if custom_delivery:
            body = body.model_copy(update={"data_consegna_prevista": date.fromisoformat(selected_date)})
        saved = await server.conferma_auto_order(body)
        assert saved["policy_version"] == POLICY_31
        assert saved["data_consegna_prevista"] == selected_date
        assert saved["calendario_consegne"]["cutoff_local_time"] == "11:00"
        line = await db.ordini_fornitore_righe.find_one({"batch_key": saved["batch_key"]})
        assert line["data_consegna_prevista"] == selected_date
        return saved

    result = asyncio.run(exercise())
    assert result["status"] == "COMPLETED"


def test_fixed_lead_order_records_predicted_delivery_without_client_date(isolated_database):
    db = isolated_database
    today = datetime.now(ZoneInfo("Europe/Rome")).date()

    async def exercise():
        await db.ordini_fornitore.create_index("batch_key", unique=True)
        await db.prodotti.insert_one({
            "id": "fixed-product", "codice": "P", "descrizione": "P",
            "categoria": "SIGARETTE", "prezzo": 5, "giacenza_negozio": 0,
        })
        await db.parametri.insert_many([
            {"nome": "AUTO_ORDER_3_1_ENABLED", "valore": 1},
            {"nome": "AUTO_ORDER_LEAD_TIME_GG", "valore": 3},
            {"nome": "AUTO_ORDER_REVIEW_PERIOD_GG", "valore": 7},
        ])
        await db.vendite.insert_many([
            {"id": f"fixed-{n}", "codice": "P",
             "data": (today - timedelta(days=n)).isoformat() + "T12:00:00",
             "quantita": 2, "canale": "NEGOZIO", "sorgente": "MANUALE"}
            for n in range(90)
        ])
        ao = await server.auto_order()
        comparison = await server.auto_order_module["build_comparison"](ao)
        assert comparison["operational_ready"]
        quantity = comparison["rows"][0]["quantita_suggerita"]
        saved = await server.conferma_auto_order(AutoOrderConfermaIn(
            policy_version=POLICY_31, snapshot_key=ao["snapshot_key"],
            policy_snapshot_key=comparison["policy_snapshot_key"],
            righe=[AutoOrderRigaIn(codice="P", quantita=quantity)],
            idempotency_key="fixed-lead-date", fornitore="Fornitore originale",
        ))
        line = await db.ordini_fornitore_righe.find_one({"batch_key": saved["batch_key"]})
        return saved, line

    saved, line = asyncio.run(exercise())
    expected = (today + timedelta(days=3)).isoformat()
    assert saved["data_consegna_prevista"] == expected
    assert line["data_consegna_prevista"] == expected
