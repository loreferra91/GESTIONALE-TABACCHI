"""One-time, reviewed actions for the independent offline assistant."""

import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException

try:
    from .auto_order_planning import is_orderable_product
    from .auto_order_router import AutoOrderConfermaIn, AutoOrderRigaIn, ScortaMinimaNegozioIn
    from .real_stock_router import GiacenzaRealeIn, plan_vending_inventory
except ImportError:  # Frozen desktop sidecar.
    from auto_order_planning import is_orderable_product
    from auto_order_router import AutoOrderConfermaIn, AutoOrderRigaIn, ScortaMinimaNegozioIn
    from real_stock_router import GiacenzaRealeIn, plan_vending_inventory


PROPOSAL_TTL_SECONDS = 600
MAX_PENDING_PROPOSALS = 100


def _quantity(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 1_000_000:
        raise ValueError(f"{label}: serve un numero intero da 0 a 1.000.000")
    return value


def _stored_quantity(value, label):
    if isinstance(value, bool):
        raise ValueError(f"{label}: valore locale non valido; controlla i dati prima di procedere")
    try:
        number = Decimal(str(value or 0))
        if not number.is_finite() or number != number.to_integral_value():
            raise InvalidOperation
        quantity = int(number)
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label}: valore locale non valido; controlla i dati prima di procedere") from exc
    if quantity < 0:
        raise ValueError(f"{label}: valore locale negativo; controlla i dati prima di procedere")
    return quantity


def _code(arguments):
    code = arguments.get("codice")
    if not isinstance(code, str) or not 1 <= len(code.strip()) <= 80:
        raise ValueError("Indica il codice esatto di un prodotto")
    return code.strip()


def _reason(arguments):
    reason = arguments.get("motivazione")
    if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 200:
        raise ValueError("Indica una motivazione chiara, da 5 a 200 caratteri")
    return reason.strip()


class LocalActionPlanner:
    def __init__(self, *, get_database, apply_stock, apply_minimum,
                 get_auto_order=None, select_order_rows=None, apply_order=None):
        self.get_database = get_database
        self.apply_stock = apply_stock
        self.apply_minimum = apply_minimum
        self.get_auto_order = get_auto_order
        self.select_order_rows = select_order_rows
        self.apply_order = apply_order
        self._pending = {}
        self._lock = threading.Lock()

    async def propose(self, kind, arguments, operator):
        if not isinstance(arguments, dict):
            raise ValueError("Argomenti della proposta non validi")
        if kind == "order_draft":
            return await self._propose_order(arguments, operator)
        code = _code(arguments)
        product = await self.get_database().prodotti.find_one({"codice": code}, {"_id": 0})
        if not product:
            raise ValueError("Prodotto non trovato: verifica il codice prima di proporre la modifica")
        description = str(product.get("descrizione") or code)[:120]
        if kind == "stock_adjustment":
            reason = _reason(arguments)
            columns = await self.get_database().vending.find(
                {"codice": code}, {"_id": 0}
            ).limit(501).to_list(501)
            if len(columns) > 500:
                raise ValueError("Il prodotto ha troppe colonne vending per un'anteprima completa")
            current_shop = _stored_quantity(product.get("giacenza_negozio"), "Giacenza negozio")
            current_vending = sum(_stored_quantity(row.get("giacenza"), "Giacenza colonna") for row in columns)
            target_shop = _quantity(arguments.get("giacenza_negozio", current_shop), "Giacenza negozio")
            target_vending = _quantity(arguments.get("giacenza_vending", current_vending), "Giacenza vending")
            if target_shop == current_shop and target_vending == current_vending:
                raise ValueError("La proposta non cambia alcuna giacenza")
            try:
                column_plan = plan_vending_inventory(columns, target_vending)
            except HTTPException as exc:
                raise ValueError(str(exc.detail)) from exc
            data = {
                "codice": code,
                "giacenza_negozio": target_shop,
                "giacenza_vending": target_vending,
                "attesa_giacenza_negozio": current_shop,
                "attesa_giacenza_vending": current_vending,
                "motivazione": f"Assistente locale: {reason}",
                "columns_snapshot": sorted(
                    (str(row.get("id")), str(row.get("colonna")),
                     _stored_quantity(row.get("giacenza"), "Giacenza colonna"),
                     _stored_quantity(row.get("capacita_max"), "Capacità colonna"))
                    for row in columns
                ),
            }
            public = {
                "type": kind,
                "title": f"Rettifica giacenze · {description}",
                "description": reason,
                "changes": [
                    {"label": "Negozio", "before": current_shop, "after": target_shop},
                    {"label": "Vending", "before": current_vending, "after": target_vending},
                ],
                "columns": [
                    {"column": str(row.get("colonna") or row.get("id") or "")[:80],
                     "before": row["giacenza_precedente"], "after": row["giacenza_nuova"]}
                    for row in column_plan
                ],
            }
        elif kind == "minimum_stock":
            if not is_orderable_product(product):
                raise ValueError("Il prodotto non è merce ordinabile")
            target = _quantity(arguments.get("minimo"), "Scorta minima")
            if target > 100_000:
                raise ValueError("La scorta minima non può superare 100.000")
            current = _stored_quantity(product.get("scorta_minima_negozio_auto_order"), "Scorta minima attuale")
            if target == current:
                raise ValueError("La proposta non cambia la scorta minima")
            data = {"codice": code, "minimo": target, "version": _stored_quantity(product.get("auto_order_version"), "Versione Auto-Order")}
            public = {
                "type": kind,
                "title": f"Scorta minima Auto-Order · {description}",
                "description": "Modifica la soglia del negozio usata da Auto-Order.",
                "changes": [{"label": "Scorta minima", "before": current, "after": target}],
                "columns": [],
            }
        else:
            raise ValueError("Tipo di proposta non consentito")

        return self._store(kind, data, operator, public, code)

    async def _propose_order(self, arguments, operator):
        if not self.get_auto_order or not self.select_order_rows or not self.apply_order:
            raise ValueError("Preparazione ordini non disponibile")
        code = arguments.get("codice")
        quantity = arguments.get("quantita")
        if code is not None:
            code = _code(arguments)
            quantity = _quantity(quantity, "Quantità da ordinare")
            if quantity < 1 or quantity > 100_000:
                raise ValueError("La quantità da ordinare deve essere fra 1 e 100.000")
            requested = [AutoOrderRigaIn(codice=code, quantita=quantity)]
        elif quantity is not None:
            raise ValueError("Indica il codice esatto per una quantità specifica")
        else:
            requested = None
        ao = await self.get_auto_order()
        if ao.get("data_quality") != "DATI_AFFIDABILI":
            raise ValueError("Auto-Order richiede verifica dei dati: apri la sezione Ordini e controllo")
        if not ao.get("snapshot_key"):
            raise ValueError("Snapshot Auto-Order non disponibile")
        try:
            rows = self.select_order_rows(ao, requested)
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from exc
        if not rows:
            raise ValueError("Auto-Order non propone articoli ordinabili")
        if len(rows) > 30:
            raise ValueError("L'ordine ha più di 30 righe: esaminalo nella sezione Auto-Order")
        items = [
            {"codice": str(row["codice"]), "quantita": int(row["qta_da_ordinare"]),
             "descrizione": str(row.get("descrizione") or row["codice"])[:100]}
            for row in rows
        ]
        data = {"codice": code or "AUTO-ORDER", "snapshot_key": ao["snapshot_key"], "righe": [
            {"codice": item["codice"], "quantita": item["quantita"]} for item in items
        ]}
        public = {
            "type": "order_draft", "title": f"Ordine Auto-Order · {len(items)} articoli",
            "description": "Crea un ordine solo nella copia locale. Non lo invia al fornitore.",
            "changes": [
                {"label": f"{item['codice']} · {item['descrizione']}", "before": "—", "after": item["quantita"]}
                for item in items
            ],
            "columns": [], "confirm_label": "Conferma e crea ordine locale",
        }
        return self._store("order_draft", data, operator, public, code or "AUTO-ORDER")

    def _store(self, kind, data, operator, public, code):
        now = datetime.now(timezone.utc)
        proposal_id = str(uuid.uuid4())
        public.update({
            "id": proposal_id,
            "codice": code,
            "expires_at": (now + timedelta(seconds=PROPOSAL_TTL_SECONDS)).isoformat(),
            "requires_confirmation": True,
        })
        with self._lock:
            current_time = time.monotonic()
            self._pending = {
                key: value for key, value in self._pending.items()
                if value["deadline"] > current_time
            }
            if len(self._pending) >= MAX_PENDING_PROPOSALS:
                raise ValueError("Troppe proposte in attesa: riprova fra poco")
            self._pending[proposal_id] = {
                "kind": kind, "data": data, "operator": operator,
                "deadline": current_time + PROPOSAL_TTL_SECONDS,
            }
        return public

    async def confirm(self, proposal_id, operator, request):
        with self._lock:
            item = self._pending.get(proposal_id)
            if not item or item["deadline"] <= time.monotonic():
                self._pending.pop(proposal_id, None)
                raise HTTPException(404, "Proposta scaduta: chiedi una nuova anteprima")
            if item["operator"] != operator:
                raise HTTPException(403, "La proposta appartiene a un altro accesso locale")
            self._pending.pop(proposal_id)
        data = item["data"]
        if item["kind"] == "stock_adjustment":
            columns = await self.get_database().vending.find(
                {"codice": data["codice"]}, {"_id": 0}
            ).limit(501).to_list(501)
            current = sorted(
                (str(row.get("id")), str(row.get("colonna")),
                 _stored_quantity(row.get("giacenza"), "Giacenza colonna"),
                 _stored_quantity(row.get("capacita_max"), "Capacità colonna"))
                for row in columns
            )
            if current != data["columns_snapshot"]:
                raise HTTPException(409, "Le colonne vending sono cambiate: chiedi una nuova anteprima")
            body_data = {key: value for key, value in data.items() if key != "columns_snapshot"}
            result = await self.apply_stock(data["codice"], GiacenzaRealeIn(**body_data), request)
        elif item["kind"] == "minimum_stock":
            result = await self.apply_minimum(
                data["codice"], ScortaMinimaNegozioIn(minimo=data["minimo"], version=data["version"])
            )
        elif item["kind"] == "order_draft":
            result = await self.apply_order(AutoOrderConfermaIn(
                snapshot_key=data["snapshot_key"],
                idempotency_key=f"ai-local:{proposal_id}",
                righe=[AutoOrderRigaIn(**row) for row in data["righe"]],
            ))
        else:
            raise HTTPException(422, "Tipo di proposta non valido")
        return {"applied": True, "type": item["kind"], "codice": data["codice"], "result": result}
