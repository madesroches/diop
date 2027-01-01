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
from cast import CastError
from session import CastSession, SessionManager

CONTENT_ID_PORT = re.compile(r"http://127\.0\.0\.1:(\d+)/")


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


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


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="diop-session-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.write_file("first video.mp4")
        self.logs = []
        self.log_levels = []
        self.clients = []
        self.configure = None

    def write_file(self, name, content=b"0" * 4096):
        path = os.path.join(self.tmpdir, name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def path(self, name):
        """The absolute path of a file inside the temp library directory."""
        return os.path.join(self.tmpdir, name)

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

    def play_prepare(self, path, ffmpeg=None, log=None, should_abort=None):
        """A passthrough prepare: serve the library file as-is, like the extension fallback."""
        return format.Prepared(path, const.content_type_for(os.path.basename(path)), None)

    def remux_prepare(self, content=b"remuxed bytes", temp_dirs=None):
        """A prepare that writes a remuxed file into its own temp dir, like a real remux."""
        def prepare(path, ffmpeg=None, log=None, should_abort=None):
            temp_dir = tempfile.mkdtemp(prefix="diop-remux-")
            if temp_dirs is not None:
                temp_dirs.append(temp_dir)
            destination = os.path.join(temp_dir,
                                       os.path.splitext(os.path.basename(path))[0] + ".mp4")
            with open(destination, "wb") as handle:
                handle.write(content)
            return format.Prepared(destination, "video/mp4", temp_dir)
        return prepare

    def make_session(self, prepare=None):
        session = CastSession(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1",
                              log=self.log, client_factory=self.factory,
                              prepare=prepare or self.play_prepare)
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

    def test_start_to_idle_closes_server_and_sends_receiver_stop(self):
        session = self.make_session()
        session.start(self.path("first video.mp4"))
        client = self.clients[0]
        port = self.port_from_logs()
        self.assertEqual(session.status(), {"state": const.STATE_BUFFERING, "file": "first video.mp4"})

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
        self.assertEqual(results, [None])
        self.assertEqual(session.status(), {"state": const.STATE_BUFFERING, "file": "first video.mp4"})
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
        self.assertEqual(session.status(), {"state": const.STATE_FAILED, "file": "first video.mp4"})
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
        self.assertEqual(manager.cast(self.path("first video.mp4")), {"ok": True})
        first_client = self.clients[0]
        self.assertEqual(manager.status(), {"state": const.STATE_BUFFERING, "file": "first video.mp4"})
        self.assertEqual(manager.cast(self.path("second.mp4")), {"ok": True})
        self.assertTrue(first_client.closed)
        self.assertEqual(len(first_client.payloads(namespace=const.NS_RECEIVER, kind="STOP")), 1)
        self.assertEqual(len(self.clients), 2)
        self.assertEqual(manager.status(), {"state": const.STATE_BUFFERING, "file": "second.mp4"})
        self.assertEqual(manager.stop(), {"ok": True})
        self.assertEqual(manager.status(), {"state": const.STATE_IDLE, "file": None})
        self.assertTrue(self.clients[1].closed)

    def test_manager_forwards_the_ffmpeg_path_to_prepare(self):
        seen = []

        def prepare(path, ffmpeg=None, log=None, should_abort=None):
            seen.append(ffmpeg)
            return format.Prepared(path, const.content_type_for(os.path.basename(path)), None)

        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1",
                                 log=self.log, client_factory=self.factory,
                                 ffmpeg="/custom/ffmpeg", prepare=prepare)
        self.addCleanup(manager.stop)
        self.assertEqual(manager.cast(self.path("first video.mp4")), {"ok": True})
        self.assertEqual(seen, ["/custom/ffmpeg"])

    def test_stop_while_the_previous_session_is_stopping_aborts_the_new_cast(self):
        self.write_file("second.mp4")
        manager = SessionManager(self.tmpdir, "127.0.0.1", bind_host="127.0.0.1",
                                 log=self.log, client_factory=self.factory,
                                 prepare=self.play_prepare)
        self.addCleanup(manager.stop)
        self.assertEqual(manager.cast(self.path("first video.mp4")), {"ok": True})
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
        self.assertEqual(manager.status(), {"state": const.STATE_IDLE, "file": None})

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
        self.assertEqual(session.status(), {"state": const.STATE_LOADING, "file": "first video.mp4"})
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
        self.assertEqual(session.status(), {"state": const.STATE_FAILED, "file": None})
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
        self.assertEqual(session.status(), {"state": const.STATE_FAILED, "file": None})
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
        self.assertEqual(manager.cast(video), {"ok": True})
        self.assertEqual(manager.status(), {"state": const.STATE_BUFFERING, "file": "film.mp4"})

    def test_stop_without_a_cast_is_a_no_op(self):
        session = self.make_session()
        session.stop()
        self.assertEqual(session.status()["state"], const.STATE_IDLE)
        self.assertEqual(self.clients, [])

    def test_remuxed_file_is_served_and_removed_on_stop(self):
        self.write_file("film.mkv", b"source mkv bytes")
        remuxed = b"remuxed bytes " * 512
        temp_dirs = []
        session = self.make_session(prepare=self.remux_prepare(remuxed, temp_dirs))
        session.start(self.path("film.mkv"))
        client = self.clients[0]
        load = client.payloads(namespace=const.NS_MEDIA, kind="LOAD")[0]
        self.assertEqual(load["media"]["contentType"], "video/mp4")
        match = re.match(r"^http://127\.0\.0\.1:(\d+)(/.+)$", load["media"]["contentId"])
        self.assertIsNotNone(match, load["media"]["contentId"])
        port, url_path = int(match.group(1)), match.group(2)
        self.assertTrue(url_path.endswith("/film.mp4"), url_path)

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", url_path)
        response = conn.getresponse()
        body = response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "video/mp4")
        self.assertEqual(body, remuxed)
        conn.request("GET", url_path, headers={"Range": "bytes=10-19"})
        response = conn.getresponse()
        ranged = response.read()
        self.assertEqual(response.status, 206)
        self.assertEqual(ranged, remuxed[10:20])

        session.stop()
        self.assertEqual(len(temp_dirs), 1)
        self.assertFalse(os.path.exists(temp_dirs[0]))
        self.assertTrue(os.path.exists(os.path.join(self.tmpdir, "film.mkv")))

    def test_a_failed_cast_after_a_remux_removes_the_temp_dir(self):
        self.write_file("film.mkv", b"source mkv bytes")
        temp_dirs = []
        self.configure = lambda client: client.replies.__setitem__(
            (const.NS_MEDIA, "LOAD"), CastError("LOAD failed: INVALID_PARAMS"))
        session = self.make_session(prepare=self.remux_prepare(b"remuxed bytes", temp_dirs))
        with self.assertRaises(CastError):
            session.start(self.path("film.mkv"))
        self.assertEqual(session.status()["state"], const.STATE_FAILED)
        self.assertEqual(len(temp_dirs), 1)
        self.assertFalse(os.path.exists(temp_dirs[0]))

    def test_refusal_fails_the_cast_without_touching_the_receiver(self):
        self.write_file("film.mkv", b"source mkv bytes")
        message = ("cannot cast film.mkv: subtitle codec PGS is not supported by the TV "
                   "(only SRT and WebVTT text subtitles are)")

        def prepare(path, ffmpeg=None, log=None, should_abort=None):
            raise format.FormatError(message)

        session = self.make_session(prepare=prepare)
        with self.assertRaises(CastError) as context:
            session.start(self.path("film.mkv"))
        self.assertEqual(str(context.exception), message)
        self.assertEqual(session.status(), {"state": const.STATE_FAILED, "file": "film.mkv"})
        self.assertEqual(self.clients, [])
        self.assertEqual(self.levels_of("diop: cast failed: " + message), ["error"])
        self.assertEqual([line for line in self.logs if line.startswith("diop: serving ")], [])

    def test_abort_during_remux_leaves_idle_with_nothing_sent(self):
        self.write_file("film.mkv", b"source mkv bytes")
        entered = threading.Event()
        gate = threading.Event()
        aborts = []

        def prepare(path, ffmpeg=None, log=None, should_abort=None):
            entered.set()
            gate.wait(5.0)
            aborts.append(should_abort())
            raise format.FormatError("cannot cast film.mkv: cast aborted while remuxing")

        session = self.make_session(prepare=prepare)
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
        self.assertEqual(str(errors[0]), "cannot cast film.mkv: cast aborted while remuxing")
        self.assertEqual(aborts, [True])
        self.assertEqual(session.status(), {"state": const.STATE_IDLE, "file": "film.mkv"})
        self.assertEqual(self.clients, [])
        self.assertEqual([line for line in self.logs if line.startswith("diop: serving ")], [])
        self.assertTrue(any(line.startswith("diop: cast aborted: cannot cast film.mkv")
                            for line in self.logs))


if __name__ == "__main__":
    unittest.main()
