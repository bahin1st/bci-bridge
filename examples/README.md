# BCI Bridge examples

Receive live EEG from BCI Bridge in your own code. Download this `examples` folder and pick your language.

| | |
|---|---|
| `index.html` | the web page, used by both servers below |
| `python/server.py` | **the example website**, server in Python |
| `javascript/server.js` | **the example website**, the same server in JavaScript (Node.js) |
| `python/receiver.py` | no web page: prints a link in the terminal and can save the EEG to a CSV file |

## First, install BCI Bridge

BCI Bridge is the app that reads the amplifier and sends the EEG to your code.

- **Windows:** open the Microsoft Store, search for **BCI Bridge** by **Nesar Ahmad Bahin**, and install it (free), or
  use this link: [BCI Bridge in the Microsoft Store](https://apps.microsoft.com/detail/9PNK2GJBK35T).
- **macOS, Linux, or without the Store:** with Python 3.9 or newer, run
  `pip install git+https://github.com/bahin1st/bci-bridge`, then start it with `bci-bridge`.

You don't need an amplifier to try the examples: the app has a simulated one.

## The example website

A small website that receives live EEG from BCI Bridge: press **Start session**, paste the link into BCI Bridge, and the
EEG appears on the page. Use it as it is, or as the start of your own website.

Start one of the two servers. With Python 3.9 or newer:

```
cd python
pip install websockets numpy
python server.py
```

Or with Node.js 18.3 or newer:

```
cd javascript
npm install
node server.js
```

Then:

1. Open <http://localhost:8080> and press **Start session**.
2. Open BCI Bridge and choose your EEG stream. No amplifier? Press **Start simulated amplifier**, then **Refresh**.
3. Copy the link from the page into BCI Bridge and press **Connect**.

### Make it yours

Your processing goes at the top of the server file:

- `on_eeg` / `onEeg` gets every block of EEG, about 10 per second. Run your model there, or save the data. The values it
  returns are shown on the page; the example returns the signal level.
- `on_marker` / `onMarker` gets every event marker, such as "stimulus".
- `SFREQ` is the sampling rate you want: 500 Hz by default, any other number, or `"native"` for the amplifier's own rate.

The example doesn't save the EEG or send it anywhere except to its own page. It stores something only if you add that.

### Put it online

On your own computer the link starts with `ws://localhost`. For other people, run the server behind HTTPS: the page then
gives out encrypted `wss://` links by itself. With Nginx and a certificate:

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
}
```

Start the server with `--host 127.0.0.1` there. Anyone who can open the page can start a session, so add your own login
if that isn't what you want. Sessions live in the server's memory: run one process.

## Without a web page

```
cd python
pip install websockets numpy
python receiver.py --save eeg.csv
```

It prints a link to paste into BCI Bridge, and writes the EEG to `eeg.csv`. Your processing goes in its `on_eeg()`.

## More

The messages and the data format are described in
[docs/PROTOCOL.md](https://github.com/bahin1st/bci-bridge/blob/main/docs/PROTOCOL.md), with a security checklist.

## License

MIT, see [LICENSE](LICENSE).
