"""PN532 host link frames: build and parse.

Layout of a normal information frame::

    00 00 FF LEN LCS TFI PD0..PDn DCS 00

``LEN`` counts TFI and the data bytes, ``LCS`` makes ``LEN + LCS`` zero
modulo 256, ``DCS`` makes ``TFI + PD0 + .. + PDn + DCS`` zero modulo 256.
The extended frame uses ``FF FF LENM LENL LCS`` in place of ``LEN LCS``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

PREAMBLE = 0x00
START_CODE = b"\x00\xFF"
POSTAMBLE = 0x00
TFI_HOST_TO_PN532 = 0xD4
TFI_PN532_TO_HOST = 0xD5

ACK_FRAME = bytes([0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00])
NACK_FRAME = bytes([0x00, 0x00, 0xFF, 0xFF, 0x00, 0x00])
# Sent by the PN532 when it does not understand a command (error code 0x7F).
SYNTAX_ERROR_FRAME = bytes([0x00, 0x00, 0xFF, 0x01, 0xFF, 0x7F, 0x81, 0x00])

MAX_NORMAL_DATA = 254  # LEN is one byte and includes TFI


class FrameKind(Enum):
    INFORMATION = "information"
    ACK = "ack"
    NACK = "nack"
    ERROR = "error"


class FrameError(ValueError):
    """The byte string is not a valid PN532 frame."""


@dataclass(frozen=True)
class Frame:
    kind: FrameKind
    tfi: Optional[int] = None
    data: bytes = b""
    extended: bool = False

    @property
    def command(self) -> Optional[int]:
        return self.data[0] if self.data else None


def checksum(data: bytes) -> int:
    """Byte that makes the sum of ``data`` plus itself zero modulo 256."""
    return (-sum(data)) & 0xFF


def build_frame(tfi: int, data: bytes, *, extended: Optional[bool] = None) -> bytes:
    """Build an information frame. ``extended=None`` picks the short form when it fits."""
    body = bytes([tfi]) + bytes(data)
    if extended is None:
        extended = len(body) > 255
    if not extended:
        if len(body) > 255:
            raise FrameError("normal frame carries at most 254 data bytes")
        length = len(body)
        head = bytes([PREAMBLE]) + START_CODE + bytes([length, checksum(bytes([length]))])
    else:
        if len(body) > 0xFFFF:
            raise FrameError("frame too long")
        lenm, lenl = len(body) >> 8, len(body) & 0xFF
        head = bytes([PREAMBLE]) + START_CODE + bytes([0xFF, 0xFF, lenm, lenl, checksum(bytes([lenm, lenl]))])
    return head + body + bytes([checksum(body), POSTAMBLE])


def build_command(data: bytes) -> bytes:
    return build_frame(TFI_HOST_TO_PN532, data)


def build_response(data: bytes) -> bytes:
    return build_frame(TFI_PN532_TO_HOST, data)


def parse_frame(raw: bytes) -> Frame:
    """Parse one frame. Leading zero bytes before the start code are allowed,
    bytes after the frame are ignored (the postamble is optional)."""
    raw = bytes(raw)
    start = raw.find(START_CODE)
    if start < 0:
        raise FrameError("start code 00 FF not found")
    if any(raw[:start]):
        raise FrameError("garbage before the start code")
    p = start + 2
    if len(raw) < p + 2:
        raise FrameError("frame is cut after the start code")
    length, lcs = raw[p], raw[p + 1]
    if (length, lcs) == (0x00, 0xFF):
        return Frame(FrameKind.ACK)
    if (length, lcs) == (0xFF, 0x00):
        return Frame(FrameKind.NACK)
    extended = (length, lcs) == (0xFF, 0xFF)
    if extended:
        if len(raw) < p + 5:
            raise FrameError("extended frame header is cut")
        lenm, lenl, lcs = raw[p + 2], raw[p + 3], raw[p + 4]
        if (lenm + lenl + lcs) & 0xFF:
            raise FrameError("bad length checksum (LCS)")
        length = (lenm << 8) | lenl
        p += 5
    else:
        if (length + lcs) & 0xFF:
            raise FrameError("bad length checksum (LCS)")
        p += 2
    if length == 0:
        raise FrameError("zero length frame without ACK pattern")
    if len(raw) < p + length + 1:
        raise FrameError("frame is shorter than LEN says")
    body = raw[p:p + length]
    dcs = raw[p + length]
    if (sum(body) + dcs) & 0xFF:
        raise FrameError("bad data checksum (DCS)")
    tfi, data = body[0], body[1:]
    if length == 1 and tfi == 0x7F:
        return Frame(FrameKind.ERROR, tfi=tfi)
    if tfi not in (TFI_HOST_TO_PN532, TFI_PN532_TO_HOST):
        raise FrameError(f"unknown TFI 0x{tfi:02X}")
    return Frame(FrameKind.INFORMATION, tfi=tfi, data=data, extended=extended)
