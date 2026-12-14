# Agent Cockpit · 智能体总控台 Design System

## 0. Research Log
- Embedded refs: shortlisted Linear (`linear.app`), Raycast (`raycast`), and Vercel (`vercel`) operational surfaces -> picked `taste-skill` (operational command center) + `layout-skill` (`scroll-body-shell` / `fixed-sidenav-shell`) because the UI is a continuous multi-agent dispatch console where signal clarity, scan speed, and fixed scroll ownership outweigh decorative styling.
- Skipped lanes: Lazyweb / Imagen / Google Stitch — internal zero-build operational UI with explicit structural contract.

## 1. Atmosphere & Identity
A quiet, crisp operational command center. Dense where decisions happen, calm everywhere else. Identity comes from clean tonal surface stepping, hairline structural dividers, and tabular numerals — never frosted glass, neon glows, side-accent stripes, or decorative ornament.

## 2. Color

### Palette

| Role | Token | Light | Dark (Default) | Usage |
|---|---|---|---|---|
| Canvas background | `--bg-canvas` | `#F6F7F9` | `#0D1017` | Shell frame and workspace backdrop |
| Primary surface | `--bg-surface` | `#FFFFFF` | `#141821` | Top bar, rails, cards, drawers, chat dock |
| Subtle surface | `--bg-subtle` | `#ECEEF2` | `#1B202C` | Inputs, secondary pills, hover fills, empty wells |
| Elevated surface | `--bg-elevated` | `#FFFFFF` | `#191E29` | Modals, slide-over drawers, menus |
| Primary text | `--text-primary` | `#111318` | `#F1F4F9` | Headings, titles, primary data |
| Secondary text | `--text-secondary` | `#4A5162` | `#B4BDD0` | Summaries, metadata labels, secondary copy |
| Muted text | `--text-muted` | `#5C6476` | `#8E98AD` | Timestamps, placeholders (>= 4.5:1 AA) |
| Structural hairline | `--border-subtle` | `#E1E4EB` | `#242A38` | Panel dividers, list row separators |
| Control border | `--border-control` | `#858D9F` | `#647088` | Input outlines, secondary button borders (>= 3:1 AA) |
| Accent fill | `--accent-primary` | `#1D4ED8` | `#2563EB` | Primary CTA fill (`#FFFFFF` text >= 4.5:1 AA) |
| Accent hover | `--accent-hover` | `#1E40AF` | `#1D4ED8` | Primary CTA hover/active fill |
| Accent ink | `--accent-ink` | `#1D4ED8` | `#60A5FA` | Links, active nav text, focus rings |
| Accent tint | `--accent-tint` | `#EFF4FF` | `#14223B` | Selected state fill, active nav pill |
| Accent tint ink | `--accent-tint-ink` | `#1E3A8A` | `#BFDBFE` | Text on `--accent-tint` |
| Status success | `--status-success` | `#15803D` | `#4ADE80` | Connected SSE, completed, enabled |
| Status success bg | `--status-success-bg` | `#ECFDF3` | `#11281D` | Success badge/notice fill |
| Status warning | `--status-warning` | `#B45309` | `#FBBF24` | Pending review, reconnecting, L2 risk |
| Status warning bg | `--status-warning-bg` | `#FEF6E6` | `#2A2010` | Warning badge/notice fill |
| Status error | `--status-error` | `#B91C1C` | `#F87171` | Blocked, failed, L3 risk, offline |
| Status error bg | `--status-error-bg` | `#FEF2F2` | `#2E1619` | Error badge/notice fill |
| Status info | `--status-info` | `#1D4ED8` | `#60A5FA` | In-progress, Ollama/Tier-0/brain tags |
| Status info bg | `--status-info-bg` | `#EFF4FF` | `#14223B` | Info badge fill |

### Rules
- `--accent-primary` with `#FFFFFF` ink is reserved for the single primary CTA (`+ 新建并派发任务`) and active submit buttons.
- Interactive control borders (`--border-control`) maintain `>= 3:1` contrast against adjacent surfaces in both themes.
- Tinted surfaces pair exclusively with their matching semantic ink (`--accent-tint-ink` / `--status-*`), never neutral gray.

## 3. Typography

### Scale
- Primary stack: `-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif`
- Mono stack (IDs, timestamps, conversation keys only): `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`

| Role | Size | Weight | Line Height | Usage |
|---|---|---|---|---|
| `h1` | `22px` | `600` | `1.3` | View title (`>= 1.25x` over `h2`) |
| `h2` | `17.5px` | `600` | `1.35` | Section headers (`>= 1.25x` over body) |
| Body | `14px` | `400` | `1.5` | Default prose, cards, chat bubbles, forms |
| Caption / Meta | `12px` | `500` | `1.4` | Timestamps, IDs, counts (paired with weight/color difference) |

### Rules
- `font-variant-numeric: tabular-nums` on all counters, timestamps, task IDs, and column alignments.
- No monospace styling on headings or regular prose.

## 4. Spacing & Layout

- `Layout: Agent Cockpit Shell - coordinate proactive triage, task lifecycle, fleet switching, and persistent assistant chat in one bounded viewport -> 3-column fixed-rail shell (https://github.com/changeroa/StyleGallery); scroll owner: .center-scroll (workspace), .chat-stream (assistant dock), .drawer-body (task detail); anti-patterns: un-bounded flex/grid children omitting min-height:0 causing whole-page scroll, nested scrollbars without named roles, or un-collapsed columns overflowing 1080px/390px.`

### Breakpoints & Dimensions
- Top bar height: `52px` (`--header-h: 52px`)
- Desktop (`> 1080px`): `236px` left nav rail | `minmax(0, 1fr)` center workspace | `380px` right assistant dock
- Tablet / Narrow (`<= 1080px`): Top view tabs replace left rail; assistant dock becomes slide-over drawer toggled from header.
- Mobile (`<= 640px`, verified at `390px`): Full-width single column, `>= 44px` touch hit targets, zero horizontal overflow.

## 5. Screen Brief & State Table

### Brief
- **Primary action**: `+ 新建并派发任务` (opens task creation & auto-spawn modal).
- **Information priorities 1–3**:
  1. **主动待拍板（What Needs Me）**: Open proactive cards requiring human decision (`批准/派发`, `自动开新对话`, `在右侧问助理`, `忽略`).
  2. **实时任务与过程流（Live Tasks & Process Stream）**: Active/attention tasks alongside live zero-compute SSE event feed; click any task for detail + live step stream drawer.
  3. **三池热切换与跨会话记忆（Fleet & Soul Memory）**: Dedicated views for swapping primary brain/hands/channels, inspecting Antigravity conversations, running bus sweeps, and persisting assistant handoffs.
- **Left out on purpose**: Unactioned hero metric tiles, decorative static badges, side-accent stripes on cards, glass blur, emoji icons, repeated heading subtitles, nested bordered cards inside cards.
- **Required content**: Top bar (brand, SSE dot, active primary brain badge, `主动巡检`, theme toggle, `+ 新建并派发任务`); 4 views (`overview`, `tasks`, `fleet`, `memory`); Task Detail drawer (status select, checklist toggles, spawn button, live task event stream + append step form); Persistent assistant right dock (dynamic persona name + role badge, soul+brain subtitle, 4 quick chips, message stream with engine badges + action chips, multiline composer).

### State Table

| State | User Sees | Next Action | Requests Running | Must Not Show | Leaves By |
|---|---|---|---|---|---|
| `unknown (loading)` | Skeleton placeholders in list/cards | None | `GET /api/snapshot` | "No items" empty state or `0` counts | Snapshot settles |
| `unknown (error)` | Inline error banner beside region with cause | `重试` button | None until retry | Fake empty state or stale data as fresh | `重试` succeeds |
| `empty` | Calm empty message (e.g., "当前无需拍板项") | `立即主动巡检` / `+ 新建并派发任务` | None | Error banner or infinite spinner | Scan/create adds item |
| `ready` | Live cards, tasks, SSE events, pools, memory | Primary CTA or item actions | SSE `fact` listener | Loading skeletons or stale errors | User action / SSE update |
| `saving / spawning` | Triggered button locked at fixed width + inline progress text | Wait / Escape (on non-destructive modal close) | Single `POST`/`PATCH` | Double submit or shifting layout | Write settles |
| `offline / reconnecting` | Top bar amber/red dot (`重连中` / `连接断开`) + non-blocking notice | Continue reading; `重新连接` | SSE auto-reconnect | Silently claiming `实时流已连接` | SSE `open` event |

## 6. Components & Hit Targets
- Interactive controls: `min-height: 30px` on desktop, `min-height: 44px` on `<= 1080px` / touch devices.
- Fixed-dimension buttons prevent width/height shifts across idle/loading/done states.
- Modals and slide-over drawers trap focus sensibly and close on `Escape` or backdrop click.

## 7. Motion & Accessibility
- Transitions strictly on `opacity`, `transform`, `background-color`, `border-color` (`120ms–180ms cubic-bezier(0.2, 0, 0, 1)`), disabled under `prefers-reduced-motion: reduce`.
- Browser surfaces themed in both Dark & Light: `::selection`, `caret-color`, `scrollbar-color`, `:focus-visible`, `text-underline-offset`.

## 8. Verification Ledger
- Targets WCAG 2.2 AA (`>= 4.5:1` body/muted text, `>= 3:1` control borders/icons, keyboard focus order, Escape dismissal, zero horizontal scroll at `1440px` and `390px`).
