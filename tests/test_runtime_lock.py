"""Issue 07: publish-runtime.lock preflight + clean-machine engine resolution.

Covers:

- the committed ``publish-runtime.lock`` is schema-valid and matches the code
  (five-platform baseline) and the vendored commit marker;
- ``resolve_sau`` finds the bundled / vendored runtime with no PATH entry, no
  env override and no user configuration (clean machine);
- pre-issue-07 ``settings.json`` values migrate losslessly (read-only legacy
  fallback) and are stripped from the file on the next save;
- ``conf.py`` is generated for the vendored tree and cookies land in the
  per-user data directory via ``MIXFLEET_SAU_BASE``.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT  # noqa: F401  (adds repo root to sys.path)

from mixfleet.config import Settings
from mixfleet.contracts.schema_lite import validate as validate_schema
from mixfleet.publish import platforms, runtime_lock
from mixfleet.publish.sau import resolve_sau

CASES_DIR = ROOT / "contracts" / "cases"
SCHEMA_DIR = ROOT / "contracts" / "schema"
LEGACY_COMMAND = '"C:\\py312\\python.exe" "C:\\legacy-sau\\sau_cli.py"'


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class RuntimeLockTest(unittest.TestCase):
    def test_committed_lock_is_valid_and_matches_code(self):
        lock = runtime_lock.load_lock(ROOT)
        self.assertIsNotNone(lock, "publish-runtime.lock must exist at the repo root")
        errors = validate_schema(lock, load_json(SCHEMA_DIR / "publish-runtime-lock.v1.schema.json"))
        self.assertEqual(errors, [])
        self.assertEqual(lock["contract"], runtime_lock.LOCK_CONTRACT)
        self.assertEqual(set(lock["platforms"]), set(platforms.PLATFORMS), "lock must cover all five platforms")
        # The platform baseline in the lock must equal the live code mapping.
        self.assertEqual(lock["platforms"], runtime_lock.platform_baseline())

    def test_lock_commit_matches_vendored_marker(self):
        lock = runtime_lock.load_lock(ROOT) or {}
        marker = json.loads((ROOT / "third_party" / "social-auto-upload" / ".mixfleet-vendor.json").read_text(encoding="utf-8"))
        self.assertEqual(lock.get("sau", {}).get("commit"), marker["commit"])
        self.assertEqual(marker["patchright"], lock.get("dependencies", {}).get("patchright"))

    def test_preflight_passes_on_repo_checkout(self):
        lock = runtime_lock.load_lock(ROOT)
        engine = {
            "available": True,
            "source": "vendored",
            "patchright_version": lock["dependencies"]["patchright"],
            "browser_revision": lock["browser"]["revision"],
        }
        report = runtime_lock.verify_lock(lock, ROOT, engine=engine)
        failed = [c for c in report["checks"] if not c["ok"]]
        self.assertEqual(failed, [], report)

    def test_preflight_fails_on_missing_or_stale_lock(self):
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_lock_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        report = runtime_lock.verify_lock(runtime_lock.load_lock(tmp), tmp, engine={"available": False})
        self.assertFalse(report["ok"])
        self.assertFalse(report["lock_found"])
        stale = dict(runtime_lock.load_lock(ROOT) or {})
        stale["platforms"] = {}
        report = runtime_lock.verify_lock(stale, tmp)
        self.assertFalse(report["ok"])
        names = [c["name"] for c in report["checks"] if not c["ok"]]
        self.assertIn("platforms-baseline", names)

    def test_lock_generator_is_fresh(self):
        import subprocess

        proc = subprocess.run(
            [sys.executable, str(ROOT / "contracts" / "tools" / "generate_runtime_lock.py"), "--check"],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout.decode("utf-8", "replace"))

    def test_baseline_uses_live_argv_builders(self):
        baseline = runtime_lock.platform_baseline()
        for key, spec in platforms.PLATFORMS.items():
            entry = baseline[key]
            self.assertEqual(entry["actions"]["login"], platforms.login_args(spec, "{account}"))
            self.assertEqual(entry["actions"]["check"], platforms.check_args(spec, "{account}"))
            upload = platforms.upload_args(
                spec, account="{account}", video_path="{video}", title="{title}", desc="{desc}", tags=["{tags}"],
                schedule="{schedule}" if spec.supports_schedule else "",
            )
            self.assertEqual(entry["actions"]["upload-video"], upload)
            self.assertEqual(entry["cookie_file"], f"{spec.sau}_{{account}}.json")
            if not spec.supports_schedule:
                self.assertNotIn("--schedule", entry["actions"]["upload-video"])


class EngineResolutionTest(unittest.TestCase):
    """Clean-machine semantics: no PATH entry, no env override, no user config."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_engine_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved: dict[str, str | None] = {}
        for key in ("MIXFLEET_SAU", "MIXFLEET_SAU_COOKIES_DIR", "MIXFLEET_SAU_DIR", "PATH"):
            self._saved[key] = os.environ.get(key)
        os.environ.pop("MIXFLEET_SAU", None)
        os.environ.pop("MIXFLEET_SAU_COOKIES_DIR", None)
        os.environ.pop("MIXFLEET_SAU_DIR", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _fresh_settings(self) -> Settings:
        data_dir = self.tmp / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        return Settings(data_dir / "settings.json")

    def test_bundled_layout_works_without_path_or_config(self):
        root = self.tmp / "app"
        (root / "runtime" / "python").mkdir(parents=True)
        (root / "runtime" / "python" / "python.exe").write_bytes(b"")
        (root / "runtime" / "chromium").mkdir(parents=True)
        (root / "runtime" / "sau").mkdir(parents=True)
        (root / "runtime" / "sau" / "sau_cli.py").write_bytes(b"")
        shutil.copy2(ROOT / "publish-runtime.lock", root / "publish-runtime.lock")
        os.environ["PATH"] = ""
        runtime = resolve_sau(self._fresh_settings(), root, root / "data")
        self.assertEqual(runtime.source, "bundled")
        self.assertEqual(Path(runtime.command[0]).name, "python.exe")
        self.assertEqual(Path(runtime.command[1]).name, "sau_cli.py")
        cookies = [Path(d) for d in runtime.cookies_dirs]
        self.assertIn((root / "data" / "sau" / "cookies").resolve(), cookies)
        self.assertEqual(runtime.env["MIXFLEET_SAU_BASE"], str((root / "data" / "sau").resolve()))
        self.assertEqual(runtime.env["PLAYWRIGHT_BROWSERS_PATH"], str((root / "runtime" / "chromium").resolve()))

    def test_fresh_data_dir_gets_sau_base_cookies_and_utils(self):
        """Issue #15 D1: a brand-new data dir must become a usable sau BASE_DIR."""
        root = self.tmp / "app"
        (root / "runtime" / "python").mkdir(parents=True)
        (root / "runtime" / "python" / "python.exe").write_bytes(b"")
        sau_dir = root / "runtime" / "sau"
        (sau_dir / "utils").mkdir(parents=True)
        (sau_dir / "sau_cli.py").write_bytes(b"")
        (sau_dir / "utils" / "stealth.min.js").write_text("// stealth", encoding="utf-8")
        (sau_dir / "utils" / "base_social_media.py").write_text("# x", encoding="utf-8")
        os.environ["PATH"] = ""
        data_dir = self.tmp / "fresh_data"
        data_dir.mkdir(parents=True)
        runtime = resolve_sau(self._fresh_settings(), root, data_dir)
        self.assertEqual(runtime.source, "bundled")
        sau_base = data_dir / "sau"
        self.assertTrue((sau_base / "cookies").is_dir(), "cookies dir must exist before first login")
        self.assertTrue((sau_base / "utils" / "stealth.min.js").is_file(), "stealth.min.js must be staged")
        self.assertTrue((sau_base / "utils" / "base_social_media.py").is_file())
        # Idempotent: resolving again keeps existing cookies and files.
        (sau_base / "cookies" / "douyin_acc.json").write_text("{}", encoding="utf-8")
        resolve_sau(self._fresh_settings(), root, data_dir)
        self.assertTrue((sau_base / "cookies" / "douyin_acc.json").is_file())

    def test_vendored_layout_is_dev_fallback_and_generates_conf(self):
        root = self.tmp / "repo"
        (root / "third_party" / "social-auto-upload").mkdir(parents=True)
        (root / "third_party" / "social-auto-upload" / "sau_cli.py").write_bytes(b"")
        os.environ["PATH"] = ""
        runtime = resolve_sau(self._fresh_settings(), root, root / "data")
        self.assertEqual(runtime.source, "vendored")
        self.assertEqual(Path(runtime.command[0]), Path(sys.executable))
        self.assertTrue((root / "third_party" / "social-auto-upload" / "conf.py").is_file(), "conf.py must be generated lazily")
        conf = (root / "third_party" / "social-auto-upload" / "conf.py").read_text(encoding="utf-8")
        self.assertIn("MIXFLEET_SAU_BASE", conf)

    def test_legacy_settings_migrate_and_keep_working(self):
        data_dir = self.tmp / "data"
        data_dir.mkdir(parents=True)
        (data_dir / "settings.json").write_text(
            json.dumps(
                {
                    "sau_command": LEGACY_COMMAND,
                    "sau_dir": "C:\\legacy-sau",
                    "sau_cookies_dir": "C:\\legacy-sau\\cookies",
                    "min_interval_minutes": 15,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        settings = Settings(data_dir / "settings.json")
        # Settings surface no longer exposes sau_*; values survive as legacy hints.
        for key in ("sau_command", "sau_dir", "sau_cookies_dir"):
            self.assertNotIn(key, settings.as_dict())
        self.assertEqual(settings.legacy.get("sau_cookies_dir"), "C:\\legacy-sau\\cookies")
        self.assertEqual(settings.get("min_interval_minutes"), 15)
        # Nothing else available -> the migrated command is the last-resort fallback.
        os.environ["PATH"] = ""
        runtime = resolve_sau(settings, self.tmp / "app", data_dir)
        self.assertEqual(runtime.source, "legacy")
        self.assertEqual(runtime.command, ["C:\\py312\\python.exe", "C:\\legacy-sau\\sau_cli.py"])
        cookies = [Path(d) for d in runtime.cookies_dirs]
        self.assertIn(Path("C:\\legacy-sau\\cookies").resolve(), cookies)
        # Saving settings strips the legacy keys from the file (startup unaffected).
        settings.update({"min_interval_minutes": 20})
        raw = json.loads((data_dir / "settings.json").read_text(encoding="utf-8"))
        for key in ("sau_command", "sau_dir", "sau_cookies_dir"):
            self.assertNotIn(key, raw)
        self.assertEqual(raw["min_interval_minutes"], 20)

    def test_pre07_portable_cookie_locations_are_still_searched(self):
        root = self.tmp / "portable"
        runtime = resolve_sau(self._fresh_settings(), root, root / "data")
        cookies = [Path(d) for d in runtime.cookies_dirs]
        for expected in (
            root / "runtime" / "python" / "Lib" / "site-packages" / "cookies",
            root / "runtime" / "python" / "cookies",
            root / "runtime" / "sau" / "cookies",
        ):
            self.assertIn(expected.resolve(), cookies)

    def test_env_overrides_still_win_for_tests(self):
        os.environ["PATH"] = ""
        os.environ["MIXFLEET_SAU"] = '"C:\\env-py\\python.exe" "C:\\env-sau\\sau_cli.py"'
        os.environ["MIXFLEET_SAU_COOKIES_DIR"] = "C:\\env-cookies"
        runtime = resolve_sau(self._fresh_settings(), self.tmp / "app", self.tmp / "data")
        self.assertEqual(runtime.source, "env")
        self.assertEqual(runtime.command, ["C:\\env-py\\python.exe", "C:\\env-sau\\sau_cli.py"])
        self.assertIn(Path("C:\\env-cookies").resolve(), [Path(d) for d in runtime.cookies_dirs])


if __name__ == "__main__":
    unittest.main()
