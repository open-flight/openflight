"""Tests for the IWR6843 ROM UART bootloader protocol."""

from __future__ import annotations

import struct

import pytest

import firmware.flash_iwr6843 as flash_cli
from openflight.iwr6843.bootloader import (
    ACK,
    FILE_TYPE_META_IMAGE1,
    NACK,
    OP_CLOSE,
    OP_ERASE,
    OP_GET_STATUS,
    OP_OPEN,
    OP_PING,
    OP_WRITE_FLASH,
    STATUS_ACCESS_IN_PROGRESS,
    STATUS_SUCCESS,
    STORAGE_SFLASH,
    BootloaderError,
    IWR6843Bootloader,
    encode_command,
    read_response,
)


def _response(payload: bytes) -> bytes:
    length = len(payload) + 2
    return struct.pack(">HB", length, sum(payload) & 0xFF) + payload


class FakeSerial:
    """Small pyserial-compatible double with scripted bootloader replies."""

    def __init__(self, responses: list[bytes]):
        self._responses = bytearray().join(responses)
        self.writes: list[bytes] = []
        self.break_durations: list[float] = []
        self.break_states: list[bool] = []
        self._break_condition = False

    def read(self, size: int) -> bytes:
        data = bytes(self._responses[:size])
        del self._responses[:size]
        return data

    def write(self, data: bytes) -> int:
        self.writes.append(data)
        return len(data)

    def send_break(self, duration: float = 0.25) -> None:
        self.break_durations.append(duration)

    @property
    def break_condition(self) -> bool:
        return self._break_condition

    @break_condition.setter
    def break_condition(self, active: bool) -> None:
        self._break_condition = active
        self.break_states.append(active)

    def reset_input_buffer(self) -> None:
        pass


def test_ping_packet_matches_ti_protocol_example():
    assert encode_command(OP_PING) == bytes.fromhex("aa00032020")


def test_open_packet_matches_ti_uniflash_trace():
    data = struct.pack(">IIII", 0x0004E4C4, STORAGE_SFLASH, FILE_TYPE_META_IMAGE1, 0)

    packet = encode_command(OP_OPEN, data)

    assert packet == bytes.fromhex("aa0013d3210004e4c4000000020000000400000000")


def test_read_response_validates_checksum():
    serial = FakeSerial([bytes.fromhex("0004cc00cc")])
    assert read_response(serial) == ACK

    corrupt = FakeSerial([bytes.fromhex("0004cd00cc")])
    with pytest.raises(BootloaderError, match="checksum"):
        read_response(corrupt)


def test_read_response_rejects_nack():
    serial = FakeSerial([bytes.fromhex("0004330033")])

    with pytest.raises(BootloaderError, match="NACK"):
        read_response(serial, require_ack=True)


def test_handshake_skips_zero_bytes_before_bootloader_ack():
    serial = FakeSerial([b"\x00\x00\x00" + _response(ACK), _response(ACK)])

    IWR6843Bootloader(serial).handshake()

    assert serial.break_states == [True, False]


def test_response_wait_survives_one_serial_timeout():
    """Flash erase can take longer than the serial port's read timeout."""

    class DelayedSerial:
        def __init__(self):
            self.reads = [b"", bytes.fromhex("0004"), bytes.fromhex("cc"), bytes.fromhex("00cc")]

        def read(self, _size):
            return self.reads.pop(0)

    assert read_response(DelayedSerial(), require_ack=True) == ACK


def test_flash_uses_break_and_240_byte_chunks():
    image = b"MSTR" + bytes(range(256)) * 2
    chunk_count = (len(image) + 239) // 240
    replies = [
        _response(ACK),  # UART break
        _response(ACK),  # ping
        _response(ACK),  # erase
        _response(bytes([STATUS_SUCCESS])),  # erase wait
        _response(ACK),  # open
        *[_response(ACK) for _ in range(chunk_count)],
        _response(ACK),  # close
        _response(bytes([STATUS_SUCCESS])),
    ]
    serial = FakeSerial(replies)
    bootloader = IWR6843Bootloader(serial)
    progress: list[tuple[int, int]] = []

    bootloader.flash(image, progress=lambda sent, total: progress.append((sent, total)))

    assert serial.break_durations == []
    assert serial.break_states == [True, False]
    opcodes = [packet[4] for packet in serial.writes]
    assert opcodes == [
        OP_PING,
        OP_ERASE,
        OP_GET_STATUS,
        OP_OPEN,
        *([OP_WRITE_FLASH] * chunk_count),
        OP_CLOSE,
        OP_GET_STATUS,
    ]
    write_packets = [packet for packet in serial.writes if packet[4] == OP_WRITE_FLASH]
    assert all(len(packet) <= 245 for packet in write_packets)
    assert serial.writes[1] == bytes.fromhex("aa000f2a28000000020000000000000000")
    assert progress[-1] == (len(image), len(image))


def test_flash_waits_for_erase_success_before_open():
    """Erase is slow; writing before it completes would corrupt the image."""
    image = b"MSTR" + bytes(range(64))
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _response(bytes([STATUS_ACCESS_IN_PROGRESS])),  # erase: still working
        _response(bytes([STATUS_SUCCESS])),  # erase: done
        _response(ACK),  # open
        _response(ACK),  # write
        _response(ACK),  # close
        _response(bytes([STATUS_SUCCESS])),  # final status
    ]
    serial = FakeSerial(replies)

    IWR6843Bootloader(serial).flash(image)

    opcodes = [packet[4] for packet in serial.writes]
    assert opcodes == [
        OP_PING,
        OP_ERASE,
        OP_GET_STATUS,  # erase poll: in progress
        OP_GET_STATUS,  # erase poll: success
        OP_OPEN,
        OP_WRITE_FLASH,
        OP_CLOSE,
        OP_GET_STATUS,
    ]


def test_flash_erase_failure_aborts_before_open():
    image = b"MSTR" + bytes(range(64))
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _response(bytes([0x12])),  # erase: failed status
    ]
    serial = FakeSerial(replies)

    with pytest.raises(BootloaderError, match="0x12"):
        IWR6843Bootloader(serial).flash(image)

    opcodes = [packet[4] for packet in serial.writes]
    assert OP_OPEN not in opcodes


def test_flash_retries_a_nacked_chunk():
    """A transient NACK must not abort the whole image."""
    image = b"MSTR" + (bytes(range(256)) * 2)[:475]  # 479 bytes -> two chunks
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _response(bytes([STATUS_SUCCESS])),  # erase wait
        _response(ACK),  # open
        _response(NACK),  # chunk 0, attempt 1: rejected
        _response(ACK),  # chunk 0, attempt 2: accepted
        _response(ACK),  # chunk 1
        _response(ACK),  # close
        _response(bytes([STATUS_SUCCESS])),  # final status
    ]
    serial = FakeSerial(replies)

    IWR6843Bootloader(serial).flash(image)

    write_packets = [packet for packet in serial.writes if packet[4] == OP_WRITE_FLASH]
    assert len(write_packets) == 3  # chunk 0 sent twice, chunk 1 once
    assert write_packets[0] == write_packets[1]  # the retry re-sends the same chunk


def test_flash_chunk_failing_every_attempt_raises():
    image = b"MSTR" + (bytes(range(256)) * 2)[:475]
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _response(bytes([STATUS_SUCCESS])),  # erase wait
        _response(ACK),  # open
        _response(NACK),
        _response(NACK),
        _response(NACK),
    ]
    serial = FakeSerial(replies)

    with pytest.raises(BootloaderError, match="offset 0"):
        IWR6843Bootloader(serial).flash(image)

    write_packets = [packet for packet in serial.writes if packet[4] == OP_WRITE_FLASH]
    assert len(write_packets) == 3  # one attempt per WRITE_CHUNK_ATTEMPTS, then give up


def test_flash_stops_on_a_transport_error():
    """An ambiguous failure must stop the transfer, not retry.

    The device may have accepted the chunk before the transport died, and
    the offset is not sent with the chunk — a retry could duplicate data
    it already holds.
    """
    image = b"MSTR" + (bytes(range(256)) * 2)[:475]  # 479 bytes -> two chunks
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _response(bytes([STATUS_SUCCESS])),  # erase wait
        _response(ACK),  # open
    ]

    class FlakyWriteSerial(FakeSerial):
        """Fails the first OP_WRITE_FLASH write with a transport error."""

        def __init__(self, responses: list[bytes]):
            super().__init__(responses)
            self._failed_once = False

        def write(self, data: bytes) -> int:
            self.writes.append(data)
            if data[4] == OP_WRITE_FLASH and not self._failed_once:
                self._failed_once = True
                raise OSError("transient serial failure")
            return len(data)

    serial = FlakyWriteSerial(replies)

    with pytest.raises(BootloaderError, match="offset 0"):
        IWR6843Bootloader(serial).flash(image)

    write_packets = [packet for packet in serial.writes if packet[4] == OP_WRITE_FLASH]
    assert len(write_packets) == 1  # no retry of an ambiguous failure


def test_flash_stops_on_a_corrupted_chunk_ack():
    """The device accepted the chunk but its ACK failed checksum validation.

    Retrying would resend a chunk the device already holds (the offset is
    not part of the packet), so the transfer must stop immediately.
    """
    image = b"MSTR" + (bytes(range(256)) * 2)[:475]
    corrupted_ack = struct.pack(">HB", 4, 0x00) + ACK  # valid frame, bad checksum
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _response(bytes([STATUS_SUCCESS])),  # erase wait
        _response(ACK),  # open
        corrupted_ack,  # chunk 0: written by the device, ACK corrupted in flight
    ]
    serial = FakeSerial(replies)

    with pytest.raises(BootloaderError, match="offset 0"):
        IWR6843Bootloader(serial).flash(image)

    write_packets = [packet for packet in serial.writes if packet[4] == OP_WRITE_FLASH]
    assert len(write_packets) == 1  # the accepted chunk is not resent


def _corrupt_status_response() -> bytes:
    """A status packet whose checksum does not match its payload.

    Fully consumed by one read_response call (valid length, bad checksum), so
    the retry reads the next scripted response cleanly.
    """
    return struct.pack(">HB", 3, 0x00) + bytes([STATUS_SUCCESS])


def test_wait_for_success_tolerates_a_corrupted_status_read():
    """One corrupted status packet must not abort a long erase."""
    image = b"MSTR" + bytes(range(64))
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _corrupt_status_response(),  # erase poll: corrupted response
        _response(bytes([STATUS_SUCCESS])),  # erase poll: retry succeeds
        _response(ACK),  # open
        _response(ACK),  # write
        _response(ACK),  # close
        _response(bytes([STATUS_SUCCESS])),  # final status
    ]
    serial = FakeSerial(replies)

    IWR6843Bootloader(serial).flash(image)

    opcodes = [packet[4] for packet in serial.writes]
    assert opcodes.count(OP_GET_STATUS) == 3  # two erase polls + final status


def test_wait_for_success_gives_up_after_repeated_status_errors():
    image = b"MSTR" + bytes(range(64))
    replies = [
        _response(ACK),  # handshake
        _response(ACK),  # ping
        _response(ACK),  # erase
        _corrupt_status_response(),
        _corrupt_status_response(),
        _corrupt_status_response(),
    ]
    serial = FakeSerial(replies)

    with pytest.raises(BootloaderError, match="status read failed 3 times"):
        IWR6843Bootloader(serial).flash(image)

    opcodes = [packet[4] for packet in serial.writes]
    assert OP_OPEN not in opcodes


def test_flash_rejects_non_meta_image_before_serial_activity():
    serial = FakeSerial([])
    bootloader = IWR6843Bootloader(serial)

    with pytest.raises(ValueError, match="MSTR"):
        bootloader.flash(b"not a TI meta image")

    assert serial.writes == []
    assert serial.break_durations == []


def test_flash_cli_opens_uart_before_asking_for_reset(tmp_path, monkeypatch):
    """Opening CP2105 after reset can glitch the LEVM control lines."""
    image = tmp_path / "firmware.bin"
    image.write_bytes(b"MSTR-test-image")
    events: list[str] = []

    class OpenedSerial(FakeSerial):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            events.append("close")

    def open_serial(_port):
        events.append("open")
        return OpenedSerial([])

    def confirm(_action):
        events.append("confirm-reset")
        return False

    monkeypatch.setattr(flash_cli, "open_serial", open_serial)
    monkeypatch.setattr(flash_cli, "confirm_prepared", lambda: True)
    monkeypatch.setattr(flash_cli, "confirm_bootloader", confirm)
    monkeypatch.setattr(
        "sys.argv",
        ["flash_iwr6843.py", str(image), "--port", "/dev/ttyUSB0"],
    )

    assert flash_cli.main() == 2
    assert events == ["open", "confirm-reset", "close"]


def test_flash_cli_waits_for_reset_before_sending_break(tmp_path, monkeypatch):
    """The LEVM workflow resets before the UniFlash load operation."""
    image = tmp_path / "firmware.bin"
    image.write_bytes(b"MSTR-test-image")
    events: list[str] = []

    class OpenedSerial(FakeSerial):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            events.append("close")

    class FakeBootloader:
        def __init__(self, _serial):
            events.append("bootloader")

        def handshake(self):
            events.append("break-pulse")

        def flash(self, _image, **_kwargs):
            events.append("flash")

    def open_serial(_port):
        events.append("open")
        return OpenedSerial([])

    def confirm(_action):
        events.append("confirm-reset")
        return True

    monkeypatch.setattr(flash_cli, "open_serial", open_serial)
    monkeypatch.setattr(flash_cli, "IWR6843Bootloader", FakeBootloader)
    monkeypatch.setattr(flash_cli, "confirm_prepared", lambda: True)
    monkeypatch.setattr(flash_cli, "confirm_bootloader", confirm)
    monkeypatch.setattr(
        "sys.argv",
        ["flash_iwr6843.py", str(image), "--port", "/dev/ttyUSB0"],
    )

    assert flash_cli.main() == 0
    assert events == [
        "open",
        "bootloader",
        "confirm-reset",
        "break-pulse",
        "flash",
        "close",
    ]
