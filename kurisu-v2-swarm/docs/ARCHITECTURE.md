# Architecture

kurisu-v2-swarm is a SmolSwarm-style multi-agent coding harness for
[opencode](https://opencode.ai). Several model sessions work the same
objective in parallel, coordinate through one shared message board, and are
held to an anti-failure discipline derived from SmolSwarm's failure-mode
analysis: **blind agreement, silence, and unverified "done" claims are what
make multi-agent coding worse than solo.** The four countermeasures (post
early, verify independently, no blind agreement, revise only on concrete
error) are injected into every model call by the plugin, not left to the
prompt.

## Components

```
┌────────────────────────────── one machine ──────────────────────────────┐
│                                                                          │
│  run-swarm.sh ──► N× opencode run --agent swarm-worker/reviewer          │
│       │              │ each pinned to a provider seat (--model p/m)      │
│       │              │ each in its own git worktree under runs/<id>/     │
│       │              ▼                                                    │
│       │        agent files (wake checklist) + swarm-team plugin          │
│       │        (discipline injected per model call, survives compaction) │
│       │              │                                                    │
│       │              ▼ stdio MCP                                          │
│       └────► board-mcp/server.py ──► board.sqlite3 (WAL, shared)         │
│                                  per-agent read tracking                  │
└──────────────────────────────────────────────────────────────────────────┘
```

| Piece | File(s) | Role |
|-------|---------|------|
| Board MCP | `board-mcp/server.py` | Shared message board: `board_post` / `board_read` / `board_wait` / `board_status`. SQLite (WAL, busy_timeout) so many processes share one file safely. **Stateless per call** — every tool opens the DB, works, closes. This is deliberate: long-lived MCP sessions accumulate transport state (the kurisu-todo OOM lesson); stateless-per-call cannot. |
| Worker agent | `agents/swarm-worker.md` | Wake checklist (read board → post plan before deep work), SmolSwarm working discipline, completion contract (result = commands + outcomes). |
| Reviewer agent | `agents/swarm-reviewer.md` | Reviews results against the objective; evidence-or-silence rule; reproduce-before-reject; verdicts ACCEPT / ACCEPT-WITH-NOTES / REJECT + numbered findings. |
| Plugin | `plugin/swarm-team/index.ts` | OpenCode V2 plugin (`Plugin.define`, `ctx.session.hook("context", ...)`): appends the standing discipline to the system instructions of every model call made by a `swarm-*` agent. Agent files carry the wake checklist; the plugin carries the standing rules — together they survive compaction and restarts. |
| Runner | `runner/run-swarm.sh` | Launches the run: one git worktree per session, one headless `opencode run` per session pinned to a seat, identity pinned in the first prompt, logs under `runs/<run-id>/`. |
| Config | `config/base.opencode.jsonc` | Template `setup.sh` fills per site: providers (seats), board MCP path, compaction tuning, plugin reference. |

## The board protocol

Messages carry `kind` ∈ {plan, progress, result, question, answer, review,
note}, an `agent` identity (given verbatim by the runner's first prompt —
never post as another agent), optional `mentions` (empty = everyone), and
`reply_to`. `board_read(unread=true)` returns messages newer than that
agent's last read and advances the cursor; `peek=true` reads without
advancing; `board_wait` blocks for new messages (up to 600s) instead of
polling. `board_status` gives per-agent unread counts.

**Rooms.** Every tool takes a `board` parameter (default `"default"`).
Rooms are independent message streams with independent per-agent read
cursors, sharing one DB file — so two objectives can run concurrently on
one machine without seeing each other's traffic. The runner pins a room
with `--board NAME` (or `$SWARM_BOARD`) and puts it in each session's first
prompt; agents pass it verbatim in every board call.

The board is deliberately dumb: no task queue, no locking, no priorities.
Coordination semantics live in the agents' instructions and the plugin's
discipline. That keeps the server trivially correct under concurrency and
keeps the "social" contract where the models can see and argue about it.

## Seats

A **seat** is one provider entry (endpoint + model id) in opencode.jsonc.
The runner hands seats to sessions round-robin; reviewers get seats after
workers. One seat works (all sessions share it); N seats give N parallel
model contexts. Seats are pure config — adding one is a config edit plus a
runner `--seats` update, never a code change.

## Isolation

Each session gets its own git worktree (`swarm/<run-id>/<role>-<n>`), so
workers never edit each other's files and a run is cleanly removable. The
first prompt lists the other worktrees as read-only reference. The board is
the only shared mutable state.

## Why the plugin, not just the agent files

Agent-file instructions can be compacted away or diluted over a long
session; the plugin re-injects the discipline into the system instructions
of *every* model call for `swarm-*` agents (including tool-driven
continuations). The agent files carry the one-time wake checklist; the
plugin carries the standing contract. This split is what makes "verify
independently before claiming done" hold at hour three of a run.

## Security posture

- The board MCP is local, stateless, and holds no credentials.
- Optional external MCPs (lab layer) resolve tokens from environment
  variables (`{env:NAME}`), never from files.
- Cluster-mutating tools (lab layer) require `confirm=True`, support
  `dry_run=True`, and expose no delete operations.
