# Third-party notices

MixFleet itself is released under the MIT License (see `LICENSE`). It builds on and
bundles the following third-party works; their licenses and attribution are kept here.

## social-auto-upload (MIT)

- Project: https://github.com/dreammis/social-auto-upload
- Role: publishing backend. MixFleet drives its `sau` CLI (`login`, `check`,
  `upload-video`) through a thin anti-corruption layer
  (`mixfleet/publish/sau.py` + `mixfleet/adapters/desktop.py`).
- Vendored since Issue 07: the upstream source is distributed unmodified in
  `third_party/social-auto-upload/` at pinned commit
  `ea113097bd14956975129f0008ecccd221d02218` (see its `LICENSE` and
  `VENDOR.md`; provenance marker `.mixfleet-vendor.json` records the commit).
  Only two MixFleet-authored files live there (`VENDOR.md`,
  `.mixfleet-vendor.json`); `conf.py` is generated at build time by
  `packaging/sau_bundle.py` and is not an upstream file.
- License: MIT. The upstream license text ships inside
  `third_party/social-auto-upload/LICENSE` and is delivered with the packages.
- Version lock: `publish-runtime.lock` at the repo root pins the sau commit,
  the `patchright==1.58.2` dependency (installed into the bundled Python
  runtime from the upstream-pinned requirements; patchright's own license
  ships with that wheel) and the browser baseline (chromium revision 1208 /
  version 145.0.7632.6). Update procedure: see
  `third_party/social-auto-upload/VENDOR.md`.

## kk-mix (MIT)

- Project: https://github.com/jaikydota/kk-mix
- Role: the mix template ideas (hook / body / ending folders, xfade transitions,
  title burn-in, BGM mixing, mirror / color / speed variants) were validated against
  kk-mix. MixFleet does not embed kk-mix's Qt interface or code; it builds and runs
  its own FFmpeg / FFprobe commands from those ideas.
- License: MIT.

## FFmpeg / FFprobe

- Project: https://ffmpeg.org/
- Role: all video and audio processing. The Windows portable package bundles the
  FFmpeg 9.1 essentials build (`runtime/ffmpeg/bin/ffmpeg.exe`, `ffprobe.exe`).
- License: the bundled build is distributed under the GNU GPL (see the `LICENSE` and
  `README.txt` files shipped next to the executables in the portable package);
  FFmpeg is a trademark of Fabrice Bellard, originator of the FFmpeg project.

## Python (PSF License)

- Project: https://www.python.org/
- Role: the Windows portable package embeds the Python 3.12 runtime
  (`runtime/python/`), including its `LICENSE.txt`.
- License: Python Software Foundation License Version 2.

## Browser / window shell (default installer ships no browser)

- The default Windows installer does **not** bundle a browser. The UI window is
  shown with the Microsoft Edge WebView2 Runtime already installed on the
  machine (Windows 11 ships it; Windows 10 without it falls back to the system
  Microsoft Edge `--app` window, see README "桌面窗口壳与浏览器策略").
- `runtime/chromium/chromium-1208/chrome-win64/chrome.exe` in the default
  installer is `pwshim`, MixFleet's own MIT-licensed launcher-bridge that
  forwards social-auto-upload's Playwright/patchright browser launch to a
  system-installed Google Chrome or Microsoft Edge. No browser binaries are
  redistributed by MixFleet in this mode.
- Optional offline builds (`--bundle-chromium`) may ship a Chromium /
  Chrome for Testing build under `runtime/chromium/chromium-1208/chrome-win64/`
  (BSD-style licenses; see the license files shipped inside that directory).
  The portable zip (`build_portable.py`) still bundles Chromium in
  `runtime/chromium/chrome-win64/` under the same BSD-style licenses.

## Microsoft Edge WebView2 SDK / go-webview2 (MIT)

- Project: https://github.com/jchv/go-webview2 (MIT, Copyright (c) 2020 John
  Chadwick and contributors) and `github.com/jchv/go-winloader` (MIT).
- The MixFleet launcher (`MixFleet.exe`) embeds `WebView2Loader.dll` from the
  Microsoft Edge WebView2 SDK (Copyright (C) Microsoft Corporation; BSD-style
  license, see the SDK `LICENSE.txt` in the go-webview2 module) to load the
  locally installed WebView2 Runtime at run time. The runtime itself is a
  system component and is not redistributed by MixFleet.
- Microsoft, Microsoft Edge and WebView2 are trademarks of Microsoft
  Corporation. MixFleet uses the runtime only to host its own local UI.

## System fonts

Title burn-in / subtitles use a font already installed on the user's computer
(auto-detected, or configured in Settings). No font files are redistributed.
