import json
import os
import shutil
import sys
import tempfile
import types
import unittest
import urllib.parse

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "plugin.video.diop")
sys.path.insert(0, os.path.join(ADDON_DIR, "resources", "lib"))
sys.path.insert(0, ADDON_DIR)


def install():
    """Install the fake xbmc* modules and reset what they record; return the fake xbmc."""
    xbmc = sys.modules.setdefault("xbmc", types.ModuleType("xbmc"))
    xbmc.LOGDEBUG, xbmc.LOGINFO, xbmc.LOGWARNING, xbmc.LOGERROR = 0, 1, 2, 3
    xbmc.logs = []
    xbmc.builtins = []
    xbmc.jsonrpc_requests = []
    xbmc.jsonrpc_reply = lambda request: '{"jsonrpc": "2.0", "result": null, "id": 1}'

    def log(message, level=1):
        xbmc.logs.append((message, level))

    def executebuiltin(command):
        xbmc.builtins.append(command)

    def executeJSONRPC(request):
        xbmc.jsonrpc_requests.append(json.loads(request))
        return xbmc.jsonrpc_reply(request)

    xbmc.log = log
    xbmc.executebuiltin = executebuiltin
    xbmc.executeJSONRPC = executeJSONRPC

    xbmcaddon = sys.modules.setdefault("xbmcaddon", types.ModuleType("xbmcaddon"))
    xbmcaddon.settings = {}

    class Addon:
        def __init__(self, addon_id):
            self.addon_id = addon_id

        def getSetting(self, name):
            return xbmcaddon.settings.get(name, "")

    xbmcaddon.Addon = Addon

    xbmcgui = sys.modules.setdefault("xbmcgui", types.ModuleType("xbmcgui"))
    xbmcgui.notifications = []

    class Dialog:
        def notification(self, heading, message, time=5000, **kwargs):
            xbmcgui.notifications.append((heading, message))

    class ListItem:
        def __init__(self, label="", **kwargs):
            self.label = label

    xbmcgui.Dialog = Dialog
    xbmcgui.ListItem = ListItem

    xbmcplugin = sys.modules.setdefault("xbmcplugin", types.ModuleType("xbmcplugin"))
    xbmcplugin.directory_items = []
    xbmcplugin.resolved = []
    xbmcplugin.ended = []

    class Plugin:
        def addDirectoryItem(self, handle, url, listitem, isFolder=False):
            xbmcplugin.directory_items.append((handle, url, listitem.label, isFolder))

        def endOfDirectory(self, handle, **kwargs):
            xbmcplugin.ended.append(handle)

        def setResolvedUrl(self, handle, succeeded, listitem):
            xbmcplugin.resolved.append((handle, succeeded))

    plugin = Plugin()
    xbmcplugin.addDirectoryItem = plugin.addDirectoryItem
    xbmcplugin.endOfDirectory = plugin.endOfDirectory
    xbmcplugin.setResolvedUrl = plugin.setResolvedUrl

    xbmcvfs = sys.modules.setdefault("xbmcvfs", types.ModuleType("xbmcvfs"))
    xbmcvfs.translatePath = lambda path: path
    return xbmc


install()

import control  # noqa: E402
import default  # noqa: E402
import kodi  # noqa: E402

PLUGIN_BASE = "plugin://plugin.video.diop/"


class DefaultTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = install()
        self.xbmcplugin = sys.modules["xbmcplugin"]
        self.xbmcgui = sys.modules["xbmcgui"]
        self.tmpdir = tempfile.mkdtemp(prefix="diop-default-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.write("first video.mp4")
        self.write("second.mp4")
        self.settings = {"library_dir": self.tmpdir, "device_host": "192.168.2.157",
                         "device_name": "Salle de séjour", "bind_host": "",
                         "ffmpeg_path": "ffmpeg"}
        self.notifications = []
        self.cast_calls = []
        self.stop_calls = 0
        self.stop_player_calls = []
        self.playing = None
        self.cast_error = None
        self.stop_error = None
        self.patch(kodi, "notify", lambda message, time=5000: self.notifications.append(message))
        self.patch(kodi, "settings", lambda: dict(self.settings))
        self.patch(kodi, "control_json_path", lambda: "/tmp/diop-control.json")
        self.patch(kodi, "playing_target", self.fake_playing_target)
        self.patch(kodi, "stop_player", self.fake_stop_player)
        self.patch(control, "cast_path", self.fake_cast_path)
        self.patch(control, "stop_cast", self.fake_stop_cast)

    def write(self, name, content=b"0" * 64):
        path = os.path.join(self.tmpdir, name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def patch(self, module, name, value):
        original = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, original)

    def fake_playing_target(self):
        return self.playing

    def fake_stop_player(self, player_id):
        self.stop_player_calls.append(player_id)

    def fake_cast_path(self, control_json_path, path, title=None, start_time=0.0):
        self.cast_calls.append((path, title, start_time))
        if self.cast_error is not None:
            raise self.cast_error
        return {"ok": True}

    def fake_stop_cast(self, control_json_path):
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error
        return {"ok": True}

    def run_plugin(self, query, handle=-1):
        saved = sys.argv
        sys.argv = [PLUGIN_BASE, str(handle), "?" + query if query else ""]
        self.addCleanup(setattr, sys, "argv", saved)
        default.main()

    def path(self, name):
        return os.path.join(self.tmpdir, name)

    def cast_query(self, path, **extra):
        params = {"mode": "cast", "path": path}
        params.update(extra)
        return urllib.parse.urlencode(params)

    def test_the_listing_casts_resolved_paths_and_keeps_the_stop_item(self):
        self.run_plugin("", handle=7)
        self.assertEqual(self.xbmcplugin.directory_items, [
            (7, PLUGIN_BASE + "?mode=stop", "Stop casting", False),
            (7, control.cast_url(self.path("first video.mp4")), "first video.mp4", False),
            (7, control.cast_url(self.path("second.mp4")), "second.mp4", False),
        ])
        self.assertEqual(self.xbmcplugin.ended, [7])
        self.assertEqual(self.xbmcplugin.resolved, [])
        self.assertEqual(self.cast_calls, [])

    def test_the_listing_skips_a_name_it_cannot_resolve(self):
        outside = tempfile.mkdtemp(prefix="diop-outside-")
        self.addCleanup(shutil.rmtree, outside, True)
        target = os.path.join(outside, "escape.mp4")
        with open(target, "wb") as handle:
            handle.write(b"0")
        os.symlink(target, os.path.join(self.tmpdir, "escape.mp4"))
        self.run_plugin("", handle=-1)
        labels = [label for _, _, label, _ in self.xbmcplugin.directory_items]
        self.assertEqual(labels, ["Stop casting", "first video.mp4", "second.mp4"])
        self.assertEqual(self.xbmcplugin.ended, [-1])
        self.assertTrue(any("diop: skipping 'escape.mp4'" in message and level == self.xbmc.LOGDEBUG
                            for message, level in self.xbmc.logs), self.xbmc.logs)

    def test_the_listing_without_a_library_dir_notifies_and_lists_nothing(self):
        self.settings["library_dir"] = ""
        self.run_plugin("", handle=7)
        self.assertEqual(self.notifications, ["Set the library directory in Diop settings"])
        self.assertEqual(self.xbmcplugin.directory_items, [])
        self.assertEqual(self.xbmcplugin.ended, [7])

    def test_cast_mode_casts_the_path_with_the_title_and_start_time(self):
        path = self.path("first video.mp4")
        self.run_plugin(self.cast_query(path, title="A Film", start_time="2.500"), handle=5)
        self.assertEqual(self.cast_calls, [(path, "A Film", 2.5)])
        self.assertEqual(self.notifications, ["Casting A Film to Salle de séjour"])
        self.assertEqual(self.xbmcplugin.resolved, [(5, False)])

    def test_cast_mode_without_a_title_notifies_the_file_name(self):
        path = self.path("first video.mp4")
        self.run_plugin(self.cast_query(path), handle=5)
        self.assertEqual(self.cast_calls, [(path, None, 0.0)])
        self.assertEqual(self.notifications, ["Casting first video.mp4 to Salle de séjour"])
        self.assertEqual(self.xbmcplugin.resolved, [(5, False)])

    def test_cast_mode_run_through_run_plugin_never_resolves_a_url(self):
        path = self.path("first video.mp4")
        self.run_plugin(self.cast_query(path), handle=-1)
        self.assertEqual(len(self.cast_calls), 1)
        self.assertEqual(self.xbmcplugin.resolved, [])

    def test_a_control_error_is_notified_and_a_real_handle_is_still_resolved(self):
        self.cast_error = control.ControlError("cannot cast first video.mp4: refused")
        self.run_plugin(self.cast_query(self.path("first video.mp4")), handle=3)
        self.assertEqual(self.notifications, ["cannot cast first video.mp4: refused"])
        self.assertEqual(self.xbmcplugin.resolved, [(3, False)])

    def test_cast_current_with_nothing_playing_notifies_and_finishes(self):
        self.playing = None
        self.run_plugin("mode=cast-current", handle=4)
        self.assertEqual(self.notifications, ["Nothing is playing"])
        self.assertEqual(self.cast_calls, [])
        self.assertEqual(self.stop_player_calls, [])
        self.assertEqual(self.xbmcplugin.resolved, [(4, False)])

    def test_cast_current_casts_the_playing_path_and_then_stops_the_player(self):
        self.playing = {"player_id": 1, "path": "/media/movies/Film/film.mkv", "title": "Film",
                        "start_time": 743.25}
        self.run_plugin("mode=cast-current", handle=4)
        self.assertEqual(self.cast_calls, [("/media/movies/Film/film.mkv", "Film", 743.25)])
        self.assertEqual(self.notifications, ["Casting Film to Salle de séjour"])
        self.assertEqual(self.stop_player_calls, [1])
        self.assertEqual(self.xbmcplugin.resolved, [(4, False)])

    def test_cast_current_leaves_the_player_playing_when_the_cast_fails(self):
        self.playing = {"player_id": 2, "path": "/media/movies/film.mp4", "title": None,
                        "start_time": 3.0}
        self.cast_error = control.ControlError("Diop service is not running")
        self.run_plugin("mode=cast-current", handle=4)
        self.assertEqual(self.cast_calls, [("/media/movies/film.mp4", None, 3.0)])
        self.assertEqual(self.notifications, ["Diop service is not running"])
        self.assertEqual(self.stop_player_calls, [])
        self.assertEqual(self.xbmcplugin.resolved, [(4, False)])

    def test_an_invalid_start_time_is_notified_and_never_casts(self):
        path = self.path("first video.mp4")
        for start_time in ("soon", "-1", "inf", "nan", "-0.5"):
            with self.subTest(start_time=start_time):
                self.notifications.clear()
                self.xbmcplugin.resolved.clear()
                self.run_plugin(self.cast_query(path, start_time=start_time), handle=6)
                self.assertEqual(self.notifications, ["Invalid start time"])
                self.assertEqual(self.xbmcplugin.resolved, [(6, False)])
        self.assertEqual(self.cast_calls, [])

    def test_stop_mode_stops_the_cast_and_resolves_a_real_handle(self):
        self.run_plugin("mode=stop", handle=8)
        self.assertEqual(self.stop_calls, 1)
        self.assertEqual(self.notifications, ["Stopped casting"])
        self.assertEqual(self.xbmcplugin.resolved, [(8, False)])

    def test_stop_mode_notifies_a_control_error(self):
        self.stop_error = control.ControlError("Diop service is not running")
        self.run_plugin("mode=stop", handle=8)
        self.assertEqual(self.notifications, ["Diop service is not running"])
        self.assertEqual(self.xbmcplugin.resolved, [(8, False)])


if __name__ == "__main__":
    unittest.main()
