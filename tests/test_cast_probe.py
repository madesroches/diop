import contextlib
import io
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))

import cast_probe
from cast_probe import Probe


class ProbeOnStatusTest(unittest.TestCase):
    def setUp(self):
        self.probe = Probe("192.168.2.157", "Big.Eyes.2014.mp4")

    def emit(self, statuses):
        """Feed one MEDIA_STATUS through on_status; return what it logged."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.probe.on_status({"type": "MEDIA_STATUS", "status": statuses})
        return output.getvalue()

    def test_transient_idle_with_extended_loading_keeps_the_probe_running(self):
        logged = self.emit([{"mediaSessionId": 1, "playerState": "IDLE", "currentTime": 0,
                             "extendedStatus": {"playerState": "LOADING", "mediaSessionId": 1}}])
        self.assertFalse(self.probe.idle.is_set())
        self.assertEqual(self.probe.media_session_id, 1)
        self.assertIn("ignoring media IDLE: extendedStatus playerState=LOADING", logged)
        self.assertNotIn("media idle reason=", logged)

    def test_idle_with_extended_playing_starts_the_timing_capture(self):
        logged = self.emit([{"mediaSessionId": 1, "playerState": "IDLE", "currentTime": 1.5,
                             "extendedStatus": {"playerState": "PLAYING", "mediaSessionId": 1}}])
        self.assertFalse(self.probe.idle.is_set())
        self.assertIsNotNone(self.probe.t_playing)
        self.assertIsNotNone(self.probe.t_progress)
        self.assertIn("ignoring media IDLE: extendedStatus playerState=PLAYING", logged)

    def test_terminal_idle_sets_the_idle_event(self):
        logged = self.emit([{"mediaSessionId": 1, "playerState": "IDLE", "idleReason": "FINISHED"}])
        self.assertTrue(self.probe.idle.is_set())
        self.assertIn("media idle reason=FINISHED", logged)
        self.assertNotIn("ignoring media IDLE", logged)


class StartTimeArgTest(unittest.TestCase):
    def setUp(self):
        self.probes = []
        original = cast_probe.Probe
        probes = self.probes

        class RecordingProbe:
            def __init__(self, *args, **kwargs):
                probes.append((args, kwargs))

            def run(self):
                pass

            def teardown(self):
                pass

        cast_probe.Probe = RecordingProbe
        self.addCleanup(setattr, cast_probe, "Probe", original)

    def test_start_time_reaches_the_probe(self):
        self.assertEqual(cast_probe.main(["host", "file.mp4", "--start-time", "20"]), 0)
        args, kwargs = self.probes[0]
        self.assertEqual(args, ("host", "file.mp4"))
        self.assertEqual(kwargs["start_time"], 20)

    def test_start_time_defaults_to_zero(self):
        self.assertEqual(cast_probe.main(["host", "file.mp4"]), 0)
        args, kwargs = self.probes[0]
        self.assertEqual(kwargs["start_time"], 0.0)

    def test_the_offset_is_captured_for_the_load_request(self):
        probe = Probe("192.168.2.157", "file.mp4", start_time=20)
        self.assertEqual(probe.start_time, 20)


if __name__ == "__main__":
    unittest.main()
