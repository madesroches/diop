#!/usr/bin/env python3
"""Check that a release tag matches the add-on version and its changelog.

Run from the repo root as `python3 tools/check_release.py [<tag>]`: with a tag it checks that tag,
without one it checks the tag implied by `plugin.video.diop/addon.xml`'s version.
"""

import argparse
import re
import sys
from pathlib import Path

from build_repo import BuildError, read_addon

PLUGIN_ID = "plugin.video.diop"
TAG_PATTERN = re.compile(r"^v\d+(\.\d+){1,3}$")


class ReleaseError(Exception):
    """The release tag does not match the add-on version or its changelog."""


def parse_tag(tag):
    """Return the version part of a vX.Y.Z tag."""
    if not TAG_PATTERN.match(tag):
        raise ReleaseError("tag %r does not match vX.Y.Z" % tag)
    return tag[1:]


def _first_entry(changelog):
    for line in changelog.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return None


def _addon_version(root):
    try:
        _, addon_version = read_addon(Path(root) / PLUGIN_ID)
    except BuildError as error:
        raise ReleaseError(str(error))
    return addon_version


def release_tag(root):
    """Return the release tag for the version in plugin.video.diop/addon.xml."""
    return "v" + _addon_version(root)


def check_release(root, tag):
    """Validate the tag against plugin.video.diop and return the version string."""
    root = Path(root)
    version = parse_tag(tag)
    addon_dir = root / PLUGIN_ID
    addon_version = _addon_version(root)
    if addon_version != version:
        raise ReleaseError("%s: version %s does not match tag %s"
                           % (addon_dir / "addon.xml", addon_version, tag))
    changelog = addon_dir / "changelog.txt"
    if not changelog.is_file():
        raise ReleaseError("%s: missing changelog.txt" % changelog)
    newest = _first_entry(changelog)
    if newest != tag:
        raise ReleaseError("%s: newest entry is %r, not %s" % (changelog, newest, tag))
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check a release tag against the add-on, or the tag implied by addon.xml.")
    parser.add_argument("tag", nargs="?",
                        help="release tag, e.g. v0.1.0 (default: v + addon.xml version)")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent.parent
    try:
        tag = release_tag(root) if args.tag is None else args.tag
        version = check_release(root, tag)
    except ReleaseError as error:
        print("check_release: %s" % error, file=sys.stderr)
        return 1
    print(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
