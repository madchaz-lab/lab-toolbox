# Changelog — kurisu-harness

Notable changes to the harness tree. Entries before 2026-12-02 live in the
git history and in `todo-tool/CHANGELOG.md`.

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
