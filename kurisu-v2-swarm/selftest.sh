#!/usr/bin/env bash
# ============================================================================
# selftest.sh — verify the kurisu-v2-swarm install without touching the model
# seats: board MCP round-trip on a temp DB, generated-config sanity, runner
# syntax, agent/plugin presence. Exits non-zero on any failure.
# ============================================================================
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SWARM_HOME="${SWARM_HOME:-$REPO_DIR}"
VENV="$SWARM_HOME/venv"
FAIL=0

ok()   { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; FAIL=1; }
say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }

# --- 1. board MCP round-trip (temp DB) ----------------------------------------
say "board MCP round-trip"
if [[ ! -x "$VENV/bin/python" ]]; then
  bad "venv python missing at $VENV/bin/python (run setup.sh first)"
else
  TMPDB="$(mktemp /tmp/swarm-selftest-XXXXXX.sqlite3)"
  if SWARM_BOARD_DB="$TMPDB" "$VENV/bin/python" - "$REPO_DIR/board-mcp/server.py" <<'PYEOF'
import importlib.util, sys, tempfile, os
spec = importlib.util.spec_from_file_location("board_server", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# post → read → wait → status
r = mod.board_post("worker-1", "plan: build it", kind="plan")
assert r.get("posted"), f"board_post failed: {r}"
mid = r["posted"]
r = mod.board_post("worker-2", "question: which dir?", kind="question", mentions=["worker-1"], reply_to=mid)
assert r.get("posted"), f"second board_post failed: {r}"
r = mod.board_read("worker-1", unread=True)
assert r["count"] == 2, f"expected 2 unread for worker-1, got {r['count']}"
assert r["messages"][0]["agent"] == "worker-1"
r = mod.board_read("worker-1", unread=True)
assert r["count"] == 0, "read state did not advance (unread messages re-served)"
# peek must not move the read cursor: post, peek twice, message still unread
r = mod.board_post("worker-1", "note: ping", kind="note")
mid3 = r["posted"]
r = mod.board_read("worker-1", unread=True, peek=True)
assert r["count"] == 1 and r["messages"][0]["id"] == mid3, f"peek returned wrong set: {r}"
r = mod.board_read("worker-1", unread=True, peek=True)
assert r["count"] == 1, "peek changed read state"
# worker-2 has read nothing: the three messages above are its unread backlog
r = mod.board_wait("worker-2", timeout_s=3, poll_s=0.5)
assert r["count"] == 3 and not r["timed_out"], f"board_wait backlog wrong: {r}"
r = mod.board_wait("worker-2", timeout_s=2, poll_s=0.5)
assert r["count"] == 0 and r["timed_out"], f"board_wait with no new messages: {r}"
mod.board_post("worker-1", "result: verified", kind="result")
r = mod.board_status()
assert r["total_messages"] == 4, f"board_status totals wrong: {r}"
# unread=False / since_id paths (regression: _fetch used to crash here)
r = mod.board_read("worker-1", unread=False)
assert r["count"] == 4, f"unread=False should return all 4 default-board messages, got {r['count']}"
r = mod.board_read("worker-1", unread=False, since_id=mid3)
assert r["count"] == 1 and r["messages"][0]["kind"] == "result", f"since_id read wrong: {r}"
# kind validation
r = mod.board_post("worker-1", "x", kind="bogus")
assert "error" in r, "invalid kind accepted"
# empty body rejected
r = mod.board_post("worker-1", "   ")
assert "error" in r, "empty body accepted"

# --- rooms: independent streams + independent read cursors ---
assert mod.board_post("worker-1", "room-a plan", kind="plan", board="room-a").get("posted")
assert mod.board_post("worker-2", "room-b plan", kind="plan", board="room-b").get("posted")
r = mod.board_read("worker-1", unread=True, board="room-a")
assert r["count"] == 1 and r["messages"][0]["body"] == "room-a plan", f"room-a read: {r}"
# reading room-a must not consume room-b
r = mod.board_read("worker-1", unread=True, board="room-b")
assert r["count"] == 1 and r["messages"][0]["body"] == "room-b plan", f"room-b read: {r}"
r = mod.board_read("worker-1", unread=True, board="room-a")
assert r["count"] == 0, "room-a cursor advanced by room-b read"
r = mod.board_status(board="room-a")
assert r["board"] == "room-a" and r["total_messages"] == 1, f"room-a status: {r}"
r = mod.board_status(board="room-b")
assert r["board"] == "room-b" and r["total_messages"] == 1, f"room-b status: {r}"
# default board unaffected by room traffic
r = mod.board_status()
assert r["board"] == "default" and r["total_messages"] == 4, f"default status: {r}"
# wait is room-scoped: nothing new in room-a, new message lands in room-b
r = mod.board_wait("worker-1", timeout_s=2, poll_s=0.5, board="room-a")
assert r["count"] == 0 and r["timed_out"], f"wait leaked across rooms: {r}"
mod.board_post("worker-2", "room-b progress", kind="progress", board="room-b")
r = mod.board_wait("worker-1", timeout_s=5, poll_s=0.2, board="room-b")
assert r["count"] == 1 and not r["timed_out"], f"room-b wait missed message: {r}"
# invalid board rejected
r = mod.board_post("worker-1", "x", board="  ")
assert "error" in r, "empty board accepted"

# --- unread counts are message counts, not id differences ---
# Interleave rooms so ids have gaps within a room: room-a gets ids 1,4
# (room-b takes 2,3 in between); after reading id 1, unread must be 1.
mod.board_post("w2", "a1", board="room-c")
mod.board_post("w2", "b1", board="room-d")
mod.board_post("w2", "b2", board="room-d")
mod.board_read("w2", unread=True, board="room-c")
mod.board_post("w2", "a2", board="room-c")
st = mod.board_status(board="room-c")
assert st["agents"][0]["unread"] == 1, f"unread overcounted (id-difference bug): {st['agents']}"
st = mod.board_status(agent="fresh-agent", board="room-c")
assert st["agent_not_yet_reading"]["unread"] == 2, f"fresh-agent unread wrong: {st['agent_not_yet_reading']}"
print("board round-trip OK (post/read/unread-tracking/peek/wait/status/kind-validation/rooms/unread-counts)")
PYEOF
  then ok "board MCP tools behave"
  else bad "board MCP round-trip"
  fi
  rm -f "$TMPDB" "$TMPDB"-wal "$TMPDB"-shm 2>/dev/null || true
fi

# --- 2. generated config sanity -------------------------------------------------
say "generated config"
CFG="$HOME/.config/opencode/opencode.jsonc"
if [[ ! -f "$CFG" ]]; then
  bad "$CFG missing (run setup.sh first)"
elif grep -q '@@' "$CFG"; then
  bad "$CFG contains unsubstituted @@TOKEN@@ placeholders"
else
  ok "config exists, no unsubstituted tokens"
  # structural check: strip // comments (careful with URLs) and trailing commas, then parse
  if "$VENV/bin/python" - "$CFG" <<'PYEOF'
import json, re, sys
src = open(sys.argv[1]).read()
# remove // line comments that are not inside a quoted string (crude but
# sufficient: URLs in this template always sit inside "..." on their line)
out_lines = []
for line in src.splitlines():
    in_str = False
    cut = None
    i = 0
    while i < len(line):
        c = line[i]
        if c == '"':
            in_str = not in_str
        elif c == '/' and not in_str and i + 1 < len(line) and line[i+1] == '/':
            cut = i
            break
        i += 1
    out_lines.append(line if cut is None else line[:cut])
stripped = "\n".join(out_lines)
stripped = re.sub(r",(\s*[}\]])", r"\1", stripped)  # trailing commas
json.loads(stripped)
print("config parses as JSONC")
PYEOF
  then ok "config is structurally valid"
  else bad "config failed JSONC parse"
  fi
fi

# --- 3. runner syntax -------------------------------------------------------------
say "runner + assets"
if bash -n "$REPO_DIR/runner/run-swarm.sh" 2>/dev/null; then ok "run-swarm.sh syntax"
else bad "run-swarm.sh syntax"; fi
for f in agents/swarm-worker.md agents/swarm-reviewer.md \
         agents/swarm-planner.md agents/swarm-solo.md \
         plugin/swarm-team/index.ts plugin/swarm-team/package.json \
         board-mcp/server.py; do
  if [[ -s "$REPO_DIR/$f" ]]; then ok "present: $f"; else bad "missing: $f"; fi
done
for flag in --planner --planner-seat --solo --cleanup; do
  if grep -q -- "$flag" "$REPO_DIR/runner/run-swarm.sh"; then ok "runner supports $flag"
  else bad "runner missing $flag"; fi
done
if grep -q 'Plugin.define' "$REPO_DIR/plugin/swarm-team/index.ts"; then
  ok "plugin uses the V2 Plugin.define API"
else
  bad "plugin does not reference Plugin.define"
fi

# --- 4. installed agents ----------------------------------------------------------
for a in swarm-worker swarm-reviewer swarm-planner swarm-solo; do
  if [[ -f "$HOME/.config/opencode/agents/$a.md" ]]; then ok "installed agent: $a"
  else bad "agent not installed in ~/.config/opencode/agents/: $a"; fi
done

# --- 6. fake-opencode argv test: per-seat provider:model lands in argv --------
say "runner per-seat models"
if command -v git >/dev/null 2>&1; then
  _RT="$(mktemp -d /tmp/swarm-runner-test-XXXXXX)"
  mkdir -p "$_RT/fakebin" "$_RT/proj"
  (cd "$_RT/proj" && git init -q && git config user.email t@t && git config user.name t \
    && echo hi > README.md && git add . && git commit -qm init)
  printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$@" >> "$FAKE_OUT"\n' > "$_RT/fakebin/opencode"
  chmod +x "$_RT/fakebin/opencode"
  FAKE_OUT="$_RT/argv.txt" OPENCODE="$_RT/fakebin/opencode" SWARM_HOME="$_RT/swarm" \
    bash "$REPO_DIR/runner/run-swarm.sh" -w 2 -r 1 \
      --seats "prov-a:model-a prov-b:model-b prov-b:model-b" \
      --project "$_RT/proj" "test objective" >/dev/null 2>&1
  sleep 3
  if grep -qx "prov-b/model-b" "$_RT/argv.txt" 2>/dev/null && grep -qx "prov-a/model-a" "$_RT/argv.txt" 2>/dev/null; then
    ok "runner pins provider:model per seat"
  else
    bad "runner argv does not show per-seat provider:model"
  fi
  rm -rf "$_RT"
else
  echo "  (git not found — skipped)"
fi

# --- 7. opencode loads the generated config (incl. board server) --------------
# NOTE: `opencode mcp list` does NOT surface global-config servers in 2.6.x
# (it printed "No MCP servers configured" even against a known-good config),
# so verify config loading via `debug config` instead.
say "opencode integration"
if [[ -x "$HOME/.opencode/bin/opencode" ]] || command -v opencode >/dev/null 2>&1; then
  if timeout 60 opencode --standalone debug config 2>/dev/null | grep -q '"board"'; then
    ok "opencode loads the config and sees the board server"
  else
    echo "  (opencode --standalone debug config did not show the board server — run it manually; warning only)"
  fi
else
  echo "  (opencode not on PATH — skipped; warning only)"
fi

echo
if [[ "$FAIL" == 0 ]]; then
  echo -e "\033[32mALL CHECKS PASSED\033[0m"
else
  echo -e "\033[31mFAILURES PRESENT — fix the above before running a swarm\033[0m"
  exit 1
fi
