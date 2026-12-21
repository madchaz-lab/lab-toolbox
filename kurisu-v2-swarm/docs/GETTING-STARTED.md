# Getting started — single provider to full swarm

This guide bootstraps the harness on any machine with an OpenAI-compatible
model endpoint. No cluster access is needed; the lab-layer extras in `lab/`
are optional and come last.

## 0. Prerequisites

- **opencode** (v2 or newer): `curl -fsSL https://opencode.ai/install | bash`
- **python3** (3.10+) and **git**
- At least one model endpoint that speaks OpenAI-compatible `/v1`
  (llama.cpp, vLLM, strata, Ollama's `/v1`, …). Note its **base URL**, the
  **model id** it serves (`curl <baseURL>/models`), and its **context window**.

## 1. Install

```bash
git clone <this repo> && cd kurisu-v2-swarm
./setup.sh
```

`setup.sh` walks you through, validating each value with you as it goes:

1. finds opencode and python3;
2. creates the runtime venv (fastmcp) under `$SWARM_HOME` — by default the
   repo checkout itself, so config, venv, board and run history live
   together; pass `--swarm-home DIR` to keep them separate;
3. asks for your **seats** (providers): id, base URL, model id, display
   name, context window. **One seat is enough to start.** Each seat is
   probed (`GET /models`, warn-only);
4. optionally wires the lab-layer extras (cluster model control, hindsight
   memory) — skip both for the first run;
5. writes `~/.config/opencode/opencode.jsonc` from
   `config/base.opencode.jsonc` + your answers (an existing config is backed
   up first), and installs the two agent files into
   `~/.config/opencode/agents/`.

Non-interactive:

```bash
SWARM_SEATS='seat1|http://192.0.2.10:8080/v1|my-model|My seat|131072' ./setup.sh --non-interactive
```

## 2. Verify

```bash
./selftest.sh
```

Checks: board MCP round-trip on a temp database (post / unread tracking /
peek / wait / status / kind validation), generated-config sanity, runner
syntax, installed agents, and that opencode sees the board server.

## 3. Smoke one session (single provider)

```bash
opencode run --agent swarm-worker \
  "You are worker-1. Call board_status, then post a plan for a 3-line hello-world in Python."
```

Expected: the agent reads the board, posts a `plan`, does the work, posts a
`result` with the commands it ran and their output. That single session
already exercises the full collaboration surface — the board is the same
machinery a whole swarm uses.

## 4. Scale to a full swarm

Add seats (re-run `./setup.sh` and answer "add another seat?"), then:

```bash
./runner/run-swarm.sh -w 3 -r 1 \
  --seats "seat1 seat2 seat3" --model my-model \
  --project ~/repos/myapp \
  "Fix the flaky auth tests in pkg/auth and make them deterministic"
```

What happens:

- one git **worktree per session** under `$SWARM_HOME/runs/<run-id>/`
  (workers and reviewers never touch each other's files);
- one headless `opencode run` per session, pinned to a seat round-robin
  (`--seats` entries are provider ids exactly as they appear in your config;
  with one seat, all sessions share it);
- all sessions share the board SQLite file; the **swarm-team plugin**
  injects the collaboration discipline (post early, verify independently, no
  blind agreement, revise only on concrete error) into every model call, so
  the rules survive compaction;
- pass `--board <name>` (default `default`) to run this swarm in its own
  board room — rooms are independent streams in the shared DB, so two swarms
  can run concurrently without seeing each other's traffic;
- logs: `tail -f $SWARM_HOME/runs/<run-id>/worker-*.log`; board:

```bash
sqlite3 "$SWARM_HOME/board/board.sqlite3" \
  "SELECT id,agent,kind,substr(body,1,80) FROM messages ORDER BY id DESC LIMIT 20;"
```

Cleanup when a run ends (the script prints the exact commands): remove the
worktrees and delete the `swarm/<run-id>/*` branches.

## 5. Optional: lab layer

Only after the core swarm works:

- **strata seats** — see [`../lab/providers.strata.jsonc`](../lab/providers.strata.jsonc)
  for the provider shape and the two strata quirks;
- **cluster model control** — `lab/node-model-mcp/` (env template in
  `example.env`); mutating tools require `confirm=True`;
- **hindsight memory** — `lab/hindsight.snippet.jsonc`; the tenant key is
  `{env:HINDSIGHT_TENANT_KEY}`, never in files;
- **KubeVirt VM provisioning** — `lab/vm/`.

## Troubleshooting

| Symptom | Check |
|---------|-------|
| `board` tool errors in a session | `./selftest.sh`; the config's board `command`/`SWARM_BOARD_DB` paths must be absolute and point at the same db file for every seat |
| Model calls 403/401 | The seat's base URL / key; for strata-style engines with a DNS-rebinding guard, the request must use an IP host (opencode does when `baseURL` is an IP) |
| `UnexpectedAdmissionError`-style churn when switching seats | Not applicable to the core harness; only relevant to `lab/node-model-mcp` (its scale-to-0-first procedure handles it) |
| Agent posts under the wrong identity | The runner's first prompt pins the board identity; make sure you launch via `run-swarm.sh`, not a hand-rolled `opencode run` |
