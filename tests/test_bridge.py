import numpy as np
import pytest

from bci_bridge.client import BridgeError, UnitDetector, declared_scale, is_unencrypted, websocket_url
from bci_bridge.sources import StreamDescription, find_marker_stream, find_stream
from bci_bridge.dsp import FRAME_SAMPLES, HEADER, HEADER_T, Framer, SampleClock, StreamResampler, guess_scale, unit_scale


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
    assert guess_scale(np.zeros((500, 4))) is None                      # flat: can't tell yet
    assert declared_scale(["volts"] * 3, "auto")[0] == 1e6
    assert declared_scale(["volts"] * 3, "uV")[0] == 1.0                # the user's choice wins
    assert declared_scale([""] * 3, "auto") is None                     # has to be guessed


def test_units_declared_send_at_once():
    detector = UnitDetector(["microvolts"] * 4, "auto", sfreq=500)
    chunk = np.ones((10, 4))
    assert detector.push(chunk) is chunk and detector.scale == 1.0


def test_flat_start_does_not_fix_the_guess():
    """Issue #4: a flat first second must not decide the units; samples are held back, then all released."""
    detector = UnitDetector([""] * 4, "auto", sfreq=500)
    rng = np.random.default_rng(1)
    flat, volts = np.zeros((600, 4)), rng.normal(0, 20e-6, (600, 4))
    assert detector.push(flat) is None                                  # more than 1 s, but flat: keep waiting
    assert detector.push(volts[:100]) is None                           # still mostly flat
    released = detector.push(volts[100:])
    assert detector.scale == 1e6                                        # volts, despite the flat start
    assert len(released) == 1200                                        # nothing was lost
    assert detector.push(volts[:10]) is not None                        # afterwards chunks pass straight through


def test_no_signal_falls_back_to_microvolts(monkeypatch):
    monkeypatch.setattr(UnitDetector, "GUESS_TIMEOUT_S", -1.0)   # already timed out
    detector = UnitDetector([""] * 4, "auto", sfreq=500)
    assert len(detector.push(np.zeros((50, 4)))) == 50 and detector.scale == 1.0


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


def test_sample_clock():
    clock = SampleClock(1000.0)
    clock.add(100.0 + np.arange(10) / 1000)
    assert clock.at(0) == 100.0
    assert clock.at(2.5) == pytest.approx(100.0025)                    # between two samples
    assert clock.at(12) == pytest.approx(100.012)                      # past the newest sample
    clock.forget_before(6)
    assert clock.first == 5 and clock.at(6) == pytest.approx(100.006)  # what is still needed stays


def test_framer_with_times_after_resampling():
    """1000 Hz in, 500 Hz out: frame j starts at source sample 100*j, i.e. 0.1 s after frame j-1."""
    clock = SampleClock(1000.0)
    clock.add(50.0 + np.arange(5000) / 1000)
    resampler = StreamResampler(1000.0, 2)
    framer = Framer(2, 50, time_of=lambda k: clock.at(k * 2.0))
    frames = framer.push(resampler.push(np.zeros((5000, 2))))
    assert len(frames[0]) == HEADER_T.size + 4 * 50 * 2
    times = [HEADER_T.unpack_from(f)[3] for f in frames]
    assert times == pytest.approx(50.0 + 0.1 * np.arange(len(frames)))
    assert len(Framer(2).push(np.zeros((50, 2)))[0]) == HEADER.size + 4 * 50 * 2   # without times: unchanged


def _desc(name, kind):
    return StreamDescription(name, kind, 1 if kind == "Markers" else 32, 0.0 if kind == "Markers" else 500.0,
                             "lab-pc", name, name, None)


def test_finding_marker_streams():
    eeg, stim, resp = _desc("LiveAmp", "EEG"), _desc("Stimuli", "Markers"), _desc("Responses", "Markers")
    assert find_marker_stream([eeg, stim], None) is stim                # the only one
    assert find_marker_stream([eeg, stim, resp], "Responses") is resp   # by name
    assert find_stream([eeg, stim, resp], None) is eeg                  # markers are never taken as the EEG
    with pytest.raises(LookupError, match="Several"):
        find_marker_stream([eeg, stim, resp], None)
    with pytest.raises(LookupError, match="No marker stream"):
        find_marker_stream([eeg], None)


@pytest.mark.parametrize("url,warn", [
    ("wss://lab.example.edu/bridge/abc", False),          # encrypted
    ("ws://lab.example.edu/bridge/abc", True),            # unencrypted, to another computer
    ("ws://192.168.1.20:8765/bridge/abc", True),
    ("ws://127.0.0.1:8765/bridge/abc", False),            # this computer: never leaves it
    ("ws://localhost:8765/bridge/abc", False),
])
def test_unencrypted_links_are_flagged(url, warn):
    assert is_unencrypted(url) is warn
