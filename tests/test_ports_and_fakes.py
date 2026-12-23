"""Ports, fake adapters and desktop adapter mapping tests (no network, no real sau)."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from helpers import ROOT  # noqa: F401  (adds repo root to sys.path)

from mixfleet import ports
from mixfleet.adapters import desktop, fake
from mixfleet.contracts.migration import SETTINGS_V1_KEYS
from mixfleet.contracts.schema_lite import validate as validate_schema
from mixfleet.core import AppCore
from mixfleet.errors import ApiError
from mixfleet.publish import platforms


def load_schema(name: str) -> dict:
    return json.loads((ROOT / "contracts" / "schema" / name).read_text(encoding="utf-8"))


class FakeAdapterContractTest(unittest.TestCase):
    def test_fakes_implement_all_ports(self):
        cases = [
            (fake.FakeClock(), ports.ClockPort),
            (fake.FakeFolderOpener(), ports.FolderOpenerPort),
            (fake.FakeProbe(), ports.MediaProbePort),
            (fake.FakeRenderer(), ports.RenderPort),
            (fake.FakeFontLocator(), ports.FontLocatorPort),
            (fake.FakePublishEngine(), ports.PublishEnginePort),
            (fake.MemoryStorage(), ports.StoragePort),
            (fake.MemorySettingsStore(), ports.SettingsStorePort),
            (fake.RecordingNotifier(), ports.NotifierPort),
        ]
        for instance, protocol in cases:
            with self.subTest(instance=type(instance).__name__):
                self.assertIsInstance(instance, protocol)

    def test_desktop_adapters_implement_all_ports(self):
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_ports_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        cases = [
            (desktop.DesktopClock(), ports.ClockPort),
            (desktop.DesktopFolderOpener(), ports.FolderOpenerPort),
            (desktop.DesktopFfprobeProbe("ffprobe"), ports.MediaProbePort),
            (desktop.DesktopFfmpegRenderer(), ports.RenderPort),
            (desktop.DesktopFontLocator(), ports.FontLocatorPort),
            (desktop.DesktopSauPublishEngine(runtime=None), ports.PublishEnginePort),
            (desktop.DesktopJsonStorage(tmp), ports.StoragePort),
            (desktop.DesktopSettingsStore(tmp), ports.SettingsStorePort),
            (desktop.DesktopNotifier(), ports.NotifierPort),
        ]
        for instance, protocol in cases:
            with self.subTest(instance=type(instance).__name__):
                self.assertIsInstance(instance, protocol)

    def test_fake_clock_advances_both_clocks(self):
        start = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        clock = fake.FakeClock(start)
        self.assertEqual(clock.now(), start)
        self.assertEqual(clock.monotonic(), 0.0)
        clock.advance(30)
        self.assertEqual(clock.now(), start + timedelta(seconds=30))
        self.assertEqual(clock.monotonic(), 30.0)


class FakeBehaviourTest(unittest.TestCase):
    def test_fake_probe_renderer_font_locator(self):
        probe = fake.FakeProbe(results={"a.mp4": {"duration": 2.0, "width": 100, "height": 50, "has_audio": False}})
        self.assertEqual(probe.probe("a.mp4")["duration"], 2.0)
        self.assertEqual(probe.probe("b.mp4")["width"], 320)
        self.assertEqual(probe.calls, [("a.mp4", True), ("b.mp4", True)])

        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_fake_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        renderer = fake.FakeRenderer()
        progress: list[float] = []
        logs: list[str] = []
        result = renderer.render(
            tools={}, cfg={}, item={}, output_path=str(tmp / "out.mp4"), workdir=str(tmp),
            control=None, on_progress=progress.append, on_log=logs.append,
        )
        self.assertTrue((tmp / "out.mp4").is_file())
        self.assertEqual(result["size"], len(b"fake-render"))
        self.assertEqual(progress, [1.0])
        self.assertEqual(logs, ["fake render complete"])
        self.assertEqual(len(renderer.calls), 1)

        silent_renderer = fake.FakeRenderer(write_output=False)
        silent_renderer.render(output_path=str(tmp / "missing.mp4"), workdir=str(tmp))
        self.assertFalse((tmp / "missing.mp4").exists())

        failing = fake.FakeRenderer(error=RuntimeError("render exploded"))
        with self.assertRaises(RuntimeError):
            failing.render(output_path=str(tmp / "x.mp4"), workdir=str(tmp))

        locator = fake.FakeFontLocator("/fonts/demo.ttf")
        self.assertEqual(locator.resolve(), "/fonts/demo.ttf")
        self.assertEqual(locator.resolve(), "/fonts/demo.ttf")
        self.assertEqual(locator.calls, 2)
        self.assertIsNone(fake.FakeFontLocator().resolve())

    def test_fake_folder_opener_records_and_raises(self):
        opener = fake.FakeFolderOpener()
        opener.open_folder("/tmp/out")
        self.assertEqual(opener.opened, ["/tmp/out"])
        failing = fake.FakeFolderOpener(error=OSError("no shell"))
        with self.assertRaises(OSError):
            failing.open_folder("/tmp/out")
        self.assertEqual(failing.opened, [])

    def test_fake_publish_engine_scripts_and_records(self):
        engine = fake.FakePublishEngine()
        self.assertTrue(engine.available())
        self.assertEqual(engine.login(platform="douyin", account="主号", timeout=30)["status"], "succeeded")
        self.assertEqual(engine.check(platform="douyin", account="主号")["status"], "valid")
        result = engine.publish(platform="douyin", account="主号", video_ref="v.mp4", title="T", desc="D", tags=["a"], schedule="")
        self.assertEqual(result["status"], "success")
        self.assertEqual([c["action"] for c in engine.calls], ["login", "check", "publish"])
        self.assertEqual(engine.calls[2]["video_ref"], "v.mp4")
        self.assertEqual(engine.calls[2]["tags"], ["a"])

        engine.set_available(False)
        self.assertFalse(engine.available())

        engine.set_result("publish", [
            {"status": "failed", "returncode": 1, "output": "cookie expired", "qr_path": "", "timed_out": False, "cancelled": False},
            {"status": "success", "returncode": 0, "output": "ok", "qr_path": "", "timed_out": False, "cancelled": False},
        ])
        first = engine.publish(platform="douyin", account="主号", video_ref="v.mp4", title="T")
        second = engine.publish(platform="douyin", account="主号", video_ref="v.mp4", title="T")
        self.assertEqual((first["status"], second["status"]), ("failed", "success"))

        qr_seen: list[str] = []
        engine.set_result("login", {"status": "succeeded", "returncode": 0, "output": "", "qr_path": "qr.png", "timed_out": False, "cancelled": False})
        engine.login(platform="douyin", account="主号", timeout=10, on_qr=qr_seen.append)
        self.assertEqual(qr_seen, ["qr.png"])

    def test_memory_stores(self):
        cases = json.loads((ROOT / "contracts" / "cases" / "settings.cases.json").read_text(encoding="utf-8"))
        defaults = cases["cases"][0]["expect"]
        store = fake.MemorySettingsStore()
        self.assertEqual(store.load(), defaults)
        self.assertEqual(set(store.DEFAULTS), set(SETTINGS_V1_KEYS))
        saved = store.save({"min_interval_minutes": 25, "ignored": "x"})
        self.assertEqual(saved["min_interval_minutes"], 25)
        self.assertNotIn("ignored", saved)

        storage = fake.MemoryStorage({"mix_tasks": []})
        loaded = storage.load_state()
        loaded["mix_tasks"].append({"id": "x"})
        self.assertEqual(storage.load_state(), {"mix_tasks": []})
        event = {"contract": "mixfleet.task-log-event", "version": 1, "seq": 1, "at": "2026-01-01T10:00:00+08:00", "task_id": "t1", "task_kind": "mix", "event": "task.created"}
        storage.append_task_log(event)
        self.assertEqual(storage.read_task_log(), [event])

        notifier = fake.RecordingNotifier()
        notifier.notify({"type": "task.completed", "task_id": "t1"})
        self.assertEqual(len(notifier.events), 1)


class _StubResult:
    def __init__(self, *, ok: bool = True, returncode: int = 0, stdout: str = "", stderr: str = "", timed_out: bool = False, cancelled: bool = False, qr_path: str = ""):
        self.ok = ok
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out
        self.cancelled = cancelled
        self.qr_path = qr_path

    def combined_output(self) -> str:
        return (self.stdout + "\n" + self.stderr).strip()


class _StubRuntime:
    def __init__(self, results: list[_StubResult], available: bool = True):
        self.results = list(results)
        self.available = available
        self.calls: list[dict] = []

    def run(self, args, timeout=None, control=None, on_log=None, qr_for=None, on_qr=None):
        self.calls.append({"args": list(args), "timeout": timeout, "qr_for": qr_for})
        result = self.results.pop(0)
        if on_log:
            on_log("stub log")
        if on_qr and result.qr_path:
            on_qr(result.qr_path)
        return result


class DesktopSauEngineMappingTest(unittest.TestCase):
    def test_available_and_login_mapping(self):
        runtime = _StubRuntime([
            _StubResult(ok=True, returncode=0, stdout="login ok", qr_path="q.png"),
            _StubResult(ok=False, returncode=1, stderr="boom"),
            _StubResult(ok=False, returncode=-1, cancelled=True, timed_out=True),
        ])
        engine = desktop.DesktopSauPublishEngine(runtime)
        self.assertTrue(engine.available())
        runtime.available = False
        self.assertFalse(engine.available())

        qrs: list[str] = []
        ok = engine.login(platform="douyin", account="主号-ab12", timeout=30, on_qr=qrs.append)
        self.assertEqual(ok["status"], "succeeded")
        self.assertEqual(set(ok), {"status", "returncode", "output", "qr_path", "timed_out", "cancelled"})
        self.assertEqual(qrs, ["q.png"])
        self.assertEqual(runtime.calls[0]["args"], platforms.login_args(platforms.get_platform("douyin"), "主号-ab12"))
        self.assertEqual(runtime.calls[0]["qr_for"], ("douyin", "主号-ab12"))

        failed = engine.login(platform="douyin", account="主号-ab12", timeout=30)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["returncode"], 1)

        cancelled = engine.login(platform="douyin", account="主号-ab12", timeout=30)
        self.assertEqual(cancelled["status"], "cancelled")

    def test_check_mapping(self):
        runtime = _StubRuntime([
            _StubResult(ok=True, stdout="valid\n"),
            _StubResult(ok=True, stdout="invalid\n"),
            _StubResult(ok=True, stdout="hmm\n"),
            _StubResult(ok=False, returncode=1, stderr="network", timed_out=True),
            _StubResult(ok=False, returncode=-1, cancelled=True),
        ])
        engine = desktop.DesktopSauPublishEngine(runtime)
        self.assertEqual(engine.check(platform="xiaohongshu", account="小号")["status"], "valid")
        expired = engine.check(platform="xiaohongshu", account="小号")
        self.assertEqual(expired["status"], "expired")
        self.assertEqual(expired["last_line"], "invalid")
        self.assertEqual(engine.check(platform="xiaohongshu", account="小号")["status"], "valid")
        timeout = engine.check(platform="xiaohongshu", account="小号")
        self.assertEqual(timeout["status"], "error")
        self.assertTrue(timeout["timed_out"])
        self.assertEqual(engine.check(platform="xiaohongshu", account="小号")["status"], "cancelled")
        self.assertEqual(runtime.calls[0]["args"], platforms.check_args(platforms.get_platform("xiaohongshu"), "小号"))

    def test_publish_mapping(self):
        runtime = _StubRuntime([
            _StubResult(ok=True, returncode=0, stdout="upload submitted"),
            _StubResult(ok=False, returncode=1, stderr="cookie is expired"),
            _StubResult(ok=False, returncode=None if False else 1, timed_out=True),
            _StubResult(ok=False, returncode=-1, cancelled=True),
        ])
        engine = desktop.DesktopSauPublishEngine(runtime)
        ok = engine.publish(platform="douyin", account="主号-ab12", video_ref="v.mp4", title="标题", desc="描述", tags=["a", "b"], schedule="2026-12-23 09:30")
        self.assertEqual(ok["status"], "success")
        expected_args = platforms.upload_args(
            platforms.get_platform("douyin"), account="主号-ab12", video_path="v.mp4", title="标题", desc="描述", tags=["a", "b"], schedule="2026-12-23 09:30"
        )
        self.assertEqual(runtime.calls[0]["args"], expected_args)
        self.assertEqual(engine.publish(platform="douyin", account="主号-ab12", video_ref="v.mp4", title="标题")["status"], "failed")
        self.assertEqual(engine.publish(platform="douyin", account="主号-ab12", video_ref="v.mp4", title="标题")["status"], "timeout")
        self.assertEqual(engine.publish(platform="douyin", account="主号-ab12", video_ref="v.mp4", title="标题")["status"], "cancelled")


class DesktopAdaptersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_desktop_adapters_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_json_storage_roundtrip_and_task_log(self):
        storage = desktop.DesktopJsonStorage(self.tmp)
        self.assertEqual(storage.load_state(), {})
        storage.save_state({"mix_tasks": [{"id": "m1"}], "login": {}})
        self.assertEqual(desktop.DesktopJsonStorage(self.tmp).load_state()["mix_tasks"][0]["id"], "m1")
        self.assertEqual(storage.read_task_log(), [])

        schema = load_schema("task-log-event.v1.schema.json")
        events = [
            {"contract": "mixfleet.task-log-event", "version": 1, "seq": 1, "at": "2026-01-01T10:00:00+08:00", "task_id": "m1", "task_kind": "mix", "event": "task.created"},
            {"contract": "mixfleet.task-log-event", "version": 1, "seq": 2, "at": "2026-01-01T10:00:01+08:00", "task_id": "m1", "task_kind": "mix", "event": "step.succeeded", "step_key": "mix:m1:item:1", "attempt": 1},
        ]
        for event in events:
            self.assertEqual(validate_schema(event, schema), [])
            storage.append_task_log(event)
        log_path = self.tmp / "task-log.v1.jsonl"
        self.assertTrue(log_path.is_file())
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write("{broken json\n\n")
        self.assertEqual(storage.read_task_log(), events)

    def test_settings_store_persists_shared_contract(self):
        store = desktop.DesktopSettingsStore(self.tmp)
        defaults = store.load()
        # Since issue 07 the sau_* keys are no longer part of settings at all.
        self.assertNotIn("sau_command", defaults)
        self.assertNotIn("sau_dir", defaults)
        self.assertNotIn("sau_cookies_dir", defaults)
        saved = store.save({"min_interval_minutes": 20, "font_path": "<FONT>"})
        self.assertEqual(saved["min_interval_minutes"], 20)
        self.assertEqual(saved["font_path"], "<FONT>")
        contract = {k: saved[k] for k in SETTINGS_V1_KEYS}
        self.assertEqual(validate_schema(contract, load_schema("settings.v1.schema.json")), [])
        reopened = desktop.DesktopSettingsStore(self.tmp).load()
        self.assertEqual(reopened["min_interval_minutes"], 20)

    def test_notifier_keeps_limit(self):
        notifier = desktop.DesktopNotifier(limit=2)
        notifier.notify({"n": 1})
        notifier.notify({"n": 2})
        notifier.notify({"n": 3})
        self.assertEqual(notifier.events, [{"n": 2}, {"n": 3}])

    def test_app_core_open_task_folder_uses_injected_opener(self):
        data_dir = self.tmp / "data"
        data_dir.mkdir()
        out_dir = self.tmp / "out"
        state = {
            "mix_tasks": [
                {"id": "mix_a", "name": "A", "status": "completed", "output_dir": str(out_dir), "items": []},
            ],
            "publish_tasks": [],
            "accounts": [],
        }
        (data_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        opener = fake.FakeFolderOpener()
        core = AppCore(data_dir=data_dir, start_worker=False, folder_opener=opener)
        try:
            result = core.open_task_folder("mix_a")
            self.assertEqual(opener.opened, [str(out_dir)])
            self.assertEqual(result["path"], str(out_dir))
        finally:
            core.shutdown()

        failing = fake.FakeFolderOpener(error=RuntimeError("no desktop shell"))
        core2 = AppCore(data_dir=data_dir, start_worker=False, folder_opener=failing)
        try:
            with self.assertRaises(ApiError) as ctx:
                core2.open_task_folder("mix_a")
            self.assertEqual(ctx.exception.status, 500)
            self.assertIn("无法自动打开输出文件夹", ctx.exception.message)
            self.assertIn(str(out_dir), ctx.exception.hint)
        finally:
            core2.shutdown()

        default_core = AppCore(data_dir=data_dir, start_worker=False)
        try:
            self.assertIsInstance(default_core.folder_opener, desktop.DesktopFolderOpener)
        finally:
            default_core.shutdown()

    def test_desktop_clock_is_timezone_aware(self):
        now = desktop.DesktopClock().now()
        self.assertIsNotNone(now.tzinfo)
        self.assertIsInstance(desktop.DesktopClock().monotonic(), float)
        self.assertEqual(desktop.DesktopFolderOpener.__module__, "mixfleet.adapters.desktop")


if __name__ == "__main__":
    unittest.main()
