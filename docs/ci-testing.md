# CI tests

| Job | What it runs | When |
| --- | --- | --- |
| `unit` | `python run_tests.py` (stub Kiro Crew and fake gateway), `node --check` on the page | every PR and push to main |
| `ui` | `tests/ui`: the page `ui/dist/index.mjs` mounted in jsdom with React 19 against a scripted fake of the plugin API. Covers setup, roles (hub, spoke, both), sync now, the large-first-sync confirm, error and busy states, conflict word diff and bulk choice, deletes, held back, and that peer text is never rendered as HTML. | every PR and push to main |
| `soak-smoke` | `python -m tests.bench.soak` at 500 facts, 500 episodes, 1 MB document | every PR and push to main |
| `soak` (`soak.yml`) | the same benchmark at 20,000 facts, 20,000 episodes, 300 markdown files, an 8 MB document; uploads the numbers as an artifact | nightly and on demand |

Run locally: `cd tests/ui && npm ci && npm test`, and `python -m tests.bench.soak`.

## What the soak benchmark checks

- Both instances end up equal and a second sync changes nothing.
- The batch splits into parts of at most 512 KiB, none lost; an item larger than a part is reported as too large.
- No endpoint call runs past 300 s and the first sync stays under the 600 s spoke lease.
- Peak memory of the process stays under `SOAK_MAX_RSS_MB`.

It runs against the stub Kiro Crew, so the memory and time figures describe this tool's own work (snapshot, diff, split, apply). They say nothing about the gateway's memory or CPU, and the 300 s and 600 s limits are checked against the stub's speed, not a real gateway's import time.

## Why there is no two-gateway job in GitHub Actions

The issue asks for two real Kiro Crew gateways linked by Remote Crew. That cannot run unattended in GitHub Actions today:

1. Each gateway needs `kiro-cli`, which must be signed in per machine with a Builder ID device flow. That flow needs a person to approve it in a browser; there is no token to put in a secret.
2. Remote Crew links are made from Settings on the hub and need the spoke to be reachable over a tunnel the owner sets up, and the spoke needs an owner credential for the Knowledge routes. Neither is available to a hosted runner.
3. Memory Sync is installed as a Crew app, which the gateway's trust gate asks a person to approve.

Two gateways on one runner would still need items 1 and 3, so this does not become feasible by running both on the same machine. The nearest checks that do run are the stub-based engine tests (two `FakeInstance` homes synced through the real engine and endpoint code) and the contract tests for the `kirocrew` CLI. A real two-machine run stays a manual acceptance step (spec tasks 10.1 to 10.6). If Kiro Crew gains a non-interactive login (an API key or service token), a nightly job can be added.
