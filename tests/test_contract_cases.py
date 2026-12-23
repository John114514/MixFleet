"""Contract cases: drive the legacy desktop seams through platform-neutral JSON cases.

Every case file in ``contracts/cases/`` is executed here against the legacy desktop
implementation (behind ``mixfleet.seams``). Android runners consume the same files
and must produce identical results. Outputs are also validated against the v1 JSON
Schemas in ``contracts/schema/``.
"""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from helpers import FakeSau, make_clip, seeded_library_state

from mixfleet.contracts import migration, states
from mixfleet.contracts.schema_lite import validate as validate_schema
from mixfleet.pipeline.builder import RenderError
from mixfleet.pipeline.planner import MixValidationError
from mixfleet.publish.platforms import PublishValidationError
from mixfleet.seams import (
    LegacyMixSeam,
    LegacyPublishFlowSeam,
    LegacyPublishSeam,
    LegacyRecoverySeam,
    LegacySauSeam,
    LegacySettingsSeam,
    project_state_v1,
)

ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / "contracts" / "cases"
SCHEMA_DIR = ROOT / "contracts" / "schema"


def load_cases(name: str) -> dict:
    return json.loads((CASES_DIR / name).read_text(encoding="utf-8"))


def load_schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def assert_error_contract(test: unittest.TestCase, exc: Exception, spec: dict) -> None:
    message = getattr(exc, "message", str(exc))
    test.assertIn(spec["message_contains"], message)
    if spec.get("hint_required"):
        test.assertTrue(getattr(exc, "hint", ""), f"expected a non-empty hint for error: {message}")


class PlanContractCases(unittest.TestCase):
    def test_plan_cases(self):
        data = load_cases("plan.cases.json")
        seam = LegacyMixSeam()
        schema = load_schema("mix-plan.v1.schema.json")
        for case in data["cases"]:
            with self.subTest(case=case["id"]):
                tmp = Path(tempfile.mkdtemp(prefix="mixfleet_plan_case_"))
                self.addCleanup(shutil.rmtree, tmp, True)
                raw: dict = dict(case["options"])
                materials = case["materials"]
                empty_dirs = case.get("empty_dirs") or []
                for group in ("hooks", "bodies", "endings", "bgm"):
                    target = tmp / group
                    if group in materials:
                        target.mkdir(parents=True, exist_ok=True)
                        for name in materials[group]:
                            (target / name).write_bytes(b"")
                        raw[f"{group}_dir"] = str(target)
                    elif group in empty_dirs:
                        target.mkdir(parents=True, exist_ok=True)
                        raw[f"{group}_dir"] = str(target)
                    elif group == "bodies":
                        raw["bodies_dir"] = str(target)  # intentionally missing -> validation error
                    else:
                        raw[f"{group}_dir"] = ""
                if "expect" in case:
                    actual = seam.contract_plan(raw)
                    self.assertEqual(validate_schema(actual, schema), [])
                    self.assertEqual(
                        {key: actual[key] for key in ("options", "items", "summary")},
                        case["expect"],
                    )
                else:
                    with self.assertRaises(MixValidationError) as ctx:
                        seam.contract_plan(raw)
                    assert_error_contract(self, ctx.exception, case.get("expect_error") or case["error"])


class RenderSpecContractCases(unittest.TestCase):
    def test_render_spec_cases(self):
        data = load_cases("render_spec.cases.json")
        seam = LegacyMixSeam()
        schema = load_schema("render-spec.v1.schema.json")
        for case in data["cases"]:
            with self.subTest(case=case["id"]):
                font = case["font"] if "font" in case else "<FONT>"
                kwargs = dict(config=case["config"], item=case["item"], probes=case["probes"], font=font)
                if "expect" in case:
                    actual = seam.render_spec(**kwargs)
                    self.assertEqual(validate_schema(actual, schema), [])
                    expect = case["expect"]
                    for field in ("width", "height", "expected_duration", "title_file", "title_text"):
                        self.assertEqual(actual[field], expect[field], field)
                    for token in expect.get("args_contains", []):
                        self.assertIn(token, actual["args"])
                    for fragment in expect.get("filter_contains", []):
                        self.assertIn(fragment, actual["filter_complex"])
                    for arg in actual["args"]:
                        if any(tok in arg for tok in ("<ASSETS>", "<OUT>", "<FFMPEG>", "<FONT>")):
                            self.assertNotIn("\\", arg, f"token path must use '/': {arg}")
                else:
                    with self.assertRaises(RenderError) as ctx:
                        seam.render_spec(**kwargs)
                    assert_error_contract(self, ctx.exception, case["expect_error"])


class SettingsContractCases(unittest.TestCase):
    def test_settings_cases(self):
        data = load_cases("settings.cases.json")
        schema = load_schema("settings.v1.schema.json")
        for case in data["cases"]:
            with self.subTest(case=case["id"]):
                tmp = Path(tempfile.mkdtemp(prefix="mixfleet_settings_case_"))
                self.addCleanup(shutil.rmtree, tmp, True)
                seam = LegacySettingsSeam(tmp)
                if case.get("raw_text") is not None:
                    seam.write_raw_text(case["raw_text"])
                if case.get("initial"):
                    seam.update(case["initial"])
                for patch in case.get("updates", []):
                    seam.update(patch)
                contract = seam.read_contract()
                self.assertEqual(validate_schema(contract, schema), [])
                self.assertEqual(contract, case["expect"])
                for key in case.get("forbidden_raw_keys", []):
                    self.assertNotIn(key, seam.read_raw())

    def test_defaults_without_existing_file(self):
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_settings_defaults_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        seam = LegacySettingsSeam(tmp)
        defaults = seam.defaults_raw()
        self.assertFalse(seam.path.exists())
        expected = load_cases("settings.cases.json")["cases"][0]["expect"]
        self.assertEqual({key: defaults[key] for key in expected}, expected)


class PublishContractCases(unittest.TestCase):
    def test_publish_rule_cases(self):
        data = load_cases("publish.cases.json")
        seam = LegacyPublishSeam()

        for p in data["platforms"]:
            with self.subTest(platform=p["key"]):
                info = seam.platform(p["key"])
                for field in ("key", "name", "role", "supports_schedule", "title_max", "tags_max"):
                    self.assertEqual(info[field], p[field], field)

        for case in data["field_cases"]:
            with self.subTest(case=case["id"]):
                if "expect" in case:
                    title, desc, tags = seam.validate_fields(
                        platform=case["platform"], title=case.get("title", ""), desc=case.get("desc", ""), tags=case.get("tags")
                    )
                    self.assertEqual({"title": title, "desc": desc, "tags": tags}, case["expect"])
                else:
                    with self.assertRaises(PublishValidationError) as ctx:
                        seam.validate_fields(
                            platform=case["platform"], title=case.get("title", ""), desc=case.get("desc", ""), tags=case.get("tags")
                        )
                    assert_error_contract(self, ctx.exception, case["expect_error"])

        for case in data["schedule_cases"]:
            with self.subTest(case=case["id"]):
                now = datetime.fromisoformat(case["now"])
                if "expect" in case:
                    self.assertEqual(seam.validate_schedule(platform=case["platform"], value=case["value"], now=now), case["expect"])
                else:
                    with self.assertRaises(PublishValidationError) as ctx:
                        seam.validate_schedule(platform=case["platform"], value=case["value"], now=now)
                    assert_error_contract(self, ctx.exception, case["expect_error"])

        for case in data["alias_cases"]:
            with self.subTest(case=case["id"]):
                if "expect" in case:
                    self.assertEqual(seam.validate_alias(platform=case["platform"], alias=case["alias"]), case["expect"])
                else:
                    with self.assertRaises(PublishValidationError) as ctx:
                        seam.validate_alias(platform=case["platform"], alias=case["alias"])
                    assert_error_contract(self, ctx.exception, case["expect_error"])

        for case in data["hint_cases"]:
            with self.subTest(case=case["id"]):
                message, hint = seam.failure_hint(case["output"], case.get("schedule", ""))
                self.assertTrue(message)
                self.assertTrue(hint)
                for needle in case["expect_contains"]:
                    self.assertTrue(needle in message or needle in hint, f"{needle!r} not in message={message!r} / hint={hint!r}")

    def test_receipt_view_maps_legacy_receipt_to_contract(self):
        data = load_cases("migration_exclusion.cases.json")
        legacy_receipt = data["projection"]["legacy_state_sample"]["publish_tasks"][0]["items"][0]
        view = LegacyPublishSeam().receipt_view(copy.deepcopy(legacy_receipt))
        schema = load_schema("publish-receipt.v1.schema.json")
        self.assertEqual(validate_schema(view, schema), [])
        self.assertTrue(view["outcome_unknown"])
        self.assertNotIn("sau_account", view)
        self.assertNotIn("cookie_file", view)
        self.assertEqual([a["status"] for a in view["attempts"]], ["failed"])

        ok = seam_view_ok = LegacyPublishSeam().receipt_view(
            {
                "id": "r2",
                "platform": "xiaohongshu",
                "account_id": "a2",
                "alias": "小号",
                "status": "success",
                "message": "已提交",
                "hint": "",
                "schedule": "2026-12-23 09:30",
                "returncode": 0,
                "started_at": "2026-01-01T10:00:00+08:00",
                "finished_at": "2026-01-01T10:00:05+08:00",
                "attempts": [],
            }
        )
        self.assertEqual(validate_schema(ok, schema), [])
        self.assertEqual(ok["platform_name"], "小红书")
        self.assertFalse(ok["outcome_unknown"])
        del seam_view_ok


class SauContractCases(unittest.TestCase):
    def test_sau_cases(self):
        data = load_cases("sau.cases.json")
        seam = LegacySauSeam()
        for case in data["argv_cases"]:
            with self.subTest(case=case["id"]):
                kwargs = dict(
                    platform=case["platform"],
                    account=case["account"],
                    video_ref=case.get("video_ref", ""),
                    title=case.get("title", ""),
                    desc=case.get("desc", ""),
                    tags=case.get("tags"),
                    schedule=case.get("schedule", ""),
                )
                if "expect_suffix" in case:
                    self.assertEqual(seam.argv_suffix(case["action"], **kwargs), case["expect_suffix"])
                else:
                    with self.assertRaises(PublishValidationError) as ctx:
                        seam.argv_suffix(case["action"], **kwargs)
                    assert_error_contract(self, ctx.exception, case["expect_error"])
        for case in data["cookie_cases"]:
            with self.subTest(case=case["id"]):
                self.assertEqual(seam.cookie_filename(case["platform"], case["account"]), case["expect"])
        for case in data["qr_cases"]:
            with self.subTest(case=case["id"]):
                self.assertIs(seam.matches_qr(case["platform"], case["account"], case["filename"]), case["expect"])

    def test_sau_engine_receipt_cases(self):
        """Five-platform publish command / receipt mapping through the desktop ACL + fake engine."""
        import os

        from mixfleet.adapters.desktop import DesktopSauPublishEngine
        from mixfleet.publish.sau import SauRuntime

        data = load_cases("sau.cases.json")
        tmp = Path(tempfile.mkdtemp(prefix="mixfleet_sau_engine_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        fake = FakeSau(tmp).start()
        self.addCleanup(fake.stop)
        engine = DesktopSauPublishEngine(
            SauRuntime(command=fake.command(), cookies_dirs=[fake.cookies], env=dict(os.environ))
        )
        for case in data["engine_cases"]:
            with self.subTest(case=case["id"]):
                fake.set_rules([case["rule"]])
                platform, account, action = case["platform"], case["account"], case["action"]
                if action == "publish":
                    payload = engine.publish(
                        platform=platform,
                        account=account,
                        video_ref="<MEDIA>/seed_001.mp4",
                        title="契约标题",
                        desc="契约描述",
                        tags=["契约"],
                        schedule=case.get("schedule", ""),
                        timeout=case.get("timeout"),
                    )
                elif action == "login":
                    payload = engine.login(platform=platform, account=account, timeout=10.0)
                else:
                    payload = engine.check(platform=platform, account=account)
                self.assertEqual(payload["status"], case["expect_status"], payload)
                for token in case.get("expect_argv_contains", []):
                    calls = [c for c in fake.calls() if len(c) > 1 and c[1] == "upload-video" and c[0] == platform]
                    self.assertTrue(calls, f"no recorded {platform} upload call")
                    self.assertIn(token, calls[-1])


class TaskStateContractCases(unittest.TestCase):
    def test_state_vocabulary_and_transitions(self):
        data = load_cases("task_state.cases.json")
        for kind, vocab in data["vocabularies"].items():
            self.assertEqual(list(states.STATES_BY_KIND[kind]), vocab, kind)
        for case in data["transition_cases"]:
            self.assertIs(states.can_transition(case["kind"], case["from"], case["to"]), case["allowed"], case)
        for case in data["terminal_cases"]:
            self.assertIs(states.is_terminal(case["kind"], case["status"]), case["terminal"], case)
        for case in data["recovery_cases"]:
            self.assertEqual(states.recovery_rule(case["kind"], case["status"]), case["expect"], case)
        for case in data["outcome_unknown_cases"]:
            self.assertIs(
                states.receipt_outcome_unknown(case["status"], message=case["message"], hint=case["hint"]),
                case["expect"],
                case,
            )
        for case in data["step_policy_cases"]:
            if case["step_type"] == "render":
                key = states.render_step_key(*case["args"])
                policy = states.STEP_POLICIES["render"]
            else:
                key = states.publish_step_key(*case["args"])
                policy = states.STEP_POLICIES["publish"]
            self.assertEqual(key, case["expect_key"])
            self.assertEqual(policy["execution"], case["expect_execution"])
            self.assertEqual(policy["on_crash_while_running"], case["expect_crash_output"] if "expect_crash_output" in case else case["expect_crash_outcome"])
            self.assertEqual(states.crash_step_outcome(case["step_type"]), case["expect_crash_outcome"])

    def test_active_and_terminal_helpers(self):
        for status in ("queued", "running"):
            self.assertTrue(states.is_active_task(status))
        for status in ("paused", "cancelled", "completed", "partial", "failed", "interrupted"):
            self.assertFalse(states.is_active_task(status))
        self.assertTrue(states.is_terminal("publish_task", "completed"))
        self.assertTrue(states.is_terminal("receipt", "success"))
        self.assertFalse(states.is_terminal("receipt", "failed"))
        self.assertFalse(states.can_transition("unknown_kind", "queued", "running"))


class MigrationExclusionContractCases(unittest.TestCase):
    def test_path_reason_cases(self):
        data = load_cases("migration_exclusion.cases.json")
        for case in data["path_cases"]:
            self.assertEqual(migration.forbidden_path_reason(case["path"]), case["reason"], case)
            hits = migration.find_forbidden_entries([case["path"]])
            if case["reason"] is None:
                self.assertEqual(hits, [])
            else:
                self.assertEqual(hits, [{"path": case["path"], "reason": case["reason"]}])

    def test_manifest_cases(self):
        data = load_cases("migration_exclusion.cases.json")
        schema = load_schema("migration-manifest.v1.schema.json")
        for case in data["manifest_cases"]:
            with self.subTest(case=case["id"]):
                manifest = case["manifest"]
                errors = migration.validate_manifest(manifest, schema=schema)
                if case["expect_valid"]:
                    self.assertEqual(errors, [])
                else:
                    self.assertTrue(errors, f"{case['id']} should be rejected")
                    joined = "\n".join(errors)
                    for needle in case["expect_error_contains"]:
                        self.assertIn(needle, joined)

    def test_build_cases(self):
        data = load_cases("migration_exclusion.cases.json")
        schema = load_schema("migration-manifest.v1.schema.json")
        for case in data["build_cases"]:
            with self.subTest(case=case["id"]):
                if "expect_error_contains" in case:
                    with self.assertRaises(ValueError) as ctx:
                        migration.build_manifest(
                            package_id=case["package_id"], created_at=case["created_at"], source=case["source"], entries=case["entries"]
                        )
                    self.assertIn(case["expect_error_contains"], str(ctx.exception))
                else:
                    manifest = migration.build_manifest(
                        package_id=case["package_id"], created_at=case["created_at"], source=case["source"], entries=case["entries"]
                    )
                    self.assertEqual(migration.validate_manifest(manifest, schema=schema), [])
                    for key, value in case["expect"].items():
                        self.assertEqual(manifest[key], value, key)
                    self.assertEqual(manifest["entries"], case["entries"])

    def test_projection_strips_login_state_and_cookies(self):
        data = load_cases("migration_exclusion.cases.json")
        projection = data["projection"]
        state_schema = load_schema("state.v1.schema.json")
        settings_schema = load_schema("settings.v1.schema.json")

        sample = projection["legacy_state_sample"]
        projected = project_state_v1(copy.deepcopy(sample))
        self.assertEqual(validate_schema(projected, state_schema), [])
        self.assertEqual(set(projected), {"schema_version", "mix_tasks", "publish_tasks", "accounts", "templates", "previews"})
        self.assertEqual(projected["schema_version"], 1)

        allowed_login_prefix_key = projection["allowed_login_prefix_key"]
        forbidden_full = set(projection["forbidden_state_keys"])
        forbidden_substrings = projection["forbidden_substrings_in_keys"]

        def check_keys(value, path="$"):
            if isinstance(value, dict):
                for key, child in value.items():
                    self.assertNotIn(key, forbidden_full, f"{path}.{key}")
                    lower = str(key).lower()
                    if lower != allowed_login_prefix_key:
                        for sub in forbidden_substrings:
                            self.assertNotIn(sub, lower, f"{path}.{key} contains forbidden substring {sub}")
                    check_keys(child, f"{path}.{key}")
            elif isinstance(value, list):
                for i, child in enumerate(value):
                    check_keys(child, f"{path}[{i}]")

        check_keys(projected)
        check_keys(migration.sanitize_state_for_export(copy.deepcopy(sample)))
        self.assertNotIn("login", json.dumps(projected, ensure_ascii=False).replace("login_timeout_seconds", ""))

        account = projected["accounts"][0]
        self.assertEqual(list(account.keys()), projection["expect_account_fields"])
        receipt = projected["publish_tasks"][0]["items"][0]
        self.assertTrue(receipt["outcome_unknown"])
        self.assertNotIn("sau_account", receipt)
        self.assertNotIn("cookie_file", receipt)
        self.assertNotIn("log_tail", projected["mix_tasks"][0]["items"][0])
        self.assertNotIn("cookie", projected["templates"][0])
        self.assertNotIn("storage_state", projected["previews"][0])
        self.assertNotIn("qr_path", projected["previews"][0])

        settings = migration.sanitize_settings_for_export(copy.deepcopy(projection["legacy_settings_sample"]))
        self.assertEqual(validate_schema(settings, settings_schema), [])
        self.assertEqual(list(settings.keys()), projection["expect_settings_keys"])
        for key in settings:
            self.assertEqual(settings[key], projection["legacy_settings_sample"][key])

    def test_strip_excluded_keeps_login_timeout_seconds(self):
        cleaned = migration.strip_excluded(
            {
                "login_timeout_seconds": 180,
                "login_status": "x",
                "login": {"qr_path": "a"},
                "nested": {"cookie_jar": "x", "safe": 1, "sau_account": "a"},
                "list": [{"access_token": "t", "keep": True}],
            }
        )
        self.assertEqual(cleaned, {"login_timeout_seconds": 180, "nested": {"safe": 1}, "list": [{"keep": True}]})

    def test_unknown_account_fields_dropped(self):
        self.assertEqual(
            migration.sanitize_account({"id": "a", "platform": "douyin", "alias": "主号", "status": "valid", "sau_account": "x"}),
            {"id": "a", "platform": "douyin", "alias": "主号", "status": "valid"},
        )
        self.assertEqual(migration.sanitize_account("not-a-dict"), {})


class RecoveryContractCases(unittest.TestCase):
    def test_recovery_seam_maps_persisted_statuses(self):
        seam = LegacyRecoverySeam()
        cases = load_cases("task_state.cases.json")["recovery_cases"]
        by_key = {(c["kind"], c["status"]): c["expect"] for c in cases}

        mix_state = {
            "version": 1,
            "mix_tasks": [
                {"id": "mix_running", "name": "运行中", "status": "running", "output_dir": "", "items": [
                    {"index": 1, "filename": "a.mp4", "status": "running"},
                    {"index": 2, "filename": "b.mp4", "status": "success"},
                ]},
                {"id": "mix_queued", "name": "排队", "status": "queued", "output_dir": "", "items": [
                    {"index": 1, "filename": "c.mp4", "status": "pending"},
                ]},
                {"id": "mix_paused", "name": "暂停", "status": "paused", "output_dir": "", "items": []},
                {"id": "mix_done", "name": "完成", "status": "completed", "output_dir": "", "items": [
                    {"index": 1, "filename": "d.mp4", "status": "success"},
                ]},
            ],
            "publish_tasks": [
                {"id": "pub_running", "status": "running", "video_task_id": "mix_done", "video_index": 1, "items": [
                    {"id": "rc1", "platform": "douyin", "account_id": "a1", "alias": "主号", "status": "running"},
                    {"id": "rc2", "platform": "douyin", "account_id": "a1", "alias": "主号", "status": "success"},
                ]},
                {"id": "pub_queued", "status": "queued", "video_task_id": "mix_done", "video_index": 1, "items": [
                    {"id": "rc3", "platform": "douyin", "account_id": "a1", "alias": "主号", "status": "pending"},
                ]},
            ],
            "accounts": [],
            "templates": [],
            "previews": [
                {"id": "pv_q", "status": "queued", "created_at": "", "filename": "p.mp4"},
                {"id": "pv_r", "status": "running", "created_at": "", "filename": "p.mp4"},
                {"id": "pv_ready", "status": "ready", "created_at": "", "filename": "p.mp4"},
            ],
            "login": {
                "acc_checking": {"status": "running", "qr_path": "", "qr_found": False, "log_tail": []},
            },
        }
        after = seam.recover(mix_state)
        mix_by_id = {t["id"]: t for t in after["mix_tasks"]}
        self.assertEqual(mix_by_id["mix_running"]["status"], by_key[("mix_task", "running")]["new_status"])
        self.assertEqual(mix_by_id["mix_queued"]["status"], "queued")
        self.assertEqual(mix_by_id["mix_paused"]["status"], "paused")
        self.assertEqual(mix_by_id["mix_done"]["status"], "completed")
        items_running = {it["index"]: it for it in mix_by_id["mix_running"]["items"]}
        self.assertNotEqual(items_running[1]["status"], "running")
        self.assertNotEqual(items_running[1]["status"], "success")
        self.assertEqual(items_running[2]["status"], "success")

        pub_by_id = {t["id"]: t for t in after["publish_tasks"]}
        self.assertEqual(pub_by_id["pub_running"]["status"], by_key[("publish_task", "running")]["new_status"])
        self.assertEqual(pub_by_id["pub_queued"]["status"], "queued")
        rc_running = {r["id"]: r for r in pub_by_id["pub_running"]["items"]}
        self.assertNotEqual(rc_running["rc1"]["status"], "running")
        self.assertNotEqual(rc_running["rc1"]["status"], "success")
        self.assertEqual(rc_running["rc1"]["status"], "failed")
        self.assertIn("结果未知", rc_running["rc1"]["message"])
        self.assertEqual(rc_running["rc2"]["status"], "success")

        previews = {p["id"]: p for p in after["previews"]}
        self.assertEqual(previews["pv_q"]["status"], by_key[("preview", "queued")]["new_status"])
        self.assertEqual(previews["pv_r"]["status"], by_key[("preview", "running")]["new_status"])
        self.assertEqual(previews["pv_ready"]["status"], "ready")

        login_entry = after.get("login", {}).get("acc_checking") or {}
        self.assertNotEqual(login_entry.get("status"), "running")

        projected = seam.recover_v1(mix_state)
        self.assertEqual(projected["schema_version"], 1)
        self.assertTrue(projected["publish_tasks"][0]["items"][0]["outcome_unknown"])
        self.assertNotIn("log_tail", json.dumps(projected, ensure_ascii=False))


class PublishFlowContractCases(unittest.TestCase):
    """End-to-end legacy publish flow driven through LegacyPublishFlowSeam + fake sau CLI."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mixfleet_flow_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake = FakeSau(self.tmp).start()
        self.addCleanup(self.fake.stop)
        self.video = make_clip(self.tmp / "videos" / "seed_001.mp4", 1.2, size="320x240", color="red")
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir()
        (self.data_dir / "state.json").write_text(
            json.dumps(seeded_library_state(self.video, "种子标题"), ensure_ascii=False), encoding="utf-8"
        )
        self.seam = LegacyPublishFlowSeam(
            self.data_dir,
            settings={
                "min_interval_minutes": 0,
                "max_per_account_per_day": 50,
            },
        )
        self.addCleanup(self.seam.close)
        self.receipt_schema = load_schema("publish-receipt.v1.schema.json")

    def _login(self, account_id: str) -> None:
        self.seam.start_login(account_id)
        self.seam.wait_account(account_id, status="valid", login_status="succeeded", timeout=30.0)

    def test_success_receipt_matches_contract_schema(self):
        self.fake.set_rules(
            [
                {"match": ["douyin", "login"], "write_qr": True, "returncode": 0},
                {"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"},
            ]
        )
        account = self.seam.add_account("douyin", "主号")
        self._login(account["id"])
        task_id = self.seam.publish(
            {
                "video_task_id": "mix_seed",
                "video_index": 1,
                "targets": [{"platform": "douyin", "account_id": account["id"]}],
                "title": "合约标题",
                "desc": "合约描述",
                "tags": "#测试, 生活",
            }
        )
        task = self.seam.wait_publish_task(task_id, timeout=30.0)
        self.assertEqual(task["status"], "completed")
        views = self.seam.receipt_views(task_id)
        self.assertEqual(len(views), 1)
        for view in views:
            self.assertEqual(validate_schema(view, self.receipt_schema), [])
        view = views[0]
        self.assertEqual(view["platform"], "douyin")
        self.assertEqual(view["platform_name"], "抖音")
        self.assertEqual(view["alias"], "主号")
        self.assertEqual(view["status"], "success")
        self.assertFalse(view["outcome_unknown"])
        self.assertEqual(view["returncode"], 0)
        self.assertEqual([a["status"] for a in view["attempts"]], ["success"])
        uploads = [c for c in self.fake.calls() if c[:2] == ["douyin", "upload-video"]]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0][uploads[0].index("--title") + 1], "合约标题")
        self.assertEqual(uploads[0][uploads[0].index("--tags") + 1], "测试,生活")

    def test_failed_receipt_is_not_outcome_unknown_and_retry_only_failed(self):
        self.fake.set_rules(
            [
                {"match": ["douyin", "login"], "write_qr": True, "returncode": 0},
                {"match": ["xiaohongshu", "login"], "write_qr": True, "returncode": 0},
                {"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"},
                {"match": ["xiaohongshu", "upload-video"], "returncode": 1, "stderr": "video format not accepted", "stdout": ""},
            ]
        )
        dy = self.seam.add_account("douyin", "主号")
        xhs = self.seam.add_account("xiaohongshu", "小号")
        self.seam.start_login(dy["id"])
        self.seam.start_login(xhs["id"])
        self.seam.wait_account(dy["id"], status="valid", login_status="succeeded", timeout=30.0)
        self.seam.wait_account(xhs["id"], status="valid", login_status="succeeded", timeout=30.0)
        task_id = self.seam.publish(
            {
                "video_task_id": "mix_seed",
                "video_index": 1,
                "targets": [
                    {"platform": "douyin", "account_id": dy["id"]},
                    {"platform": "xiaohongshu", "account_id": xhs["id"]},
                ],
                "title": "部分成功",
            }
        )
        task = self.seam.wait_publish_task(task_id, timeout=30.0)
        self.assertEqual(task["status"], "partial")
        views = {v["platform"]: v for v in self.seam.receipt_views(task_id)}
        for view in views.values():
            self.assertEqual(validate_schema(view, self.receipt_schema), [])
        self.assertEqual(views["douyin"]["status"], "success")
        self.assertEqual(views["xiaohongshu"]["status"], "failed")
        self.assertFalse(views["xiaohongshu"]["outcome_unknown"])
        self.assertIn("video format not accepted", views["xiaohongshu"]["message"])
        self.assertIn("格式", views["xiaohongshu"]["hint"])
        self.assertIn("平台限制", views["xiaohongshu"]["hint"])
        self.assertEqual([a["status"] for a in views["xiaohongshu"]["attempts"]], ["failed"])

        # Retrying after a definite failure reruns only the failed receipt.
        self.fake.set_rules([{"match": ["xiaohongshu", "upload-video"], "returncode": 0, "stdout": "upload submitted"}])
        self.seam.retry_publish_task(task_id)
        task = self.seam.wait_publish_task(task_id, timeout=30.0)
        self.assertEqual(task["status"], "completed")
        views = {v["platform"]: v for v in self.seam.receipt_views(task_id)}
        self.assertEqual(views["xiaohongshu"]["status"], "success")
        self.assertEqual([a["status"] for a in views["xiaohongshu"]["attempts"]], ["failed", "success"])
        self.assertEqual(len([c for c in self.fake.calls() if c[:2] == ["douyin", "upload-video"]]), 1)

    def test_schedule_rejected_and_rate_limited_by_legacy_checks(self):
        self.fake.set_rules([{"match": ["douyin", "login"], "write_qr": True, "returncode": 0}])
        account = self.seam.add_account("douyin", "主号")
        self._login(account["id"])
        self.seam.update_settings({"min_interval_minutes": 10, "max_per_account_per_day": 5})
        schedule = (datetime.now().astimezone() + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        bjh = self.seam.add_account("baijiahao", "百家号")
        with self.assertRaises(Exception) as ctx_sched:
            self.seam.publish(
                {
                    "video_task_id": "mix_seed",
                    "video_index": 1,
                    "targets": [{"platform": "baijiahao", "account_id": bjh["id"]}],
                    "title": "定时",
                    "schedule": schedule,
                }
            )
        self.assertIn("不支持定时", getattr(ctx_sched.exception, "message", str(ctx_sched.exception)))

        self.fake.set_rules([{"match": ["douyin", "upload-video"], "returncode": 0, "stdout": "upload submitted"}])
        task_id = self.seam.publish(
            {
                "video_task_id": "mix_seed",
                "video_index": 1,
                "targets": [{"platform": "douyin", "account_id": account["id"]}],
                "title": "第一条",
            }
        )
        self.seam.wait_publish_task(task_id, timeout=30.0)
        with self.assertRaises(Exception) as ctx_rate:
            self.seam.publish(
                {
                    "video_task_id": "mix_seed",
                    "video_index": 1,
                    "targets": [{"platform": "douyin", "account_id": account["id"]}],
                    "title": "第二条",
                }
            )
        self.assertEqual(getattr(ctx_rate.exception, "code", ""), "rate_limited")


if __name__ == "__main__":
    unittest.main()
