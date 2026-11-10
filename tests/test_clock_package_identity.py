"""A pinned identity is software admission, not hardware qualification."""

from dataclasses import FrozenInstanceError

import pytest

NORMAL = "21f9d6c4d14b44b9d5ea0dbd23a8ba885dd1f49e52bcae04f92b4aab715d2573"
SLOT = "1d50a1fd3eea426b2ddffd8cac10fd6fe61339dc82b9b8020873eb791433af28"
OFFLINE = "949d3ea23069f65a57971facced48c5c4de1d7bbdfac18bdd583165b53b944e2"


def test_shared_registry_pins_both_resume_images_and_keeps_old_idle_only():
    from openflight.camera.clock_package_identity import (
        PACKAGE_IDENTITIES,
        reviewed_package_identity,
    )

    normal, slot = (reviewed_package_identity(sha) for sha in (NORMAL, SLOT))
    assert normal.build.startswith("9378430e") and normal.startup_marker == b"usb-result-freeze-fix"
    assert slot.build == "6dda1b254c810af80d522c63313e08a1e0d774ba61aa9d12d11fc704a91554f8"
    assert slot.ram_sha256 == "1e42f7865e8e851d17d3decafcbbd8e3a250ee006437425f7c9db1f634e5ca40"
    assert slot.startup_marker == b"normal-slot-clock-v1"
    assert normal.shot_dumps and normal.pristine_resume and not normal.normal_slot_clocks
    assert slot.shot_dumps and slot.pristine_resume and slot.normal_slot_clocks
    idle = reviewed_package_identity(
        "1814a600bec8cc6a8e65957ff498c0cc6689412e954840bcbe770c905b7faeb8"
    )
    assert not idle.shot_dumps and not idle.pristine_resume and not idle.normal_slot_clocks
    with pytest.raises(TypeError):
        PACKAGE_IDENTITIES["other"] = slot
    with pytest.raises(FrozenInstanceError):
        slot.build = "other"


def test_validation_identity_is_explicit_and_retains_existing_entries():
    from openflight.camera.clock_package_identity import (
        PACKAGE_IDENTITIES,
        VALIDATION_MANIFEST,
        reviewed_package_identity,
    )

    identity = reviewed_package_identity(VALIDATION_MANIFEST)
    assert len(PACKAGE_IDENTITIES) == 4
    assert identity.build == "00d0fb0e7f01c249f1977959aecc392fb111f22c4711c61774f982b75e7f0344"
    assert identity.ram_sha256 == "87ae0803858963f0f6b1c9b1786a621e43e19d529a339e317c6dfbf390d9c8da"
    assert identity.startup_marker == b"quality-owner-validation-v1"
    assert identity.shot_dumps and identity.pristine_resume and identity.normal_slot_clocks


@pytest.mark.parametrize(
    "digest",
    [OFFLINE, "28376390d1c30497f30a9e08d69599a2867675e47046495ded6093011040574e", "other", None],
)
def test_unknown_or_frozen_offline_candidate_has_no_admission(digest):
    from openflight.camera.clock_package_identity import reviewed_package_identity

    with pytest.raises(ValueError, match="reviewed"):
        reviewed_package_identity(digest)
