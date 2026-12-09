# kurisu-harness

The operating harness for **Makise Kurisu**, the Madchaz lab's orchestrator
agent (opencode v2, running on her own VM, directing specialist seats
against a Kubernetes homelab). Published 2026-11-22 at batch 10; updated
**2026-12-09 to the v2 state** — the redesign that re-based the whole harness
on the opencode v2 runtime and the lab's local strata model fleet — so the
setup can be replicated or rebuilt from scratch: code, schemas, manifests,
systemd units, agent definitions, skills, and the full agent config shape,
with every credential replaced by a placeholder or an environment reference.
The same standard covers every lab-specific value — mail domain, service
addresses, node hostnames, the agent account name: none appear in this tree.
They are install-time configuration, inventoried in `INSTALL.md` (Site
configuration); the full publishing standard is `PUBLISHING.md`.

## What v2 changed

- **The loop engine is now the runtime's `/goal` mechanism** (opencode
  v2.2.1+): auto-continuation, post-turn progress review, and evidence-gated
  completion ("complete requires verified evidence"). The hand-rolled
  dispatch-loop prose of v1 is gone; `pause`/`resume`/`clear` map onto
  stand-down / halt / breakpoint.
- **Safety moved from a sidecar into the runtime.** The hindsight filtering
  proxy (`hindsight-filtering-proxy/`, deleted in this tree) is replaced by
  opencode policy/permission denies — binary `tool.use` denies on the
  destructive memory trio, per-seat `mcp.use` scopes, `subagent` denies that
  make the seat model mechanical. Enforcement lives in config, in code, not
  in prose the model must remember.
- **One memory bank, not nine.** Tags (`craft`/`world`/`conversation`)
  replace bank boundaries; everyone retains. Chronoa's bank stays separate
  (read-only to Kurisu) as a two-way contamination line.
- **Agent files with per-seat identity**: model pins, permissions, and tool
  scopes live in each agent's frontmatter; skills are native
  (`<name>/SKILL.md`); doctrine is a 278-line doctrine-and-capabilities
  document, not a compliance rulebook.
- **The heartbeat is a backstop, never the engine** — it wakes goal-less
  sessions after a crash/restart and nothing more. It ships disabled.

## Components

| Path | What it is |
|------|------------|
| `todo-tool/` | The board: a 4-level todo tool (project / task / step / work order) as an MCP server over Postgres. HMAC class tokens (orchestrator / step-owner / worker / validator / executor), mutation revisions with CAS, template registry, the **slot grant** (one running worker per GPU node, granted by the tool), the model catalog with `dispatch_model` (the verbatim opencode model string a grant authorizes — never composed client-side), a VM-local **executor** that grades declared probes against the deployed system, and deny-only guards (probe, audit, destructive). The MCP transport is stateless HTTP (no session accumulation). `server.py` is the whole server; `tests/battery_v4.py` is its acceptance battery; `class_crossing_recipe.py` is the raw-HTTP fallback client. |
| `mail-tool/` | The mailbox: an MCP server for email on the site's Stalwart mail server, over JMAP, cluster-internal only. Verbs: list / search / get / send / reply / move, plus `mail.mark_read`. Credentials come from the `kurisu-mail-creds` Secret; the mail domain appears nowhere in the shipped code. |
| `behaviors/` | The behavior layer: `AGENTS.md` (the v2 doctrine — authority, verification culture, enablement principles), `agents/` (orchestrator, seven specialist seats, validator — each with model pin + permission frontmatter), `skills/` (board, memory, dispatch, cluster-ops — flat templates; install converts them to the native `<name>/SKILL.md` discovery shape), and `opencode.example.jsonc` (the full v2 config shape: providers, MCP entries, policies, permissions, compaction — secrets as `CHANGE_ME` / `{env:…}` references). |
| `heartbeat/` | A systemd timer + script that wakes the orchestrator when a session has no active goal after a crash/restart. Backstop only; ships disabled. |
| `chronoa/` | Support for Chronoa's weekly paper: her **curated proxy** (single-bank, read-write, trio refused — her harness side, a separate codebase), the 6-hour run watchdog (mail alert, never a kill), and the `chronoa-weekly` CronJob manifest. |

## How it fits together

The orchestrator session runs under a goal ("work the board until no
actionable item remains or a breakpoint is surfaced"). She dispatches through
the todo tool: every dispatch takes a slot grant (one running worker per
node) carrying the grant's `dispatch_model` verbatim. Workers execute
work-order-bound orders under their own goals; closures are per-element and
validator-gated; declared probes are graded by the executor against the live
system, and validation refuses until the verdict and the post-acceptance
confirmation agree. Memory lives in one Hindsight bank (chronoa's separate,
read-only), with the destructive verbs denied at the runtime policy layer.
madchaz authorizes in-session; email never authorizes; breakpoints escalate
to him by name. There is deliberately no task timeout anywhere — free winter
compute makes long runs cheap, and legitimate work takes as long as it
takes.

See `INSTALL.md` for the replication order and the secrets inventory
(names only — values are never committed, per the repo convention).

## AI Attribution

This harness was designed with madchaz and built by Muse (Muse Spark,
Meta) acting as his directing/building agent during the 2026-11-21/22
build, with the lab's local models running the orchestrator it describes.
The v2 redesign and cutover (2026-12-08/09) were directed by madchaz and
built with his opencode agents and the lab's own qwen4 strata fleet. Human
direction and acceptance: madchaz.
