import os
import json
import hmac
import hashlib
import base64
import time
import functools
import contextvars
from typing import Optional, Dict, Any, List
from datetime import datetime, timezone
import psycopg
from psycopg.rows import dict_row
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request

mcp = FastMCP("kurisu-todo")

TODO_TOKEN_SECRET = os.getenv("TODO_TOKEN_SECRET")
TODO_PORT = int(os.getenv("TODO_PORT", "8000"))

if not TODO_TOKEN_SECRET:
    raise SystemExit("TODO_TOKEN_SECRET environment variable is required")

# DSN construction with percent-encoding for password safety
TODO_DSN = os.getenv("TODO_DSN")
if TODO_DSN:
    DSN = TODO_DSN
else:
    # discrete parts from Secret kurisu-postgres-creds
    PG_HOST = os.getenv("TODO_PGHOST")
    PG_PORT = os.getenv("TODO_PGPORT", "5432")
    PG_USER = os.getenv("TODO_PGUSER")
    PG_PASSWORD = os.getenv("TODO_PGPASSWORD")
    PG_DATABASE = os.getenv("TODO_PGDATABASE")
    if not all([PG_HOST, PG_USER, PG_PASSWORD, PG_DATABASE]):
        raise SystemExit("TODO_DSN or TODO_PGHOST/TODO_PGUSER/TODO_PGPASSWORD/TODO_PGDATABASE must be set")
    from urllib.parse import quote_plus
    user_enc = quote_plus(PG_USER)
    pass_enc = quote_plus(PG_PASSWORD)
    DSN = f"postgresql://{user_enc}:{pass_enc}@{PG_HOST}:{PG_PORT}/{PG_DATABASE}"

from contextlib import contextmanager
from psycopg_pool import ConnectionPool

# 2026-11-19 (Muse, review fix at madchaz's direction): pooled connections.
# The original get_conn opened a brand-new connection for every helper call;
# multiplied by a recursive caller that wedged this server once already.
# The double context preserves the old semantics exactly: call sites use
# `with get_conn() as conn`, and the inner `with conn` keeps
# commit-on-success / rollback-on-error per block.
_pool = ConnectionPool(DSN, min_size=1, max_size=8,
                        kwargs={"row_factory": dict_row}, open=False)
_pool.open(wait=True)


@contextmanager
def get_conn():
    with _pool.connection() as conn:
        with conn:
            yield conn

# --- WS1 foundation (2026-11-21, Muse, pause window, madchaz direction) ---
# Versioned, idempotent migrations applied at startup and recorded as prose
# rows in todo_migrations (key-prefixed for reliable idempotency checks).
# A full pg_dump precedes this deploy: ~/backups/todo-pre-ws1-2026-11-21/.
MIGRATIONS = [
    ("ws1-foundation-2026-11-21",
     "WS1 foundation: revision counters on todo_projects/todo_tasks/todo_steps/todo_work_orders; metadata jsonb on todo_workflow_template_versions; todo_guard_denials table (monotonic guard record: denials are append-only rows, cleared only by an explicit recorded action); programming-build v1 metadata backfilled audit_required=true.",
     [
        "ALTER TABLE todo_projects ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1",
        "ALTER TABLE todo_tasks ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1",
        "ALTER TABLE todo_steps ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1",
        "ALTER TABLE todo_work_orders ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1",
        "ALTER TABLE todo_workflow_template_versions ADD COLUMN IF NOT EXISTS metadata jsonb NOT NULL DEFAULT '{}'::jsonb",
        "CREATE TABLE IF NOT EXISTS todo_guard_denials (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), entity_type text NOT NULL, entity_id uuid NOT NULL, guard text NOT NULL, verb text NOT NULL, reason text NOT NULL, evidence jsonb, status text NOT NULL DEFAULT 'active', created_at timestamptz NOT NULL DEFAULT now(), cleared_at timestamptz, cleared_by text)",
        "UPDATE todo_workflow_template_versions v SET metadata = '{\"audit_required\": true}'::jsonb FROM todo_workflow_templates t WHERE v.template_id = t.id AND t.name = 'programming-build' AND v.metadata = '{}'::jsonb",
     ]),
    ("ws2-slot-grants-2026-11-22",
     "WS2 slot grants: todo_slot_grants ledger (the dispatch cap made mechanical). One active grant per node and per work order via partial unique indexes. The six standalone slot modules in ~/reports were audited and replaced (in-memory ledger, placeholder validation, wrong running-definition); design in ~/pause-window/ws2-spec.md.",
     [
        "CREATE TABLE IF NOT EXISTS todo_slot_grants (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), work_order_id uuid NOT NULL, node text NOT NULL, session_id text, mode text NOT NULL DEFAULT 'dispatch', state text NOT NULL DEFAULT 'held', created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz, bound_at timestamptz, released_at timestamptz, release_reason text)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_slot_grants_active_node ON todo_slot_grants (node) WHERE state IN ('held','bound')",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_slot_grants_active_wo ON todo_slot_grants (work_order_id) WHERE state IN ('held','bound')",
     ]),
    ("fix-agent-load-view-2026-11-22",
     "agent_load view fix (third review, Muse at madchaz's direction): the view counted only open/in_progress/done and filtered to assigned orders - done_proposed orders (awaiting acceptance/validation) and unassigned orders were invisible in the orchestrator's one load view. New column done_proposed_tasks appended (CREATE OR REPLACE VIEW compatibility); the assigned_worker filter is dropped so unassigned orders appear as a null-worker row.",
     [
        "CREATE OR REPLACE VIEW todo_agent_load AS SELECT assigned_worker, count(*) FILTER (WHERE status = 'open') AS open_tasks, count(*) FILTER (WHERE status = 'in_progress') AS in_progress_tasks, count(*) FILTER (WHERE status = 'done') AS done_tasks, now() AS updated_at, count(*) FILTER (WHERE status = 'done_proposed') AS done_proposed_tasks FROM todo_work_orders GROUP BY assigned_worker",
     ]),
    ("slot-providers-registry-2026-11-30",
     "Slot provider registry (madchaz direction, 2026-11-30): providerID -> node as data in todo_slot_providers, managed through todo.add_model / todo.remove_model / todo.list_models, so registering a new model is a board operation, never a code edit. The reconciler's provider cross-check reads the registry; the 2026-11-30 grant mismatch survived because the mapping lived in code. Seeded with the three production Glimmer providers.",
     [
        "CREATE TABLE IF NOT EXISTS todo_slot_providers (provider_id text PRIMARY KEY, node text NOT NULL, model text, notes text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())",
        "INSERT INTO todo_slot_providers (provider_id, node, model) VALUES ('glimmer-db01','db01','Muse-Glimmer-30B-KQuant-Dynamic-Q4_K_XL'), ('glimmer-db03','db03','Muse-Glimmer-30B-KQuant-Dynamic-Q4_K_XL'), ('glimmer-db04','db04','Muse-Glimmer-30B-KQuant-Dynamic-Q4_K_XL') ON CONFLICT (provider_id) DO NOTHING",
     ]),
    ("node-live-models-2026-11-30",
     "Live model per node (madchaz direction, 2026-11-30): todo_node_live records which provider each node's endpoint is serving NOW, maintained by todo.set_live_model as part of a model switch. request_slot answers with the live provider and, when the caller names a provider, refuses to grant a node serving a different model - dispatch takes the running model into consideration instead of assuming it. Seeded with Glimmer on all three nodes.",
     [
        "CREATE TABLE IF NOT EXISTS todo_node_live (node text PRIMARY KEY, provider_id text NOT NULL, model text, updated_at timestamptz NOT NULL DEFAULT now())",
        "INSERT INTO todo_node_live (node, provider_id, model) VALUES ('db01','glimmer-db01','Muse-Glimmer-30B-KQuant-Dynamic-Q4_K_XL'), ('db03','glimmer-db03','Muse-Glimmer-30B-KQuant-Dynamic-Q4_K_XL'), ('db04','glimmer-db04','Muse-Glimmer-30B-KQuant-Dynamic-Q4_K_XL') ON CONFLICT (node) DO NOTHING",
     ]),
    ("model-catalog-2026-11-30",
     "Model catalog + capability tag table (madchaz design, 2026-11-30): todo_models generalizes the provider registry to any model kind (kind is an open string, never an enum); each model carries capabilities (tags), a use note (what the lab uses it for), and a serving record (where it runs, switch mechanism, switch cost) as data. todo_capability_tags is the reference table: a tag is born only inside add_model with its long description, is valid only while at least one model carries it, and on last detach becomes retired - description preserved, short text reserved forever (revivable only by the same capability, never redefinable). Existing providers copied into the catalog as kind=llm with the llm-text tag.",
     [
        "CREATE TABLE IF NOT EXISTS todo_models (model_id text PRIMARY KEY, kind text NOT NULL, node text, model text, capabilities text[] NOT NULL DEFAULT '{}', use_note text, serving jsonb NOT NULL DEFAULT '{}'::jsonb, notes text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())",
        "CREATE TABLE IF NOT EXISTS todo_capability_tags (tag text PRIMARY KEY, description text NOT NULL, born_with text, retired_at timestamptz, created_at timestamptz NOT NULL DEFAULT now())",
        "INSERT INTO todo_capability_tags (tag, description, born_with) VALUES ('llm-text', 'Large language model text generation over an OpenAI-compatible chat endpoint: text/messages in, text out. Covers the orchestrator and worker LLM seats (Glimmer and the bake-off candidate models).', 'glimmer-db01') ON CONFLICT (tag) DO NOTHING",
        "INSERT INTO todo_models (model_id, kind, node, model, capabilities, use_note, serving, notes) SELECT provider_id, 'llm', node, model, ARRAY['llm-text'], CASE provider_id WHEN 'glimmer-db04' THEN 'Orchestrator endpoint: Kurisu''s own seat, Glimmer-pinned by tenancy (also Hindsight judgment ops + Chronoa).' ELSE 'Worker-pool LLM endpoint; bake-off arm models rotate here via the model-switch workflow.' END, '{\"mechanism\": \"llama-deployment\", \"switch_cost\": \"restart\"}'::jsonb, notes FROM todo_slot_providers ON CONFLICT (model_id) DO NOTHING",
        "DROP TABLE todo_slot_providers",
        "CREATE VIEW todo_slot_providers AS SELECT model_id AS provider_id, node, model, notes, created_at, updated_at FROM todo_models WHERE kind = 'llm' AND node IS NOT NULL",
     ]),
    ("cluster-mode-2026-11-30",
     "Cluster mode record (madchaz design, 2026-11-30): todo_settings holds the cluster mode (heating | economy) as data the tool reads at dispatch time; set by madchaz's word through todo.set_cluster_mode. Heating releases L5 background work; Economy holds it - and neither aging nor dependency inheritance lifts that gate. Seeded heating: the lab's standing state (Heating until outside temp above 15C).",
     [
        "CREATE TABLE IF NOT EXISTS todo_settings (key TEXT PRIMARY KEY, value JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_by TEXT)",
        "INSERT INTO todo_settings (key, value, updated_by) VALUES ('cluster_mode', '\"heating\"', 'migration: lab state at build time (Heating until outside temp above 15C)') ON CONFLICT (key) DO NOTHING",
     ]),
    ("fill-getback-2026-12-01",
     "L5 fill + get-back (madchaz design, 2026-12-01, implemented by Muse under his direct instruction while Kurisu worked): todo_slot_grants.grant_class (firm | fill - grants issued for L5 chunk dispatches in Heating are revocable fill at chunk boundaries; everything else is firm; DEFAULT 'firm' so all pre-existing grants and behavior are unchanged). todo_slot_requests is the get-back hold: when a non-L5 dispatch is blocked ONLY by fill grants or by an in-progress model switch, request_slot queues a slot request instead of returning a bare refusal, and the reconciler fulfills it (todo.fulfill_slot_request) and pokes the orchestrator when the node frees. One queued request per work order (partial unique index).",
     [
        "ALTER TABLE todo_slot_grants ADD COLUMN IF NOT EXISTS grant_class text NOT NULL DEFAULT 'firm'",
        "CREATE TABLE IF NOT EXISTS todo_slot_requests (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), work_order_id uuid NOT NULL, node text, blocker text NOT NULL, expected_minutes integer, state text NOT NULL DEFAULT 'queued', grant_id uuid, poked_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_slot_requests_queued_wo ON todo_slot_requests (work_order_id) WHERE state = 'queued'",
     ]),
    ("dispatch-model-opencode-key-2026-12-02",
     "Dispatch model string (madchaz direction via Muse, 2026-12-02): todo_models.opencode_model records the model key each llm provider registers in opencode (e.g. glimmer-30b). request_slot and fulfill_slot_request answers now carry dispatch_model (provider_id + '/' + opencode_model) - the exact subagent model string - because the catalog model name (the GGUF identity) is not an opencode model id: composing provider + '/' + catalog name is refused by the subagent tool ('model is not available'), which cost the orchestrator two refused dispatches on 2026-12-02 once the grant began carrying the catalog name. Seeded glimmer-30b for the three production Glimmer providers.",
     [
        "ALTER TABLE todo_models ADD COLUMN IF NOT EXISTS opencode_model text",
        "UPDATE todo_models SET opencode_model = 'glimmer-30b' WHERE model_id IN ('glimmer-db01','glimmer-db03','glimmer-db04') AND opencode_model IS NULL",
     ]),
    ("endpoint-readiness-2026-12-03",
     "Endpoint readiness (madchaz's order 2026-12-03, implemented by Muse the same night): the board must never be out of sync with the endpoints it dispatches to - an agent waits for the todo tool to poke it when the endpoint is ready, and never polls the endpoint or guesses a load. todo_node_live gains the probe record (serving_model = what the endpoint itself reports, endpoint_state = serving | loading | down | diverged, endpoint_checked_at), written by todo.report_endpoint_state from the slot reconciler's 60-second probe of every llama endpoint. report_endpoint_state also SYNCS the live record when the endpoint confirms it serves a different catalogued model than the record claims, so the record self-heals instead of diverging (the 2026-12-03 arm-2 rollback divergence, where the fleet was right and the board was wrong). request_slot, fulfill_slot_request, the get-back queue and next_ready's dispatch state refuse or hold dispatch to a node whose endpoint has not confirmed the recorded model; the gate reads FRESH probe data only - stale or absent data fails open, so a dead prober can never freeze the board. Switch steps are exempt: they are the procedure that changes the endpoint.",
     [
        "ALTER TABLE todo_node_live ADD COLUMN IF NOT EXISTS serving_model text",
        "ALTER TABLE todo_node_live ADD COLUMN IF NOT EXISTS endpoint_state text",
        "ALTER TABLE todo_node_live ADD COLUMN IF NOT EXISTS endpoint_checked_at timestamptz",
     ]),
    ("provider-enforcement-2026-12-04",
     "Provider enforcement (madchaz's ruling 2026-12-04, implemented by Muse): the tool is supposed to enforce what model a task runs on - the orchestrator must not have the option of getting the dispatch model wrong. The 2026-12-04 security-audit incident: a db03 (Glimmer) grant was bound to a session spawned on glimmer-db01 (db01 serving Qwen3.8-27B); bind_slot never asked the session's provider, start_work_order only required a bound grant to exist at that instant (the closure order started inside the ~70s window before the reconciler's provider_mismatch release), and validate_done never consulted the grant history, so wrong-model work was validated done. Three layers: (1) bind_slot takes the spawned session's provider_id and refuses the bind when it is not the grant node's recorded provider; a matching assertion is stamped (provider_asserted_at / asserted_provider). (2) start_work_order requires the bound grant's provider to be confirmed - asserted at bind or verified by the reconciler against the session store (todo.report_provider_verified stamps provider_verified_at) - so the bind-to-release race can no longer admit a start. (3) A grant released for provider_mismatch permanently taints its work order: propose_done and validate_done refuse it; the only move is cancel and re-dispatch.",
     [
        "ALTER TABLE todo_slot_grants ADD COLUMN IF NOT EXISTS provider_verified_at timestamptz",
        "ALTER TABLE todo_slot_grants ADD COLUMN IF NOT EXISTS provider_asserted_at timestamptz",
        "ALTER TABLE todo_slot_grants ADD COLUMN IF NOT EXISTS asserted_provider text",
     ]),
]

def run_migrations():
    with get_conn() as conn:
        with conn.cursor() as cur:
            for key, desc, stmts in MIGRATIONS:
                cur.execute("SELECT 1 FROM todo_migrations WHERE description LIKE %s", (key + ":%",))
                if cur.fetchone():
                    continue
                for s in stmts:
                    cur.execute(s)
                cur.execute("INSERT INTO todo_migrations (description) VALUES (%s)",
                            (f"{key}: {desc}",))

run_migrations()

# --- Guard framework -----------------------------------------------------
# Deny-only, monotonic: a guard can refuse a transition, never permit one
# that the verb itself would refuse. A denial is recorded in
# todo_guard_denials (append-only) and as a comment on the entity; it is
# never auto-cleared. Guards register per verb in GUARDS; WS4 activates
# the concrete guards. A guard receives (entity_type, entity_id, ctx) and
# raises GuardDenied to refuse.
class GuardDenied(Exception):
    def __init__(self, guard, reason, evidence=None):
        super().__init__(f"guard denied [{guard}]: {reason}")
        self.guard = guard
        self.reason = reason
        self.evidence = evidence or {}

GUARDS = {
    "validate_done": [],
    "propose_done": [],
    "propose_step_done": [],
    "cancel_element": [],
    "add_template_version": [],
    "create_work_order": [],
}

def run_guards(verb, entity_type, entity_id, ctx=None):
    for g in GUARDS.get(verb, []):
        g(entity_type, entity_id, ctx or {})

def guarded(verb, entity_type, entity_id, ctx=None):
    try:
        run_guards(verb, entity_type, entity_id, ctx)
    except GuardDenied as d:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO todo_guard_denials (entity_type, entity_id, guard, verb, reason, evidence) VALUES (%s,%s,%s,%s,%s,%s)",
                    (entity_type, entity_id, d.guard, verb, d.reason, json.dumps(d.evidence)))
        insert_comment(entity_type, entity_id, "guard",
                       f"GUARD DENIED [{d.guard}] on {verb}: {d.reason}")
        raise ValueError(str(d))

# --- Mutation revisions (compare-and-swap) --------------------------------
# Every status-changing write bumps the entity's revision. A caller that
# passes expected_revision gets a refusal when its view is stale: the
# revision is checked fresh at verb entry and bumped by the write itself.
def check_revision(entity_type, entity_id, expected_revision):
    if expected_revision is None:
        return
    e = get_entity(entity_type, entity_id)
    if not e:
        raise ValueError("not found")
    if e.get("revision") != expected_revision:
        raise ValueError(
            f"revision mismatch on {entity_type} {entity_id}: caller expected "
            f"{expected_revision}, current is {e.get('revision')} - re-read and retry")

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

def _b64url_decode(s: str) -> bytes:
    padding = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + padding)

def mint_token(cls: str, binding: Optional[Dict[str, Any]] = None, ttl: int = 3600) -> str:
    payload = {
        "cls": cls,
        "binding": binding or {},
        "exp": int(time.time()) + ttl,
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(TODO_TOKEN_SECRET.encode(), payload_b64.encode(), hashlib.sha256).digest()
    sig_b64 = _b64url_encode(sig)
    return f"{payload_b64}.{sig_b64}"

def verify_token(token: str) -> Dict[str, Any]:
    try:
        payload_b64, sig_b64 = token.split(".")
        sig = _b64url_decode(sig_b64)
        expected = hmac.new(TODO_TOKEN_SECRET.encode(), payload_b64.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("invalid signature")
        payload = json.loads(_b64url_decode(payload_b64))
        if payload.get("exp", 0) < int(time.time()):
            raise ValueError("token expired")
        return payload
    except Exception as e:
        raise ValueError(f"invalid token: {e}")

_ARG_AUTH = contextvars.ContextVar("todo_arg_auth", default=None)

def call_token(fn):
    """Batch 7 (2026-11-22, madchaz's direction): the class-gated verbs
    accept the acting token as a call argument, so a session whose
    connection carries one fixed credential (the orchestrator's) can
    perform worker / step_owner / validator acts on the same surface -
    no second connection, no hand-rolled client. The token is verified
    BEFORE the verb runs and, for the duration of the call, get_auth()
    resolves to it: every class check, binding check and actor
    attribution inside the verb sees the token's class, exactly as if
    it had arrived on its own connection. Fail-closed: an invalid or
    expired token aborts the call with the verification error; there
    is no fallback to the connection's header identity. With no token
    argument, behavior is unchanged (headers decide)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        token = kwargs.pop("token", None)
        if token is None:
            return fn(*args, **kwargs)
        auth = verify_token(token)
        reset = _ARG_AUTH.set(auth)
        try:
            return fn(*args, **kwargs)
        finally:
            _ARG_AUTH.reset(reset)
    return wrapper

def get_auth():
    override = _ARG_AUTH.get()
    if override is not None:
        return override
    try:
        req = get_http_request()
        headers = {k.lower(): v for k, v in req.headers.items()}
        token = headers.get("x-worker-token") or headers.get("x-orchestrator-token") or headers.get("x-validator-token")
        if not token:
            return None
        return verify_token(token)
    except Exception:
        return None

# Ontology (madchaz, 2026-11-18): project = goal; workflow = template (versioned);
# task = one instance of a workflow; step = gate inside a task; work order = one
# delegation inside a step (one worker, one session, one verifiable artifact).
ALLOWED_ENTITY_TYPES = {"project", "task", "step", "work_order"}
COMMENTABLE_ENTITY_TYPES = ALLOWED_ENTITY_TYPES | {"template"}
ALLOWED_AGENTS = {
    "orchestrator",
    "kurisu-researcher",
    "kurisu-dev",
    "kurisu-labadmin",
    "kurisu-conversation",
    "kurisu-quality",
    "kurisu-documentation",
    "kurisu-security",
}

def entity_table(entity_type: str):
    if entity_type not in ALLOWED_ENTITY_TYPES:
        raise ValueError("invalid entity type")
    return {
        "project": "todo_projects",
        "task": "todo_tasks",
        "step": "todo_steps",
        "work_order": "todo_work_orders",
    }[entity_type]

def insert_comment(entity_type: str, entity_id: str, author: str, body: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_comments (entity_type, entity_id, author, body) VALUES (%s,%s,%s,%s)",
                (entity_type, entity_id, author, body)
            )

def write_transition(conn, entity_type: str, entity_id: str, from_status: Optional[str], to_status: str, actor_class: str, actor_id: Optional[str] = None):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO todo_transition_events (entity_type, entity_id, from_status, to_status, actor_class, actor_id) VALUES (%s,%s,%s,%s,%s,%s)",
            (entity_type, entity_id, from_status, to_status, actor_class, actor_id)
        )

def get_entity(entity_type: str, entity_id: str):
    table = entity_table(entity_type)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM {table} WHERE id=%s", (entity_id,))
            return cur.fetchone()

def update_metadata(entity_type: str, entity_id: str, patch: Dict[str, Any]):
    """Shallow-merge patch into the entity's metadata, atomically at the
    row level (pass-4 fix, 2026-11-22): the previous read-modify-write
    raced across actors - the executor's probe records and the
    orchestrator's acceptance write to the same work order's metadata
    from different processes, and a lost update could silently drop
    accepted_by or a probe record. jsonb || is the same shallow merge,
    performed by the database in one statement."""
    table = entity_table(entity_type)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE {table} SET metadata = COALESCE(metadata, '{{}}'::jsonb) || %s::jsonb, updated_at=now() WHERE id=%s",
                        (json.dumps(patch), entity_id))

def validate_depends_on(entity_type: str, depends_on: List[str]):
    if not depends_on:
        return True
    table = entity_table(entity_type)
    with get_conn() as conn:
        with conn.cursor() as cur:
            placeholders = ",".join(["%s"]*len(depends_on))
            cur.execute(f"SELECT id FROM {table} WHERE id IN ({placeholders})", depends_on)
            found = {str(r["id"]) for r in cur.fetchall()}
            missing = set(str(d) for d in depends_on) - found
            if missing:
                raise ValueError(f"depends_on references missing ids: {missing}")
    return True

def dependencies_done(entity_type: str, entity_id: str) -> bool:
    entity = get_entity(entity_type, entity_id)
    if not entity:
        return False
    depends_on = entity.get("depends_on") or []
    if not depends_on:
        return True
    table = entity_table(entity_type)
    with get_conn() as conn:
        with conn.cursor() as cur:
            placeholders = ",".join(["%s"]*len(depends_on))
            cur.execute(f"SELECT id, status FROM {table} WHERE id IN ({placeholders})", depends_on)
            rows = cur.fetchall()
            # distinct-count: a duplicated id in depends_on must not make
            # this permanently False (the IN query returns distinct rows)
            if len(rows) != len({str(d) for d in depends_on}):
                return False
            for r in rows:
                if r["status"] != "done":
                    return False
    return True

def check_status(entity_type: str, entity_id: str, expected: str):
    e = get_entity(entity_type, entity_id)
    if not e:
        raise ValueError("not found")
    if e["status"] != expected:
        raise ValueError(f"status precondition failed: expected {expected}, got {e['status']}")

def get_children(entity_type: str, entity_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            if entity_type == "project":
                cur.execute("SELECT id, status FROM todo_tasks WHERE project_id=%s", (entity_id,))
            elif entity_type == "task":
                cur.execute("SELECT id, status FROM todo_steps WHERE task_id=%s", (entity_id,))
            elif entity_type == "step":
                cur.execute("SELECT id, status FROM todo_work_orders WHERE step_id=%s", (entity_id,))
            else:
                return []
            return cur.fetchall()

def child_type_for(parent_type: str) -> str:
    mapping = {
        "project": "task",
        "task": "step",
        "step": "work_order",
    }
    return mapping.get(parent_type)

# --- Workflow templates -------------------------------------------------

def validate_dag(step_dag: Any):
    """A template step DAG: [{key, name, owner, depends_on:[keys], acceptance}].
    Every step: unique key, one allowlisted owner, one non-empty acceptance,
    dependencies that resolve inside the DAG, and no cycles."""
    if not isinstance(step_dag, list) or not step_dag:
        raise ValueError("step_dag must be a non-empty list of steps")
    keys = []
    for s in step_dag:
        if not isinstance(s, dict):
            raise ValueError("each step must be an object")
        key = s.get("key")
        if not key or not isinstance(key, str):
            raise ValueError("each step needs a string key")
        if key in keys:
            raise ValueError(f"duplicate step key: {key}")
        keys.append(key)
        if not s.get("name"):
            raise ValueError(f"step {key}: name required")
        if s.get("owner") not in ALLOWED_AGENTS:
            raise ValueError(f"step {key}: owner must be one of {sorted(ALLOWED_AGENTS)}")
        if not s.get("acceptance"):
            raise ValueError(f"step {key}: acceptance text required (a step is a gate with one acceptance check)")
        for dep in s.get("depends_on") or []:
            if dep not in keys and dep not in [x.get("key") for x in step_dag]:
                raise ValueError(f"step {key}: depends_on references unknown key {dep}")
    # acyclicity (Kahn)
    deps = {s["key"]: list(s.get("depends_on") or []) for s in step_dag}
    resolved = set()
    progress = True
    while progress:
        progress = False
        for k, ds in deps.items():
            if k not in resolved and all(d in resolved for d in ds):
                resolved.add(k)
                progress = True
    if len(resolved) != len(deps):
        raise ValueError("step_dag has a dependency cycle")
    return True

def get_template_row(name: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM todo_workflow_templates WHERE name=%s", (name,))
            return cur.fetchone()

def get_template_version(template_id: str, version: Optional[int] = None):
    with get_conn() as conn:
        with conn.cursor() as cur:
            if version is None:
                cur.execute(
                    "SELECT * FROM todo_workflow_template_versions WHERE template_id=%s ORDER BY version DESC LIMIT 1",
                    (template_id,))
            else:
                cur.execute(
                    "SELECT * FROM todo_workflow_template_versions WHERE template_id=%s AND version=%s",
                    (template_id, version))
            return cur.fetchone()

# --- Tools: templates ---------------------------------------------------

@mcp.tool(name="todo.create_template")
def create_template(name: str, step_dag: List[Dict[str, Any]], description: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    validate_dag(step_dag)
    validate_step_requirements(step_dag)
    if get_template_row(name):
        raise ValueError(f"template already exists: {name} (add a new version instead)")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_workflow_templates (name, description) VALUES (%s,%s) RETURNING id",
                (name, description))
            tid = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO todo_workflow_template_versions (template_id, version, step_dag, metadata) VALUES (%s,1,%s,%s)",
                (tid, json.dumps(step_dag), json.dumps(metadata or {})))
    return {"id": str(tid), "name": name, "version": 1}

@mcp.tool(name="todo.add_template_version")
def add_template_version(name: str, step_dag: List[Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    validate_dag(step_dag)
    validate_step_requirements(step_dag)
    tpl = get_template_row(name)
    if not tpl:
        raise ValueError(f"template not found: {name}")
    latest = get_template_version(str(tpl["id"]))
    new_version = (latest["version"] + 1) if latest else 1
    guarded("add_template_version", "template", str(tpl["id"]),
            {"name": name, "new_version": new_version,
             "new_keys": [s.get("key") for s in step_dag]})
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_workflow_template_versions (template_id, version, step_dag, metadata) VALUES (%s,%s,%s,%s)",
                (tpl["id"], new_version, json.dumps(step_dag), json.dumps(metadata or {})))
    return {"id": str(tpl["id"]), "name": name, "version": new_version}

@mcp.tool(name="todo.list_templates")
def list_templates():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT t.id, t.name, t.description,
                          (SELECT MAX(v.version) FROM todo_workflow_template_versions v WHERE v.template_id = t.id) AS latest_version,
                          (SELECT COUNT(*) FROM todo_workflow_template_versions v WHERE v.template_id = t.id) AS versions
                   FROM todo_workflow_templates t ORDER BY t.name""")
            return cur.fetchall()

@mcp.tool(name="todo.get_template")
def get_template(name: str, version: Optional[int] = None):
    tpl = get_template_row(name)
    if not tpl:
        raise ValueError(f"template not found: {name}")
    ver = get_template_version(str(tpl["id"]), version)
    if not ver:
        raise ValueError(f"template version not found: {name} v{version}")
    dag = ver["step_dag"]
    if isinstance(dag, str):
        dag = json.loads(dag)
    vmeta = ver.get("metadata") or {}
    if isinstance(vmeta, str):
        vmeta = json.loads(vmeta)
    return {"name": name, "version": ver["version"], "step_dag": dag, "metadata": vmeta}

@mcp.tool(name="todo.instantiate_task")
def instantiate_task(project_id: str, template_name: str, name: str, version: Optional[int] = None, bank_id: Optional[str] = None, due_at: Optional[str] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    tpl = get_template_row(template_name)
    if not tpl:
        raise ValueError(f"template not found: {template_name}")
    ver = get_template_version(str(tpl["id"]), version)
    if not ver:
        raise ValueError(f"template version not found: {template_name} v{version}")
    dag = ver["step_dag"]
    if isinstance(dag, str):
        dag = json.loads(dag)
    validate_dag(dag)
    vmeta = ver.get("metadata") or {}
    if isinstance(vmeta, str):
        vmeta = json.loads(vmeta)
    audit_required = vmeta.get("audit_required")
    if audit_required is None:
        audit_required = (template_name == "programming-build")
    meta = {"template": template_name, "template_version": ver["version"], "deviations": [],
            "template_metadata": vmeta, "audit_required": bool(audit_required)}
    if due_at:
        meta["due_at"] = due_at
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_tasks (project_id, name, bank_id, status, template_id, template_version, metadata) VALUES (%s,%s,%s,'open',%s,%s,%s) RETURNING id",
                (project_id, name, bank_id, tpl["id"], ver["version"], json.dumps(meta)))
            task_id = cur.fetchone()["id"]
            key_to_id = {}
            for idx, s in enumerate(dag):
                smeta = {"agent": s["owner"], "key": s["key"], "acceptance": s["acceptance"], "template_step": True}
                if s.get("model_requirement"):
                    smeta["model_requirement"] = s["model_requirement"]
                if s.get("placement"):
                    smeta["placement"] = s["placement"]
                if s.get("max_duration_minutes"):
                    smeta["max_duration_minutes"] = int(s["max_duration_minutes"])
                if s.get("switch_step"):
                    smeta["switch_step"] = True
                cur.execute(
                    "INSERT INTO todo_steps (task_id, name, order_idx, status, depends_on, metadata) VALUES (%s,%s,%s,'open','{}',%s) RETURNING id",
                    (task_id, s["name"], idx, json.dumps(smeta)))
                key_to_id[s["key"]] = cur.fetchone()["id"]
            for s in dag:
                deps = [str(key_to_id[d]) for d in (s.get("depends_on") or [])]
                if deps:
                    cur.execute(
                        "UPDATE todo_steps SET depends_on=%s WHERE id=%s",
                        (deps, key_to_id[s["key"]]))
    return {"id": str(task_id), "template": template_name, "template_version": ver["version"],
            "steps": {k: str(v) for k, v in key_to_id.items()}}

# --- Tools: structure ---------------------------------------------------

@mcp.tool(name="todo.create_project")
def create_project(name: str, description: Optional[str] = None, bank_id: Optional[str] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_projects (name, description, bank_id, status) VALUES (%s,%s,%s,'open') RETURNING id",
                (name, description, bank_id))
            pid = cur.fetchone()["id"]
    return {"id": str(pid)}

@mcp.tool(name="todo.create_task_instance")
def create_task_instance(project_id: str, name: str, bank_id: Optional[str] = None, depends_on: Optional[List[str]] = None, level: Optional[int] = None, due_at: Optional[str] = None):
    """An ad-hoc task (instance with no template). For templated work, use
    todo.instantiate_task so the instance carries its template stamp."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    depends_on = depends_on or []
    validate_depends_on("task", depends_on)
    if level is not None and int(level) not in (1, 2, 3, 4, 5):
        raise ValueError("level must be 1-5 (L1 is reserved for madchaz's live short requests; design ideas are L4)")
    meta = {}
    if level is not None:
        meta["level"] = int(level)
    if due_at:
        meta["due_at"] = due_at
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_tasks (project_id, name, bank_id, status, depends_on, metadata) VALUES (%s,%s,%s,'open',%s,%s) RETURNING id",
                (project_id, name, bank_id, depends_on, json.dumps(meta)))
            tid = cur.fetchone()["id"]
    return {"id": str(tid)}

@mcp.tool(name="todo.create_step")
def create_step(task_id: str, name: str, order_idx: int = 0, depends_on: Optional[List[str]] = None, agent: Optional[str] = None, key: Optional[str] = None, model_requirement: Optional[str] = None, placement: Optional[str] = None, max_duration_minutes: Optional[int] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    depends_on = depends_on or []
    validate_depends_on("step", depends_on)
    if key:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT metadata FROM todo_steps WHERE task_id=%s AND status<>'cancelled'", (task_id,))
                for r in cur.fetchall():
                    if _meta_of(r).get("key") == key:
                        raise ValueError(f"step key '{key}' already exists on a live step of this task")
    if model_requirement or placement:
        validate_step_requirements([{"key": key, "name": name,
                                     "model_requirement": model_requirement,
                                     "placement": placement}])
    meta = {}
    if agent:
        meta["agent"] = agent
    if key:
        meta["key"] = key
    if model_requirement:
        meta["model_requirement"] = model_requirement
    if placement:
        meta["placement"] = placement
    if max_duration_minutes is not None:
        # Declared chunk bound (2026-12-01 fill design): an L5 step is
        # fill-eligible only with one; the get-back hold's expected
        # bound is computed from it. Stored as step metadata.
        try:
            md = int(max_duration_minutes)
        except (TypeError, ValueError):
            raise ValueError("max_duration_minutes must be a positive integer")
        if md <= 0:
            raise ValueError("max_duration_minutes must be a positive integer")
        meta["max_duration_minutes"] = md
    metadata = json.dumps(meta) if meta else "{}"
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_steps (task_id, name, order_idx, status, depends_on, metadata) VALUES (%s,%s,%s,'open',%s,%s) RETURNING id",
                (task_id, name, order_idx, depends_on, metadata))
            sid = cur.fetchone()["id"]
    # a step added to a templated task after instantiation is a deviation: record it
    task = get_entity("task", task_id)
    if task and task.get("template_id"):
        meta = task.get("metadata") or {}
        if isinstance(meta, str):
            meta = json.loads(meta)
        deviations = meta.get("deviations") or []
        deviations.append({"action": "step_added", "step_id": str(sid), "name": name,
                           "at": int(time.time())})
        update_metadata("task", task_id, {"deviations": deviations})
    return {"id": str(sid)}

def _guard_cancel_work_order(work_order_id, force):
    """Cancel-with-grant guard (2026-12-01, the arm-1 orphan fix): a
    work order with a BOUND grant has a live worker under it; cancelling
    it orphans the worker against the ledger. Refuse (denial recorded)
    unless force - force is the on-record override. A merely held
    (unbound) grant does not block: it is released by the cancel."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            _expire_held(cur)
            cur.execute("SELECT * FROM todo_slot_grants WHERE work_order_id=%s AND state IN ('held','bound')", (work_order_id,))
            grows = cur.fetchall()
    bound = [g for g in grows if g["state"] == "bound"]
    if bound and not force:
        _record_denial("work_order", work_order_id, "cancel_work_order", "cancel_work_order",
                       "cancel_with_bound_grant",
                       {"work_order_id": work_order_id, "grant_id": str(bound[0]["id"]),
                        "node": bound[0]["node"], "session_id": bound[0].get("session_id")})
        raise ValueError("this work order has a BOUND slot grant (a live worker session) - cancelling it would orphan the worker (the 2026-12-01 arm-1 defect). Release the slot or let the worker finish first; pass force=true to cancel anyway - the grant is then released and the orphaning is on the record")
    return grows


def _cancel_wo_grant_effects(work_order_id, reason):
    """After a work-order cancel lands: release any active grants and
    cancel any queued slot request for the order, in one pass - a
    cancellation never leaves ledger debris behind it."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_slot_grants SET state='released', released_at=now(), release_reason=%s WHERE work_order_id=%s AND state IN ('held','bound')",
                        (f"work order cancelled ({reason})", work_order_id))
            cur.execute("UPDATE todo_slot_requests SET state='cancelled', updated_at=now() WHERE work_order_id=%s AND state IN ('queued','granted')",
                        (work_order_id,))


@mcp.tool(name="todo.cancel_element")
def cancel_element(entity_type: str, entity_id: str, reason: str, expected_revision: Optional[int] = None, force: bool = False):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if entity_type not in ALLOWED_ENTITY_TYPES:
        raise ValueError("invalid entity type")
    entity = get_entity(entity_type, entity_id)
    if not entity:
        raise ValueError("entity not found")
    if entity["status"] in ("done", "cancelled"):
        raise ValueError(f"cannot cancel element in status {entity['status']}")
    check_revision(entity_type, entity_id, expected_revision)
    guarded("cancel_element", entity_type, entity_id, {"reason": reason, "force": force})
    if entity_type == "work_order":
        _guard_cancel_work_order(entity_id, force)
    from_status = entity["status"]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE {entity_table(entity_type)} SET status='cancelled', revision=revision+1, updated_at=now() WHERE id=%s", (entity_id,))
            write_transition(conn, entity_type, entity_id, from_status, "cancelled", "orchestrator")
    insert_comment(entity_type, entity_id, "orchestrator", f"cancelled: {reason}")
    if entity_type == "work_order":
        _cancel_wo_grant_effects(entity_id, reason)
    if entity_type == "step":
        task = get_entity("task", str(entity["task_id"]))
        if task and task.get("template_id"):
            meta = task.get("metadata") or {}
            if isinstance(meta, str):
                meta = json.loads(meta)
            deviations = meta.get("deviations") or []
            deviations.append({"action": "step_cancelled", "step_id": entity_id,
                               "reason": reason, "at": int(time.time())})
            update_metadata("task", str(entity["task_id"]), {"deviations": deviations})
    return {"ok": True}

@mcp.tool(name="todo.mint_token")
def mint_token_tool(token_cls: str, binding: Optional[Dict[str, Any]] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if token_cls not in ("worker", "step_owner", "validator", "executor"):
        raise ValueError("invalid class")
    # 2026-11-20 (Muse, at madchaz's direction): worker TTL 15 min -> 4 h.
    # A worker token must span the whole lifecycle of its work order,
    # including the accept/validate wait; 15 min expired mid-closing
    # (breakpoint e78fbac8). The token stays bound to exactly one work order.
    ttl = 4*60*60 if token_cls == "worker" else 60*60
    token = mint_token(token_cls, binding or {}, ttl)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    # 2026-11-22 batch 4: return the expiry so callers can reason about
    # token lifetime from the response instead of the skill's TTL table.
    # Decoded from the token's own payload - the payload is the source.
    try:
        payload_b64 = token.split(".")[0]
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4)))
        expires_at = int(payload["exp"])
    except Exception:
        expires_at = int(time.time()) + ttl
    return {"token": token, "token_hash": token_hash,
            "token_cls": token_cls, "expires_at": expires_at}

# --- Tools: reading -----------------------------------------------------

@mcp.tool(name="todo.list_projects")
def list_projects():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, status FROM todo_projects ORDER BY created_at")
            return cur.fetchall()

@mcp.tool(name="todo.list_tasks")
def list_tasks(project_id: Optional[str] = None):
    """Tasks are workflow INSTANCES (one run of a workflow, or an ad-hoc run)."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            if project_id:
                cur.execute("SELECT id, project_id, name, status, template_id, template_version, revision, depends_on FROM todo_tasks WHERE project_id=%s ORDER BY created_at", (project_id,))
            else:
                cur.execute("SELECT id, project_id, name, status, template_id, template_version, revision, depends_on FROM todo_tasks ORDER BY created_at")
            rows = cur.fetchall()
            for r in rows:
                r["depends_on"] = _deps_of(r)
            return rows

def _deps_of(row):
    """Normalize a row's depends_on to a list of id strings. The column
    is jsonb: a list of ids, or '{}' for rows never given dependencies.
    Read verbs surface it (2026-11-22 fix, Muse at madchaz's
    direction): the orchestrator could not see step dependencies in
    any read output and inferred them from list order, defaulting to
    serial dispatch. The store held the fact; the reads hid it."""
    deps = (row or {}).get("depends_on") or []
    if isinstance(deps, dict):
        return []
    return [str(d) for d in deps]


def _meta_parse(row):
    """Parse a row's jsonb metadata to a dict ({} when absent)."""
    m = (row or {}).get("metadata") or {}
    if isinstance(m, str):
        try:
            m = json.loads(m)
        except Exception:
            m = {}
    return m if isinstance(m, dict) else {}


def _lift_wo(row):
    """Surface a work order's decision-relevant metadata as fields
    (2026-11-22 read-richness fix): accepted_by and the executor's
    probe records were stored only inside metadata, which no read
    verb returned - acceptance was invisible and the probe flow
    could only be checked by attempting validation and reading the
    guard's refusal. The full metadata stays available through
    todo.get_work_order."""
    meta = _meta_parse(row)
    row["accepted_by"] = meta.get("accepted_by")
    row["probe_result"] = meta.get("probe_result")
    row["probe_confirm"] = meta.get("probe_confirm")
    row.pop("metadata", None)
    return row


@mcp.tool(name="todo.list_steps")
def list_steps(task_id: Optional[str] = None):
    with get_conn() as conn:
        with conn.cursor() as cur:
            if task_id:
                cur.execute("SELECT id, task_id, name, status, revision, depends_on, order_idx, metadata FROM todo_steps WHERE task_id=%s ORDER BY order_idx, created_at", (task_id,))
            else:
                cur.execute("SELECT id, task_id, name, status, revision, depends_on, order_idx, metadata FROM todo_steps ORDER BY order_idx, created_at")
            rows = cur.fetchall()
            for r in rows:
                r["depends_on"] = _deps_of(r)
                _m = _meta_parse(r)
                r["agent"] = _m.get("agent")
                r["key"] = _m.get("key")
                r.pop("metadata", None)
            return rows

@mcp.tool(name="todo.list_work_orders")
def list_work_orders(step_id: Optional[str] = None):
    with get_conn() as conn:
        with conn.cursor() as cur:
            if step_id:
                cur.execute("SELECT id, step_id, name, status, revision, assigned_worker, artifact_path, subagent_session_id, metadata FROM todo_work_orders WHERE step_id=%s ORDER BY created_at", (step_id,))
            else:
                cur.execute("SELECT id, step_id, name, status, revision, assigned_worker, artifact_path, subagent_session_id, metadata FROM todo_work_orders ORDER BY created_at")
            rows = cur.fetchall()
            for r in rows:
                _lift_wo(r)
            return rows

@mcp.tool(name="todo.get_work_order")
def get_work_order(work_order_id: str):
    """Full detail for one work order: every column, metadata included
    (accepted_by, the structured completion, probe_result /
    probe_confirm, guard notes). The list reads stay lean; this is
    the detail view (2026-11-22)."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM todo_work_orders WHERE id=%s", (work_order_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError(f"work order not found: {work_order_id}")
            row["metadata"] = _meta_parse(row)
            return row

@mcp.tool(name="todo.get_task")
def get_task(task_id: str):
    """Full detail for one task: every column, metadata parsed (the
    template stamp and recorded deviations live there), depends_on
    normalized. Symmetry with todo.get_work_order (2026-11-22 batch 4)."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM todo_tasks WHERE id=%s", (task_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError(f"task not found: {task_id}")
            row["metadata"] = _meta_parse(row)
            row["depends_on"] = _deps_of(row)
            return row

@mcp.tool(name="todo.get_step")
def get_step(step_id: str):
    """Full detail for one step: every column, metadata parsed (owner,
    template key), depends_on normalized. Symmetry with
    todo.get_work_order (2026-11-22 batch 4)."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM todo_steps WHERE id=%s", (step_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError(f"step not found: {step_id}")
            row["metadata"] = _meta_parse(row)
            row["depends_on"] = _deps_of(row)
            return row

@mcp.tool(name="todo.list_comments")
def list_comments(entity_type: str, entity_id: str, limit: Optional[int] = None):
    if entity_type not in COMMENTABLE_ENTITY_TYPES:
        raise ValueError("invalid entity type")
    with get_conn() as conn:
        with conn.cursor() as cur:
            if limit:
                cur.execute("SELECT id, author, body, created_at FROM (SELECT id, author, body, created_at FROM todo_comments WHERE entity_type=%s AND entity_id=%s ORDER BY created_at DESC LIMIT %s) recent ORDER BY created_at", (entity_type, entity_id, int(limit)))
            else:
                cur.execute("SELECT id, author, body, created_at FROM todo_comments WHERE entity_type=%s AND entity_id=%s ORDER BY created_at", (entity_type, entity_id))
            return cur.fetchall()

@mcp.tool(name="todo.list_events")
def list_events(entity_type: str, entity_id: str):
    if entity_type not in ALLOWED_ENTITY_TYPES:
        raise ValueError("invalid entity type")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, from_status, to_status, actor_class, actor_id, timestamp FROM todo_transition_events WHERE entity_type=%s AND entity_id=%s ORDER BY timestamp", (entity_type, entity_id))
            return cur.fetchall()

@mcp.tool(name="todo.agent_load")
def agent_load():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT assigned_worker, open_tasks, in_progress_tasks, done_proposed_tasks, done_tasks FROM todo_agent_load")
            return cur.fetchall()

@mcp.tool(name="todo.board_view")
def board_view(project_id: Optional[str] = None):
    # 2026-11-19 fix (Muse, at madchaz's direction): the previous version
    # called derived_state() for every node; derived_state/rollup_label
    # recurse over the whole subtree per node and every helper opens a fresh
    # database connection - tens of thousands of connections per call over a
    # ~250-row board, which wedged this server while Postgres sat idle. The
    # board is now computed in memory from the four result sets below, with
    # identical derived/rollup semantics, memoized per entity. Four queries,
    # one connection, no recursion into the database.
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, status FROM todo_projects ORDER BY created_at")
            projects_raw = cur.fetchall()
            cur.execute("SELECT id, project_id, name, status, template_id, template_version, depends_on FROM todo_tasks ORDER BY created_at")
            tasks_raw = cur.fetchall()
            task_levels = _effective_levels(cur)
            task_holds = _task_hold_map(cur)
            cur.execute("SELECT id, task_id, name, status, order_idx, depends_on, metadata FROM todo_steps ORDER BY order_idx, created_at")
            steps_raw = cur.fetchall()
            cur.execute("SELECT id, step_id, name, status, revision, assigned_worker, artifact_path, subagent_session_id, metadata FROM todo_work_orders ORDER BY created_at")
            orders_raw = cur.fetchall()

    by_id = {
        "project": {str(r["id"]): r for r in projects_raw},
        "task": {str(r["id"]): r for r in tasks_raw},
        "step": {str(r["id"]): r for r in steps_raw},
        "work_order": {str(r["id"]): r for r in orders_raw},
    }
    tasks_by_proj = {}
    for t in tasks_raw:
        tasks_by_proj.setdefault(str(t["project_id"]), []).append(t)
    steps_by_task = {}
    for s in steps_raw:
        steps_by_task.setdefault(str(s["task_id"]), []).append(s)
    orders_by_step = {}
    for o in orders_raw:
        orders_by_step.setdefault(str(o["step_id"]), []).append(o)

    def children_of(entity_type, eid):
        if entity_type == "project":
            return tasks_by_proj.get(eid, [])
        if entity_type == "task":
            return steps_by_task.get(eid, [])
        if entity_type == "step":
            return orders_by_step.get(eid, [])
        return []

    memo = {}

    def compute(entity_type, row):
        eid = str(row["id"])
        key = (entity_type, eid)
        if key in memo:
            return memo[key]
        children = children_of(entity_type, eid)
        if not children:
            rollup = None
        else:
            ct = child_type_for(entity_type)
            rolls = []
            for c in children:
                cds = compute(ct, c)
                rolls.append(cds["rollup"] if cds["rollup"] is not None else c["status"])
            normed = [str(r).lower() for r in rolls]
            if all(r == "done" for r in normed):
                rollup = "done"
            elif any(r in ("in_progress", "done_proposed", "in progress") for r in normed):
                rollup = "In progress"
            elif all(r == "open" for r in normed):
                rollup = "open"
            else:
                rollup = "In progress"
        status = row["status"]
        if status != "open":
            derived = status
        else:
            deps = row.get("depends_on") or []
            dep_rows = [by_id[entity_type].get(str(d)) for d in deps]
            if any(dr is not None and dr["status"] == "cancelled" for dr in dep_rows):
                derived = "blocked"
            elif not deps or (len({str(d) for d, dr in zip(deps, dep_rows) if dr is not None}) == len(deps)
                              and all(dr["status"] == "done" for dr in dep_rows if dr is not None)):
                derived = "ready"
            else:
                derived = "waiting"
        out = {"derived": derived, "rollup": rollup}
        memo[key] = out
        return out

    def build_node(entity_type, row):
        ds = compute(entity_type, row)
        node = {
            "id": str(row["id"]),
            "name": row["name"],
            "status": row["status"],
            "derived": ds["derived"],
            "rollup": ds["rollup"],
        }
        if entity_type in ("task", "step"):
            node["depends_on"] = _deps_of(row)
        if entity_type == "task":
            lv = task_levels.get(str(row["id"]))
            if lv:
                node["level"] = lv[1]
                node["level_base"] = lv[0]
                node["level_why"] = lv[2]
            hd = task_holds.get(str(row["id"]))
            if hd:
                node["hold"] = hd
        if entity_type == "step":
            node["order_idx"] = row.get("order_idx")
        if entity_type == "work_order":
            node["assigned_worker"] = row.get("assigned_worker")
            node["artifact_path"] = row.get("artifact_path")
            node["subagent_session_id"] = (str(row["subagent_session_id"]) if row.get("subagent_session_id") else None)
            _lift_wo(row)
            node["accepted_by"] = row.get("accepted_by")
            node["probe_result"] = row.get("probe_result")
            node["probe_confirm"] = row.get("probe_confirm")
        return node

    projects = []
    for p in projects_raw:
        pid = str(p["id"])
        proj_node = build_node("project", p)
        tlist = []
        for t in tasks_by_proj.get(pid, []):
            tnode = build_node("task", t)
            if t.get("template_id"):
                tnode["template_id"] = str(t["template_id"])
                tnode["template_version"] = t.get("template_version")
            steps = []
            for s in steps_by_task.get(str(t["id"]), []):
                snode = build_node("step", s)
                meta = s.get("metadata") or {}
                if isinstance(meta, str):
                    try:
                        meta = json.loads(meta)
                    except Exception:
                        meta = {}
                snode["agent"] = meta.get("agent")
                snode["key"] = meta.get("key")
                orders = []
                for o in orders_by_step.get(str(s["id"]), []):
                    orders.append(build_node("work_order", o))
                snode["work_orders"] = orders
                steps.append(snode)
            tnode["steps"] = steps
            tlist.append(tnode)
        proj_node["tasks"] = tlist
        projects.append(proj_node)

    if project_id:
        projects = [p for p in projects if p["id"] == str(project_id)]
    return {"projects": projects}

# --- WS4 guards (activated 2026-11-22) ------------------------------------
# Deny-only, per the WS1 framework. Each guard checks a mechanical
# predicate; adequacy judgments stay with the validator (plan C14).

def _meta_of(entity):
    m = (entity or {}).get("metadata") or {}
    if isinstance(m, str):
        m = json.loads(m)
    return m

def guard_probe_validate(entity_type, entity_id, ctx):
    """A completion that declares a probe may not validate until the
    executor has graded THAT completion (verdict) and re-graded it
    after acceptance with an identical digest (confirm). The pair is
    the before/after snapshot comparison: an artifact swapped after
    acceptance changes the confirm digest and refuses the closure."""
    if entity_type != "work_order":
        return
    meta = _meta_of(get_entity("work_order", entity_id))
    comp = meta.get("completion") or {}
    if not comp.get("probe_id"):
        return
    pr = meta.get("probe_result") or {}
    if pr.get("probe_id") != comp["probe_id"] or pr.get("completion_at") != comp.get("at"):
        raise GuardDenied("probe",
                          "no executor verdict recorded for this completion yet",
                          {"probe_id": comp["probe_id"]})
    pc = meta.get("probe_confirm") or {}
    if pc.get("completion_at") != comp.get("at"):
        raise GuardDenied("probe",
                          "post-acceptance confirmation probe not yet recorded",
                          {"probe_id": comp["probe_id"]})
    if pc.get("digest") != pr.get("digest"):
        raise GuardDenied("probe",
                          "confirmation digest differs from verdict digest - the artifact changed after acceptance",
                          {"probe_id": comp["probe_id"], "verdict": pr.get("digest"), "confirm": pc.get("digest")})

def guard_audit_validate(entity_type, entity_id, ctx):
    """In an audit_required task, the audit gate holds the steps that
    DEPEND on the audit step (directly or transitively): they may not
    validate done before the audit step itself - final validation waits
    in done_proposed while the audit runs against the work (the C2
    choreography, AGENTS.md 3.6). Steps the audit consumes (everything
    that does not depend on it) validate freely: holding them hostage
    deadlocks the task, because a step cannot start until its
    depends_on are done, so the audit would never get its inputs
    (batch 11, 2026-11-22 - found by the workflow-creation test
    instance e706d9dc, whose interview step could not start behind a
    guard-held plan step)."""
    if entity_type != "step":
        return
    step = get_entity("step", entity_id)
    if not step:
        return
    task = get_entity("task", str(step["task_id"]))
    if not _meta_of(task).get("audit_required"):
        return
    if _meta_of(step).get("key") == "audit":
        return
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, status, metadata, depends_on FROM todo_steps WHERE task_id=%s", (str(step["task_id"]),))
            rows = cur.fetchall()
    audit = [r for r in rows if _meta_of(r).get("key") == "audit"]
    if any(r["status"] == "done" for r in audit):
        return
    if not audit:
        raise GuardDenied("audit",
                          "audit_required task has no audit step; create one with key 'audit' (todo.create_step) and complete it - the steps gated by the audit cannot validate until an audit step is done",
                          {"task_id": str(step["task_id"])})
    def _deps(r):
        d = r.get("depends_on") or []
        if isinstance(d, str):
            d = json.loads(d)
        return [str(x) for x in d]
    audit_ids = {str(r["id"]) for r in audit}
    deps_by_id = {str(r["id"]): _deps(r) for r in rows}
    seen, stack = set(), list(deps_by_id.get(str(entity_id), []))
    depends_on_audit = False
    while stack:
        cur_id = stack.pop()
        if cur_id in seen:
            continue
        seen.add(cur_id)
        if cur_id in audit_ids:
            depends_on_audit = True
            break
        stack.extend(deps_by_id.get(cur_id, []))
    if not depends_on_audit:
        return
    if all(r["status"] == "cancelled" for r in audit):
        raise GuardDenied("audit",
                          "the audit step is cancelled and no audit step has validated; create a replacement step with key 'audit' (todo.create_step) and complete it - this task cannot validate until an audit step is done",
                          {"task_id": str(step["task_id"])})
    raise GuardDenied("audit",
                      "audit step is not validated done yet; this step waits in done_proposed",
                      {"task_id": str(step["task_id"])})

def _active_descendants(entity_type, entity_id):
    active = []
    def walk(et, eid, depth):
        for c in get_children(et, eid):
            if c["status"] in ("in_progress", "done_proposed"):
                active.append((child_type_for(et), str(c["id"]), c["status"]))
            if depth < 3:
                walk(child_type_for(et), str(c["id"]), depth + 1)
    walk(entity_type, entity_id, 0)
    return active

def guard_cancel_destructive(entity_type, entity_id, ctx):
    """Cancelling an element with live work under it is refused unless
    the caller passes force=true (recorded). Parked debris has no
    active descendants and cancels freely, as before."""
    if ctx.get("force"):
        return
    active = _active_descendants(entity_type, entity_id)
    if active:
        raise GuardDenied("destructive",
                          f"element has {len(active)} active descendant(s) (in_progress/done_proposed); cancel them first or pass force=true",
                          {"active": active[:10]})

def guard_template_version_guard(entity_type, entity_id, ctx):
    """A new template version may not DROP a step key while live
    (non-terminal) instances of the template exist - their gates
    would lose meaning mid-flight."""
    tpl_row = None
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM todo_workflow_templates WHERE name=%s", (ctx.get("name"),))
            tpl_row = cur.fetchone()
    if not tpl_row:
        return
    latest = get_template_version(str(tpl_row["id"]))
    if not latest:
        return
    dag = latest["step_dag"]
    if isinstance(dag, str):
        dag = json.loads(dag)
    prev_keys = {s.get("key") for s in dag}
    dropped = prev_keys - set(ctx.get("new_keys") or [])
    if not dropped:
        return
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM todo_tasks WHERE template_id=%s AND status NOT IN ('done','cancelled')",
                        (str(tpl_row["id"]),))
            live = cur.fetchone()["n"]
    if live:
        raise GuardDenied("destructive",
                          f"new version drops step key(s) {sorted(dropped)} while {live} live instance(s) of this template exist",
                          {"dropped": sorted(dropped), "live_instances": live})

def guard_cancel_audit_step(entity_type, entity_id, ctx):
    """Cancelling the audit step of an audit_required task while sibling
    steps are live would deadlock the task: the audit guard requires an
    audit step done, and a cancelled step can never be done (third
    review, 2026-11-22). Refused unless force=true (recorded, as with
    other destructive acts). Recovery exists regardless: a replacement
    step can be created with todo.create_step(key='audit')."""
    if entity_type != "step" or ctx.get("force"):
        return
    step = get_entity("step", entity_id)
    if not step or _meta_of(step).get("key") != "audit":
        return
    task = get_entity("task", str(step["task_id"]))
    if not task or not _meta_of(task).get("audit_required"):
        return
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM todo_steps WHERE task_id=%s AND id<>%s AND status NOT IN ('done','cancelled')",
                        (str(step["task_id"]), entity_id))
            live = cur.fetchone()["n"]
    if live:
        raise GuardDenied("destructive",
                          f"this is the audit step of an audit_required task with {live} live sibling step(s); cancelling it deadlocks the task's validations - complete or cancel the siblings first, or pass force=true",
                          {"task_id": str(step["task_id"]), "live_siblings": live})

GUARDS["validate_done"].extend([guard_probe_validate, guard_audit_validate])
GUARDS["cancel_element"].append(guard_cancel_destructive)
GUARDS["cancel_element"].append(guard_cancel_audit_step)
GUARDS["add_template_version"].append(guard_template_version_guard)

# --- Tools: work-order lifecycle ----------------------------------------
# A worker token binds to ONE work order: binding {"work_order_id": "<id>"}.
# A step_owner token binds to an agent identity: binding {"agent": "<name>"}
# and may act only on steps whose metadata.agent equals that identity.

def _worker_bound_work_order(auth, work_order_id: str):
    if not auth or auth.get("cls") != "worker":
        raise PermissionError("worker required")
    binding = auth.get("binding", {})
    if binding.get("work_order_id") != work_order_id:
        raise PermissionError("worker bound to different work order")

def _step_owner_of(auth, step_id: str):
    if not auth or auth.get("cls") != "step_owner":
        raise PermissionError("step_owner required")
    step = get_entity("step", step_id)
    if not step:
        raise ValueError("step not found")
    meta = step.get("metadata") or {}
    if isinstance(meta, str):
        meta = json.loads(meta)
    agent = meta.get("agent")
    token_agent = auth.get("binding", {}).get("agent")
    if agent != token_agent:
        raise PermissionError("step not owned by this agent")
    return token_agent

def _provider_mismatch_taint(cur, work_order_id):
    """A work order is provider-tainted when any of its grants was
    released for provider_mismatch (2026-12-04, madchaz's ruling): the
    dispatch ran on a provider other than the grant's, so the work was
    performed by the wrong model and can never be validated as done.
    The only move is cancel + re-dispatch on the grant's model."""
    cur.execute("SELECT 1 FROM todo_slot_grants WHERE work_order_id=%s AND state='released' AND release_reason='provider_mismatch'",
                (work_order_id,))
    return cur.fetchone() is not None


@mcp.tool(name="todo.start_work_order")
@call_token
def start_work_order(work_order_id: str, expected_revision: Optional[int] = None, token: Optional[str] = None):
    auth = get_auth()
    _worker_bound_work_order(auth, work_order_id)
    order = get_entity("work_order", work_order_id)
    step_id = str(order["step_id"])
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT task_id FROM todo_steps WHERE id=%s", (step_id,))
            _srow = cur.fetchone()
            hold = _task_hold(cur, str(_srow["task_id"])) if _srow else None
    if hold:
        _record_denial("work_order", work_order_id, "start_work_order", "start_work_order",
                       "task_held", {"work_order_id": work_order_id, "hold": hold})
        raise ValueError(f"this work order's task is {_hold_reason_text(hold)} - start refused while held")
    if not dependencies_done("step", step_id):
        raise ValueError("step dependencies not done")
    check_status("work_order", work_order_id, "open")
    check_revision("work_order", work_order_id, expected_revision)
    wo_step_meta = _step_meta(step_id)
    tenant_placed = isinstance(wo_step_meta.get("placement"), str) and wo_step_meta["placement"].startswith("tenant:")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM todo_slot_grants WHERE work_order_id=%s AND state='bound'", (work_order_id,))
            bound_grant = cur.fetchone()
            tainted = _provider_mismatch_taint(cur, work_order_id)
    if tainted:
        _record_denial("work_order", work_order_id, "start_work_order", "start_work_order",
                       "provider_mismatch_taint", {"work_order_id": work_order_id})
        raise ValueError("this work order's dispatch was released for provider mismatch - its work ran on the wrong model and can never be validated; cancel it and re-dispatch on the grant's dispatch model")
    if not bound_grant and not tenant_placed:
        _record_denial("work_order", work_order_id, "start_work_order", "start_work_order",
                       "start_without_bound_grant", {"work_order_id": work_order_id})
        raise ValueError("start requires a bound slot grant for this work order - dispatch first (request_slot, spawn, bind_slot); a start with no bound grant is a cap bypass")
    if bound_grant and not tenant_placed and not bound_grant.get("provider_verified_at") and not bound_grant.get("provider_asserted_at"):
        _record_denial("work_order", work_order_id, "start_work_order", "start_work_order",
                       "start_provider_unconfirmed", {"work_order_id": work_order_id, "grant_id": str(bound_grant["id"])})
        raise ValueError("start refused: the bound grant's session provider is not yet confirmed against the grant - bind with the session's provider (it must be the grant's dispatch provider) or wait for the reconciler's verification; a session spawned on another provider is released, never confirmed")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM todo_steps WHERE id=%s", (step_id,))
            step_row = cur.fetchone()
            if step_row["status"] == "open":
                cur.execute("UPDATE todo_steps SET status='in_progress', revision=revision+1, updated_at=now() WHERE id=%s", (step_id,))
                write_transition(conn, "step", step_id, "open", "in_progress", "worker")
            cur.execute("UPDATE todo_work_orders SET status='in_progress', revision=revision+1, updated_at=now() WHERE id=%s", (work_order_id,))
            write_transition(conn, "work_order", work_order_id, "open", "in_progress", "worker")
    return {"ok": True}

ARTIFACT_KINDS = {"code", "document", "config", "service", "data", "none"}

@mcp.tool(name="todo.propose_done")
@call_token
def propose_done(work_order_id: str, comment: Optional[str] = None,
                 artifact_kind: Optional[str] = None, deployed_location: Optional[str] = None,
                 probe_id: Optional[str] = None, background_work: Optional[List[str]] = None,
                 expected_revision: Optional[int] = None, probe: Optional[Dict[str, Any]] = None, token: Optional[str] = None):
    # WS1 (2026-11-21): the structured return is the ONLY shape. A worker
    # states what kind of artifact it produced, where the change is
    # deployed or running, which acceptance probe covers it (probe_id,
    # nullable when no probe applies), and any background work it left
    # running (background_work, a list, possibly empty). Unstructured
    # proposals are refused: claims the validator cannot check are not
    # completions.
    auth = get_auth()
    _worker_bound_work_order(auth, work_order_id)
    check_status("work_order", work_order_id, "in_progress")
    check_revision("work_order", work_order_id, expected_revision)
    with get_conn() as conn:
        with conn.cursor() as cur:
            if _provider_mismatch_taint(cur, work_order_id):
                _record_denial("work_order", work_order_id, "propose_done", "propose_done",
                               "provider_mismatch_taint", {"work_order_id": work_order_id})
                raise ValueError("this work order's dispatch was released for provider mismatch - its work ran on the wrong model and can never be validated; cancel it and re-dispatch on the grant's dispatch model")
    missing = []
    if artifact_kind not in ARTIFACT_KINDS:
        missing.append("artifact_kind (one of code/document/config/service/data/none)")
    if not deployed_location:
        missing.append("deployed_location (where the change runs or lives; 'not deployed' is a value, absence is not)")
    if background_work is None:
        missing.append("background_work (list of still-running work you started, or [] )")
    if missing:
        raise ValueError("structured propose_done requires: " + "; ".join(missing))
    completion = {"artifact_kind": artifact_kind, "deployed_location": deployed_location,
                  "probe_id": probe_id, "background_work": background_work,
                  "at": int(time.time())}
    if probe is not None:
        # WS3: the acceptance probe SPEC (authored at plan time, judged by
        # the validator) rides the completion; the VM-local executor runs
        # it and records the verdict via todo.record_probe.
        completion["probe"] = probe
        if not probe_id and isinstance(probe, dict):
            completion["probe_id"] = probe.get("id")
    guarded("propose_done", "work_order", work_order_id, {"completion": completion})
    update_metadata("work_order", work_order_id, {"completion": completion})
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_work_orders SET status='done_proposed', revision=revision+1, updated_at=now() WHERE id=%s", (work_order_id,))
            write_transition(conn, "work_order", work_order_id, "in_progress", "done_proposed", "worker")
            # 2026-11-20 (Muse, at madchaz's direction): the closing comment
            # rides propose_done. A post-validation append_comment depends on
            # the worker token still being alive at closing time; validation
            # waits outlast it (breakpoint e78fbac8: token dead ~05:36 EST,
            # validation landed 06:28 EST, closing append refused). Writing
            # the comment here, atomically with the transition, removes the
            # closing-comment errand class entirely.
            if comment:
                cur.execute("INSERT INTO todo_comments (entity_type, entity_id, author, body) VALUES (%s,%s,%s,%s)",
                            ("work_order", work_order_id, "worker", comment))
    return {"ok": True, "completion": completion}

@mcp.tool(name="todo.set_artifact_path")
@call_token
def set_artifact_path(work_order_id: str, artifact_path: str, token: Optional[str] = None):
    auth = get_auth()
    _worker_bound_work_order(auth, work_order_id)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_work_orders SET artifact_path=%s, updated_at=now() WHERE id=%s", (artifact_path, work_order_id))
    return {"ok": True}

@mcp.tool(name="todo.append_comment")
@call_token
def append_comment(entity_type: str, entity_id: str, body: str, token: Optional[str] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "worker":
        raise PermissionError("worker required")
    if entity_type != "work_order":
        raise PermissionError("worker can only comment on work orders")
    _worker_bound_work_order(auth, entity_id)
    insert_comment(entity_type, entity_id, "worker", body)
    return {"ok": True}

@mcp.tool(name="todo.create_work_order")
@call_token
def create_work_order(step_id: str, name: str, assigned_worker: Optional[str] = None, token: Optional[str] = None):
    auth = get_auth()
    _step_owner_of(auth, step_id)
    guarded("create_work_order", "step", step_id, {"name": name})
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT task_id FROM todo_steps WHERE id=%s", (step_id,))
            _srow = cur.fetchone()
            hold = _task_hold(cur, str(_srow["task_id"])) if _srow else None
    if hold:
        raise ValueError(f"this step's task is {_hold_reason_text(hold)} - no new work orders while held")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO todo_work_orders (step_id, name, status, assigned_worker) VALUES (%s,%s,'open',%s) RETURNING id", (step_id, name, assigned_worker))
            wid = cur.fetchone()["id"]
    return {"id": str(wid)}

@mcp.tool(name="todo.accept_work_order")
@call_token
def accept_work_order(work_order_id: str, expected_revision: Optional[int] = None, token: Optional[str] = None):
    auth = get_auth()
    order = get_entity("work_order", work_order_id)
    token_agent = _step_owner_of(auth, str(order["step_id"]))
    check_status("work_order", work_order_id, "done_proposed")
    check_revision("work_order", work_order_id, expected_revision)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_work_orders SET metadata = COALESCE(metadata, '{}'::jsonb) || %s::jsonb, revision=revision+1, updated_at=now() WHERE id=%s",
                        (json.dumps({"accepted_by": token_agent, "accepted_at": int(time.time())}), work_order_id))
            write_transition(conn, "work_order", work_order_id, "done_proposed", "done_proposed", "step_owner", token_agent)
    return {"ok": True}

@mcp.tool(name="todo.reject_work_order")
@call_token
def reject_work_order(work_order_id: str, reason: str, expected_revision: Optional[int] = None, token: Optional[str] = None):
    auth = get_auth()
    order = get_entity("work_order", work_order_id)
    _step_owner_of(auth, str(order["step_id"]))
    check_status("work_order", work_order_id, "done_proposed")
    check_revision("work_order", work_order_id, expected_revision)
    insert_comment("work_order", work_order_id, "step_owner", f"rejected: {reason}")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_work_orders SET status='in_progress', revision=revision+1, updated_at=now() WHERE id=%s", (work_order_id,))
            write_transition(conn, "work_order", work_order_id, "done_proposed", "in_progress", "step_owner")
    return {"ok": True}

@mcp.tool(name="todo.cancel_work_order")
@call_token
def cancel_work_order(work_order_id: str, reason: str, expected_revision: Optional[int] = None, token: Optional[str] = None, force: bool = False):
    auth = get_auth()
    order = get_entity("work_order", work_order_id)
    _step_owner_of(auth, str(order["step_id"]))
    if order["status"] in ("done", "cancelled"):
        raise ValueError(f"cannot cancel work order in status {order['status']}")
    check_revision("work_order", work_order_id, expected_revision)
    _guard_cancel_work_order(work_order_id, force)
    from_status = order["status"]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_work_orders SET status='cancelled', revision=revision+1, updated_at=now() WHERE id=%s", (work_order_id,))
            write_transition(conn, "work_order", work_order_id, from_status, "cancelled", "step_owner")
    _cancel_wo_grant_effects(work_order_id, reason)
    insert_comment("work_order", work_order_id, "step_owner", f"cancelled: {reason}")
    return {"ok": True}

def _next_ready():
    """The board's next dispatchable work, computed as a closure lands
    (batch 8, 2026-11-22): the oldest open work order passing the same
    gate request_slot applies - step dependencies done, no active grant -
    under a live step/task/project, with the currently free slot nodes.
    Closure verbs carry it in their response so the next action is in
    front of the orchestrator at the moment she would otherwise end the
    turn on a summary. None when nothing is dispatch-ready.

    Batch 9 (2026-11-22): when no work order is dispatch-ready, fall
    back to the oldest ready STEP holding no live work order - step
    open/in_progress, its own dependencies done, task/project live, no
    order in open/in_progress/done_proposed under it. The next act then
    is creating that step's work order, the one act batch 8 could not
    name (the 2026-11-22 researcher execute step stood ready with no
    order under it while the turn ended on a summary). The response
    discriminates on "kind": "work_order" (batch 8 shape plus kind) or
    "step" with action "create_work_order". ready_count counts items
    of the returned kind.

    Dispatch-loop fields (2026-12-01, late, madchaz's direction): the
    head also carries dispatchable_now - items in this answer that can
    start on the current free pool, head included, counted by the same
    node-consumption walk that applies the fill claim (tenant items
    count without consuming a node) - dispatchable_after_head (that
    count minus the head), and next_after_head (the next up-to-3
    startable items, named). One read now shows whether the dispatch
    duty continues past the head; AGENTS.md 6.8 makes dispatch a loop
    discharged only by a fresh read returning no dispatchable head or
    no free node it can use."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            _expire_held(cur)
            cur.execute("SELECT node FROM todo_slot_grants WHERE state IN ('held','bound')")
            busy = {r["node"] for r in cur.fetchall()}
            cur.execute("""
                SELECT w.id AS wo_id, w.name AS wo_name, w.step_id AS step_id,
                       w.created_at AS wo_created, t.id AS task_id,
                       s.name AS step_name, s.metadata AS step_meta,
                       t.name AS task_name, p.name AS project_name
                FROM todo_work_orders w
                JOIN todo_steps s ON s.id = w.step_id
                JOIN todo_tasks t ON t.id = s.task_id
                JOIN todo_projects p ON p.id = t.project_id
                WHERE w.status = 'open'
                  AND s.status NOT IN ('done','cancelled')
                  AND t.status NOT IN ('done','cancelled')
                  AND p.status NOT IN ('done','cancelled')
                  AND NOT EXISTS (SELECT 1 FROM todo_slot_grants g
                                  WHERE g.work_order_id = w.id AND g.state IN ('held','bound'))
                ORDER BY w.created_at ASC""")
            candidates = cur.fetchall()
            free_nodes = [n for n in SLOT_NODES if n not in busy]
    ready = [r for r in candidates if dependencies_done("step", str(r["step_id"]))]
    with get_conn() as conn:
        with conn.cursor() as cur:
            live_rows = _live_catalog(cur)
            task_levels = _effective_levels(cur)
            cluster_mode = _cluster_mode(cur)
            task_holds = _task_hold_map(cur)
            fill_threshold = _setting_int(cur, "fill_switch_threshold_minutes", 60)
    dispatchable, held = [], []
    l5_switch = []
    for r in ready:
        hold = task_holds.get(str(r["task_id"]))
        if hold:
            held.append({"kind": "work_order", "work_order_id": str(r["wo_id"]),
                         "name": r["wo_name"], "step_name": r["step_name"],
                         "task_name": r["task_name"],
                         "reason": _hold_reason_text(hold)})
            continue
        sm = _meta_of({"metadata": r["step_meta"]})
        ok, reason = _dispatch_state(sm, live_rows, busy)
        if ok:
            dispatchable.append((r, sm))
        else:
            held.append({"kind": "work_order", "work_order_id": str(r["wo_id"]),
                         "name": r["wo_name"], "step_name": r["step_name"],
                         "task_name": r["task_name"],
                         "model_requirement": sm.get("model_requirement"),
                         "placement": sm.get("placement"),
                         "reason": reason})
            if (task_levels.get(str(r["task_id"]), (3, 3, ""))[0] == 5
                    and reason and reason.startswith("no live model satisfies requirement")):
                l5_switch.append((r, sm))
    dispatchable, held, fill_marks = _fill_gate(dispatchable, held, l5_switch, fill_threshold)
    ordered, level1 = [], []
    for (r, sm) in dispatchable:
        base, eff, why = task_levels.get(str(r["task_id"]), (3, 3, "default L3"))
        if base == 1:
            level1.append({"kind": "work_order", "work_order_id": str(r["wo_id"]),
                           "name": r["wo_name"], "step_name": r["step_name"],
                           "task_name": r["task_name"], "level": 1, "level_why": why,
                           "note": "L1 is orchestrator-handled (madchaz live, short requests) - never dispatched to a worker"})
        elif base == 5 and cluster_mode == "economy":
            held.append({"kind": "work_order", "work_order_id": str(r["wo_id"]),
                         "name": r["wo_name"], "step_name": r["step_name"],
                         "task_name": r["task_name"], "level": base, "level_why": why,
                         "reason": "held by cluster mode: L5 background work runs only in Heating mode"})
        else:
            ordered.append((eff, r["wo_created"], r, sm, why))
    ordered.sort(key=lambda x: (x[0], x[1]))
    # Fill claim (2026-12-01): L5 entries surface only on nodes the
    # ready queue does not claim. Walk in dispatch order, consuming
    # nodes the way request_slot would (SLOT_NODES order among the
    # satisfying free nodes); an L5 entry is kept only if a node it
    # can use remains - resident items need a satisfying node, switch
    # items (fill_marks) need any node. Tenant items never consume.
    _pool = list(free_nodes)
    _kept = []
    _flags = []
    for _e in ordered:
        _r, _sm = _e[2], _e[3]
        _plc = _sm.get("placement")
        if isinstance(_plc, str) and _plc.startswith("tenant:"):
            _kept.append(_e)
            _flags.append(True)
            continue
        _base = task_levels.get(str(_r["task_id"]), (3, 3, ""))[0]
        if _base != 5:
            _got = False
            for _n in SLOT_NODES:
                if _n in _pool and _requirement_matches(_sm.get("model_requirement"), live_rows.get(_n)):
                    _pool.remove(_n)
                    _got = True
                    break
            _kept.append(_e)
            _flags.append(_got)
            continue
        _eid = str(_r["wo_id"])
        if not _sm.get("max_duration_minutes"):
            held.append({"kind": "work_order", "work_order_id": _eid,
                         "name": _r["wo_name"], "step_name": _r["step_name"],
                         "task_name": _r["task_name"],
                         "model_requirement": _sm.get("model_requirement"),
                         "placement": _sm.get("placement"),
                         "reason": "fill gate: L5 step declares no max_duration_minutes - not fill-eligible"})
            continue
        if _eid in fill_marks:
            if not _pool:
                held.append({"kind": "work_order", "work_order_id": _eid,
                             "name": _r["wo_name"], "step_name": _r["step_name"],
                             "task_name": _r["task_name"],
                             "model_requirement": _sm.get("model_requirement"),
                             "placement": _sm.get("placement"),
                             "reason": "fill gate: the ready queue claims the pool this turn - L5 fill waits for an unclaimed node"})
                continue
            fill_marks[_eid]["switch_node"] = _pool[0]
            _pool.remove(_pool[0])
            _kept.append(_e)
            _flags.append(True)
            continue
        _sat = [n for n in _pool if _requirement_matches(_sm.get("model_requirement"), live_rows.get(n))]
        if not _sat:
            held.append({"kind": "work_order", "work_order_id": _eid,
                         "name": _r["wo_name"], "step_name": _r["step_name"],
                         "task_name": _r["task_name"],
                         "model_requirement": _sm.get("model_requirement"),
                         "placement": _sm.get("placement"),
                         "reason": "fill gate: the ready queue claims the pool this turn - L5 fill waits for an unclaimed node"})
            continue
        _pool.remove(_sat[0])
        _kept.append(_e)
        _flags.append(True)
    ordered = _kept
    _now = sum(1 for _f in _flags if _f)
    _head_now = 1 if (_flags and _flags[0]) else 0
    _after = []
    for _e2, _f2 in list(zip(ordered, _flags))[1:]:
        if not _f2:
            continue
        _after.append({"kind": "work_order", "work_order_id": str(_e2[2]["wo_id"]),
                       "step_name": _e2[2]["step_name"], "task_name": _e2[2]["task_name"]})
        if len(_after) >= 3:
            break
    if ordered:
        # The step scan below only runs when no work order dispatches;
        # L1 steps (orchestrator-handled, most time-sensitive) and, in
        # Economy, mode-held L5 steps must still be named in THIS
        # answer - never silently absent behind a dispatchable order.
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT s.id AS step_id, s.name AS step_name, t.id AS task_id,
                           t.name AS task_name
                    FROM todo_steps s
                    JOIN todo_tasks t ON t.id = s.task_id
                    JOIN todo_projects p ON p.id = t.project_id
                    WHERE s.status IN ('open','in_progress')
                      AND t.status NOT IN ('done','cancelled')
                      AND p.status NOT IN ('done','cancelled')
                      AND NOT EXISTS (SELECT 1 FROM todo_work_orders w
                                      WHERE w.step_id = s.id
                                        AND w.status IN ('open','in_progress','done_proposed'))""")
                l1_step_rows = cur.fetchall()
        for r in l1_step_rows:
            base, _eff2, why2 = task_levels.get(str(r["task_id"]), (3, 3, "default L3"))
            hold2 = task_holds.get(str(r["task_id"]))
            if hold2 and dependencies_done("step", str(r["step_id"])):
                held.append({"kind": "step", "step_id": str(r["step_id"]),
                             "name": r["step_name"], "task_name": r["task_name"],
                             "reason": _hold_reason_text(hold2)})
            elif base == 1 and dependencies_done("step", str(r["step_id"])):
                level1.append({"kind": "step", "step_id": str(r["step_id"]),
                               "name": r["step_name"], "task_name": r["task_name"],
                               "level": 1, "level_why": why2,
                               "note": "L1 is orchestrator-handled (madchaz live, short requests) - never dispatched to a worker"})
            elif base == 5 and cluster_mode == "economy" and dependencies_done("step", str(r["step_id"])):
                held.append({"kind": "step", "step_id": str(r["step_id"]),
                             "name": r["step_name"], "task_name": r["task_name"],
                             "level": base, "level_why": why2,
                             "reason": "held by cluster mode: L5 background work runs only in Heating mode"})
        eff, _c, first, fsm, why = ordered[0]
        head = {"kind": "work_order",
                "work_order_id": str(first["wo_id"]), "name": first["wo_name"],
                "step_name": first["step_name"], "task_name": first["task_name"],
                "project_name": first["project_name"],
                "model_requirement": fsm.get("model_requirement"),
                "placement": fsm.get("placement"),
                "level": eff, "level_why": why, "cluster_mode": cluster_mode,
                "ready_count": len(ordered),
                "free_nodes": free_nodes,
                "dispatchable_now": _now,
                "dispatchable_after_head": _now - _head_now,
                "next_after_head": _after,
                "held": held, "level1_orchestrator": level1}
        if task_levels.get(str(first["task_id"]), (3, 3, ""))[0] == 5:
            head["fill"] = True
            _fm = fill_marks.get(str(first["wo_id"]))
            if _fm:
                head["fill_switch"] = {"node": _fm.get("switch_node"),
                                       "requirement": _fm.get("switch_requirement"),
                                       "note": "this batch clears the switch threshold: run the model-switch template for the named node first, then dispatch the batch under fill grants"}
        return head
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.id AS step_id, s.name AS step_name,
                       s.created_at AS step_created, t.id AS task_id,
                       s.metadata->>'agent' AS step_owner, s.metadata AS step_meta,
                       t.name AS task_name, p.name AS project_name
                FROM todo_steps s
                JOIN todo_tasks t ON t.id = s.task_id
                JOIN todo_projects p ON p.id = t.project_id
                WHERE s.status IN ('open','in_progress')
                  AND t.status NOT IN ('done','cancelled')
                  AND p.status NOT IN ('done','cancelled')
                  AND NOT EXISTS (SELECT 1 FROM todo_work_orders w
                                  WHERE w.step_id = s.id
                                    AND w.status IN ('open','in_progress','done_proposed'))
                ORDER BY s.created_at ASC""")
            step_candidates = cur.fetchall()
    ready_steps = [r for r in step_candidates if dependencies_done("step", str(r["step_id"]))]
    dispatchable_steps = []
    l5_switch_steps = []
    for r in ready_steps:
        hold = task_holds.get(str(r["task_id"]))
        if hold:
            held.append({"kind": "step", "step_id": str(r["step_id"]),
                         "name": r["step_name"],
                         "task_name": r["task_name"],
                         "reason": _hold_reason_text(hold)})
            continue
        sm = _meta_of({"metadata": r["step_meta"]})
        ok, reason = _dispatch_state(sm, live_rows, busy)
        if ok:
            dispatchable_steps.append((r, sm))
        else:
            held.append({"kind": "step", "step_id": str(r["step_id"]),
                         "name": r["step_name"],
                         "task_name": r["task_name"],
                         "model_requirement": sm.get("model_requirement"),
                         "placement": sm.get("placement"),
                         "reason": reason})
            if (task_levels.get(str(r["task_id"]), (3, 3, ""))[0] == 5
                    and reason and reason.startswith("no live model satisfies requirement")):
                l5_switch_steps.append((r, sm))
    dispatchable_steps, held, fill_marks_steps = _fill_gate(dispatchable_steps, held, l5_switch_steps, fill_threshold)
    ordered_steps = []
    for (r, sm) in dispatchable_steps:
        base, eff, why = task_levels.get(str(r["task_id"]), (3, 3, "default L3"))
        if base == 1:
            level1.append({"kind": "step", "step_id": str(r["step_id"]),
                           "name": r["step_name"], "task_name": r["task_name"],
                           "level": 1, "level_why": why,
                           "note": "L1 is orchestrator-handled (madchaz live, short requests) - never dispatched to a worker"})
        elif base == 5 and cluster_mode == "economy":
            held.append({"kind": "step", "step_id": str(r["step_id"]),
                         "name": r["step_name"], "task_name": r["task_name"],
                         "level": base, "level_why": why,
                         "reason": "held by cluster mode: L5 background work runs only in Heating mode"})
        else:
            ordered_steps.append((eff, r["step_created"], r, sm, why))
    ordered_steps.sort(key=lambda x: (x[0], x[1]))
    # Fill claim, step path (2026-12-01): same rule as the work-order
    # path - L5 steps surface only on unclaimed nodes.
    _pool = list(free_nodes)
    _kept = []
    _flags = []
    for _e in ordered_steps:
        _r, _sm = _e[2], _e[3]
        _plc = _sm.get("placement")
        if isinstance(_plc, str) and _plc.startswith("tenant:"):
            _kept.append(_e)
            _flags.append(True)
            continue
        _base = task_levels.get(str(_r["task_id"]), (3, 3, ""))[0]
        if _base != 5:
            _got = False
            for _n in SLOT_NODES:
                if _n in _pool and _requirement_matches(_sm.get("model_requirement"), live_rows.get(_n)):
                    _pool.remove(_n)
                    _got = True
                    break
            _kept.append(_e)
            _flags.append(_got)
            continue
        _eid = str(_r["step_id"])
        if not _sm.get("max_duration_minutes"):
            held.append({"kind": "step", "step_id": _eid,
                         "name": _r["step_name"],
                         "task_name": _r["task_name"],
                         "model_requirement": _sm.get("model_requirement"),
                         "placement": _sm.get("placement"),
                         "reason": "fill gate: L5 step declares no max_duration_minutes - not fill-eligible"})
            continue
        if _eid in fill_marks_steps:
            if not _pool:
                held.append({"kind": "step", "step_id": _eid,
                             "name": _r["step_name"],
                             "task_name": _r["task_name"],
                             "model_requirement": _sm.get("model_requirement"),
                             "placement": _sm.get("placement"),
                             "reason": "fill gate: the ready queue claims the pool this turn - L5 fill waits for an unclaimed node"})
                continue
            fill_marks_steps[_eid]["switch_node"] = _pool[0]
            _pool.remove(_pool[0])
            _kept.append(_e)
            _flags.append(True)
            continue
        _sat = [n for n in _pool if _requirement_matches(_sm.get("model_requirement"), live_rows.get(n))]
        if not _sat:
            held.append({"kind": "step", "step_id": _eid,
                         "name": _r["step_name"],
                         "task_name": _r["task_name"],
                         "model_requirement": _sm.get("model_requirement"),
                         "placement": _sm.get("placement"),
                         "reason": "fill gate: the ready queue claims the pool this turn - L5 fill waits for an unclaimed node"})
            continue
        _pool.remove(_sat[0])
        _kept.append(_e)
        _flags.append(True)
    ordered_steps = _kept
    _now_s = sum(1 for _f in _flags if _f)
    _head_now_s = 1 if (_flags and _flags[0]) else 0
    _after_s = []
    for _e2, _f2 in list(zip(ordered_steps, _flags))[1:]:
        if not _f2:
            continue
        _after_s.append({"kind": "step", "step_id": str(_e2[2]["step_id"]),
                         "step_name": _e2[2]["step_name"], "step_owner": _e2[2]["step_owner"],
                         "task_name": _e2[2]["task_name"]})
        if len(_after_s) >= 3:
            break
    if not ordered_steps:
        if held:
            return {"kind": "held", "ready_count": 0,
                    "free_nodes": free_nodes, "held": held,
                    "level1_orchestrator": level1, "cluster_mode": cluster_mode}
        if level1:
            return {"kind": "orchestrator", "ready_count": 0,
                    "free_nodes": free_nodes, "held": held,
                    "level1_orchestrator": level1, "cluster_mode": cluster_mode}
        return None
    eff, _c, first, fsm, why = ordered_steps[0]
    head = {"kind": "step", "action": "create_work_order",
            "step_id": str(first["step_id"]), "step_name": first["step_name"],
            "step_owner": first["step_owner"],
            "task_name": first["task_name"], "project_name": first["project_name"],
            "model_requirement": fsm.get("model_requirement"),
            "placement": fsm.get("placement"),
            "level": eff, "level_why": why, "cluster_mode": cluster_mode,
            "ready_count": len(ordered_steps),
            "free_nodes": free_nodes,
            "dispatchable_now": _now_s,
            "dispatchable_after_head": _now_s - _head_now_s,
            "next_after_head": _after_s,
            "held": held, "level1_orchestrator": level1}
    if task_levels.get(str(first["task_id"]), (3, 3, ""))[0] == 5:
        head["fill"] = True
        _fm = fill_marks_steps.get(str(first["step_id"]))
        if _fm:
            head["fill_switch"] = {"node": _fm.get("switch_node"),
                                   "requirement": _fm.get("switch_requirement"),
                                   "note": "this batch clears the switch threshold: run the model-switch template for the named node first, then create the batch's work orders and dispatch them under fill grants"}
    return head

@mcp.tool(name="todo.next_ready")
def next_ready():
    """The board's actionable state, read on demand (2026-11-30,
    madchaz's direction; AGENTS.md 6.8's turn-end check is its first
    consumer). One call returns four buckets: dispatch (the batch-8/9
    item the closure verbs carry), closures_owed (done_proposed elements
    awaiting acceptance or validation, and elements whose children are
    all terminal while the element itself is unclosed - closure is
    per-element), decision_owed (in_progress work orders whose worker
    is gone, and elements blocked by a cancelled dependency), and
    suspended (in_progress orders whose worker session exists but went
    quiet). Probe-pending validations are mechanical_waits, not owed
    work."""
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    dispatch = _next_ready()
    with get_conn() as conn:
        with conn.cursor() as cur:
            mode_now = _cluster_mode(cur)
    closures_owed, mechanical_waits, decision_owed, suspended = [], [], [], []
    with get_conn() as conn:
        with conn.cursor() as cur:
            _expire_held(cur)
            cur.execute("SELECT work_order_id, node FROM todo_slot_grants WHERE state IN ('held','bound')")
            active_rows = cur.fetchall()
            active_wo = {str(r["work_order_id"]) for r in active_rows}
            busy_nodes = {r["node"] for r in active_rows}
            free_nodes = [n for n in SLOT_NODES if n not in busy_nodes]
            cur.execute("""
                SELECT w.id, w.name, w.metadata, s.name AS step_name, t.name AS task_name
                FROM todo_work_orders w
                JOIN todo_steps s ON s.id = w.step_id
                JOIN todo_tasks t ON t.id = s.task_id
                WHERE w.status = 'done_proposed'
                ORDER BY w.updated_at ASC""")
            for r in cur.fetchall():
                meta = _meta_of(r)
                comp = meta.get("completion") or {}
                entry = {"kind": "work_order", "id": str(r["id"]), "name": r["name"],
                         "step_name": r["step_name"], "task_name": r["task_name"]}
                probe_pending = False
                if comp.get("probe_id"):
                    pr = meta.get("probe_result") or {}
                    pc = meta.get("probe_confirm") or {}
                    probe_pending = not (
                        pr.get("probe_id") == comp["probe_id"]
                        and pr.get("completion_at") == comp.get("at")
                        and pc.get("completion_at") == comp.get("at")
                        and pc.get("digest") == pr.get("digest"))
                if not meta.get("accepted_at"):
                    entry["stage"] = "acceptance"
                    if probe_pending:
                        entry["probe_pending"] = True
                    closures_owed.append(entry)
                elif probe_pending:
                    entry["stage"] = "probe"
                    mechanical_waits.append(entry)
                else:
                    entry["stage"] = "validation"
                    closures_owed.append(entry)
            for kind, table in (("step", "todo_steps"), ("task", "todo_tasks"), ("project", "todo_projects")):
                cur.execute(f"SELECT id, name FROM {table} WHERE status = 'done_proposed' ORDER BY updated_at ASC")
                for r in cur.fetchall():
                    closures_owed.append({"kind": kind, "id": str(r["id"]), "name": r["name"], "stage": "validation"})
            cur.execute("""
                SELECT s.id, s.name FROM todo_steps s
                WHERE s.status IN ('open','in_progress')
                  AND EXISTS (SELECT 1 FROM todo_work_orders w WHERE w.step_id = s.id)
                  AND NOT EXISTS (SELECT 1 FROM todo_work_orders w WHERE w.step_id = s.id AND w.status NOT IN ('done','cancelled'))
                ORDER BY s.updated_at ASC""")
            for r in cur.fetchall():
                closures_owed.append({"kind": "step", "id": str(r["id"]), "name": r["name"], "stage": "propose"})
            cur.execute("""
                SELECT t.id, t.name FROM todo_tasks t
                WHERE t.status IN ('open','in_progress')
                  AND EXISTS (SELECT 1 FROM todo_steps s WHERE s.task_id = t.id)
                  AND NOT EXISTS (SELECT 1 FROM todo_steps s WHERE s.task_id = t.id AND s.status NOT IN ('done','cancelled'))
                ORDER BY t.updated_at ASC""")
            for r in cur.fetchall():
                closures_owed.append({"kind": "task", "id": str(r["id"]), "name": r["name"], "stage": "propose"})
            cur.execute("""
                SELECT p.id, p.name FROM todo_projects p
                WHERE p.status IN ('open','in_progress')
                  AND EXISTS (SELECT 1 FROM todo_tasks t WHERE t.project_id = p.id)
                  AND NOT EXISTS (SELECT 1 FROM todo_tasks t WHERE t.project_id = p.id AND t.status NOT IN ('done','cancelled'))
                ORDER BY p.updated_at ASC""")
            for r in cur.fetchall():
                closures_owed.append({"kind": "project", "id": str(r["id"]), "name": r["name"], "stage": "propose"})
            cur.execute("""
                SELECT w.id, w.name, w.subagent_session_id, s.name AS step_name, t.name AS task_name
                FROM todo_work_orders w
                JOIN todo_steps s ON s.id = w.step_id
                JOIN todo_tasks t ON t.id = s.task_id
                WHERE w.status = 'in_progress'
                ORDER BY w.updated_at ASC""")
            for r in cur.fetchall():
                wid = str(r["id"])
                if wid in active_wo:
                    continue
                cur.execute("SELECT state, release_reason FROM todo_slot_grants WHERE work_order_id = %s ORDER BY created_at DESC LIMIT 1", (wid,))
                g = cur.fetchone()
                entry = {"kind": "work_order", "id": wid, "name": r["name"],
                         "step_name": r["step_name"], "task_name": r["task_name"],
                         "session_id": r["subagent_session_id"]}
                reason = (g or {}).get("release_reason") or ""
                if g and "quiet" in reason:
                    entry["reason"] = "worker session suspended or stalled (grant released on quiet)"
                    suspended.append(entry)
                else:
                    if g is None:
                        entry["reason"] = "in progress with no grant history"
                    elif "provider_mismatch" in reason:
                        entry["reason"] = "grant released for provider mismatch; worker may still be running grantless"
                    elif "session finished" in reason:
                        entry["reason"] = "worker session finished; order never closed (a rejected order lands here: cancel it and supersede)"
                    elif "not found in store" in reason:
                        entry["reason"] = "worker session absent from the store"
                    else:
                        entry["reason"] = f"no active grant (latest grant state {g['state']}, release reason: {reason or 'none'})"
                    decision_owed.append(entry)
            for kind, table in (("step", "todo_steps"), ("task", "todo_tasks")):
                cur.execute(f"SELECT id, name, depends_on FROM {table} WHERE status NOT IN ('done','cancelled')")
                for r in cur.fetchall():
                    deps = r.get("depends_on") or []
                    if isinstance(deps, str):
                        deps = json.loads(deps)
                    if not deps:
                        continue
                    cur.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE id::text = ANY(%s) AND status = 'cancelled'", ([str(d) for d in deps],))
                    if cur.fetchone()["n"]:
                        decision_owed.append({"kind": kind, "id": str(r["id"]), "name": r["name"],
                                              "reason": "a dependency is cancelled; this element can never become ready"})
    with get_conn() as conn:
        with conn.cursor() as cur:
            _refresh_slot_requests(cur)
            cur.execute("SELECT * FROM todo_slot_requests WHERE state IN ('queued','granted') ORDER BY created_at ASC")
            slot_requests = [_slot_request_row(r) for r in cur.fetchall()]
            owed = _default_stack_owed(cur) if mode_now == "economy" else []
    return {"dispatch": dispatch, "closures_owed": closures_owed,
            "decision_owed": decision_owed, "suspended": suspended,
            "mechanical_waits": mechanical_waits, "free_nodes": free_nodes,
            "cluster_mode": mode_now,
            "slot_requests": slot_requests,
            "default_stack_owed": owed,
            "level1_orchestrator": (dispatch or {}).get("level1_orchestrator", [])}


@mcp.tool(name="todo.propose_step_done")
@call_token
def propose_step_done(step_id: str, reason: Optional[str] = None, expected_revision: Optional[int] = None, token: Optional[str] = None):
    auth = get_auth()
    _step_owner_of(auth, step_id)
    step = get_entity("step", step_id)
    check_revision("step", step_id, expected_revision)
    guarded("propose_step_done", "step", step_id, {"reason": reason})
    closed_without_orders = False
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM todo_work_orders WHERE step_id=%s", (step_id,))
            orders = cur.fetchall()
            if not orders:
                # A step whose work predates work-order discipline can still be
                # closed, but only with the reason recorded on the step itself.
                if not reason:
                    raise ValueError("step has no work orders; a closure reason is required")
                if step["status"] not in ("open", "in_progress"):
                    raise ValueError(f"cannot propose done from status {step['status']}")
                cur.execute("INSERT INTO todo_comments (entity_type, entity_id, author, body) VALUES (%s,%s,%s,%s)",
                            ("step", step_id, "step_owner", f"closure proposed without work orders: {reason}"))
                cur.execute("UPDATE todo_steps SET status='done_proposed', revision=revision+1, updated_at=now() WHERE id=%s", (step_id,))
                write_transition(conn, "step", step_id, step["status"], "done_proposed", "step_owner")
                closed_without_orders = True
            for o in orders:
                if o["status"] not in ("done", "cancelled"):
                    raise ValueError("not all work orders done or cancelled")
    if closed_without_orders:
        return {"ok": True, "next_ready": _next_ready()}
    check_status("step", step_id, "in_progress")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_steps SET status='done_proposed', revision=revision+1, updated_at=now() WHERE id=%s", (step_id,))
            write_transition(conn, "step", step_id, "in_progress", "done_proposed", "step_owner")
    return {"ok": True, "next_ready": _next_ready()}


@mcp.tool(name="todo.set_step_owner")
@call_token
def set_step_owner(step_id: str, agent: str, token: Optional[str] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if agent not in ALLOWED_AGENTS:
        raise ValueError(f"agent must be one of {sorted(ALLOWED_AGENTS)}")
    step = get_entity("step", step_id)
    if not step:
        raise ValueError("step not found")
    meta = step.get("metadata") or {}
    if isinstance(meta, str):
        meta = json.loads(meta)
    previous = meta.get("agent")
    update_metadata("step", step_id, {"agent": agent})
    insert_comment("step", step_id, "orchestrator",
                   f"step owner set to {agent} by orchestrator (was: {previous}); owner repair")
    return {"ok": True, "previous": previous, "agent": agent}

@mcp.tool(name="todo.set_step_requirement")
@call_token
def set_step_requirement(step_id: str, model_requirement: Optional[str] = None, placement: Optional[str] = None, token: Optional[str] = None):
    """Set or clear a step's model_requirement (and optionally its
    placement) after creation. Orchestrator only. Omitting an argument
    leaves that field unchanged; an empty string clears the field, and
    for model_requirement "any" clears it too. Values are validated
    against the catalog with the same gate create_step uses
    (validate_step_requirements). The change is recorded as a step
    comment. Added 2026-12-03 (Muse, madchaz's order): the board's
    requirement backfill had no verb and had to be written with raw
    SQL in update_metadata's form; this is that missing verb."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    step = get_entity("step", step_id)
    if not step:
        raise ValueError("step not found")
    meta = step.get("metadata") or {}
    if isinstance(meta, str):
        meta = json.loads(meta)
    prev_req = meta.get("model_requirement")
    prev_placement = meta.get("placement")
    new_req, new_placement = prev_req, prev_placement
    probe = {"key": meta.get("key") or "step", "name": step.get("name") or "step"}
    if model_requirement:
        probe["model_requirement"] = model_requirement
    if placement:
        probe["placement"] = placement
    if "model_requirement" in probe or "placement" in probe:
        validate_step_requirements([probe])

    def _clear(field):
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE todo_steps SET metadata = COALESCE(metadata, '{}'::jsonb) - %s, updated_at=now() WHERE id=%s",
                            (field, step_id))

    if model_requirement is not None:
        if model_requirement.strip() in ("", "any"):
            _clear("model_requirement")
            new_req = None
        else:
            update_metadata("step", step_id, {"model_requirement": model_requirement})
            new_req = model_requirement
    if placement is not None:
        if placement.strip() == "":
            _clear("placement")
            new_placement = None
        else:
            update_metadata("step", step_id, {"placement": placement})
            new_placement = placement
    if model_requirement is not None or placement is not None:
        insert_comment("step", step_id, "orchestrator",
                       f"step requirement set by orchestrator: model_requirement {prev_req!r} -> {new_req!r}; placement {prev_placement!r} -> {new_placement!r}")
    return {"ok": True, "previous_model_requirement": prev_req, "model_requirement": new_req,
            "previous_placement": prev_placement, "placement": new_placement}


@mcp.tool(name="todo.propose_done_element")
def propose_done_element(entity_type: str, entity_id: str, expected_revision: Optional[int] = None):
    """Propose a TASK or PROJECT done (orchestrator). Every child must be done
    or cancelled; the validator still makes the final move via validate_done.
    The orchestrator proposes - she never marks done."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if entity_type not in ("task", "project"):
        raise ValueError("propose_done_element covers task and project; steps use propose_step_done")
    entity = get_entity(entity_type, entity_id)
    if not entity:
        raise ValueError("entity not found")
    if entity["status"] not in ("open", "in_progress"):
        raise ValueError(f"cannot propose done from status {entity['status']}")
    children = get_children(entity_type, entity_id)
    if not children:
        raise ValueError("element has no children; cancellation is the honest close for an empty element")
    for c in children:
        if c["status"] not in ("done", "cancelled"):
            raise ValueError("not all children done or cancelled")
    check_revision(entity_type, entity_id, expected_revision)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE {entity_table(entity_type)} SET status='done_proposed', revision=revision+1, updated_at=now() WHERE id=%s", (entity_id,))
            write_transition(conn, entity_type, entity_id, entity["status"], "done_proposed", "orchestrator")
    return {"ok": True, "next_ready": _next_ready()}

@mcp.tool(name="todo.validate_done")
@call_token
def validate_done(entity_type: str, entity_id: str, expected_revision: Optional[int] = None, token: Optional[str] = None):
    auth = get_auth()
    if not auth or auth.get("cls") != "validator":
        raise PermissionError("validator required")
    if entity_type not in ALLOWED_ENTITY_TYPES:
        raise ValueError("invalid entity type")
    entity = get_entity(entity_type, entity_id)
    if not entity or entity["status"] != "done_proposed":
        raise ValueError("not proposed")
    check_revision(entity_type, entity_id, expected_revision)
    guarded("validate_done", entity_type, entity_id, {})
    if entity_type == "work_order":
        with get_conn() as conn:
            with conn.cursor() as cur:
                tainted = _provider_mismatch_taint(cur, entity_id)
        if tainted:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE todo_work_orders SET status='in_progress', revision=revision+1, updated_at=now() WHERE id=%s", (entity_id,))
                    write_transition(conn, "work_order", entity_id, "done_proposed", "in_progress", "validator")
                    cur.execute("INSERT INTO todo_comments (entity_type, entity_id, author, body) VALUES (%s,%s,%s,%s)",
                                ("work_order", entity_id, "validator", "validation refused: this work order's dispatch was released for provider mismatch - the work ran on the wrong model and can never be validated; cancel it and re-dispatch on the grant's dispatch model"))
            raise ValueError("validation refused: provider-mismatch taint - cancel the work order and re-dispatch on the grant's dispatch model")
        meta = entity.get("metadata") or {}
        if isinstance(meta, str):
            meta = json.loads(meta)
        if not meta.get("accepted_by"):
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE todo_work_orders SET status='in_progress', revision=revision+1, updated_at=now() WHERE id=%s", (entity_id,))
                    write_transition(conn, "work_order", entity_id, "done_proposed", "in_progress", "validator")
                    cur.execute("INSERT INTO todo_comments (entity_type, entity_id, author, body) VALUES (%s,%s,%s,%s)",
                                ("work_order", entity_id, "validator", "validation failed: acceptance not recorded"))
            raise ValueError("validation failed: acceptance not recorded")
        if not entity.get("artifact_path"):
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE todo_work_orders SET status='in_progress', revision=revision+1, updated_at=now() WHERE id=%s", (entity_id,))
                    write_transition(conn, "work_order", entity_id, "done_proposed", "in_progress", "validator")
                    cur.execute("INSERT INTO todo_comments (entity_type, entity_id, author, body) VALUES (%s,%s,%s,%s)",
                                ("work_order", entity_id, "validator", "validation failed: artifact missing"))
            raise ValueError("validation failed: artifact missing")
    if entity_type == "step":
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT status FROM todo_work_orders WHERE step_id=%s", (entity_id,))
                orders = cur.fetchall()
                if not all(o["status"] in ("done", "cancelled") for o in orders):
                    raise ValueError("step validation failed: not all work orders done or cancelled")
    if entity_type in ("task", "project"):
        children = get_children(entity_type, entity_id)
        if not all(c["status"] in ("done", "cancelled") for c in children):
            raise ValueError("validation failed: not all children done or cancelled")
    if not dependencies_done(entity_type, entity_id):
        raise ValueError("dependencies not done")
    with get_conn() as conn:
        with conn.cursor() as cur:
            table = entity_table(entity_type)
            cur.execute(f"UPDATE {table} SET status='done', revision=revision+1, updated_at=now() WHERE id=%s", (entity_id,))
            write_transition(conn, entity_type, entity_id, "done_proposed", "done", "validator")
            if entity_type == "work_order":
                # 2026-12-03 (Muse, at madchaz's direction): a validated
                # work order releases its slot grant in the same
                # transaction. Grants are per-work-order; until now a
                # done work order's grant stayed bound until the worker
                # session's lifecycle ended, and the next dispatch
                # queued behind finished work (the switch procedure's
                # own next step took a 'mid-switch' get-back hold
                # against its predecessor's lingering grant).
                cur.execute(
                    "UPDATE todo_slot_grants SET state='released', released_at=now(), "
                    "release_reason='work order validated done' "
                    "WHERE work_order_id=%s AND state IN ('held','bound')",
                    (entity_id,))
    return {"ok": True, "next_ready": _next_ready()}

# --- Slot grants (WS2, 2026-11-22) ---------------------------------------
# The dispatch cap (AGENTS.md 4.2/4.2b: one running worker per node) as a
# mechanism. The ledger is the placement source of truth; the VM-local
# reconciler keeps it honest against the session store. A grant is
# requested BEFORE a dispatch or a resume, bound to the child session
# immediately after spawning, and released by the reconciler when the
# session ends or goes quiet (or explicitly via release_slot).
# The grant pool: db01/db03/db04 since 2026-12-07 (madchaz's
# direction - "you can use up to all 3"). db04 rejoined the pool after
# the strata migration turned it into a qwen4 seat; it still doubles as
# the orchestrator's seat and Hindsight's judgment endpoint, so its GPU
# is shared with those roles. Tenant work is placed with placement
# tenant:db04 and never holds a grant; the dispatch cap is therefore
# three running workers.
SLOT_NODES = ["db01", "db03", "db04"]
SLOT_PROVIDERS = {"db01": "qwen4-db01", "db03": "qwen4-db03", "db04": "qwen4-db04"}
HELD_TTL_SECONDS = 3600  # 60 minutes

def _expire_held(cur):
    cur.execute("UPDATE todo_slot_grants SET state='expired', released_at=now(), release_reason='held TTL expired unbound' WHERE state='held' AND expires_at IS NOT NULL AND expires_at < now()")

def _grant_row(r):
    if r is None:
        return None
    out = dict(r)
    for k in ("id", "work_order_id"):
        out[k] = str(out[k])
    for k in ("created_at", "expires_at", "bound_at", "released_at", "provider_verified_at", "provider_asserted_at"):
        if out.get(k) is not None:
            out[k] = out[k].isoformat()
    return out

def _live_provider(cur, node):
    """The provider the node's endpoint is serving now, from
    todo_node_live; the built-in default when no live row exists."""
    cur.execute("SELECT provider_id FROM todo_node_live WHERE node=%s", (node,))
    r = cur.fetchone()
    return r["provider_id"] if r else SLOT_PROVIDERS[node]


def _live_model(cur, node):
    cur.execute("SELECT model FROM todo_node_live WHERE node=%s", (node,))
    r = cur.fetchone()
    return r["model"] if r else None


def _live_dispatch_model(cur, node):
    """The exact opencode model string for a subagent spawn on this
    node: provider_id + '/' + the provider's registered opencode model
    key (todo_models.opencode_model). None when the live model's
    catalog entry carries no key - the model is then not
    dispatch-registered and the caller must not compose a string."""
    cur.execute("""SELECT l.provider_id, m.opencode_model
                   FROM todo_node_live l
                   LEFT JOIN todo_models m ON m.model_id = l.provider_id
                   WHERE l.node=%s""", (node,))
    r = cur.fetchone()
    if r and r.get("opencode_model"):
        return r["provider_id"] + "/" + r["opencode_model"]
    return None


def _record_denial(entity_type, entity_id, guard, verb, reason, evidence):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_guard_denials (entity_type, entity_id, guard, verb, reason, evidence) VALUES (%s,%s,%s,%s,%s,%s)",
                (entity_type, entity_id, guard, verb, reason, json.dumps(evidence)))


def _wo_has_unbound_grant_history(work_order_id):
    """True when an earlier grant for this work order reached a terminal
    state (expired or released) without ever binding (bound_at IS NULL):
    a spawn may already exist that the ledger never recorded - the
    2026-11-30 arm-6 shape (bind skipped, grant expired unbound, blind
    re-request allocated a different node)."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM todo_slot_grants WHERE work_order_id=%s AND bound_at IS NULL AND state IN ('expired','released') LIMIT 1",
                        (work_order_id,))
            return cur.fetchone() is not None


@mcp.tool(name="todo.request_slot")
def request_slot(work_order_id: str, mode: str = "dispatch", node: Optional[str] = None, session_id: Optional[str] = None, provider: Optional[str] = None):
    """Ask the tool for a dispatch slot (AGENTS.md 4.3: the tool grants
    the slot). Dispatch mode: the work order must be open, its step's
    dependencies done; returns the least-loaded free node in
    SLOT_NODES order (the grant pool since 2026-12-07: db01/db03/db04).
    The step's model_requirement and placement
    are read from the BOARD (step metadata), never from the caller: a
    grant is issued only on a node whose live model satisfies the
    requirement, and a tenant:<node> step is answered grant-free -
    pinned on its tenant node, outside the pool and the cap. Resume mode: the work order must be
    in_progress and node + session_id name the paused session's own
    node; the grant is issued only if that node is free."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if mode not in ("dispatch", "resume"):
        raise ValueError("mode must be dispatch or resume")
    order = get_entity("work_order", work_order_id)
    if not order:
        raise ValueError("work order not found")
    if mode == "dispatch" and order["status"] != "open":
        raise ValueError(f"dispatch requires an open work order, got {order['status']}")
    if mode == "resume":
        if order["status"] != "in_progress":
            raise ValueError(f"resume requires an in_progress work order, got {order['status']}")
        if node not in SLOT_NODES:
            raise ValueError("resume requires the session's own node (the grant pool)")
        if not session_id:
            raise ValueError("resume requires the paused session_id")
        registered = order.get("subagent_session_id")
        if registered and registered != session_id:
            _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                           "resume_session_mismatch_work_order_registered_session",
                           {"work_order_id": work_order_id, "mode": mode,
                            "registered_session": registered, "attempted_session": session_id})
            raise ValueError("resume session does not match the work order's registered session")
    if not dependencies_done("step", str(order["step_id"])):
        raise ValueError("step dependencies not done - no slot until they are")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT task_id FROM todo_steps WHERE id=%s", (str(order["step_id"]),))
            _srow = cur.fetchone()
            hold = _task_hold(cur, str(_srow["task_id"])) if _srow else None
    if hold:
        _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                       "task_held", {"work_order_id": work_order_id, "hold": hold})
        raise ValueError(f"this work order's task is {_hold_reason_text(hold)} - no slot while held; the hold clears only on madchaz's word (todo.clear_hold)")
    step_meta = _step_meta(str(order["step_id"]))
    requirement = step_meta.get("model_requirement")
    placement = step_meta.get("placement")
    if isinstance(placement, str) and placement.startswith("tenant:"):
        tnode = placement.split(":", 1)[1].strip()
        if tnode not in TENANT_NODES:
            raise ValueError(f"tenant placement names an unknown node: {tnode}")
        with get_conn() as conn:
            with conn.cursor() as cur:
                live_rows = _live_catalog(cur)
                is_switch = _is_switch_step(cur, str(order["step_id"]))
        live = live_rows.get(tnode)
        if not _requirement_matches(requirement, live):
            _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                           "tenant_node_does_not_satisfy_step_requirement",
                           {"work_order_id": work_order_id, "placement": placement,
                            "model_requirement": requirement,
                            "tenant_live": live})
            raise ValueError(f"tenant node {tnode} is serving {live.get('provider_id') if live else 'nothing'}, which does not satisfy this step's requirement {requirement or 'any'} - refusing to place the step on the wrong model")
        if not is_switch and not _endpoint_ready(live):
            _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                           "tenant_endpoint_not_ready",
                           {"work_order_id": work_order_id, "placement": placement,
                            "model_requirement": requirement,
                            "tenant_live": live})
            raise ValueError(_endpoint_block_reason(requirement, tnode, live))
        return {"placement": "tenant", "node": tnode, "grant_id": None, "grant": None,
                "provider": live.get("provider_id"), "model": live.get("model"),
                "dispatch_model": (live.get("provider_id") + "/" + live["opencode_model"]) if live.get("opencode_model") else None,
                "model_requirement": requirement,
                "note": "tenant step: spawn pinned on the tenant node, no slot grant - outside the worker pool and the dispatch cap"}
    # request_slot guard for pre-registered subagent_session_id
    if mode == "dispatch" and order.get("subagent_session_id"):
        if not node:
            # record guard denial
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO todo_guard_denials (entity_type, entity_id, guard, verb, reason, evidence) VALUES (%s,%s,%s,%s,%s,%s)",
                        ("work_order", work_order_id, "request_slot", "request_slot", "work_order_has_registered_session_requires_explicit_node", json.dumps({"work_order_id": work_order_id, "mode": mode, "node": node, "registered_session": order.get("subagent_session_id")}))
                    )
            raise ValueError("work order has registered subagent session, explicit node required for request_slot")
        if node not in SLOT_NODES:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO todo_guard_denials (entity_type, entity_id, guard, verb, reason, evidence) VALUES (%s,%s,%s,%s,%s,%s)",
                        ("work_order", work_order_id, "request_slot", "request_slot", "work_order_has_registered_session_requires_explicit_node", json.dumps({"work_order_id": work_order_id, "mode": mode, "node": node, "registered_session": order.get("subagent_session_id")}))
                    )
            raise ValueError("node not valid for work order with registered session")
        candidates = [node]
    elif mode == "dispatch" and _wo_has_unbound_grant_history(work_order_id):
        if not node:
            _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                           "work_order_has_unbound_grant_history_requires_explicit_node",
                           {"work_order_id": work_order_id, "mode": mode, "node": node})
            raise ValueError("work order has an earlier grant that never bound, explicit node required for request_slot")
        if node not in SLOT_NODES:
            _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                           "work_order_has_unbound_grant_history_requires_explicit_node",
                           {"work_order_id": work_order_id, "mode": mode, "node": node})
            raise ValueError("node not valid for work order with unbound grant history")
        candidates = [node]
    else:
        candidates = SLOT_NODES if mode == "dispatch" else [node]
    import psycopg as _pg
    with get_conn() as conn:
        with conn.cursor() as cur:
            _expire_held(cur)
            # grant class (2026-12-01 fill design): an L5 task's dispatch
            # in Heating is a revocable fill grant; everything else firm.
            _tid = _task_id_of_step(cur, str(order["step_id"]))
            _base = _task_base_level(cur, _tid) if _tid else 3
            grant_class = "fill" if (_base == 5 and _cluster_mode(cur) == "heating") else "firm"
            cur.execute("SELECT id FROM todo_slot_grants WHERE work_order_id=%s AND state IN ('held','bound')", (work_order_id,))
            if cur.fetchone():
                raise ValueError("work order already holds an active grant")
            if requirement:
                live_rows = _live_catalog(cur)
                matching = [c for c in candidates if _requirement_matches(requirement, live_rows.get(c))]
                if not matching:
                    _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                                   "step_requirement_not_satisfiable_on_any_candidate",
                                   {"work_order_id": work_order_id, "mode": mode,
                                    "model_requirement": requirement,
                                    "candidates": candidates,
                                    "live": {c: (live_rows.get(c) or {}).get("provider_id") for c in candidates}})
                    raise ValueError(f"this step's model_requirement {requirement} is not satisfied by any candidate node's live model - refusing to grant a node serving a different model")
                candidates = matching
            if provider:
                live_map = {c: _live_provider(cur, c) for c in candidates}
                matching = [c for c in candidates if live_map[c] == provider]
                if not matching:
                    _record_denial("work_order", work_order_id, "request_slot", "request_slot",
                                   "requested_provider_not_live_on_candidate_node",
                                   {"work_order_id": work_order_id, "mode": mode,
                                    "requested_provider": provider, "live": live_map})
                    raise ValueError(f"provider {provider} is not live on {candidates} (live: {live_map}) - refusing to grant a node serving a different model")
                candidates = matching
            # endpoint gate (2026-12-03): never grant a node whose
            # endpoint has not confirmed the recorded model - a grant
            # onto a still-loading endpoint was the arm-2 rollback's
            # ECONNREFUSED and "Loading model" deaths. Switch steps
            # are exempt (they change the endpoint). `candidates`
            # stays unfiltered for the get-back queue below, which
            # records the endpoint blocker and waits for the poke.
            grant_candidates = candidates
            if not _is_switch_step(cur, str(order["step_id"])):
                live_rows = _live_catalog(cur)
                grant_candidates = [c for c in candidates if _endpoint_ready(live_rows.get(c))]
            for cand in grant_candidates:
                try:
                    with conn.transaction():
                        cur.execute(
                            "INSERT INTO todo_slot_grants (work_order_id, node, session_id, mode, grant_class, expires_at) VALUES (%s,%s,%s,%s,%s, now() + make_interval(secs => %s)) RETURNING *",
                            (work_order_id, cand, session_id, mode, grant_class, HELD_TTL_SECONDS))
                        row = cur.fetchone()
                        row = _grant_row(row)
                        return {"grant_id": row["id"], "grant": row, "node": cand,
                                "grant_class": row.get("grant_class", grant_class),
                                "provider": _live_provider(cur, cand), "model": _live_model(cur, cand),
                                "dispatch_model": _live_dispatch_model(cur, cand),
                                "model_requirement": requirement}
                except _pg.errors.UniqueViolation:
                    continue
    if mode == "dispatch":
        # get-back hold (2026-12-01): blocked only by fill or by an
        # in-progress switch -> queue a slot request instead of a bare
        # refusal; the reconciler grants + pokes when the node frees.
        held_resp = _maybe_queue_slot_request(work_order_id, candidates, requirement)
        if held_resp is not None:
            return held_resp
    if requirement:
        return {"slot": None, "reason": f"nodes satisfying requirement {requirement} are occupied",
                "model_requirement": requirement}
    if provider:
        return {"slot": None, "reason": f"the node running {provider} is occupied"}
    return {"slot": None, "reason": ("node %s is occupied" % node) if mode == "resume" else "all nodes occupied"}

def _stamp_wo_session(cur, work_order_id, session_id):
    """Record the serving session on the work order itself (2026-11-22
    batch 3): subagent_session_id and assigned_at were defined on the
    table but written by no code path - the session link lived only in
    the grants ledger. bind_slot is the moment the fact becomes true,
    so it stamps both stores in the same transaction."""
    cur.execute("UPDATE todo_work_orders SET subagent_session_id=%s, assigned_at=now() WHERE id=%s",
                (session_id, work_order_id))


@mcp.tool(name="todo.bind_slot")
def bind_slot(grant_id: str, session_id: str, provider_id: Optional[str] = None):
    """Bind a held grant to the child session just spawned for it.
    Idempotent for the same session; refuses a different one.
    Provider enforcement (2026-12-04, madchaz's ruling): when
    provider_id is given it must be the grant node's recorded provider
    - the provider the session was actually spawned on. A bind naming
    any other provider is refused on the spot: the grant's dispatch
    model is the only model its work may run on. A matching provider
    is stamped as asserted; the reconciler additionally verifies the
    session's provider from the session store (report_provider_verified)
    and releases mismatches, which taints the work order."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            _expire_held(cur)
            cur.execute("SELECT * FROM todo_slot_grants WHERE id=%s", (grant_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError("grant not found")
            if provider_id:
                expected_provider = _live_provider(cur, row["node"])
                if provider_id != expected_provider:
                    _record_denial("work_order", str(row["work_order_id"]), "bind_slot", "bind_slot",
                                   "bind_slot_provider_mismatch",
                                   {"grant_id": grant_id, "work_order_id": str(row["work_order_id"]),
                                    "node": row["node"], "expected_provider": expected_provider,
                                    "asserted_provider": provider_id})
                    raise ValueError(f"bind refused: session provider {provider_id} is not the grant node's provider {expected_provider} (node {row['node']}) - spawn with the grant's dispatch_model, verbatim")
            # bind_slot guard for session mismatch
            cur.execute("SELECT subagent_session_id FROM todo_work_orders WHERE id=%s", (row["work_order_id"],))
            wo_row = cur.fetchone()
            registered_session = wo_row["subagent_session_id"] if wo_row else None
            if registered_session and registered_session != session_id:
                # Supersede path (2026-12-01, the arm-1 defect fix): the
                # registered session is demonstrably finished - no active
                # grant names it and its most recent grant was released
                # by the reconciler as session-finished - and this grant
                # is a fresh dispatch grant (state held). Then the bind
                # proceeds and _stamp_wo_session re-registers the WO to
                # the new session; the supersede is commented on the WO.
                # Every other mismatch refuses exactly as before.
                cur.execute("SELECT COUNT(*) AS n FROM todo_slot_grants WHERE session_id=%s AND state IN ('held','bound') AND id<>%s",
                            (registered_session, grant_id))
                live_named = cur.fetchone()["n"]
                cur.execute("SELECT release_reason FROM todo_slot_grants WHERE session_id=%s AND state='released' ORDER BY created_at DESC LIMIT 1",
                            (registered_session,))
                last_rel = cur.fetchone()
                finished = bool(last_rel and (last_rel.get("release_reason") or "").startswith("session finished"))
                if live_named or not finished or row["state"] != "held":
                    _record_denial("work_order", str(row["work_order_id"]), "bind_slot", "bind_slot",
                                   "bind_slot_session_mismatch_work_order_registered_session",
                                   {"grant_id": grant_id, "work_order_id": str(row["work_order_id"]),
                                    "registered_session": registered_session, "attempted_session": session_id})
                    raise ValueError("bind_slot session mismatch: work order has registered session")
                insert_comment("work_order", str(row["work_order_id"]), "orchestrator",
                               f"bind supersede: registered session {registered_session} is finished (its grant was released: {last_rel['release_reason']}); binding new session {session_id} under grant {grant_id}")
            if row["state"] == "bound" and row["session_id"] == session_id:
                if provider_id and not row.get("provider_asserted_at"):
                    cur.execute("UPDATE todo_slot_grants SET provider_asserted_at=now(), asserted_provider=%s WHERE id=%s RETURNING *",
                                (provider_id, grant_id))
                    row = cur.fetchone()
                _stamp_wo_session(cur, row["work_order_id"], session_id)
                return {"ok": True, "grant": _grant_row(row), "idempotent": True}
            if row["state"] != "held":
                raise ValueError(f"cannot bind a grant in state {row['state']}")
            if provider_id:
                cur.execute("UPDATE todo_slot_grants SET state='bound', session_id=%s, bound_at=now(), expires_at=NULL, provider_asserted_at=now(), asserted_provider=%s WHERE id=%s RETURNING *",
                            (session_id, provider_id, grant_id))
            else:
                cur.execute("UPDATE todo_slot_grants SET state='bound', session_id=%s, bound_at=now(), expires_at=NULL WHERE id=%s RETURNING *",
                            (session_id, grant_id))
            bound = cur.fetchone()
            _stamp_wo_session(cur, bound["work_order_id"], session_id)
            return {"ok": True, "grant": _grant_row(bound)}

@mcp.tool(name="todo.report_provider_verified")
def report_provider_verified(grant_id: str):
    """Stamp a bound grant as provider-verified (2026-12-04): the slot
    reconciler calls this when the session store confirms the bound
    session's provider maps to the grant's node. start_work_order
    accepts a bound grant whose provider is asserted (at bind) or
    verified (here); a session on the wrong provider is released for
    provider_mismatch instead and never reaches this stamp."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_slot_grants SET provider_verified_at=now() WHERE id=%s AND state='bound' AND provider_verified_at IS NULL RETURNING *",
                        (grant_id,))
            row = cur.fetchone()
            if not row:
                cur.execute("SELECT * FROM todo_slot_grants WHERE id=%s", (grant_id,))
                row = cur.fetchone()
                if not row:
                    raise ValueError("grant not found")
                if row["state"] != "bound" or not row.get("provider_verified_at"):
                    raise ValueError(f"grant not bound (state {row['state']}) - nothing to verify")
            return {"ok": True, "grant": _grant_row(row)}


@mcp.tool(name="todo.release_slot")
def release_slot(grant_id: str, reason: str):
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_slot_grants SET state='released', released_at=now(), release_reason=%s WHERE id=%s AND state IN ('held','bound') RETURNING *",
                        (reason, grant_id))
            row = cur.fetchone()
            if not row:
                raise ValueError("grant not found or not active")
            return {"ok": True, "grant": _grant_row(row)}

@mcp.tool(name="todo.list_grants")
def list_grants(state: Optional[str] = None):
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            if state:
                cur.execute("SELECT * FROM todo_slot_grants WHERE state=%s ORDER BY created_at DESC LIMIT 100", (state,))
            else:
                cur.execute("SELECT * FROM todo_slot_grants ORDER BY created_at DESC LIMIT 100")
            return [_grant_row(r) for r in cur.fetchall()]

@mcp.tool(name="todo.list_slot_requests")
def list_slot_requests(state: Optional[str] = None):
    """Queued/granted slot requests (the get-back hold, 2026-12-01).
    The reconciler polls queued requests and fulfills them; the
    orchestrator can inspect them here."""
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            _refresh_slot_requests(cur)
            if state:
                cur.execute("SELECT * FROM todo_slot_requests WHERE state=%s ORDER BY created_at ASC LIMIT 100", (state,))
            else:
                cur.execute("SELECT * FROM todo_slot_requests ORDER BY created_at DESC LIMIT 100")
            return [_slot_request_row(r) for r in cur.fetchall()]


@mcp.tool(name="todo.fulfill_slot_request")
def fulfill_slot_request(request_id: str):
    """Grant a queued slot request if its work order can now be
    served: a candidate node is free and its live model satisfies the
    step's requirement (read from the board, as request_slot does).
    The reconciler calls this on its tick and pokes the orchestrator
    on a fresh grant. Idempotent: an already-granted request whose
    grant is still active reports its grant."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            _refresh_slot_requests(cur)
            _expire_held(cur)
            cur.execute("SELECT * FROM todo_slot_requests WHERE id=%s", (request_id,))
            req = cur.fetchone()
            if not req:
                raise ValueError("slot request not found")
            if req["state"] == "cancelled":
                return {"granted": False, "state": "cancelled", "reason": "request was cancelled"}
            if req["state"] == "granted":
                cur.execute("SELECT * FROM todo_slot_grants WHERE id=%s AND state IN ('held','bound')", (str(req["grant_id"]),))
                g = cur.fetchone()
                if g:
                    return {"granted": True, "already": True, "grant_id": str(g["id"]),
                            "node": g["node"], "work_order_id": str(req["work_order_id"]),
                            "poked": req["poked_at"] is not None}
                # grant vanished between refresh and read - fall through and re-evaluate
            order = get_entity("work_order", str(req["work_order_id"]))
            if not order or order["status"] != "open":
                cur.execute("UPDATE todo_slot_requests SET state='cancelled', updated_at=now() WHERE id=%s", (request_id,))
                return {"granted": False, "state": "cancelled", "reason": "work order is no longer open"}
            if not dependencies_done("step", str(order["step_id"])):
                return {"granted": False, "state": "queued", "reason": "step dependencies not done yet"}
            hold = _task_hold(cur, str(_task_id_of_step(cur, str(order["step_id"]))))
            if hold:
                return {"granted": False, "state": "queued", "reason": f"task is {_hold_reason_text(hold)}"}
            cur.execute("SELECT * FROM todo_slot_grants WHERE work_order_id=%s AND state IN ('held','bound')", (str(req["work_order_id"]),))
            existing = cur.fetchone()
            if existing:
                cur.execute("UPDATE todo_slot_requests SET state='granted', grant_id=%s, node=%s, updated_at=now() WHERE id=%s",
                            (str(existing["id"]), existing["node"], request_id))
                return {"granted": True, "already": True, "grant_id": str(existing["id"]),
                        "node": existing["node"], "work_order_id": str(req["work_order_id"]),
                        "poked": req["poked_at"] is not None}
            step_meta = _step_meta(str(order["step_id"]))
            requirement = step_meta.get("model_requirement")
            live_rows = _live_catalog(cur)
            candidates = [n for n in SLOT_NODES if _requirement_matches(requirement, live_rows.get(n))]
            if not _is_switch_step(cur, str(order["step_id"])):
                candidates = [n for n in candidates if _endpoint_ready(live_rows.get(n))]
            for cand in candidates:
                try:
                    with conn.transaction():
                        cur.execute(
                            "INSERT INTO todo_slot_grants (work_order_id, node, session_id, mode, grant_class, expires_at) VALUES (%s,%s,%s,'dispatch','firm', now() + make_interval(secs => %s)) RETURNING *",
                            (str(req["work_order_id"]), cand, None, HELD_TTL_SECONDS))
                        grow = _grant_row(cur.fetchone())
                        cur.execute("UPDATE todo_slot_requests SET state='granted', grant_id=%s, node=%s, updated_at=now() WHERE id=%s",
                                    (grow["id"], cand, request_id))
                        return {"granted": True, "grant_id": grow["id"], "grant": grow,
                                "node": cand, "work_order_id": str(req["work_order_id"]),
                                "provider": _live_provider(cur, cand),
                                "dispatch_model": _live_dispatch_model(cur, cand),
                                "model_requirement": requirement}
                except psycopg.errors.UniqueViolation:
                    continue
            return {"granted": False, "state": "queued",
                    "reason": "no candidate node is free and satisfying yet"}


def _task_id_of_step(cur, step_id):
    cur.execute("SELECT task_id FROM todo_steps WHERE id=%s", (step_id,))
    r = cur.fetchone()
    return str(r["task_id"]) if r else None


@mcp.tool(name="todo.cancel_slot_request")
def cancel_slot_request(request_id: str, reason: str):
    """Cancel a queued or granted slot request (e.g. the orchestrator
    superseded the work order by hand). A live grant is NOT released -
    it belongs to the work order; this only stops the get-back."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_slot_requests SET state='cancelled', updated_at=now() WHERE id=%s AND state IN ('queued','granted') RETURNING *",
                        (request_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError("slot request not found or not active")
            return {"ok": True, "slot_request": _slot_request_row(row), "reason": reason}


@mcp.tool(name="todo.mark_slot_request_poked")
def mark_slot_request_poked(request_id: str):
    """The reconciler records a delivered poke so a granted request is
    not re-poked on every tick."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE todo_slot_requests SET poked_at=now(), updated_at=now() WHERE id=%s AND state='granted' RETURNING *",
                        (request_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError("slot request not found or not granted")
            return {"ok": True, "slot_request": _slot_request_row(row)}


REQ_KINDS = ("provider", "model", "family", "kind", "capability", "use",
             "not_provider", "not_family")
TENANT_NODES = ("db01", "db02", "db03", "db04")


def _parse_requirement(req):
    """A step's model_requirement: 'any' (or absent) or '<kind>:<value>'
    with kind in REQ_KINDS. Raises ValueError on malformed input."""
    if req is None:
        return ("any", None)
    req = str(req).strip()
    if not req or req == "any":
        return ("any", None)
    if ":" not in req:
        raise ValueError(f"model_requirement must be 'any' or '<kind>:<value>' (kinds: {', '.join(REQ_KINDS)}), got {req!r}")
    k, v = req.split(":", 1)
    k, v = k.strip(), v.strip()
    if k not in REQ_KINDS or not v:
        raise ValueError(f"model_requirement kind must be one of {REQ_KINDS} with a non-empty value, got {req!r}")
    return (k, v)


def _validate_requirement(cur, req):
    """Registration-time validation against the catalog and the tag
    table (what is valid): provider:/not_provider: must name a
    registered model; model: must name a registered model's model;
    capability: must be a live tag (unknown or retired is refused -
    retired tags keep their meaning reserved). family:/kind:/use: are
    open patterns with no registry to check against."""
    k, v = _parse_requirement(req)
    if k in ("provider", "not_provider"):
        cur.execute("SELECT 1 FROM todo_models WHERE model_id = %s", (v,))
        if not cur.fetchone():
            raise ValueError(f"model_requirement {req!r}: no model registered as {v!r} (todo.list_models shows the catalog)")
    elif k == "model":
        cur.execute("SELECT 1 FROM todo_models WHERE model = %s", (v,))
        if not cur.fetchone():
            raise ValueError(f"model_requirement {req!r}: no registered model serves {v!r} (todo.list_models shows the catalog)")
    elif k == "capability":
        row = _tag_state(cur, v)
        if row is None:
            raise ValueError(f"model_requirement {req!r}: {v!r} is not a known capability tag (todo.list_capabilities shows what is valid)")
        if row["retired_at"] is not None:
            raise ValueError(f"model_requirement {req!r}: capability tag {v!r} is retired - it names a capability no live model carries")


def _validate_placement(placement, where):
    if placement is None or placement == "grant":
        return
    if isinstance(placement, str) and placement.startswith("tenant:") \
            and placement.split(":", 1)[1].strip() in TENANT_NODES:
        return
    raise ValueError(f"{where}: placement must be 'grant' or 'tenant:<node>' with node in {TENANT_NODES}, got {placement!r}")


def validate_step_requirements(step_dag):
    """Registration gate for create_template / add_template_version /
    create_step: every step's model_requirement and placement checked
    before the version is stored."""
    reqs = []
    for s in step_dag:
        if s.get("model_requirement"):
            reqs.append(s["model_requirement"])
        _validate_placement(s.get("placement"), f"step {s.get('key') or s.get('name')}")
    if reqs:
        with get_conn() as conn:
            with conn.cursor() as cur:
                for r in reqs:
                    _validate_requirement(cur, r)


def _live_catalog(cur):
    """node -> live catalog row (provider, model, kind, capabilities,
    use) from todo_node_live joined to the catalog. The endpoint probe
    columns ride along (endpoint_checked_at as an ISO string, so the
    row stays JSON-safe for denial evidence)."""
    cur.execute("""SELECT l.node, l.provider_id, l.model, m.kind,
                          m.capabilities, m.use_note, m.opencode_model,
                          l.serving_model, l.endpoint_state, l.endpoint_checked_at
                   FROM todo_node_live l
                   LEFT JOIN todo_models m ON m.model_id = l.provider_id""")
    out = {}
    for r in cur.fetchall():
        row = dict(r)
        ca = row.get("endpoint_checked_at")
        if ca is not None and not isinstance(ca, str):
            row["endpoint_checked_at"] = ca.isoformat()
        out[row["node"]] = row
    return out


ENDPOINT_PROBE_FRESH_SECONDS = 180


def _endpoint_ready(live):
    """True when dispatch may rely on this node's endpoint: the
    endpoint has confirmed, within the freshness window, that it
    serves the recorded model. Absent or stale probe data FAILS OPEN
    (returns True): a dead prober must never freeze the board."""
    if not live:
        return False
    checked = live.get("endpoint_checked_at")
    if checked is None:
        return True
    if isinstance(checked, str):
        try:
            checked = datetime.fromisoformat(checked)
        except Exception:
            return True
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - checked).total_seconds() > ENDPOINT_PROBE_FRESH_SECONDS:
        return True
    return (live.get("endpoint_state") == "serving"
            and live.get("serving_model") is not None
            and live.get("serving_model") == live.get("model"))


def _endpoint_block_reason(req, node, live):
    return (f"endpoint not ready on {node}: the record says "
            f"{live.get('provider_id') if live else 'nothing'} / {live.get('model') if live else 'nothing'} "
            f"but the endpoint has not confirmed it (endpoint_state={live.get('endpoint_state') if live else None}, "
            f"serving={live.get('serving_model') if live else None}) - do not poll the endpoint yourself; "
            f"the tool probes it and releases this work (with a poke) when the endpoint is ready")


def _requirement_matches(req, live):
    if live is None:
        return False
    k, v = _parse_requirement(req)
    if k == "any":
        return True
    if k == "provider":
        return live.get("provider_id") == v
    if k == "not_provider":
        return live.get("provider_id") is not None and live.get("provider_id") != v
    if k == "model":
        return live.get("model") == v
    if k == "kind":
        return live.get("kind") == v
    if k == "capability":
        return v in (live.get("capabilities") or [])
    if k in ("family", "not_family"):
        hay = ((live.get("provider_id") or "") + " " + (live.get("model") or "")).lower()
        hit = v.lower() in hay
        return hit if k == "family" else not hit
    if k == "use":
        return v.lower() in (live.get("use_note") or "").lower()
    return False


def _step_meta(step_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT metadata FROM todo_steps WHERE id = %s", (step_id,))
            r = cur.fetchone()
    if not r:
        return {}
    m = r["metadata"]
    return json.loads(m) if isinstance(m, str) else (m or {})


def _dispatch_state(step_meta, live_rows, busy_nodes):
    """(dispatchable, reason) for one ready step/work order.
    Tenant steps are dispatchable grant-free when their tenant node's
    live model satisfies the requirement. Grant steps need a free
    pool node whose live model satisfies it."""
    req = step_meta.get("model_requirement")
    placement = step_meta.get("placement")
    if isinstance(placement, str) and placement.startswith("tenant:"):
        tnode = placement.split(":", 1)[1].strip()
        live = live_rows.get(tnode)
        if not _requirement_matches(req, live):
            return (False, f"tenant node {tnode} is serving {live.get('provider_id') if live else 'nothing'}, which does not satisfy requirement {req or 'any'}")
        if not step_meta.get("switch_step") and not _endpoint_ready(live):
            return (False, _endpoint_block_reason(req, tnode, live))
        return (True, None)
    satisfying = [n for n in SLOT_NODES if _requirement_matches(req, live_rows.get(n))]
    if not satisfying:
        return (False, f"no live model satisfies requirement {req or 'any'}")
    if step_meta.get("switch_step"):
        ready = satisfying
    else:
        ready = [n for n in satisfying if _endpoint_ready(live_rows.get(n))]
    if not ready:
        return (False, _endpoint_block_reason(req, satisfying[0], live_rows.get(satisfying[0])))
    free = [n for n in ready if n not in busy_nodes]
    if not free:
        return (False, f"nodes satisfying requirement {req or 'any'} are occupied ({', '.join(satisfying)})")
    return (True, None)



# Aging promotion thresholds (seconds at a level before the work is
# treated as one level more urgent). L5 never ages - it is background
# by definition; L2 does not age into L1 - L1 is a human channel, not
# a priority a queue can earn.
AGING_THRESHOLDS = {4: 7 * 86400, 3: 3 * 86400}


def _cluster_mode(cur):
    cur.execute("SELECT value FROM todo_settings WHERE key = 'cluster_mode'")
    r = cur.fetchone()
    if not r:
        return "heating"
    v = r["value"]
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            pass
    return v if v in ("heating", "economy") else "heating"


def _task_level_base(meta, created_ts, now_ts):
    """(base_level, why_parts) from a task's own record: declared level
    (task metadata, else template metadata, else L3); a due window
    promotes to L2 unless the task is L1; aging promotes one level
    past the per-level threshold (never for L1/L2/L5)."""
    lvl = meta.get("level")
    src = "declared on the task"
    if lvl is None:
        lvl = (meta.get("template_metadata") or {}).get("level")
        src = "template default"
    if lvl is None:
        lvl, src = 3, "default"
    try:
        lvl = int(lvl)
    except (TypeError, ValueError):
        lvl, src = 3, "default"
    if lvl < 1 or lvl > 5:
        lvl, src = 3, "default"
    parts = [f"L{lvl} ({src})"]
    if lvl != 1 and meta.get("due_at"):
        lvl = 2
        parts.append("due window -> L2")
    elif lvl in AGING_THRESHOLDS:
        age = now_ts - created_ts
        if age > AGING_THRESHOLDS[lvl]:
            parts.append(f"aged {int(age // 86400)}d past the L{lvl} threshold -> L{lvl - 1}")
            lvl -= 1
    return lvl, parts


def _effective_levels(cur):
    """{task_id: (base, effective, why)} for every live task.
    Inheritance: a task's effective level drops to the most urgent
    level among live tasks waiting on it (transitively). L1 tasks are
    never re-leveled and do not transmit. The mode gate reads BASE,
    so inheritance can reorder L5 work in Heating but can never make
    it dispatchable in Economy."""
    cur.execute("SELECT id, created_at, metadata, depends_on FROM todo_tasks WHERE status NOT IN ('done','cancelled')")
    rows = cur.fetchall()
    now_ts = time.time()
    base, why = {}, {}
    for r in rows:
        meta = _meta_of(r)
        created = r["created_at"].timestamp() if r["created_at"] else now_ts
        lvl, parts = _task_level_base(meta, created, now_ts)
        base[str(r["id"])] = lvl
        why[str(r["id"])] = parts
    dependents = {}
    for r in rows:
        deps = r.get("depends_on") or []
        if isinstance(deps, str):
            deps = json.loads(deps)
        for d in deps:
            dependents.setdefault(str(d), []).append(str(r["id"]))
    eff = dict(base)
    for _ in range(len(rows) + 1):
        changed = False
        for tid, waiters in dependents.items():
            if tid not in eff or base[tid] == 1:
                continue
            cands = [eff[w] for w in waiters if w in eff and base[w] != 1]
            if cands and min(cands) < eff[tid]:
                eff[tid] = min(cands)
                changed = True
        if not changed:
            break
    out = {}
    for tid in base:
        parts = list(why[tid])
        if eff[tid] < base[tid]:
            parts.append(f"inherits L{eff[tid]} from a live waiter")
        out[tid] = (base[tid], eff[tid], "; ".join(parts))
    return out



def _hold_of_meta(meta):
    h = (meta or {}).get("hold")
    if isinstance(h, dict) and h.get("reason"):
        return h
    return None


def _task_hold_map(cur):
    """{task_id: hold} for every live task: its own metadata.hold, or
    inherited from its project's metadata.hold (marked scope=project).
    A hold is a HARD mechanical pause (madchaz, 2026-11-30): held work
    is never dispatchable, and the dispatch pipeline refuses it."""
    cur.execute("SELECT id, metadata FROM todo_projects WHERE status NOT IN ('done','cancelled')")
    proj_holds = {}
    for r in cur.fetchall():
        h = _hold_of_meta(_meta_of(r))
        if h:
            proj_holds[str(r["id"])] = {**h, "scope": "project"}
    cur.execute("SELECT id, project_id, metadata FROM todo_tasks WHERE status NOT IN ('done','cancelled')")
    out = {}
    for r in cur.fetchall():
        h = _hold_of_meta(_meta_of(r))
        if h:
            out[str(r["id"])] = {**h, "scope": "task"}
        elif str(r["project_id"]) in proj_holds:
            out[str(r["id"])] = proj_holds[str(r["project_id"])]
    return out


def _task_hold(cur, task_id):
    return _task_hold_map(cur).get(str(task_id))


def _hold_reason_text(hold):
    return (f"held ({hold.get('scope', 'task')} hold by {hold.get('by', '?')}): "
            f"{hold.get('reason')}")


# --- Fill + get-back (2026-12-01, madchaz design; files/l5-fill-getback-design-2026-12-01.md)
# L5 chunks fill unclaimed pool nodes under revocable fill grants; when
# foreground work needs a node back, the request itself is the reclaim
# signal: request_slot queues a slot request (the hold), the chunk feed
# stops (the fill gate sees the queued request as a claim), and the
# reconciler grants + pokes when the node is actually ready.

def _setting_int(cur, key, default):
    cur.execute("SELECT value FROM todo_settings WHERE key = %s", (key,))
    r = cur.fetchone()
    if not r:
        return default
    v = r["value"]
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _task_base_level(cur, task_id):
    cur.execute("SELECT created_at, metadata FROM todo_tasks WHERE id = %s", (str(task_id),))
    r = cur.fetchone()
    if not r:
        return 3
    created = r["created_at"].timestamp() if r["created_at"] else time.time()
    lvl, _parts = _task_level_base(_meta_of(r), created, time.time())
    return lvl


def _is_switch_step(cur, step_id):
    """A step is a switch step when its template is model-switch or its
    metadata carries switch_step: true (template v4+ marks it)."""
    sm = _step_meta(str(step_id))
    if sm.get("switch_step"):
        return True
    cur.execute("SELECT t.metadata FROM todo_steps s JOIN todo_tasks t ON t.id = s.task_id WHERE s.id = %s",
                (str(step_id),))
    r = cur.fetchone()
    if not r:
        return False
    meta = _meta_of(r)
    return meta.get("template") == "model-switch"


def _default_stack_owed(cur):
    """Pool nodes not serving the default stack. The default stack is
    the orchestrator's own stack: the model live on db04, her tenant
    node - if her model ever changes, db04's live record changes and
    the default follows. Compared by MODEL, not provider id: each node
    serves the same model under its own provider id (glimmer-db01 vs
    glimmer-db04), so provider comparison would flag every node.
    Derived at read time; no stored state."""
    live = _live_catalog(cur)
    dflt = live.get("db04") or {}
    dmodel, dprov = dflt.get("model"), dflt.get("provider_id")
    if not dmodel and not dprov:
        return []
    out = []
    for n in SLOT_NODES:
        lv = live.get(n) or {}
        same = (lv.get("model") == dmodel) if dmodel else (lv.get("provider_id") == dprov)
        if not same:
            out.append({"node": n, "live_provider": lv.get("provider_id"),
                        "live_model": lv.get("model"),
                        "default_provider": dprov, "default_model": dmodel})
    return out


def _slot_request_row(r):
    if r is None:
        return None
    out = dict(r)
    for k in ("id", "work_order_id", "grant_id"):
        if out.get(k) is not None:
            out[k] = str(out[k])
    for k in ("created_at", "updated_at", "poked_at"):
        if out.get(k) is not None:
            out[k] = out[k].isoformat()
    return out


def _refresh_slot_requests(cur):
    """Lazy state hygiene for slot requests (mirrors _expire_held):
    a granted request whose grant is gone and whose work order is
    still open returns to queued (the get-back design: a poked grant
    that expires unbound re-holds, never silently drops); a granted
    request whose work order closed is cancelled."""
    cur.execute("""
        UPDATE todo_slot_requests SET state = 'cancelled', updated_at = now()
        WHERE state = 'granted'
          AND NOT EXISTS (SELECT 1 FROM todo_work_orders w
                          WHERE w.id = work_order_id AND w.status = 'open')""")
    cur.execute("""
        UPDATE todo_slot_requests SET state = 'queued', grant_id = NULL,
               node = NULL, poked_at = NULL, updated_at = now()
        WHERE state = 'granted'
          AND NOT EXISTS (SELECT 1 FROM todo_slot_grants g
                          WHERE g.id = grant_id AND g.state IN ('held','bound'))""")


def _maybe_queue_slot_request(work_order_id, candidates, requirement):
    """The get-back hold. Called from request_slot when no candidate
    could be granted. Queues a slot request and returns the held
    response when AT LEAST ONE candidate is blocked by fill or by an
    in-progress model switch - including madchaz's scenario, where one
    node runs her own just-granted dispatch (firm) and the other runs
    fill: the request waits, and fulfill_slot_request serves it from
    whichever candidate frees first. With no fill/switch blocker at
    all, today's bare slot-None behavior stands, byte for byte."""
    if not candidates:
        return None
    with get_conn() as conn:
        with conn.cursor() as cur:
            _expire_held(cur)
            live_rows = _live_catalog(cur)
            switch_est = _setting_int(cur, "fill_switch_estimate_minutes", 30)
            default_chunk = _setting_int(cur, "fill_default_chunk_minutes", 60)
            blockers = []
            for node in candidates:
                cur.execute("SELECT * FROM todo_slot_grants WHERE node = %s AND state IN ('held','bound')", (node,))
                g = cur.fetchone()
                if not g:
                    if not _endpoint_ready(live_rows.get(node)):
                        # free of grants but its endpoint has not
                        # confirmed the recorded model - a hold case:
                        # the request waits for the probe + poke.
                        blockers.append(("endpoint", switch_est))
                        continue
                    return None  # a candidate is actually free - not a hold case
                cur.execute("SELECT step_id FROM todo_work_orders WHERE id = %s", (str(g["work_order_id"]),))
                _bw = cur.fetchone()
                bstep = str(_bw["step_id"]) if _bw else None
                if g.get("grant_class") == "fill":
                    fsm = _step_meta(bstep) if bstep else {}
                    md = fsm.get("max_duration_minutes") or default_chunk
                    anchor = g.get("bound_at") or g.get("created_at")
                    elapsed = 0
                    if anchor:
                        elapsed = int((time.time() - anchor.timestamp()) // 60)
                    expected = max(1, int(md) - elapsed)
                    if not _requirement_matches(requirement, live_rows.get(node)):
                        expected += switch_est  # her stack must be switched in after the chunk
                    blockers.append(("fill", expected))
                elif bstep and _is_switch_step(cur, bstep):
                    blockers.append(("switch", switch_est))
                # a firm blocker on another candidate does not prevent
                # the get-back: the request is served by whichever
                # candidate frees first (see docstring).
            if not blockers:
                return None  # no fill/switch blocker - today's behavior stands
            blocker = ("fill" if any(b == "fill" for b, _ in blockers)
                       else "endpoint" if any(b == "endpoint" for b, _ in blockers)
                       else "switch")
            expected = min(e for _, e in blockers)
            cur.execute("SELECT * FROM todo_slot_requests WHERE work_order_id = %s AND state = 'queued'", (work_order_id,))
            existing = cur.fetchone()
            if existing:
                row = _slot_request_row(existing)
            else:
                try:
                    with conn.transaction():
                        cur.execute(
                            "INSERT INTO todo_slot_requests (work_order_id, blocker, expected_minutes) VALUES (%s,%s,%s) RETURNING *",
                            (work_order_id, blocker, expected))
                        row = _slot_request_row(cur.fetchone())
                except psycopg.errors.UniqueViolation:
                    cur.execute("SELECT * FROM todo_slot_requests WHERE work_order_id = %s AND state = 'queued'", (work_order_id,))
                    row = _slot_request_row(cur.fetchone())
            _blocker_phrase = {"fill": "running L5 fill", "switch": "mid-switch",
                               "endpoint": "waiting for its endpoint to confirm the recorded model"}.get(row["blocker"], "mid-switch")
            return {"slot": None, "held": True, "slot_request_id": row["id"],
                    "blocker": row["blocker"], "expected_minutes": row["expected_minutes"],
                    "model_requirement": requirement,
                    "reason": (f"grant held, grant expected within ~{row['expected_minutes']} minutes - "
                               f"the node is {_blocker_phrase}; "
                               "do not retry and do not escalate: the slot will be granted and poked to you when the node is ready")}


def _fill_gate(dispatchable, held, l5_switch, threshold):
    """Switch-batch half of the fill gate (the claim half runs after
    level ordering, at each _next_ready call site). l5_switch holds
    (row, step_meta) pairs for ready L5 items whose requirement no live
    node satisfies - they need a model switch before they can run.
    A batch qualifies when its queued chunk-minutes for one requirement
    reach the threshold; qualifying items move from held to
    dispatchable and are marked in the returned fill_marks."""
    fill_marks = {}
    if not l5_switch:
        return dispatchable, held, fill_marks
    groups = {}
    for (r, sm) in l5_switch:
        eid = str(r.get("wo_id") or r.get("step_id"))
        req = sm.get("model_requirement")
        md = sm.get("max_duration_minutes")
        if not md:
            for h in held:
                if h.get("work_order_id") == eid or h.get("step_id") == eid:
                    h["reason"] = "fill gate: L5 step declares no max_duration_minutes - not fill-eligible"
            continue
        groups.setdefault(req, []).append((eid, r, sm, int(md)))
    for req, items in groups.items():
        total = sum(md for _, _, _, md in items)
        if total >= threshold:
            for (eid, r, sm, md) in items:
                held[:] = [h for h in held
                           if h.get("work_order_id") != eid and h.get("step_id") != eid]
                dispatchable.append((r, sm))
                fill_marks[eid] = {"switch_requirement": req}
        else:
            for (eid, r, sm, md) in items:
                for h in held:
                    if h.get("work_order_id") == eid or h.get("step_id") == eid:
                        h["reason"] = (f"fill gate: switch batch for requirement {req} totals "
                                       f"{total} queued chunk-minutes, below the {threshold}-minute switch threshold")
    return dispatchable, held, fill_marks


@mcp.tool(name="todo.set_cluster_mode")
def set_cluster_mode(mode: str):
    """Set the cluster mode (heating | economy) - madchaz's word,
    recorded by the tool. Economy holds all L5 background work;
    Heating releases it. The mode is read by next_ready's ordering
    and named in its answer."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    mode = str(mode).strip().lower()
    if mode not in ("heating", "economy"):
        raise ValueError("cluster mode must be 'heating' or 'economy'")
    actor = (auth.get("binding") or {}).get("agent") or auth.get("cls")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todo_settings (key, value, updated_at, updated_by) VALUES ('cluster_mode', %s::jsonb, now(), %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by",
                (json.dumps(mode), actor))
    out = {"cluster_mode": mode, "set_by": actor}
    if mode == "economy":
        # The Heating -> Economy transition is the default-stack
        # enforcement moment (2026-12-01): name every pool node that is
        # off the default stack (the orchestrator's own model, read
        # from db04's live record) so it can be switched back.
        with get_conn() as conn:
            with conn.cursor() as cur:
                out["default_stack_owed"] = _default_stack_owed(cur)
    return out


@mcp.tool(name="todo.get_cluster_mode")
def get_cluster_mode():
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value, updated_at, updated_by FROM todo_settings WHERE key = 'cluster_mode'")
            r = cur.fetchone()
    if not r:
        return {"cluster_mode": "heating", "updated_at": None, "updated_by": None}
    v = r["value"]
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            pass
    return {"cluster_mode": v, "updated_at": str(r["updated_at"]), "updated_by": r["updated_by"]}




@mcp.tool(name="todo.set_hold")
def set_hold(reason: str, task_id: Optional[str] = None, project_id: Optional[str] = None):
    """Place a HARD mechanical hold on a task, or on a whole project
    (every live task under it). Held work is never dispatchable:
    next_ready files it under held with this reason, and
    create_work_order / request_slot / start_work_order refuse it.
    Closures are never blocked. The hold is madchaz's word, placed and
    cleared through the orchestrator (todo.clear_hold)."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if bool(task_id) == bool(project_id):
        raise ValueError("name exactly one of task_id or project_id")
    reason = str(reason).strip()
    if not reason:
        raise ValueError("a hold requires a reason - it is the text next_ready shows")
    actor = (auth.get("binding") or {}).get("agent") or auth.get("cls")
    table = "todo_tasks" if task_id else "todo_projects"
    target = task_id or project_id
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') AS ts")
            hold = {"reason": reason, "by": actor, "at": cur.fetchone()["ts"]}
            cur.execute(
                f"UPDATE {table} SET metadata = COALESCE(metadata, '{{}}'::jsonb) || jsonb_build_object('hold', %s::jsonb), updated_at = now() WHERE id = %s RETURNING id",
                (json.dumps(hold), target))
            if not cur.fetchone():
                raise ValueError(f"{'task' if task_id else 'project'} not found: {target}")
    return {"held": str(target), "scope": "task" if task_id else "project", "hold": hold}


@mcp.tool(name="todo.clear_hold")
def clear_hold(task_id: Optional[str] = None, project_id: Optional[str] = None):
    """Clear a hold placed by todo.set_hold, on madchaz's word.
    Returns the hold that was in force, or None if there was none.
    Clearing a project's hold does not clear holds placed on its
    tasks directly."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if bool(task_id) == bool(project_id):
        raise ValueError("name exactly one of task_id or project_id")
    table = "todo_tasks" if task_id else "todo_projects"
    target = task_id or project_id
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT metadata FROM {table} WHERE id = %s", (target,))
            row = cur.fetchone()
            if not row:
                raise ValueError(f"{'task' if task_id else 'project'} not found: {target}")
            prior = _hold_of_meta(_meta_of(row))
            if prior:
                cur.execute(f"UPDATE {table} SET metadata = metadata - 'hold', updated_at = now() WHERE id = %s", (target,))
    return {"cleared": str(target), "scope": "task" if task_id else "project", "was": prior}


def _tag_state(cur, tag):
    cur.execute("SELECT tag, description, born_with, retired_at FROM todo_capability_tags WHERE tag = %s", (tag,))
    return cur.fetchone()


def _apply_capabilities(cur, model_id, capabilities):
    """Validate + register capability tags for a model being added.
    capabilities: list of items, each a string tag or a dict
    {tag, description}. Rules (madchaz, 2026-11-30): a tag is born only
    here, with a long description in the same act; a retired tag revives
    only with its original meaning (a different supplied description is
    refused); a live tag's description is immutable. Returns
    (tags, warnings). Raises ValueError on a rule breach."""
    tags, warnings = [], []
    for item in capabilities or []:
        if isinstance(item, dict):
            tag = (item.get("tag") or "").strip()
            desc = (item.get("description") or "").strip()
        else:
            tag, desc = str(item).strip(), ""
        if not tag:
            raise ValueError("capability entries need a tag")
        row = _tag_state(cur, tag)
        if row is None:
            if not desc:
                raise ValueError(f"new capability tag '{tag}' needs a long description in the same call - tags are born with their meaning recorded (todo.list_capabilities shows what is valid)")
            cur.execute("INSERT INTO todo_capability_tags (tag, description, born_with) VALUES (%s, %s, %s)", (tag, desc, model_id))
        elif row["retired_at"] is not None:
            if desc and desc != row["description"]:
                raise ValueError(f"capability tag '{tag}' is retired with a different meaning ('{row['description']}') - a retired tag's short text is reserved; it can only be revived by the same capability, never redefined. Pick a new tag for a new meaning.")
            cur.execute("UPDATE todo_capability_tags SET retired_at = NULL WHERE tag = %s", (tag,))
            warnings.append(f"tag '{tag}' revived (was retired)")
        else:
            if desc and desc != row["description"]:
                warnings.append(f"tag '{tag}' already has a description; the original stands (descriptions are immutable once born)")
        tags.append(tag)
    return tags, warnings


def _retire_orphan_tags(cur, tags):
    """After a model removal/update: any tag no remaining model carries
    becomes retired (never deleted)."""
    retired = []
    for tag in tags or []:
        cur.execute("SELECT count(*) AS n FROM todo_models WHERE %s = ANY(capabilities)", (tag,))
        if cur.fetchone()["n"] == 0:
            cur.execute("UPDATE todo_capability_tags SET retired_at = now() WHERE tag = %s AND retired_at IS NULL", (tag,))
            retired.append(tag)
    return retired


def _model_row(r):
    row = dict(r)
    for k in ("created_at", "updated_at"):
        if row.get(k) is not None:
            row[k] = row[k].isoformat()
    return row


@mcp.tool(name="todo.list_capabilities")
def list_capabilities(tag: Optional[str] = None):
    """The capability reference table - 'what is valid'. Each tag has a
    long description and the models currently carrying it. A tag is
    valid for new requirements only while at least one model carries
    it; retired tags keep their description and their short text is
    reserved forever (they can be revived by the same capability,
    never redefined). Tags are born only inside todo.add_model, with
    their description - there is no standalone create-tag verb."""
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            if tag:
                cur.execute("SELECT * FROM todo_capability_tags WHERE tag = %s", (tag,))
            else:
                cur.execute("SELECT * FROM todo_capability_tags ORDER BY tag")
            out = []
            for r in cur.fetchall():
                row = dict(r)
                cur.execute("SELECT model_id FROM todo_models WHERE %s = ANY(capabilities) ORDER BY model_id", (row["tag"],))
                row["models"] = [m["model_id"] for m in cur.fetchall()]
                row["valid"] = row["retired_at"] is None and len(row["models"]) > 0
                for k in ("created_at", "retired_at"):
                    if row.get(k) is not None:
                        row[k] = row[k].isoformat()
                out.append(row)
            return out



@mcp.tool(name="todo.list_models")
def list_models():
    """The model catalog: every registered model of any kind, with its
    capabilities (tags - todo.list_capabilities describes them), its use
    note (what the lab uses it for), and its serving record (where it
    runs, how a switch happens, what a switch costs). LLM rows also
    carry provider_id (= model_id), the opencode providerID children
    are spawned with, and a live flag. The reconciler's provider
    cross-check reads this view of the catalog, so registering a model
    here is what makes it visible - no code edit. kind is an open
    string: llm today; image, video, or a kind that does not exist yet
    registers the same way."""
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT m.model_id, m.kind, m.node, m.model, m.capabilities, m.opencode_model,
                m.use_note, m.serving, m.notes, m.created_at, m.updated_at,
                (l.provider_id IS NOT NULL) AS live
                FROM todo_models m
                LEFT JOIN todo_node_live l ON l.provider_id = m.model_id AND l.node = m.node
                ORDER BY m.kind, m.model_id""")
            out = []
            for r in cur.fetchall():
                row = _model_row(r)
                row["provider_id"] = row["model_id"] if row["kind"] == "llm" else None
                out.append(row)
            return out


@mcp.tool(name="todo.add_model")
def add_model(provider_id: str, node: Optional[str] = None, model: Optional[str] = None,
              notes: Optional[str] = None, kind: str = "llm",
              capabilities: Optional[List[Any]] = None, use_note: Optional[str] = None,
              serving: Optional[Dict[str, Any]] = None,
              opencode_model: Optional[str] = None):
    """Register (or update) a model in the catalog. provider_id is the
    model's id (for kind=llm, the opencode providerID children are
    spawned with). kind is an OPEN string - llm, image, video, or a
    kind that does not exist yet; the tool never enumerates kinds.
    capabilities: tags from todo.list_capabilities, each either a tag
    string or {"tag": ..., "description": ...}. A NEW tag must carry
    its long description in this same call - tags are born here, with
    their meaning, or not at all; there is no standalone create-tag
    verb. use_note says what the lab uses this model for. serving
    records where it runs and how it is switched, e.g.
    {"mechanism": "llama-deployment", "switch_cost": "restart"}.
    For kind=llm, node is required (the lab node the provider serves
    from) and the provider must not already belong to another node.
    opencode_model is the model key the provider registers in
    opencode (e.g. "glimmer-30b"): grant answers carry it composed as
    dispatch_model (provider_id + '/' + opencode_model), the exact
    string a subagent spawn takes. Omit it and the model serves but is
    not dispatch-registered; on update, omitting it preserves the
    stored key. Registering here is part of bringing a model online, not an
    afterthought: the reconciler cross-check and requirement
    validation read the catalog."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if not provider_id or not provider_id.strip():
        raise ValueError("provider_id required")
    model_id = provider_id.strip()
    kind = (kind or "llm").strip()
    if kind == "llm":
        if node is None:
            raise ValueError("node is required for kind=llm (the node the provider serves from)")
        if node not in TENANT_NODES:
            raise ValueError(f"node must be one of {TENANT_NODES} (any real node may host a catalog model; the grant pool is a separate question)")
        if capabilities is None:
            capabilities = ["llm-text"]
        if serving is None:
            serving = {"mechanism": "llama-deployment", "switch_cost": "restart"}
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT kind, node, capabilities FROM todo_models WHERE model_id = %s", (model_id,))
            existing = cur.fetchone()
            if existing and kind == "llm" and existing["node"] not in (None, node):
                raise ValueError(f"model {model_id} is registered to {existing['node']}, not {node} - remove it first if it is really moving nodes (todo.remove_model)")
            old_tags = list(existing["capabilities"]) if existing else []
            tags, warnings = _apply_capabilities(cur, model_id, capabilities)
            cur.execute("""
                INSERT INTO todo_models (model_id, kind, node, model, capabilities, use_note, serving, notes, opencode_model)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                ON CONFLICT (model_id) DO UPDATE SET kind = EXCLUDED.kind, node = EXCLUDED.node,
                    model = EXCLUDED.model, capabilities = EXCLUDED.capabilities,
                    use_note = EXCLUDED.use_note, serving = EXCLUDED.serving,
                    notes = EXCLUDED.notes, opencode_model = COALESCE(EXCLUDED.opencode_model, todo_models.opencode_model), updated_at = now()
                RETURNING model_id, kind, node, model, capabilities, use_note, serving, notes, opencode_model, created_at, updated_at""",
                (model_id, kind, node, model, tags, use_note, json.dumps(serving or {}), notes, opencode_model))
            row = _model_row(cur.fetchone())
            dropped = [t for t in old_tags if t not in tags]
            retired = _retire_orphan_tags(cur, dropped) if dropped else []
            return {"ok": True, "model": row, "warnings": warnings, "tags_retired": retired}


@mcp.tool(name="todo.remove_model")
def remove_model(provider_id: str):
    """Remove a model from the catalog. Any capability tag the model
    was the last carrier of becomes RETIRED in the same act: its
    description is preserved and its short text stays reserved
    forever - it can be revived only by the same capability, never
    redefined (todo.list_capabilities shows the state). A model that
    is live on a node cannot be removed - switch that node first
    (todo.switch_model). An unknown id is an error, so a typo never
    passes silently."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT node FROM todo_node_live WHERE provider_id = %s", (provider_id,))
            live_row = cur.fetchone()
            if live_row:
                raise ValueError(f"model {provider_id} is the live provider on {live_row['node']} - switch that node to another provider first (todo.switch_model)")
            cur.execute("DELETE FROM todo_models WHERE model_id = %s RETURNING model_id, kind, node, model, capabilities", (provider_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError(f"model not registered: {provider_id}")
            row = dict(row)
            retired = _retire_orphan_tags(cur, list(row.get("capabilities") or []))
            return {"ok": True, "removed": row, "tags_retired": retired}


@mcp.tool(name="todo.switch_model")
def switch_model(node: str, provider_id: str, model: Optional[str] = None, notes: Optional[str] = None):
    """Switch a node's live LLM in ONE call: registers the provider in
    the catalog on that node if it is not registered yet and makes it
    the node's live provider (todo_node_live), atomically, returning
    the previous and the new live rows. The switch MECHANISM comes
    from the model's serving record in the catalog (today:
    llama-deployment - the workflow swaps the deployment, verifies the
    endpoint serves the new model, then calls this; the record never
    claims a model the endpoint is not serving). From the moment this
    lands, request_slot answers with the new live provider and refuses
    callers naming a different one. db04 rejoined the grant pool on
    2026-12-07 (madchaz's direction) and is switchable like any other
    seat. A provider registered to a
    DIFFERENT node is refused - fix the catalog first
    (todo.add_model / todo.remove_model)."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if node not in SLOT_NODES:
        raise ValueError(f"node must be one of {SLOT_NODES}")
    if not provider_id or not provider_id.strip():
        raise ValueError("provider_id required")
    provider_id = provider_id.strip()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT node, provider_id, model, updated_at FROM todo_node_live WHERE node = %s", (node,))
            prev = cur.fetchone()
            prev = dict(prev) if prev else None
            if prev and prev.get("updated_at") is not None:
                prev["updated_at"] = prev["updated_at"].isoformat()
            cur.execute("SELECT kind, node FROM todo_models WHERE model_id = %s", (provider_id,))
            reg = cur.fetchone()
            if reg and reg["kind"] != "llm":
                raise ValueError(f"model {provider_id} is kind={reg['kind']}, not an llm - only llm models serve node endpoints")
            if reg and reg["node"] not in (None, node):
                raise ValueError(f"provider {provider_id} is registered to {reg['node']}, not {node} - fix the catalog first (todo.add_model / todo.remove_model)")
            cur.execute("""
                INSERT INTO todo_models (model_id, kind, node, model, capabilities, serving, notes)
                VALUES (%s, 'llm', %s, %s, ARRAY['llm-text'], '{"mechanism": "llama-deployment", "switch_cost": "restart"}'::jsonb, %s)
                ON CONFLICT (model_id) DO UPDATE SET model = EXCLUDED.model, notes = EXCLUDED.notes, updated_at = now()""",
                (provider_id, node, model, notes))
            cur.execute("""
                INSERT INTO todo_node_live (node, provider_id, model)
                VALUES (%s, %s, %s)
                ON CONFLICT (node) DO UPDATE SET provider_id = EXCLUDED.provider_id, model = EXCLUDED.model, updated_at = now()
                RETURNING node, provider_id, model, updated_at""",
                (node, provider_id, model))
            row = dict(cur.fetchone())
            if row.get("updated_at") is not None:
                row["updated_at"] = row["updated_at"].isoformat()
            return {"ok": True, "node": node, "previous": prev, "live": row}

@mcp.tool(name="todo.live_models")
def live_models():
    """What is running where: the live provider and model per node,
    from todo_node_live. The dispatch-facing view of the registry -
    list_models shows every registered provider, this shows the ones
    actually serving. The endpoint probe columns ride along: what the
    endpoint itself reports (serving_model), its probed state, and
    when the probe last checked."""
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT node, provider_id, model, updated_at, serving_model, endpoint_state, endpoint_checked_at FROM todo_node_live ORDER BY node")
            out = []
            for r in cur.fetchall():
                row = dict(r)
                for k in ("updated_at", "endpoint_checked_at"):
                    if row.get(k) is not None:
                        row[k] = row[k].isoformat()
                out.append(row)
            return out


@mcp.tool(name="todo.report_endpoint_state")
def report_endpoint_state(node: str, state: str, serving_model: Optional[str] = None):
    """Record one endpoint probe (orchestrator class; the slot
    reconciler calls this every tick for every llama endpoint).
    state: serving | loading | down | diverged. When the probe says
    the endpoint is serving a model DIFFERENT from the live record,
    the record SYNCS to reality in the same call if that model is
    catalogued on this node (synced=true in the answer) - the board
    self-heals instead of diverging from the fleet. If the serving
    model is not catalogued here, the probe is recorded as diverged
    and the record is left untouched for a human/agent decision."""
    auth = get_auth()
    if not auth or auth.get("cls") != "orchestrator":
        raise PermissionError("orchestrator required")
    if state not in ("serving", "loading", "down", "diverged"):
        raise ValueError("state must be serving | loading | down | diverged")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT node, provider_id, model FROM todo_node_live WHERE node = %s", (node,))
            live = cur.fetchone()
            if not live:
                raise ValueError(f"no live record for node {node}")
            synced = False
            eff_state = state
            if state == "serving" and serving_model and serving_model != live["model"]:
                cur.execute("SELECT model_id FROM todo_models WHERE node = %s AND model = %s AND kind = 'llm'",
                            (node, serving_model))
                m = cur.fetchone()
                if m:
                    cur.execute("UPDATE todo_node_live SET provider_id = %s, model = %s, updated_at = now() WHERE node = %s",
                                (m["model_id"], serving_model, node))
                    synced = True
                else:
                    eff_state = "diverged"
            cur.execute("UPDATE todo_node_live SET serving_model = %s, endpoint_state = %s, endpoint_checked_at = now() WHERE node = %s",
                        (serving_model, eff_state, node))
            cur.execute("SELECT node, provider_id, model, serving_model, endpoint_state, endpoint_checked_at FROM todo_node_live WHERE node = %s", (node,))
            row = dict(cur.fetchone())
            if row.get("endpoint_checked_at") is not None:
                row["endpoint_checked_at"] = row["endpoint_checked_at"].isoformat()
            return {"ok": True, "node": node, "state": eff_state, "serving_model": serving_model,
                    "recorded_provider": row["provider_id"], "recorded_model": row["model"],
                    "synced": synced}


@mcp.tool(name="todo.endpoint_state")
def endpoint_state():
    """Record vs reality, per node: the live record (provider, model)
    beside the endpoint probe (serving_model, endpoint_state, when it
    was last checked). Dispatch waits for the tool's poke when these
    disagree - nobody polls an endpoint to decide readiness."""
    auth = get_auth()
    if not auth or auth.get("cls") not in ("orchestrator", "validator"):
        raise PermissionError("orchestrator or validator required")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT node, provider_id, model, serving_model, endpoint_state, endpoint_checked_at FROM todo_node_live ORDER BY node")
            out = []
            for r in cur.fetchall():
                row = dict(r)
                if row.get("endpoint_checked_at") is not None:
                    row["endpoint_checked_at"] = row["endpoint_checked_at"].isoformat()
                out.append(row)
            return out


@mcp.tool(name="todo.record_probe")
def record_probe(work_order_id: str, probe_id: Optional[str], digest: str,
                 value: Dict[str, Any], completion_at: int, phase: str = "verdict"):
    """Record an executor probe verdict on a work order (executor class
    only - the VM-local todo executor is the sole holder). The verdict is
    keyed to the completion it graded (completion_at), so a re-proposal
    invalidates older verdicts by construction."""
    auth = get_auth()
    if not auth or auth.get("cls") != "executor":
        raise PermissionError("executor required")
    order = get_entity("work_order", work_order_id)
    if not order:
        raise ValueError("work order not found")
    if phase not in ("verdict", "confirm"):
        raise ValueError("phase must be verdict or confirm")
    result = {"probe_id": probe_id, "digest": digest, "value": value,
              "completion_at": completion_at, "at": int(time.time()), "by": "executor"}
    key = "probe_result" if phase == "verdict" else "probe_confirm"
    update_metadata("work_order", work_order_id, {key: result})
    insert_comment("work_order", work_order_id, "executor",
                   f"probe {phase} [{probe_id}] digest {digest[:12]} for completion at {completion_at}")
    return {"ok": True}

@mcp.tool(name="todo.render_composition")
def render_composition(task_id: str):
    """Render a task instance's composition against its template: the
    template stamp (name, version, metadata, audit_required), each step's
    key/owner/status and whether it came from the template, and the
    recorded deviations. For ad-hoc tasks template fields are null."""
    task = get_entity("task", task_id)
    if not task:
        raise ValueError("task not found")
    meta = task.get("metadata") or {}
    if isinstance(meta, str):
        meta = json.loads(meta)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, status, order_idx, metadata FROM todo_steps WHERE task_id=%s ORDER BY order_idx", (task_id,))
            rows = cur.fetchall()
    steps = []
    for r in rows:
        sm = r.get("metadata") or {}
        if isinstance(sm, str):
            sm = json.loads(sm)
        steps.append({"id": str(r["id"]), "key": sm.get("key"), "name": r["name"],
                      "owner": sm.get("agent"), "status": r["status"],
                      "template_step": bool(sm.get("template_step"))})
    return {"task_id": str(task["id"]), "name": task["name"], "status": task["status"],
            "revision": task.get("revision"),
            "template": meta.get("template"), "template_version": meta.get("template_version"),
            "template_metadata": meta.get("template_metadata", {}),
            "audit_required": meta.get("audit_required", False),
            "steps": steps, "deviations": meta.get("deviations", [])}

if __name__ == "__main__":
    # 2026-12-02: transport hardening after the kurisu-todo OOM loop
    # (56 OOMKilled/137 restarts in 23 h at the 1Gi cgroup limit).
    #
    # Root cause was session accumulation, not the app: the VM-side client
    # (kurisu-todo-rightpane:src/tui.tsx) declared `let session = null` inside
    # mcpCall(), so every poll did a fresh initialize and no session was ever
    # DELETEd. With the transport default session_idle_timeout=1800 s the live
    # pod accumulated StreamableHTTPServerTransport objects at ~27/min
    # (10 -> 118 in 4 min, monotonic, zero released), each retaining a
    # CancelScope, a Task, a memory-object-stream pair and its SessionMessages,
    # which is what crossed the memory limit every ~10 min.
    #
    # stateless_http=True tears the transport down per request
    # (streamable_http_manager: `finally: await http_transport.terminate()`),
    # so no session state survives a call and no session id is required or
    # returned. Measured after: anon memory flat under the same ~27 req/min
    # client traffic instead of +45 MB/min.
    #
    # json_response=True returns the POST body as plain JSON instead of an SSE
    # stream. It was tried first as a suspected leak fix and did NOT change the
    # slope (3.4 MiB/call before and after), but it is cheaper and kept.
    mcp.run(transport="http", host="0.0.0.0", port=TODO_PORT,
            json_response=True, stateless_http=True)
