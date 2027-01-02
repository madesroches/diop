import http.client
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import format
import stub
from cast import CastError
from session import CastSession, SessionManager

CONTENT_ID_PORT = re.compile(r"http://127\.0\.0\.1:(\d+)/")
STUB_URL = re.compile(r"^http://127\.0\.0\.1:(\d+)/([0-9a-f]{32})/stub\.wav$")
# A sentinel so make_session(kodi_player=None) can ask for a session without a bridge.
DEFAULT_KODI_PLAYER = object()


def ok_result(stub_url=None, duration=None):
    """The SessionManager.cast reply for a successful cast."""
    return {"ok": True, "stub_url": stub_url, "duration": duration}


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeKodiPlayer:
    """Stands in for kodi.KodiPlayerBridge: records pause/resume/stop(url) in order."""

    def __init__(self):
        self.calls = []
        self.observe = None
        self.observed = []

    def pause(self, url):
        self._record("pause", url)

    def resume(self, url):
        self._record("resume", url)

    def stop(self, url):
        self._record("stop", url)

    def _record(self, kind, url):
        self.calls.append((kind, url))
        if self.observe is not None:
            self.observed.append((kind, self.observe(url)))

    def kinds(self):
        return [kind for kind, _ in self.calls]

    def urls(self):
        return [url for _, url in self.calls]


class FakeCastClient:
    """Stands in for CastClient: records sends/requests and replays scripted replies."""

    def __init__(self, host, port=const.DEFAULT_CAST_PORT, envelope="full", on_status=None,
                 on_disconnect=None, log=None):
        self.host = host
        self.port = port
        self.on_status = on_status
        self.on_disconnect = on_disconnect
        self.on_log = log
        self.sent = []
        self.requests = []
        self.request_timeouts = []
        self._next_request_id = 1
        self.closed = False
        self.connected = False
        self.connect_error = None
        self.app = {"appId": const.DEFAULT_MEDIA_RECEIVER, "sessionId": "session-1",
                    "transportId": "transport-1"}
        self.report_app_on_launch = True
        self.replies = {}
        self.default_load_reply = {"type": "MEDIA_STATUS",
                                   "status": [{"mediaSessionId": 99, "playerState": "BUFFERING"}]}
        self.default_media_stop_reply = {"type": "MEDIA_STATUS",
                                         "status": [{"mediaSessionId": 99, "playerState": "IDLE",
                                                     "idleReason": "CANCELLED"}]}
        self.default_receiver_stop_reply = {"type": "RECEIVER_STATUS", "status": {"applications": []}}

    def connect(self, sock=None):
        if self.connect_error is not None:
            raise self.connect_error
        self.connected = True

    def send(self, destination_id, namespace, payload):
        if self.closed:
            raise CastError("connection is closed")
        self.sent.append((destination_id, namespace, dict(payload)))

    def request(self, destination_id, namespace, payload, timeout):
        if self.closed:
            raise CastError("connection is closed")
        recorded = dict(payload)
        recorded["requestId"] = self._next_request_id
        self._next_request_id += 1
        self.requests.append((destination_id, namespace, recorded))
        self.request_timeouts.append(((namespace, payload.get("type")), timeout))
        key = (namespace, payload.get("type"))
        reply = self.replies[key] if key in self.replies else self._default_reply(key)
        if reply == "silent":
            raise CastError("timed out after %ss waiting for the %s reply" % (timeout, payload.get("type")))
        if isinstance(reply, Exception):
            raise reply
        if reply is not None and reply.get("type") in ("MEDIA_STATUS", "RECEIVER_STATUS"):
            self.emit(reply)
        return reply

    def _default_reply(self, key):
        if key == (const.NS_MEDIA, "LOAD"):
            return self.default_load_reply
        if key == (const.NS_MEDIA, "STOP"):
            return self.default_media_stop_reply
        if key == (const.NS_MEDIA, "PLAY"):
            return {"type": "MEDIA_STATUS",
                    "status": [{"mediaSessionId": 99, "playerState": "PLAYING"}]}
        if key == (const.NS_MEDIA, "PAUSE"):
            return {"type": "MEDIA_STATUS",
                    "status": [{"mediaSessionId": 99, "playerState": "PAUSED"}]}
        if key == (const.NS_MEDIA, "SEEK"):
            return {"type": "MEDIA_STATUS", "status": []}
        if key == (const.NS_RECEIVER, "STOP"):
            return self.default_receiver_stop_reply
        if key == (const.NS_RECEIVER, "LAUNCH"):
            return self._launch_reply()
        return None

    def _launch_reply(self):
        """Answer LAUNCH like the Streamer: RECEIVER_STATUS, or a bare LAUNCH_STATUS."""
        if self.report_app_on_launch and self.app is not None:
            return {"type": "RECEIVER_STATUS", "status": {"applications": [self.app]}}
        return {"type": "LAUNCH_STATUS", "status": "PENDING"}

    def emit(self, payload):
        if self.on_status is not None:
            self.on_status(payload)

    def disconnect(self, reason="heartbeat timeout"):
        if self.on_disconnect is not None:
            self.on_disconnect(reason)

    def close(self):
        self.closed = True

    def payloads(self, namespace=None, kind=None):
        items = []
        for _, ns, payload in self.sent + self.requests:
            if namespace is not None and ns != namespace:
                continue
            if kind is not None and payload.get("type") != kind:
                continue
            items.append(payload)
        return items


class SessionCase(unittest.TestCase):
    """The fixtures and helpers shared by the session test cases."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="diop-session-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.write_file("first video.mp4")
        self.logs = []
        self.log_levels = []
        self.clients = []
        self.configure = None
        self.kodi_player = FakeKodiPlayer()

    def write_file(self, name, content=b"0" * 4096):
        path = os.path.join(self.tmpdir, name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def path(self, name):
        """The absolute path of a file inside the temp library directory."""
        return os.path.join(self.tmpdir, name)

    def real_path(self, name):
        """The real path library.resolve_path returns for a file of the temp library directory."""
        return os.path.realpath(os.path.join(self.tmpdir, name))

    def cast_status(self, state, name, current_time=0, duration=None):
        """The exact status() dict of a session that cast name (None when nothing was cast)."""
        return {"state": state, "file": name,
                "path": self.real_path(name) if name else None,
                "current_time": current_time, "duration": duration}

    def idle_status(self):
        """The exact status() dict of a session no cast ever ran in."""
        return {"state": const.STATE_IDLE, "file": None, "path": None, "current_time": 0,
                "duration": None}

    def log(self, message, level="info"):
        self.logs.append(message)
        self.log_levels.append(level)

    def levels_of(self, needle):
        return [level for message, level in zip(self.logs, self.log_levels) if needle in message]

    def factory(self, *args, **kwargs):
        client = FakeCastClient(*args, **kwargs)
        if self.configure is not None:
            self.configure(client)
        self.clients.append(client)
        return client

    def play_prepare(self, path, ffmpeg=None, log=None):
        """A passthrough prepare: serve the library file as-is, like the extension fallback."""
        return format.Prepared(path, const.content_type_for(os.path.basename(path)), None)

    def duration_prepare(self, duration):
        """A passthrough prepare that reports a probed duration, like a successful ffprobe."""
        def prepare(path, ffmpeg=None, log=None):
            return format.Prepared(path, const.content_type_for(os.path.basename(path)), duration)
        return prepare

    def gated_prepare(self, entered, gate, duration=None, failing=None, calls=1):
        """A prepare that signals entered and waits for gate on its first calls, then plays or
        refuses the file."""
        remaining = [calls]

        def prepare(path, ffmpeg=None, log=None):
            if remaining[0] > 0:
                remaining[0] -= 1
                entered.set()
                gate.wait(5.0)
            if failing is not None:
                raise format.FormatError(failing)
            return format.Prepared(path, const.content_type_for(os.path.basename(path)), duration)
        return prepare

    def make_manager(self, prepare=None, ffmpeg=const.DEFAULT_FFMPEG):
        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1", log=self.log,
                                 client_factory=self.factory, ffmpeg=ffmpeg,
                                 prepare=prepare or self.play_prepare,
                                 kodi_player=self.kodi_player)
        self.addCleanup(manager.stop)
        return manager

    def make_session(self, prepare=None, kodi_player=DEFAULT_KODI_PLAYER):
        if kodi_player is DEFAULT_KODI_PLAYER:
            kodi_player = self.kodi_player
        session = CastSession(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1",
                              log=self.log, client_factory=self.factory,
                              prepare=prepare or self.play_prepare, kodi_player=kodi_player)
        self.addCleanup(session.stop)
        return session

    def state_log(self):
        return [line.rsplit("-> ", 1)[1] for line in self.logs if line.startswith("diop: state ")]

    def timing_lines(self):
        return [line for line in self.logs if line.startswith("diop: timing")]

    def assert_port_closed(self, port):
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), 0.5).close()

    def port_from_logs(self):
        for line in self.logs:
            match = CONTENT_ID_PORT.search(line)
            if match:
                return int(match.group(1))
        self.fail("no media server URL was logged")

    def port_from_content_id(self, payload):
        match = CONTENT_ID_PORT.search(payload["media"]["contentId"])
        self.assertIsNotNone(match)
        return int(match.group(1))

    def stub_port(self, stub_url):
        match = STUB_URL.match(stub_url)
        self.assertIsNotNone(match, stub_url)
        return int(match.group(1))

    def get(self, url, method="GET", headers=None):
        """Make one HTTP request to a loopback URL; return (status, headers, body)."""
        match = re.match(r"^http://127\.0\.0\.1:(\d+)(/.*)$", url)
        self.assertIsNotNone(match, url)
        conn = http.client.HTTPConnection("127.0.0.1", int(match.group(1)), timeout=5)
        try:
            conn.request(method, match.group(2), headers=headers or {})
            response = conn.getresponse()
            body = response.read()
            return response.status, dict(response.getheaders()), body
        finally:
            conn.close()

    def reachable(self, url):
        """True when the URL still answers HTTP on its port."""
        try:
            status, _, _ = self.get(url, method="HEAD")
        except Exception:
            return False
        return status == 200


class SessionTest(SessionCase):
    def test_start_to_idle_closes_server_and_sends_receiver_stop(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        port = self.port_from_logs()
        self.assertEqual(session.status(), self.cast_status(const.STATE_BUFFERING, "first video.mp4"))

        load = client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["media"]["contentId"][:len("http://127.0.0.1:%d/" % port)],
                         "http://127.0.0.1:%d/" % port)
        self.assertEqual(load["media"]["contentType"], "video/mp4")
        self.assertEqual(load["media"]["streamType"], "BUFFERED")
        self.assertEqual(load["media"]["metadata"], {"metadataType": 0, "title": "first video.mp4"})
        self.assertTrue(load["autoplay"])
        self.assertEqual(load["currentTime"], 0.0)

        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "PLAYING", "currentTime": 0}]})
        self.assertEqual(session.status()["state"], const.STATE_PLAYING)

        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "IDLE", "idleReason": "FINISHED"}]})
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        stops = client.payloads(namespace=const.NS_RECEIVER, kind="STOP")
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["sessionId"], "session-1")
        self.assertTrue(client.closed)
        self.assertEqual(len(self.timing_lines()), 1)
        self.assertRegex(self.timing_lines()[0], r"load->playing=\d+ms currentTime>0=none$")
        self.assertTrue(any("idleReason=FINISHED" in line or "idle reason=FINISHED" in line
                            for line in self.logs))

    def test_load_carries_the_token_url(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        load = client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        match = re.match(r"^http://127\.0\.0\.1:(\d+)/([0-9a-f]{32})/first%20video\.mp4$",
                         load["media"]["contentId"])
        self.assertIsNotNone(match, load["media"]["contentId"])
        self.assertEqual(int(match.group(1)), self.port_from_content_id(load))

    def test_launch_goes_through_request_with_a_request_id(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        launches = [item for item in client.requests
                    if item[1] == const.NS_RECEIVER and item[2].get("type") == "LAUNCH"]
        self.assertEqual(len(launches), 1)
        destination_id, _, launch = launches[0]
        self.assertEqual(destination_id, const.RECEIVER_ID)
        self.assertEqual(launch["appId"], const.DEFAULT_MEDIA_RECEIVER)
        self.assertGreater(launch["requestId"], 0)
        self.assertIn(((const.NS_RECEIVER, "LAUNCH"), const.RECEIVER_STATUS_TIMEOUT),
                      client.request_timeouts)
        self.assertEqual([payload for _, _, payload in client.sent
                          if payload.get("type") == "LAUNCH"], [])
        load = [item for item in client.requests
                if item[1] == const.NS_MEDIA and item[2].get("type") == "LOAD"]
        self.assertEqual(load[0][0], "transport-1")
        session.stop()
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")[0]["sessionId"],
                         "session-1")

    def test_launch_status_reply_waits_for_the_receiver_status(self):
        self.configure = lambda client: setattr(client, "report_app_on_launch", False)
        session = self.make_session()
        results = []

        def run():
            results.append(session.start(self.path("first video.mp4")))

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(wait_for(lambda: self.clients and any(
            payload.get("type") == "LAUNCH" for _, _, payload in self.clients[0].requests)))
        client = self.clients[0]
        client.emit({"type": "RECEIVER_STATUS", "status": {"applications": [client.app]}})
        thread.join(3.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [{"stub_url": None, "duration": None}])
        self.assertEqual(session.status(), self.cast_status(const.STATE_BUFFERING, "first video.mp4"))
        self.assertEqual(len(client.payloads(namespace=const.NS_MEDIA, kind="LOAD")), 1)

    def test_launch_error_reports_the_reason_without_waiting_out_the_timeout(self):
        self.configure = lambda client: client.replies.__setitem__(
            (const.NS_RECEIVER, "LAUNCH"), {"type": "LAUNCH_ERROR", "reason": "CANCELLED"})
        session = self.make_session()
        started = time.monotonic()
        with self.assertRaises(CastError) as context:
            session.start(self.path("first video.mp4"))
        elapsed = time.monotonic() - started
        self.assertEqual(str(context.exception), "LAUNCH failed: CANCELLED")
        self.assertLess(elapsed, 3.0)
        self.assertEqual(session.status(), self.cast_status(const.STATE_FAILED, "first video.mp4"))
        client = self.clients[0]
        self.assertTrue(client.closed)
        self.assert_port_closed(self.port_from_logs())
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP"), [])
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="LOAD"), [])
        self.assertEqual(self.timing_lines(), ["diop: timing load->playing=none currentTime>0=none"])

    def test_launch_error_without_a_reason_reports_unknown_error(self):
        self.configure = lambda client: client.replies.__setitem__(
            (const.NS_RECEIVER, "LAUNCH"), {"type": "LAUNCH_ERROR"})
        session = self.make_session()
        with self.assertRaises(CastError) as context:
            session.start(self.path("first video.mp4"))
        self.assertEqual(str(context.exception), "LAUNCH failed: unknown error")
        self.assertEqual(session.status()["state"], const.STATE_FAILED)

    def test_receiver_status_without_the_app_is_logged_at_info(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        client.emit({"type": "RECEIVER_STATUS",
                     "status": {"applications": [{"appId": "OTHER"}]}})
        needle = "diop: RECEIVER_STATUS without %s" % const.DEFAULT_MEDIA_RECEIVER
        self.assertEqual(self.levels_of(needle), ["info"])

    def test_empty_receiver_status_outside_teardown_is_logged_at_info(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        client.emit({"type": "RECEIVER_STATUS", "status": {"applications": []}})
        needle = "diop: RECEIVER_STATUS without %s" % const.DEFAULT_MEDIA_RECEIVER
        self.assertEqual(self.levels_of(needle), ["info"])

    def test_receiver_stop_reply_is_not_logged_at_info(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        session.stop()
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")[0]["sessionId"],
                         "session-1")
        needle = "diop: RECEIVER_STATUS without %s" % const.DEFAULT_MEDIA_RECEIVER
        self.assertEqual(self.levels_of(needle), ["debug"])

    def test_stop_sends_media_stop_then_receiver_stop_and_is_idempotent(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        port = self.port_from_logs()
        session.stop()
        self.assertEqual(session.status()["state"], const.STATE_IDLE)
        order = [(namespace, payload.get("type")) for _, namespace, payload in client.requests]
        self.assertIn((const.NS_MEDIA, "STOP"), order)
        self.assertIn((const.NS_RECEIVER, "STOP"), order)
        self.assertLess(order.index((const.NS_MEDIA, "STOP")), order.index((const.NS_RECEIVER, "STOP")))
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="STOP")[0]["mediaSessionId"], 99)
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")[0]["sessionId"], "session-1")
        self.assertTrue(client.closed)
        self.assert_port_closed(port)

        requests_before = len(client.requests)
        session.stop()
        self.assertEqual(len(client.requests), requests_before)
        self.assertEqual(session.status()["state"], const.STATE_IDLE)
        self.assertEqual(len(self.timing_lines()), 1)

    def test_start_while_active_stops_the_first_session(self):
        self.write_file("second.mp4")
        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1",
                                 log=self.log, client_factory=self.factory,
                                 prepare=self.play_prepare)
        self.addCleanup(manager.stop)
        self.assertEqual(manager.cast(self.path("first video.mp4")), ok_result())
        first_client = self.clients[0]
        self.assertEqual(manager.status(), self.cast_status(const.STATE_BUFFERING, "first video.mp4"))
        self.assertEqual(manager.cast(self.path("second.mp4")), ok_result())
        self.assertTrue(first_client.closed)
        self.assertEqual(len(first_client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        self.assertEqual(len(self.clients), 2)
        self.assertEqual(manager.status(), self.cast_status(const.STATE_BUFFERING, "second.mp4"))
        self.assertEqual(manager.stop(), {"ok": True})
        self.assertEqual(manager.status(), self.idle_status())
        self.assertTrue(self.clients[1].closed)

    def test_manager_forwards_the_ffmpeg_path_to_prepare(self):
        seen = []

        def prepare(path, ffmpeg=None, log=None):
            seen.append(ffmpeg)
            return format.Prepared(path, const.content_type_for(os.path.basename(path)), None)

        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1",
                                 log=self.log, client_factory=self.factory,
                                 ffmpeg="/custom/ffmpeg", prepare=prepare)
        self.addCleanup(manager.stop)
        self.assertEqual(manager.cast(self.path("first video.mp4")), ok_result())
        self.assertEqual(seen, ["/custom/ffmpeg"])

    def test_stop_while_the_previous_session_is_stopping_aborts_the_new_cast(self):
        self.write_file("second.mp4")
        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1",
                                 log=self.log, client_factory=self.factory,
                                 prepare=self.play_prepare)
        self.addCleanup(manager.stop)
        self.assertEqual(manager.cast(self.path("first video.mp4")), ok_result())
        first_client = self.clients[0]
        entered = threading.Event()
        gate = threading.Event()
        original_request = first_client.request

        def slow_request(destination_id, namespace, payload, timeout):
            if namespace == const.NS_MEDIA and payload.get("type") == "STOP":
                entered.set()
                gate.wait(5.0)
            return original_request(destination_id, namespace, payload, timeout)

        first_client.request = slow_request
        results = []

        def run():
            results.append(manager.cast(self.path("second.mp4")))

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(entered.wait(3.0))
        self.assertEqual(manager.stop(), {"ok": True})
        gate.set()
        thread.join(5.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertIn("aborted", results[0]["error"])
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(manager.status(), self.idle_status())

    def test_load_error_raises_and_cleans_up(self):
        self.configure = lambda client: client.replies.__setitem__(
            (const.NS_MEDIA, "LOAD"), CastError("LOAD failed: INVALID_PARAMS"))
        session = self.make_session()
        with self.assertRaises(CastError):
            session.start(self.path("first video.mp4"))
        self.assertEqual(session.status()["state"], const.STATE_FAILED)
        client = self.clients[0]
        self.assertTrue(client.closed)
        self.assertEqual(len(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        port = self.port_from_content_id(client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0])
        self.assert_port_closed(port)
        self.assertEqual(self.timing_lines(), ["diop: timing load->playing=none currentTime>0=none"])

    def test_load_timeout_raises_and_cleans_up(self):
        self.configure = lambda client: client.replies.__setitem__((const.NS_MEDIA, "LOAD"), "silent")
        session = self.make_session()
        with self.assertRaises(CastError):
            session.start(self.path("first video.mp4"))
        self.assertEqual(session.status()["state"], const.STATE_FAILED)
        client = self.clients[0]
        self.assertTrue(client.closed)
        self.assertEqual(len(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        port = self.port_from_content_id(client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0])
        self.assert_port_closed(port)
        self.assertEqual(len(self.timing_lines()), 1)

    def test_connect_failure_raises_and_leaves_failed(self):
        self.configure = lambda client: setattr(client, "connect_error", CastError("could not connect"))
        session = self.make_session()
        with self.assertRaises(CastError):
            session.start(self.path("first video.mp4"))
        self.assertEqual(session.status()["state"], const.STATE_FAILED)
        self.assertTrue(self.clients[0].closed)
        self.assert_port_closed(self.port_from_logs())
        self.assertEqual(self.clients[0].payloads(namespace=const.NS_RECEIVER, kind="STOP"), [])

    def test_heartbeat_disconnect_cleans_up_and_moves_to_failed(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        port = self.port_from_logs()
        client.disconnect("heartbeat timeout")
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_FAILED))
        self.assertTrue(client.closed)
        self.assert_port_closed(port)
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP"), [])
        self.assertEqual(len(self.timing_lines()), 1)

    def test_status_reflects_each_state(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        self.assertEqual(self.state_log(), [const.STATE_CONNECTING, const.STATE_LAUNCHING,
                                           const.STATE_LOADING, const.STATE_BUFFERING])
        client.emit({"type": "MEDIA_STATUS", "status": [{"mediaSessionId": 99, "playerState": "PLAYING"}]})
        self.assertEqual(session.status()["state"], const.STATE_PLAYING)
        client.emit({"type": "MEDIA_STATUS", "status": [{"mediaSessionId": 99, "playerState": "PAUSED"}]})
        self.assertEqual(session.status()["state"], const.STATE_PAUSED)
        session.stop()
        self.assertEqual(self.state_log()[-2:], [const.STATE_STOPPING, const.STATE_IDLE])
        self.assertEqual(session.status()["state"], const.STATE_IDLE)

    def test_stop_during_start_aborts_and_leaves_idle(self):
        self.configure = lambda client: setattr(client, "report_app_on_launch", False)
        session = self.make_session()
        errors = []

        def run():
            try:
                session.start(self.path("first video.mp4"))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(wait_for(lambda: self.clients and any(
            payload.get("type") == "LAUNCH" for _, _, payload in self.clients[0].requests)))
        port = self.port_from_logs()
        started = time.monotonic()
        session.stop()
        thread.join(3.0)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], CastError)
        self.assertEqual(session.status()["state"], const.STATE_IDLE)
        self.assertTrue(self.clients[0].closed)
        self.assert_port_closed(port)

    def test_timing_logged_once_when_progress_is_seen_later(self):
        self.configure = lambda client: client.replies.__setitem__(
            (const.NS_MEDIA, "LOAD"),
            {"type": "MEDIA_STATUS",
             "status": [{"mediaSessionId": 99, "playerState": "PLAYING", "currentTime": 0}]})
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        self.assertEqual(self.timing_lines(), [])
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "PLAYING", "currentTime": 1.5}]})
        self.assertEqual(len(self.timing_lines()), 1)
        self.assertRegex(self.timing_lines()[0], r"^diop: timing load->playing=\d+ms currentTime>0=\d+ms$")
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "PLAYING", "currentTime": 2.5}]})
        self.assertEqual(len(self.timing_lines()), 1)
        session.stop()
        self.assertEqual(len(self.timing_lines()), 1)

    def test_timing_logged_once_with_none_when_the_cast_ends_before_progress(self):
        self.configure = lambda client: client.replies.__setitem__(
            (const.NS_MEDIA, "LOAD"),
            {"type": "MEDIA_STATUS",
             "status": [{"mediaSessionId": 99, "playerState": "PLAYING", "currentTime": 0}]})
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        self.assertEqual(self.timing_lines(), [])
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "IDLE", "idleReason": "INTERRUPTED"}]})
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(len(self.timing_lines()), 1)
        self.assertRegex(self.timing_lines()[0], r"^diop: timing load->playing=\d+ms currentTime>0=none$")

    def test_load_reply_with_idle_and_extended_loading_keeps_the_cast_alive(self):
        load_reply = {"type": "MEDIA_STATUS",
                      "status": [{"mediaSessionId": 1, "playerState": "IDLE", "currentTime": 0,
                                  "extendedStatus": {"playerState": "LOADING",
                                                     "mediaSessionId": 1}}]}
        self.configure = lambda client: client.replies.__setitem__((const.NS_MEDIA, "LOAD"), load_reply)
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        port = self.port_from_logs()
        self.assertEqual(session.status(), self.cast_status(const.STATE_LOADING, "first video.mp4"))
        self.assertEqual(self.state_log(), [const.STATE_CONNECTING, const.STATE_LAUNCHING,
                                            const.STATE_LOADING])
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="STOP"), [])
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP"), [])
        self.assertFalse(client.closed)
        socket.create_connection(("127.0.0.1", port), 0.5).close()
        self.assertEqual(self.timing_lines(), [])
        needle = "diop: ignoring media IDLE: extendedStatus playerState=LOADING"
        self.assertEqual(self.levels_of(needle), ["info"])
        self.assertFalse(session._idle_event.is_set())

        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 1, "playerState": "PLAYING", "currentTime": 1.5}]})
        self.assertEqual(session.status()["state"], const.STATE_PLAYING)
        self.assertEqual(len(self.timing_lines()), 1)
        self.assertRegex(self.timing_lines()[0], r"^diop: timing load->playing=\d+ms currentTime>0=\d+ms$")
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 1, "playerState": "IDLE", "idleReason": "FINISHED"}]})
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(len(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)

        second = self.make_session()
        second.start(self.path("first video.mp4"))
        second_client = self.clients[1]
        self.assertFalse(second._idle_event.is_set())
        second.stop()
        self.assertEqual(second.status()["state"], const.STATE_IDLE)
        order = [(namespace, payload.get("type")) for _, namespace, payload in second_client.requests]
        self.assertIn((const.NS_MEDIA, "STOP"), order)
        self.assertIn((const.NS_RECEIVER, "STOP"), order)
        self.assertLess(order.index((const.NS_MEDIA, "STOP")), order.index((const.NS_RECEIVER, "STOP")))

    def test_idle_with_extended_playing_moves_to_playing_and_records_progress(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "IDLE", "currentTime": 2.0,
                                 "extendedStatus": {"playerState": "PLAYING", "mediaSessionId": 99}}]})
        self.assertEqual(session.status()["state"], const.STATE_PLAYING)
        self.assertEqual(len(self.timing_lines()), 1)
        self.assertRegex(self.timing_lines()[0], r"^diop: timing load->playing=\d+ms currentTime>0=\d+ms$")
        self.assertEqual(self.levels_of("diop: ignoring media IDLE: extendedStatus playerState=PLAYING"),
                         ["info"])
        self.assertFalse(session._idle_event.is_set())

    def test_idle_with_extended_idle_still_tears_down(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "IDLE",
                                 "extendedStatus": {"playerState": "IDLE", "mediaSessionId": 99}}]})
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(len(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        self.assertTrue(client.closed)
        self.assertTrue(session._idle_event.is_set())
        self.assertEqual(self.levels_of("ignoring media IDLE"), [])

    def test_idle_reason_wins_over_a_stale_extended_playing(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "IDLE",
                                 "idleReason": "FINISHED",
                                 "extendedStatus": {"playerState": "PLAYING",
                                                    "mediaSessionId": 99}}]})
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(len(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        self.assertTrue(client.closed)
        self.assertTrue(session._idle_event.is_set())
        self.assertEqual(self.levels_of("ignoring media IDLE"), [])
        self.assertTrue(any("idle reason=FINISHED" in line for line in self.logs))

    def test_invalid_paths_are_rejected_before_any_connection(self):
        session = self.make_session()
        os.makedirs(self.path("folder"))
        for path in ("../first video.mp4", self.path("absent.mp4"), "sub/../first video.mp4",
                     "", self.path("folder"), ".hidden.mp4",
                     "smb://host/share/first video.mp4"):
            with self.subTest(path=path):
                with self.assertRaises(CastError):
                    session.start(path)
        self.assertEqual(session.status(), {"state": const.STATE_FAILED, "file": None,
                                            "path": None, "current_time": 0, "duration": None})
        self.assertEqual(self.clients, [])
        self.assertEqual(self.logs.count("diop: state idle -> failed"), 1)
        self.assertEqual(self.levels_of("diop: invalid path"), ["error"] * 7)

    def test_a_path_outside_the_roots_names_the_file_when_it_refuses(self):
        outside = tempfile.mkdtemp(prefix="diop-outside-")
        self.addCleanup(shutil.rmtree, outside, True)
        path = os.path.join(outside, "first video.mp4")
        with open(path, "wb") as handle:
            handle.write(b"0" * 16)
        session = self.make_session()
        with self.assertRaises(CastError) as context:
            session.start(path)
        self.assertEqual(str(context.exception),
                         "cannot cast first video.mp4: %s is not inside the library directory or "
                         "a Kodi video source" % path)
        self.assertEqual(session.status(), {"state": const.STATE_FAILED, "file": None,
                                            "path": None, "current_time": 0, "duration": None})
        self.assertEqual(self.levels_of("diop: invalid path"), ["error"])
        self.assertEqual(self.clients, [])

    def test_load_metadata_title_defaults_to_the_file_name(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        load = self.clients[0].payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["media"]["metadata"], {"metadataType": 0,
                                                      "title": "first video.mp4"})
        self.assertEqual(load["currentTime"], 0.0)

    def test_load_carries_the_given_title(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"), title="A Film")
        load = self.clients[0].payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["media"]["metadata"], {"metadataType": 0, "title": "A Film"})
        self.assertEqual(session.status()["file"], "first video.mp4")

    def test_start_time_rides_in_load_current_time_without_a_seek(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"), start_time=12.5)
        client = self.clients[0]
        load = client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["currentTime"], 12.5)
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="SEEK"), [])
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]["media"]
                         ["metadata"]["title"], "first video.mp4")
        self.assertIn("diop: casting first video.mp4 to 127.0.0.1, resuming at 12.5s", self.logs)

    def test_a_zero_start_time_logs_no_resuming(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"), start_time=0.0)
        self.assertIn("diop: casting first video.mp4 to 127.0.0.1", self.logs)
        self.assertEqual([line for line in self.logs if "resuming at" in line], [])

    def test_the_roots_callable_is_consulted_on_every_cast(self):
        second = tempfile.mkdtemp(prefix="diop-source-")
        self.addCleanup(shutil.rmtree, second, True)
        video = os.path.join(second, "film.mp4")
        with open(video, "wb") as handle:
            handle.write(b"0" * 16)
        roots = [self.tmpdir]
        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1", log=self.log,
                                 client_factory=self.factory, prepare=self.play_prepare,
                                 roots=lambda: list(roots))
        self.addCleanup(manager.stop)
        self.assertFalse(manager.cast(video)["ok"])
        self.assertEqual(self.clients, [])
        roots.append(second)
        self.assertEqual(manager.cast(video), ok_result())
        self.assertEqual(manager.status(), {"state": const.STATE_BUFFERING, "file": "film.mp4",
                                            "path": os.path.realpath(video),
                                            "current_time": 0, "duration": None})

    def test_stop_without_a_cast_is_a_no_op(self):
        session = self.make_session()
        session.stop()
        self.assertEqual(session.status()["state"], const.STATE_IDLE)
        self.assertEqual(self.clients, [])

    def test_an_mkv_is_served_as_the_library_file_with_range(self):
        mkv = b"source mkv bytes " * 256
        self.write_file("film.mkv", mkv)
        session = self.make_session()
        session.start(self.path("film.mkv"))
        client = self.clients[0]
        load = client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["media"]["contentType"], "video/x-matroska")
        match = re.match(r"^http://127\.0\.0\.1:(\d+)(/.+)$", load["media"]["contentId"])
        self.assertIsNotNone(match, load["media"]["contentId"])
        port, url_path = int(match.group(1)), match.group(2)
        self.assertTrue(url_path.endswith("/film.mkv"), url_path)

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", url_path)
        response = conn.getresponse()
        body = response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "video/x-matroska")
        self.assertEqual(body, mkv)
        conn.request("GET", url_path, headers={"Range": "bytes=10-19"})
        response = conn.getresponse()
        ranged = response.read()
        self.assertEqual(response.status, 206)
        self.assertEqual(ranged, mkv[10:20])

        session.stop()
        self.assertTrue(os.path.exists(self.path("film.mkv")))

    def test_refusal_fails_the_cast_without_touching_the_receiver(self):
        self.write_file("film.mkv", b"source mkv bytes")
        message = ("cannot cast film.mkv: audio codec DTS is not supported by the TV and diop "
                   "does not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis and FLAC are)")

        def prepare(path, ffmpeg=None, log=None):
            raise format.FormatError(message)

        session = self.make_session(prepare=prepare)
        with self.assertRaises(CastError) as context:
            session.start(self.path("film.mkv"))
        self.assertEqual(str(context.exception), message)
        self.assertEqual(session.status(), self.cast_status(const.STATE_FAILED, "film.mkv"))
        self.assertEqual(self.clients, [])
        self.assertEqual(self.levels_of("diop: cast failed: " + message), ["error"])
        self.assertEqual([line for line in self.logs if line.startswith("diop: serving ")], [])

    def test_stop_during_prepare_leaves_idle_with_nothing_sent(self):
        self.write_file("film.mkv", b"source mkv bytes")
        entered = threading.Event()
        gate = threading.Event()
        session = self.make_session(prepare=self.gated_prepare(entered, gate))
        errors = []

        def run():
            try:
                session.start(self.path("film.mkv"))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(entered.wait(3.0))
        session.stop()
        gate.set()
        thread.join(5.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], CastError)
        self.assertEqual(str(errors[0]), "cast aborted")
        self.assertEqual(session.status(), self.cast_status(const.STATE_IDLE, "film.mkv"))
        self.assertEqual(self.clients, [])
        self.assertEqual([line for line in self.logs if line.startswith("diop: serving ")], [])
        self.assertEqual(self.levels_of("diop: cast aborted: cast aborted"), ["info"])

    def test_status_carries_the_path_and_the_reported_position_and_duration(self):
        session = self.make_session()
        self.assertEqual(session.status(), self.idle_status())
        session.start(self.path("first video.mp4"))
        status = session.status()
        self.assertEqual(status["path"], self.real_path("first video.mp4"))
        self.assertEqual(status["current_time"], 0)
        self.assertIsNone(status["duration"])
        client = self.clients[0]
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "PLAYING",
                                 "currentTime": 12.5, "media": {"duration": 60.0}}]})
        status = session.status()
        self.assertEqual(status["state"], const.STATE_PLAYING)
        self.assertEqual(status["current_time"], 12.5)
        self.assertEqual(status["duration"], 60.0)
        self.assertEqual(status["path"], self.real_path("first video.mp4"))
        client.emit({"type": "MEDIA_STATUS",
                     "status": [{"mediaSessionId": 99, "playerState": "PLAYING",
                                 "currentTime": 2.0}]})
        status = session.status()
        self.assertEqual(status["current_time"], 2.0)
        self.assertEqual(status["duration"], 60.0)

    def test_pause_resume_and_seek_send_the_media_commands(self):
        session = self.make_session()
        for call, args in (("pause", ()), ("resume", ()), ("seek", (10.0,))):
            with self.subTest(before_start=call):
                with self.assertRaises(CastError):
                    getattr(session, call)(*args)
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        session.pause()
        session.resume()
        session.seek(42.5)
        for kind, extra in (("PAUSE", {}), ("PLAY", {}), ("SEEK", {"currentTime": 42.5})):
            with self.subTest(kind=kind):
                payload = client.payloads(namespace=const.NS_MEDIA, kind=kind)[0]
                self.assertEqual(payload["mediaSessionId"], 99)
                for key, value in extra.items():
                    self.assertEqual(payload[key], value)
                self.assertIn(((const.NS_MEDIA, kind), const.MEDIA_COMMAND_TIMEOUT),
                              client.request_timeouts)
                self.assertEqual([item[0] for item in client.requests
                                  if item[2].get("type") == kind], ["transport-1"])

    def test_a_cast_without_a_stub_serves_no_stub_and_keeps_the_duration(self):
        session = self.make_session(prepare=self.duration_prepare(60.0))
        result = session.start(self.path("first video.mp4"), stub=False)
        self.assertEqual(result, {"stub_url": None, "duration": 60.0})
        self.assertIsNone(session._stub_server)
        self.assertIsNone(session._stub_url)
        self.assertEqual([line for line in self.logs if "stub" in line], [])
        content_id = self.clients[0].payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(self.get(content_id["media"]["contentId"])[0], 200)

    def test_a_cast_without_a_stub_and_without_a_duration_says_nothing_about_a_stub(self):
        session = self.make_session()
        result = session.start(self.path("first video.mp4"), stub=False)
        self.assertEqual(result, {"stub_url": None, "duration": None})
        self.assertEqual([line for line in self.logs if "stub" in line], [])

    def test_a_prepared_cast_does_not_call_the_prepare_seam(self):
        seen = []

        def prepare(path, ffmpeg=None, log=None):
            seen.append(path)
            raise AssertionError("the prepare seam must not run for a prepared cast")

        self.write_file("film.mkv", b"mkv bytes")
        session = CastSession(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1", log=self.log,
                              client_factory=self.factory, prepare=prepare,
                              kodi_player=self.kodi_player)
        self.addCleanup(session.stop)
        path = self.path("film.mkv")
        prepared = format.Prepared(path, "video/x-matroska", 42.0)
        result = session.start(path, prepared=prepared)
        self.assertEqual(seen, [])
        self.assertEqual(result["duration"], 42.0)
        load = self.clients[0].payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["media"]["contentType"], "video/x-matroska")
        stub_lines = [line for line in self.logs if line.startswith("diop: serving the stub")]
        self.assertEqual(len(stub_lines), 1)
        self.assertTrue(stub_lines[0].endswith("(42.0s)"), stub_lines[0])


class SessionManagerTransportTest(SessionCase):
    """SessionManager's pause/resume/seek wrappers: the active session's transport surface."""

    def test_the_transport_wrappers_need_a_loaded_cast(self):
        manager = self.make_manager()
        for call, args in (("pause", ()), ("resume", ()), ("seek", (10.0,))):
            with self.subTest(call=call):
                reply = getattr(manager, call)(*args)
                self.assertFalse(reply["ok"])
                self.assertIsInstance(reply["error"], str)
                self.assertTrue(reply["error"])

    def test_the_transport_wrappers_forward_to_the_active_session(self):
        manager = self.make_manager()
        self.assertEqual(manager.cast(self.path("first video.mp4")), ok_result())
        client = self.clients[0]
        self.assertEqual(manager.pause(), {"ok": True})
        self.assertEqual(manager.resume(), {"ok": True})
        self.assertEqual(manager.seek(12.5), {"ok": True})
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="PAUSE")[0]
                         ["mediaSessionId"], 99)
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="PLAY")[0]
                         ["mediaSessionId"], 99)
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="SEEK")[0]
                         ["currentTime"], 12.5)

    def test_a_cast_error_from_the_session_becomes_a_failed_reply(self):
        self.configure = lambda client: client.replies.__setitem__(
            (const.NS_MEDIA, "PAUSE"), CastError("PAUSE failed: there is no media session"))
        manager = self.make_manager()
        self.assertEqual(manager.cast(self.path("first video.mp4")), ok_result())
        self.assertEqual(manager.pause(),
                         {"ok": False, "error": "PAUSE failed: there is no media session"})
        self.assertEqual(self.levels_of("diop: pause failed: PAUSE failed: there is no media "
                                        "session"), ["error"])


class SessionManagerCastTest(SessionCase):
    """SessionManager: a duplicate cast coalesces into the active one, another cast replaces it."""

    def cast_in_thread(self, manager, results, *args, **kwargs):
        thread = threading.Thread(target=lambda: results.append(manager.cast(*args, **kwargs)),
                                  daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5.0)
        return thread

    def test_a_duplicate_while_the_first_cast_prepares_waits_and_gets_no_stub_url(self):
        entered = threading.Event()
        gate = threading.Event()
        manager = self.make_manager(prepare=self.gated_prepare(entered, gate, duration=60.0))
        path = self.path("first video.mp4")
        firsts = []
        duplicates = []
        first = self.cast_in_thread(manager, firsts, path)
        self.assertTrue(entered.wait(3.0))
        self.cast_in_thread(manager, duplicates, path)
        self.assertTrue(wait_for(lambda: any("coalesced" in line for line in self.logs)))
        gate.set()
        first.join(5.0)
        self.assertTrue(wait_for(lambda: len(duplicates) == 1))

        self.assertEqual(len(firsts), 1)
        self.assertTrue(firsts[0]["ok"])
        self.assertRegex(firsts[0]["stub_url"],
                         r"^http://127\.0\.0\.1:\d+/[0-9a-f]{32}/stub\.wav$")
        self.assertEqual(firsts[0]["duration"], 60.0)
        self.assertEqual(duplicates, [{"ok": True}])
        self.assertEqual(len(self.clients), 1)
        client = self.clients[0]
        self.assertFalse(client.closed)
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP"), [])
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]["media"]
                         ["contentId"].count("first%20video.mp4"), 1)
        self.assertEqual(self.levels_of("diop: duplicate cast of first video.mp4 coalesced"),
                         ["info"])
        self.assertEqual(manager.status(), self.cast_status(const.STATE_BUFFERING,
                                                           "first video.mp4"))

    def test_a_duplicate_of_the_active_cast_returns_immediately_without_a_stub_url(self):
        manager = self.make_manager(prepare=self.duration_prepare(60.0))
        path = self.path("first video.mp4")
        first = manager.cast(path)
        self.assertTrue(first["ok"])
        self.assertIsNotNone(first["stub_url"])
        client = self.clients[0]
        started = time.monotonic()
        self.assertEqual(manager.cast(path), {"ok": True})
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(len(self.clients), 1)
        self.assertFalse(client.closed)
        self.assertEqual(client.payloads(namespace=const.NS_RECEIVER, kind="STOP"), [])
        self.assertEqual(manager.status(), self.cast_status(const.STATE_BUFFERING,
                                                           "first video.mp4"))
        self.assertEqual(self.levels_of("diop: duplicate cast of first video.mp4 coalesced"),
                         ["info"])

    def test_a_duplicate_after_the_cast_ended_starts_a_new_cast(self):
        manager = self.make_manager(prepare=self.duration_prepare(60.0))
        path = self.path("first video.mp4")
        first = manager.cast(path)
        self.clients[0].emit({"type": "MEDIA_STATUS",
                              "status": [{"mediaSessionId": 99, "playerState": "IDLE",
                                          "idleReason": "FINISHED"}]})
        self.assertTrue(wait_for(lambda: manager.status()["state"] == const.STATE_IDLE))
        second = manager.cast(path)
        self.assertTrue(second["ok"])
        self.assertRegex(second["stub_url"],
                         r"^http://127\.0\.0\.1:\d+/[0-9a-f]{32}/stub\.wav$")
        self.assertNotEqual(second["stub_url"], first["stub_url"])
        self.assertEqual(len(self.clients), 2)
        self.assertEqual([line for line in self.logs if "coalesced" in line], [])
        self.assertEqual(self.levels_of("diop: replacing the active cast with first video.mp4"),
                         ["info"])
        self.assertEqual(manager.status(), self.cast_status(const.STATE_BUFFERING,
                                                           "first video.mp4"))

    def test_a_duplicate_of_a_cast_that_fails_gets_the_same_failure(self):
        entered = threading.Event()
        gate = threading.Event()
        message = ("cannot cast first video.mp4: audio codec DTS is not supported by the TV and "
                   "diop does not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis and FLAC are)")
        manager = self.make_manager(
            prepare=self.gated_prepare(entered, gate, failing=message))
        path = self.path("first video.mp4")
        firsts = []
        duplicates = []
        first = self.cast_in_thread(manager, firsts, path)
        self.assertTrue(entered.wait(3.0))
        self.cast_in_thread(manager, duplicates, path)
        self.assertTrue(wait_for(lambda: any("coalesced" in line for line in self.logs)))
        gate.set()
        first.join(5.0)
        self.assertTrue(wait_for(lambda: len(duplicates) == 1))

        self.assertEqual(firsts, [{"ok": False, "error": message}])
        self.assertEqual(duplicates, [{"ok": False, "error": message}])
        self.assertEqual(self.clients, [])
        self.assertEqual(self.levels_of("diop: cast of first video.mp4 failed: " + message),
                         ["error"])
        self.assertEqual(manager.status(), self.idle_status())

    def test_a_cast_of_another_file_while_preparing_aborts_the_first_and_starts_the_second(self):
        self.write_file("second.mp4")
        entered = threading.Event()
        gate = threading.Event()
        manager = self.make_manager(prepare=self.gated_prepare(entered, gate))
        first_path = self.path("first video.mp4")
        firsts = []
        first = self.cast_in_thread(manager, firsts, first_path)
        self.assertTrue(entered.wait(3.0))
        second = manager.cast(self.path("second.mp4"))
        self.assertEqual(second, ok_result())
        gate.set()
        first.join(5.0)

        self.assertEqual(len(firsts), 1)
        self.assertFalse(firsts[0]["ok"])
        self.assertIn("aborted", firsts[0]["error"])
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(manager.status(), self.cast_status(const.STATE_BUFFERING, "second.mp4"))
        self.assertEqual(self.levels_of("diop: replacing the active cast with second.mp4"),
                         ["info"])
        aborted = "diop: cast of first video.mp4 aborted: %s" % firsts[0]["error"]
        self.assertEqual(self.levels_of(aborted), ["info"])
        self.assertEqual([line for line in self.logs if "coalesced" in line], [])
        self.assertEqual([line for line in self.logs
                          if line.startswith("diop: serving the stub")], [])

    def test_the_same_file_at_another_start_time_supersedes_the_preparing_cast(self):
        entered = threading.Event()
        gate = threading.Event()
        manager = self.make_manager(prepare=self.gated_prepare(entered, gate))
        path = self.path("first video.mp4")
        firsts = []
        first = self.cast_in_thread(manager, firsts, path)
        self.assertTrue(entered.wait(3.0))
        second = manager.cast(path, start_time=30.0)
        self.assertTrue(second["ok"])
        gate.set()
        first.join(5.0)

        self.assertEqual(len(firsts), 1)
        self.assertIn("aborted", firsts[0]["error"])
        self.assertEqual(len(self.clients), 1)
        load = self.clients[0].payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["currentTime"], 30.0)
        self.assertEqual(self.levels_of("diop: replacing the active cast with first video.mp4"),
                         ["info"])


class StubPlayerTest(SessionCase):
    """The silent stub server, the start result and the Kodi <-> cast mirror."""

    def start_with_duration(self, duration=0.5):
        session = self.make_session(prepare=self.duration_prepare(duration))
        result = session.start(self.path("first video.mp4"))
        return session, result

    def emit_state(self, client, player_state, **extra):
        status = {"mediaSessionId": 99, "playerState": player_state}
        status.update(extra)
        client.emit({"type": "MEDIA_STATUS", "status": [status]})

    def test_start_returns_the_stub_url_and_the_duration(self):
        session, result = self.start_with_duration(60.0)
        stub_url = result["stub_url"]
        self.assertRegex(stub_url, r"^http://127\.0\.0\.1:\d+/[0-9a-f]{32}/stub\.wav$")
        self.assertEqual(result["duration"], 60.0)
        message = "diop: serving the stub for first video.mp4 at %s (60.0s)" % stub_url
        self.assertEqual(self.levels_of(message), ["info"])

    def test_the_stub_url_serves_the_silent_wav(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        expected = stub.wav_header(4000) + stub.SILENCE_BYTE * 4000
        status, headers, body = self.get(stub_url)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "audio/wav")
        self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(headers.get("Content-Length"), str(len(expected)))
        self.assertEqual(body, expected)

        status, headers, body = self.get(stub_url, method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Length"), str(len(expected)))
        self.assertEqual(body, b"")

        status, headers, body = self.get(stub_url, headers={"Range": "bytes=44-53"})
        self.assertEqual(status, 206)
        self.assertEqual(headers.get("Content-Range"), "bytes 44-53/%d" % len(expected))
        self.assertEqual(body, stub.SILENCE_BYTE * 10)

    def test_the_media_server_still_serves_the_real_file(self):
        session, result = self.start_with_duration(0.5)
        content_id = self.clients[0].payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]["media"]["contentId"]
        self.assertTrue(content_id.endswith("/first%20video.mp4"), content_id)
        self.assertNotEqual(content_id, result["stub_url"])
        status, headers, body = self.get(content_id)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "video/mp4")
        self.assertEqual(body, b"0" * 4096)

    def test_teardown_stops_the_stub_server(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        self.assertTrue(self.reachable(stub_url))
        session.stop()
        self.assertFalse(self.reachable(stub_url))
        self.assert_port_closed(self.stub_port(stub_url))

    def test_the_prepared_duration_wins_over_the_caller_duration(self):
        session = self.make_session(prepare=self.duration_prepare(60.0))
        result = session.start(self.path("first video.mp4"), duration=30.0)
        self.assertEqual(result["duration"], 60.0)
        stub_lines = [line for line in self.logs if line.startswith("diop: serving the stub")]
        self.assertEqual(len(stub_lines), 1)
        self.assertTrue(stub_lines[0].endswith("(60.0s)"), stub_lines[0])

    def test_the_caller_duration_is_used_when_the_probed_one_is_unknown(self):
        session = self.make_session()
        result = session.start(self.path("first video.mp4"), duration=30.0)
        self.assertEqual(result["duration"], 30.0)
        self.assertIsNotNone(result["stub_url"])
        self.assertEqual(self.get(result["stub_url"])[0], 200)

    def test_without_a_duration_there_is_no_stub_player(self):
        session = self.make_session()
        result = session.start(self.path("first video.mp4"))
        self.assertEqual(result, {"stub_url": None, "duration": None})
        needle = "diop: no stub player for first video.mp4: its duration is unknown"
        self.assertEqual(self.levels_of(needle), ["info"])
        self.assertEqual([line for line in self.logs if "serving the stub" in line], [])
        self.assertIsNone(session._stub_server)
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        self.emit_state(client, "PAUSED")
        session.stop()
        self.assertEqual(self.kodi_player.calls, [])

    def test_manager_cast_reports_the_stub_url_and_the_duration(self):
        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1", log=self.log,
                                 client_factory=self.factory, prepare=self.duration_prepare(0.5),
                                 kodi_player=self.kodi_player)
        self.addCleanup(manager.stop)
        result = manager.cast(self.path("first video.mp4"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["duration"], 0.5)
        self.assertRegex(result["stub_url"], r"^http://127\.0\.0\.1:\d+/[0-9a-f]{32}/stub\.wav$")
        self.assertEqual(self.get(result["stub_url"])[0], 200)

    def test_a_cast_pause_pauses_kodi_once(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        self.assertEqual(self.kodi_player.calls, [])
        self.emit_state(client, "PAUSED")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))
        self.emit_state(client, "PAUSED")
        self.assertEqual(self.kodi_player.calls, [("pause", stub_url)])

    def test_a_cast_resume_from_paused_resumes_kodi(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        self.emit_state(client, "PAUSED")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))
        self.emit_state(client, "PLAYING")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause", "resume"]))
        self.assertEqual(self.kodi_player.urls(), [stub_url, stub_url])

    def test_buffering_and_the_first_playing_touch_no_kodi_player(self):
        session, result = self.start_with_duration(0.5)
        client = self.clients[0]
        self.emit_state(client, "BUFFERING")
        self.emit_state(client, "PLAYING")
        self.assertEqual(self.kodi_player.calls, [])

    def test_a_cast_resume_through_buffering_resumes_kodi_once(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PAUSED")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))
        self.emit_state(client, "BUFFERING")
        self.assertEqual(self.kodi_player.calls, [("pause", stub_url)])
        self.emit_state(client, "PLAYING")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause", "resume"]))
        self.emit_state(client, "PLAYING")
        self.emit_state(client, "BUFFERING")
        self.assertEqual(self.kodi_player.calls, [("pause", stub_url), ("resume", stub_url)])

    def test_a_kodi_failure_is_logged_at_warning(self):
        session, result = self.start_with_duration(0.5)

        def broken(url):
            raise RuntimeError("kaboom")

        self.kodi_player.pause = broken
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        self.emit_state(client, "PAUSED")
        self.assertTrue(wait_for(lambda: self.levels_of("diop: kodi pause failed") == ["warning"]))
        line = [message for message in self.logs if "diop: kodi pause failed" in message][0]
        self.assertIn("kaboom", line)

    def test_cast_idle_calls_kodi_stop_before_the_stub_server_closes(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        self.kodi_player.observe = self.reachable
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        self.emit_state(client, "IDLE", idleReason="FINISHED")
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(self.kodi_player.calls, [("stop", stub_url)])
        self.assertEqual(self.kodi_player.observed, [("stop", True)])
        self.assertFalse(self.reachable(stub_url))

    def test_stop_calls_kodi_stop_once(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        self.kodi_player.observe = self.reachable
        session.stop()
        self.assertEqual(self.kodi_player.calls, [("stop", stub_url)])
        self.assertEqual(self.kodi_player.observed, [("stop", True)])
        session.stop()
        self.assertEqual(self.kodi_player.calls, [("stop", stub_url)])

    def test_a_lost_connection_calls_kodi_stop_once(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        self.clients[0].disconnect("heartbeat timeout")
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_FAILED))
        self.assertEqual(self.kodi_player.calls, [("stop", stub_url)])

    def test_a_session_without_a_stub_never_touches_kodi(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        self.emit_state(client, "PAUSED")
        self.emit_state(client, "IDLE", idleReason="CANCELLED")
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(self.kodi_player.calls, [])

    def test_a_session_without_a_kodi_player_is_tolerated(self):
        session = self.make_session(prepare=self.duration_prepare(0.5), kodi_player=None)
        result = session.start(self.path("first video.mp4"))
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        self.emit_state(client, "PAUSED")
        session.kodi_event("resumed", result["stub_url"])
        self.assertTrue(wait_for(lambda: client.payloads(namespace=const.NS_MEDIA, kind="PLAY")))
        session.stop()
        self.assertEqual(session.status()["state"], const.STATE_IDLE)
        self.assertEqual([line for line in self.logs if "failed" in line], [])

    def test_kodi_paused_sends_a_media_pause_request(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        session.kodi_event("paused", stub_url)
        self.assertTrue(wait_for(lambda: client.payloads(namespace=const.NS_MEDIA, kind="PAUSE")))
        pause = client.payloads(namespace=const.NS_MEDIA, kind="PAUSE")[0]
        self.assertEqual(pause["mediaSessionId"], 99)
        self.assertIn(((const.NS_MEDIA, "PAUSE"), const.MEDIA_COMMAND_TIMEOUT), client.request_timeouts)
        self.assertEqual([item[0] for item in client.requests if item[2].get("type") == "PAUSE"],
                         ["transport-1"])
        # The answering MEDIA_STATUS pauses Kodi once and does not loop the mirror.
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))
        self.assertEqual(self.kodi_player.urls(), [stub_url])

    def test_kodi_resumed_while_the_cast_is_paused_sends_a_play(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PAUSED")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))
        session.kodi_event("resumed", stub_url)
        self.assertTrue(wait_for(lambda: client.payloads(namespace=const.NS_MEDIA, kind="PLAY")))
        play = client.payloads(namespace=const.NS_MEDIA, kind="PLAY")[0]
        self.assertEqual(play["mediaSessionId"], 99)
        self.assertIn(((const.NS_MEDIA, "PLAY"), const.MEDIA_COMMAND_TIMEOUT), client.request_timeouts)
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause", "resume"]))

    def test_kodi_resumed_after_a_buffering_that_followed_a_pause_sends_a_play(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PAUSED")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))
        self.emit_state(client, "BUFFERING")
        session.kodi_event("resumed", stub_url)
        self.assertTrue(wait_for(lambda: client.payloads(namespace=const.NS_MEDIA, kind="PLAY")))
        self.assertEqual(len(client.payloads(namespace=const.NS_MEDIA, kind="PLAY")), 1)

    def test_kodi_resumed_after_the_cast_resumed_sends_nothing(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PAUSED")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))
        self.emit_state(client, "BUFFERING")
        self.emit_state(client, "PLAYING")
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause", "resume"]))
        session.kodi_event("resumed", stub_url)
        session.kodi_event("started", stub_url)
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="PLAY"), [])
        self.assertEqual(self.kodi_player.kinds(), ["pause", "resume"])

    def test_kodi_started_while_the_cast_is_paused_sends_a_play(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PAUSED")
        session.kodi_event("started", stub_url)
        self.assertTrue(wait_for(lambda: client.payloads(namespace=const.NS_MEDIA, kind="PLAY")))
        self.assertEqual(len(client.payloads(namespace=const.NS_MEDIA, kind="PLAY")), 1)

    def test_kodi_started_or_resumed_while_the_cast_plays_sends_nothing(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        session.kodi_event("started", stub_url)
        session.kodi_event("resumed", stub_url)
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="PLAY"), [])
        self.assertEqual(self.kodi_player.calls, [])

    def test_kodi_stopped_stops_the_cast(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        session.kodi_event("stopped", stub_url)
        self.assertEqual(self.logs.count("diop: stub stopped, stopping the cast"), 1)
        self.assertEqual(self.levels_of("diop: stub stopped, stopping the cast"), ["info"])
        self.assertEqual(session.status()["state"], const.STATE_STOPPING)
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(len(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        self.assertEqual(self.kodi_player.calls, [("stop", stub_url)])
        self.assertFalse(self.reachable(stub_url))
        session.kodi_event("ended", stub_url)
        self.assertEqual(self.kodi_player.calls, [("stop", stub_url)])
        self.assertEqual(session.status()["state"], const.STATE_IDLE)

    def test_kodi_ended_stops_the_cast(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        session.kodi_event("ended", stub_url)
        self.assertEqual(self.logs.count("diop: stub ended, stopping the cast"), 1)
        self.assertEqual(self.levels_of("diop: stub ended, stopping the cast"), ["info"])
        self.assertTrue(wait_for(lambda: session.status()["state"] == const.STATE_IDLE))
        self.assertEqual(len(client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        self.assertEqual(self.kodi_player.calls, [("stop", stub_url)])

    def test_a_kodi_event_for_another_url_is_ignored(self):
        session, result = self.start_with_duration(0.5)
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        session.kodi_event("paused", "http://127.0.0.1:1/deadbeef/stub.wav")
        session.kodi_event("stopped", "file:///media/movies/film.mp4")
        self.assertEqual(client.payloads(namespace=const.NS_MEDIA, kind="PAUSE"), [])
        self.assertEqual(session.status()["state"], const.STATE_PLAYING)
        self.assertEqual(self.kodi_player.calls, [])

    def test_kodi_events_before_the_stub_exists_are_ignored(self):
        session = self.make_session()
        session.kodi_event("paused", "http://127.0.0.1:1/abc/stub.wav")
        session.kodi_event("stopped", "http://127.0.0.1:1/abc/stub.wav")
        self.assertEqual(session.status(), self.idle_status())
        self.assertEqual(self.clients, [])
        self.assertEqual(self.kodi_player.calls, [])

    def test_kodi_events_after_teardown_are_ignored(self):
        session, result = self.start_with_duration(0.5)
        stub_url = result["stub_url"]
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        session.stop()
        requests_before = len(client.requests)
        for kind in ("paused", "resumed", "started", "stopped", "ended"):
            with self.subTest(kind=kind):
                session.kodi_event(kind, stub_url)
        self.assertEqual(len(client.requests), requests_before)
        self.assertEqual(session.status()["state"], const.STATE_IDLE)
        self.assertEqual(self.kodi_player.kinds().count("stop"), 1)
        self.assertEqual([line for line in self.logs
                          if line.startswith("diop: media PLAY")
                          or line.startswith("diop: media PAUSE")], [])

    def test_manager_forwards_kodi_events_to_the_active_session(self):
        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1", log=self.log,
                                 client_factory=self.factory, prepare=self.duration_prepare(0.5),
                                 kodi_player=self.kodi_player)
        self.addCleanup(manager.stop)
        manager.kodi_event("paused", "http://127.0.0.1:1/abc/stub.wav")
        result = manager.cast(self.path("first video.mp4"))
        client = self.clients[0]
        self.emit_state(client, "PLAYING")
        manager.kodi_event("paused", result["stub_url"])
        self.assertTrue(wait_for(lambda: client.payloads(namespace=const.NS_MEDIA, kind="PAUSE")))
        self.assertTrue(wait_for(lambda: self.kodi_player.kinds() == ["pause"]))


if __name__ == "__main__":
    unittest.main()
