<img src="branding/icon-512.png" alt="BCI Bridge icon" width="96" align="right">

# BCI Bridge

**Live EEG from your amplifier to the web.** BCI Bridge streams EEG from any amplifier that supports the Lab Streaming
Layer to a website or application, in real time, over an encrypted connection.

```
amplifier software ──LSL──► BCI Bridge (this app, on your computer) ══wss══► a website or application
```

A browser isn't allowed to read an amplifier, so this small app does it: it reads the amplifier's
**Lab Streaming Layer (LSL)** stream, converts it to microvolts at the rate the receiver asks for (500 Hz by default),
and sends it in 100 ms blocks to the one-time session link the receiving website gives you.

**Setup guide and documentation: <https://bahin1st.github.io/bci-bridge/>**

- **Researchers:** install the app, paste the link, press Connect ([Use](#use)).
- **Developers:** receive the data in your own website or application ([Receive the data yourself](#receive-the-data-yourself)).

The first application built on it is the Grasp-and-Lift BCI website, where a trained model and a robot arm react to a
participant's brain signals live.

## Install

- **Windows:** install **[BCI Bridge from the Microsoft Store](https://apps.microsoft.com/detail/9PNK2GJBK35T)** (free, by
  Nesar Ahmad Bahin). No Python needed, and the Store keeps it up to date.
- **Windows, without the Store:** download `BCI-Bridge.exe` from the [Releases](../../releases) page and double-click it.
  (This file isn't code-signed, so Windows may show "Windows protected your PC": click *More info → Run anyway*.)
- **Any system with Python 3.9+:** `pip install git+https://github.com/bahin1st/bci-bridge`, then run `bci-bridge`.

## Use

1. On the receiving website, start a session and copy its link (on the Grasp-and-Lift BCI website: **Use your own EEG →
   Stream live → Start a live session**).
2. Start your amplifier software with its **LSL output** turned on.
3. Open BCI Bridge, choose the EEG stream, paste the link and press **Connect**.
4. The app shows what the website reports (for example how many electrodes it found) while it streams.

The **Help** tab in the app repeats these steps and explains common problems; the **About** tab has the
version, links to the docs and the source code, and how to cite BCI Bridge.

Without the window:

```
bci-bridge list                                   # show the LSL streams on your network
bci-bridge connect wss://<site>/<path>/<token>     # stream the (only) EEG stream to a session link
bci-bridge connect <link> --stream "LiveAmp-0123" --units uV
bci-bridge connect <link> --simulate              # test without hardware (synthetic EEG)
bci-bridge connect <link> --markers               # also forward an LSL marker stream (events)
bci-bridge connect <link> --simulate --file rec.npz   # replay a recording (.npz: eeg, channels, sfreq; or .csv + --rate)
```

## What it sends, and what it doesn't

- Only the stream you choose, only to the session link you paste, only while you're connected.
- Channel names, the sampling rate, and the EEG samples. Nothing else from your computer.
- What happens to the EEG then is up to the receiving website: check its privacy information. (The Grasp-and-Lift BCI
  website keeps it in memory only while decoding it, stores nothing, and its links expire after 20 minutes.)

## Requirements on the stream

- Channel names in the LSL stream description (standard 10-20 / 10-10 names such as `C3`, `Cz`, `FC1`; old names
  T3/T4/T5/T6 are recognised). If your stream has none, give them with `--channels "Fp1,Fp2,..."`.
- A regular (nominal) sampling rate. It is resampled to the receiver's rate, with an anti-aliasing filter when needed.
- The receiving website may have its own requirements (the Grasp-and-Lift BCI website needs at least 16 of its 32
  positions and 250 Hz or more).
- Units: read from the stream if declared, otherwise guessed from the signal size; override with `--units`.

## Receive the data yourself

Any website or application can receive BCI Bridge streams. It needs a WebSocket endpoint and a way to hand out one-time
links. The full reference, with message formats, frame layout and decoding code in Python and JavaScript, is in
**[docs/PROTOCOL.md](docs/PROTOCOL.md)**.

The quickest start is the **[example website](examples)**: a page with a "Start session" button that creates the link
and draws the live EEG, with its server in Python or JavaScript. It runs on your computer in a few minutes, and the
simulated amplifier is enough to try it.

```
cd examples/python                    # or: cd examples/javascript
pip install websockets numpy          #     npm install
python server.py                      #     node server.js
```

Without a website, run the example receiver and stream the simulated amplifier into it:

```
pip install websockets numpy
python examples/python/receiver.py --save eeg.csv   # prints a one-time link: ws://127.0.0.1:8765/bridge/<token>
bci-bridge connect ws://127.0.0.1:8765/bridge/<token> --simulate
```

The receiver prints what arrives once per second and writes the EEG to `eeg.csv`. Your own processing goes in its
`on_eeg()` method, which gets every 100 ms block as a `(samples × channels)` array in microvolts. Ask for another rate
with `--sfreq 250` or `--sfreq native`, and add `--timestamps` to receive the exact LSL time of every sample, and `--markers` to receive event
markers ("stimulus shown", ...) on the same clock, for aligning the EEG with events.

## Customising it

BCI Bridge is free software: fork this repository, change what your lab needs (another amplifier, extra markers, your
own server) and run it.

```
git clone https://github.com/<you>/bci-bridge    # your fork
cd bci-bridge
python -m venv .venv && .venv\Scripts\activate
pip install -e ".[dev]"
pytest                                   # resampling, units, framing, links, a full stream into the example receiver
python packaging/build_exe.py            # builds dist/BCI-Bridge.exe (use a clean environment, see the script)
```

Improvements are welcome as pull requests.

## License

Copyright (C) 2026 Nesar Ahmad Bahin.

The code is licensed under the **GNU General Public License v3.0 or later** ([LICENSE](LICENSE)): you may use it for any
purpose, including commercial, and study, change and share it. Versions you distribute must stay under the GPL with
their source code available.

The [examples](examples) are under the **MIT licence** ([examples/LICENSE](examples/LICENSE)) instead, so you can copy
them into your own website or application, open source or not.

The name **"BCI Bridge"** and its icon identify the official app; modified versions you share must use a different name
and icon ([TRADEMARKS.md](TRADEMARKS.md)).

If you use BCI Bridge in research, please cite it ([CITATION.cff](CITATION.cff)).
