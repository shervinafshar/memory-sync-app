# App Store submission checklist

Checked 2026-12-22 against [KiroCrewApps](https://github.com/kirodotdev/KiroCrewApps) (README,
CONTRIBUTING, `review/app-readiness-rules.md`, `tools/validate.py`, `tools/publish.py`, the
schemas, `category-order.json`, and the 32 third-party entries), Kiro Crew 0.16.1, and this repo.
Reviewed by three subagents (Claude Opus 5.5 x2, GPT-5.6 Sol); their corrections are applied.

## How listing works

- Listing is a pull request to `kirodotdev/KiroCrewApps` that adds one entry to
  `catalog/official-registry.json`. Anyone may open it from a fork. A fork PR may not get
  the two agentic code-review lanes. The readiness lane runs on any added or re-pinned git entry.
- Our entry holds only: `name`, `source {type, url, ref}`, `categories`, `author {name, url, kind}`
  and `note`. Never write `version`, `sourceTag`, `updatedAt` or display copy (schema rejects them).
- Name, summary, tags and art are baked from our `app.json`. Summary is the first sentence of
  `description` (ours is 149 chars; limit 200).
- `ref` may be a commit, branch or tag. Publish pins it to a commit. Use a tag.
- Install is a plain git clone and copy. No build, no npm, no hooks.
- `note` is for curators, up to 300 chars, removed at publish. Curators write it in the style of
  `kipo`: "NOT read-only ... needs a trust grant", naming what the backend does.
- CI on the catalog repo: `pytest tests/ -q`, `python tools/validate.py --stable-kiro-crew`,
  `python tools/format.py --check`. Commit style: Conventional Commits.

## A. Blocking

| # | Item | Now | Action |
|---|---|---|---|
| A1 | Repo public, clones over https, no credentials | PRIVATE | Make public after A-privacy items below. |
| A2 | R1: every path in `app.json` is committed | OK (`ui/dist/index.mjs`, `memsync_backend/entry.py`) | Keep. `ui/dist/index.mjs` is hand-written source, not a build output. |
| A3 | R2: `permissions` is an object, `ui.entry` is `.mjs` | OK | Keep. |
| A4 | A tag that equals `app.json` version | no tags | Tag `v0.4.3` after this merges (open). |

## B. Advisory in the readiness lane, fix anyway

| # | Item | Now | Action |
|---|---|---|---|
| B1 | R4 `iconPath` (PNG/WebP/JPEG, at most 256 KB, square, 128 px or more, 512 best; no SVG) | DONE `assets/icon.png` 512 px | `iconPathDark` optional. |
| B2 | R4 `heroImage` (PNG/WebP/JPEG, at most 1 MB, 16:9, repo-relative) | DONE `assets/hero.png` 1600x900 | Optional: `heroImageDetail` 25:6, up to 8 `screenshots`. |
| B3 | R5 no `data/`, `.app_secret`, `installed.json`, `app-crons.json`; no credentials | DONE, names added to `.gitignore` | none |
| B4 | R3 no cron or skill text running blocked commands | app has no cron or skills | none |
| B5 | `minKiroCrewVersion` | `0.16.1` = newest stable, passes `--stable-kiro-crew` | OK. |
| B6 | `maxKiroCrewVersion: "0.16"` | not read by Kiro Crew; the plugin's own `compat.py` enforces it and `0.16` is a prefix for 0.16.x | KEPT (owner decides). Update `memsync_backend/compat.py` and `tests/test_compat.py` if dropped. |
| B7 | Category | none | `"categories": ["agents-automation"]` (where `crew-pulse`, `multiplex`, `agent-dashboard` sit). Optional second id `productivity`, search only. |
| B8 | `ui.pages[].iconUrl` (sidebar glyph) | missing | Optional. Hex fills only. |
| B9 | LICENSE | DONE, Apache-2.0 `LICENSE` added |  Curators record the license in the note. |

## C. Privacy pass before going public (our own rule, not a store gate)

- DONE C1 `tests/ui/ui.test.mjs:5,9,24,102,105` used a real machine name. Renamed.
- DONE C2 `.kiro/specs`: `user@spoke.local`, `~/.ssh/spoke_kirocrew`, a cron id, item counts, "the Mac", a private probe path (`memory-sync-prototype/requirements.md:209`, `design.md:239`, `memory-sync-plugin/tasks.md:11,53`, `memory-sync-prototype/tasks.md:48`). `docs/plugin-brief.md:51` has `spoke.local`.
- DONE C3 Links to the old `shervinafshar/memory-sync` repo (`design.md:3`, `docs/plugin-brief.md:32`).
- DONE C4 Workflows (fork PRs use `ubuntu-latest`) use `runs-on: namespace-profile-shervinafshar`. Fork PRs would hit that runner. Use `ubuntu-latest` for PR events or gate on same-repo.
- DONE C5 Published as a fresh single-commit repo; the old repo is kept private as an archive.
- DONE C6 One author email (`code@`).
- DONE C7 Manifest author is the GitHub handle.
- OPEN C8 Re-run a secret scan on tree and all refs right before the switch.

## D. README and store page (good practice; the template standard is required only for first-party)

- OPEN D1 Start with what appears in Kiro Crew and what it does, then **Get started:**.
- DONE D2 Add the App Store install path (now git URL only), first run, numbered steps with exact button names.
- DONE D3 State where data lives, what leaves the machine (Remote Crew links only), what disable and uninstall keep, macOS and Linux only, Windows unsupported.
- D4 State the approval boundaries: conflicts and deletes wait for the user. Say what scheduled runs skip (Knowledge, no owner credential).
- DONE D5 Fix `README.md:57`: version is also used by the store page and the release tag check.
- OPEN D6 Screenshots of 3 use cases, light and dark main page, fictional data only. Optional GIF and MP4. Image budgets: PNG under 1.5 MB, GIF under 8 MB, MP4 under 10 MB.
- D7 Optional manifest fields successful apps use: `highlights`, `useCases`, `links`, several screenshots.
- DONE D8 Add `SECURITY.md` and a short `CONTRIBUTING.md`. Not required by the store; most listed apps have a LICENSE.
- DONE D9 Fix stale specs: package names in `memory-sync-plugin/tasks.md:19-25`, contract-test note at `:69`.

## E. Trust wording for the entry `note` (draft)

"Individual author; public repo, Apache-2.0, pinned to the vX.Y.Z commit. NOT read-only: in-gateway
Python backend reads and writes this instance's memory, memory files and Knowledge, and a scheduler
syncs with peers over Remote Crew links. Conflicts and deletes wait for the owner. No new listener.
macOS and Linux. Needs a trust grant." (Trim to 300 chars.)

## F. Submission steps (owner does the PR)

1. Finish A, B, C, D. Merge to `main`. Tag `v0.4.3`. Wait for the release workflow to pass.
2. Make the repo public.
3. Fork `kirodotdev/KiroCrewApps`. `pip install -r tools/requirements.txt pytest`.
4. Add the entry (tag as `ref`), `categories`, `author`, `note`.
5. Run `pytest tests/ -q`, `python tools/validate.py --stable-kiro-crew`, `python tools/format.py`.
6. Commit `feat: list memory-sync app`. PR text says what we verified: cloned at the ref, read the manifest.
7. Fix readiness findings in our repo, cut a new tag, re-pin the entry.

