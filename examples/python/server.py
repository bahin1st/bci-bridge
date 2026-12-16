"""A small website that receives live EEG from BCI Bridge and draws it.

    pip install websockets numpy
    python server.py                  # then open http://localhost:8080

Press "Start session" on the page, copy the link into BCI Bridge and press Connect. How it fits together:

    page (../index.html)  --/view-->           this server: one session per open page; closing the page ends it
    BCI Bridge            --/bridge/<token>--> this server: one-time link; every block goes to on_eeg() and to the page

Put your own processing in on_eeg() and on_marker(), just below. The protocol is described in docs/PROTOCOL.md.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import secrets
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from websockets.asyncio.server import ServerConnection, broadcast, serve
from websockets.exceptions import ConnectionClosed

# ---------------------------------------------------------------- your processing

SFREQ = None                    # rate to ask for: None (500 Hz), a number such as 250, or "native" (the amplifier's own)


def on_eeg(session: Session, eeg: np.ndarray, t: float | None) -> dict | None:
    """Called for every block, about 10 times per second. Filter it, save it, or run your model on it here.

    eeg:     samples x channels, in session.units; the columns are session.channels, the rate is session.sfreq
    t:       LSL time of the first sample in seconds (sample i: t + i / session.sfreq), or None if not available
    session: use session.state to keep things between blocks, such as filter states
    Returns: values to show on the page as {name: text}, or None. Keep this fast (well under 100 ms), or run slow
             work in a thread: the server does nothing else meanwhile.
    """
    level = np.median((eeg - eeg.mean(axis=0)).std(axis=0))          # example: the signal level of a typical channel
    return {"Signal level": f"{level:.1f} {session.units}"}


def on_marker(session: Session, value, t: float) -> None:
    """Called for every event marker, such as "stimulus"; t is its LSL time, on the same clock as the EEG."""


# ---------------------------------------------------------------- the server

PROTOCOL_VERSION = 1
HEADER = struct.Struct("<IHH")          # sequence number, samples, channels (little endian)
HEADER_T = struct.Struct("<IHHd")       # the same + LSL time of the block's first sample (with timestamps on)

LIFETIME_S = 20 * 60                    # a session, and its link, ends after this long
MAX_SESSIONS = 20                       # pages with a session at the same time
MAX_CHANNELS = 512
PAGE = Path(__file__).parents[1] / "index.html"          # the page, shared with the JavaScript server


@dataclass
class Session:
    page: ServerConnection                      # the browser page that started the session
    expires: float                              # time.monotonic() at which it ends
    bridge: ServerConnection | None = None      # BCI Bridge, once it has used the link
    channels: list[str] = field(default_factory=list)
    sfreq: float = 0.0
    units: str = ""
    state: dict = field(default_factory=dict)   # free for your processing

    def tell_page(self, message: dict | bytes) -> None:
        """Send to the page without waiting for it, so a slow browser can't hold up the EEG."""
        broadcast([self.page], message if isinstance(message, bytes) else json.dumps(message))


sessions: dict[str, Session] = {}               # token -> session


async def handle_page(ws: ServerConnection) -> None:
    """A page pressed "Start session": give it a token, and keep the session until the page closes or time is up."""
    if len(sessions) >= MAX_SESSIONS:
        await ws.send(json.dumps({"type": "ended", "message": "All sessions are in use. Please try again later."}))
        return
    token = secrets.token_urlsafe(16)           # 128 random bits: the link can't be guessed
    session = sessions[token] = Session(page=ws, expires=time.monotonic() + LIFETIME_S)
    try:
        await ws.send(json.dumps({"type": "session", "token": token, "expires_in": LIFETIME_S}))
        await asyncio.wait_for(ws.wait_closed(), LIFETIME_S)
    except asyncio.TimeoutError:
        session.tell_page({"type": "ended", "message": "The session reached its time limit."})
    except ConnectionClosed:
        pass
    finally:
        del sessions[token]
        if session.bridge:
            await refuse(session.bridge, "The session has ended on the website.")


async def handle_bridge(ws: ServerConnection, token: str) -> None:
    """BCI Bridge connected with a session link: agree on the stream, then receive it."""
    session = sessions.get(token)
    if session is None or session.bridge:
        await refuse(ws, "This link is unknown, expired or already used. Start a new session on the website.")
        return
    session.bridge = ws                         # one-time: the link can't be used again
    reason = "BCI Bridge disconnected."
    try:
        header = await agree(ws, session)
        async for message in ws:
            if isinstance(message, bytes):
                receive_block(session, header, message)
            else:
                receive_text(session, json.loads(message))
    except ConnectionClosed:
        pass                                    # BCI Bridge stopped, or the network dropped
    except (BadStream, asyncio.TimeoutError) as exc:
        reason = str(exc) or "BCI Bridge did not describe its stream."
        await refuse(ws, reason)
    finally:
        session.tell_page({"type": "ended", "message": reason})
        await session.page.close()


class BadStream(Exception):
    """The stream doesn't follow the protocol, or this server can't use it; the message says why."""


async def agree(ws: ServerConnection, session: Session) -> struct.Struct:
    """Read BCI Bridge's hello and answer ready. Returns the layout of the block headers."""
    hello = json.loads(await asyncio.wait_for(ws.recv(), 10))
    if hello.get("type") != "hello" or hello.get("version") != PROTOCOL_VERSION:
        raise BadStream("Unsupported protocol version; please update BCI Bridge.")
    session.channels = [str(c) for c in hello["channels"]]
    if not 1 <= len(session.channels) <= MAX_CHANNELS:
        raise BadStream(f"This website accepts 1 to {MAX_CHANNELS} channels.")
    session.units = hello["units"]
    session.sfreq = float(hello["source_sfreq"] if SFREQ == "native" else SFREQ or hello["sfreq"])

    features = hello.get("features", [])                        # older versions of BCI Bridge have none
    extras = {f: True for f in ("timestamps", "markers") if f in features}
    ready = {"type": "ready", "message": f"Connected: receiving {len(session.channels)} channels.",
             "expires_in": round(session.expires - time.monotonic()), **extras}
    if SFREQ is not None:
        ready["sfreq"] = SFREQ
    await ws.send(json.dumps(ready))

    timed = "timestamps" in extras
    session.tell_page({"type": "started", "channels": session.channels, "sfreq": session.sfreq, "units": session.units,
                       "source": hello.get("source", ""), "timestamps": timed})
    return HEADER_T if timed else HEADER


def receive_block(session: Session, header: struct.Struct, message: bytes) -> None:
    if len(message) < header.size:
        raise BadStream("Received a damaged block.")
    _, n, k, *t = header.unpack_from(message)
    if k != len(session.channels) or len(message) != header.size + 4 * n * k:
        raise BadStream("Received a damaged block.")
    eeg = np.frombuffer(message, dtype="<f4", offset=header.size).reshape(n, k)
    session.tell_page(message)                                  # the page reads the same format
    values = on_eeg(session, eeg, t[0] if t and np.isfinite(t[0]) else None)
    if values:
        session.tell_page({"type": "values", "values": values})


def receive_text(session: Session, message: dict) -> None:
    if message.get("type") == "marker":
        on_marker(session, message["value"], message["time"])
        session.tell_page(message)


async def refuse(ws: ServerConnection, message: str) -> None:
    """Tell BCI Bridge why (it shows the message to the researcher) and disconnect it."""
    with contextlib.suppress(ConnectionClosed):
        await ws.send(json.dumps({"type": "error", "message": message}))
    await ws.close(code=4000)


def serve_page(ws: ServerConnection, request):
    """Plain web requests: the page itself. WebSocket connections (None) go on to handle()."""
    path = request.path.split("?")[0]
    if path.endswith("/"):
        response = ws.respond(200, PAGE.read_text(encoding="utf-8"))
        del response.headers["Content-Type"]
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        return response
    if not path.endswith("/view") and "/bridge/" not in path:
        return ws.respond(404, "Not found\n")
    return None


async def handle(ws: ServerConnection) -> None:
    path = ws.request.path.split("?")[0]
    if path.endswith("/view"):
        await handle_page(ws)
    else:
        await handle_bridge(ws, path.rsplit("/", 1)[-1])


def start(host: str, port: int):
    """The server, to use as `async with start(host, port):`. EEG hardly compresses, so compression is off."""
    return serve(handle, host, port, process_request=serve_page, compression=None, max_size=2**22)


async def main() -> None:
    parser = argparse.ArgumentParser(description="A website that receives live EEG from BCI Bridge.")
    parser.add_argument("--host", default="localhost", help="0.0.0.0 to accept other computers (default: this one only)")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    # Browsers open spare connections and drop them unused; don't report those as errors.
    logging.getLogger("websockets.server").addFilter(lambda record: record.getMessage() != "opening handshake failed")
    async with start(args.host, args.port):
        print(f"Open http://localhost:{args.port} in your browser. Ctrl+C stops the server.", flush=True)
        await asyncio.get_running_loop().create_future()        # run until Ctrl+C


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        raise SystemExit(f"Could not start the server: {exc}\nIf the port is in use, choose another one: --port 8081")
