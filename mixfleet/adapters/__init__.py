"""Port adapters.

- ``desktop``: Windows / macOS / Linux implementations that wrap the existing
  desktop legacy code (FFmpeg subprocess, sau CLI, os.startfile, Windows font
  paths, JSON files). All platform-specific calls live here or in the legacy
  modules listed in ``contracts/desktop-specific-allowlist.v1.json``.
- ``fake``: deterministic in-memory adapters for contract tests.
"""
