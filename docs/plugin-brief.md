# Brief: Memory Sync as a Kiro Crew Plugin

This brief is for a new spec. It sums up a working prototype, `memory-sync`, and what made it hard. The goal of the new spec is a product other Kiro Crew users can install and run without the setup pain. It should use Kiro Crew's own ways of talking between machines.

## 1. The problem

People run more than one Kiro Crew instance, for example a home server and a laptop. Each instance keeps its own memory. Before the prototype, memory moved by hand:

1. `kirocrew snapshot <dir> --components memory` on the source.
2. Copy the `.tar.gz` to the other machine.
3. Back up, then stop the gateway there (`kirocrew restore` refuses while it runs). Stopping it ends running chats.
4. `kirocrew restore <file> --mode merge --components memory`, dry run first.
5. Start the gateway again.

This copy goes one way and happens once, so the two memories drift apart again right away.

## 2. What "memory" means here

| Type | Where it lives | Identity used |
|---|---|---|
| Facts | semantic rows in `memory.db` (`pref.*`, `user.*`, `project.*`) | the key |
| Lessons | semantic rows with key `lesson.<12 hex>` | the key (MD5 of rule, plus `repo_scope` if scoped) |
| Episodes | episodic rows in `memory.db` | hash of the normalized text (import makes new ids) |
| Markdown | `workspace/memory/preferences.md`, `projects.md`, `history/<date>.md` | path |
| Named stores | the same types under `memory_stores/` | store name plus the above |
| Knowledge Library | `workspace/knowledge/knowledge.db` | `kb:agent/<slug>`, or `kb:uri/<source uri>` |

Not synced: embeddings (each side builds its own), audit events, chats, credentials, config, apps, skills, crons, private `member-*` V2 stores.

## 3. What the prototype does (works today)

It is a stdlib-only Python CLI. The code is archived at the archived prototype CLI. The spec docs are in `.kiro/specs/memory-sync-prototype/`. It has 163 tests.

- **Merge:** three-way, comparing both sides against what they agreed at the last sync. It uses content hashes, not times, because import resets `updated_at`. It never deletes an item just because it is missing on one side.
- **Conflicts:** it always asks a person. Choices are keep mine, keep theirs, keep both (`<key>.from_<peer>`), or skip. A version not chosen is saved and can be restored. Without a terminal, a conflict waits.
- **History files:** entries from both sides are merged and sorted by time heading, converted to UTC. They never conflict.
- **Deletes:** only through `memory-sync forget`, which writes a tombstone. The other side deletes only after a person confirms.
- **Knowledge:** per document, through the gateway's `.knowledge` bundle routes. An update deletes the old document first, then imports. The old copy is saved first, because `memory backup` does not cover `knowledge.db`.
- **Safety:** `kirocrew memory backup` runs on each side before it changes. Each item is either old or new, never half written. A failed sync is finished by the next run.
- **Transport:** SSH (`ssh user@host memory-sync serve --stdio`, one JSON line per message), or a TLS listener with pinned certificates and pairing codes.
- **Schedule:** a Kiro Crew command job (`kirocrew cron add ... --command ...`) runs it hourly.

The live setup is the Mac syncing with `spoke` over SSH every hour, as job `<job id>` on the Mac.

## 4. Why setup was painful

These are the problems a product must remove.

| Pain | What happened |
|---|---|
| Own transport | TLS listener, pairing codes, then a tunnel; later an SSH key and user name (`peer.example` logged in as the wrong user). |
| Something must keep running | The listener needed a long-lived process. The owner refused launchd and systemd. |
| Installing on each machine | `scp` the folder, make a venv, `pip install`, by hand on every update. |
| Scheduled jobs are sandboxed | Kiro Crew gives a scheduled job no owner credential, so knowledge cannot sync on a schedule. |
| Cron quirks | A long `PATH` made macOS cron drop the job silently, with a 1000-character line limit. |
| Deletes need terminals | A peer that never starts a sync needs `memory-sync deletions apply` run there by hand. |
| Hidden review queue | Kiro Crew keeps a key deleted and saves the incoming copy as a review proposal. There was no place to see those proposals. |
| Hard-to-read conflicts | A terminal prompt with long text; it was later improved to a word diff. |
| Many round trips | The owner ran about 40 commands across two machines to get it working. |

## 5. Kiro Crew behaviors learned (version 0.16.1)

These were checked in code or in live runs. A product will meet them too.

1. `kirocrew memory export` lists only live rows. Deleted rows are not exported, so a deletion looks like a missing item.
2. `kirocrew memory import` works while the gateway runs. It was tested with 50 imports beside live writes, and none failed.
3. Import resets `updated_at` and gives episodes new ids, and it skips episode text it already holds.
4. Import exits 1 when it writes no row, with "Skipped N". With `-v`, each refusal is on stderr: `Semantic write rejected for 'KEY': REASON`.
5. Semantic keys must match `^[a-z][a-z0-9_.]*[a-z0-9]$`, at most 100 characters. Allowed prefixes are `pref.`, `project.`, `user.`, `lesson.`.
6. Import into a key Kiro Crew holds as deleted is refused. It answers "Conflicting update saved for review (proposal N); current fact retained", and the proposal number stays the same on retry.
7. Private V2 stores (`member-*`) refuse import.
8. The Knowledge routes are `GET /api/knowledge/export`, `POST /api/knowledge/import`, and `DELETE /api/knowledge/items/{id}` and `/sources/{id}`. They are owner-gated.
9. The owner credential is minted over the dashboard's owner-only Unix socket. Kiro Crew refuses it to sandboxed processes, including scheduled jobs.
10. Knowledge import keeps item ids, maps sources by `uri`, and inserts with `INSERT OR IGNORE`. It withholds a document already held under the same key, so an update must delete first.
11. Knowledge import restores only `agent_item_state`, and drops folder and artifact state. A synced folder therefore arrives as one plain document.
12. `kirocrew memory backups` covers memory databases only, not `knowledge.db`.
13. `kirocrew memory forget` needs a terminal and the running gateway.
14. History headings mix `PST`, `PDT` and `UTC`, and some are titled.
15. `~/.kiro/crew/gateway_id` is a stable 32-hex id per install. It is a good instance id.

## 6. What the product should be

A Kiro Crew plugin (an app) that syncs memory between instances the user already connects with Kiro Crew.

Goals:
- **Install:** one install from the App Store or `kirocrew app install`, per machine. No venv, `scp` or `pip`.
- **Connect:** reuse Kiro Crew's Remote Crew links (the hub already tunnels to remotes over SSH or AWS Systems Manager). No new keys, ports or pairing codes.
- **Run:** inside the gateway, with owner rights, on a schedule the plugin owns. Knowledge syncs too.
- **Review:** a dashboard page for conflicts (word diff, choose per item), deletes waiting for a yes, and held-back items with the review proposals.
- **Status:** last sync, counts per type, and anything waiting, per remote.
- **Keep:** the merge rules in section 3. They worked, and the owner approved them.

Non-goals, unless the new spec decides otherwise:
- Real-time sync.
- Syncing config, credentials, apps, skills or crons.
- Field-level merges inside one item.

## 7. Parts that can carry over

These do not depend on transport or CLI, and they have tests:

| Part | File |
|---|---|
| Identifiers and hashes | `memory_sync/identity.py` |
| Three-way engine, held-back filter, conflicts | `memory_sync/engine.py`, `conflicts.py` |
| History merge | `memory_sync/history.py` |
| Knowledge grouping and update order | `memory_sync/adapters/knowledge.py` |
| Endpoint interface (hello, manifest, fetch, backup, apply, commit) | `memory_sync/endpoint.py` |
| Word-diff conflict view | `memory_sync/prompts.py` |

The read and write paths (`adapters/memory.py`, `gateway.py`) shell out to the CLI. A plugin running in the gateway could call Kiro Crew's store directly. It should still go through Kiro Crew's own write functions, never raw SQL.

## 8. Open questions for the new spec

1. **Transport:** can a plugin call another instance through the Remote Crew link? Is there an API for that, or only the dashboard embed?
2. **Peers:** which machine syncs with which? A hub-and-spoke from the dashboard host, or every pair?
3. **Plugin powers:** can a plugin run its own scheduled work inside the gateway with owner rights? If not, how does knowledge sync on a schedule?
4. **Review proposals:** does Kiro Crew expose its review proposals? A plugin page needs to list and approve them.
5. **Writes:** may a third-party app call Kiro Crew's memory store functions in process? Third-party apps take the untrusted-code path, SEC-012.
6. **Deletes:** confirm on each machine, or once on the hub for all?
7. **Old peers:** move the current Mac-to-`spoke` setup over, or start fresh?
