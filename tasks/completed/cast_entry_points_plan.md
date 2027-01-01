# Entry Points: Plugin Cast Action and Context Menu Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/5

## Overview

Today a cast only starts from the add-on's own listing. Make one cast action — `plugin://plugin.video.diop/?mode=cast&path=…` — the seam every caller uses, so the same action is reachable from a "Play on the living-room TV" video context-menu item, from the add-on's listing, and from a keymap / Yatse custom command / JSON-RPC `Player.Open`. A sibling `mode=cast-current` reads the item Kodi is playing and its `currentTime` and casts it at that offset, so "start it on Kodi, then flip it to the TV" needs no library browsing. The cast request carries a file path instead of a name, so the trust boundary moves from one flat `library_dir` to an allowlist of roots (`library_dir` plus Kodi's local video sources) checked by `library.resolve_path()`.

## Current State

- `plugin.video.diop/default.py:57-71` (`main`) dispatches `mode=play&file=<name>` to `_play`, `mode=stop` to `_stop`, anything else to `_list`. `_list` (`:22-33`) builds `?mode=play&file=<name>` URLs; `_play` (`:35-45`) calls `control.cast_file(control_json, name)` and both actions end with `xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())` unconditionally (handle is -1 under `RunPlugin`).
- `plugin.video.diop/resources/lib/control.py:202-209` (`cast_file`) POSTs `{"file": name}` to the loopback `/cast`; `ControlHandler._handle_cast` (`:69-80`) requires a non-empty `file` string and answers 400 otherwise.
- `plugin.video.diop/resources/lib/session.py:66-80` (`CastSession.start`) turns `file_name` into a path with `library.resolve_file(self.library_dir, file_name)`; `_run_start` (`:137-147`) sends `LOAD` with `"metadata": {"metadataType": 0, "title": file_name}` and `"currentTime": 0`. `SessionManager.cast(file_name)` (`:425-448`) builds one `CastSession` per cast.
- `plugin.video.diop/resources/lib/library.py:45-64` — `resolve_file(library_dir, name)` rejects separators, dotfiles, non-files and any real path outside `library_dir`; it cannot express the nested path of a Kodi library item (`/media/movies/Film (2020)/film.mkv`).
- `plugin.video.diop/resources/lib/kodi.py` — settings, log, notify, add-on data dir, `control_json_path`; no `xbmc.executeJSONRPC`, no `executebuiltin`, no `sys.listitem`, no player queries.
- `plugin.video.diop/addon.xml:6-9` declares only `xbmc.python.pluginsource` and `xbmc.service`; there is no `kodi.context.item` extension and no `context.py`.
- `docs/cast-notes.md` records `LOAD … currentTime: 0` only; a non-zero `currentTime` has never been measured on the Streamer. `README.md:98-103` still lists "Context-menu entry point" as follow-up (at `:102`) and documents no trigger besides the listing.
- Tests pin the name-based API: `tests/test_session.py:206` (and ~40 more sites) call `session.start("first video.mp4")`; `tests/test_control.py:18-38` has `FakeManager.cast(name)`; `tests/test_library.py:82-107` covers `resolve_file`. No test imports `default.py` or `kodi.py`.

## Design

### One URL, one action

`const.PLUGIN_URL = "plugin://" + ADDON_ID + "/"`, and `control.cast_url(path, title=None, start_time=None)` returns
`PLUGIN_URL + "?" + urlencode({"mode": "cast", "path": path, [ "title": title, ] [ "start_time": "%.3f" % start_time ]})`
(`urlencode` quotes with `quote_plus`: it percent-encodes everything outside `A-Za-z0-9_.-~`, writing a space as `+`, so a path containing `,`, `&`, `(` or a space never breaks a `RunPlugin(...)` builtin; both forms round-trip through `parse_qs`). `path` is the absolute local file path; `title` is what the receiver's `LOAD` metadata should display (the listitem's title when Kodi has one); `start_time` is a non-negative offset in seconds.

All three callers resolve to that action:

| Caller | How it enters the action |
|---|---|
| Add-on listing | each item's URL is `control.cast_url(resolved_path)`; the Stop item stays `?mode=stop` |
| "Play on the living-room TV" context menu | `context.py` reads `sys.listitem` and calls `kodi.run_plugin(control.cast_url(path, title))` |
| keymap / Yatse / JSON-RPC `Player.Open` | the URL itself |

`mode=cast-current` is the same action with no path: it reads the playing item and its position and casts that path at that offset.

### Why the context menu needs `context.py`

Kodi's context-menu addon resolves an item's `library` relative to the add-on directory, so the item cannot point at a `plugin://` URL directly: it has to be a script inside the add-on, which reads the selected item from `sys.listitem` and hands off through `RunPlugin(cast_url)`.

`plugin.video.diop/addon.xml` gains:

```xml
    <extension point="kodi.context.item">
        <menu id="kodi.core.main">
            <item library="context.py">
                <label>Play on the living-room TV</label>
                <visible>ListItem.IsFile</visible>
            </item>
        </menu>
    </extension>
```

`kodi.core.main` is `CContextMenuManager::MAIN`'s group id (an item is shown under the main context menu only when its `parent` equals it, `CContextMenuManager::IsVisible`), and the `<visible>` condition must be non-empty (`ParseMenu` drops an item without one).

`plugin.video.diop/context.py` (new, add-on root):

```python
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "lib"))

import control
import kodi


def main():
    target = kodi.listitem_target()
    if not target or not target.get("path"):
        kodi.notify("No file to cast")
        return
    kodi.run_plugin(control.cast_url(target["path"], target.get("title")))


if __name__ == "__main__":
    main()
```

### Path roots and validation

The context menu and `Player.Open` hand diop arbitrary paths, and Kodi's JSON-RPC web server is reachable on the LAN, so a cast path is accepted only when it resolves inside an allowlisted root:

- `kodi.video_sources()` — JSON-RPC `Files.GetSources {"media": "video"}` → the `file` of each source that is a local absolute path (anything containing `://` — `smb://`, `nfs://`, `upnp://`, `plugin://`, … — is dropped).
- `kodi.cast_roots(library_dir)` — `[library_dir]` when non-empty, plus `video_sources()`, deduplicated.

`service.py` passes `roots=lambda: kodi.cast_roots(settings["library_dir"])` to `SessionManager`. The callable is consulted per cast, so a video source added in Kodi needs no restart (`library_dir` itself is still read once at startup, per the settings rule). `library.resolve_path(roots, path)` is the only way a path becomes a castable file:

1. non-empty string, else `ValueError("no path given")`;
2. no `"://"` in the path, else `ValueError("%s is not a local file path" % path)`;
3. `os.path.isabs(path)`, else `ValueError("%s is not an absolute path" % path)`;
4. `os.path.isfile(path)`, else `ValueError("%s is not a file" % path)`;
5. `os.path.realpath(path)` inside `os.path.realpath(root)` for some root that is non-empty and absolute (an empty or non-absolute root is skipped), compared with `os.path.normcase` + `os.path.commonpath` (a `ValueError` from `commonpath`, e.g. another Windows drive, is "not inside"), else `ValueError("%s is not inside the library directory or a Kodi video source" % path)`.

It returns the real path. `library.resolve_file(library_dir, name)` stays as-is for the listing's name → path step, so the listing still cannot produce a path by hand.

### Control API and session

- `POST /cast` body: `{"path": str, "title": str|null, "start_time": number}`. `path` is required (400 `missing path`); `title` optional (null/absent → `None`), must be a `str` when present else 400 `invalid title`; `start_time` optional (absent → `0.0`), must be a finite `int`/`float` (not `bool`, `math.isfinite`) ≥ 0 else 400 `invalid start_time`. `control.cast_path(control_json_path, path, title=None, start_time=0.0)` replaces `cast_file`.
- `SessionManager(..., roots=None)` and `SessionManager.cast(path, title=None, start_time=0.0)` forward both to the session; `CastSession(..., roots=None)` stores `self._roots = roots or (lambda: [library_dir] if library_dir else [])`.
- `CastSession.start(path, title=None, start_time=0.0)` validates with `library.resolve_path(self._roots(), path)`. A `ValueError` logs `diop: invalid path %r: %s` at `error`, sets state `failed` and raises `CastError("cannot cast %s: %s" % (os.path.basename(path) if isinstance(path, str) and path else path, error))` — the same shape as `format.py`'s refusals and before any receiver or media-server work. `self._file = os.path.basename(path)` so `status()` keeps answering a file name.
- `_run_start(path, name, title, start_time)`: logs `diop: casting <name> to <host>` plus `, resuming at <s>s` when `start_time > 0`; `LOAD` keeps `media.metadata.title = title or name` and sends `"currentTime": start_time` instead of `0`.
- `prepare(path, …)` is unchanged — it already speaks paths and uses `os.path.basename` in its messages.

### kodi.py additions (the only `xbmc*` module)

- `_jsonrpc(method, params=None)` → `json.loads(xbmc.executeJSONRPC(json.dumps({...})))`, returning the parsed `result` value whatever its JSON type (object for `Files.GetSources`, `Player.GetItem` and `Player.GetProperties`, array for `Player.GetActivePlayers`, string for `Player.Stop`) or `None` when the reply carries an `error` or does not parse.
- `video_sources()` → local absolute directory paths from `Files.GetSources`.
- `cast_roots(library_dir)` → the deduplicated root list above.
- `listitem_target()` → `None` when `sys.listitem` is absent, else `{"path": item.getPath(), "title": …}` where the title is the video info tag's title when Kodi gives one, falling back to `item.getLabel()`.
- `playing_target()` → `None` when `Player.GetActivePlayers` answers an empty list, else `{"player_id", "path", "title", "start_time"}` built from the first entry's `playerid` and `Player.GetItem` (`file`, `title`/`label`) and `Player.GetProperties` (`time` → `hours*3600 + minutes*60 + seconds + milliseconds/1000.0`).
- `stop_player(player_id)` → `Player.Stop {"playerid": player_id}`.
- `run_plugin(url)` → `xbmc.executebuiltin("RunPlugin(%s)" % url)`.

### default.py

- `_list(handle, base_url, library_dir)` unchanged except item URLs: `control.cast_url(library.resolve_file(library_dir, name))` for each name (the Stop item stays `base_url + "?" + urlencode({"mode": "stop"})`). Each per-name resolve is guarded: a name for which `resolve_file` raises `ValueError` is skipped and logged at `debug`, so one unacceptable entry never fails the whole listing.
- `_finish(handle)`: `if handle >= 0: xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())` — `RunPlugin` and `Player.Open` both tolerate the call being skipped. Every action exit ends through it.
- `_cast(handle, settings, path, title, start_time)` → `control.cast_path(kodi.control_json_path(), path, title=title, start_time=start_time)`; notifies `Casting <title or basename> to <device_name>` and returns `True`, or notifies the `ControlError` text and returns `False`; always ends with `_finish(handle)`.
- `_cast_current(handle, settings)`: `target = kodi.playing_target()`; no target → notify `Nothing is playing` and `_finish(handle)`; else `_cast(...)` and, only when it returned `True`, `kodi.stop_player(target["player_id"])` — the local player stops after the TV has accepted the cast (the "flip"), and keeps playing when the cast failed.
- `_stop(handle)` keeps its stop-and-notify behaviour and ends with `_finish(handle)` instead of an unconditional `setResolvedUrl`.
- `main()` dispatch: `mode == "cast"` → parse `path`, `title`, `start_time` (a value that does not parse as a finite number ≥ 0 notifies `Invalid start time` and ends with `_finish(handle)`); `mode == "cast-current"` → `_cast_current`; `mode == "stop"` → `_stop`; else `_list`. `mode=play` and `_play` are removed.

### tools/cast_probe.py

`--start-time SECONDS` (default 0), stored on `Probe` and sent as `LOAD`'s `currentTime`, so the offset measurement in `docs/cast-notes.md` is one command.

## Implementation Steps

1. `plugin.video.diop/resources/lib/const.py`: add `PLUGIN_URL`.
2. `plugin.video.diop/resources/lib/library.py`: add `resolve_path(roots, path)` as specified; leave `resolve_file` alone.
3. `plugin.video.diop/resources/lib/kodi.py`: add `import json` and `import sys`, then `_jsonrpc`, `video_sources`, `cast_roots`, `listitem_target`, `playing_target`, `stop_player`, `run_plugin`.
4. `plugin.video.diop/resources/lib/control.py` (add the `math` and `urllib.parse` imports this needs): `cast_url`, `cast_path` (replacing `cast_file`), the `/cast` body validation.
5. `plugin.video.diop/resources/lib/session.py`: `roots` on `CastSession` (the default filters a blank `library_dir`) and `SessionManager`, path-based `start`/`_run_start`/`cast`, `LOAD` `currentTime` and metadata title.
6. `plugin.video.diop/service.py`: pass `roots` to `SessionManager`.
7. `plugin.video.diop/default.py`: the `control` import changed to `import control` with calls through `control.cast_url` / `control.cast_path` / `control.stop_cast` so there is no leftover `cast_file` import, listing URLs (the per-name `resolve_file` guarded, skipping and debug-logging a name that raises `ValueError`), `_cast`, `_cast_current`, `_finish` (used by `_cast`, `_cast_current`, `_stop` and `main`'s invalid-`start_time` exit), dispatch, drop `_play`.
8. `plugin.video.diop/context.py` (new) and the `kodi.context.item` extension in `plugin.video.diop/addon.xml`; bump `addon.xml` `version` to `0.3.0`, rewrite the `<description>`, add the `v0.3.0` section to `plugin.video.diop/changelog.txt`.
9. `tools/cast_probe.py`: `--start-time`.
10. Tests: `tests/test_library.py`, `tests/test_control.py`, `tests/test_session.py`, `tests/test_default.py` (new), `tests/test_kodi.py` (new), `tests/test_cast_probe.py`.
11. Docs: `README.md`, `docs/design.md`, `docs/cast-notes.md`, `AGENTS.md`.
12. Run `python3 -m unittest discover -s tests` and `python3 tools/build_repo.py --out dist`.

## Files to Modify

- `plugin.video.diop/resources/lib/const.py`
- `plugin.video.diop/resources/lib/library.py`
- `plugin.video.diop/resources/lib/kodi.py`
- `plugin.video.diop/resources/lib/control.py`
- `plugin.video.diop/resources/lib/session.py`
- `plugin.video.diop/default.py`
- `plugin.video.diop/context.py` (new)
- `plugin.video.diop/service.py`
- `plugin.video.diop/addon.xml`, `plugin.video.diop/changelog.txt`
- `tools/cast_probe.py`
- `tests/test_library.py`, `tests/test_control.py`, `tests/test_session.py`, `tests/test_default.py` (new), `tests/test_kodi.py` (new), `tests/test_cast_probe.py`
- `README.md`, `docs/design.md`, `docs/cast-notes.md`, `AGENTS.md`

## Trade-offs

- **Allowlist roots from Kodi's video sources plus `library_dir`** rather than a new settings field: the context menu works on library movies with no configuration, and `library_dir` stays the only setting. The cost is that a library backed by `smb://`/`upnp://` paths is refused (the media server serves local files) and that `Files.GetSources` has to answer; when it fails, only `library_dir` remains.
- **Path-based cast request** rather than names: library items are arbitrary nested paths. The cost is that the trust boundary widens from one flat directory to the roots list, which `library.resolve_path` enforces with the same realpath rule `resolve_file` uses.
- **`cast-current` reads the offset before the blocking cast request**: the offset is exact for an as-is file and stale by the remux duration for an MKV; stopping Kodi's player first would remove the staleness but add a blip and lose the offset if the cast fails.

## Decisions

- The cast request carries path, title and start time only: the listitem's duration and art are not read, because the Default Media Receiver's `LOAD` metadata has no field that consumes them and no other code in the add-on uses them; they return with the stub-player follow-up.
- `mode=play&file=<name>` is replaced by `mode=cast&path=<path>` with no compatibility alias: the old URL existed only in the add-on's own listing and was never documented.
- `cast-current` stops Kodi's local player once the TV has accepted the cast, and leaves it playing when the cast fails.
- The context-menu item is a script inside the add-on that runs the `plugin://` URL; Kodi resolves an item's `library` relative to the add-on directory.
- The resume offset rides in `LOAD`'s `currentTime` only, with no `SEEK` request; if the Streamer turns out to ignore it (Manual Verification step 1), the fallback is one `SEEK` request after the `LOAD` reply.
- Implementation: `/cast` answers 400 `invalid start_time` for an explicit `start_time: null` (only an absent field defaults to `0.0`), because the plan names `null` as acceptable for `title` only; `control.cast_path` always sends a number.
- Implementation: `_cast_current` treats a `playing_target()` without a path (a failed `Player.GetItem`) as "nothing playing" rather than sending an empty path to `/cast`.
- Implementation: the live measurements for the resume offset and the `Player.Open` plugin URL could not be taken here (no physical Streamer, no running Kodi), so `docs/cast-notes.md` records the probe command and leaves the observed values as placeholders, like the document's other experiment sections; Manual Verification steps 1–4 are skipped for the same reason.

## Documentation

- `README.md`: a "Triggers" section — the context-menu item, `Player.Open` with the `plugin://` URL (a `curl` example with the URL-encoded path), `mode=cast-current`, `mode=stop`, a `special://profile/keymaps/diop.xml` keymap example binding `<play>` in `<FullscreenVideo>` to `RunPlugin(plugin://plugin.video.diop/?mode=cast-current)`, and a Yatse custom command carrying the same JSON-RPC body. State that a cast path must be a local file inside `library_dir` or a Kodi video source (SMB/UPnP library paths are refused). Update Status and drop the context-menu bullet from Follow-up work. Add `--start-time` to the `tools/cast_probe.py` flag list in parentheses (`README.md:72-73`).
- `docs/design.md`: Topology/Target — the single `plugin://` cast action, the context-menu item, `cast-current`, and the roots allowlist instead of "the proof of concept implements the listing only"; Playback — `LOAD` carries the resume offset; Control — the proof of concept calls `setResolvedUrl(handle, False, ...)` only when Kodi supplied a real handle (`handle >= 0`).
- `docs/cast-notes.md`: a "Resume offset (LOAD currentTime)" section with the `python tools/cast_probe.py <host> <file> --start-time 20` command, the observed `MEDIA_STATUS` `currentTime`, and the observed `Player.Open` plugin-URL behaviour, filled in from the live check; update the `LOAD` shape (`docs/cast-notes.md:39`) so `currentTime` is the resume offset rather than `0`.
- `AGENTS.md`: layout (`context.py`; the new `library`/`kodi` helpers), rename `cast_file` to `cast_path` in the layout line (`AGENTS.md:54`) and the loopback-control hard rule (`AGENTS.md:134`), add `--start-time` to the `tools/cast_probe.py` flag list (`AGENTS.md:29-30`), the dependency lines (`default.py` uses `kodi`, `control`, `library` and `context.py` uses `kodi` and `control`), the hard rule rewritten around `library.resolve_path()` as the only path → castable-file gate with the allowlisted roots, and `tests/test_default.py`/`tests/test_kodi.py` in the test notes.

## Testing Strategy

Automated, from the repo root with `python3 -m unittest discover -s tests`:

- `tests/test_library.py` — `resolve_path` via `subTest`: a file directly under `library_dir`; a nested file under a second root; a file equal in name to the root is refused (it is a directory); a relative path; a path with `smb://`, `plugin://`, `stack://`; a missing file; a symlink whose target is outside every root; a path inside a root that shares a name prefix but is a different directory (`/media/movies2/x.mp4` with root `/media/movies`); `roots=[]`; `roots=[""]`; empty path.
- `tests/test_control.py` — `cast_url` percent-encoding and parameter order (`path` with spaces, commas, parentheses and `&` round-trips through `urlencode`; `title` and `start_time` appear only when given); `cast_path` reaches the manager with `(path, title, start_time)`; `/cast` with a missing path → 400 `missing path`; a non-string `path` → 400 `missing path`; a string `start_time`, a `bool` `start_time`, a negative `start_time`, an infinite `start_time` (`1e400`) → 400 `invalid start_time`; a non-string non-null `title` → 400 `invalid title`; `title` null accepted; `start_time` absent defaults to `0.0`; `FakeManager.cast` records the three arguments.
- `tests/test_session.py` — update every `session.start("<name>")`/`manager.cast("<name>")` call to an absolute path inside the temp dir (add a `path(name)` helper); then add: `LOAD` payload carries `currentTime 0.0` and the metadata title is the file's basename by default, and carries a given `title`; `start(path, start_time=12.5)` sends `LOAD` with `currentTime 12.5` and no `SEEK`; a path outside the roots raises `CastError` starting `cannot cast <basename>: `, lands in state `failed`, logs `diop: invalid path`, and contacts no client; a `roots` callable returning a second directory allows a file there and is consulted on every `cast` (change the directory between two casts); `status()["file"]` is the basename of the path.
- `tests/test_default.py` (new, the shared fake `xbmc`/`xbmcaddon`/`xbmcgui`/`xbmcplugin`/`xbmcvfs` modules from `tests/fake_xbmc.py` installed in `sys.modules` before importing `default`, and `kodi.notify`/`kodi.settings`/`kodi.control_json_path`/`kodi.playing_target`/`kodi.stop_player`/`kodi.run_plugin` replaced through a helper that restores them in `addCleanup`) — listing items use `mode=cast&path=…` with the resolved path and the Stop item stays `mode=stop`; `mode=cast&path=…&title=…&start_time=2.5` calls `control.cast_path` with `(path, title, 2.5)` and notifies `Casting … to Salle de séjour`; a `ControlError` is notified and a real handle is still resolved; `handle=-1` never calls `setResolvedUrl`; `mode=cast-current` with no playing item notifies `Nothing is playing` and resolves a real handle (`handle >= 0` calls `setResolvedUrl`); `mode=cast-current` casts the playing path at its `start_time` and calls `stop_player` after success and not when the cast failed; an unparsable, negative or infinite `start_time` notifies, never calls `cast_path` and resolves a real handle; `mode=stop` still calls `stop_cast` and resolves a real handle.
- `tests/test_kodi.py` (new, the same fake `xbmc` harness as `tests/test_default.py`) — `_jsonrpc` returning `None` on an `error` reply and on output that does not parse; `video_sources` dropping `smb://`, `upnp://`, `plugin://` and relative sources; `playing_target` → `None` with no active player, the `hours*3600 + minutes*60 + seconds + milliseconds/1000.0` conversion, and the title falling back to the label; `cast_roots` deduplicating and handling a blank `library_dir`; `listitem_target` → `None` when `sys.listitem` is absent.
- `tests/test_context.py` (new, the same fake `xbmc` harness as `tests/test_default.py`, with `kodi.listitem_target`/`kodi.run_plugin`/`kodi.notify` replaced) — a `listitem_target` with a path and a title runs `control.cast_url(path, title)` through `kodi.run_plugin`; a target without a title still runs `control.cast_url(path)`; no listitem, and a target without a path, notify `No file to cast` and run nothing.
- `tests/test_cast_probe.py` — patch `cast_probe.Probe` with a recording stand-in, call `cast_probe.main(["host", "file.mp4", "--start-time", "20"])`, and assert the stand-in received `start_time=20` (the receiver-side `currentTime` effect stays with Manual Verification step 1).

## Manual Verification

Live checks run from Windows Python (`C:\Users\mades\scoop\apps\python\current\python.exe`) against the Streamer at `192.168.2.157`, because WSL2's NAT address is not reachable from the TV; fixtures in `C:\Users\mades\diop-fixtures`.

1. **Offset in `LOAD`** — `python tools/cast_probe.py 192.168.2.157 C:\Users\mades\diop-fixtures\diop-test.mp4 --start-time 20`: the TV starts ~20 s in and the `MEDIA_STATUS` `currentTime` is ≥ 20. Record the payload in `docs/cast-notes.md`. Not automated: needs the physical Streamer and an unmeasured receiver fact.
2. **Context menu** — with the add-on symlinked and a movie in a Kodi video source, open Video library, context-click the movie, pick "Play on the living-room TV": the TV plays it, `kodi.log` shows `diop: casting <name> to …`, and the item appears only on file items. `context.main()`'s two branches are automated in `tests/test_context.py`; Kodi's context menu wiring (`kodi.context.item`, `<visible>ListItem.IsFile</visible>`, the real `sys.listitem`) and the receiver can only be exercised in a live Kodi.
3. **`Player.Open` with the plugin URL** — `curl -s -X POST http://127.0.0.1:8080/jsonrpc -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","method":"Player.Open","params":{"item":{"file":"plugin://plugin.video.diop/?mode=cast&path=C%3A%5CUsers%5Cmades%5Cdiop-fixtures%5Cdiop-test.mp4"}},"id":1}'` (Kodi's web server enabled): the TV plays the file and the JSON-RPC reply carries no error. Not automated: needs a running Kodi with the plugin installed.
4. **`cast-current`** — play a film in Kodi, run `RunPlugin(plugin://plugin.video.diop/?mode=cast-current)` from the keymap / Yatse / JSON-RPC: the TV continues near Kodi's position and Kodi's player stops. Not automated: needs live playback on both ends.

## Open Questions

- None.
