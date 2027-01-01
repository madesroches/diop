# Cast Transient IDLE Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/19

## Overview

Casting to the Google TV Streamer still ends ~80 ms after the receiver accepts `LOAD`. The
receiver's Default Media Receiver answers `LOAD` with a `MEDIA_STATUS` whose top-level
`playerState` is `IDLE` while `extendedStatus.playerState` is `LOADING` (no `idleReason`), and
`CastSession._handle_media_state` treats any `IDLE` as end-of-playback, so diop tears the session
down before the TV can fetch the file. Resolve the player state of a `MEDIA_STATUS` entry from
`extendedStatus` when the top-level `IDLE` contradicts it, and keep the cast alive.

## Current State

- `plugin.video.diop/resources/lib/session.py:312-339` (`_handle_media_state`): `player_state =
  status.get("playerState")`; any `"IDLE"` logs `diop: media idle reason=%s`, sets `_idle_event`,
  moves the session to `stopping` and runs `_teardown_async(IDLE, ..., send_receiver_stop=True)`.
  `extendedStatus` is never looked at.
- `plugin.video.diop/resources/lib/cast.py:221-263` (`_dispatch`): every `MEDIA_STATUS` reaches
  `on_status`, including the reply to `LOAD`, so the Streamer's `IDLE`-plus-`extendedStatus:
  LOADING` reply reaches `on_status` and drives the state machine in the reader thread before the
  `LOAD` `request()` returns. An empty `MEDIA_STATUS` (`status: []`, `requestId: 0`) carries no
  status entries and is already a no-op in `_handle_media_status`.
- `tools/cast_probe.py:73-103` (`Probe.on_status`) reads `status.get("playerState")` the same way
  and sets `self.idle` on any `IDLE`, so the probe exits the run loop and tears the cast down
  immediately too.
- `plugin.video.diop/resources/lib/const.py:72-75` already hosts a payload helper
  (`content_type_for`) shared by the add-on and the probe.
- Measured on the Streamer (issue #19, `docs/cast-notes.md`): the `LOAD` reply arrives ~450 ms
  after `LOAD` with `mediaSessionId 1`, `currentItemId 1`, `playerState "IDLE"`, `currentTime 0`,
  `media.contentId` = the LAN URL, no `idleReason`, and `extendedStatus {"playerState": "LOADING",
  "mediaSessionId": 1, ...}`; an empty `MEDIA_STATUS` (`status: []`, `requestId: 0`) precedes it
  ~100 ms earlier. Nothing in the sequence ever reaches `playing`/`buffering`.

## Design

### Effective player state (`const.py`)

Add one shared helper so the session and the probe apply the same rule:

```python
def effective_player_state(status):
    """Return the player state to act on for one MEDIA_STATUS entry.

    The Streamer's Default Media Receiver answers LOAD with a top-level playerState of
    IDLE while extendedStatus.playerState is LOADING (no idleReason). Trust the
    extendedStatus state in that contradiction, and only when no idleReason was given.
    """
    player_state = status.get("playerState")
    if player_state != "IDLE" or status.get("idleReason") is not None:
        return player_state
    extended = (status.get("extendedStatus") or {}).get("playerState")
    if extended and extended != "IDLE":
        return extended
    return player_state
```

The `IDLE` is terminal only when it carries an `idleReason`, or when `extendedStatus` is absent
or itself `IDLE` — so every existing end-of-playback path (`FINISHED`, `CANCELLED`, `ERROR`,
`INTERRUPTED`, and a bare `IDLE`) behaves exactly as today.

### Session (`session.py`)

In `_handle_media_state`:

1. Replace `player_state = status.get("playerState")` with
   `player_state = const.effective_player_state(status)`, keeping the raw
   `status.get("playerState")` as `reported_state` for the log line.
2. When the raw state is `"IDLE"` and the effective state is not, log one `info` line
   (`diop: ignoring media IDLE: extendedStatus playerState=%s`) and continue with the effective
   state: `LOADING` changes no state (the session stays `loading`, as the issue asks), while
   `BUFFERING`/`PLAYING`/`PAUSED` drive the existing state transitions and progress recording.
   `_idle_event` is not set for an ignored `IDLE`.
3. Everything else in the function (teardown, state mapping, `currentTime > 0` progress) is
   unchanged and now keyed off `player_state`.

No new timeout: a receiver stuck at `LOADING` keeps the session alive until the user stops it;
heartbeat/disconnect handling still ends it if the connection dies.

### Probe (`tools/cast_probe.py`)

Apply the same helper in `Probe.on_status`: `player_state = const.effective_player_state(status)`,
log the ignored-`IDLE` case, and only log `media idle reason=` / set `self.idle` for an effective
`IDLE`. The probe's timing capture (`PLAYING`, `currentTime > 0`) then works on the Streamer too,
which is what `docs/cast-notes.md`'s measurement sections are waiting for.

## Implementation Steps

1. `plugin.video.diop/resources/lib/const.py`: add `effective_player_state(status)`.
2. `plugin.video.diop/resources/lib/session.py`: use the helper in `_handle_media_state`, add the
   `info` log line for an ignored `IDLE`.
3. `tools/cast_probe.py`: use the helper in `Probe.on_status`, with the same log line.
4. `tests/test_session.py`: add the regression and rule tests listed in Testing Strategy.
5. `tests/test_cast_probe.py`: add the probe `on_status` tests listed in Testing Strategy.
6. `docs/cast-notes.md`: record the measured `LOAD` reply quirk and where diop resolves it.
7. Run `python3 -m unittest discover -s tests -v` from the repo root.
8. Cast a real video to the Streamer with the fixed code (Manual Verification) before calling the
   fix working.

## Files to Modify

- `plugin.video.diop/resources/lib/const.py`
- `plugin.video.diop/resources/lib/session.py`
- `tools/cast_probe.py`
- `tests/test_session.py`
- `tests/test_cast_probe.py`
- `docs/cast-notes.md`

## Trade-offs

- **Resolve from `extendedStatus` rather than ignore the whole status entry**: the same entry says
  the receiver is `LOADING` (or later `BUFFERING`/`PLAYING`), so acting on that state keeps the
  state machine honest (`loading` → `buffering` → `playing`) instead of freezing a stale state
  until the next unrelated status arrives.
- **`idleReason` wins when present**: an explicit end reason is the receiver's settled verdict and
  keeping today's teardown for it shrinks the set of payloads whose handling changes.
- **One helper in `const.py` instead of a private method in `session.py`**: the probe must apply
  the same rule or its measurements (`timing`, `idle`) stay wrong on the Streamer; `const.py`
  already hosts the shared `content_type_for` helper.
- **No load deadline**: a receiver that reports `IDLE` + `extendedStatus LOADING` forever leaves
  the session in `loading` until the user stops it. A timeout would need a duration that no
  measurement supports yet; the reported bug is the opposite (tearing down too early).

## Documentation

- `docs/cast-notes.md`: under the media namespace notes and in the "Measurements" placeholders,
  record the Streamer's `LOAD` reply (`MEDIA_STATUS` with top-level `playerState IDLE`,
  `extendedStatus.playerState LOADING`, no `idleReason`, ~450 ms after `LOAD`, preceded ~100 ms
  earlier by an empty `MEDIA_STATUS` with `requestId 0`), that `session.py` and
  `tools/cast_probe.py` resolve the player state through `const.effective_player_state()`, and the
  `load->playing` timing observed once playback starts.

## Testing Strategy

Automated, run from the repo root with `python3 -m unittest discover -s tests -v`:

- `tests/test_session.py`, `FakeCastClient` scripting the `(NS_MEDIA, LOAD)` reply:
  - **Regression test pinning issue #19**: the `LOAD` reply is the issue's payload verbatim
    (`mediaSessionId 1`, `playerState "IDLE"`, `currentTime 0`, `media` with the LAN URL, no
    `idleReason`, `extendedStatus {"playerState": "LOADING", "mediaSessionId": 1}`). Assert the
    session stays `loading` (`state_log == [connecting, launching, loading]`), no media `STOP` and
    no receiver `STOP` are sent, the client stays open, the media server port still accepts
    connections, no timing line is logged, and the ignored-`IDLE` line is logged at `info`. Then a
    `PLAYING` status with `currentTime 1.5` moves it to `playing` with the timing line, and a
    final `IDLE`/`FINISHED` still ends the cast with a receiver `STOP`.
  - `IDLE` with `extendedStatus.playerState "PLAYING"` (and `currentTime 2.0`) moves the session
    to `playing` and records progress.
  - `IDLE` with `extendedStatus {"playerState": "IDLE"}` and no `idleReason` still tears down
    (guards against ignoring a real end).
  - `IDLE` with `idleReason "FINISHED"` and a stale `extendedStatus.playerState "PLAYING"` still
    tears down.
  - An ignored `IDLE` does not set the stop-wait idle event: the regression test asserts
    `session._idle_event.is_set() is False` after the ignored `IDLE`, and a `session.stop()` after
    an ignored `IDLE` still sends media `STOP` then receiver `STOP` and ends `idle`, asserted
    explicitly in a second session in that same test.
  - Existing start/stop/abort tests continue to pass unchanged.
- `tests/test_cast_probe.py`: builds `Probe("192.168.2.157", "Big.Eyes.2014.mp4")` and calls
  `on_status` with the issue's `IDLE` + `extendedStatus LOADING` entry, asserting `probe.idle` stays
  clear, and with a terminal `IDLE`/`idleReason "FINISHED"` entry, asserting `probe.idle` is set.

## Manual Verification

The user requires an actual cast to the Streamer before this is called working; the sequence below
is run from WSL on the Windows box, where `192.168.2.157` is reachable and the library is at
`/mnt/g/Films`.

1. **Live cast through the fixed session** — a throwaway script in the scratch root that builds
   `CastSession("/mnt/g/Films", "192.168.2.157", log=print)`, calls `start("Big.Eyes.2014.mp4")`,
   logs `session.status()` for ~30 s, then `stop()`. Expected: `connecting -> launching -> loading
   -> buffering -> playing`, the `ignoring media IDLE: extendedStatus playerState=LOADING` line,
   a `timing load->playing=<ms>` line, the film actually appearing on the TV, and no `stopping`
   right after `LOAD`. Not automated: needs the physical Streamer and the film file.
2. **Probe end to end** — `python3 tools/cast_probe.py 192.168.2.157 /mnt/g/Films/Big.Eyes.2014.mp4`.
   Expected: `LOAD acknowledged` and playback on the TV until Ctrl-C. Not automated: same device
   requirement.
3. **Kodi add-on** — copy the updated `plugin.video.diop` into
   `/mnt/c/Users/mades/AppData/Roaming/Kodi/addons/`, restart Kodi, cast the film from Video
   add-ons → Diop. Expected: playback on the TV and `kodi.log` showing the `ignoring media IDLE`
   line plus a `load->playing` timing line. Not automated: requires the Kodi GUI.

If step 1 still ends without playback, the cast log shows where it stopped (no further
`MEDIA_STATUS` after the `LOAD` reply means the receiver never fetched the file, which the
`diop: media <client> - "GET ..."` debug lines confirm with Kodi debug logging on).

## Open Questions

- Should a session that only ever receives `IDLE` + `extendedStatus LOADING` eventually time out
  instead of staying `loading` until the user stops it?
