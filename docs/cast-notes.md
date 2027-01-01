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
  `appId`, `sessionId`, `transportId`.
- `urn:x-cast:com.google.cast.media` (to the app's `transportId`) — `LOAD` with `media.contentId`
  (the LAN URL), `media.contentType`, `media.streamType: "BUFFERED"`,
  `media.metadata: {"metadataType": 0, "title": ...}`, `autoplay: true`, `currentTime: 0`;
  `STOP` with `mediaSessionId`. Replies and updates are `MEDIA_STATUS` with
  `status[].mediaSessionId`, `playerState`, `idleReason`, `currentTime`.

## Media server

- `ThreadingHTTPServer` bound to `(lan_ip, 0)`; `lan_ip` is the `bind_host` setting when set,
  otherwise the address the kernel routes toward `device_host:8009`.
- One server, one token per cast: `url_path = /<32 hex chars>/<quoted file name>`. GET and HEAD
  only, exact path match, `Range: bytes=start-end | start- | -suffix`, 64 KiB streaming chunks,
  `Accept-Ranges: bytes`, 416 with `Content-Range: bytes */<size>` when unsatisfiable.

## Measurements (fill in from kodi.log `diop:` lines)

- `MEDIA_STATUS` payloads observed on the Streamer:
- `idleReason` values observed (`FINISHED`, `CANCELLED`, `ERROR`, `INTERRUPTED`):
- `diop: timing load->playing=<ms>ms currentTime>0=<ms>ms` line(s):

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
