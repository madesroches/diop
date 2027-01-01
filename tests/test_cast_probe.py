import contextlib
import io
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))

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


if __name__ == "__main__":
    unittest.main()
