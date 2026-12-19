"""Comprehensive integration & unit test suite for Agent Cockpit."""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from server.adapters.antigravity_adapter import AntigravityAdapter
from server.adapters.memory_adapter import MemoryAdapter
from server.app import CommandCenterContext, CommandCenterHTTPServer
from server.config import CommandCenterConfig, discover_company_home, redact_secrets


def _create_temp_memory_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE agents (
            agent_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'assistant',
            persona_summary TEXT NOT NULL DEFAULT '',
            style_traits TEXT NOT NULL DEFAULT '[]',
            boundaries TEXT NOT NULL DEFAULT '[]',
            shared_memes TEXT NOT NULL DEFAULT '[]',
            growth_notes TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE relation (
            user_id TEXT PRIMARY KEY,
            declared_type TEXT NOT NULL DEFAULT '未定义',
            declared_at TEXT NOT NULL,
            stock REAL NOT NULL,
            trend REAL NOT NULL,
            unresolved TEXT,
            last_repair TEXT,
            open_debts TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE asm_state (
            user_id TEXT PRIMARY KEY,
            v REAL NOT NULL,
            a REAL NOT NULL,
            d REAL NOT NULL,
            confidence REAL NOT NULL,
            updated_at TEXT NOT NULL,
            baseline TEXT,
            n INTEGER NOT NULL DEFAULT 0,
            last_z TEXT
        );
        CREATE TABLE work_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id TEXT NOT NULL DEFAULT 'default',
            user_id TEXT NOT NULL DEFAULT 'default',
            project TEXT NOT NULL DEFAULT 'global',
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            superseded_by INTEGER,
            importance REAL NOT NULL DEFAULT 0.5,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE handoffs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id TEXT NOT NULL DEFAULT 'default',
            user_id TEXT NOT NULL DEFAULT 'default',
            project TEXT NOT NULL DEFAULT 'global',
            goal TEXT NOT NULL,
            completed TEXT NOT NULL DEFAULT '[]',
            decisions TEXT NOT NULL DEFAULT '[]',
            touched_files TEXT NOT NULL DEFAULT '[]',
            open_issues TEXT NOT NULL DEFAULT '[]',
            next_step TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        INSERT INTO agents(agent_id, name, role, persona_summary, style_traits, created_at, updated_at)
        VALUES ('chief', 'Atlas', 'Chief Assistant', '沉稳靠谱、直白利落的总控助理', '["沉稳靠谱","直白利落"]', '2026-12-08T00:00:00Z', '2026-12-09T00:00:00Z')
        """
    )
    conn.execute(
        """
        INSERT INTO relation(user_id, declared_type, declared_at, stock, trend, updated_at)
        VALUES ('agent:chief::boss', '伙伴', '2026-12-08T00:00:00Z', 0.65, 0.21, '2026-12-10T00:00:00Z')
        """
    )
    conn.execute(
        """
        INSERT INTO asm_state(user_id, v, a, d, confidence, updated_at, n)
        VALUES ('agent:chief::boss', 0.12, 0.2, 0.6, 0.4, '2026-12-10T00:00:00Z', 5)
        """
    )
    conn.execute(
        """
        INSERT INTO work_memories(agent_id, user_id, project, kind, title, content, tags, status, importance, created_at, updated_at)
        VALUES ('chief', 'boss', 'global', 'decision', '零第三方依赖原则', '指挥台服务端只用 Python 标准库。', '["architecture"]', 'active', 0.9, '2026-12-10T00:00:00Z', '2026-12-10T00:00:00Z')
        """
    )
    conn.execute(
        """
        INSERT INTO handoffs(agent_id, user_id, project, goal, completed, decisions, touched_files, open_issues, next_step, status, created_at)
        VALUES ('chief', 'boss', 'global', '上一轮交接目标', '["完成初始化"]', '["保持纯标准库"]', '["server/app.py"]', '[]', '继续测试', 'open', '2026-12-10T00:00:00Z')
        """
    )
    conn.commit()
    conn.close()


def _create_temp_company(root: Path) -> None:
    real_company = discover_company_home()
    if real_company is None:
        raise RuntimeError("Real Agent Company home not found for copying v0.3 scripts in tests")

    v03_src = real_company / "08_机房" / "工具" / "v0.3"
    v03_dst = root / "08_机房" / "工具" / "v0.3"
    cfg_dst = root / "08_机房" / "配置"
    sync_dst = root / "_同步"
    ex_dst = root / "_交换区"
    for d in (
        v03_dst,
        cfg_dst,
        sync_dst,
        root / "04_工作面",
        root / "03_手",
        root / "02_主脑",
        ex_dst / "Trae-工程",
        ex_dst / "DSH-运营" / "_发件",
        ex_dst / "WorkBuddy-办公",
        ex_dst / "Antigravity-待接单",
        ex_dst / "Antigravity-待验收",
    ):
        d.mkdir(parents=True, exist_ok=True)

    for script_name in ("paths_util.py", "hand_switch.py", "task_ledger.py", "closed_loop_bus.py", "feishu_notify.py"):
        src_file = v03_src / script_name
        if src_file.is_file():
            shutil.copy2(src_file, v03_dst / script_name)

    template_src = real_company / "08_机房" / "配置" / "company_config.template.json"
    cfg_data = json.loads(template_src.read_text(encoding="utf-8"))
    cfg_data["feishu_secret"] = "top_secret_value_should_redact"
    cfg_data["feishu_webhook_url"] = "https://open.feishu.cn/open-apis/bot/v2/hook/placeholder-xxxx-9999"
    cfg_data["allowed_feishu_open_ids"] = ["ou_secretuser123456"]
    (cfg_dst / "company_config.local.json").write_text(
        json.dumps(cfg_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    ledger_data = {
        "schema_version": "0.3",
        "updated_at": "2026-12-10T10:00:00+08:00",
        "tasks": [
            {
                "id": "TASK-20261210-01",
                "title": "阻塞中的测试任务",
                "risk": "L1",
                "status": "blocked",
                "owner": "Atlas",
                "hand": "trae",
                "sender_id": "",
                "source": "test",
                "rework_rounds": 0,
                "checklist": [{"text": "步骤一", "done": False}],
                "created_at": "2026-12-10T09:00:00+08:00",
                "updated_at": "2026-12-10T09:30:00+08:00",
                "history": [],
            },
            {
                "id": "TASK-20261210-02",
                "title": "高风险审批测试任务",
                "risk": "L2",
                "status": "pending_approval",
                "owner": "Atlas",
                "hand": "dsh",
                "sender_id": "",
                "source": "test",
                "rework_rounds": 0,
                "checklist": [],
                "created_at": "2026-12-10T09:10:00+08:00",
                "updated_at": "2026-12-10T09:40:00+08:00",
                "history": [],
            },
        ],
    }
    (sync_dst / "tasks_v03.json").write_text(
        json.dumps(ledger_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (sync_dst / "feishu_chat_inbox.jsonl").write_text(
        json.dumps(
            {
                "ts": "2026-12-10T11:00:00+08:00",
                "message_id": "om_secretmsg123456",
                "chat_id": "oc_secretchat123456",
                "route": "feishu-group",
                "user_text": "帮我检查一下今天的阻塞任务清单",
                "reply_text": "收到，马上排查",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


class CommandCenterIntegrationTest(unittest.TestCase):
    """End-to-end tests against a clean-room temp company + memory DB + live HTTP server."""

    def setUp(self) -> None:
        self._saved_ag_addr = os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        self._saved_ag_csrf = os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="cockpit_test_")
        self.root = Path(self.tmp_dir.name)
        self.company_dir = self.root / "company"
        self.memory_db = self.root / "relationship-memory.db"
        self.data_db = self.root / "command_center.db"

        _create_temp_company(self.company_dir)
        _create_temp_memory_db(self.memory_db)

        self.config = CommandCenterConfig.load(
            company_home=self.company_dir,
            memory_db=self.memory_db,
            data_db=self.data_db,
            host="127.0.0.1",
            port=0,
        )
        self.ctx = CommandCenterContext(self.config, watch_interval=0)
        self.server = CommandCenterHTTPServer(("127.0.0.1", 0), self.ctx)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.ctx.shutdown()
        self.server_thread.join(timeout=2.0)
        self.tmp_dir.cleanup()
        if self._saved_ag_addr is not None:
            os.environ["ANTIGRAVITY_LS_ADDRESS"] = self._saved_ag_addr
        if self._saved_ag_csrf is not None:
            os.environ["ANTIGRAVITY_CSRF_TOKEN"] = self._saved_ag_csrf

    def _req(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8")
                return exc.code, json.loads(raw)
            finally:
                exc.close()

    def test_01_health_snapshot_and_secret_redaction(self) -> None:
        code, health = self._req("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertTrue(health["ok"])
        self.assertEqual(health["runtime_mode"], "full_stack")
        self.assertTrue(health["company_home_found"])
        self.assertTrue(health["memory_db_found"])

        code, snap = self._req("GET", "/api/snapshot")
        self.assertEqual(code, 200)
        serialized = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("top_secret_value_should_redact", serialized)
        self.assertNotIn("placeholder-xxxx-9999", serialized)
        self.assertNotIn("om_secretmsg123456", serialized)
        self.assertNotIn("oc_secretchat123456", serialized)
        self.assertNotIn("ou_secretuser123456", serialized)
        self.assertEqual(health["service"], "agent-cockpit")
        self.assertEqual(snap["memory"]["agent"]["name"], "Atlas")
        self.assertGreaterEqual(len(snap["feishu_signals"]), 1)
        self.assertNotIn("message_id", snap["feishu_signals"][0])

        masked = redact_secrets("Authorization: Bearer my_secret_token_99 and sk-abcdef12345678")
        self.assertNotIn("my_secret_token_99", masked)
        self.assertNotIn("sk-abcdef12345678", masked)

    def test_02_task_crud_checklist_and_live_events(self) -> None:
        code, created = self._req(
            "POST",
            "/api/tasks",
            {
                "title": "验证任务创建与检查项",
                "risk": "L1",
                "hand": "trae",
                "checklist": ["子项A", "子项B"],
            },
        )
        self.assertEqual(code, 201)
        tid = created["task"]["id"]
        self.assertEqual(created["task"]["status"], "queued")

        code, patched = self._req(
            "PATCH",
            f"/api/tasks/{tid}",
            {"status": "in_progress", "check_index": 1, "note": "开始处理"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(patched["task"]["status"], "in_progress")
        self.assertTrue(patched["task"]["checklist"][0]["done"])

        code, ev_res = self._req(
            "POST",
            f"/api/tasks/{tid}/events",
            {"type": "task.step", "title": "执行第一步完成", "detail": "一切正常"},
        )
        self.assertEqual(code, 201)
        self.assertEqual(ev_res["event"]["task_id"], tid)

        code, ev_list = self._req("GET", f"/api/tasks/{tid}/events")
        self.assertEqual(code, 200)
        titles = [e["title"] for e in ev_list["events"]]
        self.assertIn("执行第一步完成", titles)

        # Status alias normalization: done -> delivered, and 1-based check_index=2
        code, done_res = self._req(
            "PATCH",
            f"/api/tasks/{tid}",
            {"status": "done", "check_index": 2, "note": "验收交付"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(done_res["task"]["status"], "delivered")
        self.assertTrue(done_res["task"]["checklist"][1]["done"])

        # Offline /spawn for gemini_flash writes fallback dispatch and returns top-level keys
        saved_addr = os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        saved_csrf = os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
        saved_bridge = os.environ.pop("ANTIGRAVITY_BRIDGE_FILE", None)
        try:
            code, created2 = self._req(
                "POST",
                "/api/tasks",
                {"title": "离线回退测试", "risk": "L1", "hand": "gemini_flash", "notes": "前端备注字段"},
            )
            self.assertEqual(code, 201)
            tid2 = created2["task"]["id"]
            self.assertEqual(created2["task"]["history"][0]["note"], "前端备注字段")
            code, spawn_offline = self._req("POST", f"/api/tasks/{tid2}/spawn", {"model": "flash"})
            self.assertEqual(code, 200)
            self.assertIn("conversation_id", spawn_offline)
            self.assertEqual(spawn_offline["conversation_id"], "")
            self.assertTrue(spawn_offline["fallback_queue"])
            self.assertTrue(Path(spawn_offline["fallback_queue"]).is_file())
        finally:
            if saved_addr is not None:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = saved_addr
            if saved_csrf is not None:
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = saved_csrf
            if saved_bridge is not None:
                os.environ["ANTIGRAVITY_BRIDGE_FILE"] = saved_bridge

    def test_03_sse_history_and_live_stream(self) -> None:
        self.ctx.db.append_event("test.history", "历史事件1", task_id="T-HIST")

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        conn.request("GET", "/api/events/stream")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertIn("text/event-stream", resp.getheader("Content-Type") or "")

        received: list[tuple[str, str]] = []

        def _reader() -> None:
            current_event = ""
            while len(received) < 2:
                line = resp.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text.startswith("event: "):
                    current_event = text[7:].strip()
                elif text.startswith("data: "):
                    received.append((current_event, text[6:]))
                    current_event = ""

        t = threading.Thread(target=_reader, daemon=True)
        t.start()

        # Publish a live event after stream connected
        threading.Timer(0.15, lambda: self.ctx.db.append_event("test.live", "实时事件2", task_id="T-LIVE")).start()
        t.join(timeout=3.0)
        conn.close()

        self.assertGreaterEqual(len(received), 2)
        for ev_name, _ in received:
            self.assertEqual(ev_name, "fact")
        parsed_objs = [json.loads(item) for _, item in received]
        self.assertIn("历史事件1", [o["title"] for o in parsed_objs])
        self.assertIn("实时事件2", [o["title"] for o in parsed_objs])
        self.assertIn("test.history", [o["type"] for o in parsed_objs])
        self.assertIn("test.live", [o["type"] for o in parsed_objs])

    def test_04_proactive_scan_and_deduplicated_respond(self) -> None:
        code, scan1 = self._req("POST", "/api/proactive/scan", {"run_sweep": True})
        self.assertEqual(code, 200)
        self.assertGreaterEqual(scan1["newly_opened"], 3)

        cards = scan1["cards"]
        blocked_card = next(c for c in cards if c["task_id"] == "TASK-20261210-01")
        approval_card = next(c for c in cards if c["task_id"] == "TASK-20261210-02")

        # Approve L2 card -> moves task to queued & closes card
        code, app_res = self._req(
            "POST",
            f"/api/proactive/{approval_card['id']}/respond",
            {"action": "approve", "note": "准予执行"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(app_res["card"]["status"], "resolved")
        self.assertEqual(app_res["result"]["task"]["status"], "queued")

        # Dismiss blocked card -> remains suppressed on next scan
        code, dis_res = self._req(
            "POST",
            f"/api/proactive/{blocked_card['id']}/respond",
            {"action": "dismiss", "note": "已知晓"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(dis_res["card"]["status"], "dismissed")

        code, scan2 = self._req("POST", "/api/proactive/scan", {"run_sweep": False})
        self.assertEqual(code, 200)
        open_ids = {c["id"] for c in scan2["cards"]}
        self.assertNotIn(blocked_card["id"], open_ids)
        self.assertNotIn(approval_card["id"], open_ids)

        suggestion_card = next((c for c in scan2["cards"] if c.get("kind") == "suggestion"), None)
        if suggestion_card is not None:
            code, sp_res = self._req(
                "POST",
                f"/api/proactive/{suggestion_card['id']}/respond",
                {"action": "spawn"},
            )
            self.assertEqual(code, 200)
            self.assertIn("conversation_id", sp_res)
            self.assertIn("fallback_queue", sp_res)
            self.assertTrue(sp_res["conversation_id"] or sp_res["fallback_queue"])

    def test_05_pools_toggle_primary_and_guards(self) -> None:
        # Hard guard on claude_auto
        code, blocked_res = self._req(
            "POST",
            "/api/pools/toggle",
            {"pool": "hands", "id": "claude_auto", "enabled": True},
        )
        self.assertEqual(code, 409)
        self.assertIn("claude_auto", blocked_res["error"])

        # Last-brain protection (only google_gemini enabled initially)
        code, last_brain_res = self._req(
            "POST",
            "/api/pools/toggle",
            {"pool": "brains", "id": "google_gemini", "enabled": False},
        )
        self.assertEqual(code, 409)

        # Toggle hand workbuddy off then on
        code, off_res = self._req(
            "POST",
            "/api/pools/toggle",
            {"pool": "hands", "id": "workbuddy", "enabled": False},
        )
        self.assertEqual(code, 200)
        self.assertFalse(off_res["result"]["enabled"])

        # Switch primary brain to claude_brain (auto-enables it)
        code, pri_res = self._req(
            "POST",
            "/api/pools/primary",
            {"brain_id": "claude_brain"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(pri_res["result"]["primary_brain"], "claude_brain")
        self.assertEqual(pri_res["result"]["effective_brain_mode"], "dual_review")

        # Also accept {"id": ...} key for primary brain switch
        code, pri_id_res = self._req(
            "POST",
            "/api/pools/primary",
            {"id": "google_gemini"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(pri_id_res["result"]["primary_brain"], "google_gemini")

    def test_06_memory_read_and_atomic_handoff(self) -> None:
        code, mem = self._req("GET", "/api/memory")
        self.assertEqual(code, 200)
        self.assertTrue(mem["available"])
        self.assertEqual(mem["agent"]["agent_id"], "chief")
        self.assertEqual(mem["agent"]["name"], "Atlas")
        self.assertEqual(mem["soul"]["name"], "Atlas")
        self.assertTrue(mem["soul"]["db_connected"])
        self.assertEqual(mem["soul"]["connection_status"], "connected")
        self.assertEqual(len(mem["handoffs"]), 1)
        self.assertEqual(mem["handoffs"][0]["status"], "open")

        # Fallback persona when no relationship-memory.db exists
        fallback_cfg = CommandCenterConfig.load(
            company_home=self.company_dir,
            memory_db=self.root / "missing-memory.db",
            data_db=self.data_db,
        )
        fallback_mem = MemoryAdapter(fallback_cfg).get_memory_snapshot()
        self.assertFalse(fallback_mem["available"])
        self.assertEqual(fallback_mem["agent"]["agent_id"], "default")
        self.assertEqual(fallback_mem["agent"]["name"], "总助理")
        self.assertEqual(fallback_mem["agent"]["role"], "Chief Assistant")

        soul_undef = MemoryAdapter._build_soul(
            {"name": "Atlas"}, available=True, relation={"declared_type": "未定义", "stock": 0.64}
        )
        self.assertEqual(soul_undef["relationship_status"], "伙伴默契 · 存量 0.6")
        soul_empty = MemoryAdapter._build_soul(
            {"name": "Atlas"}, available=True, relation={"declared_type": "", "stock": 0.6}
        )
        self.assertEqual(soul_empty["relationship_status"], "伙伴默契 · 存量 0.6")

        code, saved = self._req(
            "POST",
            "/api/memory/handoff",
            {
                "project": "global",
                "goal": "完成 Agent Cockpit 后端测试",
                "next_step": "联调前端页面",
                "completed": ["全部 API 落地"],
                "decisions": ["保留纯标准库"],
            },
        )
        self.assertEqual(code, 201)
        self.assertEqual(saved["handoff"]["status"], "open")
        self.assertEqual(saved["handoff"]["agent_id"], "chief")

        code, mem2 = self._req("GET", "/api/memory")
        self.assertEqual(code, 200)
        handoffs = mem2["handoffs"]
        self.assertEqual(len(handoffs), 2)
        self.assertEqual(handoffs[0]["status"], "open")
        self.assertEqual(handoffs[1]["status"], "closed")

        # Multi-persona dynamic selection: latest updated_at by default, or explicit AGENT_PERSONA_ID
        conn = sqlite3.connect(str(self.memory_db))
        conn.execute(
            """
            INSERT INTO agents(agent_id, name, role, persona_summary, style_traits, created_at, updated_at)
            VALUES ('navigator', 'Nova', 'Navigator', '辅助航行助理', '["精准"]', '2026-12-08T00:00:00Z', '2026-12-12T00:00:00Z')
            """
        )
        conn.commit()
        conn.close()

        saved_persona = os.environ.pop("AGENT_PERSONA_ID", None)
        try:
            latest_mem = MemoryAdapter(self.config).get_memory_snapshot()
            self.assertEqual(latest_mem["agent"]["agent_id"], "navigator")
            self.assertEqual(latest_mem["agent"]["name"], "Nova")

            os.environ["AGENT_PERSONA_ID"] = "chief"
            explicit_mem = MemoryAdapter(self.config).get_memory_snapshot()
            self.assertEqual(explicit_mem["agent"]["agent_id"], "chief")
            self.assertEqual(explicit_mem["agent"]["name"], "Atlas")
        finally:
            os.environ.pop("AGENT_PERSONA_ID", None)
            if saved_persona is not None:
                os.environ["AGENT_PERSONA_ID"] = saved_persona

    def test_07_assistant_chat_tier0_and_circuit_breaker(self) -> None:
        # Tier-0 status query
        code, r1 = self._req("POST", "/api/chat", {"message": "看看当前状态和进度 sk-secretkey99999"})
        self.assertEqual(code, 200)
        self.assertEqual(r1["engine"], "tier0_status")
        self.assertIsInstance(r1["reply"], str)
        self.assertEqual(r1["reply"], r1["message"]["content"])
        self.assertNotIn("sk-secretkey99999", r1["message"]["content"])
        self.assertIn("当前账本与三池态势如下", r1["message"]["content"])

        # Tier-0 task creation
        code, r2 = self._req("POST", "/api/chat", {"message": "新建任务：自动化回归验收 L1"})
        self.assertEqual(code, 200)
        self.assertEqual(r2["engine"], "tier0_tasks")
        self.assertIsInstance(r2["reply"], str)
        self.assertIn("TASK-", r2["reply"])
        self.assertTrue(r2["refresh_snapshot"])
        self.assertTrue(r2["task_created"]["id"].startswith("TASK-"))
        self.assertTrue(all("label" in a and "type" in a for a in r2["actions"]))
        self.assertEqual(r2["actions"][0]["type"], "open_task")

        # Tier-0 handoff save (explicit colon + bare phrase auto-synthesis)
        code, r3 = self._req("POST", "/api/chat", {"message": "保存交接：完成后端联调 | 交给前端验证"})
        self.assertEqual(code, 200)
        self.assertEqual(r3["engine"], "tier0_memory")
        self.assertEqual(r3["actions"][0]["type"], "view_memory")
        self.assertTrue(r3["actions"][0]["label"])

        code, r3b = self._req("POST", "/api/chat", {"message": "请帮我整理并保存一份当前阶段的跨会话交接摘要。"})
        self.assertEqual(code, 200)
        self.assertEqual(r3b["engine"], "tier0_memory")
        self.assertIn("handoff #", r3b["reply"])
        self.assertEqual(r3b["actions"][0]["type"], "view_memory")

        # Open-ended fallback + limitedUntil circuit breaker
        self.ctx.db.set_provider_limit("ollama", 60, "test_cooldown")
        code, r4 = self._req("POST", "/api/chat", {"message": "今天有什么整体建议？"})
        self.assertEqual(code, 200)
        self.assertEqual(r4["engine"], "cockpit_local_synthesizer")

    def test_08_antigravity_adapter_offline_and_mock_http(self) -> None:
        # Offline graceful fallback (clear env temporarily)
        saved_addr = os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        saved_csrf = os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
        try:
            adapter = AntigravityAdapter(self.config)
            self.assertFalse(adapter.is_available())
            res = adapter.list_conversations()
            self.assertFalse(res["available"])
            self.assertEqual(res["items"], [])
        finally:
            if saved_addr is not None:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = saved_addr
            if saved_csrf is not None:
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = saved_csrf

        # Mock ConversationService HTTP server
        captured: dict[str, Any] = {}

        class MockAGHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                captured["path"] = self.path
                captured["connect_ver"] = self.headers.get("Connect-Protocol-Version")
                captured["csrf"] = self.headers.get("x-antigravity-csrf-token")
                captured["payload"] = payload

                if self.path.endswith("/CreateConversation"):
                    out = {"conversation": {"id": "conv-mock-123", "annotations": {"title": payload.get("title")}}}
                else:
                    out = {
                        "conversations": [
                            {
                                "id": "conv-mock-123",
                                "annotations": {"title": "测试任务会话"},
                                "state": {
                                    "summary": "正在执行回归验证",
                                    "runState": "RUN_STATE_RUNNING",
                                    "updateTime": "2026-12-14T12:00:00Z",
                                },
                            }
                        ],
                        "nextPageToken": "",
                    }
                raw = json.dumps(out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockAGHandler)
        mock_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        mock_thread.start()
        try:
            os.environ["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{mock_srv.server_address[1]}"
            os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "mock-csrf-value-abc"

            adapter = AntigravityAdapter(self.config)
            self.assertTrue(adapter.is_available())
            created = adapter.create_conversation("测试任务会话", "请执行测试", model="flash")
            self.assertTrue(created["created"])
            self.assertEqual(created["conversation_id"], "conv-mock-123")
            self.assertEqual(captured["path"], "/product.v1.ConversationService/CreateConversation")
            self.assertEqual(captured["connect_ver"], "1")
            self.assertEqual(captured["csrf"], "mock-csrf-value-abc")

            # Verify HTTP /api/conversations returns normalized items + conversations
            code, conv_resp = self._req("GET", "/api/conversations")
            self.assertEqual(code, 200)
            self.assertTrue(conv_resp["available"])
            self.assertEqual(len(conv_resp["items"]), 1)
            self.assertEqual(len(conv_resp["conversations"]), 1)
            self.assertEqual(conv_resp["items"][0]["title"], "测试任务会话")
            self.assertEqual(conv_resp["items"][0]["runState"], "RUNNING")
            self.assertEqual(conv_resp["conversations"][0]["title"], "测试任务会话")
            self.assertEqual(conv_resp["conversations"][0]["runState"], "RUNNING")

            # Verify POST /api/tasks with auto_spawn_conversation + model_tier returns top-level conversation_id
            code, auto_task = self._req(
                "POST",
                "/api/tasks",
                {
                    "title": "自动拉起对话测试",
                    "risk": "L1",
                    "hand": "gemini_flash",
                    "auto_spawn_conversation": True,
                    "model_tier": "pro",
                },
            )
            self.assertEqual(code, 201)
            self.assertEqual(auto_task["conversation_id"], "conv-mock-123")
            self.assertEqual(captured["payload"]["model"], "pro")
        finally:
            os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
            os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
            if saved_addr is not None:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = saved_addr
            if saved_csrf is not None:
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = saved_csrf
            mock_srv.shutdown()
            mock_srv.server_close()
            mock_thread.join(timeout=1.5)

    def _req_url(self, base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8")
                return exc.code, json.loads(raw)
            finally:
                exc.close()

    def test_09_standalone_mode_full_crud_without_company_os(self) -> None:
        standalone_cfg = CommandCenterConfig.load(
            company_home=self.root / "missing-company-os",
            memory_db=self.root / "missing-memory.db",
            data_db=self.root / "standalone_command_center.db",
            host="127.0.0.1",
            port=0,
        )
        self.assertIsNone(standalone_cfg.company_home)
        self.assertIsNone(standalone_cfg.memory_db_path)

        ctx = CommandCenterContext(standalone_cfg, watch_interval=0)
        srv = CommandCenterHTTPServer(("127.0.0.1", 0), ctx)
        base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            code, health = self._req_url(base_url, "GET", "/api/health")
            self.assertEqual(code, 200)
            self.assertEqual(health["runtime_mode"], "standalone")
            self.assertFalse(health["company_home_found"])
            self.assertFalse(health["memory_db_found"])

            code, snap = self._req_url(base_url, "GET", "/api/snapshot")
            self.assertEqual(code, 200)
            self.assertEqual(snap["pools"]["mode"], "standalone")
            self.assertTrue(snap["pools"]["available"])
            self.assertEqual(snap["pools"]["primary_brain"], "google_gemini")
            self.assertTrue(snap["memory"]["soul"]["db_connected"])
            self.assertEqual(snap["memory"]["soul"]["connection_label"], "本地独立记忆库 (Standalone)")

            # Standalone task CRUD + 1-based checklist toggle + status normalization
            code, created = self._req_url(
                base_url,
                "POST",
                "/api/tasks",
                {
                    "title": "独立模式任务测试",
                    "risk": "L1",
                    "hand": "local_agent",
                    "checklist": ["步骤A", "步骤B"],
                },
            )
            self.assertEqual(code, 201)
            tid = created["task"]["id"]
            self.assertTrue(tid.startswith("TASK-"))
            self.assertEqual(created["task"]["status"], "queued")

            code, p1 = self._req_url(
                base_url,
                "PATCH",
                f"/api/tasks/{tid}",
                {"status": "in_progress", "check_index": 1, "note": "推进中"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(p1["task"]["status"], "in_progress")
            self.assertTrue(p1["task"]["checklist"][0]["done"])

            # Toggle item 1 off, then item 2 on, and normalize done -> delivered
            code, p2 = self._req_url(
                base_url,
                "PATCH",
                f"/api/tasks/{tid}",
                {"check_index": 1},
            )
            self.assertEqual(code, 200)
            self.assertFalse(p2["task"]["checklist"][0]["done"])

            code, p3 = self._req_url(
                base_url,
                "PATCH",
                f"/api/tasks/{tid}",
                {"status": "done", "check_index": 2, "note": "完成"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(p3["task"]["status"], "delivered")
            self.assertTrue(p3["task"]["checklist"][1]["done"])

            # Standalone pools guards & primary switch
            code, guard_res = self._req_url(
                base_url,
                "POST",
                "/api/pools/toggle",
                {"pool": "brains", "id": "google_gemini", "enabled": False},
            )
            self.assertEqual(code, 409)

            code, claude_guard = self._req_url(
                base_url,
                "POST",
                "/api/pools/toggle",
                {"pool": "hands", "id": "claude_auto", "enabled": True},
            )
            self.assertEqual(code, 409)

            code, pri_res = self._req_url(
                base_url,
                "POST",
                "/api/pools/primary",
                {"brain_id": "claude_brain"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(pri_res["result"]["primary_brain"], "claude_brain")
            self.assertEqual(pri_res["result"]["effective_brain_mode"], "dual_review")

            # Standalone bus sweep returns clean standalone payload
            code, sweep = self._req_url(base_url, "POST", "/api/bus/sweep", {"dry_run": True})
            self.assertEqual(code, 200)
            self.assertEqual(sweep["mode"], "standalone")
            self.assertEqual(sweep["scanned_files"], 0)
            self.assertIn("Standalone", sweep["summary"])

            # Standalone handoff atomically closes previous open handoff
            code, h1 = self._req_url(
                base_url,
                "POST",
                "/api/memory/handoff",
                {"project": "global", "goal": "第一轮目标", "next_step": "进入第二轮"},
            )
            self.assertEqual(code, 201)
            self.assertEqual(h1["handoff"]["status"], "open")

            code, h2 = self._req_url(
                base_url,
                "POST",
                "/api/memory/handoff",
                {"project": "global", "goal": "第二轮目标", "next_step": "交付发布"},
            )
            self.assertEqual(code, 201)
            code, mem = self._req_url(base_url, "GET", "/api/memory")
            self.assertEqual(code, 200)
            self.assertEqual(len(mem["handoffs"]), 2)
            self.assertEqual(mem["handoffs"][0]["status"], "open")
            self.assertEqual(mem["handoffs"][1]["status"], "closed")

            # Standalone chat creates task and queries status without external scripts
            code, chat_create = self._req_url(
                base_url,
                "POST",
                "/api/chat",
                {"message": "新建任务：独立对话建档验证 L1"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(chat_create["engine"], "tier0_tasks")
            self.assertTrue(chat_create["task_created"]["id"].startswith("TASK-"))

            code, chat_status = self._req_url(
                base_url,
                "POST",
                "/api/chat",
                {"message": "看看当前状态"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(chat_status["engine"], "tier0_status")
            self.assertIn("claude_brain", chat_status["reply"])
        finally:
            srv.shutdown()
            srv.server_close()
            ctx.shutdown()
            thread.join(timeout=2.0)

    def test_10_attachment_upload_preview_and_chat_binding(self) -> None:
        # 1x1 transparent PNG
        png_b64 = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
            "+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        png_bytes = base64.b64decode(png_b64)

        # Reject disallowed .exe extension
        code, bad_ext = self._req(
            "POST",
            "/api/attachments",
            {
                "filename": "payload.exe",
                "mime_type": "application/octet-stream",
                "data_base64": base64.b64encode(b"MZ").decode("ascii"),
            },
        )
        self.assertEqual(code, 400)
        self.assertIn("Unsupported", bad_ext["error"])

        # Upload valid PNG with data URL prefix and path-like filename
        code, up = self._req(
            "POST",
            "/api/attachments",
            {
                "filename": "../../tmp/截图 测试.png",
                "mime_type": "image/png",
                "data_base64": f"data:image/png;base64,{png_b64}",
            },
        )
        self.assertEqual(code, 201)
        self.assertTrue(up["ok"])
        att = up["attachment"]
        self.assertTrue(att["is_image"])
        self.assertEqual(att["original_name"], "截图 测试.png")
        self.assertEqual(att["size_bytes"], len(png_bytes))
        self.assertTrue(Path(att["saved_path"]).is_file())
        self.assertEqual(Path(att["saved_path"]).read_bytes(), png_bytes)

        # Fetch attachment preview and verify exact bytes + security header
        req = urllib.request.Request(f"{self.base_url}{att['preview_url']}", method="GET")
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("image/png", resp.getheader("Content-Type") or "")
            self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp.read(), png_bytes)

        # Attachment-only chat message (empty text) defaults cleanly
        self.ctx.db.set_provider_limit("ollama", 60, "test_cooldown")
        code, chat_only_att = self._req(
            "POST",
            "/api/chat",
            {"message": "", "attachments": [att]},
        )
        self.assertEqual(code, 200)
        self.assertEqual(chat_only_att["user_message"]["content"], "已发送附件，请记录并待命处理。")
        self.assertEqual(len(chat_only_att["user_message"]["attachments"]), 1)
        self.assertIn(att["saved_path"], chat_only_att["reply"])

        # Chat task creation with attachment binds saved_path into task note
        code, chat_task = self._req(
            "POST",
            "/api/chat",
            {
                "message": "新建任务：分析截图异常 L1",
                "attachments": [att],
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(chat_task["engine"], "tier0_tasks")
        created_tid = chat_task["task_created"]["id"]

        code, snap = self._req("GET", "/api/snapshot")
        self.assertEqual(code, 200)
        linked_task = next(t for t in snap["tasks"] if t["id"] == created_tid)
        self.assertIn(att["saved_path"], linked_task["history"][0]["note"])
        persisted_user_msgs = [m for m in snap["chat_messages"] if m["role"] == "user" and m.get("attachments")]
        self.assertGreaterEqual(len(persisted_user_msgs), 2)
        self.assertEqual(persisted_user_msgs[-1]["attachments"][0]["filename"], att["filename"])

    def test_11_universal_pool_catalog_add_remove(self) -> None:
        # 1. GET /api/pools/catalog contains mainstream presets without polluting snapshot pools
        code, cat = self._req("GET", "/api/pools/catalog")
        self.assertEqual(code, 200)
        self.assertTrue(cat["ok"])
        hand_ids = {item["id"]: item for item in cat["hands"]}
        channel_ids = {item["id"]: item for item in cat["channels"]}
        brain_ids = {item["id"]: item for item in cat["brains"]}
        for hid in ("qwen_code", "claude_code", "openai_codex_cli", "grok_code", "trae", "workbuddy"):
            self.assertIn(hid, hand_ids)
        self.assertIn("discord", channel_ids)
        for bid in ("google_gemini", "qwen_brain", "custom_openai_brain"):
            self.assertIn(bid, brain_ids)

        self.assertTrue(hand_ids["trae"]["installed"])
        self.assertTrue(hand_ids["workbuddy"]["installed"])
        self.assertFalse(hand_ids["qwen_code"]["installed"])
        self.assertFalse(channel_ids["discord"]["installed"])

        code, snap0 = self._req("GET", "/api/snapshot")
        self.assertEqual(code, 200)
        self.assertNotIn("qwen_code", snap0["pools"]["hands"])
        self.assertNotIn("discord", snap0["pools"]["channels"])

        # 2. POST /api/pools/add installs qwen_code and custom tool
        code, add_qwen = self._req(
            "POST",
            "/api/pools/add",
            {
                "pool": "hands",
                "id": "qwen_code",
                "label": "阿里 Qwen Code",
                "ecosystem": "Qwen Code CLI",
                "role": "终端编码执行工具",
                "enabled": True,
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(add_qwen["ok"])
        self.assertIn("qwen_code", add_qwen["pools"]["hands"])
        self.assertTrue(add_qwen["pools"]["hands"]["qwen_code"]["enabled"])
        qwen_cat = next(x for x in add_qwen["catalog"]["hands"] if x["id"] == "qwen_code")
        self.assertTrue(qwen_cat["installed"])
        self.assertTrue(qwen_cat["enabled"])

        code, add_custom = self._req(
            "POST",
            "/api/pools/add",
            {
                "pool": "hands",
                "id": "my_custom_cli",
                "label": "自定义编码手",
                "ecosystem": "Custom CLI",
                "role": "本地自定义命令行工具",
                "enabled": False,
            },
        )
        self.assertEqual(code, 200)
        self.assertIn("my_custom_cli", add_custom["pools"]["hands"])
        self.assertFalse(add_custom["pools"]["hands"]["my_custom_cli"]["enabled"])

        # Invalid IDs and invalid pool rejected with 400
        code, bad_add = self._req(
            "POST",
            "/api/pools/add",
            {"pool": "hands", "id": "Bad ID!", "label": "非法"},
        )
        self.assertEqual(code, 400)
        code, bad_pool = self._req(
            "POST",
            "/api/pools/add",
            {"pool": "unknown_pool", "id": "valid_id", "label": "非法维度"},
        )
        self.assertEqual(code, 400)

        # 3. POST /api/pools/remove removes members and rejects invalid IDs & sole active brain
        code, bad_rm = self._req(
            "POST",
            "/api/pools/remove",
            {"pool": "hands", "id": "Invalid!ID"},
        )
        self.assertEqual(code, 400)

        code, rm_sole = self._req(
            "POST",
            "/api/pools/remove",
            {"pool": "brains", "id": "google_gemini"},
        )
        self.assertEqual(code, 400)

        code, rm_qwen = self._req(
            "POST",
            "/api/pools/remove",
            {"pool": "hands", "id": "qwen_code"},
        )
        self.assertEqual(code, 200)
        self.assertNotIn("qwen_code", rm_qwen["pools"]["hands"])
        qwen_cat_after = next(x for x in rm_qwen["catalog"]["hands"] if x["id"] == "qwen_code")
        self.assertFalse(qwen_cat_after["installed"])

        code, rm_custom = self._req(
            "POST",
            "/api/pools/remove",
            {"pool": "hands", "id": "my_custom_cli"},
        )
        self.assertEqual(code, 200)
        self.assertNotIn("my_custom_cli", rm_custom["pools"]["hands"])

        events = self.ctx.db.list_events(limit=20)
        pool_events = [e for e in events if e["type"] == "pool_updated"]
        self.assertGreaterEqual(len(pool_events), 4)

        # 4. Standalone DB & HTTP parity checks
        standalone_cfg = CommandCenterConfig.load(
            company_home=self.root / "missing-company-os-cat",
            memory_db=self.root / "missing-memory-cat.db",
            data_db=self.root / "standalone_catalog.db",
            host="127.0.0.1",
            port=0,
        )
        s_ctx = CommandCenterContext(standalone_cfg, watch_interval=0)
        s_srv = CommandCenterHTTPServer(("127.0.0.1", 0), s_ctx)
        s_url = f"http://127.0.0.1:{s_srv.server_address[1]}"
        s_thread = threading.Thread(target=s_srv.serve_forever, daemon=True)
        s_thread.start()
        try:
            code, s_cat = self._req_url(s_url, "GET", "/api/pools/catalog")
            self.assertEqual(code, 200)
            self.assertFalse(next(x for x in s_cat["hands"] if x["id"] == "qwen_code")["installed"])

            code, s_add = self._req_url(
                s_url,
                "POST",
                "/api/pools/add",
                {"pool": "hands", "id": "qwen_code", "enabled": True},
            )
            self.assertEqual(code, 200)
            self.assertTrue(s_add["pools"]["hands"]["qwen_code"]["enabled"])

            code, s_sole = self._req_url(
                s_url,
                "POST",
                "/api/pools/remove",
                {"pool": "brains", "id": "google_gemini"},
            )
            self.assertEqual(code, 400)

            code, s_rm = self._req_url(
                s_url,
                "POST",
                "/api/pools/remove",
                {"pool": "hands", "id": "qwen_code"},
            )
            self.assertEqual(code, 200)
            self.assertNotIn("qwen_code", s_rm["pools"]["hands"])
        finally:
            s_srv.shutdown()
            s_srv.server_close()
            s_ctx.shutdown()
            s_thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
