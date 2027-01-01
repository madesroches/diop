# Diop

Stream video over [iroh](https://www.iroh.computer/) to a TV, with no server in the middle.

Named for [Cheikh Anta Diop](https://en.wikipedia.org/wiki/Cheikh_Anta_Diop) — physicist, historian,
philosopher — and, by the accident of a Greek root, for *dioptre*, the unit of a lens: seeing,
through.

## Status

Pre-alpha. Nothing is built yet; the design lives in [docs/design.md](docs/design.md).

## What it is

An app for Google TV Streamer and Android TV that plays video sent over an iroh connection from the
machines you own: addressed by key rather than by address, direct on the home network when it can
be, through a relay when it has to be.

## Related

- [iroh-live](https://github.com/n0-computer/iroh-live) — media over QUIC over iroh, with an Android
  demo app. Early tech preview.
- [Mydia](https://github.com/getmydia/mydia) — a self-hosted media suite whose Android TV player
  already streams over iroh. Read for design; it is AGPL-3.0, so no code from it goes here.

## License

Apache License 2.0 — see [LICENSE](LICENSE).
