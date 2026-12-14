"""The BCI Bridge window.

Three tabs:
  Stream  pick the EEG stream (and optional marker stream), paste the session link, press Connect
  Help    the steps, and what to do when something doesn't work
  About   version, links, licence and how to cite

Streaming runs on a background thread with its own asyncio loop. That thread never touches the window: it puts
(kind, message) events on a queue, and poll() shows them from the Tk thread every 100 ms.
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__
from .client import BridgeError, Streamer
from .simulate import STANDARD_32, SimulatedAmplifier, synthetic
from .sources import LSLMarkerSource, LSLSource, is_marker_stream, list_streams

UNITS = {"Automatic": "auto", "Microvolts (µV)": "uV", "Millivolts (mV)": "mV", "Volts (V)": "V"}

REPOSITORY = "https://github.com/bahin1st/bci-bridge"
LINKS = {                                            # shown on the About tab, opened in the default browser
    "Source code": REPOSITORY,
    "Developer docs: receive the data on your own website": f"{REPOSITORY}/blob/main/docs/PROTOCOL.md",
    "Report a problem or ask a question": f"{REPOSITORY}/issues",
    "BCI Bridge in the Microsoft Store": "https://apps.microsoft.com/detail/9PNK2GJBK35T",
}
CITATION = (f"Bahin, N. A. (2026). BCI Bridge: streaming EEG from any LSL amplifier to web applications "
            f"(Version {__version__}) [Computer software]. {REPOSITORY}")

# The Help tab: (heading, paragraphs). Paragraphs are single strings so the window can wrap them at any width.
HELP = [
    ("Streaming in four steps", [
        "1. Start your amplifier software and turn on its Lab Streaming Layer (LSL) output.",
        "2. In the Stream tab, click Refresh and choose the EEG stream.",
        "3. Paste the session link the receiving website gives you (it starts with wss://, or https://.../live/...).",
        "4. Click Connect. The status line and the numbers under it show what is being sent.",
        "If the website works with event markers (for example from PsychoPy or OpenSesame), also choose the marker "
        "stream under \"Markers (optional)\". Each event is then sent with its exact time.",
    ]),
    ("Trying it without an amplifier", [
        "Click \"Start simulated amplifier\", then Refresh. A simulated EEG stream, and a marker stream that sends "
        "\"stimulus\" every 2 seconds, appear in the lists. Their signal is synthetic: use it to test the connection, "
        "not your analysis.",
    ]),
    ("If something doesn't work", [
        "No stream in the list: check that the amplifier software's LSL output is on, then Refresh. Streams from "
        "other computers need both computers on the same network.",
        "\"Could not reach ...\": check the link and your internet connection. Session links usually work only once "
        "and expire after a while: ask the website for a new one.",
        "Wrong signal size: set Units to what your amplifier sends (microvolts, millivolts or volts) and connect again.",
        "\"Not encrypted\" warning: the link starts with ws:// instead of wss://, so the EEG travels unprotected. Only "
        "use such links on your own computer or lab network.",
        "Still stuck: click \"Copy log\" in the Stream tab and paste it into a report on GitHub (see the About tab).",
    ]),
    ("Privacy", [
        "BCI Bridge sends the stream you choose only to the link you paste, only while connected. It has no accounts "
        "and no tracking. What happens to the data afterwards is decided by the receiving website.",
    ]),
]


class BridgeWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()     # (kind, message) from any thread, shown by poll()
        self.streams = []                            # EEG streams in the list (marker streams are kept apart)
        self.marker_streams = []
        self.streamer: Streamer | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sim: SimulatedAmplifier | None = None

        root.title(f"BCI Bridge {__version__}")
        root.minsize(660, 520)
        self.icons = self._load_icons()

        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=8, pady=8)
        tabs.add(self._build_stream_tab(tabs), text="Stream")
        tabs.add(self._build_help_tab(tabs), text="Help")
        tabs.add(self._build_about_tab(tabs), text="About")

        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.poll)
        root.after(200, self.refresh)

    def _load_icons(self) -> dict[int, tk.PhotoImage]:
        """The app icon in two sizes, for the window corner and the About tab."""
        assets = Path(__file__).with_name("assets")
        try:
            icons = {s: tk.PhotoImage(file=str(assets / f"icon-{s}.png")) for s in (64, 32)}
            self.root.iconphoto(True, icons[64], icons[32])
            return icons
        except tk.TclError:
            return {}                                # no icon is not a reason to fail

    # Stream tab

    def _build_stream_tab(self, parent) -> ttk.Frame:
        frm = ttk.Frame(parent, padding=14)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="Stream live EEG from your amplifier to the website or application that receives it.",
                  wraplength=600).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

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
        self.stats = ttk.Label(frm, text="", foreground="#444")     # live numbers while streaming
        self.stats.grid(row=9, column=0, columnspan=3, sticky="w", pady=(2, 0))

        self.log = ScrolledText(frm, height=10, state="disabled", wrap="word", font=("Consolas", 9))
        self.log.grid(row=10, column=0, columnspan=3, sticky="nsew", pady=(6, 0))
        frm.rowconfigure(10, weight=1)
        ttk.Button(frm, text="Copy log", command=self.copy_log).grid(row=11, column=2, sticky="e", pady=(6, 0))
        return frm

    # Help tab

    def _build_help_tab(self, parent) -> ttk.Frame:
        frm = ttk.Frame(parent, padding=14)
        text = ScrolledText(frm, wrap="word", relief="flat", font=("Segoe UI", 10), padx=6, pady=6)
        text.tag_configure("heading", font=tkfont.Font(family="Segoe UI", size=11, weight="bold"),
                           spacing1=10, spacing3=4)
        text.tag_configure("paragraph", spacing3=6)
        for heading, paragraphs in HELP:
            text.insert("end", heading + "\n", "heading")
            for paragraph in paragraphs:
                text.insert("end", paragraph + "\n", "paragraph")
        text.configure(state="disabled")                 # read-only, but the text can still be selected and copied
        text.pack(fill="both", expand=True)
        return frm

    # About tab

    def _build_about_tab(self, parent) -> ttk.Frame:
        frm = ttk.Frame(parent, padding=18)
        frm.columnconfigure(1, weight=1)

        if 64 in self.icons:
            ttk.Label(frm, image=self.icons[64]).grid(row=0, column=0, rowspan=2, sticky="nw", padx=(0, 14))
        ttk.Label(frm, text="BCI Bridge", font=("Segoe UI", 16, "bold")).grid(row=0, column=1, sticky="w")
        ttk.Label(frm, text=f"Version {__version__}", foreground="#666").grid(row=1, column=1, sticky="nw")

        ttk.Label(frm, wraplength=560, justify="left", text=(
            "Streams live EEG from any amplifier with Lab Streaming Layer (LSL) output to a website or application, "
            "in real time. Event markers and exact timestamps can be sent along on the same clock.")
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(14, 10))

        link_font = tkfont.Font(family="Segoe UI", size=10, underline=True)
        for row, (label, url) in enumerate(LINKS.items(), start=3):
            link = ttk.Label(frm, text=label, foreground="#1b64be", cursor="hand2", font=link_font)
            link.grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
            link.bind("<Button-1>", lambda _event, u=url: webbrowser.open(u))

        ttk.Label(frm, wraplength=560, justify="left", foreground="#444", text=(
            "© 2026 Nesar Ahmad Bahin. Free and open source under the GNU General Public License v3.0 or later. "
            "For research and education; not a medical device.")
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(14, 10))

        ttk.Label(frm, text="How to cite", font=("Segoe UI", 10, "bold")).grid(row=9, column=0, columnspan=2, sticky="w")
        ttk.Label(frm, text=CITATION, wraplength=560, justify="left").grid(row=10, column=0, columnspan=2, sticky="w")
        ttk.Button(frm, text="Copy citation", command=lambda: self._copy(CITATION, "Citation copied.")
                   ).grid(row=11, column=0, columnspan=2, sticky="w", pady=(6, 0))
        return frm

    # Events from the streaming thread, live numbers, clipboard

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
            self.stats.configure(text=self._stats_text(self.streamer))
            self.root.title(f"BCI Bridge – streaming ({self.streamer.seconds_sent:.0f} s sent)")
        self.root.after(100, self.poll)

    @staticmethod
    def _stats_text(s: Streamer) -> str:
        """One line of live numbers, e.g. '84 s of EEG sent · 32 channels at 500 Hz · timestamps on · 12 markers'."""
        parts = [f"{s.seconds_sent:.0f} s of EEG sent", f"{len(s.names)} channels at {s.sfreq:g} Hz"]
        if s.timestamps:
            parts.append("timestamps on")
        if s.send_markers:
            parts.append(f"{s.markers_sent} markers")
        return " · ".join(parts)

    def copy_log(self) -> None:
        self._copy(self.log.get("1.0", "end").strip(), "Log copied: paste it into a problem report.")

    def _copy(self, text: str, confirmation: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.say("info", confirmation)

    # Stream lists and the simulator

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
            self.stats.configure(text="")
            self.root.title(f"BCI Bridge {__version__}")

    # Streaming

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
        """The streaming thread: runs one connection until it ends, then reports back through the event queue."""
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
