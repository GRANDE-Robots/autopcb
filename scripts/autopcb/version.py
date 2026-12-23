"""version.py: the version of the installed AutoPCB package.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from importlib import metadata


class InstalledVersion:
    """Reads the version that the installed package records."""

    def __call__(self) -> str:
        """The installed AutoPCB version, or ``unknown`` when it is not installed."""
        try:
            return metadata.version("autopcb")
        except metadata.PackageNotFoundError:
            return "unknown"


installed_version = InstalledVersion()
