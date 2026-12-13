import numpy as np
import pytest

from bci_bridge.client import BridgeError, resolve_scale, websocket_url
from bci_bridge.dsp import FRAME_SAMPLES, HEADER, Framer, StreamResampler, guess_scale, unit_scale


@pytest.mark.parametrize("link,expected", [
    ("https://bci.example.org/live/AbC-12_x/", "wss://bci.example.org/ws/live/AbC-12_x/source/"),
    ("https://bci.example.org/live/AbC-12_x", "wss://bci.example.org/ws/live/AbC-12_x/source/"),
    ("http://127.0.0.1:8000/live/code123/", "ws://127.0.0.1:8000/ws/live/code123/source/"),
    ("bci.example.org/live/code123/", "wss://bci.example.org/ws/live/code123/source/"),
    ("https://bci.example.org/model/?live=code123", "wss://bci.example.org/ws/live/code123/source/"),
    ("wss://lab.example.edu/eeg/bridge/AbC123?x=1", "wss://lab.example.edu/eeg/bridge/AbC123?x=1"),
    ("ws://localhost:8765/bridge/AbC123", "ws://localhost:8765/bridge/AbC123"),
])
def test_websocket_url(link, expected):
    assert websocket_url(link) == expected


def test_bad_link():
    with pytest.raises(BridgeError):
        websocket_url("https://bci.example.org/about/")


def test_units():
    assert unit_scale("microvolts") == 1 and unit_scale("V") == 1e6 and unit_scale("mV") == 1e3
    assert unit_scale("furlongs") is None
    rng = np.random.default_rng(0)
    assert guess_scale(rng.normal(0, 20e-6, (500, 4))) == 1e6          # volts
    assert guess_scale(rng.normal(0, 20, (500, 4))) == 1.0             # microvolts
    assert resolve_scale(["volts"] * 3, "auto", None)[0] == 1e6
    assert resolve_scale(["volts"] * 3, "uV", None)[0] == 1.0


@pytest.mark.parametrize("src", [250.0, 500.0, 512.0, 1000.0, 2048.0])
def test_resampler_rate_and_accuracy(src):
    """500 output samples per second, and each one equals the (anti-alias filtered) input at that moment."""
    from scipy.signal import sosfilt, sosfilt_zi
    secs = 6
    t = np.arange(int(secs * src)) / src
    x = np.stack([np.sin(2 * np.pi * 3 * t), np.cos(2 * np.pi * 11 * t)], axis=1) * 50
    r = StreamResampler(src, 2)
    out = np.vstack([r.push(x[i:i + 37]) for i in range(0, len(x), 37)])
    assert abs(len(out) - secs * 500) <= 2
    ref_in = x
    if r.sos is not None:
        zi = sosfilt_zi(r.sos)[:, :, None] * x[0][None, None, :]
        ref_in, _ = sosfilt(r.sos, x, axis=0, zi=zi)
    t_out = np.arange(len(out)) / 500
    ref = np.stack([np.interp(t_out, t, ref_in[:, c]) for c in range(2)], axis=1)
    assert np.abs(out - ref).max() < 1e-6
    # and the filter keeps the EEG band: amplitude after the start-up second is still ~50
    assert np.abs(out[500:, 1]).max() == pytest.approx(50, rel=0.02)


def test_resampler_independent_of_chunking():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(5000, 3))
    a = StreamResampler(1000, 3).push(x)
    r = StreamResampler(1000, 3)
    b = np.vstack([r.push(x[i:i + n]) for i, n in zip(range(0, 5000, 7), [7] * 715)])
    assert np.allclose(a, b[: len(a)]) and abs(len(a) - len(b)) <= 1


def test_framer():
    f = Framer(4)
    frames = f.push(np.ones((120, 4))) + f.push(np.ones((30, 4)))
    assert len(frames) == 3
    seq, n, k = HEADER.unpack_from(frames[2])
    assert (seq, n, k) == (2, FRAME_SAMPLES, 4)
    assert len(frames[0]) == HEADER.size + 4 * FRAME_SAMPLES * 4
