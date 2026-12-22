#!/usr/bin/env bash
# ============================================================================
# setup.sh — kurisu-v2-swarm installer.
#
# Bootstraps the harness from a single provider up to a full swarm:
#   1. checks prerequisites (opencode, python3)
#   2. creates the swarm venv (fastmcp) under $SWARM_HOME
#   3. collects the model seats (providers) — one is enough to start,
#      re-run to add more later
#   4. optionally wires lab-layer extras (cluster model control, hindsight)
#   5. generates ~/.config/opencode/opencode.jsonc from
#      config/base.opencode.jsonc + your answers (existing config is backed up)
#   6. installs the agent files into ~/.config/opencode/agents/
#
# Usage:
#   ./setup.sh [--swarm-home DIR] [--non-interactive]
#
# Site values are validated with you as the installer prompts for them.
# Nothing secret is ever written to the repo; tokens are referenced as
# {env:NAME} in the generated config and resolved at runtime.
#
# Non-interactive: SWARM_HOME=... SWARM_SEATS='id|baseURL|modelID|name|ctx;...'
# ./setup.sh --non-interactive
# ============================================================================
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Default runtime home = the repo checkout itself (config, venv, board and
# runs all live together). Override with --swarm-home to keep them separate.
SWARM_HOME="${SWARM_HOME:-$REPO_DIR}"
NON_INTERACTIVE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --swarm-home) SWARM_HOME="$2"; shift 2 ;;
    --non-interactive) NON_INTERACTIVE=1; shift ;;
    -h|--help) sed -n '2,27p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 1 ;;
  esac
done

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
ask() { # ask <var> <prompt> [default]
  local __var="$1" __prompt="$2" __def="${3-}" __ans=""
  if [[ "$NON_INTERACTIVE" == 1 ]]; then return 0; fi
  read -r -p "$__prompt${__def:+ [$__def]} " __ans || true
  printf -v "$__var" '%s' "${__ans:-$__def}"
}

# --- 1. prerequisites -------------------------------------------------------
say "prerequisites"
if [[ -x "$HOME/.opencode/bin/opencode" ]]; then
  OPENCODE_BIN="$HOME/.opencode/bin/opencode"
elif command -v opencode >/dev/null 2>&1; then
  OPENCODE_BIN="$(command -v opencode)"
else
  echo "error: opencode not found. Install it first: curl -fsSL https://opencode.ai/install | bash" >&2
  exit 1
fi
echo "opencode: $OPENCODE_BIN ($("$OPENCODE_BIN" --version 2>/dev/null | head -1 || echo 'version unknown'))"
command -v python3 >/dev/null 2>&1 || { echo "error: python3 not found" >&2; exit 1; }
echo "python3:  $(command -v python3)"

# --- 2. swarm home + venv ---------------------------------------------------
say "swarm home"
if [[ "$REPO_DIR" != "$SWARM_HOME" ]]; then
  echo "note: runtime home is $SWARM_HOME but this repo is at $REPO_DIR —"
  echo "      the generated config points at $SWARM_HOME, so copy/sync the"
  echo "      repo there (or pass --swarm-home $REPO_DIR)."
fi
mkdir -p "$SWARM_HOME/board"
# Canonicalize: the generated config carries absolute paths, so a relative
# --swarm-home would break board/plugin resolution from other cwds.
SWARM_HOME="$(cd "$SWARM_HOME" && pwd)"
VENV="$SWARM_HOME/venv"
if [[ ! -x "$VENV/bin/python" ]]; then
  echo "creating venv at $VENV ..."
  python3 -m venv "$VENV"
fi
"$VENV/bin/pip" install --quiet --upgrade 'fastmcp>=2.0,<5'
"$VENV/bin/python" -c "import fastmcp; print('fastmcp', fastmcp.__version__)" \
  || { echo "error: fastmcp import check failed in $VENV" >&2; exit 1; }
BOARD_DB="$SWARM_HOME/board/board.sqlite3"
echo "board db: $BOARD_DB"

# --- 3. seats ----------------------------------------------------------------
say "model seats (providers)"
echo "A seat = one OpenAI-compatible endpoint + model id. One seat is enough"
echo "to start; re-run setup.sh to add more."
SEAT_ROWS=()          # "id|baseURL|modelID|displayName|context"

if [[ -n "${SWARM_SEATS:-}" && "$NON_INTERACTIVE" == 1 ]]; then
  IFS=';' read -r -a _seat_list <<< "$SWARM_SEATS"
  for entry in "${_seat_list[@]}"; do
    [[ -n "$entry" ]] && SEAT_ROWS+=("$entry")
  done
elif [[ "$NON_INTERACTIVE" == 1 ]]; then
  echo "error: --non-interactive requires SWARM_SEATS='id|baseURL|modelID|name|ctx;...'" >&2
  exit 1
else
  while true; do
    ask PID "seat provider id (e.g. seat1; blank = finish)" ""
    [[ -n "$PID" ]] || break
    for existing in "${SEAT_ROWS[@]:-}"; do
      [[ "${existing%%|*}" == "$PID" ]] && { echo "  duplicate seat id '$PID' — pick another" >&2; continue 2; }
    done
    while true; do
      ask BASE "  baseURL (e.g. http://192.0.2.10:8080/v1)" ""
      [[ -n "$BASE" ]] && break
      echo "  baseURL is required" >&2
    done
    while true; do
      ask MID "  model id (what GET <baseURL>/models reports)" ""
      [[ -n "$MID" ]] && break
      echo "  model id is required" >&2
    done
    ask MNAME "  display name" "$MID"
    while true; do
      ask CTX "  context window" "131072"
      [[ "$CTX" =~ ^[0-9]+$ ]] && break
      echo "  context window must be a number (e.g. 131072)" >&2
    done
    SEAT_ROWS+=("$PID|$BASE|$MID|$MNAME|$CTX")
    ask MORE "add another seat? (y/n)" "n"
    [[ "$MORE" == "y" || "$MORE" == "Y" ]] || break
  done
fi
[[ ${#SEAT_ROWS[@]} -ge 1 ]] || { echo "error: no seats configured" >&2; exit 1; }
SEAT_INPUT="$(printf '%s;' "${SEAT_ROWS[@]}")"

# Probe each seat (warn-only: endpoints may be firewalled from the installer).
say "probing seats"
for entry in "${SEAT_ROWS[@]}"; do
  IFS='|' read -r pid base mid mname ctx <<< "$entry"
  probe_url="${base%/}/models"
  if command -v curl >/dev/null 2>&1; then
    hdr_args=()
    [[ -n "${SWARM_PROBE_HOST_HEADER:-}" ]] && hdr_args=(-H "Host: $SWARM_PROBE_HOST_HEADER")
    code=$(curl -s -o /dev/null -w '%{http_code}' -m 8 "${hdr_args[@]}" "$probe_url" 2>/dev/null || true)
    code="${code:-000}"
    if [[ "$code" == 200 ]]; then
      echo "  $pid: OK ($probe_url)"
    else
      echo "  $pid: HTTP $code from $probe_url (continuing — verify later)"
    fi
  fi
done

# --- 4. optional lab-layer extras ----------------------------------------------
say "optional extras (lab layer — see lab/README.md)"
EXTRA_SERVERS_JSON="{}"
if [[ "$NON_INTERACTIVE" != 1 ]]; then
  ask ADD_NODE_MODELS "wire cluster model control MCP (lab/node-model-mcp)? (y/n)" "n"
  if [[ "$ADD_NODE_MODELS" == "y" || "$ADD_NODE_MODELS" == "Y" ]]; then
    ask KUBECONFIG_PATH "  kubeconfig path" "$HOME/.kube/config"
    ask NS "  namespace" "ai-swarm"
    EXTRA_SERVERS_JSON="$(python3 - "$SWARM_HOME" "$VENV/bin/python" "$KUBECONFIG_PATH" "$NS" <<'PYEOF'
import json, sys
home, py, kube, ns = sys.argv[1:5]
servers = {
    "node-models": {
        "type": "local",
        "command": [py, f"{home}/lab/node-model-mcp/server.py"],
        "environment": {"KUBECONFIG": kube, "SWARM_NS": ns},
    }
}
print(json.dumps(servers))
PYEOF
)"
    echo "  node-models will be wired (mutating tools still require confirm=True)"
  fi
  ask ADD_HINDSIGHT "wire hindsight memory MCP (lab/hindsight.snippet.jsonc)? (y/n)" "n"
  if [[ "$ADD_HINDSIGHT" == "y" || "$ADD_HINDSIGHT" == "Y" ]]; then
    ask H_URL "  hindsight MCP url (e.g. http://192.0.2.150:8888/mcp/BANK/)" ""
    [[ -n "$H_URL" ]] || { echo "  url is required — skipping hindsight" >&2; }
  fi
  if [[ -n "${H_URL:-}" ]]; then
    EXTRA_SERVERS_JSON="$(python3 - "$EXTRA_SERVERS_JSON" "$H_URL" <<'PYEOF'
import json, sys
extra, url = json.loads(sys.argv[1]), sys.argv[2]
extra["hindsight"] = {
    "type": "remote",
    "url": url,
    "headers": {"Authorization": "Bearer {env:HINDSIGHT_TENANT_KEY}"},
}
print(json.dumps(extra))
PYEOF
)"
    echo "  hindsight will be wired — export HINDSIGHT_TENANT_KEY in your shell env (never in files)"
  fi
fi

# --- 5. generate config -----------------------------------------------------
say "generating opencode.jsonc"
CFG_DIR="$HOME/.config/opencode"
mkdir -p "$CFG_DIR/agents"
if [[ -f "$CFG_DIR/opencode.jsonc" ]]; then
  BACKUP="$CFG_DIR/opencode.jsonc.bak-$(date +%Y%m%d-%H%M%S)"
  cp "$CFG_DIR/opencode.jsonc" "$BACKUP"
  echo "existing config backed up: $BACKUP"
fi

SWARM_HOME="$SWARM_HOME" PYTHON_BIN="$VENV/bin/python" BOARD_DB="$BOARD_DB" \
SEATS_INPUT="$SEAT_INPUT" EXTRA_SERVERS="$EXTRA_SERVERS_JSON" \
python3 - "$REPO_DIR/config/base.opencode.jsonc" <<'PYEOF'
import json, os, sys
template = open(sys.argv[1]).read()
seats_raw = os.environ["SEATS_INPUT"].rstrip(";")
providers = {}
for entry in seats_raw.split(";"):
    entry = entry.strip()
    if not entry:
        continue
    pid, base, mid, mname, ctx = (entry.split("|") + ["131072"])[:5]
    if pid in providers:
        raise SystemExit(f"duplicate seat id {pid!r} - each seat needs a unique provider id")
    if not base or not mid:
        raise SystemExit(f"seat {pid!r}: baseURL and model id are both required")
    try:
        ctx_int = int(ctx)
    except ValueError:
        raise SystemExit(f"seat {pid!r}: context window {ctx!r} is not a number")
    providers[pid] = {
        "name": f"{mname} ({pid})",
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": base.rstrip("/"), "headerTimeout": 2400000, "timeout": 3600000},
        "models": {
            mid: {
                "modelID": mid,
                "name": mname,
                "capabilities": {"tools": True, "input": ["text"], "output": ["text"]},
                "compatibility": {"reasoningField": "reasoning_content", "maxTokensField": "max_tokens"},
                "limit": {"context": ctx_int, "output": 8192},
            }
        },
    }
if not providers:
    raise SystemExit("no valid seats")
first = next(iter(providers))
first_model = next(iter(providers[first]["models"]))
extra = json.loads(os.environ.get("EXTRA_SERVERS", "{}") or "{}")
extra_fragment = ""
if extra:
    items = ",\n".join(
        "      " + json.dumps(name) + ": " + json.dumps(cfg, indent=2).replace("\n", "\n      ")
        for name, cfg in extra.items()
    )
    extra_fragment = ",\n" + items

def inner_json(obj, indent=4):
    """json.dumps body without the outer braces, re-indented (for splicing
    into the template's existing brace pair)."""
    blob = json.dumps(obj, indent=2)
    blob = blob.strip()[1:-1]  # drop outer { }
    lines = [line if not line.strip() else " " * indent + line for line in blob.splitlines()]
    return "\n".join(lines)

out = (
    template
    .replace("@@DEFAULT_MODEL@@", f"{first}/{first_model}")
    .replace("@@PROVIDERS@@", inner_json(providers))
    .replace("@@SWARM_HOME@@", os.environ["SWARM_HOME"])
    .replace("@@PYTHON@@", os.environ["PYTHON_BIN"])
    .replace("@@BOARD_DB@@", os.environ["BOARD_DB"])
    .replace("@@EXTRA_MCP@@", extra_fragment)
)
assert "@@" not in out, "unsubstituted token in generated config"
dest = os.path.expanduser("~/.config/opencode/opencode.jsonc")
open(dest, "w").write(out + "\n")
print("wrote " + dest)
PYEOF

# Validate the generated config parses (JSONC: strip // comments, drop
# trailing commas, then json.loads) before calling this install done.
if ! "$VENV/bin/python" - "$CFG_DIR/opencode.jsonc" <<'PYEOF'
import json, re, sys
src = open(sys.argv[1]).read()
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
stripped = re.sub(r",(\s*[}\]])", r"\1", "\n".join(out_lines))
json.loads(stripped)
print("generated config parses")
PYEOF
then
  echo "error: generated config failed validation - see above" >&2; exit 1
fi

# --- 6. plugin dependencies ----------------------------------------------------
say "plugin dependencies"
if command -v npm >/dev/null 2>&1; then
  (cd "$REPO_DIR/plugin/swarm-team" && npm install --no-audit --no-fund --silent) \
    && echo "  plugin deps installed in $REPO_DIR/plugin/swarm-team" \
    || echo "  WARNING: npm install failed for the plugin — discipline injection may not load" >&2
else
  echo "  WARNING: npm not found — the swarm-team plugin needs @opencode/plugin installed" >&2
  echo "           (install Node/npm, then: npm install in $REPO_DIR/plugin/swarm-team)" >&2
fi

# --- 7. agents ----------------------------------------------------------------
say "installing agent files"
for a in swarm-worker swarm-reviewer swarm-planner swarm-solo; do
  cp "$REPO_DIR/agents/$a.md" "$CFG_DIR/agents/$a.md"
  echo "  $CFG_DIR/agents/$a.md"
done

say "done"
FIRST_SEAT="${SEAT_ROWS[0]%%|*}"
FIRST_MODEL="$(cut -d'|' -f3 <<< "${SEAT_ROWS[0]}")"
cat <<EOF
Harness installed.

  config:  $CFG_DIR/opencode.jsonc
  agents:  $CFG_DIR/agents/
  board:   $BOARD_DB

Next:
  1. ./selftest.sh            — board round-trip + config checks
  2. smoke one session:
       opencode run --agent swarm-worker \\
         "You are worker-1. Call board_status, then post a plan."
  3. full swarm:
       ./runner/run-swarm.sh -w 2 -r 1 --seats "$FIRST_SEAT ..." \\
         --model "$FIRST_MODEL" --project <git-repo> "<objective>"
EOF
