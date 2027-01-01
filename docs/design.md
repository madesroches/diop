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
  state so a remote (Yatse) works. One add-on with two entry points: the plugin source
  (`default.py`) for the listing and the play/stop actions, and a service (`service.py`, started
  at Kodi startup) that owns the media HTTP server and the Cast session. They talk over a
  loopback-only HTTP control server (`127.0.0.1:0`) whose port the service publishes in
  `addon_data/plugin.video.diop/control.json`: `/cast` blocks until the receiver acknowledges
  `LOAD` (or fails), so Kodi can tell the user whether the cast started.
- **TV**: Google TV Streamer running the built-in Cast Default Media Receiver. Nothing is
  installed or modified on it.
- The picture is on the TV only; the library machine does not decode the video (see Control).
  The proof of concept returns Kodi to the listing after casting instead of resolving a stub
  stream, so Kodi has no player and no player state yet.

## Target and toolchain

- Kodi 21+ (Python 3). Add-on id `plugin.video.diop`, extension points
  `xbmc.python.pluginsource` with `provides video` (library `default.py`) and `xbmc.service`
  (library `service.py`, `start="startup"`), both `xbmc.python` 3.0.0. A context-menu item ("Play
  on the living-room TV") on library videos is the primary entry point, with the same action from
  the add-on's own listing if Kodi does not hand the add-on the library path reliably; the proof of
  concept implements the listing only.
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
  then `PLAY` / `PAUSE` / `SEEK` / `STOP` on the media transport. The proof of concept sends only
  `LOAD` and `STOP`; the transport commands come with the player-state work.
- Format reality: the receiver's documented containers are MP4, WebM and MP2T, audio
  AAC/MP3/Opus/Vorbis/FLAC/WAV (AC-3/E-AC-3 only as passthrough), and the Streamer decodes
  H.264, HEVC Main/Main10, VP9 and AV1 up to 4K60. No MKV, no DTS. Kodi libraries are mostly MKV
  with AC-3/DTS and PGS/SRT subtitles, so the add-on classifies each file at cast time:
  - castable as-is: MP4/WebM/MP2T with supported codecs;
  - remux: MKV with H.264/HEVC + AAC/AC-3 → MPEG-TS or MP4 stream copy, SRT → WebVTT sidecar;
  - refuse with a clear message: DTS-only audio, PGS-only subtitles (open: transcode to AAC).
  Remuxing uses ffmpeg on the library machine (open: require it, vendor it, or refuse without).

## Control (Yatse stays working)

- Yatse drives Kodi over JSON-RPC and must not need to know about diop.
- Kodi's player must be active with the real duration for the scrubber and transport buttons to
  work. The add-on resolves a silent, seekable stub stream with the item's title/art/duration
  (served by the same add-on HTTP server); it then mirrors Kodi's player state to the Cast
  session (play/pause/seek/stop) and corrects drift, and mirrors Cast-side pause/resume/seek back
  to Kodi. Deferred: the proof of concept calls `setResolvedUrl(handle, False, ...)` after casting
  and keeps no player.
- Rejected: letting Kodi play the real file too. It gives perfect player state for free, but the
  library machine would decode and render the video beside the TV, and the two clocks still drift.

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

- Does the Streamer's media shell play MKV/HEVC directly (test with a real file), or only the
  documented MP4/WebM/MP2T? `tools/cast_probe.py` runs the experiment (`--content-type`); the
  add-on's listing hides MKV until it is answered.
- ffmpeg on the library machine: require it, vendor it, or refuse without it?
- Stub player: confirm a silent stream keeps Yatse's scrubber and transport happy on Kodi 21, and
  what the library machine's screen shows during a cast.
- Subtitles: SRT → WebVTT sidecar first; what to do with PGS?
- Remote access: iroh returns later as a second transport, or not at all?
- More than one TV?
