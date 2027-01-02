import json
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "plugin.video.diop")
sys.path.insert(0, os.path.join(ADDON_DIR, "resources", "lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_xbmc  # noqa: E402

fake_xbmc.install()

import kodi  # noqa: E402
import const  # noqa: E402


STUB_URL = "http://127.0.0.1:54321/0123456789abcdef0123456789abcdef/stub.wav"


class FakeInfoTag:
    def __init__(self, title=None, duration=None, errors=None):
        self._title = title
        self._duration = duration
        self._errors = errors or {}

    def getTitle(self):
        if "title" in self._errors:
            raise self._errors["title"]
        return self._title

    def getDuration(self):
        if "duration" in self._errors:
            raise self._errors["duration"]
        return self._duration


class FakeListItem:
    def __init__(self, path, label="", title=None, duration=None, art=None, info_tag=None,
                 info_tag_error=None, art_errors=None):
        self._path = path
        self._label = label
        self._title = title
        self._duration = duration
        self._art = dict(art or {})
        self._info_tag = info_tag
        self._info_tag_error = info_tag_error
        self._art_errors = art_errors or {}
        self.art_keys = []

    def getPath(self):
        return self._path

    def getLabel(self):
        return self._label

    def getArt(self, key):
        # Kodi's getArt takes one key and returns one string: a no-arg call raises TypeError.
        self.art_keys.append(key)
        if key in self._art_errors:
            raise self._art_errors[key]
        return self._art.get(key, "")

    def getVideoInfoTag(self):
        if self._info_tag_error is not None:
            raise self._info_tag_error
        if self._info_tag is not None:
            return self._info_tag
        if self._title is None and self._duration is None:
            return None
        return FakeInfoTag(self._title, self._duration)


class KodiTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = fake_xbmc.install()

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
                                                 "start_time": 3723.5,
                                                 "duration": None})
        properties = [request for request in self.xbmc.jsonrpc_requests
                      if request["method"] == "Player.GetProperties"][0]
        self.assertEqual(properties["params"], {"playerid": 1,
                                                "properties": ["time", "totaltime"]})

    def test_playing_target_reports_the_total_duration(self):
        self.reply("Player.GetActivePlayers", [{"playerid": 1, "type": "video"}])
        self.reply("Player.GetItem", {"item": {"title": "Film", "file": "/media/movies/film.mkv"}})
        self.reply("Player.GetProperties",
                   {"time": {"hours": 0, "minutes": 1, "seconds": 30, "milliseconds": 0},
                    "totaltime": {"hours": 2, "minutes": 0, "seconds": 0, "milliseconds": 0}})
        target = kodi.playing_target()
        self.assertEqual(target["start_time"], 90.0)
        self.assertEqual(target["duration"], 7200.0)

    def test_playing_target_duration_is_none_without_a_total_time(self):
        cases = (("absent", {"time": {"seconds": 5}}),
                 ("zero", {"time": {"seconds": 5},
                           "totaltime": {"hours": 0, "minutes": 0, "seconds": 0}}),
                 ("not a time object", {"totaltime": "soon"}))
        for label, properties in cases:
            with self.subTest(case=label):
                self.reply("Player.GetActivePlayers", [{"playerid": 3, "type": "audio"}])
                self.reply("Player.GetItem", {"item": {"file": "/media/song.flac"}})
                self.reply("Player.GetProperties", properties)
                self.assertIsNone(kodi.playing_target()["duration"])

    def test_playing_target_falls_back_to_the_label_and_zero_without_a_time(self):
        self.reply("Player.GetActivePlayers", [{"playerid": 2, "type": "audio"}])
        self.reply("Player.GetItem", {"item": {"label": "Film (2020)",
                                               "file": "/media/movies/film.mkv"}})
        self.error_reply("Player.GetProperties")
        self.assertEqual(kodi.playing_target(), {"player_id": 2,
                                                 "path": "/media/movies/film.mkv",
                                                 "title": "Film (2020)",
                                                 "start_time": 0.0,
                                                 "duration": None})

    def test_stop_player_sends_player_stop(self):
        kodi.stop_player(1)
        self.assertEqual(self.xbmc.jsonrpc_requests[-1],
                         {"jsonrpc": "2.0", "method": "Player.Stop", "id": 1,
                          "params": {"playerid": 1}})

    def test_run_plugin_executes_the_run_plugin_builtin(self):
        url = "plugin://plugin.video.diop/?mode=cast&path=%2Fmedia%2Ffilm.mp4"
        kodi.run_plugin(url)
        self.assertEqual(self.xbmc.builtins, ["RunPlugin(%s)" % url])

    def test_play_item_plays_the_url_with_the_listitem(self):
        item = object()
        kodi.play_item("http://127.0.0.1:1/token/stub.wav", item)
        self.assertEqual(self.xbmc.played, [("http://127.0.0.1:1/token/stub.wav", item)])


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = fake_xbmc.install()
        self.addon = sys.modules["xbmcaddon"]
        self.addon.settings = {}

    def test_settings_reads_the_upnp_bridge_switch(self):
        self.assertIs(kodi.settings()["upnp_bridge"], False)
        for value in (True, "true", "1", "yes"):
            with self.subTest(value=value):
                self.addon.settings = {"upnp_bridge": value}
                self.assertIs(kodi.settings()["upnp_bridge"], True)
        self.addon.settings = {"upnp_bridge": "false"}
        self.assertIs(kodi.settings()["upnp_bridge"], False)

    def test_settings_applies_the_defaults_and_keeps_the_configured_values(self):
        self.addon.settings = {"library_dir": "/media/movies", "device_host": "",
                               "device_name": "", "bind_host": "", "ffmpeg_path": ""}
        settings = kodi.settings()
        self.assertEqual(settings["library_dir"], "/media/movies")
        self.assertEqual(settings["device_host"], const.DEFAULT_DEVICE_HOST)
        self.assertEqual(settings["device_name"], const.DEFAULT_DEVICE_NAME)
        self.assertEqual(settings["bind_host"], "")
        self.assertEqual(settings["ffmpeg_path"], const.DEFAULT_FFMPEG)
        self.assertIs(settings["upnp_bridge"], False)
        self.addon.settings = {"device_host": "10.0.0.5", "device_name": "TV",
                               "bind_host": "10.0.0.1", "ffmpeg_path": "/opt/ffmpeg"}
        settings = kodi.settings()
        self.assertEqual(settings["device_host"], "10.0.0.5")
        self.assertEqual(settings["device_name"], "TV")
        self.assertEqual(settings["bind_host"], "10.0.0.1")
        self.assertEqual(settings["ffmpeg_path"], "/opt/ffmpeg")


class ListItemTargetTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = fake_xbmc.install()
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
                         {"path": "/media/movies/film.mkv", "title": "Film", "art": None,
                          "duration": None})

    def test_listitem_target_falls_back_to_the_label(self):
        for listitem in (FakeListItem("/media/movies/film.mkv", label="Film (2020)", title=""),
                         FakeListItem("/media/movies/film.mkv", label="Film (2020)", title=None)):
            with self.subTest(title=listitem._title):
                sys.listitem = listitem
                self.assertEqual(kodi.listitem_target(),
                                 {"path": "/media/movies/film.mkv", "title": "Film (2020)",
                                  "art": None, "duration": None})

    def test_listitem_target_carries_no_title_when_kodi_gives_none(self):
        sys.listitem = FakeListItem("/media/movies/film.mkv", label="")
        self.assertEqual(kodi.listitem_target(),
                         {"path": "/media/movies/film.mkv", "title": None, "art": None,
                          "duration": None})

    def test_the_fake_listitem_get_art_requires_a_key(self):
        # Kodi's getArt takes a key: a no-arg call must fail, so the code has to pass one.
        with self.assertRaises(TypeError):
            FakeListItem("/media/movies/film.mkv").getArt()

    def test_listitem_target_reports_the_art_and_the_duration(self):
        listitem = FakeListItem("/media/movies/film.mkv", label="film.mkv", title="Film",
                                duration=7200,
                                art={"poster": "http://x/p.jpg", "thumb": "http://x/t.jpg",
                                     "banner": "http://x/b.jpg"})
        sys.listitem = listitem
        self.assertEqual(kodi.listitem_target(),
                         {"path": "/media/movies/film.mkv", "title": "Film",
                          "art": {"poster": "http://x/p.jpg", "thumb": "http://x/t.jpg",
                                   "banner": "http://x/b.jpg"},
                          "duration": 7200})
        self.assertEqual(listitem.art_keys, list(kodi.ART_KEYS))

    def test_art_keys_that_raise_or_are_empty_are_dropped(self):
        cases = (("one key raising",
                  FakeListItem("/x.mp4", art={"poster": "http://x/p.jpg", "fanart": "http://x/f.jpg"},
                               art_errors={"fanart": RuntimeError("no fanart")}),
                  {"poster": "http://x/p.jpg"}),
                 ("all empty", FakeListItem("/x.mp4", art={}), None),
                 ("only unknown keys", FakeListItem("/x.mp4",
                                                     art={"unknown": "http://x/u.jpg"}), None),
                 ("a non-string value", FakeListItem("/x.mp4", art={"poster": 5}), None))
        for label, listitem, expected in cases:
            with self.subTest(case=label):
                sys.listitem = listitem
                self.assertEqual(kodi.listitem_target()["art"], expected)

    def test_art_is_none_when_get_art_raises_for_every_key(self):
        broken = {key: RuntimeError("no art") for key in kodi.ART_KEYS}
        sys.listitem = FakeListItem("/x.mp4", art_errors=broken)
        self.assertIsNone(kodi.listitem_target()["art"])

    def test_a_duration_that_is_not_positive_is_none(self):
        cases = (("absent", {"title": "Film"}),
                 ("zero", {"title": "Film", "duration": 0}),
                 ("negative", {"title": "Film", "duration": -5}),
                 ("a string", {"title": "Film", "duration": "60"}),
                 ("a boolean", {"title": "Film", "duration": True}),
                 ("raising", {"info_tag": FakeInfoTag("Film", errors={
                     "duration": RuntimeError("no duration")})}))
        for label, kwargs in cases:
            with self.subTest(case=label):
                sys.listitem = FakeListItem("/x.mp4", label="film.mp4", **kwargs)
                self.assertIsNone(kodi.listitem_target()["duration"])

    def test_an_info_tag_that_raises_falls_back_to_the_label(self):
        sys.listitem = FakeListItem("/media/movies/film.mkv", label="Film (2020)",
                                    info_tag_error=RuntimeError("no info tag"))
        target = kodi.listitem_target()
        self.assertEqual(target["title"], "Film (2020)")
        self.assertIsNone(target["duration"])

    def test_a_title_that_raises_falls_back_to_the_label(self):
        sys.listitem = FakeListItem("/media/movies/film.mkv", label="Film (2020)",
                                    info_tag=FakeInfoTag(errors={
                                        "title": RuntimeError("no title")}))
        self.assertEqual(kodi.listitem_target()["title"], "Film (2020)")


class KodiPlayerBridgeTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = fake_xbmc.install()
        self.logs = []
        self.bridge = kodi.KodiPlayerBridge(self.log)

    def log(self, message, level="info"):
        self.logs.append((message, level))

    def reply(self, method, result):
        self.xbmc.replies[method] = json.dumps({"jsonrpc": "2.0", "result": result, "id": 1})

    def active(self, player_id=1):
        self.reply("Player.GetActivePlayers", [{"playerid": player_id, "type": "video"}])

    def playing(self, file):
        self.reply("Player.GetItem", {"item": {"file": file}})

    def methods(self):
        return [request["method"] for request in self.xbmc.jsonrpc_requests
                if request["method"] in ("Player.PlayPause", "Player.Stop")]

    def levels_of(self, needle):
        return [level for message, level in self.logs if needle in message]

    def test_construction_ran_the_xbmc_player_base_initializer(self):
        self.assertTrue(self.bridge.base_initialized)
        self.assertIn(self.bridge, self.xbmc.players)

    def test_pause_issues_play_pause_false_for_the_stub_player(self):
        self.active(2)
        self.playing(STUB_URL)
        self.bridge.pause(STUB_URL)
        self.assertEqual(self.xbmc.jsonrpc_requests[-1],
                         {"jsonrpc": "2.0", "method": "Player.PlayPause", "id": 1,
                          "params": {"playerid": 2, "play": False}})

    def test_resume_issues_play_pause_true_for_the_stub_player(self):
        self.active(2)
        self.playing(STUB_URL)
        self.bridge.resume(STUB_URL)
        self.assertEqual(self.xbmc.jsonrpc_requests[-1],
                         {"jsonrpc": "2.0", "method": "Player.PlayPause", "id": 1,
                          "params": {"playerid": 2, "play": True}})

    def test_stop_issues_player_stop_for_the_stub_player(self):
        self.active(3)
        self.playing(STUB_URL)
        self.bridge.stop(STUB_URL)
        self.assertEqual(self.xbmc.jsonrpc_requests[-1],
                         {"jsonrpc": "2.0", "method": "Player.Stop", "id": 1,
                          "params": {"playerid": 3}})

    def test_another_file_is_never_paused_resumed_or_stopped(self):
        for action in ("pause", "resume", "stop"):
            with self.subTest(action=action):
                self.xbmc.jsonrpc_requests.clear()
                self.logs.clear()
                self.active(1)
                self.playing("/media/movies/film.mkv")
                getattr(self.bridge, action)(STUB_URL)
                self.assertEqual(self.methods(), [])
                self.assertEqual(self.levels_of("not playing the stub"), ["debug"])

    def test_no_active_player_is_left_alone(self):
        for action in ("pause", "resume", "stop"):
            with self.subTest(action=action):
                self.xbmc.jsonrpc_requests.clear()
                self.reply("Player.GetActivePlayers", [])
                getattr(self.bridge, action)(STUB_URL)
                self.assertEqual(self.methods(), [])
                self.assertEqual([request["method"] for request in self.xbmc.jsonrpc_requests],
                                 ["Player.GetActivePlayers"])

    def test_an_unreadable_active_file_is_left_alone(self):
        self.active(1)
        self.xbmc.replies["Player.GetItem"] = json.dumps(
            {"jsonrpc": "2.0", "error": {"code": -1, "message": "failed"}, "id": 1})
        for action in ("pause", "resume", "stop"):
            with self.subTest(action=action):
                getattr(self.bridge, action)(STUB_URL)
        self.assertEqual(self.methods(), [])

    def test_callbacks_record_the_file_and_deliver_each_event(self):
        events = []
        self.bridge.set_handler(lambda kind, url: events.append((kind, url)))
        self.active(1)
        self.playing(STUB_URL)
        self.bridge.onPlayBackStarted()
        self.bridge.onAVStarted()
        self.bridge.onPlayBackPaused()
        self.bridge.onPlayBackResumed()
        self.bridge.onPlayBackStopped()
        self.assertEqual(events, [("started", STUB_URL), ("paused", STUB_URL),
                                  ("resumed", STUB_URL), ("stopped", STUB_URL)])
        # stopped cleared the record, so a late event delivers nothing.
        self.bridge.onPlayBackEnded()
        self.assertEqual(len(events), 4)
        self.bridge.onPlayBackStarted()
        self.bridge.onPlayBackEnded()
        self.assertEqual(events[-1], ("ended", STUB_URL))
        self.assertEqual(len(events), 5)

    def test_callbacks_without_a_recorded_file_deliver_nothing(self):
        events = []
        self.bridge.set_handler(lambda kind, url: events.append((kind, url)))
        self.reply("Player.GetActivePlayers", [])
        self.bridge.onPlayBackStarted()
        self.bridge.onAVStarted()
        self.bridge.onPlayBackPaused()
        self.bridge.onPlayBackStopped()
        self.assertEqual(events, [])

    def test_no_handler_is_tolerated(self):
        self.active(1)
        self.playing(STUB_URL)
        self.bridge.onPlayBackStarted()
        self.bridge.onAVStarted()
        self.bridge.onPlayBackEnded()
        self.assertEqual(self.logs, [])

    def test_a_handler_exception_is_logged_at_warning(self):
        def broken(kind, url):
            raise RuntimeError("kaboom")

        self.bridge.set_handler(broken)
        self.active(1)
        self.playing(STUB_URL)
        self.bridge.onPlayBackStarted()
        self.bridge.onPlayBackPaused()
        self.assertEqual(self.levels_of("handler failed"), ["warning"])
        self.assertIn("kaboom", [message for message, _ in self.logs
                                  if "handler failed" in message][0])


class ProgressTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = fake_xbmc.install()
        self.xbmcgui = sys.modules["xbmcgui"]

    def debug_messages(self):
        return [message for message, level in self.xbmc.logs
                if level == self.xbmc.LOGDEBUG and "background progress" in message]

    def test_progress_creates_and_closes_the_background_dialog(self):
        with kodi.progress("Preparing Film\u2026"):
            self.assertEqual(self.xbmcgui.events,
                             [("progress-create", "Diop", "Preparing Film\u2026")])
            self.assertEqual(len(self.xbmcgui.progress_dialogs), 1)
        self.assertEqual(self.xbmcgui.events,
                         [("progress-create", "Diop", "Preparing Film\u2026"),
                          ("progress-close",)])
        self.assertEqual(self.xbmcgui.progress_dialogs[0].closes, 1)

    def test_progress_uses_the_given_heading(self):
        with kodi.progress("Preparing Film\u2026", heading="Others"):
            pass
        self.assertEqual(self.xbmcgui.events[0],
                         ("progress-create", "Others", "Preparing Film\u2026"))

    def test_progress_closes_the_dialog_when_the_block_raises(self):
        with self.assertRaises(RuntimeError):
            with kodi.progress("Preparing Film\u2026"):
                raise RuntimeError("kaboom")
        self.assertEqual(self.xbmcgui.events[-1], ("progress-close",))
        self.assertEqual(self.xbmc.logs, [])

    def test_progress_is_a_silent_no_op_without_dialog_progress_bg(self):
        original = self.xbmcgui.DialogProgressBG
        self.addCleanup(setattr, self.xbmcgui, "DialogProgressBG", original)
        del self.xbmcgui.DialogProgressBG
        ran = False
        with kodi.progress("Preparing Film\u2026"):
            ran = True
        self.assertTrue(ran)
        self.assertEqual(self.xbmcgui.events, [])
        self.assertEqual(len(self.debug_messages()), 1)

    def test_progress_is_a_silent_no_op_when_create_raises(self):
        original = self.xbmcgui.DialogProgressBG
        self.addCleanup(setattr, self.xbmcgui, "DialogProgressBG", original)

        class Broken:
            def create(self, heading, message):
                raise RuntimeError("no GUI yet")

            def close(self):
                raise AssertionError("close must not be called after a failed create")

        self.xbmcgui.DialogProgressBG = Broken
        ran = False
        with kodi.progress("Preparing Film\u2026"):
            ran = True
        self.assertTrue(ran)
        self.assertEqual(self.xbmcgui.events, [])
        self.assertIn("no GUI yet", self.debug_messages()[0])

    def test_a_failing_close_is_logged_at_debug_and_never_raised(self):
        original = self.xbmcgui.DialogProgressBG
        self.addCleanup(setattr, self.xbmcgui, "DialogProgressBG", original)

        class BrokenClose(self.xbmcgui.DialogProgressBG):
            def close(self):
                raise RuntimeError("window is gone")

        self.xbmcgui.DialogProgressBG = BrokenClose
        with kodi.progress("Preparing Film\u2026"):
            pass
        self.assertIn("window is gone", self.debug_messages()[0])


if __name__ == "__main__":
    unittest.main()
