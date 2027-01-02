# UPnP Renderer Bridge Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/23

## Overview

Give Kodi a real player for a cast instead of a fake one: the add-on service also runs a minimal
UPnP MediaRenderer ("Diop (living-room TV)") that Kodi's `CUPnPPlayer` discovers as a remote
player, and whose AVTransport SOAP actions drive the existing `CastSession`. The TV still fetches
the file from diop's media server; Kodi keeps a `playertype: remote` player with live JSON-RPC
time/totaltime/speed, pause/seek/stop both ways and `getPlayingFile()` = the item path, and no stub
stream is involved. Measured in the #24 spike on Kodi 21.3 and 22.0-RC2
(`docs/cast-notes.md` → "Spike: minimal UPnP MediaRenderer on Kodi (issue #24)").

## Current State

- `plugin.video.diop/service.py:28-59` (`main`) reads settings once at startup, builds
  `kodi.KodiPlayerBridge` + `SessionManager`, starts `ControlServer` on `127.0.0.1:0`, writes
  `control.json` and waits for `xbmc.Monitor().waitForAbort()`. Nothing listens on the LAN except
  each cast's `MediaServer`.
- `plugin.video.diop/resources/settings.xml` has five settings (`library_dir`, `device_host`,
  `device_name`, `bind_host`, `ffmpeg_path`); no feature switch exists yet.
- `session.py` cannot be driven as a player: `CastSession.stop()` (`:198`) is the only transport
  method a caller outside the session can reach. Pause/resume only happen as a mirror of Kodi's
  stub events (`_send_media_command(kind)`, `:466`), `kodi_event(kind, url)` (`:444`) ignores
  anything that is not the stub URL, and there is no `seek`. `CastSession._handle_media_state`
  (`:379`) reads `currentTime` locally for logging only and stores neither position nor duration;
  `status()` (`:66`) answers `{"state", "file"}` only. `SessionManager` (`:538`) exposes `cast`,
  `stop`, `status`, `kodi_event`; `status()` (`:652`) is what the control server's `/status`
  returns.
- `cast.py:17-23` (`EXPECTED_REPLIES`) pins `LOAD`/`STOP`/`PLAY`/`PAUSE` → `MEDIA_STATUS` on the
  media namespace; `SEEK` is not listed and is therefore not validated.
- `format.classify(path)` (`format.py:193`) returns a `Plan(action, path, content_type, reason,
  duration)` and never raises; `prepare(path)` (`:229`) re-classifies and raises `FormatError` for
  a refusal. `CastSession._run_start` (`session.py:97-105`) always calls `self._prepare(path)` and
  always starts a `127.0.0.1` stub server when a duration is known (`:113-131`).
- `library.resolve_file(library_dir, name)` and `library.resolve_path(roots, path)` are the only
  two ways a name or a path becomes a castable file (hard rule in `AGENTS.md`).
- `media_server.resolve_lan_ip(bind_host, device_host)` (`media_server.py:226`) is how the cast
  picks the LAN interface address; `MediaServer`/`ControlServer` are the pattern for a
  `ThreadingHTTPServer` subclass wrapper (`ThreadingHTTPServer((host, 0), handler)`,
  `type("Bound...Handler", (Base,), {...})`, `daemon_threads`, named thread, idempotent `start()`,
  `stop()` joining the thread).
- `kodi.py` is the only `xbmc*` module: `notify` and `log` are what the renderer's failures need.
- `docs/design.md` already records the bridge (`## UPnP renderer bridge (issue #24: pass)`) with
  the two costs; `docs/cast-notes.md:364-497` has the measured SSDP/HTTP/SOAP/GENA payloads and the
  three protocol traps.

## Design

### Shape

Three new `xbmc`-free modules and one wiring change in the service:

```
service.py (setting on) ── starts ─┬─ ssdp.SsdpResponder   UDP :1900 multicast, alive/byebye, M-SEARCH
                                    ├─ renderer.RendererServer HTTP <lan-ip>:0  /dd.xml, /scpd/*, /ctrl/*, /evt/*
                                    └─ renderer.MediaRenderer  UPnP state + SOAP actions + GENA subscribers
                                           │  manager.cast/pause/resume/seek/stop/status, format.classify,
                                           │  library.resolve_path/resolve_file
                                           └── session.SessionManager (existing)
```

- `resources/lib/ssdp.py` — pure UDP: message builders and the responder thread. Uses `const` only.
- `resources/lib/upnp.py` — the device description and the three SCPD documents, SOAP request
  parsing (action name from `SOAPACTION`, arguments from the body), SOAP response and fault
  envelopes, GENA property-set XML and header parsing. Uses `const` only.
- `resources/lib/renderer.py` — `MediaRenderer` (transport state, action handlers, GENA
  subscribers, one 0.5 s watch thread) and `RendererServer` (the HTTP server). Uses `upnp`,
  `const`, `library`, `format`; talks to the cast only through `manager`, to the user only
  through an injected `notify(message)`, and classifies with the `ffmpeg` path from
  `settings()["ffmpeg_path"]`.

`const` gains the renderer's fixed facts: `RENDERER_FRIENDLY_NAME = "Diop (living-room TV)"`
(fixed, because the user writes it into `playercorefactory.xml`), the device type and the three
service types, `RENDERER_SUBSCRIPTION_TIMEOUT = 1800`, `RENDERER_ALIVE_INTERVAL = 20.0`,
`RENDERER_POLL_INTERVAL = 0.5`, and the SinkProtocolInfo string.

### Device identity, address and port

- UDN: `uuid.uuid5(uuid.NAMESPACE_DNS, socket.gethostname() + ":plugin.video.diop")` — stable
  across restarts on the machine, no file to keep in sync, unique per machine on the LAN.
  `service.py` computes it once and hands the same string to `upnp`'s `/dd.xml` builder (through
  `RendererServer`) and to `SsdpResponder`.
- Bind address: the LAN address from `media_server.resolve_lan_ip(bind_host, device_host)`, passed
  in by `service.py`. The HTTP server binds `(lan_ip, 0)` and exposes its bound port as `port`
  (like `MediaServer.port`/`ControlServer.port`); `service.py` builds `LOCATION` as
  `http://<lan_ip>:<RendererServer.port>/dd.xml`, and the 20 s `ssdp:alive` re-announces the
  current port.
- The SSDP socket binds `("", 1900)` with `SO_REUSEADDR` (and `SO_REUSEPORT` where present) so it
  shares the port with Kodi's own UPnP server, joins `239.255.255.250` on the LAN interface and
  sets `IP_MULTICAST_IF` to `<lan_ip>` for its sends (Kodi's `CurrentURI` can name the WSL
  vEthernet address `172.24.80.1`, which is why `CurrentURI` is only mined for the file name).

### SSDP (`ssdp.py`)

- `alive_messages(uuid, location, max_age)` → one `NOTIFY * HTTP/1.1` per NT (`upnp:rootdevice`,
  `uuid:<uuid>`, the device type, each of the three service types) with `HOST
  239.255.255.250:1900`, `CACHE-CONTROL: max-age=1800`, `LOCATION`, `NT`, `NTS: ssdp:alive`,
  `SERVER: <os>/<ver> UPnP/1.0 diop/<version>`, `USN`. `<os>/<ver>` is `platform.system()`/
  `platform.release()` and `diop/<version>` is `const.USER_AGENT` (stdlib `platform`, imported by
  `ssdp.py`; no new const is needed). `byebye_messages(uuid)` is the same with `NTS: ssdp:byebye`
  and no `LOCATION`/`CACHE-CONTROL`.
- `search_replies(uuid, location, st, max_age)` → the unicast `HTTP/1.1 200 OK` replies for one
  `M-SEARCH`: an empty list when `st` is not one of the device's NTs and not `ssdp:all`, one reply
  with `ST` = that NT and its matching `USN` when it is one of them, and for `ssdp:all` six replies,
  one per NT, each carrying that NT as its `ST` and its own `USN`.
- `SsdpResponder(uuid, location, lan_ip, log=None)`: `start()` (join group, send alive, thread
  `diop-ssdp`), `stop()` (byebye, close socket, join). The loop parses each datagram as text,
  answers `M-SEARCH` requests (method and `MAN: "ssdp:discover"`) and sends alive every
  `RENDERER_ALIVE_INTERVAL`. Kodi 21.3 never sends M-SEARCH and learns the renderer from
  `ssdp:alive` alone; Kodi 22 does both.

### HTTP surface (`upnp.py` + `RendererServer`)

| Request | Answer |
|---|---|
| `GET /dd.xml` | `200`, `text/xml`, the device description: `deviceType` `urn:schemas-upnp-org:device:MediaRenderer:1`, `friendlyName` `Diop (living-room TV)`, the UDN, the manufacturer/model, and the three `<service>` entries with their `serviceType`/`serviceId`/`controlURL` `/ctrl/<service>`/`eventSubURL` `/evt/<service>`/`SCPDURL` `/scpd/<service>.xml` |
| `GET /scpd/<service>.xml` | `200`, `text/xml`, the SCPD: `AVTransport:1` (GetTransportInfo, GetPositionInfo, GetMediaInfo, GetCurrentTransportActions, SetAVTransportURI, SetNextAVTransportURI, Play, Pause, Stop, Seek, Next, Previous, SetPlayMode + their arguments), `ConnectionManager:1` (GetProtocolInfo, GetCurrentConnectionIDs, GetCurrentConnectionInfo), `RenderingControl:1` (GetVolume, SetVolume, GetMute, SetMute). Evented variables: `AVTransport` `TransportState`/`TransportStatus`/`AVTransportURI`/`CurrentTrackURI`/`CurrentTrackDuration`/`CurrentTransportActions`; `ConnectionManager` `SourceProtocolInfo`/`SinkProtocolInfo`/`CurrentConnectionIDs`; `RenderingControl` `Volume`/`Mute`. Argument `relatedStateVariable` names and their `allowedValueList` spellings have to match what the handlers return (Platinum validates them). |
| `POST /ctrl/<service>` | the SOAP action named by `SOAPACTION: "<serviceType>#<Action>"`: `200` `text/xml` with `EXT:` and the `<u:ActionResponse>` envelope, or a `500` SOAP fault carrying a `UPnPError` (`errorCode`, `errorDescription`). Unknown service → `404`; unknown action → fault `401` Invalid Action; another method on `/ctrl/*` → `405`. |
| `SUBSCRIBE /evt/<service>` | `200` with `SID: uuid:<random>`, `TIMEOUT: Second-1800`; with `CALLBACK: <url>` and `NT: upnp:event` it registers a subscriber and posts the initial `NOTIFY` (`SEQ: 0`) with every evented property of the service; with only a `SID` it renews that subscription and answers the same `SID`. |
| `UNSUBSCRIBE /evt/<service>` | `200` for a known `SID`, `412` otherwise; drops the subscriber. |
| anything else | `404`. |

`RendererServer` follows the `MediaServer`/`ControlServer` pattern — `ThreadingHTTPServer` bound to
`(lan_ip, 0)` with `daemon_threads`, a `Bound...Handler` subclass, idempotent `start()`, `stop()`
joining its thread — and its thread is named `diop-renderer-http`.

SOAP parsing: `SOAPACTION` unquoted, the part after `#` is the action name; the body is parsed
with `xml.etree.ElementTree`, the first child of `Body` is the action element and its child
elements are the arguments by local tag name (`InstanceID`, `CurrentURI`, `CurrentURIMetaData`,
`Speed`, `Unit`, `Target`, `Channel`, `DesiredVolume`, `DesiredMute`, `NewPlayMode`,
`ConnectionID`). All handler answers are strings; the envelope escapes them. Every AVTransport
and RenderingControl action takes `InstanceID` and only `0` is accepted (else fault `718` Invalid
InstanceID). In `ConnectionManager`, `GetProtocolInfo` and `GetCurrentConnectionIDs` take no
arguments and `GetCurrentConnectionInfo` takes `ConnectionID` 0.

GENA notify: `NOTIFY <callback path> HTTP/1.1` with `HOST`, `CONTENT-TYPE: text/xml;
charset="utf-8"`, `CONTENT-LENGTH`, `NT: upnp:event`, `NTS: upnp:propchange`, `SID`, `SEQ`
(0 for the initial one, then incrementing, wrapping past 2^32-1 to 1) and a `<e:propertyset>` body
with one `<e:property>` per evented variable. Sends happen on a short-lived thread (`diop-gena`);
a failed send drops the subscriber, and a subscription older than its `TIMEOUT` is dropped on the
next notify. Kodi's `CALLBACK` URL path is `/<uuid>/urn:upnp-org:serviceId:<Service>` — it is
opaque to us, posted exactly as given.

### `MediaRenderer` — the AVTransport state machine

State under one lock: `uri`, `metadata`, `path` (the resolved local file), `title`, `duration`
(from classification), `transport` (the last reported UPnP state), `started` (whether `Play`
began playback for the loaded URI), `error` (the `TransportStatus` flag: `OK` /
`ERROR_OCCURED`), `volume`, `mute`, and the subscriber table.

`SetAVTransportURI(CurrentURI, CurrentURIMetaData)`:

1. Reset `error` to `OK` and remember `uri`/`metadata`/`title` — the spike's pitfall: a
   `TransportStatus` left at `ERROR_OCCURED` makes the next `PlayFile` fail in `GetTransportInfo`.
2. Drop the previous cast's state: clear `path`/`duration` and clear `started` (the derived-state
   table then reports `NO_MEDIA_PRESENT` for its "URI loaded, no playback started yet" row). The
   cast itself keeps running: Kodi always follows with `Play`, which supersedes the active cast
   through `SessionManager`.
3. Resolve the file: from the DIDL `<item id>` (base64 of the local path) through
   `library.resolve_path(roots, path)`, else from the percent-decoded last path segment of
   `CurrentURI` through `library.resolve_file(library_dir, name)`. `CurrentURI` points at Kodi's
   own UPnP server and may not be reachable from here; both routes use the allowlist helpers.
   Unresolvable → fault `716` Resource not found.

`Play(Speed)`: `Speed` outside `1`/`1/1` → fault `717`. No resolved `path` → fault `701`
Transition not available. If the active cast is this file and paused — `manager.status()["file"]`
equals `library.display_name(path)` and its `state` is `paused` — → set `started`,
`manager.resume()`, answer at once (the spike's second pitfall: a second cast closes the live
one). Otherwise classify with
`format.classify(path, ffmpeg=self._ffmpeg)` right here: `REFUSE` → call `notify(plan.reason)`
beside the log line, set `error = ERROR_OCCURED` and fault `701`, which is the measured path that
makes Kodi show "Playback failed" beside diop's notification naming the codec.
An accepted plan sets `started` and starts the cast on a `diop-renderer-cast` thread —
`manager.cast(path, title=title, start_time=0.0, duration=plan.duration, prepared=plan,
stub=False)` — and answers `{}` at once; `GetTransportInfo` reports `TRANSITIONING` until the
session reaches `playing`. A cast that fails later logs the error, calls `notify(message)` and
sets `error = ERROR_OCCURED` (the derived table reports `STOPPED` from the session's `failed`
state) so Kodi's wait ends.

`Pause` answers `{}` after `manager.pause()`, and `PAUSED_PLAYBACK` comes from the derived table
once the session state reaches `paused`. `Stop` answers `{}` after `manager.stop()` (Kodi sends
`Stop` up to three times; `manager.stop()` is idempotent), and `STOPPED` likewise comes from the
derived table. Action handlers never write `transport` directly — it is the last value the derived
table reported. `Seek(Unit, Target)`: `REL_TIME` and `ABS_TIME` (both absolute positions in the
track), `Target` parsed as `H:MM:SS(.fff)` or plain seconds; other units → fault `710`, unparsable
target → fault `711`, a cast with no media session yet → fault `701`; then `manager.seek(seconds)`.
`Pause`/`Stop`/`Seek` turn a manager reply carrying `ok: False` into a SOAP fault `701` (log the
error, call `notify`) instead of answering `{}`. `GetCurrentTransportActions` answers
`Play,Pause,Stop,Seek`. `Next`/`Previous`/`SetNextAVTransportURI` → fault `701` (no queue), and
`SetPlayMode` is fault `712` unless `NORMAL`.

Derived transport state (recomputed from `manager.status()` on every `GetTransportInfo` and on the
watch tick):

| session state | reported `CurrentTransportState` |
|---|---|
| no URI / nothing resolved | `NO_MEDIA_PRESENT` |
| URI loaded, no playback started yet (`started` false, whatever the session state) | `NO_MEDIA_PRESENT` |
| `idle`, `failed`, `stopping`, **or a cast that ended while a URI is loaded** | `STOPPED` |
| `connecting`, `launching`, `loading` | `TRANSITIONING` |
| `playing` | `PLAYING` |
| `paused` | `PAUSED_PLAYBACK` |
| `buffering` | the last reported state when it is `PLAYING` or `PAUSED_PLAYBACK`, else `TRANSITIONING` |

The `started` flag (`Play` sets it for the loaded URI, `SetAVTransportURI` clears it) is what
separates the second row from `STOPPED` when a previous cast is still running or the session
rests at `idle`. `GetTransportInfo` answers `CurrentTransportState` from this table,
`CurrentTransportStatus` `OK` or `ERROR_OCCURED` from `error`, and `CurrentSpeed` `1`.

`GetPositionInfo` answers `Track` 1, `TrackDuration` (the session's duration, else the
classification's, `H:MM:SS`), `TrackMetaData` and `TrackURI` echoed back (Kodi's `FollowQueue`
reads them), `RelTime` from the session's last reported `currentTime`, `AbsTime`
`NOT_IMPLEMENTED`, `RelCount`/`AbsCount` `2147483647`. `GetMediaInfo` answers `NrTracks` 1,
`MediaDuration`, `CurrentURI`, `CurrentURIMetaData`, empty `NextURI`/`NextURIMetaData`,
`PlayMedium` `NETWORK`, `RecordMedium`/`WriteStatus` `NOT_IMPLEMENTED`.
`ConnectionManager.GetProtocolInfo` answers `Source: ""` and `Sink: "http-get:*:*:*"` followed by
the spike's per-type entries (`http-get:*:video/mp4:*`, `video/x-matroska`, `video/webm`,
`video/mp2t`, `audio/mpeg`, `audio/wav`, …) — the 4th field `*` is what `PLT_ProtocolInfo::Match`
matches Kodi's `DLNA.ORG_PN=…` resource against. `GetCurrentConnectionIDs` → `0`;
`GetCurrentConnectionInfo` → `RcsID 0`, `AVTransportID 0`, `ProtocolInfo ""`,
`PeerConnectionManager ""`, `PeerConnectionID -1`, `Direction Output`, `Status OK`.
`RenderingControl` stores `Volume` (default 100) and `Mute` (default 0) and answers them back;
`SetVolume`/`SetMute` call `notify_subscribers("RenderingControl")` when the stored value
changes. Nothing is mapped to the Cast receiver's volume in this issue (the volume decision is
#7's; Kodi sends `SetVolume Master 100` once).

Notifications: `start()` runs one `diop-renderer` watch thread calling `poll()` every
`RENDERER_POLL_INTERVAL`; `poll()` recomputes the derived state and, when it changed, calls
`notify_subscribers("AVTransport")` with the AVTransport properties. `GetTransportInfo` also
computes it on demand from `manager.status()` — no state is held only in the watcher, so the
answer is never stale. `stop()` ends the thread.

### Session and manager additions (`session.py`)

- `CastSession` keeps what UPnP needs, updated under `self._lock` in `_handle_media_state`:
  `_current_time` (`status["currentTime"]`, initial `0`), `_duration` (`status["media"]["duration"]`
  when present, kept once known, initial `None`). `status()` (`:66`) returns `{"state", "file",
  "current_time", "duration"}` — the control server's `/status` gains the two keys and stays a
  valid answer. No `path` key is added: the renderer identifies its own cast by comparing
  `status()["file"]` with `library.display_name(path)` (same-basename files collide), and
  `SessionManager.status()`'s no-cast answer gains the same two keys:
  `{"state": const.STATE_IDLE, "file": None, "current_time": 0, "duration": None}`.
  The existing exact-dict `status()`/`manager.status()` assertions in `tests/test_session.py` are
  updated along with the new cases.
- `CastSession.pause()`, `resume()`, `seek(seconds)` and `stop()` are the player surface. A new
  `_transport_request(kind, **extra)` sends one media `PAUSE`/`PLAY`/`SEEK
  {"currentTime": seconds}` request under `_mirror_lock` with `MEDIA_COMMAND_TIMEOUT`, raising
  `CastError` when there is no media session; `_send_media_command(kind)` (`:466`) becomes the
  thread wrapper over it. `cast.py`'s `EXPECTED_REPLIES` gains `(NS_MEDIA, "SEEK"):
  ("MEDIA_STATUS",)`.
- `CastSession.start(..., prepared=None, stub=True)`: `prepared` skips `self._prepare` in
  `_run_start` (the renderer already classified the file, and the two verdicts should not be able
  to disagree); `stub=False` skips the `127.0.0.1` stub server and leaves `_stub_url` None — the
  bridge gives Kodi a real player, so there is nothing for the stub to be fetched by. `_run_start`
  keeps two independent conditions: the stub server starts only when `stub` is true *and* the
  reported duration is known; the `diop: no stub player for %s: its duration is unknown` line is
  logged only when `stub` is true and the duration is unknown; and the returned `"duration"` is the
  known duration whatever `stub` is.
- `SessionManager.cast(path, title=None, start_time=0.0, duration=None, prepared=None, stub=True)`
  forwards both, and `SessionManager.pause()`, `resume()`, `seek(seconds)` forward to the active
  session's method, answering `{"ok": False, "error": ...}` when there is no loaded cast and
  `{"ok": True}` otherwise — the same result shape as `stop()` (`:637`). Like `stop()`, each wraps
  the forwarded call in `try/except Exception` and returns `{"ok": False, "error": str(error)}`, so
  a `CastError` from `_transport_request` (no `mediaSessionId` yet, an `EXPECTED_REPLIES` mismatch,
  a closed connection) never escapes into the SOAP handler.

### Service wiring (`service.py`)

- `kodi.settings()` gains `"upnp_bridge": addon.getSettingBool("upnp_bridge")` (new boolean setting
  in `settings.xml`, default false, and `kodi.py`'s `settings()` returns it).
- `main()` with the setting on: resolve `lan_ip = media_server.resolve_lan_ip(bind_host,
  device_host)`, compute the `udn` from the uuid5 formula, build `MediaRenderer(manager,
  library_dir, roots=lambda: kodi.cast_roots(library_dir), ffmpeg=settings["ffmpeg_path"],
  notify=kodi.notify, log=kodi.log)`, start `RendererServer(renderer, lan_ip, udn=udn,
  log=kodi.log)`, build `location = "http://%s:%d/dd.xml" % (lan_ip, server.port)` from the
  server's bound port and start `SsdpResponder(udn, location, lan_ip, log=kodi.log)`, and log one
  info line naming the friendly name and location. That startup runs
  in its own `try/except Exception`: a failure (a bad `device_host` from `resolve_lan_ip`, a busy
  UDP 1900 socket) logs at `error`, calls `kodi.notify` and leaves the bridge off with the
  control server still running. The `finally` stops only what started: SSDP, the renderer server
  and the renderer before the control server, in that order. With the setting off nothing changes.
- diop does not configure Kodi's UPnP settings: the user enables them (README). The three key
  names are already recorded in the repo docs and are readable; Manual Verification step 1 only
  confirms they are enabled on the box. The bridge ships no startup warning when they are off: the
  existing `diop: UPnP renderer bridge on, …` info line and the README are the channel.

## Implementation Steps

1. `const.py`: renderer name, device/service types, timeouts, the SinkProtocolInfo string.
2. `upnp.py`: device description, SCPDs, SOAP parse/response/fault, GENA headers and property-set.
3. `ssdp.py`: message builders and `SsdpResponder`.
4. `session.py` + `cast.py`: position/duration in `status()`, `pause`/`resume`/`seek`,
   `prepared`/`stub` on `start`/`cast`, `SEEK` in `EXPECTED_REPLIES`.
5. `renderer.py`: `MediaRenderer` (state, action handlers, subscribers, `poll`, watch thread) and
   `RendererServer`.
6. `kodi.py` + `settings.xml`: the `upnp_bridge` setting; `service.py`: start/stop the three
   pieces when it is on.
7. Tests: `tests/test_upnp.py` (new), `tests/test_ssdp.py` (new), `tests/test_renderer.py` (new),
   `tests/test_session.py` (the new session/manager methods and the updated exact-dict
   assertions), `tests/test_cast.py` (the `SEEK` entry in the `EXPECTED_REPLIES` pin),
   `tests/test_kodi.py` (`upnp_bridge` from the fake add-on), and a `getSettingBool` on the shared
   fake `Addon` in `tests/fake_xbmc.py`.
8. Version bump (`addon.xml` + `changelog.txt` top section, user-facing), rewriting `addon.xml`'s
   `<description>` so it no longer ends "Proof of concept: no discovery, no seek mirroring yet".
9. Docs: `README.md`, `docs/design.md`, `docs/cast-notes.md`, `AGENTS.md`.
10. `python3 -m unittest discover -s tests` and `python3 tools/build_repo.py --out dist`.

## Files to Modify

- `plugin.video.diop/resources/lib/const.py`
- `plugin.video.diop/resources/lib/upnp.py` (new)
- `plugin.video.diop/resources/lib/ssdp.py` (new)
- `plugin.video.diop/resources/lib/renderer.py` (new)
- `plugin.video.diop/resources/lib/session.py`
- `plugin.video.diop/resources/lib/cast.py`
- `plugin.video.diop/resources/lib/kodi.py`
- `plugin.video.diop/service.py`
- `plugin.video.diop/resources/settings.xml`
- `plugin.video.diop/addon.xml`, `plugin.video.diop/changelog.txt`
- `tests/test_upnp.py`, `tests/test_ssdp.py`, `tests/test_renderer.py` (new),
  `tests/test_session.py`, `tests/test_cast.py`, `tests/test_kodi.py`, `tests/fake_xbmc.py`
- `README.md`, `docs/design.md`, `docs/cast-notes.md`, `AGENTS.md`

## Trade-offs

- **One renderer in the add-on, off by default**, rather than a separate helper program: it shares
  `CastSession`, the media server, `library.resolve_path` and the service's lifetime, and the
  spike showed the whole thing is stdlib. The cost is code size in the service (three modules) and
  a LAN listener that exists whenever the setting is on.
- **HTTP on an ephemeral port with 20 s `ssdp:alive`** rather than a fixed port: no conflict with
  anything else on the machine, and Kodi re-reads the description from every alive announcement.
  The cost is that a device description cached while the add-on was off points at a dead port
  until the next alive or subscribe fails.
- **Classification inside `Play`, cast start on a worker thread**: it is what makes a refused
  codec answer SOAP fault `701` at `Play` (measured: Kodi shows "Playback failed" and diop's
  notification names the codec) without holding a SOAP request open for the receiver. The cost is
  that `Play` blocks for one `ffprobe` (~0.1 s on a local file, up to `FFPROBE_TIMEOUT` 15 s on a
  stalled one); Kodi's `PlayFile` wait is ~10 s, so a pathologically slow probe fails the play
  instead of the cast. The fallback, if that ever bites, is answering `Play` at once and letting
  the failure surface as `STOPPED` + `ERROR_OCCURED`.
- **GENA with individual evented variables**, not `LastChange`: it is what the spike measured
  working on both Kodi versions, and Omega reads `SinkProtocolInfo` from it.
- **The watch thread derives UPnP state from `manager.status()`** instead of the session pushing
  callbacks: the session stays unaware of UPnP, and `GetTransportInfo` recomputes on demand so the
  reported state never depends on the watcher. The cost is a 0.5 s poll in the service while the
  bridge is on.

## Decisions

- Kodi's DLNA library server being on while the bridge is enabled is **accepted on purpose**
  (recorded in `docs/design.md` and `AGENTS.md` in this PR): `services.upnpserver` is a hard
  dependency of Kodi's UPnP controller, diop does not configure or use that server, and diop's own
  HTTP servers keep the one-resource rule.
- GENA `SUBSCRIBE`/initial `NOTIFY` is part of the implementation, not optional: the dev box runs
  Kodi 21.3 Omega, which never calls `ConnectionManager.GetProtocolInfo`.
- The renderer's friendly name is the fixed constant `Diop (living-room TV)`, not a setting,
  because the user writes it into `playercorefactory.xml` by hand.
- The on-screen OSD/scrubber gap is accepted; the stub-stream chain `#5 → #6 → #7 → #8 → #9`
  stays the fallback if a real on-screen OSD/scrubber is ever required (recorded in
  `docs/design.md`).

## Documentation

- `README.md`: a "UPnP renderer bridge (optional)" section — the `upnp_bridge` setting, the three
  Kodi settings it requires (`services.upnp`, `services.upnpserver`, `services.upnpcontroller`),
  the fact that this turns on Kodi's DLNA library server on the LAN, the `playercorefactory.xml`
  rule matching `player="Diop (living-room TV)"` (user-created; diop ships none), "Play using…" as
  the per-item route, and the two known limits (no on-screen OSD/scrubber; Yatse/JSON-RPC
  transport and times work). Also update the lines the bridge makes stale: add `upnp_bridge` to
  the configure steps' settings list; the service now also owns the LAN renderer server and the
  SSDP responder (`:64`); the intro's "No discovery yet." and "seeking is not mirrored yet"
  (`:18-19`); and "What it is" (`:149`) with its Follow-up lines (`:154-155`), now that seek is
  mirrored and discovery exists.
- `docs/design.md`: the bridge section stops being a candidate and becomes the implemented route;
  record that GENA is part of it and that the DLNA server is accepted. Correct the lines the
  bridge falsifies: Topology (`:28-29`, the service now also runs the LAN renderer server and the
  SSDP responder), Playback (`:76-77`, media `SEEK` is now sent and `PLAY`/`PAUSE` no longer come
  only from the stub mirror), and the "What is mirrored today" / "**Deferred:** seek mirroring"
  paragraph (`:128-138`).
- `docs/cast-notes.md`: fill in the implementation's own measured run — the first real
  `SetAVTransportURI`/`Play`/`GetPositionInfo` exchange with the add-on's renderer, a seek, and a
  refused file's fault — and record anything new the Streamer or Kodi does (the spike section
  stays as the spike).
- `AGENTS.md`: layout (the three modules and their dependencies: `ssdp.py`/`upnp.py` use `const`
  only, `renderer.py` uses `upnp`, `library`, `format`, `const`; `service.py` also starts the
  renderer, and its layout line (`:42-43`) is no longer just the media server and the Cast
  session), the dependency lines, the `upnp_bridge` setting in the layout line for
  `settings.xml`, the `/status` keys in the `control.py` line (`:62-63`), the `SEEK` entry in the
  `EXPECTED_REPLIES` rule (`:114-116`), the mirror conventions moving behind `_transport_request`
  (`:120-124`), the HTTP-servers rule gaining `RendererServer` and its `diop-renderer-http` thread
  (`:129-132`), the new `info`-level lines in the visible-without-debug list (`:103-107`), the LAN
  trust boundary's "when it ships" (`:165-166`), and the renderer's tests in the test notes.

## Testing Strategy

Automated, from the repo root with `python3 -m unittest discover -s tests`:

- `tests/test_upnp.py` — the device description and each SCPD parse with
  `xml.etree.ElementTree` and declare the services, control/event/SCPD URLs and the evented
  variables; SOAP action extraction from `SOAPACTION` (quoted and unquoted, per service); argument
  parsing from a real `SetAVTransportURI`/`Seek`/`SetVolume`/`SetPlayMode` body via `subTest`, and
  an argument-less `ConnectionManager.GetProtocolInfo` body parsing to no arguments; an argument
  value containing `&`/`<` round-trips escaped in a response envelope; the fault envelope carries
  the error code and description; the GENA property set escapes values and names the properties;
  `SUBSCRIBE` header parsing (`CALLBACK`, `NT`, `SID`, `TIMEOUT` with and without `Second-`).
- `tests/test_ssdp.py` — `alive_messages` produces one message per NT with the right `NT`/`USN`
  and `LOCATION`; `byebye_messages` omits `LOCATION`; `search_replies` answers a matching `ST`
  with that `ST` and its matching `USN` and `ssdp:all` with six replies, one per NT bearing that
  NT as `ST` and its own `USN`, and nothing for an unrelated `ST`; the responder's request handling
  answers one M-SEARCH datagram with a unicast reply (drive the handler function directly, not the
  socket, so it runs anywhere).
- `tests/test_renderer.py` — `MediaRenderer` against a fake manager (recording
  `cast/pause/resume/seek/stop`, a settable `status()`) and a temp library dir:
  `SetAVTransportURI` resolves the path from the DIDL `<item id>` base64 and from a percent-encoded
  URI basename, resets `TransportStatus` to `OK` after a failed `Play`, and faults `716` for a name
  outside the library, an `escape://` URI and a directory; `Play` faults `717` for a speed other
  than 1, `701` without a URI, `701` for a refused file (a temp library file with an unsupported
  extension such as `film.avi`, which `format.classify` refuses on the extension before probing,
  with `notify` called with the plan's `reason`), resumes instead of re-casting when paused —
  after which `GetTransportInfo` reports the session's `PLAYING`/`PAUSED_PLAYBACK`, not
  `NO_MEDIA_PRESENT` — and otherwise calls `cast(path, title, 0.0, duration, prepared=…,
  stub=False)` with the classification's values; `Pause`/`Stop`/`Seek` turn a manager reply of
  `{"ok": False, "error": "…"}` into a SOAP fault `701` instead of `{}`; every row of the
  derived-state table by `subTest`, including `buffering` after `playing` vs after `loading` and a
  cast that ended while a URI is loaded; `GetPositionInfo` formats `H:MM:SS` for
  `RelTime`/`TrackDuration`, echoes `TrackURI`/`TrackMetaData`, and answers `NOT_IMPLEMENTED` for
  `AbsTime`; `Pause`/`Stop`/`Seek` map onto the fake manager; `Seek` faults `710` for a bad unit,
  `711` for a bad target and `701` when the manager reports no session; `GetProtocolInfo` called
  with an argument-less body (no `InstanceID`, no fault `718`) contains the wildcard and the
  per-type entries; `GetVolume`/`SetVolume`/`GetMute`/`SetMute` store and echo; `SetPlayMode`
  answers `{}` for `NORMAL` and faults `712` otherwise; `InstanceID` other than 0 faults `718` on
  an AVTransport or RenderingControl action, and an unknown action `401`;
  `subscribe` returns a `SID`, `poll()` after a state change notifies each subscriber's callback
  with the AVTransport properties and does not notify twice for the same state, while a failed
  callback drops the subscriber; `UNSUBSCRIBE` of an unknown `SID` is `412`.
- `tests/test_renderer.py` (same file, over a real socket like `tests/test_range_server.py` does
  for `MediaServer`) — `RendererServer`: `GET /dd.xml` and each SCPD `200` `text/xml`,
  `POST /ctrl/AVTransport` with `SOAPACTION` `200` and the response envelope, a refused `Play`
  `500` with a `UPnPError` body, an unknown path `404`, `PUT /ctrl/AVTransport` `405`, and
  `SUBSCRIBE /evt/ConnectionManager` posting the initial `NOTIFY` (with `SinkProtocolInfo`) to a
  local listener socket, then `UNSUBSCRIBE` `200`.
- `tests/test_session.py` — `status()` carries `current_time`/`duration` once a `MEDIA_STATUS`
  arrives (and the existing exact-dict `status()`/`manager.status()` assertions are updated with
  the new keys); `pause()`/`resume()`/`seek(seconds)` send media `PAUSE`/`PLAY`/`SEEK` with the
  current `mediaSessionId` and `SEEK`'s `currentTime`, raise `CastError` before the `LOAD` reply,
  and `SessionManager`'s wrappers answer `{"ok": False, "error": …}` without a loaded cast and
  `{"ok": False, "error": …}` when the forwarded call raises `CastError`;
  `start(..., stub=False)` creates no stub server, answers `stub_url: None` together with the known
  `duration`, and logs neither the stub line nor the "no stub player … its duration is unknown"
  line; `start(..., prepared=…)` does not call the `prepare` seam and serves the prepared content
  type/duration.
- `tests/test_cast.py` — the `EXPECTED_REPLIES` pin gains a `SEEK` case beside `PLAY`/`PAUSE`
  (`(const.NS_MEDIA, "SEEK")` → `("MEDIA_STATUS",)`), plus a wrong-reply-type case (a reply of
  another type to `SEEK` raises `CastError`).
- `tests/test_kodi.py` — `settings()` returns `upnp_bridge` from the fake add-on's
  `getSettingBool`.

## Manual Verification

Run on the Kodi box (Windows, Kodi 21.3 Omega) with the Streamer at `192.168.2.157`, the bridge
setting on and `services.upnp*` enabled, because none of this can be exercised without Kodi's
controller and the physical receiver:

1. **Discovery** — restart Kodi: `kodi.log` shows `created player Diop (living-room TV)` and the
   add-on logs one `diop: UPnP renderer bridge on, "Diop (living-room TV)" at http://…/dd.xml`
   line; `Settings.GetSettingValue` answers `true` for `services.upnp`, `services.upnpserver` and
   `services.upnpcontroller`; the renderer appears under "Play using…" on a library video. Not
   automated: it is Kodi's controller that has to find it.
2. **Play through the renderer** — set the `playercorefactory.xml` rule and play a library video:
   the TV plays it, `Player.GetActivePlayers` reports `playertype: remote`, `Player.GetProperties`
   advances `time`/`percentage` with the right `totaltime`, and `Player.GetItem.file` is the item
   path. Record the exchange in `docs/cast-notes.md`. Not automated: needs Kodi and the TV.
3. **Both ways** — pausing with Yatse pauses the TV within ~1 s and pausing on the TV flips
   Yatse's state; `Player.Seek {"seconds": 30}` moves the TV and the reported `time` matches;
   `Player.Stop` ends the cast and closes the player; the cast running to `FINISHED` closes Kodi's
   player. Not automated for the same reason.
4. **A refused file** — play a DTS-only MKV through the renderer: diop's notification names the
   codec, Kodi shows "Playback failed", the player list stays empty, and the next play works
   (which is what the `TransportStatus` reset guards). Not automated: it is Kodi's error path.
5. **The Kodi 22 sanity check** — the same steps against the 22.0-RC2 nightly in a portable profile
   (`docs/cast-notes.md` → "Kodi 22 nightly: how to run it without touching the 21.3 profile"), to
   be sure nothing depends on Omega-only behaviour. Not automated: two Kodi versions, one box.

## Open Questions

- **`GetPositionInfo.RelTime` never advances** (`MediaRenderer` → `GetPositionInfo`, and
  `CastSession._current_time`): the receiver pushes no further `MEDIA_STATUS` during a cast, so the
  last reported `currentTime` stays frozen and Kodi's `time`/`percentage` never move. Decide the
  position source: interpolate from a play-start monotonic stamp plus `currentTime` anchors (reset
  on pause/seek), inside `MediaRenderer` or `CastSession`, or have the watch thread poll media
  `GET_STATUS` (a new `EXPECTED_REPLIES` entry and a ~0.5 s request to the receiver).
- **The derived-state table answers `STOPPED` in the window right after `Play`**: its `idle` row
  contradicts the plan's own claim that `GetTransportInfo` reports `TRANSITIONING` until the cast
  reaches `playing`. Decide whether to apply the fix: add a cast-requested/pending flag set by
  `Play` (cleared when the session reports a state or the cast fails or ends) and an explicit
  table row — `started` with a pending cast and session `idle` → `TRANSITIONING` — so the window
  never reports `STOPPED`.
- **`Play` identifies the running cast by base name** (`Play(Speed)` resume condition, and
  `SessionManager.status()`): a paused cast of a same-named file in another folder or source is
  resumed instead of casting the selected file, and `## Decisions` does not record the collision.
  Decide whether to apply the fix: either carry the resolved real path in `status()` (a key the
  plan currently declines to add) and compare that in the renderer, or record the collision and
  its consequence (a `Play` on a colliding file resumes the other file's cast) as an explicit
  accepted risk in `## Decisions`.
