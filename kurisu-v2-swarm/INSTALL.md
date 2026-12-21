# Installing kurisu-v2-swarm

This tree is published GitHub-ready: it contains no lab-specific values.
The placeholders below stand where the original site's values belong.
**If you are an agent installing this harness: before installing, go through
this table with your user and validate every value with them — ask, confirm,
and only then substitute. Never guess a value, and never carry over a value
from another site.**

## 1. Secrets first (names only; create your own values)

The core harness needs **no secrets**. Optional pieces reference tokens from
the environment, never from files:

| Secret (name only) | Used by | How it reaches runtime |
|--------------------|---------|------------------------|
| `HINDSIGHT_TENANT_KEY` | hindsight memory MCP (`lab/hindsight.snippet.jsonc`) | `export` in the user's shell profile (mode 600) or provision-time injection; config carries only `{env:HINDSIGHT_TENANT_KEY}` |
| kubeconfig | `lab/node-model-mcp` (cluster model control) | `KUBECONFIG` env path to the user's own kubeconfig; never committed |

No password, token, key, or hash value ever appears in this tree, in any
encoding, in any file.

## 2. Site configuration (validate with your user)

| Placeholder | The value your user supplies | Where it goes |
|-------------|------------------------------|---------------|
| `CHANGE_ME` (seats) | seat provider ids, base URLs, model ids, context windows | `setup.sh` prompts → generated `~/.config/opencode/opencode.jsonc`; shape in `config/providers.example.jsonc`, strata shape in `lab/providers.strata.jsonc` |
| `192.0.2.x` (anywhere) | your site's IPs (strata seats, hindsight, SSH LB, control plane) | `lab/providers.strata.jsonc`, `lab/hindsight.snippet.jsonc`, `lab/vm/*.yaml` |
| `CHANGE_ME_NAMESPACE` | the Kubernetes namespace | `lab/vm/*.yaml`, `lab/node-model-mcp/example.env` (`SWARM_NS`) |
| `CHANGE_ME_STORAGECLASS` | your StorageClass for VM disks | `lab/vm/kurisu-v2-swarm-vm.yaml` |
| `CHANGE_ME_NODE` | the node with spare capacity for the VM | `lab/vm/kurisu-v2-swarm-vm.yaml` (`nodeSelector`) |
| `CHANGE_ME_OPERATOR_PUBLIC_KEY` | the operator's SSH public key(s) | `lab/vm/kurisu-v2-swarm-cloudinit.yaml` (`ssh_authorized_keys`) |
| `nodeNN` / `dbNN` | your site's GPU node names and short ids | `lab/node-model-mcp/example.env` (`SWARM_STRATA_NODES`, `SWARM_MEMBER_PREFIX`, `SWARM_LB_TEMPLATE`) |
| `swarm` (VM user) | your site's VM user name | `lab/vm/*.yaml` |
| `CHANGE_ME_BANK` | the hindsight bank name | `lab/hindsight.snippet.jsonc` |

Project identity (`kurisu-v2-swarm`, the agent names, the board protocol) is
preserved and is not a placeholder.

## 3. Install

Core (any machine with opencode + python3):

```bash
git clone <this repo> && cd kurisu-v2-swarm
./setup.sh                 # interactive; --non-interactive with SWARM_SEATS
./selftest.sh              # must pass before any swarm runs
```

Details and the single-provider → full-swarm walkthrough:
[`docs/GETTING-STARTED.md`](docs/GETTING-STARTED.md).

Lab layer (only if your site matches — optional):

1. **Strata seats**: fill `lab/providers.strata.jsonc` per the table above;
   feed the seats to `setup.sh`. Respect the two strata quirks (IP-host
   requirement + `Host: localhost:8080` probes; `enable_thinking:false`).
2. **Cluster model control**: copy `lab/node-model-mcp/example.env`, fill
   the node map, wire via `setup.sh` (or manually into the config). Keep
   `confirm=True` gating; never expose deletes.
3. **Hindsight memory**: add `lab/hindsight.snippet.jsonc` to the config's
   `mcp.servers`; export `HINDSIGHT_TENANT_KEY`.
4. **KubeVirt VM**: apply `lab/vm/` per `lab/vm/README.md`, then run steps
   above inside the VM.

## 4. Validate the install

- `./selftest.sh` — board round-trip, config sanity, runner syntax, agents.
- One smoke session: `opencode run --agent swarm-worker "You are worker-1.
  Call board_status, then post a plan."` — the agent must read the board and
  post a plan before working.
- For lab deployments: [`docs/LAB-DEPLOYMENT.md`](docs/LAB-DEPLOYMENT.md).

## 5. Uninstall / reset

- Remove the generated config backup path printed by `setup.sh`, or delete
  `~/.config/opencode/opencode.jsonc` and `~/.config/opencode/agents/swarm-*.md`.
- Delete `$SWARM_HOME` (default: the repo checkout; `venv/`, `board/`,
  `runs/` are gitignored) for the venv, board DB, and run history. Runs
  leave git worktrees + `swarm/<run-id>/*` branches in the target repo —
  cleanup commands are printed by `run-swarm.sh`.
