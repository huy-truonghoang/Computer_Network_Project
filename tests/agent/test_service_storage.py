import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import win32security

from agent.ogk_agent.ipc.security import get_process_user_sid
from agent.ogk_agent.network.command_processor import CommandProcessor
from agent.ogk_agent.network.device_client import PAIRING_FILE, DeviceClient, _save_pairing
from agent.ogk_agent.policy.expiry import PolicyConfirmation
from agent.ogk_agent.service.config import load_service_config, service_config_path
from agent.ogk_agent.service import storage_location as storage
from agent.ogk_agent.storage.counter_store import CounterStore
from agent.ogk_agent.storage.event_queue import EventQueue


class ServiceStorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.legacy = self.root / "legacy"
        self.legacy.mkdir()
        self.destination = self.root / "OpenGuardKids"
        self.config = {"allowed_user_sid": get_process_user_sid()}

    def test_default_and_explicit_dev_paths(self):
        self.destination.mkdir()
        config_path = self.destination / storage.CONFIG_NAME
        config_path.write_text(json.dumps({**self.config, "dns": {"enabled": False}}), encoding="utf-8")
        with patch.dict(os.environ, {"ProgramData": str(self.root), "OGK_SERVICE_CONFIG": ""}), \
             patch("agent.ogk_agent.service.config.validate_managed_config") as validate:
            self.assertEqual(service_config_path(), config_path)
            actual = load_service_config()
            validate.assert_called_once_with(config_path)
            self.assertEqual(actual["data_dir"], self.destination)
            self.assertEqual(actual["dns"].backup_dir, self.destination / "dns-runtime")
            override = self.root / "dev.json"
            override.write_text(json.dumps({**self.config, "data_dir": str(self.legacy)}), encoding="utf-8")
            with patch.dict(os.environ, {"OGK_SERVICE_CONFIG": str(override)}):
                self.assertEqual(load_service_config()["data_dir"], self.legacy)
            validate.assert_called_once()

    def test_managed_acl_requires_only_system_and_admin(self):
        self.destination.mkdir()
        descriptor = storage._storage_security().SECURITY_DESCRIPTOR
        with patch.object(win32security, "GetNamedSecurityInfo", return_value=descriptor):
            storage.validate_managed_storage(self.destination)
        insecure = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FW;;;BU)", 1,
        )
        with patch.object(win32security, "GetNamedSecurityInfo", return_value=insecure):
            with self.assertRaises(PermissionError):
                storage.validate_managed_storage(self.destination)

    def test_migration_preserves_dpapi_quota_expiry_t07_and_wal(self):
        pairing = {"origin": "https://parent.example", "child_id": 5, "device_id": 2,
                   "access_token": "test", "refresh_token": "test", "command_key": "ab" * 32}
        _save_pairing(self.legacy / PAIRING_FILE, pairing)
        (self.legacy / "device-fingerprint").write_text("fixture", encoding="utf-8")
        key = b"test-policy-key"
        device = DeviceClient.load(self.legacy, key)
        assert device is not None
        relative = Path("enrolled") / device.storage_scope / "agent.db"
        store = CounterStore(self.legacy / relative)
        day = date(2026, 12, 7)
        confirmation = PolicyConfirmation(1000, 1100, True)
        store.save(day, 23.0, {"deadline_unix": 1200.0, "remaining_seconds": 5.0}, 600.0)
        store.save_policy({"version": 8}, confirmation=confirmation)
        CommandProcessor(store.db_path, device.device_id, b"x" * 32, lambda *_: {})
        events = EventQueue(store.db_path, device.device_id, device.child_id)
        queued = events.prepare("blocked_app", "lab.exe", policy_id=None)
        events.record_once(queued, "lab-process-rule")
        backup_dir = self.legacy / "dns-runtime"
        backup_dir.mkdir()
        (backup_dir / "dns-backup-fixture.json").write_text("[]", encoding="utf-8")
        self.destination.mkdir()
        with closing(sqlite3.connect(store.db_path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO command_results VALUES (2, 12, 'p', NULL, '{}')")
            db.execute("INSERT INTO emergency_state VALUES (1, 1, ?, 120.0, 0)", (day.isoformat(),))
            db.commit()
            wal = store.db_path.with_name("agent.db-wal")
            self.assertGreater(wal.stat().st_size, 0)
            original = {p: p.read_bytes() for p in (store.db_path, wal, self.legacy / PAIRING_FILE)}
            storage.copy_legacy_storage(self.legacy, self.destination)
            self.assertEqual({p: p.read_bytes() for p in original}, original)
        migrated = DeviceClient.load(self.destination, key)
        assert migrated is not None
        self.assertEqual(migrated.storage_scope, device.storage_scope)
        self.assertEqual(migrated.command_key, device.command_key)
        replica = CounterStore(self.destination / relative)
        migrated_events = EventQueue(replica.db_path, device.device_id, device.child_id)
        self.assertEqual(migrated_events.read_pending(), [queued])
        self.assertFalse(migrated_events.record_once(queued, "lab-process-rule"))
        self.assertEqual(replica.load(), store.load())
        self.assertEqual(replica.load_policy_confirmation(), confirmation)
        self.assertEqual(replica.load_policy(), {"version": 8})
        self.assertEqual(replica.load_emergency_state(day), store.load_emergency_state(day))
        with closing(sqlite3.connect(replica.db_path)) as db:
            self.assertEqual(db.execute("SELECT command_id FROM command_results").fetchall(), [(12,)])
        self.assertTrue((self.destination / "dns-runtime" / "dns-backup-fixture.json").is_file())

    def test_failed_migration_never_publishes_destination(self):
        (self.legacy / "broken.db").write_bytes(b"not sqlite")
        with patch.object(storage, "require_service_stopped"), \
             patch.object(storage.win32file, "CreateDirectory", side_effect=lambda path, _: Path(path).mkdir()), \
             patch.object(storage, "validate_managed_storage"):
            with self.assertRaises(sqlite3.DatabaseError):
                storage.provision_managed_storage(self.destination, self.config, legacy=self.legacy)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.root.iterdir()), [self.legacy])
        self.assertEqual((self.legacy / "broken.db").read_bytes(), b"not sqlite")

    def test_active_dns_and_existing_destination_are_refused(self):
        (self.legacy / "active.json").write_text("{}", encoding="utf-8")
        self.destination.mkdir()
        with self.assertRaisesRegex(RuntimeError, "active DNS"):
            storage.copy_legacy_storage(self.legacy, self.destination)
        with self.assertRaises(FileExistsError):
            storage.provision_managed_storage(self.destination, self.config, legacy=self.legacy)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_prepared_tree_publishes_config_and_data_together(self):
        (self.legacy / "device-fingerprint").write_text("original", encoding="utf-8")
        with patch.object(storage, "require_service_stopped") as stopped, \
             patch.object(storage.win32file, "CreateDirectory", side_effect=lambda path, _: Path(path).mkdir()), \
             patch.object(storage, "validate_managed_storage"), patch.object(storage, "protect_config_file"), \
             patch.object(storage, "_set_admin_owner"), patch.object(storage, "validate_cache_tree") as check_tree:
            storage.provision_managed_storage(self.destination, self.config, legacy=self.legacy)
        check_tree.assert_called_once()
        self.assertEqual(stopped.call_count, 2)
        self.assertEqual(json.loads((self.destination / storage.CONFIG_NAME).read_text(encoding="utf-8")), self.config)
        self.assertEqual((self.destination / "device-fingerprint").read_text(), "original")
        self.assertEqual((self.legacy / "device-fingerprint").read_text(), "original")
        self.assertEqual(set(self.root.iterdir()), {self.legacy, self.destination})

    def test_dpapi_roundtrip_and_tamper(self):
        token = os.urandom(24).hex()
        path = self.legacy / PAIRING_FILE
        _save_pairing(path, {"origin": "https://localhost", "device_id": 3, "child_id": 2,
                             "access_token": token, "refresh_token": os.urandom(24).hex()})
        blob = path.read_bytes()
        self.assertNotIn(token.encode(), blob)
        self.assertEqual(DeviceClient.load(self.legacy, b"test").get_access_token(), token)
        path.write_bytes(blob[:-8])
        with self.assertRaises(ValueError):
            DeviceClient.load(self.legacy, b"test")

    def test_native_acl_creation_when_elevated(self):
        if not win32security.CheckTokenMembership(None, win32security.ConvertStringSidToSid(storage.ADMIN_SID)):
            self.skipTest("Native ProgramData ACL provisioning requires an elevated administrator")
        storage.provision_managed_storage(self.destination, self.config)
        storage.validate_managed_config(self.destination / storage.CONFIG_NAME)
        nested = self.destination / "dns-runtime"
        nested.mkdir()
        cache = nested / "test.db"
        cache.write_bytes(b"fixture")
        storage._set_admin_owner(nested)
        storage._set_admin_owner(cache)
        storage.validate_cache_tree(self.destination)
        os.link(cache, self.destination / "alias.db")
        with self.assertRaisesRegex(ValueError, "hard-linked"):
            storage.validate_cache_tree(self.destination)
