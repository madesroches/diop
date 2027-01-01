import hashlib
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))

from build_repo import (BuildError, build, build_zip, find_addons, read_addon,
                        render_addons_xml, render_index_html)

PLUGIN_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<addon id="plugin.video.diop" name="Diop" version="0.1.0" provider-name="diop">
    <extension point="xbmc.addon.metadata">
        <summary lang="en_GB">Cast your library</summary>
    </extension>
</addon>
"""

REPOSITORY_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<addon id="repository.diop" name="Diop repository" version="0.1.0" provider-name="diop">
    <extension point="xbmc.addon.repository" name="Diop repository">
        <dir minversion="21.0.0">
            <info compressed="false">https://example.invalid/addons.xml</info>
        </dir>
    </extension>
</addon>
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_addon(root, addon_id, version="0.1.0"):
    write(root / addon_id / "addon.xml",
          '<?xml version="1.0" encoding="UTF-8"?>\n'
          '<addon id="%s" name="%s" version="%s">\n</addon>\n' % (addon_id, addon_id, version))
    return root / addon_id


class FindAddonsTest(unittest.TestCase):
    def test_finds_only_addon_directories_sorted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_addon(root, "plugin.video.diop")
            make_addon(root, "repository.diop")
            write(root / "not_an_addon" / "notes.txt", "x")
            write(root / "loose_file.txt", "x")
            found = find_addons(root)
            self.assertEqual([path.name for path in found],
                             ["plugin.video.diop", "repository.diop"])

    def test_read_addon_returns_id_and_version(self):
        with tempfile.TemporaryDirectory() as temp:
            addon_dir = make_addon(Path(temp), "plugin.video.diop", "0.2.3")
            self.assertEqual(read_addon(addon_dir), ("plugin.video.diop", "0.2.3"))

    def test_read_addon_rejects_malformed_xml(self):
        with tempfile.TemporaryDirectory() as temp:
            addon_dir = Path(temp) / "plugin.video.diop"
            write(addon_dir / "addon.xml", "<addon id='plugin.video.diop'")
            with self.assertRaises(BuildError):
                read_addon(addon_dir)

    def test_read_addon_rejects_missing_file(self):
        with tempfile.TemporaryDirectory() as temp:
            addon_dir = Path(temp) / "plugin.video.diop"
            addon_dir.mkdir()
            with self.assertRaises(BuildError):
                read_addon(addon_dir)

    def test_read_addon_rejects_id_directory_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            addon_dir = make_addon(Path(temp), "plugin.video.diop")
            write(addon_dir / "addon.xml",
                  '<addon id="other.id" name="Other" version="0.1.0"></addon>')
            with self.assertRaises(BuildError):
                read_addon(addon_dir)


class BuildZipTest(unittest.TestCase):
    def test_zip_contents_sorted_and_filtered(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            addon_dir = make_addon(root, "plugin.video.diop", "0.1.0")
            write(addon_dir / "resources" / "lib" / "mod.py", "VALUE = 1\n")
            write(addon_dir / "__pycache__" / "x.pyc", "junk")
            write(addon_dir / "foo.pyc", "junk")
            write(addon_dir / ".DS_Store", "junk")
            zip_path = build_zip(addon_dir, "plugin.video.diop", "0.1.0", root / "dist")
            self.assertEqual(zip_path, root / "dist" / "plugin.video.diop"
                             / "plugin.video.diop-0.1.0.zip")
            with zipfile.ZipFile(zip_path) as archive:
                self.assertEqual(archive.namelist(), [
                    "plugin.video.diop/addon.xml",
                    "plugin.video.diop/resources/lib/mod.py",
                ])
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.read("plugin.video.diop/resources/lib/mod.py"),
                                 b"VALUE = 1\n")

    def test_rebuild_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            addon_dir = make_addon(root, "plugin.video.diop", "0.1.0")
            write(addon_dir / "default.py", "print('hi')\n")
            first = build_zip(addon_dir, "plugin.video.diop", "0.1.0", root / "one")
            second = build_zip(addon_dir, "plugin.video.diop", "0.1.0", root / "two")
            self.assertEqual(first.read_bytes(), second.read_bytes())


class RenderAddonsXmlTest(unittest.TestCase):
    def test_includes_distributed_addon_and_skips_repository(self):
        text = render_addons_xml([PLUGIN_XML, REPOSITORY_XML])
        self.assertTrue(text.startswith('<?xml version="1.0" encoding="UTF-8"?>\n'))
        self.assertEqual(text.count("<?xml"), 1)
        root = ET.fromstring(text)
        self.assertEqual(root.tag, "addons")
        self.assertEqual([child.get("id") for child in root], ["plugin.video.diop"])
        plugin = root.find("addon")
        self.assertEqual(plugin.get("version"), "0.1.0")
        self.assertIsNotNone(plugin.find("extension"))
        self.assertNotIn("repository.diop", text)

    def test_empty_distributed_list_raises(self):
        with self.assertRaises(BuildError):
            render_addons_xml([])
        with self.assertRaises(BuildError):
            render_addons_xml([REPOSITORY_XML])

    def test_preserves_addon_xml_formatting(self):
        text = render_addons_xml([PLUGIN_XML])
        self.assertIn('  <addon id="plugin.video.diop" name="Diop" version="0.1.0" '
                      'provider-name="diop">', text)
        self.assertIn('    <extension point="xbmc.addon.metadata">', text)


class RenderIndexHtmlTest(unittest.TestCase):
    def test_links_repository_zip(self):
        text = render_index_html(["repository.diop/repository.diop-0.1.0.zip"])
        self.assertIn("<title>Diop add-on repository</title>", text)
        self.assertIn('<a href="repository.diop/repository.diop-0.1.0.zip">'
                      "repository.diop-0.1.0.zip</a>", text)
        self.assertIn('<a href="addons.xml">addons.xml</a>', text)
        self.assertIn('<a href="addons.xml.md5">addons.xml.md5</a>', text)

    def test_escapes_href_and_text(self):
        text = render_index_html(['repository.evil/a&b<c>.zip'])
        self.assertIn('<a href="repository.evil/a&amp;b&lt;c&gt;.zip">'
                      "a&amp;b&lt;c&gt;.zip</a>", text)
        self.assertNotIn("<c>", text)

    def test_empty_list_still_returns_page(self):
        text = render_index_html([])
        self.assertIn("<title>Diop add-on repository</title>", text)
        self.assertIn("<a href=\"addons.xml\">addons.xml</a>", text)
        self.assertNotIn("<li>", text)

    def test_output_is_deterministic(self):
        hrefs = ["repository.a/repository.a-1.0.zip",
                 "repository.b/repository.b-2.0.zip"]
        self.assertEqual(render_index_html(hrefs), render_index_html(hrefs))


class BuildTest(unittest.TestCase):
    def make_repo(self, root):
        plugin = make_addon(root, "plugin.video.diop", "0.1.0")
        write(plugin / "default.py", "print('hi')\n")
        write(plugin / "resources" / "lib" / "const.py", "X = 1\n")
        repository = root / "repository.diop"
        write(repository / "addon.xml", REPOSITORY_XML)
        return plugin, repository

    def test_build_writes_index_checksum_and_zips(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            self.make_repo(root)
            out = Path(temp) / "dist"
            build(root, out)
            addons_xml = (out / "addons.xml").read_bytes()
            self.assertEqual((out / "addons.xml.md5").read_text(encoding="utf-8"),
                             hashlib.md5(addons_xml).hexdigest() + "\n")
            self.assertTrue((out / "plugin.video.diop" / "plugin.video.diop-0.1.0.zip").is_file())
            self.assertTrue((out / "repository.diop" / "repository.diop-0.1.0.zip").is_file())
            index = ET.fromstring(addons_xml)
            self.assertEqual([child.get("id") for child in index], ["plugin.video.diop"])
            self.assertTrue((out / "index.html").is_file())

    def test_build_index_links_only_repository_zips(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            self.make_repo(root)
            out = Path(temp) / "dist"
            build(root, out)
            text = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="repository.diop/repository.diop-0.1.0.zip"', text)
            self.assertNotIn("plugin.video.diop", text)

    def test_rebuild_index_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            self.make_repo(root)
            out = Path(temp) / "dist"
            build(root, out)
            first = (out / "index.html").read_bytes()
            build(root, out)
            self.assertEqual((out / "index.html").read_bytes(), first)

    def test_rebuild_clears_stale_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            self.make_repo(root)
            out = Path(temp) / "dist"
            build(root, out)
            stale = out / "stale.zip"
            stale.write_text("stale", encoding="utf-8")
            build(root, out)
            self.assertFalse(stale.exists())
            self.assertTrue((out / "addons.xml").is_file())

    def test_empty_existing_output_directory_is_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            self.make_repo(root)
            out = Path(temp) / "empty"
            out.mkdir()
            build(root, out)
            self.assertTrue((out / "addons.xml").is_file())

    def test_refuses_addon_directory_as_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            plugin, _ = self.make_repo(root)
            before = sorted(path.name for path in plugin.iterdir())
            with self.assertRaises(BuildError):
                build(root, plugin)
            self.assertEqual(sorted(path.name for path in plugin.iterdir()), before)

    def test_refuses_repo_root_as_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            self.make_repo(root)
            before = sorted(path.name for path in root.iterdir())
            with self.assertRaises(BuildError):
                build(root, root)
            self.assertEqual(sorted(path.name for path in root.iterdir()), before)


class RealRepoBuildTest(unittest.TestCase):
    def test_real_repo_builds_index_and_zips(self):
        plugin_id, plugin_version = read_addon(REPO_ROOT / "plugin.video.diop")
        repository_id, repository_version = read_addon(REPO_ROOT / "repository.diop")
        self.assertEqual(plugin_id, "plugin.video.diop")
        self.assertEqual(repository_id, "repository.diop")
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "dist"
            build(REPO_ROOT, out)
            self.assertTrue((out / plugin_id / ("%s-%s.zip" % (plugin_id, plugin_version))).is_file())
            self.assertTrue((out / repository_id
                             / ("%s-%s.zip" % (repository_id, repository_version))).is_file())
            index = ET.fromstring((out / "addons.xml").read_bytes())
            self.assertEqual([child.get("id") for child in index], ["plugin.video.diop"])
            site_index = (out / "index.html").read_text(encoding="utf-8")
            plugin_zip = out / plugin_id / ("%s-%s.zip" % (plugin_id, plugin_version))
            with zipfile.ZipFile(plugin_zip) as archive:
                changelog = archive.read("%s/changelog.txt" % plugin_id).decode("utf-8")
            newest = next(line.strip() for line in changelog.splitlines() if line.strip())
            self.assertEqual(newest, "v%s" % plugin_version)
            self.assertIn("<a href=\"%s/%s-%s.zip\">" % (repository_id, repository_id,
                                                         repository_version), site_index)
            self.assertNotIn("plugin.video.diop", site_index)


if __name__ == "__main__":
    unittest.main()
