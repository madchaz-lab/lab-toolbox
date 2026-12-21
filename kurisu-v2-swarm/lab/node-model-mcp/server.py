#!/usr/bin/env python3
"""Cluster model control — MCP server (stdio, kubectl-backed).

Controls which model/workload runs on each GPU node of a Kubernetes cluster.
Written for the kurisu-v2-swarm lab (a k3s fleet of strata inference
deployments), but every site-specific value is an environment variable, so
it works against any cluster whose model deployments follow a naming scheme.

Tools
-----
  node_models_list    inventory: model members per node (replicas, GPU
                      requests, annotations), load-balancers + endpoints,
                      image-generation server state
  strata_set_member   switch the ACTIVE member on a node: scale the current
                      member to 0, wait for the GPUs to free, scale the
                      target to 1, wait Ready, repoint the Service selector,
                      optionally verify via /v1/models
  sd_server_set       image-generation server on/off (only if SWARM_SD_DEPLOY
                      is set)
  strata_lb_status    LB selector/endpoints per node + live /v1/models probe

Safety model
------------
- Mutating tools (strata_set_member, sd_server_set) require confirm=True and
  refuse to run without it; they also accept dry_run=True to preview actions.
- No delete operations are exposed at all.

Environment
-----------
  KUBECONFIG                 kubeconfig path (default: ~/.kube/config)
  SWARM_NS                   namespace (default: ai-swarm)
  SWARM_STRATA_NODES         JSON map node-name -> short-id, e.g.
                             {"node01":"db01","node02":"db02"} (default:
                             {"node01":"n1","node02":"n2","node03":"n3"})
  SWARM_MEMBER_PREFIX        deployment-name prefix of switchable members
                             (default: strata-prod-)
  SWARM_LB_TEMPLATE          Service name template, {short} substituted
                             (default: strata-lb-{short})
  SWARM_SD_DEPLOY            image-generation deployment name; empty
                             (default) disables sd_server_set
  SWARM_PROBE_HOST_HEADER    Host header for /v1/models probes (default:
                             localhost:8080 — required by engines with a
                             DNS-rebinding guard that 403s service names)
  SWARM_MIN_GPUS             minimum GPUs a member must request to be
                             switchable (default: 2 — members below this are
                             refused; set to 1 for single-GPU fleets)

Site values (node names, prefixes, LB names) are validated with your user at
install time — see INSTALL.md. Nothing secret lives here; the kubeconfig is
read from KUBECONFIG at runtime.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

from fastmcp import FastMCP

KUBECONFIG = os.environ.get("KUBECONFIG", str(Path.home() / ".kube" / "config"))
NS = os.environ.get("SWARM_NS", "ai-swarm")

# Nodes whose members this tool may switch, mapped to their short id.
STRATA_NODES = json.loads(os.environ.get(
    "SWARM_STRATA_NODES", '{"node01":"n1","node02":"n2","node03":"n3"}'))
MEMBER_PREFIX = os.environ.get("SWARM_MEMBER_PREFIX", "strata-prod-")
LB_TEMPLATE = os.environ.get("SWARM_LB_TEMPLATE", "strata-lb-{short}")
SD_DEPLOY = os.environ.get("SWARM_SD_DEPLOY", "")
PROBE_HOST_HEADER = os.environ.get("SWARM_PROBE_HOST_HEADER", "localhost:8080")
MIN_GPUS = int(os.environ.get("SWARM_MIN_GPUS", "2"))

mcp = FastMCP("node-models")


# --------------------------------------------------------------------------
# kubectl plumbing
# --------------------------------------------------------------------------

def _kubectl(args: list[str], *, json_out: bool = True, timeout: int = 90):
    cmd = ["kubectl", "-n", NS, *args]
    if json_out:
        cmd += ["-o", "json"]
    env = dict(os.environ, KUBECONFIG=KUBECONFIG)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()[:500]}")
    if json_out:
        return json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.stdout


def _node_from_name(name: str) -> str | None:
    """Resolve a member deployment name to its node. Members carry no
    nodeSelector — the name (or its short id) is the node pin, e.g.
    strata-prod-db02-... -> the node mapped to short id "db02"."""
    parts = name.split("-")
    for node, short in STRATA_NODES.items():
        if node in parts or short in parts:
            return node
    return None


def _deploy_item(deploy: dict) -> dict:
    spec = deploy.get("spec", {})
    tspec = spec.get("template", {}).get("spec", {})
    labels = (tspec.get("metadata", {}) or {}).get("labels", {}) or {}
    annotations = (deploy.get("metadata", {}).get("annotations", {}) or {})
    strata_ann = {k: v for k, v in annotations.items() if k.startswith("strata.lab/")}
    containers = tspec.get("containers", []) or [{}]
    gpu = sum(int(c.get("resources", {}).get("limits", {}).get("nvidia.com/gpu", 0) or 0)
              for c in containers)
    return {
        "name": deploy["metadata"]["name"],
        "node": tspec.get("nodeSelector", {}).get("kubernetes.io/hostname")
                or _node_from_name(deploy["metadata"]["name"]),
        "replicas": spec.get("replicas"),
        "ready_replicas": deploy.get("status", {}).get("readyReplicas", 0),
        "gpu_per_pod": gpu,
        "app_label": labels.get("app"),
        "image": containers[0].get("image"),
        "strata": strata_ann,
    }


def _strata_members(node: str) -> list[dict]:
    deploys = _kubectl(["get", "deployments"]).get("items", [])
    members = []
    for d in deploys:
        item = _deploy_item(d)
        if item["name"].startswith(MEMBER_PREFIX) and item["node"] == node:
            members.append(item)
    members.sort(key=lambda m: (m["strata"].get("strata.lab/member", "99"), m["name"]))
    return members


def _lb_for_node(node: str) -> dict | None:
    short = STRATA_NODES.get(node)
    if not short:
        return None
    svcs = _kubectl(["get", "services"]).get("items", [])
    lb_name = LB_TEMPLATE.format(short=short)
    for s in svcs:
        if s["metadata"]["name"] == lb_name:
            spec = s.get("spec", {})
            return {
                "service": lb_name,
                "ip": spec.get("loadBalancerIP") or (s.get("status", {}).get("loadBalancer", {}) or {}).get("ingress", [{}])[0].get("ip"),
                "ports": [p.get("port") for p in spec.get("ports", [])],
                "selector": spec.get("selector"),
            }
    return None


def _wait_deploy_ready(name: str, timeout_s: int = 600) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            d = _kubectl(["get", "deployment", name])
            if d.get("status", {}).get("readyReplicas", 0) >= 1:
                return True
        except RuntimeError:
            pass
        time.sleep(10)
    return False


def _wait_gpus_freed(node: str, exclude: str | None, timeout_s: int = 300) -> bool:
    """Wait until no member pod other than `exclude` is running on the node
    (GPU handoff; the documented scale-to-0-first procedure)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            pods = _kubectl(["get", "pods", "--field-selector", f"spec.nodeName={node}"]).get("items", [])
        except RuntimeError:
            time.sleep(10)  # transient kubectl failure: keep waiting
            continue
        busy = [p["metadata"]["name"] for p in pods
                if p["metadata"]["name"].startswith(MEMBER_PREFIX)
                and not p["metadata"]["name"].startswith(exclude or "\0")
                and p.get("status", {}).get("phase") in ("Running", "Pending")]
        if not busy:
            return True
        time.sleep(10)
    return False


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------

@mcp.tool()
def node_models_list() -> dict:
    """Inventory what runs on each GPU node: members (replicas, member
    number, GPU requests, annotations), load-balancers + endpoints, and the
    image-generation server. Read-only."""
    out: dict = {"namespace": NS, "kubeconfig": KUBECONFIG, "nodes": {}}
    for node, short in STRATA_NODES.items():
        members = _strata_members(node)
        lb = _lb_for_node(node)
        endpoints = None
        if lb:
            try:
                ep = _kubectl(["get", "endpoints", lb["service"]])
                endpoints = [addr for sub in ep.get("subsets", []) or []
                             for addr in (sub.get("addresses", []) or [])]
            except RuntimeError:
                endpoints = None
        out["nodes"][node] = {"short": short, "strata_members": members, "lb": lb,
                              "lb_endpoints": endpoints}
    if SD_DEPLOY:
        try:
            d = _kubectl(["get", "deployment", SD_DEPLOY])
            out["sd_server"] = _deploy_item(d)
        except RuntimeError:
            pass
    return out


@mcp.tool()
def strata_lb_status(probe: bool = True) -> dict:
    """Per-node LB state: service IP/port/selector, ready endpoints, and
    (probe=true) a live GET /v1/models through the LB — the model id and
    context length actually being served. Read-only."""
    out = {}
    for node, short in STRATA_NODES.items():
        lb = _lb_for_node(node)
        entry: dict = {"lb": lb}
        if lb:
            try:
                ep = _kubectl(["get", "endpoints", lb["service"]])
                ready = [a.get("ip") for sub in ep.get("subsets", []) or []
                         for a in (sub.get("addresses", []) or [])]
                entry["endpoints_ready"] = ready
            except RuntimeError:
                entry["endpoints_ready"] = None
            if probe and lb.get("ip"):
                port = (lb.get("ports") or [None])[0]
                url = f"http://{lb['ip']}:{port}/v1/models"
                try:
                    req = urllib.request.Request(url, headers={"Host": PROBE_HOST_HEADER})
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        data = json.loads(resp.read())
                    models = data.get("data", [])
                    entry["v1_models"] = [
                        {"id": m.get("id"), "ctx": (m.get("context_length") or m.get("max_context"))}
                        for m in models
                    ]
                except Exception as exc:  # noqa: BLE001 — report, don't raise
                    entry["v1_models_error"] = str(exc)[:200]
        out[short] = entry
    return out


@mcp.tool()
def strata_set_member(node: str, member: str, confirm: bool = False,
                      dry_run: bool = False, verify: bool = True,
                      timeout_s: int = 600) -> dict:
    """Switch which member (model/ctx config) is ACTIVE on a node.

    node: one of the SWARM_STRATA_NODES keys.
    member: the target deployment's name or its strata.lab/member number as
    a string ("5").

    Procedure (the documented clean switch): scale the current member to 0,
    wait for its pods to leave the node, scale the target to 1, wait Ready,
    repoint the LB Service selector to the target's app label, verify via
    /v1/models.

    SAFETY: requires confirm=True. dry_run=True previews the actions without
    changing anything. Returns an audit dict of what was done.
    """
    if node not in STRATA_NODES:
        return {"error": f"node {node!r} not switchable (not in SWARM_STRATA_NODES)",
                "node": node, "known": list(STRATA_NODES)}
    # dry_run is a read-only preview: it must not change cluster state, so
    # it does not need confirm. Real switches do.
    if not confirm and not dry_run:
        return {"error": "refusing to change cluster state without confirm=True",
                "would_change": {"node": node, "member": member, "dry_run": dry_run}}
    timeout_s = max(1, min(timeout_s, 3600))

    members = _strata_members(node)
    if not members:
        return {"error": f"no {MEMBER_PREFIX}* deployments pinned to {node}"}

    # Resolve target: by deployment name or by member number.
    target = None
    for m in members:
        if m["name"] == member or str(m["strata"].get("strata.lab/member", "")) == str(member):
            target = m
            break
    if target is None:
        return {"error": f"member {member!r} not found on {node}",
                "available": [{"name": m["name"], "member": m["strata"].get("strata.lab/member"),
                               "replicas": m["replicas"]} for m in members]}
    if target["gpu_per_pod"] < MIN_GPUS:
        return {"error": f"target {target['name']} requests {target['gpu_per_pod']} GPUs "
                         f"(minimum {MIN_GPUS}) — refusing"}

    current = [m for m in members if m["name"] != target["name"] and (m["replicas"] or 0) >= 1]
    actions: list[str] = []
    if dry_run:
        return {"dry_run": True, "node": node, "target": target["name"],
                "scale_to_0": [m["name"] for m in current],
                "scale_to_1": [target["name"]],
                "repoint_lb": _lb_for_node(node)}

    t0 = time.time()
    scaled_down: list[str] = []
    def _rollback() -> list[str]:
        """Restore previously-active members after a failed switch."""
        rolled: list[str] = []
        for name in scaled_down:
            try:
                _kubectl(["scale", "deployment", name, "--replicas=1"], json_out=False)
                rolled.append(f"rollback: scaled {name} -> 1")
            except RuntimeError as exc:
                rolled.append(f"rollback FAILED for {name}: {exc}")
        return rolled

    # 1. Scale current members to 0 (scale-to-0-first: avoids the
    #    admission-error burst while GPUs are still held).
    try:
        for m in current:
            _kubectl(["scale", "deployment", m["name"], "--replicas=0"], json_out=False)
            scaled_down.append(m["name"])
            actions.append(f"scaled {m['name']} -> 0")
    except RuntimeError as exc:
        return {"error": f"failed scaling down current member: {exc}",
                "actions": actions + _rollback()}
    if current and not _wait_gpus_freed(node, exclude=target["name"], timeout_s=min(300, timeout_s)):
        return {"error": "timed out waiting for GPUs to free",
                "actions": actions + _rollback()}

    # 2. Scale target to 1 and wait Ready (model load can take minutes).
    try:
        _kubectl(["scale", "deployment", target["name"], "--replicas=1"], json_out=False)
    except RuntimeError as exc:
        return {"error": f"failed scaling target up: {exc}",
                "actions": actions + _rollback()}
    actions.append(f"scaled {target['name']} -> 1")
    ready = _wait_deploy_ready(target["name"], timeout_s=timeout_s)
    actions.append(f"target ready: {ready}")
    if not ready:
        return {"error": f"target {target['name']} not Ready within {timeout_s}s",
                "actions": actions + _rollback()}

    # 3. Repoint the LB selector to the target's app label.
    lb = _lb_for_node(node)
    if lb and target.get("app_label"):
        patch = {"spec": {"selector": {"app": target["app_label"] }}}
        try:
            _kubectl(["patch", "service", lb["service"], "--type", "merge",
                      "-p", json.dumps(patch)], json_out=False)
        except RuntimeError as exc:
            return {"error": f"LB repoint failed: {exc}",
                    "actions": actions + _rollback()}
        actions.append(f"repointed {lb['service']} selector -> app={target['app_label']}")

    # 4. Verify through the LB.
    verification = None
    if verify and lb and lb.get("ip"):
        port = (lb.get("ports") or [None])[0]
        try:
            req = urllib.request.Request(f"http://{lb['ip']}:{port}/v1/models",
                                         headers={"Host": PROBE_HOST_HEADER})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
            verification = [m.get("id") for m in data.get("data", [])]
        except Exception as exc:  # noqa: BLE001
            verification = f"probe failed: {exc}"
    actions.append(f"done in {int(time.time() - t0)}s")
    return {"node": node, "active_member": target["name"], "actions": actions,
            "verification_v1_models": verification}


@mcp.tool()
def sd_server_set(enabled: bool, confirm: bool = False, dry_run: bool = False) -> dict:
    """Image-generation server (SWARM_SD_DEPLOY) on/off. Requires
    confirm=True. dry_run=True previews. Disabled unless SWARM_SD_DEPLOY is
    set."""
    if not SD_DEPLOY:
        return {"error": "sd_server_set is disabled (SWARM_SD_DEPLOY not set)"}
    if not confirm:
        return {"error": "refusing to change cluster state without confirm=True"}
    if dry_run:
        return {"dry_run": True, "deployment": SD_DEPLOY, "replicas": 1 if enabled else 0}
    try:
        _kubectl(["scale", "deployment", SD_DEPLOY,
                  f"--replicas={1 if enabled else 0}"], json_out=False)
    except RuntimeError as exc:
        return {"error": f"failed scaling {SD_DEPLOY}: {exc}",
                "deployment": SD_DEPLOY, "replicas": 1 if enabled else 0}
    ready = None
    if enabled:
        ready = _wait_deploy_ready(SD_DEPLOY, timeout_s=300)
        if not ready:
            return {"error": f"{SD_DEPLOY} not Ready within 300s after scale-up",
                    "deployment": SD_DEPLOY, "replicas": 1, "ready": False}
    return {"deployment": SD_DEPLOY, "replicas": 1 if enabled else 0, "ready": ready,
            "note": "endpoint is the node IP:port, not a Service DNS name"
            if enabled else "image generation offline"}


if __name__ == "__main__":
    mcp.run()
