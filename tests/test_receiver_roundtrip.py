"""BCI Bridge -> the example receiver (examples/python/receiver.py), over a real local WebSocket."""

import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from bci_bridge.client import BridgeError, Streamer

spec = importlib.util.spec_from_file_location("receiver", Path(__file__).parents[1] / "examples" / "python" / "receiver.py")
receiver_module = importlib.util.module_from_spec(spec)
sys.modules["receiver"] = receiver_module
spec.loader.exec_module(receiver_module)


class FakeSource:
    """A 4-channel amplifier at 1000 Hz that delivers whatever time has passed since the last read."""
    channels = ["C3", "Cz", "C4", "Pz"]
    units = ["microvolts"] * 4
    sfreq = 1000.0
    name = "test amplifier"

    def __init__(self):
        self.start = time.monotonic()
        self.sent = 0

    def read(self):
        due = int((time.monotonic() - self.start) * self.sfreq)
        n, self.sent = due - self.sent, due
        return np.full((n, 4), 20.0)


class CollectingReceiver(receiver_module.Receiver):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.blocks = []
        self.times = []
        self.got_markers = []

    def on_eeg(self, eeg, channels, sfreq, seq, t=None):
        self.blocks.append((eeg.copy(), channels, sfreq, seq))
        self.times.append(t)

    def on_marker(self, value, t):
        self.got_markers.append((value, t))


HOST = "127.0.0.1"                      # not "localhost": Windows may try IPv6 first and connect late


async def stream_until(receiver, blocks, timeout=10.0):
    """Stream until the receiver has `blocks` blocks (or the timeout), then disconnect."""
    async with serve(receiver.handle, HOST, 0) as server:
        receiver.port = server.sockets[0].getsockname()[1]
        streamer = Streamer(receiver.new_link(), FakeSource())
        task = asyncio.create_task(streamer.run())
        end = time.monotonic() + timeout
        while len(receiver.blocks) < blocks and time.monotonic() < end and not task.done():
            await asyncio.sleep(0.05)
        streamer.stop()
        await task
    return streamer


@pytest.mark.parametrize("requested,rate", [(None, 500.0), ("native", 1000.0), (250, 250.0)])
def test_stream_reaches_receiver(requested, rate):
    receiver = CollectingReceiver(host=HOST, sfreq=requested)
    streamer = asyncio.run(stream_until(receiver, blocks=10))
    assert streamer.sfreq == rate
    assert len(receiver.blocks) >= 10
    eeg, channels, sfreq, _ = receiver.blocks[-1]
    assert channels == FakeSource.channels and sfreq == rate
    assert eeg.shape == (round(rate * 0.1), 4)                          # 100 ms per block
    assert np.allclose(eeg, 20.0, atol=0.5)                             # microvolts arrive unchanged
    seqs = [b[3] for b in receiver.blocks]
    assert seqs == list(range(len(seqs)))                               # numbered, nothing lost


def test_link_works_only_once():
    receiver = CollectingReceiver(host=HOST)

    async def scenario():
        async with serve(receiver.handle, HOST, 0) as server:
            receiver.port = server.sockets[0].getsockname()[1]
            link = receiver.new_link()
            first = Streamer(link, FakeSource())
            task = asyncio.create_task(first.run())
            while not receiver.blocks:                                   # the first connection is streaming
                await asyncio.sleep(0.05)
            async with connect(link) as ws:                              # a second connection with the same link
                reply = json.loads(await ws.recv())
            first.stop()
            await task
            return reply

    assert asyncio.run(scenario())["type"] == "error"


def test_unknown_link_is_refused():
    receiver = CollectingReceiver(host=HOST)

    async def scenario():
        async with serve(receiver.handle, HOST, 0) as server:
            port = server.sockets[0].getsockname()[1]
            await Streamer(f"ws://{HOST}:{port}/bridge/not-a-real-token", FakeSource()).run()

    with pytest.raises(BridgeError, match="unknown"):
        asyncio.run(scenario())


class FlatThenVoltsSource(FakeSource):
    """Issue #4: undeclared units, electrodes not settled for the first 1.2 s, then EEG in volts."""
    units = [""] * 4

    def read(self):
        due = int((time.monotonic() - self.start) * self.sfreq)
        idx = np.arange(self.sent, due)
        self.sent = due
        rng = np.random.default_rng(int(due))
        return np.where(idx[:, None] < 1200, 0.0, 20e-6 + rng.normal(0, 5e-6, (len(idx), 4)))


def test_flat_start_with_undeclared_units_end_to_end():
    receiver = CollectingReceiver(host=HOST)

    async def scenario():
        async with serve(receiver.handle, HOST, 0) as server:
            receiver.port = server.sockets[0].getsockname()[1]
            streamer = Streamer(receiver.new_link(), FlatThenVoltsSource())
            task = asyncio.create_task(streamer.run())
            end = time.monotonic() + 15
            while len(receiver.blocks) < 30 and time.monotonic() < end:
                await asyncio.sleep(0.05)
            streamer.stop()
            await task

    asyncio.run(scenario())
    assert len(receiver.blocks) >= 30
    last = receiver.blocks[-1][0]
    assert 10 < last.mean() < 30                                         # ~20 microvolts, not 0.00002


class TimedSource(FakeSource):
    """Like FakeSource, but with LSL timestamps, as BCI Bridge's LSL source delivers them."""
    T0 = 5000.0

    def read(self):
        due = int((time.monotonic() - self.start) * self.sfreq)
        idx = np.arange(self.sent, due)
        self.sent = due
        return np.full((len(idx), 4), 20.0), self.T0 + idx / self.sfreq


async def stream_source(receiver, source, blocks=10, markers=None):
    async with serve(receiver.handle, HOST, 0) as server:
        receiver.port = server.sockets[0].getsockname()[1]
        streamer = Streamer(receiver.new_link(), source, markers=markers)
        task = asyncio.create_task(streamer.run())
        end = time.monotonic() + 10
        while len(receiver.blocks) < blocks and time.monotonic() < end and not task.done():
            await asyncio.sleep(0.05)
        streamer.stop()
        await task
    return streamer


def test_timestamps_when_asked():
    receiver = CollectingReceiver(host=HOST, timestamps=True)
    asyncio.run(stream_source(receiver, TimedSource()))
    assert len(receiver.blocks) >= 10
    assert receiver.times == pytest.approx(TimedSource.T0 + 0.1 * np.arange(len(receiver.times)))   # exact times
    assert receiver.blocks[0][0].shape == (50, 4) and np.allclose(receiver.blocks[0][0], 20.0)


def test_no_timestamps_unless_asked():
    receiver = CollectingReceiver(host=HOST)                           # an older receiver: old frame format
    asyncio.run(stream_source(receiver, TimedSource()))
    assert len(receiver.blocks) >= 10 and set(receiver.times) == {None}


def test_source_without_timestamps():
    receiver = CollectingReceiver(host=HOST, timestamps=True)
    asyncio.run(stream_source(receiver, FakeSource()))
    assert len(receiver.blocks) >= 10 and all(np.isnan(t) for t in receiver.times)


class FakeMarkers:
    """A marker stream that sends 'stimulus' and then 'response' once, at known LSL times."""
    name = "test markers"

    def __init__(self):
        self.pending = [("stimulus", 5000.25), (["response", "left"], 5000.75)]

    def read(self):
        out, self.pending = self.pending, []
        return out


def test_markers_when_asked():
    receiver = CollectingReceiver(host=HOST, timestamps=True, markers=True)
    streamer = asyncio.run(stream_source(receiver, TimedSource(), markers=FakeMarkers()))
    assert receiver.got_markers == [("stimulus", 5000.25), (["response", "left"], 5000.75)]   # values and exact times
    assert streamer.markers_sent == 2                                                     # the live count in the app
    assert len(receiver.blocks) >= 10                                                     # EEG still flows


def test_no_markers_unless_asked():
    receiver = CollectingReceiver(host=HOST, timestamps=True)
    asyncio.run(stream_source(receiver, TimedSource(), markers=FakeMarkers()))
    assert receiver.got_markers == [] and len(receiver.blocks) >= 10
