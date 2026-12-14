"""A simulated amplifier: publishes EEG as an LSL stream in real time, exactly like amplifier software does.

Without a file it plays synthetic EEG (background noise with an alpha rhythm) on the standard 32
positions: enough to test the connection, though the model will not see real movements in it.
With a recording (.npz with 'eeg', 'channels', 'sfreq'; or .csv with channel names in the header and
--rate) it replays real EEG in a loop.

It also publishes a marker stream that sends "stimulus" every 2 s, to try forwarding event markers.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np

STANDARD_32 = ["Fp1", "Fp2", "F7", "F3", "Fz", "F4", "F8", "FC5", "FC1", "FC2", "FC6", "T7", "C3", "Cz", "C4", "T8",
               "TP9", "CP5", "CP1", "CP2", "CP6", "TP10", "P7", "P3", "Pz", "P4", "P8", "PO9", "O1", "Oz", "O2", "PO10"]
STREAM_NAME = "BCI Bridge simulated amplifier"
MARKER_STREAM_NAME = "BCI Bridge simulated markers"
MARKER_EVERY_S = 2.0                    # the simulated marker stream sends "stimulus" this often


def synthetic(seconds: float = 120, sfreq: float = 500, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * sfreq)
    white = rng.standard_normal((n, len(STANDARD_32)))
    spectrum = np.fft.rfft(white, axis=0)
    f = np.fft.rfftfreq(n, 1 / sfreq)
    spectrum /= np.sqrt(np.maximum(f, 1.0))[:, None]                  # 1/f ("pink") background
    eeg = np.fft.irfft(spectrum, n, axis=0)
    eeg *= 10 / eeg.std()
    t = np.arange(n) / sfreq
    eeg += 5 * np.sin(2 * np.pi * 10 * t)[:, None] * np.linspace(0.3, 1.0, len(STANDARD_32))  # alpha, strongest at the back
    return eeg


def load_recording(path: str | Path, rate: float | None = None) -> tuple[np.ndarray, list[str], float]:
    path = Path(path)
    if path.suffix == ".npz":
        with np.load(path, allow_pickle=False) as z:
            return z["eeg"].astype(np.float64), [str(c) for c in z["channels"]], float(z["sfreq"])
    if path.suffix == ".csv":
        if rate is None:
            raise ValueError("a CSV file needs --rate (its sampling rate in Hz)")
        header = path.read_text(encoding="utf-8").splitlines()[0].split(",")
        data = np.loadtxt(path, delimiter=",", skiprows=1, ndmin=2)
        if header[0].strip().lower() in ("time", "time_s", "t", "timestamp"):
            header, data = header[1:], data[:, 1:]
        return data, [h.strip() for h in header], float(rate)
    raise ValueError("use a .npz or .csv recording")


class SimulatedAmplifier:
    """Publishes `eeg` (samples x channels, microvolts) as an LSL stream, looping, in real time."""

    def __init__(self, eeg: np.ndarray, channels: list[str], sfreq: float, name: str = STREAM_NAME):
        import pylsl
        self.eeg, self.sfreq = np.ascontiguousarray(eeg, dtype=np.float32), sfreq
        info = pylsl.StreamInfo(name, "EEG", len(channels), sfreq, pylsl.cf_float32, f"bci-bridge-sim-{name}")
        chans = info.desc().append_child("channels")
        for c in channels:
            ch = chans.append_child("channel")
            ch.append_child_value("label", c)
            ch.append_child_value("unit", "microvolts")
            ch.append_child_value("type", "EEG")
        info.desc().append_child("acquisition").append_child_value("manufacturer", "BCI Bridge (simulated)")
        self.outlet = pylsl.StreamOutlet(info, chunk_size=int(sfreq // 50) or 1, max_buffered=60)
        markers = pylsl.StreamInfo(MARKER_STREAM_NAME, "Markers", 1, pylsl.IRREGULAR_RATE, pylsl.cf_string,
                                   f"bci-bridge-sim-markers-{name}")
        self.marker_outlet = pylsl.StreamOutlet(markers)
        self._local_clock = pylsl.local_clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "SimulatedAmplifier":
        self._thread = threading.Thread(target=self._run, name="simulated-amplifier", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        start = time.perf_counter()
        sent = 0
        n = len(self.eeg)
        next_marker = start + MARKER_EVERY_S
        while not self._stop.is_set():
            now = time.perf_counter()
            due = int((now - start) * self.sfreq)
            if due > sent:
                idx = np.arange(sent, due) % n
                self.outlet.push_chunk(self.eeg[idx])
                sent = due
            if now >= next_marker:
                self.marker_outlet.push_sample(["stimulus"], self._local_clock())
                next_marker += MARKER_EVERY_S
            time.sleep(0.01)
