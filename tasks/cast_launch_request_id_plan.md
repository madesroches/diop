# Cast LAUNCH requestId Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/16

## Overview

Casting from the add-on fails on the Google TV Streamer with "timed out waiting for the receiver to
launch CC1AD845". The Streamer silently ignores receiver-namespace requests that carry no
`requestId`, and `CastSession` sends `LAUNCH` through `CastClient.send()`, which never adds one.
Make the session and the probe send `LAUNCH` through `CastClient.request()`, report a
`LAUNCH_ERROR` reason instead of waiting out the timeout, and log unhandled receiver messages at
`info` so a failed cast leaves a trace without Kodi debug logging. Record the measured Streamer
behaviour in `docs/cast-notes.md`.

## Current State

- `plugin.video.diop/resources/lib/session.py:101-108` sets `launching`, calls
  `client.send(const.RECEIVER_ID, const.NS_RECEIVER, {"type": "LAUNCH", "appId":
  const.DEFAULT_MEDIA_RECEIVER})` (no `requestId`), then waits on `_receiver_status_event` for
  `const.RECEIVER_STATUS_TIMEOUT` (10 s).
- `plugin.video.diop/resources/lib/session.py:273-287` (`_handle_receiver_status`) records
  `sessionId`/`transportId` and sets `_receiver_status_event` when `RECEIVER_STATUS` names
  `CC1AD845`; a `RECEIVER_STATUS` without it is logged at `debug`.
- `plugin.video.diop/resources/lib/cast.py:113-147` (`request()`) adds a fresh positive
  `requestId`, waits for the reply carrying it, and returns that payload. `EXPECTED_REPLIES`
  (`cast.py:17-21`) has no `(NS_RECEIVER, "LAUNCH")` entry, so the reply type is unrestricted.
- `plugin.video.diop/resources/lib/cast.py:235-263` (`_dispatch`) passes `RECEIVER_STATUS` and
  `MEDIA_STATUS` to `on_status` and completes the matching pending request, so a
  `RECEIVER_STATUS` reply both sets `_receiver_status_event` and unblocks `request()`. Other
  messages (`LAUNCH_STATUS`, `MULTIZONE_STATUS`, `LAUNCH_ERROR` without a matching slot) are
  logged at `debug` (`cast.py:263`).
- `tools/cast_probe.py:122-125` sends `LAUNCH` the same requestId-less way and fails the same way.
- Measured on the Streamer: `LAUNCH` without `requestId` gets no reply for 20 s and launches
  nothing; with `requestId` it sends `LAUNCH_STATUS` after ~13 ms and `RECEIVER_STATUS` naming
  `CC1AD845` after ~2.63 s cold; `CONNECT` alone produces no unsolicited `RECEIVER_STATUS`.

## Design

### Session launch (`session.py`)

Replace the `send(LAUNCH)` plus separate wait with one launch attempt bounded by
`RECEIVER_STATUS_TIMEOUT`:

1. Record a launch deadline, then call
   `reply = client.request(const.RECEIVER_ID, const.NS_RECEIVER, {"type": "LAUNCH", "appId":
   const.DEFAULT_MEDIA_RECEIVER}, const.RECEIVER_STATUS_TIMEOUT)`.
2. If `reply` is a `LAUNCH_ERROR`, raise `CastError("LAUNCH failed: %s" % reason)` using
   `reply.get("reason") or "unknown error"` immediately, instead of waiting out the timeout. No
   automatic retry of `CANCELLED`.
3. Otherwise ignore the reply payload and wait on `_receiver_status_event` for the time remaining
   until the launch deadline. This covers both orderings: a `RECEIVER_STATUS` reply already went
   through `on_status` and set the event before `request()` returned, while an early
   `LAUNCH_STATUS` reply (or an unhandled one) leaves the event unset until `RECEIVER_STATUS`
   arrives. The timeout/abort/lost outcome handling stays as it is.
4. Keep `_run_start`'s existing `LOAD` step unchanged.

`CastClient` needs no protocol change: `request()` supplies the `requestId`; `RECEIVER_STATUS`
still reaches `on_status` through `_dispatch`; and the unrestricted `LAUNCH` reply lets the session
inspect `LAUNCH_ERROR` itself. In `_handle_receiver_status`, change the
`RECEIVER_STATUS without CC1AD845` log level from `debug` to `info`.

### Receiver message visibility (`cast.py`)

Change the unhandled-message log at `cast.py:263` from `debug` to `info` (message unchanged). That
makes `LAUNCH_STATUS`, `MULTIZONE_STATUS` and any unrecognised receiver message visible in
`kodi.log` after a failed cast without turning on Kodi debug logging. Successful launches gain the
same few info lines.

### Probe (`tools/cast_probe.py`)

Use the same `LAUNCH` flow as the session: `self.client.request(...,
const.RECEIVER_STATUS_TIMEOUT)`, raise `CastError("LAUNCH failed: %s" % reason)` on a
`LAUNCH_ERROR` reply, then wait on `self.receiver_status` for the remaining time. The probe's
existing `on_status` logging already prints `RECEIVER_STATUS without CC1AD845` and unhandled
messages.

## Implementation Steps

1. `plugin.video.diop/resources/lib/session.py`: replace the `LAUNCH` `send()` with the bounded
   `request()` flow described above, including `LAUNCH_ERROR` reason reporting and the remaining
   deadline wait; log `RECEIVER_STATUS without CC1AD845` at `info`.
2. `plugin.video.diop/resources/lib/cast.py`: log unhandled messages at `info`.
3. `tools/cast_probe.py`: send `LAUNCH` through `request()`, report `LAUNCH_ERROR` reasons, and
   wait on the receiver status event for the remaining timeout.
4. Tests: update `FakeCastClient` for `LAUNCH` through `request()` (record a synthetic
   `requestId` and timeout, emit/reply `RECEIVER_STATUS` naming `CC1AD845` by default, and allow a
   scripted `LAUNCH_ERROR`); add regression coverage for the launch contract, `LAUNCH_ERROR`
   reason reporting, and the new `info` logs; adapt existing launch/stop tests.
5. `docs/cast-notes.md`: add the requestId requirement, the measured launch timings
   (`LAUNCH_STATUS` ~13 ms, `RECEIVER_STATUS` ~2.63 s cold), the `LAUNCH_STATUS` and
   `MULTIZONE_STATUS` messages, and the absence of an unsolicited
   `RECEIVER_STATUS` after `CONNECT` alone.
6. Run `python3 -m unittest discover -s tests -v` from the repo root.

## Files to Modify

- `plugin.video.diop/resources/lib/session.py`
- `plugin.video.diop/resources/lib/cast.py`
- `tools/cast_probe.py`
- `tests/test_session.py`
- `tests/test_cast.py`
- `docs/cast-notes.md`

## Trade-offs

- **`request()` instead of adding a `requestId` by hand to `send()`**: `request()` already owns
  request-id allocation, pending slots and timeout handling, and routes the reply through
  `on_status`; no duplicate correlation logic in `session.py`.
- **No `EXPECTED_REPLIES` entry for `LAUNCH`**: the Streamer may answer with `LAUNCH_STATUS`
  before `RECEIVER_STATUS`, so restricting the reply type there would be wrong; the session checks
  for `LAUNCH_ERROR` explicitly.
- **Report `CANCELLED` instead of retrying once like pychromecast**: the issue asks for the reason
  to be reported; a retry adds state and a second launch attempt to the session for a case not
  observed on this device.
- **One launch deadline for both the request wait and the event wait**: keeps the total launch
  timeout at `RECEIVER_STATUS_TIMEOUT` even when `LAUNCH_STATUS` arrives first.
- **`info` for unhandled messages**: a failed cast leaves a trace without Kodi debug logging, at
  the cost of a few extra info lines during a normal launch (`LAUNCH_STATUS`, `MULTIZONE_STATUS`).

## Documentation

- `docs/cast-notes.md`: receiver namespace section — `LAUNCH` must carry `requestId`; `LAUNCH_ERROR`
  reason; `LAUNCH_STATUS` and `MULTIZONE_STATUS` messages; measured launch timings; no unsolicited
  `RECEIVER_STATUS` on `CONNECT` alone.

## Testing Strategy

Automated, run from the repo root with `python3 -m unittest discover -s tests -v`:

- `tests/test_session.py`, with `FakeCastClient` standing in for `CastClient`:
  - The session's `LAUNCH` goes through `request()` (not `send()`), carries a positive
    `requestId`, uses `const.RECEIVER_STATUS_TIMEOUT`, and a `RECEIVER_STATUS` reply naming
    `CC1AD845` completes the launch and records `sessionId`/`transportId` (pins the issue:
    requestId-less `LAUNCH` is what the Streamer ignores).
  - A `LAUNCH_ERROR` reply raises `CastError` carrying its `reason` promptly, leaves the session
    `failed`, closes the media server and client, and sends no receiver `STOP` when no session id
    was learned.
  - `RECEIVER_STATUS` without `CC1AD845` is logged at `info`.
  - Existing start/stop/abort tests continue to pass with `LAUNCH` moved to `request()`.
- `tests/test_cast.py`:
  - An unhandled receiver message (e.g. `LAUNCH_STATUS` or a `MULTIZONE_STATUS` payload) is logged
    at `info`; existing unhandled-message test asserts the level.
  - A `request()` for receiver `LAUNCH` carries a fresh `requestId` and completes from a
    `RECEIVER_STATUS` reply while `on_status` is also called (existing request-id test covers the
    generic path).
- Probe behavior is not unit-tested beyond sharing the client; its live check is manual.

## Manual Verification

1. **Probe end to end** on the home LAN:
   `python3 tools/cast_probe.py 192.168.2.157 /path/to/file.mp4`
   Expected: `receiver app sessionId=... transportId=...` within a few seconds, `LOAD acknowledged`,
   playback starts on the TV, Ctrl-C stops it. Not automated: requires the physical Google TV
   Streamer on the LAN.
2. **Add-on in Kodi** on the Windows library machine: copy/symlink the add-on, restart Kodi, pick
   a file in Video add-ons → Diop.
   Expected: "Casting ..." notification, the video plays on the TV, and `kodi.log` shows the
   receiver app line and no launch timeout; "Stop casting" stops the TV. Not automated: requires
   Kodi and the Streamer.

## Open Questions

None.

## Decisions

Implementation: a `LAUNCH` whose reply never arrives now fails with `request()`'s own timeout message (`timed out after 10.0s waiting for the LAUNCH reply`); `timed out waiting for the receiver to launch CC1AD845` is kept for a reply that arrives without a following `RECEIVER_STATUS`.
