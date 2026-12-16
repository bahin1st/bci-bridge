// A small website that receives live EEG from BCI Bridge and draws it.
//
//     npm install
//     node server.js                // then open http://localhost:8080
//
// Press "Start session" on the page, copy the link into BCI Bridge and press Connect. How it fits together:
//
//     page (../index.html)  --/view-->           this server: one session per open page; closing the page ends it
//     BCI Bridge            --/bridge/<token>--> this server: one-time link; every block goes to onEeg() and to the page
//
// Put your own processing in onEeg() and onMarker(), just below. The protocol is described in docs/PROTOCOL.md.
// ../python/server.py is the same server in Python; both use the same page.

import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { parseArgs } from "node:util";
import { WebSocketServer } from "ws";

// ---------------------------------------------------------------- your processing

const SFREQ = null;                  // rate to ask for: null (500 Hz), a number such as 250, or "native" (the amplifier's own)

/**
 * Called for every block, about 10 times per second. Filter it, save it, or run your model on it here.
 *
 * session: .channels, .sfreq and .units describe the stream; use .state to keep things between blocks
 * eeg:     Float32Array in session.units; sample i of channel c is eeg[i * session.channels.length + c]
 * t:       LSL time of the first sample in seconds (sample i: t + i / session.sfreq), or null if not available
 * Returns: values to show on the page as {name: text}, or nothing. Keep this fast (well under 100 ms), or run slow
 *          work in a worker thread: the server does nothing else meanwhile.
 */
function onEeg(session, eeg, t) {
  const k = session.channels.length, n = eeg.length / k;         // example: the signal level of a typical channel
  const levels = session.channels.map((_, c) => {
    let sum = 0, squares = 0;
    for (let i = 0; i < n; i++) sum += eeg[i * k + c];
    for (let i = 0; i < n; i++) squares += (eeg[i * k + c] - sum / n) ** 2;
    return Math.sqrt(squares / n);
  }).sort((a, b) => a - b);
  return { "Signal level": `${levels[k >> 1].toFixed(1)} ${session.units}` };
}

/** Called for every event marker, such as "stimulus"; t is its LSL time, on the same clock as the EEG. */
function onMarker(session, value, t) {}

// ---------------------------------------------------------------- the server

const PROTOCOL_VERSION = 1;
const HEADER = 8;                    // bytes: sequence number (uint32), samples (uint16), channels (uint16), little endian
const HEADER_T = 16;                 // the same + LSL time of the block's first sample (float64), with timestamps on

const LIFETIME_S = 20 * 60;          // a session, and its link, ends after this long
const MAX_SESSIONS = 20;             // pages with a session at the same time
const MAX_CHANNELS = 512;
const PAGE = new URL("../index.html", import.meta.url);      // the page, shared with the Python server

const sessions = new Map();          // token -> session

/** The stream doesn't follow the protocol, or this server can't use it; the message says why. */
class BadStream extends Error {}

const send = (ws, message) => ws.send(JSON.stringify(message));       // does nothing if ws is already closed

/** A page pressed "Start session": give it a token, and keep the session until the page closes or time is up. */
function handlePage(ws) {
  if (sessions.size >= MAX_SESSIONS) {
    send(ws, { type: "ended", message: "All sessions are in use. Please try again later." });
    ws.close();
    return;
  }
  const token = randomBytes(16).toString("base64url");     // 128 random bits: the link can't be guessed
  const session = { page: ws, expires: Date.now() + 1000 * LIFETIME_S, bridge: null, channels: [], sfreq: 0, units: "", state: {} };
  sessions.set(token, session);
  const timer = setTimeout(() => {
    send(ws, { type: "ended", message: "The session reached its time limit." });
    ws.close();
  }, 1000 * LIFETIME_S);
  ws.on("close", () => {
    clearTimeout(timer);
    sessions.delete(token);
    if (session.bridge) refuse(session.bridge, "The session has ended on the website.");
  });
  send(ws, { type: "session", token, expires_in: LIFETIME_S });
}

/** BCI Bridge connected with a session link: agree on the stream, then receive it. */
function handleBridge(ws, token) {
  const session = sessions.get(token);
  if (!session || session.bridge) {
    refuse(ws, "This link is unknown, expired or already used. Start a new session on the website.");
    return;
  }
  session.bridge = ws;               // one-time: the link can't be used again
  let reason = "BCI Bridge disconnected.";
  let header = 0;                    // set once the stream is agreed
  const stop = (message) => { reason = message; refuse(ws, message); };
  const helloTimer = setTimeout(() => stop("BCI Bridge did not describe its stream."), 10_000);

  ws.on("message", (data, isBinary) => {
    if (ws.readyState !== ws.OPEN) return;
    try {
      if (!header) {
        clearTimeout(helloTimer);
        header = agree(ws, session, parse(data));
      } else if (isBinary) receiveBlock(session, header, data);
      else receiveText(session, parse(data));
    } catch (error) {
      if (!(error instanceof BadStream)) console.error(error);       // most likely from onEeg() or onMarker()
      stop(error instanceof BadStream ? error.message : "The website had an internal error.");
    }
  });
  ws.on("close", () => {
    clearTimeout(helloTimer);
    send(session.page, { type: "ended", message: reason });
    session.page.close();
  });
}

function parse(data) {
  try { return JSON.parse(data); } catch { throw new BadStream("Received a damaged message."); }
}

/** Check BCI Bridge's hello and answer ready. Returns the size of the block headers. */
function agree(ws, session, hello) {
  if (hello?.type !== "hello" || hello.version !== PROTOCOL_VERSION) {
    throw new BadStream("Unsupported protocol version; please update BCI Bridge.");
  }
  if (!Array.isArray(hello.channels) || hello.channels.length < 1 || hello.channels.length > MAX_CHANNELS) {
    throw new BadStream(`This website accepts 1 to ${MAX_CHANNELS} channels.`);
  }
  session.channels = hello.channels.map(String);
  session.units = hello.units;
  session.sfreq = SFREQ === "native" ? hello.source_sfreq : SFREQ ?? hello.sfreq;

  const features = hello.features ?? [];                   // older versions of BCI Bridge have none
  const ready = { type: "ready", message: `Connected: receiving ${session.channels.length} channels.`,
    expires_in: Math.round((session.expires - Date.now()) / 1000) };
  for (const f of ["timestamps", "markers"]) if (features.includes(f)) ready[f] = true;
  if (SFREQ !== null) ready.sfreq = SFREQ;
  send(ws, ready);

  const timestamps = features.includes("timestamps");
  send(session.page, { type: "started", channels: session.channels, sfreq: session.sfreq, units: session.units,
    source: hello.source ?? "", timestamps });
  return timestamps ? HEADER_T : HEADER;
}

function receiveBlock(session, header, data) {
  if (data.length < header) throw new BadStream("Received a damaged block.");
  const n = data.readUInt16LE(4), k = data.readUInt16LE(6);
  if (k !== session.channels.length || data.length !== header + 4 * n * k) throw new BadStream("Received a damaged block.");
  const t = header === HEADER_T ? data.readDoubleLE(8) : NaN;
  const start = data.byteOffset + header;
  const eeg = new Float32Array(data.buffer.slice(start, start + 4 * n * k));
  session.page.send(data);                                 // the page reads the same format
  const values = onEeg(session, eeg, Number.isFinite(t) ? t : null);
  if (values) send(session.page, { type: "values", values });
}

function receiveText(session, message) {
  if (message?.type !== "marker") return;
  onMarker(session, message.value, message.time);
  send(session.page, message);
}

/** Tell BCI Bridge why (it shows the message to the researcher) and disconnect it. */
function refuse(ws, message) {
  send(ws, { type: "error", message });
  ws.close(4000);
}

// Plain web requests: only the page itself.
const server = createServer((request, response) => {
  if (request.url.split("?")[0].endsWith("/")) {
    response.writeHead(200, { "Content-Type": "text/html; charset=utf-8" }).end(readFileSync(PAGE));
  } else {
    response.writeHead(404).end("Not found\n");
  }
});

const sockets = new WebSocketServer({ server, maxPayload: 2 ** 22 });
sockets.on("connection", (ws, request) => {
  ws.on("error", () => {});                                // the "close" event follows and cleans up
  const path = request.url.split("?")[0];
  if (path.endsWith("/view")) handlePage(ws);
  else handleBridge(ws, path.split("/").at(-1));
});
setInterval(() => sockets.clients.forEach((ws) => ws.ping()), 20_000);     // keeps quiet connections open behind a proxy

const { values: args } = parseArgs({ options: {
  host: { type: "string", default: "localhost" },          // 0.0.0.0 to accept other computers (default: this one only)
  port: { type: "string", default: "8080" },
} });
sockets.on("error", (error) => {
  console.error(`Could not start the server: ${error.message}\nIf the port is in use, choose another one: --port 8081`);
  process.exit(1);
});
server.listen(Number(args.port), args.host, () => {
  console.log(`Open http://localhost:${server.address().port} in your browser. Ctrl+C stops the server.`);
});
