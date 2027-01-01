# Make the repo public and host the add-on repository on GitHub Pages Plan

**GitHub Issue**: https://github.com/madesroches/diop/issues/13

## Overview

Make `madesroches/diop` public and serve a Kodi add-on repository from GitHub Pages at
`https://madesroches.github.io/diop/`: a one-time `repository.diop` zip, an `addons.xml` index with
its `addons.xml.md5` checksum, and the `plugin.video.diop` zip for the current version. Kodi
fetches all of it over plain HTTPS with no auth. The artifacts are a build output: a small stdlib
build script produces them, and a GitHub Actions workflow runs the tests, builds, and deploys the
result to Pages — no generated file is committed to any branch. The tag-driven release flow and
the full README install section stay in #12, which reuses the same build script.

## Current State

- `madesroches/diop` is `PRIVATE` (`gh repo view --json visibility`); no Pages site exists
  (`GET /repos/madesroches/diop/pages` returns 404).
- No `.github/` directory, no CI. Tests: `python3 -m unittest discover -s tests` (78 tests, ~3.5 s,
  stdlib, Python 3.12 here).
- Add-on source is `plugin.video.diop/` (`addon.xml` version `0.1.0`, `default.py`, `service.py`,
  `resources/lib/*`, `resources/settings.xml`). `tools/` holds `cast_probe.py`. `.gitignore`
  covers Python artifacts (`__pycache__/`, `*.pyc`) but not a build output directory.
- History audit run at authoring time: every path ever committed is project source or docs (no
  `.env`, key, dump, or notes outside `docs/`/`tasks/`); a history-wide scan for
  `ghp_|github_pat_|AKIA|PRIVATE KEY|password|passwd|secret|api[_-]?key|bearer` found nothing; the
  only author identity is `madesroches@gmail.com`. The one personal path is the example symlink
  `/home/mad/diop/plugin.video.diop` in `README.md`, and the LAN address/device name in
  `README.md`/`docs/design.md`/`settings.xml` are likewise intended to ship.

## Design

### One-time repository settings

Run in this order, before the branch is merged:

1. `gh repo edit madesroches/diop --visibility public --accept-visibility-change-consequences`
   — the license is already Apache-2.0 and the docs ship as they are.
2. Enable Pages with Actions as the source:
   `gh api -X POST repos/madesroches/diop/pages -f build_type=workflow` (a project site, no custom
   domain; base URL `https://madesroches.github.io/diop/`).

### Repository add-on source: `repository.diop/addon.xml`

New add-on `repository.diop`, version `0.1.0`, installed once by the user from
`https://madesroches.github.io/diop/repository.diop/repository.diop-0.1.0.zip`:

```xml
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<addon id="repository.diop" name="Diop repository" version="0.1.0" provider-name="diop">
    <extension point="xbmc.addon.repository" name="Diop repository">
        <dir minversion="21.0.0">
            <info compressed="false">https://madesroches.github.io/diop/addons.xml</info>
            <checksum>https://madesroches.github.io/diop/addons.xml.md5</checksum>
            <datadir zip="true">https://madesroches.github.io/diop/</datadir>
        </dir>
    </extension>
    <extension point="xbmc.addon.metadata">
        <summary lang="en_GB">Diop add-on repository</summary>
        <description lang="en_GB">Installs and updates the Diop video add-on on Kodi 21 and later.</description>
        <platform>all</platform>
        <license>Apache-2.0</license>
    </extension>
</addon>
```

With `datadir zip="true"` at `/diop/`, Kodi resolves an add-on zip as
`<datadir><id>/<id>-<version>.zip`, which is exactly the output layout below. No icon (the plugin
add-on has none either; Kodi falls back to its default).

### Build script: `tools/build_repo.py`

Stdlib only (`argparse`, `hashlib`, `pathlib`, `shutil`, `xml.etree.ElementTree`, `zipfile`).
CLI: `python3 tools/build_repo.py [--out DIR]`, default `--out dist`, repo root derived from
`__file__`, and a relative `--out` resolves against that repo root. Functions kept small and pure
for the unit tests: `find_addons(root)`, `read_addon(addon_dir)`,
`build_zip(addon_dir, addon_id, version, out_dir)`, `render_addons_xml(addon_sources)` (the raw
`addon.xml` texts, excluding `repository.*` ids; raises `BuildError` when the distributed list is
empty), `build(root, out)`.

- **Discover** add-ons as immediate subdirectories of the repo root containing `addon.xml`,
  sorted by name (today `plugin.video.diop`, `repository.diop`).
- **Read** each `addon.xml` with ElementTree; get `id` and `version` from the root attributes.
  Raise `BuildError` when `addon.xml` is missing or malformed, or when `id` differs from the
  directory name (Kodi expects the zip's top-level folder to be the add-on id).
- **Reset** the output directory so no stale zip survives a rebuild. Guard it: if `out` does not
  exist, create it; if it exists and is empty, use it; if it is non-empty, only clear it when it
  contains the `.diop-build` marker this build writes as its very first file after creating or
  accepting `out` — otherwise raise `BuildError` (non-zero exit) and delete nothing. So the repo
  root, an ancestor of it, and any add-on source directory are rejected, while `dist/`, a
  pre-existing empty directory, an absolute temp directory and a previous build's output all work.
  The marker is a dotfile, so it is not zipped and `actions/upload-pages-artifact` excludes it
  from publication.
- **Zip** each add-on to `<out>/<id>/<id>-<version>.zip`, entries rooted at `<id>/`, sorted by
  relative posix path, `ZIP_DEFLATED`, fixed entry timestamp `(1980, 1, 1, 0, 0, 0)` so a rebuild
  is byte-identical. Skip `__pycache__/`, `*.pyc`, and dotfiles (`.*`) at any depth.
- **`addons.xml`**: `<?xml version="1.0" encoding="UTF-8"?>` then `<addons>`, containing the
  `<addon …>…</addon>` element of each distributed add-on textually — the raw `addon.xml` source
  text taken as input minus its XML declaration, indented two spaces — and skipping `repository.*`
  add-ons (as the official Kodi repository does: the repository add-on is installed once by hand,
  not offered by its own index). Raise `BuildError` if the distributed list is empty.
- **`addons.xml.md5`**: lowercase hex MD5 of the exact `addons.xml` bytes — the bytes are hashed
  alone, without the newline — written as the hex digest followed by one trailing `\n`.
- Print the written paths; exit non-zero with a message on `BuildError`.

Output layout (all of it served at `https://madesroches.github.io/diop/`):

```
dist/
  addons.xml
  addons.xml.md5
  plugin.video.diop/plugin.video.diop-0.1.0.zip
  repository.diop/repository.diop-0.1.0.zip
```

### Pages workflow: `.github/workflows/pages.yml`

Triggers `push` to `main` and `workflow_dispatch`. `permissions`: `contents: read`,
`pages: write`, `id-token: write`. `concurrency` group `pages`, `cancel-in-progress: false`.
Two jobs on `ubuntu-latest`:

- **build**: `actions/checkout@v7`, `actions/setup-python@v7` (`python-version: "3.12"`),
  `python3 -m unittest discover -s tests`, `python3 tools/build_repo.py --out dist`, then
  `actions/upload-pages-artifact@v5` with `path: dist`.
- **deploy** (`needs: build`, `environment: {name: github-pages, url: ${{ steps.deployment.outputs.page_url }}`):
  `actions/deploy-pages@v5` with `id: deployment`.

The deploy only happens from `main`, so the site first appears after the PR merges.

### README and `.gitignore`

- `.gitignore`: add `dist/` (the build output is never committed).
- `README.md`: under "Install the proof of concept", a short "From the Kodi repository" paragraph:
  the hosted repository root `https://madesroches.github.io/diop/` and the one-time repository zip
  `https://madesroches.github.io/diop/repository.diop/repository.diop-0.1.0.zip`. The detailed
  install/update steps and the dev-symlink rule stay with #12.

## Implementation Steps

1. `repository.diop/addon.xml` with the content above.
2. Re-run the history audit and keep the output in the implementer's report:
   `git log --all --pretty=format: --name-only | sort -u` and
   `git log --all -p | grep -nEi 'ghp_|github_pat_|AKIA|PRIVATE KEY|password|passwd|secret|api[_-]?key|bearer '`.
   Then `gh repo edit madesroches/diop --visibility public --accept-visibility-change-consequences`
   and confirm `gh repo view madesroches/diop --json visibility` reports `PUBLIC`.
3. `gh api -X POST repos/madesroches/diop/pages -f build_type=workflow`; confirm
   `gh api repos/madesroches/diop/pages --jq '{build_type,html_url}'` reports
   `workflow` and `https://madesroches.github.io/diop/`.
4. `tools/build_repo.py` as specified.
5. `tests/test_repo_build.py`; run `python3 -m unittest discover -s tests -v` from the repo root.
6. `.github/workflows/pages.yml` as specified.
7. Add `dist/` to `.gitignore`; add the README paragraph.
8. Run `python3 tools/build_repo.py` and inspect `dist/` (gitignored, so the tree stays clean after
   removing it).

## Files to Modify

- `repository.diop/addon.xml` (new)
- `tools/build_repo.py` (new)
- `tests/test_repo_build.py` (new)
- `.github/workflows/pages.yml` (new)
- `.gitignore`, `README.md`

## Trade-offs

- **Pages deployed from an Actions artifact** rather than committing output to `main`/`docs` or a
  `gh-pages` branch: every branch stays sources-only (the issue's "Pages runs the build"), and no
  generated zip enters git history; the cost is that the site serves only the latest build, so old
  version zips are not archived (a rebuild replaces `dist/`; #12 can revisit if downgrades matter).
- **Deploy on push to `main` + `workflow_dispatch`**, not on tags: #13 needs a live URL now and
  has no version-bump machinery; #12's tag workflow builds on the same `tools/build_repo.py` and
  can switch or add the trigger.
- **`addons.xml` excludes `repository.diop`**: follows the official Kodi repository, so the
  add-on browser does not list "Diop repository" as an installable add-on; the repository add-on is
  distributed only as its zip.
- **Raw-text `<addon>` embedding** instead of ET re-serialization: the authored `addon.xml` appears
  in the index unchanged (attribute order and formatting preserved); ET is used only for
  discovery/validation.
- **Tests run in the Pages workflow before building**: a red test suite blocks publication instead
  of shipping a broken index, for ~4 s of CI time.
- **`changelog.txt` and the tag-driven release flow left to #12** whose scope names them; the
  build script here is the seam it extends.

## Documentation

- `README.md`: the hosted-repository paragraph above. `docs/design.md` is about playback
  architecture and does not describe distribution hosting, so it is unchanged.

## Testing Strategy

Automated, `python3 -m unittest discover -s tests -v` from the repo root (`tests/test_repo_build.py`,
which puts `<repo>/tools` at the front of `sys.path` before importing `build_repo`, matching the
`tests/` convention):

- `find_addons`: fixture tree with two add-on dirs and a dir without `addon.xml` → only the two,
  sorted; `read_addon` returns id/version, raises `BuildError` on malformed XML, missing file, and
  id/directory mismatch.
- `build_zip`: fixture add-on with nested files, `__pycache__/x.pyc`, `foo.pyc` and `.DS_Store` →
  namelist is `<id>/addon.xml` + the nested sources, sorted, none of the skipped names; the archive
  reopens with `testzip() is None`.
- `render_addons_xml`: plugin + repository source texts → starts with the XML declaration, parses
  as an `<addons>` root holding the plugin `addon` element (id/version intact) and no repository
  element, and the declaration appears once; an empty distributed list raises `BuildError`.
- `build`: fixture repo → `addons.xml`, `addons.xml.md5` equal to the hex MD5 of the exact
  `addons.xml` bytes followed by one trailing `\n`, `<id>/<id>-<version>.zip` for both add-ons,
  and a stale file left in the output directory from a prior run is gone (rebuilding over a
  previous build's output succeeds).
  A non-empty pre-existing output directory without the `.diop-build` marker — a fixture add-on
  directory or the repo root — raises `BuildError` and its contents survive.
- One test against the real repo: `build(repo_root, tmp)` produces
  `plugin.video.diop/plugin.video.diop-<version>.zip` and `repository.diop/repository.diop-<version>.zip`
  matching the versions in the real `addon.xml` files, and `addons.xml` lists `plugin.video.diop`
  only — pins the real folder names, versions and index wiring.

## Manual Verification

1. **Public, no credentials after the flips.** `curl -fsS -o /dev/null -w '%{http_code}\n'
   https://raw.githubusercontent.com/madesroches/diop/main/README.md` → `200`, and
   `GIT_TERMINAL_PROMPT=0 git clone --depth 1 https://github.com/madesroches/diop.git
   /tmp/diop-clone-check` succeeds (then remove the clone). Not automated: repo visibility and the
   unauthenticated clone path are GitHub-side state.
2. **Served files after the PR merges.** `curl -fsS https://madesroches.github.io/diop/addons.xml
   -o /tmp/addons.xml`, `curl -fsS https://madesroches.github.io/diop/addons.xml.md5`, then
   `md5sum /tmp/addons.xml` matches that checksum (digest of the exact bytes; the md5 file carries
   one trailing newline that is not hashed), and
   `curl -fsS -o /dev/null -w '%{http_code}\n'
   https://madesroches.github.io/diop/plugin.video.diop/plugin.video.diop-0.1.0.zip` and the same
   for `repository.diop/repository.diop-0.1.0.zip` → `200`. Not automated: the deploy only runs
   from `main`, after merge, and the check spans GitHub Pages hosting.
3. **Fresh Kodi install from the Pages URL** (the issue's third done-when, shared with #12): on a
   Kodi 21 box with a default profile, download `repository.diop-0.1.0.zip`, Settings → Add-ons →
   Install from zip file, then Install from repository → Diop repository → Video add-ons → Diop →
   Install, enable, set `library_dir`, restart Kodi, cast a file. Not automated: needs a Kodi box
   on the LAN and the physical Streamer.
