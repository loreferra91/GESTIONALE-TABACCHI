"""Backup snapshots, retention, export validation, and restore routes."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
import asyncio
import hashlib
import json
import logging
import os
import secrets
import tempfile
import uuid
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pymongo.errors import DuplicateKeyError

try:
    from .daily_inventory_snapshots import capture_daily_inventory
except ImportError:  # direct ASGI import from backend/
    from daily_inventory_snapshots import capture_daily_inventory


BACKUP_COLLECTIONS = [
    "prodotti", "listino_adm", "vending", "vending_images", "storico_ordini", "parametri",
    "db_storico_vend", "db_storico_vending_ext", "vendite",
    "vendite_storni", "vendite_bulk_imports", "cassa_rapida_batches", "versamenti", "prelievi_vending",
    "scontrini_vending", "cassa_vending_stato", "vending_accounting_snapshots",
    "vending_accounting_state", "vending_accounting_events", "vending_operations", "accounting_baselines", "cassa",
    "ordini_fornitore", "ordini_fornitore_righe", "auto_order_import_state", "import_history", "adm_sync",
    "anomalie_ignorate", "smart_venue", "smart_venue_hidden",
    "smart_venue_values", "smart_venue_movimenti", "ricezioni_merce", "rettifiche_inventario",
    "rettifiche_venduti", "reconciliation_cases", "audit_events", "inventory_movements",
    "daily_inventory_snapshots",
]
BACKUP_FILE_FORMAT = "gestionale-tabacchi-backup"
BACKUP_FILE_VERSION = 1
MAX_BACKUP_FILE_BYTES = 100 * 1024 * 1024
BACKUP_WRITE_GATE_ID = "backup-write-gate"
BACKUP_GATE_LEASE = timedelta(hours=6)
OPTIONAL_BACKUP_COLLECTIONS = {
    "vendite_storni", "vendite_bulk_imports", "cassa_rapida_batches", "vending_operations", "vending_images",
    "scontrini_vending", "cassa_vending_stato",
    "vending_accounting_snapshots", "vending_accounting_state",
    "vending_accounting_events", "accounting_baselines", "anomalie_ignorate", "smart_venue",
    "smart_venue_hidden", "smart_venue_values", "smart_venue_movimenti", "ricezioni_merce",
    "rettifiche_inventario", "rettifiche_venduti", "reconciliation_cases",
    "audit_events", "auto_order_import_state", "inventory_movements", "daily_inventory_snapshots",
}
BACKUP_RETENTION_LIMIT = 3
BACKUP_PARTIAL_RETENTION_LIMIT = 6
BACKUP_RETENTION_POLICY_ID = "backup-retention-v1"
DAILY_BACKUP_REASON = "automatico-giornaliero"
BUSINESS_TIMEZONE = ZoneInfo("Europe/Rome")
EXCEL_IMPORT_BACKUP_COLLECTIONS = [
    "prodotti", "listino_adm", "vending", "storico_ordini", "parametri",
    "db_storico_vend", "db_storico_vending_ext", "smart_venue",
    "smart_venue_hidden", "smart_venue_values", "smart_venue_movimenti",
]


def create_backup_router(
    *, get_database, session_kwargs, run_transactionally, read_capped,
):
    router = APIRouter()
    daily_backup_tasks: Dict[str, asyncio.Task] = {}
    daily_backup_failures: Dict[str, str] = {}
    daily_inventory_tasks: Dict[str, asyncio.Task] = {}
    daily_inventory_failures: Dict[str, str] = {}

    async def schedule_daily_inventory(instant: datetime, business_day: str) -> dict:
        existing = await get_database().daily_inventory_snapshots.find_one(
            {"id": business_day}, {"_id": 0, "id": 1, "captured_at": 1, "entry_count": 1, "invalid_count": 1},
        )
        if existing:
            daily_inventory_failures.pop(business_day, None)
            return {"day": business_day, "captured": True,
                    "captured_at": existing.get("captured_at"),
                    "locations": existing.get("entry_count"),
                    "invalid": existing.get("invalid_count", 0)}
        running = daily_inventory_tasks.get(business_day)
        if running and not running.done():
            return {"day": business_day, "captured": False, "in_progress": True}
        task = asyncio.create_task(capture_daily_inventory(
            get_database(), day=business_day, captured_at=instant,
        ))
        daily_inventory_tasks[business_day] = task

        def finish(completed: asyncio.Task):
            daily_inventory_tasks.pop(business_day, None)
            try:
                result = completed.result()
                daily_inventory_failures.pop(business_day, None)
                logging.info("Rilevate %s giacenze per il %s", result["seen"], business_day)
            except asyncio.CancelledError:
                logging.warning("Rilevazione giacenze %s interrotta", business_day)
            except Exception:
                logging.exception("Rilevazione giacenze %s non riuscita", business_day)
                daily_inventory_failures[business_day] = "Rilevazione giacenze non riuscita; riproveremo alla prossima attività"

        task.add_done_callback(finish)
        return {"day": business_day, "captured": False, "in_progress": True,
                **({"previous_error": daily_inventory_failures[business_day]}
                   if business_day in daily_inventory_failures else {})}

    def business_day_for(instant: Optional[datetime] = None) -> tuple[datetime, str]:
        resolved = instant or datetime.now(timezone.utc)
        if resolved.tzinfo is None:
            resolved = resolved.replace(tzinfo=timezone.utc)
        return resolved, resolved.astimezone(BUSINESS_TIMEZONE).date().isoformat()

    @asynccontextmanager
    async def consistent_read_session(database):
        """Keep every collection read at one MongoDB snapshot timestamp.

        Snapshot sessions do not put the (potentially large) backup writes in a
        transaction. Only in-memory test doubles may use best-effort reads;
        real databases without snapshot support fail closed.
        """
        client = getattr(database, "client", None)
        start_session = getattr(client, "start_session", None)
        local = str(os.environ.get("ENVIRONMENT") or "").strip().lower() in {
            "development", "dev", "local", "test", "testing",
        }
        test_double = client is None or "mongomock" in type(
            getattr(database, "delegate", None)
        ).__module__.lower()
        if not test_double:
            command = getattr(getattr(client, "admin", None), "command", None)
            if not callable(command):
                raise HTTPException(503, "Backup non disponibile: topologia MongoDB non verificabile")
            hello = await command("hello")
            capable = bool(
                (hello.get("setName") or hello.get("msg") == "isdbgrid")
                and int(hello.get("maxWireVersion") or 0) >= 13
            )
            if not capable:
                raise HTTPException(503, "Backup non disponibile: letture snapshot MongoDB non supportate")
        session = None
        if callable(start_session):
            try:
                session = await start_session(snapshot=True)
            except (AttributeError, NotImplementedError, TypeError):
                session = None
        if session is None and not (local and test_double):
            raise HTTPException(503, "Backup non disponibile: letture snapshot MongoDB non supportate")
        try:
            yield session
        finally:
            if session is not None:
                await session.end_session()

    async def create_backup_snapshot(
        label: str,
        reason: str = "manuale",
        collection_names: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        database = get_database()
        snapshot_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        counts: Dict[str, int] = {}
        names = BACKUP_COLLECTIONS if collection_names is None else [
            name for name in collection_names if name in BACKUP_COLLECTIONS
        ]
        checksums: Dict[str, str] = {}
        await database.backup_snapshot_items.delete_many({"snapshot_id": snapshot_id})
        try:
            async with consistent_read_session(database) as read_session:
                for collection_name in names:
                    cursor = database[collection_name].find(
                        {}, {"_id": 0}, **session_kwargs(read_session)
                    )
                    digest = hashlib.sha256()
                    count = 0
                    pending = []

                    async def store_document(document):
                        nonlocal count, pending
                        digest.update(json.dumps(
                            document, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), default=str,
                        ).encode("utf-8"))
                        digest.update(b"\n")
                        pending.append({
                            "snapshot_id": snapshot_id,
                            "collection": collection_name,
                            "position": count,
                            "doc": document,
                        })
                        count += 1
                        if len(pending) >= 1000:
                            await database.backup_snapshot_items.insert_many(pending)
                            pending = []

                    try:
                        async for document in cursor:
                            await store_document(document)
                    except TypeError:
                        for document in await cursor.to_list(None):
                            await store_document(document)
                    if pending:
                        await database.backup_snapshot_items.insert_many(pending)
                    counts[collection_name] = count
                    checksums[collection_name] = digest.hexdigest()
        except Exception:
            await database.backup_snapshot_items.delete_many({"snapshot_id": snapshot_id})
            raise

        meta = {
            "id": snapshot_id,
            "label": label[:180],
            "reason": reason[:80],
            "created_at": created_at,
            "counts": counts,
            "checksums": checksums,
            "total_docs": sum(counts.values()),
            "partial": collection_names is not None,
            "read_consistency": "snapshot" if read_session is not None else "best_effort_local",
            "status": "READY",
        }
        if metadata:
            meta.update({
                key: value for key, value in metadata.items()
                if key not in {"_id", "id", "counts", "checksums", "status"}
            })
        await database.backup_snapshots.insert_one(meta.copy())
        migration_collection = getattr(database, "app_migrations", None)
        retention_enabled = await migration_collection.find_one(
            {"id": BACKUP_RETENTION_POLICY_ID}, {"_id": 0, "id": 1}
        ) if migration_collection is not None else None
        if retention_enabled:
            try:
                await prune_backup_snapshots(
                    BACKUP_RETENTION_LIMIT, BACKUP_PARTIAL_RETENTION_LIMIT
                )
            except Exception:
                logging.exception("Impossibile applicare la retention dei backup MongoDB")
        return meta

    async def backup_retention_preview(
        keep: int = BACKUP_RETENTION_LIMIT,
        partial_keep: int = BACKUP_PARTIAL_RETENTION_LIMIT,
    ) -> Dict[str, Any]:
        keep = max(1, min(int(keep or BACKUP_RETENTION_LIMIT), 20))
        partial_keep = max(
            1, min(int(partial_keep or BACKUP_PARTIAL_RETENTION_LIMIT), 50)
        )
        snapshots = await get_database().backup_snapshots.find(
            {"status": {"$ne": "PRUNED"}}, {"_id": 0}
        ).sort("created_at", -1).to_list(None)
        complete = [row for row in snapshots if not row.get("partial")]
        partial = [row for row in snapshots if row.get("partial")]
        candidates = [*complete[keep:], *partial[partial_keep:]]
        candidates.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
        return {
            "keep": keep,
            "partial_keep": partial_keep,
            "snapshot_totali": len(snapshots),
            "snapshot_completi": len(complete),
            "snapshot_settoriali": len(partial),
            "snapshot_conservati": len(complete[:keep]) + len(partial[:partial_keep]),
            "snapshot_da_svuotare": len(candidates),
            "documenti_da_eliminare_stimati": sum(
                int(row.get("total_docs") or 0) for row in candidates
            ),
            "candidati": [{
                "id": row.get("id"), "label": row.get("label"),
                "reason": row.get("reason"), "created_at": row.get("created_at"),
                "total_docs": int(row.get("total_docs") or 0),
            } for row in candidates],
        }

    async def prune_backup_snapshots(
        keep: int = BACKUP_RETENTION_LIMIT,
        partial_keep: int = BACKUP_PARTIAL_RETENTION_LIMIT,
    ) -> Dict[str, Any]:
        preview = await backup_retention_preview(keep, partial_keep)
        pruned_at = datetime.now(timezone.utc).isoformat()
        deleted_items = 0
        database = get_database()
        for candidate in preview["candidati"]:
            snapshot_id = candidate.get("id")
            if not snapshot_id:
                continue
            deletion = await database.backup_snapshot_items.delete_many(
                {"snapshot_id": snapshot_id}
            )
            deleted_items += int(getattr(deletion, "deleted_count", 0) or 0)
            await database.backup_snapshots.update_one(
                {"id": snapshot_id, "status": {"$ne": "PRUNED"}},
                {"$set": {
                    "status": "PRUNED", "pruned_at": pruned_at,
                    "pruned_docs": int(candidate.get("total_docs") or 0),
                }},
            )
        return {
            **preview,
            "snapshot_svuotati": len(preview["candidati"]),
            "documenti_eliminati": deleted_items,
            "pruned_at": pruned_at,
        }

    async def ensure_daily_backup(now: Optional[datetime] = None) -> Dict[str, Any]:
        """Create one complete backup per Italian business day.

        Render Free does not guarantee a continuously running process, so the
        snapshot is triggered by the first application activity of the day.
        A Mongo lock prevents two simultaneous page loads from duplicating it.
        """
        database = get_database()
        instant, business_day = business_day_for(now)
        query = {
            "reason": DAILY_BACKUP_REASON,
            "backup_day": business_day,
            "status": {"$ne": "PRUNED"},
        }
        existing = await database.backup_snapshots.find_one(query, {"_id": 0})
        if existing:
            return {**existing, "created_now": False}

        lock_id = f"daily-backup:{business_day}"
        token = str(uuid.uuid4())
        lock_acquired = False
        await database.operation_locks.delete_many({
            "_id": lock_id,
            "expires_at": {"$lte": instant},
        })
        try:
            await database.operation_locks.insert_one({
                "_id": lock_id,
                "token": token,
                "created_at": instant,
                "expires_at": instant + timedelta(hours=2),
            })
            lock_acquired = True
        except DuplicateKeyError:
            existing = await database.backup_snapshots.find_one(query, {"_id": 0})
            return {
                **(existing or {"backup_day": business_day}),
                "created_now": False,
                "in_progress": existing is None,
            }

        try:
            existing = await database.backup_snapshots.find_one(query, {"_id": 0})
            if existing:
                return {**existing, "created_now": False}
            await database.app_migrations.update_one(
                {"id": BACKUP_RETENTION_POLICY_ID},
                {"$set": {
                    "id": BACKUP_RETENTION_POLICY_ID,
                    "enabled_at": instant.isoformat(),
                    "keep": BACKUP_RETENTION_LIMIT,
                    "partial_keep": BACKUP_PARTIAL_RETENTION_LIMIT,
                }},
                upsert=True,
            )
            inventory_task = daily_inventory_tasks.get(business_day)
            if inventory_task:
                try:
                    await inventory_task
                except Exception:
                    # Inventory evidence must never prevent the safety backup.
                    logging.exception("Rilevazione giacenze %s non inclusa nel backup", business_day)
            snapshot = await create_backup_snapshot(
                f"Backup giornaliero {business_day}",
                DAILY_BACKUP_REASON,
                metadata={"backup_day": business_day, "automatic": True},
            )
            return {**snapshot, "created_now": True}
        finally:
            if lock_acquired:
                await database.operation_locks.delete_one(
                    {"_id": lock_id, "token": token}
                )

    async def schedule_daily_backup(
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Start the daily snapshot without tying it to the HTTP request."""
        instant, business_day = business_day_for(now)
        try:
            inventory_capture = await schedule_daily_inventory(instant, business_day)
        except Exception:
            logging.exception("Avvio rilevazione giacenze %s non riuscito", business_day)
            inventory_capture = {"day": business_day, "captured": False,
                                 "error": "Rilevazione giacenze non riuscita"}
        query = {
            "reason": DAILY_BACKUP_REASON,
            "backup_day": business_day,
            "status": {"$ne": "PRUNED"},
        }
        existing = await get_database().backup_snapshots.find_one(query, {"_id": 0})
        if existing:
            return {**existing, "created_now": False, "in_progress": False,
                    "inventory_capture": inventory_capture}
        if business_day in daily_backup_failures:
            return {
                "backup_day": business_day,
                "in_progress": False,
                "error": daily_backup_failures[business_day],
                "inventory_capture": inventory_capture,
            }
        running = daily_backup_tasks.get(business_day)
        if running and not running.done():
            return {"backup_day": business_day, "in_progress": True,
                    "inventory_capture": inventory_capture}

        task = asyncio.create_task(ensure_daily_backup(instant))
        daily_backup_tasks[business_day] = task

        def finish(completed: asyncio.Task):
            daily_backup_tasks.pop(business_day, None)
            try:
                completed.result()
            except asyncio.CancelledError:
                logging.warning("Backup giornaliero %s interrotto", business_day)
            except Exception:
                logging.exception("Backup giornaliero %s non riuscito", business_day)
                daily_backup_failures[business_day] = "Backup giornaliero non riuscito"

        task.add_done_callback(finish)
        return {"backup_day": business_day, "in_progress": True,
                "inventory_capture": inventory_capture}

    async def backup_documents(
        snapshot_id: str,
        collection_names: Optional[List[str]] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        collections = {}
        names = BACKUP_COLLECTIONS if collection_names is None else collection_names
        database = get_database()
        for collection_name in names:
            items = await database.backup_snapshot_items.find(
                {"snapshot_id": snapshot_id, "collection": collection_name},
                {"_id": 0, "doc": 1},
            ).sort("position", 1).to_list(None)
            collections[collection_name] = [item["doc"] for item in items]
        return collections

    async def load_restore_snapshot(meta: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        """Load and verify the selected snapshot before retention can prune it."""
        counts = meta.get("counts") or {}
        names = [name for name in BACKUP_COLLECTIONS if name in counts]
        if not names or len(names) != len(counts):
            raise HTTPException(409, "Il backup selezionato non contiene collezioni valide")
        collections = await backup_documents(meta["id"], names)
        checksums = meta.get("checksums") or {}
        for name in names:
            documents = collections[name]
            if len(documents) != counts[name]:
                raise HTTPException(409, f"Backup incompleto: dati mancanti in {name}")
            if name in checksums:
                digest = hashlib.sha256()
                for document in documents:
                    digest.update(json.dumps(
                        document, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), default=str,
                    ).encode("utf-8"))
                    digest.update(b"\n")
                if not secrets.compare_digest(str(checksums[name]), digest.hexdigest()):
                    raise HTTPException(409, f"Backup danneggiato: checksum non valido per {name}")
        return collections

    def validate_backup_file(payload: Any) -> Dict[str, List[Dict[str, Any]]]:
        if not isinstance(payload, dict):
            raise HTTPException(422, "Il file di backup non contiene un oggetto JSON valido")
        if payload.get("format") != BACKUP_FILE_FORMAT or payload.get("version") != BACKUP_FILE_VERSION:
            raise HTTPException(422, "Formato o versione del backup non riconosciuti")
        collections = payload.get("collections")
        if not isinstance(collections, dict):
            raise HTTPException(422, "Il backup non contiene le collezioni dati")
        missing = [
            name for name in BACKUP_COLLECTIONS
            if name not in collections and name not in OPTIONAL_BACKUP_COLLECTIONS
        ]
        unknown = [name for name in collections if name not in BACKUP_COLLECTIONS]
        if missing:
            raise HTTPException(422, f"Backup incompleto: mancano {', '.join(missing)}")
        if unknown:
            raise HTTPException(422, f"Backup non valido: collezioni sconosciute {', '.join(unknown)}")
        declared_counts = payload.get("counts") or {}
        declared_checksums = payload.get("checksums") or {}
        for collection_name, documents in collections.items():
            if not isinstance(documents, list):
                raise HTTPException(422, f"Collezione {collection_name} non valida")
            if any(not isinstance(doc, dict) or "_id" in doc for doc in documents):
                raise HTTPException(422, f"Documento non valido nella collezione {collection_name}")
            if collection_name in declared_counts and int(declared_counts[collection_name]) != len(documents):
                raise HTTPException(422, f"Conteggio non valido per la collezione {collection_name}")
            if collection_name in declared_checksums:
                digest = hashlib.sha256()
                for document in documents:
                    digest.update(json.dumps(
                        document, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), default=str,
                    ).encode("utf-8"))
                    digest.update(b"\n")
                if not secrets.compare_digest(
                    str(declared_checksums[collection_name]), digest.hexdigest()
                ):
                    raise HTTPException(422, f"Checksum non valido per la collezione {collection_name}")
        return collections

    async def require_ledger_compatible_restore(database, collections, session=None):
        """Never rewind stock while leaving a newer movement history in place."""
        if "inventory_movements" in collections or not {"prodotti", "vending"}.intersection(collections):
            return
        kwargs = session_kwargs(session)
        if await database["inventory_movements"].count_documents({}, limit=1, **kwargs):
            raise HTTPException(
                409,
                "Ripristino bloccato: il backup modifica le giacenze ma non contiene il registro movimenti. "
                "Serve un backup completo creato dopo l'avvio del registro.",
            )

    async def restore_collections(collections, session=None):
        """Replace backed-up collections, compensating on standalone Mongo.

        Replica set/Atlas callers pass a transaction session, so Mongo rolls back
        failures. Standalone Mongo has no multi-document transactions: preserve
        an in-memory preimage and restore it if any delete/insert step fails.
        """
        database = get_database()
        await require_ledger_compatible_restore(database, collections, session)
        kwargs = session_kwargs(session)
        names = [name for name in BACKUP_COLLECTIONS if name in collections]
        preimage = {}
        if session is None:
            for collection_name in names:
                preimage[collection_name] = await database[collection_name].find(
                    {}, {"_id": 0}
                ).to_list(None)
        try:
            for collection_name in names:
                await database[collection_name].delete_many({}, **kwargs)
                documents = collections[collection_name]
                for start in range(0, len(documents), 1000):
                    await database[collection_name].insert_many(
                        documents[start:start + 1000], **kwargs
                    )
        except Exception:
            if session is None:
                try:
                    for collection_name in names:
                        await database[collection_name].delete_many({})
                        previous = preimage[collection_name]
                        for start in range(0, len(previous), 1000):
                            await database[collection_name].insert_many(
                                previous[start:start + 1000]
                            )
                except Exception:
                    logging.exception("Rollback del ripristino backup non riuscito")
            raise

    @asynccontextmanager
    async def restore_lock():
        database = get_database()
        token = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        await database.operation_locks.delete_many({
            "_id": "backup-restore", "expires_at": {"$lte": now},
        })
        try:
            await database.operation_locks.insert_one({
                "_id": "backup-restore", "token": token, "created_at": now,
                "expires_at": now + timedelta(hours=6),
            })
        except DuplicateKeyError as exc:
            raise HTTPException(409, "Un altro ripristino è già in corso") from exc
        gate_acquired = False
        try:
            try:
                await database.operation_locks.update_one(
                    {"_id": BACKUP_WRITE_GATE_ID},
                    {"$setOnInsert": {"writers": {}, "restoring": False}},
                    upsert=True,
                )
            except DuplicateKeyError:
                # Another request created the gate concurrently.
                pass
            gate = await database.operation_locks.find_one({"_id": BACKUP_WRITE_GATE_ID})
            previous_started = (gate or {}).get("restore_started_at")
            if (
                gate and gate.get("restoring") and previous_started
                and previous_started <= (now - BACKUP_GATE_LEASE).isoformat()
            ):
                # The previous restore lock expired before this one could be
                # inserted. Recover its orphaned gate after the same lease.
                await database.operation_locks.update_one(
                    {"_id": BACKUP_WRITE_GATE_ID, "restore_token": gate.get("restore_token")},
                    {"$set": {"restoring": False},
                     "$unset": {"restore_token": "", "restore_started_at": ""}},
                )
            # A request already admitted must finish before the pre-restore
            # snapshot. The conditional update closes the race with new writes.
            for attempt in range(300):
                gate = await database.operation_locks.find_one({"_id": BACKUP_WRITE_GATE_ID})
                stale = [
                    writer for writer, expires in (gate.get("writers") or {}).items()
                    if expires <= datetime.now(timezone.utc).isoformat()
                ]
                if stale:
                    await database.operation_locks.update_one(
                        {"_id": BACKUP_WRITE_GATE_ID},
                        {"$unset": {f"writers.{writer}": "" for writer in stale}},
                    )
                result = await database.operation_locks.update_one(
                    {"_id": BACKUP_WRITE_GATE_ID, "writers": {}, "restoring": False},
                    {"$set": {"restoring": True, "restore_token": token,
                              "restore_started_at": now.isoformat()}},
                )
                if result.matched_count:
                    gate_acquired = True
                    break
                await asyncio.sleep(0.1)
            if not gate_acquired:
                raise HTTPException(503, "Ripristino in attesa di operazioni ancora attive; riprovare")
            yield
        finally:
            try:
                if gate_acquired:
                    await database.operation_locks.update_one(
                        {"_id": BACKUP_WRITE_GATE_ID, "restore_token": token},
                        {"$set": {"restoring": False},
                         "$unset": {"restore_token": "", "restore_started_at": ""}},
                    )
            finally:
                await database.operation_locks.delete_one(
                    {"_id": "backup-restore", "token": token}
                )

    @asynccontextmanager
    async def mutation_gate():
        database = get_database()
        token = uuid.uuid4().hex
        try:
            await database.operation_locks.update_one(
                {"_id": BACKUP_WRITE_GATE_ID},
                {"$setOnInsert": {"writers": {}, "restoring": False}},
                upsert=True,
            )
        except DuplicateKeyError:
            pass
        result = await database.operation_locks.update_one(
            {"_id": BACKUP_WRITE_GATE_ID, "restoring": False},
            {"$set": {f"writers.{token}": (datetime.now(timezone.utc) + BACKUP_GATE_LEASE).isoformat()}},
        )
        if not result.matched_count:
            raise HTTPException(503, "Ripristino in corso: operazione temporaneamente sospesa")
        try:
            yield
        finally:
            await database.operation_locks.update_one(
                {"_id": BACKUP_WRITE_GATE_ID},
                {"$unset": {f"writers.{token}": ""}},
            )

    @router.post("/backup/create")
    async def backup_create(body: Optional[Dict[str, Any]] = None):
        label = str((body or {}).get("label") or f"Backup {datetime.now(timezone.utc).strftime('%d/%m/%Y %H:%M')}")
        reason = str((body or {}).get("reason") or "manuale")
        return await create_backup_snapshot(label, reason)

    @router.get("/backup/retention-preview")
    async def backup_cleanup_preview(
        keep: int = BACKUP_RETENTION_LIMIT,
        partial_keep: int = BACKUP_PARTIAL_RETENTION_LIMIT,
    ):
        return await backup_retention_preview(keep, partial_keep)

    @router.post("/backup/prune")
    async def backup_cleanup(
        keep: int = BACKUP_RETENTION_LIMIT,
        partial_keep: int = BACKUP_PARTIAL_RETENTION_LIMIT,
    ):
        result = await prune_backup_snapshots(keep, partial_keep)
        await get_database().app_migrations.update_one(
            {"id": BACKUP_RETENTION_POLICY_ID},
            {"$set": {
                "id": BACKUP_RETENTION_POLICY_ID,
                "enabled_at": datetime.now(timezone.utc).isoformat(),
                "keep": result["keep"],
                "partial_keep": result["partial_keep"],
            }},
            upsert=True,
        )
        return {**result, "retention_enabled": True}

    @router.get("/backup")
    async def backup_list(limit: int = 20):
        capped = max(1, min(int(limit or 20), 100))
        return await get_database().backup_snapshots.find(
            {"status": {"$ne": "PRUNED"}}, {"_id": 0}
        ).sort("created_at", -1).limit(capped).to_list(capped)

    @router.get("/backup/{snapshot_id}/download")
    async def backup_download(snapshot_id: str):
        database = get_database()
        meta = await database.backup_snapshots.find_one(
            {"id": snapshot_id, "status": {"$ne": "PRUNED"}}, {"_id": 0}
        )
        if not meta:
            raise HTTPException(404, "backup non trovato")
        backed_up_names = list((meta.get("counts") or {}).keys())
        missing = [name for name in BACKUP_COLLECTIONS if name not in backed_up_names and name not in OPTIONAL_BACKUP_COLLECTIONS]
        if missing:
            if meta.get("partial"):
                raise HTTPException(409, "Questo è un backup automatico parziale: può essere ripristinato dall'app, ma non scaricato come backup completo.")
            raise HTTPException(409, "Questo backup è precedente al formato completo. Creane uno nuovo per scaricare anche vendite, cassa e ordini.")
        collections = await backup_documents(snapshot_id)
        payload = {
            "format": BACKUP_FILE_FORMAT, "version": BACKUP_FILE_VERSION,
            "created_at": meta.get("created_at"), "label": meta.get("label"),
            "counts": {name: len(docs) for name, docs in collections.items()},
            "checksums": meta.get("checksums") or {}, "collections": collections,
        }
        content = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
        size = 0
        try:
            encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), default=str)
            for part in encoder.iterencode(payload):
                encoded = part.encode("utf-8")
                size += len(encoded)
                if size > MAX_BACKUP_FILE_BYTES:
                    raise HTTPException(413, "Backup troppo grande per l'importazione tramite file")
                content.write(encoded)
            content.seek(0)
        except Exception:
            content.close()
            raise

        def stream_content():
            try:
                while chunk := content.read(1024 * 64):
                    yield chunk
            finally:
                content.close()

        timestamp = str(meta.get("created_at") or datetime.now(timezone.utc).isoformat())[:19].replace(":", "-")
        return StreamingResponse(
            stream_content(), media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="gestionale-backup-{timestamp}.json"'},
        )

    @router.post("/backup/{snapshot_id}/restore")
    async def backup_restore(snapshot_id: str):
        database = get_database()
        async with restore_lock():
            meta = await database.backup_snapshots.find_one(
                {"id": snapshot_id, "status": {"$ne": "PRUNED"}}, {"_id": 0}
            )
            if not meta:
                raise HTTPException(404, "backup non trovato")
            collections = await load_restore_snapshot(meta)
            await require_ledger_compatible_restore(database, collections)
            pre_restore = await create_backup_snapshot(
                f"Prima del ripristino {datetime.now(timezone.utc).strftime('%d/%m/%Y %H:%M')}",
                "pre-restore",
            )
            if "vending" in collections:
                collections["vending"] = [
                    {**doc, "giacenza_aggiornata_il": meta.get("created_at"),
                     "giacenza_sorgente": "BACKUP_RIPRISTINATO"}
                    for doc in collections["vending"]
                ]
            await run_transactionally(lambda session: restore_collections(collections, session))
            metadata_updated = True
            try:
                await database.backup_snapshots.update_one(
                    {"id": snapshot_id},
                    {"$set": {"last_restored_at": datetime.now(timezone.utc).isoformat()}},
                )
            except Exception:
                metadata_updated = False
                logging.exception("Ripristino completato, metadati dello snapshot non aggiornati")
            return {"ok": True, "restored": snapshot_id, "pre_restore_backup": pre_restore["id"],
                    "metadata_updated": metadata_updated}

    @router.post("/backup/restore-file")
    async def backup_restore_file(file: UploadFile = File(...)):
        raw = await read_capped(file, max_bytes=MAX_BACKUP_FILE_BYTES)
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(422, f"File di backup non leggibile: {exc}")
        collections = validate_backup_file(payload)
        database = get_database()
        async with restore_lock():
            await require_ledger_compatible_restore(database, collections)
            pre_restore = await create_backup_snapshot(
                f"Prima del ripristino file {datetime.now(timezone.utc).strftime('%d/%m/%Y %H:%M')}",
                "pre-restore-file",
            )
            if "vending" in collections:
                updated_at = payload.get("created_at") or datetime.now(timezone.utc).isoformat()
                collections["vending"] = [
                    {**doc, "giacenza_aggiornata_il": updated_at,
                     "giacenza_sorgente": "BACKUP_FILE_RIPRISTINATO"}
                    for doc in collections["vending"]
                ]
            await run_transactionally(lambda session: restore_collections(collections, session))
            return {
                "ok": True, "file": file.filename,
                "restored_docs": sum(len(docs) for docs in collections.values()),
                "pre_restore_backup": pre_restore["id"],
            }

    return {
        "router": router,
        "create_backup_snapshot": create_backup_snapshot,
        "backup_retention_preview": backup_retention_preview,
        "prune_backup_snapshots": prune_backup_snapshots,
        "ensure_daily_backup": ensure_daily_backup,
        "schedule_daily_backup": schedule_daily_backup,
        "backup_documents": backup_documents,
        "validate_backup_file": validate_backup_file,
        "restore_collections": restore_collections,
        "restore_lock": restore_lock,
        "mutation_gate": mutation_gate,
        "backup_create": backup_create,
        "backup_cleanup_preview": backup_cleanup_preview,
        "backup_cleanup": backup_cleanup,
        "backup_list": backup_list,
        "backup_download": backup_download,
        "backup_restore": backup_restore,
        "backup_restore_file": backup_restore_file,
    }
