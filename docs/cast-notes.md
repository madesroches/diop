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
  `media.metadata: {"metadataType": 0, "title": ...}`, `autoplay: true`, `currentTime: 0`;
  `STOP` with `mediaSessionId`. Replies and updates are `MEDIA_STATUS` with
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
