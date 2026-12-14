"""Brain-agnostic LLM router with limitedUntil circuit breaker and zero-hang fallback."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from server.adapters.company_adapter import CompanyAdapter
from server.config import CommandCenterConfig, redact_secrets
from server.db import CommandCenterDB

MAX_HOPS = 8


class LLMRouter:
    """Routes open-ended chat across enabled local/cloud engines honoring cooldowns."""

    def __init__(
        self,
        config: CommandCenterConfig,
        db: CommandCenterDB,
        company: CompanyAdapter,
    ) -> None:
        self.config = config
        self.db = db
        self.company = company

    def _call_ollama(
        self,
        endpoint: str,
        model: str,
        messages: list[dict[str, str]],
        timeout: float = 12.0,
    ) -> str:
        url = f"{endpoint.rstrip('/')}/api/chat"
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        msg = data.get("message") if isinstance(data, dict) else None
        content = str(msg.get("content") or "").strip() if isinstance(msg, dict) else ""
        if not content:
            raise RuntimeError("Empty response from Ollama")
        return content

    def _call_deepseek(
        self,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        timeout: float = 25.0,
    ) -> str:
        url = f"{base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": 1024,
            "stream": False,
        }
        if not model.startswith("deepseek-reasoner"):
            payload["temperature"] = 0.3
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices:
            raise RuntimeError("Empty choices from DeepSeek")
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = str(msg.get("content") or "").strip() if isinstance(msg, dict) else ""
        if not content:
            raise RuntimeError("Empty content from DeepSeek")
        return content

    def generate(
        self,
        user_text: str,
        *,
        system_prompt: str,
        history: list[dict[str, str]] | None = None,
        digest: dict[str, Any] | None = None,
        open_cards_count: int = 0,
        hop: int = 0,
    ) -> dict[str, Any]:
        """Try active enabled engines with cooldown protection; always fall back cleanly."""
        pools = self.company.get_pools()
        primary_brain = str(pools.get("primary_brain") or "google_gemini")

        if hop >= MAX_HOPS:
            return {
                "reply": "已触发防死循环保护（MAX_HOPS=8），我先停在本地总控层给你汇总当前态势。",
                "engine": "fallback_guard",
                "primary_brain": primary_brain,
                "errors": ["max_hops_reached"],
            }

        cfg = self.config.read_company_config()
        hands = pools.get("hands") if isinstance(pools.get("hands"), dict) else {}
        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if history:
            messages.extend(history[-6:])
        messages.append({"role": "user", "content": user_text})

        errors: list[str] = []

        # 1. Local Ollama (zero-quota Tier-1)
        ollama_enabled = bool(hands.get("ollama", {}).get("enabled", False))
        if ollama_enabled:
            limited, until_str, _ = self.db.is_provider_limited("ollama")
            if limited:
                errors.append(f"ollama_cooldown_until:{until_str}")
            else:
                endpoint = str(
                    hands.get("ollama", {}).get("endpoint")
                    or cfg.get("ollama_endpoint")
                    or "http://127.0.0.1:11434"
                )
                model = str(cfg.get("ollama_model") or "qwen2.5:3b")
                try:
                    reply = self._call_ollama(endpoint, model, messages, timeout=12.0)
                    return {
                        "reply": redact_secrets(reply),
                        "engine": f"ollama:{model}",
                        "primary_brain": primary_brain,
                        "errors": errors,
                    }
                except Exception as exc:
                    reason = redact_secrets(str(exc))
                    self.db.set_provider_limit("ollama", 90, reason)
                    errors.append(f"ollama:{reason[:120]}")

        # 2. DeepSeek direct API (only when explicitly enabled & keyed)
        ds_enabled = bool(hands.get("deepseek_api", {}).get("enabled", False))
        if ds_enabled:
            limited, until_str, _ = self.db.is_provider_limited("deepseek_api")
            if limited:
                errors.append(f"deepseek_cooldown_until:{until_str}")
            else:
                ds_cfg = cfg.get("deepseek") if isinstance(cfg.get("deepseek"), dict) else {}
                api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip() or str(ds_cfg.get("api_key") or "").strip()
                if api_key:
                    base_url = str(ds_cfg.get("base_url") or "https://api.deepseek.com")
                    model = str(ds_cfg.get("default_model") or "deepseek-chat")
                    try:
                        reply = self._call_deepseek(base_url, api_key, model, messages, timeout=25.0)
                        return {
                            "reply": redact_secrets(reply, extra_secrets=[api_key]),
                            "engine": f"deepseek:{model}",
                            "primary_brain": primary_brain,
                            "errors": errors,
                        }
                    except Exception as exc:
                        reason = redact_secrets(str(exc), extra_secrets=[api_key])
                        self.db.set_provider_limit("deepseek_api", 180, reason)
                        errors.append(f"deepseek:{reason[:120]}")
                else:
                    errors.append("deepseek:api_key_missing")

        # 3. Deterministic zero-token operational fallback (never hangs)
        by_status = (digest or {}).get("by_status", {})
        total = int((digest or {}).get("total", 0))
        active_hands = ", ".join(pools.get("active_hands") or []) or "无"
        fallback_lines = [
            f"已切换至本地总控状态兜底回复（当前未接通外部推理节点，主脑=`{primary_brain}`）：",
            f"- **账本态势**：共 {total} 个任务｜执行中 {by_status.get('in_progress', 0)}｜待审批 {by_status.get('pending_approval', 0)}｜阻塞 {by_status.get('blocked', 0)}｜待验收 {by_status.get('review', 0)}",
            f"- **在岗执行手**：{active_hands}｜**待你拍板卡片**：{open_cards_count} 张",
            "- **你可以直接对我下令**：`状态` / `巡检` / `新建任务：...` / `切换主脑：claude_brain` / `保存交接：...`",
        ]
        return {
            "reply": "\n".join(fallback_lines),
            "engine": "cockpit_local_synthesizer",
            "primary_brain": primary_brain,
            "errors": errors,
        }
