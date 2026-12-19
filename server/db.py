"""SQLite WAL state store and thread-safe SSE EventBroker for Agent Cockpit."""

from __future__ import annotations

import datetime as dt
import json
import os
import queue
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from server.catalog import validate_member_id, validate_pool_name

VALID_RISKS = ("L1", "L2", "L3")
VALID_STATUSES = (
    "queued",
    "pending_approval",
    "in_progress",
    "review",
    "delivered",
    "blocked",
    "cancelled",
)
STATUS_ALIASES: dict[str, str] = {
    "done": "delivered",
    "completed": "delivered",
    "pending": "queued",
    "todo": "queued",
    "open": "queued",
}
VALID_BRAIN_MODES = ("auto", "single", "dual_review", "council")


def _default_standalone_pools() -> dict[str, Any]:
    return {
        "brains": {
            "google_gemini": {
                "enabled": True,
                "primary": True,
                "label": "Google Gemini",
                "provider": "Google",
                "model": "Gemini",
                "role": "主控与编排主脑",
            },
            "claude_brain": {
                "enabled": False,
                "primary": False,
                "label": "Claude Brain",
                "provider": "Anthropic",
                "model": "Claude",
                "role": "深度工程与复核",
            },
            "openai_codex": {
                "enabled": False,
                "primary": False,
                "label": "OpenAI Codex",
                "provider": "OpenAI",
                "model": "Codex",
                "role": "代码与推理备脑",
            },
            "deepseek_r1": {
                "enabled": False,
                "primary": False,
                "label": "DeepSeek R1",
                "provider": "DeepSeek",
                "model": "R1",
                "role": "高性价比推理备脑",
            },
        },
        "hands": {
            "scripts": {
                "enabled": True,
                "label": "确定性脚本 (Tier-0)",
                "ecosystem": "Local Python/PS",
                "role": "零算力确定性脚本与巡检",
            },
            "ollama": {
                "enabled": True,
                "label": "Ollama 本地模型",
                "ecosystem": "Local LLM",
                "role": "本地零额度推理手",
            },
            "deepseek_api": {
                "enabled": False,
                "label": "DeepSeek API",
                "ecosystem": "Cloud API",
                "role": "直连云端推理手",
            },
            "local_agent": {
                "enabled": True,
                "label": "本地执行手 (Local Agent)",
                "ecosystem": "Standalone",
                "role": "独立模式默认本地执行手",
            },
        },
        "channels": {
            "local_exchange": {
                "enabled": True,
                "label": "本地交换区",
                "direction": "bidirectional",
                "role": "本地文件与附件交换通道",
            },
            "webhook": {
                "enabled": False,
                "label": "Webhook 通道",
                "direction": "outbound",
                "role": "外部 Webhook 通知",
            },
        },
        "brain_mode": "auto",
        "claude_auto_enabled": False,
    }


def now_iso() -> str:
    """Return local ISO-8601 timestamp without microseconds."""
    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


class EventBroker:
    """Thread-safe pub/sub broker for real-time SSE event fan-out."""

    def __init__(self, max_queue_size: int = 256) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._max_queue_size = max_queue_size

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        """Register a new subscriber queue."""
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        """Remove a subscriber queue cleanly."""
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        """Publish an event to all active subscribers without blocking."""
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)


class CommandCenterDB:
    """SQLite WAL persistence for events, proactive cards, chat, and provider limits."""

    def __init__(self, db_path: Path, broker: EventBroker | None = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.broker = broker or EventBroker()
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._connections: list[sqlite3.Connection] = []
        self._conn_lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            self._local.conn = conn
            with self._conn_lock:
                self._connections.append(conn)
        return conn

    def _init_schema(self) -> None:
        with self._write_lock:
            conn = self._connect()
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    type TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT '',
                    actor TEXT NOT NULL DEFAULT 'assistant',
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    level TEXT NOT NULL DEFAULT 'info'
                );
                CREATE INDEX IF NOT EXISTS idx_events_task_id ON events(task_id, id);
                CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

                CREATE TABLE IF NOT EXISTS proactive_cards (
                    id TEXT PRIMARY KEY,
                    dedupe_key TEXT UNIQUE NOT NULL,
                    kind TEXT NOT NULL,
                    source TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT '',
                    recommended_action TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    resolution_note TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_proactive_status ON proactive_cards(status, priority, updated_at);

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    engine TEXT NOT NULL DEFAULT '',
                    primary_brain TEXT NOT NULL DEFAULT '',
                    actions_json TEXT NOT NULL DEFAULT '[]',
                    attachments_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS provider_limits (
                    provider TEXT PRIMARY KEY,
                    limited_until TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS standalone_tasks (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    risk TEXT NOT NULL DEFAULT 'L1',
                    status TEXT NOT NULL DEFAULT 'queued',
                    owner TEXT NOT NULL DEFAULT '总助理',
                    hand TEXT NOT NULL DEFAULT 'local_agent',
                    source TEXT NOT NULL DEFAULT 'agent-cockpit',
                    checklist_json TEXT NOT NULL DEFAULT '[]',
                    history_json TEXT NOT NULL DEFAULT '[]',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_standalone_tasks_status ON standalone_tasks(status, risk);

                CREATE TABLE IF NOT EXISTS standalone_pools (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS standalone_handoffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project TEXT NOT NULL DEFAULT 'global',
                    goal TEXT NOT NULL,
                    completed_json TEXT NOT NULL DEFAULT '[]',
                    decisions_json TEXT NOT NULL DEFAULT '[]',
                    touched_files_json TEXT NOT NULL DEFAULT '[]',
                    open_issues_json TEXT NOT NULL DEFAULT '[]',
                    next_step TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_standalone_handoffs_proj ON standalone_handoffs(project, status, id);
                """
            )
            chat_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
            if "attachments_json" not in chat_cols:
                conn.execute("ALTER TABLE chat_messages ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'")
            conn.commit()

    def close(self) -> None:
        """Close all tracked SQLite connections."""
        with self._conn_lock:
            for conn in self._connections:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._connections.clear()
        if hasattr(self._local, "conn"):
            delattr(self._local, "conn")

    # ------------------------------------------------------------------
    # Events + SSE
    # ------------------------------------------------------------------
    def append_event(
        self,
        event_type: str,
        title: str,
        *,
        detail: str = "",
        task_id: str = "",
        actor: str = "assistant",
        level: str = "info",
    ) -> dict[str, Any]:
        ts = now_iso()
        with self._write_lock:
            conn = self._connect()
            cur = conn.execute(
                """
                INSERT INTO events(ts, type, task_id, actor, title, detail, level)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, event_type, task_id or "", actor or "assistant", title, detail or "", level or "info"),
            )
            conn.commit()
            event_id = int(cur.lastrowid)

        event = {
            "id": event_id,
            "ts": ts,
            "type": event_type,
            "task_id": task_id or "",
            "actor": actor or "assistant",
            "title": title,
            "detail": detail or "",
            "level": level or "info",
        }
        self.broker.publish(event)
        return event

    def list_events(
        self,
        *,
        limit: int = 50,
        task_id: str | None = None,
        after_id: int = 0,
        ascending: bool = False,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        clauses: list[str] = ["id > ?"]
        params: list[Any] = [max(0, int(after_id))]
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        where = " AND ".join(clauses)
        order = "ASC" if ascending else "DESC"
        params.append(max(1, min(500, int(limit))))
        rows = conn.execute(
            f"SELECT id, ts, type, task_id, actor, title, detail, level FROM events WHERE {where} ORDER BY id {order} LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Proactive Cards
    # ------------------------------------------------------------------
    def upsert_proactive_card(
        self,
        *,
        dedupe_key: str,
        kind: str,
        source: str,
        priority: str,
        title: str,
        summary: str,
        task_id: str = "",
        recommended_action: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Insert or update an open card by dedupe_key; resolved/dismissed stay quiet."""
        now = now_iso()
        with self._write_lock:
            conn = self._connect()
            existing = conn.execute(
                "SELECT * FROM proactive_cards WHERE dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
            if existing is not None:
                card_dict = dict(existing)
                if card_dict["status"] in ("resolved", "dismissed"):
                    return card_dict, False
                changed = (
                    card_dict["title"] != title
                    or card_dict["summary"] != summary
                    or card_dict["priority"] != priority
                    or card_dict["recommended_action"] != recommended_action
                )
                if changed:
                    conn.execute(
                        """
                        UPDATE proactive_cards
                        SET kind = ?, source = ?, priority = ?, title = ?, summary = ?,
                            task_id = ?, recommended_action = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (kind, source, priority, title, summary, task_id, recommended_action, now, card_dict["id"]),
                    )
                    conn.commit()
                    row = conn.execute("SELECT * FROM proactive_cards WHERE id = ?", (card_dict["id"],)).fetchone()
                    return dict(row), False
                return card_dict, False

            card_id = f"CARD-{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO proactive_cards(
                    id, dedupe_key, kind, source, priority, title, summary,
                    task_id, recommended_action, status, created_at, updated_at, resolution_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, '')
                """,
                (card_id, dedupe_key, kind, source, priority, title, summary, task_id, recommended_action, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM proactive_cards WHERE id = ?", (card_id,)).fetchone()
            return dict(row), True

    def list_proactive_cards(
        self,
        *,
        status: str | None = None,
        include_closed: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        elif not include_closed:
            clauses.append("status = 'open'")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(200, int(limit))))
        rows = conn.execute(
            f"""
            SELECT * FROM proactive_cards
            {where}
            ORDER BY
                CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END ASC,
                updated_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def get_proactive_card(self, card_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        row = conn.execute("SELECT * FROM proactive_cards WHERE id = ?", (card_id,)).fetchone()
        return dict(row) if row is not None else None

    def update_proactive_card_status(
        self,
        card_id: str,
        status: str,
        resolution_note: str = "",
    ) -> dict[str, Any] | None:
        now = now_iso()
        with self._write_lock:
            conn = self._connect()
            cur = conn.execute(
                """
                UPDATE proactive_cards
                SET status = ?, updated_at = ?, resolution_note = ?
                WHERE id = ?
                """,
                (status, now, resolution_note or "", card_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM proactive_cards WHERE id = ?", (card_id,)).fetchone()
            return dict(row) if row is not None else None

    # ------------------------------------------------------------------
    # Chat Messages
    # ------------------------------------------------------------------
    def append_chat_message(
        self,
        role: str,
        content: str,
        *,
        engine: str = "",
        primary_brain: str = "",
        actions: list[dict[str, Any]] | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        ts = now_iso()
        actions_list = actions or []
        attachments_list = attachments or []
        actions_json = json.dumps(actions_list, ensure_ascii=False)
        attachments_json = json.dumps(attachments_list, ensure_ascii=False)
        with self._write_lock:
            conn = self._connect()
            cur = conn.execute(
                """
                INSERT INTO chat_messages(ts, role, content, engine, primary_brain, actions_json, attachments_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, role, content, engine or "", primary_brain or "", actions_json, attachments_json),
            )
            conn.commit()
            msg_id = int(cur.lastrowid)
        return {
            "id": msg_id,
            "ts": ts,
            "role": role,
            "content": content,
            "engine": engine or "",
            "primary_brain": primary_brain or "",
            "actions": actions_list,
            "attachments": attachments_list,
        }

    def list_chat_messages(self, limit: int = 40) -> list[dict[str, Any]]:
        conn = self._connect()
        rows = conn.execute(
            """
            SELECT id, ts, role, content, engine, primary_brain, actions_json, attachments_json
            FROM chat_messages
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(1, min(200, int(limit))),),
        ).fetchall()
        items: list[dict[str, Any]] = []
        for r in reversed(rows):
            try:
                actions = json.loads(r["actions_json"] or "[]")
            except json.JSONDecodeError:
                actions = []
            try:
                attachments = json.loads(r["attachments_json"] or "[]")
            except json.JSONDecodeError:
                attachments = []
            items.append(
                {
                    "id": int(r["id"]),
                    "ts": r["ts"],
                    "role": r["role"],
                    "content": r["content"],
                    "engine": r["engine"],
                    "primary_brain": r["primary_brain"],
                    "actions": actions if isinstance(actions, list) else [],
                    "attachments": attachments if isinstance(attachments, list) else [],
                }
            )
        return items

    # ------------------------------------------------------------------
    # Provider Circuit Breaker (limitedUntil)
    # ------------------------------------------------------------------
    def set_provider_limit(self, provider: str, cooldown_seconds: int, reason: str = "") -> dict[str, Any]:
        until = (
            dt.datetime.now().astimezone() + dt.timedelta(seconds=max(1, int(cooldown_seconds)))
        ).replace(microsecond=0).isoformat()
        with self._write_lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO provider_limits(provider, limited_until, reason)
                VALUES (?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    limited_until = excluded.limited_until,
                    reason = excluded.reason
                """,
                (provider, until, reason[:240]),
            )
            conn.commit()
        return {"provider": provider, "limited_until": until, "reason": reason[:240]}

    def clear_provider_limit(self, provider: str) -> None:
        with self._write_lock:
            conn = self._connect()
            conn.execute("DELETE FROM provider_limits WHERE provider = ?", (provider,))
            conn.commit()

    def is_provider_limited(self, provider: str) -> tuple[bool, str | None, str]:
        conn = self._connect()
        row = conn.execute(
            "SELECT limited_until, reason FROM provider_limits WHERE provider = ?",
            (provider,),
        ).fetchone()
        if row is None:
            return False, None, ""
        until_str = str(row["limited_until"] or "")
        reason = str(row["reason"] or "")
        try:
            until_dt = dt.datetime.fromisoformat(until_str)
            if until_dt.tzinfo is None:
                until_dt = until_dt.astimezone()
            now = dt.datetime.now().astimezone()
            if now < until_dt:
                return True, until_str, reason
            self.clear_provider_limit(provider)
            return False, None, ""
        except ValueError:
            self.clear_provider_limit(provider)
            return False, None, ""

    def list_provider_limits(self) -> list[dict[str, Any]]:
        conn = self._connect()
        rows = conn.execute("SELECT provider, limited_until, reason FROM provider_limits").fetchall()
        active: list[dict[str, Any]] = []
        for row in rows:
            is_lim, until_str, reason = self.is_provider_limited(row["provider"])
            if is_lim:
                active.append({"provider": row["provider"], "limited_until": until_str, "reason": reason})
        return active

    # ------------------------------------------------------------------
    # Standalone Tasks (Zero-External-Repo Ledger)
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_status(status: str | None) -> str | None:
        if status is None:
            return None
        clean = str(status).strip()
        if not clean:
            return None
        mapped = STATUS_ALIASES.get(clean.lower(), clean)
        if mapped not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{clean}'. Must be one of {', '.join(VALID_STATUSES)}")
        return mapped

    @staticmethod
    def _row_to_standalone_task(row: sqlite3.Row) -> dict[str, Any]:
        try:
            checklist = json.loads(row["checklist_json"] or "[]")
        except json.JSONDecodeError:
            checklist = []
        try:
            history = json.loads(row["history_json"] or "[]")
        except json.JSONDecodeError:
            history = []
        return {
            "id": row["id"],
            "title": row["title"],
            "risk": row["risk"],
            "status": row["status"],
            "owner": row["owner"],
            "hand": row["hand"],
            "source": row["source"],
            "rework_rounds": 0,
            "checklist": checklist if isinstance(checklist, list) else [],
            "history": history if isinstance(history, list) else [],
            "note": row["note"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_standalone_task(
        self,
        title: str,
        *,
        risk: str = "L1",
        hand: str = "local_agent",
        owner: str = "总助理",
        checklist: list[Any] | str | None = None,
        note: str = "",
        source: str = "agent-cockpit",
        status: str | None = None,
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("title is required")
        clean_risk = (risk or "L1").strip().upper()
        if clean_risk not in VALID_RISKS:
            raise ValueError("risk must be L1, L2, or L3")
        clean_hand = (hand or "local_agent").strip() or "local_agent"
        clean_owner = (owner or "总助理").strip() or "总助理"
        clean_source = (source or "agent-cockpit").strip() or "agent-cockpit"
        clean_note = (note or "").strip()

        norm_status = self._normalize_status(status)
        if norm_status is None:
            norm_status = "pending_approval" if clean_risk in ("L2", "L3") else "queued"

        checklist_items: list[dict[str, Any]] = []
        if isinstance(checklist, list):
            for item in checklist:
                if isinstance(item, dict):
                    txt = str(item.get("text") or "").strip()
                    if txt:
                        checklist_items.append({"text": txt, "done": bool(item.get("done", False))})
                else:
                    txt = str(item).strip()
                    if txt:
                        checklist_items.append({"text": txt, "done": False})
        elif isinstance(checklist, str) and checklist.strip():
            for part in checklist.split(";"):
                txt = part.strip()
                if txt:
                    checklist_items.append({"text": txt, "done": False})

        ts = now_iso()
        date_prefix = f"TASK-{dt.datetime.now().strftime('%Y%m%d')}-"
        history = [
            {
                "at": ts,
                "action": "created",
                "status": norm_status,
                "hand": clean_hand,
                "note": clean_note or "任务建档",
            }
        ]

        with self._write_lock:
            conn = self._connect()
            existing_ids = conn.execute(
                "SELECT id FROM standalone_tasks WHERE id LIKE ?",
                (f"{date_prefix}%",),
            ).fetchall()
            max_seq = 0
            for r in existing_ids:
                tid = str(r["id"])
                suffix = tid[len(date_prefix) :]
                if suffix.isdigit():
                    max_seq = max(max_seq, int(suffix))
            new_id = f"{date_prefix}{max_seq + 1:02d}"

            conn.execute(
                """
                INSERT INTO standalone_tasks(
                    id, title, risk, status, owner, hand, source,
                    checklist_json, history_json, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    clean_title,
                    clean_risk,
                    norm_status,
                    clean_owner,
                    clean_hand,
                    clean_source,
                    json.dumps(checklist_items, ensure_ascii=False),
                    json.dumps(history, ensure_ascii=False),
                    clean_note,
                    ts,
                    ts,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM standalone_tasks WHERE id = ?", (new_id,)).fetchone()
            return self._row_to_standalone_task(row)

    def list_standalone_tasks(
        self,
        *,
        status: str | None = None,
        risk: str | None = None,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        clauses: list[str] = []
        params: list[Any] = []
        norm_status = self._normalize_status(status)
        if norm_status:
            clauses.append("status = ?")
            params.append(norm_status)
        if risk and str(risk).strip():
            clauses.append("risk = ?")
            params.append(str(risk).strip().upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM standalone_tasks {where} ORDER BY created_at ASC, id ASC",
            params,
        ).fetchall()
        return [self._row_to_standalone_task(r) for r in rows]

    def get_standalone_task(self, task_id: str) -> dict[str, Any] | None:
        clean_id = (task_id or "").strip()
        if not clean_id:
            return None
        conn = self._connect()
        row = conn.execute("SELECT * FROM standalone_tasks WHERE id = ?", (clean_id,)).fetchone()
        return self._row_to_standalone_task(row) if row is not None else None

    def update_standalone_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        note: str = "",
        hand: str | None = None,
        check_index: int | None = None,
    ) -> dict[str, Any]:
        clean_id = (task_id or "").strip()
        if not clean_id:
            raise ValueError("task_id is required")

        norm_status = self._normalize_status(status)
        clean_hand = hand.strip() if isinstance(hand, str) and hand.strip() else None
        clean_note = (note or "").strip()

        with self._write_lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM standalone_tasks WHERE id = ?", (clean_id,)).fetchone()
            if row is None:
                raise KeyError(f"Task not found: {clean_id}")
            task = self._row_to_standalone_task(row)

            new_status = norm_status or task["status"]
            new_hand = clean_hand or task["hand"]
            checklist = list(task["checklist"])
            if check_index is not None:
                idx = int(check_index) - 1
                if not (0 <= idx < len(checklist)):
                    raise ValueError(f"checklist index out of range: {check_index}")
                item = dict(checklist[idx]) if isinstance(checklist[idx], dict) else {"text": str(checklist[idx]), "done": False}
                item["done"] = not bool(item.get("done", False))
                checklist[idx] = item

            ts = now_iso()
            history = list(task["history"])
            history.append(
                {
                    "at": ts,
                    "action": "updated",
                    "status": new_status,
                    "hand": new_hand,
                    "note": clean_note,
                }
            )
            stored_note = clean_note if clean_note else task["note"]

            conn.execute(
                """
                UPDATE standalone_tasks
                SET status = ?, hand = ?, checklist_json = ?, history_json = ?, note = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status,
                    new_hand,
                    json.dumps(checklist, ensure_ascii=False),
                    json.dumps(history, ensure_ascii=False),
                    stored_note,
                    ts,
                    clean_id,
                ),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM standalone_tasks WHERE id = ?", (clean_id,)).fetchone()
            return self._row_to_standalone_task(updated)

    def get_standalone_digest(self, date_str: str | None = None) -> dict[str, Any]:
        target_date = (date_str or dt.datetime.now().strftime("%Y-%m-%d")).strip()
        tasks = self.list_standalone_tasks()
        by_status = {s: 0 for s in VALID_STATUSES}
        by_risk = {r: 0 for r in VALID_RISKS}
        delivered_today: list[str] = []
        attention_needed: list[dict[str, Any]] = []

        for t in tasks:
            st = str(t.get("status") or "queued")
            rk = str(t.get("risk") or "L1")
            by_status[st] = by_status.get(st, 0) + 1
            by_risk[rk] = by_risk.get(rk, 0) + 1
            if st == "delivered" and str(t.get("updated_at") or "").startswith(target_date):
                delivered_today.append(str(t["id"]))
            if st in ("pending_approval", "blocked"):
                attention_needed.append({"id": t["id"], "status": st, "title": t["title"]})

        return {
            "date": target_date,
            "total": len(tasks),
            "by_status": by_status,
            "by_risk": by_risk,
            "delivered_today": delivered_today,
            "attention_needed": attention_needed,
        }

    # ------------------------------------------------------------------
    # Standalone Three-Pool Registry (brains / hands / channels)
    # ------------------------------------------------------------------
    def _ensure_standalone_pools_seeded(self, conn: sqlite3.Connection) -> dict[str, Any]:
        rows = conn.execute("SELECT key, value_json FROM standalone_pools").fetchall()
        defaults = _default_standalone_pools()
        if not rows:
            ts = now_iso()
            for k, v in defaults.items():
                conn.execute(
                    "INSERT INTO standalone_pools(key, value_json, updated_at) VALUES (?, ?, ?)",
                    (k, json.dumps(v, ensure_ascii=False), ts),
                )
            conn.commit()
            return defaults

        loaded: dict[str, Any] = {}
        for r in rows:
            try:
                loaded[str(r["key"])] = json.loads(r["value_json"])
            except json.JSONDecodeError:
                pass
        missing = [k for k in defaults if k not in loaded]
        if missing:
            ts = now_iso()
            for k in missing:
                loaded[k] = defaults[k]
                conn.execute(
                    "INSERT OR REPLACE INTO standalone_pools(key, value_json, updated_at) VALUES (?, ?, ?)",
                    (k, json.dumps(defaults[k], ensure_ascii=False), ts),
                )
            conn.commit()
        return loaded

    @staticmethod
    def _compute_effective_brain_mode(pools_map: dict[str, Any]) -> str:
        configured = str(pools_map.get("brain_mode") or "auto")
        if configured in ("single", "dual_review", "council"):
            return configured
        brains = pools_map.get("brains") if isinstance(pools_map.get("brains"), dict) else {}
        active_count = sum(1 for m in brains.values() if isinstance(m, dict) and m.get("enabled"))
        if active_count <= 1:
            return "single"
        if active_count == 2:
            return "dual_review"
        return "council"

    @classmethod
    def _build_standalone_pools_payload(cls, pools_map: dict[str, Any]) -> dict[str, Any]:
        brains = pools_map.get("brains") if isinstance(pools_map.get("brains"), dict) else {}
        hands = pools_map.get("hands") if isinstance(pools_map.get("hands"), dict) else {}
        channels = pools_map.get("channels") if isinstance(pools_map.get("channels"), dict) else {}

        active_brains = [bid for bid, m in brains.items() if isinstance(m, dict) and m.get("enabled")]
        disabled_brains = [bid for bid in brains if bid not in active_brains]
        primary_brain = next((bid for bid in active_brains if brains[bid].get("primary")), None)
        if primary_brain is None and active_brains:
            primary_brain = active_brains[0]

        active_hands = [hid for hid, m in hands.items() if isinstance(m, dict) and m.get("enabled")]
        disabled_hands = [hid for hid in hands if hid not in active_hands]
        active_channels = [cid for cid, m in channels.items() if isinstance(m, dict) and m.get("enabled")]

        return {
            "available": True,
            "mode": "standalone",
            "claude_auto_enabled": bool(pools_map.get("claude_auto_enabled", False)),
            "brain_mode": str(pools_map.get("brain_mode") or "auto"),
            "effective_brain_mode": cls._compute_effective_brain_mode(pools_map),
            "primary_brain": primary_brain,
            "active_brains": active_brains,
            "disabled_brains": disabled_brains,
            "active_channels": active_channels,
            "active_hands": active_hands,
            "disabled_hands": disabled_hands,
            "brains": brains,
            "channels": channels,
            "hands": hands,
        }

    def get_standalone_pools(self) -> dict[str, Any]:
        with self._write_lock:
            conn = self._connect()
            pools_map = self._ensure_standalone_pools_seeded(conn)
        return self._build_standalone_pools_payload(pools_map)

    def _save_standalone_pool_key(self, conn: sqlite3.Connection, key: str, value: Any) -> None:
        conn.execute(
            """
            INSERT INTO standalone_pools(key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, ensure_ascii=False), now_iso()),
        )

    def toggle_standalone_pool(
        self,
        pool: str,
        member_id: str,
        enabled: bool | None = None,
        *,
        confirm_claude_auto: bool = False,
    ) -> dict[str, Any]:
        clean_id = (member_id or "").strip()
        clean_pool = (pool or "auto").strip() or "auto"
        if not clean_id:
            raise ValueError("member_id is required")
        if clean_pool not in ("auto", "brains", "hands", "channels"):
            raise ValueError("pool must be one of auto|brains|hands|channels")

        with self._write_lock:
            conn = self._connect()
            pools_map = self._ensure_standalone_pools_seeded(conn)

            if clean_id == "antigravity_brain" and clean_pool in ("auto", "brains"):
                clean_id = "google_gemini"
                clean_pool = "brains"

            if clean_id == "claude_auto" and not confirm_claude_auto:
                currently_on = bool(pools_map.get("hands", {}).get("claude_auto", {}).get("enabled", False))
                if enabled is True or (enabled is None and not currently_on):
                    raise PermissionError(
                        "claude_auto is locked OFF by default; explicit confirm_claude_auto=true is required."
                    )

            resolved_pool = ""
            if clean_pool == "auto":
                for p_name in ("brains", "hands", "channels"):
                    if clean_id in (pools_map.get(p_name) or {}):
                        resolved_pool = p_name
                        break
            elif clean_id in (pools_map.get(clean_pool) or {}):
                resolved_pool = clean_pool

            if not resolved_pool:
                raise KeyError(f"Unknown pool member '{clean_id}' in '{clean_pool}'")

            pool_dict = pools_map[resolved_pool]
            entry = pool_dict[clean_id]
            current = bool(entry.get("enabled", False))
            target = bool(enabled) if enabled is not None else (not current)

            if resolved_pool == "brains":
                active_brains = [bid for bid, m in pool_dict.items() if m.get("enabled")]
                if not target and current and len(active_brains) <= 1:
                    raise PermissionError(
                        "至少保留 1 个开启的主大脑，请先开启替代大脑（如 claude_brain / openai_codex）后再关闭当前大脑"
                    )
                entry["enabled"] = target
                if target:
                    entry.setdefault("primary", False)
                    enabled_now = [bid for bid, m in pool_dict.items() if m.get("enabled")]
                    if enabled_now and not any(pool_dict[b].get("primary") for b in enabled_now):
                        pool_dict[enabled_now[0]]["primary"] = True
                elif entry.get("primary"):
                    entry["primary"] = False
                    enabled_now = [bid for bid, m in pool_dict.items() if m.get("enabled")]
                    if enabled_now:
                        pool_dict[enabled_now[0]]["primary"] = True
            else:
                if entry.get("locked") and not target:
                    raise PermissionError(f"member '{clean_id}' is locked and cannot be disabled.")
                entry["enabled"] = target
                if resolved_pool == "hands" and clean_id == "claude_auto":
                    pools_map["claude_auto_enabled"] = target
                    self._save_standalone_pool_key(conn, "claude_auto_enabled", target)

            self._save_standalone_pool_key(conn, resolved_pool, pool_dict)
            conn.commit()
            payload = self._build_standalone_pools_payload(pools_map)

        action = "enable" if enabled is True else ("disable" if enabled is False else "toggle")
        return {
            "action": action,
            "mode": "standalone",
            "pool": resolved_pool,
            "id": clean_id,
            "previous": current,
            "enabled": target,
            "claude_auto_enabled": payload["claude_auto_enabled"],
            "effective_brain_mode": payload["effective_brain_mode"],
            "active_brains": payload["active_brains"],
            "primary_brain": payload["primary_brain"],
        }

    def set_standalone_primary_brain(self, brain_id: str) -> dict[str, Any]:
        clean_id = (brain_id or "").strip()
        if not clean_id:
            raise ValueError("brain_id is required")
        if clean_id == "antigravity_brain":
            clean_id = "google_gemini"

        with self._write_lock:
            conn = self._connect()
            pools_map = self._ensure_standalone_pools_seeded(conn)
            brains = pools_map.get("brains") or {}
            if clean_id not in brains:
                raise ValueError(f"unknown brain_id '{clean_id}'. Valid IDs: {', '.join(brains.keys())}")
            for meta in brains.values():
                meta["primary"] = False
            brains[clean_id]["enabled"] = True
            brains[clean_id]["primary"] = True
            self._save_standalone_pool_key(conn, "brains", brains)
            conn.commit()
            payload = self._build_standalone_pools_payload(pools_map)

        return {
            "action": "set-primary",
            "mode": "standalone",
            "brain_id": clean_id,
            "primary_brain": payload["primary_brain"],
            "effective_brain_mode": payload["effective_brain_mode"],
            "active_brains": payload["active_brains"],
        }

    def set_standalone_brain_mode(self, mode: str) -> dict[str, Any]:
        clean_mode = (mode or "").strip()
        if clean_mode not in VALID_BRAIN_MODES:
            raise ValueError("mode must be one of auto|single|dual_review|council")

        with self._write_lock:
            conn = self._connect()
            pools_map = self._ensure_standalone_pools_seeded(conn)
            pools_map["brain_mode"] = clean_mode
            self._save_standalone_pool_key(conn, "brain_mode", clean_mode)
            conn.commit()
            payload = self._build_standalone_pools_payload(pools_map)

        return {
            "action": "set-mode",
            "mode": "standalone",
            "brain_mode": clean_mode,
            "effective_brain_mode": payload["effective_brain_mode"],
            "active_brains": payload["active_brains"],
        }

    def add_standalone_pool(
        self,
        pool: str,
        member_id: str,
        label: str,
        ecosystem: str = "",
        role: str = "",
        enabled: bool = False,
    ) -> dict[str, Any]:
        """Add a pluggable member to brains/hands/channels in standalone mode."""
        clean_pool = validate_pool_name(pool)
        clean_id = validate_member_id(member_id)
        clean_label = (label or "").strip()
        if not clean_label:
            raise ValueError("label is required")
        clean_ecosystem = (ecosystem or "").strip()
        clean_role = (role or "").strip()
        target_enabled = bool(enabled)

        with self._write_lock:
            conn = self._connect()
            pools_map = self._ensure_standalone_pools_seeded(conn)
            pool_dict = pools_map.setdefault(clean_pool, {})
            if clean_id in pool_dict:
                raise ValueError(f"'{clean_id}' already exists in pool '{clean_pool}'")

            entry: dict[str, Any] = {
                "enabled": target_enabled,
                "label": clean_label,
                "role": clean_role,
            }
            if clean_ecosystem:
                entry["ecosystem"] = clean_ecosystem
                if clean_pool == "brains":
                    entry["provider"] = clean_ecosystem
            if clean_pool == "brains":
                entry["primary"] = False
            if clean_pool == "channels":
                entry["direction"] = clean_ecosystem or "bidirectional"

            pool_dict[clean_id] = entry
            if clean_pool == "brains" and target_enabled:
                enabled_now = [bid for bid, m in pool_dict.items() if isinstance(m, dict) and m.get("enabled")]
                if enabled_now and not any(pool_dict[b].get("primary") for b in enabled_now):
                    pool_dict[enabled_now[0]]["primary"] = True

            self._save_standalone_pool_key(conn, clean_pool, pool_dict)
            conn.commit()
            payload = self._build_standalone_pools_payload(pools_map)

        return {
            "action": "add",
            "mode": "standalone",
            "pool": clean_pool,
            "id": clean_id,
            "enabled": target_enabled,
            "effective_brain_mode": payload["effective_brain_mode"],
            "active_brains": payload["active_brains"],
            "primary_brain": payload["primary_brain"],
        }

    def remove_standalone_pool(self, pool: str, member_id: str) -> dict[str, Any]:
        """Remove a member from brains/hands/channels in standalone mode."""
        clean_pool = validate_pool_name(pool)
        clean_id = validate_member_id(member_id)

        with self._write_lock:
            conn = self._connect()
            pools_map = self._ensure_standalone_pools_seeded(conn)
            pool_dict = pools_map.get(clean_pool)
            if not isinstance(pool_dict, dict) or clean_id not in pool_dict:
                raise KeyError(f"'{clean_id}' not found in pool '{clean_pool}'")

            entry = pool_dict[clean_id]
            if clean_pool == "brains" and isinstance(entry, dict) and entry.get("enabled"):
                active_brains = [bid for bid, m in pool_dict.items() if isinstance(m, dict) and m.get("enabled")]
                if len(active_brains) <= 1:
                    raise ValueError("至少保留 1 个开启的主大脑，请先启用其他主脑后再移除当前活跃主脑")

            if isinstance(entry, dict) and entry.get("locked"):
                raise PermissionError(f"member '{clean_id}' is locked and cannot be removed.")

            was_primary = bool(isinstance(entry, dict) and entry.get("primary"))
            del pool_dict[clean_id]
            if clean_pool == "brains" and was_primary:
                enabled_now = [bid for bid, m in pool_dict.items() if isinstance(m, dict) and m.get("enabled")]
                if enabled_now and not any(pool_dict[b].get("primary") for b in enabled_now):
                    pool_dict[enabled_now[0]]["primary"] = True

            self._save_standalone_pool_key(conn, clean_pool, pool_dict)
            conn.commit()
            payload = self._build_standalone_pools_payload(pools_map)

        return {
            "action": "remove",
            "mode": "standalone",
            "pool": clean_pool,
            "id": clean_id,
            "effective_brain_mode": payload["effective_brain_mode"],
            "active_brains": payload["active_brains"],
            "primary_brain": payload["primary_brain"],
        }

    # ------------------------------------------------------------------
    # Standalone Handoffs (Zero-External-Memory Fallback)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_standalone_handoff(row: sqlite3.Row) -> dict[str, Any]:
        def _parse(raw: Any) -> list[Any]:
            try:
                val = json.loads(raw or "[]")
                return val if isinstance(val, list) else []
            except json.JSONDecodeError:
                return []

        return {
            "id": int(row["id"]),
            "agent_id": "default",
            "user_id": os.environ.get("AGENT_USER_ID", "boss").strip() or "boss",
            "project": row["project"],
            "goal": row["goal"],
            "completed": _parse(row["completed_json"]),
            "decisions": _parse(row["decisions_json"]),
            "touched_files": _parse(row["touched_files_json"]),
            "open_issues": _parse(row["open_issues_json"]),
            "next_step": row["next_step"],
            "status": row["status"],
            "created_at": row["created_at"],
        }

    def list_standalone_handoffs(self, limit: int = 8) -> list[dict[str, Any]]:
        conn = self._connect()
        rows = conn.execute(
            "SELECT * FROM standalone_handoffs ORDER BY id DESC LIMIT ?",
            (max(1, min(100, int(limit))),),
        ).fetchall()
        return [self._row_to_standalone_handoff(r) for r in rows]

    def save_standalone_handoff(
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

        ts = now_iso()
        with self._write_lock:
            conn = self._connect()
            conn.execute(
                "UPDATE standalone_handoffs SET status = 'closed' WHERE project = ? AND status = 'open'",
                (clean_project,),
            )
            cur = conn.execute(
                """
                INSERT INTO standalone_handoffs(
                    project, goal, completed_json, decisions_json,
                    touched_files_json, open_issues_json, next_step, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    clean_project,
                    clean_goal,
                    _norm(completed),
                    _norm(decisions),
                    _norm(touched_files),
                    _norm(open_issues),
                    clean_next,
                    ts,
                ),
            )
            new_id = int(cur.lastrowid)
            conn.commit()
            row = conn.execute("SELECT * FROM standalone_handoffs WHERE id = ?", (new_id,)).fetchone()
            return self._row_to_standalone_handoff(row)
