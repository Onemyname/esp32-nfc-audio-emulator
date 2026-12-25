"""Software models of the NXP PN532 (I2C) and the TI PCM5102A (I2S) for testing
firmware logic without hardware."""

from .clock import SimClock

__version__ = "0.1.0"
__all__ = ["SimClock", "__version__"]
