# Sourced by setup and kiosk scripts. OpenFlight requires the Python that
# ships with current Raspberry Pi OS: Trixie (Debian 13) has 3.13. Keep this
# in step with requires-python in pyproject.toml (tests/test_python_requirement.py).
OPENFLIGHT_MIN_PYTHON="3.13"

# Prints MAJOR.MINOR of the given interpreter; fails if it cannot run.
openflight_python_version() {
    local python="$1" v
    v="$("$python" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")' 2>/dev/null)" || return 1
    [[ "$v" =~ ^[0-9]+\.[0-9]+$ ]] || return 1
    printf '%s' "$v"
}

openflight_python_meets_min() {
    local current cmaj cmin mmaj mmin
    current="$(openflight_python_version "$1")" || return 1
    IFS=. read -r cmaj cmin <<<"$current"
    IFS=. read -r mmaj mmin <<<"$OPENFLIGHT_MIN_PYTHON"
    if (( cmaj != mmaj )); then (( cmaj > mmaj )); return; fi
    (( cmin >= mmin ))
}

openflight_python_install_hint() {
    cat <<'EOF'
OpenFlight needs Python 3.13, from the latest Raspberry Pi OS (Trixie): keep your OS updated.
Then confirm with: python3 --version
EOF
}
