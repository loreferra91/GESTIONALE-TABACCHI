"""Independent mongodump -> GnuPG backup runner. No scheduler is installed.
Config JSON: dump_command (argv, using --config for secrets, --archive for stdout),
output_dir (independent mounted destination), gpg_home, recipient, keep.
Never put credentials in dump_command. Logs contain only outcome and backup ID.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import uuid


def backup(config):
    directory = Path(config['output_dir']).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    keep = int(config.get('keep', 7))
    if keep < 1:
        raise ValueError('keep must be positive')
    backup_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex
    partial = directory / (backup_id + '.partial')
    output = directory / (backup_id + '.archive.gpg')
    command = config['dump_command']
    if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
        raise ValueError('dump_command must be an argv array')
    # STDERR from external tools may contain connection strings: do not log it.
    dump = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        with partial.open('xb') as target:
            os.chmod(partial, 0o600)
            encrypted = subprocess.run([
                'gpg', '--homedir', config['gpg_home'], '--batch', '--no-tty',
                '--trust-model', 'always', '--encrypt', '--recipient', config['recipient'],
            ], stdin=dump.stdout, stdout=target, stderr=subprocess.DEVNULL, timeout=1800)
            dump.stdout.close()
            dump_status = dump.wait(timeout=30)
            target.flush()
            os.fsync(target.fileno())
        if encrypted.returncode or dump_status or not partial.stat().st_size:
            raise RuntimeError('Backup pipeline failed')
        with partial.open('rb') as encrypted_file:
            digest = hashlib.file_digest(encrypted_file, 'sha256').hexdigest()
        partial.rename(output)
        manifest = {'id': backup_id, 'created_at': datetime.now(timezone.utc).isoformat(),
                    'sha256': digest, 'bytes': output.stat().st_size, 'status': 'encrypted',
                    'restore_verified': False}
        (directory / (backup_id + '.json')).write_text(json.dumps(manifest))
        # Retention only moves this runner's completed artifacts, never source data.
        retired = directory / 'retired'
        for old in sorted(directory.glob('*.archive.gpg'), reverse=True)[keep:]:
            retired.mkdir(exist_ok=True, mode=0o700)
            old.rename(retired / old.name)
            metadata = directory / old.name.replace('.archive.gpg', '.json')
            if metadata.exists():
                metadata.rename(retired / metadata.name)
        status_tmp = directory / ('last-success-' + backup_id + '.tmp')
        status_tmp.write_text(json.dumps(manifest))
        status_tmp.replace(directory / 'last-success.json')
        return manifest
    finally:
        if dump.poll() is None:
            dump.kill()
            dump.wait()
        if partial.exists():
            partial.unlink()  # Only our failed, newly-created artifact.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    try:
        result = backup(json.loads(Path(args.config).read_text()))
        print(json.dumps({'status': 'success', 'id': result['id']}))
    except Exception:
        print(json.dumps({'status': 'failed', 'action': 'inspect isolated runner; preserve last successful backup'}))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
