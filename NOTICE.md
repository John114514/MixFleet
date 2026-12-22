# Third-party notices

MixFleet itself is released under the MIT License (see `LICENSE`). It builds on and
bundles the following third-party works; their licenses and attribution are kept here.

## social-auto-upload (MIT)

- Project: https://github.com/dreammis/social-auto-upload
- Role: publishing backend. MixFleet calls its `sau` CLI (`login`, `check`,
  `upload-video`) and never embeds or modifies its source code.
- License: MIT. The upstream project and its license are not redistributed inside
  this repository; users install it separately and keep its license intact.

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

## Chromium (BSD-style licenses)

- Project: https://www.chromium.org/
- Role: the Windows portable package bundles a Chrome for Testing build
  (`runtime/chromium/chrome-win64/`) and opens the local MixFleet UI in its app
  window, so the tool runs without depending on a browser already installed.
- License: BSD-style licenses; see the license files shipped inside the bundled
  Chromium directory.

## System fonts

Title burn-in / subtitles use a font already installed on the user's computer
(auto-detected, or configured in Settings). No font files are redistributed.
