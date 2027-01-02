"""The shipped IWR6843 image itself: code the host build cannot vouch for."""

from pathlib import Path

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware"

# armcl 20.2.7's wrong code for l3_angle_estimate's first loop (firmware up to
# 1.1.0): two "ADDS R0, #8" per channel around the two stores, so half of the
# corrected values were never written and most others went to the wrong channel.
MISCOMPILED_LOOP = bytes.fromhex("0830 40ED010A 0830 7F1E 00ED020A")


def _image(version: str) -> bytes:
    return (FIRMWARE / "releases" / f"openflight_iwr6843_v{version}.bin").read_bytes()


def test_the_signature_finds_the_loop_in_an_affected_image():
    assert _image("1.1.0").count(MISCOMPILED_LOOP) == 1


def test_the_current_image_does_not_contain_the_miscompiled_loop():
    version = (FIRMWARE / "VERSION").read_text(encoding="utf-8").strip()
    assert MISCOMPILED_LOOP not in _image(version)
