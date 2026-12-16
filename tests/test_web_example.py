"""BCI Bridge -> the example website (examples) -> its page, over real local WebSockets.

Tests with the `website` fixture run against both servers: python/server.py, and javascript/server.js if Node.js is
installed and `npm install` was run in examples/javascript (skipped otherwise).
"""

import asyncio
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
import pytest
from websockets.asyncio.client import connect

from bci_bridge.client import BridgeError, Streamer

EXAMPLES = Path(__file__).parents[1] / "examples"
spec = importlib.util.spec_from_file_location("web_example", EXAMPLES / "python" / "server.py")
web = importlib.util.module_from_spec(spec)
sys.modules["web_example"] = web
spec.loader.exec_module(web)

HOST = "127.0.0.1"
T0 = 5000.0


class Amplifier:
    """Four channels at 1000 Hz, each with its own constant value, with LSL timestamps."""
    channels = ["C3", "Cz", "C4", "Pz"]
    units = ["microvolts"] * 4
    sfreq = 1000.0
    name = "test amplifier"

    def __init__(self):
        self.start, self.sent = time.monotonic(), 0

    def read(self):
        due = int((time.monotonic() - self.start) * self.sfreq)
        idx, self.sent = np.arange(self.sent, due), due
        return np.tile([10.0, 20.0, 30.0, 40.0], (len(idx), 1)), T0 + idx / self.sfreq


class Markers:
    name = "test markers"

    def __init__(self):
        self.pending = [("stimulus", T0 + 0.25)]

    def read(self):
        out, self.pending = self.pending, []
        return out


@asynccontextmanager
async def python_website():
    async with web.start(HOST, 0) as server:
        yield f"{HOST}:{server.sockets[0].getsockname()[1]}"
    assert web.sessions == {}                                   # nothing is left behind


@asynccontextmanager
async def node_website():
    process = subprocess.Popen(["node", "server.js", "--host", HOST, "--port", "0"], cwd=EXAMPLES / "javascript", text=True,
                               stdout=subprocess.PIPE)
    try:
        line = await asyncio.to_thread(process.stdout.readline)
        yield f"{HOST}:{re.search(r'localhost:([0-9]+)', line)[1]}"
        assert process.poll() is None                           # it didn't crash
    finally:
        process.kill()
        process.communicate()


@pytest.fixture(params=["python", "node"])
def website(request):
    if request.param == "python":
        return python_website
    if not shutil.which("node") or not (EXAMPLES / "javascript" / "node_modules").exists():
        pytest.skip("needs Node.js and `npm install` in examples/javascript")
    return node_website


@asynccontextmanager
async def session(site):
    """What the page does after "Start session": yields its connection and the link for BCI Bridge."""
    async with connect(f"ws://{site}/view") as page:
        message = json.loads(await page.recv())
        assert message["type"] == "session"
        yield page, f"ws://{site}/bridge/{message['token']}"


async def receive(page, until, timeout=10):
    """Messages the page gets, up to and including the first for which until(message) is true."""
    got = []

    async def loop():
        while not got or not until(got[-1]):
            m = await page.recv()
            got.append(m if isinstance(m, bytes) else json.loads(m))

    await asyncio.wait_for(loop(), timeout)
    return got


def is_type(name):
    return lambda m: isinstance(m, dict) and m["type"] == name


def test_page_is_served(website):
    async def scenario():
        async with website() as site:
            def get(path):
                with urllib.request.urlopen(f"http://{site}{path}") as r:
                    return r.headers["Content-Type"], r.read().decode()
            content_type, html = await asyncio.to_thread(get, "/")
            assert content_type.startswith("text/html") and "Start session" in html
            with pytest.raises(urllib.error.HTTPError, match="404"):
                await asyncio.to_thread(get, "/server.py")
    asyncio.run(scenario())


def test_eeg_and_markers_reach_the_page(website):
    async def scenario():
        async with website() as site, session(site) as (page, link):
            streamer = Streamer(link, Amplifier(), markers=Markers())
            task = asyncio.create_task(streamer.run())
            got = await receive(page, lambda m: is_type("values")(m) and len(m["values"]) == 1)
            for _ in range(9):
                got += await receive(page, is_type("values"))
            streamer.stop()
            await task
            return got, await receive(page, is_type("ended"))

    got, _ = asyncio.run(scenario())
    assert got[0] == {"type": "started", "channels": Amplifier.channels, "sfreq": 500, "units": "uV",
                      "source": "test amplifier", "timestamps": True}
    frames = [m for m in got if isinstance(m, bytes)]
    headers = [web.HEADER_T.unpack_from(f) for f in frames]
    assert [h[0] for h in headers] == list(range(10))                                        # in order, none lost
    assert [h[3] for h in headers] == pytest.approx([T0 + 0.1 * i for i in range(10)])       # exact times
    eeg = np.frombuffer(frames[3], "<f4", offset=16).reshape(50, 4)
    assert np.allclose(eeg, [10, 20, 30, 40], atol=0.1)
    assert [m for m in got if is_type("marker")(m)] == [{"type": "marker", "value": "stimulus", "time": T0 + 0.25}]
    assert got[-1]["values"] == {"Signal level": "0.0 uV"}                                   # constant channels


def test_your_code_gets_the_eeg_and_markers(monkeypatch):
    blocks, markers = [], []

    def on_eeg(s, eeg, t):
        blocks.append((eeg.copy(), t, s.sfreq, s.channels))
        return {"Blocks": str(len(blocks))}

    monkeypatch.setattr(web, "on_eeg", on_eeg)
    monkeypatch.setattr(web, "on_marker", lambda s, value, t: markers.append((value, t)))

    async def scenario():
        async with python_website() as site, session(site) as (page, link):
            streamer = Streamer(link, Amplifier(), markers=Markers())
            task = asyncio.create_task(streamer.run())
            await receive(page, lambda m: is_type("values")(m) and m["values"]["Blocks"] == "10")
            streamer.stop()
            await task

    asyncio.run(scenario())
    eeg, t, sfreq, channels = blocks[3]
    assert eeg.shape == (50, 4) and np.allclose(eeg, [10, 20, 30, 40], atol=0.1)
    assert t == pytest.approx(T0 + 0.3) and sfreq == 500 and channels == Amplifier.channels
    assert markers == [("stimulus", T0 + 0.25)]


def test_native_rate(monkeypatch):
    monkeypatch.setattr(web, "SFREQ", "native")

    async def scenario():
        async with python_website() as site, session(site) as (page, link):
            streamer = Streamer(link, Amplifier())
            task = asyncio.create_task(streamer.run())
            got = await receive(page, lambda m: isinstance(m, bytes))
            streamer.stop()
            await task
            return got

    got = asyncio.run(scenario())
    assert got[0]["sfreq"] == 1000 and web.HEADER_T.unpack_from(got[-1])[1:3] == (100, 4)


def test_link_works_only_once_and_only_if_known(website):
    async def scenario():
        async with website() as site, session(site) as (page, link):
            with pytest.raises(BridgeError, match="unknown"):
                await Streamer(f"ws://{site}/bridge/not-a-real-token", Amplifier()).run()
            streamer = Streamer(link, Amplifier())
            task = asyncio.create_task(streamer.run())
            await receive(page, lambda m: isinstance(m, bytes))
            with pytest.raises(BridgeError, match="already used"):
                await Streamer(link, Amplifier()).run()
            await receive(page, lambda m: isinstance(m, bytes))                 # the first one still streams
            streamer.stop()
            await task
    asyncio.run(scenario())


def test_closing_the_page_disconnects_bci_bridge(website):
    async def scenario():
        async with website() as site:
            async with session(site) as (page, link):
                task = asyncio.create_task(Streamer(link, Amplifier()).run())
                await receive(page, lambda m: isinstance(m, bytes))
            with pytest.raises(BridgeError, match="session has ended"):
                await asyncio.wait_for(task, 5)
            with pytest.raises(BridgeError, match="unknown"):                   # and its link is gone
                await Streamer(link, Amplifier()).run()
    asyncio.run(scenario())


def test_session_time_limit(monkeypatch):
    monkeypatch.setattr(web, "LIFETIME_S", 0.5)

    async def scenario():
        async with python_website() as site, session(site) as (page, link):
            return await receive(page, is_type("ended"))
    assert "time limit" in asyncio.run(scenario())[-1]["message"]


@pytest.mark.parametrize("block", [b"", b"\0" * 7, web.HEADER.pack(0, 50, 4) + b"\0" * 10, web.HEADER.pack(0, 1, 2) + b"\0" * 8])
def test_damaged_block_is_refused(website, block):
    async def scenario():
        async with website() as site, session(site) as (page, link):
            async with connect(link) as bridge:
                await bridge.send(json.dumps({"type": "hello", "version": 1, "channels": Amplifier.channels, "sfreq": 500,
                                              "source_sfreq": 500, "units": "uV"}))          # an old version: no features
                assert json.loads(await bridge.recv())["type"] == "ready"
                await bridge.send(block)
                assert json.loads(await bridge.recv())["type"] == "error"
            return await receive(page, is_type("ended"))
    assert "damaged" in asyncio.run(scenario())[-1]["message"]
