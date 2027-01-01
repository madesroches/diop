# Diop

Cast video from Kodi to a Google TV Streamer over the local network, with no server in the middle.

Named for [Cheikh Anta Diop](https://en.wikipedia.org/wiki/Cheikh_Anta_Diop) — physicist, historian,
philosopher — and, by the accident of a Greek root, for *dioptre*, the unit of a lens: seeing,
through.

## Status

Pre-alpha. A proof-of-concept add-on, `plugin.video.diop`, lists the video files of one directory
and casts the chosen file to the Google TV Streamer's built-in Default Media Receiver over the
home LAN. No discovery, no remuxing, no player state yet. The design lives in
[docs/design.md](docs/design.md); the Cast protocol facts and the open experiments are in
[docs/cast-notes.md](docs/cast-notes.md).

## Install the proof of concept

Requirements: Kodi 21+ on the machine that holds the library, and a Google TV Streamer on the same
LAN. Pure Python standard library, nothing to compile.

1. Symlink the `plugin.video.diop` directory of this repository into Kodi's add-ons directory, for
   example
   `ln -s /home/mad/diop/plugin.video.diop ~/.kodi/addons/plugin.video.diop`.
2. Enable the add-on in Kodi (Settings → Add-ons → My add-ons → Video add-ons → Diop). Enabling it
   also enables its service, which owns the media HTTP server and the Cast session.
3. In the add-on settings set `library_dir` to the directory holding the videos, and check
   `device_host` (`192.168.2.157`) and `device_name` (`Salle de séjour`). `bind_host` is only
   needed on a machine with several network interfaces.
4. Restart Kodi. The service reads the settings once at startup, so a settings change needs a
   restart.
5. Open Video add-ons → Diop, pick a file. "Stop casting" is the first item of the listing.

### From the Kodi repository

The add-on is also served from the Kodi add-on repository at
`https://madesroches.github.io/diop/`. Install the repository once on a Kodi 21 box from
`https://madesroches.github.io/diop/repository.diop/repository.diop-0.1.0.zip`
(Settings → Add-ons → Install from zip file).

`python3 tools/cast_probe.py <host> <file>` casts one file without Kodi, for debugging the receiver
(`--content-type`, `--connect-payload full|bare`, `--envelope full|minimal`).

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
- Discovery of the device (mDNS), remuxing MKV to MP4/MPEG-TS with ffmpeg, subtitles, more than one
  TV.

Earlier iroh-based design (remote access, custom Android TV app):
[docs/archive/design-iroh.md](docs/archive/design-iroh.md).

## Related

- [Google Cast protocol](https://developers.google.com/cast) — the receiver protocol the add-on
  drives; [supported media](https://developers.google.com/cast/docs/media).

## License

Apache License 2.0 — see [LICENSE](LICENSE).
