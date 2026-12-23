"""Legacy seams: stable facades over the existing desktop implementation.

These facades let contract cases and golden baselines exercise the legacy
desktop behavior without reaching into private internals, and give the later
strangler-fig migration (#06 / #14) a single place to swap implementations.

- :class:`~mixfleet.seams.mix.LegacyMixSeam`             mix plan / render spec / render
- :class:`~mixfleet.seams.publish.LegacyPublishSeam`     publish validation / receipt views / hints
- :class:`~mixfleet.seams.publish.LegacyPublishFlowSeam` real publish/receipt flow on AppCore
- :class:`~mixfleet.seams.sau.LegacySauSeam`             sau wrapper conventions (argv / cookie / QR)
- :class:`~mixfleet.seams.settings.LegacySettingsSeam`   settings read/write
- :class:`~mixfleet.seams.tasks.LegacyRecoverySeam`      legacy crash-recovery + state v1 projection
"""
from .mix import LegacyMixSeam
from .publish import LegacyPublishFlowSeam, LegacyPublishSeam
from .sau import LegacySauSeam
from .settings import LegacySettingsSeam
from .tasks import LegacyRecoverySeam, project_state_v1

__all__ = [
    "LegacyMixSeam",
    "LegacyPublishSeam",
    "LegacyPublishFlowSeam",
    "LegacySauSeam",
    "LegacySettingsSeam",
    "LegacyRecoverySeam",
    "project_state_v1",
]
