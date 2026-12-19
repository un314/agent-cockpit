"""HTTP + SSE server for Agent Cockpit (pure Python 3.11+ stdlib)."""

from __future__ import annotations

import argparse
import base64
import binascii
import datetime as dt
import json
import mimetypes
import os
import queue
import re
import secrets
import sys
import tempfile
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from server import __version__
from server.adapters.antigravity_adapter import AntigravityAdapter
from server.adapters.company_adapter import CompanyAdapter, CompanyAdapterError
from server.adapters.llm_router import LLMRouter
from server.adapters.memory_adapter import MemoryAdapter
from server.chat_engine import AssistantChatEngine
from server.catalog import build_catalog_view
from server.config import CommandCenterConfig, DEFAULT_HOST, DEFAULT_PORT, redact_secrets
from server.db import CommandCenterDB, EventBroker, now_iso
from server.proactive import ProactiveEngine

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/webp", ".webp")

ALLOWED_ATTACHMENT_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".pdf",
    ".txt",
    ".md",
    ".csv",
    ".json",
}
IMAGE_ATTACHMENT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
MAX_ATTACHMENT_JSON_BYTES = 12 * 1024 * 1024
_DATA_URL_RE = re.compile(r"^data:([^;,\s]+)?(?:;[^,]*)?;base64,(.*)$", re.DOTALL | re.IGNORECASE)
_SAFE_STEM_RE = re.compile(r"[^\w\u4e00-\u9fff\-]+")


class CommandCenterContext:
    """Shared runtime services attached to ThreadingHTTPServer."""

    def __init__(self, config: CommandCenterConfig, *, watch_interval: float = 120.0) -> None:
        self.config = config
        self.started_at = time.monotonic()
        self.broker = EventBroker()
        self.db = CommandCenterDB(config.command_center_db_path, broker=self.broker)
        self.company = CompanyAdapter(config, db=self.db)
        self.memory = MemoryAdapter(config, db=self.db)
        self.antigravity = AntigravityAdapter(config)
        self.proactive = ProactiveEngine(config, self.db, self.company, self.antigravity)
        self.llm_router = LLMRouter(config, self.db, self.company)
        self.chat = AssistantChatEngine(
            config,
            self.db,
            self.company,
            self.memory,
            self.antigravity,
            self.proactive,
            self.llm_router,
        )
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        if watch_interval > 0:
            self._watcher_thread = threading.Thread(
                target=self._watcher_loop,
                args=(watch_interval,),
                daemon=True,
                name="cockpit-proactive-watcher",
            )
            self._watcher_thread.start()

    def _watcher_loop(self, interval: float) -> None:
        # Run a gentle initial scan shortly after boot, then every `interval` seconds.
        if self._stop_event.wait(1.0):
            return
        while not self._stop_event.is_set():
            try:
                self.proactive.scan(run_sweep=True)
            except Exception:
                pass
            if self._stop_event.wait(interval):
                break

    def health_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "service": "agent-cockpit",
            "version": __version__,
            "runtime_mode": "standalone" if self.company.is_standalone() else "full_stack",
            "company_home_found": self.config.company_home is not None,
            "ledger_found": bool(self.config.ledger_path and self.config.ledger_path.is_file()),
            "memory_db_found": bool(self.config.memory_db_path and self.config.memory_db_path.is_file()),
            "antigravity_available": self.antigravity.is_available(),
            "uptime_sec": round(time.monotonic() - self.started_at, 2),
            "time": now_iso(),
        }

    def snapshot_payload(self) -> dict[str, Any]:
        pools = self.company.get_pools()
        digest = self.company.get_digest()
        tasks = self.company.list_tasks()
        cards = self.db.list_proactive_cards(include_closed=False)
        events = self.db.list_events(limit=40)
        chat_messages = self.db.list_chat_messages(limit=30)
        memory = self.memory.get_memory_snapshot()
        feishu_signals = self.company.get_recent_feishu_signals(limit=10)
        conversations = self.antigravity.list_conversations(page_size=15)
        provider_limits = self.db.list_provider_limits()
        return {
            "health": self.health_payload(),
            "pools": pools,
            "digest": digest,
            "tasks": tasks,
            "proactive_cards": cards,
            "recent_events": events,
            "chat_messages": chat_messages,
            "memory": memory,
            "feishu_signals": feishu_signals,
            "conversations": conversations,
            "provider_limits": provider_limits,
        }

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._watcher_thread is not None and self._watcher_thread.is_alive():
            self._watcher_thread.join(timeout=1.5)
        self.db.close()


class CommandCenterHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding CommandCenterContext."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        context: CommandCenterContext,
    ) -> None:
        self.ctx = context
        super().__init__(server_address, CommandCenterHandler)


class CommandCenterHandler(BaseHTTPRequestHandler):
    """HTTP + SSE request handler."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    @property
    def ctx(self) -> CommandCenterContext:
        return self.server.ctx  # type: ignore[attr-defined]

    def _cors_origin(self) -> str | None:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return None
        parsed = urlparse(origin)
        if parsed.hostname in ("127.0.0.1", "localhost") and parsed.scheme in ("http", "https"):
            return origin
        return None

    def _send_common_headers(self, content_type: str, content_length: int | None = None) -> None:
        self.send_header("Content-Type", content_type)
        if content_length is not None:
            self.send_header("Content-Length", str(content_length))
        self.send_header("X-Content-Type-Options", "nosniff")
        cors = self._cors_origin()
        if cors:
            self.send_header("Access-Control-Allow-Origin", cors)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_common_headers("application/json; charset=utf-8", len(raw))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"ok": False, "error": redact_secrets(message)})

    def _read_json_body(
        self,
        *,
        allow_empty: bool = False,
        max_bytes: int = 2 * 1024 * 1024,
    ) -> dict[str, Any]:
        length_raw = self.headers.get("Content-Length")
        if not length_raw:
            if allow_empty:
                return {}
            return {}
        try:
            length = int(length_raw)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > max_bytes:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        if not raw.strip():
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_common_headers("text/plain; charset=utf-8", 0)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        try:
            if path == "/api/health":
                self._send_json(200, self.ctx.health_payload())
                return

            if path == "/api/snapshot":
                self._send_json(200, self.ctx.snapshot_payload())
                return

            if path == "/api/events/stream":
                self._handle_sse(query)
                return

            if path == "/api/tasks":
                status_filter = query.get("status", [None])[0]
                risk_filter = query.get("risk", [None])[0]
                tasks = self.ctx.company.list_tasks(status=status_filter, risk=risk_filter)
                digest = self.ctx.company.get_digest()
                self._send_json(200, {"tasks": tasks, "digest": digest})
                return

            if path.startswith("/api/tasks/") and path.endswith("/events"):
                task_id = unquote(path[len("/api/tasks/") : -len("/events")]).strip("/")
                if not task_id:
                    self._send_error_json(400, "task_id is required")
                    return
                limit = int(query.get("limit", ["100"])[0])
                events = self.ctx.db.list_events(limit=limit, task_id=task_id, ascending=True)
                self._send_json(200, {"task_id": task_id, "events": events})
                return

            if path == "/api/memory":
                self._send_json(200, self.ctx.memory.get_memory_snapshot())
                return

            if path == "/api/conversations":
                page_size = int(query.get("page_size", ["20"])[0])
                self._send_json(200, self.ctx.antigravity.list_conversations(page_size=page_size))
                return

            if path == "/api/pools/catalog":
                try:
                    catalog = self.ctx.company.get_pool_catalog()
                    self._send_json(200, {"ok": True, **catalog})
                except PermissionError as exc:
                    self._send_error_json(403, str(exc))
                except ValueError as exc:
                    self._send_error_json(400, str(exc))
                except Exception as exc:
                    self._send_error_json(500, str(exc))
                return

            if path.startswith("/api/attachments/"):
                raw_name = unquote(path[len("/api/attachments/") :])
                self._serve_attachment(raw_name)
                return

            if path.startswith("/api/"):
                self._send_error_json(404, f"Unknown API endpoint: {path}")
                return

            self._serve_web(path)
        except ValueError as exc:
            self._send_error_json(400, str(exc))
        except Exception as exc:
            self._send_error_json(500, str(exc))

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/tasks":
                body = self._read_json_body()
                title = str(body.get("title") or "").strip()
                if not title:
                    self._send_error_json(400, "title is required")
                    return
                note = str(body.get("note") or body.get("notes") or "")
                auto_spawn = bool(body.get("auto_spawn") or body.get("auto_spawn_conversation"))
                model = str(body.get("model") or body.get("model_tier") or "flash").strip() or "flash"
                default_owner = self.ctx.memory.get_assistant_name()
                task = self.ctx.company.create_task(
                    title=title,
                    risk=str(body.get("risk") or "L1"),
                    hand=str(body.get("hand") or "gemini_flash"),
                    owner=str(body.get("owner") or default_owner),
                    checklist=body.get("checklist"),
                    note=note,
                    source=str(body.get("source") or "agent-cockpit"),
                )
                tid = str(task.get("id") or "")
                self.ctx.db.append_event(
                    "task.created",
                    f"新建任务 {tid}：{title}",
                    detail=f"风险={task.get('risk')}｜手={task.get('hand')}",
                    task_id=tid,
                    actor="user",
                )
                spawn_res = None
                conversation_id = ""
                if auto_spawn and task.get("risk") == "L1":
                    spawn_res = self.ctx.antigravity.create_conversation(
                        title=f"{tid}: {title}",
                        prompt_text=f"请执行任务 {tid}：{title}",
                        model=model,
                        tags=["agent-cockpit", tid],
                    )
                    if spawn_res.get("created"):
                        conversation_id = str(spawn_res.get("conversation_id") or "")
                        task = self.ctx.company.update_task(tid, status="in_progress", note="自动拉起 Antigravity 会话")
                        self.ctx.db.append_event(
                            "task.spawned",
                            f"已拉起 {tid} 执行会话",
                            detail=conversation_id,
                            task_id=tid,
                            actor="assistant",
                        )
                resp_payload: dict[str, Any] = {"task": task, "spawn": spawn_res}
                if conversation_id:
                    resp_payload["conversation_id"] = conversation_id
                self._send_json(201, resp_payload)
                return

            if path.startswith("/api/tasks/") and path.endswith("/spawn"):
                task_id = unquote(path[len("/api/tasks/") : -len("/spawn")]).strip("/")
                body = self._read_json_body(allow_empty=True)
                task = self.ctx.company.get_task(task_id)
                if task is None:
                    self._send_error_json(404, f"Task not found: {task_id}")
                    return

                hand = str(body.get("hand") or task.get("hand") or "gemini_flash").strip()
                mode = str(body.get("mode") or "").strip().lower()
                instructions = str(body.get("instructions") or "").strip()
                model = str(body.get("model") or "flash").strip()

                result: dict[str, Any] = {}
                conversation_id = ""
                fallback_queue = ""
                if mode == "exchange" or (hand and hand not in ("antigravity_brain", "gemini_flash", "google_gemini")):
                    dispatch_res = self.ctx.company.dispatch_to_exchange(
                        hand=hand,
                        task_id=task_id,
                        title=str(task.get("title") or task_id),
                        instructions=instructions,
                    )
                    result["dispatch"] = dispatch_res
                    fallback_queue = str(dispatch_res.get("package_path") or "")
                    updated = self.ctx.company.update_task(
                        task_id,
                        status="in_progress",
                        hand=hand,
                        note=f"已派发到 {hand} 交换区",
                    )
                else:
                    conv = self.ctx.antigravity.create_conversation(
                        title=f"{task_id}: {task.get('title')}",
                        prompt_text=instructions or f"请处理任务 {task_id}：{task.get('title')}",
                        model=model,
                        tags=["agent-cockpit", task_id],
                    )
                    result["spawn"] = conv
                    if conv.get("created"):
                        conversation_id = str(conv.get("conversation_id") or "")
                        updated = self.ctx.company.update_task(
                            task_id,
                            status="in_progress",
                            note="已拉起 Antigravity 会话",
                        )
                    else:
                        fallback_res = self.ctx.company.write_antigravity_fallback_dispatch(
                            task_id=task_id,
                            title=str(task.get("title") or task_id),
                            instructions=instructions,
                            model=model,
                        )
                        result["dispatch"] = fallback_res
                        fallback_queue = str(fallback_res.get("package_path") or fallback_res.get("queue") or "")
                        updated = self.ctx.company.update_task(
                            task_id,
                            status=task.get("status"),
                            note=f"Antigravity 离线，已写入回退队列 {fallback_queue}" if fallback_queue else "Antigravity 离线，保持原状态",
                        )

                self.ctx.db.append_event(
                    "task.spawned",
                    f"调度任务 {task_id}（{hand}）",
                    detail=conversation_id or fallback_queue or instructions[:120],
                    task_id=task_id,
                    actor="assistant",
                )
                self._send_json(
                    200,
                    {
                        "task": updated,
                        "conversation_id": conversation_id,
                        "fallback_queue": fallback_queue,
                        **result,
                    },
                )
                return

            if path.startswith("/api/tasks/") and path.endswith("/events"):
                task_id = unquote(path[len("/api/tasks/") : -len("/events")]).strip("/")
                body = self._read_json_body()
                title = str(body.get("title") or "").strip()
                if not title:
                    self._send_error_json(400, "title is required")
                    return
                ev = self.ctx.db.append_event(
                    str(body.get("type") or "task.step"),
                    title,
                    detail=str(body.get("detail") or ""),
                    task_id=task_id,
                    actor=str(body.get("actor") or "assistant"),
                    level=str(body.get("level") or "info"),
                )
                self._send_json(201, {"event": ev})
                return

            if path == "/api/proactive/scan":
                body = self._read_json_body(allow_empty=True)
                run_sweep = bool(body.get("run_sweep", True))
                res = self.ctx.proactive.scan(run_sweep=run_sweep)
                self._send_json(200, res)
                return

            if path.startswith("/api/proactive/") and path.endswith("/respond"):
                card_id = unquote(path[len("/api/proactive/") : -len("/respond")]).strip("/")
                body = self._read_json_body()
                action = str(body.get("action") or "").strip()
                if not action:
                    self._send_error_json(400, "action is required")
                    return
                res = self.ctx.proactive.respond_card(
                    card_id,
                    action,
                    note=str(body.get("note") or ""),
                    hand=body.get("hand"),
                )
                self._send_json(200, res)
                return

            if path == "/api/pools/toggle":
                body = self._read_json_body()
                member_id = str(body.get("id") or body.get("member_id") or "").strip()
                if not member_id:
                    self._send_error_json(400, "id is required")
                    return
                pool = str(body.get("pool") or "auto")
                enabled = body.get("enabled") if "enabled" in body else None
                confirm_claude = bool(body.get("confirm_claude_auto", False))
                res = self.ctx.company.toggle_pool(
                    pool,
                    member_id,
                    enabled=enabled,
                    confirm_claude_auto=confirm_claude,
                )
                self.ctx.db.append_event(
                    "pool.toggled",
                    f"算力与渠道开关变更：{res.get('pool')}/{res.get('id')} -> {'ON' if res.get('enabled') else 'OFF'}",
                    actor="user",
                )
                self._send_json(200, {"result": res, "pools": self.ctx.company.get_pools()})
                return

            if path == "/api/pools/add":
                try:
                    body = self._read_json_body()
                    pool = str(body.get("pool") or "").strip()
                    member_id = str(body.get("id") or body.get("member_id") or "").strip()
                    label = str(body.get("label") or "").strip()
                    ecosystem = str(body.get("ecosystem") or "").strip()
                    role = str(body.get("role") or "").strip()
                    enabled = bool(body.get("enabled", False))
                    res = self.ctx.company.add_pool_member(
                        pool,
                        member_id,
                        label,
                        ecosystem=ecosystem,
                        role=role,
                        enabled=enabled,
                    )
                    pools = self.ctx.company.get_pools()
                    catalog = build_catalog_view(pools)
                    self.ctx.db.append_event(
                        "pool_updated",
                        f"新增接入成员：{pool}/{member_id}" + (f"（{label}）" if label else ""),
                        detail=f"enabled={'true' if enabled else 'false'}",
                        actor="user",
                    )
                    self._send_json(200, {"ok": True, "result": res, "pools": pools, "catalog": catalog})
                except PermissionError as exc:
                    self._send_error_json(403, str(exc))
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_error_json(400, str(exc))
                except Exception as exc:
                    self._send_error_json(500, str(exc))
                return

            if path == "/api/pools/remove":
                try:
                    body = self._read_json_body()
                    pool = str(body.get("pool") or "").strip()
                    member_id = str(body.get("id") or body.get("member_id") or "").strip()
                    res = self.ctx.company.remove_pool_member(pool, member_id)
                    pools = self.ctx.company.get_pools()
                    catalog = build_catalog_view(pools)
                    self.ctx.db.append_event(
                        "pool_updated",
                        f"移除接入成员：{pool}/{member_id}",
                        actor="user",
                    )
                    self._send_json(200, {"ok": True, "result": res, "pools": pools, "catalog": catalog})
                except PermissionError as exc:
                    self._send_error_json(403, str(exc))
                except KeyError as exc:
                    self._send_error_json(404, str(exc))
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_error_json(400, str(exc))
                except Exception as exc:
                    self._send_error_json(500, str(exc))
                return

            if path == "/api/pools/primary":
                body = self._read_json_body()
                brain_id = str(body.get("brain_id") or body.get("id") or "").strip()
                if not brain_id:
                    self._send_error_json(400, "brain_id is required")
                    return
                res = self.ctx.company.set_primary_brain(brain_id)
                self.ctx.db.append_event(
                    "pool.primary_changed",
                    f"主脑切换为 {res.get('primary_brain')}",
                    detail=f"模式={res.get('effective_brain_mode')}",
                    actor="user",
                )
                self._send_json(200, {"result": res, "pools": self.ctx.company.get_pools()})
                return

            if path == "/api/pools/mode":
                body = self._read_json_body()
                mode = str(body.get("mode") or "").strip()
                if not mode:
                    self._send_error_json(400, "mode is required")
                    return
                res = self.ctx.company.set_brain_mode(mode)
                self.ctx.db.append_event(
                    "pool.mode_changed",
                    f"大脑协作模式切换为 {res.get('effective_brain_mode')}",
                    actor="user",
                )
                self._send_json(200, {"result": res, "pools": self.ctx.company.get_pools()})
                return

            if path == "/api/bus/sweep":
                body = self._read_json_body(allow_empty=True)
                dry_run = bool(body.get("dry_run", True))
                stale_minutes = float(body.get("stale_minutes", 20.0))
                res = self.ctx.company.run_bus_sweep(dry_run=dry_run, stale_minutes=stale_minutes)
                self.ctx.db.append_event(
                    "bus.sweep",
                    f"闭环总线巡检完成（mode={res.get('mode')}）",
                    detail=f"scanned={res.get('scanned_files', 0)} receipts={len(res.get('new_receipts') or [])} stale={len(res.get('stale_tasks') or [])}",
                    actor="assistant",
                )
                self._send_json(200, res)
                return

            if path == "/api/memory/handoff":
                body = self._read_json_body()
                saved = self.ctx.memory.save_handoff(
                    project=str(body.get("project") or "global"),
                    goal=str(body.get("goal") or ""),
                    next_step=str(body.get("next_step") or ""),
                    completed=body.get("completed"),
                    decisions=body.get("decisions"),
                    touched_files=body.get("touched_files"),
                    open_issues=body.get("open_issues"),
                )
                self.ctx.db.append_event(
                    "memory.handoff_saved",
                    f"已保存新交接 #{saved['id']}",
                    detail=saved["goal"],
                    actor="user",
                )
                self._send_json(201, {"handoff": saved})
                return

            if path == "/api/attachments":
                body = self._read_json_body(max_bytes=MAX_ATTACHMENT_JSON_BYTES)
                attachment = self._save_attachment(body)
                self.ctx.db.append_event(
                    "attachment.uploaded",
                    f"已保存附件 {attachment['original_name']}",
                    detail=f"{attachment['filename']} ({attachment['size_bytes']} bytes)",
                    actor="user",
                )
                self._send_json(201, {"ok": True, "attachment": attachment})
                return

            if path == "/api/chat":
                body = self._read_json_body()
                msg_text = str(body.get("message") or body.get("content") or body.get("text") or "").strip()
                raw_attachments = body.get("attachments")
                clean_attachments = self._validate_chat_attachments(raw_attachments)
                if not msg_text and not clean_attachments:
                    self._send_error_json(400, "message is required")
                    return
                res = self.ctx.chat.handle_message(msg_text, attachments=clean_attachments)
                self._send_json(200, res)
                return

            self._send_error_json(404, f"Unknown endpoint: {path}")
        except KeyError as exc:
            self._send_error_json(404, str(exc))
        except PermissionError as exc:
            self._send_error_json(409, str(exc))
        except CompanyAdapterError as exc:
            status = 409 if exc.returncode in (2, 3) else 500
            self._send_error_json(status, str(exc))
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_error_json(400, str(exc))
        except FileNotFoundError as exc:
            self._send_error_json(404, str(exc))
        except Exception as exc:
            self._send_error_json(500, str(exc))

    def do_PATCH(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/tasks/"):
                task_id = unquote(path[len("/api/tasks/") :]).strip("/")
                if not task_id or "/" in task_id:
                    self._send_error_json(400, "Invalid task id")
                    return
                body = self._read_json_body()
                updated = self.ctx.company.update_task(
                    task_id,
                    status=body.get("status"),
                    note=str(body.get("note") or ""),
                    hand=body.get("hand"),
                    check_index=body.get("check_index"),
                )
                self.ctx.db.append_event(
                    "task.updated",
                    f"更新任务 {task_id} -> {updated.get('status')}",
                    detail=str(body.get("note") or ""),
                    task_id=task_id,
                    actor="user",
                )
                self._send_json(200, {"task": updated})
                return

            self._send_error_json(404, f"Unknown PATCH endpoint: {path}")
        except KeyError as exc:
            self._send_error_json(404, str(exc))
        except CompanyAdapterError as exc:
            status = 404 if "not found" in str(exc).lower() else (409 if exc.returncode in (2, 3) else 400)
            self._send_error_json(status, str(exc))
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_error_json(400, str(exc))
        except Exception as exc:
            self._send_error_json(500, str(exc))

    def _handle_sse(self, query: dict[str, list[str]]) -> None:
        after_id = 0
        last_ev_hdr = (self.headers.get("Last-Event-ID") or "").strip()
        if last_ev_hdr.isdigit():
            after_id = int(last_ev_hdr)
        elif "after_id" in query and str(query["after_id"][0]).isdigit():
            after_id = int(query["after_id"][0])

        self.send_response(200)
        self._send_common_headers("text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        sub = self.ctx.broker.subscribe()
        try:
            # 1. History replay
            history = self.ctx.db.list_events(limit=30, after_id=after_id, ascending=True)
            self.wfile.write(b": connected\n\n")
            last_sent_id = after_id
            for ev in history:
                payload = json.dumps(ev, ensure_ascii=False)
                chunk = f"id: {ev['id']}\nevent: fact\ndata: {payload}\n\n".encode("utf-8")
                self.wfile.write(chunk)
                last_sent_id = max(last_sent_id, int(ev["id"]))
            self.wfile.flush()

            # 2. Live stream
            while True:
                try:
                    ev = sub.get(timeout=15.0)
                    if int(ev.get("id", 0)) <= last_sent_id:
                        continue
                    payload = json.dumps(ev, ensure_ascii=False)
                    chunk = f"id: {ev['id']}\nevent: fact\ndata: {payload}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    last_sent_id = int(ev["id"])
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            self.ctx.broker.unsubscribe(sub)

    def _serve_web(self, req_path: str) -> None:
        web_dir = self.ctx.config.web_dir.resolve()
        if not web_dir.is_dir():
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "agent-cockpit",
                    "message": "Backend API running; web/ UI not present yet.",
                },
            )
            return

        if req_path in ("/", ""):
            target = web_dir / "index.html"
        elif req_path.startswith("/static/"):
            rel = unquote(req_path[len("/static/") :]).lstrip("/")
            cand1 = web_dir / "static" / rel
            cand2 = web_dir / rel
            target = cand1 if cand1.is_file() else cand2
        else:
            rel = unquote(req_path).lstrip("/")
            target = web_dir / rel

        try:
            resolved = target.resolve()
        except OSError:
            self._send_error_json(404, "Not found")
            return

        if not resolved.is_relative_to(web_dir) or not resolved.is_file():
            self._send_error_json(404, f"File not found: {req_path}")
            return

        ctype, _ = mimetypes.guess_type(str(resolved))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype = f"{ctype}; charset=utf-8"

        data = resolved.read_bytes()
        self.send_response(200)
        self._send_common_headers(ctype, len(data))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _save_attachment(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_name = str(body.get("filename") or "").strip()
        raw_name = raw_name.replace("\\", "/").split("/")[-1].strip()
        if not raw_name:
            raise ValueError("filename is required")

        ext = Path(raw_name).suffix.lower()
        if ext not in ALLOWED_ATTACHMENT_EXTS:
            raise ValueError(
                f"Unsupported attachment extension '{ext or '(none)'}'. "
                f"Allowed: {', '.join(sorted(ALLOWED_ATTACHMENT_EXTS))}"
            )

        data_b64 = str(body.get("data_base64") or "").strip()
        if not data_b64:
            raise ValueError("data_base64 is required")

        declared_mime = str(body.get("mime_type") or "").strip()
        m_data = _DATA_URL_RE.match(data_b64)
        if m_data:
            if not declared_mime and m_data.group(1):
                declared_mime = m_data.group(1).strip()
            data_b64 = m_data.group(2)

        compact_b64 = re.sub(r"\s+", "", data_b64)
        if not compact_b64:
            raise ValueError("data_base64 payload is empty")
        try:
            raw_bytes = base64.b64decode(compact_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"Invalid base64 attachment payload: {exc}") from exc

        if not raw_bytes:
            raise ValueError("Attachment file is empty")
        if len(raw_bytes) > MAX_ATTACHMENT_BYTES:
            raise ValueError(f"Attachment exceeds maximum size of {MAX_ATTACHMENT_BYTES} bytes")

        stem = Path(raw_name).stem
        safe_stem = _SAFE_STEM_RE.sub("_", stem).strip("_")[:60] or "file"
        prefix = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}_"
        safe_filename = f"{prefix}{safe_stem}{ext}"

        att_dir = self.ctx.config.attachments_dir.resolve()
        att_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (att_dir / safe_filename).resolve()
        if not dest_path.is_relative_to(att_dir):
            raise ValueError("Invalid attachment destination path")

        fd, tmp_name = tempfile.mkstemp(prefix=".att_", suffix=".tmp", dir=str(att_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw_bytes)
            os.replace(tmp_path, dest_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

        guessed_mime, _ = mimetypes.guess_type(safe_filename)
        resolved_mime = declared_mime or guessed_mime or "application/octet-stream"
        is_image = ext in IMAGE_ATTACHMENT_EXTS
        return {
            "id": f"ATT-{uuid.uuid4().hex[:10]}",
            "filename": safe_filename,
            "original_name": raw_name,
            "mime_type": resolved_mime,
            "size_bytes": len(raw_bytes),
            "is_image": is_image,
            "saved_path": str(dest_path),
            "preview_url": f"/api/attachments/{quote(safe_filename)}",
        }

    def _serve_attachment(self, raw_name: str) -> None:
        clean_name = (raw_name or "").strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or ".." in clean_name:
            self._send_error_json(400, "Invalid attachment filename")
            return

        att_dir = self.ctx.config.attachments_dir.resolve()
        try:
            resolved = (att_dir / clean_name).resolve()
        except OSError:
            self._send_error_json(404, "Attachment not found")
            return

        if not resolved.is_relative_to(att_dir) or not resolved.is_file():
            self._send_error_json(404, f"Attachment not found: {clean_name}")
            return

        ext = resolved.suffix.lower()
        if ext not in ALLOWED_ATTACHMENT_EXTS:
            self._send_error_json(403, "Forbidden attachment type")
            return

        ctype, _ = mimetypes.guess_type(str(resolved))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json",):
            ctype = f"{ctype}; charset=utf-8"

        data = resolved.read_bytes()
        self.send_response(200)
        self._send_common_headers(ctype, len(data))
        if ext not in IMAGE_ATTACHMENT_EXTS:
            ascii_name = resolved.name.encode("ascii", "ignore").decode("ascii") or f"attachment{ext}"
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(resolved.name)}',
            )
        self.send_header("Cache-Control", "private, max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    def _validate_chat_attachments(self, raw_attachments: Any) -> list[dict[str, Any]]:
        if raw_attachments is None:
            return []
        if not isinstance(raw_attachments, list):
            raise ValueError("attachments must be a list")

        att_dir = self.ctx.config.attachments_dir.resolve()
        cleaned: list[dict[str, Any]] = []
        for item in raw_attachments:
            if not isinstance(item, dict):
                raise ValueError("each attachment must be an object")
            fname = str(item.get("filename") or "").strip()
            if fname:
                if "/" in fname or "\\" in fname or ".." in fname:
                    raise ValueError("invalid attachment filename")
                ext = Path(fname).suffix.lower()
                if ext not in ALLOWED_ATTACHMENT_EXTS:
                    raise ValueError(f"unsupported attachment extension: {ext or '(none)'}")
                resolved = (att_dir / fname).resolve()
                if not resolved.is_relative_to(att_dir):
                    raise ValueError("invalid attachment path")
                saved_path = str(resolved)
                preview_url = f"/api/attachments/{quote(fname)}"
                is_image = ext in IMAGE_ATTACHMENT_EXTS
            else:
                saved_path = str(item.get("saved_path") or "").strip()
                preview_url = str(item.get("preview_url") or "").strip()
                is_image = bool(item.get("is_image", False))
            cleaned.append(
                {
                    "id": str(item.get("id") or ""),
                    "filename": fname,
                    "original_name": str(item.get("original_name") or fname or "attachment"),
                    "mime_type": str(item.get("mime_type") or "application/octet-stream"),
                    "size_bytes": int(item.get("size_bytes") or 0),
                    "is_image": is_image,
                    "saved_path": saved_path,
                    "preview_url": preview_url,
                }
            )
        return cleaned


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Agent Cockpit HTTP+SSE Server")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"Bind host (default {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Bind port (default {DEFAULT_PORT})")
    parser.add_argument("--company-home", default=None, help="Override Agent Company root path")
    parser.add_argument("--memory-db", default=None, help="Override relationship-memory.db path")
    parser.add_argument("--data-db", default=None, help="Override command_center.db path")
    parser.add_argument(
        "--watch-interval",
        type=float,
        default=120.0,
        help="Background zero-token proactive scan interval in seconds (0 disables)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    args = build_parser().parse_args(argv)
    config = CommandCenterConfig.load(
        company_home=args.company_home,
        memory_db=args.memory_db,
        data_db=args.data_db,
        host=args.host,
        port=args.port,
    )
    ctx = CommandCenterContext(config, watch_interval=args.watch_interval)
    server = CommandCenterHTTPServer((config.host, config.port), ctx)
    print(f"Agent Cockpit listening on http://{config.host}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ctx.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
