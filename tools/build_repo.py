#!/usr/bin/env python3
"""Build the Kodi add-on repository index and zips.

Writes addons.xml, addons.xml.md5, one <id>/<id>-<version>.zip per add-on and an
index.html listing the repository zips, ready to be served from GitHub Pages.
"""

import argparse
import hashlib
import html
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

MARKER_NAME = ".diop-build"
FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)


class BuildError(Exception):
    """The repository layout or output directory cannot be built."""


def find_addons(root):
    """Immediate subdirectories of root holding an addon.xml, sorted by name."""
    root = Path(root)
    return sorted(
        (entry for entry in root.iterdir() if entry.is_dir() and (entry / "addon.xml").is_file()),
        key=lambda entry: entry.name,
    )


def read_addon(addon_dir):
    """Return (id, version) from an add-on's addon.xml."""
    addon_dir = Path(addon_dir)
    addon_xml = addon_dir / "addon.xml"
    if not addon_xml.is_file():
        raise BuildError("%s: missing addon.xml" % addon_dir)
    try:
        root = ET.parse(addon_xml).getroot()
    except ET.ParseError as error:
        raise BuildError("%s: malformed addon.xml: %s" % (addon_xml, error))
    if root.tag != "addon":
        raise BuildError("%s: root element is %s, not addon" % (addon_xml, root.tag))
    addon_id = root.get("id")
    version = root.get("version")
    if not addon_id or not version:
        raise BuildError("%s: addon.xml needs id and version attributes" % addon_xml)
    if addon_id != addon_dir.name:
        raise BuildError("%s: addon id %s does not match directory %s"
                         % (addon_xml, addon_id, addon_dir.name))
    return addon_id, version


def _skipped(relative):
    if relative.name.endswith(".pyc"):
        return True
    return any(part == "__pycache__" or part.startswith(".") for part in relative.parts)


def build_zip(addon_dir, addon_id, version, out_dir):
    """Zip one add-on to <out_dir>/<addon_id>/<addon_id>-<version>.zip."""
    addon_dir = Path(addon_dir)
    out_dir = Path(out_dir)
    zip_dir = out_dir / addon_id
    zip_dir.mkdir(parents=True, exist_ok=True)
    zip_path = zip_dir / ("%s-%s.zip" % (addon_id, version))
    files = sorted(
        (path.relative_to(addon_dir) for path in addon_dir.rglob("*")
         if path.is_file() and not _skipped(path.relative_to(addon_dir))),
        key=lambda relative: relative.as_posix(),
    )
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in files:
            info = zipfile.ZipInfo("%s/%s" % (addon_id, relative.as_posix()),
                                   date_time=FIXED_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, (addon_dir / relative).read_bytes())
    return zip_path


def _addon_body(text):
    stripped = text.lstrip()
    if stripped.startswith("<?xml"):
        end = stripped.find("?>")
        if end != -1:
            stripped = stripped[end + 2:]
    lines = stripped.strip().splitlines()
    return "\n".join("  " + line for line in lines)


def render_addons_xml(addon_sources):
    """Render addons.xml from the raw addon.xml texts, skipping repository.* add-ons."""
    bodies = []
    for source in addon_sources:
        try:
            root = ET.fromstring(source)
        except ET.ParseError as error:
            raise BuildError("malformed addon.xml source: %s" % error)
        addon_id = root.get("id")
        if not addon_id:
            raise BuildError("addon.xml source without an id attribute")
        if addon_id.startswith("repository."):
            continue
        bodies.append(_addon_body(source))
    if not bodies:
        raise BuildError("no distributed add-ons to index")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<addons>\n%s\n</addons>\n' % "\n".join(bodies)


def render_index_html(zip_hrefs):
    """Render the site root index.html listing the repository add-on zips."""
    items = []
    for href in zip_hrefs:
        name = href.rsplit("/", 1)[-1]
        items.append('    <li><a href="%s">%s</a></li>'
                     % (html.escape(href, quote=True), html.escape(name, quote=True)))
    lines = "\n".join(items)
    if lines:
        lines += "\n"
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        "  <title>Diop add-on repository</title>\n"
        "</head>\n"
        "<body>\n"
        "  <h1>Diop add-on repository</h1>\n"
        "  <p>Install the repository in Kodi: Settings &rarr; Add-ons &rarr; "
        "Install from zip file.</p>\n"
        "  <ul>\n"
        "%s"
        "  </ul>\n"
        '  <p><a href="addons.xml">addons.xml</a> '
        '&middot; <a href="addons.xml.md5">addons.xml.md5</a></p>\n'
        "</body>\n"
        "</html>\n"
    ) % lines


def _prepare_out(out):
    if out.exists() and not out.is_dir():
        raise BuildError("%s exists and is not a directory" % out)
    if not out.exists():
        out.mkdir(parents=True)
    else:
        entries = list(out.iterdir())
        if entries:
            if not (out / MARKER_NAME).is_file():
                raise BuildError("%s is not empty and has no %s marker; refusing to clear it"
                                 % (out, MARKER_NAME))
            for entry in entries:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
    (out / MARKER_NAME).write_text("diop repository build output\n", encoding="utf-8")


def build(root, out):
    """Build the repository into out from the add-on directories under root."""
    root = Path(root)
    out = Path(out)
    addons = []
    for addon_dir in find_addons(root):
        addon_id, version = read_addon(addon_dir)
        addons.append((addon_dir, addon_id, version))
    sources = [(addon_dir / "addon.xml").read_text(encoding="utf-8")
               for addon_dir, _, _ in addons]
    addons_bytes = render_addons_xml(sources).encode("utf-8")
    _prepare_out(out)
    written = []
    for addon_dir, addon_id, version in addons:
        written.append(build_zip(addon_dir, addon_id, version, out))
    addons_xml = out / "addons.xml"
    addons_xml.write_bytes(addons_bytes)
    checksum = out / "addons.xml.md5"
    checksum.write_text("%s\n" % hashlib.md5(addons_bytes).hexdigest(), encoding="utf-8")
    repository_hrefs = ["%s/%s-%s.zip" % (addon_id, addon_id, version)
                        for _, addon_id, version in addons
                        if addon_id.startswith("repository.")]
    index_html = out / "index.html"
    index_html.write_text(render_index_html(repository_hrefs), encoding="utf-8")
    return [addons_xml, checksum, index_html] + written


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the Kodi add-on repository.")
    parser.add_argument("--out", default="dist",
                        help="output directory, relative to the repo root (default: dist)")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent.parent
    out = Path(args.out)
    if not out.is_absolute():
        out = root / out
    try:
        written = build(root, out)
    except BuildError as error:
        print("build_repo: %s" % error)
        return 1
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
