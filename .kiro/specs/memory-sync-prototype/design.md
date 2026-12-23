# Design: Memory Sync Between Kiro Crew Instances

_Archived spec for the retired prototype; see the note in `requirements.md`._

## 1. Overview

`memory-sync` is a stdlib-only Python program (3.11 or newer; `spoke` runs 3.14, the Mac 3.12) that runs on each Kiro Crew instance. One instance runs `memory-sync sync <peer>`. It reaches the peer in one of two ways, compares memory with a three-way merge, asks me about conflicts, and applies the result on both sides:

- **SSH (in use):** the initiator starts `memory-sync serve --stdio` on the peer through `ssh` for the length of one sync (section 8.6). Nothing keeps running between syncs, so a Kiro Crew scheduled job on the initiator is the whole setup. The Mac runs this hourly against `spoke`.
- **TLS listener:** the peer runs `memory-sync serve`, and the initiator connects over mutually pinned TLS (sections 8.1 to 8.4). This was built first and passed acceptance, but it needs a long-running listener and, for a loopback listener, a tunnel.

The tool never touches Kiro Crew's databases itself. It reads and writes memory only through paths Kiro Crew already provides (section 2). It adds nothing to Kiro Crew.

```
 initiator                                         listener (peer)
 ┌───────────────────────────┐   TLS, both certs   ┌───────────────────────────┐
 │ cli ─ sync engine         │   pinned            │ server ─ sync handlers    │
 │      │  plan / merge      │ ◄────────────────►  │      │                    │
 │   adapters                │   JSON over HTTP/1.1│   adapters (same code)    │
 │   facts/episodes/markdown │                     │                           │
 │   knowledge               │                     │                           │
 └──────┬────────────────────┘                     └──────┬────────────────────┘
        │ kirocrew CLI, files, owner Unix socket          │ same
   local Kiro Crew data home                          local Kiro Crew data home
```

The same adapter code runs on both sides. The initiator asks the peer's listener to run the peer's adapters. The listener never calls back to the initiator (R1.2).

## 2. What Kiro Crew gives us (checked on this instance, Kiro Crew 0.16.1)

| Fact | Evidence | Effect on the design |
|---|---|---|
| `kirocrew memory export` lists live semantic rows (key, value_json, confidence, source, created_at, updated_at) and episodes (id, conversation_id, text, tags, importance, created_at). Deleted rows are not exported. | Ran it: 1168 semantic rows, 0 with `is_deleted`; `memory stats` says 27 deleted. | Read path for facts, lessons, episodes. A deletion cannot be read from an export, so deletions need the tombstones in section 6.4. |
| `kirocrew memory import` writes semantic rows through `set_semantic` and episodes through `write_episodic`. It opens the store in the CLI process, not through the gateway. | `cli_commands_memory.py` (`store.import_memory`), `vector_memory_runtime/bulk_ingest.py`. | Write path for facts, lessons, episodes. It works without stopping the gateway. The gateway's background sweep builds the embeddings later (the command prints this itself). |
| `set_semantic` stamps `updated_at` with the import time. `write_episodic` creates a new `id` and skips text the store already holds. | Same files. | Timestamps and episode IDs cannot be used to detect change or identity. The tool uses content hashes (section 4). |
| Semantic import skips a row whose key has a disallowed prefix, whose confidence is under the store's threshold, or whose value is empty. Episodic import skips text outside its length bounds or with instruction-like content. | `_import_skip_hint`. | The receiver's own rules act as the write-time safety gate. The tool reports every skipped row (R6.8 as amended). |
| Import into a private V2 store (for example `member-*` stores) is refused, because it would drop the scope, surface, crew, session and derivation facets. | `_refuse_v2_import_destination`. | Private V2 stores are skipped and listed. Only the default store and named V1 stores sync. |
| The markdown layer is `workspace/memory/preferences.md`, `projects.md`, `history/<date>.md`. Export with `--include-markdown` carries it; there is no CLI import. | `memory export --help`; `memory show` source. | Markdown is read straight from the files (the same bytes the export would carry, without a subprocess) and written as files, atomically. |
| `kirocrew memory backup` snapshots the stores. `kirocrew memory forget` deletes a key through the gateway's owner-gated route and needs a terminal. | `--help`; `_memory_forget`. | R3.5 backup works as written. Deletions need an interactive terminal on the instance where they run. |
| The gateway has `GET /api/knowledge/export` and `POST /api/knowledge/import` for `.knowledge` bundles, plus `DELETE /api/knowledge/items/{id}` and `DELETE /api/knowledge/sources/{id}`. Both bundle routes require the owner. Import maps sources by `uri`, keeps item IDs, inserts with `INSERT OR IGNORE`, restores folder sources as `pending_confirmation` (never scanned), refuses account-bound sources, redacts text, and rebuilds the entity graph. | `dashboard/routes`, `knowledge_bundles.py`, `store_parts/bundle_transfer.py`. | The supported write path for knowledge (R11.6). |
| The owner credential for those routes is minted over the dashboard's owner-only Unix socket (`/api/token/local`). Kiro Crew refuses it to a sandboxed process, including a Kiro Crew scheduled job ("could not verify this process as the local owner"). | `memory_forget_client.py`; the owner's spike run on `spoke`; the Mac's first scheduled run. | `gateway_helper.py` mints it under Kiro Crew's own Python (section 7.2). Scheduled jobs skip knowledge (R9.4). |
| `kirocrew memory import` exits 1 when it writes no row, with "Skipped N" in its output. Each refused row is named on stderr with `-v` ("Semantic write rejected for 'KEY': REASON"). A key Kiro Crew holds as deleted is not brought back: the incoming value becomes a review proposal ("Conflicting update saved for review (proposal N); current fact retained", `vector_memory_semantic_write.py`). | Live runs on the Mac; a throwaway home. | Exit 1 with "Skipped N" is per-row refusal, not failure. The refusal reason comes from stderr. The review-proposal answer is "held back" (section 5.1 step 9). |
| Kiro Crew semantic keys must match `^[a-z][a-z0-9_.]*[a-z0-9]$`, at most 100 characters. | `vector_memory_runtime/semantic.py`; a real import refused `pref.x@srv`. | The keep-both key is `<key>.from_<peer>` (section 6.1). |
| `KIROCREW_HOME` moves the whole data home. | `config/loader.py`. | Tests run two throwaway instances side by side. |
| `~/.kiro/crew/gateway_id` is a 32-hex string, mode 600, created 2026-10-25 on this install. | `stat`, `head`. | Instance ID (R6.1). |

## 3. Components

| Module (under `/home/user/workplace/memory-sync/memory_sync/`) | Job |
|---|---|
As built:

| Module (under `/home/user/workplace/memory-sync/memory_sync/`) | Job |
|---|---|
| `cli.py` | Parse commands, print summaries, return exit codes (section 9). Picks the transport per peer (`remote_for`). |
| `paths.py` | Resolve the Kiro Crew data home (`KIROCREW_HOME` or `~/.kiro/crew`), the Gateway ID, the workspace memory directory, the named stores, and the tool's own state directory. |
| `kirocrew.py` | The only module that runs `kirocrew` as a subprocess: `export`, `import`, `backup`, `forget`, `audit`, `create-store`. Passes arguments as a list, never through a shell. Reads each refused row's reason from `-v` stderr. |
| `adapters/memory.py` | Facts, lessons and episodes: snapshot from `memory export`, apply through `memory import`, then re-read to confirm what landed. |
| `adapters/markdown.py`, `history.py` | The markdown layer, and the daily-history merge (section 5.3). |
| `adapters/knowledge.py` | Knowledge documents through the gateway's bundle routes (section 7). |
| `gateway.py`, `gateway_helper.py` | Reach the gateway's owner-gated routes; the helper runs under Kiro Crew's Python (section 7.2). |
| `endpoint.py` | `LocalEndpoint`: the operations one instance offers a sync (hello, manifest, fetch, backup, apply, commit, create_store, add_tombstones), shared by every transport. |
| `identity.py` | Identifiers, canonical hashes, valid-key rules, keep-both key (section 4). |
| `engine.py` | Three-way classification, held-back filter, plan, conflicts, apply, baseline commit. |
| `conflicts.py` | Pending conflicts, decisions, the log of versions not chosen. |
| `prompts.py`, `textutil.py` | The conflict prompt (section 6.1); stripping terminal control characters from peer text. |
| `transport/ssh.py` | `SshEndpoint` and `serve --stdio` (section 8.6). |
| `transport/tlsutil.py`, `server.py`, `client.py`, `pairing.py` | The TLS listener path (sections 8.1 to 8.4). `server.dispatch` is shared with `serve --stdio`. |
| `state.py` | Config, peers, baselines, tombstones, held-back items, pending conflicts, lock file. All writes are atomic (write a temp file in the same directory, `fsync`, `rename`). |
| `log.py` | `sync.log`: one JSON line per sync, identifiers and counts only. |

No third-party package is used. Reason: this runs on a Mac and Linux hosts, one of them memory-tight, and the existing Kiro Crew skills record that `pytest` and package installs are not available everywhere. Tests use `unittest` from the standard library.

## 4. Items, identifiers and hashes

Identifier form: `<type>:<id>`, with `store/<name>/` in front for a named store. The hash is `sha256` of the canonical JSON (sorted keys, no spaces, UTF-8) of the fields listed, so two instances compute the same hash for the same content.

| Type | Identifier | Hashed fields | Notes |
|---|---|---|---|
| `facts` | `facts:<key>` | parsed `value_json` | `confidence`, `source`, times and `embedding` are left out: they differ per instance and would cause false conflicts. The sender's `confidence` and `source` ride along and are used on import. |
| `lessons` | `lessons:<key>` (`lesson.<12 hex>`) | parsed `value_json` (`rule`, `category`, `negative`, `repo_scope`) | The key is the first 12 hex characters of the MD5 of the rule, or of the rule plus a NUL byte plus the `repo_scope` when the lesson is scoped (`_lesson_key` in `vector_memory.py`, read this session). A rule edit or a scope change makes a new key (R2.5), so a conflict can only be on `category` or `negative`. `lesson.*` is one of the four built-in key prefixes (`pref.*`, `project.*`, `user.*`, `lesson.*`), so import accepts it. |
| `episodes` | `episodes:<sha256 of normalized text>` | the same text hash | Import creates a new `id` and skips text already held, so the UUID cannot identify an episode. Text is normalized by trimming and collapsing line endings. Tags and importance are not compared. An episode never conflicts. |
| `markdown` | `md:preferences.md`, `md:projects.md`, `md:history/<date>.md` | file text with line endings normalized to `\n` and trailing whitespace trimmed | History files use the merge in section 5.3. |
| `knowledge` | `kb:agent/<slug>` or `kb:uri/<source uri>` | `agent_item_state.content_hash` for an agent document; the source's `properties.content_hash` when present, else a digest of the chunk texts in order | Section 7. |

A facts key and a lessons key live in the same table, so the adapter splits the export by the `lesson.` prefix.

## 5. Sync algorithm

### 5.1 Steps

1. **Lock.** Take an exclusive `flock` on `<state>/sync.lock` without waiting. If it is held, print "sync already running" and exit 2 (R9.3).
2. **Hello.** `GET /v1/hello` returns the peer's Gateway ID, tool version, protocol version, supported types and baseline digest for this pair. Refuse when the Gateway IDs are equal (R6.2), the protocol version differs, or the peer's certificate does not match the pin.
3. **Manifests.** Build the local manifest (identifier to hash, plus change time and instance for display) and ask for the peer's (`POST /v1/manifest`). Drop identifiers matching the exclude list (R7). A manifest holds no values, so it stays small (about 2,100 entries here).
4. **Plan.** Classify every identifier (section 5.2). Print the plan with `--dry-run` and stop (R5.1).
5. **Confirm.** If there is no baseline and the plan changes more than 100 items, or it adds more than 20 knowledge documents, ask unless `--yes` (R5.2, R11.9).
6. **Conflicts.** Resolve them (section 6) or park them as pending.
7. **Backup.** Run `kirocrew memory backup` locally. Ask the peer to do the same with `POST /v1/backup`. Both backups run before either side writes, and only for a side that will change. If either fails, stop with nothing changed (R3.5).
8. **Apply.** Fetch values for the items to pull (`POST /v1/fetch`) and apply them locally through the adapters. Send the items to push with `POST /v1/apply`; the listener applies them through the same adapters. Order: markdown, facts and lessons, episodes, knowledge.
9. **Verify.** Re-read the manifest on each side. An item that did not land is kept out of the baseline. It is reported as "refused" with the receiver's reason, or as "held back" when the receiver keeps that key deleted and saved the copy for review. A held-back item is recorded in `held.json` with the hash that was sent. Before step 4 of later syncs, the engine drops it from the plan while the sender's hash is unchanged, so Kiro Crew is not asked again (R3.8).
10. **Commit.** Write the new baseline on both sides (`POST /v1/commit`): the hash of every item both sides now agree on. Append to the log. Release the lock.

### 5.2 Classification (three-way)

Let `L` be the local hash, `R` the peer's hash, and `B` the baseline hash from the last successful sync with this peer (absent if never synced or the baseline digests differ).

| Case | Action |
|---|---|
| `L == R` | Nothing. Record as agreed. |
| present on one side only, no tombstone | Add to the other side. If `B` exists, the other side lost it since the last sync. It is re-added and listed as "missing here since the last sync" (R3.4: a sync never deletes). |
| `L != R` and `B == L` | The peer changed it. Pull. |
| `L != R` and `B == R` | This instance changed it. Push. |
| `L != R` and `B` absent or equal to neither | Conflict. |
| tombstoned identifier | Never added or updated in either direction (section 6.4). |

If the two sides' baseline digests differ (one side crashed between steps 8 and 10), both treat the baseline as absent. Equal items stay equal and different items become conflicts, so the failure is safe and asks me.

### 5.3 Daily history files

`history/<date>.md` is append-only. The engine splits each file into entries at lines that start with `#### `, takes the first line as the entry's heading, and keeps the text before the first heading as the file header. It builds the union of entries (an entry is a duplicate when its heading and body hash match) and writes the result to both sides. This never produces a conflict (R3.7).

The headings are not one format. This instance's 45 history files hold `#### HH:MM PST` (145 headings), `PDT` (80) and `UTC` (77) in the same files, and the writer also produces titled headings such as `#### 10:00 deploy chat`. So the merge does not sort by the clock text. It converts each heading that has `HH:MM` and a known zone (`PST`, `PDT`, `UTC`) to a UTC instant using the date in the file name, and orders entries by that instant. A heading it cannot convert keeps its position right after the entry before it on its own side. Nothing is dropped or rewritten, and each entry's text stays byte for byte as written.

### 5.4 Atomicity and rerun

The tool cannot make the Kiro Crew CLI import transactional. The guarantees are:

- Each item is old or new, never half written. A semantic or episodic row goes through Kiro Crew's own writer. A markdown file is written to a temp file and renamed. A knowledge document is one import call.
- Every apply is idempotent (keys overwrite, episodes dedupe by text, markdown renames, knowledge `INSERT OR IGNORE`).
- The baseline is written only in step 10. A sync that stops early leaves the baseline untouched, so the next run re-plans from real state and finishes the work.
- The backup from step 7 is the undo for a change I do not want.

This is weaker than "all or nothing". The requirements are amended to say so (R3.6).

## 6. Conflicts

### 6.1 Prompt

In a terminal, for each conflict the tool prints `Conflict N of M: <identifier>`, each instance by name with its change time shortened to the minute, then what differs. The diff is word level (`difflib.SequenceMatcher` over whitespace-split words). Text only on this instance is shown `[-like this-]` and text only on the peer `{+like this+}`, red and green when stdout is a terminal and `NO_COLOR` is unset. It wraps to the terminal width with a four-space indent, and shared stretches longer than 17 words keep 8 words on each side of a difference around a `…`. The choices follow, one per line with their meaning, and `f` prints both versions in full and asks again (`--full` shows them up front). The change time is informational only. This replaced a first prompt that printed both values whole, cut at 400 characters; the owner rated that "readability 5/100". Choices: `l` keep this instance's, `p` keep the peer's, `b` keep both, `s` skip. `b` saves the peer's version as `<key>.from_<peer>` for facts, and pushes this instance's version to the peer under the original key, so both instances end with both versions. Kiro Crew keys allow only `a-z`, `0-9`, `_` and `.` (a real import refused `pref.x@srv`, found by the integration test), so the peer name is lower-cased and cleaned to those characters. `b` is not offered for lessons (the key must stay `lesson.<12 hex>`), markdown files or knowledge documents, which have no second slot.

### 6.2 Without a terminal, or on skip

The conflict goes to `<state>/conflicts/pending.json` with both versions' hashes and values. Both sides keep their copy. The run continues with everything else and exits 2 (R4.3, R4.6).

### 6.3 Resolve and restore

`memory-sync conflicts` lists pending conflicts. `conflicts resolve` asks as in 6.1 and records the decision. The decision is applied at the next sync: the chosen version is treated as a change on its side, so the three-way rule pushes it. The version not chosen goes to `<state>/conflicts/log.jsonl`, once, and only after the chosen version landed. During acceptance, two stopped runs and one finished run had logged the same 32 versions three times. The sync prints `memory-sync conflicts restore <id>` for each version it saves, and `conflicts log` lists them all. `conflicts restore <id>` writes the logged version back locally and the next sync pushes it (R4.5). `--prefer newest|local|peer` resolves every conflict in that run without asking and logs the others (R4.7). `newest` compares the exported change times and, when they are equal or missing, falls back to `peer`.

### 6.4 Deletions (tombstones)

An export does not list deleted rows, so a deletion looks like a missing item. To keep a deleted item from coming back at the next sync:

1. `memory-sync forget <identifier>` runs only in a terminal. It shows the item, then runs `kirocrew memory forget <key>` (which asks me to retype the key; Kiro Crew requires this) or the knowledge delete route, and on success writes `{identifier, hash, at, instance}` to `<state>/tombstones.json`.
2. At sync, tombstones are exchanged in `hello`. The initiator never adds or updates a tombstoned identifier on either side.
3. When a sync runs in a terminal and the peer holds a tombstone for an item this instance still has, the tool applies each one through the same owner-gated forget command, which asks me to retype the key. The peer cannot do this inside a sync, because the gateway's forget route needs an owner at a terminal. And a peer that never starts a sync (a listener, or `spoke` reached over SSH) would wait forever. So `memory-sync deletions` lists the adopted tombstones whose items are still present, and `memory-sync deletions apply` deletes them in a terminal, one confirmation each. `serve`, `status` and the initiator's sync summary point to it. Acceptance ran `forget` on `spoke`, and the Mac's next terminal sync deleted the item there.
4. `exclude` is separate from forget: an excluded item is left alone on every side.

## 7. Knowledge Library

### 7.1 Unit and identity

The unit is a document, which is one source row for an upload, web page or research file, or one `agent_item_state` slug under the `agent://` aggregate. Identifier `kb:<origin>/<name>`:

| Document kind | Origin | Name | Change test |
|---|---|---|---|
| Agent "Auto-added" | `agent` | the `slug` | `agent_item_state.content_hash` |
| Upload, web page, research file, synced folder | `uri` | the source `uri` | `sources.properties.content_hash` when present, else a digest of the chunk texts |
| Artifact aggregate (`artifact://`) | none | none | Not synced (R11.8). |

A synced folder is one document, not one per file. The first draft of this design split a folder into one document per file. Reading `bundle_ownership.py` showed why that cannot work: Kiro Crew's import drops the `folder_file_state` rows, so the receiving instance cannot tell a folder's files apart and would see a different set of documents than the sender. The whole source is the only unit both sides see alike. The cost is that adding one file to a big folder resends that folder's document. The chunk digest uses the chunk text only, because the import does not carry an item's own `content_hash` column.

A local file path is machine-specific. The same file added on two machines has two `uri` values and syncs as two documents. `kirocrew knowledge dedup` and the search-time near-duplicate collapse already handle that; the tool does not try to match them.

### 7.2 Read and write

- **Read:** `GET /api/knowledge/export` returns the full bundle (items, entities, relations, sources, source_locations, mentions, and the per-document state rows). The tool groups the bundle by document and computes the manifest from it. It drops each item's `embedding` and `embedding_sig` before sending, so the receiver builds its own (R11.4).
- **Write:** the tool builds a bundle containing only the documents to add or update, plus their entities, relations, mentions and state rows, and sends it to `POST /api/knowledge/import`. Kiro Crew maps sources by `uri`, keeps item IDs, redacts text, rebuilds the graph, and restores folder sources as `pending_confirmation`, so the receiver never starts scanning the sender's folder (R11.7). The bundle is handed to the local gateway only. The tool never writes `knowledge.db`.
- **Update:** the import code withholds the items of a document that "this store already holds under the same key" (`bundle_ownership.py`), and inserts with `INSERT OR IGNORE`. So importing a changed version on top of the old one does nothing. An update is therefore delete first, then import: the tool deletes the old document's items with `DELETE /api/knowledge/items/{id}` (owner-gated, same credential), then imports the new bundle. A failure between the two leaves the document missing on that instance; the baseline is not committed, so the next sync sees it as absent and adds it again, and the old version is kept as a private file. `kirocrew memory backups` lists only `memory.<time>.db` files, so the step 7 backup does not cover `knowledge.db`. Before it deletes a document, whether for an update or for `forget`, the tool therefore writes the old version (items, entities, source) to `<state>/kb-replaced/<time>-<id>.json`, mode 600.
- **Which state rows travel:** the import restores only `agent_item_state` rows. It deliberately drops `folder_file_state` and `artifact_item_state`, because the folder scan and the artifact reconcile delete by absence and would remove the arriving documents. A synced-folder document therefore arrives as a plain stored document with no owner, which is what R11.7 asks for.
- **Credential:** memory-sync does not run under Kiro Crew's Python, so it cannot import Kiro Crew's socket client. `memory_sync/gateway.py` runs `memory_sync/gateway_helper.py` with the Python that sits next to the `kirocrew` script (override: `MEMORY_SYNC_GATEWAY_PYTHON`). The helper mints the two-minute owner credential with Kiro Crew's own `memory_forget_client`, sends the requests it was given over the owner-only Unix socket, and prints only the answers. The credential never leaves the helper process and is never printed, logged or stored. The listener does the same for its own gateway. If a Kiro Crew release moves the helper's imports, the helper answers "unsupported Kiro Crew version" and `knowledge` is skipped with that reason (R11.6). The helper depends on two private names (`_gateway`, `mint_credential`); the spike that proved this path is `spikes/knowledge_credential_spike.py`.
- **Skips:** `knowledge` is skipped with a one-line reason, and the other types sync, in four cases: the gateway is down, the instance has no `knowledge.db`, the routes answer 404, or Kiro Crew refuses the owner credential to a sandboxed process (R11.11, R11.6, R9.4). The last case is a Kiro Crew scheduled job. The Mac's hourly job hits it on every run, so knowledge syncs only on terminal runs.

### 7.3 Cost

Import rebuilds the entity graph, which calls a model on the receiver. The plan therefore prints the document count first, and asks above 20 (R11.9). This instance holds 2 sources, 3 documents and 11 chunks (`kirocrew knowledge stats`), so today's first sync is far below the limit.

## 8. Transport and security

### 8.1 Identity and certificates

- Instance ID is the Gateway ID read from `~/.kiro/crew/gateway_id` (or `$KIROCREW_HOME/gateway_id`). The tool never writes it (R6.1).
- `memory-sync init` makes, with the `openssl` binary (checked: 3.5.5 here), a P-256 key and a 10-year self-signed certificate whose common name is the Gateway ID. The key file is mode 600 in `<config>/tls/`. Python's standard library cannot create certificates, which is why `openssl` is a stated prerequisite; `init` fails with a clear message if it is missing.
- A peer is trusted by the SHA-256 fingerprint of its certificate, stored at pairing. There is no CA and no host name check.

### 8.2 Pairing

1. On the listener, `memory-sync serve` prints `address`, and a pairing code `<secret>.<fingerprint>`: 128 random bits for the secret in base32, then the first 32 hex characters of the listener certificate's fingerprint. It is valid for 10 minutes and for one pairing (R8.2).
2. On the other instance, `memory-sync peer add <name> <address> --code <code>` connects with TLS and compares the presented certificate's fingerprint to the one in the code. A mismatch aborts, which defeats a man in the middle.
3. The client sends its Gateway ID, its certificate and `HMAC-SHA256(secret, client certificate fingerprint || nonce)`. The listener checks the HMAC in constant time, checks that the Gateway ID differs from its own, stores `{name, gateway id, fingerprint, first seen}` in `peers.json`, closes the pairing window and returns its Gateway ID.
4. Both sides now know each other's fingerprint. The client runs one read and one write check (R8.3).

### 8.3 Normal requests

The listener's `ssl` context uses `CERT_REQUIRED` with every paired peer's certificate loaded as a trust anchor, TLS 1.2 as the minimum, and an explicit fingerprint check on the peer certificate after the handshake. A client without a paired certificate can reach only `/v1/pair`, and only during an open pairing window. Everything else answers 403 and changes nothing (R6.5). The client pins the listener the same way (R8.4: a changed certificate stops the sync and says to re-pair).

The listener binds `127.0.0.1` by default and a given address with `--bind` (R6.6). To reach a loopback listener from another machine, I use my own SSH tunnel (`ssh -L`), which adds its own encryption below TLS (R6.4 allows either; the tool always uses TLS).

`peer remove <name>` deletes the pin and the peer's certificate from the trust set; a running listener reloads the set on every handshake, so the removal is immediate (R6.10).

### 8.4 Protocol

HTTP/1.1 and JSON over TLS. Request body limit 64 MiB; 30 second socket timeout; requests handled one at a time per connection and serialized by a listener-wide lock, so two initiators cannot interleave writes.

| Route | Purpose |
|---|---|
| `GET /v1/hello` | Gateway ID, versions, supported types, baseline digest, tombstones. |
| `POST /v1/pair` | Pairing (open window only). |
| `POST /v1/manifest` | Identifier-to-hash listing for the requested types. |
| `POST /v1/fetch` | Values for a list of identifiers, in batches of 200. |
| `POST /v1/backup` | Run `kirocrew memory backup` on the listener's instance. |
| `POST /v1/apply` | Apply a batch of changes through the adapters. The listener refuses an item that is excluded or tombstoned there, or whose value does not match its identifier. Returns a per-item result. |
| `POST /v1/create_store`, `POST /v1/add_tombstones` | Create a declared store's directory; adopt the peer's deletion records. |
| `POST /v1/commit` | Write the baseline for this peer and append the log line. |

Every request and response carries `format_version: 1` and a SHA-256 over the body (`X-Body-Sha256`). A body that fails the checksum, is not valid JSON, or has an unknown version is refused, names the peer, and changes nothing (R6.7). Incoming text is only parsed and written as data, never evaluated or run (R6.9). Before any import, the tool validates the shape (types, key prefix, size limits) and rejects an item outside them.

### 8.5 Secrets

Pairing keys, private key and peer pins live in `<config>/` with mode 600 (directories 700), written atomically. No secret goes in `config.json` of the tool, in the log, or in anything that is synced (R8.6, R10.2). The log holds identifiers and counts only. An SSH peer's record holds the path of its key file, never the key.

### 8.6 SSH transport

Added after acceptance at the owner's request: run syncs from a Kiro Crew schedule, with nothing kept running and no launchd or systemd.

- **Add:** `memory-sync peer add-ssh NAME USER@HOST [--key FILE] [--remote-command CMD]` starts the peer, reads its Gateway ID from `hello`, makes one write (`add_tombstones([])`), and saves `{name, gateway_id, ssh_target, ssh_key, remote_command}`. A peer already saved under the same Gateway ID is converted in place, so its baseline and history stay. The default remote command is `~/memory-sync-venv/bin/memory-sync serve --stdio`.
- **Run:** each sync starts `ssh -T -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 [-o IdentitiesOnly=yes -i KEY] USER@HOST REMOTE_COMMAND`. `BatchMode` makes a missing key or an unknown host key fail at once instead of prompting. A scheduled job has no SSH agent, so the key must have no passphrase. The Mac uses the dashboard key `~/.ssh/peer_key`.
- **Protocol:** one JSON object per line. The initiator sends `{"route", "body", "from": <its Gateway ID>, "name"}`, and the peer answers `{"status", "body"}`. `body` carries `format_version: 1`. The routes and their checks are the listener's, through the shared `server.dispatch`. stdout carries only protocol lines. The ssh process's stderr goes to a temporary file, and its tail is shown when the session ends early.
- **Trust:** SSH does encryption and login. Whoever can log in as that user is trusted, as with any SSH command. The peer records a caller's Gateway ID on first contact. The initiator pins the peer's Gateway ID and refuses a different one ("a different Kiro Crew instance").
- **Acceptance:** `peer add-ssh spoke user@peer.example --key ~/.ssh/peer_key` converted the paired peer. A terminal sync brought over the changes since the last run. A Kiro Crew job (`kirocrew cron add ... --every 3600 --command ...`, id `<job id>`) then ran hourly with "already in sync". A target without the user name logged in as the owner's own user and failed with "no such file", so the README example names the user.

## 9. CLI, files and exit codes

State directory (per Gateway ID, so two instances on one machine for tests do not collide):

```
$MEMORY_SYNC_HOME/<gateway-id>/   default: ~/.config/memory-sync/<gateway-id>/
  config.json        listener address, bind, peers' display names
  tls/key.pem  tls/cert.pem            mode 600
  peers.json         name, gateway id, pinned fingerprint
  exclude.txt        one glob per line (not synced)
  tombstones.json
  held.json          per peer: items held back, with the hash sent and Kiro Crew's reason
  baselines/<peer gateway id>.json
  conflicts/pending.json  conflicts/log.jsonl
  kb-replaced/       old knowledge documents saved before a replace or forget, mode 600
  tmp/               import files, removed after each import
  sync.log           one JSON line per sync, no values
  sync.lock
```

| Command | Behavior |
|---|---|
| `memory-sync init` | Create directories and certificate, print Gateway ID (R8.1). |
| `memory-sync serve [--bind ADDR] [--port N]` | Run the listener; print the pairing code and any waiting deletions (R8.2). |
| `memory-sync serve --stdio` | Answer one sync on stdin and stdout; what an SSH peer runs (section 8.6). |
| `memory-sync peer add NAME ADDRESS --code CODE` | Pair with a listener (R8.3). |
| `memory-sync peer add-ssh NAME USER@HOST [--key FILE] [--remote-command CMD]` | Add or convert an SSH peer (R8.7). |
| `memory-sync peer list`, `peer remove NAME` | List (with how each peer is reached), remove. |
| `memory-sync sync PEER [--only T] [--store S] [--create-stores] [--dry-run] [--list-all] [--yes] [--prefer newest\|local\|peer] [--full]` and `sync --all` | Sections 5 and 6. |
| `memory-sync status` | Last sync, peers, differing item counts, pending conflicts, held-back items, waiting deletions (R5.3). |
| `memory-sync conflicts [resolve \| log \| restore ID]` | Section 6.3. |
| `memory-sync exclude PATTERN`, `exclude --list` | R7.1, R7.2. |
| `memory-sync forget IDENTIFIER` | Section 6.4. |
| `memory-sync deletions [apply]` | List, or confirm in a terminal, deletions other instances made (section 6.4). |
| `memory-sync schedule INTERVAL` | Print a `kirocrew cron add ... --command ...` line and a crontab line that run `memory-sync sync --all --yes` with the tool's full path and a short `PATH`; install nothing (R9.1). |

Exit codes: 0 done and in sync, 1 error (nothing changed unless the output says a partial apply happened), 2 pending conflicts or another sync running, 3 a peer could not be reached (`--all` continues with the others and exits 3 only if every peer failed; a single peer down for under 24 hours exits 0 for `--yes` runs, R9.2). "Another sync running" prints its own message so cron can tell it from conflicts.

`--dry-run` flags items whose value contains `/home/<user>` or `/Users/<user>`, and lessons with a `repo_scope`, as "may be machine-specific" (R7.5). Items matching the exclude list are left out of both manifests (R7.1).

## 10. Error handling

| Failure | Result |
|---|---|
| Peer unreachable, TLS or pin failure | Stop for that peer before any write. Name the cause. |
| Backup fails on either side | Stop, change nothing (R3.5). |
| `kirocrew memory import` exits non-zero without "Skipped N" | A real failure: stop applying that type, report which items were applied (the tool re-reads the manifest), leave the baseline untouched. |
| `kirocrew memory import` exits 1 with "Skipped N" (it wrote no row) | Not a failure: every row was refused by the receiver's rules. Each is reported, and the sync goes on (R6.8). |
| Receiver skips a row | Reported as "refused" with Kiro Crew's own reason from `-v` stderr, or as "held back" for a key it keeps deleted (R3.8); not added to the baseline. |
| SSH cannot connect, or the remote command is missing | The session ends; the tail of ssh's stderr is shown (for example "Connection refused", or "no such file" when the target lacks the user name). A scheduled run treats it as an unreachable peer (R9.2). |
| SSH peer answers with another Gateway ID | Stop: "a different Kiro Crew instance". Re-add the peer if it was reinstalled. |
| Kiro Crew scheduled job, knowledge routes | Owner credential refused to the sandboxed job; knowledge skipped with that reason, the rest syncs (R9.4). |
| A crontab line over 1000 characters | `schedule` warns. (A full `PATH` made macOS cron drop the job with no message during acceptance.) |
| Gateway is down | Facts, lessons and episodes still sync (the CLI opens the database directly); markdown syncs; knowledge and forget are skipped with a reason. |
| Episode export reaches the 10,000-row limit the export command applies | Stop with an error that names the limit. A silent short list would look like deletions. |
| `kirocrew memory export` prints `warning: exported 1000 of 4576 events; 3576 omitted` on stderr (seen on host `spoke`) | Not an error. The tool ignores the `events` list entirely. It still fails on the same kind of warning for `semantic` or `episodic`, because those hold items. It also counts matches only in `semantic` and `episodic`, never in `events`, which echo every key written (the spike's `grep -c` printed 4 for 2 rows because 2 audit events named the same keys). |
| Peer's `format_version` or tool version is newer | Refuse and say which side to upgrade. |
| Two initiators at once | The listener-wide lock makes the second wait up to 30 seconds, then answer 503. |
| Disk full or write fails during markdown write | The temp file is removed, the original is untouched. |

## 11. Unverified items and how they were closed

All of these are closed. Task 7.3 (50 imports beside the live gateway on `spoke`, 0 failures) closed the import-while-writing item. Task 8.5 (a changed agent document and a changed upload each replaced cleanly on `spoke`'s live gateway) closed the knowledge-update item. It also showed that `kirocrew memory backups` lists only memory databases, so the tool saves old documents itself. The rows below keep the original reasoning.

| Item | Why it is unverified | Task | Fallback if it fails |
|---|---|---|---|
| The exact way to obtain an owner credential for `/api/knowledge/*` | **Closed 2026-12-21.** The spike (`spikes/knowledge_credential_spike.py`, run by the owner on host `spoke`) minted a credential and got HTTP 200 from `GET /api/knowledge/stats` and `GET /api/knowledge/export`. The export held 11 items, 137 entities, 116 relations, 2 sources, 2 `agent_item_state` rows. | Task 8.1 turns the spike into `gateway.py` and keeps the spike as a regression check. | If a later Kiro Crew release changes the mint route, `knowledge` is skipped (R11.6) and the other types ship. |
| `kirocrew memory import` is safe while the gateway writes to the same database | **Half closed 2026-12-21.** On host `spoke` with the gateway running, `kirocrew memory import` of one fact and one lesson answered `Semantic: 2, Skipped: 0`, both rows appeared in `kirocrew memory export`, and `kirocrew memory forget` removed both. Not yet tested: import while the gateway is writing at the same moment. | Task 7.3: run it against two throwaway homes (`KIROCREW_HOME`) with a gateway started in each, while a loop writes through the gateway. | Run the facts, lessons and episodes apply through `POST /api/memory/import` (owner-gated, same credential as knowledge) instead. |
| Lesson rows (`lesson.*`) pass the import prefix gate and keep `category`, `negative`, `repo_scope` | Closed by reading the code: `lesson.*` is a built-in prefix, and import stores the whole `value_json` unchanged. A live check is in the import spike (command 2 in the chat). | Task 2, same fixtures. | Write lessons through `kirocrew learn add` and compare by rule text. |
| `openssl req -x509 -newkey ec` works on macOS (LibreSSL) | **Closed 2026-12-21.** On the owner's Mac, `openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650` made a key and certificate, and `openssl x509 -fingerprint -sha256` printed a fingerprint. | Task 5.1 uses the same command in `init`. | Document the Homebrew `openssl` path in `init` if a host's `openssl` lacks `-pkeyopt`. |
| History entry headings always look like `#### HH:MM TZ` | Checked: they do not. This instance has PST, PDT and UTC labels in the same files, and the writer takes a free `timestamp` string (`memory.py`). Section 5.3 now converts known zones to UTC and keeps other headings in place. | Task 3.3 tests the parser against every history file on the Mac as well. | Keep unparseable entries in place; never drop them. |
| An updated knowledge document replaces the old one | Closed by reading the code: it does not. Import withholds a document the store already holds under the same key, so the design now deletes first, then imports (section 7.2). Still open: whether `kirocrew memory backup` covers `knowledge.db`. | Task 8.5 round-trips a changed document between two throwaway homes and checks the backup. | Export the old document to the conflict log before deleting it (section 7.2). |

## 12. Testing

- **Unit tests** (stdlib `unittest`): hashing and identifiers, three-way classification (a table test for every case in 5.2), history merge, conflict store, tombstones, TLS pin logic using certificates made in the test, pairing code parse and HMAC, shape validation, exit codes.
- **Integration tests** start two real instances with separate `KIROCREW_HOME` directories, each with its own `gateway_id`, run the listener on one, sync, and compare `kirocrew memory export` output on both sides. Scenarios: first sync both ways, one-sided change, conflict (interactive via a pseudo-terminal and non-interactive), skipped conflict then resolve, tombstone, a killed sync followed by a rerun, a daily history file written on both, a refused row, and a peer that stops answering mid-sync.
- **SSH tests**: a fake `ssh` on `PATH` runs the peer's `serve --stdio` locally in the peer's environment. The tests check the ssh options passed, a full two-way sync with no listener, a peer answering with another Gateway ID, an ssh that cannot connect, and converting a TLS peer while keeping its history.
- **Prompt tests**: the word diff, wrapping to the width, the shortened shared text, short times, `f`, color markers, and control characters stripped from peer text.
- **Size**: 163 tests, about 4.5 minutes on `spoke`, because the integration tests run the real `kirocrew` CLI.
- **Security tests**: unpaired client gets 403; a client with a certificate not in the trust set fails the handshake; a changed listener certificate stops the sync; an expired pairing code, a reused code and a wrong HMAC are all refused; a damaged body is refused; the log contains no values.
- Tests never touch `~/.kiro/crew`. They set `KIROCREW_HOME` and `MEMORY_SYNC_HOME` to temporary directories and clear `TMPDIR`-dependent assumptions the same way the existing tests do.
- A tiny `run_tests.py` runs the suite with `python3 -m unittest`, so it works on every host.

## 13. Traceability

| Requirement | Design section |
|---|---|
| R1 one command | 5.1, 9 |
| R2 what syncs, identifiers | 2, 4, 9 (`--only`, `--store`) |
| R3 merge, backup, rerun, history | 5.1, 5.2, 5.3, 5.4 |
| R4 conflicts | 6 |
| R5 preview, confirm, status | 5.1, 9 |
| R6 identity, TLS, pairing, audit, refusal | 2, 8, 10 |
| R7 exclude, project and machine-specific memory | 9, 4 (`repo_scope` in the lesson hash) |
| R8 setup and pairing | 8.1, 8.2, 9 |
| R9 scheduling, retries, lock | 5.1, 9 |
| R10 logs | 8.5, 9 |
| R11 knowledge | 7 |
| R3.8 held back | 5.1 step 9, 9 (`held.json`) |
| R8.7 SSH peer, R9.4 scheduled job | 8.6, 7.2 |

## 14. Decisions and alternatives

| Decision | Alternatives rejected | Reason |
|---|---|---|
| Use Kiro Crew's own CLI and routes for every write | Write `memory.db` and `knowledge.db` with SQL | The databases carry embeddings, a vector index generation and a graph that only Kiro Crew keeps consistent. A direct write while the gateway runs can corrupt search. |
| Content hashes and a per-peer baseline | Compare `updated_at` | Import resets `updated_at` to the import time, so every synced item would look newer on the receiver. |
| Self-signed certificates pinned at pairing | A private CA; passwords over TLS | A CA is more to run for two or three machines. A code-only password would let anyone who reads it impersonate. |
| `openssl` binary for certificates | Add the `cryptography` package | Standard library cannot create certificates; a package install is not possible on every host. |
| Tombstones plus terminal-confirmed deletes | Treat a missing item as a deletion | A missing item is also an item that never reached this instance; deleting on that guess loses data (R3.4). |
| Whole-item conflicts | Field-level merge | Facts and lessons are single JSON values; a half merge of two values is not a value either person wrote. |
| SSH transport run by a Kiro Crew scheduled job | Keep the listener up with launchd or systemd and a tunnel | The owner asked for no launchd or systemd. The listener needs a process that outlives a scheduled job (at most 3600 seconds), and a loopback listener also needs a tunnel. An SSH key the Mac already had made one short-lived command enough. |
| `deletions apply` on the peer | Let the listener delete without a person | The gateway's forget route needs an owner at a terminal, and a deletion is the one sync step that loses data. |
| Skip knowledge in a scheduled job | Find another way to get an owner credential into the sandbox | Kiro Crew refuses it on purpose; getting around it would defeat its control. |
