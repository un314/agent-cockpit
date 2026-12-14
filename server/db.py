"""SQLite WAL state store and thread-safe SSE EventBroker for Agent Cockpit."""

from __future__ import annotations

import datetime as dt
import json
import queue
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any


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
                    actions_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS provider_limits (
                    provider TEXT PRIMARY KEY,
                    limited_until TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT ''
                );
                """
            )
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
    ) -> dict[str, Any]:
        ts = now_iso()
        actions_json = json.dumps(actions or [], ensure_ascii=False)
        with self._write_lock:
            conn = self._connect()
            cur = conn.execute(
                """
                INSERT INTO chat_messages(ts, role, content, engine, primary_brain, actions_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (ts, role, content, engine or "", primary_brain or "", actions_json),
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
            "actions": actions or [],
        }

    def list_chat_messages(self, limit: int = 40) -> list[dict[str, Any]]:
        conn = self._connect()
        rows = conn.execute(
            """
            SELECT id, ts, role, content, engine, primary_brain, actions_json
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
            items.append(
                {
                    "id": int(r["id"]),
                    "ts": r["ts"],
                    "role": r["role"],
                    "content": r["content"],
                    "engine": r["engine"],
                    "primary_brain": r["primary_brain"],
                    "actions": actions if isinstance(actions, list) else [],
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
