# PoC: simplest Kodi Cast add-on Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/1

## Overview

A single Kodi add-on, `plugin.video.diop` (Kodi 21+, Python 3 standard library only), that lists
video files from one configured directory and, when one is picked in Kodi, serves that file over
LAN HTTP and casts it to the Google TV Streamer's built-in Default Media Receiver over Cast v2
(TLS `:8009`). It proves the issue's end-to-end path — a library MP4 plays on the Streamer — and
records what the receiver reports so the follow-up work (discovery, remux, player state) has a
foundation. Deliberately not built here, per the issue: discovery, remux/transcoding, MKV/codec
handling, Kodi player state/Yatse, context menu, subtitles, automatic casting, multiple TVs.

## Current State

The repository is documentation only: `README.md`, `docs/design.md`, `docs/archive/design-iroh.md`,
`LICENSE`. There is no add-on, no code, no tests, no `tasks/` precedent. `docs/design.md` already
settles the choices this PoC implements: the Streamer's Cast receiver over `:8009`, add-on id
`plugin.video.diop`, Kodi 21+, pure stdlib, the `CastMessage` envelope in a few lines of protobuf
wire format, the Default Media Receiver `CC1AD845`, and device `192.168.2.157` ("Salle de
séjour"). Its Media server open question is still open and this PoC settles it.

## Design

### Add-on shape: plugin + service in one add-on

Two entry scripts in one `addon.xml`, both on Python 3:

- `default.py` — plugin source (`xbmc.python.pluginsource`, provides `video`): the listing, and
  the `play`/`stop` actions.
- `service.py` — service extension (`xbmc.service`, started at Kodi startup): owns the media HTTP
  server and the Cast session.

The plugin talks to the service over a loopback-only HTTP control server that the service starts
on `127.0.0.1:0`; the port is written to
`special://profile/addon_data/plugin.video.diop/control.json` (`{"port": N}`) and removed
on clean shutdown. The plugin calls it with `urllib.request`:

| Endpoint | Body | Response |
|---|---|---|
| `POST /cast` | `{"file": "<name inside library dir>"}` | returns once Cast `LOAD` is acknowledged or fails (`ok`, `error`); blocks up to 35 s (5 s stop of an active session + 5 s connect + 10 s `RECEIVER_STATUS` + 15 s `MEDIA_STATUS`) |
| `POST /stop` | — | `{"ok": true}` |
| `GET /status` | — | `{"state": "...", "file": "..." \| null}` |

If `control.json` is missing or the connection is refused, the plugin notifies
"Diop service is not running" instead of casting.

### Listing and actions (`default.py`)

`mode=list` (default): read `library_dir`; if it is empty, missing or unreadable, notify "Set the
library directory in Diop settings" and return an empty listing. Scan the directory
non-recursively: regular files (no directories, no dotfiles) whose extension is in `.mp4 .m4v
.webm .ts .mov` (case-insensitive), sorted by name. Add a first `isFolder=False` item "Stop
casting" (`?mode=stop`), then one `isFolder=False` item per file (`?mode=play&file=<urlencoded name>`).
Finish with `xbmcplugin.endOfDirectory`.

`mode=play`: reject a `file` that contains a path separator or does not resolve to a regular file
directly inside `library_dir`; `POST /cast`; notify "Casting <name> to <device_name>" (or the
service's error); then call `xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())` so Kodi
returns to the listing with no local playback.

`mode=stop`: `POST /stop`, notify the result, `setResolvedUrl(handle, False, ...)`.

### Media HTTP server (`lib/media_server.py`)

`http.server.ThreadingHTTPServer` with `daemon_threads=True`, bound to `(lan_ip, 0)`; the port
comes from `server_address`. `lan_ip` is the `bind_host` setting if non-empty, otherwise
auto-detected by opening a UDP socket, `connect(("device_host", 8009))` and taking
`getsockname()[0]` — the route-derived LAN address, no packets sent.

Each cast creates a server with a `MediaHandler` subclass carrying that cast's state as attributes:
`file_path`, `size`, `content_type`, `url_path = "/<hex token>/<quoted name>"` (16 random bytes of
token, new for every cast).

- GET and HEAD only; other methods `405`.
- The request path must equal `url_path` exactly, else `404` — only the file being cast is
  served, and a URL from a previous cast is dead because the token changed.
- `Content-Type` from extension: `.mp4`/`.m4v` → `video/mp4`, `.webm` → `video/webm`, `.ts` →
  `video/mp2t`, `.mov` → `video/quicktime`, otherwise `application/octet-stream`.
- `Accept-Ranges: bytes`; `Content-Length` is the length of the body the response carries:
  `<size>` on a full 200, `end - start + 1` on a 206, and `0` on a 416 — HEAD follows the same
  rules (so a HEAD with a `Range` header advertises the range length).
- `Range: bytes=start-end | start- | -suffix`, single range only, parsed by a pure function
  `parse_range(header, size)` returning `None` (serve full 200), `(start, end)` (206 with
  `Content-Range: bytes start-end/size`), or `UNSATISFIABLE` (416 with `Content-Range: bytes */size`).
  A missing, malformed or multi-range header serves the full file.
- Body streamed from the file in 64 KiB chunks; client disconnects swallow `BrokenPipeError` /
  `ConnectionResetError` and log at debug through the `log` callable passed to `MediaServer`.
- At cast end the server is shut down and closed (`shutdown()` then `server_close()`).

### Cast v2 client (`lib/proto.py`, `lib/cast.py`)

Wire framing: 4-byte big-endian length, then the `CastMessage` protobuf. The fields written:

| Field | # | Wire type | Value |
|---|---|---|---|
| `protocol_version` | 1 | varint | `0` (`CASTV2_1_0`) |
| `source_id` | 2 | length-delimited | `sender-0` |
| `destination_id` | 3 | length-delimited | `receiver-0` or an app's `transportId` |
| `namespace` | 4 | length-delimited | see below |
| `payload_type` | 5 | varint | `0` (`STRING`) |
| `payload_utf8` | 6 | length-delimited | JSON |

`proto.py` has no dependency: `encode(source_id, destination_id, namespace, payload_utf8,
envelope="full")` (`envelope="minimal"` omits `protocol_version` and `payload_type`, the variant
the probe's `--envelope minimal` needs) and `decode(frame)` (walks tags, handles wire types 0 and
2, returns a dict keyed by field number with `payload_utf8` decoded to `str`, skips unknown
fields, raises `ProtoError` on truncation or on a tag whose wire type is neither 0 nor 2). Varint
encoding/decoding is shared.

Namespaces and JSON payloads:

- `urn:x-cast:com.google.cast.tp.connection`: `CONNECT`. Initial `CONNECT` payload is
  `{"type": "CONNECT", "origin": {}, "userAgent": "diop/0.1", "senderInfo": {"sdkType": 2,
  "version": "15.605.1", "browserVersion": "44.0.2403.130", "platform": 4, "connectionType": 1}}`;
  whether the Streamer accepts a bare `{"type": "CONNECT"}` is one of the cheap experiments.
- `urn:x-cast:com.google.cast.tp.heartbeat`: `PING` every 5 s, `PONG` expected; 15 s without one
  counts as a dead connection.
- `urn:x-cast:com.google.cast.receiver` (always to `receiver-0`): `LAUNCH {"appId": "CC1AD845"}`,
  `STOP {"sessionId": ...}`; answers are `RECEIVER_STATUS` carrying `applications[]`
  with `appId`, `sessionId`, `transportId`.
- `urn:x-cast:com.google.cast.media` (to the app's `transportId`):
  `LOAD {"requestId": N, "media": {"contentId": <LAN URL>, "contentType": <mime>, "streamType":
  "BUFFERED", "metadata": {"metadataType": 0, "title": <name>}}, "autoplay": true, "currentTime": 0}`,
  `STOP {"requestId": N, "mediaSessionId": M}`.
  Answers and unsolicited updates are `MEDIA_STATUS {"status": [{"mediaSessionId", "playerState":
  "PLAYING|BUFFERING|PAUSED|IDLE", "idleReason": "...", "currentTime": ...}]}`.

`cast.py` — `CastClient(host, port=8009, envelope="full", on_status=None, on_disconnect=None,
log=None)`: `connect(sock=None)` opens a TCP connection
(5 s timeout) and wraps it with an `ssl.SSLContext` (`verify_mode=CERT_NONE`,
`check_hostname=False`; the device presents a self-signed certificate and trust is out of scope);
a `sock` passed in is used as-is, with no TCP open and no TLS wrap.
`send(destination_id, namespace, payload_dict)` frames under a lock with that envelope variant.
`request(destination_id, namespace, payload_dict, timeout)` inserts a fresh positive `requestId`
into the payload (the `requestId` shown in the media payloads above is that one), registers a
pending slot, sends it, waits up to `timeout` seconds for the payload carrying that `requestId`,
and returns that payload as a dict; it raises `CastError` on timeout, closed socket or disconnect,
and `CastError` is also what `connect()` raises on a connection or TLS failure. The session's
`RECEIVER_STATUS` wait after `LAUNCH` (that payload carries no `requestId`) is satisfied by the
status callback; its `MEDIA_STATUS` wait after `LOAD` is the payload returned by `request()`. A
`request()` reply whose `type` is not the awaited success payload raises `CastError` carrying the
receiver's `reason`, and a receiver-namespace payload matching no pending slot (such as
`LAUNCH_ERROR`) is logged by the reader rather than dropped. A reader thread reassembles frames,
decodes, and routes each message:
`RECEIVER_STATUS`/`MEDIA_STATUS` payloads always go to the `on_status` callback;
payloads with a `requestId` also complete the matching pending request (dict `requestId -> slot`).
A heartbeat thread pings and calls the `on_disconnect` callback on timeout, reading the interval and
timeout from the `HEARTBEAT_INTERVAL` (5 s) and `HEARTBEAT_TIMEOUT` (15 s) constants in `const.py`.
`close()` stops threads and closes the socket.

### Session (`lib/session.py`)

`CastSession` owns one cast from request to teardown; it takes `library_dir`, `device_host`,
`bind_host`, the `log` callable and `client_factory=CastClient` as plain arguments and does not
import `kodi`. `SessionManager` holds a lock and the
single active session; the lock is held only while reading or swapping the active-session
reference, never across the network waits in `start()`/`stop()`. `SessionManager` publishes a new
session as the active one before `start()` begins its network waits, so a concurrent `stop()`
reaches it; `stop()` on a session still in `start()` aborts it — the in-flight `start()` stops
waiting and raises `CastError`, and `stop()` performs the same teardown (close server, close
socket). States:
`idle → connecting → launching → loading → playing/buffering/paused → stopping → idle`, plus
`failed`.

`start(file_name)`:

1. Validate the file is a regular file directly in `library_dir`; resolve `lan_ip` and MIME; start
   the media server with a fresh token; build `contentId = http://<lan_ip>:<port><url_path>`.
2. Connect TLS, `CONNECT` to `receiver-0`, `LAUNCH` `CC1AD845`; wait up to 10 s for
   `RECEIVER_STATUS` naming an app with `appId == CC1AD845`; take its `transportId` and
   `sessionId` (if the receiver already has the app open, `LAUNCH` reports it and it is reused).
3. `CONNECT` to `transportId`, then `LOAD` the LAN URL; wait up to 15 s for a `MEDIA_STATUS`
   carrying `mediaSessionId`. Return once acknowledged; record `mediaSessionId`.
4. Any failure in 2–3 raises `CastError` after tearing down (receiver `STOP` if a session id is
   known, close server, close socket) and moves to `failed`; an abort caused by `stop()` raises
   the same `CastError` but leaves the state `idle`.

Every `MEDIA_STATUS` is logged with the milliseconds elapsed since `LOAD` was sent, and the
session records `t_load_sent`, `t_playing` (first status with `playerState: PLAYING`) and
`t_progress` (first status with `currentTime > 0`). It logs the single
`diop: timing load->playing=<ms>ms currentTime>0=<ms>ms` line once, when both `t_playing` and
`t_progress` are known (whichever status records the later one); if the cast ends — `IDLE`,
`stop()` or a disconnect teardown — before `currentTime > 0` is ever seen, it logs the line once at
teardown with `none` for each value not observed.

`MEDIA_STATUS` handling: `PLAYING`/`BUFFERING`/`PAUSED` update state; `IDLE` (any reason) ends
the cast — log `idleReason` (`FINISHED`, `CANCELLED`, `ERROR`, `INTERRUPTED`), send receiver `STOP`
with `sessionId` so the TV returns to idle, close the media server and the socket. While the
session is `stopping`, the `IDLE` handler only logs: it sends no receiver `STOP` and closes
nothing, because `stop()` owns that teardown.

`stop()`: move to `stopping`, send media `STOP` with `mediaSessionId`, wait up to 5 s for `IDLE`
best-effort, send receiver `STOP` with `sessionId`, close server and socket. Idempotent. Teardown
is single-shot, so socket errors after teardown has begun are ignored and `stop()` ends in `idle`.
A heartbeat timeout or socket error outside `stop()` does the same teardown, logs the failure and
moves to `failed`; the service stays alive.

Starting a cast while another is active first stops the active one. A fresh cast always opens a
new connection, a new server, a new token; `LAUNCH` then `LOAD` replaces any previous media, so a
second file plays with no stale session.

### Service and control plane (`service.py`, `lib/control.py`)

`service.py`: create the add-on data directory, start the control server (its handler calls into
the `SessionManager`), write `control.json`, then block on `xbmc.Monitor().waitForAbort()`; on
abort, stop any active session, close the control server, delete `control.json`. Request handling
happens on the control server's threads; every session exception is caught and logged and never
kills the service.

`lib/control.py` holds both sides: the `ThreadingHTTPServer` on `127.0.0.1:0` with the endpoints in
the table above, and the client helpers `cast_file(path, name)` and `stop_cast()`, each
taking the `control.json` path as a plain argument, that read that file and issue the request
with `urllib.request` (timeouts: 60 s for `/cast`, 10 s for `/stop`).

### Settings (`resources/settings.xml`)

- `library_dir` — folder, default `""`.
- `device_host` — text, default `192.168.2.157`.
- `device_name` — text, default `Salle de séjour`.
- `bind_host` — text, default `""` (auto-detect the LAN address toward the device).

`service.py` reads the settings once at startup, so a settings change needs a Kodi restart.

### Kodi helpers (`lib/kodi.py`)

The only `lib` module importing `xbmc*` (settings, log, notification, addon-data path), so every
other `lib` module imports with plain Python 3 and the tests run outside
Kodi with fakes injected. Only `default.py` and `service.py` call it: they read the settings and
the add-on-data path and pass the settings values (`library_dir`, `device_host`, `device_name`,
`bind_host`), the `log` callable (`kodi.log`) and the `control.json` path into `SessionManager`,
`CastSession` and the control helpers as plain arguments. `default.py` is re-invoked per plugin
call and reads `library_dir` and `device_name` on each invocation, while `service.py` keeps its
startup values until a Kodi restart; after a settings change the listing can therefore show files
from a new directory that the service still validates against the old one until restart. The
entry-point scripts import `xbmcplugin`/`xbmcgui`/`xbmc` directly.

### Probe tool for the cheap experiments (`tools/cast_probe.py`)

A stdlib-only command-line script reusing `lib/proto.py`, `lib/cast.py` and `lib/media_server.py` to
cast an arbitrary local file to a given host without Kodi. It runs its own session steps (connect,
`CONNECT`, `LAUNCH`, `LOAD`, status printing) over `CastClient` and `MediaServer` rather than using
`CastSession`, and logs with `print`. Options: host, file, `--content-type` (override; MKV has no
mime the receiver documents), `--connect-payload full|bare`, `--envelope full|minimal` (minimal omits
`protocol_version` and `payload_type`). It prints every `MEDIA_STATUS` with timestamps and the
timing line. It exists to answer the issue's two experiments — MKV/HEVC direct playback, and which
`CastMessage` fields the Streamer insists on — and to debug the receiver without restarting Kodi.

### Repository layout

```
plugin.video.diop/
  addon.xml                 # both extension points, Kodi 21 (xbmc.python 3.0.0)
  default.py
  service.py
  resources/
    settings.xml
    lib/
      const.py              # namespaces, app id, extension->mime, defaults
      kodi.py               # xbmc wrapper (only lib module importing xbmc)
      library.py            # listing, name validation
      proto.py              # CastMessage encode/decode
      cast.py               # CastClient
      media_server.py       # Range HTTP server
      session.py            # CastSession, SessionManager
      control.py            # control server + client
tests/
  test_proto.py
  test_cast.py
  test_range_server.py
  test_library.py
  test_session.py
  test_control.py
tools/
  cast_probe.py
docs/cast-notes.md
```

## Implementation Steps

### Phase 1 — add-on skeleton
1. Create `plugin.video.diop/addon.xml`: id `plugin.video.diop`, name `Diop`, version `0.1.0`,
   `xbmc.python` 3.0.0, `xbmc.python.pluginsource` (`library="default.py"`, `<provides>video</provides>`),
   `xbmc.service` (`library="service.py"`, `start="startup"`), and `xbmc.addon.metadata`
   (summary/description, `platform all`, license `Apache-2.0`).
2. Create `resources/settings.xml` with the four settings above (literal English labels).
3. Create `resources/lib/const.py` and `resources/lib/kodi.py`.
4. Add `__pycache__/` and `*.pyc` to `.gitignore` (running the tests creates them).

### Phase 2 — protocol and media server (no xbmc imports)
5. `resources/lib/proto.py`: varint helpers, `encode` (the `full`/`minimal` envelope variant),
   `decode`, `ProtoError`.
6. `resources/lib/media_server.py`: `parse_range`, `MediaHandler`, `MediaServer` (start/stop,
   exposes `port` and `url_path`).
7. `resources/lib/cast.py`: `CastClient` with connect/send/request/close, the `on_status`/
   `on_disconnect`/`log` keywords, reader and heartbeat threads, `CastError`.
8. `resources/lib/library.py`: `list_videos(dir)` (an empty listing when `dir` is missing or
   unreadable) and `resolve_file(dir, name)`.
9. `resources/lib/session.py`: `CastSession` (with its `log` and `client_factory` arguments) and
   `SessionManager` as specified above.

### Phase 3 — Kodi entry points and control plane
10. `resources/lib/control.py`: control server + client helpers.
11. `service.py`: insert `os.path.join(os.path.dirname(__file__), "resources", "lib")` at the
    front of `sys.path` before importing any `lib` module; startup (read settings through `kodi`),
    control server, `Monitor().waitForAbort()`, teardown.
12. `default.py`: the same `sys.path` insert before importing any `lib` module; `list`, `play`,
    `stop` modes.

### Phase 4 — probe tool, tests, docs
13. Make the `lib` modules importable outside Kodi: each `tests/test_*.py` and `tools/cast_probe.py`
    inserts `<repo>/plugin.video.diop/resources/lib` (resolved from `__file__`) at the front of
    `sys.path` before importing `proto`, `cast`, …; the `lib` modules import each other by flat
    name; no `__init__.py` files anywhere (`plugin.video.diop` is not a valid package name).
14. `tools/cast_probe.py` with the options above, running its own session steps over `CastClient`
    and `MediaServer`.
15. `tests/` using stdlib `unittest` (see Testing Strategy).
16. `docs/cast-notes.md` with the protocol facts the implementation fixes (namespaces, envelope
    fields, message shapes) and placeholder sections for the measurements and experiment answers
    to be filled during Manual Verification; update `README.md` Status with the add-on and how to
    install it (symlink `plugin.video.diop` into Kodi's add-ons directory, enable it, restart
    Kodi), qualify the "What it is" Yatse sentence so the README does not claim player-state
    mirroring as delivered, and list the stub stream, player-state mirroring, context-menu entry
    point and transport controls as follow-up work; update `docs/design.md` where this PoC settles
    an open question (including removing the Media server open question) or contradicts a note.

## Files to Modify

- `plugin.video.diop/addon.xml`, `default.py`, `service.py` (new)
- `plugin.video.diop/resources/settings.xml` (new)
- `plugin.video.diop/resources/lib/{const,kodi,library,proto,cast,media_server,session,control}.py` (new)
- `tests/test_{proto,cast,range_server,library,session,control}.py` (new)
- `tools/cast_probe.py` (new)
- `docs/cast-notes.md` (new), `README.md`, `docs/design.md`, `.gitignore`

## Trade-offs

- **Plugin + service in one add-on** rather than a long-lived plugin invocation or a detached
  helper process: the former would block Kodi's play resolution for the whole playback and the
  latter has no Python binary to launch inside Kodi. Two add-ons would split one install; one
  `addon.xml` with both extension points keeps it a single add-on.
- **Loopback HTTP control** rather than a file queue or a raw socket protocol: `urllib` and
  `http.server` are stdlib on both sides, and `/cast` can block until `LOAD` is acknowledged so
  Kodi can tell the user whether the cast started.
- **`setResolvedUrl(False)` + notification** rather than resolving a silent stub stream: keeps
  Kodi's player out of the PoC (explicitly deferred) and avoids a fake player in Kodi's UI.
- **Port 0 with route-derived bind address**: no port configuration, no collisions, works on a
  multi-homed machine through the `bind_host` override.
- **One active cast, fresh server/token per cast, closed at session end**: satisfies "serves only
  the file being cast" and makes stale sessions impossible; multiple TVs are deferred.
- **Listing only the extensions the Default Media Receiver documents, plus `.mov`** (`.mp4 .m4v
  .webm .ts .mov`, where `.mov` is an unverified MP4-family guess): MKV and other files are hidden
  until remux exists; the probe tool covers the MKV/HEVC experiment without widening the listing.
- **stdlib `unittest` instead of pytest** (not installed here, and no dev dependency is wanted).

## Documentation

- `docs/cast-notes.md` (new): namespaces, envelope fields, `CONNECT`/`LAUNCH`/`LOAD`/`MEDIA_STATUS`
  shapes, observed `MEDIA_STATUS` payloads, latencies, MKV/HEVC answer, envelope-field answer.
- `README.md`: Status — PoC add-on exists; how to install and configure it. Qualify the "What it
  is" Yatse sentence so it does not claim player-state mirroring, and list the stub stream,
  player-state mirroring, context-menu entry point and transport controls as follow-up work.
- `docs/design.md`: resolve the MKV/HEVC open question with the experiment's answer; remove the
  Media server open question (the add-on's own HTTP server is what this PoC builds); note the
  service+plugin split under Topology/Target and toolchain if the implementation settles it there.

## Testing Strategy

Automated, run from the repo root with `python3 -m unittest discover -s tests -v`:

- `test_proto.py`: encode/decode round-trip; varint values around 127/128/16383; multi-byte
  payload; unknown fields skipped; truncated frame and bad wire type raise `ProtoError`.
- `test_cast.py` (`CastClient` given a fake transport through `connect(sock=...)`): a frame split
  across two reads and two frames in one read both decode and reach the `on_status` callback; a
  `request()` completes from the payload carrying its `requestId` and raises `CastError` on
  timeout; a missed heartbeat (no `PONG` within `const.HEARTBEAT_TIMEOUT`, patched small so the
  test does not wait) invokes the `on_disconnect` callback.
- `test_range_server.py` (real `ThreadingHTTPServer` on `127.0.0.1` over a temp file): full GET
  200 with `Content-Length` and `Accept-Ranges`; `bytes=0-1`, `bytes=N-`, suffix range → 206 with
  correct `Content-Range`, `Content-Length` and body; range past EOF → 416 with `bytes */size` and
  `Content-Length: 0`; malformed and multi-range headers → full 200; wrong path / stale token →
  404; POST → 405; HEAD returns headers without body; `Content-Type` per extension.
- `test_library.py`: extension filter and sort; directories and dotfiles skipped; names with
  spaces and non-ASCII; missing or unreadable library dir → empty listing; `resolve_file` rejects
  `..`, separators and absent files.
- `test_session.py` with a fake cast client injected through `CastSession(...,
  client_factory=...)`: `start` → `LOAD` → `PLAYING` → `IDLE(FINISHED)` closes the server and sends
  receiver `STOP`; `stop()` sends media `STOP` then receiver `STOP` and is idempotent; `start` while
  active stops the first session; `LOAD` error or timeout raises `CastError` and cleans up; heartbeat
  disconnect cleans up and moves to `failed`; status reflects each state; the `diop: timing` line
  captured by the injected `log` callable is logged once when the first `PLAYING` status carries
  `currentTime: 0` and a later status reports `currentTime > 0`, and once with `none` when the cast
  ends before progress is ever seen.
- `test_control.py`: control server over loopback — `POST /cast` reaches the manager and returns
  ok/error; `GET /status`; `POST /stop`; client helpers report a clear error when `control.json`
  is missing.

Not automated (needs the real Streamer and the LAN), see Manual Verification.

## Manual Verification

1. **Install and enable.** Symlink `plugin.video.diop` into Kodi's add-ons directory, enable the
   add-on (which enables the service), set `library_dir` to a directory with the known-good
   H.264 + AAC MP4, keep `device_host` `192.168.2.157`, restart Kodi. Expected:
   `addon_data/plugin.video.diop/control.json` exists and kodi.log shows no `diop:` error. Not
   automated: needs a running Kodi with the add-on installed.
2. **Cast one MP4 end to end.** In Video add-ons → Diop pick the MP4. Expected: notification
   "Casting …", the Streamer starts it from the beginning and plays to the end, the TV returns to
   idle, and kodi.log has the `diop:` state, `MEDIA_STATUS` and timing lines. Not automated: needs
   the physical Streamer to decode and display.
3. **Second file, no stale session.** Pick another MP4 after the first finished; then start a
   third while the second is still playing. Expected: both play from the start with no error and
   the second stops when the third starts. Not automated: same device dependency.
4. **Stop.** While playing, pick "Stop casting". Expected: playback stops, the TV returns to
   idle, and `curl http://127.0.0.1:<port>/status` reports idle. Not automated: same device
   dependency.
5. **Record receiver notes.** From kodi.log's `diop:` lines copy the `MEDIA_STATUS` payloads, the
   `idleReason` values and the timing lines into `docs/cast-notes.md`. Not automated: the content
   is an observation the issue asks the human to write down.
6. **MKV/HEVC experiment.** Run `python3 tools/cast_probe.py 192.168.2.157 /path/file.mkv
   --content-type video/mp4` (then `video/webm`), and once with an HEVC file; record whether the
   Streamer plays it and into `docs/cast-notes.md`, answering the corresponding open question in
   `docs/design.md`. Not automated: a receiver behaviour question on real hardware.
7. **Envelope-fields experiment.** Repeat a probe cast with `--connect-payload bare` and with
   `--envelope minimal`; record which variants the Streamer accepts into `docs/cast-notes.md`.
   Not automated: same receiver dependency.

## Decisions

- AFK: Logging — the `lib` modules that log (`cast.py`, `media_server.py`, `session.py`) take a `log` callable as a plain argument: `service.py` supplies `kodi.log`, the probe prints, tests capture.
- AFK: `CastClient` callbacks — constructor keywords `on_status=None` and `on_disconnect=None`.
- AFK: `CastClient` test seams — `connect(sock=None)` uses a supplied pre-connected socket and skips the TCP open and TLS wrap; the heartbeat interval (5 s) and timeout (15 s) are the `const.py` constants `HEARTBEAT_INTERVAL` and `HEARTBEAT_TIMEOUT`, read by the heartbeat thread.
- AFK: Session client injection — `CastSession` takes `client_factory=CastClient`.
- AFK: Probe seam — `tools/cast_probe.py` runs its own session steps over `CastClient` and `MediaServer`; `CastSession` gains no path/MIME/connect-payload options.
- Implementation: The `log` callable has the signature `log(message, level="info")` (`level` one of `debug`/`info`/`warning`/`error`): `kodi.log` maps it to the `xbmc.LOG*` constants, the probe prints, tests capture.
- Implementation: `MediaServer(file_path, bind_host, content_type=None, log=None)` binds in its constructor and exposes `start()`/`stop()`; `detect_lan_ip()`/`resolve_lan_ip()` live in `media_server.py` (the plan placed `lan_ip` resolution in the media server section without naming a home for it). `lib/control.py` mirrors the shape with `ControlServer(manager, log=None)`.
- Implementation: Teardowns triggered from the `CastClient` threads (`IDLE` status, heartbeat/socket disconnect) run in their own thread, so the receiver `STOP` `request()` there never blocks the client's reader thread; `start()` and `stop()` run their teardown inline.
- Implementation: `library.usable_dir(library_dir)` added so `default.py` can tell an unset, missing or unreadable `library_dir` (notify "Set the library directory in Diop settings") from an existing empty one (empty listing).
- Implementation: `/stop` is bounded by `const.STOP_TIMEOUT` (5 s, media `STOP` plus IDLE wait) and `const.RECEIVER_STOP_TIMEOUT` (3 s, receiver `STOP`), keeping the whole stop inside the plugin's 10 s client timeout.
- Implementation: `docs/design.md` keeps the MKV/HEVC open question open, now pointing at `tools/cast_probe.py` and noting the listing hides MKV; its answer needs the physical Streamer (Manual Verification steps 5–7), so it could not be recorded from here.
