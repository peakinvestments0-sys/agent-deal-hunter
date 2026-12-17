"""Clear one desk, preserving a local backup and the other desks."""
import json
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path

from src import storage, lauren_engine, lana_engine
from src.drip_engine import drip_engine, DRIP_LOG_FILE


desk_reset_lock = threading.RLock()

LOCKED_TEST_ADDRESSES = {"123 test lot st", "123 test fixer st"}


def is_locked_test_record(record: dict) -> bool:
    """Protect permanent desk test properties from deletion and Clear Desk."""
    if not isinstance(record, dict):
        return False
    if record.get("locked") is True:
        return True
    addr = " ".join(str(record.get("address") or "").strip().lower().split())
    return addr in LOCKED_TEST_ADDRESSES


def _read(path, default):
    # A damaged file must fail the clear, rather than erase unrelated records.
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def clear_desk(desk):
    if desk not in {"BROOKE", "LAUREN", "LANA"}:
        raise ValueError("Unknown desk")

    with desk_reset_lock:
        reset_queue = drip_engine.active_desk in {desk, "ALL"}
        if reset_queue:
            drip_engine.stop_drip()
            worker = drip_engine._thread
            if worker and worker.is_alive():
                worker.join(timeout=15)
                if worker.is_alive():
                    raise RuntimeError("An outreach message is still finishing. Please retry in a moment.")

        manager = storage.data_manager
        csv_files = []
        preserved = []
        if desk == "BROOKE":
            manager.refresh()
            records = list(manager.cached_agents.values())
            ids = {r["agent_id"] for r in records}
            updates = {Path(storage.CUSTOM_AGENTS_FILE): {}}
            for folder in {Path(storage.BASE_DIR), Path(storage.DATA_DIR)}:
                csv_files.extend(folder.glob("*.csv"))
        elif desk == "LAUREN":
            records = _read(lauren_engine.FIXERS_DATA_FILE, [])
            preserved = [r for r in records if is_locked_test_record(r)]
            removed = [r for r in records if not is_locked_test_record(r)]
            ids = {r["id"] for r in removed}
            updates = {Path(lauren_engine.FIXERS_DATA_FILE): preserved}
        else:
            records = _read(lana_engine.LOTS_DATA_FILE, [])
            preserved = [r for r in records if is_locked_test_record(r)]
            removed = [r for r in records if not is_locked_test_record(r)]
            ids = {r["id"] for r in removed}
            updates = {Path(lana_engine.LOTS_DATA_FILE): preserved}

        state = _read(storage.STATE_FILE, {})
        updates[Path(storage.STATE_FILE)] = {k: v for k, v in state.items() if k not in ids}

        def belongs_to_desk(entry):
            explicit_desk = entry.get("desk") or (entry.get("metadata") or {}).get("desk")
            if explicit_desk:
                return explicit_desk.upper() == desk
            return entry.get("agent_id") in ids

        history = _read(storage.OUTREACH_FILE, [])
        updates[Path(storage.OUTREACH_FILE)] = [e for e in history if not belongs_to_desk(e)]
        logs = _read(DRIP_LOG_FILE, [])
        updates[Path(DRIP_LOG_FILE)] = [e for e in logs if not belongs_to_desk(e)]

        backup_id = f"{datetime.now():%Y%m%d_%H%M%S}_{desk.lower()}_{uuid.uuid4().hex[:8]}"
        backup_dir = Path(storage.DATA_DIR) / "desk_backups" / backup_id
        backup_dir.mkdir(parents=True)
        (backup_dir / "records.json").write_text(json.dumps(records, indent=2), encoding="utf-8")

        # Validate every source and destination before moving any imported CSV.
        root = Path(storage.BASE_DIR).resolve()
        csv_moves = []
        for source in csv_files:
            source = source.resolve()
            source.relative_to(root)
            target = (backup_dir / "imports" / source.relative_to(root)).resolve()
            target.relative_to(backup_dir.resolve())
            csv_moves.append((source, target))

        originals = {}
        for path in updates:
            originals[path] = path.read_bytes() if path.exists() else None
            if originals[path] is not None:
                (backup_dir / path.name).write_bytes(originals[path])

        moved = []
        try:
            for source, target in csv_moves:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
                moved.append((source, target))
            for path, value in updates.items():
                storage.save_json(str(path), value)
            manager.pipeline_state = updates[Path(storage.STATE_FILE)]
            if desk == "BROOKE":
                manager.cached_agents.clear()
        except Exception:
            for source, target in reversed(moved):
                shutil.move(str(target), str(source))
            for path, content in originals.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            manager.refresh()
            raise

        if reset_queue:
            drip_engine.status = "IDLE"
            drip_engine.active_desk = None
            drip_engine.total_queued = 0
            drip_engine.sent_count = 0
            drip_engine.failed_count = 0
            drip_engine.last_sent_message = None
            drip_engine.last_error = None
            drip_engine.next_send_time = None

        removed_count = len(records) - len(preserved)
        return {
            "status": "success", "desk": desk, "count": len(preserved),
            "removed_count": removed_count, "backup_id": backup_id,
            "message": f"{desk.title()}'s desk cleared ({len(preserved)} locked test property preserved). A local backup was saved." if preserved else f"{desk.title()}'s desk cleared. A local backup was saved.",
        }
