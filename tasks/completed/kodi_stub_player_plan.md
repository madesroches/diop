# Kodi Stub Player Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/6

## Overview

While casting, Kodi has no player, so a remote (Yatse) sees nothing and cannot control anything.
Give Kodi a real, silent player for the item being cast: the service serves a synthetic silent WAV
stub whose duration is the item's real duration, the plugin resolves (or plays) a listitem with the
item's title, art and duration pointing at that stub, and the Cast session's `PLAYING`/`PAUSED`/
`IDLE` and the Kodi player's start/pause/resume/stop drive each other. The stub is generated on the
fly from a 44-byte WAV header plus `0x80` fill.

## Current State

- `plugin.video.diop/resources/lib/session.py:67-94` — `CastSession.start(path, title, start_time)`
  returns `None`; `_run_start` (`:92`) prepares the file, starts one `MediaServer` around
  `prepared.path`, connects, launches and sends `LOAD`, and keeps nothing else. `_handle_media_state`
  (`:338-370`) maps `MEDIA_STATUS` to session states; `IDLE` tears down via `_teardown_async` →
  `_do_teardown` (`:247`) → `_send_receiver_stop` + `_close_resources` (`:269`). `_handle_start_failure`
  (`:168`) and `stop()` (`:178`) share the same teardown. `SessionManager.cast` (`:430`) returns
  `{"ok": True}` or `{"ok": False, "error": ...}`.
- `plugin.video.diop/resources/lib/media_server.py:66-176` — `MediaHandler` serves one file from
  disk (`file_path`, `size`, `content_type`, `url_path` class attributes) with `GET`/`HEAD`, exact
  path match, `Range` and 64 KiB chunks; `MediaServer.__init__` takes `file_path`, derives `size`
  from `os.path.getsize` and binds `(bind_host, 0)`.
- `plugin.video.diop/resources/lib/format.py:18` — `Prepared` is `(path, content_type, temp_dir)`;
  `prepare` (`:317`); `classify` (`:176`) runs `ffprobe` (`-show_format -show_streams`) and throws
  the probe's `format.duration` away.
- `plugin.video.diop/resources/lib/control.py:71-91` — `/cast` takes `path`, `title`, `start_time`
  and answers `self.manager.cast(...)` verbatim; `cast_url` (`:213`) builds
  `?mode=cast&path=…[&title=…][&start_time=…]`; `cast_path` (`:223`) POSTs the body.
- `plugin.video.diop/default.py:36-40` — `_finish(handle)` calls
  `xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())` whenever `handle >= 0`, so every
  cast ends Kodi with no player. `_cast` (`:60`) notifies and ignores the `/cast` reply. `_list`
  (`:42`) builds `xbmcgui.ListItem(name)` items with no art or duration.
- `plugin.video.diop/resources/lib/kodi.py` — no `xbmc.Player` callbacks, no `Player.PlayPause`,
  no `play`; `listitem_target` (`:115`) returns `{"path", "title"}`, `playing_target` (`:154`)
  returns `{"player_id", "path", "title", "start_time"}`.
- `plugin.video.diop/resources/lib/cast.py:17-22` — `EXPECTED_REPLIES` pins the reply type for
  `LOAD`, media `STOP` and receiver `STOP` only; `PLAY`/`PAUSE` have never been sent.
- `plugin.video.diop/service.py:25-35` — the service builds one `SessionManager` and never looks at
  Kodi's player. `plugin.video.diop/resources/lib/control.py:120` (`ControlServer`) is the only
  loopback server; `media_server.MediaServer` binds the LAN address.
- `docs/design.md` "Control (Yatse stays working)" and "Open questions" describe the stub and the
  cast↔Kodi mirror as planned; `README.md` "Follow-up work" and the add-on description still say
  "no player state yet".
- Tests: `tests/test_format.py:137` builds a `Plan` directly and `tests/test_session.py` asserts
  `manager.cast(...) == {"ok": True}`; `tests/fake_xbmc.py` has no `xbmc.Player` and its `ListItem`
  records only `label`.

## Design

### The stub stream: silent PCM WAV

A canonical 44-byte RIFF/WAVE header for 8-bit **unsigned** mono PCM at 8000 Hz (silence byte
`0x80`), followed by `samples = round(duration * 8000)` data bytes rounded up to an even count
(RIFF chunk padding; one extra sample is 125 µs of silence). For 8-bit mono, `byte_rate` equals the
sample rate and `block_align` is 1, so the whole file is:

| Offset | Bytes | Content |
|---|---|---|
| 0 | 4 | `RIFF` |
| 4 | 4 | `36 + data_size` (little-endian uint32) |
| 8 | 4 | `WAVE` |
| 12 | 4 | `fmt ` |
| 16 | 4 | `16` |
| 20 | 2 | `1` (PCM) |
| 22 | 2 | `1` (mono) |
| 24 | 4 | `8000` (sample rate) |
| 28 | 4 | `8000` (byte rate) |
| 32 | 2 | `1` (block align) |
| 34 | 2 | `8` (bits per sample) |
| 36 | 4 | `data` |
| 40 | 4 | `data_size` |
| 44 | `data_size` | `0x80` fill |

`size = 44 + data_size`; 8000 bytes per second means a 2-hour film advertises 57.6 MB but never
exists on disk, and a `Range` request at any offset is either a slice of the header or
`b"\x80" * n`. Duration is the `data` chunk size (no per-frame timing to get wrong), seeking is a
byte offset, and nothing decodes or encodes anything: no ffmpeg, no temp file. The uint32 chunk
sizes cap a stub at ~149 hours: the clamp is `MAX_DATA_SIZE = 4294967258`, the largest **even**
data size whose `36 + data_size` still fits a uint32, and the even round-up is applied *before*
the clamp, so a clamped value is always one `wav_header` accepts. A duration over the cap is
clamped through `data_size_for`'s `log` callable at `warning` (no film is that long).

`resources/lib/stub.py` (new; imports `const` only), with the `log(message, level="info")`
callable and `_silent` default the other lib modules use:

```python
HEADER_SIZE = 44
CHUNK_SIZE = 64 * 1024
SILENCE_BYTE = b"\x80"
MAX_DATA_SIZE = 4294967258   # largest even data_size with 36 + data_size <= 0xFFFFFFFF

def _silent(message, level="info"):
    pass

class StubError(Exception): ...

def wav_header(data_size, sample_rate=const.STUB_SAMPLE_RATE): ...   # 44 bytes, raises StubError
                                                                    # when 36 + data_size > 0xFFFFFFFF
def data_size_for(duration, sample_rate=const.STUB_SAMPLE_RATE, log=None): ...
    # StubError if duration is not finite > 0 (this is the only place the check lives);
    # even sample count rounded up, then clamped to MAX_DATA_SIZE (warning when clamped)
class SilenceStub:
    """A synthetic silent WAV of duration seconds: size, content_type, name, iter_range."""
    content_type = const.STUB_CONTENT_TYPE
    name = const.STUB_NAME
    def __init__(self, duration, sample_rate=const.STUB_SAMPLE_RATE, log=None): ...
        # data_size = data_size_for(duration, sample_rate, log); StubError comes from there
    self.size = HEADER_SIZE + data_size
    def iter_range(self, start, length): ...  # yields bytes, header slice then 0x80 fill, <= 64 KiB
```

`log=None` defaults to `_silent` inside `data_size_for` (`log_fn = log or _silent`) and is threaded
through `SilenceStub.__init__`, so a clamped duration warns only when a caller passes a logger.

`const` gains `STUB_SAMPLE_RATE = 8000`, `STUB_CONTENT_TYPE = "audio/wav"`, `STUB_NAME = "stub.wav"`,
`MEDIA_COMMAND_TIMEOUT = 5.0`.

### The media server takes a source

`media_server.py` grows a tiny source protocol — `size`, `content_type`, `name`, and
`iter_range(start, length)` yielding chunks — so one handler and one server class serve both a
library file and the stub:

- `FileSource(path, content_type=None)`: `size = os.path.getsize(path)`, `name = basename`,
  `content_type = content_type or const.content_type_for(path)`, `iter_range` opens the file,
  seeks and yields `CHUNK_SIZE` chunks (the loop currently in `_stream`).
- `MediaHandler` keeps `content_type`, `size`, `url_path`, and `_stream(start, length)` becomes
  `for chunk in self.source.iter_range(start, length): self.wfile.write(chunk)` inside the existing
  `BrokenPipeError`/`ConnectionResetError` guard. `_handler_class(source, content_type, url_path,
  log)`.
- `MediaServer(source, bind_host, content_type=None, log=None)`: a `str`/`PathLike` `source` is
  wrapped in `FileSource(source, content_type)`, so every existing call site and test is unchanged;
  a source object is used as-is with `content_type` overriding its own when given. Token URL,
  `size`, `content_type`, `port`, `start()`/`stop()` and the debug request log are unchanged.

The session now runs **two** loopback/LAN servers per cast, each serving one resource: the media
server on the LAN address as today, and the stub server bound `127.0.0.1` (only Kodi on this
machine fetches the stub, so it is never exposed on the LAN). Both close on teardown.

### Duration: ffprobe first, caller second, else no stub

- `format.Plan` gains `duration` and `Prepared` becomes `(path, content_type, temp_dir, duration)`.
  `format._duration(info)` reads `format.duration`, else the first stream `duration`, as a positive
  finite float, else `None`; `classify` sets it for `PLAY` and `REMUX` plans (`REFUSE` and the
  probe-failure `PLAY` fallback leave it `None`), and `prepare` copies it into `Prepared`.
- `/cast` gains optional `duration` (seconds) — the caller's listitem duration — and
  `CastSession._run_start` uses `prepared.duration if not None else duration`. With neither
  (no ffprobe and no listitem duration) no stub is created, `stub_url` is `None`, and
  `diop: no stub player for <name>: its duration is unknown` is logged at `info`; the cast works
  exactly as it does today.

### Session: stub lifetime, result, and the Kodi mirror

`CastSession` takes one new keyword, `kodi_player=None` — a duck-typed bridge (see below) with
`pause(url)`, `resume(url)` and `stop(url)`; the session never blocks Kodi's callbacks or the
Cast reader thread on a request:

- **Start.** `_run_start` starts the media server, then (when a duration is known) builds
  `media_server.MediaServer(stub.SilenceStub(duration, log=self._log_fn), "127.0.0.1",
  log=self._log_fn)`, starts it, and computes
  `stub_url = "http://127.0.0.1:%d%s" % (stub.port, stub.url_path)`; it logs
  `diop: serving the stub for <name> at <stub_url> (%.1fs)` at `info`. After `LOAD` is accepted
  `start()` returns `{"stub_url": stub_url_or_None, "duration": duration_or_None}`, and
  `SessionManager.cast` returns `{"ok": True, "stub_url": …, "duration": …}` — `/cast` already
  answers the manager's dict verbatim, so the plugin gets it with no extra call.
- **Cast → Kodi.** `_handle_media_state` remembers `self._last_cast_state`. On entering `PAUSED`
  from any other state it calls `kodi.pause(stub_url)`; on `PLAYING` from `PAUSED` it calls
  `kodi.resume(stub_url)`; `BUFFERING` and a first `PLAYING` send nothing. Each call runs in a
  daemon `diop-kodi-ctl` thread under one `self._mirror_lock` (the reader thread must not block),
  with exceptions logged at `warning`. Teardown — receiver `IDLE`, `stop()`, a stub event, a lost
  connection — always calls `kodi.stop(stub_url)` in `_do_teardown` **before** closing the servers,
  then clears `self._stub_url` so late events are ignored.
- **Kodi → Cast.** `CastSession.kodi_event(kind, url)` is called by `SessionManager.kodi_event` for
  `kind` in `started`, `paused`, `resumed`, `stopped`, `ended`. It ignores anything whose `url` is
  not this session's `stub_url`, anything after `_begin_teardown`, and anything before the stub
  started (`_stub_url` is `None`):
  - `started` / `resumed` → send media `PLAY` **only** when `_last_cast_state == "PAUSED"` (the cast
    is then resumed from the stub);
  - `paused` → send media `PAUSE` when `_last_cast_state != "PAUSED"`;
  - `stopped` / `ended` → log `diop: stub <kind>, stopping the cast` at `info`, set state
    `stopping`, `_teardown_async(const.STATE_IDLE, "stub %s" % kind, send_receiver_stop=True)` — the
    stub ending stops the cast, and cannot be called twice because `_begin_teardown` runs at most
    once.
  Sends go through `CastClient.request()` (`{"type": "PLAY"|"PAUSE", "mediaSessionId": id}` to the
  app transport) from a daemon `diop-cast-ctl` thread under `_mirror_lock`, with
  `MEDIA_COMMAND_TIMEOUT`; `cast.EXPECTED_REPLIES` gains `(NS_MEDIA, "PLAY")` and
  `(NS_MEDIA, "PAUSE")` → `("MEDIA_STATUS",)`. The receiver's answering `MEDIA_STATUS` moves
  `_last_cast_state`, and the transition rule above keeps the mirror from looping.
- Seek mirroring is not part of this change (Kodi's scrubber moves the stub; the TV does not
  follow).

### kodi.py: listitem metadata, playing the stub, and the player bridge

- `listitem_target()` gains `"art"` — built by asking Kodi for each art key the `art.<key>` params
  use (`ART_KEYS = ("thumb", "poster", "fanart", "banner", "clearlogo")`, the Kodi art types),
  calling `item.getArt(key)` once per key in `try/except` (Kodi's `getArt` takes a key and returns
  one string), keeping only non-empty string values, `None` when none — and `"duration"`
  (`info_tag.getDuration()` when positive, else `None`).
- `playing_target()` gains `"duration"` from `Player.GetProperties` `totaltime` via `_time_seconds`
  (`None` when 0); its `Player.GetProperties` request lists `["time", "totaltime"]`.
- `play_item(url, listitem)` → `xbmc.Player().play(url, listitem)` for the no-handle paths
  (`RunPlugin`, `Player.Open`).
- `KodiPlayerBridge(xbmc.Player)` — one instance created in `service.py` for the service's
  lifetime, `set_handler(callback)` with the manager's `kodi_event`. `__init__` calls
  `xbmc.Player.__init__(self)` first, before storing its own state or `set_handler`: Kodi only
  delivers the player callbacks to an instance whose base initializer ran:
  - `pause(url)` / `resume(url)` / `stop(url)`: resolve the active player
    (`Player.GetActivePlayers` → first `playerid`), read `Player.GetItem`'s `file`, and act only
    when it equals `url` (`Player.PlayPause {"playerid": id, "play": False|True}` or
    `Player.Stop {"playerid": id}`); otherwise log at `debug` and do nothing — stopping some other
    Kodi playback is never possible.
  - callbacks: `onPlayBackStarted` records the active player's `file`;
    `onAVStarted`/`onPlayBackPaused`/`onPlayBackResumed` deliver
    `handler(kind, recorded_file)` with `started`/`paused`/`resumed`; `onPlayBackStopped` and
    `onPlayBackEnded` deliver `stopped`/`ended` and clear the record. Handler exceptions are logged
    at `warning`.
- `service.py` builds `bridge = kodi.KodiPlayerBridge(kodi.log)`, passes `kodi_player=bridge` to
  `SessionManager` and calls `bridge.set_handler(manager.kodi_event)`.

### Plugin: resolve (or play) the stub listitem

- `default.py` imports `const`; `_cast` returns the `/cast` reply dict (or `None` after notifying a
  `ControlError` and calling `_finish(handle)`), gains a `duration` parameter it forwards to
  `cast_path`, and passes the parsed `art` dict through to a new `_start_stub(handle, reply, path,
  title, duration, art)`, which does the player hand-off:
  - no `stub_url` in the reply → `_finish(handle)` (today's behaviour);
  - the title is resolved once here, for both entry paths: the `title` argument, else
    `library.display_name(path)` — so a `cast-current` of a titleless playing target still hands
    Kodi the file name rather than `None`;
  - otherwise build `xbmcgui.ListItem(title)`: `setPath(stub_url)`, `setMimeType("audio/wav")`,
    `getVideoInfoTag()` → `setTitle(title)` and `setDuration(int(round(duration)))` when a duration
    is known (the reply's duration wins over the caller's), and `setArt(art)` with the art
    resolved by the fallback chain — the `art` argument when it has any non-empty entry, else
    `kodi.listitem_target()`'s art, `setArt` not called when both are empty; and
    start it with `xbmcplugin.setResolvedUrl(handle, True, item)` when `handle >= 0`, or
    `kodi.play_item(stub_url, item)` when `handle < 0`.
- `main()`'s `mode=cast` branch parses `duration` (absent → `None`; not a finite number > 0 →
  notify `Invalid duration`, `_finish(handle)`, return — the `start_time` pattern) and the
  `art.<key>` query params into an art dict; it hands the URL's `title` (possibly `None`) and `path`
  to `_start_stub`, which applies the title fallback — so `RunPlugin` from the context menu keeps
  the library item's art even when `sys.listitem` is not visible to the plugin process.
- `_cast_current` passes the playing item's `path`, its possibly-`None` title and its duration to
  `_start_stub` (`playing_target()` reports no art, so no art argument is passed — the art fallback
  chain in `_start_stub` supplies it; the title fallback there covers a titleless playing item),
  stops the old player after the cast succeeds and then starts the stub (`stop_player` before
  `play_item`, since Kodi has one player).
- `context.py` passes `duration=target.get("duration")` and `art=target.get("art")` to
  `control.cast_url`, which gains `duration=None, art=None`: `duration` as `"%.3f"`, each art entry
  as its own `art.<key>=<url>` query parameter (`urlencode`-quoted, only non-empty string values,
  keys sorted so URLs are stable).
- `/cast` validates `duration`: absent or `null` → `None`; a `bool`, non-number, non-finite or
  `<= 0` value → 400 `invalid duration`. `control.cast_path` gains `duration=None` and always sends
  the field.

## Implementation Steps

1. `plugin.video.diop/resources/lib/const.py`: `STUB_SAMPLE_RATE`, `STUB_CONTENT_TYPE`,
   `STUB_NAME`, `MEDIA_COMMAND_TIMEOUT`.
2. `plugin.video.diop/resources/lib/stub.py` (new): `StubError`, `wav_header`, `data_size_for`,
   `SilenceStub`, the `log=None` callable defaulting to `_silent`, and the clamp `warning` line.
3. `plugin.video.diop/resources/lib/media_server.py`: `FileSource`, the `source` protocol on
   `MediaHandler`/`_handler_class`/`MediaServer` (string path still accepted).
4. `plugin.video.diop/resources/lib/format.py`: `duration` on `Plan` and `Prepared`, `_duration`,
   `classify` and `prepare`.
5. `plugin.video.diop/resources/lib/cast.py`: the two `EXPECTED_REPLIES` entries.
6. `plugin.video.diop/resources/lib/session.py`: `kodi_player` seam, `duration` on `start`/
   `_run_start`/`SessionManager.cast`, the stub server (constructed with `log=self._log_fn`) and
   `stub_url` in the start result, the cast→Kodi and Kodi→Cast mirroring, `kodi_event`, teardown
   order, `_close_resources` closing the stub server.
7. `plugin.video.diop/resources/lib/kodi.py`: `listitem_target` art/duration, `playing_target`
   duration, `play_item`, `KodiPlayerBridge`.
8. `plugin.video.diop/service.py`: build and wire the bridge (`KodiPlayerBridge.__init__` calls
   `xbmc.Player.__init__(self)` first).
9. `plugin.video.diop/resources/lib/control.py`: `/cast` `duration` validation, `cast_path`
   `duration`, `cast_url` `duration` and `art.<key>`.
10. `plugin.video.diop/default.py` and `plugin.video.diop/context.py`: the stub listitem hand-off
    in `_start_stub` (including its art fallback chain: the `art` argument, else
    `kodi.listitem_target()`'s art), `_cast`'s new `duration` argument (forwarded to `cast_path`)
    and the parsed `art` dict passed through to `_start_stub`, `_parse_duration`, art params,
    `cast-current` ordering.
11. `plugin.video.diop/addon.xml`: bump `version` to `0.3.2`, update the `<description>`; add the
    `v0.3.2` entry to `plugin.video.diop/changelog.txt`.
12. Tests (see Testing Strategy), including the `tests/fake_xbmc.py` additions.
13. Docs: `docs/cast-notes.md`, `docs/design.md`, `README.md`, `AGENTS.md`.
14. Run `python3 -m unittest discover -s tests` and `python3 tools/build_repo.py --out dist`.

## Files to Modify

- `plugin.video.diop/resources/lib/const.py`
- `plugin.video.diop/resources/lib/stub.py` (new)
- `plugin.video.diop/resources/lib/media_server.py`
- `plugin.video.diop/resources/lib/format.py`
- `plugin.video.diop/resources/lib/cast.py`
- `plugin.video.diop/resources/lib/session.py`
- `plugin.video.diop/resources/lib/kodi.py`
- `plugin.video.diop/resources/lib/control.py`
- `plugin.video.diop/service.py`
- `plugin.video.diop/default.py`
- `plugin.video.diop/context.py`
- `plugin.video.diop/addon.xml`, `plugin.video.diop/changelog.txt`
- `tests/fake_xbmc.py`, `tests/test_stub.py` (new), `tests/test_range_server.py`,
  `tests/test_format.py`, `tests/test_cast.py`, `tests/test_control.py`, `tests/test_session.py`,
  `tests/test_kodi.py`, `tests/test_default.py`, `tests/test_context.py`
- `docs/cast-notes.md`, `docs/design.md`, `README.md`, `AGENTS.md`

## Trade-offs

- **WAV PCM silence** rather than a synthetic video container (an MP4 with a shared-offset H.264
  frame, or an MKV whose header declares the duration): a WAV's duration *is* its data size, so the
  same rule gives the player the right duration and makes every seek land inside real data; there
  is no per-frame index to synthesize and no codec bitstream to embed and trust. The cost is that
  the stream is audio-only (Kodi may open it in either its video or its audio player — recorded in
  Manual Verification) and that 8 kHz mono costs 8 KB/s read by Kodi for the whole cast, which is
  nothing on loopback.
- **ffprobe's duration first, the caller's second, no stub when neither exists**: ffprobe already
  runs at cast time for supported extensions, so the real duration is free for the common case and
  never guessed; without it the cast degrades to today's playerless cast instead of showing a made-up
  duration in Yatse's scrubber.
- **`xbmc.Player` callbacks plus a one-shot bridge** rather than polling `Player.GetProperties`:
  pause/resume/stop/end arrive as they happen without a poll thread, and every bridge action
  re-checks that Kodi's active player holds this cast's `stub_url`, so ending a cast can never stop
  an unrelated Kodi playback.

## Decisions

- `mode=cast` and `mode=cast-current` start the stub player in the plugin process, using
  `xbmcplugin.setResolvedUrl(handle, True, item)` when Kodi supplied a handle and
  `xbmc.Player().play(url, item)` when it did not (`RunPlugin`, `Player.Open`), because
  `setResolvedUrl` cannot start playback without a handle.
- The stub is a silent 8-bit unsigned mono PCM WAV at 8000 Hz served from `127.0.0.1`; no ffmpeg
  invocation and no temp file are involved.
- A cast whose duration is unknown (no ffprobe and no listitem duration) gets no stub and behaves
  as before, logged at `info`.
- AFK: The silent `audio/wav` stub and its Manual Verification steps 1 and 2 stay as planned; the
  live runs record which Kodi player opens the stub (`Player.GetActivePlayers` type) and what
  Yatse's now-playing screen shows for title, art and the scrubber, and if Kodi opens it in its
  audio player and Yatse's music screen lacks the art or the scrubber, the fallback is a
  video-bearing stub (a 1 fps H.264 MP4 whose samples all point at one embedded keyframe) as a
  separate change.
- AFK: `setResolvedUrl(handle, True, item)` with the HTTP `audio/wav` stub URL stays as planned;
  Manual Verification 1 records whether Kodi 21 starts the player without `setContentLookup(False)`
  or an explicit MIME lookup, and if it does not, the fallback is the one-line listitem change
  adding `setContentLookup(False)` before the player hand-off.
- AFK: The stub listitem's art comes from `_start_stub`'s fallback chain — its `art` argument when
  it has a non-empty entry, else `kodi.listitem_target()`'s art — and `playing_target()` gains no
  `art` key, so `_cast_current` passes only the playing item's `path`, its possibly-`None` title and
  its duration to `_start_stub`; the `tests/test_default.py` expectation that
  `kodi.listitem_target()`'s art reaches `setArt` stays.
- Implementation: `_cast` returns the `/cast` reply without touching the listitem, and its caller
  (`main()`'s `mode=cast` branch and `_cast_current`) invokes `_start_stub`, so the `art` dict is
  parsed once in `main()` and passed straight to `_start_stub` instead of travelling through
  `_cast`.

## Documentation

- `docs/cast-notes.md`: a "Stub stream (WAV silence)" section — the container choice and why
  (duration = `data` size, byte-offset seeking, `0x80` fill, no ffmpeg/disk, the ~149 h uint32 cap),
  the header table, the 8000 B/s size formula, the loopback token URL, and the measured result of
  the live run (states, `GET`/`HEAD` lines, which Kodi player and type Kodi opened, `Player.GetItem`
  file, and what the library machine's screen shows during a cast); a "PLAY/PAUSE/STOP" note on the
  media-transport requests the add-on now sends and the `MEDIA_STATUS` they are answered with; and
  the existing "One server, one token per cast" sentence under `## Media server` now reads as one
  LAN media server (the real file) plus one loopback stub server (the silent WAV), each with its
  own 32-hex token path.
- `docs/design.md`: Playback — the sentence "The proof of concept sends only `LOAD` and `STOP`;
  the transport commands come with the player-state work" no longer holds: the add-on now sends
  media `PLAY`/`PAUSE` (mirrored from the stub) alongside `LOAD`/`STOP`; Topology ("returns Kodi
  to the listing" → resolves the silent stub player);
  Control — the stub is now implemented (silent WAV, loopback, real duration from ffprobe), state
  what is mirrored (cast `PLAYING`/`PAUSED`/`IDLE` ↔ stub start/pause/resume/stop) and that seek
  mirroring and drift correction remain deferred, and the existing "(served by the same add-on
  HTTP server)" wording changes to the second loopback server; Open questions — replace the
  stub-player question
  with what the live check leaves (Yatse's now-playing for a WAV stub, the library screen).
- `README.md`: Status and Follow-up work — a silent stub player keeps Kodi's player active with the
  item's title, art and duration so Yatse sees it as now playing, pause/resume/stop mirror between
  Kodi and the cast, seeking is not mirrored yet; note that a cast without a known duration has no
  Kodi player; `## What it is` — the "casts and returns to the listing, with no Kodi player and
  therefore no player state to mirror" sentence is replaced by the stub player (pause/resume/stop
  mirrored, seek not); `## Triggers` — the cast URL's parameter list ("`path` … plus an optional
  `title` and `start_time` in seconds") now also takes `duration` and `art.<key>`.
- `AGENTS.md`: layout (`resources/lib/stub.py`; `kodi.py`'s `play_item`/`KodiPlayerBridge`;
  `session.py`'s `kodi_player` seam), the dependency lines, the media-server hard rule (a second
  loopback stub server per cast, same token/one-resource/GET-HEAD/Range/closed-on-teardown rules),
  the log lines, and `test_stub.py` in the test notes.

## Testing Strategy

Automated, from the repo root with `python3 -m unittest discover -s tests`:

- `tests/test_stub.py` (new) — `wav_header`: every field of the 44-byte header for a known
  `data_size` (RIFF/`36 + data_size`/`WAVE`/`fmt `/16/PCM/mono/8000/8000/1/8/`data`/`data_size`),
  and `StubError` when `36 + data_size` exceeds a uint32; `data_size_for`: rounding, the even-sample
  round-up applied before the clamp, the clamp to `MAX_DATA_SIZE` (4294967258) with
  `wav_header(data_size_for(<huge>))` accepted, `StubError` for a zero, negative, non-finite or
  non-numeric duration via `subTest`;
  the clamp logs a `warning` through the given `log` callable and is silent with no logger;
  `SilenceStub`: `size == 44 + data_size`, `content_type == "audio/wav"`, `name == "stub.wav"`,
  a bad duration raising `StubError` (delegated to `data_size_for`),
  `SilenceStub(<huge>, log=...)` logging the clamp warning at
  `warning`, `iter_range(0, 44)` is the header, `iter_range(44, 10)` is ten `0x80` bytes, a range
  spanning the header boundary, a range past the end stops at `size`, chunks never exceed 64 KiB, and
  the concatenation of every chunk equals header + fill.
- `tests/test_range_server.py` — a `MediaServer` over a synthetic source (a small in-test one, or
  `stub.SilenceStub(1.0)`): `GET` returns header + fill with `Content-Type: audio/wav`,
  `Content-Length` and `Accept-Ranges: bytes`; `HEAD` matches; a range inside the data returns 206
  with the right `Content-Range`; a range after the end returns 416; the existing file-serving
  tests keep passing through `FileSource`.
- `tests/test_format.py` — `_duration`/`classify` duration from `format.duration`, from a stream's
  `duration` when the format has none, and `None` for a missing, non-numeric or non-positive value;
  duration present on `PLAY` and `REMUX` plans and on `Prepared`; `None` on a `REFUSE` and on the
  probe-error `PLAY` fallback; direct `Plan(...)`/`Prepared(...)` constructions in the file updated
  for the new fields.
- `tests/test_cast.py` — `EXPECTED_REPLIES` pins `PLAY`/`PAUSE` to `MEDIA_STATUS` (a `PLAY_ERROR`/
  wrong-type reply raises `CastError` naming the type).
- `tests/test_control.py` — `cast_url` adds `duration` (`"%.3f"`) and `art.<key>` only when given,
  sorted, quoted, empty art values dropped; `cast_path` sends `duration`; `/cast` answers 400
  `invalid duration` for `true`, `"10"`, `0`, `-1`, `1e400`, and accepts an absent field, `null`
  and `12.5` (recording `duration=None` and `12.5` on the fake manager); `FakeManager.cast` gains a
  `duration=None` keyword appending a 4-tuple, and the four existing `cast_calls` assertions are
  updated to include the duration element.
- `tests/test_session.py` — update the existing surface the new fields touch: the `Prepared(...)`
  constructions in the `play_prepare`/`remux_prepare` helpers and the one inline `prepare` fake, the
  `manager.cast(...)` return-value assertions for the new `stub_url`/`duration` keys, and
  `test_launch_status_reply_waits_for_the_receiver_status`'s `assertEqual(results, [None])`, which
  now sees the start result dict; then add (with a `FakeKodiPlayer` recording `pause`/`resume`/`stop`
  arguments):
  - start returns a `stub_url` of the form `http://127.0.0.1:<port>/<32 hex>/stub.wav` and the
    duration; an HTTP `GET` on it returns `audio/wav`, the header and fill for the duration; a
    `HEAD` works; the stub server is stopped by teardown (a request after stop fails); the media
    server still serves the real file;
  - `prepared.duration` wins over the caller's `duration`; the caller's wins when the prepared
    duration is `None`; with neither, `stub_url` is `None`, the log carries
    `diop: no stub player`, and no stub server is started;
  - cast `PAUSED` → one `pause(stub_url)`; `PLAYING` after `PAUSED` → one `resume(stub_url)`; a
    first `PLAYING` and `BUFFERING` → none; a repeated `PAUSED` → still one;
  - cast `IDLE`, `stop()` and a disconnect → one `stop(stub_url)` each, called before the stub
    server closes, and never for a session without a stub; `kodi_player=None` (the default) is
    tolerated;
  - `kodi_event`: `paused` → the client receives a `PAUSE` request with the `mediaSessionId` and
    the `MEDIA_COMMAND_TIMEOUT`; `resumed` and `started` while the cast is `PAUSED` → `PLAY`;
    `started`/`resumed` while the cast is `PLAYING` → nothing; `stopped` and `ended` → state
    `stopping` → `idle`, receiver `STOP` sent, stub server closed, `stop(stub_url)` called; a URL
    other than `stub_url`, an event before the stub exists and an event after teardown are ignored
    (no request, no state change); `FakeCastClient` answers `PLAY`/`PAUSE` with the matching
    `MEDIA_STATUS`, and the answering status does not loop the mirror (one `pause`/`resume` call).
- `tests/test_kodi.py` — `listitem_target` returns art and duration (per-key `getArt(key)` and
  `getDuration()` present, raising, and absent via `subTest`, with a key-requiring fake so a no-arg
  call fails); `playing_target` duration from `totaltime`, `None` when the player has none, and the
  `Player.GetProperties` request asserts `properties == ["time", "totaltime"]`; `play_item` calls
  the fake `xbmc.Player.play(url, listitem)`; `KodiPlayerBridge` construction asserts the fake
  `xbmc.Player.__init__` ran, so a missing base call fails the test;
  `KodiPlayerBridge`: `pause`/`resume`/`stop` issue `Player.PlayPause` (`play` False/True) and
  `Player.Stop` for the active player when `Player.GetItem`'s `file` equals the URL, and issue
  nothing when it differs or no player is active; the callbacks record the file at
  `onPlayBackStarted` and deliver `started`/`paused`/`resumed`/`stopped`/`ended` with it, a handler
  exception is logged at `warning`, and `stopped`/`ended` clear the recorded file.
- `tests/test_default.py` — extend `fake_xbmc` first (record `ListItem.path`, `mime`, `art`, info
  tag title/duration and `getVideoInfoTag`; `ListItem.getArt(key)` takes a key and returns a string,
  so a no-arg call raises as it does on Kodi; add an `xbmc.Player` fake recording `play(url,
  listitem)` and that its base `__init__` ran), then: `fake_cast_path` accepts the new
  `duration=None` keyword and its recorded `cast_calls` tuples gain the duration element; a
  `/cast` reply with `stub_url` and `handle >= 0` calls `setResolvedUrl(handle, True, item)` with
  the stub path, `audio/wav`, title and
  duration and never `_finish`'s `(handle, False)`; `handle < 0` calls
  `xbmc.Player().play(stub_url, item)` and no
  `setResolvedUrl`; art from `art.poster=` params reaches `setArt`, and an empty `art` argument
  falls back to `kodi.listitem_target()`'s art (also reaching `setArt`, and `setArt` not called
  when both are empty); the reply's duration wins over the URL's; a reply without `stub_url`
  still resolves `False` and never plays; a `ControlError` notifies, resolves `False` and never
  plays; `mode=cast` with `duration=12.5` and `art.poster=http://x` passes `duration=12.5` to
  `cast_path` and `art={"poster": "http://x"}` to `_start_stub`; an unparsable, zero, negative or
  infinite `duration` notifies `Invalid duration`, never calls `cast_path` and resolves a real
  handle; `cast-current` passes the playing duration, stops the old player before starting the
  stub, and leaves both alone when the cast fails; `cast-current` with a `None`-title playing
  target still starts the stub with the file name as its title.
- `tests/test_context.py` — a listitem target with art and duration produces a URL carrying
  `duration` and `art.<key>` params; a target without them still produces the plain URL.

## Manual Verification

Live checks run from Windows Python (`C:\Users\mades\scoop\apps\python\current\python.exe`) with the
add-on symlinked into Kodi and the Streamer at `192.168.2.157`; fixtures in
`C:\Users\mades\diop-fixtures`. Nothing below can be automated from this repo: they need a running
Kodi with real playback, the physical Streamer and Yatse.

1. **Stub player in Kodi** — cast `diop-test.mp4` from the add-on listing. Expected: the TV plays;
   Kodi's player is open (record whether the screen is black and which player Kodi chose:
   `Player.GetActivePlayers` via `http://127.0.0.1:8080/jsonrpc` reports the `playerid` and
   `type`, audio or video); `kodi.log` shows `diop: serving the stub for diop-test.mp4 at
   http://127.0.0.1:<port>/<token>/stub.wav (60.0s)` and debug `diop: media 127.0.0.1 - "GET
   /<token>/stub.wav HTTP/1.1" 206`; `Player.GetItem` reports the stub URL, title `diop-test.mp4`
   and a 60 s duration.
2. **Yatse now playing** — with Yatse's remote connected, open the now-playing screen during the
   cast: record what it shows for title, art (none for a bare listing item; poster from a library
   item cast from the context menu) and the scrubber duration, and whether its pause/play/seek
   buttons work. Record the result in `docs/cast-notes.md`.
3. **Pause/resume both ways** — pause in Yatse: `kodi.log` shows `state playing -> paused`, Kodi's
   player pauses, and the TV pauses (`MEDIA_STATUS` `PAUSED`). Pause on the TV (Cast sender or
   `cast_probe`): Kodi's player pauses (`Paused` in `Player.GetProperties`). Resume from each side
   reverses it.
4. **Stub ends the cast** — stop Kodi's player (Yatse stop or Kodi's stop key) during a cast:
   `kodi.log` shows `diop: stub stopped, stopping the cast`, the receiver `STOP` goes out, state
   returns to `idle`, and the TV stops. Let a short fixture play out to its end: `onPlayBackEnded`
   does the same (`diop: stub ended, stopping the cast`). Stop from the TV side (or `mode=stop`):
   Kodi's player stops (`diop: teardown (...)`) and the stub server closes.
5. **Context menu and `Player.Open` (`handle -1`)** — cast a library movie from "Play on the
   living-room TV" and through `Player.Open` with the plugin URL: Kodi's player opens on the stub
   through `xbmc.Player().play`, with the library item's poster (context menu) and title; the
   previous player is not left running.
6. **Cast with an unknown duration** — rename `ffprobe` away (or point `ffmpeg_path` at a directory
   with no `ffprobe`) and cast an `.mp4` with no listitem duration: `kodi.log` shows
   `diop: no stub player for <name>: its duration is unknown`, the TV plays, and Kodi has no
   player.

## Open Questions

None.
