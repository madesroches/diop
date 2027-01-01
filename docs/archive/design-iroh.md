> **Archived 2027-01-01.** The original iroh-first design, kept for reference: a standalone
> Android TV display node pulling ranges over iroh from a source node. The project pivoted to a
> LAN-only Kodi add-on casting to the Streamer's built-in receiver; the current design is
> [../design.md](../design.md).

# Design notes (iroh)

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
- The Android app is the display node (below), and its player is the only player on the TV, so the
  UI choice is a real decision, not something a Kodi display bridge hides.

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
  Kodi video add-on next to the library) registers file paths with the source node and asks it to
  cast. A bridge never moves media and holds no iroh binding; the node holds the native code.

Kodi runs on the office machine that holds the library, so the Kodi video add-on is a source
bridge and shares a box with the source node. The display node is a standalone Android app on the
table TV. There is no display bridge in the first milestone: Kodi is not installed on the TV, and a
bridge is only needed where a front-end runs.

The seam is loopback HTTP on the office machine:

- Source node: `POST /offer {path, title, duration}` — the source bridge registers a file; the node
  serves it as range reads over iroh.
- Source node: `POST /cast {path, display?}` — the source bridge asks the node to tell a configured
  display node to play that path. `display` defaults to the configured display node.
- Source node: playback control (pause, seek, stop), relayed to the display node.

Yatse drives Kodi over JSON-RPC and knows nothing about diop. The add-on keeps Kodi in a playing
state (a `setResolvedUrl` stub or player state) while the picture is on the TV, so Yatse's
scrubber and transport buttons keep working; the add-on relays them through the source node. The
node app, not Kodi, carries the Android 17 `ACCESS_LOCAL_NETWORK` prompt. A Kodi VFS add-on would
make `iroh://` a filesystem, but VFS add-ons are C++; the loopback cast path gets seeking without
native code inside Kodi.

Names, so they stay straight: source node, display node, source bridge. "Stream writer" was the
working label for a bridge; a bridge never writes media, the node moves it.

## Pairing and control

The display node's endpoint key lives in the app's persistent storage, so its node id is static:
configure it once and it survives reboots, re-installs of the app and IP changes. The source node's
config lists the display nodes it may cast to; most households have one.

- First-time setup: the source node browses display nodes on the local network (mDNS/DNS-SD) and
  the picker writes the chosen node id into config. Nobody types an address.
- At cast time the source node dials the configured node id: mDNS resolves the LAN address at
  home, a relay when it is not, with no discovery step in the hot path.
- The display node accepts a cast from a trusted source and confirms on the TV the first time.
  Being on the same Wi-Fi must not be enough to drive the screen.
- Revoking a source is removing it from the display node's trusted list. Replacing the display's
  key changes its node id, so configured sources add the new one.

Tickets, QR codes and short claim codes are deferred. A node ticket is 63 to 135+ characters of
base32, so it is an off-LAN escape hatch, not a pairing mechanism, and no phone sits in the pairing
path or the media path.

## Playback

The TV displays. The display node plays with ExoPlayer/Media3 and hardware decode, reading ranges
from the source node over iroh through a custom Media3 `DataSource`, so seeking, buffering and
bitrate switching behave normally without a loopback HTTP server on the TV. With no display bridge
there is no loopback consumer on the TV; a `GET /stream/<id>` server only returns if one appears.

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
- Whether a display bridge (Kodi installed on the TV) ever returns.
- iroh's public relays, or a relay we run?
- Distribution: sideload, F-Droid, Play Store?
