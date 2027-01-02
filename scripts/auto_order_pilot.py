"""Private, offline eight-week Auto-Order pilot ledger.

No Gestionale API or database connection is used. Input JSON is an operator
observation, never a stock or order mutation. SQLite is the local standard
library storage option; event IDs make retries idempotent and corrections are
new events rather than destructive updates.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3

KINDS = {"proposal", "review_alert", "revision", "sent", "receipt", "cancelled",
         "physical_check", "app_check", "csv_coverage", "supplier_exception",
         "alert_outcome", "correction"}
STATES = {"0", "BL", "ND", "NA", "POSITIVE"}
ROOT = Path(__file__).resolve().parents[1]


def open_ledger(path: Path) -> sqlite3.Connection:
    if path.is_symlink():
        raise ValueError("Ledger cannot be a symbolic link")
    resolved = path.resolve()
    if ROOT in resolved.parents and resolved.parent != ROOT / "local_analysis":
        raise ValueError("Private ledger must be outside tracked repository files")
    if path.exists() and path.stat().st_mode & 0o077:
        raise ValueError("Existing ledger permissions must be private (0600)")
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    connection = sqlite3.connect(path)
    if not existed:
        os.chmod(path, 0o600)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=DELETE")
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY,
            cycle_id TEXT NOT NULL,
            revision_id TEXT NOT NULL,
            code TEXT NOT NULL,
            channel TEXT NOT NULL,
            kind TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            supersedes TEXT REFERENCES events(event_id),
            payload TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_events_cycle ON events(cycle_id, code, channel, occurred_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_events_correction ON events(supersedes) WHERE supersedes IS NOT NULL;
    """)
    return connection


def validate_event(event: dict) -> dict:
    required = {"event_id", "cycle_id", "revision_id", "code", "channel",
                "kind", "occurred_at", "payload"}
    if not isinstance(event, dict) or required - set(event):
        raise ValueError("Missing event fields")
    for key in required - {"payload", "occurred_at"}:
        if not isinstance(event[key], str) or not event[key].strip() or len(event[key]) > 120:
            raise ValueError("Invalid event identity")
    if event["kind"] not in KINDS or event["channel"] not in {"SHOP", "VENDING", "ALL", "SUPPLIER"}:
        raise ValueError("Invalid kind or channel")
    observed = datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00"))
    if observed.tzinfo is None:
        raise ValueError("Event time requires an offset")
    if not isinstance(event["payload"], dict):
        raise ValueError("Payload must be an object")
    if event["kind"] in {"physical_check", "app_check"}:
        state = event["payload"].get("state")
        if state not in STATES:
            raise ValueError("Check requires 0, BL, ND, NA or POSITIVE")
        if state == "POSITIVE" and (type(event["payload"].get("quantity")) is not int or event["payload"]["quantity"] <= 0):
            raise ValueError("Positive count requires a positive integer")
        if state == "0" and event["payload"].get("quantity") not in (0, None):
            raise ValueError("Verified zero cannot have a positive quantity")
    if event["kind"] == "receipt" and not event["payload"].get("verified_order_reference"):
        raise ValueError("Receipt requires a verified order reference")
    if event["kind"] == "correction" and not event.get("supersedes"):
        raise ValueError("Correction requires supersedes")
    if event["kind"] == "correction" and event["payload"].get("corrected_kind") not in KINDS - {"correction"}:
        raise ValueError("Correction requires corrected_kind")
    if event["kind"] == "correction" and event["payload"]["corrected_kind"] in {"physical_check", "app_check"}:
        if event["payload"].get("state") not in STATES:
            raise ValueError("Corrected check requires a valid state")
    return event


def record(connection: sqlite3.Connection, event: dict) -> str:
    event = validate_event(event)
    payload = json.dumps(event["payload"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    canonical = json.dumps({key: value for key, value in event.items() if key != "recorded_at"},
                           ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    old = connection.execute("SELECT payload_sha256 FROM events WHERE event_id=?", (event["event_id"],)).fetchone()
    if old:
        if old[0] != digest:
            raise ValueError("Event ID reused with different content")
        return "duplicate_ignored"
    if event.get("supersedes"):
        previous = connection.execute("SELECT cycle_id, code, channel FROM events WHERE event_id=?",
                                      (event["supersedes"],)).fetchone()
        if previous != (event["cycle_id"], event["code"], event["channel"]):
            raise ValueError("Correction target missing or outside its item/channel")
    with connection:
        cursor = connection.execute("""INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (
            event["event_id"], event["cycle_id"], event["revision_id"], event["code"],
            event["channel"], event["kind"], event["occurred_at"],
            datetime.now().astimezone().isoformat(), event.get("supersedes"), payload, digest))
        if cursor.rowcount == 0:
            concurrent = connection.execute("SELECT payload_sha256 FROM events WHERE event_id=?",
                                            (event["event_id"],)).fetchone()
            if concurrent and concurrent[0] == digest:
                return "duplicate_ignored"
            raise ValueError("Conflicting concurrent event or correction")
    return "recorded"


def report(connection: sqlite3.Connection, cycle_id: str) -> dict:
    rows = connection.execute("""SELECT event_id, code, channel, kind, occurred_at, supersedes, payload
                              FROM events WHERE cycle_id=? ORDER BY occurred_at, event_id""", (cycle_id,)).fetchall()
    superseded = {row[5] for row in rows if row[5]}
    current = [row for row in rows if row[0] not in superseded]
    by_item: dict[str, dict] = {}
    for _, code, channel, kind, _, _, raw in current:
        item = by_item.setdefault(code, {}).setdefault(channel, {"events": 0, "valid_checks": 0,
                                                                  "zero_checks": 0, "unknown_checks": 0})
        data = json.loads(raw)
        if kind == "correction":
            kind = data["corrected_kind"]
        item["events"] += 1
        if kind in {"physical_check", "app_check"}:
            state = data["state"]
            certified_zero = state == "0" and (channel != "VENDING" or data.get("all_active_columns_verified") is True)
            if state == "POSITIVE" or certified_zero:
                item["valid_checks"] += 1
                item["zero_checks"] += int(certified_zero)
            else:
                item["unknown_checks"] += 1
    return {"cycle_id": cycle_id, "event_count": len(rows), "current_event_count": len(current),
            "by_item_channel": by_item,
            "note": "Counts are descriptive. A vending zero requires every active column verified empty; episodes, durations, excess and causal effects need complete paired evidence."}


def import_capture(connection: sqlite3.Connection, path: Path, cohort_path: Path, cycle_id: str) -> dict:
    capture = json.loads(path.read_text())
    cohort = json.loads(cohort_path.read_text())
    if capture.get("kind") != "auto_order_read_only_capture_v1" or not isinstance(cohort, list) or len(cohort) != 8 or len(set(cohort)) != 8:
        raise ValueError("Expected a read-only capture and eight distinct cohort codes")
    ao = capture.get("auto_order") or {}
    instant = ao.get("created_at")
    if not instant or not ao.get("snapshot_key"):
        raise ValueError("Capture has no decision instant or snapshot key")
    rows = {str(row["codice"]): row for row in [*(ao.get("righe") or []), *(ao.get("esclusi") or [])]}
    if set(cohort) - set(rows):
        raise ValueError("Cohort code missing from capture")
    outcomes = []
    for code in cohort:
        row = rows[code]
        event = {"event_id": f"capture:{cycle_id}:{code}:{ao['snapshot_key'][-16:]}",
                 "cycle_id": cycle_id, "revision_id": "r0", "code": code,
                 "channel": "ALL", "kind": "proposal", "occurred_at": instant,
                 "payload": {"policy": "AUTO_ORDER_2", "snapshot_key": ao["snapshot_key"],
                             "quantity": row.get("qta_da_ordinare", 0), "status": row.get("stato"),
                             "shop_stock": row.get("giacenza_negozio"),
                             "vending_stock": row.get("giacenza_vending"),
                             "lot": row.get("lotto_ordine"),
                             "incoming": row.get("quantita_in_arrivo"),
                             "undated_incoming": row.get("quantita_senza_data"),
                             "capture_complete": capture.get("complete"),
                             "capture_stable": capture.get("stable")}}
        outcomes.append(record(connection, event))
    return {"recorded": outcomes.count("recorded"), "duplicate_ignored": outcomes.count("duplicate_ignored")}


def import_first_draft(connection: sqlite3.Connection, path: Path, cycle_id: str) -> dict:
    draft = json.loads(path.read_text())
    if draft.get("kind") != "auto_order_first_draft_v1" or not draft.get("snapshot_key") or not draft.get("captured_at"):
        raise ValueError("Invalid first draft")
    outcomes = []
    for row in draft.get("rows") or []:
        code = str(row["code"])
        outcomes.append(record(connection, {"event_id": f"draft:{cycle_id}:{code}:{draft['snapshot_key'][-16:]}",
                                            "cycle_id": cycle_id, "revision_id": "r0", "code": code,
                                            "channel": "ALL", "kind": "proposal", "occurred_at": draft["captured_at"],
                                            "payload": {"policy": draft.get("selected_policy"),
                                                        "snapshot_key": draft["snapshot_key"],
                                                        "quantity": row.get("quantity"), "status": row.get("status"),
                                                        "source": "first_browser_draft"}}))
    for alert in draft.get("alerts") or []:
        code = str(alert["codice"])
        outcomes.append(record(connection, {"event_id": f"alert:{cycle_id}:{code}:{draft['snapshot_key'][-16:]}",
                                            "cycle_id": cycle_id, "revision_id": "r0", "code": code,
                                            "channel": "ALL", "kind": "review_alert", "occurred_at": draft["captured_at"],
                                            "payload": alert}))
    return {"recorded": outcomes.count("recorded"), "duplicate_ignored": outcomes.count("duplicate_ignored")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    add = commands.add_parser("record")
    add.add_argument("event_json", type=Path)
    summary = commands.add_parser("report")
    summary.add_argument("cycle_id")
    capture_command = commands.add_parser("import-capture")
    capture_command.add_argument("capture_json", type=Path)
    capture_command.add_argument("cohort_json", type=Path)
    capture_command.add_argument("cycle_id")
    draft_command = commands.add_parser("import-draft")
    draft_command.add_argument("draft_json", type=Path)
    draft_command.add_argument("cycle_id")
    args = parser.parse_args()
    try:
        with open_ledger(args.ledger) as connection:
            if args.command == "init":
                result = {"status": "initialized"}
            elif args.command == "record":
                result = {"status": record(connection, json.loads(args.event_json.read_text()))}
            elif args.command == "import-capture":
                result = import_capture(connection, args.capture_json, args.cohort_json, args.cycle_id)
            elif args.command == "import-draft":
                result = import_first_draft(connection, args.draft_json, args.cycle_id)
            else:
                result = report(connection, args.cycle_id)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (ValueError, sqlite3.Error, OSError):
        print(json.dumps({"status": "failed", "reason": "validation_or_storage_error"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
