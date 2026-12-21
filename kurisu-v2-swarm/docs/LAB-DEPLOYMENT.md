# Lab deployment (reference recipe)

How the harness is deployed in its home lab. This is a **recipe with
placeholders**, not a runbook for a specific site — every site value is a
`CHANGE_ME` or a `192.0.2.x` documentation-range placeholder, validated with
the user at install time per the publishing standard
([`../kurisu-harness/PUBLISHING.md`](../../kurisu-harness/PUBLISHING.md)).

## Topology

```
┌─ k3s cluster ─────────────────────────────────────────────────────┐
│  GPU nodes (strata fleet)                                         │
│    nodeNN ── strata inference seats (OpenAI-compatible /v1)       │
│    nodeMM ── image-generation server (optional)                   │
│  hindsight memory service (optional)                              │
│  KubeVirt VM: kurisu-v2-swarm-vm  ← the harness runs here         │
│    6 vCPU / 12Gi Guaranteed, root DV + home PVC, SSH via LB       │
└───────────────────────────────────────────────────────────────────┘
```

- **Seats**: each strata node serves one model seat. Strata has two quirks
  the harness must respect: a DNS-rebinding guard (403s service DNS names —
  connect by IP host; probes need `-H "Host: localhost:8080"`) and
  server-injected reasoning effort (send
  `chat_template_kwargs: {enable_thinking: false}` or use the config
  variants). Shape: [`../lab/providers.strata.jsonc`](../lab/providers.strata.jsonc).
- **VM**: provisioned from [`../lab/vm/`](../lab/vm/) — blank by design
  (fresh opencode + scaffold config); the harness and seats are filled in by
  `setup.sh` after first boot.
- **Memory (optional)**: hindsight MCP, bank per swarm, tenant key from
  `{env:HINDSIGHT_TENANT_KEY}`. Shape:
  [`../lab/hindsight.snippet.jsonc`](../lab/hindsight.snippet.jsonc).
- **Cluster model control (optional)**: `lab/node-model-mcp` lets agents
  inventory/switch which member is active on each GPU node, with
  confirm-gated mutations and a scale-to-0-first handoff. Env template:
  [`../lab/node-model-mcp/example.env`](../lab/node-model-mcp/example.env).

## Deployment order

1. Provision the VM (`lab/vm/`, apply order in `lab/vm/README.md`).
2. SSH in, install opencode (cloud-init already does), clone this repo.
3. `./setup.sh` — fill seats (strata endpoints from the fleet inventory),
   optionally hindsight + node-models. Validate every value with the user.
4. `./selftest.sh` — must pass before any swarm runs.
5. Smoke one session, then scale to a full swarm
   ([`GETTING-STARTED.md`](GETTING-STARTED.md) §3–4).

## Operational notes

- **GPU capacity is exclusive**: `nvidia.com/gpu` requests are the only
  mutual exclusion on a strata node. Any new GPU workload is a *swap* —
  something must scale to 0 first. The node-model MCP's switch procedure
  implements the clean scale-to-0-first handoff; never scale up over a
  running member.
- **VM lifecycle**: halted VMs resume with a merge patch back to
  `runStrategy: Always`; disks and the home PVC are retained across halts.
- **Cycle scripts**: if your lab has cluster start/stop/reboot cycles that
  halt guests, add this VM to their guest lists — a harness VM left behind
  in a cycle is a stray guest.
- **Secrets**: the hindsight tenant key and any cluster kubeconfig live only
  on the VM (env file mode 600 / `~/.kube/config`), never in the repo or in
  any committed file.
