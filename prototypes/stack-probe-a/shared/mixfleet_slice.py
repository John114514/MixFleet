"""Platform-neutral vertical slice for stack probe A (Python shared core + injected adapters).

This module is the *same Python code* on desktop (CPython 3.13) and Android
(Chaquopy). It only imports the platform-neutral part of the MixFleet shared core
(``planner`` / ``builder`` / ``platforms`` / ``states`` / ``schema_lite``) plus the
standard library. All platform work (material import, media probe, render,
publish engine, clock) is reached through an injected ``adapters`` object whose
methods take/return JSON strings, so a Kotlin object can be passed straight in
from Chaquopy and a plain Python object works on desktop.

Boundary (adapters) contract — every method returns a JSON string:
    importMaterial(name: str) -> {"path", "bytes", "source"}
    probe(mediaPath: str) -> {"duration", "width", "height", "has_audio", "has_video", "fps"}
    render(specJson: str, outputPath: str, workdir: str) -> {"duration", "width", "height", "has_audio", "size", "engine"}
    publish(payloadJson: str) -> {"status", "returncode", "output"}
    nowIso() -> "2026-12-22T20:00:00+08:00"
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from typing import Any

from mixfleet.contracts import states
from mixfleet.contracts.schema_lite import validate as validate_schema
from mixfleet.pipeline import builder, planner
from mixfleet.publish import platforms

SLICE_CONTRACT = "mixfleet.stack-probe.slice-result"
SLICE_VERSION = 1

MSG_OK_IMMEDIATE = "发布成功，平台已受理。"
MSG_OK_SCHEDULED = "平台已受理，已按定时时间提交。"
MSG_CANCELLED = "已手动停止发布。"


class SliceAssertionError(AssertionError):
    pass


class _Boundary:
    """Counts bridge calls and serialized bytes between the Python core and adapters."""

    def __init__(self, adapters: Any):
        self.adapters = adapters
        self.calls: list[dict[str, Any]] = []

    def call(self, method: str, *args: str) -> Any:
        fn = getattr(self.adapters, method)
        req_bytes = sum(len(a.encode("utf-8")) for a in args if isinstance(a, str))
        started = time.perf_counter()
        raw = fn(*args)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        self.calls.append(
            {
                "method": method,
                "request_bytes": req_bytes,
                "response_bytes": len(text.encode("utf-8")),
                "elapsed_ms": round(elapsed_ms, 3),
            }
        )
        return json.loads(text)


def _plan_view(cfg: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """``mixfleet.mix-plan`` contract view (same projection as LegacyMixSeam.contract_plan)."""
    options = {
        "count": cfg["count"],
        "aspect": cfg["aspect"],
        "resolution": cfg["resolution"],
        "transition": cfg["transition"],
        "transition_duration": cfg["transition_duration"],
        "title_mode": cfg["title_mode"],
        "titles": list(cfg["titles"]),
        "bgm": bool(cfg["bgm_dir"]),
        "bgm_volume": cfg["bgm_volume"],
        "original_volume": cfg["original_volume"],
        "variant_mirror": bool(cfg["variant_mirror"]),
        "variant_color": bool(cfg["variant_color"]),
        "variant_speed": bool(cfg["variant_speed"]),
        "speed_factor": cfg["speed_factor"],
        "name_prefix": cfg["name_prefix"],
    }
    items = []
    for item in plan["items"]:
        items.append(
            {
                "index": item["index"],
                "filename": item["filename"],
                "title": item["title"],
                "segments": [
                    {"role": seg["role"], "material": os.path.basename(seg["file"])} for seg in item["segments"]
                ],
                "variant": {
                    "mirror": bool(item["variant"].get("mirror", False)),
                    "color": bool(item["variant"].get("color", False)),
                    "speed": float(item["variant"].get("speed", 1.0)),
                },
                "bgm": os.path.basename(item["bgm"]) if item.get("bgm") else None,
                "combo_index": item["combo_index"],
                "cycle": item["cycle"],
            }
        )
    return {
        "contract": "mixfleet.mix-plan",
        "version": 1,
        "options": options,
        "items": items,
        "summary": plan["summary"],
    }


def _receipt_view(receipt: dict[str, Any], spec: platforms.PlatformSpec) -> dict[str, Any]:
    """``mixfleet.publish-receipt`` v1 view (same fields as LegacyPublishSeam.receipt_view)."""
    status = receipt.get("status", "pending")
    attempts = []
    for raw in receipt.get("attempts") or []:
        attempts.append(
            {
                "started_at": str(raw.get("started_at") or ""),
                "finished_at": raw.get("finished_at"),
                "status": raw.get("status")
                if raw.get("status") in ("running", "success", "failed", "blocked", "cancelled")
                else "failed",
                "returncode": raw.get("returncode"),
                "message": str(raw.get("message") or ""),
            }
        )
    return {
        "id": receipt["id"],
        "platform": receipt["platform"],
        "platform_name": receipt.get("platform_name") or spec.name,
        "account_id": receipt["account_id"],
        "alias": receipt["alias"],
        "status": status,
        "message": str(receipt.get("message") or ""),
        "hint": str(receipt.get("hint") or ""),
        "schedule": str(receipt.get("schedule") or ""),
        "returncode": receipt.get("returncode"),
        "outcome_unknown": bool(
            receipt.get(
                "outcome_unknown",
                states.receipt_outcome_unknown(
                    status, message=str(receipt.get("message") or ""), hint=str(receipt.get("hint") or "")
                ),
            )
        ),
        "attempts": attempts,
        "started_at": receipt.get("started_at"),
        "finished_at": receipt.get("finished_at"),
    }


def _parse_now(iso_text: str) -> datetime:
    text = (iso_text or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def _fail(message: str, hint: str = "") -> dict[str, Any]:
    return {"ok": False, "error": message, "hint": hint}


def run_slice(
    fixture: dict[str, Any] | str,
    adapters: Any,
    workdir: str,
    schemas: dict[str, Any] | None = None,
    *,
    task_id: str = "probe_task",
) -> dict[str, Any]:
    """Run the shared slice and return a JSON-serializable result report.

    Raises ``SliceAssertionError`` when a contract expectation is violated so the
    caller (desktop CLI or Android UI) can surface a hard failure instead of a
    silently wrong receipt.
    """
    if isinstance(fixture, str):
        fixture = json.loads(fixture)
    if isinstance(schemas, str):
        schemas = json.loads(schemas)
    schemas = schemas or {}
    os.makedirs(workdir, exist_ok=True)
    bridge = _Boundary(adapters)
    report: dict[str, Any] = {
        "contract": SLICE_CONTRACT,
        "version": SLICE_VERSION,
        "id": fixture.get("id", "slice"),
        "ok": False,
        "steps": {},
        "task_log": [],
        "transitions": [],
        "boundary_calls": [],
        "timings_ms": {},
    }
    seq = 0

    def log_event(task_kind: str, event: str, **extra: Any) -> None:
        nonlocal seq
        seq += 1
        entry = {
            "contract": "mixfleet.task-log-event",
            "version": 1,
            "seq": seq,
            "at": adapters_now(),
            "task_id": task_id,
            "task_kind": task_kind,
            "event": event,
        }
        entry.update(extra)
        if "task-log-event.v1.schema.json" in schemas:
            errs = validate_schema(entry, schemas["task-log-event.v1.schema.json"])
            if errs:
                raise SliceAssertionError("task-log-event schema: " + "; ".join(errs))
        report["task_log"].append(entry)

    def adapters_now() -> str:
        return bridge.call("nowIso")

    def transition(kind: str, src: str, dst: str) -> None:
        if not states.can_transition(kind, src, dst):
            raise SliceAssertionError(f"illegal {kind} transition {src} -> {dst}")
        report["transitions"].append({"kind": kind, "from": src, "to": dst})

    try:
        t0 = time.perf_counter()

        # 1) import one local material -------------------------------------
        material = fixture["material"]
        imported = bridge.call("importMaterial", material["name"])
        material_path = str(imported["path"])
        if not material_path or not os.path.isfile(material_path):
            raise SliceAssertionError(f"imported material missing: {material_path!r}")
        bodies_dir = os.path.dirname(material_path)
        report["steps"]["import"] = {
            "logical_name": material["name"],
            "imported_name": os.path.basename(material_path),
            "bytes": int(imported.get("bytes") or os.path.getsize(material_path)),
            "source": imported.get("source", ""),
        }
        t_import = time.perf_counter()

        # 2) probe ---------------------------------------------------------
        probe = bridge.call("probe", material_path)
        exp_probe = material["expected"]
        for key in ("width", "height", "has_audio"):
            if probe.get(key) != exp_probe[key]:
                raise SliceAssertionError(f"probe {key}={probe.get(key)!r}, expected {exp_probe[key]!r}")
        if abs(float(probe["duration"]) - float(exp_probe["duration"])) > float(exp_probe.get("duration_tolerance", 0.05)):
            raise SliceAssertionError(f"probe duration={probe['duration']!r}, expected {exp_probe['duration']!r}")
        report["steps"]["probe"] = {
            "duration": round(float(probe["duration"]), 3),
            "width": int(probe["width"]),
            "height": int(probe["height"]),
            "has_audio": bool(probe["has_audio"]),
            "has_video": bool(probe.get("has_video", True)),
            "fps": float(probe.get("fps") or 0.0),
        }
        t_probe = time.perf_counter()

        # 3) plan (shared core) -------------------------------------------
        raw_cfg = dict(fixture["mix"]["options"])
        raw_cfg["bodies_dir"] = bodies_dir
        cfg = planner.normalize_config(raw_cfg)
        plan = planner.build_plan(cfg)
        plan_view = _plan_view(cfg, plan)
        if "mix-plan.v1.schema.json" in schemas:
            errs = validate_schema(plan_view, schemas["mix-plan.v1.schema.json"])
            if errs:
                raise SliceAssertionError("mix-plan schema: " + "; ".join(errs))
        exp_mix = fixture["mix"]["expect"]
        if len(plan_view["items"]) != 1:
            raise SliceAssertionError(f"plan produced {len(plan_view['items'])} items, expected 1")
        item_view = plan_view["items"][0]
        if item_view["filename"] != exp_mix["filename"]:
            raise SliceAssertionError(f"plan filename={item_view['filename']!r}, expected {exp_mix['filename']!r}")
        if [s["role"] for s in item_view["segments"]] != list(exp_mix["segment_roles"]):
            raise SliceAssertionError(f"plan roles={[s['role'] for s in item_view['segments']]!r}")
        for seg in item_view["segments"]:
            if seg["material"] != report["steps"]["import"]["imported_name"]:
                raise SliceAssertionError(
                    f"plan segment material={seg['material']!r}, expected imported {report['steps']['import']['imported_name']!r}"
                )
        report["steps"]["plan"] = plan_view
        log_event("mix", "task.created", data={"item_count": 1})
        log_event("mix", "task.started")
        t_plan = time.perf_counter()

        # 4) render spec (shared core) ------------------------------------
        item = plan["items"][0]
        output_path = os.path.join(workdir, item["filename"])
        spec_dir = os.path.join(workdir, "spec")
        spec = builder.build_render_spec(
            ffmpeg_path="<FFMPEG>",
            output_path=output_path,
            workdir=spec_dir,
            cfg=cfg,
            item=item,
            probes=[probe],
            font_path=None,
        )
        if (spec.width, spec.height) != (int(exp_mix["width"]), int(exp_mix["height"])):
            raise SliceAssertionError(f"render size={spec.width}x{spec.height}, expected {exp_mix['width']}x{exp_mix['height']}")
        if abs(float(spec.expected_duration) - float(exp_mix["expected_duration"])) > float(exp_mix.get("duration_tolerance", 0.15)):
            raise SliceAssertionError(f"expected_duration={spec.expected_duration}, expected {exp_mix['expected_duration']}")
        spec_payload = {
            "width": spec.width,
            "height": spec.height,
            "fps": builder.FPS,
            "expected_duration": round(float(spec.expected_duration), 3),
            "filter_complex": spec.filter_complex,
            "args": list(spec.args),
            "output_path": output_path,
        }
        report["steps"]["render_spec"] = {
            "width": spec.width,
            "height": spec.height,
            "fps": builder.FPS,
            "expected_duration": round(float(spec.expected_duration), 3),
            "filter_complex": spec.filter_complex,
            "args": list(spec.args),
        }
        t_spec = time.perf_counter()

        # 5) render (platform adapter) ------------------------------------
        render_step_key = states.render_step_key(task_id, int(item["index"]))
        log_event("mix", "step.started", step_key=render_step_key, attempt=1)
        rendered = bridge.call("render", json.dumps(spec_payload, ensure_ascii=False), output_path, workdir)
        if not os.path.isfile(output_path) or os.path.getsize(output_path) <= 0:
            raise SliceAssertionError(f"render output missing/empty: {output_path}")
        if (int(rendered["width"]), int(rendered["height"])) != (spec.width, spec.height):
            raise SliceAssertionError(
                f"render output size={rendered['width']}x{rendered['height']}, expected {spec.width}x{spec.height}"
            )
        if abs(float(rendered["duration"]) - float(spec.expected_duration)) > float(exp_mix.get("duration_tolerance", 0.15)):
            raise SliceAssertionError(
                f"render output duration={rendered['duration']}, expected {spec.expected_duration}"
            )
        report["steps"]["render"] = {
            "output_name": os.path.basename(output_path),
            "bytes": int(rendered.get("size") or os.path.getsize(output_path)),
            "duration": round(float(rendered["duration"]), 3),
            "width": int(rendered["width"]),
            "height": int(rendered["height"]),
            "has_audio": bool(rendered.get("has_audio", True)),
            "engine": str(rendered.get("engine") or ""),
        }
        log_event("mix", "step.succeeded", step_key=render_step_key, attempt=1)
        log_event("mix", "task.completed")
        t_render = time.perf_counter()

        # 6) publish through PublishEnginePort + receipt state machine ----
        pub = fixture["publish"]
        pspec = platforms.get_platform(pub["platform"])
        title, desc, tags = platforms.validate_publish_fields(pspec, pub["title"], pub["desc"], pub["tags"])
        now = _parse_now(adapters_now())
        schedule = platforms.validate_schedule(pspec, pub.get("schedule", ""), now)
        log_event("publish", "task.created", data={"platform": pspec.key})
        log_event("publish", "task.started")
        receipt: dict[str, Any] = {
            "id": f"rcpt_{task_id}",
            "platform": pspec.key,
            "platform_name": pspec.name,
            "account_id": pub["account_id"],
            "alias": pub["alias"],
            "status": "pending",
            "message": "等待发布",
            "hint": "",
            "schedule": schedule,
            "returncode": None,
            "attempts": [],
            "started_at": None,
            "finished_at": None,
        }
        started_iso = adapters_now()
        transition("receipt", "pending", "running")
        receipt["status"] = "running"
        receipt["started_at"] = started_iso
        receipt["attempts"].append(
            {"started_at": started_iso, "finished_at": None, "status": "running", "returncode": None, "message": "正在提交到平台，请稍候……"}
        )
        publish_step_key = states.publish_step_key(task_id, receipt["id"])
        log_event("publish", "step.started", step_key=publish_step_key, attempt=1)
        payload = {
            "platform": pspec.key,
            "account": pub["alias"],
            "video_ref": output_path,
            "title": title,
            "desc": desc,
            "tags": tags,
            "schedule": schedule,
        }
        engine_result = bridge.call("publish", json.dumps(payload, ensure_ascii=False))
        finished_iso = adapters_now()
        engine_status = str(engine_result.get("status") or "failed")
        if engine_status == "success":
            receipt["status"] = "success"
            receipt["message"] = MSG_OK_SCHEDULED if schedule else MSG_OK_IMMEDIATE
            receipt["hint"] = ""
        elif engine_status == "cancelled":
            receipt["status"] = "cancelled"
            receipt["message"] = MSG_CANCELLED
            receipt["hint"] = ""
        else:
            receipt["status"] = "failed"
            output_text = str(engine_result.get("output") or "")
            receipt["message"] = "发布失败，平台未确认受理。"
            receipt["hint"] = output_text.strip()[:300]
        transition("receipt", "running", receipt["status"])
        receipt["returncode"] = engine_result.get("returncode")
        receipt["finished_at"] = finished_iso
        receipt["attempts"][-1].update(
            {"finished_at": finished_iso, "status": receipt["status"], "returncode": receipt["returncode"], "message": receipt["message"]}
        )
        view = _receipt_view(receipt, pspec)
        if "publish-receipt.v1.schema.json" in schemas:
            errs = validate_schema(view, schemas["publish-receipt.v1.schema.json"])
            if errs:
                raise SliceAssertionError("publish-receipt schema: " + "; ".join(errs))
        exp_pub = pub["expect"]
        if view["status"] != exp_pub["status"]:
            raise SliceAssertionError(f"receipt status={view['status']!r}, expected {exp_pub['status']!r}")
        if view["outcome_unknown"] != exp_pub["outcome_unknown"]:
            raise SliceAssertionError(f"receipt outcome_unknown={view['outcome_unknown']!r}")
        if tags != list(exp_pub.get("tags", tags)):
            raise SliceAssertionError(f"tags={tags!r}, expected {exp_pub.get('tags')!r}")
        if title != exp_pub.get("title", title):
            raise SliceAssertionError(f"title={title!r}, expected {exp_pub.get('title')!r}")
        log_event("publish", "step.succeeded", step_key=publish_step_key, attempt=1)
        log_event("publish", "task.completed")
        report["steps"]["publish"] = {
            "payload": {k: payload[k] for k in ("platform", "account", "title", "desc", "tags", "schedule")},
            "video_ref_name": os.path.basename(output_path),
            "receipt": view,
        }
        t_publish = time.perf_counter()

        report["timings_ms"] = {
            "import": round((t_import - t0) * 1000.0, 2),
            "probe": round((t_probe - t_import) * 1000.0, 2),
            "plan": round((t_plan - t_probe) * 1000.0, 2),
            "render_spec": round((t_spec - t_plan) * 1000.0, 2),
            "render": round((t_render - t_spec) * 1000.0, 2),
            "publish": round((t_publish - t_render) * 1000.0, 2),
            "total": round((t_publish - t0) * 1000.0, 2),
        }
        report["boundary_calls"] = bridge.calls
        report["ok"] = True
        return report
    finally:
        report["boundary_calls"] = bridge.calls


def run_slice_json(fixture: str, adapters: Any, workdir: str, schemas: Any = None) -> str:
    """JSON-in / JSON-out entry point used by the Kotlin/Chaquopy composition root."""
    try:
        return json.dumps(run_slice(fixture, adapters, workdir, schemas), ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - report failures back across the bridge
        import traceback

        return json.dumps(
            {"ok": False, "error": str(exc), "traceback": traceback.format_exc()}, ensure_ascii=False
        )


def recover_persisted_task_json(state_json: str) -> str:
    try:
        return json.dumps(recover_persisted_task(state_json), ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        import traceback

        return json.dumps({"ok": False, "error": str(exc), "traceback": traceback.format_exc()}, ensure_ascii=False)


def recover_persisted_task(state: dict[str, Any] | str) -> dict[str, Any]:
    """Apply the shared crash-recovery rule to a persisted task snapshot.

    Used by the Android composition root after ``force-stop`` to prove that the
    Python core's recovery semantics survive a hard process kill: a task that was
    ``running`` becomes ``interrupted`` (mix: steps retryable; publish: outcome
    unknown, manual confirm).
    """
    if isinstance(state, str):
        state = json.loads(state)
    kind = str(state.get("kind") or "mix_task")
    status = str(state.get("status") or "queued")
    rule = states.recovery_rule(kind, status)
    out = dict(state)
    out["previous_status"] = status
    out["status"] = rule["new_status"]
    out["recovery"] = rule
    out["terminal"] = states.is_terminal(kind, rule["new_status"])
    return out
