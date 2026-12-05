"""Deterministic, read-only inventory checks for the offline assistant."""

import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation


MAX_AUDIT_ROWS = 20_000
MAX_ISSUE_DETAILS = 100


def _quantity(value):
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite() or number != number.to_integral_value():
        return None
    return int(number)


async def inventory_audit(database):
    """Check every available row up to a declared scan limit, without writes."""
    products_total, columns_total, products, columns = await asyncio.gather(
        database.prodotti.count_documents({}),
        database.vending.count_documents({}),
        database.prodotti.find(
            {}, {"_id": 0, "codice": 1, "descrizione": 1,
                 "giacenza_negozio": 1, "giacenza_vending": 1},
        ).limit(MAX_AUDIT_ROWS + 1).to_list(MAX_AUDIT_ROWS + 1),
        database.vending.find(
            {}, {"_id": 0, "id": 1, "colonna": 1, "codice": 1,
                 "giacenza": 1, "capacita_max": 1},
        ).limit(MAX_AUDIT_ROWS + 1).to_list(MAX_AUDIT_ROWS + 1),
    )
    complete = products_total <= MAX_AUDIT_ROWS and columns_total <= MAX_AUDIT_ROWS
    products = products[:MAX_AUDIT_ROWS]
    columns = columns[:MAX_AUDIT_ROWS]
    counts = Counter()
    issues = []

    def add(kind, *, code="", column="", description="", detail=""):
        counts[kind] += 1
        if len(issues) < MAX_ISSUE_DETAILS:
            issues.append({
                "type": kind,
                "code": str(code)[:80],
                "column": str(column)[:80],
                "description": str(description)[:100],
                "detail": str(detail)[:180],
            })

    products_by_code = {}
    for product in products:
        code = str(product.get("codice") or "").strip()
        description = str(product.get("descrizione") or "").strip()
        if not code:
            add("product_without_code", description=description, detail="Prodotto senza codice")
        elif code in products_by_code:
            add("duplicate_product_code", code=code, description=description,
                detail="Più prodotti con lo stesso codice")
        else:
            products_by_code[code] = product
        shop = _quantity(product.get("giacenza_negozio"))
        cached_vending = _quantity(product.get("giacenza_vending"))
        if shop is None:
            add("invalid_shop_stock", code=code, description=description,
                detail="Giacenza negozio non intera o non numerica")
        elif shop < 0:
            add("negative_shop_stock", code=code, description=description,
                detail=f"Giacenza negozio: {shop}")
        if cached_vending is None:
            add("invalid_product_vending_stock", code=code, description=description,
                detail="Riepilogo vending del prodotto non intero o non numerico")
        elif cached_vending < 0:
            add("negative_product_vending_stock", code=code, description=description,
                detail=f"Riepilogo vending del prodotto: {cached_vending}")

    vending_by_code = defaultdict(int)
    for row in columns:
        code = str(row.get("codice") or "").strip()
        column = str(row.get("colonna") or row.get("id") or "").strip()
        stock = _quantity(row.get("giacenza"))
        capacity = _quantity(row.get("capacita_max", 5))
        if stock is None:
            add("invalid_column_stock", code=code, column=column,
                detail="Giacenza colonna non intera o non numerica")
        else:
            if stock < 0:
                add("negative_column_stock", code=code, column=column,
                    detail=f"Giacenza colonna: {stock}")
            if code:
                vending_by_code[code] += stock
        if capacity is None or capacity <= 0:
            add("invalid_column_capacity", code=code, column=column,
                detail="Capacità colonna non valida")
        elif stock is not None and stock > capacity:
            add("column_over_capacity", code=code, column=column,
                detail=f"Giacenza {stock}, capacità {capacity}")
        if not code:
            if stock is not None and stock != 0:
                add("occupied_column_without_product", column=column,
                    detail=f"Colonna senza codice prodotto con giacenza {stock}")
        elif complete and code not in products_by_code:
            add("column_unknown_product", code=code, column=column,
                detail="Codice vending assente dal catalogo prodotti")

    if complete:
        for code, product in products_by_code.items():
            cached = _quantity(product.get("giacenza_vending"))
            if cached is not None and cached != vending_by_code.get(code, 0):
                add("vending_total_mismatch", code=code,
                    description=product.get("descrizione") or "",
                    detail=f"Riepilogo prodotto {cached}, somma colonne {vending_by_code.get(code, 0)}")

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "complete": complete,
        "products_total": products_total,
        "columns_total": columns_total,
        "products_checked": len(products),
        "columns_checked": len(columns),
        "issue_counts": dict(sorted(counts.items())),
        "issues_total": sum(counts.values()),
        "issues": issues,
        "issues_omitted": max(0, sum(counts.values()) - len(issues)),
    }


def format_inventory_audit(report):
    if report["products_total"] == 0 and report["columns_total"] == 0:
        return ("La copia locale non contiene prodotti né colonne vending. "
                "Importa prima un backup online per controllare le giacenze.")
    scope = (f"Controllati {report['products_checked']} prodotti e "
             f"{report['columns_checked']} colonne vending.")
    if not report["complete"]:
        scope += " Verifica parziale: il limite di 20.000 righe per collezione è stato raggiunto."
    if not report["issues_total"]:
        return scope + (" Non sono emerse incongruenze nei controlli eseguiti."
                        if report["complete"] else " Nessuna incongruenza nei dati esaminati; il risultato non è esaustivo.")
    lines = [scope, f"Trovate {report['issues_total']} incongruenze nei controlli eseguiti."]
    labels = {
        "negative_shop_stock": "Giacenza negozio negativa",
        "negative_product_vending_stock": "Riepilogo vending prodotto negativo",
        "negative_column_stock": "Giacenza colonna negativa",
        "column_over_capacity": "Colonna oltre capacità",
        "vending_total_mismatch": "Riepilogo prodotto diverso dalla somma colonne",
        "column_unknown_product": "Codice vending senza prodotto",
        "occupied_column_without_product": "Colonna occupata senza codice prodotto",
        "duplicate_product_code": "Codice prodotto duplicato",
        "product_without_code": "Prodotto senza codice",
        "invalid_shop_stock": "Giacenza negozio non valida",
        "invalid_product_vending_stock": "Riepilogo vending prodotto non valido",
        "invalid_column_stock": "Giacenza colonna non valida",
        "invalid_column_capacity": "Capacità colonna non valida",
    }
    for kind, count in report["issue_counts"].items():
        lines.append(f"- {labels.get(kind, kind)}: {count}")
    for issue in report["issues"][:10]:
        reference = issue["column"] or issue["code"] or issue["description"]
        lines.append(f"  {reference}: {issue['detail']}")
    if report["issues_omitted"]:
        lines.append(f"Altri {report['issues_omitted']} dettagli omessi dalla schermata.")
    return "\n".join(lines)
