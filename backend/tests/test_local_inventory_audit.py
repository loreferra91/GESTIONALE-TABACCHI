import asyncio

from mongomock_motor import AsyncMongoMockClient

from backend.local_inventory_audit import format_inventory_audit, inventory_audit


def test_empty_local_copy_is_not_reported_as_healthy():
    database = AsyncMongoMockClient()["empty_inventory_audit"]
    report = asyncio.run(inventory_audit(database))
    assert report["complete"] is True
    assert report["issues_total"] == 0
    assert "Importa prima un backup online" in format_inventory_audit(report)


def test_audit_compares_product_summary_with_physical_vending_columns():
    database = AsyncMongoMockClient()["stock_inventory_audit"]

    async def seed():
        await database.prodotti.insert_many([
            {"codice": "A", "descrizione": "Prodotto A", "giacenza_negozio": 5, "giacenza_vending": 4},
            {"codice": "B", "descrizione": "Prodotto B", "giacenza_negozio": -2, "giacenza_vending": 0},
            {"codice": "C", "descrizione": "Prodotto C", "giacenza_negozio": 1, "giacenza_vending": 0},
        ])
        await database.vending.insert_many([
            {"id": "col-a", "colonna": "A1", "codice": "A", "giacenza": 2, "capacita_max": 5},
            {"id": "col-c", "colonna": "C1", "codice": "C", "giacenza": 7, "capacita_max": 5},
            {"id": "col-unknown", "colonna": "X1", "codice": "X", "giacenza": 1, "capacita_max": 5},
        ])

    asyncio.run(seed())
    report = asyncio.run(inventory_audit(database))
    assert report["products_total"] == 3
    assert report["columns_total"] == 3
    assert report["issue_counts"] == {
        "column_over_capacity": 1,
        "column_unknown_product": 1,
        "negative_shop_stock": 1,
        "vending_total_mismatch": 2,
    }
    assert report["issues_total"] == 5
    assert "Riepilogo prodotto diverso dalla somma colonne: 2" in format_inventory_audit(report)
    assert asyncio.run(database.prodotti.count_documents({})) == 3
    assert asyncio.run(database.vending.count_documents({})) == 3


def test_consistent_inventory_has_no_anomalies():
    database = AsyncMongoMockClient()["consistent_inventory_audit"]

    async def seed():
        await database.prodotti.insert_one({"codice": "A", "giacenza_negozio": 4, "giacenza_vending": 2})
        await database.vending.insert_one({"id": "col-a", "colonna": "A1", "codice": "A", "giacenza": 2, "capacita_max": 5})

    asyncio.run(seed())
    report = asyncio.run(inventory_audit(database))
    assert report["issues_total"] == 0
    assert "Non sono emerse incongruenze" in format_inventory_audit(report)
