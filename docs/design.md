# Design notes

Working notes for what Diop is meant to be and why. Kept current as decisions are made; open
questions live at the bottom.

## Goal

Play video on a Google TV Streamer (and Android TV boxes generally) sent from the computers you own
over iroh: addressed by node key, direct on the home network when it can be, through a relay when it
has to be, with no port forwarding, no account, no cloud.

First milestone: a viewer-only app that plays what another machine offers. Publishing from the TV is
out of scope.

## Target and toolchain

- Device: Google TV Streamer (Android 14, arm64-v8a, 4 GB RAM, hardware H.264/HEVC/AV1). Sideload
  over ADB while it is one person's app.
- `targetSdk 37` from the start, `compileSdk 37`, NDK r28+ so the native libraries are 16 KB
  page-size aligned. Play accepts 37 while the TV floor is 34; targeting it early avoids a retrofit.
- Rust core builds for `aarch64-linux-android` with `cargo-ndk`; UI in Kotlin with Compose for TV.
  (Open: Flutter with a Dart binding, as Mydia does.)
- The Android app is the display node (below). With a Kodi display bridge the player is Kodi's, so
  the UI choice matters only for the standalone player.

## Android 17 local network permission

`ACCESS_LOCAL_NETWORK` is a runtime permission in the `NEARBY_DEVICES` group, enforced for apps
targeting API 37 on Android 17. It gates all traffic to local addresses: TCP and UDP in both
directions, mDNS, `.local` names.

- Declare it and request it at runtime. After repeated denials the system stops prompting, so the
  denied state needs a route to app settings.
- Treat everything below API 37 as granted: `checkSelfPermission` returns denied there and there is
  no dialog to show. Gate on `Build.VERSION.SDK_INT >= 37`.
- Ask before iroh dials, not after a timeout: a blocked TCP connect times out and blocked UDP
  returns `EPERM`.
- Denial must not dead-end. Relay traffic is internet traffic, so streaming over the relay still
  works; that is the fallback and the prompt should say so.
- Play Console declaration (effective 25 August 2027 for apps targeting 37+): the permission is
  core functionality, and the system pickers (`NsdManager`, Cast Output Switcher) cannot replace it
  because iroh peers authenticate by key, either side may dial, and inbound LAN connections are part
  of the protocol.

## Transport

iroh, by node key. Two candidates, not yet chosen:

- `iroh-live` (Media over QUIC): live streams, one QUIC stream per track, and its Android demo
  proves hardware H.264 and zero-copy rendering. Early tech preview, not on crates.io, git
  dependencies.
- `iroh-blobs` with range reads: files, verified streaming, seeking.

## Nodes and bridges

- **Node** — an iroh endpoint that moves bytes. A **source node** holds media and answers range
  reads; a **display node** pulls ranges from a source node and hands them to a player. A node
  knows nothing about Kodi or about any bridge.
- **Bridge** — a UI adapter that lets an existing front-end use a node. A **source bridge** (a
  Kodi video add-on next to the library) registers file paths with the source node. A **display
  bridge** (a Kodi video add-on on the TV) lists what the display node offers and resolves one for
  playback. A bridge never moves media and holds no iroh binding; the node holds the native code.

The seam is loopback HTTP:

- Source node: `POST /offer {path, title, duration}` — the source bridge registers a file; the node
  serves it as range reads over iroh.
- Display node: `GET /offers` — what paired sources expose (title, duration, path, node key).
- Display node: `POST /pull {source, path}` → `http://127.0.0.1:port/stream/<id>`, honouring
  `Range`, so seeking behaves normally while the node does iroh range reads underneath.

In Kodi the display bridge is a Python video add-on: list `/offers`, call `setResolvedUrl` with the
loopback URL. On Android the display node must be running first, so the bridge launches it with
`StartAndroidActivity(package, ...)` and polls the port. The node app, not Kodi, carries the
`ACCESS_LOCAL_NETWORK` prompt. A Kodi VFS add-on would make `iroh://` a filesystem, but VFS add-ons
are C++; the loopback path gets seeking without native code inside Kodi.

Names, so they stay straight: source node, display node, source bridge, display bridge. "Stream
writer" was the working label for a bridge; a bridge never writes media, the node moves it.

## Pairing and control

Open: a ticket (node address), a QR code, or a short claim code as Mydia uses.

The shape closest to the Yatse remote: the phone scans the source node's ticket and browses its
offers; the display node shows its own ticket, the phone scans that too; picking a movie sends the
display node "play X from source Y". The display node dials the source node directly — the phone
is a remote and never in the media path.

Whoever holds the display node's ticket can drive it: accept the first connection on the TV, and
let tickets be shown on demand and revoked.

## Playback

Two surfaces, one endpoint. Standalone, the display node plays with ExoPlayer/Media3 and hardware
decode; with a display bridge, Kodi's player renders. Both read the display node's loopback HTTP
endpoint, which translates `Range` requests into iroh stream reads, so seeking, buffering and
bitrate switching behave normally; a custom Media3 `DataSource` is the lighter alternative for the
standalone path.

## Play Store

- No policy blocks P2P, QUIC or native Rust. The gates are 16 KB page sizes, the Android TV quality
  guidelines (leanback launcher, banner, D-pad navigation), the local network declaration, and
  content rights.
- Data safety: iroh's default relays are third-party infrastructure. Declare that, or run a relay
  of our own.
- A new personal developer account needs closed testing with 12 testers for 14 days before
  production.

## Prior art

- Mydia (AGPL-3.0): an Android TV player that streams over iroh. Its remote-access doc is the
  closest architecture writeup; read for design only, no code from it.
- iroh-live's Android demo: watch, publish and call; phone UI, not TV.
- Lithium: iroh remote access on the server side; its apps do not use it yet.

## Open questions

- Live (`iroh-live`) or files (`iroh-blobs`) first?
- Kotlin Compose for TV, or Flutter like Mydia?
- Display bridge in the first milestone, or the standalone player first?
- iroh's public relays, or a relay we run?
- Distribution: sideload, F-Droid, Play Store?
