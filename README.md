# Agent Cockpit · 智能体总控台

Open-source Personal Assistant & Multi-Agent Visual Command Center for local Agent Company workflows (`agent-cockpit`).

## Key Characteristics

- **Zero Third-Party Dependencies**: Pure Python 3.11+ standard library (`ThreadingHTTPServer`, `sqlite3` WAL, `urllib.request`, `subprocess`, `threading`, `queue`).
- **Portable Discovery**: Automatically discovers `AGENT_COCKPIT_HOME`, `AGENT_COMPANY_HOME`, and `RELATIONSHIP_MEMORY_DB` (or via environment variables / CLI flags) with zero hardcoded user paths.
- **Dynamic Persona Loading**: Reads the active assistant persona, relation state, ASM state, work memories, and handoffs from `relationship-memory.db` at runtime (selectable via `AGENT_PERSONA_ID` & `AGENT_USER_ID`), with a clean built-in fallback (`总助理` / `Chief Assistant`).
- **Real-Time SSE Stream**: `/api/events/stream` delivers `history + live` events with 15-second keepalive heartbeats.
- **Zero-Token Proactive Engine**: Scans ledger (`blocked`, `pending_approval`, `review`), closed-loop bus (`stale_tasks`, `new_receipts`), and scrubbed Feishu inbox signals into deduplicated decision cards.
- **Three-Pool Control & Safety Guards**: Wraps `hand_switch.py` (`brains` / `hands` / `channels`), preserves last-brain protection, and enforces `claude_auto` disabled-by-default guard.
- **Atomic Memory Handoffs**: Writes `BEGIN IMMEDIATE` handoffs closing prior open handoffs for the same `(agent_id, user_id, project)` scope.

## Environment Variables (Optional)

- `AGENT_COCKPIT_HOME`: Path to the `agent-cockpit` repository root (used by launcher scripts).
- `AGENT_COMPANY_HOME`: Path to the Agent Company workspace root.
- `RELATIONSHIP_MEMORY_DB`: Path to `relationship-memory.db`.
- `AGENT_PERSONA_ID`: Specific `agent_id` to load from `agents` (defaults to the most recently updated agent in DB, or `default` when DB is absent).
- `AGENT_USER_ID`: User scope key for `relation` / `asm_state` / `handoffs` (defaults to `boss`).
- `AGENT_COCKPIT_DB`: Override SQLite path for `command_center.db`.

## Quick Start

```powershell
# Start server on 127.0.0.1:18790
py -m server.app

# Or use the launcher script (supports -Background and -OpenApp)
powershell -ExecutionPolicy Bypass -File .\scripts\start_server.ps1 -OpenApp
```

## API Overview

- `GET /api/health` — Service & adapter availability
- `GET /api/snapshot` — Unified state snapshot (pools, tasks, digest, cards, events, chat, memory, conversations)
- `GET /api/events/stream` — Server-Sent Events (`history + live`)
- `GET/POST /api/tasks`, `PATCH /api/tasks/<id>`, `POST /api/tasks/<id>/spawn`, `GET/POST /api/tasks/<id>/events`
- `POST /api/proactive/scan`, `POST /api/proactive/<id>/respond`
- `POST /api/pools/toggle`, `POST /api/pools/primary`, `POST /api/pools/mode`
- `POST /api/bus/sweep`
- `GET /api/memory`, `POST /api/memory/handoff`
- `GET /api/conversations`
- `POST /api/chat`

## Testing

```powershell
py -m unittest discover -s tests -v
```
