# kurisu-v2-swarm

A SmolSwarm-style multi-agent coding swarm for
[opencode](https://opencode.ai), and the new version of the Kurisu harness.
Several model sessions work the same objective in parallel — one per model
*seat* — and coordinate through one shared message board under a standing
anti-failure discipline: **post early, verify independently, no blind
agreement, revise only on concrete error.**

Bootstrap path: **one OpenAI-compatible provider is enough to start**; add
seats to scale the swarm. Nothing cluster-specific is required — the
lab-layer extras (GPU-cluster model control, hindsight memory, KubeVirt VM
provisioning) live in [`lab/`](lab/) and are optional.

## Quickstart

```bash
git clone <this repo> && cd kurisu-v2-swarm
./setup.sh          # installs venv, collects seats, writes opencode.jsonc
./selftest.sh       # board round-trip + config + runner checks
opencode run --agent swarm-worker \
  "You are worker-1. Call board_status, then post a plan."
```

Full walkthrough (single provider → full swarm):
[`docs/GETTING-STARTED.md`](docs/GETTING-STARTED.md).

## What's inside

| Path | What it is |
|------|------------|
| `board-mcp/` | Shared message board MCP server (SQLite, stateless-per-call): `board_post` / `board_read` / `board_wait` / `board_status` |
| `agents/` | `swarm-worker`, `swarm-reviewer`, `swarm-planner` (read-only, swarm-wide decomposition) and `swarm-solo` (single-seat, no board) agent files |
| `plugin/swarm-team/` | OpenCode V2 plugin — injects the standing discipline into every model call of `swarm-*` agents, so it survives compaction |
| `runner/run-swarm.sh` | Launches a run: one git worktree + one headless session per worker/reviewer, seats round-robin |
| `config/` | Config template (`setup.sh` fills it) + provider-entry shape |
| `setup.sh` / `selftest.sh` | Interactive installer / verification |
| `docs/` | Getting started, architecture, lab-deployment recipe |
| `lab/` | Optional lab layer: cluster model control MCP, strata provider template, hindsight snippet, KubeVirt VM recipe |

## Design in one paragraph

Workers and reviewers each get their own git worktree and share one SQLite
board (WAL, per-agent read tracking). The board is deliberately dumb — no
task queue, no locking; coordination semantics live in the agents and the
plugin. The plugin re-injects the collaboration contract into every model
call, which is what keeps "verify before claiming done" true at hour three
of a run. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Publishing

This tree is published GitHub-ready under the publishing standard of
[`../kurisu-harness/PUBLISHING.md`](../kurisu-harness/PUBLISHING.md): no
lab-specific information, no security information in any form, changelog
entry in the same push, install instructions current with every site value
validated by the installing agent. All site values are `CHANGE_ME` /
documentation-range placeholders — see [`INSTALL.md`](INSTALL.md).

## License

BSD 2-Clause — see the repository root [`LICENSE`](../LICENSE).
