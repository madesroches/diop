"""The library directory: listing, file-name validation and cast paths."""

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


def _inside(real_path, root):
    """True when real_path is root or below it, comparing normalised paths."""
    try:
        real_root = os.path.realpath(root)
        common = os.path.commonpath([os.path.normcase(real_root), os.path.normcase(real_path)])
    except ValueError:
        return False
    return common == os.path.normcase(real_root)


def display_name(path):
    """Return the name to show for a cast path: its base name, or path itself."""
    return os.path.basename(path) if isinstance(path, str) and path else path


def resolve_path(roots, path):
    """Return the real path of the castable file path, or raise ValueError.

    A cast path is accepted only when it is a local absolute file and its real path (symlinks
    followed) is inside one of the allowlisted roots; roots that are empty or not absolute are
    skipped.
    """
    if not isinstance(path, str) or not path:
        raise ValueError("no path given")
    if "://" in path:
        raise ValueError("%s is not a local file path" % path)
    if not os.path.isabs(path):
        raise ValueError("%s is not an absolute path" % path)
    if not os.path.isfile(path):
        raise ValueError("%s is not a file" % path)
    real_path = os.path.realpath(path)
    for root in roots or []:
        if not isinstance(root, str) or not root or not os.path.isabs(root):
            continue
        if _inside(real_path, root):
            return real_path
    raise ValueError("%s is not inside the library directory or a Kodi video source" % path)
