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
#                [--board NAME] [--project <git-repo>] <objective | @objective-file>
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

usage() { sed -n '2,31p' "$0"; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    -w|--workers) WORKERS="$2"; shift 2 ;;
    -r|--reviewers) REVIEWERS="$2"; shift 2 ;;
    --seats) IFS=' ' read -r -a SEATS <<< "$2"; shift 2 ;;
    --model) MODEL_ID="$2"; shift 2 ;;
    --board) BOARD="$2"; shift 2 ;;
    --project) PROJECT="$2"; shift 2 ;;
    -h|--help) usage ;;
    @*) OBJECTIVE="$(cat "${1#@}")"; shift ;;
    *) OBJECTIVE="$1"; shift ;;
  esac
done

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
