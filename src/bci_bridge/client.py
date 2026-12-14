"""Streams EEG from a source to a receiver over a WebSocket (protocol version 1, see docs/PROTOCOL.md)."""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from typing import Callable
from urllib.parse import urlsplit

import numpy as np

from . import __version__
from .dsp import TARGET_SFREQ, Framer, SampleClock, StreamResampler, frame_samples, guess_scale, unit_scale

PROTOCOL_VERSION = 1
FEATURES = ["timestamps", "markers"]   # optional extras a receiver can ask for in its 'ready' (docs/PROTOCOL.md)
POLL_S = 0.02                    # how often the source is read
STALL_WARN_S = 3.0               # warn if the amplifier sends nothing for this long
MAX_SFREQ = 10_000


class BridgeError(RuntimeError):
    """Something the user needs to fix; the message says what."""


def websocket_url(link: str) -> str:
    """The WebSocket address for a session link.

    wss://... or ws://...            used as it is (any receiver, see docs/PROTOCOL.md)
    https://<site>/live/<code>/      the Grasp-and-Lift BCI website's session links
    """
    link = link.strip()
    parts = urlsplit(link if "://" in link else "https://" + link)
    if not parts.netloc:
        raise BridgeError("That doesn't look like a link.")
    if parts.scheme in ("ws", "wss"):
        return link
    if parts.scheme not in ("http", "https"):
        raise BridgeError("The link must start with wss://, ws://, https:// or http://")
    segments = [p for p in parts.path.split("/") if p]
    if len(segments) >= 2 and segments[-2] == "live":
        code = segments[-1]
    elif parts.query.startswith("live="):                    # the live view's own address also works
        code = parts.query.split("=", 1)[1].split("&")[0]
    else:
        raise BridgeError("That doesn't look like a session link. Use the wss:// link the receiving website "
                          "gives you, or a link like https://<site>/live/<code>/")
    scheme = "ws" if parts.scheme == "http" else "wss"
    return f"{scheme}://{parts.netloc}/ws/live/{code}/source/"


def is_unencrypted(url: str) -> bool:
    """True for a ws:// link to another computer: the EEG would travel without encryption.

    wss:// is encrypted (TLS, with the server's certificate checked). ws:// to this computer never leaves it.
    """
    parts = urlsplit(url)
    return parts.scheme == "ws" and parts.hostname not in ("localhost", "127.0.0.1", "::1")


def declared_scale(units: list[str], override: str | None) -> tuple[float, str] | None:
    """Factor to microvolts from the user's choice or the stream's declared units, and how it was decided.

    None when neither says, so the units have to be guessed from the signal (see UnitDetector).
    """
    if override and override != "auto":
        f = unit_scale(override)
        if f is None:
            raise BridgeError(f"unknown unit {override!r}; use uV, mV or V")
        return f, f"set by you ({override})"
    declared = [u for u in units if u]
    if declared:
        unit = Counter(declared).most_common(1)[0][0]
        f = unit_scale(unit)
        if f is not None:
            return f, f"declared by the stream ({unit})"
    return None


class UnitDetector:
    """Decides the factor to microvolts before anything is sent.

    Declared units (or the user's choice) decide at once. Otherwise the samples are held back until GUESS_S of
    real, non-flat signal has arrived and its size shows volts or microvolts, so a flat start (electrodes not
    settled yet) can't fix a wrong guess for the whole session. After GUESS_TIMEOUT_S without a usable signal,
    microvolts are assumed. Held-back samples are released once the units are known: nothing is lost.
    """

    GUESS_S = 1.0
    GUESS_TIMEOUT_S = 10.0

    def __init__(self, units: list[str], override: str | None, sfreq: float):
        decided = declared_scale(units, override)
        self.scale, self.how = decided if decided else (None, "")
        self.needed = max(1, int(self.GUESS_S * sfreq))
        self.held: list[np.ndarray] = []
        self.started: float | None = None

    def push(self, chunk: np.ndarray) -> np.ndarray | None:
        """The samples to send now (held-back ones first), or None while the units are still unknown."""
        if self.scale is not None and not self.held:
            return chunk
        self.started = self.started or time.monotonic()
        self.held.append(chunk)
        held = np.vstack(self.held)
        if self.scale is None and len(held) >= self.needed:
            f = guess_scale(held[-self.needed:])
            if f is not None:
                self.scale = f
                self.how = "guessed from the signal size (" + ("volts" if f == 1e6 else "microvolts") + ")"
        if self.scale is None and time.monotonic() - self.started > self.GUESS_TIMEOUT_S:
            self.scale, self.how = 1.0, "not declared and no clear signal yet, so microvolts are assumed"
        if self.scale is None:
            return None
        self.held = []
        return held


def output_rate(requested, source_sfreq: float) -> float:
    """The rate the receiver asked for in its 'ready' message (default 500 Hz, or 'native')."""
    if requested is None:
        return float(TARGET_SFREQ)
    if requested == "native":
        return float(source_sfreq)
    if isinstance(requested, (int, float)) and 0 < requested <= MAX_SFREQ:
        return float(requested)
    raise BridgeError(f"the receiver asked for an invalid sampling rate: {requested!r}")


def describe_ready(reply: dict) -> list[str]:
    """What to tell the user about a 'ready' reply. Every field except 'type' is optional."""
    lines = [reply.get("message") or "Connected."]
    if "present" in reply:
        missing = reply.get("missing", [])
        lines[0] = f"Connected. {len(reply['present'])} electrodes found" + \
                   (f"; {len(missing)} will be estimated ({', '.join(missing)})." if missing else ".")
    if "expires_in" in reply:
        lines.append(f"Session time left: {int(reply['expires_in']) // 60} min.")
    if reply.get("calibration_s"):
        lines.append(f"The first {reply['calibration_s']} s calibrate the signal: the participant should sit still and relax.")
    return lines


def read_source(source) -> tuple[np.ndarray, np.ndarray | None]:
    """A source's read() returns samples, or (samples, LSL timestamps) when it has them."""
    result = source.read()
    return result if isinstance(result, tuple) else (result, None)


class Streamer:
    """Connects a source (an object with .channels, .units, .sfreq and .read()) to a session link.

    markers: an optional marker source (.name and .read() -> [(value, LSL time)]) whose events are forwarded
    when the receiver asks for them.
    """

    def __init__(self, link: str, source, units: str | None = "auto", channel_names: list[str] | None = None,
                 on_event: Callable[[str, str], None] = lambda kind, msg: None, markers=None):
        self.url = websocket_url(link)
        self.source = source
        self.units = units
        self.names = channel_names or list(source.channels)
        if len(self.names) != len(source.channels):
            raise BridgeError(f"you gave {len(self.names)} channel names but the stream has {len(source.channels)} channels")
        self.on_event = on_event
        self.stop_event = asyncio.Event()
        self.seconds_sent = 0.0
        self.sfreq = float(TARGET_SFREQ)       # the rate actually sent, set by the receiver's 'ready'
        self.timestamps = False                # whether frames carry LSL times, set by the receiver's 'ready'
        self.marker_source = markers
        self.send_markers = False              # whether markers are forwarded, set by the receiver's 'ready'
        self.markers_sent = 0
        self.error: str | None = None          # set when the receiver reports a problem

    def stop(self) -> None:
        self.stop_event.set()

    async def run(self) -> None:
        import websockets
        host = urlsplit(self.url).netloc
        if is_unencrypted(self.url):
            self.on_event("warn", "This link is not encrypted (ws://), so the EEG travels unprotected. "
                                  "Only use such links on your own computer or lab network.")
        self.on_event("info", f"Connecting to {host} ...")
        try:
            ws = await websockets.connect(self.url, max_size=2**20, ping_interval=20, ping_timeout=20,
                                          open_timeout=15, user_agent_header=f"bci-bridge/{__version__}")
        except Exception as exc:                        # noqa: BLE001 (network errors come in many types)
            raise BridgeError(f"Could not reach {host}: {exc}") from None
        async with ws:
            hello = {"type": "hello", "version": PROTOCOL_VERSION, "channels": self.names, "sfreq": TARGET_SFREQ,
                     "source_sfreq": self.source.sfreq, "units": "uV",
                     "source": getattr(self.source, "name", "LSL stream"), "bridge": __version__,
                     "features": FEATURES}
            try:
                await ws.send(json.dumps(hello))
            except websockets.ConnectionClosed:
                pass                                    # refused straight away: the reason is the next message
            reply = await self._next_message(ws, timeout=20)
            if reply.get("type") == "error":
                raise BridgeError(reply.get("message", "the receiver refused the stream"))
            if reply.get("type") != "ready":
                raise BridgeError(f"unexpected reply from the receiver: {reply}")
            self.sfreq = output_rate(reply.get("sfreq"), self.source.sfreq)
            self.timestamps = reply.get("timestamps") is True
            first, *more = describe_ready(reply)
            self.on_event("ready", first)
            for line in more:
                self.on_event("info", line)
            if self.timestamps:
                self.on_event("info", "Sending the LSL time of every block.")
            self.send_markers = self.marker_source is not None and reply.get("markers") is True
            if self.send_markers:
                self.on_event("info", f"Forwarding markers from '{self.marker_source.name}'.")
            elif self.marker_source is not None:
                self.on_event("warn", "The receiver didn't ask for markers, so they are not sent.")
            receiver = asyncio.create_task(self._receive(ws))
            try:
                await self._send_loop(ws, receiver)
            finally:
                receiver.cancel()

    async def _next_message(self, ws, timeout: float) -> dict:
        try:
            return json.loads(await asyncio.wait_for(ws.recv(), timeout))
        except asyncio.TimeoutError:
            raise BridgeError("The receiver didn't answer.") from None
        except Exception as exc:                        # noqa: BLE001
            raise BridgeError(f"The connection closed: {exc}") from None

    async def _receive(self, ws) -> None:
        async for raw in ws:
            if not isinstance(raw, str):
                continue                                # receivers send only text messages
            msg = json.loads(raw)
            if msg.get("type") == "error":
                self.error = msg.get("message", "the receiver reported an error")
                self.stop_event.set()
                return
            if msg.get("type") == "status" and msg.get("message"):
                self.on_event("status", msg["message"])

    async def _send_loop(self, ws, receiver) -> None:
        units = UnitDetector(self.source.units, self.units, self.source.sfreq)
        if units.scale is None:
            self.on_event("info", "The stream doesn't declare its units: waiting for about 1 s of signal to tell "
                                  "volts from microvolts.")
        clock = SampleClock(self.source.sfreq)
        step = self.source.sfreq / self.sfreq          # source samples per sent sample
        resampler = framer = None
        last_data = time.monotonic()
        warned = no_times_warned = False
        while not self.stop_event.is_set():
            chunk, times = await asyncio.to_thread(read_source, self.source)
            if len(chunk):
                last_data, warned = time.monotonic(), False
                if times is not None:
                    clock.add(times)
                elif self.timestamps and not no_times_warned:
                    self.on_event("warn", "This stream has no timestamps; the time in each block is sent as NaN (not available).")
                    no_times_warned = True
                ready = units.push(chunk)
                if ready is not None:
                    if framer is None:
                        self.on_event("info", f"Units: {units.how}; sending microvolts.")
                        resampler = StreamResampler(self.source.sfreq, ready.shape[1], dst_sfreq=self.sfreq)
                        time_of = (lambda k: clock.at(k * step)) if self.timestamps else None
                        framer = Framer(ready.shape[1], frame_samples(self.sfreq), time_of=time_of)
                        if self.source.sfreq != self.sfreq:
                            self.on_event("info", f"Resampling {self.source.sfreq:g} Hz to {self.sfreq:g} Hz.")
                    for frame in framer.push(resampler.push(ready * units.scale)):
                        await ws.send(frame)
                        self.seconds_sent += framer.size / self.sfreq
                    clock.forget_before(framer.framed * step)
            elif not warned and time.monotonic() - last_data > STALL_WARN_S:
                self.on_event("warn", "No data from the amplifier for a few seconds. Is it still streaming?")
                warned = True
            if self.marker_source is not None:
                for value, at in await asyncio.to_thread(self.marker_source.read):
                    if self.send_markers:
                        await ws.send(json.dumps({"type": "marker", "value": value, "time": at}))
                        self.markers_sent += 1
            if receiver.done() and self.error is None:
                exc = receiver.exception() if not receiver.cancelled() else None
                raise BridgeError(f"The receiver closed the connection{': ' + str(exc) if exc else '.'}")
            await asyncio.sleep(POLL_S)
        if self.error:
            raise BridgeError(self.error)
