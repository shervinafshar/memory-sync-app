# Design: Memory Sync as a Kiro Crew Plugin

This design turns the `memory-sync` prototype (archived at the archived prototype CLI) into a Kiro Crew app. It answers the four open questions in requirements.md by reading the installed Kiro Crew 0.16.1 package at `/home/user/.kiro/crew-venv-0.16.1/lib/python3.12/site-packages/kiro_crew` (called `kiro_crew/` below). Anything not read in code or run is marked **Spike** and listed in "Spikes" with a fallback.

Decisions taken (recorded in the spec state): D1 hub-and-spoke from the dashboard host; D2 deletes confirmed once on the hub; D3 adopt the prototype's Base and Tombstones (used once, then removed; see 4.6).

## 1. Findings: answers to the open questions

| # | Question | Answer from the code | Effect |
|---|---|---|---|
| Q1 | Can a plugin call another instance through the Remote Crew link? | **Not through a documented SDK.** `AppContext` (`kiro_crew/apps/context.py`) has no remote-instance field. The hub's tunnel manager, `state.instances_manager`, has `proxy_request(instance_id, method, path, ...)` (`kiro_crew/instances/ssh_tunnel_manager_peer.py`). It sends any path to a connected peer over the open tunnel, with the hub's stored credential, and re-mints the token once on a 401 or 403. The HTTP route `/api/instances/{id}/proxy/*` allows only `api/chat` and `api/stream`, but that limit lives in the route, not in `proxy_request`. An in-process app reaches the manager through `ctx.http_app["state"].instances_manager` (`ctx.http_app` is set for apps with a `routes` hook; `apps/session_check_sdk.py` reads `state` the same way). | Use `proxy_request` through one small adapter module. It is an internal name, so pin `minKiroCrewVersion`, add a contract test, and ask upstream for a public `ctx.instances` SDK (follow-up, outside this spec). **Spike S1.** |
| Q2 | Can a plugin run scheduled work in the gateway with owner rights? | **Cron SDK: no.** `ctx.cron.add_job` jobs run as sandboxed command or script jobs (`apps/cron_sdk.py`, `cron_script.run_*_sandboxed`) with no owner credential and no access to `state`. **In-process: yes.** App Python is loaded into the gateway process (docs/apps.md "Permissions and trust"), and `backend.hooks.on_startup` and `on_shutdown` exist (`apps/manifest_sections.py`, `HooksConfig`). | The plugin owns its schedule as an asyncio task started by `on_startup`. It does not use `ctx.cron`. **Spike S2** checks that a third-party app's `on_startup` runs. |
| Q3 | Does Kiro Crew expose review proposals? | **No public route or SDK.** Proposals are created by `record_meta.propose_conflict` in `kiro_crew/vector_memory_semantic_write.py` and are stored in the memory database's record metadata. The only proposal reader in the CLI is for Dreaming (`cli_commands_memory.py`). The same code shows that a write with `source == "user_explicit"` skips the proposal path. | The plugin lists held-back items from its own data (it sees the refusal text and proposal number at import). Approving a held-back item is a write with `source=user_explicit` through Kiro Crew's write path. Whether that also closes the open proposal is **Spike S5**. Fallback in section 8. |
| Q4 | May a third-party app call memory functions in process (SEC-012)? | **Allowed after the owner grants trust.** App code runs with gateway privileges; trust is deny-by-default and granted per app (docs/apps.md). There is no SDK for memory writes, so the in-process route would use private names. | v1 writes through the **`kirocrew memory import` CLI** (documented, tested with 50 imports beside live writes, brief item 2). The store sits behind a `KiroStore` interface so an in-process write can replace it later without touching the engine. |

Two more facts shape the design:

- **Only the hub dials.** A remote gateway binds to loopback and never connects to the hub (docs/remote-crew.md). The hub-and-spoke choice (D1) matches this. A spoke only answers.
- **Memory has no HTTP route.** Kiro Crew exports and imports memory only through the CLI. So the spoke needs the plugin installed to read and write its own memory. Requirement R2.4 ("plugin missing on peer") follows from this.

## 2. Architecture

```
Browser ──> Hub dashboard ──> Plugin page (UI)
                                  │  /api/apps/memory-sync/...
                         ┌────────▼─────────────────────────────┐
                         │ Hub: memory-sync app (in gateway)    │
                         │  scheduler ─> SyncRunner ─> Engine   │
                         │  LocalPeer  (this instance)          │
                         │  RemotePeer (one per chosen Remote)  │
                         └────────┬─────────────────────────────┘
                                  │ instances_manager.proxy_request
                                  │ (existing SSH or SSM tunnel)
                         ┌────────▼─────────────────────────────┐
                         │ Spoke: memory-sync app (in gateway)  │
                         │  /api/apps/memory-sync/peer/<op>     │
                         │  LocalPeer + KiroStore + KnowledgeIO │
                         └──────────────────────────────────────┘
```

Every instance runs the same app. The role comes from configuration: an instance with Remotes chosen and the schedule on acts as hub. Any instance answers peer calls. A spoke needs no configuration after install (R1).

### 2.1 Package layout

New repository `memory-sync-app` (directory app, installed with `kirocrew app install`, later published to the App Store registry).

| Path | Purpose | Source |
|---|---|---|
| `app.json` | Manifest (section 2.2) | new |
| `backend/routes.py` | `register_routes(ctx) -> list[AppRoute]`: UI routes and peer routes, relative paths, `async (request, ctx)` handlers | new |
| `backend/hooks.py` | `on_startup` starts the scheduler; `on_shutdown` stops it | new |
| `backend/kiro_link.py` | The only module that touches Kiro Crew internals: `state`, `instances_manager`, remote list, gateway id | new |
| `backend/store.py` | `KiroStore`: facts, lessons, episodes via `kirocrew memory export/import/backup`; deletes via the CLI | adapts `memory_sync/adapters/memory.py`, `kirocrew.py` |
| `backend/knowledge_io.py` | Local Knowledge export, import, delete (Spike S3) | adapts `memory_sync/gateway.py`, `adapters/knowledge.py` |
| `core/identity.py`, `engine.py`, `conflicts.py`, `history.py`, `endpoint.py`, `adapters/markdown.py` | Transport-independent logic, copied unchanged where possible | prototype, with its tests |
| `core/diff.py` | Word diff as data (spans) instead of terminal text | from `prompts.py` |
| `ui/` | Dashboard page | new |

The copied logic is the package `memsync_core`, the gateway side is `memsync_backend` (unique names, because Kiro Crew loads app hooks under a private module name with nothing on `sys.path`). `memsync_backend/entry.py`, named in the manifest, registers both packages under their real names first, so there is one copy of each module. New modules in it: `diff.py`, `resolve.py`, `deletions.py`, `parts.py`. The prototype's terminal prompts, TLS transport, pairing, and CLI are not copied.

### 2.2 Manifest

```json
{
  "name": "memory-sync",
  "displayName": "Memory Sync",
  "minKiroCrewVersion": "0.16.1",
  "permissions": {
    "api": ["/api/apps/memory-sync", "/api/apps/memory-sync/*"],
    "storage": true
  },
  "backend": {
    "hooks": {
      "routes": "memsync_backend.entry:register_routes",
      "on_startup": "memsync_backend.entry:on_startup",
      "on_shutdown": "memsync_backend.entry:on_shutdown"
    }
  }
}
```

The hook paths follow the format `module:callable` and the `routes` hook returns relative-path `AppRoute` entries (lessons from earlier App Kit work: a misplaced hook is ignored silently). The first install is from a local directory with no `.git`, to avoid the repository-trust gate on git-backed third-party apps. The owner grants trust once per machine (SEC-012).

## 3. Components

### 3.1 Peer interface

The prototype's `LocalEndpoint` (`memory_sync/endpoint.py`) already has the operations the engine needs: `hello`, `manifest`, `fetch`, `backup`, `apply`, `commit`. The plugin adds `forget_apply` (apply a confirmed delete) and keeps the rest unchanged.

- `LocalPeer` wraps `LocalEndpoint` for this instance.
- `RemotePeer` has the same methods. Each one POSTs JSON to `/api/apps/memory-sync/peer/<op>` on the spoke through `proxy_request`, and returns the decoded reply.
- The engine runs in a worker thread (`asyncio.to_thread`), so `RemotePeer` calls the loop with `asyncio.run_coroutine_threadsafe`. The engine stays synchronous, as in the prototype.

Wire rules:

- Every request carries `protocol` and `tool_version`. The spoke answers `hello` with its own. A different `protocol` ends the run with "update the plugin on <name>" and changes nothing (R2.4).
- Request bodies are at most 512 KiB. A larger `apply` batch is split into numbered parts (`part`, `of`, `run_id`) that the spoke reassembles in its own temp directory and applies only on the last part. A Knowledge document is sent the same way. The 512 KiB bound sits under the 1 MiB default of aiohttp's request limit and the 2 MiB limit of the dashboard proxy; the real limit on the app route is checked in Spike S1.
- A run id makes every call idempotent: repeating `apply` with the same `run_id` and part number changes nothing the second time.
- A reply over 8 MiB is refused and the run stops (the manifest reply carries hashes only; values come through `fetch` in batches).

### 3.2 Peer routes (spoke side)

`POST /api/apps/memory-sync/peer/<op>` for `hello`, `manifest`, `fetch`, `backup`, `apply`, `commit`, `forget_apply`.

Each handler calls `is_owner_dashboard_request(request)` first and refuses anything else. The hub's tunnel token is the owner token the Remote Crew pane already uses, so the owner check passes for the hub and fails for a browser session of another person. Each refused call writes an audit entry (`ctx.audit`). **Spike S1** confirms the hub's token passes this check on an app route.

### 3.3 Remote selection and identity

`kiro_link.remotes()` lists the registered Remotes (id, name, tunnel state) from the manager. `kiro_link.gateway_id()` reads this instance's `gateway_id`. A Remote's id for sync state is the `gateway_id` its `hello` returns, not the registry id, so renaming a Remote or moving it to another tunnel does not reset its Base.

Remotes reached through another crew (two hops) are listed only if the manager reports them connected; they are synced like any other Remote. Chain depth is not the plugin's concern.

**Roles and the two-way guard (R2.5, R9.5).** An instance is a hub when it has chosen Remotes, and a spoke when another instance has synced into it. The hub sends `peer_gid` and `peer_name` (its short host name) with `hello`. The spoke keeps the name, cleaned to printable text of at most 64 characters, and writes `synced_by.json` (`gateway_id` to name and last sync time) when `commit` succeeds, so a dry run does not count. On `hello`, the spoke compares `peer_gid` with the gateway IDs of its own chosen Remotes. On a match it refuses with code `two_way` (409) and its own name in the message, before any read or write. The hub's runner records that run as `refused`, not `failed`. The check runs on the spoke because the spoke's chosen list is current; a hub-side check against `synced_by.json` would block a pair forever after the other side dropped it. Chains (A hub of B, B hub of C) pass the check.

### 3.4 KiroStore (facts, lessons, episodes)

Same behavior as the prototype's `adapters/memory.py`:

- Read: `kirocrew memory export` (live rows only). A missing key is therefore "absent", and deletion is known only through Tombstones (brief item 1).
- Write: `kirocrew memory import` with `-v`. The plugin parses `Semantic write rejected for 'KEY': REASON` and the "Conflicting update saved for review (proposal N)" text, and records the key as held back (R7.1). Import into a key Kiro Crew holds as deleted is refused with the same proposal number on retry (brief item 6), so the plugin remembers the key and does not retry it (R7.3).
- Delete: **not the CLI.** `kirocrew memory forget` needs an interactive terminal and refuses agent shells; it calls the gateway's owner-gated delete route through `kiro_crew.memory_forget_client.forget_via_gateway`. The plugin's `deleter` must reach that route in process or over the gateway's own Unix socket (**Spike S6**). Until S6 passes, a confirmed delete on a Remote stays "waiting" and the page links to Kiro Crew's Memory page.
- Backup: `kirocrew memory backup` before the first write on that instance in a run (R8.5).
- The CLI runs as a subprocess with a fixed argument list (no shell string), a 120 s timeout, and the data home taken from the gateway's own environment.

### 3.5 Markdown and history

Unchanged from the prototype (`adapters/markdown.py`, `history.py`). Writes are atomic (temp file in the same directory, fsync, rename), which keeps each file old or new (R4.8).

### 3.6 Knowledge

The prototype uses the gateway's `.knowledge` bundle routes with the owner credential (`GET /api/knowledge/export`, `POST /api/knowledge/import`, `DELETE /api/knowledge/items/{id}` and `/sources/{id}`). Inside the gateway the plugin has no credential for its own HTTP routes, so `knowledge_io.py` must reach the same operations in process. Options:

1. Call the functions the route handlers call (private names, pinned by `minKiroCrewVersion` and a contract test). **Chosen for v1.**
2. Loopback HTTP with the internal secret. Rejected: the routes are owner-gated and the internal secret is not accepted as owner (`apps/local_caller_sdk.py`).
3. Ask upstream for a Knowledge SDK. Added to follow-ups.

**Spike S3** confirms option 1 against a running gateway. The update order from the prototype (`adapters/knowledge.py`) stays: save the old document, delete it, import the new one. Knowledge import keeps item ids, maps sources by `uri`, restores only `agent_item_state` (a synced folder arrives as one plain document), and withholds a document already held under the same key (brief items 10 and 11), so the delete-first order is required. The old copy is saved under `data_dir/knowledge-backup/<run_id>/` because `memory backup` does not cover `knowledge.db` (brief item 12).

### 3.7 Sync runner and engine

`SyncRunner.run(peer_id, trigger)`:

1. Take the per-pair lock (an in-process `asyncio.Lock` plus a lock file in `data_dir`, so a second gateway process or a leftover run cannot overlap). A busy lock returns "already running" (R8.4).
2. `hello` both sides. Check protocol, check the peer's types and stores, and check `gateway_id` matches the stored Remote record.
3. Build both manifests, run the engine's three-way classification (`engine.classify`), and prepare actions: `pull`, `push`, `same`, `conflict`, `skip`.
4. Back up both sides, then apply pulls and pushes in the prototype's order (`md`, `facts` and `lessons`, `episodes`, `kb`), then `commit` to move the Base forward.

Change from the prototype: the engine no longer prompts. Where the prototype called a terminal resolver, the plugin saves a **pending conflict** and leaves both sides unchanged (R5.1, R5.4). The user's choice, made later on the page, is applied by a targeted run for that item (section 4.3). The prototype's `ConflictStore` already saves the version not chosen (R5.5).

The engine's existing limits stay: first sync copies up to 100 items per run (`FIRST_SYNC_LIMIT`) and adds up to 20 Knowledge documents per run (`KNOWLEDGE_ADD_LIMIT`); the next run continues. This also answers R4.9.

### 3.8 Scheduler

`on_startup` creates one asyncio task:

- Wakes every 30 s, reads the config from `ctx.storage`, and starts a run for every chosen Remote whose `next_run` is due and whose tunnel state is connected.
- Default interval 60 minutes, minimum 5 minutes (R8.1). `next_run` is stored, so a gateway restart resumes without a burst.
- A failed run backs off: the next try is after `min(interval, 5 * 2^n minutes)` for `n` consecutive failures.
- "Sync now" calls the same runner.
- `on_shutdown` cancels the task and waits for a running run to reach a commit point (the end of the current batch).

The scheduler does not start a tunnel. An unconnected Remote shows "unreachable" with the time of its last success (R2.3). The auto-connect behavior of Remote Crew (docs/remote-crew.md) is the user's own setting and is not changed.

## 4. Data and flows

### 4.1 Plugin storage (`ctx.storage`, under `data_dir`)

| Record | Content |
|---|---|
| `config` | chosen Remote ids, interval, paused flag |
| `peers/<gateway_id>/base.json` | Base: item id to content hash, per type |
| `peers/<gateway_id>/tombstones.json` | deleted item ids, who deleted, when, state (`waiting`, `confirmed`, `applied`, `declined`) |
| `peers/<gateway_id>/conflicts/<cid>.json` | item id, both values, both hashes, base hash, status |
| `peers/<gateway_id>/held_back.json` | key, text, reason, proposal number, first and last seen |
| `peers/<gateway_id>/runs.jsonl` | run id, start, end, result, counts per type, error text |
| `audit` | one line per applied change: item, direction, peer (R10.4), also sent to `ctx.audit` |
| `synced_by.json` | spoke side: hub gateway ID to its name and last committed sync time (3.3) |

The state files are written atomically (temp file, fsync, rename), as in the prototype (`memory_sync/state.py`).

### 4.2 Run (normal)

```
scheduler/Sync now ─> SyncRunner.run
  lock ─> hello x2 ─> manifest x2 ─> classify
  ─> backup x2 ─> apply (pull/push, batched) ─> commit
  ─> write runs.jsonl, update status
```

An interruption between `apply` and `commit` leaves the Base unmoved. The next run sees the same items as already equal (`same`) or still to copy, so it finishes the job with no duplicate (R4.9).

### 4.3 Resolve a conflict

1. The page shows the pending conflict with a word diff built in `core/diff.py` (spans of `same`, `added`, `removed`, per word).
2. The user picks `mine`, `theirs`, `both`, or `skip`.
3. `skip` leaves the record open. The other three queue a targeted run for that one item: save the version not chosen, apply the chosen value to the other side (`both` writes the second copy as `<key>.from_<peer>`), update the Base, close the record.
4. If either side changed the item since the conflict was recorded, the targeted run reopens the conflict with the new values instead of overwriting.

### 4.4 Deletes (D2: confirm once on the hub)

1. The user deletes an item on the page. The plugin runs `kirocrew memory forget` locally through `KiroStore` and writes a Tombstone with state `waiting` for each Remote.
2. A Tombstone reaches the Remote only after the user confirms it on the hub page. One confirmation covers all Remotes (R6.4, D2). Declining sets `declined`; the item is then treated as an ordinary difference.
3. While `waiting`, the item is kept on the Remote and is not pushed back (R6.3): the engine's `classify` returns `skip` for a tombstoned id.
4. After confirmation, `forget_apply` on the spoke deletes the item through the same CLI and returns the result. The Tombstone becomes `applied`.

A delete made on a spoke directly (outside the plugin) is a missing item, not a Tombstone. The plugin keeps the item (R4.3), so an item is never removed by an absence.

### 4.5 Held-back items

At import the `KiroStore` records every refused key with its reason and proposal number (section 3.4). The page lists them with the incoming text beside the current state (R7.1, R7.2). The user can:

- **Keep deleted**: the plugin stops listing the key and adds it to an ignore list for that peer.
- **Restore**: the plugin writes the incoming text with `source=user_explicit`, which Kiro Crew accepts without a proposal (`vector_memory_semantic_write.py`). Whether this closes the open proposal is **Spike S5**.

### 4.6 First sync (R11)

A pair with no agreed Base runs a first sync: equal items are recorded as in sync, one-sided items are copied, and differing items become pending conflicts, which the bulk "Keep the newer side" settles quickly. Over 100 changes, or over 20 new Knowledge documents, the run stops before any write and the run record carries `needs_confirm`; the Remote bar then offers **Sync anyway**, which re-runs with the owner's yes (`confirm_large`). A scheduled run never sends that yes; it is postponed one interval and not counted as a failure.

_Removed 2026-12-22: adoption of the memory-sync prototype's state (Decision D3). It served the one-time move of the Mac-to-`spoke` pair, done in the acceptance walk ([PR #3](https://github.com/shervinafshar/memory-sync-app/pull/3)), and was removed as scaffolding in [PR #11](https://github.com/shervinafshar/memory-sync-app/pull/11)._

## 5. Dashboard page

One page at `/apps/memory-sync`, built with the existing app page mechanism. No other Kiro Crew screen changes (R9.1).

| Area | Content |
|---|---|
| Header | role badges (Hub, Spoke), interval line; Pause or Resume on a hub only (R9.5) |
| Syncs to | one card per chosen Remote: reachable, last sync, last result, Sync now, counts per type (in sync, copied, conflicts, waiting deletes, held back) (R9.2) |
| Synced by | one row per hub that synced into this instance: name, last sync (R9.5). A spoke-only page says where conflicts and deletes are decided. |
| Needs you | tabs: Conflicts (word diff, four buttons), Waiting deletes (confirm, decline), Held back (key, reason, proposal number, incoming text, current text, two actions) (R9.3) |
| Activity | last runs, running state, error text in plain words (R9.4) |
| Setup | pick Remotes from the Kiro Crew list, interval, delete an item |

UI routes under `/api/apps/memory-sync/`: `GET status`, `POST run`, `GET conflicts`, `POST conflicts/<id>/resolve`, `GET deletes`, `POST deletes/<id>/confirm|decline`, `GET held`, `POST held/<key>/keep|restore`, `GET|PUT config`. All are owner-only. The UI calls the full `/api/apps/memory-sync/...` path so the permission prefix check passes (**Spike S0** scaffolds the page and verifies this and the sidebar entry).

## 6. Error handling

| Case | Behavior |
|---|---|
| Remote not connected | Run skipped, status "unreachable", time of last success shown, retry at next due time |
| Plugin missing on peer | `proxy_request` returns 404 or 405 on `hello`; status "plugin missing on peer", nothing else called |
| Protocol mismatch | Run ends before any write: "update the plugin on <name>" |
| `gateway_id` changed for a Remote | Run refused: "this Remote is a different instance than last time"; user chooses to start a new pair record |
| Tunnel drops mid-run | Run ends as failed at the next call; Base not moved; next run finishes |
| Token refused | One re-mint is done by `proxy_request`; a second refusal reports "credential refused" |
| `memory import` exits 1 with "Skipped N" | Parsed with `-v`; refusals become held-back records; other rows count as written |
| CLI missing or times out | Run fails with the command and exit text; no partial Base update |
| Lock busy | "already running", no second run |
| Disk write fails | State files are atomic; the run reports the error and stops |

## 7. Security

- No new key, port, certificate or pairing code (R1.2). The only link is the Remote Crew tunnel the user already created.
- Peer routes and UI routes are owner-only (`is_owner_dashboard_request`), and every refusal is audited.
- The hub's credential stays in the tunnel manager. The plugin passes a path and a body to `proxy_request` and never reads the token (R10.3).
- The plugin syncs only the types in the Glossary. It has no code path that reads credentials, config, apps, skills or crons (R10.1). Private `member-*` stores are listed under `skipped_stores` in `hello` and are never touched.
- Peers are untrusted input: every reply is parsed as JSON with a size cap, and item ids and keys are re-validated against the key pattern (`^[a-z][a-z0-9_.]*[a-z0-9]$`, at most 100 characters, allowed prefixes `pref.`, `project.`, `user.`, `lesson.`) before any write. Paths for markdown items are checked to stay inside `workspace/memory/`.
- Text from a peer is shown on the page as plain text, never as HTML.
- Third-party trust (SEC-012): the owner grants trust once per machine. The app has no process sandbox; the design limits reach by keeping all Kiro Crew internals in `kiro_link.py` and `knowledge_io.py`.

## 8. Risks and fallbacks

| Risk | Affects | Fallback |
|---|---|---|
| S1 fails: peer app routes refuse the hub token, or the body limit is below 512 KiB | R2, all sync | Lower the part size to the measured limit. If the owner check fails, fall back to a peer route that accepts the hub token only through a one-time pair code minted from the Remote's own page (documented as a limitation; R1.2 then needs an exception the user must approve). |
| S2 fails: `on_startup` does not run for third-party apps | R8 | Run the scheduler from the first request the page makes (only while the dashboard is open) and show "scheduled runs need Kiro Crew support"; request the hook upstream. |
| S3 fails: Knowledge functions not callable in process | R3.1, R8.3 | Sync Knowledge only on "Sync now" from the page, through a one-click owner action. State this on the page. |
| S5: approving a held-back item does not close the proposal | R7.4 | The page shows the proposal number and a link to Kiro Crew's own review place; the plugin writes the value and marks its own record done. The proposal stays open in Kiro Crew until the user closes it. |
| S6 fails: no way to delete a key without a terminal | R6.2, R6.4 | Deletes stay "waiting" on the page with the key and a link to Kiro Crew's Memory page; the user deletes there and the next run sees the item gone. |
| Internal names change in a Kiro Crew release | all | `minKiroCrewVersion` pin, one adapter module per internal name, contract tests run in CI on each Kiro Crew version the plugin supports. |

### Spike results

| Spike | Result | Effect |
|---|---|---|
| S1 | PASS (2026-12-22). `proxy_request` from an app route on the hub reaches an app route on the Remote, the Remote's owner check passes for the hub's credential, and 4 MiB bodies arrive whole. | The 512 KiB part size stays; it is well under the measured limit. |
| S2 | PASS (2026-12-22). A third-party app's `on_startup` runs and an asyncio task it starts keeps running. | The plugin owns its schedule as designed (3.8). |
| S6 | PASS (2026-12-22). In process, `vector_memory_for_store(state, "")` then `delete_semantic(key, "user_explicit", expect_value_json=...)`: a stale value is refused, the right one deletes and tombstones. | The plugin deletes in process (3.4); the CLI is not used for deletes. Private name: add to `kiro_link` contract test. |
| S5 | PARTIAL (2026-12-22). A `user_explicit` write restores a held-back value; the proposal row stays `status = conflict`. Kiro Crew counts pending proposals only at the current revision (read in code, not run), so it should no longer count it after the restore. | R7.4: restore works; the proposal is not closed by the plugin. The plugin marks its own record done and shows the proposal number. |
| S3 | PASS (2026-12-22). `state.knowledge_store`: `export_all`, `import_bundle` inside `ingestion_in_flight()`, `delete_item`, `delete_source_cascade` work in process. A changed document with new chunk ids lands beside the old one. | 3.6 option 1 confirmed; keep the save-delete-import order. |
| Install | On the Mac, `kirocrew app enable` of a third-party app is refused until the owner trusts it, and the dashboard offers that trust only for an app that has a page in the Library. On spoke, `agent.apps_allow_third_party` is on, so no prompt appears. | The plugin ships a page (it does anyway, section 5). The README tells the user to enable it from Apps, Library. |

## 9. Testing

- **Unit (no gateway):** the prototype's 163 tests for `core/` run unchanged with a fake `KiroStore` (R12.2). New tests: pending conflict instead of prompt, targeted resolve (including "changed since"), tombstone states, held-back recording and no retry, scheduler timing and backoff with a fake clock, chunked apply with repeated parts, adoption conversion on a copy of the prototype's real state files.
- **Contract tests:** `kiro_link.py` and `knowledge_io.py` against the installed Kiro Crew version; they fail loudly when an internal name moves.
- **Two-gateway integration:** two gateways on one machine with a real Remote Crew registration over SSH to localhost. Cases: first sync, push and pull, conflict then resolve, delete then confirm, held-back, tunnel cut mid-run then rerun, protocol mismatch, plugin missing on peer, concurrent run refused.
- **Acceptance walk:** the hub on this machine and `spoke` as the Remote, one step at a time, ending with a scheduled run observed on its own.
- The test suite must leave the real data home unchanged; it uses temp data homes only.

## 10. Spikes (first tasks, before building)

| Id | Question | How |
|---|---|---|
| S0 | App scaffold (done: hooks load on both machines; page in 6.1): manifest, page, sidebar entry, relative route paths, UI permission prefix | `kirocrew app init`, install from a non-git copy, open the page |
| S1 | Does `proxy_request` reach an app route on the peer, with the owner check passing, and what is the body size limit? | Two-gateway test; a route that echoes body length, tried at 256 KiB, 512 KiB, 1 MiB, 4 MiB |
| S2 | Does a third-party app's `on_startup` run, and can it start a task that keeps running? | Hook that logs every 30 s; restart gateway; read log |
| S3 | Can the plugin export, import and delete Knowledge in process? | Call the route handlers' functions from a test route on a throwaway Knowledge database |
| S6 | Can the plugin delete one memory key without a terminal, with compare-and-delete? | Call the delete route from a test route on the throwaway instance; read back the key and its tombstone |
| S5 | Does a `source=user_explicit` write close the open proposal? | Held-back key on a test instance; write; read the proposal state |

Each spike writes its result into this document's section 8 before the dependent tasks start.

## 11. Requirements traceability

| Requirement | Design section |
|---|---|
| R1 Install and setup | 2.1, 2.2, 7 |
| R2 Connect to remotes | 1 (Q1), 3.1, 3.2, 3.3, 6 |
| R3 What is synced | 3.4, 3.5, 3.6, 7 |
| R4 Merge rules | 3.4 to 3.7, 4.2 |
| R5 Conflicts | 3.7, 4.3, 5 |
| R6 Deletes | 4.4 |
| R7 Held-back items | 1 (Q3), 3.4, 4.5 |
| R8 Schedule and run | 1 (Q2), 3.7, 3.8 |
| R9 Dashboard page | 5 |
| R10 Security and trust | 7 |
| R11 First sync | 4.6 |
| R12 Reuse of prototype logic | 2.1, 3.1, 9 |
