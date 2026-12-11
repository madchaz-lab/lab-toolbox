# Changelog - kurisu todo tool

Notable changes to the todo tool (server.py, slot_reconciler.py) and its
mirrored harness surfaces. The live deployment runs from
~/projects/kurisu-todo on the orchestrator's VM; this directory is its
published mirror. Entries before 2026-11-30 live in the git history.

## 2026-12-10 - held grant TTL increased (10 min -> 60 min)
- HELD_TTL_SECONDS raised from 600 to 3600. A held (unbound, pre-dispatch) grant now expires after 60 minutes instead of 10, giving the orchestrator a longer window to bind a granted/poked slot before it is reclaimed and re-queued. Bound grants remain no-TTL (expires_at cleared on bind); the reconciler's existing expires_at-based release logic is unchanged.
- Board skill text updated to match the 60-minute TTL.

## 2026-12-09 (published-mirror sync) - server.py synced with the live ConfigMap

- The published mirror lagged the live deployment. server.py now matches
  the running ConfigMap (brains-containment/kurisu-todo-code), which is
  authoritative: the stateless HTTP MCP transport (json_response +
  stateless_http - the session-accumulation fix that ended the OOM loop)
  and the 2026-12-07 grant-pool update (three pool nodes; the comment
  block in the file records the reasoning). todo_executor.py and
  slot_reconciler.py are synced with the VM working copy that runs them.
- No behavior change at the tool boundary beyond the 2026-12-02 entry
  below; this entry is the mirror catching up.

## 2026-12-02 (dispatch model fix) - grant answers carry dispatch_model, the exact opencode model string
- Cause: request_slot answers carried the catalog model name (the GGUF identity). The orchestrator composed provider + '/' + catalog name as the subagent model and opencode refused twice ("model is not available") - the registered opencode ID is provider + '/' + the provider's short model key (glimmer-db03/glimmer-30b). The dispatch surface had changed shape under her (the grant began carrying the catalog name with the 2026-11-30 live-model work) while her dispatch habit predated it; the tool boundary refused cleanly and no bad dispatch landed.
- Fix (Muse, at madchaz's direction): todo_models.opencode_model records each llm provider's opencode model key (migration dispatch-model-opencode-key-2026-12-02; seeded glimmer-30b for the three Glimmer providers). request_slot (pool + tenant answers) and fulfill_slot_request now carry dispatch_model, composed server-side; add_model accepts opencode_model (an update omitting it preserves the stored key); list_models surfaces it. The todo skill states the verbatim rule: the subagent model argument is the grant's dispatch_model, never a composed string; null means not dispatch-registered - stop and surface.
- Verified: pod code sha matches source; the composition reads glimmer-dbNN/glimmer-30b for all three nodes from the live catalog; list_models shows the field through the MCP path. End-to-end proof is the next real grant - both pool nodes were committed at deploy time, so no scratch grant was taken from the orchestrator's pool.

## 2026-12-02 (consolidation) - publishing standard consolidated in PUBLISHING.md; security scan enforces it
- The publishing standard now lives in one place: kurisu-harness/PUBLISHING.md (full text); AGENTS.md 6.2b is its binding summary, and both READMEs point to it instead of restating parts. It folds in the standing rule that Secrets publish as inventory only (name, namespace, type, key names).
- Security review (madchaz's direction): full-tree deep audit found no security information - no Secret manifests, no credential literals (every credential in the tree is a reference: env name, placeholder, Secret name + key, or a private-file path), no key material. History note per madchaz's ruling: pre-standard commits contain lab-specific values but no security information; the past is not rewritten, the standard governs the current tree and future pushes.
- Enforcement: toolbox-assemble.sh now ends with a security scan (credential-shaped literals, private-key blocks, Secret manifests, surviving lab values) that fails the run - a publish carrying security information cannot ship through the standard path.

## 2026-12-02 (GitHub-ready pass) - publication sanitization; the GitHub-ready rule; install-procedure site validation
- Hard rule (madchaz, 2026-12-02; AGENTS.md 6.2b): nothing is pushed to GitHub unless it is GitHub ready - no lab-specific information, a changelog entry in the same push, and install instructions current, with the installing agent validating every required site value with its user.
- Sanitization: toolbox-assemble.sh now ends with a placeholder pass over the published tree (lab mail domain -> lab.example; service addresses -> 192.0.2.x documentation addresses keeping the lab's last octet; node hostnames -> node01..node04; the agent account name -> agent). Live files keep the real values; the mirrors no longer carry them. This push re-syncs the whole tree through the pass; opnsense-mcp's site values scrubbed the same way.
- INSTALL.md gains the Site configuration section: the placeholder inventory, with validating the values with the user as an explicit step of the install. The mail-tool section added earlier today is covered by the same inventory.

## 2026-12-02 (later) - seat rename kurisu-programming -> kurisu-dev; heartbeat busy-gate fix; mirror re-sync
- Rename (madchaz's order; applied by Muse, 2026-12-02): the programming seat's name kept gaining a space in the orchestrator's generation ("kurisu- programming", a model token prior) and opencode refused every dispatch. Seat renamed kurisu-dev across opencode config + agent file, MCP entry hindsight-dev, a new empty Hindsight bank kurisu-dev (old bank preserved untouched), todo ALLOWED_AGENTS and the DB validate_metadata_agent trigger, 16 open steps and 15 current template versions; AGENTS.md, orchestrator prompt, todo-tool and hindsight skills reworded. Serve registry verified live after the change (kurisu-dev listed, old name absent; no restart needed).
- Heartbeat: the busy gate counted the heartbeat's own wakes as user_driving (each wake POST refreshes the orchestrator row), throttling wakes to ~1 per 40 min. Deliveries now record epoch-ms to ~/.local/state/kurisu/heartbeat-last-wake; user_driving / session_active require activity newer than wake + 180 s. Verified on a fabricated store (wart reproduced under the old predicate; patched predicate reads idle; a genuine recent turn still reads user_driving) and by a live tick.
- Mirrors re-synced from live via toolbox-assemble.sh (it now copies kurisu-dev.md): the heartbeat mirror had lagged behind the 2026-11-30 pointer change; slot_reconciler, class_crossing_recipe, the todo deployment manifest, the chronoa cronjob and the opencode example (2026-12-01 headerTimeout settings) also caught up.

## 2026-12-02 - Skill fix: token transport rule, stateless fallback, tag-birth shape

### Cause
Kurisu's fresh session could not land the post-compaction refresh record:
todo.append_comment failed repeatedly. Store evidence: the mint call's
return value was discarded (bare call), the next append went out with no
token, then the token was hand-typed as a string literal copied from the
mint output and the server answered "invalid token: invalid signature".
The skill's section 4 described mint and use as two separate steps and
never said how the token travels between them; execute calls share no
state, so read literally the skill leads to print-and-retype of a ~180
character signed string - the same generation limit as the agent-name
corruption the same morning, with worse odds.

### Fix (skills/todo-tool.md only; no server change)
- Section 4 gains the transport rule as step 3: mint and consume in ONE
  execute block, the token held in a variable, never printed, copied or
  retyped; a token that reaches the agent only as text is treated as
  lost and re-minted in the block that uses it. The worked example is
  rewritten in that shape. Proven live the same morning: a machine-
  carried token presented against a different work order returns the
  binding refusal ("worker bound to different work order"), which is
  only reachable after the signature verifies.
- Error decoder gains the "invalid token: invalid signature" entry:
  a transport failure, not a credential failure.
- The raw-HTTP fallback section no longer calls the MCP stateful: the
  server has been stateless (stateless_http, plain JSON responses)
  since the 2026-12-01 session-pile-up fix; no handshake, no sessions.
- add_model tag birth corrected to the server's actual shape: a new
  tag rides in the capabilities list as {"tag", "description"}; the
  skill previously named a tag_descriptions parameter that does not
  exist. The decoder entry now quotes the server's real message.
- cancel_work_order's signature gains expected_revision (the server
  has always accepted it; section 5 already covered it in prose).
- Re-review: the skill's verb table was diffed mechanically against
  the server's registered tools - all 54 match, none missing, none
  phantom; TTLs (worker 4 h, step_owner/validator 60 min) and the
  token-header priority order verified against the source.

## 2026-12-01 (late) - Dispatch loop: next_ready says what remains past the head

### Cause
Kurisu's first post-unpause turn dispatched one worker (db01) and ended
with a summary claiming "free nodes db01/db03 are now occupied by the
audit dispatch" - db03 was free and the next step was dispatchable.
Transcript diagnosis: she reads next_ready's single dispatch head as
the whole dispatch duty (one-shot, not a loop); every next_ready she
saw that turn was embedded in a closure response, all pre-dispatch, and
the summary was written from the stale pre-dispatch free_nodes list.
The subagent tool's own "end your response" boilerplate after a spawn
rewards the same stop. madchaz spotted it from the subagent counter.

### Fix
- Tool: the dispatch head now carries dispatchable_now (items in the
  answer that can start on the current free pool, head included,
  counted by the same node-consumption walk that applies the fill
  claim; tenant items count without consuming), dispatchable_after_head
  (that count minus the head), and next_after_head (the next up-to-3
  startable items, named). server.py 074e106c.
- Rules: AGENTS.md 6.8(2) and the orchestrator prompt's end-of-turn
  rule now state it verbatim: dispatch is a loop, not an item - after
  every dispatch, call todo.next_ready() again and dispatch the new
  head until it returns no dispatch item or no free node it can use;
  a closing report quotes free_nodes and occupancy from the read taken
  after the turn's last dispatch, never from a pre-dispatch read.
  AGENTS.md 65346824; the todo-tool skill's next_ready entry documents
  the new fields. (The skill and prompt mirror copies had also drifted
  behind live - they predate the fill/get-back build; re-synced from
  live in this commit.)

### Verification
A/B on a throwaway clone of the live board (both pool nodes freed in
the clone only): old and new servers return identical output on every
pre-existing field; the new fields read dispatchable_now 2,
dispatchable_after_head 1, next_after_head naming the following step.
Live pod runs 074e106c, 0 restarts; by the time of the check Kurisu had
already dispatched the second worker onto db03 under the pointer.

## 2026-12-02 - OOM fix: stateless MCP transport

Diagnosed the live deployment's `OOMKilled`/exit-137 loop (56 restarts in
23 h at the 1 GiB limit). Postgres and the query path were innocent.

### Cause
`StreamableHTTPServerTransport` / MCP-session accumulation. The TUI board
client (`kurisu-todo-rightpane:src/tui.tsx`) declared `let session = null`
*inside* `mcpCall()`, so each of its two calls per 20 s refresh performed a
fresh `initialize` and never issued `DELETE`. Stateful sessions live until
`session_idle_timeout` (default 1800 s), so the pod held ~27 new sessions a
minute (10 -> 118 in four minutes, monotonic, none released), each with a
`CancelScope`, a `Task`, a memory-object-stream pair and its
`SessionMessage`s. Anon memory climbed ~45 MB/min.

Instrumentation notes, so nobody repeats them: `tracemalloc` showed a flat
Python heap and made the pod OOM faster; the retention is glibc arena growth
around transport scaffolding (`mallinfo2` arena 40 -> 65 MB). A `gc` object
census of `StreamableHTTPServerTransport` is the right instrument, and
`container_memory_working_set_bytes` is unusable for these pods (double
counted, reported 1.6-2.3 GB against a 1 GiB limit) - read
`/sys/fs/cgroup/memory.current` inside the pod instead.

### server.py
- `mcp.run(..., json_response=True, stateless_http=True)`. Stateless mode
  terminates the transport per request, so nothing survives a call and no
  `mcp-session-id` is required or returned.
- `json_response=True` was tried first and did not change the slope; kept
  because it is cheaper than SSE.

### Deployment shape (live, not in these manifests)
- Dependencies are baked into a cluster-local image `kurisu-todo-runtime:1.0`
  (built from `requirements.txt`, `docker build --provenance=false
  --sbom=false`, imported with `ctr -n k8s.io images import` on all four
  nodes) and the container runs `command: ["python", "/app/server.py"]`, so
  python is PID 1 and receives SIGTERM; no `pip install` at start.
- `kurisu-postgres`: `-c shared_buffers=256MB -c max_connections=50` and a
  1 GiB memory limit. RSS 66 MB, 12 MB database.
- Verified after the fix: with the same 34-51 `POST /mcp` per 30 s, pod anon
  memory held at 130-135 MB for the whole observation window, restart count 0.

## 2026-12-01 - L5 fill + get-back; AGENTS.md history split

Built by Muse at madchaz's direct instruction while Kurisu worked, dry-
tested on database clones, then installed live (backups
*.bak-20261201-fillgetback beside every replaced file).

### server.py (build sha256 3dee307d...; 001cfbc7... with the 2026-12-02 transport line)
- Fill grants: `todo_slot_grants.grant_class` (`firm` | `fill`). In Heating,
  L5 work dispatches under fill grants on pool nodes the ready queue does
  not claim; fill batches of model-switch steps gate on summed chunk
  minutes against the `fill_switch_threshold_minutes` setting (default 60).
  L5 steps require `max_duration_minutes` (create_step, template step_dag
  and switch_step copies carry it).
- Get-back slot requests: `todo_slot_requests`. When every candidate node
  is blocked by fill grants or an in-progress model switch, request_slot
  queues a slot request instead of returning a bare refusal; the slot
  reconciler fulfills it when a node frees (the fulfilled grant is FIRM)
  and pokes the orchestrator session through the heartbeat's POST path.
  An expired unbound grant re-queues - a request is never dropped.
- bind_slot supersede: a grant whose registered session has finished (its
  last release reason starts with "session finished") may be bound to the
  live successor session, stamped and commented ("bind supersede"). Every
  other session mismatch still refuses.
- Cancel guard: cancel_work_order / cancel_element refuse while a grant is
  BOUND to the work order (force overrides, on record); held grants are
  released by the cancel, and queued slot requests are cancelled with
  their order.
- Default stack: at a Heating-to-Economy transition, next_ready reports
  `default_stack_owed` - pool nodes whose live model differs from the
  default stack, compared by model, not provider id. next_ready also
  gained the additive `slot_requests` key.
- Verification before install: battery_v5_fill 37/37 on a clone;
  battery_v4 identical old-vs-new (57/66, the 9 failures a pre-existing
  battery-vs-clone artifact, proven by control run); reconciler drill 4/4
  including a dry-poke. The live migration added `todo_slot_requests` and
  `grant_class` with all 543 work orders intact.

### Harness surfaces
- AGENTS.md (sha256 dfd77926...): the preamble landing-note stack moved
  verbatim to `behaviors/AGENTS-history.md` at madchaz's direction - the
  rules file carries current rules only; section 1 onward is
  byte-identical. The orchestrator prompt's header no longer cites an
  AGENTS.md sha.
- kurisu-mail (live, not mirrored in this repo): the same stateless fix,
  `mcp.run(..., stateless_http=True)`. Its ConfigMap had drifted ahead of
  its VM source (an extra `mail.mark_read` tool); the edit was based on
  the live content, and source and ConfigMap are byte-identical again
  (sha256 8d7af45b...). Verified at the protocol level: initialize returns
  no `mcp-session-id`, tools/list answers with no session header.

## 2026-11-30 (late evening) - hard mechanical hold

Directed by madchaz the same night, after the bake-off's arm-1 download
work order was observed standing as next_ready's dispatch head: the
program's pause lived only in instructions, and the tool kept offering
the work. She followed her instructions; the tool grew the missing
mechanism instead (madchaz: a hard mechanical rule in the tool, not
soft behavior).

### server.py (sha256 a613e6e0...)
- todo.set_hold(reason, task_id | project_id) / todo.clear_hold -
  orchestrator class, madchaz's word, recorded with who/when. The hold
  lives in the target's metadata; a task is held by its own hold or by
  inheriting its project's.
- Enforcement: _next_ready partitions held work into its held list with
  the hold reason (work orders, steps, and the L1 pre-scan alike);
  create_work_order, request_slot and start_work_order refuse held
  work (the two dispatch verbs record a task_held guard denial).
  Closures are never blocked - held work can always be accepted,
  validated, or cancelled. board_view task nodes carry the hold and
  its scope.
- Applied the same night: all nine tasks of model-test-program-
  2026-11-30 (seven arms + the bake-off parent) held with the reason
  "bake-off paused by madchaz 2026-11-30 - no downloads, switches, or
  dispatches until he reopens the program". Verified live: the five
  download orders moved from dispatch head to the held list, the
  dispatch head became the grant-safety-fix step, and the arm-7
  acceptance stayed in closures_owed. Drill: 15/15 on a scratch
  project; the Phase 4 / 4b / 5 suites re-ran green (14/14, L1 fix,
  4/4).

## 2026-11-30 (evening) - tooling update: catalog, requirements, levels, cluster mode, db04 tenancy

Directed by madchaz (design rulings in-session, 2026-11-30) and executed
by Muse while the orchestrator was stopped for the surgery: her Hindsight
judgment operations moved to db04 (separate change, recorded in the
manifests), and the todo tool grew the four mechanisms below. Every phase
was drill-tested against the live store before the next began
(15 catalog checks, 12 requirement/placement checks, 14 level/mode
checks, 4 pool checks). The orchestrator's AGENTS.md tenancy rules and
the Chronoa template follow through her behavior-change workflow after
her return; this entry is the tool side only.

### server.py (sha256 6ebd28c1...)
- Model catalog (migration model-catalog-2026-11-30): todo_models
  generalizes the provider registry to any model kind (kind is an open
  string); each model carries capabilities (tags), a use note, and a
  serving record. todo_capability_tags is the reference table: a tag is
  born only inside add_model with its long description in the same act,
  is valid only while a model carries it, and on last detach becomes
  retired - description preserved, short text reserved forever.
  todo_slot_providers is now a VIEW over the catalog. New verbs:
  list_capabilities; add_model / remove_model extended accordingly.
- Per-step model_requirement + placement (step metadata, snapshotted
  at instantiation): a small grammar (any | provider: | model: |
  family: | kind: | capability: | use: | not_provider: | not_family:),
  validated at template registration and create_step. request_slot
  reads both FROM THE BOARD: grant candidates are filtered by the
  requirement; tenant:<node> steps are answered grant-free after the
  tenant node's live model is checked, and start_work_order exempts
  them from the bound-grant rule. _next_ready partitions ready work
  into dispatchable vs held - every held item named WITH its reason.
- Five priority levels, computed at read time (never stored): declared
  level (task metadata, else template default, else L3); a due window
  promotes to L2 (L1 exempt); aging promotes one level past per-level
  thresholds (L4: 7d, L3: 3d); dependency inheritance drops a task's
  effective level to its most urgent live waiter. next_ready orders
  dispatchable work by effective level, then FIFO; L1 never enters
  the dispatch bucket (surfaced as level1_orchestrator); board_view
  task nodes carry level / level_base / level_why.
- Cluster mode as a tool verb (migration cluster-mode-2026-11-30):
  todo_settings holds heating | economy, set by todo.set_cluster_mode
  on madchaz's word, read by todo.get_cluster_mode and named in every
  next_ready answer. The mode gate reads the BASE level: L5 background
  work is held in Economy, and neither aging nor inheritance lifts it.
  Template defaults assigned on the latest versions: programming-build
  and peers L3; board-hygiene and research-curation L4.
- Grant pool is db01/db03 only: SLOT_NODES drops db04, which is now a
  tenant node (orchestrator seat, Hindsight judgment ops, Chronoa),
  Glimmer-pinned; switch_model refuses db04 structurally (landed with
  the catalog). add_model still accepts any real node for kind=llm -
  catalog registration records existence; pool membership is separate.
- model-switch template v3: premise (f) is computed from the catalog
  against the program's board-declared requirement; db04's exclusion
  is written as the structural tenant rule; the per-family build
  flavors are retired in favor of the single pinned lab build
  (llama.cpp db503b8, pinned by digest + PVC binary + LD_LIBRARY_PATH
  in the stored manifests the same evening).

### skills/todo-tool.md
- Verb table and sections 5-7 updated for the catalog, requirements
  and placement, levels and the cluster mode, the two-node pool, and
  the new error shapes.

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
