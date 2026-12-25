#!/usr/bin/env bash
# Configure native X1202/X1206 telemetry and Raspberry Pi desktop display.

set -euo pipefail

BOOT_CONFIG="${OPENFLIGHT_GEEKWORM_BOOT_CONFIG:-/boot/firmware/config.txt}"
MODULES_CONFIG="${OPENFLIGHT_GEEKWORM_MODULES_CONFIG:-/etc/modules-load.d/openflight-geekworm.conf}"
POWER_SUPPLY_ROOT="${OPENFLIGHT_GEEKWORM_POWER_SUPPLY_ROOT:-/sys/class/power_supply}"
PI_MODEL_PATH="${OPENFLIGHT_GEEKWORM_PI_MODEL_PATH:-/proc/device-tree/model}"
OVERLAY_DIR="${OPENFLIGHT_GEEKWORM_OVERLAY_DIR:-/boot/firmware/overlays}"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"

I2C_LINE="dtparam=i2c_arm=on"
# Raspberry Pi's own overlay for the X120x boards (kernel 6.18.65 and later):
# the fuel gauge at 0x36 and the GPIO6 charger, linked so the battery reports
# Charging or Discharging.
X120X_OVERLAY="dtoverlay=geekworm-x120x"
# What earlier versions of this script wrote; replaced by the overlay above.
LEGACY_BATTERY_OVERLAY="dtoverlay=i2c-sensor,max17040"
LEGACY_CHARGER_OVERLAY="dtoverlay=gpio-charger,gpio=6,active_low=0,gpio_pull=down,type=mains"
# The first stock taskbar battery plugin that reads the kernel's capacity
# (raspberrypi-ui/pplug-batt#17).
PANEL_MIN_VERSION="1.12"
UPDATE_HINT="Update Raspberry Pi OS: sudo apt update && sudo apt full-upgrade"

VERIFY_ONLY=false
NO_PANEL=false
REBOOT_REQUIRED=false

log() {
    printf '[Geekworm] %s\n' "$*"
}

warn() {
    printf '[Geekworm] WARNING: %s\n' "$*" >&2
}

die() {
    printf '[Geekworm] ERROR: %s\n' "$*" >&2
    return 1
}

usage() {
    cat <<'EOF'
Usage: scripts/battery/geekworm/setup.sh [--verify] [--no-panel]

Configure native Linux telemetry for Geekworm X1202/X1206 UPS boards.

  --verify    Read-only verification after reboot
  --no-panel  Do not check the Raspberry Pi taskbar battery plugin
  -h, --help  Show this help

It does not install charging control or the low-battery shutdown; the shutdown
is scripts/battery/install_battery_guard.sh, which scripts/setup/setup.sh offers.
EOF
}

as_root() {
    if (( EUID == 0 )); then
        "$@"
    else
        sudo "$@"
    fi
}

is_pi_5() {
    [[ "${OPENFLIGHT_GEEKWORM_ALLOW_NON_PI:-0}" == "1" ]] && return 0
    [[ -r "$PI_MODEL_PATH" ]] && grep -aq "Raspberry Pi 5" "$PI_MODEL_PATH"
}

kernel_has_x120x_overlay() {
    [[ -f "$OVERLAY_DIR/geekworm-x120x.dtbo" ]]
}

# True when this wfplug-batt version reads the kernel's capacity.
panel_reads_capacity() {
    local version="$1"

    [[ -n "$version" ]] || return 1
    [[ "$(printf '%s\n%s\n' "$PANEL_MIN_VERSION" "$version" | sort -V | head -n 1)" \
        == "$PANEL_MIN_VERSION" ]]
}

# Replace the two lines earlier versions wrote with the X120x overlay, where
# the battery line was, or drop them when the X120x line is already there:
# both would bind the fuel gauge twice.
replace_legacy_overlays() {
    local config_path="$1"
    local updated

    updated="$(mktemp)"
    awk -v battery="$LEGACY_BATTERY_OVERLAY" -v charger="$LEGACY_CHARGER_OVERLAY" \
        -v x120x="$X120X_OVERLAY" '
        FNR == NR { if ($0 == x120x) have = 1; next }
        $0 == charger { next }
        $0 == battery { if (!have) { print x120x; have = 1 } next }
        { print }
    ' "$config_path" "$config_path" > "$updated"
    cat "$updated" > "$config_path"
    rm -f "$updated"
}

update_boot_config() {
    local config_path="$1"
    local conflicting
    local -a missing=()

    [[ -f "$config_path" ]] || die "Boot configuration not found: $config_path"

    conflicting="$(
        grep -E '^[[:space:]]*dtoverlay=gpio-charger([,[:space:]]|$)' "$config_path" \
            | grep -Fvx "$LEGACY_CHARGER_OVERLAY" || true
    )"
    if [[ -n "$conflicting" ]]; then
        die "A different gpio-charger overlay already exists: $conflicting"
    fi
    conflicting="$(
        grep -E '^[[:space:]]*dtoverlay=geekworm-x120x([,[:space:]]|$)' "$config_path" \
            | grep -Fvx "$X120X_OVERLAY" || true
    )"
    if [[ -n "$conflicting" ]]; then
        die "A different geekworm-x120x overlay already exists: $conflicting"
    fi

    grep -Fqx "$I2C_LINE" "$config_path" || missing+=("$I2C_LINE")
    replace_legacy_overlays "$config_path"
    grep -Fqx "$X120X_OVERLAY" "$config_path" || missing+=("$X120X_OVERLAY")

    if (( ${#missing[@]} == 0 )); then
        return 0
    fi

    {
        printf '\n[all]\n'
        printf '# OpenFlight Geekworm X1202/X1206 telemetry\n'
        printf '%s\n' "${missing[@]}"
    } >> "$config_path"
}

set_key_value() {
    local config_path="$1"
    local key="$2"
    local value="$3"
    local updated

    updated="$(mktemp)"
    awk -v key="$key" -v value="$value" '
        BEGIN { found = 0 }
        $0 ~ ("^" key "=") {
            if (!found) {
                print key "=" value
                found = 1
            }
            next
        }
        { print }
        END {
            if (!found)
                print key "=" value
        }
    ' "$config_path" > "$updated"
    mv "$updated" "$config_path"
}

update_eeprom_config() {
    local config_path="$1"

    set_key_value "$config_path" "PSU_MAX_CURRENT" "5000"
    set_key_value "$config_path" "POWER_OFF_ON_HALT" "1"
}

install_required_packages() {
    local -a missing=()
    local package

    for package in i2c-tools upower; do
        dpkg-query -W "$package" >/dev/null 2>&1 || missing+=("$package")
    done

    if (( ${#missing[@]} == 0 )); then
        log "Required OS packages are already installed."
        return
    fi

    log "Installing OS packages: ${missing[*]}"
    as_root apt-get update
    as_root apt-get install -y "${missing[@]}"
}

configure_i2c_module() {
    local current=""
    local temp

    if [[ -r "$MODULES_CONFIG" ]]; then
        current="$(<"$MODULES_CONFIG")"
    fi

    if [[ "$current" == "i2c-dev" ]] \
        || { [[ "$MODULES_CONFIG" == /etc/modules-load.d/* ]] \
            && grep -RqsE '^[[:space:]]*i2c-dev([[:space:]#]|$)' \
                /etc/modules /etc/modules-load.d 2>/dev/null; }; then
        log "i2c-dev boot module is already configured."
    else
        temp="$(mktemp)"
        printf 'i2c-dev\n' > "$temp"
        as_root install -D -m 0644 "$temp" "$MODULES_CONFIG"
        rm -f "$temp"
        log "Configured i2c-dev in $MODULES_CONFIG"
    fi

    as_root modprobe i2c-dev
}

configure_boot_overlays() {
    local current
    local updated
    local backup

    [[ -r "$BOOT_CONFIG" ]] || die "Cannot read $BOOT_CONFIG"
    if ! kernel_has_x120x_overlay; then
        warn "This kernel has no geekworm-x120x overlay (Raspberry Pi OS kernel 6.18.65 or later)."
        warn "Until you update, only the taskbar shows no battery; OpenFlight's kiosk still does."
        warn "$UPDATE_HINT"
    fi

    current="$(mktemp)"
    updated="$(mktemp)"
    as_root cp "$BOOT_CONFIG" "$current"
    cp "$current" "$updated"
    update_boot_config "$updated"

    if cmp -s "$current" "$updated"; then
        log "I2C and power-supply overlays are already configured."
    else
        backup="${BOOT_CONFIG}.pre-openflight-geekworm-${TIMESTAMP}"
        as_root cp -a "$BOOT_CONFIG" "$backup"
        as_root cp "$updated" "$BOOT_CONFIG"
        log "Updated $BOOT_CONFIG"
        log "Boot configuration backup: $backup"
        REBOOT_REQUIRED=true
    fi

    rm -f "$current" "$updated"
}

configure_eeprom() {
    local current
    local updated
    local backup

    if ! command -v rpi-eeprom-config >/dev/null 2>&1; then
        die "rpi-eeprom-config is unavailable; install current Raspberry Pi OS utilities"
    fi

    current="$(mktemp)"
    updated="$(mktemp)"
    rpi-eeprom-config > "$current"
    cp "$current" "$updated"
    update_eeprom_config "$updated"

    if cmp -s "$current" "$updated"; then
        log "Pi 5 EEPROM power settings are already configured."
    else
        backup="/boot/firmware/openflight-geekworm-eeprom-${TIMESTAMP}.conf"
        as_root install -m 0644 "$current" "$backup"
        as_root rpi-eeprom-config --apply "$updated"
        log "Scheduled Pi 5 EEPROM power settings for the next reboot."
        log "EEPROM configuration backup: $backup"
        REBOOT_REQUIRED=true
    fi

    rm -f "$current" "$updated"
}

# The stock taskbar plugin reads the battery from wfplug-batt 1.12. OpenFlight
# no longer ships its own build; an older plugin only needs an OS update.
check_panel() {
    local installed_version=""

    if [[ "$NO_PANEL" == "true" ]]; then
        log "Skipping the Raspberry Pi taskbar check (--no-panel)."
        return
    fi

    installed_version="$(dpkg-query -W -f='${Version}' wfplug-batt 2>/dev/null || true)"
    if [[ -z "$installed_version" ]]; then
        log "No Raspberry Pi taskbar battery plugin is installed; nothing to check."
    elif panel_reads_capacity "$installed_version"; then
        log "Taskbar battery plugin wfplug-batt $installed_version reads the battery."
    else
        warn "Taskbar battery plugin wfplug-batt $installed_version predates $PANEL_MIN_VERSION and shows 0%."
        warn "$UPDATE_HINT. OpenFlight's own battery display works either way."
    fi
}

find_power_supply() {
    local expected_type="$1"
    local candidate

    for candidate in "$POWER_SUPPLY_ROOT"/*; do
        [[ -d "$candidate" && -r "$candidate/type" ]] || continue
        if [[ "$(<"$candidate/type")" == "$expected_type" ]]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

verify_installation() {
    local failures=0
    local battery=""
    local charger=""
    local capacity
    local voltage
    local online
    local status
    local eeprom
    local line

    log "Verifying Geekworm Raspberry Pi configuration..."

    for line in "$I2C_LINE" "$X120X_OVERLAY"; do
        if grep -Fqx "$line" "$BOOT_CONFIG" 2>/dev/null; then
            log "Boot setting present: $line"
        else
            warn "Missing boot setting: $line (rerun setup)"
            failures=$((failures + 1))
        fi
    done
    if ! kernel_has_x120x_overlay; then
        warn "This kernel has no geekworm-x120x overlay (Raspberry Pi OS kernel 6.18.65 or later)."
        warn "Until you update, only the taskbar shows no battery; OpenFlight's kiosk still does."
        warn "$UPDATE_HINT"
    fi

    eeprom="$(rpi-eeprom-config 2>/dev/null || true)"
    for line in "PSU_MAX_CURRENT=5000" "POWER_OFF_ON_HALT=1"; do
        if grep -Fqx "$line" <<< "$eeprom"; then
            log "EEPROM setting present: $line"
        else
            warn "Missing EEPROM setting: $line"
            failures=$((failures + 1))
        fi
    done

    if lsmod | grep -q '^max17040_battery'; then
        log "Kernel module loaded: max17040_battery"
    else
        warn "max17040_battery is not loaded; reboot may still be required."
        failures=$((failures + 1))
    fi

    if lsmod | grep -q '^gpio_charger'; then
        log "Kernel module loaded: gpio_charger"
    else
        warn "gpio_charger is not loaded; reboot may still be required."
        failures=$((failures + 1))
    fi

    battery="$(find_power_supply Battery || true)"
    if [[ -n "$battery" && -r "$battery/capacity" && -r "$battery/voltage_now" ]]; then
        capacity="$(<"$battery/capacity")"
        voltage="$(<"$battery/voltage_now")"
        status="$(cat "$battery/status" 2>/dev/null || printf 'unreadable')"
        log "Battery: capacity=${capacity}% voltage_now=${voltage}uV status=$status"
    else
        warn "Native Battery supply is unavailable under $POWER_SUPPLY_ROOT"
        failures=$((failures + 1))
    fi

    charger="$(find_power_supply Mains || true)"
    if [[ -n "$charger" && -r "$charger/online" ]]; then
        online="$(<"$charger/online")"
        log "External power: online=$online"
    else
        warn "Native Mains supply is unavailable under $POWER_SUPPLY_ROOT"
        failures=$((failures + 1))
    fi

    if command -v upower >/dev/null 2>&1; then
        if upower -e | grep -q '/battery_'; then
            log "UPower discovered the battery."
        else
            warn "UPower has not discovered the battery yet."
        fi
    fi

    check_panel

    if command -v vcgencmd >/dev/null 2>&1; then
        log "Pi power flags: $(vcgencmd get_throttled)"
    fi

    if (( failures > 0 )); then
        die "Verification failed with $failures issue(s)."
        return 1
    fi

    log "Geekworm power telemetry is ready."
}

main() {
    while (( $# > 0 )); do
        case "$1" in
            --verify)
                VERIFY_ONLY=true
                ;;
            --no-panel)
                NO_PANEL=true
                ;;
            -h|--help)
                usage
                return 0
                ;;
            *)
                usage >&2
                die "Unknown option: $1"
                ;;
        esac
        shift
    done

    is_pi_5 || die "This setup supports Raspberry Pi 5 only."

    if [[ "$VERIFY_ONLY" == "true" ]]; then
        verify_installation
        return
    fi

    if (( EUID != 0 )); then
        sudo -v
    fi

    log "Configuring X1202/X1206 native power telemetry."
    install_required_packages
    configure_i2c_module
    configure_boot_overlays
    configure_eeprom
    check_panel

    log "No charging-control or low-battery shutdown service was installed."
    log "For the shutdown, run: scripts/battery/install_battery_guard.sh"
    if [[ "$REBOOT_REQUIRED" == "true" ]]; then
        log "Reboot required. After reboot, run: scripts/battery/geekworm/setup.sh --verify"
    else
        verify_installation
    fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
