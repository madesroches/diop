# Cast notes

What the PoC add-on (`plugin.video.diop`) and the probe (`tools/cast_probe.py`) implement, plus the
placeholder sections the measurements and the two cheap experiments fill in on real hardware.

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
  Receiver also `extendedStatus`. See "Transient IDLE after LOAD" below.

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

## Remux to MP4 (H.264 + AC-3)

The receiver documents no MKV, so the add-on turns an MKV into a `faststart` MP4 with ffmpeg on
the library machine (`resources/lib/format.py`) and serves that file to the same receiver:

    ffprobe -v error -print_format json -show_format -show_streams <file>
    ffmpeg -nostdin -hide_banner -loglevel error -y -i <file> \
        -map 0:<video index> [-map 0:<audio index>] -c copy -sn -dn \
        [-tag:v hvc1] -movflags +faststart <temp dir>/<stem>.mp4

- `ffprobe` is taken from the same directory as the configured `ffmpeg` (`ffprobe.exe` beside
  `ffmpeg.exe` on Windows, found by string search, not `os.path.dirname`, so a Windows setting
  resolves the same way on POSIX). `-v error -print_format json -show_format -show_streams`
  gives the codec names and absolute stream indices the classification table uses.
- `-sn -dn` drops subtitles and data; `-tag:v hvc1` is added only for HEVC; the absolute
  `-map 0:<index>` indices keep MKV cover art (`disposition.attached_pic == 1`) out of the copy.
- The remuxed file is served as `video/mp4` (`content_type_for(".mkv")` stays
  `application/octet-stream`), the media URL keeps the film's name (`<stem>.mp4`), and `LOAD`
  carries `contentType "video/mp4"`.
- The whole file is remuxed before `LOAD`: the media server takes a fixed size at construction
  and Range must be exact, so `/cast` blocks for the copy's duration (timeout 600 s). The temp
  directory (`tempfile.mkdtemp(prefix="diop-remux-")`) is removed, best effort, after the media
  server is stopped; on Windows a request still streaming can keep the file open and the
  directory is then left behind.

Measured on the Google TV Streamer (`192.168.2.157`), fixture `mkv-h264-ac3.mkv` (20 s 640x360
H.264 + AC-3, synthesized with ffmpeg's `testsrc`/`sine` filters):

- Classification of those fixtures with the add-on's `format.classify()` and the real ffprobe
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
  without launching the receiver or creating a temp directory.
- `diop-remux-*` temp directory: created for the remux (`%TEMP%\diop-remux-<random>\`), removed
  on teardown — `%TEMP%\diop-remux-*` was empty before the cast and after the cast ended
  (`FINISHED` at +21 s) and after `stop()`.

## Media server

- `ThreadingHTTPServer` bound to `(lan_ip, 0)`; `lan_ip` is the `bind_host` setting when set,
  otherwise the address the kernel routes toward `device_host:8009`.
- One server, one token per cast: `url_path = /<32 hex chars>/<quoted file name>`. GET and HEAD
  only, exact path match, `Range: bytes=start-end | start- | -suffix`, 64 KiB streaming chunks,
  `Accept-Ranges: bytes`, 416 with `Content-Range: bytes */<size>` when unsatisfiable.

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

    python3 tools/cast_probe.py 192.168.2.157 /path/file.mkv --content-type video/mp4
    python3 tools/cast_probe.py 192.168.2.157 /path/file.mkv --content-type video/webm

- MKV with `video/mp4`:
- MKV with `video/webm`:
- HEVC file:
- Conclusion for the open question in `docs/design.md`:

## Experiment: which envelope fields the Streamer insists on

    python3 tools/cast_probe.py 192.168.2.157 /path/file.mp4 --connect-payload bare
    python3 tools/cast_probe.py 192.168.2.157 /path/file.mp4 --envelope minimal

- Bare `CONNECT` payload:
- Minimal envelope (`protocol_version` and `payload_type` omitted):
