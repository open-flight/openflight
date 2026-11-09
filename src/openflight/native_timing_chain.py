"""Conditional native software latency, never physical contact or sensor phase."""

import base64
import math
import struct
import zlib
from fractions import Fraction

from openflight.iwr6843.clock_mapping import ProbeObservation, ProbeReply, map_tick

RATE_BOUNDS = (199_980_000, 200_020_000)
PROXIMITY_NS = 8_000_000_000


def unknown(reason, status="unavailable"):
    return {"status": status, "reason": reason, "physical_timing_qualified": False}


def _conditional(**facts):
    return {
        "status": "conditional_software_counter_only",
        **facts,
        "rate_hz_bounds_assumed": list(RATE_BOUNDS),
        "max_distance_ns_assumed": PROXIMITY_NS,
        "wrap_assumption": "same runtime and distance below 8 s; whole wraps cannot be established from counters alone",
        "physical_timing_qualified": False,
    }


def _probes(held, result, build, boot, tick_hz):
    observations = []
    for saved in held["clock_observations"]:
        reply = ProbeReply(**saved["reply"])
        observation = ProbeObservation(
            reply=reply,
            **{
                key: saved[key]
                for key in ("before_ns", "after_ns", "host_boot", "connection", "cli_after_ns")
            },
        )
        observation.validate()
        if (
            (reply.build, reply.boot, reply.tick_hz) != (build, boot, tick_hz)
            or observation.host_boot != held["host_boot"]
            or observation.connection != held["connection"]
        ):
            raise ValueError("probe/runtime/host connection mismatch")
        expected = struct.pack(
            "<4s9I",
            b"OFC2",
            int(reply.request[:8], 16),
            int(reply.request[8:], 16),
            int(boot[:8], 16),
            int(boot[8:], 16),
            reply.seq,
            reply.rx_tick,
            reply.tx_tick,
            tick_hz,
            reply.frame_seq,
        )
        expected += struct.pack("<I", zlib.crc32(expected))
        rows = [
            row
            for row in result["iwr_exchanges"]
            if row.get("command")
            == f"triggerLog cp {reply.request[:8]} {reply.request[8:]} {reply.seq:08x}"
        ]
        if len(rows) != 1:
            raise ValueError("one saved own compact-probe exchange required")
        row = rows[0]
        received = base64.b64decode(row["received_b64"], validate=True)
        start = received.find(b"OFC2")
        echo = (row["command"] + "\n").encode("ascii")
        prefix = received[:start].replace(b"\r\n", b"\n")
        if (
            start < 0
            or prefix not in (b"", b"l3dump:/>", echo, b"l3dump:/>" + echo)
            or row.get("error") is not None
            or received[start : start + 44] != expected
            or received[start + 44 :].replace(b"\r\n", b"\n").lstrip(b"\n") != b"Done\nl3dump:/>"
            or any(
                row[key] != saved[saved_key]
                for key, saved_key in (
                    ("before_ns", "before_ns"),
                    ("packet_complete_ns", "after_ns"),
                    ("cli_ready_ns", "cli_after_ns"),
                )
            )
        ):
            raise ValueError("probe bytes or causal host bracket differ from saved observation")
        observations.append(observation)
    return observations


def _notice_receipt(result):
    notice = result["iwr_trigger_observation"]
    if notice["notice_source"] != "triggered_line":
        raise KeyError("polled latch is not a receipt of the firmware notice line")
    index = notice["notice_read_index"] - result["iwr_notice_start_index"]
    if type(index) is not int or not 0 <= index < len(result["iwr_notices"]):
        raise ValueError("own notice read index invalid")
    row = result["iwr_notices"][index]
    raw = base64.b64decode(row["received_b64"], validate=True)
    offset = 0
    while raw[offset:].startswith(
        (b"dsp detect latched to mss\n", b"dsp detect latched to mss\r\n")
    ):
        offset = raw.index(b"\n", offset) + 1
    if raw[offset:] not in (b"Triggered\n", b"Triggered\r\n") or row["error"] is not None:
        raise ValueError("own complete Triggered line unavailable")
    stamp = next(read["received_ns"] for read in row["reads"] if read["bytes_total"] > offset)
    if (
        stamp != notice["host_received_mono_ns"]
        or stamp != row["notice_ns"]
        or not row["before_ns"] <= stamp <= row["after_ns"]
    ):
        raise ValueError("notice first-byte receipt differs from own read witness")
    return stamp


def _notice_delay(slot, result, mapped):
    try:
        if slot["event_flags"] & 0x1C != 0x1C:
            return unknown("complete notice enqueue/write stage witnesses unavailable")
        received = _notice_receipt(result)
        if type(received) is not int or received < 0:
            raise ValueError("invalid host notice receipt")
        delays = {}
        for key in ("notice_enqueue_tick", "notice_write_return_tick"):
            witness = mapped(slot[key])
            low, high = witness["conditional_mono_interval_ns"]
            delays[key] = _conditional(
                bounds_ns=[received - high, received - low], device_boundary_host_interval=witness
            )
        return _conditional(
            boundaries=delays,
            host_received_mono_ns=received,
            meaning="device notice software boundary to first host byte receipt; includes transport/polling, not last UART bit",
        )
    except KeyError as error:
        return unknown(f"notice receipt witness unavailable: {error}")
    except (ValueError, TypeError, IndexError, StopIteration) as error:
        return unknown(str(error), "refused")


def iwr_chain(slot, decision, held, result):
    """Cross-check the same ISR anchor before deriving or mapping any timing field."""
    keys = ("D", "N", "iwr_impact_slot")
    try:
        if not slot["eligible"]:
            raise ValueError("ineligible retained slot evidence")
        if not RATE_BOUNDS[0] <= decision["tick_hz"] <= RATE_BOUNDS[1]:
            raise ValueError("configured counter rate contradicts the declared rate bounds")
        anchors = [
            row
            for row in slot["rows"]
            if all(
                row[row_key] == decision[key]
                for row_key, key in (
                    ("completion_epoch", "anchor_epoch"),
                    ("frame_isr_sequence", "frame_sequence"),
                    ("frame_start_isr_tick", "start_tick"),
                    ("output_dma_done_tick", "done_tick"),
                )
            )
        ]
        if len(anchors) != 1:
            raise ValueError("OFR1 anchor does not equal one retained OFS1 ISR/output row")
        anchor = anchors[0]
        delta = (slot["mss_fired_observed_tick"] - decision["start_tick"]) % (1 << 32)
        if delta >= 1 << 31 or Fraction(delta * 1_000_000_000, RATE_BOUNDS[0]) > PROXIMITY_NS:
            raise ValueError("decision/anchor span ambiguous or beyond declared proximity")
        offset = (decision["anchor_us"] - decision["impact_us"]) % (1 << 32)
        offset = offset - (1 << 32) if offset >= 1 << 31 else offset
        if abs(offset) * 1000 > PROXIMITY_NS:
            raise ValueError("model impact/anchor timeline span beyond declared proximity")
        bounds = [Fraction(delta * 1_000_000_000, rate) + offset * 1000 for rate in RATE_BOUNDS]
        delay = _conditional(
            bounds_ns=[math.floor(min(bounds)), math.ceil(max(bounds))],
            meaning="D: firmware model impact_us to MSS fired-observed software boundary; model timeline anchored to its own ISR, not physical contact",
            model_impact_us=decision["impact_us"],
            anchor_us=decision["anchor_us"],
        )
    except (KeyError, ValueError, TypeError) as error:
        return {key: unknown(str(error), "refused") for key in keys}
    output = {
        "D": delay,
        "N": unknown("saved probes or actual notice receipt unavailable"),
        "iwr_impact_slot": _conditional(
            wire_index=anchor["wire_index"],
            raw_slot=anchor["raw_slot"],
            host_interval=unknown("saved probes unavailable"),
        ),
    }
    try:
        observations = _probes(
            held,
            result,
            slot["build"],
            f"{decision['boot_hi']:08x}{decision['boot_lo']:08x}",
            decision["tick_hz"],
        )

        def mapped(tick):
            return map_tick(
                observations,
                tick,
                target_epoch=(slot["build"], observations[0].reply.boot),
                rate_hz_bounds=RATE_BOUNDS,
                max_distance_ns=PROXIMITY_NS,
            )

        output["iwr_impact_slot"]["host_interval"] = mapped(anchor["frame_start_isr_tick"])
        output["mapped_slots"] = [
            {
                "wire_index": row["wire_index"],
                "frame_start_isr": mapped(row["frame_start_isr_tick"]),
            }
            for row in slot["rows"]
        ]
        output["N"] = _notice_delay(slot, result, mapped)
    except KeyError as error:
        output["N"] = unknown(f"saved mapping witness missing: {error}")
        output["iwr_impact_slot"]["host_interval"] = unknown(
            f"saved mapping witness missing: {error}"
        )
    except (ValueError, TypeError, IndexError, StopIteration) as error:
        output["N"] = unknown(str(error), "refused")
        output["iwr_impact_slot"]["host_interval"] = unknown(str(error), "refused")
        output.pop("mapped_slots", None)
    return output


def attempt_chain(result, components):
    """Host marks remain separate from conditional device maps and spectral history."""
    manual = result.get("control_type") == "manual_forced_snapshot"
    chain = dict(components["iwr"].get("timing_chain", {}))
    for key in ("D", "N", "iwr_impact_slot"):
        chain.setdefault(
            key,
            unknown(
                "manual control has no native decision"
                if manual
                else "validated IWR clock evidence unavailable"
            ),
        )
    chain.update(
        H=unknown("own host notice and OPS software command unavailable"),
        software_request_to_gpio=unknown("own software command and GPIO pulse unavailable"),
        history_before_ball_ms=unknown("selected OPS spectral history unavailable"),
        camera_support=unknown(
            "own fresh contact/head/flight model unavailable for this raw attempt"
        ),
    )
    ops = components["ops"]
    if ops["status"] in {"available", "partial"}:
        coverage = ops.get("selected_sample_support") or {}
        history = coverage.get("history_before_ball_ms")
        if type(history) in (int, float) and math.isfinite(history) and history >= 0:
            chain["history_before_ball_ms"] = {
                "status": "available",
                "value_ms": history,
                "meaning": "spectral history before first selected ball window centre, not before physical contact",
            }
        command = ops.get("software_trigger_command") or {}
        try:
            start, end = command["started_mono_ns"], command["flush_return_mono_ns"]
            pulse = ops["gpio_audit"]["captures"][0]["pulse"]["rising_ns"]
            if (
                any(type(value) is not int or value < 0 for value in (start, end, pulse))
                or not start <= end
                or pulse < start
            ):
                raise ValueError("invalid software request/GPIO chronology")
            if not ops.get("software_write_verified"):
                raise ValueError("one exact complete S! serial write unavailable")
            chain["software_request_to_gpio"] = {
                "status": "available",
                "bounds_ns": [pulse - end, pulse - start],
                "meaning": "GPIO rise minus software S! start/flush bracket on declared host monotonic clock; not ADC phase",
            }
            notice = result.get("iwr_trigger_observation", {})
            received = notice["host_received_mono_ns"]
            if manual or type(received) is not int or received < 0 or received > start:
                raise ValueError("own native notice-to-request chronology unavailable")
            requests = [
                row
                for row in ops["commands"]
                if row.get("type") == "iwr_capture_request"
                and row.get("outcome") == "requested"
                and row.get("iwr_notice") == notice
                and row.get("arm_id") == ops["request"]["arm_id"]
            ]
            if (
                len(requests) != 1
                or type(requests[0].get("mono_ns")) is not int
                or requests[0]["mono_ns"] < received
            ):
                raise ValueError("one own notice-bound OPS request log mark unavailable")
            chain["H"] = {
                "status": "available",
                "value_ns": start - received,
                "host_observation_to_post_dispatch_log_ns": requests[0]["mono_ns"] - received,
                "notice_source": notice.get("notice_source"),
                "meaning": "host trigger/latch receipt to actual OPS S! write start; separately request log mark after Event.set, not exact wakeup; not firmware latency",
            }
        except (KeyError, ValueError, TypeError, IndexError) as error:
            chain["H"] = unknown(str(error))
    chain["physical_timing_qualified"] = False
    return chain


def chain_detail(chain):
    def shown(key):
        item = chain[key]
        if "bounds_ns" in item:
            return "..".join(f"{value / 1e6:.3f}" for value in item["bounds_ns"]) + " ms"
        if "value_ns" in item:
            return f"{item['value_ns'] / 1e6:.3f} ms"
        if "value_ms" in item:
            return f"{item['value_ms']:.3f} ms"
        return f"{item['status']}: {item.get('reason', 'conditional')}"

    n = chain["N"]
    if "boundaries" in n:
        bounds = n["boundaries"]["notice_enqueue_tick"]["bounds_ns"]
        notice = "..".join(f"{value / 1e6:.3f}" for value in bounds) + " ms (enqueue)"
    else:
        notice = shown("N")
    slot = chain["iwr_impact_slot"]
    mapped = slot.get("host_interval", {})
    interval = mapped.get("conditional_mono_interval_ns")
    slot_text = (
        f"wire row {slot['wire_index']}, ISR host interval {interval} ns (conditional)"
        if interval
        else f"{mapped.get('status', slot['status'])}: {mapped.get('reason', slot.get('reason'))}"
    )
    return (
        f"D model-impact to MSS fired-observed boundary: {shown('D')}; N device notice to host receipt: {notice}; "
        f"H host observation to S!: {shown('H')}; S! to GPIO: {shown('software_request_to_gpio')}; "
        f"history before ball window: {shown('history_before_ball_ms')}. "
        f"IWR model impact anchor: {slot_text}. "
        "Device mappings assume saved same-runtime probes, +/-100 ppm and <8 s proximity; no physical phase qualification."
    )
