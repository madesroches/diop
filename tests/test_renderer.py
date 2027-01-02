import base64
import http.client
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ElementTree
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import const
import format
import portability  # noqa: E402
import upnp
from renderer import MediaRenderer, RendererServer

UDN = "01234567-89ab-cdef-0123-456789abcdef"
AVTRANSPORT = const.RENDERER_SERVICE_TYPES["AVTransport"]
CONNECTIONMANAGER = const.RENDERER_SERVICE_TYPES["ConnectionManager"]
RENDERINGCONTROL = const.RENDERER_SERVICE_TYPES["RenderingControl"]


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeClock:
    """A monotonic clock the test moves by hand."""

    def __init__(self, start=100.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeManager:
    """Stands in for SessionManager: records cast/pause/resume/seek/stop and answers a status."""

    def __init__(self):
        self.calls = []
        self._status = {"state": const.STATE_IDLE, "file": None, "path": None,
                        "current_time": 0, "duration": None}
        self.cast_result = {"ok": True, "stub_url": None, "duration": None}
        self.cast_error = None
        self.cast_gate = None
        self.transport_result = {"ok": True}

    def status(self):
        return dict(self._status)

    def set_status(self, **fields):
        self._status.update(fields)

    def kinds(self):
        return [call[0] for call in self.calls]

    def cast(self, path, title=None, start_time=0.0, duration=None, prepared=None, stub=True):
        self.calls.append(("cast", path, title, start_time, duration, prepared, stub))
        if self.cast_gate is not None:
            self.cast_gate.wait(5.0)
        if self.cast_error is not None:
            raise self.cast_error
        return dict(self.cast_result)

    def pause(self):
        self.calls.append(("pause",))
        return dict(self.transport_result)

    def resume(self):
        self.calls.append(("resume",))
        return dict(self.transport_result)

    def seek(self, seconds):
        # The receiver answers SEEK with a MEDIA_STATUS carrying the new currentTime.
        self.calls.append(("seek", seconds))
        self._status["current_time"] = float(seconds)
        return dict(self.transport_result)

    def stop(self):
        self.calls.append(("stop",))
        return dict(self.transport_result)


class SupersededCastManager(FakeManager):
    """The first cast blocks until released and answers aborted; any later one succeeds."""

    def __init__(self):
        super().__init__()
        self.cast_entered = threading.Event()
        self.cast_release = threading.Event()

    def cast(self, path, title=None, start_time=0.0, duration=None, prepared=None, stub=True):
        self.calls.append(("cast", path, title, start_time, duration, prepared, stub))
        if len(self.calls) == 1:
            self.cast_entered.set()
            self.cast_release.wait(5.0)
            return {"ok": False, "error": "cast aborted"}
        return {"ok": True, "stub_url": None, "duration": None}


class NotifyListener:
    """A local HTTP listener that records the GENA NOTIFY requests posted to it."""

    def __init__(self):
        self.requests = []
        listener = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_NOTIFY(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                listener.requests.append({"path": self.path, "headers": dict(self.headers),
                                          "body": body.decode("utf-8")})
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def url(self, path="/cb"):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(2.0)


def didl(path, title=None):
    """Return a DIDL-Lite document as Kodi sends it: base64 item id and the dc:title."""
    item_id = base64.b64encode(path.encode("utf-8")).decode("ascii")
    if title is None:
        title = os.path.splitext(os.path.basename(path))[0]
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            '<item id="%s" parentID="0" restricted="1">'
            "<dc:title>%s</dc:title>"
            "<upnp:class>object.item.videoItem</upnp:class>"
            "</item></DIDL-Lite>" % (item_id, title))


def soap_request(service_type, action, arguments=(), instance_id="0"):
    """Return a SOAP request body for one action."""
    pairs = list(arguments)
    if instance_id is not None and action not in ("GetProtocolInfo", "GetCurrentConnectionIDs",
                                                  "GetCurrentConnectionInfo"):
        pairs = [("InstanceID", instance_id)] + pairs
    parts = "".join("<%s>%s</%s>" % (name, value, name) for name, value in pairs)
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        '<u:%s xmlns:u="%s">%s</u:%s>'
        "</s:Body>"
        "</s:Envelope>" % (action, service_type, parts, action)
    )


def text_of(root, name):
    """Return the text of the first element with this local name, or None."""
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == name:
            return element.text
    return None


class RendererCase(unittest.TestCase):
    """The fixtures shared by the renderer test cases."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="diop-renderer-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.other_root = tempfile.mkdtemp(prefix="diop-renderer-source-")
        self.addCleanup(shutil.rmtree, self.other_root, True)
        self.write_file("film.mp4")
        self.write_file("film.avi")
        self.write_file("film one.mp4")
        os.makedirs(self.path("folder"))
        self.write_file(os.path.join("folder", "film.mp4"))
        self.manager = FakeManager()
        self.clock = FakeClock()
        self.logs = []
        self.notifies = []
        self.probes = []
        original_probe = format.probe_streams
        self.addCleanup(setattr, format, "probe_streams", original_probe)
        format.probe_streams = self.probe
        self.renderers = []

    def write_file(self, name, content=b"0" * 1024):
        path = self.path(name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def path(self, name):
        return os.path.join(self.tmpdir, name)

    def real(self, name, root=None):
        return os.path.realpath(os.path.join(root or self.tmpdir, name))

    def probe(self, path, ffmpeg=const.DEFAULT_FFMPEG):
        self.probes.append((path, ffmpeg))
        return {"format": {"duration": "60.0"},
                "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                             "disposition": {}}]}

    def make_renderer(self, roots=None, ffmpeg="ffmpeg"):
        renderer = MediaRenderer(self.manager, self.tmpdir,
                                 roots=roots or (lambda: [self.tmpdir]),
                                 ffmpeg=ffmpeg, notify=self.notifies.append,
                                 log=lambda message, level="info": self.logs.append((message, level)),
                                 monotonic=self.clock)
        self.renderers.append(renderer)
        self.addCleanup(renderer.stop)
        return renderer

    def log_levels(self, needle):
        return [level for message, level in self.logs if needle in message]

    def load(self, renderer, uri, metadata=""):
        """Send SetAVTransportURI and return the action's answer."""
        return renderer.action("AVTransport", "SetAVTransportURI",
                               {"InstanceID": "0", "CurrentURI": uri,
                                "CurrentURIMetaData": metadata})

    def load_file(self, renderer, name, uri=None, title=None):
        path = self.real(name)
        metadata = didl(path, title)
        return self.load(renderer, uri or ("http://172.24.80.1:2004/%%25/abc/%s" % name), metadata)

    def play(self, renderer, speed="1"):
        return renderer.action("AVTransport", "Play", {"InstanceID": "0", "Speed": speed})

    def transport_info(self, renderer):
        return renderer.action("AVTransport", "GetTransportInfo", {"InstanceID": "0"})

    def state(self, renderer):
        return self.transport_info(renderer)["CurrentTransportState"]

    def rel_time(self, renderer):
        return renderer.action("AVTransport", "GetPositionInfo",
                               {"InstanceID": "0"})["RelTime"]

    def play_and_settle(self, renderer, state=const.STATE_PLAYING, **fields):
        """Load film.mp4, Play, wait for the cast call and put the session in one state."""
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        self.assertTrue(wait_for(lambda: renderer._pending is None))
        self.manager.set_status(state=state, file="film.mp4", path=self.real("film.mp4"), **fields)

    def fault(self, callable_, *args, **kwargs):
        """Run a renderer action and return its UpnpError."""
        with self.assertRaises(upnp.UpnpError) as context:
            callable_(*args, **kwargs)
        return context.exception


class SetAVTransportUriTest(RendererCase):
    def test_the_didl_item_id_resolves_the_file_through_the_roots(self):
        source = os.path.join(self.other_root, "source film.mp4")
        with open(source, "wb") as handle:
            handle.write(b"0" * 16)
        renderer = self.make_renderer(roots=lambda: [self.tmpdir, self.other_root])
        self.load(renderer, "http://172.24.80.1:2004/%25/abc/other.mp4", didl(source, "A Film"))
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        cast = self.manager.calls[0]
        self.assertEqual(cast[1], os.path.realpath(source))
        self.assertEqual(cast[2], "A Film")
        self.assertEqual(renderer._path, os.path.realpath(source))

    def test_the_uri_basename_resolves_a_percent_encoded_file_name(self):
        renderer = self.make_renderer()
        self.load(renderer, "http://192.168.2.142:1025/%25/<token>/film%20one.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        self.assertEqual(self.manager.calls[0][1], self.real("film one.mp4"))

    def test_a_failed_play_leaves_the_transport_status_error_until_a_uri_is_loaded(self):
        renderer = self.make_renderer()
        self.load(renderer, "http://192.168.2.142:2004/%25/abc/film.avi")
        self.fault(self.play, renderer)
        self.assertEqual(self.transport_info(renderer)["CurrentTransportStatus"], "ERROR_OCCURED")
        self.load_file(renderer, "film.mp4")
        self.assertEqual(self.transport_info(renderer)["CurrentTransportStatus"], "OK")

    def test_an_unresolvable_uri_faults_716(self):
        outside = tempfile.mkdtemp(prefix="diop-renderer-outside-")
        self.addCleanup(shutil.rmtree, outside, True)
        with open(os.path.join(outside, "elsewhere.mp4"), "wb") as handle:
            handle.write(b"0" * 16)
        cases = (
            ("a missing name", "http://192.168.2.142:2004/%25/abc/absent.mp4", ""),
            ("a name outside the library", "http://192.168.2.142:2004/elsewhere.mp4", ""),
            ("an escape URI", "escape://film.mp4", ""),
            ("a directory", "http://192.168.2.142:2004/%25/abc/folder", ""),
            ("a local path outside the roots", "file://" + os.path.join(outside, "elsewhere.mp4"),
             ""),
            ("a didl item outside the roots", "http://192.168.2.142:2004/x/absent.mp4",
             didl(os.path.join(outside, "elsewhere.mp4"))),
            ("no uri at all", "", ""),
        )
        for label, uri, metadata in cases:
            with self.subTest(case=label):
                renderer = self.make_renderer()
                error = self.fault(self.load, renderer, uri, metadata)
                self.assertEqual(error.code, 716)
                self.assertEqual(self.state(renderer), "NO_MEDIA_PRESENT")

    def test_loading_a_uri_drops_the_previous_casts_state(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, current_time=30, duration=60.0)
        self.assertEqual(self.rel_time(renderer), "0:00:30")
        self.load(renderer, "http://192.168.2.142:2004/%25/abc/film%20one.mp4")
        self.assertEqual(self.state(renderer), "NO_MEDIA_PRESENT")
        self.assertEqual(self.rel_time(renderer), "0:00:00")
        self.manager.set_status(state=const.STATE_PLAYING)
        self.assertEqual(self.state(renderer), "NO_MEDIA_PRESENT")
        self.assertEqual(self.rel_time(renderer), "0:00:00")

    def test_a_didl_title_rides_on_the_cast_and_without_one_the_title_is_unset(self):
        renderer = self.make_renderer()
        self.load(renderer, "http://192.168.2.142:2004/%25/abc/film.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        self.assertIsNone(self.manager.calls[0][2])


class PlayTest(RendererCase):
    def test_a_speed_other_than_one_faults_717(self):
        for speed in ("2", "0", "1/2", "fast", ""):
            with self.subTest(speed=speed):
                renderer = self.make_renderer()
                self.load_file(renderer, "film.mp4")
                self.assertEqual(self.fault(self.play, renderer, speed).code, 717)
        for speed in ("1", "1/1"):
            with self.subTest(speed=speed):
                renderer = self.make_renderer()
                self.load_file(renderer, "film.mp4")
                self.assertEqual(self.play(renderer, speed), {})
                self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))

    def test_play_without_a_resolved_uri_faults_701(self):
        renderer = self.make_renderer()
        self.assertEqual(self.fault(self.play, renderer).code, 701)
        self.fault(self.load, renderer, "http://192.168.2.142:2004/absent.mp4")
        self.assertEqual(self.fault(self.play, renderer).code, 701)
        self.assertEqual(self.manager.calls, [])

    def test_a_refused_file_faults_701_logs_and_notifies_with_the_plan_reason(self):
        renderer = self.make_renderer()
        self.load(renderer, "http://192.168.2.142:2004/%25/abc/film.avi")
        error = self.fault(self.play, renderer)
        self.assertEqual(error.code, 701)
        reason = format.classify(self.path("film.avi"), ffmpeg="ffmpeg").reason
        self.assertIn("unsupported file type", reason)
        self.assertEqual(self.notifies, [reason])
        self.assertEqual(self.log_levels(reason), ["error"])
        self.assertEqual(self.transport_info(renderer)["CurrentTransportStatus"], "ERROR_OCCURED")
        self.assertEqual(self.manager.calls, [])

    def test_the_cast_uses_the_classification_and_starts_no_stub(self):
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4", title="A Film")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        path = self.real("film.mp4")
        self.assertEqual(self.manager.calls, [
            ("cast", path, "A Film", 0.0, 60.0,
             format.Plan(format.PLAY, path, "video/mp4", None, 60.0), False)])
        self.assertEqual(self.probes, [(path, "ffmpeg")])

    def test_play_answers_at_once_while_the_cast_is_still_in_flight(self):
        gate = threading.Event()
        self.manager.cast_gate = gate
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        started = time.monotonic()
        self.assertEqual(self.play(renderer), {})
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        # The session still rests at idle while the cast is in flight.
        self.assertEqual(self.manager.status()["state"], const.STATE_IDLE)
        self.assertEqual(self.state(renderer), "TRANSITIONING")
        gate.set()
        self.assertTrue(wait_for(lambda: renderer._pending is None))
        self.assertEqual(self.state(renderer), "STOPPED")
        self.manager.set_status(state=const.STATE_PLAYING)
        self.assertEqual(self.state(renderer), "PLAYING")

    def test_a_failed_cast_marks_the_transport_status_error_and_notifies(self):
        self.manager.cast_result = {"ok": False, "error": "cannot cast film.mp4: boom"}
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: self.notifies == ["cannot cast film.mp4: boom"]))
        self.assertTrue(wait_for(lambda: renderer._pending is None))
        info = self.transport_info(renderer)
        self.assertEqual(info["CurrentTransportState"], "STOPPED")
        self.assertEqual(info["CurrentTransportStatus"], "ERROR_OCCURED")
        self.assertEqual(self.log_levels("cannot cast film.mp4: boom"), ["error"])

    def test_a_cast_that_raises_marks_the_transport_status_error_and_notifies(self):
        self.manager.cast_error = RuntimeError("kaboom")
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: bool(self.notifies)))
        self.assertEqual(self.notifies, ["cannot cast film.mp4: kaboom"])
        self.assertEqual(self.transport_info(renderer)["CurrentTransportStatus"], "ERROR_OCCURED")

    def test_a_superseded_cast_that_is_aborted_leaves_the_newer_play_clean(self):
        self.manager = SupersededCastManager()
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(self.manager.cast_entered.wait(3.0))
        # A newer Play supersedes the cast still in flight and succeeds straight away.
        self.play(renderer)
        self.assertTrue(wait_for(lambda: renderer._pending is None))
        self.assertEqual(self.manager.kinds(), ["cast", "cast"])
        # The superseded cast now fails with the abort: it must neither flag the transport
        # error nor notify the user while the newer Play runs.
        self.manager.cast_release.set()
        self.assertTrue(wait_for(
            lambda: self.log_levels("superseded cast failure") == ["debug"]))
        self.assertEqual(self.notifies, [])
        self.assertEqual(self.transport_info(renderer)["CurrentTransportStatus"], "OK")

    def test_a_cast_aborted_by_stop_leaves_the_transport_status_ok(self):
        self.manager = SupersededCastManager()
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(self.manager.cast_entered.wait(3.0))
        self.assertEqual(renderer.action("AVTransport", "Stop", {"InstanceID": "0"}), {})
        self.assertIsNone(renderer._pending)
        self.manager.cast_release.set()
        self.assertTrue(wait_for(
            lambda: self.log_levels("superseded cast failure") == ["debug"]))
        self.assertEqual(self.notifies, [])
        info = self.transport_info(renderer)
        self.assertEqual(info["CurrentTransportState"], "STOPPED")
        self.assertEqual(info["CurrentTransportStatus"], "OK")

    def test_a_cast_superseded_by_a_stop_before_it_starts_never_casts(self):
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        # Play's cast thread has not reached the manager yet: only its pending token exists.
        with renderer._lock:
            renderer._pending_counter += 1
            token = renderer._pending_counter
            renderer._pending = token
        self.assertEqual(renderer.action("AVTransport", "Stop", {"InstanceID": "0"}), {})
        path = self.real("film.mp4")
        renderer._cast_thread(path, None, format.classify(path, ffmpeg="ffmpeg"), token)
        self.assertEqual(self.manager.kinds(), ["stop"])
        self.assertEqual(self.log_levels("dropping a superseded cast"), ["debug"])
        self.assertEqual(self.transport_info(renderer)["CurrentTransportStatus"], "OK")

    def test_play_resumes_a_paused_cast_of_the_same_file(self):
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        self.manager.set_status(state=const.STATE_PAUSED, file="film.mp4",
                                path=self.real("film.mp4"), duration=60.0)
        self.assertEqual(self.play(renderer), {})
        self.assertEqual(self.manager.kinds(), ["resume"])
        self.assertEqual(self.state(renderer), "PAUSED_PLAYBACK")
        self.manager.set_status(state=const.STATE_PLAYING)
        self.assertEqual(self.state(renderer), "PLAYING")

    def test_play_does_not_resume_a_paused_cast_of_another_file_with_the_same_name(self):
        other_source = tempfile.mkdtemp(prefix="diop-renderer-other-")
        self.addCleanup(shutil.rmtree, other_source, True)
        with open(os.path.join(other_source, "film.mp4"), "wb") as handle:
            handle.write(b"0" * 16)
        paused_paths = (("another folder", self.real(os.path.join("folder", "film.mp4"))),
                        ("another source", os.path.realpath(os.path.join(other_source, "film.mp4"))))
        for label, paused_path in paused_paths:
            with self.subTest(case=label):
                self.manager.calls.clear()
                renderer = self.make_renderer()
                self.load_file(renderer, "film.mp4")
                self.manager.set_status(state=const.STATE_PAUSED, file="film.mp4",
                                        path=paused_path, duration=60.0)
                self.assertEqual(self.play(renderer), {})
                self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
                self.assertNotIn("resume", self.manager.kinds())
                self.assertEqual(self.manager.calls[0][1], self.real("film.mp4"))

    def test_a_resume_whose_manager_reply_fails_faults_701(self):
        self.manager.transport_result = {"ok": False, "error": "there is no media session"}
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        self.manager.set_status(state=const.STATE_PAUSED, file="film.mp4",
                                path=self.real("film.mp4"))
        error = self.fault(self.play, renderer)
        self.assertEqual(error.code, 701)
        self.assertEqual(self.notifies, ["there is no media session"])

    def test_play_resumes_a_paused_cast_loaded_through_a_symlinked_library_dir(self):
        link = os.path.join(self.other_root, "library")
        portability.symlink_or_skip(self.tmpdir, link)
        renderer = MediaRenderer(self.manager, link, roots=lambda: [link],
                                 ffmpeg="ffmpeg", notify=self.notifies.append,
                                 log=lambda message, level="info": self.logs.append((message, level)),
                                 monotonic=self.clock)
        self.renderers.append(renderer)
        self.addCleanup(renderer.stop)
        # No DIDL metadata: the file is only named by the CurrentURI basename.
        self.load(renderer, "http://192.168.2.142:2004/%25/abc/film.mp4")
        self.manager.set_status(state=const.STATE_PAUSED, file="film.mp4",
                                path=self.real("film.mp4"), duration=60.0)
        self.assertEqual(self.play(renderer), {})
        self.assertEqual(self.manager.kinds(), ["resume"])


class DerivedStateTest(RendererCase):
    def test_get_transport_info_reports_each_row_of_the_derived_state_table(self):
        cases = (
            ("a cast that ended", const.STATE_IDLE, "STOPPED"),
            ("a cast that failed", const.STATE_FAILED, "STOPPED"),
            ("a cast that is stopping", const.STATE_STOPPING, "STOPPED"),
            ("a connecting cast", const.STATE_CONNECTING, "TRANSITIONING"),
            ("a launching cast", const.STATE_LAUNCHING, "TRANSITIONING"),
            ("a loading cast", const.STATE_LOADING, "TRANSITIONING"),
            ("a playing cast", const.STATE_PLAYING, "PLAYING"),
            ("a paused cast", const.STATE_PAUSED, "PAUSED_PLAYBACK"),
        )
        renderer = self.make_renderer()
        self.play_and_settle(renderer)
        for label, state, expected in cases:
            with self.subTest(case=label, state=state):
                self.manager.set_status(state=state)
                self.assertEqual(self.state(renderer), expected)

    def test_no_uri_is_no_media_present_whatever_the_session_state(self):
        for state in (const.STATE_PLAYING, const.STATE_IDLE, const.STATE_PAUSED):
            with self.subTest(state=state):
                self.manager.set_status(state=state)
                renderer = self.make_renderer()
                self.assertEqual(self.state(renderer), "NO_MEDIA_PRESENT")

    def test_a_loaded_uri_without_a_started_play_is_no_media_present(self):
        for state in (const.STATE_PLAYING, const.STATE_BUFFERING, const.STATE_PAUSED):
            with self.subTest(state=state):
                self.manager.set_status(state=state)
                renderer = self.make_renderer()
                self.load_file(renderer, "film.mp4")
                self.assertEqual(self.state(renderer), "NO_MEDIA_PRESENT")

    def test_buffering_after_playing_keeps_reporting_playing(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING)
        self.assertEqual(self.state(renderer), "PLAYING")
        self.manager.set_status(state=const.STATE_BUFFERING)
        self.assertEqual(self.state(renderer), "PLAYING")

    def test_buffering_after_paused_playback_keeps_reporting_paused_playback(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PAUSED)
        self.assertEqual(self.state(renderer), "PAUSED_PLAYBACK")
        self.manager.set_status(state=const.STATE_BUFFERING)
        self.assertEqual(self.state(renderer), "PAUSED_PLAYBACK")

    def test_buffering_after_loading_stays_transitioning(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_LOADING)
        self.assertEqual(self.state(renderer), "TRANSITIONING")
        self.manager.set_status(state=const.STATE_BUFFERING)
        self.assertEqual(self.state(renderer), "TRANSITIONING")

    def test_a_pending_cast_reports_transitioning_and_never_stopped(self):
        gate = threading.Event()
        self.manager.cast_gate = gate
        renderer = self.make_renderer()
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        for _ in range(3):
            self.assertEqual(self.state(renderer), "TRANSITIONING")
        gate.set()
        self.assertTrue(wait_for(lambda: renderer._pending is None))
        self.assertEqual(self.state(renderer), "STOPPED")


class ManagerCommandTest(RendererCase):
    def setUp(self):
        super().setUp()
        self.renderer = self.make_renderer()
        self.play_and_settle(self.renderer, state=const.STATE_PLAYING)

    def test_pause_stop_and_seek_map_onto_the_manager(self):
        self.manager.calls.clear()
        self.assertEqual(self.renderer.action("AVTransport", "Pause", {"InstanceID": "0"}), {})
        self.assertEqual(self.renderer.action("AVTransport", "Seek",
                                              {"InstanceID": "0", "Unit": "REL_TIME",
                                               "Target": "0:00:30.000"}), {})
        self.assertEqual(self.renderer.action("AVTransport", "Stop", {"InstanceID": "0"}), {})
        self.assertEqual(self.manager.calls, [("pause",), ("seek", 30.0), ("stop",)])

    def test_absolute_time_and_plain_seconds_seek_targets_are_accepted(self):
        for unit in ("REL_TIME", "ABS_TIME"):
            for target, expected in (("0:00:33.000", 33.0), ("33", 33.0), ("1:02:03", 3723.0),
                                     ("0:01:05.5", 65.5)):
                with self.subTest(unit=unit, target=target):
                    self.manager.calls.clear()
                    self.renderer.action("AVTransport", "Seek",
                                         {"InstanceID": "0", "Unit": unit, "Target": target})
                    self.assertEqual(self.manager.calls, [("seek", expected)])

    def test_a_failed_manager_reply_becomes_a_fault_701_instead_of_an_answer(self):
        self.manager.transport_result = {"ok": False, "error": "there is no media session"}
        calls = (
            ("Pause", {}),
            ("Stop", {}),
            ("Seek", {"Unit": "REL_TIME", "Target": "0:00:10"}),
        )
        for action, arguments in calls:
            with self.subTest(action=action):
                self.notifies.clear()
                payload = {"InstanceID": "0"}
                payload.update(arguments)
                error = self.fault(self.renderer.action, "AVTransport", action, payload)
                self.assertEqual(error.code, 701)
                self.assertEqual(self.notifies, ["there is no media session"])

    def test_seek_faults_710_for_a_bad_unit(self):
        for unit in ("TRACK_NR", "X", ""):
            with self.subTest(unit=unit):
                error = self.fault(self.renderer.action, "AVTransport", "Seek",
                                   {"InstanceID": "0", "Unit": unit, "Target": "0:00:10"})
                self.assertEqual(error.code, 710)

    def test_seek_faults_711_for_a_bad_target(self):
        for target in ("soon", "1:2", "0:99:00", "-5", "", "1:02:03:04"):
            with self.subTest(target=target):
                error = self.fault(self.renderer.action, "AVTransport", "Seek",
                                   {"InstanceID": "0", "Unit": "REL_TIME", "Target": target})
                self.assertEqual(error.code, 711)

    def test_seek_faults_701_when_the_manager_reports_no_session(self):
        for status in ({"state": const.STATE_IDLE, "path": None}, {"state": const.STATE_FAILED},
                       {"state": const.STATE_STOPPING}):
            with self.subTest(status=status):
                self.manager.set_status(**status)
                error = self.fault(self.renderer.action, "AVTransport", "Seek",
                                   {"InstanceID": "0", "Unit": "REL_TIME", "Target": "0:00:10"})
                self.assertEqual(error.code, 701)

    def test_get_current_transport_actions_answers_play_pause_stop_seek(self):
        self.assertEqual(self.renderer.action("AVTransport", "GetCurrentTransportActions",
                                              {"InstanceID": "0"}),
                         {"Actions": "Play,Pause,Stop,Seek"})

    def test_next_previous_and_set_next_uri_fault_701(self):
        calls = (
            ("SetNextAVTransportURI", {"InstanceID": "0", "NextURI": "http://x/y.mp4",
                                       "NextURIMetaData": ""}),
            ("Next", {"InstanceID": "0"}),
            ("Previous", {"InstanceID": "0"}),
        )
        for action, arguments in calls:
            with self.subTest(action=action):
                self.assertEqual(self.fault(self.renderer.action, "AVTransport", action,
                                            arguments).code, 701)

    def test_set_play_mode_accepts_normal_and_faults_712_otherwise(self):
        self.assertEqual(self.renderer.action("AVTransport", "SetPlayMode",
                                              {"InstanceID": "0", "NewPlayMode": "NORMAL"}), {})
        for mode in ("SHUFFLE", "REPEAT_ALL", "RANDOM", ""):
            with self.subTest(mode=mode):
                error = self.fault(self.renderer.action, "AVTransport", "SetPlayMode",
                                   {"InstanceID": "0", "NewPlayMode": mode})
                self.assertEqual(error.code, 712)

    def test_an_instance_id_other_than_zero_faults_718(self):
        for service, action, arguments in (("AVTransport", "GetTransportInfo", {}),
                                           ("AVTransport", "Play", {"Speed": "1"}),
                                           ("RenderingControl", "GetVolume", {"Channel": "Master"})):
            for instance_id in ("1", "", None):
                with self.subTest(service=service, action=action, instance_id=instance_id):
                    payload = dict(arguments)
                    if instance_id is not None:
                        payload["InstanceID"] = instance_id
                    error = self.fault(self.renderer.action, service, action, payload)
                    self.assertEqual(error.code, 718)

    def test_an_unknown_action_faults_401(self):
        for service, action in (("AVTransport", "Bogus"), ("ConnectionManager", "SetVolume"),
                                ("RenderingControl", "Play"), ("AVTransport", "gettransportinfo")):
            with self.subTest(service=service, action=action):
                error = self.fault(self.renderer.action, service, action, {"InstanceID": "0"})
                self.assertEqual(error.code, 401)


class PositionTest(RendererCase):
    def test_get_position_info_formats_the_times_and_echoes_the_track(self):
        renderer = self.make_renderer()
        metadata = didl(self.real("film.mp4"), "A Film")
        uri = "http://172.24.80.1:2004/%25/abc/film.mp4"
        self.load(renderer, uri, metadata)
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        self.manager.set_status(state=const.STATE_PLAYING, duration=61.5, current_time=10)
        answer = renderer.action("AVTransport", "GetPositionInfo", {"InstanceID": "0"})
        self.assertEqual(answer["Track"], "1")
        self.assertEqual(answer["TrackDuration"], "0:01:01")
        self.assertEqual(answer["TrackMetaData"], metadata)
        self.assertEqual(answer["TrackURI"], uri)
        self.assertEqual(answer["RelTime"], "0:00:10")
        self.assertEqual(answer["AbsTime"], "NOT_IMPLEMENTED")
        self.assertEqual(answer["RelCount"], "2147483647")
        self.assertEqual(answer["AbsCount"], "2147483647")

    def test_the_classification_duration_is_used_until_the_session_reports_one(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer)
        self.assertEqual(self.rel_time(renderer), "0:00:00")
        answer = renderer.action("AVTransport", "GetMediaInfo", {"InstanceID": "0"})
        self.assertEqual(answer["MediaDuration"], "0:01:00")
        self.assertEqual(answer["NrTracks"], "1")
        self.assertEqual(answer["PlayMedium"], "NETWORK")
        self.assertEqual(answer["RecordMedium"], "NOT_IMPLEMENTED")
        self.assertEqual(answer["WriteStatus"], "NOT_IMPLEMENTED")
        self.assertEqual(answer["NextURI"], "")
        self.assertEqual(answer["NextURIMetaData"], "")

    def test_a_previous_casts_duration_does_not_leak_into_a_newly_loaded_file(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=30,
                             duration=60.0)
        self.load_file(renderer, "film one.mp4")
        format.probe_streams = lambda path, ffmpeg=const.DEFAULT_FFMPEG: {
            "format": {"duration": "120.0"},
            "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                         "disposition": {}}]}
        self.play(renderer)
        # The previous cast is still running and still reporting its own 60 s duration: a
        # refresh inside Play's classification window must not hand it to the new file.
        self.manager.set_status(state=const.STATE_PLAYING, file="film.mp4",
                                path=self.real("film.mp4"), current_time=31, duration=60.0)
        answer = renderer.action("AVTransport", "GetMediaInfo", {"InstanceID": "0"})
        self.assertEqual(answer["MediaDuration"], "0:02:00")

    def test_rel_time_interpolates_while_playing_and_freezes_while_paused(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=10, duration=60.0)
        self.assertEqual(self.rel_time(renderer), "0:00:10")
        self.clock.advance(3)
        self.assertEqual(self.rel_time(renderer), "0:00:13")
        self.clock.advance(2)
        self.assertEqual(self.rel_time(renderer), "0:00:15")
        self.manager.set_status(state=const.STATE_PAUSED)
        self.assertEqual(self.rel_time(renderer), "0:00:15")
        self.clock.advance(4)
        self.assertEqual(self.rel_time(renderer), "0:00:15")
        self.manager.set_status(state=const.STATE_PLAYING)
        self.assertEqual(self.rel_time(renderer), "0:00:15")
        self.clock.advance(1)
        self.assertEqual(self.rel_time(renderer), "0:00:16")

    def test_a_new_reported_current_time_reanchors_the_position(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=10, duration=60.0)
        self.assertEqual(self.rel_time(renderer), "0:00:10")
        self.clock.advance(3)
        self.assertEqual(self.rel_time(renderer), "0:00:13")
        self.manager.set_status(current_time=20)
        self.assertEqual(self.rel_time(renderer), "0:00:20")
        self.clock.advance(2)
        self.assertEqual(self.rel_time(renderer), "0:00:22")
        self.manager.set_status(current_time=20)
        self.assertEqual(self.rel_time(renderer), "0:00:22")

    def test_a_pause_reporting_a_new_current_time_does_not_inflate_the_position(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=10, duration=3600.0)
        self.assertEqual(self.rel_time(renderer), "0:00:10")
        self.clock.advance(600)
        # The session leaves PLAYING in the same refresh that reports how far it got.
        self.manager.set_status(state=const.STATE_PAUSED, current_time=610)
        self.assertEqual(self.rel_time(renderer), "0:10:10")
        self.clock.advance(30)
        self.assertEqual(self.rel_time(renderer), "0:10:10")

    def test_rel_time_is_clamped_at_the_duration(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=58, duration=60.0)
        self.assertEqual(self.rel_time(renderer), "0:00:58")
        self.clock.advance(10)
        self.assertEqual(self.rel_time(renderer), "0:01:00")

    def test_play_anchors_the_position_at_zero(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=30, duration=60.0)
        self.assertEqual(self.rel_time(renderer), "0:00:30")
        self.manager.calls.clear()
        self.load_file(renderer, "film one.mp4")
        self.manager.set_status(state=const.STATE_IDLE, file=None, path=None, current_time=30)
        self.play(renderer)
        self.assertEqual(self.rel_time(renderer), "0:00:00")
        self.manager.set_status(state=const.STATE_PLAYING)
        self.assertEqual(self.rel_time(renderer), "0:00:00")
        self.clock.advance(2)
        self.assertEqual(self.rel_time(renderer), "0:00:02")

    def test_a_play_that_coalesces_into_the_running_cast_keeps_the_reported_position(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=120, duration=600.0)
        self.assertEqual(self.rel_time(renderer), "0:02:00")
        self.clock.advance(5)
        self.assertEqual(self.rel_time(renderer), "0:02:05")
        self.manager.calls.clear()
        # Kodi loads and plays the file that is already casting: the manager coalesces that
        # Play into the running cast, which leaves the receiver playing where it is and pushes
        # no further MEDIA_STATUS, so the anchor has to be the reported time, not zero.
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: renderer._pending is None))
        self.assertEqual(self.manager.kinds(), ["cast"])
        self.assertEqual(self.rel_time(renderer), "0:02:00")
        self.clock.advance(3)
        self.assertEqual(self.rel_time(renderer), "0:02:03")

    def test_a_resume_anchors_the_position_at_the_answered_rel_time(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=12, duration=60.0)
        self.assertEqual(self.rel_time(renderer), "0:00:12")
        self.clock.advance(1)
        self.assertEqual(self.rel_time(renderer), "0:00:13")
        self.manager.set_status(state=const.STATE_PAUSED)
        self.assertEqual(self.rel_time(renderer), "0:00:13")
        self.clock.advance(5)
        self.assertEqual(self.rel_time(renderer), "0:00:13")
        self.assertEqual(self.play(renderer), {})
        self.assertIn("resume", self.manager.kinds())
        self.manager.set_status(state=const.STATE_PLAYING)
        self.assertEqual(self.rel_time(renderer), "0:00:13")
        self.clock.advance(2)
        self.assertEqual(self.rel_time(renderer), "0:00:15")

    def test_a_seek_reanchors_the_position_and_does_not_advance_while_paused(self):
        renderer = self.make_renderer()
        self.play_and_settle(renderer, state=const.STATE_PLAYING, current_time=10, duration=60.0)
        renderer.action("AVTransport", "Seek", {"InstanceID": "0", "Unit": "REL_TIME",
                                                "Target": "0:00:30"})
        self.assertEqual(self.rel_time(renderer), "0:00:30")
        self.clock.advance(2)
        self.assertEqual(self.rel_time(renderer), "0:00:32")
        self.manager.set_status(state=const.STATE_PAUSED)
        renderer.action("AVTransport", "Seek", {"InstanceID": "0", "Unit": "REL_TIME",
                                                "Target": "0:00:40"})
        self.assertEqual(self.rel_time(renderer), "0:00:40")
        self.clock.advance(5)
        self.assertEqual(self.rel_time(renderer), "0:00:40")
        self.manager.set_status(state=const.STATE_PLAYING)
        self.assertEqual(self.rel_time(renderer), "0:00:40")
        self.clock.advance(1)
        self.assertEqual(self.rel_time(renderer), "0:00:41")


class ConnectionManagerTest(RendererCase):
    def test_get_protocol_info_needs_no_arguments_and_lists_the_sink_types(self):
        renderer = self.make_renderer()
        answer = renderer.action("ConnectionManager", "GetProtocolInfo", {})
        self.assertEqual(answer["Source"], "")
        entries = answer["Sink"].split(",")
        self.assertEqual(entries[0], "http-get:*:*:*")
        for content_type in ("video/mp4", "video/x-matroska", "video/webm", "video/mp2t",
                             "audio/mpeg", "audio/wav"):
            with self.subTest(content_type=content_type):
                self.assertIn("http-get:*:%s:*" % content_type, entries)

    def test_the_connection_queries_answer_the_one_connection(self):
        renderer = self.make_renderer()
        self.assertEqual(renderer.action("ConnectionManager", "GetCurrentConnectionIDs", {}),
                         {"ConnectionIDs": "0"})
        self.assertEqual(renderer.action("ConnectionManager", "GetCurrentConnectionInfo",
                                         {"ConnectionID": "0"}),
                         {"RcsID": "0", "AVTransportID": "0", "ProtocolInfo": "",
                          "PeerConnectionManager": "", "PeerConnectionID": "-1",
                          "Direction": "Output", "Status": "OK"})
        error = self.fault(renderer.action, "ConnectionManager", "GetCurrentConnectionInfo",
                           {"ConnectionID": "1"})
        self.assertEqual(error.code, 706)


class RenderingControlTest(RendererCase):
    def test_volume_and_mute_are_stored_and_echoed(self):
        renderer = self.make_renderer()
        channel = {"Channel": "Master"}
        volumes = (("100", "100"), ("40", "40"), ("0", "0"), ("150", "100"))
        for desired, expected in volumes:
            with self.subTest(desired=desired):
                payload = {"InstanceID": "0", "DesiredVolume": desired}
                payload.update(channel)
                self.assertEqual(renderer.action("RenderingControl", "SetVolume", payload), {})
                answer = renderer.action("RenderingControl", "GetVolume",
                                         dict({"InstanceID": "0"}, **channel))
                self.assertEqual(answer, {"CurrentVolume": expected})
        for desired, expected in (("1", "1"), ("0", "0"), ("true", "1"), ("false", "0")):
            with self.subTest(desired=desired):
                payload = {"InstanceID": "0", "DesiredMute": desired}
                payload.update(channel)
                self.assertEqual(renderer.action("RenderingControl", "SetMute", payload), {})
                answer = renderer.action("RenderingControl", "GetMute",
                                         dict({"InstanceID": "0"}, **channel))
                self.assertEqual(answer, {"CurrentMute": expected})

    def test_a_mute_or_volume_value_that_is_not_a_value_faults_402(self):
        renderer = self.make_renderer()
        error = self.fault(renderer.action, "RenderingControl", "SetVolume",
                           {"InstanceID": "0", "Channel": "Master", "DesiredVolume": "loud"})
        self.assertEqual(error.code, 402)
        error = self.fault(renderer.action, "RenderingControl", "SetMute",
                           {"InstanceID": "0", "Channel": "Master", "DesiredMute": "maybe"})
        self.assertEqual(error.code, 402)

    def test_setting_volume_or_mute_notifies_the_rendering_control_subscribers(self):
        listener = NotifyListener()
        self.addCleanup(listener.stop)
        renderer = self.make_renderer()
        renderer.subscribe("RenderingControl", listener.url("/rc"))
        self.assertTrue(wait_for(lambda: len(listener.requests) == 1))
        self.assertEqual(listener.requests[0]["headers"].get("SEQ"), "0")
        self.assertIn("<Volume>100</Volume>", listener.requests[0]["body"])
        renderer.action("RenderingControl", "SetVolume",
                        {"InstanceID": "0", "Channel": "Master", "DesiredVolume": "50"})
        self.assertTrue(wait_for(lambda: len(listener.requests) == 2))
        self.assertEqual(listener.requests[1]["headers"].get("SEQ"), "1")
        self.assertIn("<Volume>50</Volume>", listener.requests[1]["body"])
        renderer.action("RenderingControl", "SetVolume",
                        {"InstanceID": "0", "Channel": "Master", "DesiredVolume": "50"})
        renderer.action("RenderingControl", "SetMute",
                        {"InstanceID": "0", "Channel": "Master", "DesiredMute": "0"})
        time.sleep(0.05)
        self.assertEqual(len(listener.requests), 2)
        renderer.action("RenderingControl", "SetMute",
                        {"InstanceID": "0", "Channel": "Master", "DesiredMute": "1"})
        self.assertTrue(wait_for(lambda: len(listener.requests) == 3))
        self.assertIn("<Mute>1</Mute>", listener.requests[2]["body"])


class GenaTest(RendererCase):
    def setUp(self):
        super().setUp()
        self.listener = NotifyListener()
        self.addCleanup(self.listener.stop)

    def test_subscribe_posts_the_initial_event_set_of_every_service(self):
        for service in upnp.SERVICES:
            with self.subTest(service=service):
                self.listener.requests.clear()
                renderer = self.make_renderer()
                sid = renderer.subscribe(service, self.listener.url("/cb/" + service))
                self.assertRegex(sid, r"^uuid:[0-9a-f-]+$")
                self.assertTrue(wait_for(lambda: len(self.listener.requests) == 1))
                request = self.listener.requests[0]
                self.assertEqual(request["path"], "/cb/" + service)
                self.assertEqual(request["headers"].get("NT"), "upnp:event")
                self.assertEqual(request["headers"].get("NTS"), "upnp:propchange")
                self.assertEqual(request["headers"].get("SID"), sid)
                self.assertEqual(request["headers"].get("SEQ"), "0")
                self.assertIn("text/xml", request["headers"].get("Content-Type", ""))
                for name in upnp.EVENTED_VARIABLES[service]:
                    self.assertIn("<%s>" % name, request["body"])
                if service == "ConnectionManager":
                    self.assertIn(const.RENDERER_SINK_PROTOCOL_INFO, request["body"])

    def test_poll_notifies_each_subscriber_once_per_state_change(self):
        renderer = self.make_renderer()
        renderer.subscribe("AVTransport", self.listener.url("/av"))
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 1))
        self.load_file(renderer, "film.mp4")
        self.play(renderer)
        self.assertTrue(wait_for(lambda: "cast" in self.manager.kinds()))
        self.manager.set_status(state=const.STATE_PLAYING, current_time=0)
        renderer.poll()
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 2))
        second = self.listener.requests[1]
        self.assertEqual(second["headers"].get("SEQ"), "1")
        self.assertIn("<TransportState>PLAYING</TransportState>", second["body"])
        renderer.poll()
        renderer.poll()
        time.sleep(0.05)
        self.assertEqual(len(self.listener.requests), 2)
        self.manager.set_status(state=const.STATE_PAUSED)
        renderer.poll()
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 3))
        self.assertEqual(self.listener.requests[2]["headers"].get("SEQ"), "2")
        self.assertIn("<TransportState>PAUSED_PLAYBACK</TransportState>",
                      self.listener.requests[2]["body"])

    def test_a_failed_callback_drops_the_subscriber(self):
        renderer = self.make_renderer()
        renderer.subscribe("AVTransport", "http://127.0.0.1:1/cb")
        self.assertTrue(wait_for(lambda: not renderer._subscribers))

    def test_an_expired_subscription_is_dropped_on_the_next_notify(self):
        renderer = self.make_renderer()
        renderer.subscribe("AVTransport", self.listener.url("/av"), timeout=30)
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 1))
        self.clock.advance(31)
        renderer.notify_subscribers("AVTransport")
        self.assertTrue(wait_for(lambda: not renderer._subscribers))
        self.assertEqual(len(self.listener.requests), 1)

    def test_the_sequence_wraps_past_the_largest_value_to_one(self):
        renderer = self.make_renderer()
        sid = renderer.subscribe("RenderingControl", self.listener.url("/rc"))
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 1))
        renderer._subscribers[sid].next_seq = 0xFFFFFFFF
        renderer.notify_subscribers("RenderingControl")
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 2))
        self.assertEqual(self.listener.requests[1]["headers"].get("SEQ"), "4294967295")
        renderer.notify_subscribers("RenderingControl")
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 3))
        self.assertEqual(self.listener.requests[2]["headers"].get("SEQ"), "1")

    def test_renew_extends_a_subscription_and_unsubscribe_drops_it(self):
        renderer = self.make_renderer()
        sid = renderer.subscribe("ConnectionManager", self.listener.url("/cm"))
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 1))
        self.assertEqual(renderer.renew(sid, 60), sid)
        self.assertIsNone(renderer.renew("uuid:nope"))
        self.assertTrue(renderer.unsubscribe(sid))
        self.assertFalse(renderer.unsubscribe(sid))

    def test_the_watch_thread_polls_and_stops(self):
        original = const.RENDERER_POLL_INTERVAL
        self.addCleanup(setattr, const, "RENDERER_POLL_INTERVAL", original)
        const.RENDERER_POLL_INTERVAL = 0.02
        renderer = self.make_renderer()
        renderer.subscribe("AVTransport", self.listener.url("/av"))
        self.assertTrue(wait_for(lambda: len(self.listener.requests) == 1))
        renderer.start()
        renderer.start()
        self.play_and_settle(renderer, state=const.STATE_PLAYING)
        self.assertTrue(wait_for(lambda: len(self.listener.requests) >= 2))
        renderer.stop()
        renderer.stop()
        self.assertIsNone(renderer._thread)
        self.assertFalse(any(thread.name == "diop-renderer" and thread.is_alive()
                             for thread in threading.enumerate()))


class RendererServerTest(RendererCase):
    def setUp(self):
        super().setUp()
        self.renderer = self.make_renderer()
        self.server = RendererServer(self.renderer, "127.0.0.1", udn=UDN, log=self.log)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(self.conn.close)

    def log(self, message, level="info"):
        self.logs.append((message, level))

    def request(self, method, path, body=None, headers=None):
        self.conn.request(method, path, body=body, headers=headers or {})
        response = self.conn.getresponse()
        payload = response.read()
        return response, payload

    def soap(self, service, action, arguments=(), instance_id="0"):
        body = soap_request(const.RENDERER_SERVICE_TYPES[service], action, arguments, instance_id)
        return self.request("POST", "/ctrl/" + service, body=body, headers={
            "SOAPACTION": '"%s#%s"' % (const.RENDERER_SERVICE_TYPES[service], action),
            "Content-Type": 'text/xml; charset="utf-8"',
        })

    def test_get_dd_xml_is_the_device_description(self):
        response, body = self.request("GET", "/dd.xml")
        self.assertEqual(response.status, 200)
        self.assertTrue(response.getheader("Content-Type").startswith("text/xml"))
        root = ElementTree.fromstring(body)
        self.assertEqual(text_of(root, "friendlyName"), const.RENDERER_FRIENDLY_NAME)
        self.assertEqual(text_of(root, "UDN"), "uuid:" + UDN)

    def test_each_scpd_is_served_as_text_xml(self):
        for service in upnp.SERVICES:
            with self.subTest(service=service):
                response, body = self.request("GET", "/scpd/%s.xml" % service)
                self.assertEqual(response.status, 200)
                self.assertTrue(response.getheader("Content-Type").startswith("text/xml"))
                root = ElementTree.fromstring(body)
                self.assertEqual(root.tag.rsplit("}", 1)[-1], "scpd")

    def test_post_ctrl_answers_the_soap_response_envelope(self):
        response, body = self.soap("AVTransport", "GetTransportInfo")
        self.assertEqual(response.status, 200)
        self.assertTrue(response.getheader("Content-Type").startswith("text/xml"))
        root = ElementTree.fromstring(body)
        self.assertEqual(text_of(root, "CurrentTransportState"), "NO_MEDIA_PRESENT")
        self.assertEqual(text_of(root, "CurrentTransportStatus"), "OK")
        self.assertEqual(text_of(root, "CurrentSpeed"), "1")

    def test_a_refused_play_answers_a_soap_fault_with_the_error(self):
        metadata = ""
        response, body = self.soap("AVTransport", "SetAVTransportURI",
                                   [("CurrentURI", "http://192.168.2.142:2004/%25/abc/film.avi"),
                                    ("CurrentURIMetaData", metadata)])
        self.assertEqual(response.status, 200)
        response, body = self.soap("AVTransport", "Play", [("Speed", "1")])
        self.assertEqual(response.status, 500)
        root = ElementTree.fromstring(body)
        self.assertEqual(text_of(root, "errorCode"), "701")
        self.assertEqual(text_of(root, "errorDescription"), "Transition not available")
        self.assertEqual(len(self.notifies), 1)
        self.assertIn("unsupported file type", self.notifies[0])

    def test_an_unknown_service_or_path_is_404_and_another_method_is_405(self):
        for method, path in (("GET", "/nope"), ("GET", "/scpd/Bogus.xml"),
                             ("POST", "/ctrl/Bogus"), ("SUBSCRIBE", "/evt/Bogus")):
            with self.subTest(method=method, path=path):
                response, _ = self.request(method, path)
                self.assertEqual(response.status, 404)
        for method, path, allow in (("GET", "/ctrl/AVTransport", "POST"),
                                    ("HEAD", "/ctrl/AVTransport", "POST"),
                                    ("GET", "/evt/AVTransport", "SUBSCRIBE, UNSUBSCRIBE"),
                                    ("HEAD", "/evt/AVTransport", "SUBSCRIBE, UNSUBSCRIBE"),
                                    ("PUT", "/ctrl/AVTransport", None),
                                    ("PUT", "/evt/AVTransport", None)):
            with self.subTest(method=method, path=path):
                response, _ = self.request(method, path, body=b"" if method == "PUT" else None)
                self.assertEqual(response.status, 405)
                if allow is not None:
                    self.assertEqual(response.getheader("Allow"), allow)

    def test_a_rejected_method_with_a_body_closes_the_connection_instead_of_desyncing(self):
        sock = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"PUT /ctrl/AVTransport HTTP/1.1\r\nHost: diop\r\n"
                     b"Content-Length: 5\r\n\r\nhello")
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            self.assertTrue(chunk, "the server closed before answering the PUT")
            data += chunk
        self.assertIn(" 405 ", data.split(b"\r\n")[0].decode("latin-1"))
        self.assertIn(b"Connection: close", data)
        # The unread body must not be read back as the next request line.
        self.assertEqual(sock.recv(4096), b"")

    def test_an_unknown_action_or_a_mismatched_service_answers_a_fault(self):
        response, body = self.soap("AVTransport", "Bogus")
        self.assertEqual(response.status, 500)
        self.assertEqual(text_of(ElementTree.fromstring(body), "errorCode"), "401")
        body = soap_request(CONNECTIONMANAGER, "GetProtocolInfo")
        response, payload = self.request("POST", "/ctrl/AVTransport", body=body, headers={
            "SOAPACTION": '"%s#GetProtocolInfo"' % CONNECTIONMANAGER})
        self.assertEqual(response.status, 500)
        self.assertEqual(text_of(ElementTree.fromstring(payload), "errorCode"), "401")

    def test_subscribe_posts_the_initial_notify_and_unsubscribe_drops_it(self):
        listener = NotifyListener()
        self.addCleanup(listener.stop)
        callback = listener.url("/" + UDN + "/" + const.RENDERER_SERVICE_IDS["ConnectionManager"])
        response, _ = self.request("SUBSCRIBE", "/evt/ConnectionManager", headers={
            "CALLBACK": "<%s>" % callback, "NT": "upnp:event", "TIMEOUT": "Second-1800"})
        self.assertEqual(response.status, 200)
        sid = response.getheader("SID")
        self.assertRegex(sid, r"^uuid:[0-9a-f-]+$")
        self.assertEqual(response.getheader("TIMEOUT"), "Second-1800")
        self.assertTrue(wait_for(lambda: len(listener.requests) == 1))
        self.assertEqual(listener.requests[0]["path"],
                         "/" + UDN + "/" + const.RENDERER_SERVICE_IDS["ConnectionManager"])
        self.assertIn("<SinkProtocolInfo>", listener.requests[0]["body"])
        self.assertIn(const.RENDERER_SINK_PROTOCOL_INFO, listener.requests[0]["body"])

        response, _ = self.request("SUBSCRIBE", "/evt/ConnectionManager",
                                   headers={"SID": sid, "TIMEOUT": "Second-60"})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("SID"), sid)
        self.assertEqual(response.getheader("TIMEOUT"), "Second-60")

        response, _ = self.request("UNSUBSCRIBE", "/evt/ConnectionManager",
                                   headers={"SID": sid})
        self.assertEqual(response.status, 200)
        response, _ = self.request("UNSUBSCRIBE", "/evt/ConnectionManager",
                                   headers={"SID": sid})
        self.assertEqual(response.status, 412)
        response, _ = self.request("SUBSCRIBE", "/evt/ConnectionManager",
                                   headers={"SID": "uuid:unknown"})
        self.assertEqual(response.status, 412)
        response, _ = self.request("SUBSCRIBE", "/evt/ConnectionManager")
        self.assertEqual(response.status, 412)

    def test_a_subscription_without_the_event_notification_type_is_refused(self):
        listener = NotifyListener()
        self.addCleanup(listener.stop)
        response, _ = self.request("SUBSCRIBE", "/evt/AVTransport", headers={
            "CALLBACK": "<%s>" % listener.url("/cb"), "NT": "upnp:other"})
        self.assertEqual(response.status, 412)
        self.assertEqual(listener.requests, [])


if __name__ == "__main__":
    unittest.main()
