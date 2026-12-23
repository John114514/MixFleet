"""Stage the vendored publish runtime (social-auto-upload) into a package tree.

Shared by ``build_installer.py`` and ``build_portable.py``. Since issue 07 the
publish engine is not something users install by hand any more: the installer
ships ``third_party/social-auto-upload`` (pinned commit, see
``third_party/social-auto-upload/VENDOR.md``) as ``runtime/sau/`` plus the
committed ``publish-runtime.lock``.

Steps:

1. copy the vendored tree (unmodified upstream source) into ``runtime/sau``;
2. generate ``conf.py`` (upstream keeps it out of VCS) with ``BASE_DIR``
   honouring ``MIXFLEET_SAU_BASE`` so cookies live in the writable data dir;
3. install the pinned Python dependencies into the embedded runtime
   (``-r requirements.txt``; offline via ``--sau-wheelhouse``, otherwise pip
   needs network access on the build machine);
4. copy ``publish-runtime.lock`` and write the browser version marker so the
   in-app preflight can verify the staged layout;
5. verify entry point / marker / lock / conf presence.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
ROOT = PACKAGING.parent
VENDOR_DIR = ROOT / "third_party" / "social-auto-upload"
LOCK_PATH = ROOT / "publish-runtime.lock"
BROWSER_REVISION = "1208"
BROWSER_VERSION = "145.0.7632.6"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".git", ".github", "Thumbs.db", ".DS_Store")
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
# Upstream requirements.txt is incomplete for the pinned commit: sau_cli imports
# tinycss2 (utils/article_content), cv2 + numpy + segno (utils/login_qrcode) at
# import time, and patchright is the locked engine (see publish-runtime.lock).
# Without these the installed publish engine fails on `import sau_commands`.
EXTRA_RUNTIME_REQUIREMENTS = (
    "tinycss2==1.5.1",
    "opencv-python-headless==4.10.0.84",
    "segno==1.6.6",
)
# playwright==1.52.0 is listed upstream but superseded by the locked patchright
# fork (same API) that MixFleet's probes and the vendor uploaders import; only
# legacy/unused modules (myUtils.login, tk/xhs old uploaders, sau_backend web UI)
# import playwright. Dropping it keeps ~92 MiB out of the installer and the
# staged CLI import is verified at build time (verify_staged_runtime).
DROPPED_UPSTREAM_REQUIREMENTS = ("playwright",)

SAU_CONF = '''"""Generated for the MixFleet bundled publish runtime — do not edit.

See packaging/sau_bundle.py and third_party/social-auto-upload/VENDOR.md.
BASE_DIR honours MIXFLEET_SAU_BASE so cookies live in the writable data dir.
"""
import os
from pathlib import Path

BASE_DIR = Path(os.environ.get("MIXFLEET_SAU_BASE") or Path(__file__).parent.resolve())
XHS_SERVER = "http://127.0.0.1:11901"
LOCAL_CHROME_PATH = os.environ.get("MIXFLEET_SYSTEM_BROWSER", "")
LOCAL_CHROME_HEADLESS = False
DEBUG_MODE = False
YT_PROXY = None
BROWSER_LAUNCH_ARGS = []
'''


def enable_embedded_site(python_dir: Path) -> None:
    """Make the embeddable Python see site-packages and ``runtime/sau`` (needed for pip + bundled sau deps).

    A ``._pth`` file replaces ``sys.path`` entirely, so without ``..\\sau`` the
    bundled ``python runtime/sau/sau_cli.py`` cannot import ``sau_commands``.
    """
    for pth in sorted(python_dir.glob("python*._pth")):
        lines = [line.strip() for line in pth.read_text(encoding="utf-8").splitlines() if line.strip()]
        cleaned = [line for line in lines if line not in ("#import site", "import site")]
        for entry in (r"Lib\site-packages", r"..\sau"):
            if entry not in cleaned and entry.replace("\\", "/") not in cleaned:
                cleaned.append(entry)
        # keep the "import site" directive last (CPython executes it while reading the ._pth)
        cleaned.append("import site")
        pth.write_text("\r\n".join(cleaned) + "\r\n", encoding="utf-8")


def _find_get_pip() -> Path:
    candidates = [
        ROOT / "build" / "installer" / "cache" / "get-pip.py",
        ROOT / "packaging" / "vendor" / "get-pip.py",
        Path(r"D:\MixFleetDev\py312\get-pip.py"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    target = ROOT / "build" / "installer" / "cache" / "get-pip.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    print(f"downloading {GET_PIP_URL} -> {target}")
    with opener.open(GET_PIP_URL, timeout=60) as resp:
        target.write_bytes(resp.read())
    return target


def ensure_pip(python_exe: Path) -> None:
    """Bootstrap pip into the embedded runtime when it is missing (needed by ``stage_sau``)."""
    probe = subprocess.run(
        [str(python_exe), "-m", "pip", "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if probe.returncode == 0:
        return
    get_pip = _find_get_pip()
    env = dict(os.environ)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    print("bootstrapping pip into embedded python via", get_pip)
    subprocess.run(
        [str(python_exe), str(get_pip), "--no-warn-script-location", "--disable-pip-version-check"],
        check=True,
        env=env,
    )


def prepare_embedded_python(python_dir: Path) -> None:
    """Enable site-packages + pip in a staged embeddable Python (idempotent)."""
    enable_embedded_site(python_dir)
    ensure_pip(python_dir / "python.exe")


def runtime_requirements(sau_dir: Path) -> list[str]:
    """Pinned requirements for the bundled runtime: upstream pins + lock/source fixes."""
    reqs: list[str] = []
    raw = (sau_dir / "requirements.txt").read_bytes()  # upstream ships UTF-16 LE with BOM
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    for line in text.splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        name = re.split(r"[=<>!~\s;\[]", text, 1)[0].lower()
        if name in DROPPED_UPSTREAM_REQUIREMENTS:
            continue
        reqs.append(text)
    patchright = ""
    if LOCK_PATH.is_file():
        try:
            lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
            patchright = str((lock.get("dependencies") or {}).get("patchright") or "").strip()
        except (OSError, ValueError):
            patchright = ""
    if patchright:
        reqs.append(f"patchright=={patchright}")
    reqs.extend(EXTRA_RUNTIME_REQUIREMENTS)
    return reqs


def _pip_install(python_exe: Path, sau_dir: Path, wheelhouse: Path | None) -> None:
    req_file = sau_dir / "requirements.runtime.txt"
    req_file.write_text("\n".join(runtime_requirements(sau_dir)) + "\n", encoding="utf-8")
    cmd = [
        str(python_exe),
        "-m",
        "pip",
        "install",
        "--no-warn-script-location",
        "--no-compile",
        "--disable-pip-version-check",
        "-r",
        str(req_file),
    ]
    if wheelhouse is not None:
        if not wheelhouse.is_dir():
            raise SystemExit(f"--sau-wheelhouse directory not found: {wheelhouse}")
        cmd += ["--no-index", "--find-links", str(wheelhouse)]
    env = dict(os.environ)
    env.setdefault("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    env["PIP_NO_INPUT"] = "1"
    print("installing sau dependencies (runtime requirements):", len(runtime_requirements(sau_dir)), "pins ...")
    subprocess.run(cmd, check=True, env=env)
    # pip is a build-time tool only; drop it from the shipped runtime (~6 MiB).
    site = python_exe.parent / "Lib" / "site-packages"
    for entry in list(site.glob("pip")) + list(site.glob("pip-*.dist-info")):
        shutil.rmtree(entry, ignore_errors=True) if entry.is_dir() else entry.unlink(missing_ok=True)
    for script in (python_exe.parent / "Scripts").glob("pip*.exe"):
        script.unlink(missing_ok=True)


def verify_staged_runtime(python_exe: Path, sau_dir: Path) -> None:
    """The embedded interpreter must import the vendored CLI (and patchright) cleanly."""
    probe = subprocess.run(
        [str(python_exe), "-c", "import patchright, cv2, tinycss2, segno"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if probe.returncode != 0:
        raise SystemExit(f"staged publish runtime cannot import its dependencies:\n{(probe.stderr or probe.stdout)[-1500:]}")
    cli = subprocess.run(
        [str(python_exe), str(sau_dir / "sau_cli.py"), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if cli.returncode != 0 or "douyin" not in (cli.stdout or ""):
        raise SystemExit(f"staged sau CLI failed to start:\n{(cli.stderr or cli.stdout)[-1500:]}")


def stage_sau(stage: Path, python_exe: Path | None = None, wheelhouse: Path | str | None = None) -> dict:
    """Stage runtime/sau + publish-runtime.lock into ``stage``; returns a summary dict."""
    if not VENDOR_DIR.is_dir():
        raise SystemExit(f"vendored social-auto-upload missing: {VENDOR_DIR}")
    if isinstance(wheelhouse, str):
        wheelhouse = Path(wheelhouse) if wheelhouse.strip() else None
    sau_dir = stage / "runtime" / "sau"
    if sau_dir.exists():
        shutil.rmtree(sau_dir)
    shutil.copytree(VENDOR_DIR, sau_dir, ignore=IGNORE)

    (sau_dir / "conf.py").write_text(SAU_CONF, encoding="utf-8")
    if python_exe is not None and Path(python_exe).is_file():
        prepare_embedded_python(Path(python_exe).parent)
        _pip_install(Path(python_exe), sau_dir, wheelhouse)
        verify_staged_runtime(Path(python_exe), sau_dir)
    elif wheelhouse is not None:
        raise SystemExit("--sau-wheelhouse needs the embedded python to install into")

    if not LOCK_PATH.is_file():
        raise SystemExit("publish-runtime.lock missing at the repo root (run contracts/tools/generate_runtime_lock.py)")
    shutil.copy2(LOCK_PATH, stage / "publish-runtime.lock")

    chromium_root = stage / "runtime" / "chromium"
    browser_marker_dir = chromium_root / f"chromium-{BROWSER_REVISION}"
    browser_marker_dir.mkdir(parents=True, exist_ok=True)
    (browser_marker_dir / ".mixfleet-browser-version").write_text(BROWSER_VERSION, encoding="utf-8")

    verify_staged_sau(stage)
    return {
        "sau_dir": str(sau_dir),
        "wheelhouse": str(wheelhouse) if wheelhouse else "",
        "browser_revision": BROWSER_REVISION,
        "browser_version": BROWSER_VERSION,
    }


def verify_staged_sau(stage: Path) -> None:
    sau_dir = stage / "runtime" / "sau"
    for relative in ("sau_cli.py", "conf.py", ".mixfleet-vendor.json", "requirements.txt", "LICENSE"):
        if not (sau_dir / relative).is_file():
            raise SystemExit(f"staged sau runtime incomplete: missing runtime/sau/{relative}")
    if not (stage / "publish-runtime.lock").is_file():
        raise SystemExit("staged publish-runtime.lock missing")
    marker = (sau_dir / ".mixfleet-vendor.json").read_text(encoding="utf-8")
    if '"source_modifications": "none"' not in marker:
        raise SystemExit("vendored marker looks tampered; source_modifications must stay 'none'")


if __name__ == "__main__":
    # Manual smoke: stage into a temp tree and print the summary.
    import json
    import tempfile

    target = Path(tempfile.mkdtemp(prefix="mixfleet_sau_stage_"))
    summary = stage_sau(target)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
