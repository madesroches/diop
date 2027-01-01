# Diop

Cast video from Kodi to a Google TV Streamer over the local network, with no server in the middle.

## Status

Pre-alpha. A proof-of-concept add-on, `plugin.video.diop`, lists the video files of one directory
and casts the chosen file to the Google TV Streamer's built-in Default Media Receiver over the
home LAN. MP4-family (MP4/M4V/MOV), WebM and MP2T files are cast as-is, MKV files are remuxed to
MP4 with ffmpeg on the library machine, and files the receiver cannot play (DTS-only audio, an
MKV whose subtitles are only PGS/VobSub/ASS, other video codecs) are refused with a message
naming the codec. No discovery, no player state yet.
The design lives in [docs/design.md](docs/design.md); the Cast protocol facts and the open
experiments are in [docs/cast-notes.md](docs/cast-notes.md).

## Install the proof of concept

Requirements: Kodi 21+ on the machine that holds the library, and a Google TV Streamer on the same
LAN. Pure Python standard library, nothing to compile. Remuxing MKV needs `ffmpeg` and its
sibling `ffprobe` on the library machine (never vendored into the add-on): install them so they
are on `PATH`, or set `ffmpeg_path` to the `ffmpeg` executable (`ffprobe` is taken from the same
directory). Without `ffprobe` the add-on still casts MP4-family (MP4/M4V/MOV), WebM and MP2T files
as-is and refuses MKV.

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
   also enables its service, which owns the media HTTP server and the Cast session.
2. In the add-on settings set `library_dir` to the directory holding the videos, and check
   `device_host` (`192.168.2.157`) and `device_name` (`Salle de séjour`). `bind_host` is only
   needed on a machine with several network interfaces, and `ffmpeg_path` only when `ffmpeg` is
   not on `PATH`.
3. Restart Kodi. The service reads the settings once at startup, so a settings change needs a
   restart.
4. Open Video add-ons → Diop, pick a file. "Stop casting" is the first item of the listing.

MP4, M4V, WebM, TS and MOV files are cast as-is; an MKV is stream-copied into a `faststart` MP4
(no re-encode, subtitles dropped) before the TV is told to play it, so the play action blocks
for the length of the copy and shows the "Casting …" notification only afterwards. A file the
TV cannot play — MPEG-2/VC-1 video, DTS-only or TrueHD audio, an MKV whose subtitles are only
PGS/VobSub/ASS — is refused with a notification naming the file and the codec; audio and
subtitles are never transcoded.

`python3 tools/cast_probe.py <host> <file>` casts one file without Kodi, for debugging the receiver
(`--content-type`, `--connect-payload full|bare`, `--envelope full|minimal`).

## Releasing

1. Bump `version` in `plugin.video.diop/addon.xml` and add the matching `vX.Y.Z` entry at the top of
   `plugin.video.diop/changelog.txt` in a pull request.
2. When `repository.diop/addon.xml`'s `version` changes, update the `repository.diop-X.Y.Z.zip`
   filename in the install steps above to match: the build names the zip from that version and
   clears `dist/`, so the old filename stops existing.
3. Merge the pull request to `main`.
4. Tag the merge commit and push the tag:
   `git tag vX.Y.Z && git push origin vX.Y.Z`.

The Release workflow checks the tag against `addon.xml` and the changelog, runs the tests, builds
the repository and deploys it to GitHub Pages; Kodi then offers the update. Pushing to `main`
without a tag only runs the tests and the build, so an untagged version is never published.

## What it is

A Kodi video add-on on the machine that holds the library. It serves the video over the home LAN
and casts it to the Google TV Streamer's built-in receiver, so the TV plays it directly: no
account, no cloud, no server in the middle. The goal is that Yatse and Kodi's own remote keep
working as if the video were playing locally; the proof of concept does not deliver that yet — it
casts and returns to the listing, with no Kodi player and therefore no player state to mirror.

## Follow-up work

- Silent, seekable stub stream in Kodi, so a remote (Yatse) sees a player and the scrubber works.
- Player-state mirroring: Kodi play/pause/seek/stop to the Cast session, and Cast-side changes back.
- Context-menu entry point ("Play on the living-room TV") on library videos.
- Transport controls (play/pause/seek) in the add-on's own listing.
- Discovery of the device (mDNS), subtitles, more than one TV.

Earlier iroh-based design (remote access, custom Android TV app):
[docs/archive/design-iroh.md](docs/archive/design-iroh.md).

## Related

- [Google Cast protocol](https://developers.google.com/cast) — the receiver protocol the add-on
  drives; [supported media](https://developers.google.com/cast/docs/media).

## License

Apache License 2.0 — see [LICENSE](LICENSE).
