# Windows-Portable Test Suite Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/28

## Overview

On the Windows 11 box that runs Kodi/diop, `python3 -m unittest discover -s tests` ends with
1 failure + 4 errors out of 230 tests, all platform-specific: three tests cannot create a symlink
without SeCreateSymbolicLinkPrivilege, one test calls the POSIX-only `os.geteuid()` and relies on
`chmod 000` making a directory unreadable, and one compares bytes that `pathlib`'s text writer
translated to CRLF. Linux CI is green, so `AGENTS.md`'s named check is unusable as a gate on the
dev box and a real regression hides in the noise. Make the three platform-dependent expectations
explicit (skip where the OS cannot do it, pin LF where bytes matter), leaving the assertions
untouched where they can run.

## Current State

Reproduced on this box (Python 3.12.4, non-elevated checkout, `main` + branch
`28-windows-only-test-failures`): `Ran 230 tests ... FAILED (failures=1, errors=4)`.

- `tests/test_library.py:74-80` (`test_missing_empty_and_unreadable_dir`): the last block reads
  `os.geteuid()` (absent on Windows → `AttributeError`) and then `os.chmod(locked, 0o000)` and
  expects `list_videos(locked) == []` / `usable_dir(locked) is False`. `chmod` on Windows only
  touches the read-only bit, so a directory stays listable; the POSIX semantics being asserted
  exist only where `os.geteuid` does.
- `tests/test_library.py:95-103` (`test_resolve_file_rejects_a_symlink_leaving_the_library`) and
  `tests/test_library.py:136-146` (`test_resolve_path_rejects_a_symlink_leaving_every_root`), plus
  `tests/test_default.py:106-118` (`test_the_listing_skips_a_name_it_cannot_resolve`): each calls
  `os.symlink(...)` directly, which raises `OSError: [WinError 1314] A required privilege is not
  held by the client` unless Developer Mode or an elevated shell is active. The assertions they
  guard (`library.resolve_file` / `resolve_path` rejecting a link that leaves the root, the listing
  skipping it) are still worth running wherever a symlink can be made — Linux CI always can.
- `tests/test_repo_build.py:34-36` (`write` helper): `path.write_text(text, encoding="utf-8")`
  translates `\n` to `\r\n` on Windows, so `test_zip_contents_sorted_and_filtered` builds a zip
  whose `mod.py` holds `b"VALUE = 1\r\n"` and fails against `b"VALUE = 1\n"` at line 105. The
  helper is shared by every fixture in that module.
- `tests/fake_xbmc.py` is the existing precedent for a non-test helper module in `tests/`, imported
  after inserting the tests directory on `sys.path` (`tests/test_default.py:12-14`).

## Design

### One shared helper: `tests/portability.py` (new)

A small module for test setup an OS may refuse to perform:

```python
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
```

`unittest.SkipTest` raised from inside the test body is what marks the test skipped, so callers
stay one line longer than today and nothing else changes.

### `tests/test_library.py`

- Add the tests directory to `sys.path` right after the existing `resources/lib` insert
  (`os.path.dirname(os.path.abspath(__file__))`, the same expression `tests/test_default.py:12`
  uses) and `import portability` — no `xbmc` involvement, so the module stays Kodi-free.
- Split the POSIX-only tail out of `test_missing_empty_and_unreadable_dir`:
  - keep the portable assertions (`list_videos("")`, missing dir, `None`, `usable_dir("")`,
    missing dir, `usable_dir(self.tmpdir)`) under the name
    `test_missing_and_empty_directories_list_nothing`;
  - add `test_an_unreadable_directory_lists_nothing_and_is_not_usable`, which starts with
    `self.skipTest("chmod cannot make a directory unreadable on this platform")` when
    `not hasattr(os, "geteuid")`, then `self.skipTest("running as root: chmod 000 stays readable")`
    when `os.geteuid() == 0`, and otherwise runs today's `locked` fixture and assertions unchanged.
    A skip, not a silent `if`, so the POSIX run is still reported (and still runs on Linux CI).
- Replace both `os.symlink(...)` calls with `portability.symlink_or_skip(...)`, keeping the
  surrounding fixture and every assertion as they are.

### `tests/test_default.py`

Import `portability` next to the existing `fake_xbmc` import (the tests directory is already on
`sys.path` there) and replace `os.symlink(...)` at line 112 with
`portability.symlink_or_skip(...)`. The listing assertions and the `diop: skipping 'escape.mp4'`
log assertion are untouched.

### `tests/test_repo_build.py`

Pin LF in the shared fixture writer so the bytes in the zip are the bytes the test wrote:

```python
def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
```

`newline=` on `Path.write_text` requires Python 3.10+; the add-on's floor is Kodi 21's bundled
Python 3.11 and CI runs 3.12, so that is already satisfied. `build_repo.py` itself is unaffected:
it writes `addons.xml` with `write_bytes` and hashes exactly those bytes
(`tools/build_repo.py:172-180`), and the zip copies file bytes.

## Implementation Steps

1. Create `tests/portability.py` with `symlink_or_skip` as above, and update `AGENTS.md`: name
   `portability.symlink_or_skip()` in the **Tests** bullet's shared-fakes clause (with
   `test_library.py`, `test_default.py` and `test_portability.py` as its users) and add the
   `tests/` directory to that bullet's `sys.path` sentence for a module importing `fake_xbmc` or
   `portability`.
2. `tests/test_library.py`: add the tests dir to `sys.path` + `import portability`; split the
   unreadable-directory case into its own skipping test; route the two `os.symlink` calls through
   the helper.
3. `tests/test_default.py`: `import portability`; route its `os.symlink` call through the helper.
4. `tests/test_repo_build.py`: add `newline="\n"` to the `write` helper.
5. `tests/test_portability.py` (new file): cover the helper's own contract (see Testing Strategy).
6. Bump the add-on version: set `plugin.video.diop/addon.xml` `version` to `0.3.3` and add a
   `v0.3.3` section at the top of `plugin.video.diop/changelog.txt` — "Version bump only: no
   user-visible change."
7. Run `python3 -m unittest discover -s tests` on this Windows box and confirm
   `OK (skipped=5)` — 3 symlink fixtures + 1 `tests/test_portability.py` link-creation test + 1
   unreadable-directory skip — with no failures or errors (`skipped=1`, the unreadable-directory
   test alone, when the shell has symlink privilege).

## Files to Modify

- `tests/portability.py` (new)
- `tests/test_portability.py` (new)
- `tests/test_library.py`
- `tests/test_default.py`
- `tests/test_repo_build.py`
- `plugin.video.diop/addon.xml`
- `plugin.video.diop/changelog.txt`
- `AGENTS.md`

## Trade-offs

- **Skip the symlink tests where the OS refuses, rather than make them work on Windows.** A
  junction-based fixture (`_winapi.CreateJunction`, no privilege needed) would let the two
  `library` escape tests run on the dev box, but it is a private API and a second fixture shape for
  assertions that already run on every Linux CI build; junctions are directory-only, and both
  escape tests link a *file* (`library.resolve_file` rejects a non-file before its escape check),
  so a junction cannot reproduce either case. Skipping keeps the security coverage where
  it is and reports the gap honestly as `skipped`.
- **A shared `tests/portability.py` instead of a local try/except in each test.** The helper is
  used by three tests in two modules; a module-level function matches the existing
  `tests/fake_xbmc.py` precedent and keeps the skip message in one place. It is deliberately not
  named `test_*.py`, so `unittest discover` does not import it as a test module.
- **`newline="\n"` on the existing `write` helper, not `write_bytes`.** The helper takes text and
  three other fixtures depend on it; `newline="\n"` is the smallest change that pins the bytes and
  keeps the helper's text API.
- **`tests/test_check_release.py`'s identical `write` helper is left alone.** It never compares
  file bytes — `check_release.py` reads versions and changelog lines — and it passes on Windows
  today.
- **No CI Windows job in this change.** Adding `windows-latest` to `.github/workflows/ci.yml` would
  stop these from regressing, but it changes the CI shape (and its cost) beyond the issue's ask;
  see Decisions.

## Documentation

No user-facing documentation changes: `README.md`, `docs/design.md` and `docs/cast-notes.md`
describe behaviour that does not change. `AGENTS.md` does change, because its **Tests** bullet
already documents exactly what this plan adds: its shared-fakes clause names
`portability.symlink_or_skip()` next to `fake_xbmc.install()` (with the modules that use each), and
its `sys.path` sentence gains "…`plugin.video.diop/resources/lib` (and `tools/` for the tools tests,
and `tests/` for a module importing `fake_xbmc` or `portability`) on `sys.path` before importing."
Adding a Windows CI job later would bring a separate `AGENTS.md` Commands note (see
Decisions).

## Testing Strategy

Automated, from the repo root with `python3 -m unittest discover -s tests`:

- `tests/test_portability.py` (new, adds the tests dir to `sys.path` before
  `import portability`, as `tests/test_default.py` does for `fake_xbmc`):
  - `symlink_or_skip` raises `unittest.SkipTest` — not `OSError` — when the OS refuses: ask it to
    create the link inside a directory that does not exist, which fails on every platform. Assert
    with `assertRaises(unittest.SkipTest)` and that the message names the failed link.
  - Where the platform allows it, `symlink_or_skip` creates the link: create the link and, when
    that raises `SkipTest`, let it skip (the same path Windows takes today), otherwise assert
    `os.path.islink(link)` and that reading the link yields the target's bytes. Uses
    `tempfile.mkdtemp` + `addCleanup`.
- `tests/test_library.py`: the existing symlink and portable-directory assertions keep passing
  unchanged on Linux; on Windows the three affected tests now report as skipped instead of failing.
  `test_an_unreadable_directory_lists_nothing_and_is_not_usable` is the POSIX-only half and is what
  Linux CI exercises.
- `tests/test_repo_build.py::test_zip_contents_sorted_and_filtered`: passes on Windows because the
  fixture's LF bytes now reach the zip; `test_rebuild_is_byte_identical` is unaffected.
- The whole suite (233 tests: 230 today, +1 from splitting the unreadable-directory case, +2 in
  `tests/test_portability.py`) passes on Linux CI with 0 failures and 0 errors; all three
  symlink-using tests (two in `tests/test_library.py`, one in `tests/test_default.py`) still run
  there and are not skipped.

## Manual Verification

The failures are Windows-only, and CI (Linux) cannot reproduce them, so the gate is one run on the
Windows 11 box that reported the issue:

1. `python3 -m unittest discover -s tests` — expected: `OK (skipped=5)` (the 3 symlink fixtures,
   the `tests/test_portability.py` link-creation test and the unreadable-directory test), or
   `skipped=1` if the shell has symlink privilege, in which case the symlink tests ran and passed;
   no failures, no errors. This is the only place the privilege-refusal path is exercised end to
   end.
2. `python3 -m unittest discover -s tests -v 2>&1 | findstr /C:"skipped"` — expected: each skipped
   test named with its reason (`cannot create a symlink here: ...`, `chmod cannot make a directory
   unreadable on this platform`), so a skip can never be mistaken for a run.

## Decisions

- AFK: `.github/workflows/ci.yml` keeps its single `ubuntu-latest` job and gains no `windows-latest`
  job in this change — issue #28 only asks for a green suite on the non-elevated Windows dev box,
  and adding a second required platform per PR (with the `AGENTS.md` Commands update that follows)
  changes CI shape and cost beyond that ask, so it stays a separate maintainer decision.
- Implementation: `tests/test_portability.py`'s `assertRaises(unittest.SkipTest)` case accepts the
  failed link either as written or with its backslashes doubled, because Windows' `OSError`
  renders the path repr-escaped (`[WinError 3] ...: 'C:\\...\\video.mp4' -> 'C:\\...\\link.mp4'`) and
  the plain `assertIn(link, ...)` the Testing Strategy describes cannot match there.
