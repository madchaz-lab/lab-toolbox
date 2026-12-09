#!/usr/bin/env python3
"""Slot grant reconciler (WS2) - VM-local, runs on a 60s systemd timer.

Keeps the todo tool's slot ledger honest against the opencode session
store, which the in-cluster todo pod cannot read:

- releases a bound grant when its session has finished
  (idle_outcome set) or has been quiet for 30 minutes (paused or
  stalled - a resume re-requests its slot under AGENTS.md 4.2b);
- releases held grants past their TTL;
- fulfills queued slot requests (the 2026-12-01 get-back): when a
  node frees, it calls todo.fulfill_slot_request for each queued
  request and pokes the orchestrator session with each fresh grant;
- logs an ANOMALY line for any actively-generating child session
  whose node has no bound grant naming it (cap-breach evidence;
  the reconciler never kills or pauses anything).

Activity is judged by session_message recency and the session row's
time_updated - NEVER by time_suspended, which is stamped at creation
for suspended-spawned workers and does not clear on resume.
"""
import json
import sqlite3
import sys
import time
import os

sys.path.insert(0, "/home/agent")
from class_crossing_recipe import Client, ORCH

DB = "/home/agent/.local/share/opencode/opencode.db"
LOG = "/home/agent/projects/kurisu-todo/reconciler.log"
QUIET_RELEASE_MS = 30 * 60 * 1000
ACTIVE_WINDOW_MS = 10 * 60 * 1000
PROVIDER_NODE = {"glimmer-db01": "db01", "glimmer-db03": "db03", "glimmer-db04": "db04"}


def node_for_provider(provider_id, registry):
    """Resolve a session's providerID to its node. Order: the todo
    tool's provider registry (todo.list_models - models are data
    since 2026-11-30, registered through todo.add_model /
    todo.switch_model), then the -dbNN suffix rule, then the
    built-in defaults. A provider no source knows returns None and
    the cross-check skips it - which is why new models are
    registered in the tool, not edited into this file."""
    if not provider_id:
        return None
    if provider_id in registry:
        return registry[provider_id]
    for suffix, node in (("-db01", "db01"), ("-db03", "db03"), ("-db04", "db04")):
        if provider_id.endswith(suffix):
            return node
    return PROVIDER_NODE.get(provider_id)

# DB connection for guard denials
TODO_DSN = os.getenv("TODO_DSN")
if TODO_DSN:
    DSN = TODO_DSN
else:
    PG_HOST = os.getenv("TODO_PGHOST")
    PG_PORT = os.getenv("TODO_PGPORT", "5432")
    PG_USER = os.getenv("TODO_PGUSER")
    PG_PASSWORD = os.getenv("TODO_PGPASSWORD")
    PG_DATABASE = os.getenv("TODO_PGDATABASE")
    if all([PG_HOST, PG_USER, PG_PASSWORD, PG_DATABASE]):
        from urllib.parse import quote_plus
        user_enc = quote_plus(PG_USER)
        pass_enc = quote_plus(PG_PASSWORD)
        DSN = f"postgresql://{user_enc}:{pass_enc}@{PG_HOST}:{PG_PORT}/{PG_DATABASE}"
    else:
        DSN = None


def poke_orchestrator(text):
    """Deliver a prompt to the orchestrator session - the heartbeat's
    path: the pointer file names the session, service.json carries the
    serve URL + password (read at runtime, never copied here).
    SLOT_POKE_DRY_RUN=1 logs the payload instead of POSTing (drills)."""
    if os.getenv("SLOT_POKE_DRY_RUN"):
        log(f"POKE DRY-RUN: {text}")
        return True
    import base64
    import urllib.request
    try:
        sid = open("/home/agent/.local/state/kurisu/orchestrator-session").read().strip()
        svc = json.load(open("/home/agent/.local/state/opencode/service.json"))
    except Exception as e:
        log(f"POKE FAILED (no pointer/service record): {e}")
        return False
    body = json.dumps({"text": text}).encode()
    req = urllib.request.Request(
        svc["url"] + "/api/session/" + sid + "/prompt",
        data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Basic " + base64.b64encode(("opencode:" + svc["password"]).encode()).decode()})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return 200 <= r.status < 300
    except Exception as e:
        log(f"POKE FAILED: {e}")
        return False


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    with open(LOG, "a") as f:
        f.write(line + "\n")

def insert_guard_denial(entity_type, entity_id, guard, verb, reason, evidence):
    if not DSN:
        return
    try:
        import psycopg
        with psycopg.connect(DSN) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO todo_guard_denials (entity_type, entity_id, guard, verb, reason, evidence) VALUES (%s,%s,%s,%s,%s,%s)",
                    (entity_type, entity_id, guard, verb, reason, json.dumps(evidence))
                )
    except Exception:
        pass


def session_facts(registry):
    """child session id -> {node, finished, last_activity_ms}"""
    conn = sqlite3.connect(DB)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, model, idle_outcome, time_updated FROM session_v2 WHERE parent_id IS NOT NULL")
        facts = {}
        for sid, model_json, idle_outcome, t_upd in cur.fetchall():
            node = None
            provider_id = None
            if model_json:
                try:
                    provider_id = json.loads(model_json).get("providerID")
                    node = node_for_provider(provider_id, registry)
                except Exception:
                    pass
            facts[sid] = {"node": node, "provider_id": provider_id, "finished": idle_outcome is not None,
                          "last": t_upd or 0}
        try:
            cur.execute("SELECT session_id, MAX(time_updated) FROM session_message GROUP BY session_id")
            for sid, mx in cur.fetchall():
                if sid in facts and mx:
                    facts[sid]["last"] = max(facts[sid]["last"], mx)
        except Exception:
            pass
        return facts
    finally:
        conn.close()


def probe_endpoints(orch):
    """Endpoint readiness probe (2026-12-03, madchaz's order): ask
    every llama endpoint what it is actually serving and report it to
    the todo tool, which records it, syncs its live record when the
    endpoint contradicts it, and gates dispatch on it. The tool's
    grant + poke is the release signal - agents wait for the tool and
    never poll endpoints themselves."""
    import urllib.request
    import urllib.error
    # Endpoint map (site configuration). 2026-12-09: updated for the
    # strata migration of 2026-12-07 (madchaz's direction) - the old
    # llama VIP ports (10021/10023/10024) are decommissioned and the
    # probes were answering "down" against dead URLs, which gated every
    # dispatch at the endpoint gate. The strata LB services are the
    # live endpoints; verify against the opencode.jsonc provider
    # baseURLs before changing this map again.
    endpoints = {"db01": "http://192.0.2.101:10027",
                 "db03": "http://192.0.2.103:10026",
                 "db04": "http://192.0.2.104:10025"}
    for node, base in endpoints.items():
        state, serving = "down", None
        try:
            with urllib.request.urlopen(base + "/health", timeout=6) as r:
                code = r.status
            if code == 200:
                try:
                    with urllib.request.urlopen(base + "/v1/models", timeout=6) as r:
                        d = json.loads(r.read().decode())
                    # two response shapes: llama.cpp {"models":[{"name"}]}
                    # and strata/OpenAI-compatible {"data":[{"id": ...}]}
                    if d.get("models"):
                        name = d["models"][0]["name"]
                    elif d.get("data"):
                        name = d["data"][0]["id"]
                    else:
                        raise KeyError("no model list in /v1/models response")
                    # the endpoint names the model by its full path;
                    # the catalog names it by basename
                    serving = name.rsplit("/", 1)[-1]
                    serving = serving[:-5] if serving.endswith(".gguf") else serving
                    state = "serving"
                except Exception:
                    state = "loading"  # health answers but the model list does not - still loading
        except urllib.error.HTTPError as e:
            state = "loading" if e.code == 503 else "down"
        except Exception:
            state = "down"
        try:
            r = orch.call("todo.report_endpoint_state", {"node": node, "state": state, "serving_model": serving})
            if isinstance(r, dict) and r.get("synced"):
                log(f"endpoint sync {node}: the endpoint serves {serving}; the live record now agrees (provider {r.get('recorded_provider')})")
            elif isinstance(r, dict) and r.get("state") == "diverged":
                log(f"endpoint DIVERGED {node}: the endpoint serves {serving}, which is not catalogued on this node; the record was left untouched")
            elif not (isinstance(r, dict) and r.get("ok")):
                log(f"report_endpoint_state {node}: {str(r)[:140]}")
        except Exception as e:
            log(f"report_endpoint_state {node} failed: {e}")


def main():
    # serialize runs (timer + manual invocations must not double-release)
    import fcntl
    lock = open("/home/agent/projects/kurisu-todo/.reconciler.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0
    orch = Client(ORCH)
    probe_endpoints(orch)
    grants = []
    for state in ("held", "bound"):
        part = orch.call("todo.list_grants", {"state": state})
        if isinstance(part, dict) and part.get("error") == "no result":
            part = []
        if not isinstance(part, list):
            log(f"ERROR list_grants({state}): {str(part)[:160]}")
            return 1
        grants.extend(part)
    active = [g for g in grants if g["state"] in ("held", "bound")]
    # (2026-12-01: the old early return on no active grants is gone -
    # the get-back pass below must run even when the ledger is empty,
    # e.g. both nodes free with slot requests still queued.)
    registry = {}
    models = orch.call("todo.list_models", {})
    if isinstance(models, list):
        registry = {m["provider_id"]: m["node"] for m in models if m.get("provider_id") and m.get("node")}
    elif isinstance(models, str):
        log(f"ERROR list_models: {models[:160]} (cross-check falls back to suffix rule and defaults)")
    facts = session_facts(registry)
    now_ms = int(time.time() * 1000)
    bound_sessions = {}
    for g in active:
        if g["state"] == "held":
            exp = g.get("expires_at")
            # expires_at is ISO; the server also lazily expires on
            # request/bind. Release here for a timely, recorded end.
            if exp:
                import datetime
                try:
                    exp_ms = int(datetime.datetime.fromisoformat(exp).timestamp() * 1000)
                except Exception:
                    exp_ms = None
                if exp_ms and now_ms > exp_ms:
                    r = orch.call("todo.release_slot", {"grant_id": g["id"], "reason": "held TTL expired unbound (reconciler)"})
                    log(f"released held grant {g['id'][:8]} node={g['node']} wo={g['work_order_id'][:8]}: TTL")
            if g.get("session_id"):
                bound_sessions[g["session_id"]] = g
            continue
        sid = g.get("session_id")
        if sid:
            bound_sessions[sid] = g
        f = facts.get(sid) if sid else None
        # provider mismatch detection
        if f is not None and f.get("node") and g.get("node") != f.get("node"):
            evidence = {
                "grant_id": g["id"],
                "grant_node": g.get("node"),
                "session_id": sid,
                "session_provider": f.get("provider_id"),
                "session_node": f.get("node")
            }
            insert_guard_denial("slot_grant", g["id"], "slot_reconciler_provider_mismatch", "reconcile", "provider_mismatch", evidence)
            r = orch.call("todo.release_slot", {"grant_id": g["id"], "reason": "provider_mismatch"})
            log(f"released grant {g['id'][:8]} node={g['node']} wo={g['work_order_id'][:8]}: provider mismatch session_provider={f.get('provider_id')} -> {str(r)[:80]}")
            poke_orchestrator(f"Provider mismatch: grant {g['id']} for work order {g['work_order_id']} was released - the session {sid} runs on {f.get('provider_id')} (node {f.get('node')}), not the grant's node {g['node']}. That work order is tainted and can never be validated; cancel it and re-dispatch with the grant's dispatch_model verbatim. (todo tool provider enforcement)")
            continue
        if f is not None and f.get("node") and g.get("node") == f.get("node") and not f["finished"] and not g.get("provider_verified_at"):
            r = orch.call("todo.report_provider_verified", {"grant_id": g["id"]})
            log(f"provider-verified grant {g['id'][:8]} node={g['node']} wo={g['work_order_id'][:8]} session_provider={f.get('provider_id')} -> {str(r)[:80]}")
        if f is None:
            r = orch.call("todo.release_slot", {"grant_id": g["id"], "reason": "bound session not found in store (reconciler)"})
            log(f"released grant {g['id'][:8]} node={g['node']}: session {sid} absent from store -> {str(r)[:80]}")
        elif f["finished"]:
            r = orch.call("todo.release_slot", {"grant_id": g["id"], "reason": "session finished (reconciler)"})
            log(f"released grant {g['id'][:8]} node={g['node']}: session finished -> {str(r)[:80]}")
        elif now_ms - f["last"] > QUIET_RELEASE_MS:
            r = orch.call("todo.release_slot", {"grant_id": g["id"], "reason": "session quiet 30m - paused or stalled (reconciler)"})
            log(f"released grant {g['id'][:8]} node={g['node']}: quiet 30m -> {str(r)[:80]}")
    # get-back fulfillment (2026-12-01): queued slot requests are the
    # reclaim signal's other half. When a node frees, grant the queued
    # requests (oldest first) and poke the orchestrator with each
    # fresh grant; a granted request whose poke never landed is
    # re-poked here until todo.mark_slot_request_poked records it.
    try:
        queued = orch.call("todo.list_slot_requests", {"state": "queued"})
        if isinstance(queued, list):
            for r in queued:
                res = orch.call("todo.fulfill_slot_request", {"request_id": r["id"]})
                if isinstance(res, dict) and res.get("granted"):
                    log(f"fulfilled slot request {r['id'][:8]} wo={r['work_order_id'][:8]} node={res.get('node')} grant={str(res.get('grant_id'))[:8]}")
                    if not res.get("poked"):
                        text = (f"Slot granted for your held request: work order {r['work_order_id']} on {res.get('node')}, "
                                f"grant {res.get('grant_id')}. The step you were held on is ready - bind the grant and spawn. "
                                f"(todo tool get-back: the node freed and your queued request was fulfilled.)")
                        if poke_orchestrator(text):
                            orch.call("todo.mark_slot_request_poked", {"request_id": r["id"]})
                elif isinstance(res, dict) and res.get("state") == "cancelled":
                    log(f"slot request {r['id'][:8]} closed by the tool: {res.get('reason')}")
        granted = orch.call("todo.list_slot_requests", {"state": "granted"})
        if isinstance(granted, list):
            for r in granted:
                if not r.get("poked_at"):
                    text = (f"Slot granted for your held request: work order {r['work_order_id']} on {r.get('node')}, "
                            f"grant {r.get('grant_id')}. The step you were held on is ready - bind the grant and spawn. "
                            f"(todo tool get-back: the node freed and your queued request was fulfilled.)")
                    if poke_orchestrator(text):
                        orch.call("todo.mark_slot_request_poked", {"request_id": r["id"]})
                        log(f"re-poked granted slot request {r['id'][:8]}")
    except Exception as e:
        log(f"ERROR get-back pass: {e}")
    # anomaly scan: actively generating children with no bound grant
    for sid, f in facts.items():
        if not f["finished"] and now_ms - f["last"] < ACTIVE_WINDOW_MS and f["node"]:
            if sid not in bound_sessions:
                log(f"ANOMALY active session {sid} on {f['node']} has no bound grant")
    return 0


if __name__ == "__main__":
    sys.exit(main())
