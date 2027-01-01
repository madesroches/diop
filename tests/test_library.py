import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import library
import portability


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="diop-library-")
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for root, dirs, files in os.walk(self.tmpdir):
            for name in dirs + files:
                try:
                    os.chmod(os.path.join(root, name), 0o700)
                except OSError:
                    pass
        try:
            os.chmod(self.tmpdir, 0o700)
        except OSError:
            pass
        shutil.rmtree(self.tmpdir, True)

    def touch(self, name, content=b""):
        path = os.path.join(self.tmpdir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def test_extension_filter_and_sort(self):
        for name in ("b.mp4", "A.MP4", "c.webm", "d.ts", "e.mov", "f.M4V", "z.txt", "y.mkv",
                     "noext"):
            self.touch(name)
        self.assertEqual(library.list_videos(self.tmpdir),
                         sorted(["b.mp4", "A.MP4", "c.webm", "d.ts", "e.mov", "f.M4V", "y.mkv"]))

    def test_mkv_is_listed_in_any_case(self):
        for name in ("a.mkv", "b.MKV", "c.Mkv", "d.txt"):
            self.touch(name)
        listing = library.list_videos(self.tmpdir)
        for name in ("a.mkv", "b.MKV", "c.Mkv"):
            with self.subTest(name=name):
                self.assertIn(name, listing)
        self.assertEqual(listing, ["a.mkv", "b.MKV", "c.Mkv"])

    def test_directories_and_dotfiles_are_skipped(self):
        self.touch("video.mp4")
        self.touch(".hidden.mp4")
        os.mkdir(os.path.join(self.tmpdir, "folder.mp4"))
        self.touch(os.path.join("nested", "deep.mp4"))
        self.assertEqual(library.list_videos(self.tmpdir), ["video.mp4"])

    def test_names_with_spaces_and_non_ascii(self):
        names = ["first video.mp4", "éà ü.webm", "日本語.mp4"]
        for name in names:
            self.touch(name)
        self.assertEqual(library.list_videos(self.tmpdir), sorted(names))

    def test_missing_and_empty_directories_list_nothing(self):
        self.assertEqual(library.list_videos(""), [])
        self.assertEqual(library.list_videos(os.path.join(self.tmpdir, "absent")), [])
        self.assertEqual(library.list_videos(None), [])
        self.assertFalse(library.usable_dir(""))
        self.assertFalse(library.usable_dir(os.path.join(self.tmpdir, "absent")))
        self.assertTrue(library.usable_dir(self.tmpdir))

    def test_an_unreadable_directory_lists_nothing_and_is_not_usable(self):
        if not hasattr(os, "geteuid"):
            self.skipTest("chmod cannot make a directory unreadable on this platform")
        if os.geteuid() == 0:
            self.skipTest("running as root: chmod 000 stays readable")
        locked = os.path.join(self.tmpdir, "locked")
        os.mkdir(locked)
        self.touch(os.path.join("locked", "video.mp4"))
        os.chmod(locked, 0o000)
        self.assertEqual(library.list_videos(locked), [])
        self.assertFalse(library.usable_dir(locked))

    def test_resolve_file_accepts_a_plain_name(self):
        path = self.touch("first video.mp4")
        self.assertEqual(library.resolve_file(self.tmpdir, "first video.mp4"), path)

    def test_resolve_file_rejects_bad_names(self):
        self.touch("first video.mp4")
        os.mkdir(os.path.join(self.tmpdir, "folder"))
        for name in ("..", ".", "../first video.mp4", "sub/first video.mp4", "sub\\first video.mp4",
                     "absent.mp4", "folder", ".hidden.mp4", "", None):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    library.resolve_file(self.tmpdir, name)

    def test_resolve_file_rejects_a_symlink_leaving_the_library(self):
        outside = tempfile.mkdtemp(prefix="diop-outside-")
        self.addCleanup(shutil.rmtree, outside, True)
        target = os.path.join(outside, "video.mp4")
        with open(target, "wb") as handle:
            handle.write(b"0123")
        portability.symlink_or_skip(target, os.path.join(self.tmpdir, "link.mp4"))
        with self.assertRaises(ValueError):
            library.resolve_file(self.tmpdir, "link.mp4")

    def test_resolve_path_accepts_a_file_under_a_root(self):
        path = self.touch("first video.mp4")
        self.assertEqual(library.resolve_path([self.tmpdir], path), os.path.realpath(path))

    def test_resolve_path_accepts_a_nested_file_under_a_second_root(self):
        second = tempfile.mkdtemp(prefix="diop-source-")
        self.addCleanup(shutil.rmtree, second, True)
        nested = os.path.join(second, "movies", "Film (2020)", "film.mkv")
        os.makedirs(os.path.dirname(nested))
        with open(nested, "wb") as handle:
            handle.write(b"0")
        self.assertEqual(library.resolve_path([self.tmpdir, second], nested), os.path.realpath(nested))

    def test_resolve_path_rejects_a_path_it_cannot_cast(self):
        path = self.touch("first video.mp4")
        os.makedirs(os.path.join(self.tmpdir, "folder"))
        cases = (
            ("a directory named like a file", os.path.join(self.tmpdir, "folder")),
            ("a relative path", "first video.mp4"),
            ("an smb:// path", "smb://host/share/first video.mp4"),
            ("a plugin:// path", "plugin://plugin.video.diop/?mode=cast&path=" + path),
            ("a stack:// path", "stack://" + path + " , " + path),
            ("a missing file", os.path.join(self.tmpdir, "absent.mp4")),
            ("an empty path", ""),
            ("no path", None),
        )
        for label, candidate in cases:
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    library.resolve_path([self.tmpdir], candidate)

    def test_resolve_path_rejects_a_symlink_leaving_every_root(self):
        outside = tempfile.mkdtemp(prefix="diop-outside-")
        self.addCleanup(shutil.rmtree, outside, True)
        target = os.path.join(outside, "video.mp4")
        with open(target, "wb") as handle:
            handle.write(b"0123")
        link = os.path.join(self.tmpdir, "link.mp4")
        portability.symlink_or_skip(target, link)
        self.assertEqual(library.resolve_path([self.tmpdir, outside], link), os.path.realpath(target))
        with self.assertRaises(ValueError):
            library.resolve_path([self.tmpdir], link)

    def test_resolve_path_rejects_a_root_that_is_only_a_name_prefix(self):
        base = tempfile.mkdtemp(prefix="diop-prefix-")
        self.addCleanup(shutil.rmtree, base, True)
        root = os.path.join(base, "movies")
        other = os.path.join(base, "movies2")
        os.mkdir(root)
        os.mkdir(other)
        path = os.path.join(other, "x.mp4")
        with open(path, "wb") as handle:
            handle.write(b"0")
        with self.assertRaises(ValueError):
            library.resolve_path([root], path)

    def test_resolve_path_rejects_a_file_when_no_usable_root_is_given(self):
        path = self.touch("first video.mp4")
        for roots in ([], None, [""], ["relative"], [None]):
            with self.subTest(roots=roots):
                with self.assertRaises(ValueError) as context:
                    library.resolve_path(roots, path)
                self.assertIn("is not inside the library directory or a Kodi video source",
                              str(context.exception))


if __name__ == "__main__":
    unittest.main()
