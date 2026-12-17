"""The launcher must distinguish loaded Python code from newly saved files."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import server
from src.server_runtime import source_fingerprint


class ServerRuntimeTests(unittest.TestCase):
    def test_source_fingerprint_tracks_backend_changes_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'src').mkdir()
            (root / 'server.py').write_text('original')
            module = root / 'src' / 'hud.py'
            module.write_text('version one')
            original = source_fingerprint(root)
            (root / 'notes.json').write_text('new notes')
            (root / 'src' / '__pycache__').mkdir()
            (root / 'src' / '__pycache__' / 'hud.pyc').write_bytes(b'cached')
            self.assertEqual(source_fingerprint(root), original)
            module.write_text('version two')
            self.assertNotEqual(source_fingerprint(root), original)
            module.write_text('version one')
            self.assertEqual(source_fingerprint(root), original)
            module.rename(root / 'src' / 'renamed.py')
            self.assertNotEqual(source_fingerprint(root), original)

    def test_runtime_reports_loaded_fingerprint_without_rehashing_on_requests(self):
        with patch('src.server_runtime.source_fingerprint', side_effect=AssertionError('Must capture at startup')):
            response = TestClient(server.app).get('/api/runtime')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), server.SERVER_RUNTIME)
        self.assertEqual(len(response.json()['source_fingerprint']), 64)


if __name__ == '__main__':
    unittest.main()
