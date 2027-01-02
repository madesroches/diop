import os
import sys
import unittest
import urllib.parse

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "plugin.video.diop")
sys.path.insert(0, os.path.join(ADDON_DIR, "resources", "lib"))
sys.path.insert(0, ADDON_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_xbmc  # noqa: E402

fake_xbmc.install()

import context  # noqa: E402
import control  # noqa: E402
import kodi  # noqa: E402


class ContextTest(unittest.TestCase):
    def setUp(self):
        fake_xbmc.install()
        self.target = None
        self.notifications = []
        self.plugin_urls = []
        self.patch(kodi, "listitem_target", lambda: self.target)
        self.patch(kodi, "run_plugin", lambda url: self.plugin_urls.append(url))
        self.patch(kodi, "notify", lambda message, time=5000: self.notifications.append(message))

    def patch(self, module, name, value):
        original = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, original)

    def test_a_listitem_with_a_path_runs_the_cast_action_for_it(self):
        self.target = {"path": "/media/movies/film.mkv", "title": "Film"}
        context.main()
        self.assertEqual(self.plugin_urls, [control.cast_url("/media/movies/film.mkv", "Film")])
        self.assertEqual(self.notifications, [])

    def test_a_listitem_without_a_title_still_casts_its_path(self):
        self.target = {"path": "/media/movies/film.mkv", "title": None}
        context.main()
        self.assertEqual(self.plugin_urls, [control.cast_url("/media/movies/film.mkv")])
        self.assertEqual(self.notifications, [])

    def test_a_listitem_with_art_and_duration_carries_them_in_the_url(self):
        self.target = {"path": "/media/movies/film.mkv", "title": "Film",
                       "duration": 7200, "art": {"poster": "http://x/p.jpg",
                                                  "fanart": "http://x/f.jpg"}}
        context.main()
        self.assertEqual(self.plugin_urls,
                         [control.cast_url("/media/movies/film.mkv", "Film", duration=7200,
                                           art={"poster": "http://x/p.jpg",
                                                "fanart": "http://x/f.jpg"})])
        params = urllib.parse.parse_qs(self.plugin_urls[0].split("?", 1)[1])
        self.assertEqual(params["duration"], ["7200.000"])
        self.assertEqual(params["art.poster"], ["http://x/p.jpg"])
        self.assertEqual(params["art.fanart"], ["http://x/f.jpg"])
        self.assertEqual(self.notifications, [])

    def test_a_listitem_without_art_or_duration_still_produces_the_plain_url(self):
        self.target = {"path": "/media/movies/film.mkv", "title": "Film", "duration": None,
                       "art": None}
        context.main()
        self.assertEqual(self.plugin_urls, [control.cast_url("/media/movies/film.mkv", "Film")])
        params = urllib.parse.parse_qs(self.plugin_urls[0].split("?", 1)[1])
        self.assertEqual(list(params), ["mode", "path", "title"])
        self.assertEqual(self.notifications, [])

    def test_no_listitem_notifies_that_there_is_no_file_to_cast(self):
        context.main()
        self.assertEqual(self.notifications, ["No file to cast"])
        self.assertEqual(self.plugin_urls, [])

    def test_a_listitem_without_a_path_notifies_that_there_is_no_file_to_cast(self):
        for path in ("", None):
            with self.subTest(path=path):
                self.notifications.clear()
                self.target = {"path": path, "title": "Film"}
                context.main()
                self.assertEqual(self.notifications, ["No file to cast"])
        self.assertEqual(self.plugin_urls, [])


if __name__ == "__main__":
    unittest.main()
