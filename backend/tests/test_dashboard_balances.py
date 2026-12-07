import asyncio
import os
from types import SimpleNamespace

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

import backend.server as server
from mongomock_motor import AsyncMongoMockClient


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    def __aiter__(self):
        async def rows():
            for row in self.documents:
                yield row
        return rows()

    async def to_list(self, _length):
        return self.documents

    async def __aiter__(self):
        for document in self.documents:
            yield document


class FakeCollection:
    def __init__(self, documents):
        self.documents = documents
        self.queries = []

    def find(self, *args):
        self.queries.append(args)
        return FakeCursor(self.documents)


class SalesCollection:
    def __init__(self, documents):
        self.documents = documents

    def find(self, *_args):
        return FakeCursor(self.documents)


class SnapshotCollection:
    def __init__(self, document):
        self.document = document

    async def find_one(self, *_args, **_kwargs):
        return self.document


def historical_row(amount, payment, accounted="SI", outcome="OK", day="2026-08-31"):
    raw = [""] * 18
    raw[2] = day
    raw[7] = str(amount)
    raw[11] = payment
    raw[15] = accounted
    raw[16] = outcome
    return {"raw": raw}


def test_calculates_all_dashboard_balances_from_historical_vending(monkeypatch):
    historical = FakeCollection([
        historical_row("1200,00", "Contanti"),
        historical_row("250.50", "Carte"),
        historical_row("49.50", "PagoBancomat"),
        historical_row("999", "Contanti", accounted="NO"),
        historical_row("999", "Contanti", outcome="ANNULLATA"),
    ])
    app_sales = FakeCollection([
        {"data": "2026-08-31", "importo": 777, "pagamento": "CONTANTI"},
        {"data": "2026-09-01", "importo": 25, "pagamento": "CONTANTI"},
        {"data": "02/09/2026", "importo": 10, "pagamento": "POS"},
    ])
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(db_storico_vending_ext=historical, vendite=app_sales),
    )

    result = asyncio.run(server._dashboard_balances(1500, 0))

    assert result == {
        "saldoVendingTotale": 1535.0,
        "venditeVendingContanti": 1225.0,
        "giacenzaInizialeVendingContanti": 0.0,
        "giacenzaVendingContanti": 1225.0,
        "prelievoVendingLordo": 0.0,
        "prelievoVendingNetto": 0.0,
        "prelievoVending": 0.0,
        "scontriniVending": 0.0,
        "prelievoDaVending": 0.0,
        "prelieviContantiDaVending": 0.0,
        "prelieviContantiCassaVending": 0.0,
        "cassaVending": 1225.0,
        "giacenzaAttualeCassaVending": 1225.0,
        "prelieviVending": 0.0,
        "saldoCassaNegozioEVending": 1500.0,
        "saldoVendingContanti": 1225.0,
        "saldoVendingElettronico": 310.0,
        "venditeVendingCarte": 250.5,
        "venditeVendingPagoBancomat": 49.5,
        "venditeVendingAltroElettronico": 10.0,
        "saldoCassa": 1500.0,
        "totalePrelievi": 0.0,
        "differenzaCassaVendingContanti": 1500.0,
    }
    assert len(app_sales.queries) == 1


def test_uses_app_vending_sales_as_backward_compatible_fallback(monkeypatch):
    historical = FakeCollection([])
    app_sales = FakeCollection([
        {"data": "2026-09-01", "importo": 1200, "pagamento": "CONTANTI"},
        {"data": "2026-09-01", "importo": 200, "pagamento": "POS"},
    ])
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(db_storico_vending_ext=historical, vendite=app_sales),
    )

    result = asyncio.run(server._dashboard_balances(1000, 0))

    assert result["saldoVendingTotale"] == 1400.0
    assert result["saldoVendingContanti"] == 1200.0
    assert result["saldoVendingElettronico"] == 200.0
    assert result["differenzaCassaVendingContanti"] == 1000.0
    query = app_sales.queries[0][0]
    assert query["canale"]["$regex"] == "^VENDING$"


def test_validated_mongo_baseline_is_independent_of_later_excel_history(monkeypatch):
    db = AsyncMongoMockClient()["accounting_baseline_test"]
    monkeypatch.setattr(server, "db", db)

    async def no_ledger():
        return None

    monkeypatch.setattr(server, "_vending_accounting_ledger_summary", no_ledger)
    monkeypatch.setattr(server, "_latest_vending_accounting_snapshot", no_ledger)

    async def scenario():
        baseline = {
            "id": "webapp-opening", "validated_at": "2026-10-01T12:00:00Z",
            "effective_at": "2026-10-01T00:00:00Z", "shop_cash_sales_opening": 500,
            "vending_payments_opening": {"CONTANTI": 100, "CARTE": 20},
            "source_reference": "riconciliazione firmata", "note": "saldo verificato",
        }
        await db.accounting_baselines.insert_one(baseline)
        await db.vendite.insert_many([
            {"id": "old", "codice": "P", "data": "2026-09-30", "created_at": "2026-09-30T12:00:00Z",
             "canale": "VENDING", "importo": 999, "pagamento": "CONTANTI"},
            {"id": "new", "codice": "P", "data": "2026-10-02", "created_at": "2026-10-02T12:00:00Z",
             "canale": "VENDING", "importo": 15, "pagamento": "CONTANTI"},
            {"id": "shop", "codice": "P", "data": "2026-10-02", "created_at": "2026-10-02T12:00:00Z",
             "canale": "NEGOZIO", "importo": 10, "pagamento": "CONTANTI"},
        ])
        before = await server._dashboard_balances(0)
        shop_before = await server._supplemental_store_cash_sales(None, None, baseline)
        await db.db_storico_vending_ext.insert_one(historical_row(5000, "Contanti"))
        await db.db_storico_vend.insert_one({"codice": "P", "data": "2026-10-03", "quantita": 999})
        after = await server._dashboard_balances(0)
        shop_after = await server._supplemental_store_cash_sales(None, None, baseline)
        return before, after, shop_before, shop_after

    before, after, shop_before, shop_after = asyncio.run(scenario())
    assert before == after
    assert before["fonteVendingContabile"] == "BASELINE_MONGO"
    assert before["venditeVendingContanti"] == 115
    assert before["saldoVendingElettronico"] == 20
    assert shop_before == shop_after == 10


def test_latest_historical_vending_date_uses_date_then_datetime_fallback():
    row_with_date = historical_row(10, "Contanti", day="02/10/2026")
    row_with_datetime = historical_row(10, "Contanti", day="")
    row_with_datetime["raw"][1] = "2026-10-03 08:30:00"

    result = server._latest_historical_vending_date([row_with_date, row_with_datetime])

    assert result.isoformat() == "2026-10-03"


def test_legacy_vending_history_without_dates_does_not_double_count_app_sales(monkeypatch):
    historical = FakeCollection([historical_row(100, "Contanti", day="")])
    app_sales = FakeCollection([
        {"data": "2026-10-03", "importo": 100, "pagamento": "CONTANTI"},
    ])
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(db_storico_vending_ext=historical, vendite=app_sales),
    )

    result = asyncio.run(server._dashboard_balances(0))

    assert result["saldoVendingTotale"] == 100


def test_same_day_csv_cash_created_after_excel_import_is_counted(monkeypatch):
    historical = FakeCollection([historical_row(100, "Contanti", day="2026-10-03")])
    app_sales = FakeCollection([
        {
            "data": "2026-10-03T12:00:00",
            "created_at": "2026-10-03T10:05:00+00:00",
            "importo": 25,
            "pagamento": "CONTANTI",
        },
        {
            "data": "2026-10-03T11:00:00",
            "created_at": "2026-10-03T09:55:00+00:00",
            "importo": 999,
            "pagamento": "CONTANTI",
        },
    ])
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(db_storico_vending_ext=historical, vendite=app_sales),
    )

    result = asyncio.run(server._dashboard_balances(
        0,
        latest_import_created_at="2026-10-03T10:00:00+00:00",
    ))

    assert result["saldoVendingContanti"] == 125


def test_accounting_csv_snapshot_replaces_excel_totals_and_adds_only_later_sales(monkeypatch):
    historical = FakeCollection([historical_row(9999, "Contanti")])
    app_sales = FakeCollection([
        {
            "created_at": "2026-10-07T09:59:00+00:00",
            "importo": 100,
            "pagamento": "CONTANTI",
        },
        {
            "created_at": "2026-10-07T10:01:00+00:00",
            "importo": 5.5,
            "pagamento": "CARTE",
        },
    ])
    snapshot = SnapshotCollection({
        "status": "active",
        "created_at": "2026-10-07T10:00:00+00:00",
        "file_name": "prodotti-venduti.csv",
        "righe": 1000,
        "data_da": "2026-08-02T05:34:00",
        "data_a": "2026-10-07T06:57:00",
        "importi_pagamenti": {
            "CONTANTI": 2984.0,
            "CARTE": 2215.7,
            "PAGOBANCOMAT": 591.0,
        },
    })
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            db_storico_vending_ext=historical,
            vendite=app_sales,
            vending_accounting_snapshots=snapshot,
        ),
    )

    result = asyncio.run(server._dashboard_balances(0))

    assert result["venditeVendingContanti"] == 2984.0
    assert result["venditeVendingCarte"] == 2221.2
    assert result["venditeVendingPagoBancomat"] == 591.0
    assert result["saldoVendingTotale"] == 5796.2
    assert result["fonteVendingContabile"] == "CSV_VENDING"
    assert result["fonteVendingRighe"] == 1000


def test_accounting_snapshot_does_not_duplicate_csv_sales_imported_after_alignment(monkeypatch):
    historical = FakeCollection([])
    app_sales = FakeCollection([
        {
            "created_at": "2026-10-07T10:01:00+00:00",
            "importo": 10,
            "pagamento": "CONTANTI",
            "csv_event_key": "cash-event:1",
            "csv_file_sha256": "same-file",
        },
        {
            "created_at": "2026-10-07T10:02:00+00:00",
            "importo": 20,
            "pagamento": "CARTE",
            "csv_event_key": "card-event:1",
            "csv_file_sha256": "same-file",
        },
        {
            "created_at": "2026-10-07T10:03:00+00:00",
            "importo": 5,
            "pagamento": "PAGOBANCOMAT",
            "csv_event_key": "later-event:1",
            "csv_file_sha256": "later-file",
        },
    ])
    snapshot = SnapshotCollection({
        "status": "active",
        "created_at": "2026-10-07T10:00:00+00:00",
        "sha256": "same-file",
        "csv_event_keys": ["cash-event:1", "card-event:1"],
        "importi_pagamenti": {"CONTANTI": 100, "CARTE": 200},
    })
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            db_storico_vending_ext=historical,
            vendite=app_sales,
            vending_accounting_snapshots=snapshot,
        ),
    )

    result = asyncio.run(server._dashboard_balances(0))

    assert result["venditeVendingContanti"] == 100
    assert result["venditeVendingCarte"] == 200
    assert result["venditeVendingPagoBancomat"] == 5
    assert result["saldoVendingTotale"] == 305


def test_incremental_ledger_skips_csv_app_rows_but_adds_later_manual_sales(monkeypatch):
    historical = FakeCollection([])
    app_sales = FakeCollection([
        {
            "created_at": "2026-10-07T10:01:00+00:00",
            "importo": 10,
            "pagamento": "CONTANTI",
            "sorgente": "CSV_VENDING",
            "csv_event_key": "already-in-ledger:1",
        },
        {
            "created_at": "2026-10-07T10:02:00+00:00",
            "importo": 5,
            "pagamento": "CARTE",
            "sorgente": "MANUALE",
        },
    ])

    async def ledger_summary():
        return {
            "created_at": "2026-10-07T10:03:00+00:00",
            "ledger_started_at": "2026-10-07T10:00:00+00:00",
            "file_name": "latest.csv",
            "righe": 1001,
            "data_da": "2026-08-01T00:00:00",
            "data_a": "2026-10-07T10:01:00",
            "importi_pagamenti": {"CONTANTI": 100},
        }

    monkeypatch.setattr(server, "_vending_accounting_ledger_summary", ledger_summary)
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            db_storico_vending_ext=historical,
            vendite=app_sales,
            vending_accounting_snapshots=SnapshotCollection(None),
        ),
    )

    result = asyncio.run(server._dashboard_balances(0))

    assert result["venditeVendingContanti"] == 100
    assert result["venditeVendingCarte"] == 5
    assert result["saldoVendingTotale"] == 105


def test_legacy_accounting_snapshot_uses_file_hash_to_avoid_duplicate_payments(monkeypatch):
    historical = FakeCollection([])
    app_sales = FakeCollection([{
        "created_at": "2026-10-07T10:01:00+00:00",
        "importo": 25,
        "pagamento": "CONTANTI",
        "csv_file_sha256": "legacy-same-file",
    }])
    snapshot = SnapshotCollection({
        "status": "active",
        "created_at": "2026-10-07T10:00:00+00:00",
        "sha256": "legacy-same-file",
        "importi_pagamenti": {"CONTANTI": 100},
    })
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            db_storico_vending_ext=historical,
            vendite=app_sales,
            vending_accounting_snapshots=snapshot,
        ),
    )

    result = asyncio.run(server._dashboard_balances(0))

    assert result["venditeVendingContanti"] == 100
    assert result["saldoVendingTotale"] == 100


def test_empty_legacy_payment_uses_cash_default_without_losing_unknown_methods():
    result = server._calculate_dashboard_balances(
        [(10, "Contanti"), (5, ""), (3, "Voucher elettronico")], 10
    )

    assert result["saldoVendingTotale"] == 18.0
    assert result["saldoVendingContanti"] == 15.0
    assert result["saldoVendingElettronico"] == 3.0
    assert result["venditeVendingCarte"] == 0
    assert result["venditeVendingPagoBancomat"] == 0
    assert result["venditeVendingAltroElettronico"] == 3.0
    assert result["saldoVendingTotale"] == (
        result["saldoVendingContanti"] + result["saldoVendingElettronico"]
    )


def test_separates_cards_and_pagobancomat_while_preserving_electronic_total():
    result = server._calculate_dashboard_balances(
        [(10, "Carte"), (20, "PagoBancomat"), (3, "POS"), (5, "Contanti")], 0
    )

    assert result["venditeVendingCarte"] == 10
    assert result["venditeVendingPagoBancomat"] == 20
    assert result["venditeVendingAltroElettronico"] == 3
    assert result["saldoVendingElettronico"] == 33


def test_zero_registered_withdrawals_leave_all_cash_sales_in_vending():
    result = server._calculate_dashboard_balances(
        [(2984.00, "Contanti")], -1610.62, 0
    )

    assert result["venditeVendingContanti"] == 2984.00
    assert result["prelievoVending"] == 0
    assert result["giacenzaVendingContanti"] == 2984.00
    assert result["differenzaCassaVendingContanti"] == -1610.62


def test_cash_difference_adds_vending_withdrawals_to_signed_store_balance():
    result = server._calculate_dashboard_balances(
        [(3445.30, "Contanti")], -1610.62, 500
    )

    assert result["totalePrelievi"] == 500.0
    assert result["giacenzaVendingContanti"] == 2945.30
    assert result["differenzaCassaVendingContanti"] == -1110.62


def test_opening_vending_cash_is_included_in_reconciliation():
    result = server._calculate_dashboard_balances(
        [(1000, "Contanti")],
        saldo_cassa=300,
        totale_prelievi_vending=400,
        giacenza_iniziale_vending=150,
    )

    assert result["giacenzaInizialeVendingContanti"] == 150.0
    assert result["prelievoVending"] == 400.0
    assert result["giacenzaVendingContanti"] == 750.0
    assert result["saldoCassaNegozioEVending"] == 700.0


def test_vending_receipts_reduce_net_withdrawal_and_combined_balance():
    result = server._calculate_dashboard_balances(
        [(1000, "Contanti"), (250, "POS")], 300, 400, 50
    )

    assert result["venditeVendingContanti"] == 1000.0
    assert result["giacenzaVendingContanti"] == 600.0
    assert result["scontriniVending"] == 50.0
    assert result["prelievoVendingLordo"] == 400.0
    assert result["prelievoVendingNetto"] == 350.0
    assert result["prelievoVending"] == 350.0
    assert result["prelievoDaVending"] == 350.0
    assert result["prelieviContantiDaVending"] == 350.0
    assert result["prelieviContantiCassaVending"] == 350.0
    assert result["giacenzaAttualeCassaVending"] == 600.0
    assert result["cassaVending"] == 600.0
    assert result["saldoCassaNegozioEVending"] == 650.0


def test_vending_net_withdrawal_matches_accounting_example():
    result = server._calculate_dashboard_balances(
        [], 0, totale_prelievi_vending=3527.05, totale_scontrini=327.90
    )

    assert result["prelievoVendingLordo"] == 3527.05
    assert result["scontriniVending"] == 327.90
    assert result["prelievoVendingNetto"] == 3199.15
    assert result["prelievoVending"] == 3199.15


def test_supplemental_store_cash_sales_only_counts_new_unimported_cash(monkeypatch):
    sales = FakeCollection([
        {"data": "31/08/2026", "canale": "NEGOZIO", "pagamento": "CONTANTI", "importo": 50},
        {"data": "2026-09-01", "canale": "NEGOZIO", "pagamento": "CONTANTI", "importo": 100},
        {"data": "2026-09-02", "canale": "NEGOZIO", "pagamento": "POS", "importo": 20},
        {"data": "03/09/2026", "canale": "VENDING", "pagamento": "CONTANTI", "importo": 30},
        {"data": "03/10/2026", "canale": "NEGOZIO", "pagamento": "CONTANTI", "importo": 329.60},
    ])
    monkeypatch.setattr(server, "db", SimpleNamespace(vendite=sales))

    result = asyncio.run(server._supplemental_store_cash_sales("2026-08-31T00:00:00"))

    assert result == 429.60


def test_supplemental_store_cash_sales_counts_all_when_no_import_exists(monkeypatch):
    sales = FakeCollection([
        {"data": "2026-10-03", "canale": "NEGOZIO", "pagamento": "", "importo": 10},
        {"data": "2026-10-03", "canale": "VENDING", "pagamento": "CONTANTI", "importo": 5},
    ])
    monkeypatch.setattr(server, "db", SimpleNamespace(vendite=sales))

    assert asyncio.run(server._supplemental_store_cash_sales(None)) == 10


def test_shop_sold_accounting_corrections_only_count_after_latest_import(monkeypatch):
    corrections = FakeCollection([
        {"campo": "venduti_negozio", "created_at": "2026-10-15T09:00:00+00:00", "importo_contabile": 20},
        {"campo": "venduti_negozio", "created_at": "2026-10-16T09:00:00+00:00", "importo_contabile": 13.6},
        {"campo": "venduti_negozio", "created_at": "2026-10-16T10:00:00+00:00", "importo_contabile": -6.8},
        {"campo": "venduti_negozio", "created_at": "2026-10-16T11:00:00+00:00"},
    ])
    monkeypatch.setattr(server, "db", SimpleNamespace(rettifiche_venduti=corrections))

    result = asyncio.run(
        server._shop_sold_accounting_corrections("2026-10-16T08:00:00+00:00")
    )

    assert result == 6.8


def test_parse_sale_date_normalizes_italian_and_iso_dates():
    assert server._parse_sale_date("03/10/2026").isoformat() == "2026-10-03"
    assert server._parse_sale_date("2026-10-03T08:30:00").isoformat() == "2026-10-03"


def test_latest_sale_date_compares_mixed_formats_chronologically():
    result = server._latest_sale_date([
        {"data": "31/08/2026"},
        {"data": "2026-10-02"},
        {"data": "03/10/2026"},
    ])

    assert result.isoformat() == "2026-10-03"


def test_dashboard_sales_trend_uses_only_native_sales(monkeypatch):
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            vendite=SalesCollection([
                {"data": "2026-09-30T10:00:00", "importo": 5},
            ]),
            db_storico_vend=SalesCollection([
                {"data": "2026-09-30T00:00:00", "importo": 10},
                {"data": "01/10/2026", "importo": 20},
            ]),
        ),
    )

    result = asyncio.run(server._dashboard_sales_trend())

    assert result["ultimo_giorno"] == "2026-09-30"
    assert result["totale_ultimo_giorno"] == 5
    assert result["totale_periodo"] == 5
    assert len(result["serie"]) == 30
    assert result["serie"][-1] == {"data": "2026-09-30", "importo": 5.0}


def test_dashboard_sales_trend_handles_empty_sources(monkeypatch):
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(vendite=SalesCollection([]), db_storico_vend=SalesCollection([])),
    )

    result = asyncio.run(server._dashboard_sales_trend())

    assert result == {
        "ultimo_giorno": None,
        "totale_ultimo_giorno": 0,
        "variazione_pct": None,
        "totale_periodo": 0,
        "serie": [],
    }


def test_sales_period_report_splits_channels_payments_and_compares_periods(monkeypatch):
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            vendite=SalesCollection([
                {
                    "data": "2026-10-19T10:00:00",
                    "codice": "A1",
                    "descrizione": "Prodotto A",
                    "quantita": 2,
                    "importo": 12.5,
                    "canale": "NEGOZIO",
                    "pagamento": "POS",
                },
                {
                    "data": "2026-10-18",
                    "codice": "B2",
                    "descrizione": "Prodotto B",
                    "quantita": 1,
                    "importo": 5,
                    "canale": "VENDING",
                    "pagamento": "CONTANTI",
                },
            ]),
            db_storico_vend=SalesCollection([
                {
                    "data": "2026-10-17",
                    "codice": "A1",
                    "descrizione": "Prodotto A",
                    "quantita": 1,
                    "importo": 6.25,
                },
                {
                    "data": "2026-10-12",
                    "codice": "C3",
                    "descrizione": "Periodo precedente",
                    "quantita": 2,
                    "importo": 10,
                },
            ]),
            import_history=SnapshotCollection(None),
        ),
    )

    result = asyncio.run(server._sales_period_report(7))

    assert result["data_da"] == "2026-10-13"
    assert result["data_a"] == "2026-10-19"
    assert result["totale"] == 17.5
    assert result["totale_precedente"] == 0
    assert result["variazione_pct"] is None
    assert result["pezzi"] == 3
    assert result["giorni_con_vendite"] == 2
    assert len(result["serie"]) == 7
    assert result["serie"][-1] == {
        "data": "2026-10-19",
        "totale": 12.5,
        "negozio": 12.5,
        "vending": 0.0,
    }
    assert result["canali"] == [
        {"nome": "NEGOZIO", "importo": 12.5, "pezzi": 2},
        {"nome": "VENDING", "importo": 5.0, "pezzi": 1},
    ]
    assert result["pagamenti"][0]["nome"] == "POS"
    assert result["prodotti"][0] == {
        "codice": "A1",
        "descrizione": "Prodotto A",
        "importo": 12.5,
        "pezzi": 2,
    }


def test_sales_period_report_empty_sources(monkeypatch):
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            vendite=SalesCollection([]),
            db_storico_vend=SalesCollection([]),
            import_history=SnapshotCollection(None),
        ),
    )

    result = asyncio.run(server._sales_period_report(30))

    assert result["giorni"] == 30
    assert result["totale"] == 0
    assert result["serie"] == []
    assert result["prodotti"] == []


def test_sales_period_report_ignores_legacy_history_and_import_cutoff(monkeypatch):
    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(
            vendite=SalesCollection([
                {
                    "data": "2026-10-19T09:00:00",
                    "created_at": "2026-10-19T09:00:00+00:00",
                    "codice": "A1",
                    "quantita": 1,
                    "importo": 99,
                },
                {
                    "data": "2026-10-19T11:00:00",
                    "created_at": "2026-10-19T11:00:00+00:00",
                    "codice": "B2",
                    "quantita": 1,
                    "importo": 5,
                },
            ]),
            db_storico_vend=SalesCollection([
                {
                    "data": "2026-10-19T00:00:00",
                    "codice": "A1",
                    "quantita": 1,
                    "importo": 10,
                },
            ]),
            import_history=SnapshotCollection({
                "created_at": "2026-10-19T10:00:00+00:00",
            }),
        ),
    )

    result = asyncio.run(server._sales_period_report(7))

    assert result["totale"] == 104
    assert [product["codice"] for product in result["prodotti"]] == ["A1", "B2"]


def test_report_streaming_ignores_invalid_future_amount_and_legacy_date(monkeypatch):
    class StreamingCursor(FakeCursor):
        async def to_list(self, _length):
            raise AssertionError("Unbounded to_list must not be used")

    class StreamingCollection:
        def __init__(self, documents):
            self.documents = documents

        def find(self, *_args):
            return StreamingCursor(self.documents)

    monkeypatch.setattr(
        server,
        "db",
        SimpleNamespace(vendite=StreamingCollection([
            {"data": "2026-11-19", "codice": "P", "quantita": 2, "importo": 10},
            {"data": "18/11/2026", "codice": "Q", "quantita": 1, "importo": 5},
            {"data": "2099-01-01", "codice": "P", "quantita": 1, "importo": "invalid"},
            {"data": "2025-01-01", "codice": "OLD", "quantita": 999, "importo": 999},
        ])),
    )
    result = asyncio.run(server._sales_period_report(7))
    assert result["data_a"] == "2026-11-19"
    assert result["totale"] == 15
    assert result["pezzi"] == 3
    assert result["totale_precedente"] == 0
    assert result["giorni_con_vendite"] == 2


def test_rome_business_day_handles_midnight_and_dst_boundaries():
    from datetime import datetime, timezone
    from backend.dashboard_router import rome_business_day

    assert rome_business_day(datetime(2026, 11, 19, 23, 30, tzinfo=timezone.utc)) == "2026-11-20"
    assert rome_business_day(datetime(2026, 3, 28, 23, 30, tzinfo=timezone.utc)) == "2026-03-29"
    assert rome_business_day(datetime(2026, 10, 24, 22, 30, tzinfo=timezone.utc)) == "2026-10-25"


def test_report_invalid_future_amount_does_not_hide_valid_window(monkeypatch):
    db = AsyncMongoMockClient()['report_window_test']
    monkeypatch.setattr(server, 'db', db)
    async def scenario():
        await db.vendite.insert_many([
            {'data': '2026-11-19', 'codice': 'P', 'quantita': 2, 'importo': 10},
            {'data': '2099-01-01', 'codice': 'P', 'quantita': 1, 'importo': 'invalid'},
        ])
        result = await server._sales_period_report(7)
        assert result['totale'] == 10
        assert result['data_a'] == '2026-11-19'
    asyncio.run(scenario())
