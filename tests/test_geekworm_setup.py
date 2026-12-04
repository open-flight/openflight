"""Tests for the Raspberry Pi Geekworm provisioning script."""

import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SETUP_SCRIPT = PROJECT_ROOT / "scripts" / "battery" / "geekworm" / "setup.sh"
BATTERY_SCRIPTS = PROJECT_ROOT / "scripts" / "battery"
X120X_OVERLAY = "dtoverlay=geekworm-x120x"
LEGACY_BATTERY_OVERLAY = "dtoverlay=i2c-sensor,max17040"
LEGACY_CHARGER_OVERLAY = "dtoverlay=gpio-charger,gpio=6,active_low=0,gpio_pull=down,type=mains"
BATTERY_GUIDE = PROJECT_ROOT / "docs" / "using" / "battery.md"
OPERATOR_GUIDE = PROJECT_ROOT / "docs" / "build" / "battery.md"
MAIN_SETUP_SCRIPT = PROJECT_ROOT / "scripts" / "setup" / "setup.sh"


def _run_function(function: str, argument: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; "$2" "$3"',
            "geekworm-test",
            SETUP_SCRIPT.as_posix(),
            function,
            argument.as_posix() if isinstance(argument, Path) else argument,
        ],
        check=False,
        capture_output=True,
        text=True,
    )


def test_setup_script_has_valid_bash_syntax():
    subprocess.run(["bash", "-n", SETUP_SCRIPT], check=True)


def test_boot_configuration_uses_the_kernel_x120x_overlay(tmp_path):
    config = tmp_path / "config.txt"
    config.write_text("[cm5]\nfoo=bar\n", encoding="ascii")

    first = _run_function("update_boot_config", config)
    first_content = config.read_text(encoding="ascii")
    second = _run_function("update_boot_config", config)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert config.read_text(encoding="ascii") == first_content
    assert first_content.count("dtparam=i2c_arm=on") == 1
    assert first_content.splitlines().count(X120X_OVERLAY) == 1
    assert LEGACY_BATTERY_OVERLAY not in first_content
    assert "gpio-charger" not in first_content
    assert "\n[all]\n# OpenFlight Geekworm" in first_content


def test_boot_configuration_replaces_the_old_overlays_in_place(tmp_path):
    # Both would bind the fuel gauge at 0x36 twice, so the old pair goes.
    config = tmp_path / "config.txt"
    config.write_text(
        f"dtparam=i2c_arm=on\n[all]\n{LEGACY_BATTERY_OVERLAY}\n{LEGACY_CHARGER_OVERLAY}\n"
        "dtoverlay=ov9281\n",
        encoding="ascii",
    )

    result = _run_function("update_boot_config", config)

    assert result.returncode == 0, result.stderr
    assert config.read_text(encoding="ascii") == (
        f"dtparam=i2c_arm=on\n[all]\n{X120X_OVERLAY}\ndtoverlay=ov9281\n"
    )


def test_boot_configuration_rejects_conflicting_charger_overlay(tmp_path):
    config = tmp_path / "config.txt"
    config.write_text(
        "dtoverlay=gpio-charger,gpio=7,active_low=1\n",
        encoding="ascii",
    )

    result = _run_function("update_boot_config", config)

    assert result.returncode != 0
    assert "different gpio-charger overlay" in result.stderr


def test_eeprom_configuration_replaces_and_deduplicates_power_settings(tmp_path):
    config = tmp_path / "eeprom.conf"
    config.write_text(
        "BOOT_UART=1\nPSU_MAX_CURRENT=3000\nPOWER_OFF_ON_HALT=0\nPSU_MAX_CURRENT=2000\n",
        encoding="ascii",
    )

    result = _run_function("update_eeprom_config", config)
    content = config.read_text(encoding="ascii")

    assert result.returncode == 0, result.stderr
    assert "BOOT_UART=1" in content
    assert content.count("PSU_MAX_CURRENT=5000") == 1
    assert content.count("POWER_OFF_ON_HALT=1") == 1
    assert "PSU_MAX_CURRENT=3000" not in content
    assert "POWER_OFF_ON_HALT=0" not in content


def test_the_stock_taskbar_reads_capacity_from_1_12_and_none_is_bundled():
    # raspberrypi-ui/pplug-batt#17, packaged as wfplug-batt 1.12.
    for version in ("1.12", "1.13"):
        assert _run_function("panel_reads_capacity", version).returncode == 0, version
    for version in ("", "1.11", "1.3+openflight4"):
        assert _run_function("panel_reads_capacity", version).returncode != 0, version
    assert not (BATTERY_SCRIPTS / "packages").exists()
    assert not (BATTERY_SCRIPTS / "patches").exists()


def test_operator_guide_links_models_and_distinguishes_batteries():
    guide = OPERATOR_GUIDE.read_text(encoding="utf-8")

    assert "https://geekworm.com/products/x1202" in guide
    assert "https://geekworm.com/products/x1206" in guide
    assert "Four 3.7V 18650 cells" in guide
    assert "Four 3.7V 21700 cells" in guide
    assert "X1206 V1.1" in guide
    assert "X1206 V2.0" in guide


def test_battery_guide_documents_provider_interface_and_cli():
    guide = BATTERY_GUIDE.read_text(encoding="utf-8")

    assert "--battery geekworm" in guide
    assert "PowerReader" in guide
    # The operator guide lives at docs/build/battery.md; this asserts the
    # provider overview still links to it.
    assert "../build/battery.md" in guide


def test_battery_guides_warn_against_charging_below_freezing():
    for guide_path in (BATTERY_GUIDE, OPERATOR_GUIDE):
        guide = guide_path.read_text(encoding="utf-8")

        assert "Do not charge" in guide
        assert "below 0 °C (32 °F)" in guide


def test_main_setup_offers_geekworm_provisioning():
    setup = MAIN_SETUP_SCRIPT.read_text(encoding="utf-8")

    assert 'confirm "Do you have a Geekworm X1202 or X1206 UPS to set up?"' in setup
    assert '"$PROJECT_DIR/scripts/battery/geekworm/setup.sh"' in setup


def _ups_setup_block() -> str:
    """The UPS step of scripts/setup/setup.sh, from its marker to the next step."""
    setup = MAIN_SETUP_SCRIPT.read_text(encoding="utf-8")
    start = setup.index("# --- Geekworm X1202/X1206 power telemetry ---")
    end = setup.index("# --- RTC backup battery charging", start)
    return setup[start:end]


def _run_ups_step(
    tmp_path: Path, answers: list[str], geekworm_exit: int = 0, guard_exit: int = 0
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the UPS step under set -e with stubbed scripts and scripted answers."""
    calls = tmp_path / "calls.log"
    battery_dir = tmp_path / "scripts" / "battery"
    (battery_dir / "geekworm").mkdir(parents=True)
    stubs = {
        battery_dir / "geekworm" / "setup.sh": ("geekworm", geekworm_exit),
        battery_dir / "install_battery_guard.sh": ("guard", guard_exit),
    }
    for path, (name, exit_code) in stubs.items():
        path.write_text(
            f'#!/bin/bash\necho {name} >> "{calls.as_posix()}"\nexit {exit_code}\n',
            encoding="ascii",
        )
        path.chmod(0o755)

    harness = f"""\
set -e
PROJECT_DIR="{tmp_path.as_posix()}"
ANSWERS=({" ".join(answers)})
confirm() {{
    local answer="${{ANSWERS[0]}}"
    ANSWERS=("${{ANSWERS[@]:1}}")
    echo "asked: $1 -> $answer"
    [[ "$answer" == "y" ]]
}}
info() {{ echo "info: $1"; }}
warn() {{ echo "warn: $1"; }}
{_ups_setup_block()}
echo "setup continued"
"""
    result = subprocess.run(["bash", "-c", harness], check=False, capture_output=True, text=True)
    logged = calls.read_text(encoding="ascii").split() if calls.exists() else []
    return result, logged


def test_ups_step_installs_low_battery_shutdown_when_accepted(tmp_path):
    result, calls = _run_ups_step(tmp_path, ["y", "y"])

    assert result.returncode == 0, result.stderr
    assert calls == ["geekworm", "guard"]
    assert "Power the Pi off automatically when the UPS battery runs low?" in result.stdout
    assert "setup continued" in result.stdout


def test_ups_step_skips_low_battery_shutdown_when_declined(tmp_path):
    result, calls = _run_ups_step(tmp_path, ["y", "n"])

    assert result.returncode == 0, result.stderr
    assert calls == ["geekworm"]
    assert "Run later with: ./scripts/battery/install_battery_guard.sh" in result.stdout


def test_ups_step_asks_nothing_more_without_a_ups(tmp_path):
    result, calls = _run_ups_step(tmp_path, ["n"])

    assert result.returncode == 0, result.stderr
    assert not calls
    assert "runs low" not in result.stdout


def test_ups_step_still_offers_shutdown_when_geekworm_setup_fails(tmp_path):
    # A failed taskbar package (issue #318) must not end the run or skip the guard.
    result, calls = _run_ups_step(tmp_path, ["y", "y"], geekworm_exit=1)

    assert result.returncode == 0, result.stderr
    assert calls == ["geekworm", "guard"]
    assert "warn: Geekworm setup did not finish." in result.stdout
    assert "Reboot before verifying" not in result.stdout
    assert "setup continued" in result.stdout


def test_ups_step_warns_and_continues_when_guard_install_fails(tmp_path):
    result, calls = _run_ups_step(tmp_path, ["y", "y"], guard_exit=1)

    assert result.returncode == 0, result.stderr
    assert calls == ["geekworm", "guard"]
    assert "warn: Low-battery shutdown install failed." in result.stdout
    assert "setup continued" in result.stdout


def test_ups_step_defaults_low_battery_shutdown_to_yes():
    block = _ups_setup_block()

    assert 'battery runs low? (the cells are unprotected)" "Y"' in block
