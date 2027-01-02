# MKV Direct Play, Preparation Feedback and Duplicate Casts Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/32

## Overview

Casting a 2 h HEVC/AAC MKV from Kodi was silent for ~29 s (5.6 s cold `ffprobe`, 19.9 s
`ffmpeg -c copy +faststart` remux into `%TEMP%`, 2.5 s receiver launch/load, 1.3 s buffer), and a
second click queued behind the first on `SessionManager._cast_lock`, stopped it the moment it
loaded and started another full remux. Measured live on the Google TV Streamer (`docs/cast-notes.md`
→ "Experiment: MKV/HEVC direct playback"): the Default Media Receiver plays Matroska directly,
including the issue's 1.81 GB HEVC 1080p + AAC 5.1 + SRT file, with Range and seek working. Stop
remuxing: cast `.mkv` as-is with `video/x-matroska` straight from the library file through the
existing Range media server, remove the remux path and its ffmpeg/temp-dir machinery, and classify
every container by one rule set. Keep the issue's two user-facing fixes: show a "Preparing <name>…"
background progress dialog while `/cast` blocks, and make `SessionManager` coalesce a duplicate
cast of the same file into the in-flight/active cast while a cast of another file supersedes the
active cast immediately.

## Current State

- Measurements (issue #32 + `docs/cast-notes.md`): direct MKV playback works on the Streamer with
  `contentType video/x-matroska` (and with `video/mp4`, `video/webm`, `application/octet-stream` —
  the content type is ignored): the issue's file and a 720p H.264/AAC MKV play with correct
  duration, `videoInfo` and seek (Range GETs at `bytes=0-`, the tail, and cue offsets); fixtures
  and library MKVs with H.264/HEVC + AAC/AC-3/E-AC-3/DTS and SRT/ASS/PGS/VobSub subtitle tracks,
  MJPEG cover-art streams, two audio tracks and 2160p HEVC HDR/DV played to `FINISHED`. One file
  (`Green Room`, H.264 + DTS) stalled on late seeks (5640 s and 5696 s of 5701 s) while playing
  from the start and seeking to 60 s fine. Streaming the remux was tested and rejected: a
  fragmented MP4 over a growing chunked response plays but reports a growing duration, has no
  Range/seek and pushes a `MEDIA_STATUS` per fragment; the real film stalled in `BUFFERING`;
  static fMP4 of the 1.81 GB film made the receiver fire 632 Range GETs and stop answering
  `GET_STATUS`/`SEEK`; progressive MPEG-TS errors; HLS fails with AC-3. See `docs/cast-notes.md`
  → "Can the remux be streamed?".
- `plugin.video.diop/resources/lib/format.py:19-28` — `Plan`/`Prepared` carry remux fields;
  `MP4_COPY_VIDEO/AUDIO` and `SUPPORTED_SUBTITLES` exist only for the remux decision.
- `plugin.video.diop/resources/lib/format.py:209-266` (`classify`) turns `.mkv` into `REMUX`, or
  refuses it for an unsupported subtitle codec, VP8/Vorbis, or a missing `ffprobe`
  ("remuxing MKV needs ffprobe"); `:268-347` (`remux_command`, `remux`, `_stop_process`) and
  `:351-370` (`prepare`, `tempfile.mkdtemp(prefix="diop-remux-")`) are the remux path.
- `plugin.video.diop/resources/lib/session.py:99-107` (`_run_start`) calls `prepare`, stores
  `prepared.temp_dir`; `:312-336` (`_close_resources`) deletes it; `:536-582` (`SessionManager`)
  serialises every cast on `_cast_lock` and stops the previous session unconditionally.
- `plugin.video.diop/resources/lib/const.py:43-58` — `MIME_TYPES` has no `.mkv`;
  `LIBRARY_EXTENSIONS = frozenset(MIME_TYPES) | {".mkv"}`; `CAST_REQUEST_TIMEOUT = 600.0` (`:33`)
  was raised for the remux.
- `plugin.video.diop/default.py:89-99` (`_cast`) only notifies after `control.cast_path` returns;
  `plugin.video.diop/resources/lib/kodi.py:29-31` has `notify` only; `tests/fake_xbmc.py` fakes no
  background progress dialog.
- Docs claiming the receiver cannot play MKV/that MKV must be remuxed (`docs/design.md`,
  `docs/cast-notes.md`, `README.md`) are corrected in this plan's Documentation step.

## Design

### 1. Cast MKV as-is; drop the remux path

- `const.py`: `MIME_TYPES[".mkv"] = "video/x-matroska"`, `LIBRARY_EXTENSIONS = frozenset(MIME_TYPES)`,
  `CAST_REQUEST_TIMEOUT = 75.0` (ffprobe 15 s + connect 5-10 s + previous-session stop 8 s + launch
  10 s + load 15 s = 53-58 s, plus a failed start's receiver STOP 3 s; the 600 s was for the
  remux). `content_type_for(".mkv")` becomes `video/x-matroska` (honest even though the
  receiver ignores the content type; `tools/cast_probe.py`'s default picks it up too).
- `format.py`: one container-agnostic `classify`:
  - extension outside `const.LIBRARY_EXTENSIONS` → refuse "unsupported file type".
  - `ffprobe` unavailable or failing → cast as-is (`Plan(PLAY, path, content_type_for(name), None,
    None)`), including `.mkv`: the receiver is the only judge, exactly as `.mp4` already does
    today; the "remuxing MKV needs ffprobe" refusal goes away.
  - no video stream → refuse; video codec outside `SUPPORTED_VIDEO` (h264, hevc, vp9, vp8, av1) →
    refuse naming the codec; audio streams present and none in `SUPPORTED_AUDIO` (aac, ac3, eac3,
    mp3, opus, vorbis, flac) → refuse naming the codec (DTS, TrueHD).
  - subtitles are no longer inspected or refused: they stay in the cast-as-is file and the
    receiver renders or ignores them (measured: PGS-subtitle and `dvd_subtitle` MKVs played to
    `FINISHED`).
  - otherwise `Plan(PLAY, path, content_type_for(name), None, duration)`.
  - `Plan = namedtuple("Plan", "action path content_type reason duration")`;
    `Prepared = namedtuple("Prepared", "path content_type duration")`.
- Remove `REMUX`, `remux_command`, `remux`, `_stop_process`, `_remove_tree`, `KILL_TIMEOUT`,
  `MP4_COPY_VIDEO`, `MP4_COPY_AUDIO`, `SUPPORTED_SUBTITLES` and the imports only they used
  (`shutil`, `tempfile`, `time`); `import subprocess` stays, it is the probe's only subprocess
  dependency (`subprocess.run` default, `CREATE_NO_WINDOW`, `TimeoutExpired`).
  `prepare(path, ffmpeg=const.DEFAULT_FFMPEG, log=None, probe=None)` classifies and returns
  `Prepared(path, content_type, duration)` or raises `FormatError(reason)`; `ffmpeg` only locates
  `ffprobe` (`ffprobe_executable`, unchanged).
- `session.py`: `_run_start` calls `self._prepare(path, ffmpeg=self._ffmpeg, log=self._log_fn)`;
  drop `self._temp_dir`, the `shutil` import and the `shutil.rmtree` in `_close_resources`;
  everything else (media server, LOAD, stub duration) is unchanged — the media server now serves
  the library MKV itself, with Range, exactly like an MP4.
- `ffmpeg_path` setting stays (it names the `ffmpeg` executable so `ffprobe` can be taken from its
  directory; ffmpeg itself is no longer run); its label and the README wording are updated.

### 2. Feedback during preparation (`default.py`, `kodi.py`)

Kodi queues toasts (identical consecutive ones are only de-duplicated), so a long "Preparing…"
toast would hold the "Casting…" toast back. Use a background progress dialog
(`xbmcgui.DialogProgressBG`, present in Kodi 21) that stays visible for exactly the blocking
request:

- `kodi.py`: `BackgroundProgress(heading, message)` (best-effort `xbmcgui.DialogProgressBG()`,
  `create`, `close`; failures logged `debug`, never raised; context manager) and
  `progress(message, heading=const.ADDON_NAME)` returning one.
- `default.py:_cast`:

  ```python
  try:
      with kodi.progress("Preparing %s…" % name):
          reply = control.cast_path(kodi.control_json_path(), path, title=title,
                                    start_time=start_time, duration=duration)
  except control.ControlError as error:
      kodi.notify(str(error))
      _finish(handle)
      return None
  kodi.notify("Casting %s to %s" % (name, settings["device_name"]))
  return reply
  ```

  Applies to the listing, context menu, `mode=cast` and `mode=cast-current`. The dialog closes
  before the "Casting …" or error notification replaces it.

### 3. Duplicate and superseding casts (`session.py`)

Replace `_cast_lock` with a small attempt record so a duplicate never restarts the cast and a
different file does not wait for the active cast to finish loading:

```python
class _CastAttempt:
    """One cast call in flight: its session, identity, reply and done event."""
    def __init__(self, session, identity):
        self.session = session
        self.identity = identity          # (path, start_time)
        self.done = threading.Event()
        self.result = None                # set under SessionManager._lock
```

`SessionManager._active` holds the current `_CastAttempt`.

- **Identity** is `(path, start_time)`; `title` and `duration` are metadata.
- **Coalescing** — a request whose identity matches `_active` and which is still ongoing
  (`result is None`, or the session state is not `STATE_IDLE`/`STATE_FAILED`/`STATE_STOPPING`)
  waits on `attempt.done` and returns the outcome: the failure reply if the first cast failed,
  otherwise `{"ok": True}` **without a `stub_url`** (the first invocation owns Kodi's stub player;
  handing the second the same stub URL would make Kodi restart the player and fire `stopped`,
  which the bridge mirrors as "stop the cast"). Logs `info` `diop: duplicate cast of <name>
  coalesced`.
- **Superseding** — a request with a different identity installs its own attempt under `_lock`,
  then outside the lock stops the previous session (the old cast reports `cast aborted` at its
  next abort check — immediately once past the probe, otherwise when `ffprobe` returns, at most
  `FFPROBE_TIMEOUT`) and starts its own. Logs
  `info` `diop: replacing the active cast with <name>`. A finished (`idle`) active attempt is
  replaced the same way so re-casting a finished film starts fresh.
- **Completion (success)** — after `session.start()` returns, take `_lock`: if `self._active is not
  attempt` the cast was superseded/stopped while finishing, so record `{"ok": False, "error": "cast
  aborted"}` instead of a stub URL whose server is closed; else record `{"ok": True, "stub_url":
  ..., "duration": ...}` and leave `_active` holding `attempt`, which is still the active cast.
  Always set `attempt.result` and `attempt.done` under the lock.
- **Completion (failure)** — when `session.start()` raises, take `_lock`: record `{"ok": False,
  "error": str(error)}`, set `attempt.result` and `attempt.done` so a coalesced duplicate gets the
  failure reply, and clear `_active` only if it is still `attempt`. When the raised error is the
  abort (the session already logged `diop: cast aborted: <error>` at `info`, and every start
  failure goes through `_handle_start_failure`) log `info` `diop: cast of <name> aborted: <error>`,
  since a superseded cast is now routine; otherwise log `error` `diop: cast of <name> failed:
  <error>`.
- `status()`, `kodi_event()` and `stop()` read `_active.session`; `stop()` sets `_active = None`
  and stops the session once, as before.

## Implementation Steps

1. `plugin.video.diop/resources/lib/const.py`: add `.mkv` to `MIME_TYPES`, simplify
   `LIBRARY_EXTENSIONS`, set `CAST_REQUEST_TIMEOUT = 75.0`; rewrite the three comments that still
   mention the remux or predate `.mkv` — `:32` ("/cast blocks while the file is remuxed and the
   LOAD is acknowledged"), `:42` ("Extensions the Default Media Receiver documents, plus .mov (an
   MP4-family guess)" → the receiver-documented types plus `.mov` and `.mkv`, both measured to play
   though undocumented), and `:57` ("Every extension the add-on lists and classifies: what it can
   cast as-is, plus .mkv (remuxed)").
2. `plugin.video.diop/resources/lib/format.py`: rewrite `Plan`/`Prepared`, `classify` and
   `prepare`; delete the remux path and its unused imports/constants; rewrite the module docstring
   (`:1`, "remux an MKV to MP4 with ffmpeg") and `FormatError`'s docstring (`:67`, "cannot be
   classified, probed or remuxed") to drop the remux wording.
3. `plugin.video.diop/resources/lib/session.py`: adapt `_run_start`, drop `_temp_dir` and the
   rmtree, add `_CastAttempt` and the coalescing/superseding `SessionManager`.
4. `plugin.video.diop/resources/lib/kodi.py` + `plugin.video.diop/default.py`: the background
   progress dialog and the wrapped `_cast` request.
5. `plugin.video.diop/addon.xml` `version` → `0.3.5`, `changelog.txt` `v0.3.5` entry, `AGENTS.md`
   layout/conventions (format.py, const.py, kodi.py progress, session tests).
6. Tests as listed below.
7. Run `python3 -m unittest discover -s tests` and `python3 tools/build_repo.py --out dist`.

## Files to Modify

- `plugin.video.diop/resources/lib/const.py`
- `plugin.video.diop/resources/lib/format.py`
- `plugin.video.diop/resources/lib/session.py`
- `plugin.video.diop/resources/lib/kodi.py`
- `plugin.video.diop/default.py`
- `plugin.video.diop/addon.xml`, `plugin.video.diop/changelog.txt`
- `tests/fake_xbmc.py`, `tests/test_format.py`, `tests/test_session.py`, `tests/test_default.py`,
  `tests/test_kodi.py`, `tests/test_range_server.py`
- `AGENTS.md`

## Trade-offs

- **Direct play instead of remuxing**: removes the 19.9 s copy, the temp file and the `ffmpeg`
  dependency; the cost is that the receiver owns track selection and subtitle rendering. An MKV
  whose default audio is DTS but has an AC-3 track is cast as-is rather than remuxed to the AC-3
  track (no such file in the current library sample). VP8/Vorbis/VP9/AV1 MKVs and 8-bit/4K
  variants were not direct-play tested but are cast as-is under the supported-codec sets.
- **Keep `ffprobe` classification** despite the 5.6 s cold probe on the USB drive: it gives the
  codec refusals and the stub duration; without probing MKV would lose both. Reusing the
  receiver-reported duration or caching probe results is left for later.
- **No cache and no streamed remux** (measurements in `docs/cast-notes.md`).
- **A `cast-current` flip while Kodi plays diop's own stub** is not special-cased: the stub URL
  (`http://127.0.0.1:…`) is a different identity from the active cast, so the superseding rule
  stops the live cast and the new cast then fails `library.resolve_path` on the `://` path — the
  same outcome as before this plan. Coalescing the stub URL or notifying "already casting" adds
  design surface this plan does not carry, and coalescing alone would also make `_cast_current`
  stop the stub player, which ends the cast.

## Decisions

- MKV is cast as-is (`video/x-matroska`); the remux path, temp dirs and ffmpeg invocation are
  removed.
- Streaming the remux is rejected: fragmented MP4 loses duration/Range/seek and status sanity and
  stalled on the real film; HLS fails with AC-3; progressive TS errors.
- Refusals: unsupported extension, missing video stream, unsupported video codec, and no supported
  audio stream (DTS/TrueHD only); subtitle codecs are not refused.
- Preparation feedback uses `DialogProgressBG`; duplicate casts of the same file coalesce (no
  stub URL on the duplicate), another file supersedes the active cast immediately.
- AFK: DTS stays refused — plain DTS decoding from a direct Matroska cast is unverified, so `SUPPORTED_AUDIO` keeps DTS out and a DTS-only MKV keeps the "audio codec DTS" refusal, with no change to the plan's codec sets.
- AFK: The late-seek stall in `Green Room` (5640 s and 5696 s of 5701 s) gets no cue-index investigation, seek workaround or per-file special case; the file's DTS audio keeps it refused unless it also carries a supported audio track.
- AFK: Both `cast-current` fixes are declined — a second flip while Kodi plays diop's own stub keeps today's outcome (the superseding rule stops the live cast, then the stub URL fails `library.resolve_path`), because both add design surface outside issue #32 and coalescing the stub URL would also require `_cast_current` to skip `stop_player`.
- Implementation: `const.content_type_for()` takes a file name, not an extension (`os.path.splitext(".mkv")` reads a leading-dot name as a hidden file and returns the octet-stream default), so `tests/test_range_server.py` pins the MKV type with `content_type_for("film.mkv")` plus a `MediaServer` over `sample.MKV`.
- Implementation: `CastSession.aborted()` returns the session's abort flag so `SessionManager` logs a superseded or stopped start at `info` (`diop: cast of <name> aborted: ...`) and every other start failure at `error`, without reading the session's private event.

## Documentation

- Already updated in the repo: `docs/design.md` (Playback format reality, classification, ffmpeg →
  ffprobe, classification table, open questions), `docs/cast-notes.md` (direct-play experiment and
  streaming investigation recorded; remux section reframed as the former path), `README.md`
  (status, requirements, ffprobe setting, usage, refusals, preparation feedback and duplicate
  casts), `plugin.video.diop/addon.xml` `<description>`, `resources/settings.xml` `ffmpeg_path`
  label, and the `cast-notes.md` line in `AGENTS.md`.
- During implementation: `AGENTS.md` layout/conventions for the changed code (`format.py`
  classification only, `const.py` MIME type/timeout, `kodi.py` progress helper, session tests),
  `plugin.video.diop/addon.xml` `version` (`0.3.5`) and `plugin.video.diop/changelog.txt`
  `v0.3.5`; and the codec lists in `README.md`'s status paragraph (`:12-15`) and
  `plugin.video.diop/addon.xml`'s `<description>`, which still name DTS as playable audio and only
  "HEVC/H.264 video" — drop DTS from the playable audio list and make the video list
  "HEVC/H.264/VP9/VP8/AV1 video".

## Testing Strategy

Automated (`python3 -m unittest discover -s tests`), stdlib `unittest` only:

- `tests/test_format.py`:
  - classification table via `subTest`: `.mkv` H.264+AAC/AC-3/HEVC → `PLAY` with
    `video/x-matroska` and the probed duration; `.mkv` with PGS or `dvd_subtitle` subtitles →
    `PLAY` (no subtitle refusal); `.mkv` with VP8 video or Vorbis-only audio → `PLAY` (the
    MP4-copy rules no longer apply); `.mkv` H.264 + DTS-only audio → `refuse` naming `DTS`;
    MP4/WebM/TS/MOV rows unchanged; unsupported extension, MPEG-2 video, no video stream refused;
    probe failure/no ffprobe → `PLAY` as-is for `.mkv` too (content type `video/x-matroska`,
    duration `None`).
  - `prepare` returns `Prepared(path, content_type, duration)` for a playable file, raises
    `FormatError(reason)` for a refused one, and creates no files; remove the remux/command/temp
    dir tests and their fakes.
- `tests/test_range_server.py`: `content_type_for(".mkv") == "video/x-matroska"`.
- `tests/test_library.py`: extension filter unchanged (MKV listed).
- `tests/test_session.py`: fake `prepare` helpers take `(path, ffmpeg=None, log=None)`; remove the
  remux/temp-dir/abort-during-remux tests; keep/adapt the refusal and duration tests; a cast of an
  `.mkv` serves the library file itself with Range (`video/x-matroska`); coalescing: a duplicate
  cast while the first is preparing waits and returns `{"ok": True}` with no `stub_url`, creates
  no second client and sends no receiver STOP; a duplicate of the active cast returns immediately;
  a duplicate after the cast ended `IDLE` starts a new cast; a duplicate whose first cast failed
  gets the same failure; superseding: a cast of another path while the first is preparing returns
  the first with `"aborted"` in its error and starts the second; same path with a different
  `start_time` supersedes; existing stop-during-start tests still pass.
- `tests/test_default.py`: progress dialog created with `("Diop", "Preparing <name>…")` before
  `control.cast_path` runs and closed before the "Casting …" notification (or the error
  notification); `mode=cast-current` shows it for the playing item's title; existing notification
  assertions unchanged.
- `tests/test_kodi.py`: `kodi.progress(...)` creates/closes the fake `DialogProgressBG` (also on
  an exception) and is a silent no-op when `DialogProgressBG` is missing or its `create` raises.
- `tests/fake_xbmc.py`: add `DialogProgressBG` (records dialogs and ordered events alongside
  notifications).

## Manual Verification

On the Windows Kodi box with the real Streamer:

1. Cast the issue's `HBO.The.Inventor…mkv` from the add-on listing: the "Preparing …" background
   progress appears during `ffprobe` and disappears when "Casting … to Salle de séjour" shows;
   `kodi.log` has no `diop: remuxing` line, shows `diop: serving <name> at http://192.168.2.142:…`
   pointing at the `G:` file, then `loading -> buffering -> playing`; the TV plays. Not automated:
   needs Kodi's GUI, the Streamer and the USB file.
2. Click the same listing item twice quickly while it prepares: one cast, `diop: duplicate cast of
   <name> coalesced`, no `loading -> stopping`; click another item while it prepares: the second
   starts immediately and the first logs an abort at its next abort check (once its `ffprobe`
   returns, if it was still inside it). Not automated: Kodi invocations and real receiver timing.
