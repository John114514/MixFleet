"""Build the Windows installer for MixFleet: dist/MixFleet-<version>-win64-setup.exe.

What it does (repeatable, no admin rights needed on the build machine):
  1. stages app.py + mixfleet + brand.json + LICENSE/NOTICE/README and the bundled runtime
     (embedded Python, FFmpeg/FFprobe, Chromium) into build/installer/stage;
  2. compiles the native Go launcher (packaging/launcher) with icon/manifest/version resources;
  3. compiles packaging/installer/MixFleet.iss with Inno Setup (ISCC) into dist/;
  4. writes a .sha256 file next to the installer;
  5. smoke-tests the staged launcher (start -> /api/health -> bundled FFmpeg detected -> --quit).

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

    # Chromium (required: UI shell + social-auto-upload login relies on PLAYWRIGHT_BROWSERS_PATH)
    if args.chromium_dir is None:
        raise SystemExit("Chromium directory not found; pass --chromium-dir (sau login depends on it)")
    destination = runtime / "chromium" / args.chromium_dir.name
    shutil.copytree(args.chromium_dir, destination, ignore=bp.IGNORE)
    if not (destination / "chrome.exe").is_file():
        raise SystemExit(f"chrome.exe not found in {args.chromium_dir}")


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
    env = dict(os.environ)
    env.setdefault("GOCACHE", str(build_dir / ".go-cache"))
    env.setdefault("GOPATH", str(build_dir / ".go-path"))
    env["CGO_ENABLED"] = "0"
    env["GOOS"] = "windows"
    env["GOARCH"] = "amd64"
    env["GOTOOLCHAIN"] = "local"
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


def verify_stage(stage: Path, verify_root: Path, timeout: float = 60.0) -> dict:
    """Run the staged launcher headless: health + bundled FFmpeg detection + clean quit."""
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
        _, overview = http_json(ready["url"] + "api/overview", timeout=5)
        tools = overview.get("tools", {})
        ffmpeg_ok = bool(tools.get("ffmpeg", {}).get("ok"))
        ffprobe_ok = bool(tools.get("ffprobe", {}).get("ok"))
        ffmpeg_path = tools.get("ffmpeg", {}).get("path", "")
        if not (ffmpeg_ok and ffprobe_ok):
            raise SystemExit(f"staged build did not detect bundled FFmpeg/FFprobe: {tools}")
        if not Path(ffmpeg_path).resolve().is_relative_to(stage.resolve()):
            raise SystemExit(f"FFmpeg is not the bundled one: {ffmpeg_path}")
        result.update({"version": overview.get("version"), "ffmpeg": ffmpeg_path, "ffprobe": tools.get("ffprobe", {}).get("path", "")})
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
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--go", default="")
    parser.add_argument("--goversioninfo", default="")
    parser.add_argument("--iscc", default="")
    parser.add_argument("--skip-verify", action="store_true", help="Skip the staged launcher smoke test")
    parser.add_argument("--skip-launcher", action="store_true", help="Reuse build/installer/MixFleet.exe")
    parser.add_argument("--no-inno", action="store_true", help="Only stage + build launcher, skip ISCC")
    args = parser.parse_args(argv)

    version = bp.read_version()
    python_embed = bp.first_existing(args.python_embed, os.environ.get("MIXFLEET_PY_EMBED"), ROOT / "runtime" / "python-embed", "D:/MixFleetDev/py312/embed")
    if python_embed is None:
        raise SystemExit("Python embeddable directory not found; pass --python-embed")
    chromium_dir = bp.first_existing(args.chromium_dir, os.environ.get("MIXFLEET_CHROMIUM_DIR"), ROOT / "runtime" / "chromium-src", "D:/MixFleetDev/chromium/chrome-win64")
    ffmpeg_bin = bp.first_existing(args.ffmpeg_bin, ROOT / "runtime" / "ffmpeg" / "bin", "D:/MixFleetDev/ffmpeg/ffmpeg-9.1-essentials_build/bin")
    if ffmpeg_bin is None:
        raise SystemExit("FFmpeg bin directory not found; pass --ffmpeg-bin")
    license_dir = bp.first_existing(ROOT / "runtime" / "ffmpeg", ffmpeg_bin.parent) or ffmpeg_bin

    args.python_embed = python_embed.resolve()
    args.ffmpeg_bin = ffmpeg_bin.resolve()
    args.ffmpeg_license_dir = Path(license_dir).resolve()
    args.chromium_dir = chromium_dir.resolve() if chromium_dir else None

    build_dir = ROOT / "build" / "installer"
    stage = build_dir / "stage"
    out_dir = Path(args.out_dir).resolve() if args.out_dir else ROOT / "dist"
    out_dir.mkdir(parents=True, exist_ok=True)
    build_dir.mkdir(parents=True, exist_ok=True)
    print(f"version={version}\npython={args.python_embed}\nffmpeg={args.ffmpeg_bin}\nchromium={args.chromium_dir}\nstage={stage}\nout={out_dir}")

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
        verify_result = verify_stage(stage, build_dir / "verify")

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
