import json
import os
import sys
import types
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "plugin.video.diop")
sys.path.insert(0, os.path.join(ADDON_DIR, "resources", "lib"))


def install():
    """Install the fake xbmc* modules and reset what they record; return the fake xbmc."""
    xbmc = sys.modules.setdefault("xbmc", types.ModuleType("xbmc"))
    xbmc.LOGDEBUG, xbmc.LOGINFO, xbmc.LOGWARNING, xbmc.LOGERROR = 0, 1, 2, 3
    xbmc.logs = []
    xbmc.builtins = []
    xbmc.jsonrpc_requests = []
    xbmc.replies = {}

    def log(message, level=1):
        xbmc.logs.append((message, level))

    def executebuiltin(command):
        xbmc.builtins.append(command)

    def executeJSONRPC(request):
        payload = json.loads(request)
        xbmc.jsonrpc_requests.append(payload)
        return xbmc.replies.get(payload.get("method"), '{"jsonrpc": "2.0", "result": null, "id": 1}')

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

    xbmcvfs = sys.modules.setdefault("xbmcvfs", types.ModuleType("xbmcvfs"))
    xbmcvfs.translatePath = lambda path: path
    return xbmc


install()

import kodi  # noqa: E402


class FakeInfoTag:
    def __init__(self, title):
        self._title = title

    def getTitle(self):
        return self._title


class FakeListItem:
    def __init__(self, path, label="", title=None):
        self._path = path
        self._label = label
        self._title = title

    def getPath(self):
        return self._path

    def getLabel(self):
        return self._label

    def getVideoInfoTag(self):
        if self._title is None:
            return None
        return FakeInfoTag(self._title)


class KodiTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = install()

    def reply(self, method, result):
        self.xbmc.replies[method] = json.dumps({"jsonrpc": "2.0", "result": result, "id": 1})

    def error_reply(self, method):
        self.xbmc.replies[method] = json.dumps(
            {"jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not found"}, "id": 1})

    def test_jsonrpc_returns_the_result_whatever_its_type(self):
        cases = (
            ("an object", {"sources": []}),
            ("an array", [{"playerid": 1}]),
            ("a string", "OK"),
        )
        for label, result in cases:
            with self.subTest(result=label):
                self.reply("Any.Method", result)
                self.assertEqual(kodi._jsonrpc("Any.Method"), result)
        self.assertEqual(self.xbmc.jsonrpc_requests[-1],
                         {"jsonrpc": "2.0", "method": "Any.Method", "id": 1})

    def test_jsonrpc_sends_params_when_given(self):
        kodi._jsonrpc("Files.GetSources", {"media": "video"})
        self.assertEqual(self.xbmc.jsonrpc_requests[-1]["params"], {"media": "video"})

    def test_jsonrpc_returns_none_on_an_error_reply(self):
        self.error_reply("Files.GetSources")
        self.assertIsNone(kodi._jsonrpc("Files.GetSources", {"media": "video"}))

    def test_jsonrpc_returns_none_when_the_output_does_not_parse(self):
        for raw in ("not json", "", "[]", None):
            with self.subTest(raw=raw):
                self.xbmc.replies["Files.GetSources"] = raw
                self.assertIsNone(kodi._jsonrpc("Files.GetSources"))

    def test_video_sources_keeps_only_local_absolute_sources(self):
        self.reply("Files.GetSources", {"sources": [
            {"label": "Movies", "file": "/media/movies/"},
            {"label": "NAS", "file": "smb://nas/video/"},
            {"label": "UPnP", "file": "upnp://1234/"},
            {"label": "Add-on", "file": "plugin://plugin.video.diop/"},
            {"label": "Relative", "file": "movies/"},
            {"label": "More", "file": "/media/more"},
        ]})
        self.assertEqual(kodi.video_sources(), ["/media/movies/", "/media/more"])
        self.assertEqual(self.xbmc.jsonrpc_requests[-1]["params"], {"media": "video"})

    def test_video_sources_is_empty_when_the_reply_fails(self):
        self.error_reply("Files.GetSources")
        self.assertEqual(kodi.video_sources(), [])
        self.xbmc.replies["Files.GetSources"] = "not json"
        self.assertEqual(kodi.video_sources(), [])
        self.xbmc.replies["Files.GetSources"] = '{"result": "OK"}'
        self.assertEqual(kodi.video_sources(), [])

    def test_cast_roots_deduplicates_the_library_dir_and_the_sources(self):
        self.reply("Files.GetSources", {"sources": [
            {"label": "Movies", "file": "/media/movies/"},
            {"label": "Again", "file": "/media/movies/"},
            {"label": "NAS", "file": "smb://nas/video/"},
        ]})
        self.assertEqual(kodi.cast_roots("/media/movies/"), ["/media/movies/"])

    def test_cast_roots_deduplicates_a_library_dir_that_is_also_a_source(self):
        self.reply("Files.GetSources", {"sources": [
            {"label": "Movies", "file": "/media/movies/"},
            {"label": "Shows", "file": "/media/shows/"},
        ]})
        self.assertEqual(kodi.cast_roots("/media/movies/"), ["/media/movies/", "/media/shows/"])

    def test_cast_roots_with_a_blank_library_dir_is_just_the_sources(self):
        self.reply("Files.GetSources", {"sources": [{"label": "Movies", "file": "/media/movies/"}]})
        for library_dir in ("", None):
            with self.subTest(library_dir=library_dir):
                self.assertEqual(kodi.cast_roots(library_dir), ["/media/movies/"])

    def test_playing_target_is_none_without_an_active_player(self):
        self.reply("Player.GetActivePlayers", [])
        self.assertIsNone(kodi.playing_target())
        self.assertEqual([request["method"] for request in self.xbmc.jsonrpc_requests],
                         ["Player.GetActivePlayers"])

    def test_playing_target_is_none_when_the_active_player_query_fails(self):
        self.error_reply("Player.GetActivePlayers")
        self.assertIsNone(kodi.playing_target())

    def test_playing_target_reports_the_player_path_title_and_offset(self):
        self.reply("Player.GetActivePlayers", [{"playerid": 1, "type": "video"}])
        self.reply("Player.GetItem", {"item": {"label": "Film (2020)", "title": "Film",
                                               "file": "/media/movies/film.mkv"}})
        self.reply("Player.GetProperties",
                   {"time": {"hours": 1, "minutes": 2, "seconds": 3, "milliseconds": 500}})
        self.assertEqual(kodi.playing_target(), {"player_id": 1,
                                                 "path": "/media/movies/film.mkv",
                                                 "title": "Film",
                                                 "start_time": 3723.5})

    def test_playing_target_falls_back_to_the_label_and_zero_without_a_time(self):
        self.reply("Player.GetActivePlayers", [{"playerid": 2, "type": "audio"}])
        self.reply("Player.GetItem", {"item": {"label": "Film (2020)",
                                               "file": "/media/movies/film.mkv"}})
        self.error_reply("Player.GetProperties")
        self.assertEqual(kodi.playing_target(), {"player_id": 2,
                                                 "path": "/media/movies/film.mkv",
                                                 "title": "Film (2020)",
                                                 "start_time": 0.0})

    def test_stop_player_sends_player_stop(self):
        kodi.stop_player(1)
        self.assertEqual(self.xbmc.jsonrpc_requests[-1],
                         {"jsonrpc": "2.0", "method": "Player.Stop", "id": 1,
                          "params": {"playerid": 1}})

    def test_run_plugin_executes_the_run_plugin_builtin(self):
        url = "plugin://plugin.video.diop/?mode=cast&path=%2Fmedia%2Ffilm.mp4"
        kodi.run_plugin(url)
        self.assertEqual(self.xbmc.builtins, ["RunPlugin(%s)" % url])


class ListItemTargetTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = install()
        original = getattr(sys, "listitem", None)
        self.addCleanup(self.restore_listitem, original)
        if hasattr(sys, "listitem"):
            del sys.listitem

    def restore_listitem(self, original):
        if original is None:
            if hasattr(sys, "listitem"):
                del sys.listitem
        else:
            sys.listitem = original

    def test_listitem_target_is_none_when_kodi_has_no_listitem(self):
        self.assertIsNone(kodi.listitem_target())

    def test_listitem_target_reads_the_path_and_the_info_tag_title(self):
        sys.listitem = FakeListItem("/media/movies/film.mkv", label="film.mkv", title="Film")
        self.assertEqual(kodi.listitem_target(),
                         {"path": "/media/movies/film.mkv", "title": "Film"})

    def test_listitem_target_falls_back_to_the_label(self):
        for listitem in (FakeListItem("/media/movies/film.mkv", label="Film (2020)", title=""),
                         FakeListItem("/media/movies/film.mkv", label="Film (2020)", title=None)):
            with self.subTest(title=listitem._title):
                sys.listitem = listitem
                self.assertEqual(kodi.listitem_target(),
                                 {"path": "/media/movies/film.mkv", "title": "Film (2020)"})

    def test_listitem_target_carries_no_title_when_kodi_gives_none(self):
        sys.listitem = FakeListItem("/media/movies/film.mkv", label="")
        self.assertEqual(kodi.listitem_target(),
                         {"path": "/media/movies/film.mkv", "title": None})


if __name__ == "__main__":
    unittest.main()
