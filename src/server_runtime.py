"""Identify the Python sources loaded by the running local app."""
import hashlib
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def source_fingerprint(root=PROJECT_ROOT):
    root = Path(root)
    digest = hashlib.sha256()
    sources = [root / 'server.py', *(root / 'src').rglob('*.py')]
    for source in sorted(sources, key=lambda path: path.relative_to(root).as_posix()):
        digest.update(source.relative_to(root).as_posix().encode('utf-8'))
        digest.update(b'\0')
        digest.update(source.read_bytes())
        digest.update(b'\0')
    return digest.hexdigest()


def capture_runtime():
    return {'source_fingerprint': source_fingerprint(), 'process_id': os.getpid(),
            'project_root': str(PROJECT_ROOT)}


if __name__ == '__main__':
    print(source_fingerprint())
