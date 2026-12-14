"""Configuration discovery and secret redaction for Agent Cockpit.

Pure Python 3.11+ standard library. Zero hardcoded personal paths or secrets.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18790

_SENSITIVE_FIELD_KEYS = (
    "api_key",
    "feishu_secret",
    "app_secret",
    "feishu_webhook_url",
    "webhook_url",
    "csrf_token",
    "x-antigravity-csrf-token",
    "authorization",
    "password",
    "token",
    "secret",
)

_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{4,}")
_SK_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")
_GH_PAT_RE = re.compile(r"\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{6,}\b")
_FEISHU_WEBHOOK_RE = re.compile(
    r"(https?://open\.feishu\.cn/open-apis/bot/v2/hook/)([^\s\"'<>`]+)",
    re.IGNORECASE,
)
_FEISHU_ID_RE = re.compile(r"\b(?:om|oc|ou)_[A-Za-z0-9]{8,}\b")
_JSON_SECRET_KV_RE = re.compile(
    r'(?i)(["\']?(?:api_key|feishu_secret|app_secret|feishu_webhook_url|webhook_url|'
    r'csrf_token|x-antigravity-csrf-token|message_id|chat_id|open_id|sender_id)["\']?\s*[:=]\s*["\'])'
    r'([^"\'\r\n]+)(["\'])'
)


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Mask API keys, tokens, webhooks, and Feishu IDs in arbitrary text."""
    if not text:
        return text

    masked = str(text)
    candidates: list[str] = []
    if extra_secrets:
        candidates.extend(s for s in extra_secrets if s and len(s) >= 4)

    for env_name in (
        "ANTIGRAVITY_CSRF_TOKEN",
        "DEEPSEEK_API_KEY",
        "FEISHU_APP_SECRET",
        "GITHUB_TOKEN",
    ):
        val = os.environ.get(env_name, "").strip()
        if val and len(val) >= 4:
            candidates.append(val)

    for secret in candidates:
        masked = masked.replace(secret, "[REDACTED]")

    masked = _BEARER_RE.sub(r"\1[REDACTED]", masked)
    masked = _SK_KEY_RE.sub("sk-[REDACTED]", masked)
    masked = _GH_PAT_RE.sub("[REDACTED_PAT]", masked)
    masked = _FEISHU_WEBHOOK_RE.sub(r"\1[REDACTED]", masked)
    masked = _FEISHU_ID_RE.sub("[REDACTED_ID]", masked)
    masked = _JSON_SECRET_KV_RE.sub(r"\1[REDACTED]\3", masked)
    return masked


def redact_value(obj: Any, extra_secrets: list[str] | None = None) -> Any:
    """Recursively redact sensitive keys/values in JSON-serializable objects."""
    if isinstance(obj, str):
        return redact_secrets(obj, extra_secrets=extra_secrets)
    if isinstance(obj, list):
        return [redact_value(item, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            low = str(k).lower()
            if low in ("message_id", "chat_id", "open_id", "sender_id", "allowed_feishu_open_ids"):
                continue
            if any(marker in low for marker in _SENSITIVE_FIELD_KEYS):
                cleaned[k] = "[REDACTED]" if v else ""
            else:
                cleaned[k] = redact_value(v, extra_secrets=extra_secrets)
        return cleaned
    return obj


def _looks_like_company_home(path: Path) -> bool:
    if not path or not path.is_dir():
        return False
    markers = (
        path / "08_机房" / "工具" / "v0.3" / "paths_util.py",
        path / "_同步" / "tasks_v03.json",
        path / "08_机房" / "配置" / "company_config.template.json",
    )
    return any(marker.is_file() for marker in markers)


def discover_company_home(
    explicit: str | Path | None = None,
    repo_root: Path | None = None,
) -> Path | None:
    """Resolve Agent Company home dynamically without hardcoded drive paths."""
    if explicit is not None and str(explicit).strip():
        candidate = Path(explicit).expanduser().resolve()
        return candidate if candidate.exists() else None

    env_home = os.environ.get("AGENT_COMPANY_HOME", "").strip()
    if env_home:
        candidate = Path(env_home).expanduser().resolve()
        if candidate.exists():
            return candidate

    root = (repo_root or Path(__file__).resolve().parents[1]).resolve()
    candidates: list[Path] = []
    for ancestor in (root, *root.parents):
        candidates.append(ancestor)
        candidates.append(ancestor / "智能体公司")
    if root.anchor:
        candidates.append(Path(root.anchor) / "智能体公司")
    candidates.append(Path.home() / "智能体公司")

    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if _looks_like_company_home(resolved):
            return resolved
    return None


def _extract_db_arg(args: Any) -> str | None:
    if not isinstance(args, list):
        return None
    for idx, raw in enumerate(args):
        token = str(raw).strip()
        if token == "--db" and idx + 1 < len(args):
            return str(args[idx + 1]).strip()
        if token.startswith("--db="):
            return token.split("=", 1)[1].strip()
    return None


def discover_memory_db(explicit: str | Path | None = None) -> Path | None:
    """Resolve relationship-memory SQLite DB path via env or mcp_config.json."""
    if explicit is not None and str(explicit).strip():
        candidate = Path(explicit).expanduser().resolve()
        return candidate if candidate.is_file() else None

    env_db = os.environ.get("RELATIONSHIP_MEMORY_DB", "").strip()
    if env_db:
        candidate = Path(env_db).expanduser().resolve()
        if candidate.is_file():
            return candidate

    mcp_cfg_path = Path.home() / ".gemini" / "config" / "mcp_config.json"
    if mcp_cfg_path.is_file():
        try:
            data = json.loads(mcp_cfg_path.read_text(encoding="utf-8-sig"))
            servers = data.get("mcpServers") if isinstance(data, dict) else None
            rel_srv = servers.get("relationship-memory") if isinstance(servers, dict) else None
            db_arg = _extract_db_arg(rel_srv.get("args") if isinstance(rel_srv, dict) else None)
            if db_arg:
                candidate = Path(db_arg).expanduser().resolve()
                if candidate.is_file():
                    return candidate
        except (OSError, json.JSONDecodeError):
            pass
    return None


@dataclass(slots=True)
class CommandCenterConfig:
    """Resolved runtime configuration for Agent Cockpit."""

    repo_root: Path
    company_home: Path | None
    v03_dir: Path | None
    config_path: Path | None
    ledger_path: Path | None
    board_path: Path | None
    hand_board_path: Path | None
    brain_board_path: Path | None
    exchange_dir: Path | None
    feishu_inbox_path: Path | None
    bus_state_path: Path | None
    memory_db_path: Path | None
    command_center_db_path: Path
    attachments_dir: Path
    web_dir: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT

    @classmethod
    def load(
        cls,
        *,
        company_home: str | Path | None = None,
        memory_db: str | Path | None = None,
        data_db: str | Path | None = None,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
    ) -> "CommandCenterConfig":
        repo_root = Path(__file__).resolve().parents[1]
        resolved_company = discover_company_home(explicit=company_home, repo_root=repo_root)
        resolved_memory = discover_memory_db(explicit=memory_db)

        v03_dir: Path | None = None
        config_path: Path | None = None
        ledger_path: Path | None = None
        board_path: Path | None = None
        hand_board_path: Path | None = None
        brain_board_path: Path | None = None
        exchange_dir: Path | None = None
        feishu_inbox_path: Path | None = None
        bus_state_path: Path | None = None

        if resolved_company is not None:
            cand_v03 = resolved_company / "08_机房" / "工具" / "v0.3"
            if cand_v03.is_dir():
                v03_dir = cand_v03
            local_cfg = resolved_company / "08_机房" / "配置" / "company_config.local.json"
            tmpl_cfg = resolved_company / "08_机房" / "配置" / "company_config.template.json"
            if local_cfg.is_file():
                config_path = local_cfg
            elif tmpl_cfg.is_file():
                config_path = tmpl_cfg
            ledger_path = resolved_company / "_同步" / "tasks_v03.json"
            board_path = resolved_company / "04_工作面" / "v0.3_任务总看板.md"
            hand_board_path = resolved_company / "03_手" / "当前手开关状态看板.md"
            brain_board_path = resolved_company / "02_主脑" / "当前大脑与渠道状态看板.md"
            exchange_dir = resolved_company / "_交换区"
            feishu_inbox_path = resolved_company / "_同步" / "feishu_chat_inbox.jsonl"
            bus_state_path = resolved_company / "_同步" / "bus_seen.json"

        if data_db is not None and str(data_db).strip():
            cc_db_path = Path(data_db).expanduser().resolve()
        elif os.environ.get("AGENT_COCKPIT_DB", "").strip():
            cc_db_path = Path(os.environ["AGENT_COCKPIT_DB"].strip()).expanduser().resolve()
        elif resolved_company is not None:
            cc_db_path = resolved_company / "_同步" / "command_center.db"
        else:
            cc_db_path = Path(tempfile.gettempdir()) / "agent_cockpit" / "command_center.db"

        if resolved_company is not None:
            attachments_dir = resolved_company / "_交换区" / "附件"
        else:
            attachments_dir = cc_db_path.parent / "attachments"

        return cls(
            repo_root=repo_root,
            company_home=resolved_company,
            v03_dir=v03_dir,
            config_path=config_path,
            ledger_path=ledger_path,
            board_path=board_path,
            hand_board_path=hand_board_path,
            brain_board_path=brain_board_path,
            exchange_dir=exchange_dir,
            feishu_inbox_path=feishu_inbox_path,
            bus_state_path=bus_state_path,
            memory_db_path=resolved_memory,
            command_center_db_path=cc_db_path,
            attachments_dir=attachments_dir,
            web_dir=repo_root / "web",
            host=host,
            port=port,
        )

    def read_company_config(self) -> dict[str, Any]:
        """Read company config JSON safely if present."""
        if self.config_path is None or not self.config_path.is_file():
            return {}
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}
