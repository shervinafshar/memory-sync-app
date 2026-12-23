# Requirements: Memory Sync as a Kiro Crew Plugin

## Introduction

People run more than one Kiro Crew instance, for example a home server and a laptop. Each instance keeps its own memory, so the memories drift apart. A working prototype, `memory-sync` (a stdlib-only Python CLI, now archived at the archived prototype CLI), fixes this but needs its own transport, its own installs, and about 40 hand-run commands across two machines.

This spec defines a Kiro Crew plugin (an app) that gives other Kiro Crew users the same sync with one install per machine, using the machine links Kiro Crew already has. The merge rules of the prototype are kept as they are. The source brief is `docs/plugin-brief.md` in this repository.

## Glossary

- **Instance**: one Kiro Crew install, identified by the 32-hex id in `~/.kiro/crew/gateway_id`.
- **Remote**: another instance that this instance is connected to through Kiro Crew's Remote Crew link.
- **Hub**: an instance that chose one or more Remotes. It runs the syncs with them, and the user decides conflicts and deletes on its page.
- **Spoke**: an instance that a hub syncs into. It only answers its hub. One instance can be a hub for some instances and a spoke of another (a chain), but never both with the same instance.
- **Memory**: the item types below. Only these are synced.
  - Facts: semantic rows in `memory.db` with keys `pref.*`, `user.*`, `project.*`. Identity: the key.
  - Lessons: semantic rows with keys `lesson.<12 hex>`. Identity: the key.
  - Episodes: episodic rows in `memory.db`. Identity: hash of the normalized text.
  - Markdown: `workspace/memory/preferences.md`, `projects.md`, and `history/<date>.md`. Identity: the path.
  - Named stores: the same types under `memory_stores/`. Identity: store name plus the type identity.
  - Knowledge documents: entries in `workspace/knowledge/knowledge.db`. Identity: `kb:agent/<slug>` or `kb:uri/<source uri>`.
- **Not memory (never synced)**: embeddings, audit events, chats, credentials, config, apps, skills, crons, private `member-*` stores.
- **Base**: the state both sides agreed on at the last successful sync of a pair.
- **Conflict**: an item changed on both sides since the Base, to different content.
- **Tombstone**: a record that an item was deliberately deleted.
- **Held-back item**: an item Kiro Crew refuses to import because it holds that key as deleted. Kiro Crew saves the incoming copy as a review proposal.
- **Plugin**: the Kiro Crew app this spec describes. No new Kiro Crew UI outside the plugin's own dashboard page is introduced.

## Requirements

### R1. Install and setup

**User story:** As a Kiro Crew user, I want to install the plugin once per machine, so that I do not build environments or copy files by hand.

1. WHEN the user installs the plugin from the App Store or with `kirocrew app install`, THE Plugin SHALL be ready to use with no virtualenv, `scp`, `pip`, or extra background service started by the user.
2. THE Plugin SHALL open no network port of its own and require no new SSH key, certificate, or pairing code.
3. WHEN the plugin is updated, THE Plugin SHALL update through Kiro Crew's app update path, with no per-machine manual step.
4. WHEN the plugin starts on an instance with no sync configured, THE Plugin SHALL change no memory.

### R2. Connect to remotes

**User story:** As a user, I want the plugin to use the connections I already made in Kiro Crew, so that I do not set up a second link.

1. THE Plugin SHALL list the Remotes Kiro Crew knows about and let the user choose which of them to sync with.
2. WHEN the user selects a Remote, THE Plugin SHALL reach it only through Kiro Crew's own Remote Crew link.
3. IF a Remote is unreachable, THEN THE Plugin SHALL mark it "unreachable" with the time of the last success, change nothing on either side, and retry at the next scheduled run.
4. IF the peer does not have the plugin installed, THEN THE Plugin SHALL show "plugin missing on peer" and sync nothing with it.
5. IF an instance tries to sync with a Remote that already syncs with it as its hub, THEN the Remote SHALL refuse with "<name> already syncs with this machine as its hub. A pair syncs from one side only.", and neither side SHALL change. _Added 2026-12-22: without this, two instances could each run syncs on the pair at once, and the same conflict would show on both pages._

### R3. What is synced

**User story:** As a user, I want all my memory to match across instances, so that every instance behaves the same.

1. THE Plugin SHALL sync every item type listed under Memory in the Glossary, including Knowledge documents.
2. THE Plugin SHALL NOT sync anything listed under "Not memory".
3. THE Plugin SHALL NOT sync embeddings; each instance SHALL build its own.
4. WHEN a named store exists on one side only, THE Plugin SHALL create it on the other side unless it is a private `member-*` store.
5. WHEN a project referenced by a synced fact or history entry is absent on the peer, THE Plugin SHALL still sync the text and SHALL NOT create the project.

### R4. Merge rules

**User story:** As a user, I want sync to be safe and predictable, so that it never loses what I wrote.

1. THE Plugin SHALL compare each side against the Base (three-way) using content hashes, not timestamps.
2. WHEN an item changed on one side only, THE Plugin SHALL copy it to the other side.
3. WHEN an item is missing on one side and unchanged on the other since the Base, THE Plugin SHALL keep it and SHALL NOT delete it, unless a Tombstone exists.
4. WHEN an item is new on both sides with identical content, THE Plugin SHALL treat it as in sync.
5. THE Plugin SHALL merge `history/<date>.md` entries from both sides, sort them by time heading converted to UTC, and never report them as a Conflict.
6. WHEN a Knowledge document changed, THE Plugin SHALL delete the old copy on the receiving side and then import the new one, after saving the old copy.
7. THE Plugin SHALL write memory only through Kiro Crew's own write functions, never raw SQL.
8. THE Plugin SHALL write each item whole: after any interruption each item is either the old or the new version.
9. WHEN a sync run fails part way, THE Plugin SHALL finish it on the next run with no duplicate or lost items.

### R5. Conflicts

**User story:** As a user, I want to decide every conflict myself, so that no version is overwritten without my say.

1. WHEN a Conflict is found, THE Plugin SHALL NOT resolve it automatically; it SHALL wait for the user.
2. THE Plugin SHALL offer these choices per item: keep mine, keep theirs, keep both (second copy keyed `<key>.from_<peer>`), skip.
3. THE Plugin SHALL show both versions with a word-level diff.
4. WHEN the user skips or does not answer, THE Plugin SHALL leave both sides unchanged and keep the Conflict open at the next run.
5. WHEN the user picks a version, THE Plugin SHALL save the version not chosen and let the user restore it later.
6. THE Plugin SHALL let the user pick per item and SHALL NOT merge inside one item (no field-level merge).

### R6. Deletes

**User story:** As a user, I want deletes to cross machines only with my yes, so that a mistake cannot wipe memory everywhere.

1. WHEN the user deletes an item through the plugin, THE Plugin SHALL write a Tombstone.
2. WHEN a Tombstone reaches a peer, THE Plugin SHALL list the delete as "waiting" and delete the item there only after the user confirms.
3. WHILE a delete is waiting, THE Plugin SHALL keep the item on the peer and SHALL NOT re-send it back.
4. THE Plugin SHALL let the user confirm a delete without a terminal on the peer (confirmation point per Decision D2).

### R7. Held-back items

**User story:** As a user, I want to see what Kiro Crew refused to import and why, so that nothing is lost silently.

1. WHEN Kiro Crew refuses an item because it holds the key as deleted, THE Plugin SHALL list it as held back with the key, the reason, and the review proposal number.
2. THE Plugin SHALL show the held-back text next to the current state.
3. THE Plugin SHALL NOT retry a held-back item on every run or create a new proposal each run.
4. WHEN the user approves a proposal in the plugin, THE Plugin SHALL apply it through Kiro Crew; WHEN the user declines, THE Plugin SHALL stop listing it.

### R8. Schedule and run

**User story:** As a user, I want sync to run by itself, so that I never need to remember it.

1. THE Plugin SHALL run sync on a schedule that the plugin owns, with a default of hourly, and let the user change the interval or pause it.
2. THE Plugin SHALL let the user start a sync at once from the dashboard.
3. THE Plugin SHALL run scheduled syncs with the rights needed to sync Knowledge, so scheduled runs cover Knowledge too.
4. THE Plugin SHALL run no two syncs for the same pair at once.
5. THE Plugin SHALL run `kirocrew memory backup` equivalent on each side before it changes anything, and for Knowledge SHALL save the old document first.
6. THE Plugin SHALL NOT stop the gateway or end running chats.

### R9. Dashboard page and status

**User story:** As a user, I want one page that shows what is synced and what needs me.

1. THE Plugin SHALL provide one dashboard page, inside the existing app page mechanism, and SHALL NOT change other Kiro Crew screens.
2. THE page SHALL show per Remote: reachable or not, last sync time, result, and counts per item type (in sync, copied, conflicts, waiting deletes, held back).
3. THE page SHALL show Conflicts, waiting deletes, and held-back items as lists the user can act on.
4. THE page SHALL show when a sync is running and why the last run failed, in plain words.
5. THE page SHALL show this instance's role (hub, spoke or both), the Remotes it syncs to, and the instances that sync into it with each one's name and last sync time. Schedule controls (Pause or Resume) SHALL show only on a hub. _Added 2026-12-22: a spoke's page said "No Remote chosen yet", which read as broken while the hub was syncing it._

### R10. Security and trust

1. THE Plugin SHALL never copy credentials, config, apps, skills or crons.
2. THE Plugin SHALL only talk to Remotes the user chose.
3. THE Plugin SHALL act with owner rights only for the owner's own actions and its own schedule, and SHALL NOT expose an owner credential to other code.
4. THE Plugin SHALL log each applied change (item, direction, peer) so the user can audit it.

### R11. First sync

**User story:** As a user pairing two machines for the first time, I want the first sync to be safe and quick to settle.

1. THE Plugin SHALL treat the first run of a pair as a first sync: items that are the same on both sides are in sync, items on one side only are copied, and items that differ become conflicts.
2. WHEN a first sync would change more than 100 items or add more than 20 Knowledge documents, THE Plugin SHALL change nothing and wait for the user's yes on the page. A scheduled run SHALL NOT give that yes.

_Changed 2026-12-22: this requirement first covered adopting the memory-sync prototype's state (Decision D3). The one-time move was done during the acceptance walk, and the adoption code was then removed as scaffolding, at the owner's request._

### R12. Reuse of prototype logic

1. THE Plugin SHALL reuse the transport-independent rules proven in the prototype: identifiers and hashes, the three-way engine, the held-back filter, conflicts, history merge, Knowledge grouping and update order, and the word-diff view.
2. THE Plugin SHALL keep the tests for those parts passing.

### Non-goals

- Real-time sync.
- Syncing config, credentials, apps, skills or crons.
- Field-level merge inside one item.
- New Kiro Crew UI outside the plugin's own page.

### Questions left to the design

These depend on what Kiro Crew can do, so the design phase answers them by reading code and testing:

1. Can a plugin call another instance through the Remote Crew link (an API, or only the dashboard embed)?
2. Can a plugin run its own scheduled work inside the gateway with owner rights?
3. Does Kiro Crew expose review proposals to a plugin?
4. May a third-party app call Kiro Crew's memory functions in process under the SEC-012 untrusted-code path?

If any answer is no, the design SHALL name the narrowest change or workaround and mark the affected requirement (R2, R7, R8, R4.7) as at risk.
