# Changelog — kurisu-harness

Notable changes to the harness tree. Entries before 2026-12-02 live in the
git history and in `todo-tool/CHANGELOG.md`.

## 2026-12-19 — goal-on-pickup + self-set plugin

- **Doctrine (goal on pickup):** `behaviors/AGENTS.md` (the loop §1),
  `behaviors/skills/dispatch.md`, and `behaviors/agents/orchestrator.md` now
  state that the orchestrator sets a `/goal` when it picks up a new
  actionable todo item (work order to dispatch, or an L1 in-session item)
  when no active goal covers it. The goal objective names the board item and
  its OUTCOME/STORE; one goal per item-in-focus (no mid-item churn); it
  completes on verified evidence or pauses/clears only at a breakpoint. The
  heartbeat wake is clarified to set a goal for actionable work when none
  covers it.
- **Kurisu goal companion plugin** (`behaviors/plugins/kurisu-goal/`): a
  small opencode plugin exposing `goal_set` / `goal_get` / `goal_clear` so
  the orchestrator can self-set the goal mechanically. It persists the same
  `opencode.goal` KV record the runtime and the heartbeat read
  (`plugin:<utf16be("opencode.goal")>:session:<id>` in the opencode DB,
  including `time_created`/`time_updated`). Rationale: opencode v2.6.4's
  built-in `opencode.goal` RPC exposes `get`/`changed` only (no set/clear
  endpoint), so the plugin is the supported self-set mechanism until/unless
  the runtime RPC grows set/clear. `opencode.example.jsonc` and `INSTALL.md`
  document installation.
- **Doc hygiene in this pass:** removed a hard-coded lab mail address and a
  hard-coded node list from the published AGENTS/dispatch skill text in favor
  of the existing placeholders / "read the live list from the board" wording.

## 2026-12-09 — v2 cutover published

The v2 harness went live on the agent VM (opencode v2) on 2026-12-09 and
this tree is updated to match. The redesign re-based the harness on the
opencode v2 runtime and the lab's local strata model fleet; the governing
principle is enablement, not confinement — rules became powers, safety
became ambient machinery the agent never carries in its head.

- **behaviors/**: v2 doctrine (`AGENTS.md`, 278 lines of doctrine +
  capabilities, replacing the 639-line rulebook), 9 agent files with
  per-seat model pins and permission frontmatter (orchestrator + 7
  specialist seats + validator), 4 native skills (board, memory, dispatch,
  cluster-ops — flat templates; install converts to `<name>/SKILL.md`),
  and `opencode.example.jsonc` (v2 JSONC config: providers, MCP entries,
  policies, permissions, compaction tuned for the 262k window).
- **Safety enforcement moved from sidecar to runtime**: the hindsight
  filtering proxy is replaced by opencode policy/permission denies — binary
  `tool.use` denies on the destructive memory trio, per-seat `mcp.use`
  scopes, mechanical `subagent` denies. `hindsight-filtering-proxy/` is
  deleted from this tree. (The VM kept running the proxy until its
  executor's MCP endpoint list was updated; retirement is a follow-up.)
- **Memory**: one main bank + Chronoa's read-only bank; tags replace bank
  boundaries; everyone retains.
- **Loop engine**: the runtime's `/goal` (auto-continuation, progress
  review, evidence-gated completion) replaces the hand-rolled dispatch
  loop; the heartbeat is demoted to a crash/restart backstop and ships
  disabled.
- **todo-tool**: published mirror synced with the live deployment —
  stateless MCP transport (the session-accumulation fix), the
  dispatch_model verbatim rule, and the current grant pool. See
  `todo-tool/CHANGELOG.md`.
- **Docs**: README and INSTALL rewritten for v2; the site-configuration
  placeholder table refreshed for the v2 config shape (per-node LLM
  endpoints, hindsight bank paths, the dispatch_model catalog rule).
