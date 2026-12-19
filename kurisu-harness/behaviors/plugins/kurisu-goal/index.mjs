import { Plugin } from "@opencode/plugin"
import { Database } from "bun:sqlite"
import { randomUUID } from "crypto"
import os from "os"
import path from "path"

const DB = path.join(os.homedir(), ".local/share/opencode/opencode.db")
const PLUGIN_ID = "opencode.goal"

function keyFor(sessionID) {
  let hex = ""
  for (const ch of PLUGIN_ID) hex += ch.charCodeAt(0).toString(16).padStart(4, "0")
  return `plugin:${hex}:session:${sessionID}`
}

function readGoal(sessionID) {
  const db = new Database(DB, { readonly: true })
  try {
    const row = db.query("SELECT value FROM kv WHERE key = ?").get(keyFor(sessionID))
    if (!row) return null
    const v = row.value
    return typeof v === "string" ? JSON.parse(v) : JSON.parse(Buffer.from(v).toString("utf8"))
  } finally { db.close() }
}

function writeGoal(sessionID, goal) {
  const db = new Database(DB)
  try {
    const k = keyFor(sessionID)
    if (goal === null) {
      db.query("DELETE FROM kv WHERE key = ?").run(k)
    } else {
      const v = JSON.stringify(goal)
      const ts = now()
      const exists = db.query("SELECT 1 FROM kv WHERE key = ?").get(k)
      if (exists) db.query("UPDATE kv SET value = ?, time_updated = ? WHERE key = ?").run(v, ts, k)
      else db.query("INSERT INTO kv (key, value, time_created, time_updated) VALUES (?, ?, ?, ?)").run(k, v, ts, ts)
    }
  } finally { db.close() }
}

function now() { return Date.now() }
function baseGoal(objective, existing, maxRounds) {
  const keep = existing && existing.status === "active" && existing.objective === objective
  return {
    id: existing?.id || randomUUID(),
    objective,
    status: "active",
    rounds: keep ? (existing.rounds ?? 0) : 0,
    maxRounds: Number(maxRounds ?? existing?.maxRounds ?? 50),
    boot: existing?.boot || "external",
    updatedAt: now(),
  }
}
function sid(ctx) { return ctx?.sessionID || process.env.OPENCODE_SESSION_ID }

export default Plugin.define({
  id: "kurisu.goal",
  async setup(ctx) {
    await ctx.tool.transform((editor) => {
      editor.add({
        name: "goal_set",
        description: "Set/replace the active /goal for this session (persists the opencode.goal record). Use when starting a new actionable todo item (id + OUTCOME/STORE).",
        input: {
          type: "object",
          properties: {
            objective: { type: "string", description: "Goal objective naming board item id+name and OUTCOME/STORE" },
            maxRounds: { type: "number" },
          },
          required: ["objective"],
        },
        async execute(input, toolCtx) {
          const sessionID = sid(toolCtx)
          if (!sessionID) throw new Error("sessionID unavailable")
          const objective = String(input?.objective || "").trim()
          if (!objective) throw new Error("objective required")
          const existing = readGoal(sessionID)
          const goal = baseGoal(objective, existing, input?.maxRounds)
          writeGoal(sessionID, goal)
          return { content: JSON.stringify({ ok: true, sessionID, goal }), metadata: { ok: true, sessionID } }
        },
      })

      editor.add({
        name: "goal_get",
        description: "Read the current /goal record for this session.",
        input: { type: "object", properties: {} },
        async execute(_input, toolCtx) {
          const sessionID = sid(toolCtx)
          if (!sessionID) throw new Error("sessionID unavailable")
          const goal = readGoal(sessionID)
          return { content: JSON.stringify({ ok: true, sessionID, goal }), metadata: { ok: true, hasGoal: !!goal } }
        },
      })

      editor.add({
        name: "goal_clear",
        description: "Clear the /goal for this session (only at breakpoint/when no goal should exist).",
        input: { type: "object", properties: {} },
        async execute(_input, toolCtx) {
          const sessionID = sid(toolCtx)
          if (!sessionID) throw new Error("sessionID unavailable")
          const existing = readGoal(sessionID)
          writeGoal(sessionID, null)
          return { content: JSON.stringify({ ok: true, sessionID, cleared: !!existing }), metadata: { ok: true, cleared: !!existing } }
        },
      })
    })
  },
})
