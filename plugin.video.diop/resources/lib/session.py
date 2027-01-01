"""One cast from request to teardown: media server, Cast client, state machine."""

import json
import os
import shutil
import threading
import time

import const
import format
import library
import media_server
from cast import CastClient, CastError


def _silent(message, level="info"):
    pass


class CastSession:
    """Owns one cast: the LAN media server, the Cast connection and the receiver session."""

    def __init__(self, library_dir, device_host, bind_host="", log=None, client_factory=CastClient,
                 ffmpeg=const.DEFAULT_FFMPEG, prepare=None, roots=None):
        self.library_dir = library_dir
        self._roots = roots or (lambda: [library_dir] if library_dir else [])
        self.device_host = device_host
        self.bind_host = bind_host
        self._log_fn = log or _silent
        self._client_factory = client_factory
        self._ffmpeg = ffmpeg or const.DEFAULT_FFMPEG
        self._prepare = prepare or format.prepare

        self._lock = threading.Lock()
        self._resource_lock = threading.Lock()
        self._state = const.STATE_IDLE
        self._file = None
        self._client = None
        self._media_server = None
        self._temp_dir = None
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
        """Return the state and the file name of this session."""
        with self._lock:
            return {"state": self._state, "file": self._file}

    def start(self, path, title=None, start_time=0.0):
        """Cast path to the configured device; raise CastError when it fails or is aborted."""
        name = os.path.basename(path) if isinstance(path, str) and path else path
        try:
            resolved = library.resolve_path(self._roots(), path)
        except ValueError as error:
            self._log("diop: invalid path %r: %s" % (path, error), "error")
            self._set_state(const.STATE_FAILED)
            raise CastError("cannot cast %s: %s" % (name, error))
        with self._lock:
            self._file = name
        self._log("diop: casting %s to %s%s" % (name, self.device_host,
                                                ", resuming at %ss" % start_time
                                                if start_time > 0 else ""))
        self._set_state(const.STATE_CONNECTING)
        try:
            self._run_start(resolved, name, title, start_time)
        except CastError as error:
            self._handle_start_failure(str(error))
            raise
        except Exception as error:
            message = "%s: %s" % (type(error).__name__, error)
            self._handle_start_failure(message)
            raise CastError(message)

    def _run_start(self, path, name, title, start_time):
        try:
            prepared = self._prepare(path, ffmpeg=self._ffmpeg, log=self._log_fn,
                                     should_abort=self._abort_event.is_set)
        except format.FormatError as error:
            raise CastError(str(error))
        with self._resource_lock:
            self._temp_dir = prepared.temp_dir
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
            if send_receiver_stop:
                self._send_receiver_stop()
        finally:
            self._close_resources()
            self._log_timing()
            self._set_state(final_state)
            self._teardown_done.set()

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
            client, self._client = self._client, None
            temp_dir, self._temp_dir = self._temp_dir, None
        if server is not None:
            try:
                server.stop()
            except Exception as error:
                self._log("diop: media server stop failed: %s" % error, "debug")
        if client is not None:
            try:
                client.close()
            except Exception as error:
                self._log("diop: client close failed: %s" % error, "debug")
        if temp_dir is not None:
            try:
                shutil.rmtree(temp_dir)
            except Exception as error:
                self._log("diop: could not remove the remuxed file at %s: %s" % (temp_dir, error),
                          "debug")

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
        with self._lock:
            state = self._state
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
        if current_time > 0:
            self._record_progress()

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


class SessionManager:
    """Holds the single active cast session."""

    def __init__(self, library_dir, device_host, bind_host="", log=None, client_factory=CastClient,
                 ffmpeg=const.DEFAULT_FFMPEG, prepare=None, roots=None):
        self.library_dir = library_dir
        self.device_host = device_host
        self.bind_host = bind_host
        self._log_fn = log or _silent
        self._client_factory = client_factory
        self._ffmpeg = ffmpeg
        self._prepare = prepare
        self._roots = roots
        self._lock = threading.Lock()
        self._cast_lock = threading.Lock()
        self._active = None

    def cast(self, path, title=None, start_time=0.0):
        """Start a cast of path at start_time, stopping the active one first."""
        name = os.path.basename(path) if isinstance(path, str) and path else path
        with self._cast_lock:
            with self._lock:
                previous = self._active
            session = CastSession(self.library_dir, self.device_host, bind_host=self.bind_host,
                                  log=self._log_fn, client_factory=self._client_factory,
                                  ffmpeg=self._ffmpeg, prepare=self._prepare, roots=self._roots)
            with self._lock:
                self._active = session
            if previous is not None:
                try:
                    previous.stop()
                except Exception as error:
                    self._log_fn("diop: stopping the previous cast failed: %s" % error, "warning")
            try:
                session.start(path, title=title, start_time=start_time)
            except Exception as error:
                with self._lock:
                    if self._active is session:
                        self._active = None
                self._log_fn("diop: cast of %s failed: %s" % (name, error), "error")
                return {"ok": False, "error": str(error)}
            return {"ok": True}

    def stop(self):
        """Stop the active cast, if any; return {"ok": bool, "error"?: str}."""
        with self._lock:
            session = self._active
            self._active = None
        if session is None:
            return {"ok": True}
        try:
            session.stop()
        except Exception as error:
            self._log_fn("diop: stop failed: %s" % error, "error")
            return {"ok": False, "error": str(error)}
        return {"ok": True}

    def status(self):
        """Return the state and file of the active cast."""
        with self._lock:
            session = self._active
        if session is None:
            return {"state": const.STATE_IDLE, "file": None}
        return session.status()
