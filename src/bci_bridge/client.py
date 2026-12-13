"""Streams EEG from a source to a live session on the website (protocol version 1)."""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from typing import Callable
from urllib.parse import urlsplit

import numpy as np

from . import __version__
from .dsp import TARGET_SFREQ, Framer, StreamResampler, guess_scale, unit_scale

PROTOCOL_VERSION = 1
POLL_S = 0.02                    # how often the source is read
STALL_WARN_S = 3.0               # warn if the amplifier sends nothing for this long


class BridgeError(RuntimeError):
    """Something the user needs to fix; the message says what."""


def websocket_url(link: str) -> str:
    """https://site/live/<code>/  ->  wss://site/ws/live/<code>/source/"""
    link = link.strip()
    parts = urlsplit(link if "://" in link else "https://" + link)
    segments = [p for p in parts.path.split("/") if p]
    if len(segments) < 2 or segments[-2] != "live" or not parts.netloc:
        if parts.query.startswith("live="):                   # the viewer page link also works
            code = parts.query.split("=", 1)[1].split("&")[0]
        else:
            raise BridgeError("That doesn't look like a session link. It should look like https://<site>/live/<code>/")
    else:
        code = segments[-1]
    scheme = "ws" if parts.scheme == "http" else "wss"
    return f"{scheme}://{parts.netloc}/ws/live/{code}/source/"


def resolve_scale(units: list[str], override: str | None, first: np.ndarray | None) -> tuple[float, str]:
    """Factor to microvolts, and how it was decided (shown to the user)."""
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
    if first is not None and len(first):
        f = guess_scale(first)
        return f, "guessed from the signal size (" + ("volts" if f == 1e6 else "microvolts") + ")"
    return 1.0, "assumed microvolts"


class Streamer:
    """Connects a source (an object with .channels, .units, .sfreq and .read()) to a session link."""

    def __init__(self, link: str, source, units: str | None = "auto", channel_names: list[str] | None = None,
                 on_event: Callable[[str, str], None] = lambda kind, msg: None):
        self.url = websocket_url(link)
        self.source = source
        self.units = units
        self.names = channel_names or list(source.channels)
        if len(self.names) != len(source.channels):
            raise BridgeError(f"you gave {len(self.names)} channel names but the stream has {len(source.channels)} channels")
        self.on_event = on_event
        self.stop_event = asyncio.Event()
        self.seconds_sent = 0.0
        self.error: str | None = None          # set when the website reports a problem

    def stop(self) -> None:
        self.stop_event.set()

    async def run(self) -> None:
        import websockets
        emit = self.on_event
        emit("info", f"Connecting to {self.url.split('/ws/')[0]} ...")
        try:
            ws = await websockets.connect(self.url, max_size=2**20, ping_interval=20, ping_timeout=20,
                                          open_timeout=15, user_agent_header=f"bci-bridge/{__version__}")
        except Exception as exc:                        # noqa: BLE001 (network errors come in many types)
            raise BridgeError(f"Could not reach the website: {exc}") from None
        async with ws:
            await ws.send(json.dumps({"type": "hello", "version": PROTOCOL_VERSION, "channels": self.names,
                                      "sfreq": TARGET_SFREQ, "source_sfreq": self.source.sfreq, "units": "uV",
                                      "source": getattr(self.source, "name", "LSL stream"),
                                      "bridge": __version__}))
            reply = await self._next_message(ws, timeout=20)
            if reply.get("type") == "error":
                raise BridgeError(reply["message"])
            if reply.get("type") != "ready":
                raise BridgeError(f"unexpected reply from the website: {reply}")
            present, missing = reply["present"], reply["missing"]
            emit("ready", f"Connected. {len(present)} of 32 electrodes found" +
                 (f"; {len(missing)} will be estimated ({', '.join(missing)})." if missing else "."))
            emit("info", f"Session time left: {reply['expires_in'] // 60} min. The first {reply['calibration_s']} s "
                         "calibrate the signal: the participant should sit still and relax.")
            receiver = asyncio.create_task(self._receive(ws))
            try:
                await self._send_loop(ws, receiver)
            finally:
                receiver.cancel()

    async def _next_message(self, ws, timeout: float) -> dict:
        try:
            return json.loads(await asyncio.wait_for(ws.recv(), timeout))
        except asyncio.TimeoutError:
            raise BridgeError("The website didn't answer.") from None
        except Exception as exc:                        # noqa: BLE001
            raise BridgeError(f"The connection closed: {exc}") from None

    async def _receive(self, ws) -> None:
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("type") == "error":
                self.error = msg["message"]
                self.stop_event.set()
                return
            if msg.get("type") == "status":
                self.on_event("status", msg.get("message", ""))

    async def _send_loop(self, ws, receiver) -> None:
        resampler = framer = None
        scale = None
        last_data = time.monotonic()
        warned = False
        while not self.stop_event.is_set():
            chunk = await asyncio.to_thread(self.source.read)
            if len(chunk):
                last_data, warned = time.monotonic(), False
                if scale is None:
                    scale, how = resolve_scale(self.source.units, self.units, chunk)
                    self.on_event("info", f"Units: {how}; sending microvolts.")
                    resampler = StreamResampler(self.source.sfreq, chunk.shape[1])
                    framer = Framer(chunk.shape[1])
                    if self.source.sfreq != TARGET_SFREQ:
                        self.on_event("info", f"Resampling {self.source.sfreq:g} Hz to {TARGET_SFREQ} Hz.")
                for frame in framer.push(resampler.push(chunk * scale)):
                    await ws.send(frame)
                    self.seconds_sent += 0.1
            elif not warned and time.monotonic() - last_data > STALL_WARN_S:
                self.on_event("warn", "No data from the amplifier for a few seconds. Is it still streaming?")
                warned = True
            if receiver.done() and self.error is None:
                exc = receiver.exception() if not receiver.cancelled() else None
                raise BridgeError(f"The website closed the connection{': ' + str(exc) if exc else '.'}")
            await asyncio.sleep(POLL_S)
        if self.error:
            raise BridgeError(self.error)
