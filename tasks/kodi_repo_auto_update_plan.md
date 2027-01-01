# Kodi add-on repository releases and install Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/12

## Overview

Make a version tag the thing that publishes the Kodi add-on repository: a release workflow on a
`vX.Y.Z` tag verifies the tag matches `plugin.video.diop/addon.xml` and the add-on's
`changelog.txt`, runs the tests, builds the repository with `tools/build_repo.py` and deploys it to
GitHub Pages. Pushing to `main` stops publishing and only runs the tests and the build. The build
writes a small `index.html` at the site root so the user can add
`https://madesroches.github.io/diop/` as a Kodi file source and install the repository from
Kodi's own `Install from zip file` browser — no manual download. The `changelog.txt` ships inside
the add-on zip, and the README explains the two install paths — users install `repository.diop`
once and let Kodi update Diop, developers symlink the checkout and must not install the
repository on that machine.

## Current State

Issue #13 already built the repository plumbing: `repository.diop/addon.xml` points Kodi at
`https://madesroches.github.io/diop/`, `tools/build_repo.py` writes `addons.xml`,
`addons.xml.md5` and `<id>/<id>-<version>.zip` into `dist/` for every add-on directory under the
repo root, and `.github/workflows/pages.yml` tests, builds and deploys that output on every push
to `main`. What #12 still needs:

- **No `changelog.txt`**: `plugin.video.diop/` has no changelog; the zip therefore has none.
- **No tag release path**: `git tag -l` is empty; only `.github/workflows/pages.yml` exists, and
  it deploys on `main` pushes, so a version bump is published before any tag exists. There is no
  version check against a tag.
- **The `github-pages` environment only admits `main`**:
  `gh api repos/madesroches/diop/environments/github-pages/deployment-branch-policies` returns one
  policy, `{name: main, type: branch}`, so a workflow run from a tag would be rejected at deploy
  until a tag policy is added.
- **README** (`README.md:13-38`): the symlink steps come first and the repository paragraph only
  says where the zip lives. No update story, no dev-symlink rule, no releasing notes.
- **The site root is not browsable**: `https://madesroches.github.io/diop/` and its
  `repository.diop/` subdirectory return `404 text/html` (checked live), because Pages serves
  `index.html` for a directory and the build writes none. Kodi's `Install from zip file` dialog
  lists a remote source by parsing the HTML anchors it gets there, so today the repository zip
  can only be installed after downloading it by hand. Kodi has no "install repository from URL"
  dialog of its own.

Tests today: `python3 -m unittest discover -s tests` (104 tests, ~4 s, stdlib, Python 3.12).

## Design

### Release check: `tools/check_release.py`

New stdlib script, run from the repo root as `python3 tools/check_release.py <tag>`; repo root
derived from `__file__`, mirroring `tools/build_repo.py`'s CLI shape (`ReleaseError` class, message
printed as `check_release: <error>`, exit 1 on failure, exit 0 with the version printed on
success). It imports `read_addon` from `build_repo` (same directory).

Functions: `parse_tag(tag)` returns the version part; `check_release(root, tag)` validates and
returns the version string. Rules:

1. `tag` matches `^v\d+(\.\d+){1,3}$` (e.g. `v0.2.0`); otherwise raise `ReleaseError`.
2. The `version` attribute of `plugin.video.diop/addon.xml` equals that version. `BuildError` from
   `read_addon` (missing/malformed `addon.xml`, id/directory mismatch) is wrapped as
   `ReleaseError`.
3. `plugin.video.diop/changelog.txt` exists and its first non-empty line is exactly the tag
   (`v<version>`) — the newest entry is at the top, so a bump that forgot the changelog fails the
   release.

The script does not bump versions: the bump is an authored, reviewed commit on `main`, and the tag
is pushed on that commit.

### Site index: `dist/index.html` (build_repo.py)

So the repository zip can be installed inside Kodi without downloading it by hand, GitHub Pages
must serve a listing at the source URL. `tools/build_repo.py` gains `render_index_html(zip_hrefs)`
(pure, `html.escape`d): it takes the relative hrefs of the repository add-ons' zips, e.g.
`repository.diop/repository.diop-0.1.0.zip`, and returns a small fixed HTML page — title
"Diop add-on repository", one `<a href="...">repository.diop-0.1.0.zip</a>` link per repository
add-on, and a line with links to `addons.xml` and `addons.xml.md5`. `build()` writes it to
`<out>/index.html` after the zips and the index, alongside `addons.xml` and `addons.xml.md5`.
Only `repository.*` add-ons are linked (the plugin zip is not offered as a standalone install, so
Kodi's `Install from zip file` browser shows only the repository zip to pick); `plugin.video.diop`
is still installed through the repository, which is what gives updates. The file is deterministic
like the rest of the output, so a rebuild stays byte-identical.

Kodi lists the source via its HTTP directory parser (the anchors in that page), Pages serves
`index.html` for the directory URL `/diop/`, and `Install from zip file` shows `.zip` entries from
the listing — selecting `repository.diop-0.1.0.zip` installs it straight from the source.

### Changelog: `plugin.video.diop/changelog.txt`

Entries newest first, each a `vX.Y.Z` header line followed by `- ` bullets; Kodi shows the file in
the add-on's info dialog. `tools/build_repo.py` already zips every non-dotfile in the add-on
directory, so the file needs no build change. New file with the current release:

```
v0.1.0
- Proof-of-concept release: list the videos of one directory and cast the chosen file to a Google
  TV Streamer's built-in Cast receiver over the LAN.
```

(Wrapped bullet is one list item; the check only reads the header line.)

### Workflows

Replace `.github/workflows/pages.yml` with two workflows, reusing the action versions already in
`pages.yml` (`actions/checkout@v7`, `actions/setup-python@v7` with Python `3.12`,
`actions/upload-pages-artifact@v5`, `actions/deploy-pages@v5`):

**`.github/workflows/ci.yml`** — tests and build on `main` pushes, pull requests and manual runs;
no deployment, so an untagged version is never published:

```yaml
name: CI

on:
  push:
    branches: [main]
  pull_request:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.12"
      - run: python3 -m unittest discover -s tests
      - run: python3 tools/build_repo.py --out dist
```

**`.github/workflows/release.yml`** — publish on a version tag:

```yaml
name: Release

on:
  push:
    tags: ['v*']

permissions:
  contents: read

concurrency:
  group: pages
  cancel-in-progress: false

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.12"
      - run: python3 tools/check_release.py "${{ github.ref_name }}"
      - run: python3 -m unittest discover -s tests
      - run: python3 tools/build_repo.py --out dist
      - uses: actions/upload-pages-artifact@v5
        with:
          path: dist

  deploy:
    needs: build
    runs-on: ubuntu-latest
    permissions:
      pages: write
      id-token: write
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    steps:
      - id: deployment
        uses: actions/deploy-pages@v5
```

The check, tests and build all run before upload, so a bad tag or red test publishes nothing.

### One-time repository setting: allow tag deployments

Add a tag deployment policy to the `github-pages` environment (additive; the existing `main`
branch policy stays):

```
gh api -X POST repos/madesroches/diop/environments/github-pages/deployment-branch-policies \
  -f name='v*' -f type='tag'
```

Verify with
`gh api repos/madesroches/diop/environments/github-pages/deployment-branch-policies --jq '[.branch_policies[] | "\(.type):\(.name)"]'`
→ both `branch:main` and `tag:v*`.

### README

Restructure `## Install the proof of concept` (`README.md:13`) into two clearly separated paths
that share the configuration steps (enable add-on, `library_dir`, `device_host`/`device_name`,
restart, cast; the `cast_probe.py` note stays):

- **From the Kodi repository (users, the default)**: add the site as a file source once —
  Settings → File manager → Add source → `https://madesroches.github.io/diop/` — then Settings →
  Add-ons → Install from zip file → diop → `repository.diop-0.1.0.zip` (download first and install
  the downloaded file from
  `https://madesroches.github.io/diop/repository.diop/repository.diop-0.1.0.zip` only if the source
  route is blocked); then Settings → Add-ons → Install from repository → Diop repository → Video
  add-ons → Diop → Install, enable and configure it. Updates come through Kodi's add-on manager
  when a new version is published (a higher version in `addons.xml`).
- **From a checkout (development)**: symlink `plugin.video.diop` into `~/.kodi/addons` and
  `git pull` to update. State the rule plainly: Kodi's updater replaces a symlinked add-on with a
  downloaded copy, so do not install `repository.diop` on a machine where `plugin.video.diop` is a
  symlink; developers symlink, users install from the repository.

Add a short `## Releasing` section: bump `version` in `plugin.video.diop/addon.xml` and add the
matching `vX.Y.Z` entry at the top of `plugin.video.diop/changelog.txt` in a PR, merge to `main`,
then `git tag vX.Y.Z && git push origin vX.Y.Z`; the Release workflow checks the tag, tests,
builds and deploys to Pages, and Kodi offers the update.

`docs/design.md` covers playback architecture, not distribution; unchanged.

## Implementation Steps

1. `plugin.video.diop/changelog.txt` with the `v0.1.0` entry above.
2. `tools/build_repo.py`: `render_index_html` and writing `<out>/index.html`; tests in
   `tests/test_repo_build.py` for the rendered links, the file in `build()`, and the real repo's
   `dist/index.html` linking `repository.diop/repository.diop-0.1.0.zip`.
3. `tools/check_release.py` as specified.
4. `tests/test_check_release.py` (new; see Testing Strategy) and extend
   `RealRepoBuildTest` in `tests/test_repo_build.py` to assert the real plugin zip contains
   `plugin.video.diop/changelog.txt` and matches the `addon.xml` version.
4. Add `.github/workflows/ci.yml` and `.github/workflows/release.yml`; delete
   `.github/workflows/pages.yml`.
5. Apply the `v*` tag deployment policy with the `gh api` command above and verify the policy list.
6. Update `README.md` (install paths, symlink rule, releasing section).
7. Run `python3 -m unittest discover -s tests -v`.

## Files to Modify

- `plugin.video.diop/changelog.txt` (new)
- `tools/build_repo.py`
- `tools/check_release.py` (new)
- `tests/test_check_release.py` (new)
- `tests/test_repo_build.py`
- `.github/workflows/ci.yml` (new), `.github/workflows/release.yml` (new)
- `.github/workflows/pages.yml` (deleted)
- `README.md`

## Trade-offs

- **Publishing on tags only, not on `main` pushes**: the published index always matches a tag and
  an untagged version bump cannot reach Kodi; the cost is that merging to `main` no longer
  refreshes the site — a release needs the tag push, and until the first tag is pushed the site
  keeps serving the pre-PR build (same 0.1.0 files, without `changelog.txt` in the zip).
- **Check the version against the tag rather than bumping it in the workflow**: no bot commit on
  `main` and the released version was reviewed in a PR; the cost is a two-step release (bump PR,
  then tag). A bumping workflow would need a token that can push to a protected branch.
- **Tags deploy to Pages directly** (with a `v*` tag policy added to the `github-pages`
  environment) instead of tagging after a `main` deploy: the tag push is the single publish event
  the issue asks for. Trade-off: a tag on an older commit republishes that older build; tags are
  expected to be cut from `main`'s tip in increasing version order.
- **`check_release.py` as its own script** rather than a `build_repo.py` flag: the build stays a
  pure `root -> dist` function and the release policy (tag format, changelog entry) stays in one
  small, unit-tested place.
- **Generated `index.html` instead of a manual-download install only**: Kodi cannot add a
  repository from a bare URL, and Pages 404s directory URLs without an index, so the generated page
  is what makes the source-based install work. Trade-off: the page is a minimal anchor list (no
  styling), and it must keep listing the zip with relative hrefs for Kodi's HTML listing parser;
  if a real Kodi box turns out not to browse it, the manual-download route in the README still
  works and the page is harmless.
- **Only the repository zip is linked from the site index**: keeps Kodi's `Install from zip file`
  dialog to a single choice and steers users to the path that gives updates; the plugin zip stays
  reachable at its own URL for anyone who needs it.
- **Changelog checked only for its newest header** rather than parsed fully: Kodi displays the file
  as text and only the top entry can drift from `addon.xml`; a stricter parser would add rules
  Kodi does not require.

## Testing Strategy

Automated, `python3 -m unittest discover -s tests -v` from the repo root:

- `tests/test_check_release.py` (puts `<repo>/tools` on `sys.path` first like `test_repo_build.py`,
  builds fixture repos in temp dirs with an `addon.xml` and `changelog.txt`):
  - `parse_tag`: `v0.2.0` → `0.2.0`; rejects `0.2.0` (no `v`), `vfoo`, `v1`, `v0.1.0-rc1`.
  - `check_release`: matching tag, addon version and changelog header → returns the version;
    tag differing from the `addon.xml` version raises `ReleaseError`; missing `changelog.txt`
    raises; changelog whose first entry is another version raises; malformed `addon.xml` raises
    `ReleaseError`; blank lines before the first entry are skipped when reading the header.
  - Real repo: `check_release(REPO_ROOT, "v" + plugin_version)` returns `plugin_version` — pins
    the real `addon.xml` and `changelog.txt` as consistent, so CI fails if a bump edits one and not
    the other.
- `tests/test_repo_build.py` `RealRepoBuildTest`: the built `plugin.video.diop` zip contains
  `plugin.video.diop/changelog.txt`, and the changelog's newest header is `v<addon version>`.
- `tests/test_repo_build.py`:
  - `render_index_html`: one repository zip href → `<a href="...">` present, text escaped; an
    empty list still returns the page; the output is deterministic.
  - `build`: `out/index.html` exists and links each `repository.*` zip, never the plugin zip;
    rebuilding yields identical bytes.
  - `RealRepoBuildTest`: `dist/index.html` links
    `repository.diop/repository.diop-0.1.0.zip` (version from `addon.xml`), and the built plugin zip
    contains `plugin.video.diop/changelog.txt` with the `addon.xml` version as its newest header.
  - The existing byte-identical rebuild test already covers deterministic zips, which is what
    makes a retagged rebuild's checksum stable.

## Manual Verification

1. **Tag deployment policy applied.** After step 5, the policy listing command prints both
   `branch:main` and `tag:v*`. Not automated: it is GitHub-side repository settings state.
2. **A tag push publishes the release.** After the PR is merged to `main`, from a clean checkout of
   `main`: `git tag v0.1.0 && git push origin v0.1.0`, then
   `gh run list --workflow Release --limit 1` and `gh run watch` (or
   `gh run view <id> --exit-status`) → both `build` and `deploy` succeed. Then
   `curl -fsS https://madesroches.github.io/diop/addons.xml -o /tmp/addons.xml`,
   `curl -fsS https://madesroches.github.io/diop/addons.xml.md5`, the file's hex digest equals
   `md5sum /tmp/addons.xml`, and
   `curl -fsS https://madesroches.github.io/diop/plugin.video.diop/plugin.video.diop-0.1.0.zip -o /tmp/plugin.zip && unzip -l /tmp/plugin.zip`
   lists `plugin.video.diop/changelog.txt`. Not automated: it needs a real tag push, GitHub Actions
   and the Pages deployment; the workflow and hosting are the behavior being verified.
3. **Source-based install inside Kodi, no manual download.** On a Kodi 21 box with a default
   profile: Settings → File manager → Add source → `https://madesroches.github.io/diop/` (name
   `diop`), then Settings → Add-ons → Install from zip file → `diop` → the listing shows
   `repository.diop-0.1.0.zip` → install it → Settings → Add-ons → Install from repository → Diop
   repository → Video add-ons → Diop → Install. Not automated: it needs Kodi on the LAN and
   GitHub Pages; it is the check that Kodi's HTML listing parser accepts the generated index.
4. **Kodi picks up the update through the repository.** On a Kodi 21 box with `repository.diop`
   installed and Diop installed from it, with a bumped version tagged as above: refresh the
   repository in Settings → Add-ons → My add-ons → Video add-ons → Diop and install the offered
   update; the installed add-on's version matches the tag and the changelog is visible in its info
   dialog. Not automated: needs Kodi on the LAN and a real second release.

## Open Questions

- None at authoring time.
