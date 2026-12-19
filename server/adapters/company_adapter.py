"""Subprocess adapter wrapping v0.3/v0.4 deterministic Agent Company scripts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from server.catalog import build_catalog_view, get_catalog_preset, validate_member_id, validate_pool_name
from server.config import CommandCenterConfig, redact_secrets, redact_value
from server.db import CommandCenterDB


class CompanyAdapterError(RuntimeError):
    """Raised when an Agent Company v0.3/v0.4 script fails."""

    def __init__(self, message: str, returncode: int = 1) -> None:
        super().__init__(redact_secrets(message))
        self.returncode = returncode


class CompanyAdapter:
    """Thread-safe adapter around hand_switch.py, task_ledger.py, and closed_loop_bus.py."""

    def __init__(self, config: CommandCenterConfig, db: CommandCenterDB | None = None) -> None:
        self.config = config
        self.db = db

    def _is_pools_standalone(self) -> bool:
        return self._script_path("hand_switch.py") is None or self.config.config_path is None

    def _is_ledger_standalone(self) -> bool:
        return self._script_path("task_ledger.py") is None or self.config.ledger_path is None

    def is_standalone(self) -> bool:
        return self._is_pools_standalone() or self._is_ledger_standalone()

    def _script_path(self, name: str) -> Path | None:
        if self.config.v03_dir is None:
            return None
        path = self.config.v03_dir / name
        return path if path.is_file() else None

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if self.config.company_home is not None:
            env["AGENT_COMPANY_HOME"] = str(self.config.company_home)
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def _run_json_script(
        self,
        script_name: str,
        args: list[str],
        *,
        timeout: int = 20,
    ) -> Any:
        script = self._script_path(script_name)
        if script is None:
            raise CompanyAdapterError(f"Missing company script: {script_name}", returncode=2)

        proc = subprocess.run(
            [sys.executable, str(script), *args],
            env=self._build_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or f"{script_name} exited {proc.returncode}").strip()
            raise CompanyAdapterError(err_msg, returncode=proc.returncode)

        raw = (proc.stdout or "").strip()
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CompanyAdapterError(
                f"Invalid JSON from {script_name}: {exc}",
                returncode=1,
            ) from exc

    def _hand_switch_common_args(self) -> list[str]:
        args: list[str] = []
        if self.config.config_path is not None:
            args.extend(["--config", str(self.config.config_path)])
        if self.config.hand_board_path is not None:
            args.extend(["--board-out", str(self.config.hand_board_path)])
        if self.config.brain_board_path is not None:
            args.extend(["--brain-board-out", str(self.config.brain_board_path)])
        return args

    def _ledger_common_args(self, include_config: bool = True) -> list[str]:
        args: list[str] = []
        if self.config.ledger_path is not None:
            args.extend(["--ledger", str(self.config.ledger_path)])
        if self.config.board_path is not None:
            args.extend(["--board", str(self.config.board_path)])
        if include_config and self.config.config_path is not None:
            args.extend(["--config", str(self.config.config_path)])
        return args

    # ------------------------------------------------------------------
    # Three-Pool Management (brains / hands / channels)
    # ------------------------------------------------------------------
    def get_pools(self) -> dict[str, Any]:
        """Return current brains, hands, channels pools without exposing secrets."""
        if self._is_pools_standalone():
            if self.db is not None:
                return redact_value(self.db.get_standalone_pools())
            return {
                "available": False,
                "mode": "standalone",
                "claude_auto_enabled": False,
                "brain_mode": "auto",
                "effective_brain_mode": "single",
                "primary_brain": None,
                "active_brains": [],
                "disabled_brains": [],
                "active_channels": [],
                "active_hands": [],
                "disabled_hands": [],
                "brains": {},
                "channels": {},
                "hands": {},
            }
        data = self._run_json_script(
            "hand_switch.py",
            [*self._hand_switch_common_args(), "status", "--json"],
            timeout=15,
        )
        cleaned = redact_value(data) if isinstance(data, dict) else {}
        cleaned["available"] = True
        return cleaned

    def toggle_pool(
        self,
        pool: str,
        member_id: str,
        enabled: bool | None = None,
        *,
        confirm_claude_auto: bool = False,
    ) -> dict[str, Any]:
        """Enable, disable, or toggle a brain/hand/channel with safety guards."""
        clean_id = (member_id or "").strip()
        clean_pool = (pool or "auto").strip() or "auto"
        if not clean_id:
            raise ValueError("member_id is required")

        if self._is_pools_standalone():
            if self.db is None:
                raise CompanyAdapterError("Standalone DB not configured", returncode=2)
            res = self.db.toggle_standalone_pool(
                clean_pool,
                clean_id,
                enabled=enabled,
                confirm_claude_auto=confirm_claude_auto,
            )
            return redact_value(res)

        if clean_id == "claude_auto" and not confirm_claude_auto:
            if enabled is True:
                raise PermissionError(
                    "claude_auto is locked OFF by default; explicit confirm_claude_auto=true is required."
                )
            if enabled is None:
                pools = self.get_pools()
                currently_on = bool(pools.get("hands", {}).get("claude_auto", {}).get("enabled", False))
                if not currently_on:
                    raise PermissionError(
                        "claude_auto is locked OFF by default; explicit confirm_claude_auto=true is required."
                    )

        action = "toggle"
        if enabled is True:
            action = "enable"
        elif enabled is False:
            action = "disable"

        data = self._run_json_script(
            "hand_switch.py",
            [*self._hand_switch_common_args(), action, clean_id, "--pool", clean_pool, "--json"],
            timeout=15,
        )
        return redact_value(data) if isinstance(data, dict) else {"result": data}

    def set_primary_brain(self, brain_id: str) -> dict[str, Any]:
        """Set a brain as primary (auto-enables it in hand_switch.py)."""
        clean_id = (brain_id or "").strip()
        if not clean_id:
            raise ValueError("brain_id is required")
        if self._is_pools_standalone():
            if self.db is None:
                raise CompanyAdapterError("Standalone DB not configured", returncode=2)
            return redact_value(self.db.set_standalone_primary_brain(clean_id))
        data = self._run_json_script(
            "hand_switch.py",
            [*self._hand_switch_common_args(), "set-primary", clean_id, "--json"],
            timeout=15,
        )
        return redact_value(data) if isinstance(data, dict) else {"result": data}

    def set_brain_mode(self, mode: str) -> dict[str, Any]:
        """Set brain collaboration mode (auto|single|dual_review|council)."""
        clean_mode = (mode or "").strip()
        if clean_mode not in ("auto", "single", "dual_review", "council"):
            raise ValueError("mode must be one of auto|single|dual_review|council")
        if self._is_pools_standalone():
            if self.db is None:
                raise CompanyAdapterError("Standalone DB not configured", returncode=2)
            return redact_value(self.db.set_standalone_brain_mode(clean_mode))
        data = self._run_json_script(
            "hand_switch.py",
            [*self._hand_switch_common_args(), "set-mode", clean_mode, "--json"],
            timeout=15,
        )
        return redact_value(data) if isinstance(data, dict) else {"result": data}

    def get_pool_catalog(self) -> dict[str, Any]:
        """Return universal catalog presets annotated with current installation/enabled flags."""
        return redact_value(build_catalog_view(self.get_pools()))

    def add_pool_member(
        self,
        pool: str,
        member_id: str,
        label: str = "",
        ecosystem: str = "",
        role: str = "",
        enabled: bool = False,
    ) -> dict[str, Any]:
        """Add a mainstream preset or custom member to brains/hands/channels."""
        clean_pool = validate_pool_name(pool)
        clean_id = validate_member_id(member_id)
        preset = get_catalog_preset(clean_pool, clean_id)
        clean_label = (label or (str(preset.get("label") or "") if preset else "")).strip()
        if not clean_label:
            raise ValueError("label is required")
        clean_ecosystem = (ecosystem or (str(preset.get("ecosystem") or "") if preset else "")).strip()
        clean_role = (role or (str(preset.get("role") or "") if preset else "")).strip()
        target_enabled = bool(enabled)

        if clean_id == "claude_auto" and target_enabled:
            raise PermissionError("claude_auto is locked OFF by default; cannot enable via add.")

        if self._is_pools_standalone():
            if self.db is None:
                raise CompanyAdapterError("Standalone DB not configured", returncode=2)
            res = self.db.add_standalone_pool(
                clean_pool,
                clean_id,
                clean_label,
                ecosystem=clean_ecosystem,
                role=clean_role,
                enabled=target_enabled,
            )
            return redact_value(res)

        args = [
            *self._hand_switch_common_args(),
            "add",
            "--pool",
            clean_pool,
            "--id",
            clean_id,
            "--label",
            clean_label,
        ]
        if clean_ecosystem:
            args.extend(["--ecosystem", clean_ecosystem])
        if clean_role:
            args.extend(["--role", clean_role])
        if target_enabled:
            args.append("--enabled")
        args.append("--json")

        try:
            data = self._run_json_script("hand_switch.py", args, timeout=15)
        except CompanyAdapterError as exc:
            msg = str(exc)
            if "already exists" in msg.lower() or "must not be empty" in msg.lower():
                raise ValueError(msg) from exc
            raise
        return redact_value(data) if isinstance(data, dict) else {"result": data}

    def remove_pool_member(self, pool: str, member_id: str) -> dict[str, Any]:
        """Remove a member from brains/hands/channels with last-active-brain protection."""
        clean_pool = validate_pool_name(pool)
        clean_id = validate_member_id(member_id)

        if self._is_pools_standalone():
            if self.db is None:
                raise CompanyAdapterError("Standalone DB not configured", returncode=2)
            res = self.db.remove_standalone_pool(clean_pool, clean_id)
            return redact_value(res)

        try:
            data = self._run_json_script(
                "hand_switch.py",
                [*self._hand_switch_common_args(), "remove", "--pool", clean_pool, "--id", clean_id, "--json"],
                timeout=15,
            )
        except CompanyAdapterError as exc:
            msg = str(exc)
            if "not found" in msg.lower():
                raise KeyError(msg) from exc
            if "至少保留" in msg or "must not be empty" in msg.lower():
                raise ValueError(msg) from exc
            raise
        return redact_value(data) if isinstance(data, dict) else {"result": data}

    # ------------------------------------------------------------------
    # Task Ledger
    # ------------------------------------------------------------------
    def list_tasks(
        self,
        *,
        status: str | None = None,
        risk: str | None = None,
    ) -> list[dict[str, Any]]:
        """List tasks from tasks_v03.json via task_ledger.py or standalone SQLite."""
        if self._is_ledger_standalone():
            if self.db is None:
                return []
            return [redact_value(item) for item in self.db.list_standalone_tasks(status=status, risk=risk)]
        args = [*self._ledger_common_args(include_config=False), "list"]
        if status:
            args.extend(["--status", status])
        if risk:
            args.extend(["--risk", risk])
        args.append("--json")
        data = self._run_json_script("task_ledger.py", args, timeout=15)
        if not isinstance(data, list):
            return []
        return [redact_value(item) for item in data if isinstance(item, dict)]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        """Fetch a single task by ID."""
        if self._is_ledger_standalone() and self.db is not None:
            task = self.db.get_standalone_task(task_id)
            return redact_value(task) if task is not None else None
        for task in self.list_tasks():
            if task.get("id") == task_id:
                return task
        return None

    def get_digest(self, date_str: str | None = None) -> dict[str, Any]:
        """Return task ledger summary digest."""
        if self._is_ledger_standalone():
            if self.db is not None:
                return redact_value(self.db.get_standalone_digest(date_str=date_str))
            return {
                "date": date_str or "",
                "total": 0,
                "by_status": {},
                "by_risk": {},
                "delivered_today": [],
                "attention_needed": [],
            }
        args = [*self._ledger_common_args(include_config=False), "digest"]
        if date_str:
            args.extend(["--date", date_str])
        args.append("--json")
        data = self._run_json_script("task_ledger.py", args, timeout=15)
        return redact_value(data) if isinstance(data, dict) else {}

    def create_task(
        self,
        title: str,
        *,
        risk: str = "L1",
        hand: str = "gemini_flash",
        owner: str = "总助理",
        checklist: list[str] | str | None = None,
        note: str = "",
        source: str = "agent-cockpit",
        status: str | None = None,
    ) -> dict[str, Any]:
        """Create a task in the company ledger or standalone SQLite."""
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("title is required")
        clean_risk = (risk or "L1").strip().upper()
        if clean_risk not in ("L1", "L2", "L3"):
            raise ValueError("risk must be L1, L2, or L3")

        if self._is_ledger_standalone():
            if self.db is None:
                raise CompanyAdapterError("Standalone DB not configured", returncode=2)
            task = self.db.create_standalone_task(
                clean_title,
                risk=clean_risk,
                hand=(hand or "local_agent").strip(),
                owner=(owner or "总助理").strip(),
                checklist=checklist,
                note=note,
                source=(source or "agent-cockpit").strip(),
                status=status,
            )
            return redact_value(task)

        chk_str = ""
        if isinstance(checklist, list):
            chk_str = ";".join(str(x).strip() for x in checklist if str(x).strip())
        elif isinstance(checklist, str):
            chk_str = checklist.strip()

        args = [
            *self._ledger_common_args(include_config=True),
            "create",
            "--title",
            clean_title,
            "--risk",
            clean_risk,
            "--owner",
            (owner or "总助理").strip(),
            "--hand",
            (hand or "gemini_flash").strip(),
            "--source",
            (source or "agent-cockpit").strip(),
        ]
        if chk_str:
            args.extend(["--checklist", chk_str])
        if note:
            args.extend(["--note", note.strip()])
        if status:
            args.extend(["--status", status.strip()])
        args.append("--json")

        data = self._run_json_script("task_ledger.py", args, timeout=15)
        return redact_value(data) if isinstance(data, dict) else {}

    _STATUS_ALIASES: dict[str, str] = {
        "done": "delivered",
        "completed": "delivered",
        "pending": "queued",
        "todo": "queued",
        "open": "queued",
    }

    def update_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        note: str = "",
        hand: str | None = None,
        check_index: int | None = None,
    ) -> dict[str, Any]:
        """Update status, hand, note, or checklist item on an existing task."""
        clean_id = (task_id or "").strip()
        if not clean_id:
            raise ValueError("task_id is required")

        if self._is_ledger_standalone():
            if self.db is None:
                raise CompanyAdapterError("Standalone DB not configured", returncode=2)
            task = self.db.update_standalone_task(
                clean_id,
                status=status,
                note=note,
                hand=hand,
                check_index=check_index,
            )
            return redact_value(task)

        args = [
            *self._ledger_common_args(include_config=True),
            "update",
            "--id",
            clean_id,
        ]
        if status:
            raw_status = status.strip()
            norm_status = self._STATUS_ALIASES.get(raw_status.lower(), raw_status)
            args.extend(["--status", norm_status])
        if note:
            args.extend(["--note", note.strip()])
        if hand:
            args.extend(["--hand", hand.strip()])
        if check_index is not None:
            args.extend(["--check-index", str(int(check_index))])
        args.append("--json")

        data = self._run_json_script("task_ledger.py", args, timeout=15)
        return redact_value(data) if isinstance(data, dict) else {}

    def write_antigravity_fallback_dispatch(
        self,
        *,
        task_id: str,
        title: str,
        instructions: str = "",
        model: str = "flash",
    ) -> dict[str, Any]:
        """Write an offline fallback dispatch file into _交换区/Antigravity-待接单/."""
        queue_name = "Antigravity-待接单"
        if self.config.exchange_dir is None:
            return {"dispatched": False, "hand": "gemini_flash", "queue": queue_name, "package_path": ""}
        queue_dir = self.config.exchange_dir / queue_name
        queue_dir.mkdir(parents=True, exist_ok=True)
        safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in task_id.strip()) or "TASK"
        pkg_path = queue_dir / f"PKG-{safe_id}_to_antigravity.md"
        body_lines = [
            f"# 任务派发包：{safe_id}",
            "",
            f"- **任务 ID**：`{task_id}`",
            f"- **标题**：{title}",
            f"- **建议模型**：`{model or 'flash'}`",
            "- **来源**：Agent Cockpit 离线回退队列（Antigravity Bridge 离线）",
            "",
            "## 执行指令",
            instructions.strip() or f"请处理任务 {task_id}：{title}",
            "",
        ]
        pkg_path.write_text("\n".join(body_lines), encoding="utf-8")
        return {
            "dispatched": True,
            "hand": "gemini_flash",
            "queue": queue_name,
            "package_path": str(pkg_path),
        }

    # ------------------------------------------------------------------
    # Exchange Dispatch & Closed-Loop Bus
    # ------------------------------------------------------------------
    def dispatch_to_exchange(
        self,
        hand: str,
        task_id: str,
        title: str,
        instructions: str = "",
        *,
        launch: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Dispatch a task package to an enabled hand's exchange directory or standalone queue."""
        if self._is_pools_standalone():
            clean_hand = hand.strip() or "local_agent"
            safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in task_id.strip()) or "TASK"
            dispatch_dir = self.config.command_center_db_path.parent / "dispatches"
            pkg_path = dispatch_dir / f"PKG-{safe_id}_to_{clean_hand}.md"
            if not dry_run:
                dispatch_dir.mkdir(parents=True, exist_ok=True)
                pkg_path.write_text(
                    "\n".join(
                        [
                            f"# 任务派发包：{safe_id}",
                            "",
                            f"- **任务 ID**：`{task_id}`",
                            f"- **标题**：{title}",
                            f"- **目标执行手**：`{clean_hand}`",
                            "",
                            "## 执行指令",
                            instructions.strip() or f"请处理任务 {task_id}：{title}",
                            "",
                        ]
                    ),
                    encoding="utf-8",
                )
            return {
                "dispatched": True,
                "mode": "standalone",
                "hand": clean_hand,
                "task_id": task_id,
                "title": title,
                "package_path": str(pkg_path),
            }

        args = [
            *self._hand_switch_common_args(),
            "dispatch",
            "--hand",
            hand.strip(),
            "--task-id",
            task_id.strip(),
            "--title",
            title.strip(),
            "--instructions",
            instructions.strip(),
        ]
        if self.config.ledger_path is not None:
            args.extend(["--ledger", str(self.config.ledger_path)])
        if launch:
            args.append("--launch")
        if dry_run:
            args.append("--dry-run")
        args.append("--json")

        data = self._run_json_script("hand_switch.py", args, timeout=20)
        return redact_value(data) if isinstance(data, dict) else {}

    def run_bus_sweep(
        self,
        *,
        dry_run: bool = True,
        stale_minutes: float = 20.0,
        notify: bool = False,
    ) -> dict[str, Any]:
        """Run closed_loop_bus.py sweep and return structured JSON."""
        if self._script_path("closed_loop_bus.py") is None or self.config.company_home is None:
            return {
                "mode": "standalone",
                "scanned_files": 0,
                "skipped_files": 0,
                "new_receipts": [],
                "new_inbox_tasks": [],
                "stale_tasks": [],
                "errors": [],
                "summary": "Standalone 模式无需扫描外部交换区",
            }

        args: list[str] = []
        if self.config.config_path is not None:
            args.extend(["--config", str(self.config.config_path)])
        if self.config.ledger_path is not None:
            args.extend(["--ledger", str(self.config.ledger_path)])
        if self.config.board_path is not None:
            args.extend(["--board", str(self.config.board_path)])
        args.append("sweep")
        if self.config.exchange_dir is not None:
            args.extend(["--exchange-dir", str(self.config.exchange_dir)])
            args.extend(["--review-dir", str(self.config.exchange_dir / "Antigravity-待验收")])
        if self.config.bus_state_path is not None:
            args.extend(["--state", str(self.config.bus_state_path)])
        args.extend(["--stale-minutes", str(float(stale_minutes))])
        if dry_run:
            args.append("--dry-run")
        elif not notify:
            args.append("--dry-run-notify")
        args.append("--json")

        data = self._run_json_script("closed_loop_bus.py", args, timeout=30)
        return redact_value(data) if isinstance(data, dict) else {}

    # ------------------------------------------------------------------
    # Feishu Inbox Signals (scrubbed)
    # ------------------------------------------------------------------
    def get_recent_feishu_signals(self, limit: int = 10) -> list[dict[str, Any]]:
        """Read tail of feishu_chat_inbox.jsonl without message_id/chat_id."""
        inbox = self.config.feishu_inbox_path
        if inbox is None or not inbox.is_file():
            return []
        try:
            lines = [ln for ln in inbox.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        except OSError:
            return []

        items: list[dict[str, Any]] = []
        for raw in reversed(lines[-max(1, min(100, int(limit))):]):
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            items.append(
                {
                    "ts": str(entry.get("ts") or ""),
                    "route": str(entry.get("route") or ""),
                    "user_text": redact_secrets(str(entry.get("user_text") or "")),
                    "reply_text": redact_secrets(str(entry.get("reply_text") or "")),
                }
            )
        return items
