"""Universal pluggable platform catalog for Agent Cockpit (pure stdlib)."""

from __future__ import annotations

import copy
import re
from typing import Any

VALID_POOLS: tuple[str, ...] = ("brains", "hands", "channels")
MEMBER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")

UNIVERSAL_CATALOG: dict[str, list[dict[str, Any]]] = {
    "brains": [
        {
            "id": "google_gemini",
            "pool": "brains",
            "label": "Google Antigravity / Gemini",
            "ecosystem": "Google Gemini",
            "role": "主力编排、架构决策与多模态总控主脑",
            "adapter_type": "api",
            "vendor": "Google",
            "tags": ["主力编排", "多模态", "Antigravity"],
        },
        {
            "id": "claude_brain",
            "pool": "brains",
            "label": "Anthropic Claude",
            "ecosystem": "Anthropic Claude",
            "role": "深度工程推演、代码审查与长上下文主脑",
            "adapter_type": "api",
            "vendor": "Anthropic",
            "tags": ["深度推理", "代码审计", "长上下文"],
        },
        {
            "id": "openai_codex",
            "pool": "brains",
            "label": "OpenAI Codex / GPT",
            "ecosystem": "OpenAI",
            "role": "通用推理、代码生成与多方案交叉复核主脑",
            "adapter_type": "api",
            "vendor": "OpenAI",
            "tags": ["通用推理", "代码生成", "交叉复核"],
        },
        {
            "id": "deepseek_r1",
            "pool": "brains",
            "label": "DeepSeek",
            "ecosystem": "DeepSeek",
            "role": "高性价比深度推理与复杂逻辑推演主脑",
            "adapter_type": "api",
            "vendor": "DeepSeek",
            "tags": ["深度思考", "高性价比", "国产大模型"],
        },
        {
            "id": "grok_brain",
            "pool": "brains",
            "label": "xAI Grok",
            "ecosystem": "xAI",
            "role": "实时信息检索与多角度对照推演主脑",
            "adapter_type": "api",
            "vendor": "xAI",
            "tags": ["实时检索", "对照推演"],
        },
        {
            "id": "qwen_brain",
            "pool": "brains",
            "label": "阿里通义千问 Qwen",
            "ecosystem": "Alibaba Qwen",
            "role": "中文语境理解、复杂规划与代码决策主脑",
            "adapter_type": "api",
            "vendor": "阿里云",
            "tags": ["中文增强", "国产大模型", "任务规划"],
        },
        {
            "id": "custom_openai_brain",
            "pool": "brains",
            "label": "通用 OpenAI 兼容主脑",
            "ecosystem": "OpenAI Compatible",
            "role": "接入任意兼容 OpenAI 接口协议的自建或第三方推理模型",
            "adapter_type": "api",
            "vendor": "自定义协议",
            "tags": ["OpenAI 兼容", "私有部署", "可扩展"],
        },
    ],
    "hands": [
        {
            "id": "claude_code",
            "pool": "hands",
            "label": "Anthropic Claude Code",
            "ecosystem": "Claude Code CLI",
            "role": "终端自主编码、多文件重构与端到端命令验证执行工具",
            "adapter_type": "cli",
            "vendor": "Anthropic",
            "tags": ["终端编码", "CLI", "工程重构"],
        },
        {
            "id": "openai_codex_cli",
            "pool": "hands",
            "label": "OpenAI Codex CLI",
            "ecosystem": "OpenAI Codex CLI",
            "role": "命令行沙箱编码、自动化修复与测试回归执行工具",
            "adapter_type": "cli",
            "vendor": "OpenAI",
            "tags": ["终端编码", "CLI", "沙箱测试"],
        },
        {
            "id": "grok_code",
            "pool": "hands",
            "label": "xAI Grok Code",
            "ecosystem": "xAI Grok",
            "role": "高速代码生成与增量补丁编写执行工具",
            "adapter_type": "cli",
            "vendor": "xAI",
            "tags": ["代码生成", "快速迭代"],
        },
        {
            "id": "gemini_flash",
            "pool": "hands",
            "label": "Google Antigravity 轻骑手",
            "ecosystem": "Antigravity Subagent",
            "role": "高并发轻量探索、前端改动与快速验证子代理",
            "adapter_type": "mcp",
            "vendor": "Google",
            "tags": ["子代理", "高并发", "轻量化"],
        },
        {
            "id": "trae",
            "pool": "hands",
            "label": "字节 TRAE CN",
            "ecosystem": "ByteDance TRAE",
            "role": "IDE 工程级批量编码、前端构建与交换区联动执行工具",
            "adapter_type": "exchange",
            "vendor": "字节跳动",
            "tags": ["IDE", "交换区", "工程开发"],
        },
        {
            "id": "workbuddy",
            "pool": "hands",
            "label": "腾讯 WorkBuddy",
            "ecosystem": "Tencent WorkBuddy",
            "role": "办公协同、文档整理与企微生态联动执行工具",
            "adapter_type": "exchange",
            "vendor": "腾讯",
            "tags": ["办公协同", "交换区", "文档处理"],
        },
        {
            "id": "dsh",
            "pool": "hands",
            "label": "DeepSeek Harness",
            "ecosystem": "DeepSeek Harness",
            "role": "运营巡检、后台批量任务与闭环发件执行工具",
            "adapter_type": "exchange",
            "vendor": "DeepSeek 生态",
            "tags": ["运营台", "交换区", "批量任务"],
        },
        {
            "id": "deepseek_api",
            "pool": "hands",
            "label": "DeepSeek 官方 API",
            "ecosystem": "DeepSeek API",
            "role": "直连云端推理与高性价比文本/代码生成执行工具",
            "adapter_type": "api",
            "vendor": "DeepSeek",
            "tags": ["云端 API", "高性价比"],
        },
        {
            "id": "qwen_code",
            "pool": "hands",
            "label": "阿里 Qwen Code",
            "ecosystem": "Qwen Code CLI",
            "role": "面向中文工程仓库的终端编码与脚本自动化执行工具",
            "adapter_type": "cli",
            "vendor": "阿里云",
            "tags": ["终端编码", "CLI", "中文友好"],
        },
        {
            "id": "cursor_agent",
            "pool": "hands",
            "label": "Cursor Agent",
            "ecosystem": "Cursor CLI / IDE",
            "role": "Cursor 智能体命令行与代码库增量编辑执行工具",
            "adapter_type": "cli",
            "vendor": "Cursor",
            "tags": ["IDE", "CLI", "代码编辑"],
        },
        {
            "id": "ollama",
            "pool": "hands",
            "label": "本机 Ollama",
            "ecosystem": "Local LLM",
            "role": "零云端额度消耗的本机开源大模型推理执行工具",
            "adapter_type": "api",
            "vendor": "Ollama",
            "tags": ["本地部署", "零额度", "隐私安全"],
        },
        {
            "id": "scripts",
            "pool": "hands",
            "label": "本地确定性脚本",
            "ecosystem": "Local Python / PowerShell",
            "role": "零模型算力消耗的确定性巡检、统计与自动化脚本",
            "adapter_type": "cli",
            "vendor": "本机运行时",
            "tags": ["Tier-0", "零算力", "确定性"],
        },
    ],
    "channels": [
        {
            "id": "feishu",
            "pool": "channels",
            "label": "飞书",
            "ecosystem": "bidirectional",
            "role": "飞书双向消息指令接收、进度卡片与审批推送渠道",
            "adapter_type": "webhook",
            "vendor": "飞书",
            "tags": ["双向指令", "卡片推送", "即时通讯"],
        },
        {
            "id": "wechat_work",
            "pool": "channels",
            "label": "企业微信",
            "ecosystem": "bidirectional",
            "role": "企业微信群机器人通知与内部协同接入渠道",
            "adapter_type": "webhook",
            "vendor": "腾讯",
            "tags": ["企业协同", "群机器人", "通知"],
        },
        {
            "id": "clawchat",
            "pool": "channels",
            "label": "ClawChat",
            "ecosystem": "bidirectional",
            "role": "ClawChat 远程对话与移动指令回传接入渠道",
            "adapter_type": "webhook",
            "vendor": "ClawChat",
            "tags": ["远程指令", "移动端"],
        },
        {
            "id": "discord",
            "pool": "channels",
            "label": "Discord",
            "ecosystem": "bidirectional",
            "role": "Discord Bot 频道指令交互与研发告警通知渠道",
            "adapter_type": "webhook",
            "vendor": "Discord",
            "tags": ["社区协作", "Bot", "Webhook"],
        },
        {
            "id": "slack",
            "pool": "channels",
            "label": "Slack",
            "ecosystem": "bidirectional",
            "role": "Slack 工作区频道通知、审批回调与告警聚合渠道",
            "adapter_type": "webhook",
            "vendor": "Slack",
            "tags": ["团队协作", "Webhook", "审批回调"],
        },
        {
            "id": "telegram",
            "pool": "channels",
            "label": "Telegram Bot",
            "ecosystem": "bidirectional",
            "role": "Telegram 轻量机器人指令下达与实时状态推送渠道",
            "adapter_type": "webhook",
            "vendor": "Telegram",
            "tags": ["轻量 Bot", "即时通知"],
        },
        {
            "id": "github_mailbox",
            "pool": "channels",
            "label": "GitHub 任务箱",
            "ecosystem": "bidirectional",
            "role": "通过 GitHub Issues / PR 同步异步任务与交付回执",
            "adapter_type": "api",
            "vendor": "GitHub",
            "tags": ["异步任务箱", "Issue/PR", "代码托管"],
        },
        {
            "id": "local_exchange",
            "pool": "channels",
            "label": "本地交换区",
            "ecosystem": "bidirectional",
            "role": "本地文件投递箱与跨工具无网盘直接交换通道",
            "adapter_type": "exchange",
            "vendor": "本机文件系统",
            "tags": ["零配置", "本地文件", "双向交换"],
        },
        {
            "id": "custom_webhook",
            "pool": "channels",
            "label": "自定义 Webhook",
            "ecosystem": "outbound",
            "role": "向任意自建 HTTP 服务或自动化工作流发送 JSON 事件通知",
            "adapter_type": "webhook",
            "vendor": "自定义协议",
            "tags": ["HTTP POST", "可扩展", "事件推送"],
        },
    ],
}


def validate_pool_name(pool: str) -> str:
    clean = (pool or "").strip()
    if clean not in VALID_POOLS:
        raise ValueError("pool must be one of brains|hands|channels")
    return clean


def validate_member_id(member_id: str) -> str:
    clean = (member_id or "").strip()
    if not clean or not MEMBER_ID_RE.fullmatch(clean):
        raise ValueError("id must match ^[a-z0-9][a-z0-9_-]{0,47}$")
    return clean


def get_catalog_preset(pool: str, member_id: str) -> dict[str, Any] | None:
    clean_pool = (pool or "").strip()
    clean_id = (member_id or "").strip()
    for item in UNIVERSAL_CATALOG.get(clean_pool, []):
        if item.get("id") == clean_id:
            return copy.deepcopy(item)
    return None


def build_catalog_view(pools_payload: dict[str, Any] | None) -> dict[str, Any]:
    """Merge UNIVERSAL_CATALOG presets with active pools status without mutating pools."""
    payload = pools_payload if isinstance(pools_payload, dict) else {}
    view: dict[str, Any] = {}
    summary: dict[str, dict[str, int]] = {}

    for pool_name in VALID_POOLS:
        raw_pool = payload.get(pool_name)
        pool_map = raw_pool if isinstance(raw_pool, dict) else {}
        entries: list[dict[str, Any]] = []
        installed_count = 0
        enabled_count = 0

        for preset in UNIVERSAL_CATALOG.get(pool_name, []):
            item = copy.deepcopy(preset)
            pid = str(item["id"])
            existing = pool_map.get(pid)
            if existing is None and pool_name == "brains" and pid == "google_gemini":
                existing = pool_map.get("antigravity_brain")

            installed = isinstance(existing, dict)
            enabled = bool(existing.get("enabled", False)) if installed else False
            item["installed"] = installed
            item["enabled"] = enabled
            if pool_name == "brains":
                item["primary"] = bool(existing.get("primary", False)) if installed else False
            if installed:
                installed_count += 1
            if enabled:
                enabled_count += 1
            entries.append(item)

        view[pool_name] = entries
        summary[pool_name] = {
            "total": len(entries),
            "installed": installed_count,
            "enabled": enabled_count,
        }

    view["summary"] = summary
    return view
