#!/usr/bin/env bash
# ============================================================================
# run-swarm.sh — launch a kurisu-v2-swarm run: a SmolSwarm-style coding swarm
# (one headless opencode session per worker, shared message board).
#
# One headless `opencode run` session per worker, each pinned to a provider
# seat, each in its own git worktree, all sharing the board SQLite file.
# Reviewer sessions review the workers' results through the board.
#
# Usage:
#   run-swarm.sh -w WORKERS -r REVIEWERS --seats "p1 p2 p3" --model MODEL_ID
#                [--board NAME] [--project <git-repo>] [--planner [--planner-seat S]]
#                [--planner-timeout SECONDS] <objective | @objective-file>
#   run-swarm.sh --solo --seats "p1:model" [--project <dir>] <objective>
#   run-swarm.sh --cleanup <run-id> [--project <git-repo>]
#
#   --planner        Launch a swarm-planner session on the default seat
#                   first and wait for its swarm plan to land on the board
#                   before launching workers (workers then claim their
#                   planner-assigned piece instead of self-selecting).
#   --planner-seat  Seat for the planner ("provider:model"); defaults to the
#                   first --seats entry. Use the largest-context seat.
#   --solo          Single-seat dispatch: one swarm-solo session in the
#                   project dir, no board, no worktree, no reviewers.
#                   Exactly one seat. Mutually exclusive with -w/-r/--planner.
#
#   --seats   space-separated seats, each "provider" or "provider:model",
#             exactly as they appear in your opencode.jsonc "providers" block.
#             Seats are handed to sessions round-robin; with one seat every
#             session shares it. A "provider:model" entry pins that seat's
#             model id; bare provider entries use --model.
#   --model   fallback model id for seats without ":model" (or env
#             SWARM_MODEL_ID). Must match what the provider's /v1/models
#             reports.
#   --board   board room for this run (default: "default"). Rooms are
#             independent streams in the shared board DB — use one per
#             objective when several swarms share a machine.
#   --planner-timeout  Seconds to wait for the planner's plan (default 600).
#   --project git repository the workers clone into worktrees (required —
#             workers need isolated working directories).
#
# Examples:
#   run-swarm.sh -w 2 -r 1 --seats "local" --model my-model \
#       --project ~/repos/myapp "Fix the flaky auth tests in pkg/auth"
#   run-swarm.sh -w 3 -r 1 --seats "seat-a seat-b seat-c" --model qwen4-x \
#       @/path/to/goal.txt
#
# Logs: $SWARM_HOME/runs/<run-id>/worker-N.log / reviewer-N.log
# ============================================================================
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SWARM_HOME="${SWARM_HOME:-$REPO_DIR}"
RUNS_ROOT="$SWARM_HOME/runs"

# opencode binary: $OPENCODE, else on PATH, else the standard install path.
if [[ -n "${OPENCODE:-}" ]]; then :
elif command -v opencode >/dev/null 2>&1; then OPENCODE="$(command -v opencode)"
elif [[ -x "$HOME/.opencode/bin/opencode" ]]; then OPENCODE="$HOME/.opencode/bin/opencode"
else echo "error: opencode not found (set \$OPENCODE or install it)" >&2; exit 1; fi

WORKERS=2
REVIEWERS=1
SEATS=()
MODEL_ID="${SWARM_MODEL_ID:-}"
BOARD="${SWARM_BOARD:-default}"
PROJECT=""
OBJECTIVE=""
PLANNER=0
PLANNER_SEAT=""
PLANNER_TIMEOUT=600
SOLO=0

usage() { sed -n '2,50p' "$0"; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    -w|--workers) WORKERS="$2"; shift 2 ;;
    -r|--reviewers) REVIEWERS="$2"; shift 2 ;;
    --seats) IFS=' ' read -r -a SEATS <<< "$2"; shift 2 ;;
    --model) MODEL_ID="$2"; shift 2 ;;
    --board) BOARD="$2"; shift 2 ;;
    --project) PROJECT="$2"; shift 2 ;;
    --planner) PLANNER=1; shift ;;
    --planner-seat) PLANNER_SEAT="$2"; shift 2 ;;
    --planner-timeout) PLANNER_TIMEOUT="$2"; shift 2 ;;
    --solo) SOLO=1; shift ;;
    --cleanup) CLEANUP_ID="$2"; shift 2 ;;
    -h|--help) usage ;;
    @*) OBJECTIVE="$(cat "${1#@}")"; shift ;;
    *) OBJECTIVE="$1"; shift ;;
  esac
done

if [[ -n "${CLEANUP_ID:-}" ]]; then
  [[ -n "$PROJECT" ]] || { echo "error: --cleanup requires --project <git-repo>" >&2; exit 1; }
  PROJECT="$(cd "$PROJECT" && pwd)"
  for d in "$RUNS_ROOT/$CLEANUP_ID"/worker-* "$RUNS_ROOT/$CLEANUP_ID"/reviewer-*; do
    [[ -d "$d" ]] && git -C "$PROJECT" worktree remove --force "$d" 2>/dev/null && echo "removed $d"
  done
  git -C "$PROJECT" worktree prune
  git -C "$PROJECT" branch --list "swarm/$CLEANUP_ID/*" | while read -r b; do
    git -C "$PROJECT" branch -D "$b" >/dev/null 2>&1 || true
  done
  rm -rf "$RUNS_ROOT/$CLEANUP_ID"
  echo "cleaned up run $CLEANUP_ID"
  exit 0
fi

[[ "$SOLO" -eq 1 && "$PLANNER" -eq 1 ]] && { echo "error: --solo and --planner are mutually exclusive" >&2; exit 1; }
[[ "$SOLO" -eq 1 && ${#SEATS[@]} -ne 1 ]] && { echo "error: --solo takes exactly one seat" >&2; exit 1; }

[[ -n "$OBJECTIVE" ]] || usage
[[ -x "$OPENCODE" ]] || { echo "opencode not found at $OPENCODE" >&2; exit 1; }
[[ ${#SEATS[@]} -ge 1 ]] || {
  echo "error: --seats is required (provider ids from opencode.jsonc)" >&2; exit 1; }
if [[ -z "$MODEL_ID" ]]; then
  for entry in "${SEATS[@]}"; do
    [[ "$entry" != *:* ]] && {
      echo "error: --model is required (seat '$entry' has no ':model'; check GET <baseURL>/models)" >&2
      exit 1; }
  done
fi
[[ "$WORKERS" =~ ^[0-9]+$ && "$WORKERS" -ge 1 ]] || {
  echo "error: -w/--workers must be a positive integer" >&2; exit 1; }
[[ "$REVIEWERS" =~ ^[0-9]+$ ]] || {
  echo "error: -r/--reviewers must be a non-negative integer" >&2; exit 1; }

resolve_seat() {  # resolve_seat <entry>
  if [[ "$1" == *:* ]]; then
    PROVIDER="${1%%:*}"; MODEL="${1#*:}"
  else
    PROVIDER="$1"; MODEL="$MODEL_ID"
  fi
  [[ -n "$PROVIDER" && -n "$MODEL" ]] || {
    echo "error: bad seat entry '$1' (expected provider or provider:model)" >&2
    exit 1; }
}

if [[ "$SOLO" -eq 1 ]]; then
  mkdir -p "$SWARM_HOME"
  resolve_seat "${SEATS[0]}"
  RUN_ID="$(date +%Y%m%d-%H%M%S)-$$"
  echo "solo $RUN_ID: $PROVIDER/$MODEL in ${PROJECT:-$(pwd)}"
  if [[ -n "$PROJECT" ]]; then PROJECT="$(cd "$PROJECT" && pwd)"; fi
  ( cd "${PROJECT:-.}" && SWARM_AGENT_ID="solo" nohup "$OPENCODE" run \
      --agent swarm-solo --model "${PROVIDER}/${MODEL}" \
      --title "solo $RUN_ID" --auto "$OBJECTIVE" ) \
      >"$SWARM_HOME/solo-$RUN_ID.log" 2>&1 &
  echo "  launched solo (pid=$!) log=$SWARM_HOME/solo-$RUN_ID.log"
  exit 0
fi

# --- project → worktrees ----------------------------------------------------
if [[ -z "$PROJECT" ]]; then
  echo "error: --project <git-repo> is required (workers need isolated worktrees)" >&2
  exit 1
fi
PROJECT="$(cd "$PROJECT" && pwd)"
git -C "$PROJECT" rev-parse --git-dir >/dev/null 2>&1 || {
  echo "error: $PROJECT is not a git repository" >&2; exit 1; }

RUN_ID="$(date +%Y%m%d-%H%M%S)-$$"
RUN_DIR="$RUNS_ROOT/$RUN_ID"
mkdir -p "$RUN_DIR"

declare -a WORK_DIRS
declare -a LAUNCHED_PIDS=()
rollback_worktrees() {
  # Remove worktrees/branches created for this run (used on any failure).
  for d in "${WORKDIRS[@]:-}"; do
    [[ -n "$d" ]] && git -C "$PROJECT" worktree remove --force "$d" 2>/dev/null || true
  done
  git -C "$PROJECT" branch | grep "swarm/$RUN_ID" | xargs -r git -C "$PROJECT" branch -D >/dev/null 2>&1 || true
}
launch() {  # launch <role> <identity> <provider-id> <model-id> <dir> <log>
  local role="$1" identity="$2" provider="$3" model="$4" dir="$5" log="$6"
  local prompt
  prompt="$(cat <<EOF
You are ${identity} in a coding swarm. This is your board identity — use it
verbatim in every board MCP call (board_post/board_read/board_wait/board_status).
Your board room is "${BOARD}" — pass board="${BOARD}" in every board MCP call.

Objective:
${OBJECTIVE}

Your working directory (your own git worktree — only you work here): ${dir}
Other swarm directories on this machine (read-only reference; never edit):
$(printf '  %s\n' "${WORK_DIRS[@]}")

Follow the ${role} agent instructions: wake checklist first (read the board,
post your plan before deep work), then work. Post progress at milestones and
a result with the commands you ran and their actual output when done.
EOF
)"
  ( cd "$dir" && SWARM_AGENT_ID="$identity" nohup "$OPENCODE" run \
      --agent "$role" \
      --model "${provider}/${model}" \
      --title "swarm ${RUN_ID} ${identity}" \
      --auto \
      "$prompt" ) >"$log" 2>&1 &
  LAUNCHED_PIDS+=("$!")
  echo "  launched ${identity} (${provider}) pid=$! log=$log"
}

# Resolve a seat entry ("provider" or "provider:model") into PROVIDER/MODEL.

echo "run-id: $RUN_ID"
echo "objective: $OBJECTIVE"
echo "board: $BOARD"
echo "project: $PROJECT"
echo "worktrees:"

i=0
for ((n=1; n<=WORKERS; n++)); do
  wd="$RUN_DIR/worker-$n"
  seat="${SEATS[$((i % ${#SEATS[@]}))]}"
  git -C "$PROJECT" worktree add -q -b "swarm/$RUN_ID/worker-$n" "$wd" HEAD \
    || { echo "error: worktree creation failed for worker-$n — rolling back" >&2; rollback_worktrees; exit 1; }
  WORK_DIRS+=("$wd")
  echo "  worker-$n -> $wd (seat $seat)"
  i=$((i+1))
done
for ((n=1; n<=REVIEWERS; n++)); do
  rd="$RUN_DIR/reviewer-$n"
  git -C "$PROJECT" worktree add -q -b "swarm/$RUN_ID/reviewer-$n" "$rd" HEAD \
    || { echo "error: worktree creation failed for reviewer-$n — rolling back" >&2; rollback_worktrees; exit 1; }
  WORK_DIRS+=("$rd")
  echo "  reviewer-$n -> $rd"
done

if [[ "$PLANNER" -eq 1 ]]; then
  [[ -n "$PLANNER_SEAT" ]] || PLANNER_SEAT="${SEATS[0]}"
  resolve_seat "$PLANNER_SEAT"
  echo "planner phase: $PROVIDER/$MODEL (waiting up to ${PLANNER_TIMEOUT}s for swarm plan)"
  launch_planner() {
    local prompt
    prompt="$(cat <<PEOF
You are planner in a coding swarm. This is your board identity — use it
verbatim in every board MCP call. Your board room is "${BOARD}" — pass
board="${BOARD}" in every board MCP call.

Objective:
${OBJECTIVE}

Worker seats for this run (provider:model): ${SEATS[*]}
Reviewers: ${REVIEWERS}

You are read-only: never edit files. Follow the swarm-planner agent
instructions: read the board, then post ONE swarm plan (kind=plan)
decomposing the objective across the whole swarm — per-seat pieces
sized to each seat's context limit, disjoint file scopes, dependencies,
per-piece verification commands, and the reviewer queue.
PEOF
)"
    ( cd "$PROJECT" && SWARM_AGENT_ID="planner" nohup "$OPENCODE" run \
        --agent swarm-planner --model "${PROVIDER}/${MODEL}" \
        --title "swarm ${RUN_ID} planner" --auto "$prompt" ) \
        >"$RUN_DIR/planner.log" 2>&1 &
    LAUNCHED_PIDS+=("$!")
    echo "  launched planner ($PROVIDER) pid=$! log=$RUN_DIR/planner.log"
  }
  launch_planner
  # Wait until the planner's plan lands on the board.
  BOARD_DB="${SWARM_BOARD_DB:-$SWARM_HOME/board/board.sqlite3}"
  PYBIN="$SWARM_HOME/venv/bin/python"; [[ -x "$PYBIN" ]] || PYBIN="python3"
  deadline=$((SECONDS + PLANNER_TIMEOUT))
  while (( SECONDS < deadline )); do
    if SWARM_BOARD_DB="$BOARD_DB" "$PYBIN" - "$BOARD_DB" "$BOARD" <<'PYEOF' 2>/dev/null
import importlib.util, os, sys, pathlib
home = pathlib.Path(os.environ.get("SWARM_HOME", "."))
spec = importlib.util.spec_from_file_location("b", str(home / "board-mcp" / "server.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
msgs = m.board_read("planner", unread=False, board=sys.argv[2]).get("messages", [])
sys.exit(0 if any(x.get("agent") == "planner" and x.get("kind") == "plan" for x in msgs) else 1)
PYEOF
    then echo "  planner plan received — launching workers"; break; fi
    sleep 10
  done
  if (( SECONDS >= deadline )); then
    echo "  WARNING: no planner plan after ${PLANNER_TIMEOUT}s — launching workers anyway (they will wait for a plan)" >&2
  fi
fi

echo "launching sessions:"
i=0
for ((n=1; n<=WORKERS; n++)); do
  resolve_seat "${SEATS[$((i % ${#SEATS[@]}))]}"
  launch "swarm-worker" "worker-$n" "$PROVIDER" "$MODEL" "$RUN_DIR/worker-$n" "$RUN_DIR/worker-$n.log"
  i=$((i+1))
done
for ((n=1; n<=REVIEWERS; n++)); do
  resolve_seat "${SEATS[$(((WORKERS + n - 1) % ${#SEATS[@]}))]}"
  launch "swarm-reviewer" "reviewer-$n" "$PROVIDER" "$MODEL" "$RUN_DIR/reviewer-$n" "$RUN_DIR/reviewer-$n.log"
done

# Post-launch health check: sessions that die within 2s (bad seat/model,
# missing agent file, opencode error) are reported instead of silently
# leaving an empty run behind.
sleep 2
dead=0
for pid in "${LAUNCHED_PIDS[@]}"; do
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "  WARNING: session pid=$pid died immediately — check its log" >&2
    dead=$((dead + 1))
  fi
done
if [[ "$dead" -gt 0 ]]; then
  echo "  $dead/$((WORKERS + REVIEWERS)) sessions died on launch" >&2
fi

cat <<EOF

swarm $RUN_ID is up. Monitor with:
  tail -f $RUN_DIR/worker-*.log
  sqlite3 $SWARM_HOME/board/board.sqlite3 \\
    "SELECT id,agent,kind,substr(body,1,80) FROM messages ORDER BY id DESC LIMIT 20;"

Cleanup after the run:
  for d in $RUN_DIR/worker-* $RUN_DIR/reviewer-*; do
    git -C "$PROJECT" worktree remove --force "\$d"; done
  git -C "$PROJECT" branch | grep "swarm/$RUN_ID" | xargs -r git -C "$PROJECT" branch -D
EOF
