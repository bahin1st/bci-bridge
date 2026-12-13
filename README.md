<img src="branding/icon-512.png" alt="BCI Bridge icon" width="96" align="right">

# BCI Bridge

**Live EEG from your amplifier to the web.** BCI Bridge streams EEG from any amplifier that supports the Lab Streaming
Layer to a web application, in real time, over an encrypted connection.

The first application built on it is the Grasp-and-Lift BCI website, where you can watch a trained model and a
robot arm react to your participant's brain signals live.

```
amplifier software ──LSL──► BCI Bridge (this app, on your computer) ══wss══► website ──► decoder ──► robot arm
```

A browser isn't allowed to read an amplifier, so this small app does it: it reads the amplifier's
**Lab Streaming Layer (LSL)** stream, converts it to 500 Hz and microvolts, and sends it in 100 ms chunks to the
one-time session link you get from the website.

## Install

- **Windows:** download `BCI-Bridge.exe` from the [Releases](../../releases) page and double-click it. No Python needed.
  (Until the app is code-signed, Windows may show "Windows protected your PC": click *More info → Run anyway*.)
- **Any system with Python 3.9+:** `pip install git+https://github.com/bahin1st/bci-bridge`, then run `bci-bridge`.

## Use

1. On the website, open **Use your own EEG → Stream live** and press **Start a live session**. Copy the link.
2. Start your amplifier software with its **LSL output** turned on.
3. Open the BCI Bridge, choose the EEG stream, paste the link and press **Connect**.
4. The first 60 s calibrate the signal (the participant sits still), then decoding starts. Watch the arm on the website.

Without the window:

```
bci-bridge list                                   # show the LSL streams on your network
bci-bridge connect https://<site>/live/<code>/    # stream the (only) EEG stream
bci-bridge connect <link> --stream "LiveAmp-0123" --units uV
bci-bridge connect <link> --simulate              # test without hardware (synthetic EEG)
bci-bridge connect <link> --simulate --file rec.npz   # replay a recording (.npz: eeg, channels, sfreq; or .csv + --rate)
```

## What it sends, and what it doesn't

- Only the stream you choose, only to the session link you paste, only while you're connected.
- Channel names, the sampling rate, and the EEG samples. Nothing else from your computer.
- The website keeps the EEG in memory only while decoding it; nothing is stored. The link expires after 20 minutes.

## Requirements on the stream

- Channel names in the LSL stream description (standard 10-20 / 10-10 names such as `C3`, `Cz`, `FC1`; old names
  T3/T4/T5/T6 are recognised). If your stream has none, give them with `--channels "Fp1,Fp2,..."`.
- At least 16 of the model's 32 positions (the website tells you which ones it found).
- A regular sampling rate of 250 Hz or more (it is resampled to 500 Hz, with an anti-aliasing filter).
- Units: read from the stream if declared, otherwise guessed from the signal size; override with `--units`.

## Protocol (for developers)

WebSocket `wss://<site>/ws/live/<code>/source/`, version 1:

1. Text: `{"type": "hello", "version": 1, "channels": [...], "sfreq": 500, "units": "uV", "source": "..."}`.
   The server answers `{"type": "ready", "present": [...], "missing": [...], "extra": [...], "calibration_s": 60, ...}`
   or `{"type": "error", "message": "..."}`.
2. Binary frames: header `<uint32 seq, uint16 n_samples, uint16 n_channels>` (little endian), then
   `n_samples × n_channels` float32 microvolts, sample by sample. The bridge sends 50 samples (100 ms) per frame.
3. The server may send `{"type": "status", ...}` (calibration progress, live) and `{"type": "error", ...}` before closing.

## Customising it

BCI Bridge is free software: fork this repository, change what your lab needs (another amplifier, extra markers, your
own server) and run it.

```
git clone https://github.com/<you>/bci-bridge    # your fork
cd bci-bridge
python -m venv .venv && .venv\Scripts\activate
pip install -e ".[dev]"
pytest                                   # 14 tests: resampling, units, framing, links
python packaging/build_exe.py            # builds dist/BCI-Bridge.exe (use a clean environment, see the script)
```

Improvements are welcome as pull requests.

## License

Copyright (C) 2026 Nesar Ahmad Bahin.

The code is licensed under the **GNU General Public License v3.0 or later** ([LICENSE](LICENSE)): you may use it for any
purpose, including commercial, and study, change and share it. Versions you distribute must stay under the GPL with
their source code available.

The name **"BCI Bridge"** and its icon identify the official app; modified versions you share must use a different name
and icon ([TRADEMARKS.md](TRADEMARKS.md)).

If you use BCI Bridge in research, please cite it ([CITATION.cff](CITATION.cff)).
