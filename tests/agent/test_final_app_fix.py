"""Final app hotfix: deterministic discovery, bounded work, delivery and allow."""
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent.ogk_agent.app_control.controller import AppController, HashCache
from agent.ogk_agent.service import console


def process(path, pid):
    p = Mock()
    p.pid = pid
    p.name.return_value = path.name
    p.exe.return_value = str(path)
    p.create_time.return_value = 200.0
    p.username.return_value = "LAB\\Child"
    p.is_running.return_value = True
    return p


class FinalAppFixTests(unittest.TestCase):
    def test_real_windows_clones_block_both_then_allow_both_and_clear_ipc(self):
        # Disposable CPython executables named mines/alias, not the real Mines GUI.
        from tests.agent.test_app_control import sleeping_lab
        with sleeping_lab("mines.exe") as (original, p1, child1), sleeping_lab("study puzzle.exe") as (_, p2, child2):
            digest = hashlib.sha256(original.read_bytes()).hexdigest()
            ctl = AppController(on_lifecycle=lambda *a: True)
            ctl.scan_once([p1, p2])
            apps = ctl.consume_dirty_detected_apps()
            self.assertEqual([a["sha256"] for a in apps], [digest, digest])
            rule = {"sha256": digest, "process_name": "mines.exe", "action": "block", "rule_id": "real-mines", "set_by": "parent:1"}
            ctl.set_rules([rule]); ctl.scan_once([p1, p2])
            self.assertIsNotNone(child1.poll()); self.assertIsNotNone(child2.poll())
        with sleeping_lab("mines.exe") as (_, p1, child1), sleeping_lab("study puzzle.exe") as (_, p2, child2), tempfile.TemporaryDirectory() as td:
            ctl.set_rules([{**rule, "action": "allow"}]); ctl.scan_once([p1, p2])
            self.assertIsNone(child1.poll()); self.assertIsNone(child2.poll())
            self.assertIsNone(ctl.status()["last_event"])
            console.initialize_state(Path(td))
            with patch.object(console, "app_controller", ctl), patch.object(console, "time_status", {"state": "allowed", "blocked_reason": None}):
                self.assertIsNone(console.build_status_data()["last_block"])

    def test_startup_hashes_mines_and_alias_in_first_scan_and_keeps_canonical_order(self):
        with tempfile.TemporaryDirectory() as td:
            ctl = AppController(target_user="LAB\\Child", on_lifecycle=lambda *a: True)
            paths = [Path(td) / f"app{i}.exe" for i in range(10)]
            paths += [Path(td) / "mines.exe", Path(td) / "study puzzle.exe"]
            for i, path in enumerate(paths):
                path.write_bytes(b"mines" if i >= 10 else f"other-{i}".encode())
            ctl.scan_once([process(p, 50000+i) for i, p in enumerate(paths)])
            apps = ctl.consume_dirty_detected_apps()
            self.assertEqual([a["process_name"] for a in apps], [p.name for p in paths])
            self.assertTrue(all(a["sha256"] for a in apps))
            self.assertEqual(apps[-1]["sha256"], apps[-2]["sha256"])
            self.assertEqual(ctl._canonical_by_sha256[apps[-1]["sha256"]][0], "mines.exe")

    def test_failed_hashes_are_bounded_and_retry_does_not_starve_later_apps(self):
        with tempfile.TemporaryDirectory() as td:
            paths = [Path(td) / f"app{i}.exe" for i in range(14)]
            for p in paths:
                p.write_bytes(b"app")
            ctl = AppController(target_user="LAB\\Child", on_lifecycle=lambda *a: True)
            procs = [process(p, 50000+i) for i, p in enumerate(paths)]
            with patch.object(ctl._cache, "digest", side_effect=OSError("unreadable")) as digest:
                ctl.scan_once(procs)
                self.assertEqual(digest.call_count, 12)
                ctl.scan_once(procs)
                self.assertEqual(digest.call_count, 14)

    def test_hash_cache_revalidates_content_and_allow_clears_tray_event(self):
        with tempfile.TemporaryDirectory() as td:
            orig, alias, paint = [Path(td) / s for s in ("mines.exe", "renamed.exe", "mspaint.exe")]
            orig.write_bytes(b"mines"); alias.write_bytes(b"mines"); paint.write_bytes(b"paint")
            cache = HashCache()
            digest = cache.digest(orig)[0]
            self.assertEqual(digest, cache.digest(alias)[0])
            orig.write_bytes(b"different-content")
            self.assertNotEqual(digest, cache.digest(orig)[0])
            orig.write_bytes(b"mines")
            killed = []
            ctl = AppController(target_user="LAB\\Child", terminate=lambda p: killed.append(p.pid) or "terminated")
            mines_rule = {"sha256": digest, "process_name": "mines.exe", "action": "block", "rule_id": "mines", "set_by": "parent:1"}
            paint_rule = {"process_name": "mspaint.exe", "action": "block", "rule_id": "paint", "set_by": "parent:1"}
            procs = [process(orig, 51001), process(alias, 51002), process(paint, 51003)]
            ctl.set_rules([mines_rule, paint_rule]); ctl.scan_once(procs[:2])
            self.assertEqual(killed, [51001, 51002])
            ctl.set_rules([{**mines_rule, "action": "allow"}, paint_rule])
            self.assertIsNone(ctl.status()["last_event"])
            ctl.scan_once(procs)
            self.assertEqual(killed, [51001, 51002, 51003])
            ctl.set_rules([{**mines_rule, "action": "allow"}, {**paint_rule, "action": "allow"}])
            self.assertIsNone(ctl.status()["last_event"])
            ctl.scan_once(procs)
            self.assertEqual(killed, [51001, 51002, 51003])

    def test_sync_drains_more_than_100_apps_without_dropping_tail(self):
        ctl = AppController(target_user="LAB\\Child")
        for i in range(150):
            ctl._record_detected_app(f"app{i}.exe", f"App {i}", hashlib.sha256(str(i).encode()).hexdigest())
        device = Mock()
        with patch.object(console, "app_controller", ctl), patch.object(console, "stop_event") as stop:
            stop.is_set.return_value = False
            console.sync_detected_apps(device); console.sync_detected_apps(device)
        batches = [call.kwargs["payload"]["apps"] for call in device.request.call_args_list]
        self.assertEqual([len(b) for b in batches], [100, 50])
        self.assertEqual(len({a["process_name"] for batch in batches for a in batch}), 150)

    def test_discovery_sync_is_independent_of_heartbeat(self):
        device = Mock()
        with patch.object(console, "sync_detected_apps") as sync, patch.object(console, "stop_event") as stop:
            stop.is_set.return_value = False
            stop.wait.side_effect = [False, True]
            console.run_detected_app_sync(device)
            self.assertEqual(sync.call_count, 2)
            self.assertEqual([c.args for c in stop.wait.call_args_list], [(2.0,), (2.0,)])

    def test_fresh_observations_republish_after_purge_without_replaying_old_inventory(self):
        ctl = AppController(target_user="LAB\\Child")
        digest = "c" * 64
        ctl._record_detected_app("mines.exe", "Mines", digest)
        self.assertEqual(len(ctl.consume_dirty_detected_apps()), 1)
        ctl._record_detected_app("mines.exe", "Mines", digest)
        self.assertEqual(ctl.consume_dirty_detected_apps(), [])
        ctl._detected_apps[("mines.exe", digest)]["last_seen_at"] = (datetime.now(timezone.utc)-timedelta(seconds=11)).isoformat()
        ctl._record_detected_app("mines.exe", "Mines", digest)
        self.assertEqual(len(ctl.consume_dirty_detected_apps()), 1)


if __name__ == "__main__":
    unittest.main()
