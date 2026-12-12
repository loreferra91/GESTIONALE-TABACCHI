"""Read-only freshness and integrity check for independently encrypted backups."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re


def check_backup(directory: str, max_age_hours: float, verify_hash: bool = True) -> dict:
    if max_age_hours <= 0:
        raise ValueError("max_age_hours must be positive")
    base = Path(directory)
    try:
        record = json.loads((base / "last-success.json").read_text(encoding="utf-8"))
        created = datetime.fromisoformat(record["created_at"])
        if created.tzinfo is None:
            raise ValueError("Backup timestamp must include a timezone")
        age = (datetime.now(timezone.utc) - created).total_seconds() / 3600
        filename = record["filename"]
        if (not isinstance(filename, str) or Path(filename).name != filename
                or not re.fullmatch(r"[A-Za-z0-9_-]+-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.archive\.gz\.gpg", filename)):
            raise ValueError("Invalid backup filename")
        encrypted = base / filename
        expected_bytes = record["bytes"]
        expected_hash = record["sha256"]
        if (type(expected_bytes) is not int or expected_bytes < 32
                or not isinstance(expected_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_hash)):
            raise ValueError("Invalid backup manifest")
        size_valid = (encrypted.is_file() and not encrypted.is_symlink()
                      and encrypted.stat().st_size == expected_bytes)
        hash_valid = False
        if size_valid:
            with encrypted.open("rb") as stream:
                hash_valid = hashlib.file_digest(stream, "sha256").hexdigest() == expected_hash
        fresh = (
            0 <= age <= max_age_hours
            and record["status"] == "encrypted"
            and size_valid
            and hash_valid
        )
        return {
            "backup_fresh": fresh, "archive_present": size_valid,
            "hash_valid": hash_valid, "restore_certified": False,
        }
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return {"backup_fresh": False, "archive_present": False,
                "hash_valid": None, "restore_certified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--max-age-hours", type=float, required=True)
    parser.add_argument("--verify-hash", action="store_true",
                        help="Kept for compatibility; SHA-256 is always checked")
    args = parser.parse_args()
    result = check_backup(args.directory, args.max_age_hours, args.verify_hash)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["backup_fresh"] else 2)


if __name__ == "__main__":
    main()
