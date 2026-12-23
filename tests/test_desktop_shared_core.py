"""Issue #14: desktop composition root on the shared core, legacy data upgrade and migration package.

Covers:
- the ctypes FFI bridge to ``mixfleet_core.dll`` (``mixfleet.adapters.core_ffi``);
- ``AppCore`` assembled through the desktop composition root (shared core + port adapters);
- the one-shot v0 -> v1 startup upgrade of old user data (tasks, accounts, local sau
  cookie bindings, login map and legacy ``sau_*`` settings all survive, no manual setup);
- the migration package export / inspect / import round-trip.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from helpers import ROOT  # noqa: F401  (adds repo root to sys.path)

from mixfleet import ports
from mixfleet.adapters import core_ffi
from mixfleet.composition import (
    SETTINGS_BACKUP_FILE,
    STATE_BACKUP_FILE,
    DesktopComposition,
    build_desktop_composition,
    upgrade_legacy_data_dir,
)
from mixfleet.config import Settings
from mixfleet.contracts.migration import SETTINGS_V1_KEYS
from mixfleet.core import AppCore
from mixfleet.errors import ApiError


def legacy_state(data_dir: Path) -> dict:
    """A realistic pre-#14 (v0) desktop state.json: no schema_version, adapter-private fields."""
    return {
        "version": 1,
        "mix_tasks": [
            {
                "id": "mix_old",
                "name": "老任务",
                "created_at": "2026-01-01T10:00:00+08:00",
                "status": "completed",
                "progress": 1.0,
                "output_dir": str(data_dir / "output" / "mix_old"),
                "items": [
                    {
                        "index": 1,
                        "filename": "a.mp4",
                        "title": "旧标题",
                        "status": "success",
                        "progress": 1.0,
                        "output_path": str(data_dir / "output" / "mix_old" / "a.mp4"),
                        "duration": 1.2,
                        "width": 480,
                        "height": 854,
                        "size": 4096,
                        "has_audio": True,
                        "log_tail": ["日志一行"],
                        "error": "",
                        "hint": "",
                    }
                ],
            }
        ],
        "publish_tasks": [
            {
                "id": "pub_old",
                "created_at": "2026-01-01T11:00:00+08:00",
                "status": "completed",
                "video_task_id": "mix_old",
                "video_index": 1,
                "items": [
                    {
                        "id": "rc_old",
                        "platform": "douyin",
                        "account_id": "acc_old",
                        "alias": "主号",
                        "status": "success",
                        "message": "已发布",
                        "sau_account": "1-65a4",
                        "log_tail": ["尾巴"],
                    }
                ],
            }
        ],
        "accounts": [
            {"id": "acc_old", "platform": "douyin", "alias": "主号", "status": "valid", "sau_account": "1-65a4", "checking": False}
        ],
        "templates": [{"id": "tpl_old", "name": "旧模板", "config": {"fonts": [{"name": "标题", "size": 40}]}}],
        "previews": [],
        "login": {"acc_old": {"status": "idle", "qr_path": "", "qr_found": False, "log_tail": ["l"]}},
    }


def legacy_settings() -> dict:
    return {
        "sau_command": "python -m sau",
        "sau_dir": "D:/tools/sau",
        "sau_cookies_dir": "D:/tools/sau/cookies",
        "min_interval_minutes": 9,
        "max_per_account_per_day": 7,
    }


def make_v0_data_dir(tmp: Path) -> Path:
    data_dir = tmp / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "state.json").write_text(json.dumps(legacy_state(data_dir), ensure_ascii=False), encoding="utf-8")
    (data_dir / "settings.json").write_text(json.dumps(legacy_settings(), ensure_ascii=False), encoding="utf-8")
    return data_dir


class SharedCoreFfiTests(unittest.TestCase):
    def test_bundled_core_dll_is_resolved_and_cached(self):
        dll = core_ffi.resolve_core_dll()
        self.assertTrue(dll.is_file(), dll)
        self.assertIn("mixfleet_core", dll.name)
        core = core_ffi.get_core()
        self.assertIs(core, core_ffi.get_core())

    def test_version_op_identifies_shared_core(self):
        core = core_ffi.get_core()
        result = core.call("version")
        self.assertEqual(result.get("name"), "mixfleet-core")
        self.assertEqual(result.get("contract_version"), 1)
        info = core.info()
        self.assertEqual(info["name"], "mixfleet-core")
        self.assertTrue(info["version"])
        self.assertTrue(info["path"].lower().endswith((".dll", ".dylib", ".so")))

    def test_unknown_op_raises_structured_error(self):
        with self.assertRaises(core_ffi.CoreCallError) as ctx:
            core_ffi.call_core("no.such.op", {})
        self.assertEqual(ctx.exception.code, "unknown_op")
        self.assertTrue(ctx.exception.message)

    def test_validation_error_code_is_preserved(self):
        with self.assertRaises(core_ffi.CoreCallError) as ctx:
            core_ffi.call_core("plan.normalize", {"config": "not-an-object", "bad": True})
        self.assertIn(ctx.exception.code, ("validation_error", "internal_error"))
        self.assertTrue(ctx.exception.message)

    def test_requested_dll_override_is_honoured(self):
        dll = core_ffi.resolve_core_dll()
        self.assertEqual(Path(dll), core_ffi.resolve_core_dll(explicit=dll))
        with self.assertRaises(core_ffi.CoreUnavailable):
            core_ffi.resolve_core_dll(explicit=ROOT / "definitely-missing-core.dll")


class DesktopCompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_comp_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_build_composition_wires_shared_core_and_port_adapters(self):
        comp = build_desktop_composition(root=ROOT, data_dir=self.tmp)
        self.assertIsInstance(comp, DesktopComposition)
        self.assertIs(comp.core, core_ffi.get_core(ROOT))
        self.assertEqual(comp.core_info()["name"], "mixfleet-core")
        self.assertIsInstance(comp.clock, ports.ClockPort)
        self.assertIsInstance(comp.storage, ports.StoragePort)
        self.assertIsInstance(comp.settings_store, ports.SettingsStorePort)
        self.assertIsInstance(comp.folder_opener, ports.FolderOpenerPort)
        self.assertIsInstance(comp.notifier, ports.NotifierPort)
        self.assertIsInstance(comp.font_locator, ports.FontLocatorPort)
        self.assertIsInstance(comp.renderer, ports.RenderPort)
        self.assertIsInstance(comp.publish_engine(runtime=None), ports.PublishEnginePort)
        self.assertIn("ffmpeg_cli", comp.adapters_registry)

    def test_appcore_runs_on_the_shared_core(self):
        core = AppCore(data_dir=self.tmp, start_worker=False)
        self.addCleanup(core.shutdown)
        info = core.core_info()
        self.assertEqual(info["name"], "mixfleet-core")
        self.assertEqual(info["contract_version"], 1)
        shared = core.composition.core
        self.assertIs(shared, core_ffi.get_core(ROOT))
        before = shared.total_calls
        updated = core.update_settings({"min_interval_minutes": 11})
        self.assertEqual(updated["settings"]["min_interval_minutes"], 11)
        self.assertGreater(shared.total_calls, before)
        self.assertGreater(shared.call_stats.get("settings.update", 0), 0)
        # Fresh data dirs carry the v1 schema marker and no backup files.
        self.assertEqual(core.state.get("schema_version"), 1)
        self.assertFalse(core.migration_report["upgraded"])
        self.assertFalse((self.tmp / STATE_BACKUP_FILE).exists())
        self.assertFalse((self.tmp / SETTINGS_BACKUP_FILE).exists())


class LegacyUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_upgrade_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data_dir = make_v0_data_dir(self.tmp)

    def test_startup_upgrades_v0_state_without_losing_data(self):
        raw_state = (self.data_dir / "state.json").read_text(encoding="utf-8")
        raw_settings = (self.data_dir / "settings.json").read_text(encoding="utf-8")

        core = AppCore(data_dir=self.data_dir, start_worker=False)
        self.addCleanup(core.shutdown)

        report = core.migration_report
        self.assertTrue(report["upgraded"])
        self.assertEqual(report["state"]["mix_tasks"], 1)
        self.assertEqual(report["state"]["publish_tasks"], 1)
        self.assertEqual(report["state"]["accounts"], 1)
        self.assertIn(STATE_BACKUP_FILE, report["backups"])
        self.assertIn(SETTINGS_BACKUP_FILE, report["backups"])

        # untouched v0 backups
        self.assertEqual((self.data_dir / STATE_BACKUP_FILE).read_text(encoding="utf-8"), raw_state)
        self.assertEqual((self.data_dir / SETTINGS_BACKUP_FILE).read_text(encoding="utf-8"), raw_settings)

        # tasks / titles / accounts / local sau cookie bindings / login map survive
        self.assertEqual(core.state["schema_version"], 1)
        mix = {t["id"]: t for t in core.state["mix_tasks"]}["mix_old"]
        self.assertEqual(mix["name"], "老任务")
        self.assertEqual(mix["items"][0]["title"], "旧标题")
        self.assertEqual(mix["items"][0]["log_tail"], ["日志一行"])
        pub = {t["id"]: t for t in core.state["publish_tasks"]}["pub_old"]
        self.assertEqual(pub["items"][0]["sau_account"], "1-65a4")
        acc = {a["id"]: a for a in core.state["accounts"]}["acc_old"]
        self.assertEqual(acc["sau_account"], "1-65a4")
        self.assertIn("acc_old", core.state["login"])
        self.assertEqual(core.state["templates"][0]["name"], "旧模板")

        # settings.json is the clean 6-key v1 document; legacy sau_* stay readable
        on_disk = json.loads((self.data_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(set(on_disk), set(SETTINGS_V1_KEYS))
        self.assertEqual(core.settings.as_dict()["min_interval_minutes"], 9)
        self.assertEqual(core.settings.as_dict()["max_per_account_per_day"], 7)
        self.assertEqual(
            core.settings.legacy,
            {"sau_command": "python -m sau", "sau_dir": "D:/tools/sau", "sau_cookies_dir": "D:/tools/sau/cookies"},
        )

        # persisted state.json is the upgraded document (schema_version=1 + adapter fields)
        persisted = json.loads((self.data_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["schema_version"], 1)
        self.assertEqual(persisted["accounts"][0]["sau_account"], "1-65a4")
        self.assertIn("acc_old", persisted["login"])

    def test_upgrade_is_idempotent_and_settings_keep_working(self):
        first = AppCore(data_dir=self.data_dir, start_worker=False)
        upgraded_state = (self.data_dir / "state.json").read_text(encoding="utf-8")
        upgraded_settings = (self.data_dir / "settings.json").read_text(encoding="utf-8")
        self.addCleanup(first.shutdown)

        second = AppCore(data_dir=self.data_dir, start_worker=False)
        self.addCleanup(second.shutdown)
        self.assertFalse(second.migration_report["upgraded"])
        self.assertEqual(second.migration_report["backups"], [])
        self.assertEqual((self.data_dir / "state.json").read_text(encoding="utf-8"), upgraded_state)
        self.assertEqual((self.data_dir / "settings.json").read_text(encoding="utf-8"), upgraded_settings)
        # legacy sau_* still reachable from the backup after the second start
        self.assertEqual(second.settings.legacy.get("sau_command"), "python -m sau")

        result = second.update_settings({"max_per_account_per_day": 15})
        self.assertEqual(result["settings"]["max_per_account_per_day"], 15)
        saved = json.loads((self.data_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(set(saved), set(SETTINGS_V1_KEYS))
        self.assertEqual(saved["max_per_account_per_day"], 15)

    def test_settings_alone_with_legacy_keys_is_upgraded(self):
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_set_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "settings.json").write_text(json.dumps({"sau_command": "sau.exe", "min_interval_minutes": 3}), encoding="utf-8")
        report = upgrade_legacy_data_dir(tmp)
        self.assertTrue(report["upgraded"])
        self.assertIn(SETTINGS_BACKUP_FILE, report["backups"])
        self.assertIsNone(report["state"])
        settings = Settings(tmp / "settings.json")
        self.assertEqual(set(settings.as_dict()), set(SETTINGS_V1_KEYS))
        self.assertEqual(settings.legacy.get("sau_command"), "sau.exe")
        self.assertTrue((tmp / SETTINGS_BACKUP_FILE).is_file())


class MigrationPackageDesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_pkg_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data_dir = make_v0_data_dir(self.tmp)

    def test_export_inspect_import_roundtrip(self):
        source = AppCore(data_dir=self.data_dir, start_worker=False)
        self.addCleanup(source.shutdown)

        exported = source.export_migration_package()
        package = Path(exported["package_path"])
        self.assertTrue(package.is_file(), package)
        self.assertEqual(package.parent, self.data_dir / "exports")
        self.assertTrue(package.name.startswith("MixFleet-migration-"))
        self.assertEqual(exported["source"], "desktop")
        self.assertEqual(exported["schema_version"], 1)
        self.assertIn("cookies", exported["excluded"])

        names = zipfile.ZipFile(package).namelist()
        self.assertIn("manifest.json", names)
        self.assertIn("data/state.json", names)
        self.assertIn("data/settings.json", names)
        self.assertFalse([n for n in names if "cookie" in n.lower() or "login" in n.lower()])

        with zipfile.ZipFile(package) as zf:
            packed_state = json.loads(zf.read("data/state.json").decode("utf-8"))
            packed_settings = json.loads(zf.read("data/settings.json").decode("utf-8"))
        self.assertNotIn("login", packed_state)
        self.assertEqual(packed_state["mix_tasks"][0]["items"][0]["title"], "旧标题")
        self.assertNotIn("sau_account", packed_state["accounts"][0])
        self.assertNotIn("sau_command", packed_settings)

        inspected = source.inspect_migration_package(package)
        self.assertTrue(inspected["valid"])
        self.assertEqual(inspected["package_id"], exported["package_id"])

        # import into a second desktop data dir that already has its own local account
        other_dir = self.tmp / "other"
        other_dir.mkdir()
        (other_dir / "state.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "version": 1,
                    "mix_tasks": [],
                    "publish_tasks": [],
                    "accounts": [{"id": "acc_local", "platform": "douyin", "alias": "本机号", "status": "valid", "sau_account": "9-xxxx"}],
                    "templates": [],
                    "previews": [],
                    "login": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        target = AppCore(data_dir=other_dir, start_worker=False)
        self.addCleanup(target.shutdown)

        dry = target.import_migration_package(package, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["summary"]["mix_tasks"]["added"], ["mix_old"])
        self.assertEqual(target.state["mix_tasks"], [])

        result = target.import_migration_package(package)
        self.assertFalse(result["dry_run"])
        self.assertTrue(result["state_changed"])
        self.assertEqual([t["id"] for t in target.state["mix_tasks"]], ["mix_old"])
        self.assertEqual(target.state["mix_tasks"][0]["items"][0]["title"], "旧标题")
        self.assertEqual([t["id"] for t in target.state["publish_tasks"]], ["pub_old"])
        accounts = {a["id"]: a for a in target.state["accounts"]}
        self.assertIn("acc_old", accounts)
        self.assertEqual(accounts["acc_local"]["sau_account"], "9-xxxx")  # local adapter field kept

        # imported tasks are visible on the next start too
        reloaded = AppCore(data_dir=other_dir, start_worker=False)
        self.addCleanup(reloaded.shutdown)
        self.assertEqual([t["id"] for t in reloaded.state["mix_tasks"]], ["mix_old"])

    def test_import_rejects_missing_package(self):
        core = AppCore(data_dir=self.tmp / "empty", start_worker=False)
        self.addCleanup(core.shutdown)
        with self.assertRaises(ApiError):
            core.import_migration_package(self.tmp / "missing.zip")
        with self.assertRaises(ApiError):
            core.inspect_migration_package(self.tmp / "missing.zip")

    def test_import_rejects_corrupt_package(self):
        core = AppCore(data_dir=self.tmp / "empty2", start_worker=False)
        self.addCleanup(core.shutdown)
        bogus = self.tmp / "bogus.zip"
        bogus.write_bytes(b"not a zip")
        with self.assertRaises(ApiError):
            core.import_migration_package(bogus)
        self.assertEqual(core.state["mix_tasks"], [])


class MigrationApiTests(unittest.TestCase):
    """HTTP surface: /api/health reports the shared core; /api/migration/* work end-to-end."""

    @classmethod
    def setUpClass(cls):
        import http.client
        import threading

        from mixfleet.server import create_server

        cls.http_client = http.client
        cls.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_migapi_"))
        cls.data_dir = make_v0_data_dir(cls.tmp)
        cls.core = AppCore(data_dir=cls.data_dir, start_worker=False)
        cls.stop_event = threading.Event()
        cls.server = create_server(cls.core, host="127.0.0.1", port=0, shutdown_token="tok", stop_event=cls.stop_event)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.core.shutdown()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        conn = self.http_client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            headers = {"Content-Type": "application/json"} if payload is not None else {}
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else {}
        finally:
            conn.close()

    def test_health_reports_shared_core(self):
        status, body = self.call("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["core"]["name"], "mixfleet-core")
        self.assertEqual(body["core"]["contract_version"], 1)

    def test_migration_export_inspect_import_over_http(self):
        status, body = self.call("POST", "/api/migration/export", {})
        self.assertEqual(status, 200, body)
        package = Path(body["package"]["package_path"])
        self.assertTrue(package.is_file(), package)

        status, inspected = self.call("POST", "/api/migration/inspect", {"package_path": str(package)})
        self.assertEqual(status, 200, inspected)
        self.assertTrue(inspected["inspect"]["valid"])

        status, imported = self.call("POST", "/api/migration/import", {"package_path": str(package), "dry_run": True})
        self.assertEqual(status, 200, imported)
        self.assertTrue(imported["import"]["dry_run"])
        self.assertFalse(imported["import"]["state_changed"])
        mix_summary = imported["import"]["summary"]["mix_tasks"]
        self.assertEqual(mix_summary["added"], [])
        self.assertEqual(mix_summary["kept_local"] + mix_summary["identical"], ["mix_old"])

    def test_migration_import_requires_package_path(self):
        status, body = self.call("POST", "/api/migration/import", {})
        self.assertEqual(status, 400, body)


if __name__ == "__main__":
    unittest.main()