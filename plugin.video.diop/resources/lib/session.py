"""One cast from request to teardown: media server, Cast client, state machine."""

import json
import threading
import time

import const
import format
import library
import media_server
from cast import CastClient, CastError
from stub import SilenceStub


def _silent(message, level="info"):
    pass


def _reported_duration(status):
    """Return a MEDIA_STATUS entry's media.duration as a float, or None when it has none."""
    media = status.get("media")
    if not isinstance(media, dict):
        return None
    value = media.get("duration")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if value > 0 else None


class CastSession:
    """Owns one cast: the LAN media server, the Cast connection and the receiver session."""

    def __init__(self, library_dir, device_host, bind_host="", log=None, client_factory=CastClient,
                 ffmpeg=const.DEFAULT_FFMPEG, prepare=None, roots=None, kodi_player=None):
        self.library_dir = library_dir
        self._roots = roots or (lambda: [library_dir] if library_dir else [])
        self.device_host = device_host
        self.bind_host = bind_host
        self._log_fn = log or _silent
        self._client_factory = client_factory
        self._ffmpeg = ffmpeg or const.DEFAULT_FFMPEG
        self._prepare = prepare or format.prepare
        self._kodi_player = kodi_player

        self._lock = threading.Lock()
        self._resource_lock = threading.Lock()
        self._state = const.STATE_IDLE
        self._file = None
        self._path = None
        self._current_time = 0
        self._duration = None
        self._client = None
        self._media_server = None
        self._stub_server = None
        self._stub_url = None
        self._cast_paused = False
        self._mirror_lock = threading.Lock()
        self._transport_id = None
        self._session_id = None
        self._media_session_id = None

        self._t_load_sent = None
        self._t_playing = None
        self._t_progress = None
        self._timing_lock = threading.Lock()
        self._timing_logged = False

        self._abort_event = threading.Event()
        self._receiver_status_event = threading.Event()
        self._idle_event = threading.Event()
        self._connection_lost = False

        self._teardown_lock = threading.Lock()
        self._teardown_started = False
        self._teardown_done = threading.Event()

    def _log(self, message, level="info"):
        self._log_fn(message, level)

    def status(self):
        """Return the state, file name, real path and the receiver's last position and duration."""
        with self._lock:
            return {"state": self._state, "file": self._file, "path": self._path,
                    "current_time": self._current_time, "duration": self._duration}

    def start(self, path, title=None, start_time=0.0, duration=None, prepared=None, stub=True):
        """Cast path to the configured device; return the stub info or raise CastError.

        prepared is a format.Prepared the caller already classified (the renderer classifies in
        its own Play so the two verdicts cannot disagree); stub=False starts no stub server.
        """
        name = library.display_name(path)
        try:
            resolved = library.resolve_path(self._roots(), path)
        except ValueError as error:
            self._log("diop: invalid path %r: %s" % (path, error), "error")
            self._set_state(const.STATE_FAILED)
            raise CastError("cannot cast %s: %s" % (name, error))
        with self._lock:
            self._file = name
            self._path = resolved
        self._log("diop: casting %s to %s%s" % (name, self.device_host,
                                                ", resuming at %ss" % start_time
                                                if start_time > 0 else ""))
        self._set_state(const.STATE_CONNECTING)
        try:
            result = self._run_start(resolved, name, title, start_time, duration,
                                     prepared=prepared, stub=stub)
        except CastError as error:
            self._handle_start_failure(str(error))
            raise
        except Exception as error:
            message = "%s: %s" % (type(error).__name__, error)
            self._handle_start_failure(message)
            raise CastError(message)
        return result

    def _run_start(self, path, name, title, start_time, duration, prepared=None, stub=True):
        if prepared is None:
            try:
                prepared = self._prepare(path, ffmpeg=self._ffmpeg, log=self._log_fn)
            except format.FormatError as error:
                raise CastError(str(error))
        self._check_abort()
        content_type = prepared.content_type
        lan_ip = media_server.resolve_lan_ip(self.bind_host, self.device_host)
        server = media_server.MediaServer(prepared.path, lan_ip,
                                          content_type=content_type, log=self._log_fn)
        with self._resource_lock:
            self._media_server = server
        server.start()
        content_id = "http://%s:%d%s" % (lan_ip, server.port, server.url_path)
        self._log("diop: serving %s at %s" % (name, content_id))

        # The stub's duration comes from ffprobe first, the caller's listitem second: without
        # either the cast keeps no Kodi player.
        known_duration = prepared.duration if prepared.duration is not None else duration
        if stub and known_duration is not None:
            stub_server = media_server.MediaServer(SilenceStub(known_duration, log=self._log_fn),
                                                   "127.0.0.1", log=self._log_fn)
            with self._resource_lock:
                self._stub_server = stub_server
            stub_server.start()
            stub_url = "http://127.0.0.1:%d%s" % (stub_server.port, stub_server.url_path)
            with self._lock:
                self._stub_url = stub_url
            self._log("diop: serving the stub for %s at %s (%.1fs)"
                      % (name, stub_url, known_duration))
        elif stub:
            self._log("diop: no stub player for %s: its duration is unknown" % name)

        self._check_abort()
        client = self._client_factory(self.device_host, on_status=self._on_status,
                                      on_disconnect=self._on_disconnect, log=self._log_fn)
        with self._resource_lock:
            self._client = client
        client.connect()
        self._check_abort()
        client.send(const.RECEIVER_ID, const.NS_CONNECTION, dict(const.CONNECT_PAYLOAD))

        self._set_state(const.STATE_LAUNCHING)
        # One deadline for both waits: the reply may be a LAUNCH_STATUS that leaves the
        # receiver status event unset until the RECEIVER_STATUS arrives.
        launch_deadline = time.monotonic() + const.RECEIVER_STATUS_TIMEOUT
        reply = client.request(const.RECEIVER_ID, const.NS_RECEIVER,
                               {"type": "LAUNCH", "appId": const.DEFAULT_MEDIA_RECEIVER},
                               const.RECEIVER_STATUS_TIMEOUT)
        if reply.get("type") == "LAUNCH_ERROR":
            raise CastError("LAUNCH failed: %s" % (reply.get("reason") or "unknown error"))
        if self._receiver_status_event.is_set():
            outcome = "ok"
        else:
            outcome = self._wait(self._receiver_status_event,
                                 max(0.0, launch_deadline - time.monotonic()))
        if outcome == "abort":
            raise CastError("cast aborted")
        if outcome == "lost":
            raise CastError("connection lost while launching the receiver")
        if outcome == "timeout":
            raise CastError("timed out waiting for the receiver to launch %s" % const.DEFAULT_MEDIA_RECEIVER)

        transport_id = self._transport_id
        self._check_abort()
        client.send(transport_id, const.NS_CONNECTION, dict(const.CONNECT_PAYLOAD))
        self._set_state(const.STATE_LOADING)
        self._t_load_sent = time.monotonic()
        reply = client.request(transport_id, const.NS_MEDIA, {
            "type": "LOAD",
            "media": {
                "contentId": content_id,
                "contentType": content_type,
                "streamType": "BUFFERED",
                "metadata": {"metadataType": 0, "title": title or name},
            },
            "autoplay": True,
            "currentTime": start_time,
        }, const.MEDIA_STATUS_TIMEOUT)
        media_session_id = None
        for status in (reply.get("status") or []):
            if status.get("mediaSessionId") is not None:
                media_session_id = status["mediaSessionId"]
                break
        if media_session_id is None:
            raise CastError("LOAD reply carried no mediaSessionId: %s" % json.dumps(reply))
        self._media_session_id = media_session_id
        self._log("diop: cast loaded mediaSessionId=%s" % media_session_id)
        self._check_abort()
        return {"stub_url": self._stub_url, "duration": known_duration}

    def _handle_start_failure(self, message):
        if self._abort_event.is_set():
            self._log("diop: cast aborted: %s" % message, "info")
            self._teardown(const.STATE_IDLE, "aborted", send_receiver_stop=True)
        else:
            self._log("diop: cast failed: %s" % message, "error")
            self._teardown(const.STATE_FAILED, message, send_receiver_stop=True)
        self._teardown_done.wait(const.RECEIVER_STOP_TIMEOUT + 1.0)
        self._close_resources()

    def stop(self):
        """Stop the cast: media STOP, best-effort IDLE wait, receiver STOP, close everything."""
        self._abort_event.set()
        with self._lock:
            state = self._state
        if state not in (const.STATE_IDLE, const.STATE_FAILED, const.STATE_STOPPING):
            self._set_state(const.STATE_STOPPING)
        deadline = time.monotonic() + const.STOP_TIMEOUT
        if self._media_session_id is not None and self._client is not None and not self._teardown_started:
            try:
                self._client.request(self._transport_id, const.NS_MEDIA,
                                     {"type": "STOP", "mediaSessionId": self._media_session_id},
                                     max(0.1, deadline - time.monotonic()))
            except Exception as error:
                self._log("diop: media STOP failed: %s" % error, "debug")
            remaining = deadline - time.monotonic()
            if not self._idle_event.is_set() and remaining > 0:
                self._idle_event.wait(remaining)
        self._teardown(const.STATE_IDLE, "stop", send_receiver_stop=True)
        self._teardown_done.wait(const.STOP_TIMEOUT)
        self._close_resources()

    def _check_abort(self):
        if self._abort_event.is_set():
            raise CastError("cast aborted")

    def aborted(self):
        """True when this session was stopped or superseded before it finished starting."""
        return self._abort_event.is_set()

    def _wait(self, event, timeout):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout"
            if event.wait(min(0.1, remaining)):
                return "ok"
            if self._abort_event.is_set():
                return "abort"
            with self._lock:
                lost = self._connection_lost
            if lost:
                return "lost"

    def _set_state(self, state):
        with self._lock:
            previous = self._state
            self._state = state
        if previous != state:
            self._log("diop: state %s -> %s" % (previous, state))

    # Teardown -----------------------------------------------------------------

    def _begin_teardown(self):
        with self._teardown_lock:
            if self._teardown_started:
                return False
            self._teardown_started = True
            return True

    def _teardown(self, final_state, reason, send_receiver_stop=False):
        if not self._begin_teardown():
            return False
        self._do_teardown(final_state, reason, send_receiver_stop)
        return True

    def _teardown_async(self, final_state, reason, send_receiver_stop):
        if not self._begin_teardown():
            return
        threading.Thread(target=self._do_teardown, args=(final_state, reason, send_receiver_stop),
                         name="diop-teardown", daemon=True).start()

    def _do_teardown(self, final_state, reason, send_receiver_stop):
        try:
            self._log("diop: teardown (%s)" % reason, "debug")
            with self._lock:
                self._cast_paused = False
            self._stop_kodi_stub()
            if send_receiver_stop:
                self._send_receiver_stop()
        finally:
            self._close_resources()
            self._log_timing()
            self._set_state(final_state)
            self._teardown_done.set()

    def _stop_kodi_stub(self):
        """Stop Kodi's stub player, if there is one, and forget its URL so late events are ignored."""
        with self._lock:
            stub_url, self._stub_url = self._stub_url, None
        if stub_url is None:
            return
        player = self._kodi_player
        stop = getattr(player, "stop", None) if player is not None else None
        if stop is None:
            return
        try:
            stop(stub_url)
        except Exception as error:
            self._log("diop: kodi stop failed: %s" % error, "warning")

    def _send_receiver_stop(self):
        client = self._client
        session_id = self._session_id
        if client is None or not session_id:
            return
        try:
            client.request(const.RECEIVER_ID, const.NS_RECEIVER,
                           {"type": "STOP", "sessionId": session_id}, const.RECEIVER_STOP_TIMEOUT)
        except Exception as error:
            self._log("diop: receiver STOP failed: %s" % error, "debug")

    def _close_resources(self):
        with self._resource_lock:
            server, self._media_server = self._media_server, None
            stub_server, self._stub_server = self._stub_server, None
            client, self._client = self._client, None
        if server is not None:
            try:
                server.stop()
            except Exception as error:
                self._log("diop: media server stop failed: %s" % error, "debug")
        if stub_server is not None:
            try:
                stub_server.stop()
            except Exception as error:
                self._log("diop: stub server stop failed: %s" % error, "debug")
        if client is not None:
            try:
                client.close()
            except Exception as error:
                self._log("diop: client close failed: %s" % error, "debug")

    # Client callbacks ---------------------------------------------------------

    def _on_status(self, payload):
        kind = payload.get("type")
        if kind == "RECEIVER_STATUS":
            self._handle_receiver_status(payload)
        elif kind == "MEDIA_STATUS":
            self._handle_media_status(payload)

    def _on_disconnect(self, reason):
        with self._lock:
            state = self._state
            self._connection_lost = True
        if self._teardown_started or state in (const.STATE_IDLE, const.STATE_STOPPING, const.STATE_FAILED):
            self._log("diop: connection closed (%s)" % reason, "debug")
            return
        self._log("diop: cast connection lost: %s" % reason, "error")
        self._teardown_async(const.STATE_FAILED, "disconnect: %s" % reason, send_receiver_stop=False)

    def _handle_receiver_status(self, payload):
        status = payload.get("status") or {}
        applications = status.get("applications") or []
        for app in applications:
            if app.get("appId") == const.DEFAULT_MEDIA_RECEIVER:
                self._transport_id = app.get("transportId")
                self._session_id = app.get("sessionId")
                self._log("diop: receiver app %s sessionId=%s transportId=%s"
                          % (app.get("appId"), self._session_id, self._transport_id))
                self._receiver_status_event.set()
                return
        message = "diop: RECEIVER_STATUS without %s: %s" % (const.DEFAULT_MEDIA_RECEIVER,
                                                           json.dumps(payload))
        if not applications and self._teardown_started:
            # A successful receiver STOP is answered by exactly this reply (no applications),
            # so it is expected during teardown and not a missing-app failure.
            self._log(message, "debug")
            return
        self._log(message, "info")

    def _handle_media_status(self, payload):
        elapsed = ""
        if self._t_load_sent is not None:
            elapsed = " +%dms" % int((time.monotonic() - self._t_load_sent) * 1000)
        self._log("diop: MEDIA_STATUS%s %s" % (elapsed, json.dumps(payload)))
        for status in (payload.get("status") or []):
            self._handle_media_state(status)

    def _handle_media_state(self, status):
        media_session_id = status.get("mediaSessionId")
        if media_session_id is not None and self._media_session_id is None:
            self._media_session_id = media_session_id
        reported_state = status.get("playerState")
        player_state = const.effective_player_state(status)
        current_time = status.get("currentTime") or 0
        duration = _reported_duration(status)
        with self._lock:
            state = self._state
            self._current_time = current_time
            if duration is not None:
                self._duration = duration
        if player_state != reported_state:
            self._log("diop: ignoring media IDLE: extendedStatus playerState=%s" % player_state)
        if player_state == "IDLE":
            reason = status.get("idleReason")
            self._idle_event.set()
            self._log("diop: media idle reason=%s" % reason)
            if state == const.STATE_STOPPING or self._teardown_started:
                return
            self._set_state(const.STATE_STOPPING)
            self._teardown_async(const.STATE_IDLE, "idle %s" % reason, send_receiver_stop=True)
            return
        if self._teardown_started or state in (const.STATE_IDLE, const.STATE_STOPPING, const.STATE_FAILED):
            return
        if player_state == "PLAYING":
            self._record_playing()
            self._set_state(const.STATE_PLAYING)
        elif player_state == "BUFFERING":
            self._set_state(const.STATE_BUFFERING)
        elif player_state == "PAUSED":
            self._set_state(const.STATE_PAUSED)
        self._mirror_cast_state(player_state)
        if current_time > 0:
            self._record_progress()

    # Kodi mirror ---------------------------------------------------------------

    def _mirror_cast_state(self, player_state):
        """Mirror a Cast pause or resume onto Kodi's stub player."""
        if player_state not in ("PAUSED", "PLAYING"):
            # BUFFERING/LOADING leave the paused flag alone: PAUSED -> BUFFERING -> PLAYING
            # still resumes Kodi.
            return
        paused = player_state == "PAUSED"
        with self._lock:
            was_paused, self._cast_paused = self._cast_paused, paused
            stub_url = self._stub_url
        if stub_url is None or was_paused == paused:
            return
        self._run_kodi_command("pause" if paused else "resume", stub_url)

    def _run_kodi_command(self, kind, stub_url):
        """Call one kodi_player method off the reader thread, under the mirror lock."""
        player = self._kodi_player
        method = getattr(player, kind, None) if player is not None else None
        if method is None:
            return

        def run():
            with self._mirror_lock:
                try:
                    method(stub_url)
                except Exception as error:
                    self._log("diop: kodi %s failed: %s" % (kind, error), "warning")

        threading.Thread(target=run, name="diop-kodi-ctl", daemon=True).start()

    def kodi_event(self, kind, url):
        """Mirror a Kodi player event about the stub onto the Cast session."""
        with self._lock:
            stub_url = self._stub_url
            state = self._state
            cast_paused = self._cast_paused
        if stub_url is None or url != stub_url or self._teardown_started:
            return
        if kind in ("stopped", "ended"):
            if state in (const.STATE_IDLE, const.STATE_STOPPING, const.STATE_FAILED):
                return
            self._log("diop: stub %s, stopping the cast" % kind)
            self._set_state(const.STATE_STOPPING)
            self._teardown_async(const.STATE_IDLE, "stub %s" % kind, send_receiver_stop=True)
            return
        if kind in ("started", "resumed"):
            if cast_paused:
                self._send_media_command("PLAY")
        elif kind == "paused":
            if not cast_paused:
                self._send_media_command("PAUSE")

    def _send_media_command(self, kind):
        """Send one media transport request off the Kodi thread, under the mirror lock."""
        if self._client is None or not self._transport_id or self._media_session_id is None:
            return

        def send():
            try:
                self._transport_request(kind)
            except Exception as error:
                self._log("diop: media %s failed: %s" % (kind, error), "warning")

        threading.Thread(target=send, name="diop-cast-ctl", daemon=True).start()

    # Transport surface (the UPnP renderer's player face) ------------------------

    def pause(self):
        """Pause the active cast; raise CastError when there is no media session."""
        self._transport_request("PAUSE")

    def resume(self):
        """Resume the active cast; raise CastError when there is no media session."""
        self._transport_request("PLAY")

    def seek(self, seconds):
        """Seek the active cast to seconds; raise CastError when there is no media session."""
        self._transport_request("SEEK", currentTime=float(seconds))

    def _transport_request(self, kind, **extra):
        """Send one media transport request under the mirror lock, or raise CastError."""
        client = self._client
        transport_id = self._transport_id
        media_session_id = self._media_session_id
        if client is None or not transport_id or media_session_id is None:
            raise CastError("%s failed: there is no media session" % kind)
        payload = {"type": kind, "mediaSessionId": media_session_id}
        payload.update(extra)
        with self._mirror_lock:
            client.request(transport_id, const.NS_MEDIA, payload, const.MEDIA_COMMAND_TIMEOUT)

    # Timing -------------------------------------------------------------------

    def _record_playing(self):
        with self._timing_lock:
            if self._t_playing is None:
                self._t_playing = time.monotonic()
        self._maybe_log_timing()

    def _record_progress(self):
        with self._timing_lock:
            if self._t_progress is None:
                self._t_progress = time.monotonic()
        self._maybe_log_timing()

    def _timing_message(self):
        base = self._t_load_sent

        def fmt(stamp):
            if stamp is None or base is None:
                return "none"
            return "%dms" % int((stamp - base) * 1000)

        return "diop: timing load->playing=%s currentTime>0=%s" % (fmt(self._t_playing), fmt(self._t_progress))

    def _maybe_log_timing(self):
        with self._timing_lock:
            if self._timing_logged or self._t_playing is None or self._t_progress is None:
                return
            if self._t_load_sent is None:
                return
            self._timing_logged = True
            message = self._timing_message()
        self._log(message)

    def _log_timing(self):
        with self._timing_lock:
            if self._timing_logged:
                return
            self._timing_logged = True
            message = self._timing_message()
        self._log(message)


class _CastAttempt:
    """One cast call in flight: its session, identity, reply and done event."""

    def __init__(self, session, identity):
        self.session = session
        self.identity = identity          # (path, start_time)
        self.done = threading.Event()
        self.result = None                # set under SessionManager._lock


class SessionManager:
    """Holds the single active cast: a duplicate coalesces into it, another file replaces it."""

    def __init__(self, library_dir, device_host, bind_host="", log=None, client_factory=CastClient,
                 ffmpeg=const.DEFAULT_FFMPEG, prepare=None, roots=None, kodi_player=None):
        self.library_dir = library_dir
        self.device_host = device_host
        self.bind_host = bind_host
        self._log_fn = log or _silent
        self._client_factory = client_factory
        self._ffmpeg = ffmpeg
        self._prepare = prepare
        self._roots = roots
        self._kodi_player = kodi_player
        self._lock = threading.Lock()
        self._active = None

    def cast(self, path, title=None, start_time=0.0, duration=None, prepared=None, stub=True):
        """Cast path at start_time, coalescing a duplicate or replacing the active cast."""
        name = library.display_name(path)
        identity = (path, start_time)
        with self._lock:
            active = self._active
            previous = None
            duplicate = None
            if active is not None and active.identity == identity and self._ongoing(active):
                duplicate = active
            else:
                previous = active
                session = CastSession(self.library_dir, self.device_host,
                                      bind_host=self.bind_host, log=self._log_fn,
                                      client_factory=self._client_factory, ffmpeg=self._ffmpeg,
                                      prepare=self._prepare, roots=self._roots,
                                      kodi_player=self._kodi_player)
                attempt = _CastAttempt(session, identity)
                self._active = attempt
        if duplicate is not None:
            self._log_fn("diop: duplicate cast of %s coalesced" % name, "info")
            return self._join(duplicate)
        if previous is not None:
            self._log_fn("diop: replacing the active cast with %s" % name, "info")
            try:
                previous.session.stop()
            except Exception as error:
                self._log_fn("diop: stopping the previous cast failed: %s" % error, "warning")
        return self._run_attempt(attempt, name, path, title, start_time, duration,
                                 prepared=prepared, stub=stub)

    def _ongoing(self, attempt):
        """True while attempt is starting or its session is not finished (caller holds _lock)."""
        if attempt.result is None:
            return True
        state = attempt.session.status().get("state")
        return state not in (const.STATE_IDLE, const.STATE_FAILED, const.STATE_STOPPING)

    def _join(self, attempt):
        """Wait for attempt and return its outcome; a success carries no stub_url."""
        attempt.done.wait()
        with self._lock:
            result = attempt.result
        if isinstance(result, dict) and not result.get("ok"):
            return dict(result)
        return {"ok": True}

    def _run_attempt(self, attempt, name, path, title, start_time, duration, prepared=None,
                     stub=True):
        error_message = None
        outcome = None
        try:
            outcome = attempt.session.start(path, title=title, start_time=start_time,
                                            duration=duration, prepared=prepared, stub=stub)
        except Exception as error:
            error_message = str(error)
        if error_message is None:
            outcome = outcome if isinstance(outcome, dict) else {}
            with self._lock:
                if self._active is not attempt:
                    # Superseded or stopped while finishing: its servers are already closed.
                    attempt.result = {"ok": False, "error": "cast aborted"}
                else:
                    attempt.result = {"ok": True, "stub_url": outcome.get("stub_url"),
                                      "duration": outcome.get("duration")}
                attempt.done.set()
            return dict(attempt.result)
        if attempt.session.aborted():
            self._log_fn("diop: cast of %s aborted: %s" % (name, error_message), "info")
        else:
            self._log_fn("diop: cast of %s failed: %s" % (name, error_message), "error")
        with self._lock:
            attempt.result = {"ok": False, "error": error_message}
            if self._active is attempt:
                self._active = None
            attempt.done.set()
        return {"ok": False, "error": error_message}

    def kodi_event(self, kind, url):
        """Forward a Kodi player event to the active cast session."""
        session = self._active_session()
        if session is not None:
            session.kodi_event(kind, url)

    def stop(self):
        """Stop the active cast, if any; return {"ok": bool, "error"?: str}."""
        with self._lock:
            attempt = self._active
            self._active = None
        session = attempt.session if attempt is not None else None
        if session is None:
            return {"ok": True}
        try:
            session.stop()
        except Exception as error:
            self._log_fn("diop: stop failed: %s" % error, "error")
            return {"ok": False, "error": str(error)}
        return {"ok": True}

    def pause(self):
        """Pause the active cast, if any; return {"ok": bool, "error"?: str}."""
        return self._transport("pause")

    def resume(self):
        """Resume the active cast, if any; return {"ok": bool, "error"?: str}."""
        return self._transport("resume")

    def seek(self, seconds):
        """Seek the active cast to seconds; return {"ok": bool, "error"?: str}."""
        return self._transport("seek", seconds)

    def _transport(self, method, *args):
        """Forward one transport call to the active session, turning a failure into a reply."""
        session = self._active_session()
        if session is None:
            return {"ok": False, "error": "there is no active cast"}
        try:
            getattr(session, method)(*args)
        except Exception as error:
            self._log_fn("diop: %s failed: %s" % (method, error), "error")
            return {"ok": False, "error": str(error)}
        return {"ok": True}

    def status(self):
        """Return the state, file, path, position and duration of the active cast."""
        session = self._active_session()
        if session is None:
            return {"state": const.STATE_IDLE, "file": None, "path": None, "current_time": 0,
                    "duration": None}
        return session.status()

    def _active_session(self):
        with self._lock:
            attempt = self._active
        return attempt.session if attempt is not None else None
