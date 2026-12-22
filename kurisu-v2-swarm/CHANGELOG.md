# Changelog — kurisu-v2-swarm

## 2026-12-22 (runner) — phase-orchestrating runner

- `run-swarm.sh` extended into a phase-orchestrating runner:
  `--planner` launches a `swarm-planner` session on the default
  (largest-context) seat first and waits for its swarm plan to land
  on the board (`--planner-seat`, `--planner-timeout`, default 600s)
  before launching workers; `--solo` dispatches a single `swarm-solo`
  session (one seat, no board/worktree); `--cleanup <run-id>`
  removes a run's worktrees, branches, and run directory.
- `resolve_seat` hoisted before the solo dispatch; solo log directory
  is created up front.

## 2026-12-22 — planner + solo modes

- **New `swarm-planner` agent** (read-only, primary): runs on the
  default seat — the largest-context one, intended for user
  interaction. Reads the objective + board, decomposes it across the
  whole swarm (per-seat pieces sized to each slot's context limit,
  disjoint file scopes, dependencies, per-piece verification, reviewer
  queue), and posts one swarm plan to the board. Never edits files.
- **New `swarm-solo` agent** (primary): single-seat work with no
  board, no reviewer queue, no identity/room bookkeeping — direct
  session with the user, same verify-independently discipline.
- **Workers now claim their planner-assigned piece** from the swarm
  plan instead of self-selecting; they wait for a planner plan (or an
  explicit assignment in their first instruction) before deep work.
- **Plugin** injects a solo-specific discipline for `swarm-solo`
  (no board rules) and the full board discipline for the other
  `swarm-*` agents.

## 2026-12-21 (round 2) — second review pass

- **Runner:** seats take `provider:model` form (per-seat model ids, so one
  run can span different models — e.g. strata qwen4 + twil); `--model` is
  now a fallback only. `usage()` range fixed after header growth.
- **node-model-mcp:** `strata_set_member` now rolls back on *any* failure
  (scale-to-0, target scale-up, LB repoint), not just not-Ready; the
  `_wait_gpus_freed` kubectl call is guarded against transient failures;
  `sd_server_set` scale failures return an error dict instead of raising.
- **setup.sh:** `--swarm-home` is canonicalized to an absolute path (relative
  values broke the generated config from other cwds).
- **selftest.sh:** new fake-opencode argv test proving per-seat
  `provider:model` lands in each session's `--model`.

## 2026-12-21 (later) — multi-room boards

- **Board rooms:** every board tool (`board_post` / `board_read` /
  `board_wait` / `board_status`) now takes a `board` parameter (default
  `"default"`). Rooms are independent message streams with independent
  per-agent read cursors in the same DB file, so two objectives can run
  concurrently on one machine without seeing each other's traffic. Empty
  board names are rejected. `runner/run-swarm.sh` gained `--board NAME`
  (or `$SWARM_BOARD`) and pins the room in each session's first prompt;
  agent files and the swarm-team plugin now reference the room alongside
  the agent identity. `selftest.sh` covers room isolation (post/read/wait/
  status per room, default board unaffected). Docs: `ARCHITECTURE.md`
  board protocol, `GETTING-STARTED.md` §4.

## 2026-12-21 — initial portable release

First publication of the harness as a standalone, GitHub-ready tree
(sibling of `kurisu-harness/`). Extracted from the working build and
sanitized to the publishing standard: no lab-specific information, no
security information, site values as `CHANGE_ME` / documentation-range
placeholders, validated at install time.

- **Core (portable, cluster-free):** `board-mcp/` (shared message board —
  SQLite WAL, per-agent read tracking, stateless-per-call design following
  the kurisu-todo session-leak lesson), `agents/` (swarm-worker,
  swarm-reviewer; wake checklist + SmolSwarm working discipline; site-
  specific `model:` pins and operator names removed), `plugin/swarm-team/`
  (OpenCode V2 `Plugin.define` context hook injecting the standing
  discipline into every `swarm-*` model call), `runner/run-swarm.sh`
  (per-session git worktrees, seats round-robin, headless `opencode run`;
  generalized: `--seats`/`--model` parameters replace hard-coded seat
  names, opencode binary discovered, no lab hostnames).
- **Config strategy:** `config/base.opencode.jsonc` template with
  `@@TOKEN@@` placeholders; `setup.sh` (new) collects seats interactively
  (or `SWARM_SEATS` non-interactively), probes each endpoint, optionally
  wires lab-layer extras, generates `~/.config/opencode/opencode.jsonc`
  (backing up any existing config) and installs the agent files.
  `config/providers.example.jsonc` documents the provider-entry shape.
- **`selftest.sh` (new):** board MCP round-trip on a temp DB (post / unread
  tracking / peek / wait / status / kind validation), generated-config
  JSONC parse + unsubstituted-token check, runner syntax, agent presence,
  opencode integration probe.
- **`lab/` (optional layer, sanitized):** `node-model-mcp/` (kubectl-backed
  GPU-node model control — every site value moved to env vars with generic
  defaults; `example.env` template), `providers.strata.jsonc` (strata seat
  template incl. the DNS-rebinding-guard and `enable_thinking` quirks),
  `hindsight.snippet.jsonc` (remote memory MCP, key via
  `{env:HINDSIGHT_TENANT_KEY}`), `vm/` (KubeVirt + cloud-init recipe with
  the hard-won gotchas: top-level `ssh_pwauth`, `defer: true` write_files,
  raw-PVC fs_setup/mount ordering; SSH keys as placeholders).
- **Docs:** `README.md`, `INSTALL.md` (secrets-first + site-configuration
  table), `docs/GETTING-STARTED.md` (single provider → full swarm),
  `docs/ARCHITECTURE.md` (components, board protocol, seat model,
  isolation, plugin-vs-agent-file split), `docs/LAB-DEPLOYMENT.md`
  (reference recipe, placeholders only).
- Licensed under the repository root BSD 2-Clause `LICENSE`.
