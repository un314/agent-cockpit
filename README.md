# Agent Cockpit · 智能体总控台

Open-source Personal Assistant & Multi-Agent Visual Command Center (`agent-cockpit`).

## Two Modes: Out-of-the-Box Standalone or Full-Stack

### Mode 1: 10-Second Standalone Mode (Zero External Repos Required)

Clone and run directly with Python 3.11+ — **no external workspace or database setup needed**:

```powershell
git clone <repo-url> agent-cockpit
cd agent-cockpit
py -m server.app
```

Open `http://127.0.0.1:18790`. When `agent-company-os` and `relationship-memory.db` are absent, Agent Cockpit automatically switches to `runtime_mode: "standalone"` and stores everything in a local SQLite WAL database (`command_center.db`):
- **Built-in Task Ledger (`standalone_tasks`)**: Full task creation, status transitions (`done -> delivered`, `pending -> queued`), 1-based checklist toggles, and daily digest.
- **Built-in Three-Pool Control (`standalone_pools`)**: Pre-seeded `brains` (`google_gemini`, `claude_brain`, `openai_codex`, `deepseek_r1`), `hands` (`scripts`, `ollama`, `deepseek_api`, `local_agent`), and `channels` (`local_exchange`, `webhook`) with last-brain protection and `claude_auto` guard.
- **Built-in Cross-Session Memory (`standalone_handoffs`)**: Atomic handoffs (automatically closing prior open handoffs per project) and default `总助理` persona.
- **Local Attachments (`attachments/`)**: Safe local storage for pasted screenshots and uploaded files.

### Mode 2: Full-Stack 3-Repo Mode (`agent-cockpit` + `agent-company-os` + `relationship-memory`)

When `AGENT_COMPANY_HOME` (with `v0.3`/`v0.4` scripts) and `RELATIONSHIP_MEMORY_DB` are discovered or configured, Agent Cockpit runs in `runtime_mode: "full_stack"`:
- Delegates pool switching and task ledger operations to `hand_switch.py`, `task_ledger.py`, and `closed_loop_bus.py`.
- Loads dynamic persona, relation state, ASM state, work memories, and `BEGIN IMMEDIATE` handoffs from `relationship-memory.db`.
- Stores uploaded attachments under `<company_home>/_交换区/附件`.

## Image Paste (`Ctrl+V`) & Attachment Upload Workflow

- **Paste or Upload**: Press `Ctrl+V` in the assistant chat box (or upload via `POST /api/attachments` with `{ filename, mime_type, data_base64 }`, supporting optional `data:...;base64,` URLs).
- **Safe Storage & Preview**: Files up to **8 MB** with safe extensions (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.pdf`, `.txt`, `.md`, `.csv`, `.json`) are sanitized and written atomically to the local `attachments` directory, returning a `preview_url` (`/api/attachments/<filename>`) and `saved_path`.
- **Chat & Task Binding**: Sending attachments in `POST /api/chat` (even without text) persists them in `chat_messages`, forwards their local paths to LLM/Antigravity context, and automatically links them into task notes (`新建任务：...`) or handoff `touched_files`.

## Key Characteristics

- **Zero Third-Party Dependencies**: Pure Python 3.11+ standard library (`ThreadingHTTPServer`, `sqlite3` WAL, `urllib.request`, `subprocess`, `threading`, `queue`).
- **Portable Discovery**: Automatically discovers `AGENT_COCKPIT_HOME`, `AGENT_COMPANY_HOME`, and `RELATIONSHIP_MEMORY_DB` (or via environment variables / CLI flags) with zero hardcoded personal paths.
- **Real-Time SSE Stream**: `/api/events/stream` delivers `history + live` events with 15-second keepalive heartbeats.
- **Zero-Token Proactive Engine**: Scans ledger (`blocked`, `pending_approval`, `review`), closed-loop bus (`stale_tasks`, `new_receipts`), and scrubbed Feishu inbox signals into deduplicated decision cards.
- **Three-Pool Control & Safety Guards**: Manages `brains` / `hands` / `channels`, preserves last-brain protection (`min_active_brains >= 1`), and enforces `claude_auto` disabled-by-default guard.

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

- `GET /api/health` — Service, `runtime_mode` (`standalone` | `full_stack`), & adapter availability
- `GET /api/snapshot` — Unified state snapshot (pools, tasks, digest, cards, events, chat, memory, conversations)
- `GET /api/events/stream` — Server-Sent Events (`history + live`)
- `GET/POST /api/tasks`, `PATCH /api/tasks/<id>`, `POST /api/tasks/<id>/spawn`, `GET/POST /api/tasks/<id>/events`
- `POST /api/proactive/scan`, `POST /api/proactive/<id>/respond`
- `POST /api/pools/toggle`, `POST /api/pools/primary`, `POST /api/pools/mode`
- `POST /api/bus/sweep`
- `GET /api/memory`, `POST /api/memory/handoff`
- `GET /api/conversations`
- `POST /api/attachments`, `GET /api/attachments/<filename>`
- `POST /api/chat`

## Testing

```powershell
py -m unittest discover -s tests -v
```
