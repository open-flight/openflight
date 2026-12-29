# AGENTS.md

OpenFlight is a DIY golf launch monitor: OPS243-A Doppler radar for ball/club
speed and spin, an optional IWR6843 for launch angle and club path (K-LD7 is
deprecated, kept for existing builds). Python backend in `src/openflight/`,
React kiosk UI in `ui/`. How the pipeline works: `docs/how-it-works/`.

Lints, tests, CI and the PR audit enforce the mechanical rules. This file holds
only what they cannot check.

## Commands

```bash
uv run pytest tests/ -q                               # Python tests
uv run pylint src/openflight/ --fail-under=9          # lint
uv run ruff check src/openflight/ && uv run ruff format --check src/openflight/
cd ui && npm test && npm run lint && npm run build    # UI unit, lint, build
cd ui && npm run test:e2e                             # Playwright kiosk E2E
scripts/start-kiosk.sh --mock                         # run the app without hardware
```

Run Python tooling through `uv run`. `scripts/start-kiosk.sh` is how the app
starts in production; assume it unless told otherwise.

## Hardware facts not visible in code

- The OPS243-A must have rolling-buffer mode saved to flash once (firmware bug:
  HOST_INT mode changes at runtime):
  `uv run python scripts/hardware-test/test_rolling_buffer_persist.py --setup`,
  power-cycle, then `--test`.
- The sound trigger (SEN-14262 GATE → OPS243 HOST_INT) runs at 3.3 V with a
  resistor in R17; see `docs/build/sound-trigger.md`. It is deprecated, kept
  for existing builds and builds without the IWR6843: an IWR6843 build
  triggers itself (`--iwr6843-self-trigger`).
