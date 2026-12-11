#!/bin/bash
#
# OpenFlight Setup Script
#
# Installs all dependencies, then (on a Raspberry Pi) walks through the
# one-time hardware configuration interactively:
#   - OPS243-A rolling buffer flash config
#   - K-LD7 device naming + FTDI low-latency rules
#   - Optional battery-provider telemetry
#   - Optional OV9281 camera overlay (connector found automatically)
#   - Optional charging for a RECHARGEABLE Pi 5 RTC backup battery
#   - Optional LIS3DH inclinometer: I2C, and a check that +Y points at the ball
#   - BlueZ config for the BLE phone app (no pairing prompts)
#   - Auto-start on boot (systemd service)
#   - Desktop shortcut
#
# Usage:
#   ./scripts/setup/setup.sh                  # full interactive setup
#   ./scripts/setup/setup.sh --ops-port <path> # use an explicit OPS243 device
#   ./scripts/setup/setup.sh --deps-only      # install dependencies, skip hardware
#   ./scripts/setup/setup.sh --non-interactive # no prompts (deps only)
#
# Safe to re-run at any time.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log()  { echo -e "${GREEN}[OpenFlight]${NC} $1"; }
warn() { echo -e "${YELLOW}[OpenFlight]${NC} $1"; }
error() { echo -e "${RED}[OpenFlight]${NC} $1"; }
info() { echo -e "${BLUE}[OpenFlight]${NC} $1"; }

INTERACTIVE=true
DEPS_ONLY=false
OPS_PORT=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --non-interactive)
            INTERACTIVE=false
            DEPS_ONLY=true
            shift
            ;;
        --deps-only)
            DEPS_ONLY=true
            shift
            ;;
        --ops-port)
            if [ -z "${2:-}" ]; then
                error "--ops-port requires a device path"
                exit 1
            fi
            OPS_PORT="$2"
            shift 2
            ;;
        --help|-h)
            awk 'NR>1 && !/^#/{exit} NR>1{sub(/^# ?/,""); print}' "$0"
            exit 0
            ;;
        *)
            error "Unknown option: $1 (try --help)"
            exit 1
            ;;
    esac
done

# Ask a yes/no question. Returns 0 for yes. Usage: confirm "Question?" [Y|N]
confirm() {
    local question="$1"
    local default="${2:-N}"
    local prompt suffix answer
    if [ "$default" == "Y" ]; then suffix="[Y/n]"; else suffix="[y/N]"; fi
    prompt="$(echo -e "${BLUE}[OpenFlight]${NC} ${question} ${suffix} ")"
    read -r -p "$prompt" answer
    answer="${answer:-$default}"
    [[ "$answer" =~ ^[Yy]$ ]]
}

cd "$PROJECT_DIR"

echo ""
echo -e "${GREEN}╔═══════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║         OpenFlight Setup Script           ║${NC}"
echo -e "${GREEN}║     DIY Golf Launch Monitor Setup         ║${NC}"
echo -e "${GREEN}╚═══════════════════════════════════════════╝${NC}"
echo ""

# Detect platform
if [[ "$OSTYPE" == "linux-gnu"* ]]; then
    PLATFORM="linux"
    if grep -q "Raspberry Pi" /proc/cpuinfo 2>/dev/null; then
        PLATFORM="pi"
        log "Detected Raspberry Pi"
    else
        log "Detected Linux"
    fi
elif [[ "$OSTYPE" == "darwin"* ]]; then
    PLATFORM="macos"
    log "Detected macOS"
else
    PLATFORM="unknown"
    warn "Unknown platform: $OSTYPE"
fi

# ──────────────────────────────────────────────────────────────────────
# Phase 1: Dependencies
# ──────────────────────────────────────────────────────────────────────

# Camera shot replay converts frames to H.264 only after the user selects
# Replay. FFmpeg is a system binary, so it cannot be managed by uv.
if [[ "$PLATFORM" == "pi" ]]; then
    if command -v ffmpeg &> /dev/null; then
        log "FFmpeg found ✓"
    else
        log "Installing FFmpeg for camera shot replay..."
        sudo apt-get update
        sudo apt-get install -y ffmpeg
        log "FFmpeg installed ✓"
    fi
elif ! command -v ffmpeg &> /dev/null; then
    warn "FFmpeg not found. It is required only for on-demand camera shot replay."
fi

# Check for Python 3.9+
log "Checking Python version..."
if command -v python3 &> /dev/null; then
    PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
    PYTHON_MAJOR=$(echo "$PYTHON_VERSION" | cut -d. -f1)
    PYTHON_MINOR=$(echo "$PYTHON_VERSION" | cut -d. -f2)

    if [ "$PYTHON_MAJOR" -ge 3 ] && [ "$PYTHON_MINOR" -ge 9 ]; then
        log "Python $PYTHON_VERSION found ✓"
    else
        error "Python 3.9+ required, found $PYTHON_VERSION"
        exit 1
    fi
else
    error "Python 3 not found. Please install Python 3.9+"
    exit 1
fi

# Check for Node.js (Electron 44's npm installer requires 22.12+)
# shellcheck source=../require-node.sh
source "$SCRIPT_DIR/../require-node.sh"
log "Checking Node.js..."
if openflight_node_meets_min; then
    log "Node.js $(openflight_node_version) found ✓"
else
    error "Node.js $OPENFLIGHT_MIN_NODE+ required, found $(openflight_node_version 2>/dev/null || echo none)"
    openflight_node_install_hint
    exit 1
fi

# Check for npm
if ! command -v npm &> /dev/null; then
    error "npm not found. Please install npm"
    exit 1
fi

# Install uv if not present (for faster pip installs)
if ! command -v uv &> /dev/null; then
    log "Installing uv (fast Python package manager)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    # Source the new path
    export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
fi

# Create virtual environment
if [ ! -d .venv ]; then
    log "Creating Python virtual environment..."
    python3 -m venv .venv
    log "Created venv"
fi

# Activate venv
source .venv/bin/activate
log "Activated virtual environment"

# Install Python dependencies
log "Installing Python dependencies..."
if command -v uv &> /dev/null; then
    uv pip install -e ".[ui,analysis,ble]"
else
    pip install -e ".[ui,analysis,ble]"
fi
# Camera dependencies are disabled for the radar-only production path.
# If camera support returns, re-enable the optional camera extra in
# pyproject.toml and restore installation here.
log "Python dependencies installed ✓"

# Install dev dependencies
log "Installing development dependencies..."
if command -v uv &> /dev/null; then
    uv pip install pytest ruff pylint
else
    pip install pytest ruff pylint
fi
log "Dev dependencies installed ✓"

# Install Node.js dependencies and build UI
log "Installing Node.js dependencies..."
cd ui
npm install
log "Node.js dependencies installed ✓"

log "Building UI..."
npm run build
log "UI built ✓"
cd ..

# Make scripts executable
chmod +x scripts/*.sh scripts/setup/*.sh scripts/battery/*/*.sh

# Run tests to verify installation
log "Running tests to verify installation..."
if python -m pytest tests/ -q --tb=no; then
    log "All tests passed ✓"
else
    warn "Some tests failed - installation may be incomplete"
fi

# ──────────────────────────────────────────────────────────────────────
# Phase 2: Hardware configuration (Raspberry Pi, interactive)
# ──────────────────────────────────────────────────────────────────────

if [ "$PLATFORM" == "pi" ] && [ "$DEPS_ONLY" == "false" ] && [ "$INTERACTIVE" == "true" ]; then
    echo ""
    echo -e "${GREEN}=== Hardware Setup ===${NC}"
    echo ""
    info "Dependencies are installed. The next steps configure your hardware."
    info "You can skip any step and re-run this script later."

    # --- OPS243-A rolling buffer flash config ---
    echo ""
    if confirm "Configure the OPS243-A radar now? (it must be plugged in)" "Y"; then
        OPS_ARGS=()
        if [ -n "$OPS_PORT" ]; then
            OPS_ARGS=(--port "$OPS_PORT")
        fi
        log "Saving rolling buffer mode to the radar's flash memory..."
        if python scripts/hardware-test/test_rolling_buffer_persist.py --setup "${OPS_ARGS[@]}"; then
            echo ""
            info "Now power cycle the radar: disconnect its power, wait 3 seconds,"
            info "and reconnect it. (This works around a firmware bug — one time only.)"
            read -r -p "Press Enter after powering it back on... " _
            sleep 2
            log "Verifying (make a sharp sound near the sound detector when asked)..."
            if python scripts/hardware-test/test_rolling_buffer_persist.py --test "${OPS_ARGS[@]}"; then
                log "OPS243-A configured ✓"
            else
                warn "Verification failed. See docs/setup/raspberry-pi.md → Troubleshooting."
            fi
        else
            warn "Radar configuration failed — is the OPS243-A plugged in?"
            warn "You can re-run this script, or see docs/setup/raspberry-pi.md."
        fi
    else
        info "Skipped. Run later with:"
        info "    uv run python scripts/hardware-test/test_rolling_buffer_persist.py --setup"
    fi

    # --- K-LD7 device naming + latency ---
    echo ""
    if confirm "Do you have K-LD7 angle radars to set up?" "N"; then
        "$SCRIPT_DIR/setup_kld7_devices.sh"
    else
        info "Skipped. Run later with: ./scripts/setup/setup_kld7_devices.sh"
    fi

    # --- Geekworm X1202/X1206 power telemetry ---
    echo ""
    if confirm "Do you have a Geekworm X1202 or X1206 UPS to set up?" "N"; then
        # Not fatal: the I2C and battery overlays are written before the
        # taskbar package, so a panel failure must not skip the shutdown offer.
        if "$PROJECT_DIR/scripts/battery/geekworm/setup.sh"; then
            info "Reboot before verifying Geekworm telemetry with:"
            info "    ./scripts/battery/geekworm/setup.sh --verify"
        else
            warn "Geekworm setup did not finish. Fix the error above, then rerun:"
            warn "    ./scripts/battery/geekworm/setup.sh"
        fi
        # The guard waits quietly until the battery driver loads after reboot.
        if confirm "Power the Pi off automatically when the UPS battery runs low? (the cells are unprotected)" "Y"; then
            "$PROJECT_DIR/scripts/battery/install_battery_guard.sh" \
                || warn "Low-battery shutdown install failed. Rerun: ./scripts/battery/install_battery_guard.sh"
        else
            info "Skipped. Run later with: ./scripts/battery/install_battery_guard.sh"
        fi
    else
        info "Skipped. Run later with: ./scripts/battery/geekworm/setup.sh"
    fi

    # --- OV9281 camera ---
    # The firmware cannot auto-detect a third-party OV9281, so the script loads
    # its overlay on every connector not driving a DSI display; the kernel then
    # finds the camera on whichever CAM/DISP connector it is plugged into.
    echo ""
    if confirm "Do you have an InnoMaker OV9281 camera to set up?" "N"; then
        if "$SCRIPT_DIR/configure_ov9281_camera.sh"; then
            # The high-speed modes OpenFlight captures with need a patched
            # ov9282 module; one reboot covers both the overlay and the driver.
            log "Building the OV9281 high-speed driver for kernel $(uname -r)..."
            if "$SCRIPT_DIR/install_ov9281_high_speed_driver.sh"; then
                log "OV9281 high-speed driver installed ✓"
            else
                warn "High-speed driver install failed; the camera still works in its stock modes."
                warn "Retry later with: ./scripts/setup/install_ov9281_high_speed_driver.sh"
            fi
            info "Reboot before verifying the camera with:"
            info "    ./scripts/setup/configure_ov9281_camera.sh --verify"
            info "After a kernel upgrade, rerun the driver installer to restore the high-speed modes."
            warn "Manual step: the camera lens must be focused by hand. After rebooting, run"
            warn "    ./scripts/hardware-test/preview_camera_alignment.sh"
            warn "and turn the lens until a ball at the hitting position is sharp, then tighten"
            warn "its locking ring if it has one. Setup cannot focus the camera for you."
        else
            warn "Camera configuration failed. See docs/camera/README.md."
        fi
    else
        info "Skipped. Run later with: ./scripts/setup/configure_ov9281_camera.sh"
    fi

    # --- RTC backup battery charging (Pi 5) ---
    echo ""
    info "An RTC battery keeps log times correct offline. RECHARGEABLE only — never a CR2032."
    if confirm "Do you have a RECHARGEABLE RTC battery (e.g. the official one) fitted?" "N"; then
        "$SCRIPT_DIR/enable_rtc_battery_charging.sh" \
            || warn "RTC battery charging was not enabled. Run later with: ./scripts/setup/enable_rtc_battery_charging.sh"
    else
        info "Skipped. If you fit a rechargeable RTC battery later, run:"
        info "    ./scripts/setup/enable_rtc_battery_charging.sh"
    fi

    # --- LIS3DH inclinometer (optional) ---
    echo ""
    if confirm "Do you have an LIS3DH inclinometer to set up?" "N"; then
        info "Mount it flat in the LEFT floor bay (looking downrange) on M2.5 inserts."
        info "Point the board's Y arrow at the ball: the I2 / A1-A3 / SDO / CS pin row"
        info "faces downrange. Then positive Y is tilt-back, the sign OpenFlight uses,"
        info "so nothing needs flipping. Picture: docs/build/inclinometer.md"
        if command -v raspi-config > /dev/null && [ "$(sudo raspi-config nonint get_i2c)" != "0" ]; then
            log "Enabling I2C..."
            sudo raspi-config nonint do_i2c 0
        fi
        if [ ! -e /dev/i2c-1 ]; then
            warn "/dev/i2c-1 is not there yet. Reboot, then check the mounting with:"
            warn "    uv run python scripts/hardware-test/check_lis3dh_orientation.py"
        elif python scripts/hardware-test/check_lis3dh_orientation.py; then
            log "LIS3DH mounted with +Y toward the ball ✓"
        else
            warn "The LIS3DH check did not pass. Fix the mounting, then re-run:"
            warn "    uv run python scripts/hardware-test/check_lis3dh_orientation.py"
        fi
    else
        info "Skipped. See docs/build/inclinometer.md."
    fi

    # --- Bluetooth (BLE phone app) ---
    echo ""
    if "$SCRIPT_DIR/configure_bluetooth.sh" --check > /dev/null 2>&1; then
        log "Bluetooth already configured for the phone app ✓"
    elif confirm "Configure Bluetooth for the iPhone app? (stops repeated pairing prompts; restarts bluetooth)" "Y"; then
        "$SCRIPT_DIR/configure_bluetooth.sh" || warn "Bluetooth configuration failed. See docs/ios-ble.md → Troubleshooting."
    else
        info "Skipped. Run later with: ./scripts/setup/configure_bluetooth.sh"
    fi

    # --- Auto-start service ---
    echo ""
    if confirm "Start OpenFlight automatically on boot?" "N"; then
        log "Installing systemd service for user '$USER'..."
        sed -e "s|^User=.*|User=$USER|" \
            -e "s|/home/coleman/openflight|$PROJECT_DIR|g" \
            "$SCRIPT_DIR/openflight.service" | sudo tee /etc/systemd/system/openflight.service > /dev/null
        sudo systemctl daemon-reload
        sudo systemctl enable openflight
        log "Service installed and enabled ✓ (starts on next boot)"
        info "Manage it with: sudo systemctl {start|stop|status} openflight"
    else
        info "Skipped. See docs/setup/raspberry-pi.md → Auto-Start on Boot."
    fi

    # --- Desktop shortcut ---
    echo ""
    if confirm "Add an OpenFlight shortcut to the desktop?" "N"; then
        "$SCRIPT_DIR/install_desktop_launcher.sh"
        log "Desktop shortcut setup complete ✓"
    fi

    # --- Cloud sync (opt-in) ---
    echo ""
    info "Cloud sync pushes *filtered* session logs (shots, not raw radar) to"
    info "FlightWeb so you can review them from anywhere. It is opt-in: nothing"
    info "leaves this Pi until you link it to your account."
    echo ""
    if confirm "Enable cloud sync for this Pi?" "N"; then
        log "Installing the cloud uploader timer (runs every ~10 min)..."
        for unit in openflight-cloud.service openflight-cloud.timer; do
            sed -e "s|^User=.*|User=$USER|" \
                -e "s|/home/coleman/openflight|$PROJECT_DIR|g" \
                "$SCRIPT_DIR/$unit" | sudo tee "/etc/systemd/system/$unit" > /dev/null
        done
        sudo systemctl daemon-reload
        sudo systemctl enable --now openflight-cloud.timer
        log "Cloud uploader timer installed and enabled ✓"

        echo ""
        if confirm "Link this Pi to your FlightWeb account now?" "Y"; then
            log "Starting device linking..."
            echo ""
            # `openflight-cloud` is on PATH via the activated venv. The command
            # prints a short code; enter it in your browser when prompted.
            if openflight-cloud link; then
                log "Pi linked ✓ — sessions will sync automatically from now on."
            else
                warn "Linking did not complete. Re-run any time with:"
                warn "    openflight-cloud link"
            fi
        else
            info "Skipped. Link later (the timer keeps running, but uploads stay"
            info "off until you do) with:"
            info "    openflight-cloud link"
        fi
        info "Check sync state any time with: openflight-cloud status"
    else
        info "Skipped. Enable later by re-running this script, or see"
        info "    docs/using/cloud-sync.md"
    fi
elif [ "$PLATFORM" == "pi" ]; then
    info "Skipping hardware setup ($([ "$INTERACTIVE" == "false" ] && echo "non-interactive" || echo "--deps-only"))."
    info "Run ./scripts/setup/setup.sh again without flags to configure hardware."
fi

# ──────────────────────────────────────────────────────────────────────
# Done
# ──────────────────────────────────────────────────────────────────────

echo ""
echo -e "${GREEN}╔═══════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║         Setup Complete! 🎉                ║${NC}"
echo -e "${GREEN}╚═══════════════════════════════════════════╝${NC}"
echo ""
log "Start OpenFlight:"
echo "    ./scripts/start-kiosk.sh                # Default: rolling buffer + sound trigger"
echo "    ./scripts/start-kiosk.sh --kld7         # With K-LD7 angle radars"
echo "    ./scripts/start-kiosk.sh --battery geekworm  # With Geekworm battery display"
echo "    ./scripts/start-kiosk.sh --mock         # Mock mode (no hardware)"
echo ""
log "Then open http://localhost:8080 (or use the touchscreen)."
echo ""
log "Cloud sync (optional):"
echo "    openflight-cloud link                   # pair this Pi with FlightWeb"
echo "    openflight-cloud status                 # linked? queued? parked?"
echo "    openflight-cloud push --dry-run         # see exactly what would upload"
echo ""
log "For details and troubleshooting, see docs/setup/raspberry-pi.md"
log "For cloud sync details, see docs/using/cloud-sync.md"
echo ""
