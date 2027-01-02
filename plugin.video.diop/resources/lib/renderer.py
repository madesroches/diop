"""A minimal UPnP MediaRenderer that drives the Cast session: AVTransport, GENA and HTTP."""

import base64
import binascii
import http.client
import math
import os
import queue
import re
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ElementTree
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import const
import format
import library
import upnp

# What GetCurrentTransportActions answers with.
TRANSPORT_ACTIONS = "Play,Pause,Stop,Seek"

# The UPnP states the renderer reports (CurrentTransportState).
NO_MEDIA_PRESENT = "NO_MEDIA_PRESENT"
STOPPED = "STOPPED"
TRANSITIONING = "TRANSITIONING"
PLAYING = "PLAYING"
PAUSED_PLAYBACK = "PAUSED_PLAYBACK"

_TIME_TARGET = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2})(?:\.(\d+))?$")
_GENA_TIMEOUT = 5.0


def _silent(message, level="info"):
    pass


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def format_time(seconds):
    """Return seconds as H:MM:SS; a missing, negative or NaN duration is 0:00:00."""
    value = 0
    if not isinstance(seconds, bool) and isinstance(seconds, (int, float)):
        if math.isfinite(seconds) and seconds > 0:
            value = int(seconds)
    return "%d:%02d:%02d" % (value // 3600, (value % 3600) // 60, value % 60)


def parse_time_target(text):
    """Return a Seek target as seconds: H:MM:SS(.fff) or plain seconds, else None."""
    if text is None:
        return None
    value = str(text).strip()
    if not value:
        return None
    match = _TIME_TARGET.match(value)
    if match is not None:
        hours, minutes, seconds, fraction = match.groups()
        if int(minutes) > 59 or int(seconds) > 59:
            return None
        total = float(int(hours) * 3600 + int(minutes) * 60 + int(seconds))
        if fraction:
            total += float("0." + fraction)
        return total
    try:
        seconds = float(value)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _parse_bool(value):
    """Return True/False for a UPnP boolean value, or None when it is neither."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("1", "true", "yes"):
        return True
    if text in ("0", "false", "no"):
        return False
    return None


def _reported_time(status):
    """Return the session's reported current_time in seconds, 0.0 when it reported none."""
    reported = status.get("current_time")
    if isinstance(reported, bool) or not isinstance(reported, (int, float)):
        return 0.0
    return float(reported)


def _decode_item_id(item_id):
    """Return the local path a DIDL <item id> encodes (base64), or None."""
    if not isinstance(item_id, str) or not item_id:
        return None
    try:
        return base64.b64decode(item_id, validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


def parse_didl(metadata):
    """Return (path, title) from a DIDL-Lite document: its item id decoded and its dc:title."""
    if not metadata:
        return None, None
    try:
        root = ElementTree.fromstring(metadata)
    except ElementTree.ParseError:
        return None, None
    for element in root.iter():
        if _local_name(element.tag) != "item":
            continue
        path = _decode_item_id(element.get("id"))
        title = None
        for child in element:
            if _local_name(child.tag) == "title" and child.text:
                title = child.text.strip() or None
                break
        return path, title
    return None, None


def uri_basename(uri):
    """Return the percent-decoded last path segment of a CurrentURI, or None.

    Only an http(s) URI or a plain path names a file Kodi's UPnP server serves; any other
    scheme (escape://, file://, ...) names no library file and is refused.
    """
    if not isinstance(uri, str) or not uri:
        return None
    parsed = urllib.parse.urlsplit(uri)
    if parsed.scheme and parsed.scheme.lower() not in ("http", "https"):
        return None
    path = parsed.path or uri
    name = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1])
    return name or None


def _error_text(result):
    """Return the error message of a manager reply, or None."""
    if isinstance(result, dict):
        message = result.get("error")
        if isinstance(message, str) and message:
            return message
    return None


class _Subscriber:
    """One GENA subscription: its SID, service, callback URL, next SEQ, queue and expiry."""

    def __init__(self, sid, service, callback, expires):
        self.sid = sid
        self.service = service
        self.callback = callback
        self.expires = expires
        self.next_seq = 0
        self.events = queue.Queue()


class MediaRenderer:
    """The renderer itself: AVTransport state, SOAP actions, GENA subscribers, watch thread."""

    _HANDLERS = {
        ("AVTransport", "GetTransportInfo"): "_get_transport_info",
        ("AVTransport", "GetPositionInfo"): "_get_position_info",
        ("AVTransport", "GetMediaInfo"): "_get_media_info",
        ("AVTransport", "GetCurrentTransportActions"): "_get_transport_actions",
        ("AVTransport", "SetAVTransportURI"): "_set_transport_uri",
        ("AVTransport", "SetNextAVTransportURI"): "_not_available",
        ("AVTransport", "Play"): "_play",
        ("AVTransport", "Pause"): "_pause",
        ("AVTransport", "Stop"): "_stop",
        ("AVTransport", "Seek"): "_seek",
        ("AVTransport", "Next"): "_not_available",
        ("AVTransport", "Previous"): "_not_available",
        ("AVTransport", "SetPlayMode"): "_set_play_mode",
        ("ConnectionManager", "GetProtocolInfo"): "_get_protocol_info",
        ("ConnectionManager", "GetCurrentConnectionIDs"): "_get_connection_ids",
        ("ConnectionManager", "GetCurrentConnectionInfo"): "_get_connection_info",
        ("RenderingControl", "GetVolume"): "_get_volume",
        ("RenderingControl", "SetVolume"): "_set_volume",
        ("RenderingControl", "GetMute"): "_get_mute",
        ("RenderingControl", "SetMute"): "_set_mute",
    }

    def __init__(self, manager, library_dir, roots=None, ffmpeg=const.DEFAULT_FFMPEG,
                 notify=None, log=None, monotonic=time.monotonic):
        self._manager = manager
        self._library_dir = library_dir
        self._roots = roots or (lambda: [library_dir] if library_dir else [])
        self._ffmpeg = ffmpeg or const.DEFAULT_FFMPEG
        self._notify_fn = notify
        self._log_fn = log or _silent
        self._monotonic = monotonic or time.monotonic

        self._lock = threading.Lock()
        self._uri = None
        self._metadata = ""
        self._path = None
        self._title = None
        self._duration = None
        self._session_duration = None
        self._transport = NO_MEDIA_PRESENT
        self._notified_state = NO_MEDIA_PRESENT
        self._started = False
        self._pending = None
        self._pending_counter = 0
        self._error = "OK"
        self._position_value = 0.0
        self._position_stamp = None
        self._session_time = None
        self._last_rel_time = 0.0
        self._volume = 100
        self._mute = 0
        self._subscribers = {}
        self._thread = None
        self._stop_event = threading.Event()
        self._stopped = False

    def _log(self, message, level="info"):
        self._log_fn(message, level)

    def _notify_user(self, message):
        if self._notify_fn is None:
            return
        try:
            self._notify_fn(message)
        except Exception as error:
            self._log("diop: renderer notification failed: %s" % error, "warning")

    def _fail(self, message, token=None):
        """Log and show a failure and flag the transport status ERROR_OCCURED.

        With a token, a cast whose pending token a newer Play or a Stop superseded is only
        logged: it must not flag the newer state as failed or notify the user.
        """
        with self._lock:
            stale = token is not None and self._pending != token
            if not stale:
                self._error = "ERROR_OCCURED"
        if stale:
            self._log("diop: renderer ignoring a superseded cast failure: %s" % message,
                      "debug")
            return
        self._log("diop: renderer failed: %s" % message, "error")
        self._notify_user(message)

    # Watch thread -------------------------------------------------------------

    def start(self):
        """Start the watch thread that polls the session every RENDERER_POLL_INTERVAL."""
        if self._thread is not None or self._stopped:
            return
        self._thread = threading.Thread(target=self._watch, name="diop-renderer", daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the watch thread and the GENA notify workers."""
        if self._stopped:
            return
        self._stopped = True
        self._stop_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            subscribers = list(self._subscribers.values())
            self._subscribers.clear()
        for subscriber in subscribers:
            subscriber.events.put(None)

    def _watch(self):
        while not self._stop_event.wait(const.RENDERER_POLL_INTERVAL):
            try:
                self.poll()
            except Exception as error:
                self._log("diop: renderer poll failed: %s" % error, "warning")

    def poll(self):
        """Recompute the derived state and notify the subscribers when it changed."""
        state = self._refresh()
        with self._lock:
            changed = state != self._notified_state
            if changed:
                self._notified_state = state
        if changed:
            self.notify_subscribers("AVTransport")

    # Derived state and the position anchor ------------------------------------

    def _refresh(self, now=None):
        """Derive the transport state from one session snapshot and re-anchor the position."""
        if now is None:
            now = self._monotonic()
        status = self._manager.status()
        if not isinstance(status, dict):
            status = {}
        with self._lock:
            state = self._derive_state(status)
            self._transport = state
            self._reanchor(status, state, now)
            return state

    def _derive_state(self, status):
        """Return the UPnP transport state for one session snapshot (caller holds the lock)."""
        if self._uri is None or self._path is None or not self._started:
            return NO_MEDIA_PRESENT
        session_state = status.get("state")
        if session_state == const.STATE_IDLE:
            return TRANSITIONING if self._pending is not None else STOPPED
        if session_state in (const.STATE_FAILED, const.STATE_STOPPING):
            return STOPPED
        if session_state in (const.STATE_CONNECTING, const.STATE_LAUNCHING, const.STATE_LOADING):
            return TRANSITIONING
        if session_state == const.STATE_PLAYING:
            return PLAYING
        if session_state == const.STATE_PAUSED:
            return PAUSED_PLAYBACK
        if session_state == const.STATE_BUFFERING:
            if self._transport in (PLAYING, PAUSED_PLAYBACK):
                return self._transport
            return TRANSITIONING
        return STOPPED

    def _reanchor(self, status, state, now):
        """Move the position anchor to a new reported current_time and freeze or run it."""
        duration = status.get("duration")
        # A status that names another file's path is the previous cast still running: its
        # duration belongs to that file and must not be carried over to this URI.
        reported_path = status.get("path")
        if (not isinstance(duration, bool) and isinstance(duration, (int, float))
                and math.isfinite(duration) and duration > 0
                and (reported_path is None or reported_path == self._path)):
            self._session_duration = float(duration)
        reported = _reported_time(status)
        if reported != self._session_time:
            self._session_time = reported
            self._position_value = reported
            # A freshly reported position is already where the receiver is: never let the
            # freeze branch below re-inflate it with elapsed time from a stale stamp.
            self._position_stamp = now if state == PLAYING else None
        if state == PLAYING:
            if self._position_stamp is None:
                self._position_stamp = now
        elif self._position_stamp is not None:
            self._position_value = self._position_at(now)
            self._position_stamp = None

    def _known_duration(self):
        """Return the session's duration when it reported one, else the classification's."""
        if self._session_duration is not None:
            return self._session_duration
        return self._duration

    def _position_at(self, now):
        """Return the interpolated position at now (caller holds the lock)."""
        value = self._position_value
        if self._position_stamp is not None:
            value += max(0.0, now - self._position_stamp)
        if value < 0:
            value = 0.0
        duration = self._known_duration()
        if duration is not None and value > duration:
            value = duration
        return value

    # SOAP actions -------------------------------------------------------------

    def action(self, service, name, arguments):
        """Run one SOAP action and return its out-arguments as {name: text}."""
        method_name = self._HANDLERS.get((service, name))
        if method_name is None:
            raise upnp.UpnpError("%s#%s is not a known action" % (service, name), 401)
        arguments = arguments or {}
        if service != "ConnectionManager":
            instance_id = arguments.get("InstanceID")
            if instance_id is None or str(instance_id).strip() != "0":
                raise upnp.UpnpError("Invalid InstanceID: %s" % (instance_id,), 718)
        return getattr(self, method_name)(arguments)

    # AVTransport --------------------------------------------------------------

    def _get_transport_info(self, arguments):
        state = self._refresh()
        with self._lock:
            error = self._error
        return {"CurrentTransportState": state, "CurrentTransportStatus": error,
                "CurrentSpeed": "1"}

    def _get_position_info(self, arguments):
        now = self._monotonic()
        self._refresh(now)
        with self._lock:
            position = self._position_at(now)
            # What GetPositionInfo answers is whole seconds: the resume anchor is that value.
            self._last_rel_time = float(int(position))
            duration = self._known_duration()
            uri = self._uri or ""
            metadata = self._metadata or ""
        return {
            "Track": "1",
            "TrackDuration": format_time(duration),
            "TrackMetaData": metadata,
            "TrackURI": uri,
            "RelTime": format_time(position),
            "AbsTime": "NOT_IMPLEMENTED",
            "RelCount": "2147483647",
            "AbsCount": "2147483647",
        }

    def _get_media_info(self, arguments):
        self._refresh()
        with self._lock:
            duration = self._known_duration()
            uri = self._uri or ""
            metadata = self._metadata or ""
        return {
            "NrTracks": "1",
            "MediaDuration": format_time(duration),
            "CurrentURI": uri,
            "CurrentURIMetaData": metadata,
            "NextURI": "",
            "NextURIMetaData": "",
            "PlayMedium": "NETWORK",
            "RecordMedium": "NOT_IMPLEMENTED",
            "WriteStatus": "NOT_IMPLEMENTED",
        }

    def _get_transport_actions(self, arguments):
        return {"Actions": TRANSPORT_ACTIONS}

    def _set_transport_uri(self, arguments):
        uri = arguments.get("CurrentURI", "")
        metadata = arguments.get("CurrentURIMetaData", "")
        item_path, title = parse_didl(metadata)
        with self._lock:
            # A TransportStatus left at ERROR_OCCURED makes Kodi's next PlayFile fail in
            # GetTransportInfo, so loading a URI always clears it.
            self._error = "OK"
            self._uri = uri
            self._metadata = metadata
            self._title = title
            self._path = None
            self._duration = None
            self._session_duration = None
            self._started = False
            self._pending = None
            self._position_value = 0.0
            self._position_stamp = None
            self._last_rel_time = 0.0
        path = self._resolve(uri, item_path)
        if path is None:
            raise upnp.UpnpError("Resource not found: %s" % (uri or title or item_path), 716)
        with self._lock:
            self._path = path
        return {}

    def _resolve(self, uri, item_path):
        """Return the allowlisted local file the DIDL item or the CurrentURI names, or None."""
        if item_path:
            try:
                return library.resolve_path(self._roots(), item_path)
            except ValueError as error:
                self._log("diop: renderer cannot cast %r: %s" % (item_path, error), "debug")
        name = uri_basename(uri)
        if name:
            try:
                # Canonicalise the same way resolve_path does: the session stores the real path,
                # and Play's resume check compares it against this path.
                return os.path.realpath(library.resolve_file(self._library_dir, name))
            except ValueError as error:
                self._log("diop: renderer cannot cast %r: %s" % (name, error), "debug")
        return None

    def _play(self, arguments):
        speed = str(arguments.get("Speed", "1")).strip()
        if speed not in ("1", "1/1"):
            raise upnp.UpnpError("Speed %s is not supported" % speed, 717)
        with self._lock:
            path = self._path
            title = self._title
        if path is None:
            raise upnp.UpnpError("Transition not available", 701)
        status = self._manager.status()
        if isinstance(status, dict) and status.get("state") == const.STATE_PAUSED \
                and status.get("path") == path:
            with self._lock:
                self._started = True
                self._position_value = self._last_rel_time
                self._position_stamp = None
            result = self._manager.resume()
            if not isinstance(result, dict) or not result.get("ok"):
                self._fail(_error_text(result) or "cannot resume %s" % os.path.basename(path))
                raise upnp.UpnpError("Transition not available", 701)
            return {}
        plan = format.classify(path, ffmpeg=self._ffmpeg)
        if plan.action == format.REFUSE:
            self._fail(plan.reason)
            raise upnp.UpnpError("Transition not available", 701)
        now = self._monotonic()
        anchor = self._coalesced_anchor(status, path)
        with self._lock:
            self._started = True
            self._pending_counter += 1
            token = self._pending_counter
            self._pending = token
            if anchor is not None:
                # The manager coalesces this Play into the cast that is still running, so the
                # receiver plays on at its own position: anchor there, not at zero.
                self._position_value = anchor
                self._session_time = anchor
                self._position_stamp = now if status.get("state") == const.STATE_PLAYING else None
                self._last_rel_time = float(int(anchor))
            else:
                self._position_value = 0.0
                self._position_stamp = None
                self._last_rel_time = 0.0
            self._duration = plan.duration
            self._session_duration = None
        threading.Thread(target=self._cast_thread, args=(path, title, plan, token),
                         name="diop-renderer-cast", daemon=True).start()
        return {}

    def _coalesced_anchor(self, status, path):
        """Return the position a Play of path coalesces into, or None when it starts afresh.

        SessionManager coalesces a cast whose identity matches the cast still running, so a
        Play of the file that is already casting leaves the receiver playing where it is and
        pushes no further MEDIA_STATUS: the anchor has to be the reported position, since the
        next report is never coming.
        """
        if not isinstance(status, dict) or status.get("path") != path:
            return None
        if status.get("state") in (None, const.STATE_IDLE, const.STATE_FAILED,
                                   const.STATE_STOPPING):
            return None
        return _reported_time(status)

    def _cast_thread(self, path, title, plan, token):
        """Start the cast for a Play and clear the pending token when the call returns."""
        name = os.path.basename(path)
        with self._lock:
            superseded = self._pending != token
        if superseded:
            # A newer Play or a Stop superseded this cast before it reached the manager:
            # starting it now would restart the cast the user just stopped.
            self._log("diop: renderer dropping a superseded cast of %s" % name, "debug")
            return
        try:
            result = self._manager.cast(path, title=title, start_time=0.0,
                                        duration=plan.duration, prepared=plan, stub=False)
            if not isinstance(result, dict) or not result.get("ok"):
                self._fail(_error_text(result) or "cannot cast %s" % name, token)
        except Exception as error:
            self._fail("cannot cast %s: %s" % (name, error), token)
        finally:
            with self._lock:
                if self._pending == token:
                    self._pending = None

    def _pause(self, arguments):
        self._manager_command("pause")
        return {}

    def _stop(self, arguments):
        # Stop aborts a cast still in flight: drop its pending token so the cast thread
        # neither starts a cast nor flags the abort as a transport error.
        with self._lock:
            self._pending = None
        self._manager_command("stop")
        return {}

    def _seek(self, arguments):
        unit = str(arguments.get("Unit", "")).strip()
        if unit not in ("REL_TIME", "ABS_TIME"):
            raise upnp.UpnpError("Seek unit %s is not supported" % (unit or None), 710)
        target = arguments.get("Target")
        seconds = parse_time_target(target)
        if seconds is None:
            raise upnp.UpnpError("Seek target %r is not a position" % (target,), 711)
        status = self._manager.status()
        state = status.get("state") if isinstance(status, dict) else None
        if state in (None, const.STATE_IDLE, const.STATE_FAILED, const.STATE_STOPPING):
            raise upnp.UpnpError("Transition not available", 701)
        self._manager_command("seek", seconds)
        now = self._monotonic()
        with self._lock:
            self._position_value = seconds
            self._last_rel_time = seconds
            self._position_stamp = now if state == const.STATE_PLAYING else None
        return {}

    def _not_available(self, arguments):
        raise upnp.UpnpError("Transition not available", 701)

    def _set_play_mode(self, arguments):
        mode = str(arguments.get("NewPlayMode", "")).strip()
        if mode != "NORMAL":
            raise upnp.UpnpError("Play mode %s is not supported" % (mode or None), 712)
        return {}

    def _manager_command(self, method, *args):
        """Run one manager transport call, turning a failed reply into a SOAP fault 701."""
        try:
            result = getattr(self._manager, method)(*args)
        except Exception as error:
            self._fail("cannot %s the cast: %s" % (method, error))
            raise upnp.UpnpError("Transition not available", 701)
        if isinstance(result, dict) and result.get("ok"):
            return
        self._fail(_error_text(result) or "cannot %s the cast" % method)
        raise upnp.UpnpError("Transition not available", 701)

    # ConnectionManager --------------------------------------------------------

    def _get_protocol_info(self, arguments):
        return {"Source": "", "Sink": const.RENDERER_SINK_PROTOCOL_INFO}

    def _get_connection_ids(self, arguments):
        return {"ConnectionIDs": "0"}

    def _get_connection_info(self, arguments):
        connection_id = str(arguments.get("ConnectionID", "")).strip()
        if connection_id != "0":
            raise upnp.UpnpError("Invalid connection reference: %s" % (connection_id or None), 706)
        return {
            "RcsID": "0",
            "AVTransportID": "0",
            "ProtocolInfo": "",
            "PeerConnectionManager": "",
            "PeerConnectionID": "-1",
            "Direction": "Output",
            "Status": "OK",
        }

    # RenderingControl ---------------------------------------------------------

    def _get_volume(self, arguments):
        with self._lock:
            volume = self._volume
        return {"CurrentVolume": str(volume)}

    def _set_volume(self, arguments):
        raw = arguments.get("DesiredVolume")
        try:
            volume = int(str(raw).strip())
        except (TypeError, ValueError):
            raise upnp.UpnpError("Invalid volume: %r" % (raw,), 402)
        volume = max(0, min(100, volume))
        with self._lock:
            changed = volume != self._volume
            self._volume = volume
        if changed:
            self.notify_subscribers("RenderingControl")
        return {}

    def _get_mute(self, arguments):
        with self._lock:
            mute = self._mute
        return {"CurrentMute": str(mute)}

    def _set_mute(self, arguments):
        desired = _parse_bool(arguments.get("DesiredMute"))
        if desired is None:
            raise upnp.UpnpError("Invalid mute value: %r" % (arguments.get("DesiredMute"),), 402)
        mute = 1 if desired else 0
        with self._lock:
            changed = mute != self._mute
            self._mute = mute
        if changed:
            self.notify_subscribers("RenderingControl")
        return {}

    # GENA ---------------------------------------------------------------------

    def properties_for(self, service):
        """Return the evented variables of service as {name: text}, in SCPD order."""
        with self._lock:
            state = self._transport
            error = self._error
            uri = self._uri or ""
            duration = self._known_duration()
            volume = self._volume
            mute = self._mute
        if service == "AVTransport":
            return {
                "TransportState": state,
                "TransportStatus": error,
                "AVTransportURI": uri,
                "CurrentTrackURI": uri,
                "CurrentTrackDuration": format_time(duration),
                "CurrentTransportActions": TRANSPORT_ACTIONS,
            }
        if service == "ConnectionManager":
            return {
                "SourceProtocolInfo": "",
                "SinkProtocolInfo": const.RENDERER_SINK_PROTOCOL_INFO,
                "CurrentConnectionIDs": "0",
            }
        if service == "RenderingControl":
            return {"Volume": str(volume), "Mute": str(mute)}
        raise upnp.UpnpError("unknown service: %r" % (service,), 404)

    def subscribe(self, service, callback, timeout=const.RENDERER_SUBSCRIPTION_TIMEOUT):
        """Register a GENA subscriber for service, post its initial event set and return its SID."""
        sid = "uuid:%s" % uuid.uuid4()
        expires = self._monotonic() + float(timeout)
        subscriber = _Subscriber(sid, service, callback, expires)
        with self._lock:
            self._subscribers[sid] = subscriber
        threading.Thread(target=self._notify_worker, args=(subscriber,),
                         name="diop-gena", daemon=True).start()
        self._refresh()
        self._notify_subscriber(subscriber, self.properties_for(service))
        return sid

    def renew(self, sid, timeout=const.RENDERER_SUBSCRIPTION_TIMEOUT):
        """Extend one subscription; return its SID, or None when it is unknown."""
        with self._lock:
            subscriber = self._subscribers.get(sid)
            if subscriber is None:
                return None
            subscriber.expires = self._monotonic() + float(timeout)
        return sid

    def unsubscribe(self, sid):
        """Drop one subscription; return True when it was known."""
        with self._lock:
            subscriber = self._subscribers.pop(sid, None)
        if subscriber is None:
            return False
        subscriber.events.put(None)
        return True

    def notify_subscribers(self, service):
        """Post the service's evented properties to every subscriber of that service."""
        properties = self.properties_for(service)
        with self._lock:
            subscribers = [subscriber for subscriber in self._subscribers.values()
                           if subscriber.service == service]
        for subscriber in subscribers:
            self._notify_subscriber(subscriber, properties)

    def _notify_subscriber(self, subscriber, properties):
        """Queue one GENA NOTIFY for subscriber, assigning its SEQ now so the order holds."""
        with self._lock:
            if self._subscribers.get(subscriber.sid) is not subscriber:
                return
            seq = subscriber.next_seq
            subscriber.next_seq = 1 if seq >= 0xFFFFFFFF else seq + 1
            # Queued under the lock, so the queue order is the SEQ order.
            subscriber.events.put((seq, properties))

    def _notify_worker(self, subscriber):
        """Post subscriber's queued NOTIFYs one at a time, so SEQ order equals send order."""
        while True:
            item = subscriber.events.get()
            if item is None:
                return
            seq, properties = item
            if not self._send_notify(subscriber, seq, properties):
                return

    def _send_notify(self, subscriber, seq, properties):
        """Post one NOTIFY; return False when the subscriber was dropped."""
        if self._monotonic() >= subscriber.expires:
            self._drop_subscriber(subscriber.sid)
            return False
        try:
            _post_notify(subscriber.callback, subscriber.sid, seq, upnp.property_set(properties))
        except Exception as error:
            self._log("diop: renderer GENA notify failed: %s" % error, "warning")
            self._drop_subscriber(subscriber.sid)
            return False
        return True

    def _drop_subscriber(self, sid):
        with self._lock:
            subscriber = self._subscribers.pop(sid, None)
        if subscriber is not None:
            subscriber.events.put(None)


def _post_notify(callback, sid, seq, body):
    """POST one GENA NOTIFY (HTTP NOTIFY) to a subscriber's callback URL."""
    parsed = urllib.parse.urlsplit(callback)
    host = parsed.hostname
    if not host:
        raise ValueError("callback has no host: %r" % (callback,))
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = "%s?%s" % (path, parsed.query)
    connection = http.client.HTTPConnection(host, port, timeout=_GENA_TIMEOUT)
    try:
        connection.request("NOTIFY", path, body=body.encode("utf-8"), headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "NT": "upnp:event",
            "NTS": "upnp:propchange",
            "SID": sid,
            "SEQ": str(seq),
        })
        response = connection.getresponse()
        response.read()
        if response.status >= 400:
            raise OSError("callback answered HTTP %d" % response.status)
    finally:
        connection.close()


# HTTP surface -----------------------------------------------------------------


def _request_path(raw_path):
    return urllib.parse.urlsplit(raw_path).path


def _path_service(path, prefix):
    """Return the service named by a /ctrl/<service> or /evt/<service> path, or None."""
    if not path.startswith(prefix):
        return None
    name = path[len(prefix):].strip("/")
    if name not in const.RENDERER_SERVICE_TYPES:
        return None
    return name


class RendererHandler(BaseHTTPRequestHandler):
    """Serves the device description, the SCPDs, the SOAP control and the GENA event paths."""

    protocol_version = "HTTP/1.1"
    server_version = "diop/0.1"

    renderer = None
    udn = None
    log = staticmethod(_silent)

    def do_GET(self):
        self._serve_document(send_body=True)

    def do_HEAD(self):
        self._serve_document(send_body=False)

    def do_POST(self):
        service = _path_service(_request_path(self.path), "/ctrl/")
        body = self._read_body()
        if service is None:
            self._empty(404)
            return
        try:
            service_type, action = upnp.parse_soap_action(self.headers.get("SOAPACTION"))
            if service_type != const.RENDERER_SERVICE_TYPES[service]:
                raise upnp.UpnpError(
                    "SOAPACTION names %s, not %s#action" % (service_type, service), 401)
            arguments = upnp.parse_soap_body(body)
        except upnp.UpnpError as error:
            self._soap_fault(error)
            return
        try:
            out = self.renderer.action(service, action, arguments)
        except upnp.UpnpError as error:
            self._soap_fault(error)
            return
        except Exception as error:
            self.log("diop: renderer %s#%s failed: %s" % (service, action, error), "error")
            self._send_xml(500, upnp.soap_fault(501, "Action Failed: %s" % error), ext=True)
            return
        self._send_xml(200, upnp.soap_response(service, action, out), ext=True)

    def do_SUBSCRIBE(self):
        service = _path_service(_request_path(self.path), "/evt/")
        if service is None:
            self._empty(404)
            return
        headers = upnp.parse_subscribe_headers(self.headers)
        if headers["callback"] is not None:
            if headers["nt"] != "upnp:event":
                self._empty(412)
                return
            sid = self.renderer.subscribe(service, headers["callback"], headers["timeout"])
        elif headers["sid"] is not None:
            sid = self.renderer.renew(headers["sid"], headers["timeout"])
            if sid is None:
                self._empty(412)
                return
        else:
            self._empty(412)
            return
        self._empty(200, {"SID": sid, "TIMEOUT": "Second-%d" % headers["timeout"]})

    def do_UNSUBSCRIBE(self):
        service = _path_service(_request_path(self.path), "/evt/")
        if service is None:
            self._empty(404)
            return
        headers = upnp.parse_subscribe_headers(self.headers)
        if headers["sid"] is None or not self.renderer.unsubscribe(headers["sid"]):
            self._empty(412)
            return
        self._empty(200)

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._method_not_allowed
        raise AttributeError(name)

    def log_message(self, format, *args):
        self.log("diop: renderer %s - %s" % (self.address_string(), format % args), "debug")

    def _method_not_allowed(self):
        path = _request_path(self.path)
        if path.startswith("/ctrl/"):
            self._empty(405, {"Allow": "POST"})
        elif path.startswith("/evt/"):
            self._empty(405, {"Allow": "SUBSCRIBE, UNSUBSCRIBE"})
        else:
            self._empty(404)

    def _serve_document(self, send_body):
        path = _request_path(self.path)
        if path.startswith("/ctrl/") or path.startswith("/evt/"):
            self._method_not_allowed()
            return
        if path == "/dd.xml":
            self._send_xml(200, upnp.device_description(self.udn), send_body=send_body)
            return
        if path.startswith("/scpd/") and path.endswith(".xml"):
            service = path[len("/scpd/"):-len(".xml")]
            if service in const.RENDERER_SERVICE_TYPES:
                self._send_xml(200, upnp.service_description(service), send_body=send_body)
                return
        self._empty(404)

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        data = self.rfile.read(length)
        return data or b""

    def _soap_fault(self, error):
        self.log("diop: renderer SOAP fault %d: %s" % (error.code, error.description), "info")
        self._send_xml(500, upnp.soap_fault(error.code, error.description), ext=True)

    def _send_xml(self, code, body, ext=False, send_body=True):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", 'text/xml; charset="utf-8"')
        if ext:
            self.send_header("EXT", "")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def _empty(self, code, extra_headers=None):
        # Only do_POST reads a request body, so an error answered here (a rejected method
        # in particular) leaves the body in the socket; without closing, the keep-alive
        # loop would parse those leftover bytes as the next request line.
        if code >= 400:
            self.close_connection = True
        self.send_response(code)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()


class RendererServer:
    """Owns the renderer's ThreadingHTTPServer bound to (lan_ip, 0) and its UPnP handler."""

    def __init__(self, renderer, lan_ip, udn, log=None):
        self.renderer = renderer
        self.udn = udn
        self._log = log or _silent
        handler = type("BoundRendererHandler", (RendererHandler,), {
            "renderer": renderer,
            "udn": udn,
            "log": staticmethod(self._log),
        })
        self._httpd = ThreadingHTTPServer((lan_ip, 0), handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = None
        self._stopped = False

    def start(self):
        if self._thread is not None or self._stopped:
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.05},
                                        name="diop-renderer-http", daemon=True)
        self._thread.start()

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        if self._thread is not None:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
