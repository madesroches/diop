import os
import shutil
import sys
import tempfile
import unittest
import urllib.parse

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "plugin.video.diop")
sys.path.insert(0, os.path.join(ADDON_DIR, "resources", "lib"))
sys.path.insert(0, ADDON_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_xbmc  # noqa: E402
import portability  # noqa: E402

fake_xbmc.install()

import control  # noqa: E402
import default  # noqa: E402
import kodi  # noqa: E402

PLUGIN_BASE = "plugin://plugin.video.diop/"
STUB_URL = "http://127.0.0.1:54321/0123456789abcdef0123456789abcdef/stub.wav"


class DefaultTest(unittest.TestCase):
    def setUp(self):
        self.xbmc = fake_xbmc.install()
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
        # Every dialog, cast_path call and notification in the order it happened.
        self.events = []
        self.xbmcgui.events = self.events
        self.cast_calls = []
        self.cast_reply = {"ok": True}
        self.stop_calls = 0
        self.stop_player_calls = []
        self.playing = None
        self.listitem_art = None
        self.cast_error = None
        self.stop_error = None
        self.patch(kodi, "notify", self.fake_notify)
        self.patch(kodi, "settings", lambda: dict(self.settings))
        self.patch(kodi, "control_json_path", lambda: "/tmp/diop-control.json")
        self.patch(kodi, "playing_target", self.fake_playing_target)
        self.patch(kodi, "stop_player", self.fake_stop_player)
        self.patch(kodi, "listitem_target", self.fake_listitem_target)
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

    def fake_notify(self, message, time=5000):
        self.notifications.append(message)
        self.events.append(("notification", message))

    def fake_playing_target(self):
        return self.playing

    def fake_listitem_target(self):
        if self.listitem_art is None:
            return None
        return {"path": "/media/movies/film.mkv", "title": "Film", "art": self.listitem_art,
                "duration": 7200}

    def fake_stop_player(self, player_id):
        self.stop_player_calls.append(player_id)

    def fake_cast_path(self, control_json_path, path, title=None, start_time=0.0, duration=None):
        self.cast_calls.append((path, title, start_time, duration))
        self.events.append(("cast_path", path))
        if self.cast_error is not None:
            raise self.cast_error
        return dict(self.cast_reply)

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

    def test_cast_mode_shows_a_preparing_progress_dialog_until_the_reply(self):
        path = self.path("first video.mp4")
        self.run_plugin(self.cast_query(path), handle=5)
        self.assertEqual(self.events, [
            ("progress-create", "Diop", "Preparing first video.mp4\u2026"),
            ("cast_path", path),
            ("progress-close",),
            ("notification", "Casting first video.mp4 to Salle de s\u00e9jour"),
        ])
        self.assertEqual(len(self.xbmcgui.progress_dialogs), 1)
        self.assertEqual(self.xbmcgui.progress_dialogs[0].closes, 1)

    def test_the_progress_dialog_names_the_title_when_there_is_one(self):
        self.run_plugin(self.cast_query(self.path("first video.mp4"), title="A Film"), handle=5)
        self.assertEqual(self.events[0], ("progress-create", "Diop", "Preparing A Film\u2026"))

    def test_the_progress_dialog_closes_before_a_control_error_notification(self):
        self.cast_error = control.ControlError("cannot cast first video.mp4: refused")
        path = self.path("first video.mp4")
        self.run_plugin(self.cast_query(path), handle=3)
        self.assertEqual(self.events, [
            ("progress-create", "Diop", "Preparing first video.mp4\u2026"),
            ("cast_path", path),
            ("progress-close",),
            ("notification", "cannot cast first video.mp4: refused"),
        ])

    def test_cast_current_shows_the_progress_dialog_for_the_playing_title(self):
        self.playing = {"player_id": 1, "path": "/media/movies/Film/film.mkv", "title": "Film",
                        "start_time": 743.25}
        self.run_plugin("mode=cast-current", handle=4)
        self.assertEqual(self.events, [
            ("progress-create", "Diop", "Preparing Film\u2026"),
            ("cast_path", "/media/movies/Film/film.mkv"),
            ("progress-close",),
            ("notification", "Casting Film to Salle de s\u00e9jour"),
        ])

    def test_the_listing_shows_no_progress_dialog(self):
        self.run_plugin("", handle=7)
        self.assertEqual(self.events, [])
        self.assertEqual(self.xbmcgui.progress_dialogs, [])

    def test_stop_mode_shows_no_progress_dialog(self):
        self.run_plugin("mode=stop", handle=8)
        self.assertEqual(self.events, [("notification", "Stopped casting")])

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
        portability.symlink_or_skip(target, os.path.join(self.tmpdir, "escape.mp4"))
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
        self.assertEqual(self.cast_calls, [(path, "A Film", 2.5, None)])
        self.assertEqual(self.notifications, ["Casting A Film to Salle de séjour"])
        self.assertEqual(self.xbmcplugin.resolved, [(5, False)])

    def test_cast_mode_without_a_title_notifies_the_file_name(self):
        path = self.path("first video.mp4")
        self.run_plugin(self.cast_query(path), handle=5)
        self.assertEqual(self.cast_calls, [(path, None, 0.0, None)])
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
        self.assertEqual(self.xbmc.played, [])

    def test_a_stub_reply_resolves_a_listitem_for_a_real_handle(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 60.0}
        self.run_plugin(self.cast_query(self.path("first video.mp4")), handle=5)
        self.assertEqual(self.notifications, ["Casting first video.mp4 to Salle de séjour"])
        self.assertEqual(self.xbmcplugin.resolved, [(5, True)])
        item = self.xbmcplugin.resolved_items[0]
        self.assertEqual(item.label, "first video.mp4")
        self.assertEqual(item.path, STUB_URL)
        self.assertEqual(item.mime, "audio/wav")
        self.assertEqual(item.info_tag.title, "first video.mp4")
        self.assertEqual(item.info_tag.duration, 60)
        self.assertEqual(item.art_calls, [])
        self.assertEqual(self.xbmc.played, [])

    def test_a_stub_reply_without_a_handle_plays_through_the_kodi_player(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 60.0}
        self.run_plugin(self.cast_query(self.path("first video.mp4")), handle=-1)
        self.assertEqual(self.xbmcplugin.resolved, [])
        self.assertEqual(len(self.xbmc.played), 1)
        url, item = self.xbmc.played[0]
        self.assertEqual(url, STUB_URL)
        self.assertEqual(item.path, STUB_URL)
        self.assertEqual(item.label, "first video.mp4")
        self.assertEqual(item.mime, "audio/wav")
        self.assertEqual(item.info_tag.title, "first video.mp4")
        self.assertEqual(item.info_tag.duration, 60)

    def test_the_url_title_is_the_stub_title(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 60.0}
        self.run_plugin(self.cast_query(self.path("first video.mp4"), title="A Film"), handle=5)
        item = self.xbmcplugin.resolved_items[0]
        self.assertEqual(item.label, "A Film")
        self.assertEqual(item.info_tag.title, "A Film")
        self.assertEqual(self.notifications, ["Casting A Film to Salle de séjour"])

    def test_a_reply_without_a_stub_url_resolves_false_and_never_plays(self):
        self.run_plugin(self.cast_query(self.path("first video.mp4")), handle=5)
        self.assertEqual(self.xbmcplugin.resolved, [(5, False)])
        self.assertEqual(self.xbmc.played, [])

    def test_art_from_the_url_reaches_set_art(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 60.0}
        self.run_plugin(self.cast_query(self.path("first video.mp4"),
                                        **{"art.poster": "http://x/p.jpg"}), handle=5)
        item = self.xbmcplugin.resolved_items[0]
        self.assertEqual(item.art_calls, [{"poster": "http://x/p.jpg"}])

    def test_an_empty_art_argument_falls_back_to_the_listitem_art(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 60.0}
        self.listitem_art = {"poster": "http://kodi/p.jpg", "fanart": "http://kodi/f.jpg"}
        for extra in ({"art.poster": ""}, {}):
            with self.subTest(extra=extra):
                self.xbmcplugin.resolved_items.clear()
                self.run_plugin(self.cast_query(self.path("first video.mp4"), **extra), handle=5)
                item = self.xbmcplugin.resolved_items[0]
                self.assertEqual(item.art,
                                 {"poster": "http://kodi/p.jpg", "fanart": "http://kodi/f.jpg"})

    def test_set_art_is_not_called_when_both_art_sources_are_empty(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 60.0}
        self.listitem_art = None
        self.run_plugin(self.cast_query(self.path("first video.mp4")), handle=5)
        self.assertEqual(self.xbmcplugin.resolved_items[0].art_calls, [])
        self.listitem_art = {}
        self.xbmcplugin.resolved_items.clear()
        self.run_plugin(self.cast_query(self.path("first video.mp4")), handle=5)
        self.assertEqual(self.xbmcplugin.resolved_items[0].art_calls, [])

    def test_the_reply_duration_wins_over_the_url_duration(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 90.0}
        self.run_plugin(self.cast_query(self.path("first video.mp4"), duration="12.5"), handle=5)
        self.assertEqual(self.cast_calls, [(self.path("first video.mp4"), None, 0.0, 12.5)])
        self.assertEqual(self.xbmcplugin.resolved_items[0].info_tag.duration, 90)

    def test_the_url_duration_is_the_stub_duration_without_a_reply_one(self):
        self.cast_reply = {"ok": True, "stub_url": STUB_URL}
        self.run_plugin(self.cast_query(self.path("first video.mp4"), duration="45.4"), handle=5)
        self.assertEqual(self.xbmcplugin.resolved_items[0].info_tag.duration, 45)

    def test_cast_mode_passes_the_duration_and_the_art_to_start_stub(self):
        calls = []
        self.patch(default, "_start_stub", lambda *args: calls.append(args))
        path = self.path("first video.mp4")
        self.run_plugin(self.cast_query(path, duration="12.5", **{"art.poster": "http://x"}),
                        handle=5)
        self.assertEqual(self.cast_calls, [(path, None, 0.0, 12.5)])
        self.assertEqual(calls, [(5, {"ok": True}, path, None, 12.5, {"poster": "http://x"})])

    def test_an_invalid_duration_is_notified_and_never_casts(self):
        path = self.path("first video.mp4")
        for duration in ("soon", "0", "-1", "inf", "nan", "-0.5"):
            with self.subTest(duration=duration):
                self.notifications.clear()
                self.xbmcplugin.resolved.clear()
                self.run_plugin(self.cast_query(path, duration=duration), handle=6)
                self.assertEqual(self.notifications, ["Invalid duration"])
                self.assertEqual(self.xbmcplugin.resolved, [(6, False)])
        self.assertEqual(self.cast_calls, [])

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
        self.assertEqual(self.cast_calls, [("/media/movies/Film/film.mkv", "Film", 743.25, None)])
        self.assertEqual(self.notifications, ["Casting Film to Salle de séjour"])
        self.assertEqual(self.stop_player_calls, [1])
        self.assertEqual(self.xbmcplugin.resolved, [(4, False)])

    def test_cast_current_passes_the_playing_duration_and_starts_the_stub(self):
        self.playing = {"player_id": 1, "path": "/media/movies/Film/film.mkv", "title": "Film",
                        "start_time": 743.25, "duration": 5400.0}
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 5400.0}
        self.run_plugin("mode=cast-current", handle=4)
        self.assertEqual(self.cast_calls, [("/media/movies/Film/film.mkv", "Film", 743.25, 5400.0)])
        self.assertEqual(self.stop_player_calls, [1])
        self.assertEqual(self.xbmcplugin.resolved, [(4, True)])
        item = self.xbmcplugin.resolved_items[0]
        self.assertEqual(item.label, "Film")
        self.assertEqual(item.path, STUB_URL)
        self.assertEqual(item.info_tag.duration, 5400)

    def test_cast_current_stops_the_old_player_before_playing_the_stub(self):
        order = []
        self.patch(kodi, "stop_player", lambda player_id: order.append(("stop_player", player_id)))
        self.patch(kodi, "play_item", lambda url, item: order.append(("play_item", url)))
        self.playing = {"player_id": 7, "path": "/media/movies/film.mp4", "title": "Film",
                        "start_time": 0.0, "duration": 3600.0}
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 3600.0}
        self.run_plugin("mode=cast-current", handle=-1)
        self.assertEqual(order, [("stop_player", 7), ("play_item", STUB_URL)])
        self.assertEqual(self.xbmcplugin.resolved, [])

    def test_cast_current_with_a_titleless_playing_item_uses_the_file_name(self):
        self.playing = {"player_id": 2, "path": "/media/movies/film.mp4", "title": None,
                        "start_time": 0.0, "duration": 3600.0}
        self.cast_reply = {"ok": True, "stub_url": STUB_URL, "duration": 3600.0}
        self.run_plugin("mode=cast-current", handle=4)
        item = self.xbmcplugin.resolved_items[0]
        self.assertEqual(item.label, "film.mp4")
        self.assertEqual(item.info_tag.title, "film.mp4")

    def test_cast_current_leaves_the_player_playing_when_the_cast_fails(self):
        self.playing = {"player_id": 2, "path": "/media/movies/film.mp4", "title": None,
                        "start_time": 3.0, "duration": 3600.0}
        self.cast_error = control.ControlError("Diop service is not running")
        self.run_plugin("mode=cast-current", handle=4)
        self.assertEqual(self.cast_calls, [("/media/movies/film.mp4", None, 3.0, 3600.0)])
        self.assertEqual(self.notifications, ["Diop service is not running"])
        self.assertEqual(self.stop_player_calls, [])
        self.assertEqual(self.xbmcplugin.resolved, [(4, False)])
        self.assertEqual(self.xbmc.played, [])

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
