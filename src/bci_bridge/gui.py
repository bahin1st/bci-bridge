"""The BCI Bridge window: pick the EEG stream, paste the session link, press Connect."""

from __future__ import annotations

import asyncio
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__
from .client import BridgeError, Streamer
from .simulate import STANDARD_32, SimulatedAmplifier, synthetic
from .sources import LSLMarkerSource, LSLSource, is_marker_stream, list_streams

UNITS = {"Automatic": "auto", "Microvolts (µV)": "uV", "Millivolts (mV)": "mV", "Volts (V)": "V"}


class BridgeWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.streams = []
        self.marker_streams = []
        self.streamer: Streamer | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sim: SimulatedAmplifier | None = None

        root.title(f"BCI Bridge {__version__}")
        root.minsize(620, 460)
        assets = Path(__file__).with_name("assets")
        try:
            self.icons = [tk.PhotoImage(file=str(assets / f"icon-{s}.png")) for s in (64, 32)]
            root.iconphoto(True, *self.icons)
        except tk.TclError:
            pass                                    # no icon is not a reason to fail
        frm = ttk.Frame(root, padding=14)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="Stream live EEG from your amplifier to the website or application that receives it.",
                  wraplength=580).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        ttk.Label(frm, text="1. EEG stream (LSL)").grid(row=1, column=0, sticky="w")
        self.stream_box = ttk.Combobox(frm, state="readonly")
        self.stream_box.grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(frm, text="Refresh", command=self.refresh).grid(row=1, column=2, sticky="ew")
        self.sim_btn = ttk.Button(frm, text="Start simulated amplifier (test without hardware)", command=self.toggle_sim)
        self.sim_btn.grid(row=2, column=1, sticky="w", padx=6, pady=(4, 8))

        ttk.Label(frm, text="2. Session link").grid(row=3, column=0, sticky="w")
        self.link = ttk.Entry(frm)
        self.link.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(6, 0))
        ttk.Label(frm, text="The one-time link the receiving website gives you (wss://... or https://.../live/...).",
                  foreground="#666").grid(row=4, column=1, columnspan=2, sticky="w", padx=6, pady=(2, 8))

        ttk.Label(frm, text="Markers (optional)").grid(row=5, column=0, sticky="w")
        self.marker_box = ttk.Combobox(frm, state="readonly", values=["None"])
        self.marker_box.current(0)
        self.marker_box.grid(row=5, column=1, sticky="ew", padx=6)

        ttk.Label(frm, text="Units").grid(row=6, column=0, sticky="w", pady=(6, 0))
        self.units = ttk.Combobox(frm, state="readonly", values=list(UNITS), width=18)
        self.units.current(0)
        self.units.grid(row=6, column=1, sticky="w", padx=6, pady=(6, 0))

        self.connect_btn = ttk.Button(frm, text="Connect", command=self.toggle_connect)
        self.connect_btn.grid(row=7, column=0, columnspan=3, sticky="ew", pady=10)

        self.status = ttk.Label(frm, text="Not connected.", font=("Segoe UI", 10, "bold"))
        self.status.grid(row=8, column=0, columnspan=3, sticky="w")
        self.log = ScrolledText(frm, height=12, state="disabled", wrap="word", font=("Consolas", 9))
        self.log.grid(row=9, column=0, columnspan=3, sticky="nsew", pady=(6, 0))
        frm.rowconfigure(9, weight=1)

        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.poll)
        root.after(200, self.refresh)

    # ---------------------------------------------------------------- helpers
    def say(self, kind: str, msg: str) -> None:
        self.events.put((kind, msg))            # thread-safe; shown by poll()

    def poll(self) -> None:
        while not self.events.empty():
            kind, msg = self.events.get()
            if kind == "streams":
                self._show_streams(msg)
                continue
            if kind == "done":
                self._set_connected(False)
                continue
            self.log.configure(state="normal")
            self.log.insert("end", f"[{time.strftime('%H:%M:%S')}] {msg}\n")
            self.log.see("end")
            self.log.configure(state="disabled")
            if kind in ("ready", "status", "error", "warn"):
                self.status.configure(text=msg if len(msg) < 90 else msg[:87] + "…",
                                      foreground={"error": "#b00020", "warn": "#a15c00"}.get(kind, "#0a6b2e"))
        if self.streamer is not None:
            self.root.title(f"BCI Bridge – streaming ({self.streamer.seconds_sent:.0f} s sent)")
        self.root.after(100, self.poll)

    def refresh(self) -> None:
        self.stream_box.set("Searching…")
        threading.Thread(target=lambda: self.say("streams", list_streams(1.5)), daemon=True).start()

    def _show_streams(self, streams) -> None:
        self.streams = [s for s in streams if not is_marker_stream(s)]
        self.marker_streams = [s for s in streams if is_marker_stream(s)]
        self.stream_box.configure(values=[s.label for s in self.streams])
        if self.streams:
            self.stream_box.current(0)
        else:
            self.stream_box.set("No stream found: enable LSL in your amplifier software, then Refresh")
        self.marker_box.configure(values=["None"] + [s.label for s in self.marker_streams])
        self.marker_box.current(0)

    def toggle_sim(self) -> None:
        if self.sim:
            self.sim.stop()
            self.sim = None
            self.sim_btn.configure(text="Start simulated amplifier (test without hardware)")
            self.say("info", "Simulated amplifier stopped.")
        else:
            self.sim = SimulatedAmplifier(synthetic(), STANDARD_32, 500.0).start()
            self.sim_btn.configure(text="Stop simulated amplifier")
            self.say("info", "Simulated amplifier started (synthetic EEG, 32 channels, and a marker stream). "
                             "Both appear in the lists.")
        self.root.after(600, self.refresh)

    def _set_connected(self, on: bool) -> None:
        self.connect_btn.configure(text="Disconnect" if on else "Connect")
        if not on:
            self.streamer = None
            self.root.title(f"BCI Bridge {__version__}")

    # ---------------------------------------------------------------- streaming
    def toggle_connect(self) -> None:
        if self.streamer is not None:
            if self.loop:
                self.loop.call_soon_threadsafe(self.streamer.stop)
            return
        idx = self.stream_box.current()
        if idx < 0 or idx >= len(self.streams):
            self.say("error", "Choose an EEG stream first.")
            return
        link = self.link.get().strip()
        if not link:
            self.say("error", "Paste the session link from the website.")
            return
        desc = self.streams[idx]
        marker_idx = self.marker_box.current()                  # 0 is "None"
        try:
            source = LSLSource(desc)
            markers = LSLMarkerSource(self.marker_streams[marker_idx - 1]) if marker_idx > 0 else None
            self.streamer = Streamer(link, source, units=UNITS[self.units.get()], on_event=self.say, markers=markers)
        except (BridgeError, ValueError) as exc:
            self.say("error", str(exc))
            self.streamer = None
            return
        self._set_connected(True)
        threading.Thread(target=self._run, args=(self.streamer, source, markers), daemon=True).start()

    def _run(self, streamer: Streamer, source: LSLSource, markers: LSLMarkerSource | None) -> None:
        async def main():
            self.loop = asyncio.get_running_loop()
            await streamer.run()
        try:
            asyncio.run(main())
            self.say("info", "Disconnected.")
        except BridgeError as exc:
            self.say("error", str(exc))
        except Exception as exc:                    # noqa: BLE001 (show anything unexpected instead of dying silently)
            self.say("error", f"Unexpected error: {exc!r}")
        finally:
            source.close()
            if markers is not None:
                markers.close()
            self.loop = None
            self.say("done", "")

    def close(self) -> None:
        if self.streamer is not None and self.loop:
            self.loop.call_soon_threadsafe(self.streamer.stop)
        if self.sim:
            self.sim.stop()
        self.root.destroy()


def run_gui() -> int:
    root = tk.Tk()
    BridgeWindow(root)
    root.mainloop()
    return 0
