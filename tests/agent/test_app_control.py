"""App rules, safe enforcement, and real termination of disposable sleeping processes."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import psutil

from agent.ogk_agent.app_control.controller import AppController, HashCache, find_app_rule
from agent.ogk_agent.app_control import windows_process
from agent.ogk_agent.service import console
from agent.ogk_agent.storage.event_queue import EventQueue
from contracts.app_rules import parse_app_rules


TEMP_ROOT = Path(r"C:\Users\DELL\AppData\Local\Temp")


def raw_rule(*, digest=None, name=None):
    return {"rule_id": "lab-rule", "sha256": digest, "process_name": name, "set_by": "parent:1"}


@contextmanager
def sleeping_lab(name="ogk-lab.exe"):
    with tempfile.TemporaryDirectory(prefix="ogk-app-lab-", dir=TEMP_ROOT) as folder:
        root = Path(folder)
        original = Path(sys.executable).parent
        exe = root / name
        shutil.copy2(sys.executable, exe)
        for library in ("python312.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            if (original / library).exists():
                shutil.copy2(original / library, root / library)
        env = {**os.environ, "PYTHONHOME": str(original)}
        child = subprocess.Popen([str(exe), "-S", "-c", "import time; time.sleep(60)"], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            process = psutil.Process(child.pid)
            yield exe, process, child
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
            if child.stderr is not None:
                child.stderr.close()


class AppControlTests(unittest.TestCase):
    def test_budget_foreground_native_identity_session_and_group_enforcement(self):
        import win32ts
        from contracts.app_budget import parse_budgets

        with sleeping_lab("t16-game.exe") as (exe, proc, child):
            digest = hashlib.sha256(exe.read_bytes()).hexdigest()
            _, rules = parse_budgets([
                {"group_id": "game", "limit_minutes": 1, "apps": [{"sha256": digest}]},
                {"group_id": "study", "limit_minutes": None, "apps": [{"process_name": exe.name}]},
            ])
            session = win32ts.ProcessIdToSessionId(proc.pid)
            sample = {"pid": proc.pid, "created_at": proc.create_time()}
            controller = AppController(target_session=session)
            self.assertEqual(controller.foreground_group(sample, rules), "game")
            for invalid in (None, {}, dict(sample, created_at=0), dict(sample, pid=True)):
                self.assertIsNone(controller.foreground_group(invalid, rules))
            service = AppController()
            service.bind_budget_session(session + 1)
            self.assertIsNone(service.foreground_group(sample, rules))
            service.bind_budget_session(session)
            self.assertEqual(service.foreground_group(sample, rules), "game")
            self.assertIsNone(AppController(target_session=session + 1).foreground_group(sample, rules))
            self.assertIsNone(AppController(target_user="other").foreground_group(sample, rules))
            controller.set_rules([raw_rule(name=exe.name),
                                  dict(raw_rule(digest=digest), rule_id="by-hash", action="allow")])
            controller.set_budget(rules, frozenset({"study"}))
            controller.scan_once([proc])
            self.assertIsNone(child.poll())
            controller.set_budget(rules, frozenset({"game"}))
            controller.scan_once([proc])
            self.assertEqual(child.wait(timeout=3), 1)
            self.assertEqual(controller.status()["last_event"]["blocked_reason"], "app_budget_exhausted")

    def test_contract_and_hash_priority_over_descriptive_name(self):
        rules = parse_app_rules([raw_rule(digest="a" * 64, name="old.exe")])
        self.assertEqual(find_app_rule("renamed.exe", "a" * 64, rules), rules[0])
        self.assertIsNone(find_app_rule("old.exe", "b" * 64, rules))
        self.assertIsNone(find_app_rule("old.exe", None, rules))
        names = parse_app_rules([raw_rule(name="GAME.EXE")])
        self.assertIsNotNone(find_app_rule("game.exe", None, names))
        self.assertIsNone(find_app_rule("mygame.exe", None, names))
        self.assertEqual(names[0].action, "block")
        allowed = dict(raw_rule(name="GAME.EXE"), action="allow", rule_id="allowed")
        rules = parse_app_rules([allowed, raw_rule(digest="b" * 64)])
        self.assertEqual(find_app_rule("game.exe", "b" * 64, rules).action, "block")
        self.assertEqual(find_app_rule("game.exe", "a" * 64, rules).action, "allow")
        for bad in ([allowed, raw_rule(name="game.exe")], [dict(allowed, action="skip")]):
            with self.assertRaises(ValueError):
                parse_app_rules(bad)
        for invalid in (None, {}, [raw_rule()], [raw_rule(digest="bad")],
                        [raw_rule(name="folder/game.exe")], [raw_rule(name="*.exe")],
                        [raw_rule(name="game.exe"), raw_rule(name="other.exe")]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_app_rules(invalid)

    def test_cache_hit_invalidation_and_bounded_size(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-cache-") as folder:
            path = Path(folder) / "one.exe"
            path.write_bytes(b"one")
            cache = HashCache(capacity=1)
            expected = hashlib.sha256(b"one").hexdigest()
            self.assertEqual(cache.digest(path)[0], expected)
            with patch.object(Path, "open", side_effect=AssertionError("Cache hit must not re-read")):
                self.assertEqual(cache.digest(path)[0], expected)
            path.write_bytes(b"different content")
            self.assertNotEqual(cache.digest(path)[0], expected)
            self.assertEqual(len(cache._entries), 1)

    def test_cache_rejects_file_changed_during_hash(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-cache-") as folder:
            path = Path(folder) / "one.exe"
            path.write_bytes(b"one")
            with patch("agent.ogk_agent.app_control.controller.file_stamp",
                       side_effect=[(1, 2, 3, 4, 5), (1, 2, 4, 4, 5)]), self.assertRaises(OSError):
                HashCache().digest(path)

    def test_safe_skips_denied_access_and_rule_removal(self):
        terminate = Mock(return_value="terminated")
        controller = AppController(terminate=terminate)
        controller.set_rules([raw_rule(name="game.exe")])
        own = psutil.Process()
        controller.scan_once([own])
        denied = Mock(spec=psutil.Process)
        denied.pid = 99999
        denied.name.side_effect = psutil.AccessDenied(99999)
        gone = Mock(spec=psutil.Process)
        gone.pid = 99998
        gone.name.side_effect = psutil.NoSuchProcess(99998)
        controller.scan_once([denied, gone])
        terminate.assert_not_called()
        self.assertEqual(controller.status()["errors"], 1)
        controller.set_rules([])
        controller.scan_once([denied])
        self.assertEqual(denied.name.call_count, 1)

    def test_native_critical_guard_prevents_termination(self):
        def mark_critical(handle, pointer):
            ctypes.cast(pointer, ctypes.POINTER(wintypes.BOOL)).contents.value = True
            return True
        with patch.object(windows_process.kernel32, "OpenProcess", return_value=123), \
             patch.object(windows_process.kernel32, "IsProcessCritical", side_effect=mark_critical), \
             patch.object(windows_process.kernel32, "CloseHandle") as close, \
             patch.object(windows_process.kernel32, "TerminateProcess") as terminate:
            result = windows_process.terminate_verified(windows_process.ProcessIdentity(999, 0.0, Path("x.exe")))
        self.assertEqual(result, "protected")
        terminate.assert_not_called()
        close.assert_called_once_with(123)

    def test_real_hash_block_survives_executable_rename_and_reaches_ipc(self):
        with sleeping_lab("renamed-ogk.exe") as (exe, process, child), \
             tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-events-") as events_folder:
            queue = EventQueue(Path(events_folder) / "agent.db", 11, 5)
            controller = AppController(on_blocked=console.record_app_event)
            controller.set_rules([raw_rule(digest=hashlib.sha256(exe.read_bytes()).hexdigest(), name="original.exe")],
                                 policy_id="p5", policy_version=1)
            with patch.object(console, "event_queue", queue):
                controller.scan_once([process])
            self.assertEqual(child.wait(timeout=3), 1)
            self.assertEqual([r.event["subject"] for r in queue.read_pending()], ["renamed-ogk.exe"])
            self.assertEqual(queue.read_pending()[0].event["policy_id"], "p5")
            event = controller.status()["last_event"]
            assert event is not None
            self.assertEqual(event["matched_by"], "sha256")
            self.assertEqual(event["outcome"], "terminated")
            with tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-state-") as folder:
                console.initialize_state(Path(folder))
                with patch.object(console, "app_controller", controller):
                    status = console.build_status_data()
            self.assertEqual(status["app_control"]["last_event"]["rule_id"], "lab-rule")
            self.assertEqual(status["app_control"]["last_event"]["set_by"], "parent:1")
            self.assertEqual(status["app_control"]["last_event"]["blocked_reason"], "app_blacklist")

    def test_event_precedes_action_and_deduplicates_failed_block_after_restart(self):
        with sleeping_lab() as (_, process, child), \
             tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-events-") as folder:
            queue = EventQueue(Path(folder) / "agent.db", 11, 5)

            def deny(identity):
                self.assertEqual(len(queue.read_pending()), 1)  # Durable before OS termination.
                return "access_denied"

            for _ in range(2):
                controller = AppController(terminate=deny, on_blocked=console.record_app_event)
                controller.set_rules([raw_rule(name="ogk-lab.exe")], policy_id="p5", policy_version=1)
                with patch.object(console, "event_queue", EventQueue(queue.path, 11, 5)):
                    controller.scan_once([process])
                    controller.scan_once([process])
            self.assertIsNone(child.poll())
            self.assertEqual(len(queue.read_pending()), 1)
            with patch.object(console, "event_queue", queue), \
                 patch("agent.ogk_agent.storage.event_queue.sqlite3.connect", side_effect=sqlite3.OperationalError("full")):
                terminate = Mock()
                controller = AppController(terminate=terminate, on_blocked=console.record_app_event)
                controller.set_rules([raw_rule(name="ogk-lab.exe")], policy_id="p5", policy_version=2)
                with self.assertRaises(sqlite3.OperationalError):
                    controller.scan_once([process])
                terminate.assert_not_called()

    def test_real_name_block_and_unmatched_process_is_allowed(self):
        with sleeping_lab() as (_, process, child):
            controller = AppController()
            controller.set_rules([raw_rule(name="other.exe")])
            controller.scan_once([process])
            self.assertIsNone(child.poll())
            controller.set_rules([raw_rule(name="OGK-LAB.EXE")])
            controller.scan_once([process])
            self.assertEqual(child.wait(timeout=3), 1)

    def test_lifecycle_uses_same_scan_without_rules_and_restart_baselines(self):
        with sleeping_lab() as (_, process, child), \
             tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-events-") as folder:
            queue = EventQueue(Path(folder) / "agent.db", 11, 5)
            controller = AppController(on_lifecycle=console.record_app_lifecycle)
            with patch.object(console, "event_queue", queue):
                controller.scan_once([])
                controller.scan_once([process])
                controller.scan_once([process])
                self.assertIsNone(child.poll())
                child.terminate()
                child.wait(timeout=3)
                controller.scan_once([])
                controller.scan_once([])
                with sleeping_lab() as (_, already_running, _):
                    restarted = AppController(on_lifecycle=console.record_app_lifecycle)
                    restarted.scan_once([already_running])
                    restarted.scan_once([])
            records = [record.event for record in queue.read_pending()]
            self.assertEqual([event["type"] for event in records], ["app_start", "app_stop"])
            self.assertEqual({event["subject"] for event in records}, {"ogk-lab.exe"})

    def test_pid_reuse_and_inaccessible_process_do_not_create_false_stop(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-events-") as folder:
            exe = Path(folder) / "lab.exe"
            exe.touch()
            queue = EventQueue(Path(folder) / "agent.db", 11, 5)
            controller = AppController(on_lifecycle=console.record_app_lifecycle)
            process = Mock(pid=900001)
            process.name.return_value = "lab.exe"
            process.exe.return_value = str(exe)
            process.username.return_value = psutil.Process().username()
            process.create_time.return_value = 100.0
            process.is_running.return_value = True
            with patch.object(console, "event_queue", queue):
                controller.scan_once([])
                controller.scan_once([process])
                process.create_time.side_effect = psutil.AccessDenied(process.pid)
                controller.scan_once([process])
                self.assertEqual(len(queue.read_pending()), 1)
                process.create_time.side_effect = None
                process.create_time.return_value = 105.0
                controller.scan_once([process])
                controller.scan_once([])
            self.assertEqual([r.event["type"] for r in queue.read_pending()],
                             ["app_start", "app_stop", "app_start", "app_stop"])

    def test_terminate_denied_is_reported_without_crashing(self):
        with sleeping_lab() as (_, process, child):
            controller = AppController(terminate=Mock(side_effect=PermissionError("denied")))
            controller.set_rules([raw_rule(name="ogk-lab.exe")])
            controller.scan_once([process])
            self.assertIsNone(child.poll())
            event = controller.status()["last_event"]
            assert event is not None
            self.assertEqual(event["outcome"], "access_denied")

    def test_native_rejects_stale_process_identity(self):
        with sleeping_lab() as (exe, process, child):
            wrong = windows_process.ProcessIdentity(process.pid, process.create_time() + 10.0, exe.resolve())
            self.assertEqual(windows_process.terminate_verified(wrong), "identity_changed")
            self.assertIsNone(child.poll())

    def test_system_directory_other_user_and_removed_rule_are_protected(self):
        terminate = Mock(return_value="terminated")
        controller = AppController(terminate=terminate)
        controller.set_rules([raw_rule(name="game.exe")])
        fake = Mock(spec=psutil.Process)
        fake.pid, fake.name.return_value = 99999, "game.exe"
        fake.exe.return_value = str(Path(os.environ["SystemRoot"]) / "System32/kernel32.dll")
        controller.scan_once([fake])
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT, prefix="ogk-app-protected-") as folder:
            exe = Path(folder) / "game.exe"
            exe.write_bytes(b"lab")
            fake.exe.return_value = str(exe)
            fake.username.return_value = "other-account"
            controller.scan_once([fake])
            fake.username.return_value = psutil.Process().username()
            fake.create_time.return_value = 1.0
            controller.set_rules([raw_rule(digest=hashlib.sha256(b"lab").hexdigest())])
            def remove_rule(path):
                controller.set_rules([])
                from agent.ogk_agent.app_control.controller import file_stamp
                return hashlib.sha256(b"lab").hexdigest(), file_stamp(path)
            with patch.object(controller._cache, "digest", side_effect=remove_rule):
                controller.scan_once([fake])
        terminate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
