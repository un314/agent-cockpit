"""Relationship Memory adapter for dynamic assistant identity, relation state, memories, and handoffs."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from server.config import CommandCenterConfig
from server.db import CommandCenterDB


def _now_iso_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


def _default_agent() -> dict[str, Any]:
    return {
        "agent_id": os.environ.get("AGENT_PERSONA_ID", "").strip() or "default",
        "name": "总助理",
        "role": "Chief Assistant",
        "persona_summary": "本地智能体总控台助理：负责统筹任务账本、三池调度、主动巡检与跨会话交接。",
        "style_traits": ["沉稳务实", "零黑箱", "先查证后汇报"],
        "boundaries": [],
        "shared_memes": [],
    }


class MemoryAdapter:
    """Reads relationship-memory DB dynamically and writes atomic BEGIN IMMEDIATE handoffs."""

    def __init__(self, config: CommandCenterConfig, db: CommandCenterDB | None = None) -> None:
        self.config = config
        self.db = db

    def _connect_ro(self) -> sqlite3.Connection | None:
        db_path = self.config.memory_db_path
        if db_path is None or not db_path.is_file():
            return None
        try:
            uri = f"{db_path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        except (sqlite3.Error, ValueError):
            conn = sqlite3.connect(str(db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _connect_rw(self) -> sqlite3.Connection:
        db_path = self.config.memory_db_path
        if db_path is None or not db_path.is_file():
            raise FileNotFoundError("relationship-memory.db is not available")
        conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @staticmethod
    def _fetch_agent_row(conn: sqlite3.Connection) -> sqlite3.Row | None:
        persona_id = os.environ.get("AGENT_PERSONA_ID", "").strip()
        if persona_id:
            return conn.execute(
                "SELECT * FROM agents WHERE agent_id = ? LIMIT 1",
                (persona_id,),
            ).fetchone()
        return conn.execute(
            "SELECT * FROM agents ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()

    @staticmethod
    def _build_soul(
        agent: dict[str, Any],
        *,
        available: bool,
        relation: dict[str, Any] | None,
        connection_label: str | None = None,
        connection_status: str | None = None,
    ) -> dict[str, Any]:
        declared_type = str((relation or {}).get("declared_type") or "").strip()
        if not declared_type or declared_type == "未定义":
            declared_type = "伙伴默契"
        resolved_status = connection_status or ("connected" if available else "disconnected")
        resolved_label = connection_label or (
            "relationship-memory.db 已连接" if available else "本地回退模式"
        )
        return {
            **agent,
            "db_connected": available,
            "connection_status": resolved_status,
            "connection_label": resolved_label,
            "relationship_status": (
                f"{declared_type} · 存量 {round(float(relation.get('stock', 0)), 1)}"
                if relation
                else ""
            ),
        }

    def get_assistant_name(self) -> str:
        """Return active persona display name quickly, falling back to 总助理."""
        snap = self.get_memory_snapshot()
        return str((snap.get("agent") or {}).get("name") or "总助理")

    def _standalone_memory_snapshot(self, agent: dict[str, Any]) -> dict[str, Any]:
        if self.db is not None:
            handoffs = self.db.list_standalone_handoffs(limit=8)
            return {
                "available": True,
                "mode": "standalone",
                "agent": agent,
                "soul": self._build_soul(
                    agent,
                    available=True,
                    relation=None,
                    connection_label="本地独立记忆库 (Standalone)",
                    connection_status="standalone",
                ),
                "relation": None,
                "asm": None,
                "work_memories": [],
                "handoffs": handoffs,
                "boot_card": self.format_boot_card(
                    agent=agent,
                    relation=None,
                    asm=None,
                    handoffs=handoffs,
                    work_memories=[],
                ),
            }
        return {
            "available": False,
            "agent": agent,
            "soul": self._build_soul(agent, available=False, relation=None),
            "relation": None,
            "asm": None,
            "work_memories": [],
            "handoffs": [],
            "boot_card": self.format_boot_card(agent=agent, relation=None, asm=None, handoffs=[], work_memories=[]),
        }

    def get_memory_snapshot(self) -> dict[str, Any]:
        """Return assistant persona, relation, ASM state, active work memories, handoffs, and boot card."""
        conn = self._connect_ro()
        if conn is None:
            return self._standalone_memory_snapshot(_default_agent())

        try:
            agent_row = self._fetch_agent_row(conn)

            if agent_row is not None:
                agent = {
                    "agent_id": agent_row["agent_id"],
                    "name": agent_row["name"] or "总助理",
                    "role": agent_row["role"] or "Chief Assistant",
                    "persona_summary": agent_row["persona_summary"] or "",
                    "style_traits": _parse_json_list(agent_row["style_traits"]),
                    "boundaries": _parse_json_list(agent_row["boundaries"]),
                    "shared_memes": _parse_json_list(agent_row["shared_memes"]),
                }
            else:
                agent = _default_agent()

            resolved_agent_id = str(agent["agent_id"])
            user_id = os.environ.get("AGENT_USER_ID", "boss").strip() or "boss"
            scoped_user_id = f"agent:{resolved_agent_id}::{user_id}"

            rel_row = conn.execute(
                "SELECT * FROM relation WHERE user_id = ? LIMIT 1",
                (scoped_user_id,),
            ).fetchone()
            if rel_row is None:
                rel_row = conn.execute(
                    "SELECT * FROM relation ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
            relation = (
                {
                    "user_id": rel_row["user_id"],
                    "declared_type": rel_row["declared_type"],
                    "stock": round(float(rel_row["stock"]), 4),
                    "trend": round(float(rel_row["trend"]), 4),
                    "unresolved": _parse_json_list(rel_row["unresolved"]),
                    "updated_at": rel_row["updated_at"],
                }
                if rel_row is not None
                else None
            )

            asm_row = conn.execute(
                "SELECT * FROM asm_state WHERE user_id = ? LIMIT 1",
                (scoped_user_id,),
            ).fetchone()
            if asm_row is None:
                asm_row = conn.execute(
                    "SELECT * FROM asm_state ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
            asm = (
                {
                    "user_id": asm_row["user_id"],
                    "v": round(float(asm_row["v"]), 4),
                    "a": round(float(asm_row["a"]), 4),
                    "d": round(float(asm_row["d"]), 4),
                    "confidence": round(float(asm_row["confidence"]), 4),
                    "n": int(asm_row["n"]),
                    "updated_at": asm_row["updated_at"],
                }
                if asm_row is not None
                else None
            )

            mem_rows = conn.execute(
                """
                SELECT id, agent_id, user_id, project, kind, title, content, tags, status, importance, created_at, updated_at
                FROM work_memories
                WHERE status = 'active' AND agent_id IN (?, 'default')
                ORDER BY importance DESC, updated_at DESC
                LIMIT 12
                """,
                (resolved_agent_id,),
            ).fetchall()
            work_memories = [
                {
                    "id": int(r["id"]),
                    "project": r["project"],
                    "kind": r["kind"],
                    "title": r["title"],
                    "content": r["content"],
                    "tags": _parse_json_list(r["tags"]),
                    "importance": float(r["importance"]),
                    "updated_at": r["updated_at"],
                }
                for r in mem_rows
            ]

            handoff_rows = conn.execute(
                """
                SELECT id, agent_id, user_id, project, goal, completed, decisions,
                       touched_files, open_issues, next_step, status, created_at
                FROM handoffs
                WHERE agent_id IN (?, 'default')
                ORDER BY id DESC
                LIMIT 8
                """,
                (resolved_agent_id,),
            ).fetchall()
            handoffs = [self._row_to_handoff(r) for r in handoff_rows]

            boot_card = self.format_boot_card(
                agent=agent,
                relation=relation,
                asm=asm,
                handoffs=handoffs,
                work_memories=work_memories,
            )
            return {
                "available": True,
                "agent": agent,
                "soul": self._build_soul(agent, available=True, relation=relation),
                "relation": relation,
                "asm": asm,
                "work_memories": work_memories,
                "handoffs": handoffs,
                "boot_card": boot_card,
            }
        except sqlite3.Error:
            return self._standalone_memory_snapshot(_default_agent())
        finally:
            conn.close()

    @staticmethod
    def _row_to_handoff(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "agent_id": row["agent_id"],
            "user_id": row["user_id"],
            "project": row["project"],
            "goal": row["goal"],
            "completed": _parse_json_list(row["completed"]),
            "decisions": _parse_json_list(row["decisions"]),
            "touched_files": _parse_json_list(row["touched_files"]),
            "open_issues": _parse_json_list(row["open_issues"]),
            "next_step": row["next_step"],
            "status": row["status"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def format_boot_card(
        *,
        agent: dict[str, Any],
        relation: dict[str, Any] | None,
        asm: dict[str, Any] | None,
        handoffs: list[dict[str, Any]],
        work_memories: list[dict[str, Any]],
    ) -> str:
        lines = [
            f"【员工身份】{agent.get('name', '总助理')}（{agent.get('agent_id', 'default')}｜{agent.get('role', 'Chief Assistant')}）"
        ]
        if agent.get("persona_summary"):
            lines.append(f"定位：{agent['persona_summary']}")
        traits = agent.get("style_traits") or []
        if traits:
            lines.append(f"风格：{'、'.join(str(t) for t in traits[:6])}")
        if relation:
            lines.append(
                f"关系：存量={round(float(relation.get('stock', 0)), 2)} "
                f"趋势={round(float(relation.get('trend', 0)), 2)}"
            )
        if asm:
            lines.append(
                f"情感态：V={round(float(asm.get('v', 0)), 2)} "
                f"A={round(float(asm.get('a', 0)), 2)} D={round(float(asm.get('d', 0)), 2)}"
            )
        open_handoff = next((h for h in handoffs if h.get("status") == "open"), None)
        latest_handoff = open_handoff or (handoffs[0] if handoffs else None)
        if latest_handoff:
            lines.append(f"【交接 #{latest_handoff['id']}】目标：{latest_handoff['goal']}｜下一步：{latest_handoff['next_step']}")
        if work_memories:
            lines.append("【核心工作记忆】")
            for mem in work_memories[:4]:
                snippet = str(mem.get("content") or "")
                if len(snippet) > 80:
                    snippet = snippet[:79] + "…"
                lines.append(f"- [{mem.get('kind')}] {mem.get('title')}：{snippet}")
        return "\n".join(lines)

    def save_handoff(
        self,
        *,
        project: str = "global",
        goal: str,
        next_step: str,
        completed: list[str] | None = None,
        decisions: list[str] | None = None,
        touched_files: list[str] | None = None,
        open_issues: list[str] | None = None,
    ) -> dict[str, Any]:
        """Atomically close previous open handoff for resolved (agent_id, user_id, project) and insert new open handoff."""
        clean_goal = (goal or "").strip()
        clean_next = (next_step or "").strip()
        clean_project = (project or "global").strip() or "global"
        if not clean_goal:
            raise ValueError("goal is required")
        if not clean_next:
            raise ValueError("next_step is required")

        def _norm(items: list[str] | None) -> str:
            if not items:
                return "[]"
            return json.dumps([str(x).strip() for x in items if str(x).strip()], ensure_ascii=False)

        if self.config.memory_db_path is None or not self.config.memory_db_path.is_file():
            if self.db is not None:
                return self.db.save_standalone_handoff(
                    project=clean_project,
                    goal=clean_goal,
                    next_step=clean_next,
                    completed=completed,
                    decisions=decisions,
                    touched_files=touched_files,
                    open_issues=open_issues,
                )
            raise FileNotFoundError("relationship-memory.db is not available")

        now_ts = _now_iso_utc()
        user_id = os.environ.get("AGENT_USER_ID", "boss").strip() or "boss"
        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            agent_row = self._fetch_agent_row(conn)
            resolved_agent_id = (
                str(agent_row["agent_id"])
                if agent_row is not None
                else (os.environ.get("AGENT_PERSONA_ID", "").strip() or "default")
            )
            conn.execute(
                """
                UPDATE handoffs
                SET status = 'closed'
                WHERE agent_id = ? AND user_id = ? AND project = ? AND status = 'open'
                """,
                (resolved_agent_id, user_id, clean_project),
            )
            cur = conn.execute(
                """
                INSERT INTO handoffs(
                    agent_id, user_id, project, goal, completed, decisions,
                    touched_files, open_issues, next_step, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    resolved_agent_id,
                    user_id,
                    clean_project,
                    clean_goal,
                    _norm(completed),
                    _norm(decisions),
                    _norm(touched_files),
                    _norm(open_issues),
                    clean_next,
                    now_ts,
                ),
            )
            new_id = int(cur.lastrowid)
            conn.execute("COMMIT")
            row = conn.execute("SELECT * FROM handoffs WHERE id = ?", (new_id,)).fetchone()
            return self._row_to_handoff(row)
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
