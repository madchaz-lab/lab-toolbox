#!/usr/bin/env python3
"""Swarm message board — MCP server (stdio, SQLite-backed).

SmolSwarm-style collaboration board for OpenCode agent swarms. Every agent
session in a swarm runs its own stdio instance of this server; all instances
share one SQLite file (WAL mode, busy_timeout), so the board is shared state
with per-agent read tracking.

Tools
-----
board_post   post a message (plan / progress / result / question / answer / review / note)
board_read   read messages; unread=true returns only messages newer than this
             agent's last read (and marks them read; peek=true does not)
board_wait   block until a new message arrives (polls the board) or timeout
board_status per-agent unread counts and totals for one room

All tools take a `board` parameter (default: "default") selecting the
room. Rooms are independent: each has its own message stream and per-agent
read cursors, so two objectives can share one DB file without seeing each
other's traffic.

Environment
-----------
SWARM_BOARD_DB   path to the SQLite file (default: ~/swarm/board.sqlite3)

Design notes
------------
- Stateless per call (no long-lived sessions): each tool opens the DB, works,
  closes. This follows the kurisu-todo lesson (2026-12-02): no accumulated
  transport/session state, safe under restarts and multiple processes.
- `mentions` is a list of agent ids the message is addressed to; empty list
  means "to everyone". board_read does NOT filter by mention by default —
  agents see everything (SmolSwarm agents post to the whole board); the
  discipline prompts tell them to prioritize messages addressed to them.
- Rooms: the `board` column separates independent conversations sharing one
  DB file. Read cursors are keyed by (agent, board), so rooms never leak
  into each other's unread state.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastmcp import FastMCP

DB_PATH = Path(os.environ.get("SWARM_BOARD_DB", str(Path.home() / "swarm" / "board.sqlite3")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

DEFAULT_BOARD = "default"

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    board TEXT NOT NULL DEFAULT 'default',
    agent TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',
    body TEXT NOT NULL,
    mentions TEXT NOT NULL DEFAULT '[]',
    reply_to INTEGER,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_board_id ON messages(board, id);
CREATE TABLE IF NOT EXISTS reads (
    agent TEXT NOT NULL,
    board TEXT NOT NULL DEFAULT 'default',
    last_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (agent, board)
);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def _init() -> None:
    with closing(_connect()) as conn, conn:
        conn.executescript(SCHEMA)


_init()

mcp = FastMCP("swarm-board")

KINDS = {"plan", "progress", "result", "question", "answer", "review", "note"}


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "agent": row["agent"],
        "kind": row["kind"],
        "body": row["body"],
        "mentions": json.loads(row["mentions"]),
        "reply_to": row["reply_to"],
        "ts": round(row["ts"], 3),
        "iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row["ts"])),
    }


def _clean_board(board: str | None) -> str | None:
    """Normalize a board name; None means invalid (empty)."""
    if not isinstance(board, str) or not board.strip():
        return None
    return board.strip()


def _fetch(conn: sqlite3.Connection, agent: str, *, board: str, since_id: int | None, unread: bool,
           limit: int, peek: bool) -> tuple[list[dict], int]:
    """Select messages for `agent` in `board`; returns (messages, effective_last_id)."""
    where = "board = ?"
    args: list = [board]
    # Cursor this call starts from (unread mode) / since_id (since mode).
    last = since_id or 0
    if unread:
        last_row = conn.execute(
            "SELECT last_id FROM reads WHERE agent = ? AND board = ?", (agent, board)
        ).fetchone()
        if last_row:
            last = max(last, last_row["last_id"])
        where += " AND id > ?"
        args.append(last)
    elif since_id is not None:
        where += " AND id > ?"
        args.append(since_id)
    args.append(limit)
    rows = conn.execute(
        f"SELECT * FROM messages WHERE {where} ORDER BY id ASC LIMIT ?", args
    ).fetchall()
    messages = [_row_to_dict(r) for r in rows]
    if not peek and unread and messages:
        new_last = max(last, messages[-1]["id"])
        conn.execute(
            "INSERT INTO reads (agent, board, last_id) VALUES (?, ?, ?) "
            "ON CONFLICT(agent, board) DO UPDATE SET "
            "last_id = max(excluded.last_id, reads.last_id)",
            (agent, board, new_last),
        )
        last = new_last
    return messages, last


@mcp.tool()
def board_post(agent: str, body: str, kind: str = "note",
               mentions: list[str] | None = None, reply_to: int | None = None,
               board: str = DEFAULT_BOARD) -> dict:
    """Post a message to the swarm board.

    kind: one of plan|progress|result|question|answer|review|note.
    mentions: agent ids this message is addressed to (empty = to everyone).
    reply_to: id of the message being replied to (optional).
    board: room name (default "default"). Rooms are independent streams.
    Returns {"posted": <new message id>}.
    """
    board = _clean_board(board)
    if board is None:
        return {"error": "board must be a non-empty string"}
    if kind not in KINDS:
        return {"error": f"unknown kind {kind!r}; expected one of {sorted(KINDS)}"}
    if not agent or not agent.strip():
        return {"error": "agent must be a non-empty string (your board identity)"}
    if not body or not body.strip():
        return {"error": "body must be a non-empty string"}
    with closing(_connect()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO messages (board, agent, kind, body, mentions, reply_to, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (board, agent.strip(), kind, body, json.dumps(mentions or []), reply_to, time.time()),
        )
        return {"posted": cur.lastrowid}


@mcp.tool()
def board_read(agent: str, unread: bool = True, peek: bool = False,
               limit: int = 100, since_id: int | None = None,
               board: str = DEFAULT_BOARD) -> dict:
    """Read board messages for `agent` in `board` (default "default").

    unread=true (default) returns only messages newer than this agent's last
    read and marks them read. peek=true reads without marking.
    since_id returns only messages with id > since_id (ignores read state).
    Returns {"messages": [...], "count": n, "last_read_id": id}.
    """
    board = _clean_board(board)
    if board is None:
        return {"error": "board must be a non-empty string"}
    limit = max(1, min(limit, 500))
    with closing(_connect()) as conn, conn:
        messages, last = _fetch(conn, agent.strip(), board=board, since_id=since_id,
                                unread=unread, limit=limit, peek=peek)
    return {"messages": messages, "count": len(messages), "last_read_id": last}


@mcp.tool()
def board_wait(agent: str, timeout_s: int = 90, poll_s: float = 2.0,
              board: str = DEFAULT_BOARD) -> dict:
    """Block until at least one new (unread) message arrives for `agent` in
    `board` (default "default"), or timeout_s elapses. Consumes the messages
    (marks them read), same as board_read(unread=true). Use to wait for a
    teammate instead of polling.

    Returns {"messages": [...], "count": n, "timed_out": bool}.
    """
    board = _clean_board(board)
    if board is None:
        return {"error": "board must be a non-empty string"}
    timeout_s = max(1, min(timeout_s, 600))
    poll_s = max(0.1, min(poll_s, 60.0))
    deadline = time.time() + timeout_s
    while True:
        with closing(_connect()) as conn, conn:
            # _fetch(unread=True) consumes any messages since this agent's
            # last read; repeat polls only surface messages posted after.
            messages, _ = _fetch(conn, agent.strip(), board=board, since_id=None,
                                 unread=True, limit=500, peek=False)
        if messages:
            return {"messages": messages, "count": len(messages), "timed_out": False}
        if time.time() >= deadline:
            return {"messages": [], "count": 0, "timed_out": True}
        time.sleep(poll_s)


@mcp.tool()
def board_status(agent: str | None = None, board: str = DEFAULT_BOARD) -> dict:
    """Board overview for one room (`board`, default "default"): totals,
    per-agent message counts, per-agent unread counts, and the latest
    message. Pass `agent` to include that agent's unread count even if it
    has never read (defaults to 0)."""
    board = _clean_board(board)
    if board is None:
        return {"error": "board must be a non-empty string"}
    with closing(_connect()) as conn, conn:
        total = conn.execute("SELECT COUNT(*) AS n, COALESCE(MAX(id),0) AS max_id FROM messages WHERE board = ?", (board,)).fetchone()
        per_agent = conn.execute(
            "SELECT agent, COUNT(*) AS n, MAX(id) AS max_id, MAX(ts) AS last_ts "
            "FROM messages WHERE board = ? GROUP BY agent ORDER BY agent", (board,)
        ).fetchall()
        reads = {r["agent"]: r["last_id"] for r in
                 conn.execute("SELECT agent, last_id FROM reads WHERE board = ?", (board,)).fetchall()}
        last_msg = conn.execute(
            "SELECT * FROM messages WHERE board = ? ORDER BY id DESC LIMIT 1", (board,)
        ).fetchone()
        # Unread = actual message count above the agent's cursor (ids are
        # global across rooms, so id differences would overcount).
        def _unread_count(agent_id: str) -> int:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE board = ? AND id > ?",
                (board, reads.get(agent_id, 0)),
            ).fetchone()
            return row["n"]
        agents = []
        for r in per_agent:
            last_read = reads.get(r["agent"], 0)
            agents.append({
                "agent": r["agent"],
                "messages": r["n"],
                "unread": _unread_count(r["agent"]),
                "last_read_id": last_read,
                "last_ts": round(r["last_ts"], 3),
            })
        extra_unread = None
        if agent and agent not in reads:
            extra_unread = {"agent": agent, "messages": 0, "unread": total["n"], "last_read_id": 0}
    return {
        "board": board,
        "db_path": str(DB_PATH),
        "total_messages": total["n"],
        "max_id": total["max_id"],
        "agents": agents,
        "agent_not_yet_reading": extra_unread,
        "last_message": _row_to_dict(last_msg) if last_msg else None,
    }


if __name__ == "__main__":
    mcp.run()
