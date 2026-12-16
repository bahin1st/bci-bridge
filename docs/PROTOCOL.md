# BCI Bridge protocol, version 1

This is everything a website or application needs to receive live EEG from BCI Bridge. The app connects to your
server over a WebSocket, describes the stream, and then sends the EEG in small binary frames.

```
amplifier ──LSL──► BCI Bridge (researcher's computer) ══ WebSocket ══► your receiver ──► your application
```

Complete, tested receivers you can copy (MIT licence):

- [the example website](../examples): a small website with a "Start session" button, the link, and the live EEG on a
  chart, with the server in Python and in JavaScript (Node.js)
- [`examples/python/receiver.py`](../examples/python/receiver.py): without a website, in about 150 lines of Python

- [1. Session links](#1-session-links)
- [2. Connection](#2-connection)
- [3. Messages](#3-messages)
- [4. EEG frames](#4-eeg-frames)
- [5. During the stream and closing](#5-during-the-stream-and-closing)
- [6. What the data looks like](#6-what-the-data-looks-like)
- [7. Adding it to your website](#7-adding-it-to-your-website)
- [8. Security checklist](#8-security-checklist)

## 1. Session links

Your server creates a link for each recording session and shows it to the researcher, who pastes it into BCI Bridge.
The link is the WebSocket address BCI Bridge connects to:

```
wss://eeg.example.org/bridge/3f9aQ1vL0sXk2mN7pT4uWw
```

The path is up to you. Put an unguessable token in it (at least 128 random bits, for example
`secrets.token_urlsafe(16)` in Python or `crypto.randomBytes(16).toString("base64url")` in Node.js): the link is the
only thing that identifies the session. BCI Bridge accepts:

| Link | BCI Bridge connects to |
|---|---|
| `wss://host/any/path?any=query` | exactly that address |
| `ws://host:port/...` | exactly that address (local testing only, not encrypted) |
| `https://host/live/<code>/` | `wss://host/ws/live/<code>/source/` (the Grasp-and-Lift BCI website's format) |

## 2. Connection

BCI Bridge is the WebSocket client. It is not a browser, so it sends **no `Origin` header**: if your framework checks
the origin of WebSocket connections, exempt this endpoint and rely on the token instead.

| | |
|---|---|
| User-Agent | `bci-bridge/<version>` |
| Keep-alive | WebSocket ping every 20 s; the connection is dropped if a pong takes longer than 20 s |
| Largest message BCI Bridge accepts | 1 MiB (your messages are small JSON texts) |
| Time allowed for your `ready` reply | 20 s |

## 3. Messages

All control messages are JSON **text** messages with a `type` field. EEG is sent in **binary** messages (section 4).

### `hello` (BCI Bridge → receiver, first message)

```json
{"type": "hello", "version": 1, "channels": ["Fp1", "Fp2", "C3", "Cz", "C4"], "sfreq": 500,
 "source_sfreq": 1000, "units": "uV", "source": "LiveAmp-01234", "bridge": "1.2.0",
 "features": ["timestamps", "markers"]}
```

| Field | Meaning |
|---|---|
| `version` | protocol version (1). Refuse versions you don't support. |
| `channels` | channel names, in the order they appear in every frame |
| `sfreq` | the rate BCI Bridge will send (500 Hz) unless your `ready` asks for another |
| `source_sfreq` | the amplifier's own sampling rate |
| `units` | always `"uV"`: BCI Bridge converts to microvolts |
| `source` | the name of the amplifier's LSL stream |
| `bridge` | the BCI Bridge version |
| `features` | optional extras this BCI Bridge can send if you ask for them in `ready` (since 1.2: `"timestamps"`, `"markers"`). Missing in older versions. |

### `ready` (receiver → BCI Bridge): accept the stream

Only `type` is required:

```json
{"type": "ready"}
```

Optional fields:

| Field | Meaning |
|---|---|
| `sfreq` | the rate you want: a number (e.g. `250`), or `"native"` for the amplifier's own rate. Default 500. |
| `timestamps` | `true` to receive the LSL time of every frame (section 4). Only ask if `hello.features` contains `"timestamps"`. |
| `markers` | `true` to receive event markers (see `marker` below), if the researcher picked a marker stream. Only ask if `hello.features` contains `"markers"`. |
| `message` | a sentence shown to the researcher, e.g. `"Connected: 32 channels."` |
| `present`, `missing` | lists of channel names you will use / estimate; shown as "N electrodes found" |
| `expires_in` | seconds left in the session; shown to the researcher |
| `calibration_s` | if your application needs a still period at the start; shown as an instruction |

### `error` (receiver → BCI Bridge): refuse or stop

```json
{"type": "error", "message": "This link has expired. Start a new session on the website."}
```

BCI Bridge shows `message` to the researcher and disconnects. Send it instead of `ready` to refuse a stream (unknown
link, unsupported version, unsuitable channels), or at any time later to stop. Then close the connection.

### `marker` (BCI Bridge → receiver, only if your `ready` asked for markers)

```json
{"type": "marker", "value": "stimulus", "time": 155375.185238}
```

One message per event from the LSL marker stream the researcher picked in BCI Bridge (experiment software such as
PsychoPy or OpenSesame often publishes one: "stimulus shown", "trial start", ...).

| Field | Meaning |
|---|---|
| `value` | the marker as the stream sent it: usually a string, a number, or a list for a stream with several channels |
| `time` | when it happened, in seconds on the same LSL clock as the EEG timestamps (section 6) |

Markers arrive as they happen, as text messages between the binary EEG frames. Match them to the EEG by `time`, not by
arrival order. With timestamps on, EEG sample `i` of a frame was recorded at `time + i / sfreq`.

### `status` (receiver → BCI Bridge, optional, any time)

```json
{"type": "status", "message": "Calibrating: 20 of 60 s"}
```

Shown in the app's status line. Use it sparingly (every few seconds at most).

## 4. EEG frames

After `ready`, BCI Bridge sends one binary message about every 100 ms:

| Bytes | Type | Content |
|---|---|---|
| 0-3 | uint32, little endian | sequence number: 0, 1, 2, ... (a gap means a frame was lost) |
| 4-5 | uint16, little endian | `n`: samples in this frame (0.1 s × sampling rate, e.g. 50 at 500 Hz) |
| 6-7 | uint16, little endian | `k`: channels (same as `channels` in `hello`) |
| 8- | float32, little endian | `n × k` values in microvolts, sample by sample: sample 0 of every channel, then sample 1, ... |

**With timestamps** (only if your `ready` asked for them), the header is 16 bytes and the values start at byte 16:

| Bytes | Type | Content |
|---|---|---|
| 0-7 | | as above: sequence number, `n`, `k` |
| 8-15 | float64, little endian | LSL time of the frame's first sample, in seconds (section 6). `NaN` if the stream has no timestamps. |
| 16- | float32, little endian | the `n × k` values, as above |

Decoding in Python:

```python
import struct
import numpy as np

HEADER = struct.Struct("<IHH")          # without timestamps
HEADER_T = struct.Struct("<IHHd")       # with timestamps

def decode(frame: bytes, timestamps: bool = False):
    header = HEADER_T if timestamps else HEADER
    seq, n, k, *t = header.unpack_from(frame)
    eeg = np.frombuffer(frame, dtype="<f4", offset=header.size).reshape(n, k)   # (samples, channels), microvolts
    return seq, eeg, (t[0] if t else None)    # sample i was recorded at t + i / sfreq
```

Decoding in JavaScript (browser or Node.js):

```js
function decode(buffer, timestamps = false) {   // an ArrayBuffer
  const view = new DataView(buffer);
  const seq = view.getUint32(0, true), n = view.getUint16(4, true), k = view.getUint16(6, true);
  const time = timestamps ? view.getFloat64(8, true) : null;
  const start = timestamps ? 16 : 8;
  const samples = [];
  for (let i = 0; i < n; i++) {
    const row = new Array(k);
    for (let c = 0; c < k; c++) row[c] = view.getFloat32(start + 4 * (i * k + c), true);
    samples.push(row);                          // one row per sample, one value per channel (microvolts)
  }
  return { seq, time, samples };
}
```

## 5. During the stream and closing

- BCI Bridge keeps sending frames until the researcher presses Disconnect, the amplifier stops, or you send `error`.
- Either side may close the WebSocket at any time. BCI Bridge does not reconnect by itself; the researcher presses
  Connect again, with the same link if your session still accepts it.
- A close code in the 4000-4999 range with an `error` message just before it is the clean way to end a session.

### Amplifier settings that change during a session

The stream description in `hello` holds for the whole connection: every frame has the same channels, in the same
order, at the agreed rate. BCI Bridge does not adapt to changes in the amplifier mid-session:

- **Channel count or channel names.** An LSL stream keeps its channels for its whole life, so the amplifier software
  has to start a new stream to change them. The old stream stops, and BCI Bridge warns the researcher after a few
  seconds that no data arrives. The researcher then disconnects, refreshes the stream list, picks the new stream and
  connects again; your receiver gets a new `hello` with the new channels.
- **Gain or scaling.** The factor to microvolts is decided once, when BCI Bridge connects. If the amplifier software
  reports its data in physical units (microvolts, millivolts or volts), it applies any gain change itself and the
  values stay correct. If it sends raw values, or the units had to be guessed, a gain change mid-session makes the
  values wrong from that moment on. Researchers should change amplifier settings before connecting, or reconnect
  afterwards.

## 6. What the data looks like

- **Rate:** exactly the rate agreed in `ready`. Faster amplifiers are first low-pass filtered (8th-order Butterworth
  at 0.4 × the target rate) so nothing aliases, then interpolated; all processing is causal, so no delay is added beyond
  the filter's own.
- **Units:** microvolts. BCI Bridge reads the units from the LSL stream. If the stream doesn't declare them, it holds
  the data back until about 1 s of real (non-flat) signal shows whether it is in volts or microvolts, then sends
  everything; the first frames can therefore arrive about a second late. The researcher can also set the units.
- **Channels:** the LSL stream's channel labels, in the stream's order. Nothing is re-referenced or filtered otherwise.
- **Timing:** frames are sent as data arrives, about 10 per second. Network delay comes on top (typically 20-150 ms),
  so the arrival time of a frame is only approximate. For exact timing, ask for timestamps.
- **Timestamps** (optional): the time each sample was recorded, in seconds on the LSL clock of the computer running
  BCI Bridge. If the amplifier runs on another computer, LSL translates its times onto this clock. The numbers
  count from an arbitrary starting point (often the computer's start-up), so use differences between them, for
  example to align the EEG with events from other LSL streams on the same clock. Sample `i` of a frame was recorded
  at `time + i / sfreq`. When BCI Bridge resamples, each time is that of the original moment the sample stands for.
- **Markers** (optional): event markers carry their own LSL time on the same clock, so you can cut the EEG around
  each event exactly, for example 0.2 s before to 0.8 s after a stimulus.
- **Bandwidth:** about 4 bytes × channels × rate, e.g. 64 kB/s for 32 channels at 500 Hz.

## 7. Adding it to your website

1. **A WebSocket endpoint** that accepts BCI Bridge connections at a path containing the token, following sections 3-5.
   In Python and JavaScript, start from the server in `examples/python` or
   `examples/javascript`. Other languages need only a WebSocket server
   and the decoding above.
2. **A page with a "Start session" button.** It creates a token, stores it with an expiry time, and shows the link
   (`wss://your-site/bridge/<token>`) with a copy button. Tell the researcher to open BCI Bridge, pick the EEG stream,
   paste the link and press Connect.
3. **Your processing.** Each frame is a `(samples × channels)` block in microvolts; feed it to your filters, model,
   display or recorder. To show the data in the researcher's browser, forward it from your server to the page over a
   second WebSocket, as the example website and the Grasp-and-Lift BCI website do.

## 8. Security checklist

- Serve the endpoint over TLS and hand out `wss://` links only. BCI Bridge checks the server's certificate, and
  warns the researcher when a `ws://` link points to another computer, since that EEG would travel unencrypted.
- Tokens of at least 128 random bits; valid for a limited time; accept one BCI Bridge connection per token.
- Refuse unknown or expired tokens with an `error` message before reading any EEG.
- Check every frame's size against its header (`8 + 4 × n × k` bytes) and limit `n` and `k`.
- EEG is personal data: keep only what your application needs, for as long as it needs it, and say so to the researcher.

## Versions

| Protocol | BCI Bridge | Change |
|---|---|---|
| 1 | 1.0 | first version |
| 1 | 1.1 | optional `sfreq` and `message` in `ready`; any `ws://`/`wss://` link |
| 1 | 1.2 | `features` in `hello`; optional `timestamps` (16-byte frame header) and `markers` (`marker` messages) in `ready` |

New optional fields can appear in later versions; ignore fields you don't know. Incompatible changes increase the
protocol version, which you check in `hello`.
