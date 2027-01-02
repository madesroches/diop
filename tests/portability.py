"""Test-setup helpers for operations an OS may refuse to perform."""

import os
import unittest


def symlink_or_skip(target, link):
    """Create the symlink target -> link, or skip the calling test if the OS refuses.

    Windows only allows os.symlink with SeCreateSymbolicLinkPrivilege (Developer Mode or an
    elevated process), raising OSError otherwise; POSIX always allows it.
    """
    try:
        os.symlink(target, link)
    except (NotImplementedError, OSError) as exc:
        raise unittest.SkipTest("cannot create a symlink here: %s" % (exc,))
