"""Destructive desk operations are tested only against temporary files."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from contextlib import ExitStack

from fastapi.testclient import TestClient
import server
from src import storage, desk_reset


class DeskResetTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.data = self.root / "data"
        self.data.mkdir()
        for attr, value in {
            "BASE_DIR": str(self.root), "DATA_DIR": str(self.data),
            "STATE_FILE": str(self.data / "state.json"),
            "CUSTOM_AGENTS_FILE": str(self.data / "custom.json"),
            "OUTREACH_FILE": str(self.data / "history.json"),
        }.items():
            self.stack.enter_context(patch.object(storage, attr, value))
        self.fixers = self.data / "fixers.json"
        self.lots = self.data / "lots.json"
        self.log = self.data / "drip.json"
        self.stack.enter_context(patch.object(desk_reset.lauren_engine, "FIXERS_DATA_FILE", str(self.fixers)))
        self.stack.enter_context(patch.object(desk_reset.lana_engine, "LOTS_DATA_FILE", str(self.lots)))
        self.stack.enter_context(patch.object(desk_reset, "DRIP_LOG_FILE", str(self.log)))
        self.agent = {"agent_id": "brooke", "full_name": "Test Agent", "listings": [{"address": "1 Test Way", "listing_price": 100000}], "county": "TEST"}
        self.stack.enter_context(patch.object(storage, "parse_real_estate_csv", return_value=[self.agent.copy()]))
        self.write(storage.CUSTOM_AGENTS_FILE, {})
        self.write(storage.STATE_FILE, {key: {"pending_autopilot": True} for key in ["brooke", "fixer", "lot"]})
        self.write(self.fixers, [{"id": "fixer", "messages": [{"text": "test"}]}])
        self.write(self.lots, [{"id": "lot", "messages": [{"text": "test"}]}])
        self.history = [{"agent_id": key} for key in ["brooke", "fixer", "lot"]]
        self.history += [{"agent_id": "brooke", "metadata": {"desk": "LAUREN"}}]
        self.write(storage.OUTREACH_FILE, self.history)
        self.write(self.log, [{"desk": desk, "id": key} for desk, key in zip(["BROOKE", "LAUREN", "LANA"], ["brooke", "fixer", "lot"])])
        self.csv = self.root / "import.csv"
        self.csv.write_text("test import", encoding="utf-8")
        self.data_csv = self.data / "second.csv"
        self.data_csv.write_text("second import", encoding="utf-8")
        self.opt_outs = self.data / "global_opt_outs.json"
        self.write(self.opt_outs, [{"phone": "5550100000"}])
        self.opt_out_bytes = self.opt_outs.read_bytes()
        self.manager = storage.AgentDataManager()
        self.stack.enter_context(patch.object(storage, "data_manager", self.manager))
        self.stack.enter_context(patch.object(server, "data_manager", self.manager))
        self.drip = Mock(active_desk=None, _thread=None)
        self.stack.enter_context(patch.object(desk_reset, "drip_engine", self.drip))
        self.stack.enter_context(patch.object(server.cadence_scheduler, "_is_running_now", False))
        # No application lifespan: never start the real scheduler or SMS services.
        self.client = TestClient(server.app)

    def write(self, path, value):
        Path(path).write_text(json.dumps(value), encoding="utf-8")

    def read(self, path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def test_brooke_stays_empty_after_reload_and_can_be_imported_again(self):
        untouched = {path: path.read_bytes() for path in [self.fixers, self.lots, self.opt_outs]}
        response = self.client.post("/api/agents/clear")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["removed_count"], 1)
        self.manager.refresh()
        self.assertEqual(self.manager.cached_agents, {})
        self.assertFalse(self.csv.exists())
        self.assertFalse(self.data_csv.exists())
        backup = self.data / "desk_backups" / response.json()["backup_id"]
        self.assertEqual((backup / "imports" / "import.csv").read_text(), "test import")
        self.assertEqual((backup / "imports" / "data" / "second.csv").read_text(), "second import")
        self.assertEqual(self.read(backup / "records.json")[0]["agent_id"], "brooke")
        self.assertEqual(set(self.read(storage.STATE_FILE)), {"fixer", "lot"})
        self.assertEqual(len(self.read(storage.OUTREACH_FILE)), 3)
        for path, original in untouched.items():
            self.assertEqual(path.read_bytes(), original)
        self.csv.write_text("new import")
        self.manager.refresh()
        self.assertIn("brooke", self.manager.cached_agents)

    def test_lauren_and_lana_are_scoped_and_refresh_metrics(self):
        for desk, key, path, url in [
            ("LAUREN", "fixer", self.fixers, "/api/fixers/clear"),
            ("LANA", "lot", self.lots, "/api/lana/lots/clear"),
        ]:
            with self.subTest(desk=desk):
                result = self.client.post(url)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["removed_count"], 1)
                self.assertEqual(self.read(path), [])
                self.assertNotIn(key, self.read(storage.STATE_FILE))
                self.assertIn("brooke", self.manager.cached_agents)
                self.assertTrue(self.csv.exists())
                self.assertEqual(self.opt_outs.read_bytes(), self.opt_out_bytes)
                self.assertFalse(any(e.get("desk") == desk for e in self.read(self.log)))
        self.assertEqual(self.client.get("/api/lana/lots").json()["metrics"]["total_count"], 0)
        self.assertEqual(self.client.get("/api/fixers").json(), [])

    def test_stops_only_selected_queue_and_waits_for_inflight_send(self):
        self.drip.active_desk = "BROOKE"
        self.drip._thread = Mock()
        self.drip._thread.is_alive.side_effect = [True, False]
        self.assertEqual(self.client.post("/api/agents/clear").status_code, 200)
        self.drip.stop_drip.assert_called_once()
        self.drip._thread.join.assert_called_once_with(timeout=15)

    def test_busy_worker_refuses_to_delete(self):
        self.drip.active_desk = "LAUREN"
        self.drip._thread = Mock()
        self.drip._thread.is_alive.return_value = True
        before = self.fixers.read_bytes()
        self.assertEqual(self.client.post("/api/fixers/clear").status_code, 409)
        self.assertEqual(self.fixers.read_bytes(), before)

    def test_corrupt_history_refuses_to_delete(self):
        Path(storage.OUTREACH_FILE).write_text("invalid JSON")
        before = self.fixers.read_bytes()
        self.assertEqual(self.client.post("/api/fixers/clear").status_code, 500)
        self.assertEqual(self.fixers.read_bytes(), before)

    def test_write_failure_restores_csv_and_json(self):
        originals = {Path(p): Path(p).read_bytes() for p in [storage.CUSTOM_AGENTS_FILE, storage.STATE_FILE, storage.OUTREACH_FILE, self.log]}
        original_save = storage.save_json
        calls = 0

        def fail_second_write(path, value):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated failure")
            return original_save(path, value)

        with patch.object(storage, "save_json", side_effect=fail_second_write):
            self.assertEqual(self.client.post("/api/agents/clear").status_code, 500)
        self.assertTrue(self.csv.exists())
        self.assertTrue(self.data_csv.exists())
        self.assertIn("brooke", self.manager.cached_agents)
        for path, original in originals.items():
            self.assertEqual(path.read_bytes(), original)

    def test_other_desk_queue_is_left_running(self):
        self.drip.active_desk = "LANA"
        self.assertEqual(self.client.post("/api/fixers/clear").status_code, 200)
        self.drip.stop_drip.assert_not_called()


if __name__ == "__main__":
    unittest.main()
