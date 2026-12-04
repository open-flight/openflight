# Testing and contributing to the fusion integration

Use `integration/fusion-2026-11-17` to test the integrated radar, camera, and
kiosk work. It includes the [October integration history](https://github.com/HarjotDhanota/openflight/commit/0fa9870b)
and the November 17 fusion changes. The integration is for evaluation. It has
software and recorded-fixture coverage, with physical accuracy, compatibility
across builds, and shared acquisition timing still to qualify.

## Try it

To keep your installed checkout available, clone the branch into a separate
directory.

```bash
git clone --branch integration/fusion-2026-11-17 \
  https://github.com/HarjotDhanota/openflight.git openflight-fusion
cd openflight-fusion
```

**Without hardware.** Build the kiosk UI with the Node version required by
`ui/package.json`, then start the mock server on loopback. Mock mode can show
shot publication and delayed enrichment without exercising sensor fusion.

```bash
cd ui
npm ci
npm run build
cd ..
uv run --extra ui --extra camera openflight-server --mock \
  --mock-enrichment-ms 100 --host 127.0.0.1 --web-port 8080 --no-logging \
  --setup-file ./fusion-test-setup.json --profiles-path ./fusion-test-profiles.json
```

Open `http://127.0.0.1:8080` and choose **Simulate shot**. The checked-in
replay and range/aim regressions exercise the fusion code offline. The October 27 test
re-solves four shots from their saved inputs against the reference optics.
The full-shot replay tests also cover the recorded context and refused inputs.

```bash
uv run --extra ui --extra camera pytest -q \
  tests/test_oct27_shots_solve_alone.py tests/test_full_shot_replay.py \
  tests/test_calibrated_full_shot_replay.py tests/test_calibrated_target_frame.py \
  tests/test_camera_range_bias.py tests/test_fallback_chain.py \
  tests/test_per_shot_ball_side_full_speed.py
```

For a session you record yourself, use the [raw fusion replay guide](../camera/raw-fusion-replay.md).
Replay needs the session log and the retained captures for the stages you want
to exercise. The branch includes regression fixtures. The standalone test-bench
repository, private session archive, and native RAM package are separate.

**On a Pi.** Start with the [OV9281 setup](../camera/README.md),
[IWR6843 operator guide](../iwr6843/index.md), and
[live calibrated fusion guide](../camera/live-calibrated-fusion.md).
Use the rig file for your enclosure and the optical and placement pair for
your camera, lens, focus, and saved image mode. Select your lens ID explicitly.
The included v3 geometry and 6 mm pairs are references for that configuration.
Check the recorded calibration selection. An unavailable or rejected pair can
leave the shot on the nominal camera model.
Verify the radar ports and stop any running kiosk that owns the sensors. Keep
the evaluation setup and logs separate from the installed kiosk's files. Use
the [tester guide](../tester-guide/README.md) for the box, aim, range, and free
play steps, while keeping this branch checked out.

Begin with the ordinary shared sound trigger described in the
[trigger policy guide](trigger-policy-operator-guide.md). The optional
[independent native trigger path](native-fusion-free-play.md) requires its
reviewed IWR RAM package, supported firmware, and additional wiring. It retains
conditional timing evidence and still needs a physical timing comparison.

Save the commit, firmware versions, rig and calibration identifiers, capture
mode, and trigger policy with the results. Try shots with a visible resting
ball at different positions. Check which range, side offset, and target frame
each shot used. Re-run setup after moving or turning the unit. Keep both
successful shots and refused or partial attempts so a replay can explain which
inputs the kiosk had.

## Where to find the work

| Area | Starting point |
| --- | --- |
| Ball location, rig geometry, and aim | `unit_frame.py`, `surface_height.py`, and `camera/target_line.py` under `src/openflight`. See [sensor positioning](../how-it-works/positioning.md). |
| Camera, club delivery, and impact | `src/openflight/camera`. See [calibrated fusion](../camera/live-calibrated-fusion.md), [club delivery views](../camera/club-delivery-views.md), and [impact location](../camera/impact-location.md). |
| Radar, firmware, and capture timing | `src/openflight/iwr6843`, `firmware/iwr6843`, and `src/openflight/rolling_buffer`. See the [trigger policy guide](trigger-policy-operator-guide.md) and [timing validation](../camera/timing-validation.md). |
| Kiosk, tester, and evidence export | `scripts/start-kiosk.sh`, `scripts/start-tester.sh`, `src/openflight/camera/tester_server.py`, and `ui/src`. See the [tester guide](../tester-guide/README.md) and [session review workflow](../camera/session-review-workflow.md). |
| Full shot metrics and replay | `src/openflight/shot_models.py`, `src/openflight/full_shot_replay.py`, and `scripts/analysis/replay_raw_fusion.py`. See [metric coverage](../reference/metric-coverage.md). |

## Where Claude left off

Start with the **STATUS, END OF 17 NOV** section of the
[fusion input audit](fusion-input-audit-2026-11-17.txt). The earlier sections
describe the code and captures at audit time. The status section records the
later fixes and distinguishes findings checked against code or data from
findings reported by reviewers.

| Audit item | What the integration contains |
| --- | --- |
| E1 | Live and full-shot replay share the ball-then-radar processing order (`8693ac10`). The IWR-only replay snapshot issue remains open. |
| B1 | The target-line turn is applied once to each horizontal output, including those from the calibrated camera (`24dcf38d`). Physical camera-to-IWR yaw and the radar's azimuth reference are still open (B3). |
| A5 | OPS speed correction uses the shot's ball side offset when available and the setup value as a fallback (`96107cbf`). |
| E2 | The camera fallback reads the selected range's uncertainty and records its provenance (`ecceaf13`). |
| C2 | Camera depth corrects the IWR walk's range bias (`a57e2d34`). The radar club gate and impact-contact check still compare ranges on different datums. |

The first follow-up is A1–A3. A camera-located ball can still take precedence
when the radar disagrees, and a shot that cannot place its ball can reuse setup
position. Validate an independent range cross-check and carry the uncertainty
or assumed status through dependent metrics. Also open are the radar phase and
timing inputs (C1 and C3), camera model and lens binding (D1–D6), and the other
findings listed in the audit. B2 was downgraded after the owner confirmed the
10-degree radar mounting angle. An in-place measurement is still useful for
separating radar mount, enclosure inclination, and camera pitch.

## Preparing a pull request

For work on the shared integration, target `integration/fusion-2026-11-17`.
For a contribution to the main project, create a topic branch from current
`open-flight/openflight:main` and port one feature or fix with the tests and
docs it needs. Compare the result against upstream `main`. The integration's
changes share files and dependencies, so a short original commit may still
need adaptation. The [upstream contribution guide](https://github.com/open-flight/openflight/blob/main/CONTRIBUTING.md)
and [PR template](https://github.com/open-flight/openflight/blob/main/.github/pull_request_template.md) apply. Upstream
guidance caps a PR at 50 changed files and 2,000 changed lines.

```bash
# If upstream is missing, add https://github.com/open-flight/openflight.git as upstream.
git fetch upstream
git switch -c fix/fusion-one-change upstream/main
# Port the selected change and its regression, then review the committed diff.
git diff --stat upstream/main...HEAD
```

The [module inventory](https://github.com/HarjotDhanota/openflight/blob/integration/fusion-2026-11-17/config/module_buckets.json) records where
the intended boundaries are. Python loads optional kiosk extensions and shot
metrics through entry points in `pyproject.toml`. The import-boundary tests
check that upstream-bound code can stand apart from fork-only modules. Use
these boundaries to prepare and test individual PR branches against their target.

| Inventory entry | How to use it |
| --- | --- |
| `FUSION`, `PRODUCT`, `DOCS-USER` | Candidate sensor, product, and user-facing changes. Take the files or hunks needed by the selected feature. |
| `TESTER`, `RESEARCH` | Keep fork-specific tooling, research, and its fixtures on the integration branch. For a main-project PR, use the smallest portable regression that proves the fix. |
| `part_e` | Shot models and associated tests and docs. These need separate review, including their metric and dependency contracts. |
| `mixed` | Shared files such as `server.py`, `capture_runtime.py`, and `start-kiosk.sh` that contain work from more than one area. Port the relevant hunks and verify that a stock upstream deployment still starts. |

Useful slices to investigate are the target-line transform, inclinometer
averaging, IWR range-bias propagation, and replay stage ordering. Range-bias
propagation needs the range-evidence types. Replay ordering needs the full-shot
replay entry point. Check for existing upstream work before starting.

Preserve original authors and link source commits in the PR. When a commit can
be carried over as-is, `git cherry-pick -x <commit>` records its source. If
rewriting or squashing incorporates somebody else's work, preserve their
credit in the resulting commit and describe the origin in the PR. Record which
checks used mocks, recorded data, or physical hardware, and follow the
[AI disclosure policy](https://github.com/open-flight/openflight/blob/main/AI-POLICY.md).
