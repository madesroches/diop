# Diop

Cast video from Kodi to a Google TV Streamer over the local network, with no server in the middle.

## Status

Pre-alpha. A proof-of-concept add-on, `plugin.video.diop`, casts one video file to the Google TV
Streamer's built-in Default Media Receiver over the home LAN: from the add-on's listing of one
directory, from a "Play on the living-room TV" context-menu item on any video file, or through the
add-on's one cast URL (`plugin://plugin.video.diop/?mode=cast&path=…`), which a keymap, Yatse or
JSON-RPC `Player.Open` can drive; `mode=cast-current` casts what Kodi is playing at its position.
MP4-family (MP4/M4V/MOV), WebM, MP2T and MKV files are cast as-is; the Streamer's Default Media
Receiver plays MKV directly (HEVC/H.264/VP9/VP8/AV1 video, AAC/AC-3/E-AC-3 audio, SRT/ASS/PGS/VobSub
subtitle tracks), so no remux or copy runs on the library machine. Files the TV cannot play
(other video codecs, DTS-only or TrueHD-only audio) are refused with a message naming the codec.
While a cast runs Kodi keeps a silent stub player for the item — its title, art and duration — so
a remote such as Yatse sees it as now playing, and pause/resume/stop mirror between Kodi and the
cast; seek mirroring and a real Kodi player come from the optional UPnP renderer bridge below. A
cast whose duration is unknown (no `ffprobe` and no listitem duration) has no Kodi player. The TV
itself is configured by address (no discovery of the Streamer yet).
The design lives in [docs/design.md](docs/design.md); the Cast protocol facts and the measurements
are in [docs/cast-notes.md](docs/cast-notes.md).

## Install the proof of concept

Requirements: Kodi 21+ on the machine that holds the library, and a Google TV Streamer on the same
LAN. Pure Python standard library, nothing to compile. When `ffprobe` is available (never vendored
into the add-on; installed with `ffmpeg`), the add-on classifies each file and reads its duration:
install ffmpeg so `ffprobe` is on `PATH`, or set `ffmpeg_path` to the `ffmpeg` executable
(`ffprobe` is taken from the same directory). Without `ffprobe` the add-on casts every listed
file as-is (the receiver then decides) and a cast with no listitem duration gets no Kodi stub
player.

### From the Kodi repository (users, the default)

The add-on is served from the Kodi add-on repository at `https://madesroches.github.io/diop/`.
Install the repository once and let Kodi manage updates:

1. Add the site as a file source once: Settings → File manager → Add source →
   `https://madesroches.github.io/diop/` (name it `diop`).
2. Settings → Add-ons → Install from zip file → `diop` → `repository.diop-0.1.0.zip`. If the
   source route is blocked, download the zip from
   `https://madesroches.github.io/diop/repository.diop/` first and install the downloaded file
   instead.
3. Settings → Add-ons → Install from repository → Diop repository → Video add-ons → Diop →
   Install.

Updates come through Kodi's add-on manager when a new version is published (a higher version in
`addons.xml`).

### From a checkout (development)

1. Symlink the `plugin.video.diop` directory of this repository into Kodi's add-ons directory, for
   example
   `ln -s /home/mad/diop/plugin.video.diop ~/.kodi/addons/plugin.video.diop`.
2. Update with `git pull`.

Kodi's updater replaces a symlinked add-on with a downloaded copy, so do not install
`repository.diop` on a machine where `plugin.video.diop` is a symlink. Developers symlink, users
install from the repository.

### Configure and cast (both paths)

1. Enable the add-on in Kodi (Settings → Add-ons → My add-ons → Video add-ons → Diop). Enabling it
   also enables its service, which owns the media HTTP server and the Cast session — and, with
   `upnp_bridge` on, the LAN UPnP renderer server and its SSDP responder.
2. In the add-on settings set `library_dir` to the directory holding the videos, and check
   `device_host` (`192.168.2.157`) and `device_name` (`Salle de séjour`). `bind_host` is only
   needed on a machine with several network interfaces, `ffmpeg_path` only when `ffprobe` is
   not on `PATH` (it is taken from the `ffmpeg` executable's directory; ffmpeg itself is not run),
   and `upnp_bridge` is the optional UPnP renderer bridge described below.
3. Restart Kodi. The service reads the settings once at startup, so a settings change needs a
   restart.
4. Open Video add-ons → Diop, pick a file. "Stop casting" is the first item of the listing.

MP4, M4V, WebM, TS, MOV and MKV files are cast as-is and served directly from the library with
Range: no remux or copy runs. A file the TV cannot play — MPEG-2/VC-1 video, DTS-only or
TrueHD-only audio — is refused with a notification naming the file and the codec; subtitles stay
in the file (the receiver renders or ignores them) and audio is never transcoded. While a cast is
being prepared (`ffprobe` classification, receiver launch and load) Kodi shows a "Preparing …"
background progress dialog; clicking the same item again while it prepares reuses the cast in
flight instead of restarting it, and casting another file replaces the active cast immediately.

`python3 tools/cast_probe.py <host> <file>` casts one file without Kodi, for debugging the receiver
(`--content-type`, `--connect-payload full|bare`, `--envelope full|minimal`, `--start-time SECONDS`).

## UPnP renderer bridge (optional)

Instead of the silent stub player, the add-on can give Kodi a real player for a cast: with
`upnp_bridge` on, the service also announces a UPnP MediaRenderer named
`Diop (living-room TV)` over SSDP on the LAN, and Kodi's own UPnP controller discovers it as a
remote player. A cast through it still sends the TV the library file from the add-on's media
server; what changes is that Kodi now owns a live player: `Player.GetActivePlayers` reports
`playertype: remote`, `Player.GetProperties` (time, totaltime, percentage, speed) follows the
cast, pause, seek and stop work from both Kodi and the cast, and `Player.GetItem.file` — what
`xbmc.Player().getPlayingFile()` returns — is the item path. No stub stream is involved.

1. Settings → Services → UPnP: enable UPnP support (`services.upnp`), UPnP server
   (`services.upnpserver`) and UPnP controller (`services.upnpcontroller`). Kodi's controller
   refuses to start without its server, so the bridge deliberately turns Kodi's DLNA library
   server on: Kodi then serves your video library over DLNA on the LAN. diop neither configures
   nor relies on that server.
2. In the add-on settings enable `upnp_bridge` and restart Kodi. `kodi.log` then shows
   `created player Diop (living-room TV)` and one
   `diop: UPnP renderer bridge on, "Diop (living-room TV)" at http://<lan-ip>:<port>/dd.xml` line.
3. Route videos to it either per item with Kodi's **Play using…** menu, or for everything with a
   rule in `userdata/playercorefactory.xml` (diop ships none):

```xml
<playercorefactory>
    <rules name="diop">
        <rule name="diop upnp renderer" video="true" filename=".*" player="Diop (living-room TV)" />
    </rules>
</playercorefactory>
```

The player name is fixed (`Diop (living-room TV)`) because the rule matches it. Known limits:

- No on-screen Kodi OSD or scrubber: the UPnP player is a remote player, so Kodi's GUI stays on
  the Home window (the skin's "now playing" label still shows the item). Yatse's and JSON-RPC's
  transport controls and times work.
- The renderer is announced on the LAN, not the Streamer: the TV is still chosen by `device_host`.

## Triggers

One cast action — `plugin://plugin.video.diop/?mode=cast&path=<path>` (`path` is the absolute local
file path, plus an optional `title`, a `duration` in seconds, `start_time` in seconds and any
`art.<key>` entries such as `art.poster`) — is the seam every caller uses:

- **The add-on's listing** sends that URL for each item's resolved path; "Stop casting" stays
  `?mode=stop`.
- **The context menu** shows "Play on the living-room TV" on video file items: `context.py` reads
  the selected item's path, title, duration and art and runs the same plugin URL through
  `RunPlugin`.
- **A keymap, a Yatse custom command or JSON-RPC `Player.Open`** passes the URL itself.

`mode=cast-current` casts what Kodi is playing at its position and then stops that player and
starts the stub player for the cast, so "start it on Kodi, then flip it to the TV" needs one
command; `mode=stop` stops the active cast.

A cast path must be a local file inside `library_dir` or one of Kodi's local video sources: an SMB,
UPnP or add-on source path is refused, because the TV fetches the file from this machine over LAN
HTTP.

`Player.Open` through Kodi's web server (Settings → Services → Control → Allow remote control via
HTTP), with the path percent-encoded:

    curl -s -X POST http://127.0.0.1:8080/jsonrpc -H 'Content-Type: application/json' \
      -d '{"jsonrpc":"2.0","method":"Player.Open","params":{"item":{"file":"plugin://plugin.video.diop/?mode=cast&path=%2Fmedia%2Fmovies%2FFilm%20(2020)%2Ffilm.mp4"}},"id":1}'

The same JSON-RPC body is an iOS/Android Yatse custom command (method `Player.Open`, the plugin URL
as the item's `file`).

A keymap — `special://profile/keymaps/diop.xml` — that flips the playing item to the TV on `play`:

```xml
<keymap>
    <FullscreenVideo>
        <play>RunPlugin(plugin://plugin.video.diop/?mode=cast-current)</play>
    </FullscreenVideo>
</keymap>
```

## Releasing

1. Bump `version` in `plugin.video.diop/addon.xml` — incrementing the last component (patch), so
   `0.3.0` becomes `0.3.1` — and add the matching `vX.Y.Z` entry at the top of
   `plugin.video.diop/changelog.txt` in a pull request.
2. When `repository.diop/addon.xml`'s `version` changes, update the `repository.diop-X.Y.Z.zip`
   filename in the install steps above to match: the build names the zip from that version and
   clears `dist/`, so the old filename stops existing.
3. Merge the pull request to `main` — that is the release, no tag push is needed.

On the merge the Release workflow derives the version from `addon.xml` (`tools/check_release.py`
with no argument), fails if the changelog's newest entry is another version, runs the tests,
builds the repository, creates and pushes the `vX.Y.Z` tag, and deploys it to GitHub Pages; Kodi
then offers the update. A merge whose version is already tagged on an older commit fails, which is
what happens when a pull request forgot to bump the version. Pushing a `v*` tag by hand still runs
the same workflow with that tag as the version to check, so an old release can be republished; the
workflow can also be started by hand (Actions → Release → Run workflow) to republish `main`.

## What it is

A Kodi video add-on on the machine that holds the library. It serves the video over the home LAN
and casts it to the Google TV Streamer's built-in receiver, so the TV plays it directly: no
account, no cloud, no server in the middle. The goal is that Yatse and Kodi's own remote keep
working as if the video were playing locally. Two ways to give Kodi a player: a silent stub of
the item's real duration (local to the library machine, never the video itself), so a remote sees
a player with its title, art and scrubber, with pause/resume/stop mirrored between Kodi and the
cast; or the optional UPnP renderer bridge above, where Kodi's UPnP controller discovers the
add-on as a remote player, so seek, position, duration and the playing file all follow the cast —
with no on-screen Kodi OSD or scrubber. A cast whose duration is unknown keeps no Kodi player
unless the bridge is on.

## Follow-up work

- Drift correction between the stub player and the TV; an on-screen OSD/scrubber for the remote
  (UPnP) player.
- Transport controls (play/pause/seek) in the add-on's own listing.
- Discovery of the Streamer (mDNS), subtitles, more than one TV.

Earlier iroh-based design (remote access, custom Android TV app):
[docs/archive/design-iroh.md](docs/archive/design-iroh.md).

## Related

- [Google Cast protocol](https://developers.google.com/cast) — the receiver protocol the add-on
  drives; [supported media](https://developers.google.com/cast/docs/media).

## License

Apache License 2.0 — see [LICENSE](LICENSE).
