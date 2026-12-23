# Vendored: social-auto-upload

This directory contains an unmodified copy of the upstream
[social-auto-upload](https://github.com/dreammis/social-auto-upload) (MIT)
repository, vendored into MixFleet so the desktop publish engine ships with the
app instead of depending on whatever the user happens to have installed.

## Pinned version

| Item | Value |
| --- | --- |
| Upstream | https://github.com/dreammis/social-auto-upload |
| Commit | `ea113097bd14956975129f0008ecccd221d02218` |
| Vendored on | 2026-12-23 |
| Entry point | `sau_cli.py` (`sau = sau_cli:main`) |
| Browser driver | `patchright==1.58.2` (pinned by upstream `pyproject.toml`) |
| License | MIT (see `LICENSE` in this directory) |

`publish-runtime.lock` at the MixFleet repo root records the same commit, the
patchright version and the browser baseline (`chromium` revision `1208` /
version `145.0.7632.6`). The in-app preflight compares the actual installation
against that lock file at startup.

## What MixFleet adds here

Only two files, both clearly ours:

- `.mixfleet-vendor.json` — machine-readable provenance marker read by the
  preflight (`mixfleet/publish/runtime_lock.py`).
- `VENDOR.md` — this file.

**No upstream file is modified.** `conf.py` (upstream keeps it out of VCS) is
generated at build/install time by `packaging/sau_bundle.py`, with `BASE_DIR`
resolving through the `MIXFLEET_SAU_BASE` environment variable so cookies land
in the writable per-user data directory instead of the (possibly read-only)
install directory.

## How to update the vendored copy

1. Pick the upstream commit to pin (verify its `pyproject.toml` still pins the
   patchright version you want, and note the matching Chromium revision from
   patchright's bundled driver layout).
2. Re-fetch and copy the tree like issue 07 did, excluding `.git` and
   `__pycache__`:
   ```powershell
   git clone --filter=blob:none https://github.com/dreammis/social-auto-upload <tmp>
   git -C <tmp> checkout <commit>
   robocopy <tmp> third_party/social-auto-upload /E /XD .git __pycache__ /XF *.pyc
   ```
3. Update `.mixfleet-vendor.json` (commit + date) and the `sau.commit` /
   `dependencies.patchright` / `browser` fields in `publish-runtime.lock`.
4. Regenerate the lock's platform baseline if the CLI conventions changed:
   `python contracts/tools/generate_runtime_lock.py` (it derives the baseline
   from `mixfleet/publish/platforms.py`, which must stay in sync with the
   upstream CLI).
5. Run the contract tests (`python -m pytest tests/test_contract_cases.py` or
   `python -m unittest tests.test_contract_cases`) — the five-platform argv /
   receipt mapping cases lock the anti-corruption-layer baseline.
6. Update `NOTICE.md` and the README "发布底座" section if versions changed.
7. Rebuild the installer/portable package (`packaging/build_installer.py`,
   `packaging/build_portable.py`) so the bundled runtime picks up the new tree,
   and re-run the clean-machine acceptance (douyin QR login on a machine whose
   `PATH` has no `sau`).

## Why vendored instead of pip-installed

- Reproducibility: the exact upstream source ships with the repo; builds do not
  depend on upstream staying reachable or unchanged.
- Offline installs: the installer stages this tree into `runtime/sau/` and only
  needs the pinned Python dependencies (optionally from a local wheelhouse) —
  never the upstream git host.
- No PATH/手动配置: `resolve_sau` finds the bundled runtime first, so a clean
  machine works with zero manual setup.
