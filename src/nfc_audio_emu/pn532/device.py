"""Protocol-level model of an NXP PN532 behind its I2C host interface.

The model works on whole I2C transactions (one write or one read with the
PN532 address), not on SCL/SDA edges.  Time comes from a :class:`SimClock`;
the device never advances it, it only looks at "now" when the host talks to it
or samples the IRQ line.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from ..clock import SimClock
from .field import Tag, TagField
from .frame import (ACK_FRAME, SYNTAX_ERROR_FRAME, TFI_HOST_TO_PN532, Frame, FrameError,
                    FrameKind, build_response, parse_frame)

I2C_ADDRESS = 0x24  # 0x48 as an 8-bit write address

CMD_GET_FIRMWARE_VERSION = 0x02
CMD_GET_GENERAL_STATUS = 0x04
CMD_SAM_CONFIGURATION = 0x14
CMD_POWER_DOWN = 0x16
CMD_RF_CONFIGURATION = 0x32
CMD_IN_LIST_PASSIVE_TARGET = 0x4A

# RFConfiguration: CfgItem -> number of data bytes
_RF_ITEM_LENGTH = {0x01: 1, 0x02: 3, 0x04: 1, 0x05: 3, 0x0A: 11, 0x0B: 8, 0x0C: 10, 0x0D: 9}

WAKE_I2C = 0x80  # PowerDown WakeUpEnable bit for "wake on own I2C address"


@dataclass
class Pn532Timing:
    """Delays of the model, in milliseconds.

    Only the structure follows the documents.  The numbers are placeholders of
    a plausible order of magnitude and are meant to be replaced by values
    measured on real hardware; see README, "Limitations".
    """

    ack_ms: float = 0.3            # command written -> ACK frame ready
    simple_command_ms: float = 1.0  # ACK -> response for commands without RF activity
    rf_settle_ms: float = 5.0      # field switched on -> first activation attempt
    attempt_ms: float = 10.0       # one passive activation attempt (found or not)
    wake_ms: float = 1.0           # address seen in power-down -> device is back
    power_down_ms: float = 1.0     # PowerDown response taken by the host -> device asleep
    # False: the device also falls asleep if the host never reads the PowerDown response
    power_down_needs_read: bool = True


@dataclass
class _Job:
    command: int
    ack_ready_us: int
    ack_read: bool = False
    response: Optional[bytes] = None       # full frame, None while still working
    response_ready_us: Optional[int] = None
    step: Optional[Callable[[int], None]] = None  # advances a long-running command
    after_response: Optional[Callable[[int], None]] = None


@dataclass
class Transaction:
    t_us: int
    direction: str  # "W" host -> PN532, "R" PN532 -> host
    data: bytes
    acked: bool = True


@dataclass
class Pn532Stats:
    commands: int = 0
    protocol_errors: int = 0
    unknown_commands: int = 0
    aborted_commands: int = 0
    short_reads: int = 0
    activation_attempts: int = 0
    targets_found: int = 0
    events: List[Tuple[int, str]] = field(default_factory=list)


class Pn532:
    """PN532 as an I2C slave."""

    FIRMWARE = bytes([0x32, 0x01, 0x06, 0x07])  # IC, Ver, Rev, Support

    def __init__(self, clock: SimClock, tag_field: Optional[TagField] = None,
                 timing: Optional[Pn532Timing] = None, address: int = I2C_ADDRESS) -> None:
        self.clock = clock
        self.field = tag_field or TagField()
        self.timing = timing or Pn532Timing()
        self.address = address
        self.transcript: List[Transaction] = []
        self.stats = Pn532Stats()
        self._rf_intervals: List[List[Optional[int]]] = []
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        """Hardware reset (RSTPDN pulse): defaults back, pending work dropped."""
        self._close_rf_interval(self.clock.now_us)
        self.powered_down = False
        self._wake_enable = 0
        self._wake_ready_us = 0
        self._power_down_at_us: Optional[int] = None
        self.sam_mode = 0x01
        self.sam_timeout = 0x00
        self.irq_enabled = True
        self.rf_on = False
        self.auto_rfca = False
        self.max_retries_atr = 0xFF
        self.max_retries_psl = 0x01
        self.max_retries_passive = 0xFF
        self.rf_config = {}
        self._job: Optional[_Job] = None
        self._last_response: Optional[bytes] = None
        self.last_targets: List[Tag] = []

    def _event(self, text: str) -> None:
        self.stats.events.append((self.clock.now_us, text))

    def _set_rf(self, on: bool, t_us: int) -> None:
        if on and not self.rf_on:
            self._rf_intervals.append([t_us, None])
        elif not on and self.rf_on:
            self._close_rf_interval(t_us)
        self.rf_on = on

    def _close_rf_interval(self, t_us: int) -> None:
        if self._rf_intervals and self._rf_intervals[-1][1] is None:
            self._rf_intervals[-1][1] = t_us

    def rf_on_time_us(self, until_us: Optional[int] = None) -> int:
        """Total time the RF field has been on."""
        until = self.clock.now_us if until_us is None else until_us
        return sum((stop if stop is not None else until) - start for start, stop in self._rf_intervals)

    # ------------------------------------------------------------- time steps
    def _update(self) -> None:
        now = self.clock.now_us
        if self._job and self._job.step and self._job.response is None:
            self._job.step(now)
        if self._power_down_at_us is not None and now >= self._power_down_at_us:
            self._power_down_at_us = None
            self.powered_down = True
            self._set_rf(False, now)
            self._job = None
            self._event("power-down")

    def _frame_ready(self) -> Optional[bytes]:
        job, now = self._job, self.clock.now_us
        if job is None or now < self._wake_ready_us:
            return None
        if not job.ack_read:
            return ACK_FRAME if now >= job.ack_ready_us else None
        if job.response is not None and job.response_ready_us is not None and now >= job.response_ready_us:
            return job.response
        return None

    @property
    def irq(self) -> bool:
        """Level of the IRQ pin: ``False`` (low) while a frame waits for the host."""
        self._update()
        if not self.irq_enabled or self.powered_down:
            return True
        return self._frame_ready() is None

    # -------------------------------------------------------------------- I2C
    def _wake(self) -> bool:
        """Address match while asleep.  Returns False if the device stays deaf."""
        if not self.powered_down:
            return True
        if not self._wake_enable & WAKE_I2C:
            return False
        self.powered_down = False
        self._wake_ready_us = self.clock.now_us + int(self.timing.wake_ms * 1000)
        self._event("wake-up by I2C address")
        return True

    def i2c_read(self, address: int, count: int) -> Optional[bytes]:
        """Host reads ``count`` bytes.  ``None`` means the address was not acknowledged.

        The first byte is the status (0x01 ready, 0x00 busy).  A one-byte read
        only polls the status; a longer read takes the waiting frame.
        """
        if address != self.address or count < 1:
            return None
        self._update()
        if not self._wake():
            self.transcript.append(Transaction(self.clock.now_us, "R", b"", acked=False))
            return None
        frame = self._frame_ready()
        if frame is None:
            data = bytes(count)
        elif count == 1:
            data = b"\x01"
        else:
            body = frame[:count - 1]
            if len(body) < len(frame):
                self.stats.short_reads += 1
                self._event(f"short read: {count - 1} of {len(frame)} frame bytes")
            data = b"\x01" + body + bytes(count - 1 - len(body))
            self._consume(frame)
        self.transcript.append(Transaction(self.clock.now_us, "R", data))
        return data

    def _consume(self, frame: bytes) -> None:
        job = self._job
        assert job is not None
        if not job.ack_read:
            job.ack_read = True
            return
        self._last_response = frame
        self._job = None
        if job.after_response:
            job.after_response(self.clock.now_us)

    def i2c_write(self, address: int, data: bytes) -> bool:
        """Host writes one frame.  Returns False if the address was not acknowledged."""
        if address != self.address:
            return False
        self._update()
        data = bytes(data)
        if not self._wake():
            self.transcript.append(Transaction(self.clock.now_us, "W", data, acked=False))
            return False
        self.transcript.append(Transaction(self.clock.now_us, "W", data))
        try:
            frame = parse_frame(data)
        except FrameError as exc:
            self.stats.protocol_errors += 1
            self._event(f"bad frame from host: {exc}")
            return True
        start_us = max(self.clock.now_us, self._wake_ready_us)
        if frame.kind is FrameKind.ACK:      # host aborts the running command
            if self._job:
                self.stats.aborted_commands += 1
                self._job = None
            return True
        if frame.kind is FrameKind.NACK:     # host asks for the last response again
            if self._last_response is not None:
                self._job = _Job(command=-1, ack_ready_us=start_us, ack_read=True,
                                 response=self._last_response, response_ready_us=start_us)
            return True
        if frame.kind is not FrameKind.INFORMATION or frame.tfi != TFI_HOST_TO_PN532 or not frame.data:
            self.stats.protocol_errors += 1
            self._event("frame is not a host command")
            return True
        if self._job is not None:
            self.stats.aborted_commands += 1
            self._event(f"command 0x{self._job.command:02X} dropped by a new command")
        self._power_down_at_us = None
        self._start_command(frame, start_us)
        return True

    # --------------------------------------------------------------- commands
    def _start_command(self, frame: Frame, start_us: int) -> None:
        cmd, args = frame.data[0], frame.data[1:]
        self.stats.commands += 1
        ack_us = start_us + int(self.timing.ack_ms * 1000)
        job = _Job(command=cmd, ack_ready_us=ack_us)
        self._job = job
        done_us = ack_us + int(self.timing.simple_command_ms * 1000)

        def reply(payload: bytes, at_us: int = done_us) -> None:
            job.response = build_response(bytes([cmd + 1]) + payload)
            job.response_ready_us = at_us

        def syntax_error(reason: str) -> None:
            self._event(f"command 0x{cmd:02X} rejected: {reason}")
            job.response = SYNTAX_ERROR_FRAME
            job.response_ready_us = done_us

        if cmd == CMD_GET_FIRMWARE_VERSION:
            reply(self.FIRMWARE) if not args else syntax_error("unexpected parameters")
        elif cmd == CMD_GET_GENERAL_STATUS:
            if args:
                return syntax_error("unexpected parameters")
            reply(bytes([0x00, 0x01 if self.rf_on else 0x00, 0x00, 0x80 if self.sam_mode == 1 else 0x00]))
        elif cmd == CMD_SAM_CONFIGURATION:
            if not 1 <= len(args) <= 3 or not 1 <= args[0] <= 4:
                return syntax_error("bad SAMConfiguration parameters")
            self.sam_mode = args[0]
            self.sam_timeout = args[1] if len(args) > 1 else 0
            self.irq_enabled = (args[2] != 0) if len(args) > 2 else True
            reply(b"")
        elif cmd == CMD_RF_CONFIGURATION:
            if not args or _RF_ITEM_LENGTH.get(args[0]) != len(args) - 1:
                return syntax_error("bad RFConfiguration item or length")
            item, value = args[0], args[1:]
            self.rf_config[item] = value
            if item == 0x01:
                self.auto_rfca = bool(value[0] & 0x02)
                self._set_rf(bool(value[0] & 0x01), ack_us)
            elif item == 0x05:
                self.max_retries_atr, self.max_retries_psl, self.max_retries_passive = value
            reply(b"")
        elif cmd == CMD_POWER_DOWN:
            if not 1 <= len(args) <= 2:
                return syntax_error("bad PowerDown parameters")
            self._wake_enable = args[0]
            reply(b"\x00")
            delay_us = int(self.timing.power_down_ms * 1000)
            if self.timing.power_down_needs_read:
                job.after_response = lambda now_us: setattr(self, "_power_down_at_us", now_us + delay_us)
            else:
                self._power_down_at_us = done_us + delay_us
        elif cmd == CMD_IN_LIST_PASSIVE_TARGET:
            if len(args) < 2 or not 1 <= args[0] <= 2:
                return syntax_error("bad InListPassiveTarget parameters")
            self._start_in_list(job, max_targets=args[0], baud=args[1], ack_us=ack_us)
        else:
            self.stats.unknown_commands += 1
            syntax_error("not implemented in the emulator")

    def _start_in_list(self, job: _Job, max_targets: int, baud: int, ack_us: int) -> None:
        t = self.timing
        first_us = ack_us + (0 if self.rf_on else int(t.rf_settle_ms * 1000))
        self._set_rf(True, ack_us)
        attempt_us = max(1, int(t.attempt_ms * 1000))
        limit = None if self.max_retries_passive == 0xFF else self.max_retries_passive + 1
        state = {"n": 0}
        if baud != 0x00:
            self._event(f"InListPassiveTarget BrTy 0x{baud:02X}: only 106 kbps type A tags are modelled")

        def step(now_us: int) -> None:
            while job.response is None and (limit is None or state["n"] < limit):
                begin = first_us + state["n"] * attempt_us
                end = begin + attempt_us
                if end > now_us:
                    return
                state["n"] += 1
                self.stats.activation_attempts += 1
                if baud != 0x00:
                    continue
                # the tag must stay in the field for the whole attempt
                here = [tag for tag in self.field.tags_at(begin / 1e6) if tag in self.field.tags_at(end / 1e6)]
                if here:
                    found = here[:max_targets]
                    self.last_targets = list(found)
                    self.stats.targets_found += len(found)
                    payload = bytes([len(found)])
                    for number, tag in enumerate(found, start=1):
                        payload += bytes([number, tag.atqa >> 8, tag.atqa & 0xFF, tag.sak, len(tag.uid)]) + tag.uid
                        if tag.ats:
                            payload += bytes([len(tag.ats) + 1]) + tag.ats
                    job.response = build_response(bytes([CMD_IN_LIST_PASSIVE_TARGET + 1]) + payload)
                    job.response_ready_us = end
                    return
            if job.response is None and limit is not None:
                self.last_targets = []
                job.response = build_response(bytes([CMD_IN_LIST_PASSIVE_TARGET + 1, 0x00]))
                job.response_ready_us = first_us + limit * attempt_us

        job.step = step
