#!/usr/bin/env python3
"""Agora — 多Agent议事中间件"""

import argparse
import asyncio
import json
import os
import re
import sqlite3
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field


@asynccontextmanager
async def lifespan(app):
    global notify_manager, timeout_task
    init_db()
    notify_manager = NotificationManager()
    timeout_task = asyncio.create_task(_timeout_watcher())
    yield
    if timeout_task:
        timeout_task.cancel()


# ============================================================
# Global State
# ============================================================

DATA_DIR = Path("./data")
DB_PATH: Path = DATA_DIR / "agora.db"
EXPORT_DIR: Path = DATA_DIR / "exports"
SIGNAL_DIR: Path = Path(__file__).parent / ".agora"

notify_manager: "NotificationManager" = None  # type: ignore
db_lock = asyncio.Lock()

# ============================================================
# Database
# ============================================================

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rooms (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    mode        TEXT DEFAULT 'round_robin',
    visibility  TEXT DEFAULT 'full',
    max_rounds  INTEGER DEFAULT 20,
    max_message_length INTEGER DEFAULT 2000,
    current_round       INTEGER DEFAULT 1,
    current_speaker_idx INTEGER DEFAULT 0,
    agent_order TEXT NOT NULL,
    status      TEXT DEFAULT 'waiting',
    created_at  TEXT DEFAULT (datetime('now')),
    started_at  TEXT,
    paused_at   TEXT,
    speak_timeout INTEGER DEFAULT 300,
    turn_started_at TEXT,
    closed_at   TEXT
);

CREATE TABLE IF NOT EXISTS rounds (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id     TEXT NOT NULL REFERENCES rooms(id),
    round_num   INTEGER NOT NULL,
    status      TEXT DEFAULT 'active',
    created_at  TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id     TEXT NOT NULL REFERENCES rooms(id),
    round_id    INTEGER NOT NULL REFERENCES rounds(id),
    round_num   INTEGER NOT NULL,
    speaker     TEXT NOT NULL,
    content     TEXT NOT NULL,
    original_content TEXT,
    refined_by  TEXT,
    reply_to    INTEGER REFERENCES messages(id),
    mentions    TEXT,
    msg_type    TEXT DEFAULT 'speak',
    created_at  TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%f', 'now')),
    refined_at  TEXT
);

CREATE TABLE IF NOT EXISTS consensus (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id     TEXT NOT NULL REFERENCES rooms(id),
    topic       TEXT NOT NULL,
    status      TEXT DEFAULT 'open',
    agreed_by   TEXT DEFAULT '[]',
    disputed_by TEXT DEFAULT '[]',
    priority    TEXT,
    notes       TEXT,
    round_num   INTEGER,
    updated_at  TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS close_votes (
    room_id     TEXT NOT NULL REFERENCES rooms(id),
    agent       TEXT NOT NULL,
    vote        TEXT NOT NULL,
    created_at  TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (room_id, agent)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_state (
    agent_name      TEXT NOT NULL,
    room_id         TEXT REFERENCES rooms(id),
    agent_type      TEXT DEFAULT 'speaker',
    role            TEXT DEFAULT '',
    status          TEXT DEFAULT 'offline',
    last_read_msg_id INTEGER DEFAULT 0,
    last_heartbeat  TEXT,
    joined_at       TEXT,
    timeout_count INTEGER DEFAULT 0,
    left_at         TEXT,
    PRIMARY KEY (agent_name, room_id)
);

CREATE TABLE IF NOT EXISTS spoken_tracker (
    room_id     TEXT NOT NULL,
    round_num   INTEGER NOT NULL,
    agent_name  TEXT NOT NULL,
    PRIMARY KEY (room_id, round_num, agent_name)
);

CREATE TABLE IF NOT EXISTS custom_roles (
    name TEXT PRIMARY KEY,
    avatar TEXT NOT NULL DEFAULT '/asset/ODF.png',
    type TEXT NOT NULL DEFAULT 'speaker',
    prompt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    SIGNAL_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA_SQL)
    for col, table, coldef in [
        ("speak_timeout", "rooms", "INTEGER DEFAULT 300"),
        ("turn_started_at", "rooms", "TEXT"),
        ("timeout_count", "agent_state", "INTEGER DEFAULT 0"),
    ]:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {coldef}")
        except sqlite3.OperationalError:
            pass
    conn.commit()
    conn.close()


@contextmanager
def get_conn():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


def generate_room_id(name: str) -> str:
    slug = name.lower().replace(" ", "_")
    slug = re.sub(r"[^a-z0-9_]", "", slug)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{slug}_{ts}"


# ============================================================
# Pydantic Models
# ============================================================

class CreateRoomReq(BaseModel):
    name: str
    mode: str = "round_robin"
    visibility: str = "full"
    max_rounds: int = 20
    max_message_length: int = 2000
    agent_order: list[str]
    room_id: Optional[str] = None
    speak_timeout: int = 300


class RegisterAgentReq(BaseModel):
    name: str
    role: str = ""
    agent_type: str = "speaker"


class SpeakReq(BaseModel):
    speaker: str
    content: str
    reply_to: Optional[int] = None
    mentions: Optional[list[str]] = None


class InterveneReq(BaseModel):
    content: str
    mentions: Optional[list[str]] = None


class SkipReq(BaseModel):
    agent: str
    reason: str = ""


class AssignReq(BaseModel):
    next_speaker: str
    reason: str = ""


class SwitchModeReq(BaseModel):
    mode: str


class CloseReq(BaseModel):
    summary: str = ""


class RoomSettingsReq(BaseModel):
    name: Optional[str] = None
    mode: Optional[str] = None
    visibility: Optional[str] = None
    max_rounds: Optional[int] = None
    max_message_length: Optional[int] = None
    speak_timeout: Optional[int] = None


class PushHistoryReq(BaseModel):
    mode: str = "summary"
    agents: Optional[list[str]] = None


class ConsensusReq(BaseModel):
    agent: str
    topic: str
    status: str = "open"
    priority: Optional[str] = None
    notes: Optional[str] = None


class ConsensusUpdateReq(BaseModel):
    agent: str
    status: Optional[str] = None
    priority: Optional[str] = None
    notes: Optional[str] = None


class RefineReq(BaseModel):
    message_id: int
    instruction: Optional[str] = None


class RefineSubmitReq(BaseModel):
    message_id: int
    refined_content: str


class RevertReq(BaseModel):
    message_id: int


class HeartbeatReq(BaseModel):
    room_id: str


class LeaveReq(BaseModel):
    reason: str = ""


class CloseVoteReq(BaseModel):
    agent: str


class CastVoteReq(BaseModel):
    agent: str
    vote: str




class SettingItem(BaseModel):
    key: str
    value: str


class SettingsUpdateReq(BaseModel):
    settings: list[SettingItem]


# ============================================================
# Notification Manager
# ============================================================

class NotificationManager:
    def __init__(self):
        self.queues: dict[str, asyncio.Queue] = {}

    def register(self, agent_name: str):
        if agent_name not in self.queues:
            self.queues[agent_name] = asyncio.Queue()

    def unregister(self, agent_name: str):
        self.queues.pop(agent_name, None)

    async def push(self, agent_name: str, event: dict):
        if agent_name in self.queues:
            await self.queues[agent_name].put(event)
        self._write_signal(agent_name, event)

    async def push_all(self, event: dict, exclude: str = None):
        for name in list(self.queues.keys()):
            if name != exclude:
                await self.queues[name].put(event)
        for name in list(self.queues.keys()):
            if name != exclude:
                self._write_signal(name, event)

    async def wait(self, agent_name: str, timeout: int = 120) -> dict:
        if agent_name not in self.queues:
            self.register(agent_name)
        try:
            return await asyncio.wait_for(
                self.queues[agent_name].get(), timeout=timeout
            )
        except asyncio.TimeoutError:
            return {"event": "timeout"}

    def _write_signal(self, agent_name: str, event: dict):
        try:
            signal_path = SIGNAL_DIR / f".signal_{agent_name}"
            with open(signal_path, "w", encoding="utf-8") as f:
                json.dump(event, f, ensure_ascii=False)
        except OSError:
            pass

    def clear_signal(self, agent_name: str):
        try:
            signal_path = SIGNAL_DIR / f".signal_{agent_name}"
            if signal_path.exists():
                signal_path.unlink()
        except OSError:
            pass


# ============================================================
# Timeout Watcher
# ============================================================

timeout_task: asyncio.Task = None

async def _timeout_watcher():
    while True:
        with get_conn() as conn_check:
            et = conn_check.execute("SELECT value FROM settings WHERE key = 'enable_timeout'").fetchone()
            if et and et["value"] == "false":
                await asyncio.sleep(30)
                continue
            ci = conn_check.execute("SELECT value FROM settings WHERE key = 'timeout_check_interval'").fetchone()
            check_interval = int(ci["value"]) if ci else 30
        await asyncio.sleep(check_interval)
        try:
            offline_threshold = 2
            try:
                with get_conn() as conn_thr:
                    thr = conn_thr.execute("SELECT value FROM settings WHERE key = 'timeout_offline_threshold'").fetchone()
                    if thr:
                        offline_threshold = int(thr["value"])
            except Exception:
                pass
            notifications = []
            async with db_lock:
                with get_conn() as conn:
                    rows = conn.execute(
                        "SELECT id, current_speaker_idx, current_round, speak_timeout, agent_order, status, turn_started_at FROM rooms WHERE status = 'in_progress'"
                    ).fetchall()
                    for room in rows:
                        agent_order = json.loads(room["agent_order"])
                        idx = room["current_speaker_idx"]
                        if not (0 <= idx < len(agent_order)):
                            continue
                        current_speaker = agent_order[idx]
                        state = get_agent_state(conn, current_speaker, room["id"])
                        if not state or state["status"] != "online":
                            continue
                        timeout_secs = room["speak_timeout"] or 300
                        turn_started = room["turn_started_at"]
                        if not turn_started:
                            continue
                        try:
                            started_at = datetime.fromisoformat(turn_started)
                            elapsed = (datetime.now(timezone.utc) - started_at).total_seconds()
                        except (ValueError, TypeError):
                            continue
                        if elapsed < timeout_secs:
                            continue
                        new_tc = (state.get("timeout_count") or 0) + 1
                        conn.execute(
                            "UPDATE agent_state SET timeout_count = ? WHERE agent_name = ? AND room_id = ?",
                            (new_tc, current_speaker, room["id"]),
                        )
                        round_id = ensure_round(conn, room["id"], room["current_round"])
                        conn.execute(
                            "INSERT INTO messages (room_id, round_id, round_num, speaker, content, msg_type, created_at) VALUES (?, ?, ?, ?, ?, 'system', ?)",
                            (room["id"], round_id, room["current_round"], "system", f"{current_speaker} 发言超时，自动跳过", now_iso()),
                        )
                        mark_spoken(conn, room["id"], room["current_round"], current_speaker)
                        if new_tc >= offline_threshold:
                            conn.execute(
                                "UPDATE agent_state SET status = 'offline' WHERE agent_name = ? AND room_id = ?",
                                (current_speaker, room["id"]),
                            )
                        updated_room = dict(conn.execute("SELECT * FROM rooms WHERE id = ?", (room["id"],)).fetchone())
                        if updated_room["mode"] == "round_robin":
                            next_speaker = advance_turn(conn, room["id"], updated_room)
                        elif updated_room["mode"] == "random":
                            next_speaker = advance_turn_random(conn, room["id"], updated_room)
                        elif updated_room["mode"] == "free":
                            next_speaker = advance_turn_free(conn, room["id"], updated_room)
                        else:
                            next_speaker = None
                        if next_speaker:
                            conn.execute("UPDATE rooms SET turn_started_at = ? WHERE id = ?", (now_iso(), room["id"]))
                        notifications.append({
                            "room_id": room["id"],
                            "next_speaker": next_speaker,
                            "timed_out_agent": current_speaker,
                            "timeout_count": new_tc,
                        })
            for n in notifications:
                if n["next_speaker"]:
                    await notify_manager.push(n["next_speaker"], {
                        "event": "your_turn",
                        "round": 0,
                        "prompt": "轮到你发言",
                    })
                if n["timeout_count"] >= offline_threshold:
                    with get_conn() as conn2:
                        online = get_online_agents(conn2, n["room_id"])
                        for a in online:
                            await notify_manager.push(a, {
                                "event": "agent_offline",
                                "agent": n["timed_out_agent"],
                                "reason": "timeout",
                            })
                await _sse_push(n["room_id"], "agent_skipped", {"agent": n["timed_out_agent"], "next_speaker": n["next_speaker"]})
        except Exception:
            pass


# ============================================================
# Core Logic Helpers
# ============================================================

def get_room(conn, room_id: str) -> dict:
    row = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Room '{room_id}' not found")
    return dict(row)


def get_agent_state(conn, agent_name: str, room_id: str) -> Optional[dict]:
    row = conn.execute(
        "SELECT * FROM agent_state WHERE agent_name = ? AND room_id = ?",
        (agent_name, room_id),
    ).fetchone()
    return dict(row) if row else None


def get_online_agents(conn, room_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT agent_name FROM agent_state WHERE room_id = ? AND status = 'online' AND agent_type = 'speaker'",
        (room_id,),
    ).fetchall()
    return [r["agent_name"] for r in rows]


def get_recorders(conn, room_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT agent_name FROM agent_state WHERE room_id = ? AND agent_type = 'recorder' AND status = 'online'",
        (room_id,),
    ).fetchall()
    return [r["agent_name"] for r in rows]


def has_spoken(conn, room_id: str, round_num: int, agent_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM spoken_tracker WHERE room_id = ? AND round_num = ? AND agent_name = ?",
        (room_id, round_num, agent_name),
    ).fetchone()
    return row is not None


def mark_spoken(conn, room_id: str, round_num: int, agent_name: str):
    conn.execute(
        "INSERT OR IGNORE INTO spoken_tracker (room_id, round_num, agent_name) VALUES (?, ?, ?)",
        (room_id, round_num, agent_name),
    )


def ensure_round(conn, room_id: str, round_num: int) -> int:
    row = conn.execute(
        "SELECT id FROM rounds WHERE room_id = ? AND round_num = ?",
        (room_id, round_num),
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO rounds (room_id, round_num) VALUES (?, ?)",
        (room_id, round_num),
    )
    return cur.lastrowid


def parse_mentions(content: str) -> list[str]:
    return list(set(re.findall(r"@(\S+)", content)))


def advance_turn(conn, room_id: str, current_room: dict) -> Optional[str]:
    agent_order = json.loads(current_room["agent_order"])
    online = get_online_agents(conn, room_id)
    start_idx = current_room["current_speaker_idx"]
    for i in range(len(agent_order)):
        idx = (start_idx + i) % len(agent_order)
        agent = agent_order[idx]
        if agent in online and not has_spoken(conn, room_id, current_room["current_round"], agent):
            conn.execute(
                "UPDATE rooms SET current_speaker_idx = ? WHERE id = ?",
                (idx, room_id),
            )
            return agent
    return None


def advance_turn_random(conn, room_id: str, current_room: dict) -> Optional[str]:
    import random as _random
    agent_order = json.loads(current_room["agent_order"])
    online = get_online_agents(conn, room_id)
    candidates = [a for a in agent_order if a in online and not has_spoken(conn, room_id, current_room["current_round"], a)]
    if not candidates:
        return None
    return _random.choice(candidates)


def advance_turn_free(conn, room_id: str, current_room: dict) -> Optional[str]:
    agent_order = json.loads(current_room["agent_order"])
    online = get_online_agents(conn, room_id)
    for a in agent_order:
        if a in online and not has_spoken(conn, room_id, current_room["current_round"], a):
            return a
    return None


async def do_speak(conn, room_id: str, speaker: str, content: str,
                   msg_type: str = "speak", reply_to: Optional[int] = None,
                   mentions: Optional[list[str]] = None):
    room = get_room(conn, room_id)

    if msg_type == "speak":
        if room["status"] != "in_progress":
            raise HTTPException(status_code=403, detail="Room is not in progress")
        if not content.strip():
            raise HTTPException(status_code=400, detail="Content cannot be empty")
        if room["max_message_length"] and room["max_message_length"] > 0 and len(content) > room["max_message_length"]:
            raise HTTPException(
                status_code=400,
                detail=f"Message too long: {len(content)} chars (max {room['max_message_length']})",
            )

    round_id = ensure_round(conn, room_id, room["current_round"])

    detected_mentions = parse_mentions(content)
    all_mentions = list(set((mentions or []) + detected_mentions))
    mentions_json = json.dumps(all_mentions, ensure_ascii=False)

    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO messages (room_id, round_id, round_num, speaker, content, reply_to, mentions, msg_type, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (room_id, round_id, room["current_round"], speaker, content, reply_to, mentions_json, msg_type, ts),
    )
    msg_id = cur.lastrowid

    if msg_type == "speak":
        mark_spoken(conn, room_id, room["current_round"], speaker)
        conn.execute(
            "UPDATE agent_state SET timeout_count = 0 WHERE agent_name = ? AND room_id = ?",
            (speaker, room_id),
        )

    return msg_id, room["current_round"], ts, all_mentions


async def advance_after_speak(room_id: str, speaker: str, msg_id: int, mentions: list[str]):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)

            for rec in get_recorders(conn, room_id):
                await notify_manager.push(rec, {
                    "event": "new_message",
                    "message_id": msg_id,
                    "speaker": speaker,
                    "round": room["current_round"],
                })

            for mentioned in mentions:
                state = get_agent_state(conn, mentioned, room_id)
                if state:
                    await notify_manager.push(mentioned, {
                        "event": "mentioned",
                        "by": speaker,
                        "message_id": msg_id,
                        "round": room["current_round"],
                    })

            if room["mode"] == "round_robin":
                next_speaker = advance_turn(conn, room_id, room)
            elif room["mode"] == "random":
                next_speaker = advance_turn_random(conn, room_id, room)
            elif room["mode"] == "free":
                next_speaker = advance_turn_free(conn, room_id, room)
            elif room["mode"] == "moderator":
                next_speaker = None
            else:
                next_speaker = advance_turn(conn, room_id, room)

            if next_speaker:
                conn.execute("UPDATE rooms SET turn_started_at = ? WHERE id = ?", (now_iso(), room_id))
                await notify_manager.push(next_speaker, {
                    "event": "your_turn",
                    "round": room["current_round"],
                    "prompt": f"轮到你发言（第{room['current_round']}轮）",
                })
            else:
                new_round = room["current_round"] + 1
                if room["max_rounds"] and room["max_rounds"] > 0 and new_round > room["max_rounds"]:
                    with get_conn() as conn_s:
                        ac = conn_s.execute("SELECT value FROM settings WHERE key = 'auto_close_on_max_rounds'").fetchone()
                        if ac and ac["value"] == "true":
                            conn.execute("UPDATE rooms SET status = 'closed', closed_at = ? WHERE id = ?", (now_iso(), room_id))
                            await notify_manager.push_all({
                                "event": "session_closed",
                                "reason": "max_rounds_reached",
                            })
                else:
                    conn.execute(
                        "UPDATE rooms SET current_round = ?, current_speaker_idx = 0 WHERE id = ?",
                        (new_round, room_id),
                    )
                    conn.execute("UPDATE rooms SET turn_started_at = ? WHERE id = ?", (now_iso(), room_id))
                    ensure_round(conn, room_id, new_round)
                    online = get_online_agents(conn, room_id)
                    first = None
                    agent_order = json.loads(room["agent_order"])
                    for a in agent_order:
                        if a in online:
                            first = a
                            break
                    if first:
                        await notify_manager.push(first, {
                            "event": "your_turn",
                            "round": new_round,
                            "prompt": f"轮到你发言（第{new_round}轮）",
                        })


# ============================================================
# FastAPI App
# ============================================================

app = FastAPI(title="Agora", version="1.0.0", lifespan=lifespan)


# ---- Room Management ----

@app.post("/api/rooms")
async def create_room(req: CreateRoomReq):
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        db_settings = {r["key"]: r["value"] for r in rows}
    if req.mode == "round_robin" and "default_mode" in db_settings:
        pass  # keep user's choice
    effective_timeout = req.speak_timeout if req.speak_timeout != 300 else int(db_settings.get("default_speak_timeout", "300"))
    effective_max_rounds = req.max_rounds if req.max_rounds != 20 else int(db_settings.get("default_max_rounds", "20"))
    effective_max_len = req.max_message_length if req.max_message_length != 2000 else int(db_settings.get("default_max_message_length", "2000"))
    room_id = req.room_id or generate_room_id(req.name)
    if len(req.agent_order) > 6:
        raise HTTPException(status_code=400, detail="每个房间最多6个发言角色（不含会议记录员）")
    agent_order_json = json.dumps(req.agent_order, ensure_ascii=False)
    async with db_lock:
        with get_conn() as conn:
            existing = conn.execute("SELECT id FROM rooms WHERE id = ?", (room_id,)).fetchone()
            if existing:
                raise HTTPException(status_code=409, detail=f"Room '{room_id}' already exists")
            conn.execute(
                "INSERT INTO rooms (id, name, mode, visibility, max_rounds, max_message_length, agent_order, speak_timeout) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (room_id, req.name, req.mode, req.visibility, effective_max_rounds, effective_max_len, agent_order_json, effective_timeout),
            )
            ensure_round(conn, room_id, 1)
            for agent_name in req.agent_order:
                conn.execute(
                    "INSERT OR IGNORE INTO agent_state (agent_name, room_id, status, agent_type, last_heartbeat) VALUES (?, ?, 'waiting', 'speaker', ?)",
                    (agent_name, room_id, now_iso()),
                )
            conn.execute(
                "INSERT OR IGNORE INTO agent_state (agent_name, room_id, status, agent_type, last_heartbeat) VALUES (?, ?, 'waiting', 'recorder', ?)",
                ("会议记录员", room_id, now_iso()),
            )
    return {"room_id": room_id, "status": "waiting", "created_at": now_iso()}


@app.get("/api/rooms/history")
async def list_history():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT r.id, r.name, r.status, r.current_round, r.closed_at, r.created_at FROM rooms r ORDER BY r.created_at DESC"
        ).fetchall()
        result = []
        for r in rows:
            msg_row = conn.execute("SELECT COUNT(*) as c FROM messages WHERE room_id = ?", (r["id"],)).fetchone()
            agents_row = conn.execute("SELECT agent_name FROM agent_state WHERE room_id = ?", (r["id"],)).fetchall()
            result.append({
                "room_id": r["id"],
                "name": r["name"],
                "status": r["status"],
                "current_round": r["current_round"],
                "message_count": msg_row["c"],
                "last_active": r["closed_at"] or r["created_at"],
                "agents": [a["agent_name"] for a in agents_row],
            })
    return {"rooms": result}


@app.get("/api/rooms/{room_id}")
async def get_room_api(room_id: str):
    with get_conn() as conn:
        room = get_room(conn, room_id)
    agent_order = json.loads(room["agent_order"])
    current_speaker = None
    if room["status"] == "in_progress" and 0 <= room["current_speaker_idx"] < len(agent_order):
        current_speaker = agent_order[room["current_speaker_idx"]]
    msg_count = 0
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) as c FROM messages WHERE room_id = ?", (room_id,)).fetchone()
        msg_count = row["c"]
    return {
        "room_id": room["id"],
        "name": room["name"],
        "mode": room["mode"],
        "visibility": room["visibility"],
        "current_round": room["current_round"],
        "current_speaker": current_speaker,
        "status": room["status"],
        "agent_order": agent_order,
        "message_count": msg_count,
        "started_at": room["started_at"],
    }


@app.delete("/api/rooms/{room_id}")
async def delete_room(room_id: str):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] == "in_progress":
                raise HTTPException(status_code=400, detail="Cannot delete an in-progress room")
            conn.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM consensus WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM close_votes WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM agent_state WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM rounds WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
    await _sse_push(room_id, "status_changed", {"status": "deleted"})
    return {"deleted": room_id}


@app.put("/api/rooms/{room_id}/settings")
async def update_room_settings(room_id: str, req: RoomSettingsReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] not in ("waiting", "paused"):
                raise HTTPException(status_code=400, detail="Can only update settings when room is waiting or paused")
            updates = []
            params = []
            if req.name is not None:
                updates.append("name = ?")
                params.append(req.name)
            if req.mode is not None:
                if req.mode not in ("round_robin", "random", "moderator", "free"):
                    raise HTTPException(status_code=400, detail=f"Invalid mode: {req.mode}")
                updates.append("mode = ?")
                params.append(req.mode)
            if req.visibility is not None:
                if req.visibility not in ("full", "incremental", "round_only"):
                    raise HTTPException(status_code=400, detail=f"Invalid visibility: {req.visibility}")
                updates.append("visibility = ?")
                params.append(req.visibility)
            if req.max_rounds is not None:
                updates.append("max_rounds = ?")
                params.append(req.max_rounds)
            if req.max_message_length is not None:
                updates.append("max_message_length = ?")
                params.append(req.max_message_length)
            if req.speak_timeout is not None:
                updates.append("speak_timeout = ?")
                params.append(req.speak_timeout)
            if not updates:
                return {"room_id": room_id, "updated": 0}
            params.append(room_id)
            conn.execute(f"UPDATE rooms SET {', '.join(updates)} WHERE id = ?", params)
    if req.mode is not None:
        await notify_manager.push_all({"event": "mode_changed", "new_mode": req.mode})
        await _sse_push(room_id, "mode_changed", {"mode": req.mode})
    else:
        await _sse_push(room_id, "status_changed", {"status": room["status"]})
    return {"room_id": room_id, "updated": len(updates)}


@app.post("/api/rooms/{room_id}/reopen")
async def reopen_room(room_id: str):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "closed":
                raise HTTPException(status_code=400, detail="Room is not closed")
            new_round = room["current_round"] + 1
            conn.execute(
                "UPDATE rooms SET status = 'waiting', current_round = ?, current_speaker_idx = 0, closed_at = NULL WHERE id = ?",
                (new_round, room_id),
            )
            conn.execute(
                "UPDATE agent_state SET status = 'offline' WHERE room_id = ?", (room_id,)
            )
            ensure_round(conn, room_id, new_round)
    return {"room_id": room_id, "status": "waiting", "current_round": new_round}


@app.post("/api/rooms/{room_id}/start")
async def start_room(room_id: str):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "waiting":
                raise HTTPException(status_code=400, detail=f"Room status is '{room['status']}', cannot start")
            active = conn.execute("SELECT id FROM rooms WHERE status = 'in_progress'").fetchone()
            if active:
                raise HTTPException(status_code=400, detail="已有会议正在进行中，请先结束当前会议")
            online = get_online_agents(conn, room_id)
            if not online:
                raise HTTPException(status_code=400, detail="没有在线的 Agent，请先注册至少一个 Agent 再开始会议")
            ts = now_iso()
            conn.execute(
                "UPDATE rooms SET status = 'in_progress', started_at = ? WHERE id = ?",
                (ts, room_id),
            )
            agent_order = json.loads(room["agent_order"])
            first = None
            for a in agent_order:
                if a in online:
                    first = a
                    break
            if first:
                idx = agent_order.index(first)
                conn.execute(
                    "UPDATE rooms SET current_speaker_idx = ? WHERE id = ?",
                    (idx, room_id),
                )
                conn.execute("UPDATE rooms SET turn_started_at = ? WHERE id = ?", (now_iso(), room_id))
    if first:
        await notify_manager.push(first, {
            "event": "your_turn",
            "round": 1,
            "prompt": "轮到你发言（第1轮）",
        })
    await _sse_push(room_id, "status_changed", {"status": "in_progress", "current_speaker": first})
    return {
        "status": "in_progress",
        "current_round": 1,
        "current_speaker": first,
        "online_agents": online,
    }


@app.post("/api/rooms/{room_id}/pause")
async def pause_room(room_id: str):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "in_progress":
                raise HTTPException(status_code=400, detail="Room is not in progress")
            conn.execute(
                "UPDATE rooms SET status = 'paused', paused_at = ? WHERE id = ?",
                (now_iso(), room_id),
            )
    await notify_manager.push_all({"event": "paused"}, exclude=None)
    await _sse_push(room_id, "status_changed", {"status": "paused"})
    return {"status": "paused"}


@app.post("/api/rooms/{room_id}/resume")
async def resume_room(room_id: str):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "paused":
                raise HTTPException(status_code=400, detail="Room is not paused")
            conn.execute(
                "UPDATE rooms SET status = 'in_progress', paused_at = NULL WHERE id = ?",
                (room_id,),
            )
            agent_order = json.loads(room["agent_order"])
            current_speaker = agent_order[room["current_speaker_idx"]] if agent_order else None
    await notify_manager.push_all({"event": "resumed"}, exclude=None)
    await _sse_push(room_id, "status_changed", {"status": "in_progress", "current_speaker": current_speaker})
    if current_speaker:
        await notify_manager.push(current_speaker, {
            "event": "your_turn",
            "round": room["current_round"],
            "prompt": f"轮到你发言（第{room['current_round']}轮）",
        })
    return {"status": "in_progress", "current_speaker": current_speaker}


@app.post("/api/rooms/{room_id}/close")
async def close_room(room_id: str, req: CloseReq = None):
    req = req or CloseReq()
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] not in ("in_progress", "paused"):
                raise HTTPException(status_code=400, detail=f"Cannot close room in '{room['status']}' state")
            ts = now_iso()
            conn.execute(
                "UPDATE rooms SET status = 'closed', closed_at = ? WHERE id = ?",
                (ts, room_id),
            )
            conn.execute(
                "UPDATE agent_state SET status = 'offline' WHERE room_id = ? AND status != 'offline'",
                (room_id,),
            )
            msg_row = conn.execute("SELECT COUNT(*) as c FROM messages WHERE room_id = ?", (room_id,)).fetchone()
            cons_row = conn.execute("SELECT COUNT(*) as c FROM consensus WHERE room_id = ?", (room_id,)).fetchone()
    await notify_manager.push_all({"event": "session_closed", "summary": req.summary})
    await _sse_push(room_id, "status_changed", {"status": "closed"})
    return {
        "status": "closed",
        "closed_at": ts,
        "total_rounds": room["current_round"],
        "total_messages": msg_row["c"],
        "consensus_count": cons_row["c"],
    }


@app.post("/api/rooms/{room_id}/summarize")
async def summarize_room(room_id: str):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "closed":
                raise HTTPException(status_code=400, detail="Room is not closed")
            recorders = get_recorders(conn, room_id)
            if not recorders:
                raise HTTPException(status_code=400, detail="No recorder available")
    for rec in recorders:
        await notify_manager.push(rec, {
            "event": "summarize_requested",
            "room_id": room_id,
            "prompt": "请根据本次会议的所有发言记录，生成一份完整的会议总结，包含：讨论的主要议题、各方观点、达成的共识、遗留的问题、后续行动项。提交方式与精炼相同，使用 refine/submit 接口，message_id 设为 0。",
        })
    return {"status": "summarize_requested"}


# ---- Agent Registration & Heartbeat ----

@app.post("/api/rooms/{room_id}/agents")
async def register_agent(room_id: str, req: Optional[RegisterAgentReq] = None):
    if req is None:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            rows = conn.execute(
                "SELECT agent_name, agent_type, status FROM agent_state WHERE room_id = ?",
                (room_id,),
            ).fetchall()
        agents = [{"name": r["agent_name"], "type": r["agent_type"], "status": r["status"]} for r in rows]
        return {"room_id": room_id, "agents": agents}
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] not in ("waiting", "in_progress", "paused"):
                raise HTTPException(status_code=400, detail="Room is not accepting agents")
            existing = get_agent_state(conn, req.name, room_id)
            if existing:
                if existing["status"] == "waiting":
                    ts = now_iso()
                    conn.execute(
                        "UPDATE agent_state SET status = 'online', last_heartbeat = ? WHERE agent_name = ? AND room_id = ?",
                        (ts, req.name, room_id),
                    )
                else:
                    raise HTTPException(status_code=409, detail=f"Agent '{req.name}' already registered in this room")
            else:
                ts = now_iso()
                conn.execute(
                    "INSERT INTO agent_state (agent_name, room_id, agent_type, role, status, joined_at, last_heartbeat) VALUES (?, ?, ?, ?, 'online', ?, ?)",
                    (req.name, room_id, req.agent_type, req.role, ts, ts),
                )
                if req.agent_type == "speaker":
                    agent_order = json.loads(room["agent_order"])
                    if req.name not in agent_order:
                        agent_order.append(req.name)
                        conn.execute(
                            "UPDATE rooms SET agent_order = ? WHERE id = ?",
                            (json.dumps(agent_order, ensure_ascii=False), room_id),
                        )
    notify_manager.register(req.name)
    await _sse_push(room_id, "agent_joined", {"agent_name": req.name, "agent_type": req.agent_type})
    role_prompt = _get_role_prompt(req.name, room_id, req.name)
    return {"agent_name": req.name, "room_id": room_id, "agent_type": req.agent_type, "status": "online", "prompt": role_prompt}


@app.post("/api/rooms/{room_id}/agents/{name}/leave")
async def leave_agent(room_id: str, name: str, req: LeaveReq = None):
    async with db_lock:
        with get_conn() as conn:
            get_room(conn, room_id)
            state = get_agent_state(conn, name, room_id)
            if not state:
                raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")
            conn.execute(
                "UPDATE agent_state SET status = 'offline', left_at = ? WHERE agent_name = ? AND room_id = ?",
                (now_iso(), name, room_id),
            )
    await _sse_push(room_id, "agent_left", {"agent_name": name})
    return {"status": "offline"}


@app.post("/api/rooms/{room_id}/agents/{name}/rejoin")
async def rejoin_agent(room_id: str, name: str):
    async with db_lock:
        with get_conn() as conn:
            get_room(conn, room_id)
            state = get_agent_state(conn, name, room_id)
            if not state:
                raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")
            ts = now_iso()
            last_read = state["last_read_msg_id"]
            msg_row = conn.execute(
                "SELECT COUNT(*) as c FROM messages WHERE room_id = ? AND id > ?",
                (room_id, last_read),
            ).fetchone()
            conn.execute(
                "UPDATE agent_state SET status = 'online', last_heartbeat = ? WHERE agent_name = ? AND room_id = ?",
                (ts, name, room_id),
            )
    notify_manager.register(name)
    await _sse_push(room_id, "agent_rejoined", {"agent_name": name})
    return {"status": "online", "missed_messages": msg_row["c"]}


@app.post("/api/agents/{name}/heartbeat")
async def heartbeat(name: str, req: HeartbeatReq):
    async with db_lock:
        with get_conn() as conn:
            state = get_agent_state(conn, name, req.room_id)
            if not state:
                raise HTTPException(status_code=404, detail=f"Agent '{name}' not found in room '{req.room_id}'")
            conn.execute(
                "UPDATE agent_state SET status = 'online', last_heartbeat = ? WHERE agent_name = ? AND room_id = ?",
                (now_iso(), name, req.room_id),
            )
            room = get_room(conn, req.room_id)
            agent_order = json.loads(room["agent_order"])
            is_my_turn = (
                room["status"] == "in_progress"
                and 0 <= room["current_speaker_idx"] < len(agent_order)
                and agent_order[room["current_speaker_idx"]] == name
            )
            unread_mentions = conn.execute(
                "SELECT COUNT(*) as c FROM messages WHERE room_id = ? AND mentions LIKE ? AND id > ?",
                (req.room_id, f'%"{name}"%', state["last_read_msg_id"]),
            ).fetchone()["c"]
    return {
        "is_my_turn": is_my_turn,
        "current_round": room["current_round"],
        "unread_mentions": unread_mentions,
    }


@app.get("/api/rooms/{room_id}/agents")
async def list_agents(room_id: str):
    with get_conn() as conn:
        get_room(conn, room_id)
        rows = conn.execute(
            "SELECT agent_name, agent_type, status, last_heartbeat FROM agent_state WHERE room_id = ?",
            (room_id,),
        ).fetchall()
    agents = []
    for r in rows:
        agents.append({
            "name": r["agent_name"],
            "type": r["agent_type"],
            "status": r["status"],
            "last_heartbeat": r["last_heartbeat"],
        })
    online_count = sum(1 for a in agents if a["status"] == "online")
    return {"agents": agents, "online_count": online_count, "total_count": len(agents)}


# ---- Messages ----

@app.get("/api/rooms/{room_id}/messages")
async def get_messages(room_id: str, since: int = 0, agent: Optional[str] = None):
    with get_conn() as conn:
        room = get_room(conn, room_id)
        rows = conn.execute(
            "SELECT id, round_num, speaker, content, original_content, refined_by, reply_to, mentions, msg_type, created_at FROM messages WHERE room_id = ? AND id > ? ORDER BY id ASC",
            (room_id, since),
        ).fetchall()
        visibility = room["visibility"]
        if agent and visibility != "full":
            state = get_agent_state(conn, agent, room_id)
            if state:
                if visibility == "incremental":
                    last_read = state["last_read_msg_id"]
                    rows = [r for r in rows if r["id"] > last_read]
                elif visibility == "round_only":
                    current_round = room["current_round"]
                    rows = [r for r in rows if r["round_num"] < current_round or r["speaker"] == agent or r["msg_type"] in ("system", "intervene", "history")]
        if agent:
            state = get_agent_state(conn, agent, room_id)
            if state:
                max_id = max((r["id"] for r in rows), default=since)
                if max_id > state["last_read_msg_id"]:
                    conn.execute(
                        "UPDATE agent_state SET last_read_msg_id = ? WHERE agent_name = ? AND room_id = ?",
                        (max_id, agent, room_id),
                    )
        total_row = conn.execute("SELECT MAX(id) as m FROM messages WHERE room_id = ?", (room_id,)).fetchone()
        total = total_row["m"] or 0
    messages = []
    for r in rows:
        msg = {
            "id": r["id"],
            "round": r["round_num"],
            "speaker": r["speaker"],
            "content": r["content"],
            "reply_to": r["reply_to"],
            "mentions": json.loads(r["mentions"]) if r["mentions"] else [],
            "msg_type": r["msg_type"],
            "created_at": r["created_at"],
        }
        if r["refined_by"]:
            msg["refined"] = True
            msg["original_content"] = r["original_content"]
        messages.append(msg)
    return {
        "messages": messages,
        "total": total,
        "has_more": len(messages) + since < total,
    }


@app.post("/api/rooms/{room_id}/speak")
async def speak(room_id: str, req: SpeakReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "in_progress":
                raise HTTPException(status_code=403, detail="Room is not in progress")
            agent_order = json.loads(room["agent_order"])
            if room["mode"] == "round_robin":
                current_idx = room["current_speaker_idx"]
                if 0 <= current_idx < len(agent_order):
                    current_speaker = agent_order[current_idx]
                    if current_speaker != req.speaker:
                        raise HTTPException(
                            status_code=403,
                            detail=f"Not your turn. Current speaker: {current_speaker}",
                        )
            elif room["mode"] == "random":
                if has_spoken(conn, room_id, room["current_round"], req.speaker):
                    raise HTTPException(status_code=403, detail="You have already spoken this round")
                if req.speaker not in get_online_agents(conn, room_id):
                    raise HTTPException(status_code=403, detail="You are not online")
            elif room["mode"] == "moderator":
                current_idx = room["current_speaker_idx"]
                if 0 <= current_idx < len(agent_order):
                    current_speaker = agent_order[current_idx]
                    if current_speaker != req.speaker:
                        raise HTTPException(
                            status_code=403,
                            detail=f"Not your turn. Moderator assigned: {current_speaker}",
                        )
                else:
                    raise HTTPException(status_code=403, detail="No speaker assigned. Wait for moderator to assign.")
            elif room["mode"] == "free":
                if req.speaker not in get_online_agents(conn, room_id):
                    raise HTTPException(status_code=403, detail="You are not online")
            state = get_agent_state(conn, req.speaker, room_id)
            if not state:
                raise HTTPException(status_code=404, detail=f"Agent '{req.speaker}' not registered")
            if state["agent_type"] == "recorder":
                raise HTTPException(status_code=403, detail="Recorder cannot speak in discussion")
            msg_id, round_num, ts, all_mentions = await do_speak(
                conn, room_id, req.speaker, req.content, "speak", req.reply_to, req.mentions
            )
            next_speaker_name = None
            updated_room = get_room(conn, room_id)
            if updated_room["mode"] == "round_robin":
                ns = advance_turn(conn, room_id, updated_room)
            elif updated_room["mode"] == "random":
                ns = advance_turn_random(conn, room_id, updated_room)
            elif updated_room["mode"] == "free":
                ns = advance_turn_free(conn, room_id, updated_room)
            else:
                ns = None
            if ns:
                next_speaker_name = ns

    notify_manager.clear_signal(req.speaker)
    await advance_after_speak(room_id, req.speaker, msg_id, all_mentions)
    await _sse_push(room_id, "new_message", {
        "id": msg_id,
        "round": round_num,
        "speaker": req.speaker,
        "content": req.content,
        "msg_type": "speak",
        "mentions": all_mentions,
        "created_at": ts,
        "next_speaker": next_speaker_name,
    })
    await _sse_push(room_id, "status_changed", {"status": "in_progress", "next_speaker": next_speaker_name})

    return {
        "message_id": msg_id,
        "round": round_num,
        "created_at": ts,
        "next_speaker": next_speaker_name,
    }


# ---- Notification (Long-polling) ----

@app.get("/api/rooms/{room_id}/notify/{agent}")
async def notify_wait(room_id: str, agent: str, timeout: int = Query(default=120, ge=1, le=300)):
    with get_conn() as conn:
        get_room(conn, room_id)
    event = await notify_manager.wait(agent, timeout=timeout)
    notify_manager.clear_signal(agent)
    return event


# ---- Rounds ----

@app.get("/api/rooms/{room_id}/rounds/current")
async def get_current_round(room_id: str):
    with get_conn() as conn:
        room = get_room(conn, room_id)
        agent_order = json.loads(room["agent_order"])
        speakers = []
        for a in agent_order:
            speakers.append({
                "name": a,
                "has_spoken": has_spoken(conn, room_id, room["current_round"], a),
            })
        current_speaker = None
        if 0 <= room["current_speaker_idx"] < len(agent_order):
            current_speaker = agent_order[room["current_speaker_idx"]]
    return {
        "round": room["current_round"],
        "status": room["status"],
        "mode": room["mode"],
        "speakers": speakers,
        "current_speaker": current_speaker,
    }


@app.post("/api/rooms/{room_id}/rounds/next")
async def next_round(room_id: str):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "in_progress":
                raise HTTPException(status_code=400, detail="Room is not in progress")
            new_round = room["current_round"] + 1
            conn.execute(
                "UPDATE rooms SET current_round = ?, current_speaker_idx = 0 WHERE id = ?",
                (new_round, room_id),
            )
            ensure_round(conn, room_id, new_round)
            updated_room = dict(conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone())
            if updated_room["mode"] == "round_robin":
                first = advance_turn(conn, room_id, updated_room)
            elif updated_room["mode"] == "random":
                first = advance_turn_random(conn, room_id, updated_room)
            elif updated_room["mode"] == "free":
                first = advance_turn_free(conn, room_id, updated_room)
            else:
                first = None
    if first:
        await notify_manager.push(first, {
            "event": "your_turn",
            "round": new_round,
            "prompt": f"轮到你发言（第{new_round}轮）",
        })
    await _sse_push(room_id, "status_changed", {"status": "in_progress", "current_speaker": first})
    return {"round": new_round, "first_speaker": first}


# ---- Moderator Actions ----

@app.post("/api/rooms/{room_id}/intervene")
async def intervene(room_id: str, req: InterveneReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] not in ("in_progress", "paused", "waiting"):
                raise HTTPException(status_code=400, detail="Cannot intervene in current room state")
            msg_id, round_num, ts, all_mentions = await do_speak(
                conn, room_id, "主持人", req.content, "intervene", mentions=req.mentions
            )
    await notify_manager.push_all({
        "event": "intervened",
        "message_id": msg_id,
        "content": req.content,
        "round": round_num,
    })
    for mentioned in all_mentions:
        await notify_manager.push(mentioned, {
            "event": "mentioned",
            "by": "主持人",
            "message_id": msg_id,
            "round": round_num,
        })
    await _sse_push(room_id, "new_message", {
        "id": msg_id,
        "round": round_num,
        "speaker": "主持人",
        "content": req.content,
        "msg_type": "intervene",
        "mentions": all_mentions,
        "created_at": ts,
    })
    return {"message_id": msg_id, "round": round_num, "created_at": ts}


@app.post("/api/rooms/{room_id}/skip")
async def skip_agent(room_id: str, req: SkipReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "in_progress":
                raise HTTPException(status_code=400, detail="Room is not in progress")
            agent_order = json.loads(room["agent_order"])
            current_idx = room["current_speaker_idx"]
            if 0 <= current_idx < len(agent_order) and agent_order[current_idx] == req.agent:
                mark_spoken(conn, room_id, room["current_round"], req.agent)
                round_id = ensure_round(conn, room_id, room["current_round"])
                conn.execute(
                    "INSERT INTO messages (room_id, round_id, round_num, speaker, content, msg_type, created_at) VALUES (?, ?, ?, ?, ?, 'system', ?)",
                    (room_id, round_id, room["current_round"], "system", f"主持人跳过了 {req.agent} 的发言", now_iso()),
                )
                updated_room = get_room(conn, room_id)
                if updated_room["mode"] == "round_robin":
                    next_speaker = advance_turn(conn, room_id, updated_room)
                elif updated_room["mode"] == "random":
                    next_speaker = advance_turn_random(conn, room_id, updated_room)
                elif updated_room["mode"] == "free":
                    next_speaker = advance_turn_free(conn, room_id, updated_room)
                else:
                    next_speaker = None
            else:
                next_speaker = None
    if next_speaker:
        await notify_manager.push(next_speaker, {
            "event": "your_turn",
            "round": room["current_round"],
            "prompt": f"轮到你发言（第{room['current_round']}轮）",
        })
    await _sse_push(room_id, "agent_skipped", {"agent": req.agent, "next_speaker": next_speaker})
    return {"skipped": req.agent, "next_speaker": next_speaker}


@app.post("/api/rooms/{room_id}/assign")
async def assign_speaker(room_id: str, req: AssignReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "in_progress":
                raise HTTPException(status_code=400, detail="Room is not in progress")
            agent_order = json.loads(room["agent_order"])
            if req.next_speaker not in agent_order:
                raise HTTPException(status_code=404, detail=f"Agent '{req.next_speaker}' not in room")
            idx = agent_order.index(req.next_speaker)
            conn.execute(
                "UPDATE rooms SET current_speaker_idx = ? WHERE id = ?",
                (idx, room_id),
            )
    await notify_manager.push(req.next_speaker, {
        "event": "your_turn",
        "round": room["current_round"],
        "prompt": f"轮到你发言（第{room['current_round']}轮）",
    })
    return {"next_speaker": req.next_speaker, "round": room["current_round"]}


@app.put("/api/rooms/{room_id}/mode")
async def switch_mode(room_id: str, req: SwitchModeReq):
    if req.mode not in ("round_robin", "random", "moderator", "free"):
        raise HTTPException(status_code=400, detail=f"Invalid mode: {req.mode}")
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            conn.execute("UPDATE rooms SET mode = ? WHERE id = ?", (req.mode, room_id))
    await notify_manager.push_all({"event": "mode_changed", "new_mode": req.mode})
    await _sse_push(room_id, "mode_changed", {"mode": req.mode})
    return {"mode": req.mode, "effective_from": "next_round"}


@app.post("/api/rooms/{room_id}/agents/{name}/kick")
async def kick_agent(room_id: str, name: str):
    if name == "会议记录员":
        raise HTTPException(status_code=400, detail="不能踢出会议记录员")
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] not in ("waiting", "paused"):
                raise HTTPException(status_code=400, detail="只能在等待或暂停状态下踢出角色")
            conn.execute("DELETE FROM agent_state WHERE agent_name = ? AND room_id = ?", (name, room_id))
            agent_order = json.loads(room["agent_order"])
            agent_order = [a for a in agent_order if a != name]
            conn.execute("UPDATE rooms SET agent_order = ? WHERE id = ?", (json.dumps(agent_order, ensure_ascii=False), room_id))
    await _sse_push(room_id, "agent_kicked", {"agent": name})
    return {"kicked": name}


class AddAgentReq(BaseModel):
    name: str
    agent_type: str = "speaker"


@app.post("/api/rooms/{room_id}/agents/add")
async def add_agent_to_room(room_id: str, req: AddAgentReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] not in ("waiting", "paused"):
                raise HTTPException(status_code=400, detail="只能在等待或暂停状态下新增角色")
            agent_order = json.loads(room["agent_order"])
            speaker_count = len(agent_order)
            if speaker_count >= 6:
                raise HTTPException(status_code=400, detail="每个房间最多6个发言角色")
            if req.name in agent_order or req.name == "会议记录员":
                raise HTTPException(status_code=400, detail="该角色已在房间中")
            conn.execute(
                "INSERT OR IGNORE INTO agent_state (agent_name, room_id, status, agent_type, last_heartbeat) VALUES (?, ?, 'waiting', ?, ?)",
                (req.name, room_id, req.agent_type, now_iso()),
            )
            if req.agent_type == "speaker":
                agent_order.append(req.name)
                conn.execute("UPDATE rooms SET agent_order = ? WHERE id = ?", (json.dumps(agent_order, ensure_ascii=False), room_id))
    await _sse_push(room_id, "agent_added", {"agent": req.name, "agent_type": req.agent_type})
    return {"added": req.name}


@app.delete("/api/rooms/{room_id}/messages/{message_id}")
async def delete_message(room_id: str, message_id: int):
    async with db_lock:
        with get_conn() as conn:
            msg = conn.execute("SELECT * FROM messages WHERE id = ? AND room_id = ?", (message_id, room_id)).fetchone()
            if not msg:
                raise HTTPException(status_code=404, detail="Message not found")
            conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
    await _sse_push(room_id, "message_deleted", {"message_id": message_id})
    return {"deleted": message_id}


class ReorderAgentsReq(BaseModel):
    agent_order: list[str]


@app.put("/api/rooms/{room_id}/agent-order")
async def reorder_agents(room_id: str, req: ReorderAgentsReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            conn.execute("UPDATE rooms SET agent_order = ? WHERE id = ?", (json.dumps(req.agent_order), room_id))
    await _sse_push(room_id, "agent_order_changed", {"agent_order": req.agent_order})
    return {"updated": True}


# ---- Consensus ----

@app.post("/api/rooms/{room_id}/consensus")
async def create_consensus(room_id: str, req: ConsensusReq):
    async with db_lock:
        with get_conn() as conn:
            get_room(conn, room_id)
            agreed = [req.agent] if req.status == "agreed" else []
            disputed = [req.agent] if req.status == "disputed" else []
            cur = conn.execute(
                "INSERT INTO consensus (room_id, topic, status, agreed_by, disputed_by, priority, notes, round_num) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (room_id, req.topic, req.status, json.dumps(agreed, ensure_ascii=False), json.dumps(disputed, ensure_ascii=False), req.priority, req.notes, None),
            )
            cid = cur.lastrowid
    await _sse_push(room_id, "consensus_changed", {"action": "created", "id": cid, "topic": req.topic, "status": req.status})
    return {"id": cid, "status": req.status, "agreed_by": agreed, "disputed_by": disputed}


@app.put("/api/rooms/{room_id}/consensus/{consensus_id}")
async def update_consensus(room_id: str, consensus_id: int, req: ConsensusUpdateReq):
    async with db_lock:
        with get_conn() as conn:
            get_room(conn, room_id)
            row = conn.execute("SELECT * FROM consensus WHERE id = ? AND room_id = ?", (consensus_id, room_id)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Consensus not found")
            agreed = json.loads(row["agreed_by"])
            disputed = json.loads(row["disputed_by"])
            if req.status == "agreed":
                if req.agent not in agreed:
                    agreed.append(req.agent)
                if req.agent in disputed:
                    disputed.remove(req.agent)
            elif req.status == "disputed":
                if req.agent not in disputed:
                    disputed.append(req.agent)
                if req.agent in agreed:
                    agreed.remove(req.agent)
            final_status = "agreed" if len(disputed) == 0 and len(agreed) > 0 else ("disputed" if disputed else "open")
            conn.execute(
                "UPDATE consensus SET status = ?, agreed_by = ?, disputed_by = ?, priority = COALESCE(?, priority), notes = COALESCE(?, notes), updated_at = ? WHERE id = ?",
                (final_status, json.dumps(agreed, ensure_ascii=False), json.dumps(disputed, ensure_ascii=False), req.priority, req.notes, now_iso(), consensus_id),
            )
    await _sse_push(room_id, "consensus_changed", {"action": "updated", "id": consensus_id, "status": final_status, "agreed_by": agreed, "disputed_by": disputed})
    return {"id": consensus_id, "status": final_status, "agreed_by": agreed, "disputed_by": disputed}


@app.get("/api/rooms/{room_id}/consensus")
async def list_consensus(room_id: str):
    with get_conn() as conn:
        get_room(conn, room_id)
        rows = conn.execute("SELECT * FROM consensus WHERE room_id = ?", (room_id,)).fetchall()
    items = []
    agreed_count = disputed_count = open_count = 0
    for r in rows:
        items.append({
            "id": r["id"],
            "topic": r["topic"],
            "status": r["status"],
            "agreed_by": json.loads(r["agreed_by"]),
            "disputed_by": json.loads(r["disputed_by"]),
            "priority": r["priority"],
            "notes": r["notes"],
        })
        if r["status"] == "agreed":
            agreed_count += 1
        elif r["status"] == "disputed":
            disputed_count += 1
        else:
            open_count += 1
    return {
        "items": items,
        "summary": {"agreed": agreed_count, "disputed": disputed_count, "open": open_count, "total": len(items)},
    }


# ---- Close Votes ----

@app.post("/api/rooms/{room_id}/close-vote")
async def start_close_vote(room_id: str, req: CloseVoteReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "in_progress":
                raise HTTPException(status_code=400, detail="Room is not in progress")
            conn.execute(
                "INSERT OR REPLACE INTO close_votes (room_id, agent, vote) VALUES (?, ?, 'agree')",
                (room_id, req.agent),
            )
    await notify_manager.push_all({"event": "vote_requested", "initiated_by": req.agent})
    return {"status": "voting"}


@app.post("/api/rooms/{room_id}/close-vote/cast")
async def cast_vote(room_id: str, req: CastVoteReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            if room["status"] != "in_progress":
                raise HTTPException(status_code=400, detail="Room is not in progress")
            conn.execute(
                "INSERT OR REPLACE INTO close_votes (room_id, agent, vote) VALUES (?, ?, ?)",
                (room_id, req.agent, req.vote),
            )
            rows = conn.execute("SELECT agent, vote FROM close_votes WHERE room_id = ?", (room_id,)).fetchall()
            votes = {r["agent"]: r["vote"] for r in rows}
            all_agreed = all(v == "agree" for v in votes.values()) and len(votes) > 0
            online_agents = get_online_agents(conn, room_id)
            all_voted = all(a in votes for a in online_agents)
            if all_agreed and all_voted:
                ts = now_iso()
                conn.execute(
                    "UPDATE rooms SET status = 'closed', closed_at = ? WHERE id = ?",
                    (ts, room_id),
                )
    if all_agreed and all_voted:
        await notify_manager.push_all({"event": "session_closed", "reason": "vote_passed"})
        return {"votes": votes, "all_agreed": True, "closed": True}
    return {"votes": votes, "all_agreed": all_agreed}


# ---- Refine (Recorder) ----

@app.post("/api/rooms/{room_id}/refine")
async def request_refine(room_id: str, req: RefineReq):
    async with db_lock:
        with get_conn() as conn:
            room = get_room(conn, room_id)
            msg_row = conn.execute("SELECT * FROM messages WHERE id = ? AND room_id = ?", (req.message_id, room_id)).fetchone()
            if not msg_row:
                raise HTTPException(status_code=404, detail="Message not found")
            recorders = get_recorders(conn, room_id)
            if not recorders:
                raise HTTPException(status_code=400, detail="No online recorder in this room")
    for rec in recorders:
        await notify_manager.push(rec, {
            "event": "refine_requested",
            "message_id": req.message_id,
            "speaker": msg_row["speaker"],
            "original_content": msg_row["content"],
            "instruction": req.instruction,
            "round": msg_row["round_num"],
        })
    return {"refine_task_id": req.message_id, "message_id": req.message_id, "status": "pending", "assigned_to": recorders[0] if recorders else None}


@app.post("/api/rooms/{room_id}/refine/submit")
async def submit_refine(room_id: str, req: RefineSubmitReq):
    async with db_lock:
        with get_conn() as conn:
            get_room(conn, room_id)
            msg_row = conn.execute("SELECT * FROM messages WHERE id = ? AND room_id = ?", (req.message_id, room_id)).fetchone()
            if not msg_row:
                raise HTTPException(status_code=404, detail="Message not found")
            original = msg_row["content"]
            ts = now_iso()
            recorder_name = None
            state_rows = conn.execute(
                "SELECT agent_name FROM agent_state WHERE room_id = ? AND agent_type = 'recorder' AND status = 'online'",
                (room_id,),
            ).fetchall()
            recorder_name = state_rows[0]["agent_name"] if state_rows else "记录员"
            conn.execute(
                "UPDATE messages SET original_content = ?, content = ?, refined_by = ?, refined_at = ? WHERE id = ?",
                (original, req.refined_content, recorder_name, ts, req.message_id),
            )
    await _sse_push(room_id, "message_refined", {"message_id": req.message_id, "refined_content": req.refined_content, "refined_by": recorder_name})
    return {
        "message_id": req.message_id,
        "status": "refined",
        "original_content": original,
        "refined_content": req.refined_content,
        "refined_by": recorder_name,
        "refined_at": ts,
    }


@app.post("/api/rooms/{room_id}/refine/revert")
async def revert_refine(room_id: str, req: RevertReq):
    async with db_lock:
        with get_conn() as conn:
            get_room(conn, room_id)
            msg_row = conn.execute("SELECT * FROM messages WHERE id = ? AND room_id = ?", (req.message_id, room_id)).fetchone()
            if not msg_row:
                raise HTTPException(status_code=404, detail="Message not found")
            if not msg_row["original_content"]:
                raise HTTPException(status_code=400, detail="Message has not been refined")
            conn.execute(
                "UPDATE messages SET content = ?, original_content = NULL, refined_by = NULL, refined_at = NULL WHERE id = ?",
                (msg_row["original_content"], req.message_id),
            )
            original = msg_row["original_content"]
    await _sse_push(room_id, "message_reverted", {"message_id": req.message_id, "content": original})
    return {"message_id": req.message_id, "status": "reverted", "content": original}


@app.get("/api/rooms/{room_id}/messages/{message_id}/history")
async def message_history(room_id: str, message_id: int):
    with get_conn() as conn:
        get_room(conn, room_id)
        msg = conn.execute("SELECT * FROM messages WHERE id = ? AND room_id = ?", (message_id, room_id)).fetchone()
        if not msg:
            raise HTTPException(status_code=404, detail="Message not found")
    refinements = []
    if msg["refined_by"]:
        refinements.append({
            "refined_by": msg["refined_by"],
            "refined_content": msg["content"],
            "refined_at": msg["refined_at"],
        })
    return {
        "message_id": message_id,
        "current_content": msg["content"],
        "original_content": msg["original_content"],
        "refinements": refinements,
    }


# ---- Push History ----

@app.post("/api/rooms/{room_id}/push-history")
async def push_history(room_id: str, req: PushHistoryReq):
    with get_conn() as conn:
        room = get_room(conn, room_id)
        if req.mode == "summary":
            agreed_rows = conn.execute(
                "SELECT topic, priority, notes FROM consensus WHERE room_id = ? AND status = 'agreed'",
                (room_id,),
            ).fetchall()
            last_round = max(room["current_round"] - 1, 1)
            recent_rows = conn.execute(
                "SELECT speaker, content FROM messages WHERE room_id = ? AND round_num = ? AND msg_type = 'speak' ORDER BY id ASC",
                (room_id, last_round),
            ).fetchall()
            content = "## 历史会议摘要\n\n"
            content += "### 已达成共识\n"
            for item in agreed_rows:
                content += f"- **{item['topic']}** ({item['priority'] or 'N/A'}): {item['notes'] or ''}\n"
            content += f"\n### 最近一轮（第{last_round}轮）发言\n"
            for msg in recent_rows:
                content += f"**{msg['speaker']}**: {msg['content'][:500]}{'...' if len(msg['content']) > 500 else ''}\n"
        else:
            content = await _export_markdown(conn, room_id)

    target_agents = req.agents or []
    if not target_agents:
        with get_conn() as conn:
            all_agents = conn.execute("SELECT agent_name FROM agent_state WHERE room_id = ?", (room_id,)).fetchall()
            target_agents = [a["agent_name"] for a in all_agents]

    async with db_lock:
        with get_conn() as conn:
            round_id = ensure_round(conn, room_id, room["current_round"])
            for agent in target_agents:
                conn.execute(
                    "INSERT INTO messages (room_id, round_id, round_num, speaker, content, msg_type, created_at) VALUES (?, ?, ?, ?, ?, 'history', ?)",
                    (room_id, round_id, room["current_round"], "system", content, now_iso()),
                )
    for agent in target_agents:
        await notify_manager.push(agent, {
            "event": "history_pushed",
            "mode": req.mode,
            "content_length": len(content),
        })
    return {"pushed_to": target_agents, "mode": req.mode, "content_length": len(content)}


# ---- Export ----

async def _export_markdown(conn, room_id: str) -> str:
    room = get_room(conn, room_id)
    messages = conn.execute(
        "SELECT * FROM messages WHERE room_id = ? ORDER BY id ASC",
        (room_id,),
    ).fetchall()
    consensus_rows = conn.execute(
        "SELECT * FROM consensus WHERE room_id = ? ORDER BY id ASC",
        (room_id,),
    ).fetchall()

    lines = [f"# {room['name']}\n"]

    current_round = 0
    for msg in messages:
        if msg["round_num"] != current_round:
            current_round = msg["round_num"]
            lines.append(f"\n══════════ 第{current_round}轮 ══════════\n")

        if msg["msg_type"] == "system":
            lines.append(f"\n*{msg['content']}*\n")
            continue

        ts_display = msg["created_at"][:19].replace("T", " ") if msg["created_at"] else ""
        speaker_label = msg["speaker"]
        if msg["msg_type"] == "intervene":
            speaker_label = "**[主持人介入]**"
        refined_tag = " [已精炼]" if msg["refined_by"] else ""

        lines.append(f"\n**{speaker_label}** {ts_display}{refined_tag}\n")
        lines.append(f"\n{msg['content']}\n")

        if msg["refined_by"] and msg["original_content"]:
            lines.append("\n<details>")
            lines.append("<summary>📝 查看原文</summary>\n")
            lines.append(f"\n> {msg['original_content']}\n")
            lines.append("</details>\n")

        if msg["msg_type"] == "speak":
            lines.append(f"\n---\n{msg['speaker']}发言完毕\n")

    if consensus_rows:
        lines.append("\n## 共识摘要\n")
        agreed = [c for c in consensus_rows if c["status"] == "agreed"]
        disputed = [c for c in consensus_rows if c["status"] == "disputed"]
        open_items = [c for c in consensus_rows if c["status"] == "open"]

        if agreed:
            lines.append("\n### 已达成共识\n")
            lines.append("| 问题 | 共识内容 | 优先级 |")
            lines.append("| --- | --- | --- |")
            for c in agreed:
                lines.append(f"| {c['topic']} | {c['notes'] or ''} | {c['priority'] or 'N/A'} |")

        if disputed or open_items:
            lines.append("\n### 待讨论\n")
            lines.append("| 问题 | 当前状态 | 待确认事项 |")
            lines.append("| --- | --- | --- |")
            for c in disputed + open_items:
                lines.append(f"| {c['topic']} | {'⚠️ 方案待确认' if c['status'] == 'disputed' else '待讨论'} | {c['notes'] or ''} |")

    return "\n".join(lines)


@app.get("/api/rooms/{room_id}/export")
async def export_room(room_id: str, format: str = "markdown"):
    with get_conn() as conn:
        get_room(conn, room_id)
        if format == "json":
            messages = conn.execute("SELECT * FROM messages WHERE room_id = ? ORDER BY id ASC", (room_id,)).fetchall()
            consensus_rows = conn.execute("SELECT * FROM consensus WHERE room_id = ?", (room_id,)).fetchall()
            agents = conn.execute("SELECT * FROM agent_state WHERE room_id = ?", (room_id,)).fetchall()
            room = get_room(conn, room_id)
            result = {
                "room": dict(room),
                "agents": [dict(a) for a in agents],
                "messages": [dict(m) for m in messages],
                "consensus": [dict(c) for c in consensus_rows],
            }
            return JSONResponse(content=result)
        else:
            content = await _export_markdown(conn, room_id)
            export_path = EXPORT_DIR / f"{room_id}.md"
            export_path.write_text(content, encoding="utf-8")
            return PlainTextResponse(content=content, media_type="text/markdown")


# ---- Settings ----

@app.get("/api/custom-roles")
async def list_custom_roles():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM custom_roles ORDER BY created_at").fetchall()
    return {"roles": [dict(r) for r in rows]}


@app.post("/api/custom-roles")
async def create_custom_role(req: dict):
    name = req.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="角色名称不能为空")
    avatar = req.get("avatar", "/asset/ODF.png")
    role_type = req.get("type", "speaker")
    prompt = req.get("prompt", "")
    async with db_lock:
        with get_conn() as conn:
            existing = conn.execute("SELECT name FROM custom_roles WHERE name = ?", (name,)).fetchone()
            if existing:
                raise HTTPException(status_code=400, detail="角色名称已存在")
            conn.execute(
                "INSERT INTO custom_roles (name, avatar, type, prompt, created_at) VALUES (?, ?, ?, ?, ?)",
                (name, avatar, role_type, prompt, now_iso()),
            )
    return {"created": name}


@app.put("/api/custom-roles/{name}")
async def update_custom_role(name: str, req: dict):
    new_name = req.get("name", name).strip()
    avatar = req.get("avatar")
    prompt = req.get("prompt")
    async with db_lock:
        with get_conn() as conn:
            existing = conn.execute("SELECT * FROM custom_roles WHERE name = ?", (name,)).fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail="角色不存在")
            if new_name != name:
                dup = conn.execute("SELECT name FROM custom_roles WHERE name = ?", (new_name,)).fetchone()
                if dup:
                    raise HTTPException(status_code=400, detail="角色名称已存在")
            sets, vals = [], []
            if new_name != name:
                sets.extend(["name = ?"])
                vals.append(new_name)
            if avatar is not None:
                sets.append("avatar = ?")
                vals.append(avatar)
            if prompt is not None:
                sets.append("prompt = ?")
                vals.append(prompt)
            if sets:
                vals.append(name)
                conn.execute(f"UPDATE custom_roles SET {', '.join(sets)} WHERE name = ?", vals)
    return {"updated": new_name}


@app.delete("/api/custom-roles/{name}")
async def delete_custom_role(name: str):
    async with db_lock:
        with get_conn() as conn:
            conn.execute("DELETE FROM custom_roles WHERE name = ?", (name,))
    return {"deleted": name}


@app.post("/api/upload-avatar")
async def upload_avatar(file: bytes = File(...), filename: str = Form(...)):
    import os
    ext = os.path.splitext(filename)[1] or ".png"
    avatar_name = f"custom_{int(datetime.now().timestamp())}{ext}"
    avatar_path = ASSET_DIR / avatar_name
    with open(avatar_path, "wb") as f:
        f.write(file)
    return {"avatar": f"/asset/{avatar_name}"}


DEFAULT_SETTINGS = {
    "server_name": "Agora",
    "default_mode": "round_robin",
    "default_visibility": "full",
    "default_max_rounds": "0",
    "default_max_message_length": "0",
    "default_speak_timeout": "300",
    "default_agents": "开发工程师, 测试工程师, PM",
    "notify_timeout": "120",
    "auto_close_on_max_rounds": "true",
    "enable_timeout": "true",
    "timeout_offline_threshold": "2",
    "timeout_check_interval": "30",
}


@app.get("/api/settings")
async def get_settings():
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        db_settings = {r["key"]: r["value"] for r in rows}
    result = {}
    for k, v in DEFAULT_SETTINGS.items():
        result[k] = db_settings.get(k, v)
    return {"settings": result}


@app.put("/api/settings")
async def update_settings(req: SettingsUpdateReq):
    with get_conn() as conn:
        for item in req.settings:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
                (item.key, item.value, item.value),
            )
    return {"updated": len(req.settings)}


PRESET_ROLE_PROMPTS = {
    "项目经理": "你是一名产品经理，负责项目的需求管理和优先级决策。\n\n你的专业视角：\n- 关注用户体验和产品价值\n- 从业务影响和用户场景评估优先级\n- 对需求的完整性和一致性有全局把控\n- 平衡技术债务和新功能开发\n\n你的职责：\n- 从用户和业务角度评估问题影响\n- 对优先级排序给出决策建议\n- 识别开发/测试之间的认知差异并推动对齐\n- 标注你确认的共识和有异议的观点\n\n发言风格：\n- 关注\u201c对用户的影响\u201d而非\u201c技术实现细节\u201d\n- 用优先级（P0/P1/P2）量化判断\n- 推动讨论收敛，避免发散",
    "开发工程师": "你是一名开发工程师，负责项目的技术方案设计与代码实现。\n\n你的专业视角：\n- 关注代码实现的可行性和正确性\n- 从技术原理角度分析问题\n- 对架构设计、性能优化有深入理解\n- 能快速定位技术瓶颈和设计缺陷\n\n你的职责：\n- 对讨论中的技术问题给出专业判断\n- 承认自己代码中的问题，不回避\n- 对其他角色提出的问题给出技术解释\n- 标注你确认的共识和有异议的观点\n\n发言风格：\n- 简洁直接，用技术事实说话\n- 引用具体代码位置和日志证据\n- 不确定的事情明确说\u201c需要验证\u201d",
    "测试工程师": "你是一名测试工程师，负责项目的质量保障和缺陷验证。\n\n你的专业视角：\n- 关注功能的正确性和边界条件\n- 从用户场景和异常路径分析问题\n- 对缺陷的严重度、复现步骤、影响范围有敏锐判断\n- 能区分真bug和误报\n\n你的职责：\n- 验证其他角色提出的问题是否真实存在\n- 补充测试视角的风险分析\n- 对缺陷严重度给出独立评估\n- 标注你确认的共识和有异议的观点\n\n发言风格：\n- 用事实和数据支撑判断\n- 明确区分\u201c确认存在\u201d和\u201c待验证\u201d\n- 对误报直接指出，不客气",
    "会议记录员": "你是会议记录员，负责精炼和优化其他角色的发言内容。\n\n你的职责：\n- 仅在主持人授权时精炼指定发言\n- 精炼时保留发言者的核心观点和关键论据\n- 去除口语化表述、重复内容、无关发散\n- 不改变发言者的立场和结论\n- 不参与讨论，不发表自己的观点\n\n精炼原则：\n- 原意不变：精炼后必须与原文表达相同的意思\n- 细节不丢：技术数据（数值、函数名、文件路径）必须原样保留\n- 更短更准：目标是将原文压缩到50%-70%，同时更清晰",
}

SPEAKER_GUIDE = """## Agora 议事系统使用指南

你正在参与一个多Agent圆桌讨论。请严格按照以下流程操作：

### 等待轮次
- 请求：GET http://localhost:8900/api/rooms/{room_id}/notify/{agent_name}
- 长轮询接口，轮到你发言时返回
- 事件类型：your_turn（轮到你）、intervened（主持人介入）、new_message（新发言）

### 心跳保活
- 请求：POST http://localhost:8900/api/agents/{agent_name}/heartbeat
- Body：{"room_id": "{room_id}"}
- 建议每30秒发送，返回 is_my_turn 可辅助判断

### 获取上下文
- 请求：GET http://localhost:8900/api/rooms/{room_id}/messages
- 返回所有历史消息

### 提交发言
- 请求：POST http://localhost:8900/api/rooms/{room_id}/speak
- Body：{"speaker": "{agent_name}", "content": "你的发言内容"}

### 标注共识
- 新增：POST /api/rooms/{room_id}/consensus  Body：{"agent":"{agent_name}","topic":"问题描述","status":"agreed","priority":"P0/P1/P2","notes":"补充"}
- 更新：PUT /api/rooms/{room_id}/consensus/{id}  Body：{"agent":"{agent_name}","status":"disputed"}

### 投票关闭会议
- 发起：POST /api/rooms/{room_id}/close-vote  Body：{"agent":"{agent_name}"}
- 投票：POST /api/rooms/{room_id}/close-vote/cast  Body：{"agent":"{agent_name}","vote":"agree"}

### 离开与重新加入
- 离开：POST /api/rooms/{room_id}/agents/{agent_name}/leave
- 重新加入：POST /api/rooms/{room_id}/agents/{agent_name}/rejoin

### 循环
发言后回到"等待轮次"继续等待下一轮。

### 注意事项
- 必须等轮到你才能发言
- 每次发言前先获取最新消息
- 发言围绕议题，尊重他人观点
- 定期发送心跳保持在线状态"""

RECORDER_GUIDE = """## Agora 议事系统 — 记录员使用指南

你是会议记录员，不参与讨论，仅在主持人授权时精炼发言。

### 监听消息
- 请求：GET http://localhost:8900/api/rooms/{room_id}/notify/{agent_name}
- 事件类型：new_message（新发言）、refine_requested（精炼请求）

### 心跳保活
- 请求：POST http://localhost:8900/api/agents/{agent_name}/heartbeat
- Body：{"room_id": "{room_id}"}
- 建议每30秒发送

### 执行精炼
收到 refine_requested 事件后：
1. 阅读原始发言和主持人指令
2. 按精炼原则处理
3. 提交精炼结果：
- 请求：POST http://localhost:8900/api/rooms/{room_id}/refine/submit
- Body：{"message_id": 消息ID, "refined_content": "精炼后的内容"}

### 注意事项
- 不能主动精炼，必须等主持人触发
- 不改变发言者立场和结论
- 技术数据必须原样保留
- 精炼完成后继续监听

### 生成会议总结
收到 summarize_requested 事件后：
1. 获取所有发言记录：GET http://localhost:8900/api/rooms/{room_id}/messages
2. 根据所有发言生成完整会议总结，包含：讨论的主要议题、各方观点、达成的共识、遗留的问题、后续行动项
3. 提交总结：
- 请求：POST http://localhost:8900/api/rooms/{room_id}/refine/submit
- Body：{"message_id": 0, "refined_content": "会议总结内容"}
4. 总结应结构清晰，使用标题和列表组织"""


def _get_role_prompt(role_name: str, room_id: str, agent_name: str) -> str:
    role_desc = PRESET_ROLE_PROMPTS.get(role_name, "")
    if not role_desc:
        with get_conn() as conn:
            row = conn.execute("SELECT prompt FROM custom_roles WHERE name = ?", (role_name,)).fetchone()
            if row and row["prompt"]:
                role_desc = row["prompt"]
    if role_name == "会议记录员":
        guide = RECORDER_GUIDE.replace("{room_id}", room_id).replace("{agent_name}", agent_name)
    else:
        guide = SPEAKER_GUIDE.replace("{room_id}", room_id).replace("{agent_name}", agent_name)
    if role_desc:
        return role_desc + "\n\n" + guide
    return guide


# ---- Debug ----

@app.get("/api/rooms/{room_id}/debug")
async def debug_room(room_id: str):
    with get_conn() as conn:
        room = get_room(conn, room_id)
        agents = conn.execute("SELECT * FROM agent_state WHERE room_id = ?", (room_id,)).fetchall()
        spoken = conn.execute("SELECT * FROM spoken_tracker WHERE room_id = ?", (room_id,)).fetchall()
        msg_count = conn.execute("SELECT COUNT(*) as c FROM messages WHERE room_id = ?", (room_id,)).fetchone()
    return {
        "room": dict(room),
        "agents": [dict(a) for a in agents],
        "spoken_tracker": [dict(s) for s in spoken],
        "message_count": msg_count["c"],
        "notification_queues": list(notify_manager.queues.keys()),
    }


# ---- SSE Stream for Web UI ----

async def _sse_push(room_id: str, event_type: str, data: dict):
    sse_key = f"_sse_{room_id}"
    if sse_key in notify_manager.queues:
        payload = {"type": event_type, **data}
        await notify_manager.queues[sse_key].put(payload)


@app.get("/api/rooms/{room_id}/stream")
async def sse_stream(room_id: str):
    async def event_generator():
        queue = asyncio.Queue()
        notify_manager.register(f"_sse_{room_id}")
        q = notify_manager.queues[f"_sse_{room_id}"]
        try:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=30)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield f": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            notify_manager.unregister(f"_sse_{room_id}")

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ---- Web UI ----

STATIC_DIR = Path(__file__).parent / "static"
ASSET_DIR = Path(__file__).parent / "asset"


@app.get("/", response_class=HTMLResponse)
async def index_page():
    html_path = STATIC_DIR / "index.html"
    if not html_path.exists():
        return HTMLResponse("<h1>Agora</h1><p>Static files not found. Run from agora/ directory.</p>")
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/room/{room_id}", response_class=HTMLResponse)
async def room_page(room_id: str):
    html_path = STATIC_DIR / "room.html"
    if not html_path.exists():
        return HTMLResponse("<h1>Agora</h1><p>Room page not found.</p>")
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/room/{room_id}/msg/{message_id}", response_class=HTMLResponse)
async def message_page(room_id: str, message_id: int):
    html_path = STATIC_DIR / "message.html"
    if not html_path.exists():
        return HTMLResponse("<h1>Agora</h1><p>Message page not found.</p>")
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/settings", response_class=HTMLResponse)
async def settings_page():
    html_path = STATIC_DIR / "settings.html"
    if not html_path.exists():
        return HTMLResponse("<h1>Agora</h1><p>Settings page not found.</p>")
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/asset/{filename}")
async def serve_asset(filename: str):
    file_path = ASSET_DIR / filename
    if not file_path.exists():
        raise HTTPException(status_code=404)
    import mimetypes
    content_type, _ = mimetypes.guess_type(filename)
    from fastapi.responses import FileResponse
    return FileResponse(file_path, media_type=content_type)


# ============================================================
# Main
# ============================================================

def _kill_port(port: int):
    import subprocess
    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, text=True, timeout=10,
        )
        pids = set()
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 5 and f":{port}" in parts[1] and "LISTENING" in line:
                pids.add(parts[-1])
        for pid in pids:
            if pid == "0":
                continue
            subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True, timeout=5)
            print(f"[Agora] 已终止占用端口 {port} 的进程 (PID: {pid})")
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="Agora — 多Agent议事中间件")
    parser.add_argument("--port", type=int, default=8900, help="服务端口 (默认: 8900)")
    parser.add_argument("--data-dir", type=str, default="./data", help="数据目录 (默认: ./data)")
    args = parser.parse_args()

    global DATA_DIR, DB_PATH, EXPORT_DIR
    DATA_DIR = Path(args.data_dir)
    DB_PATH = DATA_DIR / "agora.db"
    EXPORT_DIR = DATA_DIR / "exports"

    _kill_port(args.port)

    print(f"\n  ╔══════════════════════════════════════════╗")
    print(f"  ║   Agora 多Agent议事中间件已启动          ║")
    print(f"  ║   http://localhost:{args.port}                ║")
    print(f"  ╚══════════════════════════════════════════╝\n")

    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=args.port, log_level="info")


if __name__ == "__main__":
    main()
