---
name: cluster-ops
description: Site-local maintenance tooling — graceful cluster stop/start and the full reboot cycle, plus the UPS load-shedding trigger. Read before any whole-cluster maintenance window or when diagnosing an unexplained cluster stop.
---

# Cluster ops — graceful stop, start, and full reboot cycle

SITE-LOCAL skill: the scripts live in `~/bin` on the orchestrator VM
(payloads in `~/bin/cluster-ops`); they are not part of the published
harness. Node names, deployment names, and VIPs below are site values —
substitute the lab's. Built 2026-12-04; the reboot cycle was live-fired
the same day (first fire aborted safely on a gate bug, fixed; second fire
ran end to end).

> Stale-fact note (2026-12-08): the v1 version of this skill referenced the
> llama-server deployments and their 10021-10024 endpoints. Those were
> undeployed 2026-12-06; inference is the strata deployments
> (`strata-prod-<node>-...`). The cycle mechanics are unchanged; the
> workloads it scales are named generically below. The VM's `~/bin`
> scripts carry the same debt and are updated on the VM (VM-owned).

## The one command

    ~/bin/cluster-reboot.sh [--dry-run] [--yes]

Without `--yes` it asks you to type REBOOT. Run it only on madchaz's
direction (patching windows). It takes the WHOLE cluster down: every node
reboots. Typical full cycle: 15-45 minutes (the inference nodes' model
load is the long tail).

Phases:
1. Preflight: Ceph health ok, PGs active+clean, all nodes Ready. Any
   failure stops before anything changes.
2. Halt the other guest VMs. This VM is never halted in this phase.
3. Set Ceph freeze flags: noout, norecover, norebalance, nobackfill.
4. Scale every Ceph client in the inference namespace to zero and wait for
   the pods to terminate (virt-launcher pods are excluded from this wait by
   design — this VM's own launcher is up until the final step).
5. Arm one transient systemd unit per host via a privileged pod (nsenter):
   agent nodes reboot on a timer; the control-plane node runs the host
   script (waits until >=3 nodes NotReady, 15-min cap, then stops k3s and
   reboots). The control-plane node's pod also installs the wake service +
   script: at its next boot it patches this VM back to runStrategy Always
   and waits for the VMI to run.
6. Verify all units registered ("Running as unit" in each pod log). If any
   unit fails to arm: cancel everything, unset the flags, scale the
   workloads back, restore the guests to Always. No node reboots.
7. Write the marker `~/.cluster-cycle-active`, print the timeline, halt
   this VM (detached, ~10s later).

On this VM's next boot, `cluster-cycle-resume.service` (enabled) sees the
marker and runs `~/bin/cluster-start.sh`, appending to
`~/cluster-ops-start.log`. A clean finish clears the marker.

## The halves

    ~/bin/cluster-stop.sh [--dry-run]
    ~/bin/cluster-start.sh [--dry-run]

Both idempotent. `cluster-stop.sh` is phases 1-4 plus the self-halt.
`cluster-start.sh`: wait nodes Ready (900s) — Ceph gate (quorum, all OSDs
up/in, PGs active+clean; aborts WITHOUT unsetting flags if Ceph is not
clean) — unset flags (noout last) — scale the inference deployments up with
a per-node endpoint wait (a timeout is a warning, not an abort) — scale the
rest — guests back to Always — Hindsight probe — summary.

## After any cycle, verify

- `kubectl get nodes`: all Ready.
- `ceph -s` via the rook-ceph-tools pod: quorum, all OSDs up/in, PGs
  active+clean; `ceph osd dump` shows none of the four freeze flags.
- Every inference endpoint answers `/v1/models` (site VIPs; the strata
  members report their ctx and `[text, image]` modalities). A pod in
  StartError with "failed to initialize NVML: Driver/library version
  mismatch" means that node's kernel module does not match the updated
  userspace driver — the node needs a reboot; do not chase it pod-side.
- Hindsight answers (its probe port returns 401 unauthenticated — that is
  healthy).
- VMIs Running; `~/.cluster-cycle-active` gone.
- Host units, if needed: `journalctl -u cluster-reboot-<node>-<cycle>` on
  the host; the control-plane node's wake log is `/var/log/cluster-wake.log`
  on that node.

## Rules

- Never run cluster-reboot.sh while the marker exists.
- Never run it without madchaz's direction; it is a maintenance-window
  tool, not a fix for a single bad pod.
- If a cycle aborts, read the printed reason and the REMAINING PODS list
  before retrying; the abort already restored the cluster side.
- Patching workflow this enables: host updates on all nodes first, then one
  cycle. The 2026-12-04 lesson: apt can update the NVIDIA userspace on all
  hosts while the old kernel module keeps running — every GPU pod then
  fails at its next start, fleet-wide, until the nodes reboot.

## UPS on-battery trigger (2026-12-04)

The lab's UPS pairs run NUT: the USB-attached host serves upsd, and
`ups-trigger.service` on THIS VM watches both instances
(`~/bin/ups-trigger.sh`, config `~/bin/ups-trigger.conf`, log
`~/ups-trigger.log`). On a sustained on-battery event (30s), the trigger
sheds the inference load FIRST — it scales the inference deployments to
zero, because the GPU draw is what a UPS cannot carry — then runs
`~/bin/cluster-stop.sh --force` for the graceful stop. The hosts power
themselves off at low battery through their own upsmon. The design is
load-shedding, not full-load carry: the UPS only carries the shutdown glide.

The trigger ships DISARMED: it fires for real only when the arm file
`~/bin/ups-trigger.armed` exists (madchaz arms it). Disarmed, a confirmed
event is logged as WOULD FIRE and nothing executes. An unreachable upsd
never fires it. If you ever find the cluster stopped and `~/ups-trigger.log`
shows FIRING, that was a power event, not a fault — the bring-up path is
`cluster-start.sh` as usual (Ceph may still be recovering; see
`--force-ceph` there and `--force` here).
