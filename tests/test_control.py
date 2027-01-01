import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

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

    def cast(self, name):
        self.cast_calls.append(name)
        if self.cast_error is not None:
            raise self.cast_error
        return self.cast_result

    def stop(self):
        self.stop_calls += 1
        return self.stop_result

    def status(self):
        return self.state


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

    def test_cast_file_reaches_the_manager(self):
        self.assertEqual(control.cast_file(self.control_json, "first video.mp4"), {"ok": True})
        self.assertEqual(self.manager.cast_calls, ["first video.mp4"])

    def test_cast_file_reports_a_service_error(self):
        self.manager.cast_result = {"ok": False, "error": "not a file in the library directory"}
        with self.assertRaises(ControlError) as context:
            control.cast_file(self.control_json, "missing.mp4")
        self.assertIn("not a file in the library directory", str(context.exception))

    def test_cast_exception_returns_an_error_and_keeps_the_server_alive(self):
        self.manager.cast_error = RuntimeError("kaboom")
        with self.assertRaises(ControlError) as context:
            control.cast_file(self.control_json, "a.mp4")
        self.assertIn("kaboom", str(context.exception))
        self.assertEqual(self.get("/status"), self.manager.state)

    def test_stop_cast_reaches_the_manager(self):
        self.assertEqual(control.stop_cast(self.control_json), {"ok": True})
        self.assertEqual(self.manager.stop_calls, 1)

    def test_status(self):
        self.manager.state = {"state": "playing", "file": "a.mp4"}
        self.assertEqual(self.get("/status"), {"state": "playing", "file": "a.mp4"})

    def test_cast_without_a_file_is_rejected(self):
        url = "http://127.0.0.1:%d/cast" % self.server.port
        request = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"},
                                         method="POST")
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(context.exception.code, 400)
        body = json.loads(context.exception.read().decode("utf-8"))
        self.assertFalse(body["ok"])
        self.assertEqual(self.manager.cast_calls, [])

    def test_unknown_endpoint_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/nope")
        self.assertEqual(context.exception.code, 404)

    def test_missing_control_json_reports_the_service_is_not_running(self):
        missing = os.path.join(self.tmpdir, "missing.json")
        for call in (lambda: control.cast_file(missing, "a.mp4"), lambda: control.stop_cast(missing)):
            with self.subTest(call=call):
                with self.assertRaises(ControlError) as context:
                    call()
                self.assertEqual(str(context.exception), "Diop service is not running")

    def test_malformed_control_json_reports_the_service_is_not_running(self):
        broken = os.path.join(self.tmpdir, "broken.json")
        with open(broken, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(ControlError) as context:
            control.cast_file(broken, "a.mp4")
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
            control.cast_file(stale, "a.mp4")
        self.assertEqual(str(context.exception), "Diop service is not running")


if __name__ == "__main__":
    unittest.main()
