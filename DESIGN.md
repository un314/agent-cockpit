# Agent Cockpit · 智能体总控台 Design System

## 0. Research Log
- Distilled visual tokens from `awesome-design-md` analyses of **Linear** (deep dark product canvas `#08090a` + `#5e6ad2` single chromatic accent) and **Cursor** (warm editorial alabaster `#f7f7f4` + `#26251e` warm obsidian ink + 5-stage AI timeline pastel palette) combined with **Impeccable Craft Floor** anti-plastic operational rules.
- Architecture: 3-column fixed-rail command center (`scroll-body-shell`) with deterministic scroll ownership (`.center-scroll`, `.chat-stream`, `.drawer-body`), strict single-primary-action hierarchy, and zero drop-shadow clutter on flat hairline panels.

## 1. Atmosphere & Identity
A studio-grade operational command center. Dense where decisions happen, calm everywhere else.
- **Dark Mode (Linear Canvas)**: Deep obsidian canvas (`#08090a`), charcoal surface stepping (`#0f1011` -> `#141516`), 1px structural hairlines (`#23252a` / `#34343a`), and single lavender-blue accent (`#5e6ad2`) reserved strictly for primary CTAs and active focus.
- **Light Mode (Cursor Warm Editorial Alabaster)**: Warm cream canvas (`#f7f7f4`), crisp surface-1 (`#ffffff`) and surface-2 (`#f1f0eb`), warm hairlines (`#e6e5e0` / `#cfcdc4`), warm ink (`#26251e`), and warm obsidian primary CTAs (`#26251e`) — zero generic royal-blue buttons.

## 2. Color Tokens

### Theme Surfaces & Ink

| Role | Token | Dark (Linear) | Light (Cursor Alabaster) | Usage |
|---|---|---|---|---|
| Canvas background | `--bg-canvas` | `#08090a` | `#f7f7f4` | App shell backdrop |
| Surface 1 | `--bg-surface` | `#0f1011` | `#ffffff` | Header, rails, panels, assistant dock |
| Surface 2 | `--bg-subtle` | `#141516` | `#f1f0eb` | Kanban wells, secondary pills, hover rows |
| Elevated surface | `--bg-elevated` | `#18191a` | `#ffffff` | Slide-over drawers, modals, toasts |
| Hover fill | `--bg-hover` | `#191a1b` | `#e6e5e0` | Interactive row / control hover |
| Hairline border | `--border-subtle` | `#23252a` | `#e6e5e0` | Panel borders, row dividers |
| Strong hairline | `--border-control` | `#34343a` | `#cfcdc4` | Input outlines, secondary button borders |
| Primary ink | `--text-primary` | `#f7f8f8` | `#26251e` | Headings, titles, primary data |
| Secondary ink | `--text-secondary` | `#d0d6e0` | `#5a5852` | Body copy, descriptions, summaries |
| Muted ink | `--text-muted` | `#8a8f98` | `#807d72` | Timestamps, IDs, empty states |
| Primary CTA fill | `--accent-primary` | `#5e6ad2` | `#26251e` | Single primary CTAs ONLY (`#btn-new-task`, `#btn-submit-task`, `#btn-chat-send`, `#btn-save-handoff`) |
| Primary CTA hover | `--accent-hover` | `#828fff` | `#3d3b32` | Primary CTA hover |
| On-primary ink | `--accent-on-primary` | `#ffffff` | `#f7f7f4` | Label text inside `.btn-primary` |

### 5-Stage Workflow Pipeline Palette (Cursor Timeline Tokens)

| Stage / State | Token | Hex | Chinese Label | Meaning |
|---|---|---|---|---|
| `queued` | `--stage-queued` | `#dfa88f` | `建档` | Task queued / created |
| `pending_approval` | `--stage-approval` | `#9fbbe0` | `审批` | Waiting for human approval |
| `in_progress` | `--stage-running` | `#c0a8dd` | `执行` | Active execution |
| `review` | `--stage-review` | `#9fc9a2` | `验收` | QA / verification |
| `delivered` | `--stage-delivered` | `#1f8a65` | `交付` | Completed and delivered |
| `blocked` | `--stage-blocked` | `#cf2d56` | `阻塞` | Blocked / error intervention needed |
| `archived` (`cancelled`) | `--stage-archived` | `#62666d` / `#a09c92` | `已归档` | Cancelled / archived obsolete tasks |

### Rules
- **Single Primary Action Rule**: Only `#btn-new-task`, `#btn-submit-task`, `#btn-chat-send`, and `#btn-save-handoff` use `.btn-primary`. All fleet actions, proactive card actions, and secondary controls use `.btn-secondary` or `.btn-ghost` / `.btn-quiet`.
- **Zero Plastic Surfaces**: No soft drop shadows on flat hairline panels, no 2-column card grids for fleet rows, no side-accent stripes on boxes, no emoji icons.

## 3. Typography
- Primary stack: `-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif`
- Mono stack (IDs, timestamps, conversation keys only): `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`

| Role | Size | Weight | Tracking / Line Height | Usage |
|---|---|---|---|---|
| `h1.view-title` | `18px` | `600` | `-0.02em` / `1.3` | Calm page title |
| `h2.section-title` | `13px` | `600` | `0` / `1.4` | Section heading paired with `.count-pill` |
| Body | `13.5px` | `400` | `0` / `1.5` | Prose, list rows, chat messages |
| Caption / Mono ID | `12px` | `500` | `0` / `1.4` | IDs, timestamps, badges (`tabular-nums`) |

## 4. 4-Breakpoint Responsive Header & Layout Contract

- Top bar height: `52px` (`--header-h: 52px`)
- Default Desktop App Launch Size: `--window-size=1380,860` (`>= 1220px` 3-column view immediately on launch).

| Breakpoint | Shell Layout | Top Header Controls | Navigation |
|---|---|---|---|
| `>= 1220px` (Desktop) | `220px` left rail \| `1fr` workspace \| `360px` persistent right dock | Brand (`智能体总控台`) + SSE pill + `#primary-brain-pill` (`max-width: 190px`, ellipsis) \| `#btn-proactive-scan`, `#btn-theme-toggle`, `#btn-new-task` (`新建任务`). `#btn-assistant-drawer` is hidden. | Left rail navigation |
| `961px – 1219px` (Compact Window) | `1fr` workspace; assistant dock becomes slide-over drawer | Hide `#primary-brain-pill`; show `#btn-assistant-drawer` (dynamic assistant name); keep SSE text & `#btn-proactive-scan` label. | Horizontal segmented `.mobile-tabs` (`总览`, `任务工作流`, `三池与会话`, `灵魂记忆`) |
| `720px – 960px` (800px Window / Tablet) | `1fr` workspace; slide-over assistant dock | Hide `#sse-status .status-text` at `<= 960px` (keep 8px live dot + tooltip); `#btn-proactive-scan` icon-only at `<= 900px`; `#btn-assistant-drawer` + `#btn-new-task` (`新建任务`). | Horizontal segmented `.mobile-tabs` |
| `<= 719px` (390px Mobile) | `1fr` single column; full-height slide-over dock | Compact brand (`总控台`) + 8px SSE dot \| icon-only `主动巡检`, `主题`, `助理` + compact `新建` CTA. | 4-column equal-width `.mobile-tabs` (`总览`, `工作流`, `三池`, `记忆`), zero horizontal scroll |

## 5. Browser Surfaces & Accessibility
- Themed across both Dark and Light: `::selection`, `caret-color`, custom `::-webkit-scrollbar` + `scrollbar-width: thin; scrollbar-color`, `:focus-visible`, `text-underline-offset`, and `font-variant-numeric: tabular-nums`.
- `prefers-reduced-motion: reduce` disables transitions.
- Escape key and backdrop clicks dismiss open modals/drawers cleanly.
