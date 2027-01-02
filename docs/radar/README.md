# OPS243 vendor documentation

Vendor PDFs for the OPS243-A Doppler radar, kept here so a build doesn't depend
on OmniPreSense's site staying up. Check the source URL before assuming a copy
is current — OmniPreSense revises these in place under new revision letters.

The older AN-010-AD and AN-027-A copies are kept next to the current
revisions because OpenFlight's code, tests and docs cite their page numbers.

| File | Rev | Date | Source |
|---|---|---|---|
| [`AN-010-AF_API_Interface.pdf`](AN-010-AF_API_Interface.pdf) | AF | 9 Sep 2026 | [omnipresense.com](https://omnipresense.com/wp-content/uploads/2026/09/AN-010-AF_API_Interface.pdf) — current; adds the 1.3.1 rolling-buffer speed trigger and FFT processing (rev AE) and corrects the speed-trigger command |
| [`AN-010-AD_API_Interface.pdf`](AN-010-AD_API_Interface.pdf) | AD | Oct 2025 | [omnipresense.com](https://omnipresense.com/wp-content/uploads/2025/10/AN-010-AD_API_Interface.pdf) |
| [`AN-013-H_Code-Update.pdf`](AN-013-H_Code-Update.pdf) | H | 17 Nov 2026 | [omnipresense.com](https://omnipresense.com/wp-content/uploads/2026/11/AN-013-H_Code-Update.pdf) — current; adds the UART update for code older than 1.3.3 by grounding `J2` pin 2 |
| [`AN-027-C_Rolling-Buffer.pdf`](AN-027-C_Rolling-Buffer.pdf) | C | 11 Sep 2026 | [omnipresense.com](https://omnipresense.com/wp-content/uploads/2026/09/AN-027-C_Rolling-Buffer.pdf) — current; `GC`/`GS` mode commands, speed trigger (`STxnnn`) and speed processing output (`SZ`) |
| [`AN-027-A_Rolling Buffer.pdf`](<AN-027-A_Rolling Buffer.pdf>) | A | Jun 2025 | [omnipresense.com](https://omnipresense.com/wp-content/uploads/2025/06/AN-027-A_Rolling-Buffer-1.pdf) |
| [`AN-029-A_OPS243-for-Sports.pdf`](AN-029-A_OPS243-for-Sports.pdf) | A | Jun 2026 | [omnipresense.com](https://omnipresense.com/wp-content/uploads/2026/06/AN-029-A_OPS243-for-Sports_260621.pdf) |
| [`OmniPreSense_Sports_Ball_Detect_2507.pdf`](OmniPreSense_Sports_Ball_Detect_2507.pdf) | — | Jul 2025 | Vendor slide deck, not published on the site |
| [`OPS-DS-003-01_OPS243-Datasheet.pdf`](OPS-DS-003-01_OPS243-Datasheet.pdf) | 0.1 | — | Not publicly linked; request from OmniPreSense customer service |

## Firmware 1.3.3 release note

OmniPreSense publishes the 1.3.3 firmware and its release note in
[omnipresense/OPS243-A_Firmware](https://github.com/omnipresense/OPS243-A_Firmware).
AN-010-AF and AN-027-C are older than 1.3.3 and do not cover what it adds.
The note, copied from the
[README of 22 Oct 2026](https://github.com/omnipresense/OPS243-A_Firmware/blob/efaceefb8fa547071cb925c0d20d2e38363ace67/README.md):

> This code file is for the XMC4500 based OPS243. If you have the OPS243-A with
> the XMC4700 processor, contact us.
>
> Changes from v1.3.2 include new timestamp message when the speed trigger is
> tripped and a high signal on GPIO4_0 (pin 1, J3 header) which will stay high
> until the Rolling Buffer sampling has completed. Use the going high and going
> low signal to sync a camera or other device to the time period the data was
> sampled. New SPnnn command is available to set time period auto-reset of
> Rolling Buffer. Default is off and Rolling Buffer must be restarted with GC or
> PA commands. Setting SPnnn with nnn in seconds from 0 to 600 enables Rolling
> Buffer to automatically start again after nnn seconds.

The note does not give the message's format. This is one from an OPS243-A on
1.3.3, recorded on 2027-01-02:

```json
{"trigger_velocity_detected" : {"time":280.070, "magnitude":25.00, "velocity":-8.11}}
```

`time` equals the `trigger_time` of the data that follows. At 230400 baud the
message reached a Raspberry Pi 11-14 ms after that time, and about 99 ms before
the data with `S#6`. When the trigger came within about 0.2 s of a `PA` re-arm,
the message was late and arrived together with the data.

The firmware file is not copied here, because its repository has no license.
Download
[`OPS243_CW_v1.3.3_20261016_1230.hex`](https://github.com/omnipresense/OPS243-A_Firmware/blob/efaceefb8fa547071cb925c0d20d2e38363ace67/OPS243_CW_v1.3.3_20261016_1230.hex)
from OmniPreSense; its SHA-256 is
`169a6c6c7ae14bcc7da3e7201e31c623149da65e9f3df7598da70e0ae3e9d81c`. It is for
the OPS243-A only, not the OPS243-C.

## Which sports note to read

**AN-029 rev A** supersedes the July 2025 `Sports_Ball_Detect` slide deck for
everything except three items, so the deck is kept rather than deleted:

- Saving the tuned configuration to persistent memory with `A!` — AN-029 never
  mentions it, and `scripts/hardware-test/test_rolling_buffer_persist.py --setup`
  depends on that step.
- The 10° up-angle sensor recommendation for golf, dropped rather than
  contradicted in AN-029.
- The `R+` inbound-only direction filter, illustrated on the water polo slide.

Two errors in AN-029 rev A worth knowing before copying settings out of it:

- Page 7 says to set FFT size with `S>32`. That is wrong — the correct command
  is `X=32`, as its own Table 6 states.
- It gives the streaming report rate for 30 ksps / 128 samples / 4096 FFT as
  "near 200 Hz (5 ms)", where the 2025 deck gives 56 Hz (18 ms) for identical
  settings. ~200 Hz is the theoretical frame rate (128 / 30000 = 4.27 ms); 56 Hz
  appears to include processing overhead. The docstrings in `ops243.py` still
  quote the older 56 Hz figure. Rolling buffer mode doesn't depend on the
  streaming report rate either way.

## AN-029 Table 6 versus what we send

Table 6 matches the documented golf configuration in `src/openflight/ops243.py` —
30 ksps (`S=30`), 128-sample buffer (`S(`), 4096 FFT (`X=32`), peak detect (`K+`),
two-object reporting (`O2`).

It differs on the minimum-speed filter, which it sets to `R>10`:

- `configure_for_rolling_buffer`, the production path, sets no `R>` filter at all.
- `configure_for_speed_trigger` sets the stricter `R>20` plus `R-` for
  outbound-only, and deliberately uses a 256-point FFT (`X=2`) rather than
  Table 6's 4096, trading resolution for report rate.
- `configure_for_swing_speed_training` defaults to `R>20`.

AN-029 page 8 cites OpenFlight as reference code for an OPS243-A launch monitor.
