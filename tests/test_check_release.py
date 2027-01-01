import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))

from build_repo import read_addon
from check_release import ReleaseError, check_release, parse_tag


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_repo(root, version="0.1.0", changelog="v0.1.0\n- first release\n"):
    addon_dir = root / "plugin.video.diop"
    write(addon_dir / "addon.xml",
          '<?xml version="1.0" encoding="UTF-8"?>\n'
          '<addon id="plugin.video.diop" name="Diop" version="%s">\n</addon>\n' % version)
    if changelog is not None:
        write(addon_dir / "changelog.txt", changelog)
    return addon_dir


class ParseTagTest(unittest.TestCase):
    def test_parses_version(self):
        self.assertEqual(parse_tag("v0.2.0"), "0.2.0")
        self.assertEqual(parse_tag("v1.2.3.4"), "1.2.3.4")

    def test_rejects_bad_tags(self):
        for tag in ["0.2.0", "vfoo", "v1", "v0.1.0-rc1", "v1.", "v"]:
            with self.subTest(tag=tag):
                with self.assertRaises(ReleaseError):
                    parse_tag(tag)


class CheckReleaseTest(unittest.TestCase):
    def test_matching_tag_addon_and_changelog_returns_version(self):
        with tempfile.TemporaryDirectory() as temp:
            make_repo(Path(temp), version="0.1.0", changelog="v0.1.0\n- first release\n")
            self.assertEqual(check_release(Path(temp), "v0.1.0"), "0.1.0")

    def test_tag_differing_from_addon_version_raises(self):
        with tempfile.TemporaryDirectory() as temp:
            make_repo(Path(temp), version="0.1.0", changelog="v0.2.0\n- next\n")
            with self.assertRaises(ReleaseError):
                check_release(Path(temp), "v0.2.0")

    def test_missing_changelog_raises(self):
        with tempfile.TemporaryDirectory() as temp:
            make_repo(Path(temp), version="0.1.0", changelog=None)
            with self.assertRaises(ReleaseError):
                check_release(Path(temp), "v0.1.0")

    def test_changelog_with_other_newest_entry_raises(self):
        with tempfile.TemporaryDirectory() as temp:
            make_repo(Path(temp), version="0.1.0", changelog="v0.0.9\n- old\nv0.1.0\n- new\n")
            with self.assertRaises(ReleaseError):
                check_release(Path(temp), "v0.1.0")

    def test_malformed_addon_xml_raises_release_error(self):
        with tempfile.TemporaryDirectory() as temp:
            addon_dir = make_repo(Path(temp), version="0.1.0")
            write(addon_dir / "addon.xml", "<addon id='plugin.video.diop'")
            with self.assertRaises(ReleaseError):
                check_release(Path(temp), "v0.1.0")

    def test_missing_addon_xml_raises_release_error(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "plugin.video.diop").mkdir()
            with self.assertRaises(ReleaseError):
                check_release(Path(temp), "v0.1.0")

    def test_blank_lines_before_first_entry_are_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            make_repo(Path(temp), version="0.1.0", changelog="\n\nv0.1.0\n- first release\n")
            self.assertEqual(check_release(Path(temp), "v0.1.0"), "0.1.0")

    def test_empty_changelog_raises(self):
        with tempfile.TemporaryDirectory() as temp:
            make_repo(Path(temp), version="0.1.0", changelog="\n\n")
            with self.assertRaises(ReleaseError):
                check_release(Path(temp), "v0.1.0")


class RealRepoCheckReleaseTest(unittest.TestCase):
    def test_real_repo_tag_matches_addon_and_changelog(self):
        _, plugin_version = read_addon(REPO_ROOT / "plugin.video.diop")
        self.assertEqual(check_release(REPO_ROOT, "v" + plugin_version), plugin_version)


if __name__ == "__main__":
    unittest.main()
