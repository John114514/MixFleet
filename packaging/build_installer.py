"""Build the Windows installer for MixFleet: dist/MixFleet-<version>-win64-setup.exe.

What it does (repeatable, no admin rights needed on the build machine):
  1. stages app.py + mixfleet + brand.json + LICENSE/NOTICE/README and the bundled runtime
     (embedded Python, FFmpeg/FFprobe, and either the pwshim launcher-bridge or a real
     Chromium when --bundle-chromium is used) into build/installer/stage;
  2. compiles the native Go launcher (packaging/launcher, native WebView2 shell) with
     icon/manifest/version resources, and the Playwright browser shim (packaging/pwshim);
  3. compiles packaging/installer/MixFleet.iss with Inno Setup (ISCC) into dist/;
  4. writes a .sha256 file next to the installer;
  5. smoke-tests the staged launcher (start -> /api/health -> bundled FFmpeg detected -> --quit).

Window/browser defaults (issue 08):
  - default installer SHIPS the locked Chromium (rev1208) at
    runtime/chromium/chromium-1208/chrome-win64/ for the publish engine
    (target size ≤ 250 MiB; pass --allow-oversize to lift the guard);
  - pass --system-browser-only (or MIXFLEET_SYSTEM_BROWSER_ONLY=1) for the old
    smaller build: the slot holds the pwshim launcher-bridge forwarding
    social-auto-upload's patchright launches to system Chrome/Edge; the UI
    still runs in the system WebView2 runtime in both modes;
  - runtime/pwshim/pwshim.exe ships in BOTH modes so the in-app browser
    resolver can materialize a system-browser fallback slot when the bundled
    browser is removed/renamed or fails its preflight probe.

Usage:
    python packaging/build_installer.py ^
      --go D:\\tools\\go\\bin\\go.exe --goversioninfo D:\\tools\\gobin\\goversioninfo.exe ^
      --iscc D:\\tools\\InnoSetup7\\ISCC.exe

Inputs default to the same locations as packaging/build_portable.py
(<root>/runtime/..., D:/MixFleetDev/...); override with --python-embed / --ffmpeg-bin / --chromium-dir.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
ROOT = PACKAGING.parent
sys.path.insert(0, str(PACKAGING))
import build_portable as bp  # noqa: E402  (shared version/pth/ignore helpers)
import sau_bundle  # noqa: E402  (vendored publish runtime staging)

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def find_tool(explicit: str, env_name: str, names: tuple[str, ...], extra_candidates: tuple[str, ...] = ()) -> str | None:
    if explicit:
        return explicit if Path(explicit).is_file() else None
    env_value = os.environ.get(env_name, "").strip()
    if env_value and Path(env_value).is_file():
        return env_value
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for candidate in extra_candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def stage_files(stage: Path, args: argparse.Namespace) -> None:
    """Copy app + runtime into the installer stage directory."""
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    for name in ("app.py", "brand.json", "LICENSE", "NOTICE.md", "README.md"):
        shutil.copy2(ROOT / name, stage / name)
    shutil.copytree(ROOT / "mixfleet", stage / "mixfleet", ignore=bp.IGNORE)
    json.loads((stage / "brand.json").read_text(encoding="utf-8"))  # fail early on broken brand config

    runtime = stage / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)

    # Embedded Python
    shutil.copytree(args.python_embed, runtime / "python", ignore=bp.IGNORE)
    bp.write_portable_pth(runtime / "python")
    if not (runtime / "python" / "python.exe").is_file():
        raise SystemExit(f"python.exe not found in {args.python_embed}")

    # FFmpeg / FFprobe (+ license files when available)
    ffmpeg_bin = runtime / "ffmpeg" / "bin"
    ffmpeg_bin.mkdir(parents=True, exist_ok=True)
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        source = args.ffmpeg_bin / name
        if not source.is_file():
            raise SystemExit(f"missing {source}")
        shutil.copy2(source, ffmpeg_bin / name)
    for name in ("LICENSE", "README.txt"):
        source = args.ffmpeg_license_dir / name
        if source.is_file():
            shutil.copy2(source, runtime / "ffmpeg" / name)

    # Browser layout for social-auto-upload (patchright channel="chromium"), which looks for
    # PLAYWRIGHT_BROWSERS_PATH/chromium-1208/chrome-win64/chrome.exe.
    #   default: pwshim forwards Playwright launches to system Chrome / Edge (no bundled browser)
    #   --bundle-chromium: a real browser is shipped there for offline self-contained installs
    chromium_dir = runtime / "chromium" / "chromium-1208" / "chrome-win64"
    chromium_dir.mkdir(parents=True, exist_ok=True)
    if args.bundle_chromium:
        if args.chromium_dir is None:
            raise SystemExit("bundled build needs --chromium-dir (a chrome-win64 directory) or MIXFLEET_CHROMIUM_DIR")
        shutil.copytree(args.chromium_dir, chromium_dir, ignore=bp.IGNORE, dirs_exist_ok=True)
        if not (chromium_dir / "chrome.exe").is_file():
            raise SystemExit(f"chrome.exe not found in {args.chromium_dir}")
    else:
        shutil.copy2(args.pwshim_exe, chromium_dir / "chrome.exe")
        (runtime / "chromium" / ".mixfleet-shim").write_text(
            "runtime/chromium/chromium-1208/chrome-win64/chrome.exe is MixFleet's pwshim\n"
            "forwarding social-auto-upload (patchright) browser launches to system Chrome/Edge.\n",
            encoding="utf-8",
        )
    for marker in ("INSTALLATION_COMPLETE", "DEPENDENCIES_VALIDATED"):
        (runtime / "chromium" / "chromium-1208" / marker).write_text("", encoding="utf-8")

    # Issue 08: ship the shim separately in BOTH modes — the in-app browser
    # resolver copies it into the chromium-1208 slot when it falls back to a
    # system browser (bundled browser removed/renamed or failed its probe).
    shim_runtime = runtime / "pwshim"
    shim_runtime.mkdir(parents=True, exist_ok=True)
    shutil.copy2(args.pwshim_exe, shim_runtime / "pwshim.exe")

    # Shared core (issue #14): the native library the desktop composition root runs on.
    core_dll = Path(args.shared_core_dll)
    if not core_dll.is_file():
        raise SystemExit(f"shared core library missing: {core_dll}")
    core_dir = runtime / "core"
    core_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(core_dll, core_dir / core_dll.name)
    print(f"staged shared core: runtime/core/{core_dll.name} ({core_dll.stat().st_size} bytes)")

    # Vendored publish engine (social-auto-upload) + publish-runtime.lock (issue 07).
    args.sau_stage = sau_bundle.stage_sau(stage, python_exe=runtime / "python" / "python.exe", wheelhouse=args.sau_wheelhouse)


def write_versioninfo(version: str, target: Path) -> None:
    template = (PACKAGING / "launcher" / "versioninfo.template.json").read_text(encoding="utf-8")
    parts = [int(x) for x in re.findall(r"\d+", version)[:3]]
    while len(parts) < 3:
        parts.append(0)
    filled = (
        template.replace("__MAJOR__", str(parts[0]))
        .replace("__MINOR__", str(parts[1]))
        .replace("__PATCH__", str(parts[2]))
        .replace("__BUILD__", "0")
        .replace("__VERSION__", version)
    )
    json.loads(filled)  # validate before handing to goversioninfo
    target.write_text(filled, encoding="utf-8")


def go_env(build_dir: Path) -> dict:
    env = dict(os.environ)
    env.setdefault("GOCACHE", str(build_dir / ".go-cache"))
    # Prefer the prepared offline module cache used on the build machine; fall back to a
    # private GOPATH so a clean checkout downloads modules through the normal Go proxy.
    prepared_cache = Path(r"D:\tools\gopath\pkg\mod")
    if not env.get("GOMODCACHE") and prepared_cache.is_dir():
        env["GOMODCACHE"] = str(prepared_cache)
    else:
        env.setdefault("GOPATH", str(build_dir / ".go-path"))
    env["CGO_ENABLED"] = "0"
    env["GOOS"] = "windows"
    env["GOARCH"] = "amd64"
    env["GOTOOLCHAIN"] = "local"
    return env


def build_pwshim(args: argparse.Namespace, build_dir: Path) -> Path:
    """Compile packaging/pwshim into build_dir/pwshim.exe (Playwright -> system browser)."""
    go = find_tool(args.go, "MIXFLEET_GO", ("go.exe", "go"), (r"D:\tools\go\bin\go.exe",))
    if not go:
        raise SystemExit("Go toolchain not found; pass --go <path to go.exe> (Go 1.21+)")
    shim_dir = PACKAGING / "pwshim"
    shim_exe = build_dir / "pwshim.exe"
    cmd = [go, "build", "-trimpath", "-ldflags", "-s -w", "-o", str(shim_exe), "."]
    print("building pwshim:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(shim_dir), env=go_env(build_dir))
    print(f"pwshim ready: {shim_exe} ({shim_exe.stat().st_size} bytes)")
    return shim_exe


def build_launcher(args: argparse.Namespace, build_dir: Path, version: str) -> Path:
    """Compile packaging/launcher into build_dir/MixFleet.exe."""
    go = find_tool(args.go, "MIXFLEET_GO", ("go.exe", "go"), (r"D:\tools\go\bin\go.exe",))
    gvi = find_tool(
        args.goversioninfo,
        "MIXFLEET_GOVERSIONINFO",
        ("goversioninfo.exe", "goversioninfo"),
        (r"D:\tools\gobin\goversioninfo.exe",),
    )
    if not go:
        raise SystemExit("Go toolchain not found; pass --go <path to go.exe> (Go 1.21+)")
    if not gvi:
        raise SystemExit("goversioninfo not found; pass --goversioninfo <path> (go install github.com/josephspurrier/goversioninfo/cmd/goversioninfo@latest)")

    icon = PACKAGING / "assets" / "mixfleet.ico"
    if not icon.is_file():
        subprocess.run([sys.executable, str(PACKAGING / "make_icon.py")], check=True)

    launcher_dir = PACKAGING / "launcher"
    version_json = build_dir / "versioninfo.json"
    write_versioninfo(version, version_json)
    syso = launcher_dir / "version_windows_amd64.syso"
    subprocess.run(
        [
            gvi, "-64",
            "-icon", str(icon),
            "-manifest", str(launcher_dir / "launcher.manifest"),
            "-o", str(syso),
            str(version_json),
        ],
        check=True,
        cwd=str(launcher_dir),
    )
    launcher_exe = build_dir / "MixFleet.exe"
    env = go_env(build_dir)
    cmd = [
        go, "build", "-trimpath",
        "-ldflags", f"-H=windowsgui -s -w -X main.version={version}",
        "-o", str(launcher_exe), ".",
    ]
    print("building launcher:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(launcher_dir), env=env)
    print(f"launcher ready: {launcher_exe} ({launcher_exe.stat().st_size} bytes)")
    return launcher_exe


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_json(url: str, timeout: float = 2.0):
    with OPENER.open(url, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def verify_stage(stage: Path, verify_root: Path, bundle_chromium: bool = False, timeout: float = 60.0) -> dict:
    """Run the staged launcher headless: health + bundled FFmpeg detection + clean quit."""
    chromium_exe = stage / "runtime" / "chromium" / "chromium-1208" / "chrome-win64" / "chrome.exe"
    if not chromium_exe.is_file():
        raise SystemExit(f"staged browser layout incomplete: missing {chromium_exe}")
    if bundle_chromium:
        if not (chromium_exe.parent / "chrome.dll").is_file():
            raise SystemExit(f"staged chromium is not a real browser directory: {chromium_exe.parent}")
    elif not (stage / "runtime" / "chromium" / ".mixfleet-shim").is_file() or (chromium_exe.parent / "chrome.dll").is_file():
        raise SystemExit(f"staged shim layout unexpected: {chromium_exe}")
    data_dir = verify_root / "data"
    shutil.rmtree(data_dir, ignore_errors=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    exe = stage / "MixFleet.exe"
    port = free_port()
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [str(exe), "--no-window", "--data-dir", str(data_dir), "--port", str(port)],
        cwd=str(stage),
    )
    result: dict = {}
    try:
        ready = None
        while time.perf_counter() - t0 < timeout:
            if proc.poll() is not None:
                raise SystemExit(f"staged launcher exited early with code {proc.returncode}")
            runtime_file = data_dir / "runtime.json"
            if runtime_file.is_file():
                try:
                    rt = json.loads(runtime_file.read_text(encoding="utf-8"))
                    status, health = http_json(rt["url"] + "api/health", timeout=1)
                    if status == 200 and health.get("ok"):
                        ready = rt
                        result["time_to_health_s"] = round(time.perf_counter() - t0, 3)
                        break
                except Exception:
                    pass
            time.sleep(0.04)
        if ready is None:
            raise SystemExit("staged launcher did not become healthy in time")
        _, health = http_json(ready["url"] + "api/health", timeout=5)
        core_info = health.get("core") or {}
        if core_info.get("name") != "mixfleet-core":
            raise SystemExit(f"staged build is not running on the shared core: {health}")
        if not (stage / "runtime" / "core" / "mixfleet_core.dll").is_file():
            raise SystemExit("staged runtime/core/mixfleet_core.dll missing")
        result["core"] = f"{core_info.get('name')} {core_info.get('version')}"
        _, overview = http_json(ready["url"] + "api/overview", timeout=5)
        tools = overview.get("tools", {})
        ffmpeg_ok = bool(tools.get("ffmpeg", {}).get("ok"))
        ffprobe_ok = bool(tools.get("ffprobe", {}).get("ok"))
        ffmpeg_path = tools.get("ffmpeg", {}).get("path", "")
        if not (ffmpeg_ok and ffprobe_ok):
            raise SystemExit(f"staged build did not detect bundled FFmpeg/FFprobe: {tools}")
        if not Path(ffmpeg_path).resolve().is_relative_to(stage.resolve()):
            raise SystemExit(f"FFmpeg is not the bundled one: {ffmpeg_path}")
        sau_tools = tools.get("sau", {})
        if not sau_tools.get("ok"):
            raise SystemExit(f"staged build did not detect the vendored publish engine: {sau_tools}")
        lock = sau_tools.get("lock", {})
        if not lock.get("ok"):
            failed = ", ".join(lock.get("failed") or ["unknown"])
            raise SystemExit(f"staged publish runtime failed the publish-runtime.lock preflight: {failed}")
        result.update({"version": overview.get("version"), "ffmpeg": ffmpeg_path, "ffprobe": tools.get("ffprobe", {}).get("path", ""), "sau_source": sau_tools.get("source", ""), "runtime_lock": "ok"})
        if not (stage / "runtime" / "pwshim" / "pwshim.exe").is_file():
            raise SystemExit("staged runtime/pwshim/pwshim.exe missing (browser resolver fallback shim)")
        result["browser_layout"] = "bundled-chromium-1208" if bundle_chromium else "system-browser-shim"
        t_quit = time.perf_counter()
        subprocess.run([str(exe), "--quit"], timeout=15, check=False)
        proc.wait(timeout=20)
        result["quit_s"] = round(time.perf_counter() - t_quit, 3)
        if proc.returncode != 0:
            raise SystemExit(f"launcher exit code after --quit: {proc.returncode}")
        if (data_dir / "runtime.json").exists():
            raise SystemExit("runtime.json left behind after quit")
        print("verify ok:", json.dumps(result, ensure_ascii=False))
        return result
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
        shutil.rmtree(data_dir, ignore_errors=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the MixFleet Windows installer")
    parser.add_argument("--python-embed", default="")
    parser.add_argument("--ffmpeg-bin", default="")
    parser.add_argument("--chromium-dir", default="")
    parser.add_argument("--bundle-chromium", action="store_true",
                        help="Opt-in: bundle the locked Chromium rev1208 into the installer (offline self-contained "
                             "browser; pushes the package well past the 250 MiB budget, combine with --allow-oversize)")
    parser.add_argument("--system-browser-only", action="store_true",
                        help="Build WITHOUT a bundled browser (the default since issue 14): the chromium-1208 slot "
                             "holds the pwshim that forwards patchright launches to system Chrome/Edge")
    parser.add_argument("--allow-oversize", action="store_true",
                        help="Skip the 250 MiB installer size guard (issue 08 target)")
    parser.add_argument("--sau-wheelhouse", default="", help="Directory of prebuilt wheels to install the "
                        "pinned publish-engine dependencies offline (default: pip needs network)")
    parser.add_argument("--shared-core-dll", default="", help="Path to mixfleet_core.dll "
                        "(default: shared-core/target/release/mixfleet_core.dll; build with cargo)")
    parser.add_argument("--pwshim", default="", help="Prebuilt pwshim.exe (skip compiling packaging/pwshim)")
    parser.add_argument("--work-dir", default="", help="Scratch root for stage/launcher builds "
                        "(default: build/installer; point it at another drive when the system drive is tight)")
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--go", default="")
    parser.add_argument("--goversioninfo", default="")
    parser.add_argument("--iscc", default="")
    parser.add_argument("--skip-verify", action="store_true", help="Skip the staged launcher smoke test")
    parser.add_argument("--skip-launcher", action="store_true", help="Reuse build/installer/MixFleet.exe")
    parser.add_argument("--no-inno", action="store_true", help="Only stage + build launcher, skip ISCC")
    args = parser.parse_args(argv)

    version = bp.read_version()
    if os.environ.get("MIXFLEET_SYSTEM_BROWSER_ONLY", "").strip().lower() in ("1", "true", "yes", "on"):
        args.system_browser_only = True
    if os.environ.get("MIXFLEET_BUNDLE_CHROMIUM", "").strip().lower() in ("1", "true", "yes", "on"):
        args.bundle_chromium = True
    # Issue 14 default: system-browser shim (no bundled Chromium). The complete vendored
    # publish runtime (patchright + opencv + pinned deps ≈ 350 MiB unpacked) plus FFmpeg
    # already fills the 250 MiB installer budget, so a real Chromium only fits with
    # --bundle-chromium --allow-oversize (offline self-contained browser machines).
    # --system-browser-only still forces the shim layout explicitly.
    if args.system_browser_only:
        args.bundle_chromium = False
    python_embed = bp.first_existing(args.python_embed, os.environ.get("MIXFLEET_PY_EMBED"), ROOT / "runtime" / "python-embed", "D:/MixFleetDev/py312/embed")
    if python_embed is None:
        raise SystemExit("Python embeddable directory not found; pass --python-embed")
    chromium_dir = bp.first_existing(args.chromium_dir, os.environ.get("MIXFLEET_CHROMIUM_DIR"), ROOT / "runtime" / "chromium-src", "D:/MixFleetDev/chromium/chrome-win64")
    ffmpeg_bin = bp.first_existing(args.ffmpeg_bin, ROOT / "runtime" / "ffmpeg" / "bin", "D:/MixFleetDev/ffmpeg/ffmpeg-9.1-essentials_build/bin")
    if ffmpeg_bin is None:
        raise SystemExit("FFmpeg bin directory not found; pass --ffmpeg-bin")
    license_dir = bp.first_existing(ROOT / "runtime" / "ffmpeg", ffmpeg_bin.parent) or ffmpeg_bin
    shared_core_dll = bp.first_existing(
        args.shared_core_dll,
        os.environ.get("MIXFLEET_CORE_DLL"),
        ROOT / "shared-core" / "target" / "release" / "mixfleet_core.dll",
        ROOT / "shared-core" / "target" / "debug" / "mixfleet_core.dll",
    )
    if shared_core_dll is None:
        raise SystemExit(
            "shared core library mixfleet_core.dll not found; run `cargo build --offline --release` in shared-core "
            "or pass --shared-core-dll"
        )

    args.shared_core_dll = Path(shared_core_dll).resolve()
    args.python_embed = python_embed.resolve()
    args.ffmpeg_bin = ffmpeg_bin.resolve()
    args.ffmpeg_license_dir = Path(license_dir).resolve()
    args.chromium_dir = chromium_dir.resolve() if chromium_dir else None
    if args.bundle_chromium and args.chromium_dir is None:
        raise SystemExit("bundled browser build requires a Chromium directory (--chromium-dir or MIXFLEET_CHROMIUM_DIR)")

    build_dir = Path(args.work_dir).resolve() if args.work_dir else ROOT / "build" / "installer"
    stage = build_dir / "stage"
    out_dir = Path(args.out_dir).resolve() if args.out_dir else ROOT / "dist"
    out_dir.mkdir(parents=True, exist_ok=True)
    build_dir.mkdir(parents=True, exist_ok=True)
    print(f"version={version}\npython={args.python_embed}\nffmpeg={args.ffmpeg_bin}\nchromium={args.chromium_dir}\ncore={args.shared_core_dll}\nbundle_chromium={args.bundle_chromium}\nstage={stage}\nout={out_dir}")

    if args.pwshim:
        shim_exe = Path(args.pwshim).resolve()
        if not shim_exe.is_file():
            raise SystemExit(f"--pwshim not found: {shim_exe}")
    else:
        shim_exe = build_pwshim(args, build_dir)
    args.pwshim_exe = shim_exe

    stage_files(stage, args)

    if args.skip_launcher:
        launcher_exe = build_dir / "MixFleet.exe"
        if not launcher_exe.is_file():
            raise SystemExit("--skip-launcher given but build/installer/MixFleet.exe is missing")
    else:
        launcher_exe = build_launcher(args, build_dir, version)
    shutil.copy2(launcher_exe, stage / "MixFleet.exe")

    verify_result = None
    if not args.skip_verify:
        verify_result = verify_stage(stage, build_dir / "verify", bundle_chromium=args.bundle_chromium)

    setup_exe = None
    if not args.no_inno:
        iscc = find_tool(
            args.iscc,
            "MIXFLEET_ISCC",
            ("ISCC.exe", "iscc"),
            (
                r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
                r"C:\Program Files\Inno Setup 7\ISCC.exe",
                r"C:\Program Files (x86)\Inno Setup 7\ISCC.exe",
                r"D:\tools\InnoSetup7\ISCC.exe",
            ),
        )
        if not iscc:
            raise SystemExit("ISCC.exe not found; install Inno Setup 6/7 or pass --iscc")
        defines = [
            f"/DAppVersion={version}",
            f"/DStageDir={stage}",
            f"/DOutDir={out_dir}",
            f"/DIconFile={PACKAGING / 'assets' / 'mixfleet.ico'}",
        ]
        print("compiling installer with ISCC ...")
        t0 = time.perf_counter()
        subprocess.run([iscc, "/Qp", *defines, str(PACKAGING / "installer" / "MixFleet.iss")], check=True)
        setup_exe = out_dir / f"MixFleet-{version}-win64-setup.exe"
        if not setup_exe.is_file():
            raise SystemExit(f"ISCC finished but {setup_exe} was not produced")
        size_mib = setup_exe.stat().st_size / (1024 * 1024)
        if size_mib > 250 and not args.allow_oversize:
            raise SystemExit(
                f"installer is {size_mib:.1f} MiB, over the issue-08 target of 250 MiB. "
                "Drop --bundle-chromium (default is the system-browser shim) or pass --allow-oversize."
            )
        digest = sha256_file(setup_exe)
        sha_file = setup_exe.with_name(setup_exe.name + ".sha256")
        sha_file.write_text(f"{digest} *{setup_exe.name}\n", encoding="utf-8")
        print(f"installer ready: {setup_exe} ({setup_exe.stat().st_size} bytes, {setup_exe.stat().st_size / (1024*1024):.1f} MiB) in {time.perf_counter()-t0:.1f}s")
        print(f"sha256: {digest}")
        print(f"checksum file: {sha_file}")
    if verify_result is not None:
        print("stage verify:", json.dumps(verify_result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
