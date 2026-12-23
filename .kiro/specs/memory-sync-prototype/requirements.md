# Requirements: Memory Sync Between Kiro Crew Instances

_Archived spec. It describes the retired prototype CLI, whose code is at the archived prototype CLI (read-only). Paths below are that repository's. The plugin spec is `.kiro/specs/memory-sync-plugin/`._

## Introduction

We run more than one Kiro Crew instance. Today that is a local server running Kiro Crew and a local desktop machine running another instance. We also had a third instance on an EC2 host for a while, and may add one again. Each instance keeps its own memory (defined in the Glossary). Today we move memory between instances by hand, with the commands below. That is slow, easy to forget, and the two memories drift apart again right after the copy.

The current manual process, taken from the transcript of an earlier chat where we moved memory from a remote instance to the desktop, is:

1. On the source instance, run `kirocrew snapshot <dir> --components memory`.
2. Move the `.tar.gz` file to the other machine by hand.
3. On the target, take a backup snapshot, then stop the gateway, because `kirocrew restore` refuses to run while it is up.
4. Run `kirocrew restore <file> --mode merge --components memory --dry-run`, then the same command without `--dry-run`.
5. Start the gateway again.

Its pains are the file move, the gateway stop (which ends running chats), seven or more steps, and a copy that is one way and one time.

This feature adds one command, `memory-sync`, that brings the memory of two or more instances to the same state with little effort. It builds on the existing `kirocrew memory export`, `kirocrew memory import`, `kirocrew memory backup` and `kirocrew memory audit` commands. It does not change Kiro Crew itself and adds no screen to Kiro Crew (see Out of Scope).

## Glossary

- **Instance**: one Kiro Crew install with its own data home (`~/.kiro/crew`) and its own gateway.
- **Gateway ID**: the 32-character random identity Kiro Crew writes to `~/.kiro/crew/gateway_id` (mode 600) when the gateway first starts on an install. It is stable across restarts.
- **Memory**: exactly the item types below, and nothing else. They are the content of the `memory` component of `kirocrew snapshot`, including the knowledge library (type 6).
  1. **Semantic facts**: rows of the semantic table in `memory.db`, identified by `key`. The key prefix tells the kind: `pref.*` (preferences), `user.*` (facts about the user), `project.*` (project facts), and others Kiro Crew adds. Each row has a value, confidence, source, created and updated time, and a deleted flag.
  2. **Lessons**: semantic rows whose key starts with `lesson.`. The value holds the rule, its category, an optional "NOT" counter-example, and an optional `repo_scope` path fragment.
  3. **Episodes**: rows of the episodic table in `memory.db`, identified by their `id` (a UUID), with the text, the conversation they came from, and times.
  4. **Markdown layer**: the files `workspace/memory/preferences.md`, `workspace/memory/projects.md` and `workspace/memory/history/<date>.md` under the data home.
  5. **Named stores**: types 1 to 3 above, kept in each named memory store under `memory_stores/`.
  6. **Knowledge documents**: the documents in the Knowledge Library (`workspace/knowledge/knowledge.db`, shown on the Knowledge tab of the Customize page). A knowledge document is one document's text, split into chunks (called items in the database), with each chunk's title, type and tags, and the entities and relations found in it. A document belongs to a source (an upload, a web page, a synced folder, a research result, or the agent's "Auto-added" source).
- **Not memory**: embeddings (each instance computes its own from the text), the audit event log, chat transcripts, and everything else in the data home.
- **Item**: one record of one memory type above.
- **Peer**: another instance that this instance syncs with directly over the network, either over SSH (`peer add-ssh`) or through a listener (`peer add`).
- **Listener**: the small server `memory-sync serve` runs on an instance so peers can reach it over TLS. Not needed for an SSH peer.
- **Initiator**: the instance that runs `memory-sync sync`. It connects out to the peer: it starts `memory-sync serve --stdio` there over SSH, or it calls the peer's listener.
- **Held back**: an item the receiving instance refused to take because Kiro Crew keeps that key deleted there and saved the incoming copy for review (R3.8).
- **Conflict**: the same item changed on two instances since their last sync, with different values.

## Requirements

### R1. Sync with one command

**User story:** As an operator of several instances, I want to run one command so that this instance and a peer end up with the same memory.

Acceptance criteria:
1. WHEN I run `memory-sync sync <peer>` THEN the tool SHALL connect to the peer, pull its new and changed items, merge them into this instance, and push this instance's new and changed items to the peer, in one run.
2. The sync SHALL need a connection only from the initiator to the peer. The peer SHALL NOT need to reach the initiator, so a desktop behind a home router can sync with a server.
3. WHEN I run `memory-sync sync --all` THEN the tool SHALL sync with every saved peer one after another and report each result. A peer that is down SHALL NOT stop the others.
4. WHEN nothing changed on either side THEN the tool SHALL change nothing and report "already in sync".
5. WHEN the sync ends THEN the tool SHALL print how many items were added, updated, left unchanged and in conflict, for each memory type.
6. The tool SHALL need no input during a sync that has no conflicts. WHEN conflicts exist it SHALL follow R4.

### R2. What gets synced

**User story:** As an operator, I want all memory to move together so that instances behave the same.

Acceptance criteria:
1. The tool SHALL sync every memory type listed in the Glossary: semantic facts, lessons, episodes, the markdown layer, named stores, and knowledge documents (R11).
2. WHEN I pass `--only <types>` THEN the tool SHALL sync only those types. The type names are `facts`, `lessons`, `episodes`, `markdown`, `knowledge`.
3. WHEN I pass `--store <name>` THEN the tool SHALL sync only that named store. WITHOUT it the tool SHALL sync the default store and every named store that exists on both instances. A named store that is declared on only one instance SHALL be listed and skipped. `--create-stores` runs `kirocrew memory create-store` on both instances for each store declared on both, which creates a missing store directory. It cannot declare a store, because that means editing `config.json`, which this tool never does. A private V2 store (for example a `member-*` store) SHALL be listed and skipped, because Kiro Crew's import refuses it: it would drop the scope, session and derivation data those rows carry.
4. The tool SHALL identify items as follows, so the same item on two instances is recognised as one item:

   | Memory type | Identifier |
   |---|---|
   | Semantic fact | its `key` |
   | Lesson | its `key`, `lesson.<12 hex characters>`, which Kiro Crew derives from the rule text (the first 12 hex characters of the MD5 of the rule), or from the rule plus its `repo_scope` for a scoped lesson. The same rule and scope get the same key on every instance. |
   | Episode | a hash of its normalized text. Kiro Crew's import gives an imported episode a new `id` and skips text it already holds, so the `id` differs between instances. An episode never conflicts. |
   | Markdown file | its path relative to `workspace/memory/` |
   | Item in a named store | the store name plus the identifier above |
   | Knowledge document | `kb:agent/<slug>` for an agent "Auto-added" document, or `kb:uri/<source uri>` for any other source. An upload, web page, research file or whole synced folder is one document (R11.2). |

5. WHEN a lesson's rule text is edited on one instance THEN its key changes, so the tool SHALL treat the edit as a new lesson, not as a conflict. The old lesson stays until someone removes it (R3.4).
6. The tool SHALL NOT sync credentials, API keys, tokens, vault contents, `config.json`, or any per-machine setting (paths, workspaces, MCP server lists).

### R3. Merge without data loss

**User story:** As an operator, I want a sync never to delete or overwrite good data silently.

Acceptance criteria:
1. WHEN an item exists on only one side THEN the tool SHALL add it to the other side. The listener applies pushed items with the same rules (R3, R4, R6.6) as the initiator.
2. WHEN an item is identical on both sides THEN the tool SHALL leave it alone.
3. WHEN an item changed on only one side since the last sync THEN the tool SHALL apply that change to the other side.
4. The tool SHALL NOT delete an item on one instance only because it is missing on a peer. A deletion SHALL sync only when I remove the item with `memory-sync forget <identifier>`, which marks it deleted on this instance and passes that mark to peers at the next sync. A peer SHALL delete the item only after a person there confirms it: at the next sync run in a terminal on the initiator, or with `memory-sync deletions apply` on a peer that never starts a sync (a listener or an SSH peer). `memory-sync deletions` SHALL list what waits, and `serve`, `status` and the initiator's sync summary SHALL point to it.
5. Before the tool changes this instance's memory, it SHALL run `kirocrew memory backup`. IF the backup fails THEN the tool SHALL stop and change nothing.
6. WHEN a sync fails halfway THEN every item SHALL be either its old version or its new version, never half written. The tool SHALL NOT record the sync as done, so the next sync finishes the work, and the backup from R3.5 SHALL remain as the undo. (Kiro Crew's import is not one transaction, so an all-or-nothing guarantee across items cannot be made.)
7. A daily history file (`history/<date>.md`) is append-only, and two instances can write to the same date. WHEN both sides have a different file for the same date THEN the tool SHALL NOT report a conflict. It SHALL combine the entries of both files, drop duplicate entries, and order them by their time heading.
8. WHEN the receiving instance answers that it keeps a key deleted and saved the incoming copy for review (Kiro Crew's "Conflicting update saved for review (proposal N); current fact retained") THEN the tool SHALL report the item as held back, not as refused, and SHALL NOT send it again while the sender's version is unchanged. WHEN the sender's version changes THEN the tool SHALL try once more. `memory-sync status` SHALL show how many items are held back per peer. (Found during acceptance: 10 lessons the Mac had deleted through Kiro Crew were retried on every sync. Kiro Crew kept the same proposal numbers on each retry, so retries did not add proposals.)

### R4. Conflicts

**User story:** As an operator, I want to choose which version of a conflicting item to keep, and I do not want a scheduled sync to guess for me.

Acceptance criteria:
1. WHEN an item changed on two instances since their last sync THEN the tool SHALL NOT pick a version by itself. (Daily history files are the exception in R3.7.)
2. WHEN a sync runs in a terminal THEN the tool SHALL show each conflict as "Conflict N of M", with the identifier, each instance by name with its change time to the minute, and what differs between the two versions word by word (text only on this instance marked `[-...-]`, text only on the peer marked `{+...+}`, colored on a terminal, wrapped to the terminal width, with long shared stretches shortened to `…`). One choice SHALL be shown per line with its meaning, and `f` SHALL show both versions in full. (The first prompt printed both full values side by side; the owner rated it "readability 5/100".) It SHALL ask me to choose: keep this instance's version, keep the peer's version, keep both (the peer's version is saved under a new key `<key>.from_<peer-name>`), or skip. Kiro Crew keys allow only lower-case letters, digits, underscore and dot (checked in `vector_memory_runtime/semantic.py` and in a real import), so the peer name is lower-cased and cleaned to those characters, and `@` cannot be used. "Keep both" is offered for facts only: a lesson key must stay `lesson.<12 hex>`, and a markdown file or knowledge document has no second slot.
3. WHEN I skip a conflict, or the sync has no terminal (scheduled run, `--yes`), THEN the tool SHALL leave that item unchanged on both sides, save it as a pending conflict, and still sync every other item.
4. WHEN I run `memory-sync conflicts` THEN the tool SHALL list pending conflicts. `memory-sync conflicts resolve` SHALL ask me about each one, as in R4.2, and apply the choice on this instance and on the peer at the next sync.
5. WHEN a conflict is resolved and the chosen version took effect THEN the tool SHALL keep the version that was not chosen in a conflict log on this instance, once, and SHALL print the restore command for it. `memory-sync conflicts log` SHALL list the saved versions with their ids, and `memory-sync conflicts restore <id>` SHALL put one back and mark it as the newest.
6. WHEN pending conflicts exist THEN `memory-sync status` and the sync summary SHALL show their count, and a scheduled sync SHALL exit with a distinct non-zero code (2) so a cron job can notify me.
7. WHEN I pass `--prefer newest`, `--prefer local` or `--prefer peer` THEN the tool SHALL resolve all conflicts in that run by that rule without asking, and SHALL write the unchosen versions to the conflict log (R4.5).

### R5. Preview before change

**User story:** As an operator, I want to see what a sync will do before it does it.

Acceptance criteria:
1. WHEN I run `memory-sync sync --dry-run` THEN the tool SHALL print the planned adds, updates and conflicts per item and SHALL change nothing, here or on the peer. It SHALL list the first 25 items of each group and the count of the rest, and all of them with `--list-all`. A dry run SHALL exit 0 even when conflicts would need a choice, because nothing is saved as waiting.
2. WHEN the first sync on an instance would change more than 100 items THEN the tool SHALL ask for confirmation unless I pass `--yes`.
3. WHEN I run `memory-sync status` THEN the tool SHALL show the last sync time, the peers it has seen, and how many items differ from each peer.

### R6. Identity and trust

**User story:** As an operator, I want to know where each item came from and to keep strangers out.

Acceptance criteria:
1. The tool SHALL use the Gateway ID of each instance as its instance ID. It SHALL read the ID from `~/.kiro/crew/gateway_id` and SHALL NOT create or change it. WHEN the file is missing THEN the tool SHALL stop and tell me to start the gateway once.
2. WHEN two instances report the same Gateway ID (for example a copied disk) THEN the tool SHALL refuse to pair them and say why.
3. The tool SHALL record the Gateway ID and change time of the instance that last changed an item, on every item it exchanges.
4. All traffic between instances SHALL be encrypted and authenticated in transit. The tool SHALL use SSH (an SSH peer, R8.7), or TLS 1.2 or newer with a certificate pinned at pairing (R8.4). The tool SHALL NOT send memory over an unencrypted connection, and SHALL refuse a peer address that would do so.
5. The listener SHALL accept only peers that I paired with it. A request from an unpaired caller SHALL get a refusal and change nothing. For an SSH peer, whoever can log in as that user over SSH is trusted, as with any SSH command, and the peer's Gateway ID SHALL be pinned when it is added and checked on every connection.
6. The listener SHALL bind to loopback by default. It SHALL listen on another address only when I pass `--bind <address>`.
7. WHEN incoming data is damaged, has an unknown format version, or fails its checksum THEN the tool SHALL refuse it, name the peer, and change nothing.
8. The receiving instance's own write rules (allowed key prefixes, confidence floor, text length and instruction-like-content checks, and the redaction that Kiro Crew applies to knowledge imports) SHALL decide what is stored, and the tool SHALL list every row they refuse, with the receiver's own reason. A batch the receiver refuses entirely SHALL be reported row by row and SHALL NOT stop the rest of the sync. (Found during acceptance: `kirocrew memory import` exits 1 when it writes nothing, and the first build treated that as a failure and stopped the sync.) After a sync that changed memory, the tool SHALL run `kirocrew memory audit` and SHALL print any finding that names an item from this sync. (`kirocrew memory audit` scans a whole store and cannot check a payload before it is written.)
9. The tool SHALL treat incoming memory text as data and never run it.
10. WHEN I run `memory-sync peer remove <peer>` THEN that peer SHALL be refused from then on.

### R7. Instance-specific and project-specific memory

**User story:** As an operator, I want facts that are true for one machine to stay there, and project memory to behave when a project exists on only one machine.

Acceptance criteria:
1. WHEN I run `memory-sync exclude <identifier-or-pattern>` THEN the tool SHALL never push or pull matching items.
2. The exclude list SHALL live in a local file that is not synced.
3. The tool SHALL sync memory only. It SHALL NOT copy, create or look for project directories or repositories. A project that is missing on a peer SHALL NOT cause an error.
4. WHEN project memory (`project.*` facts, `projects.md`, or a lesson with `repo_scope`) refers to a project that is not on the peer THEN the tool SHALL still sync it unchanged. On the peer it stays stored and unused: Kiro Crew only adds a project-scoped lesson to a session whose active project is inside the matching path, and only adds project facts that share words with the session's first message. It becomes active when the project appears there.
5. WHEN an item mentions a host path under `/home/<user>` or `/Users/<user>`, or has a `repo_scope`, and I have not excluded it THEN the tool SHALL still sync it and SHALL list it in the `--dry-run` output as "may be machine-specific".

### R8. Setup and pairing

**User story:** As an operator, I want to pair two instances in a few minutes.

Acceptance criteria:
1. WHEN I run `memory-sync init` THEN the tool SHALL create the local config, read the Gateway ID (R6.1), and print it.
2. WHEN I run `memory-sync serve` on an instance THEN it SHALL start the listener and print its address and a one-time pairing code that expires in 10 minutes.
3. WHEN I run `memory-sync peer add <name> <address> --code <code>` on another instance THEN the tool SHALL pair the two instances, save the peer, and check that a read and a write work.
4. WHEN a peer's address or listener certificate changes unexpectedly THEN the tool SHALL refuse to sync and tell me to re-pair.
5. WHEN a newly paired instance has empty memory THEN the tool SHALL offer a first sync that pulls the peer's memory.
6. The tool SHALL keep pairing keys in a file readable only by its owner and SHALL NOT write secrets to the config file, to logs, or to anything it syncs.
7. WHEN I run `memory-sync peer add-ssh <name> <user@host> [--key <file>] [--remote-command <cmd>]` THEN the tool SHALL connect over SSH without asking for anything (batch mode), read the peer's Gateway ID, run one read and one write check, and save the peer. No listener, tunnel or pairing code SHALL be needed, and nothing SHALL keep running between syncs. An existing peer with the same Gateway ID SHALL be converted in place and keep its sync history. (Added at the owner's request: run syncs from a Kiro Crew schedule, without launchd or systemd.)

### R9. Automatic runs

**User story:** As an operator, I do not want to remember to sync.

Acceptance criteria:
1. WHEN I run `memory-sync schedule <interval>` THEN the tool SHALL print a ready-to-run `kirocrew cron add ... --command ...` line and a crontab line that run `memory-sync sync --all --yes` at that interval, and SHALL NOT install either by itself. Each line SHALL name the tool by its full path and set a short `PATH` that finds `kirocrew` and `openssl`, because a scheduled job starts with almost no `PATH`. It SHALL warn when a crontab line is over 1000 characters, which standard cron drops. (Found during acceptance: a full `PATH` of about 1000 characters made macOS cron skip the job with no message.)
2. WHEN a scheduled sync finds conflicts THEN it SHALL follow R4.3 and R4.6. WHEN a scheduled sync cannot reach a peer THEN it SHALL retry on the next run and SHALL NOT report an error for a peer that was down for less than 24 hours. WHEN a scheduled sync fails for any other reason THEN the tool SHALL exit non-zero, print the reason to stderr, and leave memory unchanged (R3.6).
3. WHEN two syncs run on one instance at once THEN the second SHALL exit with "sync already running" and change nothing.
4. WHEN a sync runs as a Kiro Crew scheduled job THEN the knowledge library SHALL be skipped with the plain reason that Kiro Crew gives a scheduled job no owner credential, and every other type SHALL sync. A sync run in a terminal SHALL sync the knowledge library too. (Kiro Crew refuses the owner credential with "make this request ... not from an agent's shell or a sandbox". That is its policy, and the tool does not work around it.)

### R10. Reports and logs

Acceptance criteria:
1. The tool SHALL keep a log of each sync (time, peer, counts, conflicts) on this instance.
2. Logs SHALL contain item identifiers and counts, and SHALL NOT contain item values.

### R11. Knowledge Library

**User story:** As an operator, I want the documents I put in the Knowledge Library on one instance to be searchable on the others, with the same citations.

Acceptance criteria:
1. WHEN I run a sync that includes `knowledge` THEN the tool SHALL add to the receiving instance every knowledge document it lacks, and SHALL update a document whose text changed on only one side (R3.3).
2. The tool SHALL identify a knowledge document by its origin and name, and SHALL detect a change by the document's content hash, which Kiro Crew already stores. The tool SHALL NOT identify a document by the local database row IDs, which differ per instance. A synced folder SHALL be one document: Kiro Crew's import drops the per-file folder state, so the receiver cannot tell a folder's files apart.
3. WHEN two instances hold the same document with different content hashes, and both changed since the last sync THEN the tool SHALL treat it as a conflict for the whole document (R4).
4. The receiving instance SHALL rebuild the search data of an added or updated document itself (its own embeddings, and its own keyword index). The tool SHALL NOT copy embeddings, because they depend on each instance's embedding model.
5. WHEN a document is added on the receiving instance THEN a search there SHALL return its passages with the same source name and document title that the sending instance shows.
6. The tool SHALL NOT write into `knowledge.db` directly. It SHALL add and update documents only through a way that Kiro Crew itself provides, so a running gateway keeps a consistent index. IF no such way exists for a document kind THEN the tool SHALL skip that kind, list the skipped documents in the sync summary, and change nothing for them.
7. A document that came from a synced folder, a local file path, or a web page SHALL arrive as a plain stored document. The receiving instance SHALL NOT start watching the sender's folder or path, SHALL NOT fetch the web link, and SHALL keep the original path or link only as text in the document's details. Reason: the path may not exist on the peer, and a folder watch there could remove the document when it finds the folder missing.
8. The tool SHALL NOT sync the source that Kiro Crew builds from the artifact library (`knowledge.auto_ingest_artifacts`). Each instance builds it from its own artifacts.
9. WHEN a sync would add more than 20 knowledge documents to an instance THEN the tool SHALL say, before it starts, how many documents it will add, and SHALL ask for confirmation unless I pass `--yes`. Reason: building the entity graph for each document calls a model on the receiving instance, which costs credits.
10. A deletion of a knowledge document SHALL sync only through `memory-sync forget`, as in R3.4. Removing a source in Kiro Crew is permanent and cascades to its chunks and entities, so a sync SHALL NOT remove a document only because it is missing on a peer.
11. WHEN the receiving instance has the Knowledge Library turned off or has no `knowledge.db`, or the gateway gives no owner credential (R9.4), THEN the tool SHALL skip `knowledge`, say so, and sync the other types.
12. Before it deletes a knowledge document, for an update or for `forget`, the tool SHALL save the old version as a private file, because `kirocrew memory backup` does not cover `knowledge.db`.

## Out of Scope

- **Any new Kiro Crew UI.** The tool is a command-line program. It adds no dashboard page, card, setting or chat control. It reports through its terminal output and its exit code. Reason: Kiro Crew's own code stays unchanged (see below), and a new dashboard page would need a change to Kiro Crew's own code.
- **Encryption at rest.** The tool does not encrypt the data it stores on disk (conflict log, sync state, pairing keys beyond R8.6). Reason: Kiro Crew's own `memory.db` and markdown files are stored unencrypted, so encrypting only the copies the tool keeps would protect nothing. Encryption in transit is in scope (R6.4).
- **Copying `knowledge.db` as a file or row by row.** `kirocrew restore` replaces the knowledge database whole (`kirocrew restore --list-components` says so), which would erase documents that exist only on the receiving instance. Direct row writes would bypass Kiro Crew's index. R11 syncs documents instead.
- **Knowledge embeddings, ingestion job records, and folder watch state.** Embeddings depend on each instance's embedding model (each chunk records the model signature it was made with). Job and watch state describe one machine's files.
- **Files that a knowledge document came from.** Only the document text in the library syncs, not the file on disk.
- **Credentials, vaults, `config.json`, MCP server settings, apps, skills, crons.** Reason: these differ per machine, and a wrong copy can break an instance or leak a secret.
- **Project directories and repositories.** Only memory about projects syncs (R7.3).
- **A central hub or relay.** Instances talk to each other directly. A peer that nobody can reach from outside needs another instance to start the sync.
- **Live, real-time sync.** A sync runs on demand or on a schedule.
- **Merging the text inside one item** (for example two edits of one fact). A conflict is settled for the whole item (R4). The one exception is the daily history file (R3.7).
- **Chat transcripts.** Only memory items are in scope.
- **Changing Kiro Crew's own code.** The tool uses only its CLI.

## Assumptions

Each assumption is marked with what checked it.

- `kirocrew memory import` works while the gateway runs, so a sync does not stop the gateway or end running chats. **Checked 2026-12-21 on `spoke`:** 50 imports while an export loop ran beside the live gateway, 0 failures, 50 of 50 rows landed. The tool never uses `kirocrew restore --force`.
- Kiro Crew provides a supported way to add a knowledge document from outside the dashboard. **Checked:** the gateway's `.knowledge` bundle routes (`GET /api/knowledge/export`, `POST /api/knowledge/import`, item and source delete), with an owner credential minted over the dashboard's owner-only Unix socket. A changed document replaced the old one cleanly on `spoke`'s live gateway.
- The knowledge library is small: 2 sources, 3 documents and 11 chunks on `spoke` (`kirocrew knowledge stats`, 2026-12-21). The Mac held the same 3 documents after the first sync.
- Each instance can run the `kirocrew memory export`, `import`, `backup`, `audit` and `forget` commands.
- The initiator can reach the peer over SSH (the setup in use: the Mac runs `ssh user@peer.example` with the passphrase-less dashboard key `~/.ssh/peer_key`), or reach its listener directly, over a VPN or through an SSH tunnel.
- An instance that runs a listener has the `openssl` command, because Python's standard library cannot create certificates. **Checked** on `spoke` (OpenSSL 3.5.5) and on the Mac.
- The tool is written in Python 3.11 or newer, using only the standard library (this host runs 3.14), and lives in `/home/user/workplace/memory-sync`.
