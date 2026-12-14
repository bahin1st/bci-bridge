"""bci-bridge: stream live EEG from your amplifier to a website or application that receives it.

  bci-bridge                         open the window (same as double-clicking the app)
  bci-bridge list                    show the LSL streams on this network
  bci-bridge connect LINK            stream the EEG stream to the session link from the website
  bci-bridge connect LINK --simulate stream a simulated amplifier instead (test without hardware)
  bci-bridge connect LINK --markers  also forward event markers from an LSL marker stream
  bci-bridge simulate                only publish the simulated amplifier as an LSL stream
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from . import __version__
from .client import BridgeError, Streamer
from .simulate import MARKER_STREAM_NAME, STANDARD_32, STREAM_NAME, SimulatedAmplifier, load_recording, synthetic
from .sources import LSLMarkerSource, LSLSource, find_marker_stream, find_stream, list_streams


def _say(kind: str, msg: str) -> None:
    """Print a message; never let printing break the stream (no console, or a console without Unicode)."""
    if sys.stdout is None:                     # the window app started with arguments has no console
        return
    prefix = {"warn": "! ", "error": "ERROR: "}.get(kind, "")
    try:
        print(f"[{time.strftime('%H:%M:%S')}] {prefix}{msg}", flush=True)
    except (UnicodeEncodeError, OSError, ValueError):
        pass


def start_simulator(file: str | None, rate: float | None) -> SimulatedAmplifier:
    if file:
        eeg, channels, sfreq = load_recording(file, rate)
        _say("info", f"Simulated amplifier: replaying {file} ({len(channels)} ch, {sfreq:g} Hz) as LSL stream '{STREAM_NAME}'.")
    else:
        sfreq = rate or 500.0
        eeg, channels = synthetic(sfreq=sfreq), STANDARD_32
        _say("info", f"Simulated amplifier: synthetic EEG (32 ch, {sfreq:g} Hz) as LSL stream '{STREAM_NAME}'. "
                     "Use --file for a real recording.")
    return SimulatedAmplifier(eeg, channels, sfreq).start()


def cmd_list(args) -> int:
    streams = list_streams(args.wait)
    if not streams:
        print("No LSL streams found. Start your amplifier software and enable its LSL output.")
        return 1
    for s in streams:
        print(s.label)
    return 0


def cmd_simulate(args) -> int:
    sim = start_simulator(args.file, args.rate)
    _say("info", "Running. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        sim.stop()
    return 0


def cmd_connect(args) -> int:
    sim = start_simulator(args.file, args.rate) if args.simulate else None
    try:
        streams = list_streams(args.wait)
        desc = find_stream(streams, STREAM_NAME if sim else args.stream)
        source = LSLSource(desc)
        _say("info", f"EEG stream: {desc.label}")
        markers = None
        if args.markers is not None:                     # --markers, with or without a stream name
            marker_desc = find_marker_stream(streams, MARKER_STREAM_NAME if sim and not args.markers else args.markers)
            markers = LSLMarkerSource(marker_desc)
            _say("info", f"Marker stream: {marker_desc.label}")
        names = [c.strip() for c in args.channels.split(",")] if args.channels else None
        streamer = Streamer(args.link, source, units=args.units, channel_names=names, on_event=_say, markers=markers)

        async def main():
            task = asyncio.create_task(streamer.run())
            try:
                await task
            except asyncio.CancelledError:
                streamer.stop()
                raise

        asyncio.run(main())
        return 0
    except KeyboardInterrupt:
        _say("info", "Stopped.")
        return 0
    except (BridgeError, LookupError, ValueError) as exc:
        _say("error", str(exc))
        return 1
    finally:
        if sim:
            sim.stop()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")      # show unknown characters as '?' instead of failing
    if not argv:
        from .gui import run_gui
        return run_gui()
    p = argparse.ArgumentParser(prog="bci-bridge", description=__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"bci-bridge {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("list", help="show the LSL streams on this network")
    s.add_argument("--wait", type=float, default=2.0, help="seconds to search (default 2)")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("connect", help="stream EEG to a live-session link")
    s.add_argument("link", help="the session link from the receiving website: wss://... (or https://<site>/live/<code>/)")
    s.add_argument("--stream", help="name of the LSL stream (needed if there are several)")
    s.add_argument("--units", default="auto", help="units of the stream: auto (default), uV, mV or V")
    s.add_argument("--channels", help="comma-separated channel names, if the stream doesn't provide them")
    s.add_argument("--markers", nargs="?", const="", metavar="NAME",
                   help="also forward an LSL marker stream (its name, needed if there are several)")
    s.add_argument("--simulate", action="store_true", help="stream a simulated amplifier (no hardware needed)")
    s.add_argument("--file", help="with --simulate: replay this recording (.npz or .csv) instead of synthetic EEG")
    s.add_argument("--rate", type=float, help="with --simulate: sampling rate (synthetic EEG or a .csv file)")
    s.add_argument("--wait", type=float, default=2.0, help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_connect)

    s = sub.add_parser("simulate", help="publish a simulated amplifier as an LSL stream")
    s.add_argument("--file", help="replay this recording (.npz or .csv) instead of synthetic EEG")
    s.add_argument("--rate", type=float, help="sampling rate (synthetic EEG or a .csv file)")
    s.set_defaults(func=cmd_simulate)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
