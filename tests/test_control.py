import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import control
from control import ControlError, ControlServer


class FakeManager:
    def __init__(self):
        self.cast_calls = []
        self.stop_calls = 0
        self.state = {"state": "idle", "file": None}
        self.cast_result = {"ok": True}
        self.stop_result = {"ok": True}
        self.cast_error = None

    def cast(self, path, title=None, start_time=0.0, duration=None):
        self.cast_calls.append((path, title, start_time, duration))
        if self.cast_error is not None:
            raise self.cast_error
        return self.cast_result

    def stop(self):
        self.stop_calls += 1
        return self.stop_result

    def status(self):
        return self.state


class CastUrlTest(unittest.TestCase):
    def test_cast_url_encodes_the_path_and_keeps_the_parameter_order(self):
        path = "/media/Film (2020)/A, B & C.mp4"
        url = control.cast_url(path)
        self.assertTrue(url.startswith(const.PLUGIN_URL + "?"))
        query = url.split("?", 1)[1]
        self.assertEqual(query, urllib.parse.urlencode({"mode": "cast", "path": path}))
        params = urllib.parse.parse_qs(query)
        self.assertEqual(list(params), ["mode", "path"])
        self.assertEqual(params["mode"], ["cast"])
        self.assertEqual(params["path"], [path])
        self.assertEqual(query.count("&"), 1)
        for needle in (" ", "(", ")", ","):
            self.assertNotIn(needle, query)

    def test_cast_url_carries_title_and_start_time_only_when_given(self):
        path = "/media/film.mp4"
        self.assertEqual(list(urllib.parse.parse_qs(control.cast_url(path).split("?", 1)[1])),
                         ["mode", "path"])
        params = urllib.parse.parse_qs(
            control.cast_url(path, title="A Film", start_time=12.5).split("?", 1)[1])
        self.assertEqual(list(params), ["mode", "path", "title", "start_time"])
        self.assertEqual(params["title"], ["A Film"])
        self.assertEqual(params["start_time"], ["12.500"])

    def test_cast_url_carries_duration_only_when_given(self):
        path = "/media/film.mp4"
        self.assertEqual(list(urllib.parse.parse_qs(control.cast_url(path).split("?", 1)[1])),
                         ["mode", "path"])
        self.assertEqual(list(urllib.parse.parse_qs(
            control.cast_url(path, duration=0).split("?", 1)[1])), ["mode", "path"])
        params = urllib.parse.parse_qs(control.cast_url(path, duration=7234.5).split("?", 1)[1])
        self.assertEqual(list(params), ["mode", "path", "duration"])
        self.assertEqual(params["duration"], ["7234.500"])

    def test_cast_url_carries_each_art_key_sorted_and_quoted(self):
        art = {"poster": "http://image.tmdb.org/t/p/w500/a b&c.jpg",
               "fanart": "http://image.tmdb.org/t/p/w1280/fan.jpg",
               "thumb": "",
               "banner": None,
               "clearlogo": 5}
        url = control.cast_url("/media/film.mp4", art=art)
        query = url.split("?", 1)[1]
        params = urllib.parse.parse_qs(query)
        self.assertEqual(list(params), ["mode", "path", "art.fanart", "art.poster"])
        self.assertEqual(params["art.poster"], [art["poster"]])
        self.assertEqual(params["art.fanart"], [art["fanart"]])
        self.assertIn("art.poster=http%3A%2F%2Fimage.tmdb.org", query)
        self.assertNotIn("art.thumb", query)
        self.assertNotIn("art.banner", query)
        self.assertNotIn("art.clearlogo", query)
        self.assertEqual(url.count("&"), 3)

    def test_cast_url_with_no_art_entries_is_the_plain_url(self):
        path = "/media/film.mp4"
        for art in (None, {}, {"poster": ""}, {"poster": None}):
            with self.subTest(art=art):
                self.assertEqual(control.cast_url(path, art=art), control.cast_url(path))

    def test_cast_url_keeps_every_parameter_together(self):
        url = control.cast_url("/media/film.mp4", title="A Film", start_time=12.5, duration=12.5,
                               art={"poster": "http://x/p.jpg"})
        params = urllib.parse.parse_qs(url.split("?", 1)[1])
        self.assertEqual(list(params), ["mode", "path", "title", "start_time", "duration",
                                        "art.poster"])


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="diop-control-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.manager = FakeManager()
        self.logs = []
        self.server = ControlServer(self.manager, log=lambda message, level="info": self.logs.append(message))
        self.server.start()
        self.addCleanup(self.server.stop)
        self.control_json = os.path.join(self.tmpdir, "control.json")
        with open(self.control_json, "w", encoding="utf-8") as handle:
            json.dump({"port": self.server.port}, handle)

    def get(self, path):
        url = "http://127.0.0.1:%d%s" % (self.server.port, path)
        with urllib.request.urlopen(url, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def post_cast(self, body):
        """POST /cast; body is a payload to serialise or raw bytes; return (code, reply)."""
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        url = "http://127.0.0.1:%d/cast" % self.server.port
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},
                                         method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def test_cast_path_reaches_the_manager(self):
        self.assertEqual(control.cast_path(self.control_json, "/media/first video.mp4",
                                           title="First", start_time=12.5), {"ok": True})
        self.assertEqual(self.manager.cast_calls, [("/media/first video.mp4", "First", 12.5, None)])

    def test_cast_path_defaults_title_to_none_and_start_time_to_zero(self):
        self.assertEqual(control.cast_path(self.control_json, "/media/first video.mp4"), {"ok": True})
        self.assertEqual(self.manager.cast_calls, [("/media/first video.mp4", None, 0.0, None)])

    def test_cast_path_sends_the_duration(self):
        self.assertEqual(control.cast_path(self.control_json, "/media/film.mp4", duration=12.5),
                         {"ok": True})
        self.assertEqual(self.manager.cast_calls, [("/media/film.mp4", None, 0.0, 12.5)])

    def test_cast_path_reports_a_service_error(self):
        self.manager.cast_result = {"ok": False,
                                    "error": "cannot cast missing.mp4: /media/missing.mp4 is not a file"}
        with self.assertRaises(ControlError) as context:
            control.cast_path(self.control_json, "/media/missing.mp4")
        self.assertIn("is not a file", str(context.exception))

    def test_cast_exception_returns_an_error_and_keeps_the_server_alive(self):
        self.manager.cast_error = RuntimeError("kaboom")
        with self.assertRaises(ControlError) as context:
            control.cast_path(self.control_json, "/media/a.mp4")
        self.assertIn("kaboom", str(context.exception))
        self.assertEqual(self.get("/status"), self.manager.state)

    def test_stop_cast_reaches_the_manager(self):
        self.assertEqual(control.stop_cast(self.control_json), {"ok": True})
        self.assertEqual(self.manager.stop_calls, 1)

    def test_status(self):
        self.manager.state = {"state": "playing", "file": "a.mp4"}
        self.assertEqual(self.get("/status"), {"state": "playing", "file": "a.mp4"})

    def test_cast_without_a_path_is_rejected(self):
        for body in ({}, {"path": ""}, {"path": None}, {"path": 5}, {"title": "Film"}):
            with self.subTest(body=body):
                code, reply = self.post_cast(body)
                self.assertEqual(code, 400)
                self.assertFalse(reply["ok"])
                self.assertEqual(reply["error"], "missing path")
        self.assertEqual(self.manager.cast_calls, [])

    def test_cast_with_an_invalid_title_is_rejected(self):
        for title in (5, ["Film"], {"title": "Film"}, True):
            with self.subTest(title=title):
                code, reply = self.post_cast({"path": "/media/a.mp4", "title": title})
                self.assertEqual(code, 400)
                self.assertEqual(reply["error"], "invalid title")
        self.assertEqual(self.manager.cast_calls, [])

    def test_cast_accepts_a_null_title(self):
        code, reply = self.post_cast({"path": "/media/a.mp4", "title": None})
        self.assertEqual(code, 200)
        self.assertTrue(reply["ok"])
        self.assertEqual(self.manager.cast_calls, [("/media/a.mp4", None, 0.0, None)])

    def test_cast_with_an_invalid_start_time_is_rejected(self):
        cases = (
            ("a numeric string", json.dumps({"path": "/media/a.mp4", "start_time": "10"}).encode()),
            ("a boolean", json.dumps({"path": "/media/a.mp4", "start_time": True}).encode()),
            ("a negative number", json.dumps({"path": "/media/a.mp4", "start_time": -1}).encode()),
            ("an infinite number", b'{"path": "/media/a.mp4", "start_time": 1e400}'),
            ("null", json.dumps({"path": "/media/a.mp4", "start_time": None}).encode()),
        )
        for label, body in cases:
            with self.subTest(case=label):
                code, reply = self.post_cast(body)
                self.assertEqual(code, 400)
                self.assertEqual(reply["error"], "invalid start_time")
        self.assertEqual(self.manager.cast_calls, [])

    def test_cast_start_time_absent_defaults_to_zero(self):
        code, reply = self.post_cast({"path": "/media/a.mp4"})
        self.assertEqual(code, 200)
        self.assertTrue(reply["ok"])
        self.assertEqual(self.manager.cast_calls, [("/media/a.mp4", None, 0.0, None)])

    def test_cast_with_an_invalid_duration_is_rejected(self):
        cases = (
            ("a boolean", json.dumps({"path": "/media/a.mp4", "duration": True}).encode()),
            ("a numeric string", json.dumps({"path": "/media/a.mp4", "duration": "10"}).encode()),
            ("zero", json.dumps({"path": "/media/a.mp4", "duration": 0}).encode()),
            ("a negative number", json.dumps({"path": "/media/a.mp4", "duration": -1}).encode()),
            ("an infinite number", b'{"path": "/media/a.mp4", "duration": 1e400}'),
        )
        for label, body in cases:
            with self.subTest(case=label):
                code, reply = self.post_cast(body)
                self.assertEqual(code, 400)
                self.assertFalse(reply["ok"])
                self.assertEqual(reply["error"], "invalid duration")
        self.assertEqual(self.manager.cast_calls, [])

    def test_cast_duration_absent_or_null_is_none(self):
        for body in ({"path": "/media/a.mp4"}, {"path": "/media/a.mp4", "duration": None}):
            with self.subTest(body=body):
                self.manager.cast_calls.clear()
                code, reply = self.post_cast(body)
                self.assertEqual(code, 200)
                self.assertTrue(reply["ok"])
                self.assertEqual(self.manager.cast_calls, [("/media/a.mp4", None, 0.0, None)])

    def test_cast_duration_is_forwarded(self):
        code, reply = self.post_cast({"path": "/media/a.mp4", "duration": 12.5})
        self.assertEqual(code, 200)
        self.assertTrue(reply["ok"])
        self.assertEqual(self.manager.cast_calls, [("/media/a.mp4", None, 0.0, 12.5)])

    def test_unknown_endpoint_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/nope")
        self.assertEqual(context.exception.code, 404)

    def test_missing_control_json_reports_the_service_is_not_running(self):
        missing = os.path.join(self.tmpdir, "missing.json")
        for call in (lambda: control.cast_path(missing, "/media/a.mp4"),
                     lambda: control.stop_cast(missing)):
            with self.subTest(call=call):
                with self.assertRaises(ControlError) as context:
                    call()
                self.assertEqual(str(context.exception), "Diop service is not running")

    def test_malformed_control_json_reports_the_service_is_not_running(self):
        broken = os.path.join(self.tmpdir, "broken.json")
        with open(broken, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(ControlError) as context:
            control.cast_path(broken, "/media/a.mp4")
        self.assertEqual(str(context.exception), "Diop service is not running")

    def test_refused_connection_reports_the_service_is_not_running(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        stale = os.path.join(self.tmpdir, "stale.json")
        with open(stale, "w", encoding="utf-8") as handle:
            json.dump({"port": port}, handle)
        with self.assertRaises(ControlError) as context:
            control.cast_path(stale, "/media/a.mp4")
        self.assertEqual(str(context.exception), "Diop service is not running")


if __name__ == "__main__":
    unittest.main()
