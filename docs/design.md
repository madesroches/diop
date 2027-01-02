# Design notes

Working notes for what Diop is meant to be and why. Kept current as decisions are made; open
questions live at the bottom. The earlier iroh-first design is archived in
[archive/design-iroh.md](archive/design-iroh.md).

## Goal

Play video held on the library machine on the living-room TV (Google TV Streamer) from Kodi, over
the home LAN, with no server in the middle, no account, no cloud. First milestone: a Kodi video
add-on on the library machine that casts to the Streamer's built-in Cast receiver. LAN only;
remote access is deferred.

## Why the Streamer's Cast receiver, not a custom TV app

The Streamer already ships the player: a Chromecast receiver (Cast v2 over TLS on `:8009`,
eureka/DIAL over HTTP on `:8008`). A Kodi add-on can drive it and serve the file over LAN HTTP.
That removes the standalone Android TV app, the Rust core, the NDK toolchain, sideloading and the
Play Store from the first milestone. The costs are the receiver's format support and its trust
model; the add-on works around them rather than solving them (see Playback).

## Topology

- **Kodi add-on** (`plugin.video.diop`), Python 3, on the library machine. It is the whole app:
  it serves the media over LAN HTTP, drives the receiver over Cast v2, and keeps Kodi's player
  state so a remote (Yatse) works. One add-on with three entry points: the plugin source
  (`default.py`) for the listing and the cast/stop actions, the context-menu script (`context.py`)
  for "Play on the living-room TV", and a service (`service.py`, started at Kodi startup) that owns
  the media HTTP server and the Cast session — and, with the optional `upnp_bridge` setting on, the
  LAN UPnP renderer server and its SSDP responder (see "UPnP renderer bridge" below). They talk
  over a loopback-only HTTP control server
  (`127.0.0.1:0`) whose port the service publishes in
  `addon_data/plugin.video.diop/control.json`: `/cast` takes a path, an optional title and an
  optional resume offset and blocks until the receiver acknowledges `LOAD` (or fails), so Kodi can
  tell the user whether the cast started; `/status` reports the active cast's state, file, real
  path, last reported position and duration.
- **TV**: Google TV Streamer running the built-in Cast Default Media Receiver. Nothing is
  installed or modified on it.
- The picture is on the TV only; the library machine does not decode the video (see Control).
  After casting, Kodi resolves a silent stub player for the item (`127.0.0.1`, its title, art and
  duration), so a remote such as Yatse sees it as now playing; a cast whose duration is unknown
  (no ffprobe and no listitem duration) resolves nothing and leaves Kodi in the listing, as
  before.

## Target and toolchain

- Kodi 21+ (Python 3). Add-on id `plugin.video.diop`, extension points
  `xbmc.python.pluginsource` with `provides video` (library `default.py`), `xbmc.service` (library
  `service.py`, `start="startup"`) and `kodi.context.item` (library `context.py`), all
  `xbmc.python` 3.0.0. One cast action — `plugin://plugin.video.diop/?mode=cast&path=…` — is the
  seam every caller uses: the add-on's own listing, the "Play on the living-room TV" context-menu
  item (a `kodi.context.item` menu entry that reads `sys.listitem` and runs the plugin URL),
  a keymap / Yatse custom command / JSON-RPC `Player.Open`, and `mode=cast-current`, which casts the
  item Kodi is playing at its `currentTime` and then stops that player and starts the stub player
  for the cast. The cast request carries a file path, so the trust boundary is an allowlist of
  roots (`library_dir` plus Kodi's local video sources from `Files.GetSources`) enforced by
  `library.resolve_path()`; an SMB/UPnP library path is refused, because the media server serves
  local files only.
- No native code in the add-on; pure Python standard library only. The Cast protocol needs a
  few lines of protobuf wire format for the message envelope and JSON payloads — too small to
  justify vendoring pychromecast with protobuf, zeroconf and casttube into a Kodi add-on.
- Target device: Google TV Streamer (Android 14, arm64-v8a, 4 GB RAM, hardware H.264/HEVC/AV1).

## Discovery and pairing

- The Streamer advertises `_googlecast._tcp.local` via mDNS. The add-on finds it with a small
  pure-Python multicast DNS query (no `avahi`, no `zeroconf` dependency) and lets the user pick a
  device once; the chosen host (here `192.168.2.157`) and friendly name ("Salle de séjour") are
  stored in add-on settings.
- Cast has no pairing or auth: anyone on the LAN can drive the receiver. That is accepted for
  now; the LAN is the trust boundary.

## Playback

- The Streamer fetches the media directly from the library machine: a threaded HTTP server inside
  the add-on, bound to the LAN interface on a random port, Range support, serving only the file
  being cast. No loopback on the TV, no relay of bytes through Kodi.
- Cast session: Default Media Receiver (`CC1AD845`); `LOAD` with `contentId` = the LAN URL,
  then `PLAY` / `PAUSE` / `SEEK` / `STOP` on the media transport. The add-on sends `LOAD`,
  `STOP`, media `PLAY`/`PAUSE` mirrored from Kodi's stub player, and media `SEEK` from the UPnP
  renderer bridge's `Seek` action. `LOAD` carries the resume offset in `currentTime` (0 unless the
  caller asked for one: `mode=cast`'s `start_time` or `mode=cast-current`, which reads Kodi's
  `Player.GetProperties` position), with no `SEEK` after it. `cast.EXPECTED_REPLIES` pins `LOAD`,
  `STOP`, `PLAY`, `PAUSE` and `SEEK` to a `MEDIA_STATUS` reply.
- Format reality: the receiver's documented containers are MP4, WebM and MP2T, audio
  AAC/MP3/Opus/Vorbis/FLAC/WAV (AC-3/E-AC-3 only as passthrough), and the Streamer decodes
  H.264, HEVC Main/Main10, VP9 and AV1 up to 4K60. Measured on the Streamer, however, its Default
  Media Receiver also plays Matroska directly whatever the `LOAD` content type: the issue #32
  2 h HEVC + AAC + SRT MKV, a 720p H.264/AAC MKV, and MKVs with PGS or DVD subtitles, MJPEG
  cover-art streams, two audio tracks or 2160p HEVC HDR all played with Range and seek working
  (`docs/cast-notes.md` → "Experiment: MKV/HEVC direct playback"). MKV is therefore cast as-is,
  served straight from the library file like any other container: no remux, no temp copy, no
  cache. The add-on classifies every file at cast time with `ffprobe` (when it can read it) and
  refuses only what the TV cannot decode, with a message naming the codec.
- `ffprobe` (installed with ffmpeg, never vendored) is used for classification and duration. The
  `ffmpeg_path` setting names the `ffmpeg` executable (empty = `ffmpeg` on `PATH`); `ffprobe` is
  taken from the same directory (`ffprobe.exe` beside `ffmpeg.exe` on Windows). ffmpeg itself is
  not invoked. Without `ffprobe` the extension is the only judge: any extension in
  `const.LIBRARY_EXTENSIONS` is cast as-is and the receiver decides.
- Supported video: H.264, HEVC, VP9, VP8, AV1. Supported audio: AAC, AC-3, E-AC-3, MP3, Opus,
  Vorbis, FLAC. Subtitles are not inspected: they stay in the file and the receiver renders or
  ignores them (SRT, ASS, PGS and VobSub MKVs all played to `FINISHED`).

  | Container (extension) | Video | Audio | Action |
  |---|---|---|---|
  | MP4, M4V, WebM, MP2T, MOV and MKV (`.mp4 .m4v .webm .ts .mov .mkv`) — MOV is diop's MP4-family guess advertised as `video/quicktime`, not a receiver-documented container | supported | none, or ≥1 supported | cast as-is, `content_type_for(name)` (`video/x-matroska` for MKV) |
  | any | outside the supported set (MPEG-2, VC-1, WMV3…) | – | refuse: video codec |
  | any | supported | streams present, none supported (DTS, TrueHD…) | refuse: audio codec |
  | anything else (e.g. `.avi`) | – | – | refuse: unsupported file type |

  Cover art is skipped when picking the video stream (`disposition.attached_pic == 1`), a file
  with no video stream is refused, and the listing shows `.mkv` files
  (`const.LIBRARY_EXTENSIONS`) so they can be cast or refused there. The MKV is served with
  `video/x-matroska`; the receiver ignored the content type in the measurements.
- Streaming a remux was measured and rejected as an alternative (`docs/cast-notes.md` → "Can the
  remux be streamed?"): a fragmented MP4 over a growing chunked response plays but reports a
  growing duration with no Range/seek, floods `MEDIA_STATUS` and stalled on the real film; HLS
  fails with AC-3; progressive MPEG-TS is rejected outright.

## Control (Yatse stays working)

- Yatse drives Kodi over JSON-RPC and must not need to know about diop.
- Kodi's player must be active with the real duration for the scrubber and transport buttons to
  work. The add-on therefore resolves a silent, seekable stub stream: an 8-bit unsigned mono PCM
  WAV at 8000 Hz whose `data` chunk size is the item's duration (ffprobe's duration first, the
  caller's listitem duration second), generated on the fly from a 44-byte header plus `0x80` fill
  (`resources/lib/stub.py`) and served by a second HTTP server bound to `127.0.0.1` — only Kodi
  on this machine fetches it, so it is never exposed on the LAN. The plugin hands Kodi a listitem
  with the item's title, art (`art.<key>` on the cast URL, else `sys.listitem`'s art) and
  duration, through `xbmcplugin.setResolvedUrl` when Kodi gave a handle and `xbmc.Player().play`
  when it did not (`RunPlugin`, `Player.Open`). A cast whose duration is unknown gets no stub and
  behaves as before, logged at `info`.
- The UPnP renderer bridge below is the other way to give Kodi a player (JSON-RPC state works,
  on-screen OSD/scrubber does not).
- What is mirrored today with the stub player: the cast's `PAUSED` pauses Kodi's stub
  (`Player.PlayPause`), `PLAYING` after a pause resumes it, and the cast's `IDLE`, `stop()` or a
  lost connection stops Kodi's player; in the other direction Kodi's stub starting/resuming while
  the cast is paused sends media `PLAY`, its pausing sends media `PAUSE`, and the stub stopping or
  ending stops the cast (receiver `STOP`). Every bridge action first checks `Player.GetItem`'s
  `file` against the stub URL, so an unrelated Kodi playback can never be stopped. **Deferred:**
  seek mirroring for the stub (Kodi's scrubber moves the stub, the TV does not follow) and drift
  correction between the two clocks; `KodiPlayerBridge` is the seam both would hang off. Seek
  mirroring exists only through the UPnP renderer bridge, whose `Seek` action sends media
  `SEEK` to the receiver.
- Rejected: letting Kodi play the real file too. It gives perfect player state for free, but the
  library machine would decode and render the video beside the TV, and the two clocks still drift.

## UPnP renderer bridge (implemented, issue #23)

Measured on Kodi 21.3 (Omega) and 22.0-RC2 (Piers nightly), see `cast-notes.md` → "Spike: minimal
UPnP MediaRenderer on Kodi (issue #24)" for the payloads and timings: a minimal renderer (SSDP
+ device description + AVTransport:1/ConnectionManager:1/RenderingControl:1 SCPDs + SOAP + GENA)
is discovered as a remote player ("Diop (living-room TV)"), picked by a `playercorefactory.xml`
rule by name (or "Play using…"), and its `SetAVTransportURI`/`Play` drives the diop `CastSession`
on the same library file while the TV keeps fetching the media from diop's media server.

- What it buys (#23): Kodi owns a real player object for the cast. JSON-RPC (Yatse) reports
  `playertype: remote`, live `time`/`totaltime`/`speed` from `GetPositionInfo`, pause/seek/stop,
  and `Player.GetItem.file` is the item path `xbmc.Player().getPlayingFile()` returns; a
  cast-side pause/stop reaches Kodi. No stub stream, no video through Kodi, no forked Kodi.
- What it does not give: an on-screen Kodi OSD or scrubber. `CUPnPPlayer` leaves the GUI on the
  Home window (only the skin's "now playing" label; `VideoOSD` never initialises).
- Implemented in `resources/lib/ssdp.py` (announcements + M-SEARCH answers), `upnp.py` (device
  description, SCPDs, SOAP and GENA payloads) and `renderer.py` (`MediaRenderer` and
  `RendererServer`), started by the service when the `upnp_bridge` setting is on and off by
  default. The renderer's HTTP server only answers its fixed description/SCPD documents and its
  SOAP and GENA paths, never a file; the media and stub servers keep their one-resource-per-cast
  rule.
- GENA is part of the implementation, not optional: Omega's `CMediaController` never calls
  `ConnectionManager.GetProtocolInfo` (xbmc#29239), so `SinkProtocolInfo` reaches Kodi only through
  the `ConnectionManager` initial `NOTIFY` of a `SUBSCRIBE`. Kodi 22 calls `GetProtocolInfo`, so
  GENA is redundant there (behaviour measured on both).
- Costs accepted on purpose, so neither is relitigated: Kodi's DLNA library server is on whenever
  the bridge is (Kodi's UPnP controller refuses to start without `services.upnpserver`), and
  turning it on is the user's job through `services.upnp`, `services.upnpserver` and
  `services.upnpcontroller`; and the renderer implements the minimal GENA subset (`SUBSCRIBE` +
  initial `NOTIFY` carrying `SinkProtocolInfo`). The stub-stream chain (#5 → #6 → #7 → #8 → #9)
  stays the fallback whenever a real on-screen OSD/scrubber is required.
- `RelTime` is interpolated in the renderer from a monotonic stamp and the session's last
  reported `currentTime` (the receiver pushes no further `MEDIA_STATUS` during a cast), re-anchored
  on `Play`, on resume, on `Seek` and on every newly reported `currentTime`; no media `GET_STATUS`
  poll is added.

## Android and the Play Store

No longer applicable: the display node is Google's built-in receiver and the add-on runs inside
Kodi on a computer. The `ACCESS_LOCAL_NETWORK` runtime permission (apps targeting API 37) would
only matter if Kodi itself ran on the TV; it does not in this design. No 16 KB page alignment,
no Play Store declaration.

## Prior art

- Yatse Pro already streams Kodi (and Plex/Emby/Jellyfin) media to Chromecast from the phone,
  using Kodi's web server `/vfs` (sources need `allowsharing`) or its UPnP server, with no
  transcoding. Closest existing solution; but it starts the cast from the phone, not from Kodi,
  and leaves Kodi with no player state.
- No Cast sender add-on in the official Kodi repo (Omega, 2394 add-ons). The only cast add-on
  there is TubeCast, a YouTube receiver (casts *to* Kodi). Kodi core has no Cast sender; the
  forum request has been dormant since 2021 (blocked on an open-source library and transcoding).
- Kastodi (`script.kastodi`, 2016, Python 2, vendored pychromecast) is the only Kodi-to-Chromecast
  add-on attempt; abandoned before any release.
- `playercorefactory.xml` can hand a file to an external Cast CLI (`castnow`, `catt`,
  `mkchromecast`): works, but no Kodi integration or player state.
- FCast (open casting protocol): Android TV receiver and an unofficial, alpha Kodi receiver (the
  other direction); no Kodi sender.
- Kodi on the Streamer itself (arm64 APK sideload) plus an SMB/UPnP share: zero code, all
  codecs, but the TV runs Kodi.
- pychromecast (MIT): a Python Cast v2 client, including the CastMessage envelope and the
  receiver/media namespaces; read for protocol shape, not vendored.
- The iroh-first design and its prior art (Mydia, iroh-live, Lithium) are in
  [archive/design-iroh.md](archive/design-iroh.md).

## Open questions

- Subtitle sidecars (SRT → WebVTT) are deferred: the receiver would need a second URL served by
  the media server, which serves exactly one file per cast.
- Stub player: what the live check leaves — does Yatse's now-playing screen show the WAV stub's
  title, art and scrubber, and if Kodi opens it in its audio player does Yatse's music screen
  lack the art or the scrubber (the fallback would be a video-bearing stub)? And what does the
  library machine's screen show during a cast? (With the UPnP renderer bridge there is no
  on-screen OSD/scrubber at all — the stub stream would be the way to get one.)
- DTS-only and TrueHD-only audio files are refused (the Streamer does not decode DTS-HD/TrueHD
  and plain DTS decoding is unverified); transcoding them stays deferred. PGS/VobSub subtitle
  files are no longer refused: they are cast as-is and the receiver renders or ignores the tracks.
  One tested DTS MKV (`Green Room`) stalled on late seeks (5640 s and 5696 s of 5701 s) while
  playing from the start and seeking to 60 s fine; its cue index is the suspected cause.
- Remote access: iroh returns later as a second transport, or not at all?
- More than one TV?
