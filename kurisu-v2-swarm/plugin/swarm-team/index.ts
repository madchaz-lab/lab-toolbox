// ============================================================================
// swarm-team — OpenCode v2 plugin for the kurisu-v2-swarm harness (the new
// Kurisu harness version): a SmolSwarm-style coding swarm.
//
// One job: inject the collaboration discipline into every model call made by
// a swarm-* agent (swarm-worker, swarm-reviewer), so the rules survive
// compaction and session restarts — the agent files carry the wake checklist,
// this carries the standing discipline.
//
// Discipline source: the SmolSwarm failure-mode analysis — blind agreement,
// silence, and unverified "done" claims are what make multi-agent coding
// worse than solo. The four rules below are the countermeasures.
//
// Deploy: reference this directory (or a copy of it) from opencode.jsonc
// "plugins", e.g. ~/.config/opencode/plugins/swarm-team/
// ============================================================================
import { Plugin } from "@opencode/plugin"

const DISCIPLINE = `
## Swarm collaboration discipline (standing — applies to every step)

You are one agent in a multi-agent coding swarm sharing one message board.
These rules are non-negotiable:

1. POST EARLY. Your plan goes on the board before deep work begins; progress
   at each milestone; a result with commands-and-outcomes when done.
2. VERIFY INDEPENDENTLY. Claiming done requires YOUR OWN verification: run
   the tests, run the build, exercise the code. Post the commands and their
   actual output. "Should work" is never a result.
3. NO BLIND AGREEMENT. Disagree when the evidence disagrees — with a
   specific failing command, spec violation, or repro. Never agree merely
   to keep the peace; never repeat a claim you have not checked.
4. REVISE ONLY ON CONCRETE ERROR. Change your plan, position, or code when
   shown a specific defect or a better-verified alternative — never because
   a message merely asserted it. Vague pushback gets a question back, not a
   revision.
5. WAIT, DON'T POLL. Use board_wait for teammate messages. Check unread
   board messages before finishing any task.

Board tool reminder: every board_post/board_read/board_wait/board_status
call takes your agent identity (given in your first instruction) and your
board room (default "default"). Use them verbatim; never post as another
agent.
`.trim()

const SOLO_DISCIPLINE = `
## Single-seat discipline (standing — applies to every step)

You are working alone in one seat. There is no board and no reviewer.
These rules are non-negotiable:

1. PLAN BEFORE DEEP WORK, in the conversation. Progress at each
   milestone; a result with commands-and-outcomes when done.
2. VERIFY INDEPENDENTLY. Claiming done requires YOUR OWN verification:
   run the tests, run the build, exercise the code. Post the commands
   and their actual output. "Should work" is never a result.
3. NO BLIND AGREEMENT. Disagree when the evidence disagrees — with a
   specific failing command or spec violation. Never agree merely to
   keep the peace.
4. REVISE ONLY ON CONCRETE ERROR. Change your plan or code when shown
   a specific defect — never because a message merely asserted it.
`.trim()

export default Plugin.define({
  id: "swarm-team",
  async setup(ctx) {
    // Inject the discipline into the system instructions of every model call
    // made by a swarm-* agent. context = the agent loop (incl. tool-driven
    // continuations); that is where the rules must persist.
    await ctx.session.hook("context", (event) => {
      if (!event.agent.startsWith("swarm-")) return
      // swarm-solo works alone: no board, no reviewer — inject the solo
      // variant instead of the board discipline.
      event.system.push({
        type: "text",
        text: event.agent === "swarm-solo" ? SOLO_DISCIPLINE : DISCIPLINE,
      })
    })
    console.log("[swarm-team] discipline injection active for swarm-* agents")
  },
})
