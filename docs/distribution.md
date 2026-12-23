# Distribution and updates

Checked against Kiro Crew 0.16.1 (`kirocrew app install --help`, `kirocrew app update --help`,
and its `apps.md`).

## What works today

- **Tagged releases.** Pushing `vX.Y.Z` (matching `app.json` `version`) runs
  `.github/workflows/release.yml`, which tests and publishes a GitHub release.
- **Install a tag.** `kirocrew app install "$REPO_URL" --ref vX.Y.Z` clones that tag.
- **Update of a git install.** Kiro Crew keeps the clone under
  `~/.kiro/crew/app-git-checkouts/`. Updating is `git -C <clone> pull` (or moving to a
  newer tag), then `kirocrew app update memory-sync`. `kirocrew app update` re-copies the
  recorded source and does not fetch.
- **Protocol policy and a mixed-version page message:** see "Versions" in `README.md`.
- **Version-skew tests:** `tests/test_skew.py`.

## What the App Store route would add

Kiro Crew already has an App Store with a registry, update notices (a "newer version" badge),
an **Update All** page and an opt-in **Update apps automatically** setting. These work for
apps installed from the App Store or a registry, not for apps installed from a git URL.
A new app gets there by a listing in the official registry,
[kirodotdev/KiroCrewApps](https://github.com/kirodotdev/KiroCrewApps). That is a pull
request to a repository this project does not own, so the owner has to submit it. Once
listed, install is one click, the update badge and Update All apply, and the manual
`git pull` step goes away.

## Still not provided by Kiro Crew

- A way for a hub to read a spoke's plugin version before a sync. The plugin reads
  `protocol` and `tool_version` from `hello` instead.
- Signed releases or checksums that a git install verifies. The app runs inside the
  gateway with full privileges, so install only from a tag you trust.
- Kiro Crew maps any 404 on the plugin's peer route to "the plugin is not installed on that
  Remote" (`memsync_backend/kiro_link.py`), so a spoke too old to know an operation looks
  like a missing plugin. Only `end` is optional today, and its failure is ignored.

Unknown top-level keys in `app.json`, such as `maxKiroCrewVersion`, are accepted: Kiro Crew
keeps them in the manifest's `extra` field. The plugin enforces the bound itself in
`memsync_backend/compat.py`.
