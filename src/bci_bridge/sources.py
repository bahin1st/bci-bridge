"""Sources: Lab Streaming Layer (LSL) streams of EEG (from the amplifier software) and of event markers."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class StreamDescription:
    name: str
    type: str
    n_channels: int
    sfreq: float
    hostname: str
    source_id: str
    uid: str
    info: object                     # pylsl.StreamInfo

    @property
    def label(self) -> str:
        return f"{self.name} ({self.type or 'no type'}, {self.n_channels} ch, {self.sfreq:g} Hz, {self.hostname})"


def list_streams(wait_s: float = 2.0) -> list[StreamDescription]:
    """All LSL streams visible on this computer's network, EEG streams first."""
    import pylsl
    found = []
    for info in pylsl.resolve_streams(wait_time=wait_s):
        found.append(StreamDescription(info.name(), info.type(), info.channel_count(), info.nominal_srate(),
                                       info.hostname(), info.source_id(), info.uid(), info))
    found.sort(key=lambda s: (s.type.upper() != "EEG", s.name))
    return found


def is_marker_stream(desc: StreamDescription) -> bool:
    return desc.type.lower() == "markers"


def find_marker_stream(streams: list[StreamDescription], name: str | None) -> StreamDescription:
    """The marker stream called `name`, or the only marker stream when no name is given."""
    markers = [s for s in streams if is_marker_stream(s)]
    if name:
        for s in markers:
            if s.name == name or s.source_id == name:
                return s
        raise LookupError(f"No marker stream called {name!r}. Marker streams found: " +
                          (", ".join(s.name for s in markers) or "none"))
    if len(markers) == 1:
        return markers[0]
    raise LookupError("No marker stream found." if not markers else
                      "Several marker streams found; choose one with --markers NAME: " + ", ".join(s.name for s in markers))


def find_stream(streams: list[StreamDescription], name: str | None) -> StreamDescription:
    if not streams:
        raise LookupError("No LSL stream found. Start your amplifier software and turn on its LSL output "
                          "(or start the simulated amplifier).")
    if name is None:
        eeg = [s for s in streams if s.type.upper() == "EEG"]
        if len(eeg) == 1:
            return eeg[0]
        if len(streams) == 1:
            return streams[0]
        raise LookupError("Several LSL streams found; choose one with --stream NAME:\n  " +
                          "\n  ".join(s.label for s in streams))
    for s in streams:
        if s.name == name or s.source_id == name:
            return s
    raise LookupError(f"No LSL stream called {name!r}. Found:\n  " + "\n  ".join(s.label for s in streams))


class LSLSource:
    """Reads samples, and their LSL timestamps, from one LSL stream.

    Timestamps are put on this computer's LSL clock (clock sync, for amplifiers on another computer) and
    smoothed (dejitter), so they follow the amplifier's sampling closely.
    """

    def __init__(self, desc: StreamDescription):
        import pylsl
        self.desc = desc
        self.name = desc.name
        flags = pylsl.proc_clocksync | pylsl.proc_dejitter | pylsl.proc_monotonize
        self.inlet = pylsl.StreamInlet(desc.info, max_buflen=30, recover=True, processing_flags=flags)
        full = self.inlet.info(timeout=5.0)
        self.channels, self.units, self.types = _channel_metadata(full, desc.n_channels)
        self.sfreq = desc.sfreq

    def read(self) -> tuple[np.ndarray, np.ndarray]:
        """Whatever has arrived since the last call: (samples x channels) and their LSL times, possibly empty."""
        data, times = self.inlet.pull_chunk(timeout=0.0, max_samples=8192)
        if not data:
            return np.empty((0, self.desc.n_channels)), np.empty(0)
        return np.asarray(data, dtype=np.float64), np.asarray(times, dtype=np.float64)

    def close(self) -> None:
        self.inlet.close_stream()


class LSLMarkerSource:
    """Reads event markers (e.g. "stimulus shown") and their LSL times from an LSL marker stream.

    Times are put on this computer's LSL clock, the same clock as the EEG timestamps.
    """

    def __init__(self, desc: StreamDescription):
        import pylsl
        self.desc = desc
        self.name = desc.name
        flags = pylsl.proc_clocksync | pylsl.proc_monotonize       # markers are irregular: no dejitter
        self.inlet = pylsl.StreamInlet(desc.info, max_buflen=30, recover=True, processing_flags=flags)

    def read(self) -> list[tuple[object, float]]:
        """The markers that arrived since the last call, as (value, LSL time); a value is a list for multi-channel streams."""
        values, times = self.inlet.pull_chunk(timeout=0.0, max_samples=1024)
        return [(v[0] if len(v) == 1 else list(v), float(t)) for v, t in zip(values or [], times or [])]

    def close(self) -> None:
        self.inlet.close_stream()


def _channel_metadata(info, n: int) -> tuple[list[str], list[str], list[str]]:
    """Channel labels/units/types from the stream's XML description (the LSL convention)."""
    labels, units, types = [], [], []
    ch = info.desc().child("channels").child("channel")
    while not ch.empty() and len(labels) < n:
        labels.append(ch.child_value("label") or ch.child_value("name"))
        units.append(ch.child_value("unit"))
        types.append(ch.child_value("type"))
        ch = ch.next_sibling("channel")
    if len(labels) != n or not all(labels):
        labels = [f"Ch{i + 1}" for i in range(n)]
        units, types = [""] * n, [""] * n
    return labels, units, types
