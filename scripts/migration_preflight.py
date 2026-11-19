"""Read-only preflight or explicit application in a disposable local database.
Production application is deliberately unsupported by this laboratory runner.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
VERSION = 'operational-repairs-2026-11-v1'

async def run(args):
    uri = os.environ.get('MONGO_URL', '')
    name = os.environ.get('DB_NAME', '')
    if urlsplit(uri).hostname not in {'localhost', '127.0.0.1', '::1'} or not name.startswith('gestionale_cert'):
        raise ValueError('Only loopback disposable gestionale_cert databases are permitted')
    from backend import server
    report = {'version': VERSION, 'mode': 'apply' if args.apply else 'dry-run',
              'collections': {}, 'warning': 'Preflight is not a prediction of every legacy repair; inspect each routine before approval'}
    for collection in ('prodotti', 'vending', 'smart_venue', 'cassa_vending_stato', 'app_migrations'):
        report['collections'][collection] = await server.db[collection].count_documents({})
    if args.apply:
        if not args.backup or not args.sha256:
            raise ValueError('Independent backup and verified SHA-256 required')
        with Path(args.backup).open('rb') as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() != args.sha256:
                raise ValueError('Backup checksum mismatch')
        await server.run_operational_migrations()
        await server.db.migration_runs.insert_one({'version': VERSION, 'status': 'completed', 'preflight': report})
    print(json.dumps(report))
    server.client.close()

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--sha256')
    asyncio.run(run(parser.parse_args()))
