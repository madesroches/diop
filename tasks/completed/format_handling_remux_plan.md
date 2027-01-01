# Format Handling: Classify, Remux, Refuse Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/3

## Overview

Most of a Kodi library is MKV with AC-3/DTS audio and PGS/SRT subtitles, while the Cast Default
Media Receiver documents only MP4, WebM and MP2T. Classify every file at cast time — by container
and, when `ffprobe` can read it, by its streams — and do the least work that gets it onto the TV:
cast supported MP4/WebM/MP2T as-is, stream-copy an MKV's video and one playable audio track into a
`faststart` MP4 with `ffmpeg`, and refuse the rest with a message naming the codec that stops it.
ffmpeg is required on the library machine (never vendored), and the remuxed file is served by the
same one-file-per-cast HTTP server and deleted on teardown.

## Current State

- `plugin.video.diop/resources/lib/const.py:36-42` — `MIME_TYPES` maps `.mp4/.m4v/.webm/.ts/.mov`
  to a content type; `content_type_for` (`:72-75`) looks a name up there and falls back to
  `application/octet-stream`.
- `plugin.video.diop/resources/lib/library.py:34` — `list_videos` skips any file whose extension is
  not in `const.MIME_TYPES`, so **MKV files are not listed at all** ("the add-on's listing hides
  MKV until it is answered", `docs/design.md`). `tests/test_library.py:38-42` pins that exclusion.
- `plugin.video.diop/resources/lib/session.py:82-86` (`_run_start`) — serves the library file
  directly: `MediaServer(path, lan_ip, content_type=const.content_type_for(file_name))`, then
  `LOAD` with that content type. There is no classification, no ffmpeg, no temp file.
  `_close_resources` (`:250-264`) stops the media server and closes the cast client.
- `plugin.video.diop/resources/lib/control.py:202-204` — `cast_file` waits
  `const.CAST_REQUEST_TIMEOUT` (60 s) for the `/cast` reply; `_play` in `default.py` surfaces a
  failure as a Kodi notification.
- `plugin.video.diop/resources/settings.xml` — four settings: `library_dir`, `device_host`,
  `device_name`, `bind_host`; `kodi.settings()` (`kodi.py:30-43`) reads them.
- `docs/design.md` → Playback lists the format reality and carries the two open questions this
  issue settles (the MKV classification table and ffmpeg policy); `docs/cast-notes.md` → "Experiment:
  MKV/HEVC direct playback" is still unanswered, and the receiver measurement records
  `media.duration` in `MEDIA_STATUS` (`duration 60` for the 60 s MP4).
- `tests/test_session.py` fakes the network with `FakeCastClient` injected via
  `CastSession(..., client_factory=...)`; `tests/test_range_server.py:162` pins
  `content_type_for(".mkv") == "application/octet-stream"`.

## Design

### Decision: ffmpeg is required on the library machine

ffmpeg (with its sibling `ffprobe`) is invoked from the library machine and never vendored into
the add-on. Consequences, all of them deliberate:

- With `ffprobe` available: every file is classified by container and streams (table below).
- Without `ffprobe`: an extension under `const.MIME_TYPES` is cast as-is (today's behaviour — the
  receiver is then the only judge of codecs) and an `.mkv` is refused with a message naming ffprobe
  and pointing at the new `ffmpeg_path` setting. No file that casts today stops casting because
  ffmpeg is missing.
- A new setting `ffmpeg_path` (empty = `ffmpeg` on `PATH`). `ffprobe` is taken from the same
  directory as `ffmpeg` (`ffprobe.exe` beside `ffmpeg.exe` on Windows).

### Classification table (`docs/design.md` gets this table)

Supported video: H.264, HEVC, VP9, VP8 (play as-is only), AV1. Supported audio: AAC, AC-3, E-AC-3,
MP3, Opus, Vorbis (play as-is only), FLAC — i.e. what the receiver's player decodes. Stream-copyable
into MP4 (remux path): video H.264/HEVC/VP9/AV1 (VP8 cannot go into MP4), audio AAC/AC-3/E-AC-3/
MP3/Opus/FLAC (Vorbis cannot go into MP4). Supported subtitles: SRT (`subrip`) and `webvtt`.

| Container (extension) | Video | Audio | Subtitles | Action |
|---|---|---|---|---|
| MP4, M4V, WebM, MP2T (`.mp4 .m4v .webm .ts`) — plus MOV, unchanged from today: diop's existing MP4-family guess advertised as `video/quicktime`, not a receiver-documented container | supported | none, or ≥1 supported | – (not checked) | cast as-is, `content_type_for(name)` |
| MKV (`.mkv`) | in the MP4-copyable set | none, or ≥1 in the MP4-copyable set | none, or ≥1 supported | remux to MP4 (`video/mp4`), first audio stream in the MP4-copyable set |
| any | outside the supported set (MPEG-2, VC-1, WMV3…) | – | – | refuse: video codec |
| any | supported | streams present, none supported (DTS, TrueHD…) | – | refuse: audio codec |
| MKV | supported | supported | streams present, none supported (PGS, VobSub, ASS…) | refuse: subtitle codec |
| MKV | VP8 video, or Vorbis-only audio | – | – | refuse: cannot be stream-copied into MP4 |
| MKV | in the MP4-copyable set | supported | supported | remux to MP4, subtitles dropped (`-sn`) |
| anything else (e.g. `.avi`) | – | – | – | refuse: unsupported file type |
| MKV, no `ffprobe` | – | – | – | refuse: remuxing MKV needs ffprobe (install ffmpeg or set its path in settings) |

Cover art is skipped: a video stream with `disposition.attached_pic == 1` is not the film's video
stream. A file with no video stream at all is refused.

Subtitles are classified only to decide remux-vs-refuse: an MKV whose subtitle streams are all
unsupported is refused (the issue's "PGS-only" case), while a file cast as-is is never refused for
its subtitles — an `.mp4` carrying `mov_text`, or a `.ts` carrying DVB/teletext subtitles, casts as
it does today.

Refusal messages are one user-readable line each (they surface as a Kodi notification from
`default.py:43` and as the `/cast` reply error), always naming the file and what would be needed:

- `cannot cast <name>: video codec MPEG-2 is not decoded by the TV (H.264, HEVC, VP9, VP8 and AV1 are)`
- `cannot cast <name>: audio codec DTS is not supported by the TV and diop does not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis and FLAC are)`
- `cannot cast <name>: subtitle codec PGS is not supported by the TV (only SRT and WebVTT text subtitles are)`
- `cannot cast <name>: MKV with VP8 video or Vorbis-only audio cannot be stream-copied into MP4 (H.264, HEVC, VP9, AV1, AAC, AC-3, E-AC-3, MP3, Opus and FLAC can)`
- `cannot cast <name>: no video stream found`
- `cannot cast <name>: unsupported file type (only .mp4 .m4v .mov .webm .ts and .mkv are)`
- `cannot cast <name>: remuxing MKV needs ffprobe; install ffmpeg or set its path in Diop
  settings` when `ffprobe` was not found
- `cannot cast <name>: could not inspect the file with ffprobe (<probe error>)` when the probe
  failed for any other reason
- `cannot cast <name>: ffmpeg was not found; install ffmpeg or set its path in Diop settings` when
  ffmpeg is missing
- `cannot cast <name>: ffmpeg could not be run at <path>; install ffmpeg or set its path in Diop
  settings` when ffmpeg cannot be started for another reason
- `cannot cast <name>: cast aborted while remuxing` when the cast was stopped during the remux
- `cannot cast <name>: <ffmpeg's own error line>` when the remux itself fails

Friendly labels (`hdmv_pgs_subtitle` → PGS, `dca` → DTS with `dts` as an alias,
`dvd_subtitle`/`dvdsub` → VobSub, `mpeg2video` → MPEG-2, `ass` → ASS, …) with the raw ffprobe
`codec_name` as the fallback for anything unknown.

### New module `plugin.video.diop/resources/lib/format.py`

Stdlib only (`collections`, `subprocess`, `tempfile`, `shutil`, `json`, `os`), `import const`
only; exception `FormatError`; no `xbmc*`. Public surface:

```python
PLAY, REMUX, REFUSE = "play", "remux", "refuse"

Plan = collections.namedtuple("Plan", "action path content_type reason video audio")
Prepared = collections.namedtuple("Prepared", "path content_type temp_dir")
# Plan.video / Plan.audio: (absolute stream index, codec_name) or None;
# Prepared.temp_dir: the directory to delete on teardown, or None for a library file.
```

- `ffprobe_executable(ffmpeg=DEFAULT_FFMPEG)` → given the path to the ffmpeg executable, `ffprobe`
  when that path has no directory, else the same string up to and including its last `/` or `\`
  (the `library.py:53` convention) plus `"ffprobe" + (".exe" if ffmpeg ends with .exe else "")`
  — `os.path.dirname` is not used, so a Windows path gives the same answer on POSIX.
- `probe_streams(path, ffmpeg=DEFAULT_FFMPEG, run=subprocess.run, timeout=const.FFPROBE_TIMEOUT)`
  → `json.loads` of
  `[ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]`,
  run with `capture_output=True, text=True, timeout=timeout,
  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)` (0 on POSIX) so the JSON on stdout is
  captured and no console window appears on Windows; `run` is injectable for tests and the fake
  `run` must accept those kwargs. `FileNotFoundError` → `FormatError("ffprobe was not found
  (looked for %s); install ffmpeg or set its path in Diop settings")`, marked with
  `error.missing = True` so `classify` can tell that case apart; any other `OSError` (a directory,
  a non-executable file) → `FormatError("ffprobe could not be run at %s; install ffmpeg or set
  its path in Diop settings")`; `TimeoutExpired` → `FormatError("ffprobe timed out after
  %ss on <name>" % timeout)`; non-zero exit → `FormatError` carrying the last non-empty stderr
  line; invalid JSON → `FormatError`.
- `classify(path, probe=None, ffmpeg=DEFAULT_FFMPEG)` → `Plan`; **never raises**: a `FormatError`
  from the probe — including the `OSError`s `probe_streams` maps to one — is caught and becomes
  the extension-only fallback above. `probe` defaults to `probe_streams` and is injectable for
  tests, so the whole table is testable without ffmpeg. The extension is lower-cased first (as
  `content_type_for` does) and tested against `const.LIBRARY_EXTENSIONS`, with the `.mkv` remux
  row handled before the as-is check, so listing and classification share one accepted set;
  `.MKV` and `.MP4` classify like `.mkv` and `.mp4`. `Plan.audio` is the first supported audio
  stream for a `PLAY` and the first audio stream in the MP4-copyable set for a `REMUX`.
- `remux_command(plan, destination, ffmpeg=DEFAULT_FFMPEG)` → argv, exactly:

  ```
  [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", plan.path,
   "-map", "0:<video index>", ["-map", "0:<audio index>",] "-c", "copy", "-sn", "-dn",
   ["-tag:v", "hvc1",] "-movflags", "+faststart", destination]
  ```

  Absolute stream indices from ffprobe (cover art and unsupported tracks are excluded by the map
  itself), `-tag:v hvc1` only for HEVC, `-sn -dn` drops subtitles and data.
- `remux(plan, destination, ffmpeg=..., log=None, should_abort=None, popen=subprocess.Popen,
  poll_interval=0.2)` → runs `remux_command` via `popen` (injectable) with
  `stderr=subprocess.PIPE, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)` (0
  on POSIX) so stderr is captured and no console window appears on Windows; the fake `popen` in
  tests must accept those kwargs. It polls `communicate` in `poll_interval` slices so
  `should_abort()` (the session's `_abort_event.is_set`) terminates ffmpeg, waits for it (killing
  it after a short timeout) and raises
  `FormatError("cast aborted while remuxing")`; `FileNotFoundError` from `popen` →
  `FormatError("ffmpeg was not found; install ffmpeg or set its path in Diop settings")`, any
  other `OSError` → `FormatError("ffmpeg could not be run at <path>; install ffmpeg or set its
  path in Diop settings")`; a non-zero exit → `FormatError("<last stderr line>")`. None of these
  messages carries the `cannot cast <name>: ` prefix — `prepare` adds it. Logs at `info`
  `diop: remuxing <name> (video=<codec>, audio=<codec|none>) to <destination>` and
  `diop: remux finished in <s>s`.
- `prepare(path, ffmpeg=..., log=None, should_abort=None, probe=None, popen=None)` → `Prepared`,
  or raises `FormatError` with the refusal message. `PLAY` → `Prepared(path, content_type, None)`.
  `REMUX` → `tempfile.mkdtemp(prefix="diop-remux-")`, destination
  `<temp dir>/<source stem>.mp4` (so the media URL and logs keep the film's name), `remux(...)`,
  and the temp dir removed again if the remux raises, the `shutil.rmtree` inside a `try`/`except
  Exception` that logs at `debug` like `_close_resources`'s; a `FormatError` from the remux is
  re-raised as `FormatError("cannot cast <name>: <remux's message>")`; then
  `Prepared(destination, "video/mp4", temp dir)`.

`<name>` in every refusal and in the prefix `prepare` adds to a remux failure is
`os.path.basename(path)`, so diop's own text never carries the library directory; the one
exception is `cannot cast <name>: <ffmpeg's own error line>`, where ffmpeg quotes the input path
itself.

### Session integration (`session.py`)

- `CastSession.__init__` gains `ffmpeg=const.DEFAULT_FFMPEG` and `prepare=None` (default
  `format.prepare`), stored as `self._ffmpeg` / `self._prepare` — the same injected-collaborator
  seam as `client_factory`. `SessionManager.__init__` gains and stores both parameters, and
  `SessionManager.cast` forwards them to `CastSession`.
- `_run_start` (`session.py:82`) starts with:

  ```python
  try:
      prepared = self._prepare(path, ffmpeg=self._ffmpeg, log=self._log_fn,
                               should_abort=self._abort_event.is_set)
  except format.FormatError as error:
      raise CastError(str(error))
  with self._resource_lock:
      self._temp_dir = prepared.temp_dir
  self._check_abort()
  content_type = prepared.content_type
  lan_ip = media_server.resolve_lan_ip(self.bind_host, self.device_host)
  server = media_server.MediaServer(prepared.path, lan_ip,
                                    content_type=content_type, log=self._log_fn)
  ```

  Everything after that is unchanged, so a refusal or remux failure goes through the existing
  `start()` → `_handle_start_failure` path: `diop: cast failed: <message>` at `error`, state
  `failed`, no receiver or media server touched. An abort during remux lands there with
  `_abort_event` set and ends `idle`, as an abort during `connect()` does today: `_run_start`
  converts `FormatError` to `CastError`, and `_handle_start_failure` decides `idle` vs `failed`
  from `_abort_event`.
- `_close_resources` (`:250`) also swaps out `self._temp_dir` and, after stopping the server,
  `shutil.rmtree(temp_dir)` inside a `try`/`except Exception` that logs at `debug`. It is the single
  cleanup site: `_do_teardown` calls it on every path (stop, idle, failure, disconnect) and
  `_handle_start_failure` calls it again after teardown, so the remuxed file is deleted, best
  effort, once the media server that served it is closed (see Decisions: a request still
  streaming can keep the file open on Windows).

### Settings, timeout, listing

- `resources/settings.xml`: `<setting id="ffmpeg_path" type="text" label="Path to the ffmpeg
  executable (empty = ffmpeg on PATH)" default="" />`.
- `kodi.settings()` returns `"ffmpeg_path": addon.getSetting("ffmpeg_path") or
  const.DEFAULT_FFMPEG`; `service.py` passes `ffmpeg=settings["ffmpeg_path"]` to `SessionManager`.
- `const.CAST_REQUEST_TIMEOUT` 60 → 600 s: `/cast` now blocks until the remux has finished and the
  `LOAD` is acknowledged, and a feature-length stream copy can take minutes.
- `const.LIBRARY_EXTENSIONS = frozenset(MIME_TYPES) | {".mkv"}` and `library.list_videos` filters
  on it, so MKV files appear in the add-on listing and can be played (remuxed) or refused there.
  `const.MIME_TYPES` and `content_type_for` are unchanged, so `content_type_for(".mkv")` stays
  `application/octet-stream` and only the remuxed file (a real MP4) is ever advertised as
  `video/mp4`.
- `const.DEFAULT_FFMPEG = "ffmpeg"`, `const.FFPROBE_TIMEOUT = 15.0`.

## Implementation Steps

1. `plugin.video.diop/resources/lib/const.py`: add `DEFAULT_FFMPEG`, `FFPROBE_TIMEOUT`,
   `LIBRARY_EXTENSIONS`, and raise `CAST_REQUEST_TIMEOUT` to `600.0` with a one-line comment.
2. `plugin.video.diop/resources/lib/format.py` (new): `FormatError`, `Plan`, `Prepared`,
   `ffprobe_executable`, `probe_streams`, `classify`, `remux_command`, `remux`, `prepare` as
   specified above.
3. `plugin.video.diop/resources/lib/session.py`: `ffmpeg`/`prepare` constructor parameters,
   `_temp_dir`, the `prepare` call at the top of `_run_start`, temp-dir removal in
   `_close_resources`; `SessionManager` passes `ffmpeg` and `prepare` through.
4. `plugin.video.diop/resources/lib/kodi.py`, `resources/settings.xml`, `service.py`:
   `ffmpeg_path` setting read once at startup and passed to `SessionManager`.
5. `plugin.video.diop/resources/lib/library.py`: filter on `const.LIBRARY_EXTENSIONS`.
6. Tests: `tests/test_format.py` (new), `tests/test_session.py` additions,
   `tests/test_library.py` MKV expectation.
7. Docs: `docs/design.md`, `docs/cast-notes.md`, `README.md`, `plugin.video.diop/addon.xml`
   `<description>`, `AGENTS.md` layout/dependencies/errors.
8. Version: `plugin.video.diop/addon.xml` `version` → `0.2.0` and a `v0.2.0` section at the top of
   `plugin.video.diop/changelog.txt`.
9. Run `python3 -m unittest discover -s tests` and `python3 tools/build_repo.py --out dist` from
   the repo root, then the live checks in Manual Verification against the real Streamer.

## Files to Modify

- `plugin.video.diop/resources/lib/const.py`
- `plugin.video.diop/resources/lib/format.py` (new)
- `plugin.video.diop/resources/lib/session.py`
- `plugin.video.diop/resources/lib/library.py`
- `plugin.video.diop/resources/lib/kodi.py`
- `plugin.video.diop/service.py`
- `plugin.video.diop/resources/settings.xml`
- `plugin.video.diop/addon.xml`, `plugin.video.diop/changelog.txt`
- `tests/test_format.py` (new), `tests/test_session.py`, `tests/test_library.py`
- `docs/design.md`, `docs/cast-notes.md`, `README.md`, `AGENTS.md`

## Trade-offs

- **Remux to `faststart` MP4 rather than MPEG-TS**: MP4 carries an exact duration in its moov atom
  (the issue's "correct duration in the receiver's status"), the receiver documents `video/mp4`,
  `-tag:v hvc1` keeps HEVC in its Apple/Android-friendly tag, and AC-3/E-AC-3 have MP4 tags. If a
  live check shows AC-3-in-MP4 not decoding on the Streamer, switching the target is one constant
  (`remux_command` and `prepare`) and a `video/mp2t` content type.
- **Whole-file remux before `LOAD`** rather than serving ffmpeg's growing output: the media server
  takes a fixed size at construction and Range must be exact; the cost is that `/cast` blocks for
  the copy's duration instead of streaming while it writes.
- **`tempfile.mkdtemp` rather than a directory under the add-on data dir**: no new path plumbing
  through `CastSession`, and the OS reclaims anything a crash leaves behind; the cost is that a
  crashed remux's leftovers sit in the system temp directory until reboot.
- **Absolute `-map 0:<index>` indices** rather than `-map 0:v:0`/`0:a:0`: MKV cover art is a video
  stream, so `0:v:0` can name the cover instead of the film.
- **`prepare` as one injected callable on `CastSession`** rather than separate classify/remux
  seams: session tests need to prove the served bytes and the temp-dir cleanup without ffmpeg on
  the CI box, and one collaborator covers both.
- **Not run from an aborting-remux timeout**: a hung ffmpeg is only ended by the user's stop; a
  per-file deadline would need a progress measure no measurement supports.

## Decisions

- ffmpeg and ffprobe are required on the library machine and never vendored; without ffprobe an
  extension-only fallback casts supported extensions as-is and refuses MKV.
- Subtitle sidecars (SRT→WebVTT) and transcoding for DTS/PGS-only files are deferred.
- AFK: Remux progress and cancel — accepted: no progress dialog and no asynchronous `/cast`; a
  feature-length remux blocks `default.py:_play` inside `control.cast_file` for up to
  `const.CAST_REQUEST_TIMEOUT` (600 s) with no feedback, and the only stops that reach the remux
  are `service.py`'s `/stop` on Kodi shutdown and the client-side timeout (`_play` blocks before
  `setResolvedUrl`, a second `/cast` waits behind `SessionManager._cast_lock`). Issue #3 asks for
  neither progress nor cancellation, so no new UI or asynchronous casting machinery is added.
- AFK: Remux temp-dir cleanup is best-effort — `MediaServer` keeps `daemon_threads = True` and
  `stop()` joins only the serve_forever thread, so an in-flight `MediaHandler._stream` can still
  hold the remuxed file open when `_close_resources` runs `shutil.rmtree(temp_dir)`; on Windows
  that `PermissionError` is swallowed at `debug` and a `diop-remux-*` directory can be left
  behind. Joining handler threads and `media_server.py` changes stay out of scope; the Manual
  Verification expectation is softened to "gone once no request is still streaming" and a
  leftover is the documented best-effort case, not a failure.
- AFK: MOV is unchanged — `.mov` stays in the cast-as-is row of the classification table,
  annotated there as diop's existing MP4-family guess advertised as `video/quicktime`, not a
  receiver-documented container (MP4, WebM and MP2T are the documented ones); no behaviour change
  and no new container claim in `docs/design.md`.
- AFK: Subtitles — an MKV whose subtitle streams are all unsupported (e.g. PGS-only) is refused
  with a readable message, as issue #3 requires; a file cast as-is is never refused for its
  subtitles (an `.mp4` with `mov_text`, a `.ts` with DVB/teletext), and this change carries no
  subtitle track at all (`-sn` drops them in the remux); subtitle sidecars (SRT→WebVTT) and
  transcoding stay deferred.
- Implementation: when ffprobe or ffmpeg exits non-zero with empty stderr the message falls back to `ffprobe exited with status N` / `ffmpeg exited with status N` rather than an empty reason (the plan pinned only the last-stderr-line case), and `probe_streams` rejects a JSON report that is not an object with a `FormatError` so `classify` keeps its never-raises promise. Further departures from the pinned specs: both the ffprobe and the ffmpeg subprocess calls also pass `encoding="utf-8", errors="replace"` so a UTF-8 file name in ffprobe's JSON or ffmpeg's stderr decodes the same under any locale (`tests/test_format.py` pins those kwargs), and the unsupported-file-type refusal's extension list is derived from `const.LIBRARY_EXTENSIONS` (sorted, so it reads `.m4v, .mkv, .mov, .mp4, .ts and .webm`) instead of the literal list pinned above, so listing and the refusal share one accepted set. An exception other than `TimeoutExpired` escaping `process.communicate` in `remux` stops ffmpeg first and becomes `FormatError("ffmpeg failed while remuxing: <error>")`, so `prepare` reports a readable refusal and removes the temp dir only once ffmpeg is gone.

## Documentation

- `docs/design.md` → Playback: replace the format bullets with the classification table and the
  ffmpeg decision (required, not vendored; `ffmpeg_path` setting; extension-only fallback without
  it), and drop the ffmpeg open question. Under Open questions, rewrite the MKV/HEVC one: the
  listing no longer hides MKV (it is remuxed), direct MKV playback stays an open optimisation the
  probe experiment answers; record subtitle sidecars as deferred (needs a second URL on the media
  server).
- `docs/cast-notes.md`: add a "Remux to MP4 (H.264 + AC-3)" measurement section (content type
  `video/mp4`, remux duration for the fixture, the `MEDIA_STATUS` payload with `media.duration`
  and whether it matches the source, `GET ... 206` evidence) to be filled from the live check, and
  record the ffprobe/ffmpeg invocations the add-on uses.
- `README.md`: Requirements/usage note that remuxing MKV needs ffmpeg (and ffprobe) on the library
  machine, the `ffmpeg_path` setting (the path to the `ffmpeg` executable), and that DTS-only and
  PGS-only files are refused with a message; remove "remuxing MKV to MP4/MPEG-TS with ffmpeg"
  from Follow-up work; rewrite the Status sentence at `README.md:9` ("No discovery, no remuxing,
  no player state yet.") to mention MKV remuxing via ffmpeg and the refusals.
- `plugin.video.diop/addon.xml`: rewrite the `<description>` at `:12` ("Proof of concept: no
  discovery, no remuxing, no player-state mirroring yet.") to mention MKV remuxing via ffmpeg and
  the refusals, and bump `version` to `0.2.0`; `plugin.video.diop/changelog.txt` `v0.2.0` entry.
- `AGENTS.md` → Layout: add `resources/lib/format.py` (classification, `ffprobe`/`ffmpeg`
  invocation, `FormatError`) and its place in the dependency list (`session.py` uses `format.py`);
  add `FormatError` to the exception classes listed in the Errors convention.

## Testing Strategy

Automated, from the repo root with `python3 -m unittest discover -s tests`:

- `tests/test_format.py` (new file, adds `plugin.video.diop/resources/lib` to `sys.path` like
  `test_session.py`), all pure-Python against injected fakes:
  - `classify` table via `subTest` with a fake `probe` returning crafted ffprobe JSON:
    mp4 H.264+AAC → `play`/`video/mp4`; mp4 H.264+AAC with a `mov_text` subtitle → `play`; webm
    VP9+Opus → `play`/`video/webm`; ts H.264+MP3 → `play`/`video/mp2t`; ts H.264+MP3 with a DVB
    subtitle → `play`; `film.MKV` H.264+AC-3 → `remux`; `film.MP4` H.264+AAC → `play`; mkv
    H.264+AC-3 → `remux`/`video/mp4` with the right stream indices; mkv HEVC+AAC → `remux` (HEVC);
    mkv H.264 with audio `[dca, ac3]` → `remux` picking the AC-3 index; mkv H.264 with audio
    `[vorbis, aac]` → `remux` picking the AAC index; mkv H.264 + cover-art
    video stream + real video stream → remux maps the real video index; mkv video-only (no audio)
    → `remux` with `audio is None`; mkv H.264+DTS-only (audio codec `dca`) → `refuse`, reason
    naming the file and `DTS`; mkv H.264+AC-3+PGS-only subtitles → `refuse`, reason naming `PGS`;
    mkv H.264+AC-3+SRT subtitle → `remux`; mkv H.264+AC-3+WebVTT subtitle → `remux`; mkv
    H.264+Vorbis-only → `refuse`; mkv VP8 video → `refuse`; mkv MPEG-2 video → `refuse` naming
    `MPEG-2`; mkv with no video stream → `refuse`; `.avi` → `refuse` naming the file type; every
    refusal reason names the file and not the library directory.
  - probe failure fallback: a `probe` raising `FormatError` gives `play` for `.mp4`/`.webm`/`.ts`
    and `refuse` for `.mkv`, with the "remuxing MKV needs ffprobe; install ffmpeg or set its path in
    Diop settings" wording when the error is the probe's not-found one and "could not inspect the
    file with ffprobe" otherwise.
  - `ffprobe_executable`: `"ffmpeg"` → `"ffprobe"`; `C:\tools\ffmpeg.exe` → `C:\tools\ffprobe.exe`;
    `/usr/bin/ffmpeg` → `/usr/bin/ffprobe`.
  - `probe_streams` with a fake `run` accepting the `capture_output`, `text`, `timeout` and
    `creationflags` kwargs: asserts the exact argv (including the ffprobe path and the source
    path), those kwargs, and that the JSON on stdout is returned; a fake raising
    `FileNotFoundError` → `FormatError` naming `ffprobe`; a fake raising `PermissionError` →
    `FormatError` naming `ffprobe` and the settings hint; non-zero return code with stderr →
    `FormatError` carrying the last stderr line; invalid JSON → `FormatError`; `TimeoutExpired` →
    `FormatError`.
  - `remux_command`: exact argv for H.264+AC-3 (no `-tag:v`), for HEVC (with `-tag:v hvc1`), for
    video-only (no second `-map`), and that `-movflags +faststart`, `-c copy`, `-sn`, `-dn` are
    present and `-y`/`-nostdin` precede `-i`.
  - `remux` with a fake `popen` accepting the `stderr`, `text` and `creationflags` kwargs: success
    records argv and returns; exit code 1 → `FormatError` whose message contains the tail of
    stderr; `popen` raising `FileNotFoundError` → `FormatError` naming `ffmpeg` and the setting;
    `popen` raising `PermissionError` → `FormatError` naming `ffmpeg` and the setting; a fake whose
    `communicate` raises `TimeoutExpired` while
    `should_abort` returns True → `terminate()` was called and `FormatError("cast aborted while
    remuxing")` is raised.
  - `prepare` with fake `probe`/`popen`: `play` returns `Prepared(path, content_type, None)` and
    runs nothing; `remux` creates a temp dir, passes a destination inside it named after the
    source stem, returns `Prepared(dest, "video/mp4", temp_dir)` and the destination is what got
    served; a `FormatError` from the remux leaves no temp dir behind (glob the system temp dir for
    the prefix, or assert the path the fake `popen` saw no longer exists) and is re-raised as
    `FormatError("cannot cast <name>: ...")`; a refusal raises `FormatError` with the message and
    creates nothing.
- `tests/test_session.py` additions, injecting `prepare` into `CastSession`:
  - remux path: the fake `prepare` writes a remuxed temp dir/file and returns `Prepared(...)`; the
    test fetches the media URL from the running server and gets the prepared bytes (proving the
    server serves the remux output, Range included), and after `stop()` the temp dir is gone and
    the library file is still there.
  - refusal: `prepare` raising `FormatError("cannot cast film.mkv: subtitle codec PGS ...")` →
    `start()` raises `CastError` with that message, state is `failed`, `FakeCastClient` was never
    constructed (no receiver contacted), the `diop: cast failed: ...` line is logged at `error`,
    and no media server was started (`FakeCastClient` list empty, no `diop: serving` log).
  - abort during remux: `prepare` raising `FormatError("cannot cast film.mkv: cast aborted while
    remuxing")` after `session.stop()` set the abort event → state `idle`, nothing sent to a
    client, no temp dir left.
  - the `make_session` helper (`tests/test_session.py:156`) and the two `SessionManager(...)`
    sites (`:346`, `:363`) gain a `play`-style passthrough fake `prepare` accepting `ffmpeg=`,
    `log=` and `should_abort=` (`SessionManager.cast` forwards only `bind_host`, `log` and
    `client_factory` today, so `ffmpeg` and `prepare` are new parameters on `SessionManager` too
    and both must be forwarded from `cast`), so the existing tests keep using
    `const.content_type_for` and never spawn `ffprobe`.
- `tests/test_library.py`: the extension-filter test now expects `y.mkv` in the listing
  (`const.LIBRARY_EXTENSIONS`), while `noext`, `z.txt` and dotfiles stay out; add a `subTest`-style
  case that `.MKV` (uppercase) is listed too.
- `tests/test_range_server.py`: unchanged; `content_type_for(".mkv")` stays
  `application/octet-stream` because `.mkv` is not in `MIME_TYPES`.

## Manual Verification

The user asked for the live check against the real Google TV Streamer (`192.168.2.157`) wherever
possible. From this box (WSL2 on the Windows Kodi machine): the Streamer answers on
`192.168.2.157:8008/8009`, WSL has `ffmpeg 6.1` (`libx264`, `ac3`, `dca`, `srt`, `ass`, `dvdsub`
encoders), and a live cast must be driven by **Windows Python**
(`C:\Users\mades\scoop\apps\python\current\python.exe`) because WSL2's NAT address is not
reachable from the Streamer. Fixtures therefore live in the Windows-visible directory
`C:\Users\mades\diop-fixtures` (`/mnt/c/Users/mades/diop-fixtures` from WSL), and step 2 needs
a Windows ffmpeg build: unpack a static build with `ffmpeg.exe` and `ffprobe.exe` side by side
under `C:\Users\mades\ffmpeg\bin\`. If none can be obtained, step 2's fallback (remux from WSL
into that same fixture directory, cast the MP4 from Windows Python) is the only live check that
does not need one.

1. **Fixtures (WSL, `/mnt/c/Users/mades/diop-fixtures`)** — run from that directory, 20 s test MKVs:
   - `ffmpeg -y -f lavfi -i testsrc=size=640x360:rate=25 -f lavfi -i
     sine=frequency=440:sample_rate=48000 -t 20 -c:v libx264 -preset ultrafast -pix_fmt yuv420p
     -c:a ac3 -b:a 192k -f matroska mkv-h264-ac3.mkv`
   - the same with `-c:a dca -strict -2 -b:a 384k` → `mkv-h264-dts.mkv`
   - the same AC-3 fixture plus an ASS subtitle track (`-c:s ass` from a two-line SRT) →
     `mkv-h264-ac3-ass.mkv` (ffmpeg has no PGS encoder; any unsupported subtitle codec takes the
     same branch, and PGS codec names are covered by the unit tests)
   Then run classification from WSL Python against the real files: a scratch script importing
   `format`, run with `PYTHONPATH=plugin.video.diop/resources/lib` — expected: `remux` for
   `mkv-h264-ac3.mkv`, `refuse` naming `DTS` for `mkv-h264-dts.mkv`, `refuse` naming `ASS` for
   `mkv-h264-ac3-ass.mkv`. Catches what a fake probe cannot: real ffprobe codec names and JSON.
2. **MKV (H.264 + AC-3) plays on the Streamer via remux, with the correct duration** — run the
   live cast from Windows Python: `CastSession(r"C:\Users\mades\diop-fixtures",
   "192.168.2.157", log=print, ffmpeg=r"C:\Users\mades\ffmpeg\bin\ffmpeg.exe")` on
   `mkv-h264-ac3.mkv` (`ffprobe.exe` is derived from that `ffmpeg` directory by
   `ffprobe_executable`), poll `status()` for ~25 s, then `stop()`. Expected log: `diop: remuxing
   mkv-h264-ac3.mkv (video=h264, audio=ac3) to ...`, `diop: remux finished in ...s`, `state
   connecting -> launching -> loading -> buffering -> playing`, a `MEDIA_STATUS` with
   `media.duration` ≈ 20 and
   `GET /<token>/mkv-h264-ac3.mp4 ... 206` from `192.168.2.157`, the picture on the TV, and the
   `diop-remux-*` directory gone after `stop()` once no request is still streaming (a leftover on
   Windows while the TV is still fetching is the documented best-effort case, not a failure). The
   two `diop: remux*` lines and the `diop-remux-*` directory check apply only to the primary
   path; in the fallback the session takes the extension-only `PLAY` path (no remux line, no temp
   dir). If no Windows ffmpeg can be obtained: run `format.remux_command` from WSL ffmpeg to
   produce the MP4 in `/mnt/c/Users/mades/diop-fixtures` and live-cast that MP4 from Windows
   Python with
   `library_dir=r"C:\Users\mades\diop-fixtures"` and no `ffmpeg=` — that still proves the receiver
   decodes AC-3 in the remuxed MP4 and reports the right duration. Record the observed
   `MEDIA_STATUS` payload in `docs/cast-notes.md`.
   Not automated: needs the physical Streamer and a reachable ffmpeg.

## Open Questions

- None.
