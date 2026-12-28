---
icon: lucide/code
---

# Development

Working on OpenFlight itself, plus the experimental and validation work that
is not part of the production path.

<div class="grid cards" markdown>

- :material-view-column: **[Kanban board](https://github.com/orgs/open-flight/projects/1)**

    What is being worked on, what is next, and what is free to pick up.
    Start here when looking for something to do.

- :material-hand-heart: **[Help needed](help-needed.md)**

    Testing and development work that would help most right now.

- :material-chip: **[Firmware build](firmware.md)**

    Build the IWR6843 configurable image from source. Not needed to flash the
    prebuilt release.

- :material-sine-wave: **[Spin replay bench](spin-replay.md)**

    The dechirped-sideband spin estimator test bench.

- :material-camera-outline: **[Camera & YOLO](camera-yolo.md)**

    Experimental vision work. Disabled in the production kiosk. For camera
    capture and shot replay, see the
    [OV9281 high-speed camera guide](../camera/README.md).

</div>

## Contributing

See [`CONTRIBUTING.md`](https://github.com/open-flight/openflight/blob/main/CONTRIBUTING.md)
in the repository for development setup, code quality standards, and the pull
request process. Open work is tracked on the
[OpenFlight Kanban board](https://github.com/orgs/open-flight/projects/1). Every
card is open to pick up. **Ready** cards are confirmed as work the project
wants; **Backlog** cards are welcome too, they just are not confirmed yet. Say
you are on it in the issue and move it to In progress. Unsure where to start, or how? Ask on
[Discord](https://discord.gg/w8hhG4WVMN) or in
[Discussions](https://github.com/open-flight/openflight/discussions). All help
is good help.

The board also follows pull requests by itself, within about ten minutes. A
draft pull request goes to **In progress** and takes the issues it names with
it. A pull request that is ready goes to **In review**, together with the
issues it closes (`Fixes #123`). Sub-issues follow their parent when its card
moves. A card you move by hand stays where you put it.

!!! info "Help needed"

    Testing the IWR6843 self-trigger, TrackMan 4 comparison sessions, cheaper
    OPS243 firmware updates, newer OPS firmware features, the new radar front,
    radome tests, automatic setup measurement, camera sensor fusion, the
    mobile app and the software (SQLite storage): see
    **[Help Needed](help-needed.md)**.

Quick reference:

```bash
uv run pytest tests/ -v                        # tests
uv run pylint src/openflight/ --fail-under=9   # lint (must score 9.0+)
uv run ruff check src/openflight/              # format check
make docs-build                                # build these docs, strict
```

Always use `uv` for Python commands — never bare `python`, `pip`, or `pytest`.
