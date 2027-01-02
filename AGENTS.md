# diop — project instructions

This file is the single source of project instructions; `CLAUDE.md` and `FONTAINE.md` only
`@AGENTS.md`-import it.

A Kodi video add-on (pure Python 3 standard library) that casts one file from a library directory
to a Google TV Streamer's built-in Cast receiver over the LAN. Install, configure, release and the
Kodi-side usage are in `README.md`; the design and its open questions are in `docs/design.md`;
measured protocol facts are in `docs/cast-notes.md`.

## Commands

Run from the repo root with Python 3 (CI uses 3.12). No dependencies, virtualenv, build step or
code generation.

- All tests (what CI runs): `python3 -m unittest discover -s tests`
  - verbose: `python3 -m unittest discover -s tests -v`
  - one file: `python3 -m unittest discover -s tests -p test_session.py -v`
  - tests matching a name: `python3 -m unittest discover -s tests -k idle -v`
  - one test: `python3 -m unittest tests.test_session.SessionTest.test_stop_during_start_aborts_and_leaves_idle -v`
    (`tests/` has no `__init__.py`; the dotted form resolves through namespace packages)
- Build the Kodi repository index and zips (what CI runs): `python3 tools/build_repo.py --out dist`
  — writes `addons.xml`, `addons.xml.md5`, `index.html` and `<id>/<id>-<version>.zip` per add-on;
  `dist/` is gitignored. It refuses to clear a non-empty output directory lacking its
  `.diop-build` marker, so never point `--out` at a directory you care about.
- Release gate: `python3 tools/check_release.py vX.Y.Z` — prints the version; fails unless the tag
  matches `plugin.video.diop/addon.xml`'s version *and* the first non-empty line of
  `plugin.video.diop/changelog.txt`. With no tag argument it checks the tag implied by
  `addon.xml`'s version (`v` + the version), which is what the Release workflow runs on a `main`
  push.
- Cast one file without Kodi (live debugging): `python3 tools/cast_probe.py <host> <file>`
  (`--content-type`, `--connect-payload full|bare`, `--envelope full|minimal`,
  `--start-time SECONDS`).
- Lint/format: **none configured**. No linter, formatter or config file exists (`pyproject.toml`,
  `setup.cfg`, `tox.ini`, `requirements*.txt` absent) and CI has no lint step; the checks are
  `python3 -m unittest discover -s tests` and `python3 tools/build_repo.py --out dist` only.

## Layout

- `plugin.video.diop/` — the add-on Kodi installs: `addon.xml` (id, version), `changelog.txt`
  (`vX.Y.Z` sections, newest first), `default.py` (plugin listing and the cast/stop actions),
  `context.py` (the "Play on the living-room TV" context-menu script), `service.py` (startup
  service that owns the media server and the Cast session, and — with the `upnp_bridge` setting
  on — the UPnP renderer's HTTP server and its SSDP responder),
  `resources/settings.xml` (`library_dir`, `device_host`, `device_name`, `bind_host`,
  `ffmpeg_path` and the `upnp_bridge` switch), `resources/lib/`.
  - `resources/lib/const.py` — constants, Cast identifiers, timeouts, state names, the stub's
    `STUB_*` names, the `MIME_TYPES` table behind `LIBRARY_EXTENSIONS` and `content_type_for`, and
    the shared payload helper `effective_player_state`.
  - `resources/lib/proto.py` — the `CastMessage` protobuf envelope, hand-rolled (stdlib only).
  - `resources/lib/cast.py` — `CastClient`: TLS socket, length-prefixed framing, `send`/`request`
    with request-id slots, reader and heartbeat threads, `on_status`/`on_disconnect` callbacks.
  - `resources/lib/media_server.py` — one-resource Range HTTP server (`FileSource` for a library
    file, `stub.SilenceStub` for the silent WAV), plus `detect_lan_ip` / `resolve_lan_ip`.
  - `resources/lib/stub.py` — the synthetic silent WAV Kodi plays while a cast runs: `wav_header`,
    `data_size_for`, `SilenceStub` (`size`, `content_type`, `name`, `iter_range`), `StubError`,
    and the ~149 h `MAX_DATA_SIZE` clamp.
  - `resources/lib/session.py` — `CastSession` (the cast state machine, its stub server and the
    Kodi mirror through its `kodi_player` seam, plus the player surface `pause`/`resume`/`seek`
    over `_transport_request`) and `SessionManager` (one active cast: a duplicate coalesces into
    it, another cast replaces it, `kodi_event` forwarding, and the `pause`/`resume`/`seek`
    wrappers that answer `{"ok": bool, "error"?: str}`).
  - `resources/lib/format.py` — classification of a file for the receiver (`classify`, `prepare`
    returning the file as-is or raising `FormatError`), the `ffprobe` invocation, and the supported
    container/codec sets behind `const.LIBRARY_EXTENSIONS` and `const.MIME_TYPES`.
  - `resources/lib/control.py` — the service's loopback control server (`/cast`, `/stop`,
    `/status` — the last answering the manager's `state`, `file`, `path`, `current_time` and
    `duration`) and the plugin's client helpers (`cast_url`, `cast_path`, `stop_cast`).
  - `resources/lib/library.py` — library listing, extension filter, file-name validation
    (`resolve_file`) and the cast-path gate (`resolve_path`).
  - `resources/lib/kodi.py` — the only module that imports `xbmc*`; the notifications and the
    background progress dialog (`notify`, `BackgroundProgress`, `progress`), and the JSON-RPC
    helpers behind the paths and the flip: `_jsonrpc`, `video_sources`, `cast_roots`,
    `listitem_target`, `playing_target`, `stop_player`, `play_item`, `run_plugin`, and
    `KodiPlayerBridge` (Kodi's `xbmc.Player` callbacks and `Player.PlayPause`/`Player.Stop` for the
    stub).
  - `resources/lib/upnp.py` — the UPnP renderer's device description and its three SCPDs
    (AVTransport, ConnectionManager, RenderingControl as data tables), SOAP action and argument
    parsing, the SOAP response and fault envelopes, the GENA property set and the SUBSCRIBE
    header parsing.
  - `resources/lib/ssdp.py` — the renderer's SSDP side: the `ssdp:alive`/`ssdp:byebye` message
    builders, the unicast `M-SEARCH` replies and `SsdpResponder` (UDP `:1900`, multicast
    membership on the LAN interface, the `diop-ssdp` thread).
  - `resources/lib/renderer.py` — `MediaRenderer` (the AVTransport state machine, the derived
    transport state, the interpolated `RelTime` anchor, the SOAP action handlers, the GENA
    subscribers and the `diop-renderer` watch thread) and `RendererServer` (the LAN HTTP server
    bound to `(lan_ip, 0)`: `/dd.xml`, `/scpd/*`, `/ctrl/*`, `/evt/*`).
  - Dependencies: `default.py` uses `kodi.py`, `control.py`, `library.py`, `const.py`; `context.py`
    uses `kodi.py`, `control.py`; `service.py` uses `kodi.py`, `control.py`, `session.py`,
    `media_server.py`, `renderer.py`, `ssdp.py`, `const.py`; `session.py` uses `cast.py`,
    `media_server.py`, `library.py`, `format.py`, `stub.py`, `const.py`; `renderer.py` uses
    `upnp.py`, `library.py`, `format.py`, `const.py`; `format.py` uses `const.py` only;
    `stub.py` uses `const.py` only; `cast.py` uses `proto.py`, `const.py`; `upnp.py` and `ssdp.py`
    use `const.py` only; `media_server.py`, `control.py` and `library.py` use `const.py` only.
    Everything except `kodi.py` and the three entry points is `xbmc`-free.
- `repository.diop/` — the Kodi repository add-on that points Kodi at the GitHub Pages site; built
  like any add-on, but kept out of `addons.xml` (its zip is linked from `index.html`).
- `tools/` — standalone stdlib scripts, **not** shipped in the add-on zip: `build_repo.py`,
  `check_release.py`, `cast_probe.py`.
- `tests/` — stdlib `unittest` modules covering the `resources/lib` and `tools` code, named
  after the module under test or, where that reads better, after the behaviour or feature
  (e.g. `test_range_server.py` covers `media_server.py`, `test_stub.py` covers `stub.py`,
  `test_repo_build.py` covers `build_repo.py`).
- `docs/` — `design.md` (design, prior art, open questions), `cast-notes.md` (measured receiver
  facts and experiments), `archive/` (superseded iroh design; do not build against it).
- `tasks/`, `tasks/completed/` — design plans `<slug>_plan.md`; completed ones are moved to
  `tasks/completed/`, and each carries a `**GitHub Issue**: <url>` line for PR linking.
- `.github/workflows/` — `ci.yml` (pull requests and dispatch: tests + `build_repo.py`) and
  `release.yml` (pushes to `main`, `v*` tags, dispatch: `check_release.py`, tests, build, then on a
  branch run creates and pushes the `vX.Y.Z` tag when it does not exist yet, and deploys GitHub
  Pages).

## Conventions

- **Stdlib only in the add-on.** No third-party packages: that is why `proto.py` exists instead of
  vendoring pychromecast (which was read for protocol shape, not copied).
- **Kodi access is confined to `resources/lib/kodi.py`.** Every other lib module takes a
  `log(message, level="info")` callable (default `_silent`) and the entry points pass `kodi.log`.
  Do not import `xbmc*` elsewhere.
- **Log lines** carry the `diop: ` prefix; levels are `debug`, `info`, `warning`, `error`.
  Anything meant to be visible in `kodi.log` without Kodi debug logging is logged at `info`
  (unhandled receiver messages, `diop: ignoring media IDLE: ...`, launch/receiver lines,
  `diop: serving the stub for ...`, `diop: no stub player for ...`, `diop: stub <kind>, stopping
  the cast`, the renderer's `diop: UPnP renderer bridge on, "<name>" at http://…/dd.xml` and
  `diop: renderer SOAP fault <code>: <description>`); HTTP request lines and per-frame detail are
  `debug`. State changes log `diop: state A
  -> B`; each cast logs exactly one `diop: timing load->playing=... currentTime>0=...` line.
- **Errors:** one exception class per module, named `<Module>Error` — `CastError`, `ProtoError`,
  `ControlError`, `FormatError`, `StubError`, `UpnpError`, `BuildError`, `ReleaseError` — raised with a message
  naming the failing thing.
  Threads and HTTP handlers catch and log rather than die (`_dispatch`, `_stream`, the control
  handlers); teardown and cleanup are best-effort (`except Exception` + `debug` log).
- **Cast requests always go through `CastClient.request()`**, which adds a fresh positive
  `requestId`; the Streamer silently ignores requests without one. `EXPECTED_REPLIES` pins the
  reply type per request where the protocol requires it (`LOAD`, `STOP`, `PLAY`, `PAUSE`, `SEEK` →
  `MEDIA_STATUS`; receiver `STOP` → `RECEIVER_STATUS`).
- **`CastSession` state machine:** state names live in `const.STATE_*`; teardown runs at most once
  (`_begin_teardown`/`_teardown_started`), and a teardown triggered from a `CastClient` callback
  runs in its own `diop-teardown` thread so the client's reader thread never blocks on a request.
  The Kodi mirror is the same shape: `kodi_player.pause`/`resume` run in a `diop-kodi-ctl` thread
  and the mirrored media `PLAY`/`PAUSE` in a `diop-cast-ctl` thread, both under `_mirror_lock`;
  teardown calls `kodi_player.stop(stub_url)` before closing the servers and clears `_stub_url`
  so late Kodi events are ignored. Every media transport request — the mirror's `PLAY`/`PAUSE` and
  the renderer's `pause()`/`resume()`/`seek(seconds)` — goes through `_transport_request()` under
  that same lock with `MEDIA_COMMAND_TIMEOUT`, raising `CastError` when there is no media session;
  `_send_media_command()` is only its thread wrapper. The UPnP renderer drives the session only
  through `SessionManager` (`cast`/`pause`/`resume`/`seek`/`stop`/`status`), never touching
  `CastSession` internals.
- **Casts coalesce or supersede.** `SessionManager` identifies a cast by `(path, start_time)`: a
  duplicate of the ongoing cast waits for it and returns `{"ok": True}` with no `stub_url` (the
  first call owns Kodi's stub player), while a cast of anything else stops the active session and
  starts at once. The plugin wraps the blocking `/cast` request in a `kodi.progress(...)`
  background dialog, which closes before the result notification.
- **HTTP servers** (`MediaServer`, `ControlServer`, `RendererServer`): `ThreadingHTTPServer` bound
  on port 0 with `daemon_threads`, a per-instance handler subclass built with
  `type("Bound...Handler", (Base,), {...})`, `staticmethod(log)`, threads named `diop-media` /
  `diop-control` / `diop-renderer-http`; `start()` is idempotent and `stop()` joins its thread.
- **Tests:** `unittest` only — no pytest, no mocking library. Hand-written fakes stand in for the
  network and Kodi (`FakeCastClient` and `FakeKodiPlayer` in `test_session.py`,
  `FakeSocket`/`FakeCastClient` in `test_cast.py`, `FakeManager`/`FakeClock`/`NotifyListener` in
  `test_renderer.py` — the renderer's manager seam records the transport calls and answers a
  settable `status()`, the clock drives the interpolated `RelTime`, the listener is a local HTTP
  server recording the GENA `NOTIFY`s —, the shared fake `xbmc*` modules installed in
  `sys.modules` by `fake_xbmc.install()` (including `xbmcgui.DialogProgressBG`, which records the
  dialogs and notifications in order, and `xbmcaddon.Addon.getSettingBool`), used by
  `test_default.py`, `test_kodi.py` and
  `test_context.py`, and `portability.symlink_or_skip()`, which creates a symlink or skips the
  test where the OS refuses (Windows without `SeCreateSymbolicLinkPrivilege`), used by
  `test_library.py`, `test_default.py` and `test_portability.py`). Each test module puts
  `plugin.video.diop/resources/lib` (and `tools/` for the tools tests, and `tests/` for a module
  importing `fake_xbmc` or `portability`) on `sys.path` before importing. Threaded expectations
  poll with a `wait_for(predicate, timeout)` helper, not `sleep`; temp dirs come from
  `tempfile.mkdtemp` with `addCleanup`. Test names are full sentences describing behaviour
  (`test_load_reply_with_idle_and_extended_loading_keeps_the_cast_alive`); input tables use
  `subTest`.
- **Device facts are recorded, then pinned.** New measurements on the Streamer go into
  `docs/cast-notes.md` (payload + timing) and get a regression test reproducing that exact payload
  — see the `IDLE` + `extendedStatus LOADING` path and the `requestId`/LAUNCH behaviour.
- **Every PR bumps the last version component**: each PR increments the patch number of the
  add-on's version (`0.3.0` -> `0.3.1`, `0.3.1` -> `0.3.2`, ...) — `version` in
  `plugin.video.diop/addon.xml` plus the matching `vX.Y.Z` entry at the **top** of
  `plugin.video.diop/changelog.txt` — so the copy installed in Kodi sees a newer version and
  auto-updates on the next repository refresh while testing (`RealRepoCheckReleaseTest` asserts
  the repo satisfies `check_release.py`). Merging publishes: on the `main` push the Release
  workflow tags `vX.Y.Z` from `addon.xml` and deploys the Pages site, so a version that was not
  bumped fails the release (the tag already points at an older commit) instead of republishing.
- If `repository.diop/addon.xml`'s version changes, update the `repository.diop-X.Y.Z.zip` filename
  in `README.md`'s install steps in the same PR (see `README.md` → Releasing).
- `.gitattributes` forces LF line endings for text files.

## Hard rules

- **The LAN is the trust boundary.** Cast has no pairing or auth; anyone on the LAN can drive the
  receiver. Accepted for now — do not add auth short of a design change. The same applies to the
  UPnP renderer bridge's SOAP control endpoints (`resources/lib/renderer.py`, issue #23):
  LAN-bound, unauthenticated, and every path they name goes through `library.resolve_path()`/
  `library.resolve_file()` below.
- **`library.resolve_path()` is the only way a path becomes a castable file.** It rejects
  non-files, relative paths, anything containing `://`, and any real path outside an allowlisted
  root (`library_dir` or a local Kodi video source from `kodi.video_sources()`, symlinks
  included). **`library.resolve_file()` is the only way to turn a file name into a path** for the
  listing; never assemble the media path by hand.
- **Every HTTP server serves exactly one resource, per cast, at a random 32-hex-token URL path.**
  Only `GET` and `HEAD` (405 otherwise), exact path match (404 otherwise), Range supported (416
  when unsatisfiable), `start()` idempotent, closed on teardown. The media server binds the LAN
  address and serves the real file; the stub server binds `127.0.0.1` only and serves the silent
  WAV (`stub.SilenceStub`), because only Kodi on this machine fetches it. This rule is about the
  media and stub servers. The UPnP renderer bridge (issue #23,
  `tasks/upnp_renderer_bridge_plan.md`) is not a media server: its LAN-bound HTTP server serves
  only its fixed device-description and SCPD documents, its SOAP control paths and its GENA event
  paths, and never serves a file.
- **The UPnP renderer bridge (the `upnp_bridge` setting) deliberately turns on Kodi's DLNA library
  server.** Kodi's UPnP controller refuses to start without `services.upnpserver`, so the bridge
  setting requires `services.upnp`, `services.upnpserver` and `services.upnpcontroller`; Kodi then
  serves the video library over DLNA on the LAN. That is accepted on purpose — it is the price of
  Kodi owning a real player for a cast — and diop neither configures nor relies on that server.
  Do not try to work around Kodi's controller/server coupling; record any change to this posture in
  `docs/design.md` first.
- **The control server binds `127.0.0.1` only.** The plugin reaches it via
  `control.cast_path`/`stop_cast` using the port published in
  `addon_data/plugin.video.diop/control.json`. Never expose it on the LAN.
- **The TV fetches the media directly from the library machine over LAN HTTP.** Never relay or
  decode the video on the library machine (design.md rejects Kodi playing the real file too), and
  never pass the video through Kodi.
- **TLS to the receiver uses `check_hostname=False`, `verify_mode=CERT_NONE`.** The Streamer's
  certificate is self-signed and trust is out of scope by design; do not "fix" it silently.
- **Service settings are read once at Kodi startup.** A settings change needs a Kodi restart;
  do not assume otherwise in code or docs.
- **No third-party Python dependencies in the add-on** — Kodi 21's bundled Python, stdlib only.
- **Do not clear a directory `build_repo.py` did not create.** The `.diop-build` marker guard is
  deliberate; keep it.
- **`repository.*` add-ons are never listed in `addons.xml`** — only their zips are linked from
  `index.html`.
- **A merge to `main` publishes the add-on.** The Release workflow derives `vX.Y.Z` from
  `plugin.video.diop/addon.xml` and must pass `tools/check_release.py` (version and changelog
  entry) before it tags, builds and deploys; never publish an untagged or mismatched version.
