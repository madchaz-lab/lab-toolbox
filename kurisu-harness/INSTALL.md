# Installing the Kurisu harness

A replication outline, in dependency order. It assumes a k3s (or any
Kubernetes) cluster, a Hindsight deployment, and a VM for the agent with
opencode v2.3.2. The shipped files carry placeholders, never the lab's own values — see Site configuration below; supplying your site's values is a step of the install.

## 1. Secrets first (names only; create your own values)

| Secret | Namespace | Keys | Used by |
|--------|-----------|------|---------|
| `kurisu-postgres-creds` | `brains-containment` | `username`, `password` | Postgres + todo server |
| `kurisu-todo-creds` | `brains-containment` | `token-secret` | todo server (HMAC signing key for class tokens) |
| `hindsight-secrets` | `brains-containment` | `tenant-api-key` | filtering proxy clients (the agent's `{env:HINDSIGHT_TENANT_KEY}`) |
| `kurisu-mail-creds` | `brains-containment` | `username`, `password` | mail tool (JMAP login); Chronoa watchdog's mail alert |

The orchestrator's own todo token is minted from `token-secret`'s signing
key; in `opencode.example.json` it is the `CHANGE_ME` value.

## Site configuration (validate with your user)

This tree is published GitHub-ready: it contains no lab-specific values.
The placeholders below stand where the original lab's values belong. **If
you are an agent installing this harness: before installing, go through
this table with your user and validate every value with them — ask,
confirm, and only then substitute. Never guess a value, and never carry
over a value from another site.**

| Placeholder | The value your user supplies | Where it goes |
|-------------|------------------------------|---------------|
| `lab.example` (in addresses such as `muse@lab.example`) | the site's mail domain | AGENTS.md mail addresses; the watchdog's and the incident template's notify addresses; the mail account the mail tool logs into |
| `192.0.2.210` | the mail (Stalwart) server's address | mail-tool `MAIL_JMAP_URL` + its deployment env; the heartbeat's IMAP probe |
| `192.0.2.205` | the agent VM's LAN address | todo executor |
| `192.0.2.206` | the load-balancer address of the llama endpoints | opencode provider baseURLs; todo executor |
| `192.0.2.215` | the Hindsight load-balancer address | filtering proxy + curated proxy upstreams; todo executor |
| `node01`–`node04` | the cluster node hostnames | labadmin prompt; Chronoa cronjob placement |
| `agent` (account name; `/home/agent/...` paths) | the agent's account name on its VM | heartbeat, reconciler and executor paths; systemd `User=` |

Substitution is a step of the install: place the files, replace each
placeholder with the validated value (or set the env var that carries
it), then start services.

## 2. The board (todo tool)

1. Apply `todo-tool/manifests/kurisu-postgres.yaml` (its own PVC), then
   load `todo-tool/schema.sql` + `schema-v2.sql` (+ the ontology
   migration) into the database.
2. Build the code ConfigMap from `todo-tool/server.py` and apply
   `kurisu-todo-deployment.yaml` + `kurisu-todo-service.yaml`. The pod
   pip-installs its pinned dependencies at start; allow ~75 s before the
   MCP endpoint answers.
3. Verify with the acceptance battery:
   `python3 todo-tool/tests/battery_v4.py <todo-mcp-base-url> <token-secret>`
   — 77/77 at publication.

## 3. Mail (mail tool)

Build the code ConfigMap from `mail-tool/server.py` (named
`kurisu-mail-code`) and apply `mail-tool/manifests/kurisu-mail-deployment.yaml`
+ `kurisu-mail-service.yaml`. The server talks JMAP to the lab's Stalwart
mail server (`MAIL_JMAP_URL`; credentials from the `kurisu-mail-creds`
Secret) and serves MCP on port 8002, cluster-internal only.

## 4. VM-local services (systemd user units)

- `todo-tool/todo_executor.py` + `todo-tool/systemd/todo-executor.service`:
  polls the board for `done_proposed` work orders carrying a probe spec,
  runs the probe as data (closed allowlists), records verdict +
  post-acceptance confirmation.
- `todo-tool/slot_reconciler.py` + `slot-reconciler.{service,timer}`:
  releases slot grants whose sessions finished or went quiet; never kills
  or pauses anything.
- `hindsight-filtering-proxy/filtering_proxy.py` +
  `hindsight-filtering-proxy/systemd/kurisu-filtering-proxy.service`:
  listens on 127.0.0.1:8892, forwards `/mcp/<bank>/` paths to the
  Hindsight MCP endpoint, refuses the destructive trio everywhere and all
  write verbs on the `chronoa-singlebank` path.

## 5. The agent

1. Place `behaviors/AGENTS.md` in the agent's home, the prompts from
   `behaviors/agents/` and skills from `behaviors/skills/` where the
   config expects them, and adapt `behaviors/opencode.example.json`
   (model providers/endpoints, the todo token, the tenant-key env var).
2. Launch opencode in a tmux session. The config's per-bank hindsight
   entries appear in the MCP panel once connected.

## 6. The backstop

Install `heartbeat/kurisu-heartbeat.sh` to `/usr/local/bin/` and enable
the **system** units in `heartbeat/systemd/` (10-minute ticks). The
heartbeat is a backstop: it wakes an idle orchestrator when the board
holds work; it carries no authority and changes nothing about what the
agent may do.

## 7. Chronoa (optional)

`chronoa/chronoa_curated_proxy.py` runs beside the weekly runner
(127.0.0.1:8891, single bank, read-write, trio refused);
`chronoa/chronoa-weekly-cronjob.yaml` is the Sunday 01:00 America/Toronto
run; `chronoa/watchdog_6h.py` mails an alert if a run exceeds six hours.
There is deliberately **no run timeout** anywhere in this harness.
