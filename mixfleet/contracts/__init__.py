"""Platform-neutral shared contracts for MixFleet desktop + Android.

Everything in this package is pure Python (stdlib only, no platform APIs, no
subprocess, no filesystem mutation). It defines the vocabulary that both the
desktop legacy seams and the Android port adapters must satisfy:

- :mod:`mixfleet.contracts.states`     task / step / receipt state machines + recovery rules
- :mod:`mixfleet.contracts.migration`  migration package manifest + cookie/login exclusion policy
- :mod:`mixfleet.contracts.schema_lite` small JSON-Schema validator used to enforce the schemas

Machine-readable schemas and language-neutral cases live under ``contracts/``.
"""

CONTRACT_VERSION = 1
SCHEMA_VERSION = 1

__all__ = ["CONTRACT_VERSION", "SCHEMA_VERSION"]
