"""Chief Assistant chat engine with Tier-0 command router + LLM fallback."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from server.adapters.antigravity_adapter import AntigravityAdapter
from server.adapters.company_adapter import CompanyAdapter, CompanyAdapterError
from server.adapters.llm_router import LLMRouter
from server.adapters.memory_adapter import MemoryAdapter
from server.config import CommandCenterConfig, redact_secrets
from server.db import CommandCenterDB
from server.proactive import ProactiveEngine

BRAIN_ALIASES: dict[str, str] = {
    "google_gemini": "google_gemini",
    "谷歌大脑": "google_gemini",
    "google": "google_gemini",
    "gemini": "google_gemini",
    "antigravity": "google_gemini",
    "claude_brain": "claude_brain",
    "claude大脑": "claude_brain",
    "claude": "claude_brain",
    "openai_codex": "openai_codex",
    "chatgpt": "openai_codex",
    "codex": "openai_codex",
    "openai": "openai_codex",
    "deepseek_r1": "deepseek_r1",
    "r1大脑": "deepseek_r1",
    "grok_brain": "grok_brain",
    "grok大脑": "grok_brain",
}

HAND_ALIASES: dict[str, str] = {
    "workbuddy": "workbuddy",
    "腾讯": "workbuddy",
    "微信手": "workbuddy",
    "企微手": "workbuddy",
    "trae": "trae",
    "字节": "trae",
    "豆包": "trae",
    "dsh": "dsh",
    "运营台": "dsh",
    "harness": "dsh",
    "ollama": "ollama",
    "本地模型": "ollama",
    "gemini_flash": "gemini_flash",
    "轻骑手": "gemini_flash",
    "flash": "gemini_flash",
    "scripts": "scripts",
    "脚本": "scripts",
    "grok_free": "grok_free",
    "grok免费版": "grok_free",
    "grok": "grok_free",
    "deepseek_api": "deepseek_api",
    "deepseek直连": "deepseek_api",
    "deepseek": "deepseek_api",
    "claude_auto": "claude_auto",
    "claude自动": "claude_auto",
    "local_agent": "local_agent",
    "本地执行手": "local_agent",
}

CHANNEL_ALIASES: dict[str, str] = {
    "feishu": "feishu",
    "飞书通道": "feishu",
    "飞书": "feishu",
    "local_exchange": "local_exchange",
    "本地交换区": "local_exchange",
    "交换区": "local_exchange",
    "github_mailbox": "github_mailbox",
    "任务箱": "github_mailbox",
    "github": "github_mailbox",
    "wechat_work": "wechat_work",
    "企微通道": "wechat_work",
    "企微": "wechat_work",
    "clawchat": "clawchat",
    "龙虾": "clawchat",
    "slack_discord": "slack_discord",
    "slack": "slack_discord",
    "discord": "slack_discord",
}

_CREATE_PREFIX_RE = re.compile(
    r"^(?:新建任务|创建任务|派活|开新对话做)\s*[:：]?\s*(.+)$",
    re.IGNORECASE,
)
_HANDOFF_PREFIX_RE = re.compile(
    r"^(?:保存交接|写入交接|交接保存|handoff)\s*(?:[:：]\s*(.*))?$",
    re.IGNORECASE,
)
_HANDOFF_PHRASE_RE = re.compile(
    r"(?:保存当前交接|整理并保存.*交接|保存.*跨会话交接)",
    re.IGNORECASE,
)
_PRIMARY_BRAIN_RE = re.compile(r"(?:切换主脑|换主脑|主脑换成|设置主脑)\s*[:：]?\s*(.+)")


class AssistantChatEngine:
    """Handles assistant chat messages via deterministic Tier-0 ops first, LLM router second."""

    def __init__(
        self,
        config: CommandCenterConfig,
        db: CommandCenterDB,
        company: CompanyAdapter,
        memory: MemoryAdapter,
        antigravity: AntigravityAdapter,
        proactive: ProactiveEngine,
        llm_router: LLMRouter,
    ) -> None:
        self.config = config
        self.db = db
        self.company = company
        self.memory = memory
        self.antigravity = antigravity
        self.proactive = proactive
        self.llm_router = llm_router

    def _assistant_name(self) -> str:
        return str(self.memory.get_memory_snapshot().get("agent", {}).get("name") or "总助理")

    @staticmethod
    def _sanitize_attachments(attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        if not attachments:
            return []
        cleaned: list[dict[str, Any]] = []
        for raw in attachments:
            if not isinstance(raw, dict):
                continue
            fname = str(raw.get("filename") or "").strip()
            saved = str(raw.get("saved_path") or "").strip()
            if not fname and not saved:
                continue
            cleaned.append(
                {
                    "id": str(raw.get("id") or ""),
                    "filename": fname,
                    "original_name": str(raw.get("original_name") or fname or "attachment"),
                    "mime_type": str(raw.get("mime_type") or "application/octet-stream"),
                    "size_bytes": int(raw.get("size_bytes") or 0),
                    "is_image": bool(raw.get("is_image", False)),
                    "saved_path": saved,
                    "preview_url": str(raw.get("preview_url") or (f"/api/attachments/{quote(fname)}" if fname else "")),
                }
            )
        return cleaned

    def handle_message(
        self,
        raw_text: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Process a user message, persist both sides, and emit SSE events."""
        clean_attachments = self._sanitize_attachments(attachments)
        cleaned = redact_secrets((raw_text or "").strip())
        if not cleaned:
            if clean_attachments:
                cleaned = "已发送附件，请记录并待命处理。"
            else:
                raise ValueError("message must not be empty")

        assistant_name = self._assistant_name()
        user_msg = self.db.append_chat_message("user", cleaned, attachments=clean_attachments)
        ev_detail = cleaned[:140]
        if clean_attachments:
            ev_detail = f"{ev_detail} [附件×{len(clean_attachments)}]"
        self.db.append_event(
            "chat.user",
            "用户发来指令",
            detail=ev_detail,
            actor="user",
            level="info",
        )

        pools = self.company.get_pools()
        primary_brain = str(pools.get("primary_brain") or "google_gemini")

        reply_text, engine, actions = self._dispatch_intent(
            cleaned,
            pools,
            assistant_name=assistant_name,
            attachments=clean_attachments,
        )
        norm_actions = self._normalize_actions(actions)

        assistant_msg = self.db.append_chat_message(
            "assistant",
            redact_secrets(reply_text),
            engine=engine,
            primary_brain=primary_brain,
            actions=norm_actions,
        )
        self.db.append_event(
            "chat.reply",
            f"{assistant_name} 已回复（{engine}）",
            detail=assistant_msg["content"][:140],
            actor="assistant",
            level="info",
        )
        out: dict[str, Any] = {
            "reply": assistant_msg["content"],
            "user_message": user_msg,
            "message": assistant_msg,
            "engine": engine,
            "primary_brain": primary_brain,
            "actions": norm_actions,
            "refresh_snapshot": bool(norm_actions),
        }
        created_action = next((a for a in norm_actions if a.get("type") == "open_task" and a.get("task_id")), None)
        if created_action is not None:
            out["task_created"] = {"id": created_action["task_id"]}
        return out

    @staticmethod
    def _normalize_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for raw in actions:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            act_type = str(item.get("type") or "").strip()
            if act_type in ("task.created", "open_task") and item.get("task_id"):
                tid = str(item["task_id"])
                item["type"] = "open_task"
                item["label"] = str(item.get("label") or f"打开任务 {tid}")
            elif act_type in ("task.spawned", "pool.primary", "pool.toggle", "view_fleet"):
                item["type"] = "view_fleet"
                item["label"] = str(item.get("label") or "查看主脑与执行手")
            elif act_type in ("memory.handoff", "view_memory"):
                item["type"] = "view_memory"
                item["label"] = str(item.get("label") or "查看交接记忆")
            elif act_type in ("proactive.scan", "view_tasks"):
                item["type"] = "view_tasks"
                item["label"] = str(item.get("label") or "查看任务看板")
            elif not item.get("label"):
                item["label"] = "查看"
            normalized.append(item)
        return normalized

    def _dispatch_intent(
        self,
        text: str,
        pools: dict[str, Any],
        *,
        assistant_name: str = "总助理",
        attachments: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str, list[dict[str, Any]]]:
        low = text.lower()
        actions: list[dict[str, Any]] = []
        att_list = attachments or []
        att_paths = [str(a.get("saved_path") or a.get("filename") or "") for a in att_list if a.get("saved_path") or a.get("filename")]

        # 1. Save handoff command (colon-prefixed or natural phrase like "保存当前交接")
        m_handoff = _HANDOFF_PREFIX_RE.match(text)
        m_handoff_phrase = None if m_handoff else _HANDOFF_PHRASE_RE.search(text)
        if m_handoff or m_handoff_phrase:
            body = (m_handoff.group(1) or "").strip() if m_handoff else ""
            completed_items: list[str] | None = None
            open_issues: list[str] | None = None
            if body:
                parts = [p.strip() for p in re.split(r"[|｜;；\n]+", body) if p.strip()]
                goal = parts[0]
                next_step = parts[1] if len(parts) > 1 else f"继续推进：{goal}"
            else:
                digest = self.company.get_digest()
                tasks = self.company.list_tasks()
                by_st = digest.get("by_status") or {}
                active_tasks = [t for t in tasks if t.get("status") not in ("delivered", "cancelled")]
                blocked_tasks = [t for t in tasks if t.get("status") == "blocked"]
                goal = (
                    f"阶段交接快照：总任务 {digest.get('total', len(tasks))} 个"
                    f"（进行中 {by_st.get('in_progress', 0)}、阻塞 {by_st.get('blocked', 0)}、待审批 {by_st.get('pending_approval', 0)}）"
                )
                if blocked_tasks:
                    next_step = f"优先解除阻塞任务 {blocked_tasks[0].get('id')}：{blocked_tasks[0].get('title')}"
                elif active_tasks:
                    next_step = f"继续推进任务 {active_tasks[0].get('id')}：{active_tasks[0].get('title')}"
                else:
                    next_step = "巡检任务账本并接收下一阶段指令"
                completed_items = [
                    f"{t.get('id')} {t.get('title')}"
                    for t in tasks
                    if t.get("status") == "delivered"
                ][-5:]
                open_issues = [
                    f"{t.get('id')} [{t.get('status')}] {t.get('title')}"
                    for t in blocked_tasks[:5]
                ]
            try:
                saved = self.memory.save_handoff(
                    project="global",
                    goal=goal,
                    next_step=next_step,
                    completed=completed_items,
                    touched_files=att_paths or None,
                    open_issues=open_issues,
                )
                self.db.append_event(
                    "memory.handoff",
                    f"已保存交接 #{saved['id']}",
                    detail=f"目标：{goal}",
                    actor="assistant",
                )
                actions.append({"label": "查看交接记忆", "type": "view_memory", "handoff_id": saved["id"]})
                return (
                    f"收到，已把这次交接写入长期记忆（`handoff #{saved['id']}`，上一条 open 交接已自动关闭）：\n"
                    f"- **目标**：{saved['goal']}\n"
                    f"- **下一步**：{saved['next_step']}",
                    "tier0_memory",
                    actions,
                )
            except Exception as exc:
                return f"保存交接失败：{redact_secrets(str(exc))}", "tier0_memory", actions

        # 2. Task creation & optional auto-spawn
        m_create = _CREATE_PREFIX_RE.match(text)
        if m_create:
            raw_spec = m_create.group(1).strip()
            risk = "L1"
            for r_cand in ("L3", "L2", "L1"):
                if r_cand.lower() in low:
                    risk = r_cand
                    break
            target_hand = "gemini_flash"
            for alias, hid in HAND_ALIASES.items():
                if alias in low and hid != "claude_auto":
                    target_hand = hid
                    break

            title = re.sub(r"\b(L1|L2|L3)\b", "", raw_spec, flags=re.IGNORECASE).strip(" ：:|｜")
            if not title:
                title = raw_spec

            try:
                task_note = f"由 {assistant_name} 总控对话建档"
                if att_paths:
                    task_note = f"{task_note}；附件：{', '.join(att_paths)}"
                task = self.company.create_task(
                    title=title,
                    risk=risk,
                    hand=target_hand,
                    owner=assistant_name,
                    note=task_note,
                )
                tid = str(task.get("id") or "")
                self.db.append_event(
                    "task.created",
                    f"新建任务 {tid}：{title}",
                    detail=f"风险={risk}｜执行手={target_hand}" + (f"｜附件={len(att_list)}" if att_list else ""),
                    task_id=tid,
                    actor="assistant",
                )
                actions.append({"label": f"打开任务 {tid}", "type": "open_task", "task_id": tid})

                spawn_line = ""
                if risk == "L1" and ("开新对话" in text or target_hand == "gemini_flash"):
                    prompt_body = f"请处理任务 {tid}：{title}"
                    if att_paths:
                        prompt_body += "\n附件本地路径：\n" + "\n".join(f"- {p}" for p in att_paths)
                    conv = self.antigravity.create_conversation(
                        title=f"{tid}: {title}",
                        prompt_text=prompt_body,
                        model="flash",
                        tags=["agent-cockpit", tid],
                    )
                    if conv.get("created"):
                        self.company.update_task(tid, status="in_progress", note="已在 Antigravity 拉起新会话")
                        self.db.append_event(
                            "task.spawned",
                            f"已为 {tid} 拉起 Antigravity 会话",
                            detail=str(conv.get("conversation_id") or ""),
                            task_id=tid,
                            actor="assistant",
                        )
                        actions.append({"label": "查看主脑与执行手", "type": "view_fleet", "task_id": tid})
                        spawn_line = "\n- **会话调度**：已直接拉起 Antigravity 轻骑手会话并置为 `in_progress`。"
                    else:
                        spawn_line = f"\n- **会话调度**：当前 Antigravity Bridge 离线，任务已安全落盘在 `{task['status']}` 队列。"
                elif risk in ("L2", "L3"):
                    self.proactive.scan(run_sweep=False)
                    spawn_line = "\n- **审批门禁**：属于中/高风险任务，已自动推入待你审批卡片，等你拍板后再执行。"

                att_line = ""
                if att_list:
                    att_desc = "、".join(f"`{a.get('original_name')}` ({a.get('saved_path') or a.get('preview_url')})" for a in att_list)
                    att_line = f"\n- **关联附件**：{att_desc}"

                return (
                    f"搞定，任务 `{tid}` 已建档：\n"
                    f"- **标题**：{title}\n"
                    f"- **状态**：`{task.get('status')}`｜**风险**：`{risk}`｜**目标手**：`{target_hand}`{att_line}{spawn_line}",
                    "tier0_tasks",
                    actions,
                )
            except Exception as exc:
                return f"建档没成功：{redact_secrets(str(exc))}", "tier0_tasks", actions

        # 3. Primary brain switch
        m_primary = _PRIMARY_BRAIN_RE.search(text)
        if m_primary:
            tail = m_primary.group(1).strip().lower()
            target_brain = next((bid for alias, bid in BRAIN_ALIASES.items() if alias in tail), None)
            if target_brain is None:
                return (
                    f"你想切到哪颗主脑？目前支持：{', '.join(sorted(set(BRAIN_ALIASES.values())))}。",
                    "tier0_pools",
                    actions,
                )
            try:
                res = self.company.set_primary_brain(target_brain)
                self.db.append_event(
                    "pool.primary_changed",
                    f"主脑切换为 {target_brain}",
                    detail=f"模式={res.get('effective_brain_mode', '-')}",
                    actor="assistant",
                )
                actions.append({"label": "查看主脑与执行手", "type": "view_fleet", "brain_id": target_brain})
                return (
                    f"已把主脑切换为 `{target_brain}`（当前协作模式：`{res.get('effective_brain_mode')}`，"
                    f"开启大脑：{', '.join(res.get('active_brains') or [])}）。",
                    "tier0_pools",
                    actions,
                )
            except Exception as exc:
                return f"切换主脑失败：{redact_secrets(str(exc))}", "tier0_pools", actions

        # 4. Pool toggle (enable / disable)
        enable_kw = any(k in text for k in ("开启", "启用", "打开"))
        disable_kw = any(k in text for k in ("关闭", "停用", "关掉"))
        if enable_kw ^ disable_kw:
            target_state = enable_kw
            matched: tuple[str, str] | None = None
            for alias, bid in sorted(BRAIN_ALIASES.items(), key=lambda kv: -len(kv[0])):
                if alias in low:
                    matched = ("brains", bid)
                    break
            if matched is None:
                for alias, hid in sorted(HAND_ALIASES.items(), key=lambda kv: -len(kv[0])):
                    if alias in low:
                        matched = ("hands", hid)
                        break
            if matched is None:
                for alias, cid in sorted(CHANNEL_ALIASES.items(), key=lambda kv: -len(kv[0])):
                    if alias in low:
                        matched = ("channels", cid)
                        break

            if matched is not None:
                pool_name, member_id = matched
                try:
                    res = self.company.toggle_pool(pool_name, member_id, enabled=target_state)
                    self.db.append_event(
                        "pool.toggled",
                        f"{pool_name}/{member_id} -> {'ON' if target_state else 'OFF'}",
                        actor="assistant",
                    )
                    actions.append({"label": "查看主脑与执行手", "type": "view_fleet", "pool": pool_name, "id": member_id, "enabled": target_state})
                    return (
                        f"已将 `{pool_name}/{member_id}` 设为 **{'开启' if target_state else '关闭'}**。"
                        f"当前主脑=`{res.get('primary_brain')}`，模式=`{res.get('effective_brain_mode')}`。",
                        "tier0_pools",
                        actions,
                    )
                except (PermissionError, CompanyAdapterError, ValueError) as exc:
                    return f"开关操作被保护拦截：{redact_secrets(str(exc))}", "tier0_pools", actions

        # 5. Proactive scan / bus sweep
        if any(k in low for k in ("巡检", "扫描", "总线", "回执", "sweep", "scan")):
            scan_res = self.proactive.scan(run_sweep=True)
            sweep = scan_res.get("sweep") or {}
            cards = scan_res.get("cards") or []
            actions.append({"label": "查看任务看板", "type": "view_tasks", "newly_opened": scan_res.get("newly_opened", 0)})
            return (
                "刚跑完一遍零算力巡检：\n"
                f"- **闭环总线**：扫描 {sweep.get('scanned_files', 0)} 个文件｜新回执 {len(sweep.get('new_receipts') or [])}｜超时任务 {len(sweep.get('stale_tasks') or [])}\n"
                f"- **待你拍板卡片**：新增 {scan_res.get('newly_opened', 0)} 张，当前共 {len(cards)} 张待处理。",
                "tier0_proactive",
                actions,
            )

        # 6. Status / Digest / Blocked queries
        if any(k in low for k in ("进度", "状态", "看板", "阻塞", "哪些任务", "待办", "汇总", "digest", "status")):
            digest = self.company.get_digest()
            tasks = self.company.list_tasks()
            by_st = digest.get("by_status") or {}
            open_cards = self.db.list_proactive_cards(include_closed=False)
            active_tasks = [t for t in tasks if t.get("status") not in ("delivered", "cancelled")]
            lines = [
                f"当前账本与三池态势如下（主脑：`{pools.get('primary_brain')}`｜模式：`{pools.get('effective_brain_mode')}`）：",
                f"- **任务总览**：共 {digest.get('total', len(tasks))} 个｜执行中 {by_st.get('in_progress', 0)}｜待审批 {by_st.get('pending_approval', 0)}｜待执行 {by_st.get('queued', 0)}｜阻塞 {by_st.get('blocked', 0)}｜待验收 {by_st.get('review', 0)}｜已交付 {by_st.get('delivered', 0)}",
                f"- **在岗执行手**：{', '.join(pools.get('active_hands') or []) or '无'}｜**待处理卡片**：{len(open_cards)} 张",
            ]
            if active_tasks:
                lines.append("- **活跃任务前 5 项**：")
                for t in active_tasks[:5]:
                    lines.append(f"  - `{t.get('id')}` [{t.get('status')}/{t.get('risk')}] {t.get('title')}（手={t.get('hand')}）")
            return "\n".join(lines), "tier0_status", actions

        # 7. Open-ended reasoning via LLMRouter (with dynamic Soul Boot Card)
        digest = self.company.get_digest()
        open_cards = self.db.list_proactive_cards(include_closed=False)
        mem = self.memory.get_memory_snapshot()
        agent_info = mem.get("agent") or {}
        live_name = str(agent_info.get("name") or assistant_name)
        live_role = str(agent_info.get("role") or "Chief Assistant")
        history_rows = self.db.list_chat_messages(limit=8)
        history = [
            {"role": m["role"], "content": m["content"]}
            for m in history_rows[:-1]
            if m.get("role") in ("user", "assistant") and m.get("content")
        ]
        by_st = digest.get("by_status") or {}
        system_prompt = (
            f"你是 {live_name}（{live_role}），本地智能体总控台的首席助理。\n"
            "原则：沉稳靠谱、说话直白利落、不编造未验证事实、重零黑箱与落地。\n\n"
            f"{mem.get('boot_card', '')}\n\n"
            f"【实时公司快照】主脑={pools.get('primary_brain')}，模式={pools.get('effective_brain_mode')}，"
            f"在岗手={','.join(pools.get('active_hands') or [])}，"
            f"任务总计={digest.get('total', 0)}（执行中={by_st.get('in_progress', 0)}，阻塞={by_st.get('blocked', 0)}，待审批={by_st.get('pending_approval', 0)}），"
            f"待拍板卡片={len(open_cards)}。"
        )
        llm_user_text = text
        if att_list:
            att_lines = [
                f"- {a.get('original_name')} ({a.get('mime_type')}, {a.get('size_bytes')} bytes) -> {a.get('saved_path') or a.get('preview_url')}"
                for a in att_list
            ]
            llm_user_text = f"{text}\n\n【随消息附带的已落盘本地附件】\n" + "\n".join(att_lines)

        llm_res = self.llm_router.generate(
            llm_user_text,
            system_prompt=system_prompt,
            history=history,
            digest=digest,
            open_cards_count=len(open_cards),
        )
        reply = llm_res["reply"]
        if att_list:
            missing_ack = [a for a in att_list if a.get("saved_path") and a["saved_path"] not in reply]
            if missing_ack:
                ack_lines = "\n".join(
                    f"- `{a.get('original_name')}` → `{a.get('saved_path')}`"
                    for a in att_list
                )
                reply = f"{reply}\n\n**已收到并落盘附件**：\n{ack_lines}"
        return reply, llm_res["engine"], actions
