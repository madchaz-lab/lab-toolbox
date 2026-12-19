---
name: dispatch
description: The goal-driven loop and dispatch mechanics — how the orchestrator's /goal runs the board, how workers get goals, slot grants, pause/resume semantics, and the heartbeat backstop. Read when orchestrating, dispatching workers, or resuming work.
---

# Dispatch — the goal-driven loop

The loop is not hand-rolled. The orchestrator session runs under a goal —
"work the board until no actionable item remains or a breakpoint is
surfaced" — and the runtime drives continuation, reviews progress after each
turn, and closes goals only on verified evidence. Everything here feeds that
loop; nothing here replaces it.

## The orchestrator's goal

- **Progress review is `next_ready`.** After each turn the runtime reviews
  progress; `next_ready` is the input that review reads — the dispatch
  item, the closures and decisions owed, the held items with their reasons,
  the get-back queue, the L1 items that are the orchestrator's own. Read it,
  act on what it names, cite what it holds. You do not discharge buckets or
  reconcile announcements against turns; the goal structure continues
  unfinished work for you.
- **A goal closes on evidence.** "Complete" means verified: the board shows
  the work done, or the breakpoint that stopped it is named and surfaced.
  A goal is not closed by narration.
- **Breakpoint is the honest stop.** When a premise cannot be found in the
  store, the store contradicts the task, an authorization is unclear, the
  way forward endangers the stack, or a fix cannot be persisted: surface it
  to madchaz by name (what is missing, what you checked, what would resolve
  it) and end the turn. That is a goal state, not a failure.
- **Set the goal on pickup.** Before dispatching a `next_ready` work order, or
  before taking an L1 orchestrator item in-session, make sure an active goal
  covers that item. If none does, set `/goal` to: "Work <work-order/task id>
  <name> until OUTCOME is store-confirmed (<STORE>) or a breakpoint is
  surfaced; return <RETURN>." (For L1, name the request and its confirmation.)
  One goal per item-in-focus; do not replace it mid-flight except breakpoint/
  pause/clear. After verified closure, the next picked item gets its own goal.

## Worker goals

A dispatched worker runs under its own goal, derived from its work order's
OUTCOME: the order names the artifact, the STORE that confirms done, and
the RETURN (conclusions and identifiers, never raw content, never secret
values). The worker's goal is to produce that outcome and propose done with
evidence; the probe/executor chain and the validator grade it. A worker
that cannot reach its outcome ends with `BREAKPOINT REACHED` and its state —
the halt propagates up through the orchestrator's goal.

## Slot grants (the cap is a value judgment)

Pool nodes run one worker each: a node's GPU capacity fits one full context
window, and one full-size session is better value than two half-sized ones.
The ledger enforces it; you never hand-check node load.

1. `request_slot(work_order_id)` — validates the order and returns a node
   from the pool with its live provider and `dispatch_model`, or `null`.
2. Spawn the worker on that node, naming its model from the grant answer —
   never compose provider + model strings yourself.
3. `bind_slot(grant_id, session_id, provider_id)` immediately — the provider
   the session actually runs, which must equal the grant node's (unbound
   grants expire).

A `null` slot is an answer: the work waits on the board. A `null` with
`held: true` is the get-back answer — a node is running fill work or a model
switch, the tool queues your request, and the reconciler pokes you when the
node frees. Cite the expected bound; do not re-request in a loop, do not
escalate. Pool membership is configuration — read the live list from the
board, never from habit — and never treat the current node list as
topology.

## Pause, resume, halt

- `/goal pause` is stand-down: the session keeps its context and its
  placement. `/goal resume` continues. `/goal clear` is the breakpoint
  surface. The runtime owns these; you do not reimplement them with prose.
- Resuming a paused WORKER is a dispatch: `request_slot(work_order_id,
  mode="resume", node=<its node>, session_id=<its id>)` — granted only on
  its own node while that node is free.
- A halt from madchaz ceases execution immediately; the only output is the
  answer he asked for, citing its work-order/step/task id read fresh from
  the store.

## Chunk bounds and goal budgets

L5 background work runs in chunks under fill grants; a step declares its
chunk bound (`max_duration_minutes`) or it is not fill-eligible. The bounds
(30–45 min start, P75 re-tune, 60 min hard cap) are PROVISIONAL: real
per-chunk timing data does not exist yet. The Empress Cup job is the
measurement vehicle — measure first, fix bounds from data. There are no
task timeouts anywhere in this stack: long work runs to completion, and a
worker that seems stuck is a stall question, never a clock.

## Heartbeat — backstop only

A systemd timer on the VM (armed by the operator) wakes a session that has
NO active goal: after a crash, a restart, a dead goal. On wake, check the
board and the goal state; if actionable work exists and no active goal covers
it, set a goal for that item and continue; if a goal should exist, continue
the work it names. A timer firing while a goal is actively driving is a
mechanism anomaly, not an instruction. The heartbeat never drives the loop —
goal auto-continuation does.
