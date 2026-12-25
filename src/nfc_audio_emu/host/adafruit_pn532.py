"""Host-side PN532 driver that behaves like the I2C path of the Adafruit PN532
Arduino library (version 1.3.x): same frames, same polling of the status byte,
same read lengths and the same timeout arithmetic.

It is a re-implementation of the observable bus behaviour for use against the
emulator, not a copy of the library.  Only the calls listed here exist.
"""

from __future__ import annotations

from typing import Optional

from ..pn532.frame import ACK_FRAME, build_command
from .arduino import Board

PN532_I2C_ADDRESS = 0x24
PN532_MIFARE_ISO14443A = 0x00

COMMAND_GETFIRMWAREVERSION = 0x02
COMMAND_SAMCONFIGURATION = 0x14
COMMAND_POWERDOWN = 0x16
COMMAND_RFCONFIGURATION = 0x32
COMMAND_INLISTPASSIVETARGET = 0x4A

_FIRMWARE_HEADER = bytes([0x00, 0x00, 0xFF, 0x06, 0xFA, 0xD5])


class AdafruitPn532:
    def __init__(self, board: Board, address: int = PN532_I2C_ADDRESS) -> None:
        self.board = board
        self.address = address

    # --- transport, as the library does it over I2C ---
    def _write_command(self, cmd: bytes) -> None:
        self.board.i2c.write(self.address, build_command(cmd))

    def _is_ready(self) -> bool:
        status = self.board.i2c.read(self.address, 1)
        return status is not None and status[0] == 0x01

    def _wait_ready(self, timeout_ms: int) -> bool:
        timer = 0
        while not self._is_ready():
            if timeout_ms != 0:
                timer += 10
                if timer > timeout_ms:
                    return False
            self.board.delay(10)
        return True

    def _read_data(self, count: int) -> bytes:
        raw = self.board.i2c.read(self.address, count + 1)   # leading status byte
        return raw[1:] if raw is not None else bytes([0xFF]) * count

    def read_data(self, count: int) -> bytes:
        """Plain I2C read of a waiting frame (status byte dropped), as a sketch
        would do with Wire.requestFrom()."""
        return self._read_data(count)

    def send_command_check_ack(self, cmd: bytes, timeout_ms: int = 100) -> bool:
        """Send, wait for and check the ACK, then wait until the response is ready.
        The response itself is left in the PN532."""
        self._write_command(bytes(cmd))
        self.board.delay(1)
        if not self._wait_ready(timeout_ms):
            return False
        if self._read_data(6) != ACK_FRAME:
            return False
        self.board.delay(1)
        return self._wait_ready(timeout_ms)

    # --- commands ---
    def begin(self) -> bool:
        self.board.delay(10)
        self.sam_config()            # the library's wakeup() ends with SAMConfig()
        return True

    def get_firmware_version(self) -> int:
        if not self.send_command_check_ack(bytes([COMMAND_GETFIRMWAREVERSION])):
            return 0
        data = self._read_data(13)
        if data[:6] != _FIRMWARE_HEADER:
            return 0
        return int.from_bytes(data[7:11], "big")

    def sam_config(self) -> bool:
        if not self.send_command_check_ack(bytes([COMMAND_SAMCONFIGURATION, 0x01, 0x14, 0x01])):
            return False
        return self._read_data(9)[6] == 0x15

    def set_passive_activation_retries(self, max_retries: int) -> bool:
        return self.send_command_check_ack(bytes([COMMAND_RFCONFIGURATION, 5, 0xFF, 0x01, max_retries]))

    def read_passive_target_id(self, card_baud: int = PN532_MIFARE_ISO14443A,
                               timeout_ms: int = 0) -> Optional[bytes]:
        """Returns the UID or ``None``.  ``timeout_ms=0`` waits for ever, like the library."""
        if not self.send_command_check_ack(bytes([COMMAND_INLISTPASSIVETARGET, 1, card_baud]), timeout_ms):
            return None
        data = self._read_data(20)
        if data[7] != 1:
            return None
        return data[13:13 + data[12]]
