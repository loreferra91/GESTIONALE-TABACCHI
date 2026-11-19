"""Read-only independent backup freshness probe; exit 2 means action required."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--directory', required=True)
parser.add_argument('--max-age-hours', required=True, type=float)
args = parser.parse_args()
try:
    if args.max_age_hours <= 0:
        raise ValueError()
    record = json.loads((Path(args.directory) / 'last-success.json').read_text())
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(record['created_at'])).total_seconds()/3600
    okay = 0 <= age <= args.max_age_hours and record['status'] == 'encrypted'
except Exception:
    okay = False
print(json.dumps({'backup_fresh': okay, 'restore_certified': False}))
raise SystemExit(0 if okay else 2)
