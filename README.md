# Memory Sync for Kiro Crew

Memory Sync keeps the memory of your Kiro Crew instances the same. It runs inside each
gateway and talks to other instances only over the Remote Crew links you already set up.
It adds no keys, no ports and no background service.

## What you see

The page lists each Remote you sync to, what needs your choice, and what each sync did.

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/overview-light.png">
  <img src="docs/media/overview-dark.png" alt="The Memory Sync page: one Remote called home-server, two conflicts to decide, and an activity list of the last two syncs.">
</picture>

**A fact changed on both machines.** Red words are only in this machine's version, green words
only in the Remote's. Pick Keep mine, Keep the Remote's, Keep both, or Skip.

![Two conflicts, each with a word-by-word difference and four buttons.](docs/media/conflicts.png)

**A delete waits for you.** Memory Sync never deletes on its own.

![The Deletes tab with one fact waiting to be deleted on the other machine.](docs/media/deletes.png)

**An item Kiro Crew keeps deleted.** Restore it, keep it deleted, or delete it everywhere.

![The Held back tab with one lesson and three buttons.](docs/media/held.png)

_These pictures show the page with made-up data, rendered in a browser outside a live gateway.
Names, items and times are examples._

## What it syncs

| Type | Where it lives |
|---|---|
| Facts | `pref.*`, `user.*`, `project.*` in memory |
| Lessons | `lesson.*` in memory |
| Episodes | episodic memory |
| Memory files | `workspace/memory/preferences.md`, `projects.md`, `history/<date>.md` |
| Named stores | the same types in each named store both sides have |
| Knowledge Library | one document at a time |

It never syncs embeddings, chats, audit events, credentials, config, apps, skills, crons
or private `member-*` stores.

## Install

You need Kiro Crew 0.16.1 or later (tested up to 0.17.x) on every instance, and the instance that runs your
dashboard (the hub) must list the others under **Settings → Remote Crew**.

Once Memory Sync is listed in the Kiro Crew App Store, open **Apps → Discover**, find
**Memory Sync**, and press **Install**. Until then, or to install a specific release,
install it from this repository.

On each instance, install it from this repository. Set `REPO_URL` to its clone URL
first; the clone uses that machine's own git credentials.

```bash
kirocrew app install "$REPO_URL"
```

Then turn it on from **Apps → Library → Memory Sync → Enable**. Kiro Crew asks you to
trust it, because its code runs inside your gateway. On an instance where third-party
apps are already allowed, `kirocrew app enable memory-sync` works too.

Install it on every Remote you want to sync with. A Remote without it shows
"the plugin is not installed on that Remote" and nothing is changed there.

## Update

The install keeps a git checkout under `~/.kiro/crew/app-git-checkouts/`. To take the
latest `main`, pull it and update the app:

```bash
git -C ~/.kiro/crew/app-git-checkouts/memory-sync-app-* pull && kirocrew app update memory-sync
```

The `*` matches the folder's random suffix, so keep only one `memory-sync-app-*` folder
there. Run it on every instance you sync.

## Versions

Hubs and spokes can run different versions of the plugin while you upgrade one machine
at a time. Two numbers matter:

- The plugin version (`version` in `app.json`) names the release tag and the store listing.
- `PROTOCOL_VERSION` (in `memsync_core/__init__.py`) is the wire format between a hub and a spoke.
  Both sides must speak the same one. The hub checks it on the first call of every sync.

Policy:

- A change an older side can ignore does not bump `PROTOCOL_VERSION`: a new optional field
  in a request or reply, or a new operation the hub treats as optional. `end` is one: a
  spoke without it just lets its session lock time out, and the sync still completes.
- A change an older side cannot safely ignore bumps it by one: a field that changes meaning,
  a new required field, a new operation a sync cannot do without, a changed identity or hash scheme.
- There is no negotiation and no support for two protocol versions at once. On a mismatch
  the sync stops before anything changes, in either direction (newer hub with older spoke,
  older hub with newer spoke). The Remote's bar on the page shows "needs a different version
  of Memory Sync" and names the side to update with the update command.
- Releases that bump `PROTOCOL_VERSION` say so in their notes. Update every instance, then sync.

`tests/test_skew.py` covers both directions and the optional-operation case.

## Releases

Pushing a tag `vX.Y.Z` that matches `version` in `app.json` runs
`.github/workflows/release.yml`: tests, then a GitHub release with generated notes.
The tag is the update point. To install a release instead of `main`, add
`--ref vX.Y.Z` to the install command. `docs/distribution.md` explains the App Store
route, which needs a listing in the official registry.

## Set up

Open **Memory Sync** in the sidebar of the hub.

1. Open **Setup**, tick the Remotes to sync with and press **Save**.
2. The first sync with each Remote runs at once. Later syncs run every 60 minutes. Change
   the interval under Setup (5 to 10080 minutes; it counts from the last good sync), or
   press **Pause**.
3. **Sync now** on a Remote's bar runs one sync right away.

A Remote whose tunnel is down shows "Unreachable" and the time of its last success. The
next sync after it comes back finishes the job.

### Hub and spoke

The machine that picks Remotes is their **hub**; it runs the syncs and is where you decide
conflicts and deletes. Each Remote is a **spoke**; it only answers its hub. The page shows
the role at the top, the machines it **Syncs to**, and the machines it is **Synced by**.

A machine can be a hub and a spoke at once, in a chain. Two machines cannot each be the
other's hub: the spoke refuses with "<name> already syncs with this machine as its hub",
and nothing changes. Remove the Remote under Setup on one side to switch directions.

### The first sync

Items that are the same on both machines are simply marked in sync. Items found on one
machine only are copied. Items that differ become conflicts for you to decide; **Keep the
newer side** on a selection settles many at once.

A first sync that would change more than 100 items, or add more than 20 Knowledge
documents, stops before it changes anything and shows **Sync anyway** on the Remote's bar.
Scheduled syncs never press it for you.

## When it needs you

**Conflicts.** An item changed on both sides gets a word diff and four choices: keep
mine, keep the Remote's, keep both (facts only; the Remote's copy is saved as
`<key>.from_<remote>`), or skip. Nothing changes until you choose. The next sync applies
the choice. If either side changed the item again in the meantime, it asks again. The
version you did not choose is kept.

**Deletes.** Delete an item under **Setup → Delete an item** with its identifier, for
example `facts:pref.example`. It is deleted here at once. The Remotes keep it until you
press **Delete everywhere** under **Deletes**; **Keep it** brings it back here at the next
sync. An item missing on one side is never deleted for that reason alone.

**Held back.** Kiro Crew refuses to import into a key it holds as deleted, and saves the
incoming copy as a review proposal. These items are listed with the proposal number and
the incoming text. **Delete everywhere** removes the other machine's copy too at the next
sync. **Keep deleted here** stops listing it and leaves the other copy alone. **Restore**
writes the text as your own choice. Kiro Crew's review proposal itself stays open; it no
longer applies once the value is restored.

**Saved documents.** When Memory Sync replaces or deletes a Knowledge document, it saves
the old one first. The **Saved documents** tab appears only while there are any, with the
title, the number of parts and when it was saved. **Restore** puts a document back in the
library; **Restore selected** does it for the ticked rows. A restore waits for a running
sync to end, and it is refused, with the reason shown, when the library holds a different
version of the document.

Every list has a checkbox per row and **Select all**, with the same actions for the
selected rows.

## Notes in the bell

Memory Sync posts to Kiro Crew's bell (channel **Sync needs attention**; mute or change it
under Settings → Notifications) when something needs you and you may not have the page open:

- A Remote refused or set up two-way: after 2 failed syncs in a row.
- A Remote that keeps failing: 3 failed syncs in a row and no good sync for 6 hours.
- A Remote that has not answered for 24 hours.
- Conflicts, held-back items or deletes that have waited 6 hours.

Short outages (a laptop asleep) say nothing. Each condition notes once, then at most once a
day while it lasts. Nothing is noted while syncing is paused. The page still shows each
Remote's failure count and last good sync.

## Safety

- Every route is for the owner only.
- Each side runs `kirocrew memory backup` before it changes memory. A Knowledge document
  about to be replaced is saved first, because that backup does not cover the Knowledge
  Library.
- Each item is written whole. A sync that stops part way is finished by the next one.
- Every applied change is logged with the item, the direction and the Remote.

## Where your data lives

The plugin keeps its sync state (what each Remote last had, saved copies, the activity log)
in its own app data folder under your Kiro Crew data home. Memory itself stays in Kiro Crew.
Items travel only over your Remote Crew links, and only between instances you listed.
Memory Sync runs on macOS and Linux. Windows is not supported.

## Uninstall

```bash
kirocrew app uninstall memory-sync
```

Disabling the app stops syncing and keeps its state. Uninstalling keeps the state unless you
add `--purge-data`, which also deletes the plugin's sync state. That cannot be undone; memory
itself is not touched either way.

## Development

The spec lives in `.kiro/specs/memory-sync-plugin/` (requirements, design, tasks), with the
brief in `docs/plugin-brief.md`. `.kiro/specs/memory-sync-prototype/` keeps the spec of the
retired command-line prototype this plugin grew from.

```bash
python3 run_tests.py
```

The route tests need `aiohttp`; without it they are skipped. The contract test reads the
installed Kiro Crew package and fails, naming the internal function, when a Kiro Crew
release moves one the plugin uses. Point it at another version with
`KIROCREW_PACKAGE=/path/to/site-packages/kiro_crew`.

CI runs the suite against Kiro Crew's minimum supported version, the stable channel and
(advisory only) nightly, every pull request and daily. `app.json` holds the bounds:
`minKiroCrewVersion`, and `maxKiroCrewVersion` as a prefix (`0.17` allows every `0.17.x`).
Outside them, the plugin's routes answer 503 `kiro_crew_version` with a message saying
whether to upgrade Kiro Crew or update the plugin. Raise `maxKiroCrewVersion` once CI
passes on the newer release.
