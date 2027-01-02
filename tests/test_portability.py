import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import portability


class SymlinkOrSkipTest(unittest.TestCase):
    def test_a_refused_symlink_skips_the_test_instead_of_raising(self):
        tmpdir = tempfile.mkdtemp(prefix="diop-portability-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        link = os.path.join(tmpdir, "absent", "link.mp4")
        with self.assertRaises(unittest.SkipTest) as context:
            portability.symlink_or_skip(os.path.join(tmpdir, "video.mp4"), link)
        message = str(context.exception)
        # OSError renders paths with repr escaping on Windows, so accept either spelling.
        self.assertTrue(any(candidate in message
                            for candidate in (link, link.replace("\\", "\\\\"))), message)

    def test_a_permitted_symlink_points_at_the_target(self):
        tmpdir = tempfile.mkdtemp(prefix="diop-portability-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        target = os.path.join(tmpdir, "video.mp4")
        with open(target, "wb") as handle:
            handle.write(b"0123")
        link = os.path.join(tmpdir, "link.mp4")
        try:
            portability.symlink_or_skip(target, link)
        except unittest.SkipTest as exc:
            self.skipTest(str(exc))
        self.assertTrue(os.path.islink(link))
        with open(link, "rb") as handle:
            self.assertEqual(handle.read(), b"0123")


if __name__ == "__main__":
    unittest.main()
