"""Turning an amplifier's stream into what the receiver expects: its sampling rate, microvolts, 100 ms frames."""

from __future__ import annotations

import math
import struct
from typing import Callable

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi

TARGET_SFREQ = 500                    # sent unless the receiver asks for another rate
FRAME_S = 0.1                         # one frame every 100 ms
FRAME_SAMPLES = 50                    # 100 ms at 500 Hz
HEADER = struct.Struct("<IHH")        # sequence number, samples, channels (little endian)
HEADER_T = struct.Struct("<IHHd")     # the same + LSL time of the frame's first sample, when the receiver asks

_UNITS = {"uv": 1.0, "microvolt": 1.0, "microvolts": 1.0, "µv": 1.0, "μv": 1.0,
          "mv": 1e3, "millivolt": 1e3, "millivolts": 1e3,
          "v": 1e6, "volt": 1e6, "volts": 1e6,
          "nv": 1e-3, "nanovolt": 1e-3, "nanovolts": 1e-3}


def unit_scale(unit: str | None) -> float | None:
    """Factor converting the given unit to microvolts; None if unknown."""
    if not unit:
        return None
    return _UNITS.get(unit.strip().lower())


FLAT = 1e-9                           # a spread below this is no signal at all (electrodes not settled yet)


def guess_scale(sample: np.ndarray) -> float | None:
    """For streams that don't declare units: EEG in volts has values around 1e-5, in microvolts around 1-1000.

    Returns None while the signal is flat, because then the size says nothing about the units.
    """
    spread = float(np.median(np.abs(sample - np.median(sample, axis=0))))
    if spread < FLAT:
        return None
    if spread < 1e-3:
        return 1e6        # volts
    return 1.0


class StreamResampler:
    """Causal, chunk-by-chunk resampling to the target rate, 500 Hz by default (results don't depend on how the
    input is chunked).

    Streams faster than the target rate are first low-pass filtered (8th-order Butterworth at 0.4 x the target
    rate, e.g. 200 Hz for 500 Hz) so nothing aliases; then samples are linearly interpolated onto the target
    grid. Linear interpolation is accurate for the EEG bands, which lie far below these cut-offs.
    """

    def __init__(self, src_sfreq: float, n_channels: int, dst_sfreq: float = TARGET_SFREQ):
        if src_sfreq <= 0:
            raise ValueError("the stream has no nominal sampling rate; irregular streams aren't supported")
        self.src, self.dst = float(src_sfreq), float(dst_sfreq)
        self.step = self.src / self.dst                  # input samples per output sample
        self.passthrough = abs(self.src - self.dst) < 1e-9
        self.sos = None
        if self.src > self.dst * 1.001:
            self.sos = butter(8, 0.4 * self.dst, fs=self.src, output="sos")
            self.zi = None
        self.prev: np.ndarray | None = None              # last input sample of the previous chunk
        self.pos = 0.0                                   # next output position, in input samples after `prev`
        self.n_channels = n_channels

    def push(self, chunk: np.ndarray) -> np.ndarray:
        chunk = np.asarray(chunk, dtype=np.float64)
        if chunk.size == 0:
            return np.empty((0, self.n_channels))
        if self.passthrough:
            return chunk
        if self.sos is not None:
            if self.zi is None:                          # start the filter settled at the first sample's level
                self.zi = sosfilt_zi(self.sos)[:, :, None] * chunk[0][None, None, :]
            chunk, self.zi = sosfilt(self.sos, chunk, axis=0, zi=self.zi)
        if self.prev is None:
            self.prev, chunk = chunk[0], chunk[1:]
            if len(chunk) == 0:
                return chunk[:0]
        x = np.vstack([self.prev[None, :], chunk])       # index 0 = previous sample
        m = len(chunk)
        n_out = int(np.floor((m - self.pos) / self.step)) + 1 if self.pos <= m else 0
        positions = self.pos + self.step * np.arange(n_out)
        i0 = np.floor(positions).astype(int)
        frac = (positions - i0)[:, None]
        i1 = np.minimum(i0 + 1, m)
        out = x[i0] * (1 - frac) + x[i1] * frac
        self.pos = (positions[-1] + self.step - m) if n_out else self.pos - m
        self.prev = chunk[-1]
        return out


def frame_samples(sfreq: float) -> int:
    """Samples in one 100 ms frame at the given rate."""
    return max(1, round(sfreq * FRAME_S))


class SampleClock:
    """The LSL time of any position in the source stream, from the timestamps LSL delivered with the samples.

    Positions count source samples from the first one received (they may be fractional after resampling).
    Between two samples the time is interpolated; past the newest sample it is extrapolated at the nominal rate.
    """

    def __init__(self, sfreq: float):
        self.sfreq = float(sfreq)
        self.times = np.empty(0)
        self.first = 0                                   # position of times[0]

    def add(self, times: np.ndarray) -> None:
        self.times = np.concatenate([self.times, np.asarray(times, dtype=np.float64)])

    def at(self, pos: float) -> float:
        if not len(self.times):
            return math.nan
        i = pos - self.first
        i0 = min(max(int(math.floor(i)), 0), len(self.times) - 1)
        if i0 + 1 < len(self.times):
            return float(self.times[i0] + (i - i0) * (self.times[i0 + 1] - self.times[i0]))
        return float(self.times[i0] + (i - i0) / self.sfreq)

    def forget_before(self, pos: float) -> None:
        """Drop timestamps that no frame can still need."""
        drop = int(math.floor(pos - self.first)) - 1
        if drop > 0:
            self.times = self.times[drop:]
            self.first += drop


class Framer:
    """Collects samples and cuts them into numbered binary frames (header + float32 microvolts).

    With time_of (output sample index -> LSL time), each header also carries the time of the frame's first sample.
    """

    def __init__(self, n_channels: int, samples_per_frame: int = FRAME_SAMPLES,
                 time_of: Callable[[int], float] | None = None):
        self.n_channels = n_channels
        self.size = samples_per_frame
        self.time_of = time_of
        self.buffer = np.empty((0, n_channels), dtype=np.float32)
        self.seq = 0
        self.framed = 0                                  # output samples already put into frames

    def push(self, samples: np.ndarray) -> list[bytes]:
        self.buffer = np.vstack([self.buffer, samples.astype(np.float32)])
        frames = []
        while len(self.buffer) >= self.size:
            block, self.buffer = self.buffer[:self.size], self.buffer[self.size:]
            if self.time_of is None:
                header = HEADER.pack(self.seq, self.size, self.n_channels)
            else:
                header = HEADER_T.pack(self.seq, self.size, self.n_channels, self.time_of(self.framed))
            frames.append(header + block.astype("<f4").tobytes())
            self.seq = (self.seq + 1) % 2**32
            self.framed += self.size
        return frames
