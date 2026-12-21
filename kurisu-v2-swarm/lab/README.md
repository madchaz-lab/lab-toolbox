# lab/ — the lab layer (optional)

Everything in the harness core (`board-mcp/`, `agents/`, `plugin/`, `runner/`,
`config/`, `setup.sh`, `selftest.sh`) is portable and cluster-free: one
OpenAI-compatible provider is enough to run a swarm. This folder holds the
**optional** pieces that connect the swarm to a specific infrastructure
stack. Nothing here is required; the harness works without it.

| Thing | What it is | When you want it |
|-------|-----------|------------------|
| `node-model-mcp/` | MCP server that inventories and switches which model member is active on each GPU node of a Kubernetes cluster (scale-to-0-first handoff, LB repoint, `/v1/models` verification). Mutating tools require `confirm=True`; no deletes are exposed. | Your swarm sits next to a cluster of GPU inference nodes and you want the agents to (carefully) manage them. |
| `providers.strata.jsonc` | Provider-entry template for a strata GPU fleet, including the two strata quirks (IP-host requirement / `Host: localhost:8080` probe header, `enable_thinking:false`). | Your seats are strata servers. |
| `hindsight.snippet.jsonc` | Hindsight memory MCP entry (remote), key resolved from `{env:HINDSIGHT_TENANT_KEY}` — never stored in files. | You run hindsight and want the swarm to remember across sessions. |
| `vm/` | KubeVirt recipe: VM + home PVC + cloud-init Secret (with the cloud-init gotchas baked in) + SSH LoadBalancer. | You provision the harness VM on KubeVirt. |

## Site values

Every file here carries `CHANGE_ME` placeholders where the original site's
values belong (node names, IPs, ports, namespaces, storage classes, SSH
keys). Per the publishing standard, validate each value with your user before
use — see [`../INSTALL.md`](../INSTALL.md). No secret values (keys, tokens,
passwords, hashes) appear in any form anywhere in this repo; runtime tokens
are referenced as `{env:NAME}`.
