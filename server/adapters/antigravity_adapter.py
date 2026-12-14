"""Antigravity ConversationService HTTP+JSON Connect adapter."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from server.config import CommandCenterConfig, redact_secrets


class AntigravityAdapter:
    """Connect HTTP+JSON client for Antigravity local ConversationService."""

    def __init__(self, config: CommandCenterConfig) -> None:
        self.config = config

    def _resolve_credentials(self) -> tuple[str, str, str]:
        """Return (address, csrf_token, project_id) from env or optional runtime bridge file."""
        addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()

        if addr and csrf:
            return addr, csrf, project_id

        bridge_candidates: list[Path] = []
        env_bridge = os.environ.get("ANTIGRAVITY_BRIDGE_FILE", "").strip()
        if env_bridge:
            bridge_candidates.append(Path(env_bridge).expanduser())
        if self.config.company_home is not None:
            bridge_candidates.append(self.config.company_home / "_同步" / "ag_runtime_bridge.json")

        for path in bridge_candidates:
            if path.is_file():
                try:
                    data = json.loads(path.read_text(encoding="utf-8-sig"))
                    if isinstance(data, dict):
                        addr = addr or str(data.get("address") or "").strip()
                        csrf = csrf or str(data.get("csrf_token") or "").strip()
                        project_id = project_id or str(data.get("project_id") or "").strip()
                except (OSError, json.JSONDecodeError):
                    pass

        return addr, csrf, project_id

    def is_available(self) -> bool:
        addr, csrf, _ = self._resolve_credentials()
        return bool(addr and csrf)

    def _call(self, method: str, payload: dict[str, Any], *, timeout: float = 8.0) -> dict[str, Any]:
        addr, csrf, _ = self._resolve_credentials()
        if not addr or not csrf:
            raise RuntimeError("Antigravity ConversationService credentials not configured in current process.")

        url = f"http://{addr}/product.v1.ConversationService/{method}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip() else {}
                return parsed if isinstance(parsed, dict) else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
            raise RuntimeError(redact_secrets(f"HTTP {exc.code}: {err_body[:300]}", extra_secrets=[csrf])) from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(redact_secrets(str(exc), extra_secrets=[csrf])) from exc

    @staticmethod
    def _normalize_conversation(raw: dict[str, Any]) -> dict[str, Any]:
        item = dict(raw)
        cid = str(raw.get("id") or "")
        annotations = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
        st = raw.get("state") if isinstance(raw.get("state"), dict) else {}
        summary = str(raw.get("summary") or st.get("summary") or "")
        title = str(raw.get("title") or annotations.get("title") or summary or cid)
        raw_rs = str(raw.get("runState") or st.get("runState") or raw.get("status") or "IDLE")
        run_state = raw_rs[len("RUN_STATE_") :] if raw_rs.startswith("RUN_STATE_") else raw_rs
        update_time = str(raw.get("updateTime") or st.get("updateTime") or raw.get("updated_at") or "")
        item.update(
            {
                "id": cid,
                "title": title,
                "summary": summary,
                "runState": run_state or "IDLE",
                "updateTime": update_time,
            }
        )
        return item

    def list_conversations(self, page_size: int = 20) -> dict[str, Any]:
        """List active interactive Antigravity conversations with graceful offline fallback."""
        if not self.is_available():
            return {
                "available": False,
                "items": [],
                "conversations": [],
                "error": "Antigravity ConversationService offline (ANTIGRAVITY_LS_ADDRESS/CSRF not set).",
            }
        try:
            data = self._call(
                "ListConversations",
                {"pageSize": max(1, min(100, int(page_size))), "includeArchived": False},
            )
            raw_items = data.get("conversations")
            items = (
                [self._normalize_conversation(item) for item in raw_items if isinstance(item, dict)]
                if isinstance(raw_items, list)
                else []
            )
            return {
                "available": True,
                "items": items,
                "conversations": items,
                "next_page_token": str(data.get("nextPageToken") or ""),
            }
        except Exception as exc:
            return {
                "available": False,
                "items": [],
                "conversations": [],
                "error": redact_secrets(str(exc)),
            }

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        """Fetch metadata and runState for one conversation."""
        if not self.is_available():
            return {"available": False, "conversation": None, "error": "Antigravity ConversationService offline."}
        try:
            data = self._call("GetConversation", {"conversationId": conversation_id})
            return {"available": True, "conversation": data.get("conversation", data)}
        except Exception as exc:
            return {"available": False, "conversation": None, "error": redact_secrets(str(exc))}

    def create_conversation(
        self,
        title: str,
        prompt_text: str = "",
        *,
        model: str = "flash",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a new Antigravity conversation (and optionally send initial prompt)."""
        addr, csrf, project_id = self._resolve_credentials()
        if not addr or not csrf:
            return {
                "available": False,
                "created": False,
                "conversation": None,
                "error": "Antigravity ConversationService offline (run from Antigravity or configure bridge).",
            }

        payload: dict[str, Any] = {
            "title": (title or "Agent Cockpit Dispatch").strip(),
            "model": (model or "flash").strip(),
            "tags": tags or ["agent-cockpit"],
        }
        if project_id:
            payload["projectId"] = project_id
        if (prompt_text or "").strip():
            payload["prompt"] = [{"text": prompt_text.strip()}]

        try:
            data = self._call("CreateConversation", payload, timeout=10.0)
            conv = data.get("conversation") if isinstance(data.get("conversation"), dict) else data
            return {
                "available": True,
                "created": True,
                "conversation": conv,
                "conversation_id": str(conv.get("id") or "") if isinstance(conv, dict) else "",
            }
        except Exception as exc:
            return {
                "available": False,
                "created": False,
                "conversation": None,
                "error": redact_secrets(str(exc)),
            }
