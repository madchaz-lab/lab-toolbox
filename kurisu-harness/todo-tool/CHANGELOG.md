# Changelog - kurisu todo tool

Notable changes to the todo tool (server.py, slot_reconciler.py) and its
mirrored harness surfaces. The live deployment runs from
~/projects/kurisu-todo on the orchestrator's VM; this directory is its
published mirror. Entries before 2026-11-30 live in the git history.

## 2026-11-30 - grant safety, model registry, turn-end check

Directed by madchaz after the arm-6 grant mismatch (a worker running on
glimmer-db04 under a db01-bound grant). The slot guards were implemented
by Kurisu (board task todo-tool-grant-safety-fix-2026-11-30), reviewed,
extended, and landed by Muse at madchaz's direction; a second fix round
and a full re-review followed the same day, before her fresh start.

### server.py (sha256 1492bf62...)
- request_slot refuses a blind re-request when the work order has a
  registered subagent session (an explicit node is required; the denial
  is recorded). Extended the same day: the refusal also fires when the
  work order has an earlier grant that expired or was released UNBOUND -
  the arm-6 shape, where no session was registered yet.
- request_slot in resume mode naming a session different from the
  registered one is refused and recorded.
- bind_slot refuses a session that differs from the work order's
  registered session. Its denial now actually records: two defects found
  by testing (the evidence crashed on a raw UUID object; the denial
  INSERT sat inside the transaction its own raise rolled back).
- todo.next_ready() added: one call returning the dispatch item,
  closures owed, decision owed, suspended work, mechanical waits, and
  free nodes. It is the instrument of the AGENTS.md 6.8 turn-end check.
- Model registry (migration slot-providers-registry-2026-11-30):
  todo_slot_providers plus todo.add_model / todo.remove_model /
  todo.list_models. add_model refuses to re-home a provider to another
  node; remove_model refuses to remove a node's live provider.
- Live model record (migration node-live-models-2026-11-30):
  todo_node_live plus todo.live_models. request_slot takes an optional
  provider, answers with the granted node's LIVE provider and model,
  and refuses (denial recorded) when no candidate node serves the
  named provider.
- todo.switch_model(node, provider_id, model?, notes?): one call that
  registers the provider on the node if needed and makes it the node's
  live provider atomically, returning previous -> live. The model-switch
  workflow template v2 (live board) uses it as its switch step.
- start_work_order requires a bound slot grant; a grantless start is
  refused and recorded (reason start_without_bound_grant) - the
  dispatch cap's last open door.
- accept_work_order writes its acceptance metadata, revision bump, and
  transition in one transaction.
- validate_done re-checks children for tasks and projects at close
  time (create_step / create_task_instance carry no parent-status
  precondition, so a child created after the propose could previously
  be closed over).
- propose_step_done: the no-work-orders closure path computes its
  next_ready after the closure commits (it previously read the
  pre-commit board and could name the very step being closed).

### slot_reconciler.py
- Provider -> node resolution reads the model registry first
  (todo.list_models), then the -dbNN suffix rule, then the built-in
  defaults.
- Guard-denial inserts now record: the systemd user service gained an
  EnvironmentFile with the Postgres connection settings - its absence
  made every denial write fail silently. See reconciler.env.example;
  the real env file holds the database password and is never committed.
- Grant reads are state-filtered (held, then bound), so an active
  grant cannot be buried behind the 100-row unfiltered list window.
  A held grant that already carries a session_id (a resume grant in
  its bind window) counts as accounting for that session in the
  anomaly scan.

### Mirrored behaviors surfaces
- behaviors/AGENTS.md (sha256 266eaf5c...): rule consolidation - new
  6.8 TURN END AND THE QUEUE replaces old 6.8 and 6.9 (deleted) and
  the anti-wait passage in 5.6 (now a pointer); the 4.3 cross-reference
  is repointed to 6.8.
- behaviors/skills/todo-tool.md: the new verbs, provider-aware
  dispatch, the start-grant requirement, and the new error-decoder
  entries.

### Verification
Live test suites against the deployed tool: guard suite (normal
dispatch/bind/release, blind re-request refusals, wrong-session bind
refusal with denial row, unbound-history refusal, resume checks),
registry suite, live-model/switch suite (13 checks), registry
consistency suite (8 checks), lifecycle test through the start gate,
and the validation re-check tests. All passed; scratch boards were
closed or cancelled clean.
