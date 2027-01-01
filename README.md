# Diop

Cast video from Kodi to a Google TV Streamer over the local network, with no server in the middle.

Named for [Cheikh Anta Diop](https://en.wikipedia.org/wiki/Cheikh_Anta_Diop) — physicist, historian,
philosopher — and, by the accident of a Greek root, for *dioptre*, the unit of a lens: seeing,
through.

## Status

Pre-alpha. Nothing is built yet; the design lives in [docs/design.md](docs/design.md).

## What it is

A Kodi video add-on on the machine that holds the library. It serves the video over the home LAN
and casts it to the Google TV Streamer's built-in receiver, so the TV plays it directly: no
account, no cloud, no server in the middle. Yatse and Kodi's own remote keep working as if the
video were playing locally.

Earlier iroh-based design (remote access, custom Android TV app):
[docs/archive/design-iroh.md](docs/archive/design-iroh.md).

## Related

- [Google Cast protocol](https://developers.google.com/cast) — the receiver protocol the add-on
  drives; [supported media](https://developers.google.com/cast/docs/media).

## License

Apache License 2.0 — see [LICENSE](LICENSE).
