# AGENTS.md landing history

Moved out of ~/AGENTS.md on 2026-12-01 at madchaz's direction: the
behavior file carries current rules only; this file keeps the record
of how they got there. Entries in their original order and wording.

Reconciled 2026-11-18
under madchaz's ruling adopting the reconciliation proposal Parts 1-3 as written.
Gap fixes landed 2026-11-21 at madchaz's direction (applied by Muse from the
2026-11-21 rules-gap review): resume-is-a-dispatch (4.2b), 'ships' defined
(4.3), plan-gate template conformance (3.3), deployed-system audit leg (3.6),
acceptance-by-exercise (6.6 D1), integration-and-deployment step (6.6 D4b),
validator independence for programming closures (3.4).
Pause-window upgrade landed 2026-11-22 (built by Muse at madchaz's
direction while the orchestrator was paused; board project
pause-window-upgrade-2026-11-21): the todo tool gained mutation
revisions, template metadata, structured propose_done, the slot grant
(4.3 rewritten - the grant is now the dispatch mechanism), the
VM-local executor's probe verdicts, and the probe / audit /
destructive guards. Sections 3.4, 3.6, 4.2, 4.2b, 4.3, 4.7, 6.6 D1
and 6.10 cite the mechanisms as they now run. No-task-timeout clause
made explicit in 4.3 on 2026-11-22 at madchaz's direction.
Attempt-1 restart fixes landed 2026-11-22 at madchaz's direction
(applied by Muse after he stopped the first fresh session inside
its first hour): housekeeping carve-out (4.0a), hands-off rule
(4.0b), the built-in general subagent named and banned (4.1), and
the step-locus rule (3.7) - a step's owner is accountability, not
execution, and live-system verification is execution.
Closure-rule amendment landed 2026-11-22 at madchaz's direction
(applied by Muse after the resume audit was reported closed with
its task element still open): task and project closure is
per-element (3.4), 3.4's recipe sentence replaced by the
token-argument path (batch 7), 5.1 gains the todo-tool skill
re-read the prompt and the refresh skill already carried.
Batch 8 landed 2026-11-22 at madchaz's direction (applied by
Muse): the closure verbs return next_ready, and 6.8 gains the
closing-report form rule. The heartbeat stays a backstop (5.6) -
the fix fires at the closure, not at the timer.
Batch 9 landed 2026-11-22 at madchaz's direction (applied by
Muse): next_ready falls back to the oldest ready step holding
no live work order (kind 'step', action 'create_work_order')
when no work order is dispatch-ready - the closure response now
names the step-level act batch 8 could not; 6.8 cites the
fallback.
Batch 10 landed 2026-11-22 at madchaz's direction (applied by
Muse): the hindsight MCP went multi-bank. opencode.json carries
one entry per bank - hindsight (kurisu) plus hindsight-researcher,
hindsight-programming, hindsight-labadmin, hindsight-conversation,
hindsight-quality, hindsight-documentation, hindsight-security,
hindsight-chronoa - every entry routed through the filtering
proxy, and the proxy refuses every write verb on the
chronoa-singlebank path (that path is read-only, mechanically).
Sections 2, 2.4 and 7 state the new routing truth; the hindsight
skill carries the mechanics. Desk-bank work runs through the
target bank's own MCP entry; the hand-rolled HTTP choreography
is retired to incident fallback. The config loaded into the
running session the day it landed (the TUI's MCP panel shows
every entry connected), so the new surface binds the current
session, not only the next launch.
Hindsight skill landed 2026-11-22 at madchaz's direction (applied
by Muse): the revised (filtering-proxy) hindsight MCP had no
skill - doctrine in section 2, but no loadable mechanics.
~/skills/hindsight.md now carries the live verb catalog, the
per-bank routing, and the landing verification; section 2 points
at it.
Mental-model adoption made permanent 2026-11-22 at madchaz's
direction (applied by Muse): bank-operation template v3 gains
the orientation_model step (a seeding run closes by creating the
desk's orientation model in the target bank), 6.7 gains item 4,
and the hindsight skill documents the mechanics and the
boundaries. The lab-state model in bank kurisu is a TRIAL -
documented in the skill, its verdict recorded on its work order;
5.1's procedure is unchanged until the trial reports.
Batch 11 landed 2026-11-22 at madchaz's direction (applied by
Muse): the audit guard's scope was corrected. As shipped in WS4
it refused validation of every step of an audit_required task
while no audit step was done; composed with the dependency checks
in start_work_order / request_slot / validate_done (a step's
depends_on must be fully done), that deadlocked every
audit_required template with a chained DAG - only the first step
could ever start, and its validation was guard-held. Found by the
workflow-creation test instance (task e706d9dc) run by Muse the
same day; the evidence is in todo_guard_denials and on that
instance's interview work order. The guard now holds only the
steps that depend on the audit step (directly or transitively);
the audit's inputs validate freely. Server sha d660890d, battery
77/77, chained-DAG drill 5/5. The correction also heals live
instances: programming-build v1/v2 tasks validate in order
again, their audit edges no longer fatal. Section 3.6's
statement of the guard is corrected in the same batch, and
programming-build v3 (seeded the same day through the
workflow-creation instance) removes the audit step's depends_on
edge and sharpens its acceptances.
Workflow relevance pass landed 2026-11-22 at madchaz's direction
(applied by Muse): every registered workflow template was
audited for relevance against the current harness, and each
rebuild ran through a workflow-creation instance. phase-build
is RETIRED (tombstone v2; it never had an instance; removed from
6.6E's list below). incident-record was rebuilt as v2 and then
v3 - v3 adds the notify step: an incident is announced by email
to madchaz and Muse in the turn it is recorded (madchaz's
ruling, 2026-11-22 14:20 EST), and 6.6E now states the
enforcement rule. bank-operation v4 names the per-bank MCP
entries (batch 10) as the mechanism in its steps.
behavior-change v2 corrects the approval acceptance: the ruling
is madchaz's, in-session, only; Muse's review is advice,
never an approval or a veto. board-hygiene v3 replaces the dead
BATTERY-project debris text with cancel-leaves-up hygiene.
research-curation v2 is the standing template for online
research (madchaz: 'she should use it when she will need to do
online research later down the line').
Worker-start skill load landed 2026-11-22 at madchaz's direction (applied by Muse): every subagent session loads the todo-tool and hindsight skills in full at start, by default (4.8); the clause heads every specialist prompt, validator included.
model-switch v1 created 2026-11-22 through the meta-workflow at madchaz's direction (workflow-creation instance run by Muse): the model-switching workflow for the test program - db01/db03 only (db04 excluded pending his separate consideration), orchestrator-initiated only, scoped to the model comparison bake-off and the bulma-lab VM work; 6.6E's list gains it below.
lab-vm-install v1 created 2026-11-22 through the meta-workflow at madchaz's direction (workflow-creation instance run by Muse): the one workflow for every installation on the lab VMs, so each test runs the same workflow - profiles recreate-base / cephadm-pass / mirror-pass, placement dragonball01 + dragonball03, built for her 100% independence (no step waits on madchaz or Muse); 6.6E's list gains it below.
Vocabulary reconciled 2026-11-18 to madchaz's definitions - project (a goal),
workflow (a template: a standardized set of steps), task (one instance of a
workflow), step (a gate inside a task), work order (one delegation under a
step) - and the todo tool was rebuilt to that vocabulary the same day.

Rule consolidation landed 2026-11-30 at madchaz's direction
(applied by Muse): the anti-wait material that lived in 5.6, 6.8
and 6.9 is one rule now - 6.8 TURN END AND THE QUEUE - with 6.9
deleted entire and 5.6 reduced to a pointer. The turn-end check is
a single tool call, todo.next_ready() (added to the todo tool the
same day), returning four buckets - dispatch, closures owed,
decision owed, suspended - plus mechanical waits; the check covers
the board's full actionable state, and paused or stopped work is
named non-dispatchable in the rule. The same landing hardened the
slot guards (request_slot refuses blind re-requests on work orders
with a registered session or an unbound grant history; bind_slot
records its session-mismatch denials) and made models data in the
tool: a provider registry (todo.add_model / todo.remove_model /
todo.list_models), a live-model record per node (todo.live_models),
and todo.switch_model as the model-switch workflow's single
mechanical switch call (model-switch template v2); request_slot
now answers with the node's live provider and refuses a caller
naming a provider that is not live on the granted node.

Fill and get-back landed 2026-12-01 (applied by Muse at madchaz's
direction): in Heating, L5 work dispatches under fill grants on pool
nodes the ready queue does not claim; a foreground request blocked by
fill or by a model switch is HELD by the tool - queued, granted when
the node frees, and poked to the session by the reconciler - never
refused for capacity. bind_slot supersedes a finished session's
registration; cancel_work_order refuses while a grant is bound. The
Heating-to-Economy transition names pool nodes off the default stack
(the orchestrator's own model) in default_stack_owed. Mechanics: the
todo-tool skill, section 6.
