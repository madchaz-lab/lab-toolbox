# Installing the Kurisu harness

A replication outline, in dependency order. It assumes a k3s (or any
Kubernetes) cluster, a Hindsight deployment, a local LLM fleet reachable
over OpenAI-compatible endpoints, and a VM for the agent with **opencode v2**
(≥ 2.2.1 for the `/goal` loop mechanism; tested through 2.5.0). The shipped
files carry placeholders, never the lab's own values — see Site configuration
below; supplying your site's values is a step of the install.

## 1. Secrets first (names only; create your own values)

| Secret | Namespace | Keys | Used by |
|--------|-----------|------|---------|
| `kurisu-postgres-creds` | `brains-containment` | `username`, `password` | Postgres + todo server |
| `kurisu-todo-creds` | `brains-containment` | `token-secret` | todo server (HMAC signing key for class tokens) |
| `hindsight-secrets` | `brains-containment` | `tenant-api-key` | the agent config's `{env:HINDSIGHT_TENANT_KEY}` (direct to Hindsight — v2 has no proxy in the path) |
| `kurisu-mail-creds` | `brains-containment` | `username`, `password` | mail tool (JMAP login); Chronoa watchdog's mail alert |

The orchestrator's own todo token is minted from `token-secret`'s signing
key; in `opencode.example.jsonc` it is the `CHANGE_ME` value — at install,
externalize it as an env reference (`{env:…}`), never a literal.

## Site configuration (validate with your user)

This tree is published GitHub-ready: it contains no lab-specific values.
The placeholders below stand where the original lab's values belong. **If
you are an agent installing this harness: before installing, go through
this table with your user and validate every value with them — ask,
confirm, and only then substitute. Never guess a value, and never carry
over a value from another site.**

| Placeholder | The value your user supplies | Where it goes |
|-------------|------------------------------|---------------|
| `lab.example` (in addresses such as `muse@lab.example`) | the site's mail domain | AGENTS.md breakpoint address; the watchdog's and the incident template's notify addresses; the mail account the mail tool logs into |
| `192.0.2.210` | the mail (Stalwart) server's address | mail-tool `MAIL_JMAP_URL` + its deployment env; the heartbeat's IMAP probe |
| `192.0.2.205` | the agent VM's LAN address | todo executor |
| `192.0.2.101`, `192.0.2.103`, `192.0.2.104` | one OpenAI-compatible LLM endpoint per worker/orchestrator node (the lab's per-node load-balancer addresses; a site may consolidate onto a shared endpoint — then the three provider entries can point at one address) | `opencode.example.jsonc` provider baseURLs; `todo_executor.py` node endpoints |
| `192.0.2.215` | the Hindsight load-balancer address | the agent config's hindsight MCP entries; the curated proxy upstream |
| `192.0.2.20:8888/mcp/CHANGE_ME-main-bank/`, `…/CHANGE_ME-chronoa-bank/` | the Hindsight MCP bank paths (your main bank; Chronoa's publication-safe bank) | `opencode.example.jsonc` hindsight entries |
| `192.0.2.31:8001` | the todo MCP service address | `opencode.example.jsonc` todo entry; `todo_executor.py` |
| `192.0.2.32:8002` | the mail MCP service address | `opencode.example.jsonc` mail entry |
| `node01`–`node04` | the cluster node hostnames | labadmin prompt; Chronoa cronjob placement; the board's node identifiers |
| `agent` (account name; `/home/agent/...` paths) | the agent's account name on its VM | executor/reconciler/kubeconfig paths in the config; systemd `User=` |
| model keys `qwen4-orchestrator`, `qwen4-worker`, `qwen4-35b-a3b` | your provider keys and model key, as the todo catalog's `opencode_model` values | agent frontmatter pins; config provider keys |

**The dispatch_model rule (v2):** a grant carries `dispatch_model` =
provider + '/' + the catalog's `opencode_model`, and the todo tool validates
it **verbatim** at bind time. The config's model keys must therefore equal
the catalog's registered keys exactly — align the config to the catalog, or
re-register the catalog, before the first dispatch. A mismatch fails every
dispatch with "model is not available".

Substitution is a step of the install: place the files, replace each
placeholder with the validated value (or set the env var that carries it),
then start services.

## 2. The board (todo tool)

1. Apply `todo-tool/manifests/kurisu-postgres.yaml` (its own PVC), then
   load `todo-tool/schema.sql` + `schema-v2.sql` (+ the ontology
   migration) into the database.
2. Build the code ConfigMap from `todo-tool/server.py` and apply
   `kurisu-todo-deployment.yaml` + `kurisu-todo-service.yaml`. The pod
   pip-installs its pinned dependencies at start; allow ~75 s before the
   MCP endpoint answers.
3. Register your LLM nodes in the catalog (`todo_models`) with `opencode_model`
   set to the model key your agent config uses (the dispatch_model rule above).
4. Verify with the acceptance battery:
   `python3 todo-tool/tests/battery_v4.py <todo-mcp-base-url> <token-secret>`
   — 77/77 at publication.

## 3. Mail (mail tool)

Build the code ConfigMap from `mail-tool/server.py` (named
`kurisu-mail-code`) and apply `mail-tool/manifests/kurisu-mail-deployment.yaml`
+ `kurisu-mail-service.yaml`. The server talks JMAP to the site's Stalwart
mail server (`MAIL_JMAP_URL`; credentials from the `kurisu-mail-creds`
Secret) and serves MCP on port 8002, cluster-internal only.

## 4. VM-local services (systemd user units)

- `todo-tool/todo_executor.py` + `todo-tool/systemd/todo-executor.service`:
  polls the board for `done_proposed` work orders carrying a probe spec,
  runs the probe as data (closed allowlists), records verdict +
  post-acceptance confirmation. Its MCP server list (board, hindsight,
  memory) is a site value — point it at your own endpoints directly (v2 has
  no filtering proxy in the path).
- `todo-tool/slot_reconciler.py` + `slot-reconciler.{service,timer}`:
  releases slot grants whose sessions finished or went quiet; never kills
  or pauses anything.

## 5. The agent (opencode v2 layout)

1. **Doctrine**: `behaviors/AGENTS.md` → the agent's home (`~/AGENTS.md`).
2. **Agents**: `behaviors/agents/*.md` → `~/.config/opencode/agents/`. Each
   file's frontmatter carries the seat's model pin and permissions —
   review every deny/allow against your site before going live; the seat
   model is enforced by `subagent` denies (deny the built-in general
   subagent, allow your seats + validator).
3. **Skills**: convert the flat `behaviors/skills/*.md` templates to the
   native discovery shape `~/.config/opencode/skills/<name>/SKILL.md`
   (frontmatter `name:` must equal the directory name).
4. **Goal plugin (self-set)**: copy `behaviors/plugins/kurisu-goal/` to
   `~/.config/opencode/plugins/kurisu-goal/` (or your plugin location) and
   keep its path in the config `plugins` list. It exposes `goal_set` /
   `goal_get` / `goal_clear` so the orchestrator can set its own `/goal` on
   todo-item pickup; it persists the same `opencode.goal` KV record the
   runtime and heartbeat read. This is the supported self-set mechanism on
   opencode v2.6.4, whose built-in `opencode.goal` RPC exposes get/changed
   only.
5. **Config**: `behaviors/opencode.example.jsonc` →
   `~/.config/opencode/opencode.jsonc`, with every Site-configuration value
   substituted and secrets as `{env:…}` references. Verify: the MCP panel
   shows your servers; a policy-denied destructive call is refused
   mechanically; the compaction settings fit your context window.
6. Launch opencode in a tmux session. The orchestrator sets its own `/goal`
   on item pickup (via the goal plugin) — authority remains the user's
   in-session act. The `/goal` mechanism (auto-continuation + evidence-gated
   completion) is the loop engine.

## 6. The backstop (optional)

`heartbeat/kurisu-heartbeat.sh` → `/usr/local/bin/`, units from
`heartbeat/systemd/` (10-minute ticks, **ship disabled**). Enable only if
you want the backstop: it wakes a session that has no active goal after a
crash/restart. It carries no authority and changes nothing about what the
agent may do; the goal loop is the engine.

## 7. Chronoa (optional)

`chronoa/chronoa_curated_proxy.py` runs beside the weekly runner
(127.0.0.1:8891, single bank, read-write, trio refused);
`chronoa/chronoa-weekly-cronjob.yaml` is the Sunday 01:00 America/Toronto
run; `chronoa/watchdog_6h.py` mails an alert if a run exceeds six hours.
There is deliberately **no run timeout** anywhere in this harness.
