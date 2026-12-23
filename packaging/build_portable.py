"""Build the Windows portable package: dist/MixFleet-<version>-win64.zip.

The package is self-contained: embedded Python 3.12, FFmpeg/FFprobe, a Chromium
build (used to open the local UI in an app window) and the MixFleet source.

Usage:
    python packaging/build_portable.py
    python packaging/build_portable.py --python-embed D:/py/embed --chromium-dir D:/browser/chrome-win64

Default build inputs (first existing candidate wins, or pass the flag):
    embedded Python : <root>/runtime/python-embed, D:/MixFleetDev/py312/embed
    FFmpeg binaries : <root>/runtime/ffmpeg/bin/{ffmpeg.exe,ffprobe.exe}
    Chromium        : <root>/runtime/chromium-src, D:/MixFleetDev/chromium/chrome-win64
"""
from __future__ import annotations

import argparse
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
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store", "Thumbs.db")


def read_version() -> str:
    text = (ROOT / "mixfleet" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    if not match:
        raise SystemExit("cannot read __version__ from mixfleet/__init__.py")
    return match.group(1)


def first_existing(*candidates: str | Path | None) -> Path | None:
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return Path(candidate)
    return None


def write_portable_pth(python_dir: Path) -> None:
    """Make sure `import mixfleet` works from the package root with the embedded runtime."""
    pth_files = list(python_dir.glob("python*._pth"))
    if not pth_files:
        return
    pth = pth_files[0]
    lines = [line for line in pth.read_text(encoding="utf-8").splitlines() if line.strip() and line.strip() != r"..\.."]
    zip_name = [line for line in lines if line.strip().endswith(".zip")]
    if zip_name:
        lines.remove(zip_name[0])
        ordered = zip_name + [line for line in lines if line.strip() != "."] + ["."]
    else:
        ordered = lines
    ordered.append(r"..\..")
    pth.write_text("\r\n".join(ordered) + "\r\n", encoding="utf-8")


def stage_package(stage: Path, args: argparse.Namespace, version: str) -> None:
    # MixFleet source + docs
    shutil.copy2(ROOT / "app.py", stage / "app.py")
    shutil.copy2(ROOT / "start.bat", stage / "start.bat")
    shutil.copy2(ROOT / "brand.json", stage / "brand.json")
    shutil.copy2(ROOT / "LICENSE", stage / "LICENSE")
    shutil.copy2(ROOT / "NOTICE.md", stage / "NOTICE.md")
    shutil.copy2(ROOT / "README.md", stage / "README.md")
    shutil.copytree(ROOT / "mixfleet", stage / "mixfleet", ignore=IGNORE)

    runtime = stage / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)

    # Embedded Python
    shutil.copytree(args.python_embed, runtime / "python", ignore=IGNORE)
    write_portable_pth(runtime / "python")
    if not (runtime / "python" / "python.exe").is_file():
        raise SystemExit(f"python.exe not found in {args.python_embed}")

    # FFmpeg / FFprobe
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

    # Browser slot for the publish engine (patchright PLAYWRIGHT_BROWSERS_PATH layout).
    # Issue 08: default portable build bundles the locked Chromium at
    # chromium-1208; --system-browser-only stages the pwshim slot instead.
    chromium_root = runtime / "chromium" / "chromium-1208" / "chrome-win64"
    chromium_root.mkdir(parents=True, exist_ok=True)
    if args.system_browser_only:
        shutil.copy2(args.pwshim_exe, chromium_root / "chrome.exe")
        (runtime / "chromium" / ".mixfleet-shim").write_text(
            "runtime/chromium/chromium-1208/chrome-win64/chrome.exe is MixFleet's pwshim\n"
            "forwarding social-auto-upload (patchright) browser launches to system Chrome/Edge.\n",
            encoding="utf-8",
        )
    elif args.chromium_dir is None:
        shutil.copy2(args.pwshim_exe, chromium_root / "chrome.exe")
        print("WARNING: no Chromium directory found; the publish engine slot holds the pwshim fallback (system Chrome/Edge).")
    else:
        shutil.copytree(args.chromium_dir, chromium_root, ignore=IGNORE, dirs_exist_ok=True)
        if not (chromium_root / "chrome.exe").is_file():
            raise SystemExit(f"chrome.exe not found in {args.chromium_dir}")
        # Keep Chromium's own license files next to the binary (copied with the tree).
    (runtime / "chromium" / "chromium-1208" / "INSTALLATION_COMPLETE").write_text("", encoding="utf-8")
    shim_runtime = runtime / "pwshim"
    shim_runtime.mkdir(parents=True, exist_ok=True)
    shutil.copy2(args.pwshim_exe, shim_runtime / "pwshim.exe")

    # Brand sanity: the shipped config must stay valid JSON.
    json.loads((stage / "brand.json").read_text(encoding="utf-8"))

    # Shared core (issue #14): native library the desktop composition root runs on.
    core_dll = Path(args.shared_core_dll)
    if not core_dll.is_file():
        raise SystemExit(f"shared core library missing: {core_dll}")
    (runtime / "core").mkdir(parents=True, exist_ok=True)
    shutil.copy2(core_dll, runtime / "core" / core_dll.name)

    # Vendored publish engine (social-auto-upload) + publish-runtime.lock (issue 07).
    import sau_bundle

    args.sau_stage = sau_bundle.stage_sau(stage, python_exe=runtime / "python" / "python.exe", wheelhouse=args.sau_wheelhouse)


def verify_binary(stage: Path, version: str) -> None:
    python = stage / "runtime" / "python" / "python.exe"
    app = stage / "app.py"
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["MIXFLEET_NO_BROWSER"] = "1"

    out = subprocess.run([str(python), str(app), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=60)
    if out.returncode != 0 or version not in (out.stdout + out.stderr):
        raise SystemExit(f"embedded python could not run app.py --version:\n{out.stdout}\n{out.stderr}")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    data_dir = Path(tempfile.mkdtemp(prefix="mixfleet_verify_"))
    proc = subprocess.Popen(
        [str(python), str(app), "--no-browser", "--port", str(port), "--data-dir", str(data_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    try:
        deadline = time.time() + 40
        health = None
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                    break
            except OSError:
                time.sleep(0.3)
        if not health or not health.get("ok"):
            output = ""
            if proc.poll() is not None and proc.stdout is not None:
                output = proc.stdout.read()
            raise SystemExit(f"health check failed for staged package (exit={proc.poll()}):\n{output[-2000:]}")
        if (health.get("core") or {}).get("name") != "mixfleet-core":
            raise SystemExit(f"staged package is not running on the shared core: {health}")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview", timeout=5) as resp:
            overview = json.loads(resp.read().decode("utf-8"))
        tools = overview.get("tools", {})
        ffmpeg_ok = bool(tools.get("ffmpeg", {}).get("ok"))
        ffprobe_ok = bool(tools.get("ffprobe", {}).get("ok"))
        if not (ffmpeg_ok and ffprobe_ok):
            raise SystemExit("staged package did not detect its bundled FFmpeg/FFprobe")
        sau_tools = tools.get("sau", {})
        if not sau_tools.get("ok"):
            raise SystemExit(f"staged package did not detect the vendored publish engine: {sau_tools}")
        if not sau_tools.get("lock", {}).get("ok"):
            raise SystemExit(f"staged package failed the publish-runtime.lock preflight: {sau_tools.get('lock', {}).get('failed')}")
        print(f"verify ok: health={health.get('ok')} ffmpeg={ffmpeg_ok} ffprobe={ffprobe_ok} sau={sau_tools.get('source')} lock=ok version={overview.get('version')}")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(data_dir, ignore_errors=True)


def build_zip(stage: Path, zip_path: Path) -> None:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(stage.parent).as_posix())
    print(f"zip ready: {zip_path} ({zip_path.stat().st_size / (1024 * 1024):.1f} MB)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the MixFleet Windows portable package")
    parser.add_argument("--python-embed", default="", help="Directory of the Python embeddable distribution")
    parser.add_argument("--ffmpeg-bin", default="", help="Directory holding ffmpeg.exe and ffprobe.exe")
    parser.add_argument("--chromium-dir", default="", help="Directory holding chrome.exe (Chrome for Testing / Chromium)")
    parser.add_argument("--system-browser-only", action="store_true",
                        help="Do not bundle a browser: the chromium-1208 slot holds the pwshim forwarding patchright "
                             "launches to system Chrome/Edge")
    parser.add_argument("--pwshim", default="", help="Prebuilt pwshim.exe (default: build/installer/pwshim.exe or build it with Go)")
    parser.add_argument("--sau-wheelhouse", default="", help="Directory of prebuilt wheels to install the pinned "
                        "publish-engine dependencies offline (default: pip needs network)")
    parser.add_argument("--shared-core-dll", default="", help="Path to mixfleet_core.dll "
                        "(default: shared-core/target/release/mixfleet_core.dll; build with cargo)")
    parser.add_argument("--out-dir", default="", help="Output directory (default: <root>/dist)")
    parser.add_argument("--skip-verify", action="store_true", help="Skip the staged smoke test")
    parser.add_argument("--no-zip", action="store_true", help="Only stage the directory, do not zip")
    args = parser.parse_args(argv)

    version = read_version()
    python_embed = first_existing(args.python_embed, os.environ.get("MIXFLEET_PY_EMBED"), ROOT / "runtime" / "python-embed", "D:/MixFleetDev/py312/embed")
    if python_embed is None:
        raise SystemExit("Python embeddable directory not found; pass --python-embed")
    chromium_dir = first_existing(args.chromium_dir, os.environ.get("MIXFLEET_CHROMIUM_DIR"), ROOT / "runtime" / "chromium-src", "D:/MixFleetDev/chromium/chrome-win64")
    ffmpeg_bin = first_existing(args.ffmpeg_bin, ROOT / "runtime" / "ffmpeg" / "bin", "D:/MixFleetDev/ffmpeg/ffmpeg-9.1-essentials_build/bin")
    if ffmpeg_bin is None:
        raise SystemExit("FFmpeg bin directory not found; pass --ffmpeg-bin")
    license_dir = first_existing(ROOT / "runtime" / "ffmpeg", ffmpeg_bin.parent) or ffmpeg_bin
    if os.environ.get("MIXFLEET_SYSTEM_BROWSER_ONLY", "").strip().lower() in ("1", "true", "yes", "on"):
        args.system_browser_only = True
    pwshim = first_existing(args.pwshim, os.environ.get("MIXFLEET_PWSHIM"), ROOT / "build" / "installer" / "pwshim.exe")
    if pwshim is None:
        # Build the shim locally (Go toolchain required) so the browser resolver
        # can materialize a system-browser fallback slot at runtime.
        import build_installer as bi

        try:
            pwshim = bi.build_pwshim(argparse.Namespace(go=""), ROOT / "build" / "portable")
        except SystemExit as exc:
            raise SystemExit(f"pwshim.exe not found and could not be built ({exc}); pass --pwshim <pwshim.exe>")
    args.pwshim_exe = Path(pwshim).resolve()
    out_dir = Path(args.out_dir) if args.out_dir else ROOT / "dist"
    out_dir.mkdir(parents=True, exist_ok=True)

    name = f"MixFleet-{version}-win64"
    stage = out_dir / name
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    shared_core_dll = first_existing(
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
    args.shared_core_dll = shared_core_dll.resolve()
    args.python_embed = python_embed.resolve()
    args.ffmpeg_bin = ffmpeg_bin.resolve()
    args.ffmpeg_license_dir = Path(license_dir).resolve()
    args.chromium_dir = chromium_dir.resolve() if chromium_dir else None
    print(f"version={version}\npython={args.python_embed}\nffmpeg={args.ffmpeg_bin}\nchromium={args.chromium_dir}\nout={stage}")

    stage_package(stage, args, version)
    if not args.skip_verify:
        verify_binary(stage, version)
    if not args.no_zip:
        build_zip(stage, out_dir / f"{name}.zip")
    print(f"package folder: {stage}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
