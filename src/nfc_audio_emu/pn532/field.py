"""What is in front of the antenna, and when.

A scenario is a list of tags, each with a presence rule that answers
"is this tag inside the field at time t?".  Times are seconds of virtual time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

Presence = Callable[[float], bool]


@dataclass(frozen=True)
class Tag:
    """ISO 14443 Type A target as InListPassiveTarget reports it."""

    uid: bytes
    atqa: int = 0x0044  # SENS_RES, sent high byte first
    sak: int = 0x00     # SEL_RES
    ats: bytes = b""    # only for ISO 14443-4 targets

    def __post_init__(self) -> None:
        if len(self.uid) not in (4, 7, 10):
            raise ValueError("ISO 14443A UID is 4, 7 or 10 bytes long")

    @classmethod
    def ntag21x(cls, uid: bytes | str) -> "Tag":
        """NTAG213/215/216 or MIFARE Ultralight: 7-byte UID, ATQA 0x0044, SAK 0x00."""
        uid = _to_bytes(uid)
        if len(uid) != 7:
            raise ValueError("NTAG21x has a 7-byte UID")
        return cls(uid=uid, atqa=0x0044, sak=0x00)

    @classmethod
    def mifare_classic_1k(cls, uid: bytes | str) -> "Tag":
        """MIFARE Classic 1K: 4-byte UID, ATQA 0x0004, SAK 0x08."""
        uid = _to_bytes(uid)
        if len(uid) != 4:
            raise ValueError("this helper is for the 4-byte UID variant")
        return cls(uid=uid, atqa=0x0004, sak=0x08)

    @property
    def uid_hex(self) -> str:
        return self.uid.hex().upper()


def _to_bytes(value: bytes | str) -> bytes:
    return bytes.fromhex(value) if isinstance(value, str) else bytes(value)


def always() -> Presence:
    return lambda t: True


def interval(start_s: float, stop_s: float = float("inf")) -> Presence:
    """Tag lies on the antenna from ``start_s`` up to (not including) ``stop_s``."""
    return lambda t: start_s <= t < stop_s


def rotating(period_s: float, window_s: float, *, phase_s: float = 0.0,
             start_s: float = 0.0, stop_s: float = float("inf")) -> Presence:
    """Tag on a turning disc: it is over the antenna for ``window_s`` once per
    ``period_s``.  The first pass starts at ``start_s + phase_s``."""
    if not 0 < window_s <= period_s:
        raise ValueError("window must be positive and not longer than the period")

    def present(t: float) -> bool:
        if not start_s <= t < stop_s:
            return False
        return ((t - start_s - phase_s) % period_s) < window_s

    return present


def all_of(*rules: Presence) -> Presence:
    return lambda t: all(rule(t) for rule in rules)


@dataclass
class TagField:
    """The set of tags that can show up in front of the reader."""

    entries: List[Tuple[Tag, Presence]] = field(default_factory=list)

    def add(self, tag: Tag, presence: Optional[Presence] = None) -> "TagField":
        self.entries.append((tag, presence or always()))
        return self

    def tags_at(self, t_s: float) -> Sequence[Tag]:
        return [tag for tag, present in self.entries if present(t_s)]
