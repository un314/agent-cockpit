"""Zero-token proactive signal scanner and decision-card responder."""

from __future__ import annotations

import hashlib
import threading
from typing import Any

from server.adapters.antigravity_adapter import AntigravityAdapter
from server.adapters.company_adapter import CompanyAdapter
from server.config import CommandCenterConfig, redact_secrets
from server.db import CommandCenterDB, now_iso

_ACTIONABLE_CUES = (
    "帮我",
    "请",
    "新建",
    "创建",
    "处理",
    "检查",
    "修复",
    "排查",
    "做",
    "写",
    "查",
    "安排",
    "生成",
    "汇总",
    "分析",
    "同步",
)


def _short_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:10]


class ProactiveEngine:
    """Scans company ledger, bus, and Feishu inbox to surface WhatNeedsMe cards."""

    def __init__(
        self,
        config: CommandCenterConfig,
        db: CommandCenterDB,
        company: CompanyAdapter,
        antigravity: AntigravityAdapter,
    ) -> None:
        self.config = config
        self.db = db
        self.company = company
        self.antigravity = antigravity
        self._scan_lock = threading.Lock()

    def scan(self, *, run_sweep: bool = True) -> dict[str, Any]:
        """Run zero-token proactive scan and persist deduplicated cards."""
        with self._scan_lock:
            tasks = self.company.list_tasks()
            tasks_by_id = {str(t.get("id") or ""): t for t in tasks}
            newly_opened = 0

            # Auto-close open task cards whose underlying task is already delivered/cancelled
            for open_card in self.db.list_proactive_cards(status="open", limit=200):
                tid = str(open_card.get("task_id") or "")
                if not tid:
                    continue
                t = tasks_by_id.get(tid)
                if t and t.get("status") in ("delivered", "cancelled"):
                    self.db.update_proactive_card_status(
                        open_card["id"],
                        "resolved",
                        resolution_note=f"任务已变为 {t.get('status')}",
                    )

            # 1. Ledger signals: blocked, pending_approval, review
            existing_titles = [str(t.get("title") or "").lower() for t in tasks]
            for task in tasks:
                tid = str(task.get("id") or "")
                status = str(task.get("status") or "")
                title = str(task.get("title") or tid)
                risk = str(task.get("risk") or "L1")
                hand = str(task.get("hand") or "-")
                upd = str(task.get("updated_at") or "")

                if status == "blocked":
                    _, created = self.db.upsert_proactive_card(
                        dedupe_key=f"task:blocked:{tid}:{upd}",
                        kind="ask",
                        source="task_ledger",
                        priority="high",
                        title=f"任务阻塞待接管：{tid}",
                        summary=f"《{title}》（{risk}｜手={hand}）当前处于 blocked，需要拍板解阻或改派。",
                        task_id=tid,
                        recommended_action="resolve",
                    )
                    if created:
                        newly_opened += 1
                elif status == "pending_approval":
                    _, created = self.db.upsert_proactive_card(
                        dedupe_key=f"task:approval:{tid}:{upd}",
                        kind="approval",
                        source="task_ledger",
                        priority="high",
                        title=f"高/中风险待审批：{tid}",
                        summary=f"《{title}》（{risk}｜目标手={hand}）等待你批准进入执行队列。",
                        task_id=tid,
                        recommended_action="approve",
                    )
                    if created:
                        newly_opened += 1
                elif status == "review":
                    _, created = self.db.upsert_proactive_card(
                        dedupe_key=f"task:review:{tid}:{upd}",
                        kind="approval",
                        source="task_ledger",
                        priority="medium",
                        title=f"待验收交付：{tid}",
                        summary=f"《{title}》（手={hand}）已提交验收，确认通过即可标记为已交付。",
                        task_id=tid,
                        recommended_action="approve",
                    )
                    if created:
                        newly_opened += 1

            # 2. Closed-loop bus dry-run signals: stale tasks & new receipts
            sweep_result: dict[str, Any] = {}
            if run_sweep:
                try:
                    sweep_result = self.company.run_bus_sweep(dry_run=True)
                except Exception as exc:
                    sweep_result = {"errors": [redact_secrets(str(exc))]}

                for stale in sweep_result.get("stale_tasks") or []:
                    if not isinstance(stale, dict):
                        continue
                    tid = str(stale.get("task_id") or "")
                    elapsed = stale.get("elapsed_minutes", "-")
                    hand = str(stale.get("hand") or "-")
                    st_title = str(stale.get("title") or tid)
                    _, created = self.db.upsert_proactive_card(
                        dedupe_key=f"bus:stale:{tid}",
                        kind="stale",
                        source="closed_loop_bus",
                        priority="high",
                        title=f"任务超时未回执：{tid}",
                        summary=f"《{st_title}》派给 {hand} 已超过 {elapsed} 分钟未见回执，建议拉起新会话或改派。",
                        task_id=tid,
                        recommended_action="spawn",
                    )
                    if created:
                        newly_opened += 1

                for receipt in sweep_result.get("new_receipts") or []:
                    if not isinstance(receipt, dict):
                        continue
                    tid = str(receipt.get("task_id") or "")
                    fname = str(receipt.get("filename") or receipt.get("path") or "receipt")
                    hand = str(receipt.get("hand") or "-")
                    lines = receipt.get("summary_lines") or []
                    snippet = " / ".join(str(x) for x in lines[:2]) if lines else fname
                    _, created = self.db.upsert_proactive_card(
                        dedupe_key=f"bus:receipt:{_short_hash(str(receipt.get('path') or fname))}",
                        kind="receipt",
                        source="closed_loop_bus",
                        priority="medium",
                        title=f"收到新交付回执（{hand}）",
                        summary=f"{fname}：{snippet}",
                        task_id=tid,
                        recommended_action="approve",
                    )
                    if created:
                        newly_opened += 1

            # 3. Feishu inbox latest actionable user messages
            signals = self.company.get_recent_feishu_signals(limit=8)
            for sig in signals:
                user_text = str(sig.get("user_text") or "").strip()
                ts = str(sig.get("ts") or "")
                if len(user_text) < 6:
                    continue
                is_actionable = any(cue in user_text for cue in _ACTIONABLE_CUES) or user_text.endswith(("?", "？"))
                if not is_actionable:
                    continue
                low_text = user_text.lower()
                if any(t and (t in low_text or low_text in t) for t in existing_titles):
                    continue
                _, created = self.db.upsert_proactive_card(
                    dedupe_key=f"feishu:signal:{ts}:{_short_hash(user_text)}",
                    kind="suggestion",
                    source="feishu_inbox",
                    priority="low",
                    title="飞书消息建议转任务",
                    summary=f"来自 {sig.get('route') or 'feishu'}：{user_text[:120]}",
                    task_id="",
                    recommended_action="spawn",
                )
                if created:
                    newly_opened += 1

            if newly_opened > 0:
                self.db.append_event(
                    "proactive.scan",
                    f"主动巡检发现 {newly_opened} 项待处理事项",
                    detail=f"当前待处理卡片共 {len(self.db.list_proactive_cards(include_closed=False))} 张",
                    actor="assistant",
                    level="info",
                )

            return {
                "scanned_at": now_iso(),
                "newly_opened": newly_opened,
                "cards": self.db.list_proactive_cards(include_closed=False),
                "sweep": sweep_result,
            }

    def respond_card(
        self,
        card_id: str,
        action: str,
        *,
        note: str = "",
        hand: str | None = None,
    ) -> dict[str, Any]:
        """Execute user decision on a proactive card (approve|spawn|resolve|dismiss)."""
        card = self.db.get_proactive_card(card_id)
        if card is None:
            raise KeyError(f"Proactive card not found: {card_id}")

        clean_action = (action or "").strip().lower()
        if clean_action not in ("approve", "spawn", "resolve", "dismiss"):
            raise ValueError("action must be one of approve|spawn|resolve|dismiss")

        if clean_action == "dismiss":
            updated_card = self.db.update_proactive_card_status(
                card_id,
                "dismissed",
                resolution_note=note or "用户忽略",
            )
            self.db.append_event(
                "proactive.dismissed",
                f"已忽略提醒：{card['title']}",
                detail=note,
                task_id=card.get("task_id") or "",
                actor="user",
                level="info",
            )
            return {"card": updated_card, "action": "dismiss", "result": {"dismissed": True}}

        task_id = str(card.get("task_id") or "").strip()
        action_result: dict[str, Any] = {}

        if clean_action == "approve":
            if task_id:
                task = self.company.get_task(task_id)
                if task is not None:
                    next_status = "delivered" if task.get("status") == "review" else "queued"
                    updated_task = self.company.update_task(
                        task_id,
                        status=next_status,
                        hand=hand,
                        note=note or f"指挥台确认 ({card_id})",
                    )
                    action_result["task"] = updated_task
            elif card.get("kind") == "suggestion":
                created_task = self.company.create_task(
                    card["summary"][:80],
                    risk="L1",
                    hand=hand or "gemini_flash",
                    note=f"由主动建议卡 {card_id} 转入账本",
                )
                task_id = str(created_task.get("id") or "")
                action_result["task"] = created_task

            updated_card = self.db.update_proactive_card_status(
                card_id,
                "resolved",
                resolution_note=note or "已批准执行/验收",
            )
            self.db.append_event(
                "proactive.approved",
                f"已批准：{card['title']}",
                detail=note,
                task_id=task_id,
                actor="user",
                level="info",
            )
            return {"card": updated_card, "action": "approve", "result": action_result}

        if clean_action == "spawn":
            if not task_id:
                created_task = self.company.create_task(
                    card["summary"][:80],
                    risk="L1",
                    hand=hand or "gemini_flash",
                    note=f"由卡片 {card_id} 新建并派发",
                )
                task_id = str(created_task.get("id") or "")
                action_result["task"] = created_task

            task = self.company.get_task(task_id)
            title = str(task.get("title") if task else card["title"])
            target_hand = hand or (str(task.get("hand") or "") if task else "") or "gemini_flash"

            conversation_id = ""
            fallback_queue = ""
            if target_hand in ("antigravity_brain", "gemini_flash", "google_gemini", ""):
                conv_res = self.antigravity.create_conversation(
                    title=f"{task_id}: {title}",
                    prompt_text=f"请处理任务 {task_id}：{title}\n补充说明：{note or card['summary']}",
                    model="flash",
                    tags=["agent-cockpit", task_id],
                )
                action_result["spawn"] = conv_res
                if conv_res.get("created"):
                    conversation_id = str(conv_res.get("conversation_id") or "")
                else:
                    disp_res = self.company.write_antigravity_fallback_dispatch(
                        task_id=task_id,
                        title=title,
                        instructions=note or card["summary"],
                        model="flash",
                    )
                    action_result["dispatch"] = disp_res
                    fallback_queue = str(disp_res.get("package_path") or disp_res.get("queue") or "")
            else:
                disp_res = self.company.dispatch_to_exchange(
                    target_hand,
                    task_id,
                    title,
                    instructions=note or card["summary"],
                )
                action_result["dispatch"] = disp_res
                fallback_queue = str(disp_res.get("package_path") or "")

            if task_id:
                action_result["task"] = self.company.update_task(
                    task_id,
                    status="in_progress",
                    hand=hand,
                    note=note or f"已派发/拉起执行 ({card_id})",
                )

            updated_card = self.db.update_proactive_card_status(
                card_id,
                "resolved",
                resolution_note=note or "已拉起执行",
            )
            self.db.append_event(
                "proactive.spawned",
                f"已派发执行：{card['title']}",
                detail=note,
                task_id=task_id,
                actor="assistant",
                level="info",
            )
            return {
                "card": updated_card,
                "action": "spawn",
                "conversation_id": conversation_id,
                "fallback_queue": fallback_queue,
                "result": action_result,
            }

        # clean_action == "resolve"
        if task_id:
            action_result["task"] = self.company.update_task(
                task_id,
                status="queued",
                hand=hand,
                note=note or f"阻塞已解除 ({card_id})",
            )
        updated_card = self.db.update_proactive_card_status(
            card_id,
            "resolved",
            resolution_note=note or "已处理完成",
        )
        self.db.append_event(
            "proactive.resolved",
            f"已解决：{card['title']}",
            detail=note,
            task_id=task_id,
            actor="user",
            level="info",
        )
        return {"card": updated_card, "action": "resolve", "result": action_result}
