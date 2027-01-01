"""The library directory: listing and file-name validation."""

import os

import const


def usable_dir(library_dir):
    """True when library_dir is a non-empty readable directory."""
    if not library_dir:
        return False
    try:
        os.listdir(library_dir)
    except OSError:
        return False
    return True


def list_videos(library_dir):
    """Return the sorted video file names directly inside library_dir.

    A missing, empty or unreadable directory lists nothing.
    """
    if not library_dir:
        return []
    try:
        entries = os.listdir(library_dir)
    except OSError:
        return []
    names = []
    for name in entries:
        if name.startswith("."):
            continue
        if os.path.splitext(name)[1].lower() not in const.LIBRARY_EXTENSIONS:
            continue
        try:
            if not os.path.isfile(os.path.join(library_dir, name)):
                continue
        except OSError:
            continue
        names.append(name)
    return sorted(names)


def resolve_file(library_dir, name):
    """Return the path of name inside library_dir, or raise ValueError.

    Rejects separators, dotfiles, anything that is not a regular file and files reached
    through a path outside library_dir.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("no file name given")
    if "/" in name or "\\" in name or os.sep in name or (os.altsep and os.altsep in name):
        raise ValueError("file name must not contain a path separator: %r" % (name,))
    if name in (".", "..") or name.startswith("."):
        raise ValueError("file name must not be a dotfile: %r" % (name,))
    root = os.path.realpath(library_dir) if library_dir else ""
    if not root:
        raise ValueError("no library directory is configured")
    path = os.path.join(library_dir, name)
    if not os.path.isfile(path):
        raise ValueError("not a file in the library directory: %r" % (name,))
    if os.path.dirname(os.path.realpath(path)) != root:
        raise ValueError("file does not resolve inside the library directory: %r" % (name,))
    return path
