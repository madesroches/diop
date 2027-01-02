# Cast notes

What the PoC add-on (`plugin.video.diop`) and the probe (`tools/cast_probe.py`) implement, plus the
measurements and experiments recorded on real hardware.

## Transport and envelope

- TLS to `device_host:8009` (5 s connect timeout). Trust is out of scope: the Streamer presents a
  self-signed certificate, so the client uses `verify_mode=CERT_NONE`, `check_hostname=False`.
- Wire framing: 4-byte big-endian length, then a `CastMessage` protobuf.
- `CastMessage` fields written by `resources/lib/proto.py`:

| Field | # | Wire type | Value |
|---|---|---|---|
| `protocol_version` | 1 | varint | `0` (`CASTV2_1_0`) |
| `source_id` | 2 | length-delimited | `sender-0` |
| `destination_id` | 3 | length-delimited | `receiver-0` or an app's `transportId` |
| `namespace` | 4 | length-delimited | see below |
| `payload_type` | 5 | varint | `0` (`STRING`) |
| `payload_utf8` | 6 | length-delimited | JSON |

- `--envelope minimal` (probe) omits fields 1 and 5: the experiment question is which of them the
  Streamer insists on.
- Responses are decoded by walking tags; wire types 0 and 2 are handled, unknown field numbers are
  skipped, anything else is a `ProtoError`.

## Namespaces and message shapes

- `urn:x-cast:com.google.cast.tp.connection` — `CONNECT` (full payload with `origin`, `userAgent`
  `diop/0.1` and `senderInfo`; `--connect-payload bare` sends `{"type": "CONNECT"}` only).
- `urn:x-cast:com.google.cast.tp.heartbeat` — `PING` every 5 s, `PONG` expected; 15 s without a
  `PONG` counts as a dead connection.
- `urn:x-cast:com.google.cast.receiver` (always to `receiver-0`) — `LAUNCH {"appId": "CC1AD845"}`,
  `STOP {"sessionId": ...}`; answers are `RECEIVER_STATUS` with `status.applications[]` carrying
  `appId`, `sessionId`, `transportId`, or `LAUNCH_ERROR` with a `reason`. See "Receiver launch"
  below: `LAUNCH` must carry a `requestId`.
- `urn:x-cast:com.google.cast.media` (to the app's `transportId`) — `LOAD` with `media.contentId`
  (the LAN URL), `media.contentType`, `media.streamType: "BUFFERED"`,
  `media.metadata: {"metadataType": 0, "title": ...}`, `autoplay: true`, `currentTime` = the
  resume offset (`0` unless the cast was started mid-file; see "Resume offset (LOAD currentTime)"
  below), and `STOP` with `mediaSessionId`. Replies and updates are `MEDIA_STATUS` with
  `status[].mediaSessionId`, `playerState`, `idleReason`, `currentTime`, and for the Default Media
  Receiver also `extendedStatus`. See "Transient IDLE after LOAD" below and "PLAY/PAUSE/STOP"
  below for the transport requests the stub player mirrors.

## Receiver launch

Measured on the Google TV Streamer (`192.168.2.157`):

- `LAUNCH` must carry a `requestId`. Without one the Streamer answers nothing for 20 s and launches
  nothing, which used to surface as "timed out waiting for the receiver to launch CC1AD845".
- With a `requestId`, `LAUNCH` is answered by `LAUNCH_STATUS` after ~13 ms and then by a
  `RECEIVER_STATUS` naming `CC1AD845` after ~2.63 s from a cold receiver.
- `LAUNCH_ERROR` carries a `reason` (`CANCELLED` is the one pychromecast retries); it is reported
  as `LAUNCH failed: <reason>` and not retried.
- `CONNECT` alone produces no unsolicited `RECEIVER_STATUS`, so the session has to launch before it
  can learn `sessionId`/`transportId`.
- `LAUNCH_STATUS` and `MULTIZONE_STATUS` are messages `CastClient` does not handle; they and any
  other unrecognised receiver message are logged at `info` (`diop: unhandled message in ...`), and a
  `RECEIVER_STATUS` without `CC1AD845` is logged at `info` too, so a failed cast leaves a trace in
  `kodi.log` without Kodi debug logging.

`session.py` and `tools/cast_probe.py` therefore send `LAUNCH` through `CastClient.request()` with
`RECEIVER_STATUS_TIMEOUT` and spend one deadline on both waits: the reply may already be the
`RECEIVER_STATUS` (which also reached `on_status`), or a `LAUNCH_STATUS` that leaves the receiver
status event unset until the `RECEIVER_STATUS` arrives.

## Transient IDLE after LOAD

Measured on the Google TV Streamer (`192.168.2.157`, issue #19):

- An empty `MEDIA_STATUS` (`status: []`, `requestId: 0`) arrives ~100 ms after `LOAD`.
- ~450 ms after `LOAD` the receiver answers with a `MEDIA_STATUS` carrying `mediaSessionId 1`,
  `currentItemId 1`, top-level `playerState "IDLE"`, `currentTime 0`, `media.contentId` = the LAN
  URL, **no `idleReason`**, and `extendedStatus {"playerState": "LOADING", "mediaSessionId": 1}`.
  Nothing in the sequence reports `playing` or `buffering` before that reply.
- Treating that `IDLE` as end-of-playback tore the cast down ~80 ms after the receiver accepted
  `LOAD`, before the TV could fetch the file.

`session.py` and `tools/cast_probe.py` therefore resolve every `MEDIA_STATUS` entry through
`const.effective_player_state(status)`: when the top-level `playerState` is `IDLE`, no `idleReason`
is present and `extendedStatus.playerState` is a non-`IDLE` state, the extended state is used
instead and the contradiction is logged (`session.py` at `info`:
`diop: ignoring media IDLE: extendedStatus playerState=LOADING`; `tools/cast_probe.py` prints
`ignoring media IDLE: extendedStatus playerState=LOADING`). Every real end of playback
(`FINISHED`, `CANCELLED`, `ERROR`, `INTERRUPTED`, a bare `IDLE`, or an `extendedStatus` that is
itself `IDLE`) still tears down, and there is no load deadline: a receiver stuck at `LOADING` keeps
the session alive until the user stops it, while heartbeat and disconnect handling still end a cast
whose connection dies.

## Resume offset (LOAD currentTime)

`LOAD` carries the start offset in `currentTime`, with no `SEEK` request after it:
`mode=cast&start_time=<seconds>` and `mode=cast-current` (Kodi's `Player.GetProperties` position)
both pass it to `CastSession.start()`, and `tools/cast_probe.py --start-time SECONDS` sends the same
field so the receiver's behaviour can be measured in one command:

    python tools/cast_probe.py 192.168.2.157 /path/file.mp4 --start-time 20

Fill in from the live run on the Google TV Streamer (`192.168.2.157`, from Windows Python because
WSL2's NAT address is not reachable from the TV):

- `LOAD` payload sent (`currentTime 20`):
- Observed `MEDIA_STATUS` `currentTime` (≥ 20 means the receiver honours the offset):
- Observed `Player.Open` with the plugin URL (`plugin://plugin.video.diop/?mode=cast&path=…`,
  percent-encoded) through Kodi's web server `http://127.0.0.1:8080/jsonrpc`:

## Remux to MP4 (H.264 + AC-3) — former path

The remux path was removed after issue #32 measured that the Streamer plays MKV directly (see
"Experiment: MKV/HEVC direct playback" below); this section keeps the former invocation and the
measurements taken while it was the add-on's path. The receiver documents no MKV, so the add-on
used to turn an MKV into a `faststart` MP4 with ffmpeg on the library machine
(`resources/lib/format.py`) and serve that file to the same receiver:

    ffprobe -v error -print_format json -show_format -show_streams <file>
    ffmpeg -nostdin -hide_banner -loglevel error -y -i <file> \
        -map 0:<video index> [-map 0:<audio index>] -c copy -sn -dn \
        [-tag:v hvc1] -movflags +faststart <temp dir>/<stem>.mp4

- `ffprobe` is taken from the same directory as the configured `ffmpeg` (`ffprobe.exe` beside
  `ffmpeg.exe` on Windows, found by string search, not `os.path.dirname`, so a Windows setting
  resolves the same way on POSIX). `-v error -print_format json -show_format -show_streams`
  gives the codec names and absolute stream indices (the remux mapped the indices; the
  classification reads the codec names).
- `-sn -dn` drops subtitles and data; `-tag:v hvc1` is added only for HEVC; the absolute
  `-map 0:<index>` indices keep MKV cover art (`disposition.attached_pic == 1`) out of the copy.
- The remuxed file was served as `video/mp4` (`content_type_for(".mkv")` stayed
  `application/octet-stream`), the media URL kept the film's name (`<stem>.mp4`), and `LOAD`
  carried `contentType "video/mp4"`.
- The whole file was remuxed before `LOAD`: the media server takes a fixed size at construction
  and Range must be exact, so `/cast` blocked for the copy's duration (timeout 600 s). The temp
  directory (`tempfile.mkdtemp(prefix="diop-remux-")`) was removed, best effort, after the media
  server was stopped; on Windows a request still streaming could keep the file open and the
  directory was then left behind.

Measured on the Google TV Streamer (`192.168.2.157`), fixture `mkv-h264-ac3.mkv` (20 s 640x360
H.264 + AC-3, synthesized with ffmpeg's `testsrc`/`sine` filters):

- Classification of those fixtures with the then `format.classify()` and the real ffprobe
  (6.1.1): `mkv-h264-ac3.mkv` → `remux` (video `h264` index 0, audio `ac3` index 1),
  `mkv-h264-dts.mkv` → `refuse` naming `DTS`, `mkv-h264-ac3-ass.mkv` → `refuse` naming `ASS`.
- Live cast, driven from Windows Python 3.12.4 with a Windows ffmpeg/ffprobe 9.1 (gyan.dev
  essentials build) passed as the `ffmpeg` path, media server on `192.168.2.142`:
  `diop: remuxing mkv-h264-ac3.mkv (video=h264, audio=ac3) to
  C:\Users\mades\AppData\Local\Temp\diop-remux-mkij1739\mkv-h264-ac3.mp4`, then
  `diop: remux finished in 0.2s` for the 20 s fixture.
- States: `connecting -> launching -> loading -> buffering -> playing`; the empty `MEDIA_STATUS`
  at +375 ms, the `IDLE` + `extendedStatus LOADING` `LOAD` reply at +452 ms (ignored as in issue
  #19), `GET /<token>/mkv-h264-ac3.mp4 HTTP/1.1" 206` from `192.168.2.157` (debug log), `BUFFERING`
  at +672 ms, `PLAYING` at +702 ms with `videoInfo {640x360, hdrType sdr}` and `media.duration
  20` — exactly the 20 s source; `diop: timing load->playing=702ms currentTime>0=none`. The cast
  played to the end: `IDLE`/`idleReason FINISHED` at +21031 ms, then teardown to `idle`.
- Refusals on the same path: `mkv-h264-dts.mkv` fails with `cannot cast mkv-h264-dts.mkv: audio
  codec DTS is not supported by the TV and diop does not transcode (...)` and
  `mkv-h264-ac3-ass.mkv` with `cannot cast mkv-h264-ac3-ass.mkv: subtitle codec ASS is not
  supported by the TV (only SRT and WebVTT text subtitles are)`; both end in state `failed`
  without launching the receiver or creating a temp directory. The subtitle refusal was dropped
  with the remux path: the ASS fixture now plays directly to `FINISHED` (see below).
- `diop-remux-*` temp directory: created for the remux (`%TEMP%\diop-remux-<random>\`), removed
  on teardown — `%TEMP%\diop-remux-*` was empty before the cast and after the cast ended
  (`FINISHED` at +21 s) and after `stop()`.

## PLAY/PAUSE/STOP

The add-on used to send only `LOAD` and `STOP`. Kodi's stub player is now mirrored onto the
transport (`resources/lib/session.py`), so three more media requests go through
`CastClient.request()` on the app transport, each with a fresh `requestId` and a 5 s
`MEDIA_COMMAND_TIMEOUT`:

- media `PLAY {"mediaSessionId": ...}` and `PAUSE {"mediaSessionId": ...}` — sent when Kodi's
  stub starts/resumes while the Cast session is `PAUSED`, or pauses while it is not, and mirrored
  back the other way with `Player.PlayPause` when the receiver reports `PAUSED`/`PLAYING`.
- media `STOP {"mediaSessionId": ...}` — unchanged, still what `stop()` and a stub stop send.

`cast.EXPECTED_REPLIES` pins both new requests to `("MEDIA_STATUS",)`, so a `PLAY_ERROR` or a
wrong-type reply raises `CastError` naming the failure instead of being taken for a status
update. The receiver's answering `MEDIA_STATUS` is what moves the remembered player state, and
the mirror only acts on a *transition* (`PLAYING -> PAUSED`, `PAUSED -> PLAYING`), so an answer
never loops back onto Kodi.

- Media `PLAY`/`PAUSE` observed on the Google TV Streamer (`192.168.2.157`):
  (fill in from the live run: payload, `requestId`, the `MEDIA_STATUS` it is answered with and its
  latency)

## Stub stream (WAV silence)

While a cast runs, Kodi plays a synthetic silent WAV served from `127.0.0.1`
(`resources/lib/stub.py`), so a remote such as Yatse sees a player with the item's title, art and
real duration; the two sides then mirror pause/resume/stop. The container is 8-bit **unsigned**
mono PCM at 8000 Hz, silence being the `0x80` mid-scale byte:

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

- `data_size = round(duration * 8000)` samples, rounded up to an even count (RIFF chunks are
  padded; the extra sample is 125 µs of silence). 8000 bytes per second means a 2-hour film
  advertises 57.6 MB that never exists on disk; the file's duration *is* its `data` chunk size,
  seeking is a byte offset, and a `Range` request at any offset is either a slice of the 44-byte
  header or `b"\x80" * n`. Nothing is encoded or decoded: no ffmpeg and no temp file.
- The two uint32 chunk sizes cap a stub at ~149 hours: `MAX_DATA_SIZE = 4294967258`, the largest
  **even** data size whose `36 + data_size` still fits a uint32. A longer duration is clamped and
  logged at `warning` through the stub's `log` callable.
- The duration comes from ffprobe first (`format.Plan.duration`: `format.duration`, else the first
  stream's `duration`), then from the caller's listitem (`/cast`'s `duration`). With neither there
  is no stub server, `stub_url` is `None` in the `/cast` reply, and the cast behaves as it did
  before (`diop: no stub player for <name>: its duration is unknown` at `info`).
- One `MediaServer` per cast serves it on `127.0.0.1:0` (only Kodi on this machine fetches it, so
  it is never exposed on the LAN) at its own `/<32 hex token>/stub.wav` path; the reply carries
  `http://127.0.0.1:<port>/<token>/stub.wav` as `stub_url`, and the plugin hands that URL to Kodi
  (`xbmcplugin.setResolvedUrl` when Kodi gave a handle, `xbmc.Player().play` when it did not).

Measured on the Google TV Streamer (`192.168.2.157`), live run from Windows Python with the
add-on symlinked into Kodi 21:

- `kodi.log` lines: `diop: serving the stub for <name> at http://127.0.0.1:<port>/<token>/stub.wav
  (<duration>s)`, debug
  `diop: media 127.0.0.1 - "GET /<token>/stub.wav HTTP/1.1" 206` and the same `HEAD` line:
  (fill in from the live run)
- Which Kodi player opened the stub — `Player.GetActivePlayers` `{playerid, type}` (audio or
  video) and whether the screen is black:
  (fill in from the live run)
- `Player.GetItem` `file` / `title` / duration for the stub, and what the library machine's
  screen shows during a cast:
  (fill in from the live run)
- States across a cast, a pause from Yatse, a pause from the TV, and a stop from Kodi:
  (fill in from the live run)

## Media server

- `ThreadingHTTPServer` bound to `(lan_ip, 0)`; `lan_ip` is the `bind_host` setting when set,
  otherwise the address the kernel routes toward `device_host:8009`.
- One LAN media server (the real file) plus one loopback stub server (the silent WAV) per cast,
  each serving exactly one resource at its own `/<32 hex chars>/<quoted name>` token path
  (`FileSource` on the LAN, `stub.SilenceStub` on `127.0.0.1`). GET and HEAD only, exact path
  match, `Range: bytes=start-end | start- | -suffix`, 64 KiB streaming chunks, `Accept-Ranges:
  bytes`, 416 with `Content-Range: bytes */<size>` when unsatisfiable; both are closed on
  teardown.

## Measurements (fill in from kodi.log `diop:` lines)

Measured from Windows Python (Python 3.12), not from the Kodi add-on: a 60 s 1280x720 H.264/AAC
MP4 (25 MB) cast to the Google TV Streamer (`192.168.2.157`) with the media server on
`192.168.2.142:56954`; states went `connecting -> launching -> loading -> buffering -> playing`,
then `idle` on stop.

- `MEDIA_STATUS` payloads observed on the Streamer: after `LOAD`, an empty `MEDIA_STATUS`
  (`status: []`, `requestId: 0`) at +421 ms, then the `LOAD` reply at +483 ms with top-level
  `playerState "IDLE"` and `extendedStatus.playerState "LOADING"` (no `idleReason`,
  `currentTime 0`, `mediaSessionId 1`) — see "Transient IDLE after LOAD". Then `BUFFERING` at
  +780 ms and `PLAYING` at +858 ms with the media entry carrying
  `videoInfo {width 1280, height 720, hdrType sdr}` and `duration 60`. On `stop()`, a
  `MEDIA_STATUS` with `IDLE`/`CANCELLED` at +35671 ms.
- `idleReason` values observed (`FINISHED`, `CANCELLED`, `ERROR`, `INTERRUPTED`): `CANCELLED` on
  `stop()`; `FINISHED`, `ERROR` and `INTERRUPTED` not observed.
- `diop: timing load->playing=<ms>ms currentTime>0=<ms>ms` line(s):
  `diop: timing load->playing=858ms currentTime>0=none` at teardown; the receiver sent no further
  `MEDIA_STATUS` with `currentTime > 0` during the 35 s cast, so `currentTime>0` stays unmeasured.
- Media server evidence: `diop: media 192.168.2.157 - "GET /<token>/diop-test.mp4 HTTP/1.1" 206`
  at +500 ms after the `LOAD` reply, so the media URL is reachable from the Streamer.
- On the receiver `STOP`: answered with a `RECEIVER_STATUS` without `CC1AD845`, then
  `state stopping -> idle`.

## Experiment: MKV/HEVC direct playback

    python3 tools/cast_probe.py 192.168.2.157 /path/file.mkv --content-type video/x-matroska

Measured 2027-01-01 on the Google TV Streamer (`192.168.2.157`) from Windows Python with a
scratch Range server and `LOAD` `streamType: "BUFFERED"` (`GET_STATUS` polling, no remux):

- The 20 s fixtures `mkv-h264-ac3.mkv`, `mkv-h264-dts.mkv` and `mkv-h264-ac3-ass.mkv` all went
  `BUFFERING` -> `PLAYING` ~0.3-0.4 s after the `LOAD` reply, reported `duration 20`, advanced
  `currentTime` at 1x and ended `IDLE`/`FINISHED` ~20.4 s after `PLAYING`; one
  `GET ... Range: bytes=0-` per cast.
- The issue #32 file `HBO.The.Inventor...mkv` (1.81 GB, HEVC 1080p + AAC 5.1 + subrip, 7121.99 s):
  the `LOAD` reply was already `PLAYING` with `videoInfo {"width": 1920, "height": 1080,
  "hdrType": "sdr"}`, `duration 7121.99` and a `tracks` list; `LAUNCH` -> `PLAYING` 0.34 s
  (the 2.5 s launch included in another run). Range requests: `bytes=0-`, `bytes=1811546112-`
  (tail: MKV cues/index) and `bytes=98304-`. `SEEK` to 1800 answered `PLAYING` `currentTime 1800`,
  and `currentTime` advanced 1800 -> 1807 over three polls with `GET` ranges `bytes=1811480576-`
  and `bytes=563838976-`.
- The 720p H.264/AAC MKV `10.Cloverfield.Lane.2016.720p.HDRip.800MB.MkvCage.mkv` (841 MB,
  6212.04 s): `PLAYING` with `duration 6212.042`; `SEEK` to 900 answered `currentTime 900` with
  `videoInfo {"width": 1280, "height": 536, "hdrType": "sdr"}`; Range requests `bytes=0-`, the
  tail and cue offsets.
- Conclusion for the open question in `docs/design.md`: the Streamer's Default Media Receiver
  (mediashell) plays Matroska directly with `contentType video/x-matroska`, including HEVC and
  H.264 video, AC-3/DTS/AAC audio tracks and SRT/ASS subtitle tracks, with Range and seek working
  — the receiver's documented container list does not bind this device. Caveat: Cast status cannot
  confirm audio decoding or subtitle rendering; the DTS and ASS fixtures reaching `FINISHED` proves
  container/video playback only.
- The `LOAD` `contentType` does not matter to this receiver: the same fixture MKV also played with
  `video/mp4`, `video/webm` and `application/octet-stream`.
- Library sample (68 top-level MKVs in `G:\Films`: video H.264 57 / HEVC 10, plus 4 with MJPEG
  cover-art streams; audio AAC, AC-3, E-AC-3, DTS; subtitles `subrip`, `ass`, PGS, `dvd_subtitle`;
  no MPEG-2/VC-1/MPEG-4 video and no TrueHD/FLAC/Opus in that sample). Direct-played as-is:
  `Flashdance...HEVC...BONE.mkv` (HEVC + AAC + PGS), `The Salt of the Earth` (H.264 + AC-3 +
  `dvd_subtitle`), `Deadpool.and.Wolverine.2024...H.265-FLUX.mkv` (HEVC 2160p + E-AC-3),
  `Kingsman.The.Golden.Circle...mkv` (H.264 + AC-3 + 4 MJPEG cover-art streams),
  `Novocaine.2025...Dual YG.mkv` (H.264 + two AC-3 tracks) and `Green Room...DTS-JYK.mkv`
  (H.264 + DTS): all reached `PLAYING` with the correct duration and accepted `SEEK`; all but
  Green Room then reached `FINISHED`. Green Room played from the start and seeked to 60 s fine but
  stayed `PLAYING` with `currentTime` frozen at 5640 s and 5696 s (of 5701 s) on late seeks — its
  cue index or tail is the suspected cause; untested codecs outside the library (MPEG-2/VC-1/
  MPEG-4/VP8/VP9/AV1, TrueHD/FLAC/Opus/Vorbis) have no direct-play result.

## Can the remux be streamed?

Measured on the same device with a scratch HTTP server and ffmpeg 9.1 (Windows):

- Fragmented MP4 target: `-movflags +frag_keyframe+empty_moov+default_base_moof+delay_moov
  -frag_duration 1000000` — without `+delay_moov`, AC-3 fails with `Cannot write moov atom before
  AC3 packets. Set the delay_moov flag to fix this.` The moov's `mvhd`/`mdhd` duration is 0 (no
  `mehd`).
- Served as an unknown-length HTTP/1.1 chunked response from a growing file (`Range: bytes=0-`
  answered 200 chunked): the 20 s H.264/AC-3 and HEVC/AAC fixtures went `BUFFERING` -> `PLAYING`
  after the first fragments (with ffmpeg throttled to 1x via `-re`) and played to `FINISHED`.
  The receiver's reported `duration` starts at the first fragment (1.024/1.001 s) and grows as it
  parses (1.024 -> 3.56 -> 8.56 -> 19.96); a `duration` in the `LOAD` media object is ignored.
- `SEEK` on that growing chunked stream (to 15 s while 8.5 s was written) restarted playback at
  `currentTime 0` and issued no new `GET` — a chunked response cannot serve Range/seek. Nearly
  every fragment produced a `MEDIA_STATUS` push (dozens per second while copying).
- A full-speed chunked fMP4 of the 1.81 GB HEVC film (`GET` at 2.28 s, `PLAYING` at 2.62 s) fell
  back to `BUFFERING` at 3.06 s with `currentTime 0.227`, `duration 3.295`, and stayed there for
  the rest of two runs (~15 s and ~9 s observed; a longer repeat was not run); the 20 s HEVC
  fixture streamed fine, so this stall is unexplained.
- The complete 1.81 GB fMP4 served statically with Range: the receiver issued 632 Range `GET`s in
  12 s (one per fragment, ~0.5-1 MB each) and `GET_STATUS`/`SEEK` timed out after 5 s without
  reaching `PLAYING` in the observed window.
- Progressive MPEG-TS (`-f mpegts`, `video/mp2t`, complete file with Range): `IDLE`/`ERROR`
  ~150 ms after the `GET`.
- HLS (`-f hls -hls_time 2 -hls_playlist_type event`): H.264 + AAC played the complete EVENT
  playlist and TS segments to `FINISHED` with `duration 20`; H.264 + AC-3 fetched the playlist
  and `seg000.ts` then went `IDLE`/`ERROR`; a playlist growing while ffmpeg writes was not
  completed. HLS also needs a playlist plus many segment URLs, more than one resource per cast.
- Warm timings for the 1.81 GB film (G: USB -> C: fixture, Windows ffmpeg): `+faststart` 3.90 s,
  fragmented (no faststart pass) 2.81 s; the issue's cold faststart run was 19.9 s.
- Conclusion: the remux output can be streamed (fMP4 over chunked HTTP, HLS for AAC), but it loses
  the known duration, Range/seek and quiet status updates, while direct playback of the MKV needs
  none of it.

## Experiment: which envelope fields the Streamer insists on

    python3 tools/cast_probe.py 192.168.2.157 /path/file.mp4 --connect-payload bare
    python3 tools/cast_probe.py 192.168.2.157 /path/file.mp4 --envelope minimal

- Bare `CONNECT` payload:
- Minimal envelope (`protocol_version` and `payload_type` omitted):

## Spike: minimal UPnP MediaRenderer on Kodi (issue #24)

Question: does Kodi's own `CUPnPPlayer` pick up a throwaway UPnP MediaRenderer and play through it,
so a diop add-on could keep Kodi-side player state without the video passing through Kodi
(issue #23)? Measured with a scratch Python script (no add-on code, not in the repo): SSDP responder
(M-SEARCH answers + `ssdp:alive` every 20 s, uuid `5d10f24a-…`), device description
`urn:schemas-upnp-org:device:MediaRenderer:1` named `Diop (living-room TV)` with
`AVTransport:1` / `ConnectionManager:1` / `RenderingControl:1`, their SCPDs, SOAP control
(`/ctrl/<service>`) and GENA (`/evt/<service>`), served on `http://192.168.2.142:9199`; the script
logs every request (SSDP, HTTP, SOAP, GENA) and, when wired, runs `CastSession` (repo 0.2.0 lib)
on AVTransport `Play`. Fixtures in a scratch library dir, Kodi 21.3.0 (`20251031-a3a448d26b`) and
Kodi 22.0-RC2 (`20261203-04f6b7b008`, the Piers nightly), both on `192.168.2.142`, TV
`192.168.2.157`.

### Verdict

**Pass** on both Kodi versions: the renderer is discovered and listed as a player, a
`playercorefactory.xml` rule routes a video path to it, and `Play` → diop `CastSession` puts the
file on the TV while Kodi keeps a real (remote) player: `Player.GetActivePlayers` reports
`playertype: "remote"`, `Player.GetProperties` (time, totaltime, percentage, speed) and
`Player.GetItem` (what `xbmc.Player().getPlayingFile()` returns) are live and follow the cast,
and pause/seek/stop work from both sides. Two limits are recorded below: no on-screen Kodi
OSD/scrubber (the GUI stays on the Home window), and Omega needs the renderer's GENA eventing.

### Discovery and subscription

- Kodi 21.3 never sends M-SEARCH. It learns the renderer from the periodic `NOTIFY * HTTP/1.1` +
  `NTS: ssdp:alive` multicast (`239.255.255.250:1900`, one per NT: `upnp:rootdevice`,
  `uuid:<uuid>`, the device type and each service type): `GET /dd.xml` and the three SCPDs within
  ~0.1 s, `SUBSCRIBE` to `AVTransport`, `ConnectionManager` and `RenderingControl`
  (`CALLBACK: <http://192.168.2.142:1544/<uuid>/urn:upnp-org:serviceId:<Service>>>`,
  `TIMEOUT: Second-1800`), and `200 OK` on the initial `NOTIFY` the renderer posts to that URL
  (`SID`, `SEQ: 0`, `upnp:event` / `upnp:propchange`). The renderer's subscription path must
  match `/<uuid>/<serviceId>` — Platinum rejects anything else.
- Kodi 21.3 never calls `ConnectionManager.GetProtocolInfo` (confirms xbmc#29239): `SinkProtocolInfo`
  is populated only by the `ConnectionManager` initial `NOTIFY` property. Our sink list was
  `http-get:*:video/mp4:*`, `…:video/x-matroska:*`, `…:video/webm:*`, `…:audio/mpeg:*` and the like —
  the 4th field `*` is what `PLT_ProtocolInfo::Match` needs to match Kodi's
  `http-get:*:video/mp4:DLNA.ORG_PN=…;DLNA.ORG_OP=01;…` resource. The router (`192.168.2.1`) did
  call `GetProtocolInfo`; Kodi 21.3 did not.
- Kodi 22.0-RC2 sends `M-SEARCH` (`ST: upnp:rootdevice`, ephemeral source port, answered unicast),
  also reacts to `ssdp:alive`, calls `ConnectionManager.GetProtocolInfo` (the xbmc#29239 fix, so
  GENA is no longer needed for `SinkProtocolInfo`) and still subscribes to all three services.
- Both versions need all three services (`AVTransport`, `ConnectionManager`, `RenderingControl`) or
  `PLT_MediaController::OnDeviceAdded` drops the device. The player is registered with the
  friendly name: kodi.log `CPlayerCoreConfig::<ctor>: created player Diop (living-room TV)`
  (preceded by `CPlayerCoreFactory::GetPlayer(Diop (living-room TV)): no such player`).
- With `<playercorefactory><rules name="diop-spike"><rule name="diop upnp renderer" video="true"
  filename="…" player="Diop (living-room TV)"/></rules></playercorefactory>` Kodi logs
  `CPlayerSelectionRule::GetPlayers: adding player: Diop (living-room TV) for rule: diop upnp
  renderer` and plays the item through the renderer with no GUI dialog (rule names are matched
  against the discovered remote players at selection time).

### Play sequence (Kodi 21.3 and 22.0-RC2)

AVTransport SOAP actions on the renderer, in order: `GetTransportInfo` (state `NO_MEDIA_PRESENT`) →
`SetAVTransportURI` → `Play` → `GetTransportInfo` + `GetPositionInfo` every ~500 ms back-to-back
(`CUPnPPlayer::UpdatePositionInfo`, no coalescing), `GetMediaInfo` once, `SetVolume Master 100`
once (volume sync), and `Stop` three times on close. Never `GetDeviceCapabilities`,
`GetTransportSettings`, `Seek`/`Pause` unless the user does them.

- `SetAVTransportURI` carries `CurrentURI` = the resource Kodi's own UPnP server picked, e.g.
  `http://172.24.80.1:2004/%25/<32hex>/diop-spike-long.mp4` (21.3) and
  `http://192.168.2.142:1025/%25/<32hex>/diop-spike-long.mp4` (22, its UPnP server port 1025 in a
  fresh profile), and `CurrentURIMetaData` = a DIDL-Lite document whose `<item id>` is the base64
  of the local file path, `<dc:title>` the file stem (`diop-spike-long`, no extension), and two
  `<res protocolInfo="http-get:*:video/mp4:DLNA.ORG_PN=MPEG4_P2_SP_AAC;DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=0150…">`
  entries (one per local interface). The file name is the one thing worth reading
  (`CurrentURI` path basename, or `<dc:title>` + the extension); do not depend on the URL being
  reachable from elsewhere: it points at Kodi's UPnP server and can name the WSL vEthernet
  address (`172.24.80.1`).
- `Play` (`Speed 1`) is the trigger: the renderer ran `CastSession.start()` on the resolved
  library file. States `idle -> connecting -> launching -> loading -> buffering -> playing`,
  `GET /<token>/diop-spike-long.mp4 HTTP/1.1 206` from `192.168.2.157` at +700 ms,
  `diop: timing load->playing=797ms currentTime>0=2297ms` (21.3) and `load->playing=843ms
  currentTime>0=2313ms` (22). While the cast starts, the renderer answers
  `CurrentTransportState=TRANSITIONING`, which Kodi's `PlayFile` loop waits on (up to its 10 s
  timeout) — that is how a remux fits in.
- Kodi-side player state while playing: `Player.GetActivePlayers` →
  `[{"playerid":1,"playertype":"remote","type":"video"}]`; `Player.GetProperties` →
  `totaltime` 60 s (from the renderer's `GetPositionInfo.TrackDuration`), `time` and `percentage`
  advancing (`1.67 %` → `3.33 %` → …), `speed` 1; `Player.GetItem.file` = the local file path —
  the same string `xbmc.Player().getPlayingFile()` returns.
- No OSD and no scrubber: Kodi never leaves the Home window (`GUI.GetProperties` currentwindow
  `10000` `Home`, `VideoOSD` never initialised, the `osd` action shows nothing); the skin only
  renders its "now playing" header label (Kodi screenshot shows `▶ diop-spike-long.mp4`). Yatse's
  JSON-RPC transport state works; the on-screen seek bar does not exist for the remote player.

### Pause, seek, stop from both sides

- Kodi → renderer: `Player.PlayPause` → `Pause` → media `PAUSE` → `MEDIA_STATUS` `PAUSED`
  (`currentTime 0.768`) → `Player.GetProperties.speed` 0. Resume → `Play` → media `PLAY` → speed 1.
  `Player.Seek {"seconds": 30}` is a *relative* seek in Kodi's JSON-RPC: at 3 s it sent
  `Seek Unit=REL_TIME Target=0:00:33.000` → media `SEEK currentTime 33` → `time` 34 s,
  `percentage 56.67`. `Player.Stop` → `Stop` → `CastSession.stop()` → `IDLE`/`CANCELLED` → the
  receiver `STOP`, then the Kodi player closes.
- Cast → Kodi: pausing/resuming the cast session (injected on the `CastSession`) flips the
  renderer's transport state to `PAUSED_PLAYBACK`/`PLAYING`; `CUPnPPlayer::Process` follows within
  ~0.4 s (`Player.GetProperties.speed` 0/1, `CDataCacheCore` speed). A cast-side stop (media
  `IDLE`/`CANCELLED`, or `FINISHED` at the end) sets `STOPPED`, which makes `CUPnPPlayer` log
  `Transport state flagged as STOPPED. Triggering OnPlayBackEnded.` and close the player
  (`GetActivePlayers` empty).
- A `Play` while the transport is `PAUSED_PLAYBACK` must resume the running cast, not start a new
  one: restarting it closes the live cast's client (`diop: cast failed: connection closed`).

### MKV remux and refused files through the renderer

- MKV: `Play` blocks on the remux (`diop: remuxing diop-spike-test.mkv (video=h264, audio=ac3) to
  %TEMP%\diop-remux-…\diop-spike-test.mp4`, `remux finished in 0.1s`), transport `TRANSITIONING`
  meanwhile, then `PLAYING`; the TV fetched the remuxed `.mp4` (`206`), Kodi showed `totaltime`
  20 s and advancing time. A remux longer than Kodi's 10 s `PlayFile` wait would fail the play.
- Refused file (DTS audio, ASS subtitle): `Play` answers SOAP fault 701 `Transition not
  available`. Kodi logs `CUPnPPlayerController: OnPlayResult failed`, `PlayFile(…): failed to start
  playback`, `OpenFile(…): failed to open file`, shows a `DialogNotification` ("Playback failed…"
  toast), stays with an empty player list; the renderer also posted the diop message through
  `GUI.ShowNotification` (`Diop` / `cannot cast diop-spike-dts.mkv: audio codec DTS is not
  supported by the TV and diop does not transcode (…)`).
- Pitfall: after a failed `Play`, leaving `CurrentTransportStatus=ERROR_OCCURED` makes the next
  `PlayFile` fail in `GetTransportInfo` (`OnGetTransportInfoResult failed` → `OpenFile(…): failed to
  open file`), because Kodi copies the transport info and stops on `STOPPED` + `ERROR_OCCURED`.
  `SetAVTransportURI` has to reset the status to `OK`. (Platinum validates SOAP argument values
  against the SCPD's `allowedValueList`, so spellings there have to match what is returned.)

### Implementation run: the add-on's renderer (issue #23)

The add-on now ships that renderer (`resources/lib/ssdp.py`, `upnp.py`, `renderer.py`, behind the
`upnp_bridge` setting); the spike section above stays as the spike. What the add-on does
differently from the scratch script, and what is still to be measured with it:

- Discovery: the responder binds UDP `:1900` with `SO_REUSEADDR` (and `SO_REUSEPORT` where it
  exists) so it shares the port with Kodi's own UPnP server, joins `239.255.255.250` on the LAN
  interface and sends `ssdp:alive` at start and every 20 s (`const.RENDERER_ALIVE_INTERVAL`);
  `ssdp:byebye` goes out on service stop. The HTTP server binds the LAN address on an ephemeral
  port, so `LOCATION` changes on every Kodi start and the 20 s alive re-announces it.
- The device's UDN is `uuid.uuid5(uuid.NAMESPACE_DNS, socket.gethostname() + ":plugin.video.diop")`,
  stable across restarts; `friendlyName` is the fixed `Diop (living-room TV)`, which is what a
  `playercorefactory.xml` rule matches.
- `SetAVTransportURI` resolves the library file from the DIDL `<item id>` (base64 of the local
  path) through `library.resolve_path(roots)`, else from the percent-decoded last path segment of
  `CurrentURI` through `library.resolve_file(library_dir, name)`. An `escape://`, `file://` or any
  other non-http URI names no library file and gets SOAP fault 716, as does a file outside the
  allowlisted roots or a directory.
- `Play` classifies in place with `format.classify` so a refused codec answers SOAP fault 701 (the
  measured path that makes Kodi show "Playback failed" beside diop's notification) and then starts
  the cast on a worker thread with `stub=False`: the bridge gives Kodi a real player, so no stub
  stream is served and no stub line is logged.
- `GetTransportInfo` derives `CurrentTransportState` from `SessionManager.status()` on every call
  and on the 0.5 s watch tick (`const.RENDERER_POLL_INTERVAL`), never from a cached value; a `Play`
  whose cast is still in flight reports `TRANSITIONING` (never `STOPPED`) while the session rests at
  `idle`.
- `GetPositionInfo.RelTime` is interpolated in the renderer from the session's last reported
  `currentTime` and a monotonic stamp, re-anchored on `Play`, on resume, on `Seek` and on every
  newly reported `currentTime`, and clamped at the duration. The receiver pushes no further
  `MEDIA_STATUS` after the start of a cast (measured: no `currentTime > 0` status during a 35 s
  cast, see "Measurements" above), so the only alternative would be a media `GET_STATUS` poll; none
  is added, `CastSession._current_time` stays the receiver's plain reported value, and no
  `EXPECTED_REPLIES` entry was added for it.
- `Seek` (`REL_TIME` and `ABS_TIME`) sends media `SEEK {"mediaSessionId": ..., "currentTime":
  seconds}`; `cast.EXPECTED_REPLIES` pins `SEEK` to `("MEDIA_STATUS",)`. The receiver's answering
  `MEDIA_STATUS` carries the new `currentTime`, which re-anchors the renderer's position.
- GENA: a `SUBSCRIBE` gets a `SID`, a `TIMEOUT: Second-1800`, and an initial `NOTIFY` (`SEQ: 0`)
  with every evented variable of that service — including `SinkProtocolInfo`, which is the only way
  Omega learns the sink list. Later property changes go out on `poll()` with incrementing `SEQ`.

First live run with the add-on's own renderer (Kodi 21.3 Omega, TV `192.168.2.157`) — fill in:

- `kodi.log` lines `diop: UPnP renderer bridge on, "Diop (living-room TV)" at http://…/dd.xml`
  and `created player Diop (living-room TV)`:
- The `SetAVTransportURI` payload Kodi sent (`CurrentURI`, the DIDL `<item id>`, `<dc:title>`), the
  path the renderer resolved and the `diop: serving … at http://…` line:
- The `Play` → `GetTransportInfo`/`GetPositionInfo` exchange while the cast starts (`TRANSITIONING`
  → `PLAYING`) and the `diop: timing load->playing=… currentTime>0=…` line:
- `Player.GetProperties` (`time`, `totaltime`, `percentage`, `speed`) at two points during
  playback against the renderer's `RelTime`:
- A `Player.Seek` (`Seek Unit=REL_TIME Target=…`) → media `SEEK` → the answering `MEDIA_STATUS`
  `currentTime` and the reported `time` afterwards:
- A refused (DTS-only) file: SOAP fault 701 `Transition not available`, the Kodi "Playback failed"
  toast, diop's notification naming the codec, and the next play working (the `TransportStatus`
  reset in `SetAVTransportURI`):
- A cast-side pause and a cast-side stop (`PAUSED_PLAYBACK`/`STOPPED` through the `poll()` notify)
  and what `CUPnPPlayer` did with each within ~1 s:
- Anything the Streamer or Kodi did that is new since the spike:

### Kodi 22 nightly: how to run it without touching the 21.3 profile

The Windows installer (`KodiSetup-…-Piers-x64.exe`, 75 MB) extracts with 7-Zip into a scratch
dir; run `kodi.exe -p` so the profile lives in `<app dir>/portable_data/userdata`. Seeding
`portable_data/userdata/guisettings.xml` (`services.upnp*`, `services.webserver`,
`debug.showloginfo`) before the first start works. Running the nightly *without* `-p` against the
shared profile is destructive: it upgrades `guisettings.xml` to schema v4 (Kodi 21.3 then logs
`CSettings: unable to load settings … creating new default settings` and resets every setting)
and updates add-ons in the profile to 22-only versions (`peripheral.joystick 22.1.1`,
`script.globalsearch 9.2.1`, `metadata.tvshows.themoviedb.org.python 2.0.11` requiring
`xbmc.python 3.0.1`).
