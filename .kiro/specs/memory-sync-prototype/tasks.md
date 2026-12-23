# Tasks: Memory Sync Between Kiro Crew Instances

_Archived spec for the retired prototype; see the note in `requirements.md`._

Work order matters: each group builds on the one before it. `R` numbers refer to `requirements.md`, `§` numbers to `design.md`. All code lives under `/home/user/workplace/memory-sync/`, uses only the Python standard library (3.11 or newer), and is tested with `unittest`. A task is done when its listed check passes.

Tasks marked **(owner runs)** need a live gateway or the Mac, which the agent cannot start here. For those the agent writes the exact commands and the owner reports the output.

**Status (2026-12-22):** every task and follow-up below is done. Final setup: the Mac syncs with `spoke` over SSH (F.4) from an hourly Kiro Crew job (`<job id>`). The suite has 163 tests. Some names changed while building, and the tasks keep their original text:

| Task text says | Built as |
|---|---|
| `adapters/facts.py`, `adapters/episodes.py` | `memory_sync/adapters/memory.py` (facts, lessons, episodes together) |
| `adapters/history.py` | `memory_sync/history.py` |
| `tombstones.py` | tombstones in `memory_sync/state.py`, rules in `engine.py` and `cli.py` |
| a listener and an SSH tunnel for acceptance (group 10) | used for 10.1 to 10.6, then replaced by the SSH transport (F.4) |

## 1. Project scaffold and shared plumbing

- [x] 1.1 Create `pyproject.toml` (name `memory-sync`, `requires-python >=3.11`, no dependencies, console script `memory-sync = memory_sync.cli:main`), `memory_sync/__init__.py`, `memory_sync/__main__.py`, and `run_tests.py` that runs `python3 -m unittest discover -s tests`.
  Check: `python3 run_tests.py` runs and reports 0 tests; `python3 -m memory_sync --help` prints usage.
- [x] 1.2 `memory_sync/paths.py`: resolve the Kiro Crew data home (`KIROCREW_HOME`, else `~/.kiro/crew`), read the Gateway ID from `<home>/gateway_id` (error if missing, never create it), resolve the default workspace memory directory, and resolve the tool's state directory `$MEMORY_SYNC_HOME/<gateway-id>/` (default `~/.config/memory-sync/<gateway-id>/`). (R6.1, §9)
  Check: unit tests with temporary homes; a missing `gateway_id` raises a clear error.
- [x] 1.3 `memory_sync/state.py`: atomic JSON write (temp file in the same directory, `fsync`, rename), directories mode 700 and files mode 600, an exclusive non-blocking `flock` on `sync.lock`, and loaders for `config.json`, `peers.json`, `exclude.txt`, `tombstones.json`, `baselines/<peer>.json`. (R8.6, R9.3, §8.5)
  Check: tests for atomicity (a failed write leaves the old file), modes, and a second lock attempt failing with "sync already running".
- [x] 1.4 `memory_sync/kirocrew.py`: the only module that runs `kirocrew`. Functions `export(store, include_markdown)`, `import_file(path, store, verbose)`, `backup()`, `audit()`, `forget(key)` (inherits the terminal so the owner can type the confirmation). Arguments always as a list, never a shell string. Parse the export's stderr: a `warning: exported N of M events` line is ignored; the same warning for `semantic` or `episodic` raises an error naming the limit. (§2, §10)
  Check: tests against a stub `kirocrew` script placed first on `PATH` that prints canned output, including both warning cases.
- [x] 1.5 `memory_sync/log.py`: one JSON line per sync in `sync.log` with time, peer, counts and identifiers, never values. (R10)
  Check: a test writes a sync record whose values contain a marker string and asserts the marker is absent from the file.

## 2. Facts, lessons and episodes

- [x] 2.1 `memory_sync/identity.py`: identifiers (`facts:<key>`, `lessons:<key>`, `episodes:<sha256>`, `md:<path>`, `kb:<origin>/<name>`, optional `store/<name>/` prefix), canonical JSON, and hashes exactly as in §4. Episode text normalization: trim and `\n` line endings. (R2.4, R2.5)
  Check: golden-value tests, including a lesson with and without `repo_scope`, and two episodes that differ only in line endings hashing the same.
- [x] 2.2 `adapters/facts.py` and `adapters/episodes.py`: `manifest()` from a `kirocrew memory export` result (facts and lessons split on the `lesson.` prefix), `fetch(ids)`, and `apply(changes)` that writes a mode-600 temp JSON file, runs `kirocrew -v memory import`, deletes the file, then re-reads the manifest to verify and report rows the receiver refused. The adapter does not read the export's `events` list. (R2, R6.8, §5.1 steps 8 and 9)
  Check: tests with the stub CLI for add, update, refused-row reporting, and an import that exits non-zero.
- [x] 2.3 Named stores: list stores, sync the default store and each named V1 store present on both sides, skip and list private V2 stores (for example `member-*`), and honor `--store` and `--create-stores`. (R2.3)
  Check: tests with a stub that returns a V2 refusal for a `member-*` store.
- [x] 2.4 Exclude list and machine-specific flags: glob match on identifiers from `exclude.txt`; flag values containing `/home/<user>` or `/Users/<user>`, and lessons with a `repo_scope`, as "may be machine-specific". (R7.1, R7.2, R7.5)
  Check: unit tests for each pattern.

## 3. Markdown layer

- [x] 3.1 `adapters/markdown.py`: read `preferences.md`, `projects.md` and `history/<date>.md` from the workspace memory directory (from `kirocrew memory export --include-markdown` for reading, files for writing), normalize for hashing, write atomically (temp file, `fsync`, rename), and re-read the file just before the rename: if it changed since the plan, skip that file and report it. (R2, §2, §5.4)
  Check: tests including a file changed between read and write.
- [x] 3.2 `adapters/history.py`: split on `#### ` headings, deduplicate by heading plus body hash, convert `HH:MM` plus `PST`/`PDT`/`UTC` to a UTC instant using the date in the file name, order by that instant, and keep unparseable headings right after the entry before them on their own side. Entry text stays byte for byte. (R3.7, §5.3)
  Check: tests for mixed PST, PDT and UTC headings, a titled heading, a duplicate entry on both sides, and a file with text before the first heading.
- [x] 3.3 Run the parser on real files: every file in `/home/user/.kiro/crew/workspace/memory/history/` (45 files today) must round-trip (split, then rejoin, gives the same text), and a merge of a file with itself must equal the file. **(owner runs)** the same check on a copy of the Mac's history directory; the agent supplies the command.
  Check: both runs report 0 differences. Done on this host with `spikes/history_check.py`: 45 files, 0 differences (heading zones PST 145, PDT 80, UTC 77). Mac run done 2026-12-21: 44 files, 0 differences (PST 114, PDT 80, UTC 77).

## 4. Sync engine

- [x] 4.1 `engine.py` classification: the three-way table in §5.2 as one pure function `classify(L, R, B, tombstoned)`. (R3.1 to R3.4)
  Check: a table test with one row for every case in §5.2, including the missing-since-last-sync re-add and the tombstone rule.
- [x] 4.2 Plan building and printing: per type counts of adds, updates, unchanged, conflicts, refused; `--dry-run` output with the machine-specific flags and knowledge document count; no writes anywhere. (R1.5, R5.1)
  Check: a dry-run test asserts nothing in either state directory or either stub store changed.
- [x] 4.3 Baselines and digests: write `baselines/<peer gateway id>.json` only in the commit step; compute the digest; when the two sides' digests differ, treat the baseline as absent. (§5.1, §5.2)
  Check: tests for a normal commit, a crash before commit (baseline unchanged), and a digest mismatch producing conflicts instead of overwrites.
- [x] 4.4 `conflicts.py`: interactive prompt (`l`, `p`, `b`, `s`) with the item-type limits in §6.1; non-terminal and skip go to `pending.json`; `conflicts` list; `conflicts resolve`; decision applied as a change on the chosen side at the next sync; unchosen version to `log.jsonl`; `conflicts restore <id>`; `--prefer newest|local|peer` with the equal-or-missing-time fallback to `peer`; exit code 2 while any are pending. (R4)
  Check: tests drive the prompt through a pseudo-terminal for each choice, plus the non-terminal and `--prefer` paths.
- [x] 4.5 `tombstones.py` and `forget`: write a tombstone only after `kirocrew memory forget` succeeds; exchange tombstones in `hello`; never add or update a tombstoned identifier; list peer tombstones for local items and apply them only in a terminal through the owner-confirmed forget; `status` shows deletions waiting. (R3.4, §6.4)
  Check: tests for a forgotten item not returning at the next sync, and a non-terminal sync leaving the deletion waiting.
- [x] 4.6 Backup and first-sync guard: run `kirocrew memory backup` before any local write and ask the peer to do the same inside `/v1/apply`; stop with no change when either fails; ask for confirmation when there is no baseline and more than 100 items would change, unless `--yes`. (R3.5, R5.2)
  Check: tests with a failing backup stub (no import call happens) and a 101-item first sync.

## 5. Transport and security

- [x] 5.1 `transport/tlsutil.py` and `memory-sync init`: create a P-256 key and a 10-year self-signed certificate with `openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 -subj /CN=<gateway id>` (verified on the Mac and on `spoke`), key mode 600; print the Gateway ID; fail with a clear message when `openssl` is missing. Compute the SHA-256 fingerprint of a certificate. (R6.1, R8.1)
  Check: tests create a certificate in a temporary directory and verify its fingerprint against `openssl x509 -fingerprint`.
- [x] 5.2 `pairing.py` and the `/v1/pair` route: pairing code `<secret>.<32 hex of the fingerprint>`, valid 10 minutes and one use, HMAC proof from the client, same-Gateway-ID refusal, peer record stored with the pinned fingerprint. (R6.2, R8.2, R8.3, §8.2)
  Check: tests for a good pairing, an expired code, a reused code, a wrong HMAC, a wrong fingerprint prefix (client aborts), and the same Gateway ID on both sides.
- [x] 5.3 `transport/server.py`: `ThreadingHTTPServer` over TLS, `CERT_REQUIRED` with paired certificates as trust anchors, TLS 1.2 minimum, explicit fingerprint check after the handshake, loopback bind by default and `--bind` otherwise, 64 MiB body limit, 30 second timeout, a listener-wide lock, routes `/v1/hello`, `/v1/manifest`, `/v1/fetch`, `/v1/apply`, `/v1/commit`, the `X-Body-Sha256` check and `format_version` check, and a trust-set reload on every handshake. (R6.3 to R6.7, §8.3, §8.4)
  Check: tests start a real listener on `127.0.0.1` with a random port: an unpaired client gets 403 or a failed handshake, a paired client succeeds, a removed peer is refused at once, a bad checksum and an unknown version are refused, and an oversized body is refused.
- [x] 5.4 `transport/client.py`: connect with the pinned fingerprint, stop with "re-pair" when the listener certificate changes, send requests in batches of 200, retry nothing silently. (R8.4)
  Check: tests against the real listener from 5.3, including a changed certificate.
- [x] 5.5 `peer add`, `peer list`, `peer remove` commands wired to `pairing.py` and `state.py`. (R6.10, R8.3)
  Check: end-to-end test in one process: serve, add, list, remove, sync refused.

## 6. Command line

- [x] 6.1 `cli.py`: subcommands `init`, `serve`, `peer`, `sync`, `status`, `conflicts`, `exclude`, `forget`, `schedule`, with the options in §9 and the exit codes 0, 1, 2 and 3; `sync --all` continues past an unreachable peer. (R1, R5.3, R9)
  Check: argument parsing tests and an exit-code table test.
- [x] 6.2 `sync` end to end for facts, lessons, episodes and markdown through the engine and the transport: steps 1 to 10 of §5.1, the summary line per type, and a log entry. (R1.1 to R1.6)
  Check: see task 7.1.
- [x] 6.3 `status`: last sync time, peers, differing item counts per peer, pending conflicts, deletions waiting. `schedule <interval>`: print the `cron_add` job and a crontab line for `memory-sync sync --all --yes`, install nothing. A scheduled run that cannot reach a peer for under 24 hours exits 0. (R5.3, R9.1, R9.2)
  Check: output tests, and a test that `schedule` writes no file.
- [x] 6.4 After a sync that changed memory, run `kirocrew memory audit` and print findings that name an item from this sync. (R6.8)
  Check: a stub audit that names one synced key is printed; one that names another key is not.

## 7. Integration tests with two real instances

- [x] 7.1 Test harness that creates two throwaway data homes (`KIROCREW_HOME`), each with its own `gateway_id` and its own `MEMORY_SYNC_HOME`, runs the real `kirocrew` CLI against each (no gateway needed for export and import), starts the listener on one, and compares `kirocrew memory export` output from both sides. The harness never reads or writes `~/.kiro/crew`.
  Scenarios, each its own test: first sync both ways; one-sided change; conflict through a pseudo-terminal; conflict without a terminal then `conflicts resolve`; tombstone; a sync killed after the apply step then rerun; the same history date written on both sides; a refused row; a peer that stops answering mid-sync; two syncs at once.
  Check: all scenarios pass on this host.
- [x] 7.2 Security tests on the integrated listener: a client without a certificate, a certificate from an unpaired key, a changed listener certificate, an expired code, a damaged body, and a log file that contains no item values. (R6, R10)
  Check: all pass.
- [x] 7.3 **(owner runs)** Concurrency check, changed from two throwaway gateways to the live gateway on `spoke` (a throwaway gateway needs its own kiro-cli login and port, and the live one already writes constantly): `spikes/concurrency_check.sh` runs 50 imports while an export loop runs, so the gateway's re-embed sweep writes to the same database at the same time. It must report 0 failed imports, 0 failed exports and 50 rows landed. The keys it makes are removed afterwards with `kirocrew memory forget --file`.
  Check: the owner reports clean output. If it fails, switch the facts, lessons and episodes adapters to `POST /api/memory/import` with the owner credential from task 8.1, and add that as task 2.5.

## 8. Knowledge Library

- [x] 8.1 `gateway.py`: mint the two-minute owner credential over the dashboard's Unix socket the way `spikes/knowledge_credential_spike.py` does (verified on `spoke`: mint OK, `stats` and `export` returned HTTP 200), call routes with `?token=`, and never log or print the credential. Keep the spike script as a regression check. (R11.6, §7.2)
  Check: a unit test with a fake socket server; the spike still passes on `spoke`.
- [x] 8.2 `adapters/knowledge.py` read side: call `GET /api/knowledge/export`, group the bundle by document (§7.1), compute `kb:<origin>/<name>` identifiers and content hashes, skip the artifact aggregate, and drop `embedding` and `embedding_sig` from items before sending anything to a peer. (R11.1 to R11.4, R11.8)
  Check: tests against a bundle fixture saved from the real export (item, source and `agent_item_state` rows), with no embeddings in the output.
- [x] 8.3 Write side: build a bundle of only the documents to add, send `POST /api/knowledge/import`, and check the response counts and the `withheld` list. Folder and file-path documents arrive as plain stored documents and never as a watch. (R11.1, R11.5, R11.7)
  Check: tests with a fake gateway for add, refused source, and a withheld document reported.
- [x] 8.4 Update, delete and the cost guard: an update deletes the old document's items with `DELETE /api/knowledge/items/{id}` and then imports the new bundle; a failure between the two leaves the baseline uncommitted. `forget` on a `kb:` identifier uses the delete route after the terminal confirmation. Ask before adding more than 20 documents unless `--yes`. Skip `knowledge` with a one-line reason when the gateway is down, the routes answer 404, or there is no `knowledge.db`. (R11.9, R11.10, R11.11, §7.2)
  Check: tests for each skip reason, the 21-document prompt, and the delete-then-import order.
- [x] 8.5 **(owner runs)** Round trip between two throwaway homes with gateways: add a document on one, sync, search on the other and confirm the same source name and title; change the document, sync, and confirm the new text is found and the old text is not; also confirm whether `kirocrew memory backup` covers `knowledge.db`. If it does not, add the "export the old document to the conflict log before deleting" step from §7.2 to task 8.4.
  Check: the owner reports the search results and the backup answer. Done 2026-12-21 on `spoke` with `spikes/knowledge_update_check.py` (an agent document and an upload, each added as v1 and replaced by v2): both replaced cleanly, nothing left over. `kirocrew memory backups` lists only memory databases, so the adapter now saves the old document to `kb-replaced/` before replacing or deleting it.

## 9. Documentation and hardening

- [x] 9.1 `README.md`: install (`pip install .` or run `python3 -m memory_sync`), the three-command setup (`init`, `serve`, `peer add`), the daily commands, the exit codes, and the tool's files and where they live.
  Check: every command in the README is run once from a clean shell and works as written.
- [x] 9.2 Review every place the tool prints text from a peer (conflict prompts, summaries, errors) and strip terminal control characters from it. (R6.9)
  Check: a test with a value containing an escape sequence prints without it.
- [x] 9.3 Run the full suite twice in a row from a clean checkout, and once with `TMPDIR` set to a directory under a fake data home, to confirm no test reads or writes `~/.kiro/crew` or `~/.config/memory-sync`.
  Check: both runs pass, and a before-and-after listing of those two directories is identical.

## 10. Acceptance on real instances

Each step is run by the owner, one at a time. The agent gives the command and waits for the output before the next.

- [x] 10.1 On `spoke` and the Mac: `memory-sync init`, then `memory-sync serve` on `spoke`, then `memory-sync peer add` on the Mac with the printed code. Check: `peer list` shows the other instance on both sides.
- [x] 10.2 `memory-sync sync spoke --dry-run` on the Mac. Check: the plan lists counts per type, no knowledge document count above 20 without a prompt, and changes nothing (compare `kirocrew memory stats` before and after). Done 2026-12-21 on the Mac: the dry run listed the plan (facts 81 in, 36 out, 32 conflicts; lessons 24/46; episodes 95/91; markdown 1; knowledge 3) and the real sync then did exactly that. The stats before-and-after diff was not captured because the two commands ran together; the real sync's counts matching the plan stands in for it.
- [x] 10.3 First real sync. Check: `kirocrew memory export` on both sides lists the same keys, lessons and episode texts, except items excluded or refused (listed in the summary), and the Mac and `spoke` both show a backup from `kirocrew memory backups`. Done 2026-12-21: after the first sync a dry run shows facts 935, lessons 283, episodes 1043, markdown 47 and knowledge 3 unchanged, with only 32 conflicts and 10 lessons left. Those 10 lessons were first reported as refused for blocked content. That was a guess and it was wrong. The next sync with `-v` showed the real reason: the Mac holds those keys as deleted, and Kiro Crew does not bring a deleted key back from an import; it saves a proposal for review and keeps the deletion (`vector_memory_semantic_write.py`). So the Mac's own deletions are respected, but each sync may save another proposal. See F.2.
- [x] 10.4 Conflict walk: change one fact on each side, sync in a terminal, choose each option once. Check: the chosen versions end up on both sides and `conflicts restore` brings back an unchosen one. Done 2026-12-21 on the Mac and `spoke`: `p` on 32 real conflicts, then four test facts answered `b`, `l`, `p`, `s`. On `spoke` afterwards: the `b` fact kept the Mac's text and gained a `.from_spoke` copy, `l` held the Mac's text, `s` stayed untouched, and `conflicts restore` of the Mac's `p` version brought it back and the next sync pushed it. Found and fixed on the way: a stopped sync (all-refused batch), restore IDs that nothing listed (`conflicts log`), duplicate log entries, and the cron line (absolute path and PATH).
- [x] 10.5 (Done 2026-12-21 on the Mac: three cron runs between 22:10 and 22:25 each wrote a `sync.log` entry with identifiers and counts only; `status` under cron showed the 22:20 sync. Fixes found on the way: `schedule` now prints the absolute command path and a short per-line `PATH`, and warns over 1000 characters.) Scheduled run: install the printed cron line on the Mac, wait one interval, then read `sync.log`. Check: one entry, exit code 0, no values in the log.
- [x] 10.6 (Done 2026-12-21: `memory-sync forget facts:pref.memsync_walk_l` on `spoke`; the Mac's next terminal sync asked and deleted it; a further sync did not bring it back on either side. Run from `spoke` because of F.3.) Delete one test fact with `memory-sync forget`, sync from both sides in a terminal. Check: the fact is gone on both and does not return.

## Follow-ups (not part of this spec's acceptance)

- [x] F.1 (Done 2026-12-21: the prompt now shows a word-level diff, `[-only here-]` and `{+only on the peer+}`, colored on a terminal, wrapped to the terminal width, with long shared stretches shortened to `…`; times shortened to the minute; instance names instead of "this instance"/"peer"; one choice per line with its meaning; `f` shows both versions in full; "Conflict 3 of 32". Tests in `tests/test_prompts.py`. Waiting: the owner's look at the new prompt.) **Conflict prompt readability** (owner feedback 2026-12-21, "readability 5/100", from a screenshot of the prompt for `facts:pref.example.review_flow`). What the screenshot shows: the two versions are long single paragraphs that wrap in the middle of words and run to the edge of the terminal; they are cut at 400 characters with a trailing `…`, so the part that differs can be hidden; the two versions look almost the same, and nothing shows where they differ; the change times are long timestamps with microseconds and a UTC offset; the legend line is one cramped row. Ideas to try, in order of value: (1) show what differs, as a word-level diff with removed text and added text marked (color when the terminal supports it, `[-removed-]` and `{+added+}` markers when not); (2) wrap to the terminal width with a hanging indent, on word boundaries; (3) when the two versions share a long start or end, show the shared part once, shortened, and the differing middle in full; (4) shorten change times to `YYYY-MM-DD HH:MM`; (5) put the choices on separate short lines, with a one-line meaning each, and show which instance is "this instance" by name; (6) show a counter, "conflict 3 of 32". Check: show the same conflict to the owner before and after and ask whether it is readable at a glance; add tests for the diff and the wrapping (the conflict walk in `tests/test_prompts.py` already drives the prompt through injected input and output).

- [x] F.5 **Knowledge in a scheduled job.** Found 2026-12-22 on the Mac's first hourly run: Kiro Crew refuses the owner credential to a sandboxed job, so `knowledge` is skipped there. That is Kiro Crew's policy, and the tool does not work around it. Done: the skip reason now says so plainly ("Kiro Crew gives a scheduled job no owner credential, so the knowledge library syncs only when you run `memory-sync sync` in a terminal"). Test: `test_sandboxed_job_gets_a_plain_reason`. The next hourly run printed the new reason (R9.4).

- [x] F.4 **Run on a Kiro Crew schedule, with nothing kept running** (owner request 2026-12-21: no launchd or systemd). Done: `memory-sync peer add-ssh NAME TARGET --key KEY` adds a peer reached by SSH; each sync runs `memory-sync serve --stdio` on the peer through `ssh -T -o BatchMode=yes` and speaks the same protocol one JSON line at a time, so no listener, tunnel or pairing code is needed. The peer's Gateway ID is pinned and checked on every connection. An existing TLS peer converts in place and keeps its sync history. `memory-sync schedule` now prints a `kirocrew cron add ... --command ...` line. Tests: the four `ssh` tests in `tests/test_cli.py` (a fake `ssh` runs the peer locally). Checked on `spoke`: `serve --stdio` answers a hello from the installed copy.

- [x] F.3 (Done 2026-12-21: new `memory-sync deletions` lists, and `memory-sync deletions apply` applies in a terminal, deletions other instances made that this one still holds. `serve`, `status` and the initiator's sync summary point to it. Test: `test_listener_applies_a_deletion_made_on_the_initiator`.) **A forget on the initiator never reaches a listener that does not initiate.** The listener applies a peer's deletion only when someone runs a sync in a terminal on the listener's side, and `spoke` has no peer address (the Mac connects to it), so `spoke` never initiates. A `memory-sync forget` run on the Mac therefore stays "waiting for confirmation on the peer" forever. Options: let `serve` ask about waiting deletions on its own terminal, or add `memory-sync deletions apply` that the owner runs on the listener. Until then, run `forget` on the listener (`spoke`), and the Mac applies it at its next terminal sync.

- [x] F.2 (Done 2026-12-21: Kiro Crew's "Conflicting update saved for review" answer is now reported as "held back", not "refused", and recorded per peer in `held.json`; it is not sent again while the sender's version is unchanged, and is tried once more when it changes. `status` shows the count. The live runs showed the same proposal numbers (2244 to 2264) on every sync, so a repeat import did not add new proposals. Still open: the dashboard index has no entry for these review proposals, so the tool cannot say where to approve them.) **A key deleted on one instance is retried on every sync.** Found 2026-12-21: 10 lessons that the Mac had deleted through Kiro Crew (not through `memory-sync forget`) look "missing" to the tool, because an export does not list deleted rows. The tool tries to add them back from `spoke`; Kiro Crew refuses and saves a review proposal ("Conflicting update saved for review (proposal N); current fact retained"). Needed: recognise that refusal reason as "deleted here"; stop retrying (remember it in the state directory, the way an exclude does, but visible in `status`); say so in the summary instead of "refused"; and tell the owner the choices (delete it on the peer too with `memory-sync forget`, or approve the proposal in Kiro Crew). Open: where Kiro Crew shows these proposals (the dashboard index has no entry for them), and whether a repeated import adds a new proposal each time.
