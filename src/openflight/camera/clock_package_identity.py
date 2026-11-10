"""Exact software-reviewed package identities; no hardware qualification or I/O."""

from dataclasses import dataclass
from types import MappingProxyType

LEGACY_IDLE_MANIFEST = "1814a600bec8cc6a8e65957ff498c0cc6689412e954840bcbe770c905b7faeb8"
NORMAL_MANIFEST = "21f9d6c4d14b44b9d5ea0dbd23a8ba885dd1f49e52bcae04f92b4aab715d2573"
NORMAL_SLOT_MANIFEST = "1d50a1fd3eea426b2ddffd8cac10fd6fe61339dc82b9b8020873eb791433af28"
VALIDATION_MANIFEST = "b5016b0fecb116575018dd23bde091b29de6bf00d3dffcc42c2c550d7d6069aa"


@dataclass(frozen=True)
class ClockPackageIdentity:
    """Pinned bytes and supported host routes, independent of live device state."""

    build: str
    ram_sha256: str
    startup_marker: bytes | None
    shot_dumps: bool
    pristine_resume: bool
    normal_slot_clocks: bool


PACKAGE_IDENTITIES = MappingProxyType(
    {
        LEGACY_IDLE_MANIFEST: ClockPackageIdentity(
            "c2dd981eb48225a75e431a7930f3ded38068e8720cc0007ef4dd163fe4514ce1",
            "12b15e27b138ad4ba62e17dfbf5cd75deb2151809274fe51f2c47d2b3da6e192",
            None,
            False,
            False,
            False,
        ),
        NORMAL_MANIFEST: ClockPackageIdentity(
            "9378430e391e8da317ce7552c6173159c8416490a5090f659b1da04fc37d0879",
            "e3b90b8b88a331ae10192660a9e1cc8092db8d0f17959f79c8d394e41163a0ea",
            b"usb-result-freeze-fix",
            True,
            True,
            False,
        ),
        NORMAL_SLOT_MANIFEST: ClockPackageIdentity(
            "6dda1b254c810af80d522c63313e08a1e0d774ba61aa9d12d11fc704a91554f8",
            "1e42f7865e8e851d17d3decafcbbd8e3a250ee006437425f7c9db1f634e5ca40",
            b"normal-slot-clock-v1",
            True,
            True,
            True,
        ),
        VALIDATION_MANIFEST: ClockPackageIdentity(
            "00d0fb0e7f01c249f1977959aecc392fb111f22c4711c61774f982b75e7f0344",
            "87ae0803858963f0f6b1c9b1786a621e43e19d529a339e317c6dfbf390d9c8da",
            b"quality-owner-validation-v1",
            True,
            True,
            True,
        ),
    }
)


def reviewed_package_identity(manifest_sha256: str) -> ClockPackageIdentity:
    """Resolve only an exact reviewed manifest, never a self-declared build/capability."""
    if not isinstance(manifest_sha256, str) or manifest_sha256 not in PACKAGE_IDENTITIES:
        raise ValueError("Unknown software-reviewed clock package manifest")
    return PACKAGE_IDENTITIES[manifest_sha256]
