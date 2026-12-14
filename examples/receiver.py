"""A minimal BCI Bridge receiver: creates one-time session links and receives live EEG.

    pip install websockets numpy
    python receiver.py                           # prints a link such as ws://127.0.0.1:8765/bridge/3f9a...
    python receiver.py --sfreq native --save eeg.csv
    python receiver.py --timestamps --save eeg.csv  # also receive the LSL time of every sample
    python receiver.py --timestamps --markers       # and event markers (stimulus shown, ...) on the same clock

Paste the printed link into BCI Bridge and press Connect. Each block of EEG (about 100 ms) is passed to on_eeg(),
with the LSL time of its first sample when timestamps are on; each event marker is passed to on_marker().
Put your own processing there. The protocol is described in docs/PROTOCOL.md.

On a public server, run this behind HTTPS (for example Nginx with a certificate) and give out wss:// links.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import struct
import time
from dataclasses import dataclass, field

import numpy as np
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

PROTOCOL_VERSION = 1
HEADER = struct.Struct("<IHH")          # sequence number, samples, channels (little endian)
HEADER_T = struct.Struct("<IHHd")       # the same + LSL time of the block's first sample (with timestamps on)


@dataclass
class Session:
    token: str
    expires: float
    used: bool = False


@dataclass
class Receiver:
    """Hands out one-time links and accepts one BCI Bridge connection per link."""
    host: str = "127.0.0.1"
    port: int = 8765
    sfreq: float | str | None = None    # None: 500 Hz (the default); a number; or "native"
    timestamps: bool = False            # ask for the LSL time of every block (BCI Bridge 1.2 and newer)
    markers: bool = False               # ask for event markers, if the researcher picked a marker stream (1.2+)
    lifetime_s: float = 1200
    sessions: dict[str, Session] = field(default_factory=dict)

    def new_link(self) -> str:
        token = secrets.token_urlsafe(16)                 # 128 random bits: the link can't be guessed
        self.sessions[token] = Session(token, time.monotonic() + self.lifetime_s)
        return f"ws://{self.host}:{self.port}/bridge/{token}"

    def on_eeg(self, eeg: np.ndarray, channels: list[str], sfreq: float, seq: int, t: float | None = None) -> None:
        """Called for every block: eeg is (samples x channels) in microvolts; t is the LSL time of its first sample
        (seconds, None without timestamps). Sample i of the block was recorded at t + i / sfreq."""

    def on_marker(self, value, t: float) -> None:
        """Called for every event marker: its value (e.g. "stimulus") and LSL time, on the same clock as the EEG."""

    def on_end(self) -> None:
        """Called when the bridge disconnects."""

    async def handle(self, ws) -> None:
        token = ws.request.path.rstrip("/").rsplit("/", 1)[-1]
        session = self.sessions.get(token)
        if session is None or session.used or time.monotonic() > session.expires:
            await self._refuse(ws, "This link is unknown, expired or already used.")
            return
        session.used = True                               # one-time: a link can't be used twice

        hello = json.loads(await ws.recv())
        if hello.get("type") != "hello" or hello.get("version") != PROTOCOL_VERSION:
            await self._refuse(ws, "Unsupported protocol version; please update BCI Bridge.")
            return
        channels = hello["channels"]
        ready = {"type": "ready", "message": f"Connected: receiving {len(channels)} channels."}
        if self.sfreq is not None:
            ready["sfreq"] = self.sfreq
        timed = self.timestamps and "timestamps" in hello.get("features", [])    # older bridges can't
        if timed:
            ready["timestamps"] = True
        if self.markers and "markers" in hello.get("features", []):
            ready["markers"] = True
        await ws.send(json.dumps(ready))
        header = HEADER_T if timed else HEADER
        rate = hello["source_sfreq"] if self.sfreq == "native" else (self.sfreq or hello["sfreq"])

        try:
            async for message in ws:
                if isinstance(message, bytes):
                    seq, n, k, *t = header.unpack_from(message)
                    eeg = np.frombuffer(message, dtype="<f4", offset=header.size).reshape(n, k)
                    self.on_eeg(eeg, channels, rate, seq, t[0] if t else None)
                else:
                    msg = json.loads(message)
                    if msg.get("type") == "marker":
                        self.on_marker(msg["value"], msg["time"])
                if time.monotonic() > session.expires:
                    await self._refuse(ws, "The session reached its time limit.")
                    break
        except ConnectionClosed:
            pass                                          # the bridge stopped or the network dropped
        finally:
            self.on_end()

    @staticmethod
    async def _refuse(ws, message: str) -> None:
        await ws.send(json.dumps({"type": "error", "message": message}))
        await ws.close(code=4000)


class PrintingReceiver(Receiver):
    """The example's processing: a line per second, and optionally every sample written to a CSV file."""

    def __init__(self, save: str | None = None, **kwargs):
        super().__init__(**kwargs)
        self.save = save
        self.samples = 0
        self.last_report = time.monotonic()
        self.file = None
        self.marker_file = None

    def on_marker(self, value, t):
        print(f"marker {value!r} at LSL time {t:.3f}", flush=True)
        if self.save:
            if self.marker_file is None:
                self.marker_file = open(self.save.removesuffix(".csv") + "_markers.csv", "w", encoding="utf-8")
                self.marker_file.write("lsl_time,value\n")
            self.marker_file.write(f"{t:.6f},{json.dumps(value)}\n")

    def on_eeg(self, eeg, channels, sfreq, seq, t=None):
        if self.save and self.file is None:
            self.file = open(self.save, "w", encoding="utf-8")
            self.file.write(",".join((["lsl_time"] if t is not None else []) + channels) + "\n")
        if self.file:
            rows = eeg if t is None else np.column_stack([t + np.arange(len(eeg)) / sfreq, eeg])
            np.savetxt(self.file, rows, delimiter=",", fmt=(["%.6f"] if t is not None else []) + ["%.3f"] * eeg.shape[1])
        self.samples += len(eeg)
        if time.monotonic() - self.last_report >= 1:
            self.last_report = time.monotonic()
            at = f", LSL time {t:.3f}" if t is not None else ""
            print(f"block {seq:6d}: {self.samples / sfreq:7.1f} s received at {sfreq:g} Hz, "
                  f"{len(channels)} channels, mean |EEG| {np.abs(eeg).mean():.1f} uV{at}", flush=True)

    def on_end(self):
        for f in (self.file, self.marker_file):
            if f:
                f.close()
        self.file = self.marker_file = None
        print("BCI Bridge disconnected.", flush=True)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Receive live EEG from BCI Bridge.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--sfreq", default=None, help="sampling rate to receive: a number, or 'native' (default 500)")
    parser.add_argument("--save", help="write the received EEG to this CSV file")
    parser.add_argument("--timestamps", action="store_true", help="also receive the LSL time of every sample")
    parser.add_argument("--markers", action="store_true", help="also receive event markers (saved to *_markers.csv)")
    args = parser.parse_args()
    sfreq = args.sfreq if args.sfreq in (None, "native") else float(args.sfreq)

    receiver = PrintingReceiver(save=args.save, host=args.host, port=args.port, sfreq=sfreq, timestamps=args.timestamps,
                                markers=args.markers)
    async with serve(receiver.handle, args.host, args.port, max_size=2**22):
        print("Paste this link into BCI Bridge:\n\n   ", receiver.new_link(), "\n", flush=True)
        await asyncio.get_running_loop().create_future()      # run until Ctrl+C


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
