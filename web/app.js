'use strict';

(function () {
  const I = window.CockpitIcons;
  const C = window.CockpitCharts;

  const WORKFLOW_STAGES = [
    { key: 'queued', label: '建档' },
    { key: 'pending_approval', label: '审批' },
    { key: 'in_progress', label: '执行' },
    { key: 'review', label: '验收' },
    { key: 'delivered', label: '交付' }
  ];

  const STATUS_LABELS = {
    queued: '建档',
    pending_approval: '审批',
    in_progress: '执行',
    review: '验收',
    delivered: '交付',
    blocked: '阻塞',
    archived: '已归档'
  };

  const KANBAN_COLUMNS = ['queued', 'pending_approval', 'in_progress', 'review', 'blocked', 'delivered'];

  const state = {
    view: 'overview',
    theme: document.documentElement.getAttribute('data-theme') || 'dark',
    snapshotStatus: 'loading', // loading | ready | error
    snapshotError: '',
    sseStatus: 'connecting', // connecting | online | offline
    proactiveCards: [],
    tasks: [],
    pools: {
      brains: [],
      hands: [],
      channels: [],
      primaryBrain: '',
      primaryBrainLabel: 'Google Gemini',
      brainMode: 'auto'
    },
    events: [],
    taskFilter: 'all',
    showArchived: false,
    taskSearch: '',
    taskViewMode: 'kanban', // kanban | list
    drawerTaskId: null,
    drawerEvents: [],
    drawerEventsStatus: 'idle',
    memoryStatus: 'loading',
    memoryError: '',
    memoryData: {
      soul: null,
      workMemories: [],
      handoffs: []
    },
    memorySearch: '',
    memoryKind: 'all',
    conversationsStatus: 'loading',
    conversationsData: {
      online: false,
      statusText: '检测中',
      items: []
    },
    busSweepReport: null,
    chatMessages: [
      {
        id: 'welcome-1',
        role: 'assistant',
        text: '你好，我是总助理。已同步共享灵魂库，随时可以汇报进展、扫描待拍板事项、派发任务或保存跨会话交接。',
        engine: 'Tier-0 零算力',
        ts: new Date().toISOString(),
        actions: [],
        attachments: []
      }
    ],
    pendingAttachments: [],
    chatBusy: false,
    assistantDrawerOpen: false,
    catalogStatus: 'idle', // idle | loading | ready | error
    catalogError: '',
    catalogData: { brains: [], hands: [], channels: [], summary: {} },
    catalogTab: 'presets', // presets | custom
    catalogPoolFilter: 'all', // all | brains | hands | channels
    catalogSearch: ''
  };

  function getAssistantName() {
    const soul = state.memoryData && state.memoryData.soul;
    return soul && soul.name ? String(soul.name) : '总助理';
  }

  function getAssistantRole() {
    const soul = state.memoryData && state.memoryData.soul;
    return soul && soul.role ? String(soul.role) : 'Chief Assistant';
  }

  let eventSource = null;
  let snapshotRefreshTimer = null;
  let snapshotInFlight = false;
  let snapshotPendingAfterFlight = false;
  let sseRenderTimer = null;
  let sseDrawerRenderTimer = null;
  let sseConnectedAt = 0;
  let drawerEventsToken = 0;

  const MAX_TOAST_COUNT = 2;
  const SSE_COALESCE_MS = 250;

  // ---------- Helpers ----------

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatChatMarkdown(text) {
    const safe = escapeHtml(text);
    return safe.replace(/`([^`\n]+)`|\*\*([^\n]+?)\*\*/g, function (_, code, bold) {
      if (code !== undefined) {
        return '<code class="chat-code">' + code + '</code>';
      }
      return '<strong>' + bold + '</strong>';
    });
  }

  function formatTime(ts) {
    if (!ts) return '--:--:--';
    const d = new Date(ts);
    if (Number.isNaN(d.getTime())) {
      return String(ts).slice(0, 19);
    }
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    const ss = String(d.getSeconds()).padStart(2, '0');
    return hh + ':' + mm + ':' + ss;
  }

  function formatDateTime(ts) {
    if (!ts) return '—';
    const d = new Date(ts);
    if (Number.isNaN(d.getTime())) return String(ts);
    const mo = String(d.getMonth() + 1).padStart(2, '0');
    const da = String(d.getDate()).padStart(2, '0');
    return mo + '-' + da + ' ' + formatTime(ts);
  }

  function normalizeTaskStatus(raw) {
    const val = String(raw || 'queued').toLowerCase().trim();
    if (['queued', 'pending', 'todo', 'open'].includes(val)) return 'queued';
    if (['pending_approval', 'waiting_approval', 'approval'].includes(val)) return 'pending_approval';
    if (['in_progress', 'running', 'active', 'doing', 'working'].includes(val)) return 'in_progress';
    if (['review', 'waiting_review', 'qa', 'verify'].includes(val)) return 'review';
    if (['delivered', 'done', 'completed', 'closed'].includes(val)) return 'delivered';
    if (['blocked', 'error', 'failed', 'stuck'].includes(val)) return 'blocked';
    if (['cancelled', 'canceled', 'archived', 'archive'].includes(val)) return 'archived';
    return 'queued';
  }

  function statusBadgeClass(status) {
    switch (status) {
      case 'delivered':
        return 'is-success';
      case 'in_progress':
        return 'is-info';
      case 'queued':
      case 'pending_approval':
      case 'review':
        return 'is-warning';
      case 'blocked':
        return 'is-error';
      case 'archived':
        return 'is-archived';
      default:
        return '';
    }
  }

  function riskBadgeClass(risk) {
    const r = String(risk || 'L1').toUpperCase();
    if (r === 'L3') return 'is-error';
    if (r === 'L2') return 'is-warning';
    return 'is-info';
  }

  function priorityBadgeClass(priority) {
    const p = String(priority || '').toLowerCase();
    if (['high', 'urgent', 'p0', 'p1', 'l3', 'critical'].includes(p)) return 'is-error';
    if (['medium', 'p2', 'l2', 'warning'].includes(p)) return 'is-warning';
    return 'is-info';
  }

  function levelBadgeClass(level) {
    const l = String(level || '').toLowerCase();
    if (['error', 'critical', 'fail'].includes(l)) return 'is-error';
    if (['warn', 'warning'].includes(l)) return 'is-warning';
    if (['success', 'ok', 'done'].includes(l)) return 'is-success';
    return 'is-info';
  }

  function normalizePoolArray(raw) {
    if (Array.isArray(raw)) {
      return raw.map(function (item, idx) {
        if (typeof item === 'string') {
          return { id: item, name: item, label: item, enabled: true };
        }
        const id = item.id || item.key || item.name || 'item-' + idx;
        return Object.assign({}, item, {
          id: id,
          label: item.label || item.display_name || item.name || id,
          enabled: item.enabled !== false && item.active !== false
        });
      });
    }
    if (raw && typeof raw === 'object') {
      return Object.keys(raw).map(function (key) {
        const val = raw[key] || {};
        return Object.assign({}, val, {
          id: val.id || key,
          label: val.label || val.display_name || val.name || key,
          enabled: val.enabled !== false && val.active !== false
        });
      });
    }
    return [];
  }

  function normalizeChecklist(raw) {
    if (!Array.isArray(raw)) return [];
    return raw.map(function (item) {
      if (typeof item === 'string') {
        return { text: item, done: false };
      }
      return {
        text: item.text || item.label || item.title || '',
        done: Boolean(item.done || item.checked)
      };
    });
  }

  function inferBlockedStageIndex(raw) {
    if (Array.isArray(raw.history)) {
      for (let i = raw.history.length - 1; i >= 0; i--) {
        const h = raw.history[i];
        if (!h || !h.status) continue;
        const norm = normalizeTaskStatus(h.status);
        const idx = WORKFLOW_STAGES.findIndex(function (s) { return s.key === norm; });
        if (idx >= 0) return idx;
      }
    }
    return 2; // default to execution stage
  }

  function normalizeTask(raw) {
    let lastHistoryNote = '';
    if (Array.isArray(raw.history) && raw.history.length > 0) {
      for (let hi = raw.history.length - 1; hi >= 0; hi--) {
        if (raw.history[hi] && raw.history[hi].note) {
          lastHistoryNote = String(raw.history[hi].note);
          break;
        }
      }
    }
    return {
      id: raw.id || raw.task_id || '',
      title: raw.title || raw.name || '未命名任务',
      status: normalizeTaskStatus(raw.status),
      blockedStageIndex: inferBlockedStageIndex(raw),
      risk: String(raw.risk || raw.risk_level || 'L1').toUpperCase(),
      hand: raw.hand || raw.assigned_hand || raw.owner || 'scripts',
      checklist: normalizeChecklist(raw.checklist),
      notes: raw.note || raw.notes || raw.description || lastHistoryNote || '',
      purpose: raw.purpose || '',
      summary: raw.summary || '',
      history: Array.isArray(raw.history) ? raw.history : [],
      rework_rounds: Number(raw.rework_rounds || 0),
      source: raw.source || '',
      owner: raw.owner || '',
      conversation_id: raw.conversation_id || raw.conv_id || '',
      fallback_queue: raw.fallback_queue || raw.queue_path || '',
      created_at: raw.created_at || '',
      updated_at: raw.updated_at || raw.ts || raw.created_at || ''
    };
  }

  /**
   * Render the 5-stage workflow pipeline (compact mini-track or interactive drawer stepper).
   */
  function renderWorkflowStepper(task, opts) {
    const compact = Boolean(opts && opts.compact);
    const status = task.status;
    const isBlocked = status === 'blocked';
    const isArchived = status === 'archived';
    const stageIdx = WORKFLOW_STAGES.findIndex(function (s) { return s.key === status; });
    const blockedIdx = typeof task.blockedStageIndex === 'number' ? task.blockedStageIndex : 2;

    if (compact) {
      const segs = WORKFLOW_STAGES.map(function (st, i) {
        let cls = 'wf-mini-seg';
        if (isArchived) {
          cls += ' is-archived';
        } else if (isBlocked) {
          if (i < blockedIdx) cls += ' is-' + st.key;
          else if (i === blockedIdx) cls += ' is-blocked';
        } else if (stageIdx >= 0 && i <= stageIdx) {
          cls += ' is-' + st.key;
        }
        return '<span class="' + cls + '" title="' + escapeHtml(st.label) + '"></span>';
      }).join('');

      let tail = '';
      if (isBlocked) {
        tail = '<span class="wf-mini-label is-blocked">阻塞</span>';
      } else if (isArchived) {
        tail = '<span class="wf-mini-label">已归档</span>';
      }

      return (
        '<div class="wf-mini" aria-label="工作流进度">' +
        '<div class="wf-mini-track">' + segs + '</div>' +
        tail +
        '</div>'
      );
    }

    // Full interactive stepper for Task Detail Drawer
    let stateNotice = '点击阶段可直接推进工作流';
    if (isBlocked) {
      stateNotice = '<span class="status-badge is-error">阻塞中 · 点击任一阶段解除</span>';
    } else if (isArchived) {
      stateNotice = '<span class="status-badge is-archived">已归档 · 点击任一阶段可恢复</span>';
    } else if (stageIdx >= 0) {
      stateNotice = '当前阶段：<strong>' + escapeHtml(WORKFLOW_STAGES[stageIdx].label) + '</strong>';
    }

    const stepsHtml = WORKFLOW_STAGES.map(function (st, i) {
      const classes = ['wf-step'];
      if (isArchived) {
        classes.push('is-archived-stage');
      } else if (isBlocked) {
        if (i < blockedIdx) classes.push('is-reached');
        if (i === blockedIdx) classes.push('is-blocked-stage');
      } else if (stageIdx >= 0) {
        if (i < stageIdx) classes.push('is-reached');
        if (i === stageIdx) classes.push('is-current');
      }
      return (
        '<button type="button" class="' + classes.join(' ') + '" data-workflow-stage="' + escapeHtml(st.key) + '">' +
        '<span class="wf-step-bar" aria-hidden="true"></span>' +
        '<span class="wf-step-num">0' + (i + 1) + '</span>' +
        '<span class="wf-step-label">' + escapeHtml(st.label) + '</span>' +
        '</button>'
      );
    }).join('');

    return (
      '<div class="wf-stepper-head">' +
      '<span>五阶段工作流</span>' +
      '<span>' + stateNotice + '</span>' +
      '</div>' +
      '<div class="wf-stepper">' + stepsHtml + '</div>'
    );
  }

  async function apiFetch(url, options) {
    const opts = Object.assign(
      {
        headers: { 'Content-Type': 'application/json' }
      },
      options || {}
    );
    const resp = await fetch(url, opts);
    let data = null;
    const text = await resp.text();
    try {
      data = text ? JSON.parse(text) : {};
    } catch (_) {
      data = { message: text };
    }
    if (!resp.ok || (data && data.ok === false && data.error)) {
      const msg = (data && (data.error || data.detail || data.message)) || 'HTTP ' + resp.status;
      throw new Error(msg);
    }
    return data || {};
  }

  function showToast(message, tone) {
    const container = document.getElementById('toast-container');
    if (!container) return;
    while (container.children.length >= MAX_TOAST_COUNT && container.firstElementChild) {
      container.removeChild(container.firstElementChild);
    }
    const el = document.createElement('div');
    el.className = 'toast' + (tone ? ' is-' + tone : '');
    el.textContent = message;
    container.appendChild(el);
    window.setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 3600);
  }

  function setButtonBusy(btn, busy, busyLabel) {
    if (!btn) return;
    const labelEl = btn.querySelector('.btn-label');
    if (busy) {
      const rect = btn.getBoundingClientRect();
      if (rect.width > 0) btn.style.minWidth = Math.ceil(rect.width) + 'px';
      if (labelEl && !btn.dataset.origLabel) {
        btn.dataset.origLabel = labelEl.textContent;
      }
      if (labelEl && busyLabel) labelEl.textContent = busyLabel;
      btn.disabled = true;
      btn.classList.add('is-busy');
    } else {
      btn.disabled = false;
      btn.classList.remove('is-busy');
      if (labelEl && btn.dataset.origLabel) {
        labelEl.textContent = btn.dataset.origLabel;
      }
      btn.style.minWidth = '';
    }
  }

  // ---------- Hydration of Static Icons ----------

  function mountStaticIcons() {
    const map = [
      ['brand-icon', 'command', 15],
      ['brain-pill-icon', 'cpu', 14],
      ['icon-scan', 'radar', 15],
      ['icon-assistant-toggle', 'messageSquare', 15],
      ['icon-new-task', 'plus', 15],
      ['icon-chat-attach', 'paperclip', 15],
      ['icon-chat-send', 'send', 14]
    ];
    map.forEach(function (pair) {
      const el = document.getElementById(pair[0]);
      if (el) el.innerHTML = I.get(pair[1], pair[2]);
    });

    document.querySelectorAll('[data-icon]').forEach(function (el) {
      const name = el.getAttribute('data-icon');
      el.innerHTML = I.get(name, 15);
    });

    updateThemeIcon();
  }

  function updateThemeIcon() {
    const el = document.getElementById('icon-theme');
    if (!el) return;
    el.innerHTML = state.theme === 'dark' ? I.get('sun', 15) : I.get('moon', 15);
  }

  // ---------- Theme & Navigation ----------

  function toggleTheme() {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', state.theme);
    try {
      localStorage.setItem('cockpit-theme', state.theme);
    } catch (_) {}
    updateThemeIcon();
  }

  function switchView(viewName) {
    if (!['overview', 'tasks', 'fleet', 'memory'].includes(viewName)) return;
    state.view = viewName;

    document.querySelectorAll('.view-panel').forEach(function (panel) {
      panel.hidden = panel.id !== 'view-' + viewName;
    });

    document.querySelectorAll('.nav-item, .mobile-tab').forEach(function (btn) {
      btn.classList.toggle('is-active', btn.getAttribute('data-view') === viewName);
    });

    const center = document.getElementById('center-main');
    if (center) center.scrollTop = 0;

    if (viewName === 'fleet') {
      loadConversations();
    } else if (viewName === 'memory') {
      loadMemory();
    }
  }

  // ---------- Data Loading ----------

  function applySnapshot(data) {
    state.snapshotStatus = 'ready';
    state.snapshotError = '';

    const cards = Array.isArray(data.proactive_cards)
      ? data.proactive_cards
      : Array.isArray(data.proactive)
        ? data.proactive
        : [];
    state.proactiveCards = cards;

    const rawTasks = Array.isArray(data.tasks) ? data.tasks : [];
    state.tasks = rawTasks.map(normalizeTask);

    const pools = data.pools || {};
    const brains = normalizePoolArray(pools.brains);
    const hands = normalizePoolArray(pools.hands);
    const channels = normalizePoolArray(pools.channels);

    let primaryId = pools.primary_brain || data.primary_brain || '';
    if (!primaryId) {
      const found = brains.find(function (b) { return b.primary || b.is_primary; });
      if (found) primaryId = found.id;
    }
    brains.forEach(function (b) {
      b.primary = Boolean(b.primary || b.is_primary || (primaryId && b.id === primaryId));
    });

    const primaryObj = brains.find(function (b) { return b.id === primaryId || b.primary; });
    const primaryLabel =
      data.primary_brain_label ||
      pools.primary_brain_label ||
      (primaryObj ? primaryObj.label : primaryId || 'Google Gemini');

    state.pools = {
      brains: brains,
      hands: hands,
      channels: channels,
      primaryBrain: primaryId,
      primaryBrainLabel: primaryLabel,
      brainMode: pools.brain_mode || pools.mode || data.brain_mode || 'auto'
    };

    const incomingEvents = data.events || data.recent_events;
    if (Array.isArray(incomingEvents) && incomingEvents.length > 0) {
      mergeEvents(incomingEvents);
    }

    if (data.memory || data.soul) {
      hydrateMemoryPayload(data.memory || { soul: data.soul });
    }

    if (data.conversations) {
      hydrateConversationsPayload(data.conversations);
    }

    if (Array.isArray(data.chat_messages) && data.chat_messages.length > 0 && !state.chatBusy) {
      state.chatMessages = data.chat_messages.map(function (m, idx) {
        return {
          id: String(m.id != null ? m.id : 'hist-' + idx),
          role: m.role || 'assistant',
          text: m.content != null ? m.content : (m.text || ''),
          engine: m.engine || '',
          ts: m.ts || new Date().toISOString(),
          actions: Array.isArray(m.actions) ? m.actions : [],
          attachments: Array.isArray(m.attachments) ? m.attachments : []
        };
      });
      renderChatStream();
    }

    renderAll();
  }

  async function loadSnapshot(silent) {
    if (snapshotInFlight) return;
    snapshotInFlight = true;
    if (!silent && state.snapshotStatus !== 'ready') {
      state.snapshotStatus = 'loading';
      renderAll();
    }
    try {
      const data = await apiFetch('/api/snapshot', { method: 'GET' });
      applySnapshot(data);
    } catch (err) {
      state.snapshotStatus = 'error';
      state.snapshotError = err.message || '无法加载总控台快照';
      renderAll();
    } finally {
      snapshotInFlight = false;
      if (snapshotPendingAfterFlight) {
        snapshotPendingAfterFlight = false;
        refreshSnapshot();
      }
    }
  }

  function refreshSnapshot(immediate) {
    if (immediate) {
      if (snapshotRefreshTimer) {
        window.clearTimeout(snapshotRefreshTimer);
        snapshotRefreshTimer = null;
      }
      if (snapshotInFlight) {
        snapshotPendingAfterFlight = true;
        return;
      }
      loadSnapshot(true);
      return;
    }
    if (snapshotRefreshTimer) window.clearTimeout(snapshotRefreshTimer);
    snapshotRefreshTimer = window.setTimeout(function () {
      snapshotRefreshTimer = null;
      if (snapshotInFlight) {
        snapshotPendingAfterFlight = true;
        return;
      }
      loadSnapshot(true);
    }, SSE_COALESCE_MS);
  }

  function scheduleSnapshotRefresh() {
    refreshSnapshot(false);
  }

  function scheduleEventStreamRender() {
    if (sseRenderTimer) return;
    sseRenderTimer = window.setTimeout(function () {
      sseRenderTimer = null;
      safeRender('实时事件流', 'global-event-stream', renderGlobalEventStream);
    }, SSE_COALESCE_MS);
  }

  function scheduleDrawerEventsRender() {
    if (sseDrawerRenderTimer) return;
    sseDrawerRenderTimer = window.setTimeout(function () {
      sseDrawerRenderTimer = null;
      safeRender('任务过程流', 'drawer-events', renderDrawerEvents);
    }, SSE_COALESCE_MS);
  }

  function mergeEvents(list) {
    const seen = new Set(state.events.map(function (e) { return e.id; }).filter(Boolean));
    const added = [];
    list.forEach(function (ev) {
      if (!ev) return;
      if (ev.id && seen.has(ev.id)) return;
      if (ev.id) seen.add(ev.id);
      added.push(ev);
    });
    if (added.length === 0) return;
    state.events = added.concat(state.events).slice(0, 200);
  }

  function pushLiveEvent(fact) {
    if (!fact || typeof fact !== 'object') return;
    const item = {
      id: fact.id || 'ev-' + Date.now() + '-' + Math.random().toString(16).slice(2, 6),
      ts: fact.ts || new Date().toISOString(),
      type: fact.type || 'fact',
      task_id: fact.task_id || '',
      actor: fact.actor || 'system',
      title: fact.title || fact.type || '事件',
      detail: fact.detail || '',
      level: fact.level || 'info'
    };

    const exists = state.events.some(function (e) { return e.id === item.id; });
    if (!exists) {
      state.events = [item].concat(state.events).slice(0, 200);
      scheduleEventStreamRender();
    }

    if (state.drawerTaskId && item.task_id === state.drawerTaskId) {
      const dup = state.drawerEvents.some(function (e) { return e.id === item.id; });
      if (!dup) {
        state.drawerEvents = [item].concat(state.drawerEvents);
        scheduleDrawerEventsRender();
      }
    }

    const isReplayWindow = sseConnectedAt > 0 && Date.now() - sseConnectedAt < 1500;
    const t = String(item.type).toLowerCase();
    if (!isReplayWindow && (t.includes('task') || t.includes('pool') || t.includes('proactive') || t.includes('brain'))) {
      refreshSnapshot();
    }
  }

  // ---------- SSE Connection ----------

  function connectSSE() {
    if (eventSource) {
      try { eventSource.close(); } catch (_) {}
    }
    sseConnectedAt = Date.now();
    state.sseStatus = 'connecting';
    renderSSEStatus();

    try {
      eventSource = new EventSource('/api/events/stream');
      eventSource.onopen = function () {
        sseConnectedAt = Date.now();
        state.sseStatus = 'online';
        renderSSEStatus();
      };
      eventSource.addEventListener('fact', function (evt) {
        state.sseStatus = 'online';
        renderSSEStatus();
        try {
          const parsed = JSON.parse(evt.data);
          pushLiveEvent(parsed);
        } catch (_) {}
      });
      eventSource.onmessage = function (evt) {
        state.sseStatus = 'online';
        renderSSEStatus();
        try {
          const parsed = JSON.parse(evt.data);
          pushLiveEvent(parsed);
        } catch (_) {}
      };
      eventSource.onerror = function () {
        state.sseStatus = eventSource.readyState === EventSource.CLOSED ? 'offline' : 'connecting';
        renderSSEStatus();
      };
    } catch (_) {
      state.sseStatus = 'offline';
      renderSSEStatus();
    }
  }

  // ---------- Memory & Conversations ----------

  function hydrateMemoryPayload(data) {
    state.memoryStatus = 'ready';
    state.memoryError = '';
    state.memoryData = {
      soul: data.soul || data.agent || null,
      workMemories: Array.isArray(data.work_memories)
        ? data.work_memories
        : Array.isArray(data.memories)
          ? data.memories
          : [],
      handoffs: Array.isArray(data.handoffs) ? data.handoffs : []
    };
    const assistantName = getAssistantName();
    if (
      state.chatMessages.length === 1 &&
      state.chatMessages[0].id === 'welcome-1'
    ) {
      state.chatMessages[0].text =
        '你好，我是 ' +
        assistantName +
        '。已同步共享灵魂库，随时可以汇报进展、扫描待拍板事项、派发任务或保存跨会话交接。';
      renderChatStream();
    }
  }

  async function loadMemory() {
    if (state.memoryStatus !== 'ready') {
      state.memoryStatus = 'loading';
      renderMemoryView();
    }
    try {
      const data = await apiFetch('/api/memory', { method: 'GET' });
      hydrateMemoryPayload(data);
    } catch (err) {
      state.memoryStatus = 'error';
      state.memoryError = err.message || '记忆库读取失败';
    }
    renderHeaderBrainAndAssistant();
    renderMemoryView();
  }

  function hydrateConversationsPayload(data) {
    if (!data) return;
    const items = Array.isArray(data)
      ? data
      : Array.isArray(data.items)
        ? data.items
        : Array.isArray(data.conversations)
          ? data.conversations
          : [];
    const online =
      typeof data.online === 'boolean'
        ? data.online
        : typeof data.available === 'boolean'
          ? data.available
          : items.length > 0;
    state.conversationsStatus = 'ready';
    state.conversationsData = {
      online: online,
      statusText: data.status || (online ? 'Antigravity 在线' : '独立离线运行'),
      items: items
    };
  }

  async function loadConversations() {
    state.conversationsStatus = 'loading';
    renderConversations();
    try {
      const data = await apiFetch('/api/conversations', { method: 'GET' });
      hydrateConversationsPayload(data);
    } catch (err) {
      state.conversationsStatus = 'error';
      state.conversationsData = {
        online: false,
        statusText: '无法连接 (' + err.message + ')',
        items: []
      };
    }
    renderConversations();
  }

  // ---------- Rendering & Isolation ----------

  function safeRender(label, containerId, fn) {
    const container = containerId ? document.getElementById(containerId) : null;
    if (container) {
      const prevFallback = container.querySelector(':scope > .safe-render-fallback');
      if (prevFallback) prevFallback.remove();
      Array.prototype.forEach.call(container.children, function (child) {
        if (child.getAttribute('data-safe-render-hidden') === '1') {
          child.style.display = child.getAttribute('data-prev-display') || '';
          child.removeAttribute('data-safe-render-hidden');
          child.removeAttribute('data-prev-display');
        }
      });
    }
    try {
      return fn();
    } catch (err) {
      console.warn('[AgentCockpit][safeRender] ' + (label || '模块') + ' 渲染异常，已自动隔离:', err);
      if (container) {
        Array.prototype.forEach.call(container.children, function (child) {
          if (!child.classList.contains('safe-render-fallback')) {
            child.setAttribute('data-prev-display', child.style.display || '');
            child.setAttribute('data-safe-render-hidden', '1');
            child.style.display = 'none';
          }
        });
        const box = document.createElement('div');
        box.className = 'safe-render-fallback';
        box.setAttribute('role', 'status');
        box.textContent = label ? label + '：该区域渲染异常，已自动隔离' : '该区域渲染异常，已自动隔离';
        container.appendChild(box);
      }
      return undefined;
    }
  }

  function renderAll() {
    safeRender('实时流状态', 'sse-status', renderSSEStatus);
    safeRender('顶栏与助理标识', null, renderHeaderBrainAndAssistant);
    safeRender('全局告警栏', 'global-error-banner', renderGlobalError);
    safeRender('侧栏导航计数', 'rail-fleet-summary', renderNavCountsAndHealth);
    safeRender('总览与待拍板', 'view-overview', renderOverviewView);
    safeRender('任务工作流', 'view-tasks', renderTasksView);
    safeRender('算力与渠道调度', 'view-fleet', renderFleetView);
    safeRender('灵魂与交接记忆', 'view-memory', renderMemoryView);
    safeRender('执行手选项', 'create-hand', populateCreateHandSelect);
    if (state.drawerTaskId) {
      safeRender('任务详情抽屉', 'drawer-body', renderTaskDrawerHeaderAndBody);
    }
  }

  function renderSSEStatus() {
    const el = document.getElementById('sse-status');
    if (!el) return;
    const dot = el.querySelector('.status-dot');
    const txt = el.querySelector('.status-text');
    if (!dot || !txt) return;

    dot.className = 'status-dot';
    let label = '重连中';
    if (state.sseStatus === 'online') {
      dot.classList.add('is-online');
      label = '实时流已连接';
    } else if (state.sseStatus === 'offline') {
      dot.classList.add('is-offline');
      label = '连接断开';
    } else {
      dot.classList.add('is-connecting');
      label = '重连中';
    }
    txt.textContent = label;
    el.setAttribute('title', label);
  }

  function renderHeaderBrainAndAssistant() {
    const pillText = document.querySelector('#primary-brain-pill .brain-indicator-text');
    if (pillText) {
      pillText.textContent = '主脑: ' + state.pools.primaryBrainLabel;
    }
    const assistantName = getAssistantName();
    const assistantRole = getAssistantRole();
    const nameTitle = document.getElementById('assistant-name-title');
    if (nameTitle) {
      nameTitle.textContent = assistantName;
    }
    const roleBadge = document.getElementById('assistant-role-badge');
    if (roleBadge) {
      roleBadge.textContent = assistantRole;
    }
    const subtitle = document.getElementById('assistant-brain-subtitle');
    if (subtitle) {
      subtitle.textContent = '共享灵魂库 · 当前算力: ' + state.pools.primaryBrainLabel;
    }
    const drawerBtn = document.getElementById('btn-assistant-drawer');
    if (drawerBtn) {
      drawerBtn.setAttribute('title', assistantName);
      drawerBtn.setAttribute('aria-label', '打开 ' + assistantName + ' 对话');
    }
    const drawerLabel = document.getElementById('btn-assistant-drawer-label');
    if (drawerLabel) {
      drawerLabel.textContent = assistantName;
    }
    const chatInput = document.getElementById('chat-input');
    if (chatInput) {
      chatInput.setAttribute('placeholder', '向 ' + assistantName + ' 下达指令或提问…（Enter 发送，Shift+Enter 换行）');
      chatInput.setAttribute('aria-label', '给 ' + assistantName + ' 发送消息');
    }
  }

  function renderGlobalError() {
    const banner = document.getElementById('global-error-banner');
    if (!banner) return;
    if (state.snapshotStatus === 'error') {
      banner.hidden = false;
      banner.innerHTML =
        '<span>总控台数据加载失败：' +
        escapeHtml(state.snapshotError) +
        '</span><button type="button" class="btn btn-secondary btn-xs" id="btn-retry-snapshot">重试</button>';
      const retry = document.getElementById('btn-retry-snapshot');
      if (retry) retry.addEventListener('click', function () { loadSnapshot(false); });
    } else {
      banner.hidden = true;
      banner.innerHTML = '';
    }
  }

  function renderNavCountsAndHealth() {
    const openProactive = state.proactiveCards.filter(function (c) {
      return !c.status || c.status === 'open';
    }).length;
    const activeTasks = state.tasks.filter(function (t) {
      return t.status !== 'delivered' && t.status !== 'archived';
    }).length;

    const pBadge = document.getElementById('nav-count-proactive');
    if (pBadge) {
      pBadge.hidden = openProactive === 0;
      pBadge.textContent = String(openProactive);
    }
    const tBadge = document.getElementById('nav-count-tasks');
    if (tBadge) {
      tBadge.hidden = activeTasks === 0;
      tBadge.textContent = String(activeTasks);
    }

    function countText(arr) {
      if (!arr || arr.length === 0) return '0 / 0';
      const enabled = arr.filter(function (x) { return x.enabled; }).length;
      return enabled + ' / ' + arr.length;
    }

    const bEl = document.getElementById('rail-brains-count');
    const hEl = document.getElementById('rail-hands-count');
    const cEl = document.getElementById('rail-channels-count');
    if (bEl) bEl.textContent = countText(state.pools.brains);
    if (hEl) hEl.textContent = countText(state.pools.hands);
    if (cEl) cEl.textContent = countText(state.pools.channels);
  }

  const STAGE_COLORS = {
    queued: 'var(--stage-queued)',
    pending_approval: 'var(--stage-approval)',
    in_progress: 'var(--stage-running)',
    review: 'var(--stage-review)',
    blocked: 'var(--stage-blocked)',
    delivered: 'var(--stage-delivered)',
    archived: 'var(--stage-archived)'
  };

  function getTaskInsightsSafe(task) {
    if (C && typeof C.computeTaskInsights === 'function') {
      return C.computeTaskInsights(task, state.tasks, state.pools);
    }
    return {
      purpose: task.notes || '按标准工作流推进',
      importance: { level: 'normal', label: '常规', shortLabel: '常', risk: task.risk || 'L1', score: 1, badgeClass: 'is-normal' },
      weightPct: 0,
      progressPct: task.status === 'delivered' ? 100 : 40,
      factors: task.status === 'blocked' ? [{ code: 'blocked', label: '状态阻塞', severity: 'error' }] : [],
      etaText: STATUS_LABELS[task.status] || '推进中'
    };
  }

  function renderInsightFactorsHtml(factors, maxItems) {
    const list = Array.isArray(factors) ? factors : [];
    if (list.length === 0) {
      return '<span class="factor-chip is-clear">无阻塞</span>';
    }
    return list
      .slice(0, maxItems || 2)
      .map(function (f) {
        return '<span class="factor-chip is-' + escapeHtml(f.severity || 'warning') + '">' + escapeHtml(f.label) + '</span>';
      })
      .join('');
  }

  function buildStageCounts(tasks) {
    const counts = {
      queued: 0,
      pending_approval: 0,
      in_progress: 0,
      review: 0,
      blocked: 0,
      delivered: 0
    };
    (tasks || []).forEach(function (t) {
      if (Object.prototype.hasOwnProperty.call(counts, t.status)) {
        counts[t.status] += 1;
      }
    });
    return counts;
  }

  function buildHandLoadBars(tasks, pools, opts) {
    const activeOnly = Boolean(opts && opts.activeOnly);
    const includeUnusedHands = Boolean(opts && opts.includeUnusedHands);
    const poolHands = Array.isArray(pools && pools.hands) ? pools.hands : [];
    const handMap = {};

    poolHands.forEach(function (h) {
      if (!h || !h.id) return;
      handMap[h.id] = {
        id: h.id,
        label: h.label || h.id,
        enabled: h.enabled !== false,
        count: 0,
        blocked: 0
      };
    });

    const filtered = (tasks || []).filter(function (t) {
      if (t.status === 'archived') return false;
      if (activeOnly && t.status === 'delivered') return false;
      return true;
    });

    filtered.forEach(function (t) {
      const hid = t.hand || 'scripts';
      if (!handMap[hid]) {
        handMap[hid] = { id: hid, label: hid, enabled: true, count: 0, blocked: 0 };
      }
      handMap[hid].count += 1;
      if (t.status === 'blocked') handMap[hid].blocked += 1;
    });

    const total = filtered.length;
    const rows = Object.keys(handMap)
      .map(function (k) { return handMap[k]; })
      .filter(function (item) { return includeUnusedHands ? (item.count > 0 || item.enabled) : item.count > 0; })
      .sort(function (a, b) {
        if (b.count !== a.count) return b.count - a.count;
        return Number(b.enabled) - Number(a.enabled);
      });

    return rows.map(function (item) {
      const pct = total > 0 ? Math.round((item.count / total) * 100) : 0;
      let color = 'var(--accent-primary)';
      let badge = '';
      if (!item.enabled && item.count > 0) {
        color = 'var(--stage-blocked)';
        badge = '已停用告警';
      } else if (!item.enabled) {
        color = 'var(--text-muted)';
        badge = '已停用';
      } else if (item.blocked > 0) {
        color = 'var(--stage-queued)';
        badge = '含阻塞 ' + item.blocked;
      }
      return {
        label: item.label,
        value: item.count,
        max: Math.max(total, 1),
        pct: pct,
        displayValue: item.count + ' 项 · ' + pct + '%',
        color: color,
        badge: badge
      };
    });
  }

  function renderOverviewCharts() {
    const donutEl = document.getElementById('viz-overview-donut');
    const progressEl = document.getElementById('viz-overview-progress');
    const handsEl = document.getElementById('viz-overview-hands');
    if (!C) return;

    if (state.snapshotStatus === 'loading') {
      const skel = '<div class="skeleton-line" style="width:72%"></div><div class="skeleton-line" style="width:52%;margin-top:8px;"></div>';
      if (donutEl) donutEl.innerHTML = skel;
      if (progressEl) progressEl.innerHTML = skel;
      if (handsEl) handsEl.innerHTML = skel;
      return;
    }

    const nonArchived = state.tasks.filter(function (t) { return t.status !== 'archived'; });
    const stageCounts = buildStageCounts(nonArchived);
    const donutItems = KANBAN_COLUMNS.map(function (st) {
      return {
        key: st,
        label: STATUS_LABELS[st] || st,
        value: stageCounts[st] || 0,
        color: STAGE_COLORS[st] || 'var(--accent-primary)'
      };
    });

    if (donutEl) {
      donutEl.innerHTML = C.renderDonutChart(donutItems, {
        centerValue: nonArchived.length,
        centerLabel: '总任务',
        size: 118
      });
    }

    if (progressEl) {
      progressEl.innerHTML = C.renderTaskProgressTable(state.tasks, state.pools);
    }

    if (handsEl) {
      const handBars = buildHandLoadBars(state.tasks, state.pools, { activeOnly: true, includeUnusedHands: false });
      const fallbackBars = handBars.length > 0
        ? handBars
        : buildHandLoadBars(state.tasks, state.pools, { activeOnly: false, includeUnusedHands: false });
      handsEl.innerHTML = C.renderHorizontalBars(fallbackBars, {
        emptyText: '暂无已指派任务的执行手',
        maxItems: 6
      });
    }
  }

  function renderOverviewView() {
    safeRender('总览态势可视化', 'overview-viz-section', renderOverviewCharts);

    safeRender('主动待拍板', 'proactive-list', function () {
      const proactiveEl = document.getElementById('proactive-list');
      const countEl = document.getElementById('proactive-open-count');
      const openCards = state.proactiveCards.filter(function (c) {
        return !c.status || c.status === 'open';
      });
      if (countEl) countEl.textContent = String(openCards.length);

      if (proactiveEl) {
        if (state.snapshotStatus === 'loading') {
          proactiveEl.innerHTML =
            '<div class="proactive-card"><div class="skeleton-line"></div><div class="skeleton-line"></div></div>';
        } else if (openCards.length === 0) {
          proactiveEl.innerHTML =
            '<div class="panel-box empty-state">' +
            '<p>当前无需拍板项</p>' +
            '<button type="button" class="btn btn-secondary btn-sm" id="btn-empty-scan">立即主动巡检</button>' +
            '</div>';
          const emptyBtn = document.getElementById('btn-empty-scan');
          if (emptyBtn) {
            emptyBtn.addEventListener('click', function () { triggerProactiveScan(emptyBtn); });
          }
        } else {
          proactiveEl.innerHTML = openCards
            .map(function (card) {
              const id = escapeHtml(card.id);
              const source = escapeHtml(card.source || '巡检雷达');
              const priority = escapeHtml(card.priority || card.level || 'P2');
              const pCls = priorityBadgeClass(card.priority || card.level);
              const summary = escapeHtml(card.summary || card.title || '待决策事项');
              const rec = escapeHtml(card.recommended_action || card.recommendation || card.detail || '');
              return (
                '<article class="proactive-card" data-card-id="' + id + '">' +
                '<div class="proactive-meta">' +
                '<span class="proactive-source">' + source + '</span>' +
                '<span class="status-badge ' + pCls + '">' + priority + '</span>' +
                '</div>' +
                '<p class="proactive-summary">' + summary + '</p>' +
                (rec ? '<p class="proactive-rec">建议动作：' + rec + '</p>' : '') +
                '<div class="proactive-actions">' +
                '<button type="button" class="btn btn-secondary btn-xs" data-proactive-action="approve" data-card-id="' + id + '">批准 / 派发</button>' +
                '<button type="button" class="btn btn-secondary btn-xs" data-proactive-action="spawn" data-card-id="' + id + '">自动开新对话</button>' +
                '<button type="button" class="btn btn-quiet btn-xs" data-proactive-ask="' + id + '">' +
                escapeHtml(getAssistantName() === '总助理' ? '在右侧问助理' : '在右侧问 ' + getAssistantName()) +
                '</button>' +
                '<button type="button" class="btn btn-danger-quiet btn-xs" data-proactive-action="dismiss" data-card-id="' + id + '">忽略</button>' +
                '</div>' +
                '</article>'
              );
            })
            .join('');
        }
      }
    });

    safeRender('活跃与需关注任务', 'overview-tasks-list', function () {
      // Active / attention tasks (excluding delivered and archived)
      const ovTasksEl = document.getElementById('overview-tasks-list');
      const ovCountEl = document.getElementById('overview-tasks-count');
      const attentionTasks = state.tasks.filter(function (t) {
        return t.status !== 'delivered' && t.status !== 'archived';
      });
      if (ovCountEl) ovCountEl.textContent = String(attentionTasks.length);

      if (ovTasksEl) {
        if (state.snapshotStatus === 'loading') {
          ovTasksEl.innerHTML = '<div class="list-row"><div class="skeleton-line" style="width:70%"></div></div>';
        } else if (attentionTasks.length === 0) {
          ovTasksEl.innerHTML = '<div class="empty-state"><p>暂无活跃任务</p></div>';
        } else {
          ovTasksEl.innerHTML = attentionTasks
            .slice(0, 12)
            .map(function (t) {
              const ins = getTaskInsightsSafe(t);
              const barColor = t.status === 'blocked'
                ? 'var(--stage-blocked)'
                : t.status === 'review'
                  ? 'var(--stage-review)'
                  : t.status === 'pending_approval'
                    ? 'var(--stage-approval)'
                    : 'var(--stage-running)';
              return (
                '<button type="button" class="list-row list-row-btn" data-open-task="' + escapeHtml(t.id) + '">' +
                '<div class="row-main">' +
                '<div class="row-title-line">' +
                '<span class="row-title">' + escapeHtml(t.title) + '</span>' +
                '<span class="importance-chip ' + escapeHtml(ins.importance.badgeClass) + '">' + escapeHtml(ins.importance.shortLabel) + '·' + escapeHtml(ins.importance.risk) + '</span>' +
                '<span class="weight-chip tabular">占 ' + ins.weightPct + '%</span>' +
                '</div>' +
                '<div class="task-card-purpose">' + escapeHtml(ins.purpose) + '</div>' +
                '<div class="task-card-progress">' +
                '<div class="task-progress-track"><div class="task-progress-fill" style="width:' + Math.max(ins.progressPct, 4) + '%;background:' + barColor + ';"></div></div>' +
                '<span class="task-progress-pct tabular">' + ins.progressPct + '%</span>' +
                '<span class="task-card-eta">' + escapeHtml(ins.etaText) + '</span>' +
                '</div>' +
                '<div class="row-sub">' +
                '<span class="mono-id">' + escapeHtml(t.id) + '</span>' +
                '<span>执行手: ' + escapeHtml(t.hand) + '</span>' +
                renderWorkflowStepper(t, { compact: true }) +
                renderInsightFactorsHtml(ins.factors, 2) +
                '</div>' +
                '</div>' +
                '<div class="row-right">' +
                '<div class="btn-group">' +
                '<span class="status-badge ' + statusBadgeClass(t.status) + '">' + escapeHtml(STATUS_LABELS[t.status] || t.status) + '</span>' +
                '</div>' +
                '</div>' +
                '</button>'
              );
            })
            .join('');
        }
      }
    });

    safeRender('全局实时事件流', 'global-event-stream', renderGlobalEventStream);
  }

  function renderGlobalEventStream() {
    const streamEl = document.getElementById('global-event-stream');
    const countEl = document.getElementById('overview-events-count');
    if (countEl) countEl.textContent = String(state.events.length);
    if (!streamEl) return;

    if (state.events.length === 0) {
      streamEl.innerHTML = '<div class="empty-state"><p>等待实时事件流…</p></div>';
      return;
    }

    streamEl.innerHTML = state.events
      .slice(0, 60)
      .map(function (ev) {
        return (
          '<div class="event-item">' +
          '<div class="event-top">' +
          '<div class="btn-group">' +
          '<span class="event-actor">' + escapeHtml(ev.actor || 'system') + '</span>' +
          (ev.task_id ? '<span class="mono-id">' + escapeHtml(ev.task_id) + '</span>' : '') +
          '<span class="status-badge ' + levelBadgeClass(ev.level) + '">' + escapeHtml(ev.type || 'fact') + '</span>' +
          '</div>' +
          '<span class="event-time">' + escapeHtml(formatTime(ev.ts)) + '</span>' +
          '</div>' +
          '<div class="event-title">' + escapeHtml(ev.title) + '</div>' +
          (ev.detail ? '<div class="event-detail">' + escapeHtml(ev.detail) + '</div>' : '') +
          '</div>'
        );
      })
      .join('');
  }

  function setTaskStatusFilter(status) {
    state.taskFilter = status || 'all';
    document.querySelectorAll('#task-status-filters .filter-pill').forEach(function (p) {
      p.classList.toggle('is-active', p.getAttribute('data-status') === state.taskFilter);
    });
    renderTasksView();
  }

  function renderTasksPipelineViz() {
    const pipelineEl = document.getElementById('tasks-pipeline-viz');
    if (pipelineEl && C && typeof C.renderPipelineBar === 'function') {
      const nonArchivedTasks = state.tasks.filter(function (t) { return t.status !== 'archived'; });
      const stageCounts = buildStageCounts(nonArchivedTasks);
      pipelineEl.innerHTML = C.renderPipelineBar({
        counts: stageCounts,
        activeFilter: state.taskFilter
      });
    }
  }

  function renderTasks() {
    const container = document.getElementById('tasks-container');
    const countBadge = document.getElementById('tasks-count');
    if (!container) return;

    const query = state.taskSearch.trim().toLowerCase();
    const filtered = state.tasks.filter(function (t) {
      if (!state.showArchived && t.status === 'archived') return false;
      if (state.taskFilter !== 'all' && t.status !== state.taskFilter) return false;
      if (query) {
        const hay = (t.id + ' ' + t.title + ' ' + t.hand + ' ' + t.notes + ' ' + t.purpose).toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });

    if (countBadge) countBadge.textContent = String(filtered.length);

    if (state.snapshotStatus === 'loading') {
      container.innerHTML = '<div class="panel-box panel-pad"><div class="skeleton-line"></div></div>';
      return;
    }

    if (state.taskViewMode === 'list') {
      if (filtered.length === 0) {
        container.innerHTML = '<div class="panel-box empty-state"><p>没有符合筛选条件的任务</p></div>';
        return;
      }
      container.innerHTML =
        '<div class="panel-box">' +
        filtered
          .map(function (t) {
            const doneCount = t.checklist.filter(function (c) { return c.done; }).length;
            const checkMeta = t.checklist.length > 0 ? '清单 ' + doneCount + '/' + t.checklist.length : '';
            const ins = getTaskInsightsSafe(t);
            const barColor = STAGE_COLORS[t.status] || 'var(--stage-running)';
            return (
              '<button type="button" class="list-row list-row-btn' + (t.status === 'archived' ? ' is-archived' : '') + '" data-open-task="' + escapeHtml(t.id) + '">' +
              '<div class="row-main">' +
              '<div class="row-title-line">' +
              '<span class="row-title">' + escapeHtml(t.title) + '</span>' +
              '<span class="importance-chip ' + escapeHtml(ins.importance.badgeClass) + '">' + escapeHtml(ins.importance.shortLabel) + '·' + escapeHtml(ins.importance.risk) + '</span>' +
              (ins.weightPct > 0 ? '<span class="weight-chip tabular">占 ' + ins.weightPct + '%</span>' : '') +
              '</div>' +
              '<div class="task-card-purpose">' + escapeHtml(ins.purpose) + '</div>' +
              '<div class="task-card-progress">' +
              '<div class="task-progress-track"><div class="task-progress-fill" style="width:' + Math.max(ins.progressPct, 4) + '%;background:' + barColor + ';"></div></div>' +
              '<span class="task-progress-pct tabular">' + ins.progressPct + '%</span>' +
              '<span class="task-card-eta">' + escapeHtml(ins.etaText) + '</span>' +
              '</div>' +
              '<div class="row-sub">' +
              '<span class="mono-id">' + escapeHtml(t.id) + '</span>' +
              '<span>执行手: ' + escapeHtml(t.hand) + '</span>' +
              (checkMeta ? '<span class="tabular">' + escapeHtml(checkMeta) + '</span>' : '') +
              (t.conversation_id ? '<span class="mono-id">对话: ' + escapeHtml(t.conversation_id.slice(0, 8)) + '</span>' : '') +
              renderWorkflowStepper(t, { compact: true }) +
              renderInsightFactorsHtml(ins.factors, 2) +
              '</div>' +
              '</div>' +
              '<div class="row-right">' +
              '<div class="btn-group">' +
              '<span class="status-badge ' + statusBadgeClass(t.status) + '">' + escapeHtml(STATUS_LABELS[t.status] || t.status) + '</span>' +
              '</div>' +
              '</div>' +
              '</button>'
            );
          })
          .join('') +
        '</div>';
      return;
    }

    // Kanban / Workflow Board
    let cols = state.taskFilter === 'all' ? KANBAN_COLUMNS.slice() : [state.taskFilter];
    if (state.taskFilter === 'all' && state.showArchived) {
      cols.push('archived');
    }

    container.innerHTML =
      '<div class="kanban-board">' +
      cols
        .map(function (colStatus) {
          const items = filtered.filter(function (t) { return t.status === colStatus; });
          const isEmptyCol = items.length === 0;
          return (
            '<div class="kanban-col' + (isEmptyCol ? ' is-empty' : '') + '" data-col-status="' + escapeHtml(colStatus) + '">' +
            '<div class="kanban-col-head">' +
            '<span class="kanban-col-title">' +
            '<span class="stage-dot is-' + escapeHtml(colStatus) + '" aria-hidden="true"></span>' +
            '<span>' + escapeHtml(STATUS_LABELS[colStatus] || colStatus) + '</span>' +
            '</span>' +
            '<span class="count-pill tabular">' + items.length + '</span>' +
            '</div>' +
            '<div class="kanban-cards">' +
            (isEmptyCol
              ? '<div class="kanban-empty">暂无任务</div>'
              : items
                  .map(function (t) {
                    const doneCount = t.checklist.filter(function (c) { return c.done; }).length;
                    const ins = getTaskInsightsSafe(t);
                    const barColor = STAGE_COLORS[t.status] || 'var(--stage-running)';
                    return (
                      '<button type="button" class="task-card' + (t.status === 'archived' ? ' is-archived' : '') + (t.status === 'blocked' ? ' is-blocked' : '') + '" data-open-task="' + escapeHtml(t.id) + '">' +
                      '<div class="task-card-top">' +
                      '<span class="mono-id">' + escapeHtml(t.id) + '</span>' +
                      '<div class="task-card-badges">' +
                      '<span class="importance-chip ' + escapeHtml(ins.importance.badgeClass) + '">' + escapeHtml(ins.importance.shortLabel) + '·' + escapeHtml(ins.importance.risk) + '</span>' +
                      (ins.weightPct > 0 ? '<span class="weight-chip tabular">占' + ins.weightPct + '%</span>' : '') +
                      '</div>' +
                      '</div>' +
                      '<div class="task-card-title">' + escapeHtml(t.title) + '</div>' +
                      '<div class="task-card-purpose" title="' + escapeHtml(ins.purpose) + '">' + escapeHtml(ins.purpose) + '</div>' +
                      '<div class="task-card-progress">' +
                      '<div class="task-progress-track"><div class="task-progress-fill" style="width:' + Math.max(ins.progressPct, 4) + '%;background:' + barColor + ';"></div></div>' +
                      '<span class="task-progress-pct tabular">' + ins.progressPct + '%</span>' +
                      '</div>' +
                      '<div class="task-card-meta-row">' +
                      '<span class="task-card-eta">' + escapeHtml(ins.etaText) + '</span>' +
                      (t.checklist.length > 0
                        ? '<span class="tabular task-card-check">清单 ' + doneCount + '/' + t.checklist.length + '</span>'
                        : '') +
                      '</div>' +
                      '<div class="task-card-foot">' +
                      '<span class="task-card-hand">' + escapeHtml(t.hand) + '</span>' +
                      '<div class="task-card-factors">' + renderInsightFactorsHtml(ins.factors, 2) + '</div>' +
                      '</div>' +
                      '</button>'
                    );
                  })
                  .join('')) +
            '</div>' +
            '</div>'
          );
        })
        .join('') +
      '</div>';
  }

  function renderTasksView() {
    safeRender('任务流转条', 'tasks-pipeline-viz', renderTasksPipelineViz);
    safeRender('任务看板与列表', 'tasks-container', renderTasks);
  }

  function renderFleetCharts() {
    const poolsEl = document.getElementById('viz-fleet-pools');
    const loadEl = document.getElementById('viz-fleet-load');
    if (!C) return;

    const brains = state.pools.brains || [];
    const hands = state.pools.hands || [];
    const channels = state.pools.channels || [];

    const bEnabled = brains.filter(function (x) { return x.enabled; }).length;
    const hEnabled = hands.filter(function (x) { return x.enabled; }).length;
    const cEnabled = channels.filter(function (x) { return x.enabled; }).length;
    const totalAll = brains.length + hands.length + channels.length;
    const enabledAll = bEnabled + hEnabled + cEnabled;
    const disabledAll = Math.max(0, totalAll - enabledAll);

    if (poolsEl) {
      poolsEl.innerHTML = C.renderDonutChart(
        [
          { label: '主脑启用', value: bEnabled, color: 'var(--stage-running)' },
          { label: '执行手启用', value: hEnabled, color: 'var(--stage-delivered)' },
          { label: '渠道启用', value: cEnabled, color: 'var(--stage-approval)' },
          { label: '已停用/待命', value: disabledAll, color: 'var(--stage-archived)' }
        ],
        {
          centerValue: enabledAll + '/' + totalAll,
          centerLabel: '已启用',
          size: 118
        }
      );
    }

    if (loadEl) {
      const bars = buildHandLoadBars(state.tasks, state.pools, { activeOnly: true, includeUnusedHands: false });
      loadEl.innerHTML = C.renderHorizontalBars(bars, {
        emptyText: '当前无进行中任务（未启用或 0 任务备用手已自动隐藏）',
        maxItems: 7
      });
    }
  }

  function renderFleetView() {
    safeRender('核心资源启用与负载图表', 'fleet-viz-section', renderFleetCharts);

    const modeSelect = document.getElementById('brain-mode-select');
    if (modeSelect && state.pools.brainMode) {
      modeSelect.value = state.pools.brainMode;
    }

    safeRender('决策主脑列表', 'brains-grid', function () {
      const brainsGrid = document.getElementById('brains-grid');
      const activeBrainsCount = state.pools.brains.filter(function (x) { return x.enabled; }).length;
      if (brainsGrid) {
        if (state.pools.brains.length === 0) {
          brainsGrid.innerHTML = '<div class="empty-state"><p>暂无主脑配置数据</p></div>';
        } else {
          brainsGrid.innerHTML = state.pools.brains
            .map(function (b) {
              const id = escapeHtml(b.id);
              const labelSafe = escapeHtml(b.label);
              const descText = b.description || b.role || '';
              const isPrimary = Boolean(b.primary);
              const isSoleActive = Boolean(b.enabled && activeBrainsCount <= 1);
              const removeTitle = isSoleActive
                ? '至少保留 1 个开启的主脑，请先启用其他主脑后再移除'
                : '从当前调度列表中移除';
              return (
                '<div class="fleet-row">' +
                '<div class="fleet-row-left">' +
                '<span class="fleet-dot' + (b.enabled ? ' is-active' : '') + '" aria-hidden="true"></span>' +
                '<div class="fleet-meta">' +
                '<div class="fleet-title-line">' +
                '<span class="fleet-name">' + labelSafe + '</span>' +
                '<span class="mono-id">' + id + '</span>' +
                (isPrimary ? '<span class="status-badge is-info">当前主脑</span>' : '') +
                '</div>' +
                (descText ? '<p class="fleet-desc">' + escapeHtml(descText) + '</p>' : '') +
                '</div>' +
                '</div>' +
                '<div class="fleet-row-right">' +
                (!isPrimary
                  ? '<button type="button" class="btn btn-secondary btn-xs" data-set-primary="' + id + '">设为主脑</button>'
                  : '') +
                '<button type="button" class="btn ' + (b.enabled ? 'btn-ghost' : 'btn-secondary') + ' btn-xs" data-pool-toggle="brains" data-pool-id="' + id + '" data-enabled="' + (b.enabled ? '1' : '0') + '">' +
                (b.enabled ? '停用' : '启用') +
                '</button>' +
                '<button type="button" class="btn btn-quiet btn-xs btn-remove-member" data-pool-remove="brains" data-pool-id="' + id + '" data-pool-label="' + labelSafe + '"' +
                (isSoleActive ? ' disabled' : '') +
                ' title="' + escapeHtml(removeTitle) + '">' +
                '移除' +
                '</button>' +
                '</div>' +
                '</div>'
              );
            })
            .join('');
        }
      }
    });

    function renderTogglePool(containerId, poolName, items) {
      const el = document.getElementById(containerId);
      if (!el) return;
      if (items.length === 0) {
        el.innerHTML = '<div class="empty-state"><p>暂无配置项</p></div>';
        return;
      }
      el.innerHTML = items
        .map(function (item) {
          const id = escapeHtml(item.id);
          const labelSafe = escapeHtml(item.label);
          const descText = item.description || item.role || '';
          const isClaudeAuto = item.id === 'claude_auto';
          const isLocked = Boolean(item.locked);
          const removeTitle = isLocked ? '该成员受保护锁定，无法移除' : '从当前调度列表中移除';
          return (
            '<div class="fleet-row">' +
            '<div class="fleet-row-left">' +
            '<span class="fleet-dot' + (item.enabled ? ' is-active' : '') + '" aria-hidden="true"></span>' +
            '<div class="fleet-meta">' +
            '<div class="fleet-title-line">' +
            '<span class="fleet-name">' + labelSafe + '</span>' +
            '<span class="mono-id">' + id + '</span>' +
            (isClaudeAuto ? '<span class="status-badge is-warning">默认关闭保护</span>' : '') +
            '</div>' +
            (descText ? '<p class="fleet-desc">' + escapeHtml(descText) + '</p>' : '') +
            '</div>' +
            '</div>' +
            '<div class="fleet-row-right">' +
            '<button type="button" class="btn ' + (item.enabled ? 'btn-ghost' : 'btn-secondary') + ' btn-xs" data-pool-toggle="' + escapeHtml(poolName) + '" data-pool-id="' + id + '" data-enabled="' + (item.enabled ? '1' : '0') + '">' +
            (item.enabled ? '停用' : '启用') +
            '</button>' +
            '<button type="button" class="btn btn-quiet btn-xs btn-remove-member" data-pool-remove="' + escapeHtml(poolName) + '" data-pool-id="' + id + '" data-pool-label="' + labelSafe + '"' +
            (isLocked ? ' disabled' : '') +
            ' title="' + escapeHtml(removeTitle) + '">' +
            '移除' +
            '</button>' +
            '</div>' +
            '</div>'
          );
        })
        .join('');
    }

    safeRender('执行工具列表', 'hands-list', function () {
      renderTogglePool('hands-list', 'hands', state.pools.hands);
    });
    safeRender('通知与接入渠道列表', 'channels-list', function () {
      renderTogglePool('channels-list', 'channels', state.pools.channels);
    });
    safeRender('Antigravity 实时对话监视器', 'conversations-list', renderConversations);
  }

  function renderConversations() {
    const badge = document.getElementById('conversations-shell-badge');
    const list = document.getElementById('conversations-list');
    if (badge) {
      badge.className = 'status-badge ' + (state.conversationsData.online ? 'is-success' : 'is-warning');
      badge.textContent = state.conversationsData.statusText;
    }
    if (!list) return;

    if (state.conversationsStatus === 'loading') {
      list.innerHTML = '<div class="fleet-row"><div class="skeleton-line" style="width:60%"></div></div>';
      return;
    }
    const items = (state.conversationsData.items || []).filter(function (c) {
      const title = String((c && (c.title || c.summary)) || '').trim();
      return !/^TASK-/i.test(title);
    });
    if (items.length === 0) {
      list.innerHTML =
        '<div class="empty-state"><p>' +
        (state.conversationsData.online
          ? '当前无运行中的 Antigravity 对话'
          : '未检测到本地 Antigravity 运行时或暂无可列出的对话') +
        '</p></div>';
      return;
    }

    list.innerHTML = items
      .map(function (c) {
        const rs = String(c.runState || c.status || 'IDLE').toUpperCase();
        const isRunning = rs === 'RUNNING' || rs === 'ACTIVE';
        return (
          '<div class="fleet-row">' +
          '<div class="fleet-row-left">' +
          '<span class="fleet-dot' + (isRunning ? ' is-active' : '') + '" aria-hidden="true"></span>' +
          '<div class="fleet-meta">' +
          '<div class="fleet-title-line">' +
          '<span class="fleet-name">' + escapeHtml(c.title || c.summary || c.id || '未命名对话') + '</span>' +
          '<span class="mono-id">' + escapeHtml(c.id || '') + '</span>' +
          '</div>' +
          '<p class="fleet-desc">更新: ' + escapeHtml(formatDateTime(c.updateTime || c.updated_at)) + '</p>' +
          '</div>' +
          '</div>' +
          '<div class="fleet-row-right">' +
          '<span class="status-badge ' + (isRunning ? 'is-info' : '') + '">' + escapeHtml(rs) + '</span>' +
          '</div>' +
          '</div>'
        );
      })
      .join('');
  }

  function renderMemoryCharts() {
    const kindsEl = document.getElementById('viz-memory-kinds');
    const projectsEl = document.getElementById('viz-memory-projects');
    if (!C) return;

    const memories = state.memoryData.workMemories || [];
    const handoffs = state.memoryData.handoffs || [];

    if (state.memoryStatus === 'loading') {
      const skel = '<div class="skeleton-line" style="width:70%"></div>';
      if (kindsEl) kindsEl.innerHTML = skel;
      if (projectsEl) projectsEl.innerHTML = skel;
      return;
    }

    const palette = [
      'var(--stage-approval)',
      'var(--stage-running)',
      'var(--stage-review)',
      'var(--stage-queued)',
      'var(--stage-delivered)',
      'var(--accent-primary)'
    ];

    if (kindsEl) {
      const kindMap = {};
      memories.forEach(function (m) {
        const k = (m && (m.kind || m.category)) || '未分类';
        kindMap[k] = (kindMap[k] || 0) + 1;
      });
      const kindItems = Object.keys(kindMap)
        .sort(function (a, b) { return kindMap[b] - kindMap[a]; })
        .slice(0, 6)
        .map(function (k, idx) {
          return {
            label: k,
            value: kindMap[k],
            color: palette[idx % palette.length]
          };
        });
      kindsEl.innerHTML = C.renderDonutChart(kindItems, {
        centerValue: memories.length,
        centerLabel: '记忆条数',
        size: 118
      });
    }

    if (projectsEl) {
      const projMap = {};
      memories.forEach(function (m) {
        const p = (m && m.project) || 'global';
        if (!projMap[p]) projMap[p] = { mem: 0, handoff: 0 };
        projMap[p].mem += 1;
      });
      handoffs.forEach(function (h) {
        const p = (h && h.project) || 'global';
        if (!projMap[p]) projMap[p] = { mem: 0, handoff: 0 };
        projMap[p].handoff += 1;
      });

      const projKeys = Object.keys(projMap).sort(function (a, b) {
        return (projMap[b].mem + projMap[b].handoff) - (projMap[a].mem + projMap[a].handoff);
      });
      const totalRecords = memories.length + handoffs.length;
      const projBars = projKeys.map(function (p, idx) {
        const info = projMap[p];
        const sum = info.mem + info.handoff;
        const pct = totalRecords > 0 ? Math.round((sum / totalRecords) * 100) : 0;
        return {
          label: p,
          value: sum,
          max: Math.max(totalRecords, 1),
          pct: pct,
          displayValue: '记忆 ' + info.mem + ' · 交接 ' + info.handoff,
          color: palette[idx % palette.length]
        };
      });

      projectsEl.innerHTML = C.renderHorizontalBars(projBars, {
        emptyText: '暂无项目记忆与交接记录',
        maxItems: 6
      });
    }
  }

  function renderMemoryView() {
    safeRender('记忆与交接分布图表', 'memory-viz-section', renderMemoryCharts);

    const dbBadge = document.getElementById('memory-db-badge');
    const soulCard = document.getElementById('soul-card');
    const memoriesList = document.getElementById('work-memories-list');
    const handoffsList = document.getElementById('handoffs-list');
    const kindSelect = document.getElementById('memory-kind-filter');

    const soul = state.memoryData.soul;
    const dbConnected = Boolean(
      soul && (soul.db_connected !== false && soul.connection_status !== 'disconnected')
    );

    if (dbBadge) {
      if (state.memoryStatus === 'loading') {
        dbBadge.className = 'status-badge';
        dbBadge.textContent = '连接中';
      } else if (state.memoryStatus === 'error') {
        dbBadge.className = 'status-badge is-error';
        dbBadge.textContent = '读取失败';
      } else {
        dbBadge.className = 'status-badge ' + (dbConnected ? 'is-success' : 'is-warning');
        dbBadge.textContent = (soul && soul.connection_label) || (dbConnected ? 'relationship-memory.db 已连接' : '本地回退模式');
      }
    }

    safeRender('共享灵魂引导卡', 'soul-card', function () {
      if (soulCard) {
        if (state.memoryStatus === 'loading') {
          soulCard.innerHTML = '<div class="skeleton-line" style="width:75%"></div>';
        } else if (state.memoryStatus === 'error') {
          soulCard.innerHTML =
            '<div class="inline-alert is-error" style="margin:0;"><span>' +
            escapeHtml(state.memoryError) +
            '</span><button type="button" class="btn btn-secondary btn-xs" id="btn-retry-memory">重试</button></div>';
          const rBtn = document.getElementById('btn-retry-memory');
          if (rBtn) rBtn.addEventListener('click', loadMemory);
        } else if (!soul) {
          soulCard.innerHTML = '<p class="muted-copy">暂无灵魂引导卡数据。</p>';
        } else {
          const traits = Array.isArray(soul.style_traits) ? soul.style_traits : [];
          soulCard.innerHTML =
            '<div class="soul-grid">' +
            '<div class="soul-header">' +
            '<div class="btn-group">' +
            '<span class="soul-name">' + escapeHtml(soul.name || '总助理') + '</span>' +
            '<span class="status-badge is-info">' + escapeHtml(soul.role || 'Chief Assistant') + '</span>' +
            (soul.relationship_status
              ? '<span class="status-badge is-success">' + escapeHtml(soul.relationship_status) + '</span>'
              : '') +
            '</div>' +
            '<span class="mono-id">当前算力: ' + escapeHtml(state.pools.primaryBrainLabel) + '</span>' +
            '</div>' +
            '<p class="soul-summary">' + escapeHtml(soul.persona_summary || '') + '</p>' +
            (traits.length > 0
              ? '<div class="trait-row">' +
                traits.map(function (tr) { return '<span class="status-badge">' + escapeHtml(tr) + '</span>'; }).join('') +
                '</div>'
              : '') +
            '</div>';
        }
      }
    });

    safeRender('工作记忆列表', 'work-memories-list', function () {
      // Populate kind filter
      const memories = state.memoryData.workMemories || [];
      if (kindSelect) {
        const prev = state.memoryKind;
        const kinds = Array.from(
          new Set(memories.map(function (m) { return m.kind || m.category; }).filter(Boolean))
        );
        kindSelect.innerHTML =
          '<option value="all">全部类别</option>' +
          kinds.map(function (k) { return '<option value="' + escapeHtml(k) + '">' + escapeHtml(k) + '</option>'; }).join('');
        kindSelect.value = kinds.includes(prev) ? prev : 'all';
      }

      const mQuery = state.memorySearch.trim().toLowerCase();
      const filteredMem = memories.filter(function (m) {
        const k = m.kind || m.category || '';
        if (state.memoryKind !== 'all' && k !== state.memoryKind) return false;
        if (mQuery) {
          const txt = ((m.project || '') + ' ' + k + ' ' + (m.content || m.summary || m.title || '')).toLowerCase();
          if (!txt.includes(mQuery)) return false;
        }
        return true;
      });

      const mCount = document.getElementById('memories-count');
      if (mCount) mCount.textContent = String(filteredMem.length);
      if (memoriesList) {
        if (filteredMem.length === 0) {
          memoriesList.innerHTML = '<div class="empty-state"><p>暂无匹配的工作记忆</p></div>';
        } else {
          memoriesList.innerHTML = filteredMem
            .map(function (m) {
              const titleText = m.title || m.summary || m.content || '';
              const contentText =
                m.title && m.content && m.content !== m.title
                  ? m.content
                  : !m.title && m.summary && m.content
                    ? m.content
                    : '';
              return (
                '<div class="list-row">' +
                '<div class="row-main">' +
                '<span class="row-title">' + escapeHtml(titleText) + '</span>' +
                (contentText ? '<span class="event-detail">' + escapeHtml(contentText) + '</span>' : '') +
                '<div class="row-sub">' +
                (m.project ? '<span>项目: ' + escapeHtml(m.project) + '</span>' : '') +
                (m.kind || m.category ? '<span class="status-badge">' + escapeHtml(m.kind || m.category) + '</span>' : '') +
                '<span>' + escapeHtml(formatDateTime(m.updated_at || m.created_at || m.ts)) + '</span>' +
                '</div>' +
                '</div>' +
                '</div>'
              );
            })
            .join('');
        }
      }
    });

    safeRender('交接时间线列表', 'handoffs-list', function () {
      const handoffs = state.memoryData.handoffs || [];
      const hCount = document.getElementById('handoffs-count');
      if (hCount) hCount.textContent = String(handoffs.length);
      if (handoffsList) {
        if (handoffs.length === 0) {
          handoffsList.innerHTML = '<div class="empty-state"><p>暂无跨会话交接记录</p></div>';
        } else {
          handoffsList.innerHTML = handoffs
            .map(function (h) {
              return (
                '<div class="list-row">' +
                '<div class="row-main">' +
                '<span class="row-title">' + escapeHtml((h.project ? '[' + h.project + '] ' : '') + (h.goal || '交接快照')) + '</span>' +
                (h.next_step ? '<span class="event-detail">下一步: ' + escapeHtml(h.next_step) + '</span>' : '') +
                '<div class="row-sub">' +
                '<span>' + escapeHtml(formatDateTime(h.created_at || h.ts)) + '</span>' +
                (h.brain ? '<span>主脑: ' + escapeHtml(h.brain) + '</span>' : '') +
                '</div>' +
                '</div>' +
                '</div>'
              );
            })
            .join('');
        }
      }
    });
  }

  function populateCreateHandSelect() {
    const sel = document.getElementById('create-hand');
    if (!sel) return;
    const prev = sel.value;
    const hands = state.pools.hands;
    if (hands.length === 0) {
      sel.innerHTML = '<option value="scripts">scripts（确定性脚本）</option>';
      return;
    }
    sel.innerHTML = hands
      .map(function (h) {
        const tag = h.enabled ? '已启用' : '已停用';
        return (
          '<option value="' +
          escapeHtml(h.id) +
          '">' +
          escapeHtml(h.label + ' [' + tag + ']') +
          '</option>'
        );
      })
      .join('');
    if (prev && hands.some(function (h) { return h.id === prev; })) {
      sel.value = prev;
    } else {
      const firstEnabled = hands.find(function (h) { return h.enabled; });
      if (firstEnabled) sel.value = firstEnabled.id;
    }
  }

  // ---------- Task Detail Drawer ----------

  function openTaskDrawer(taskId) {
    const task = state.tasks.find(function (t) { return t.id === taskId; });
    if (!task) return;

    state.drawerTaskId = taskId;
    state.drawerEvents = [];
    state.drawerEventsStatus = 'loading';

    document.getElementById('ui-backdrop').hidden = false;
    document.getElementById('task-drawer').hidden = false;
    renderTaskDrawerHeaderAndBody();
    loadTaskEvents(taskId);
  }

  function closeTaskDrawer() {
    state.drawerTaskId = null;
    document.getElementById('task-drawer').hidden = true;
    syncBackdrop();
  }

  function renderTaskDrawerHeaderAndBody() {
    const task = state.tasks.find(function (t) { return t.id === state.drawerTaskId; });
    if (!task) return;

    document.getElementById('drawer-task-id').textContent = task.id;
    const riskEl = document.getElementById('drawer-task-risk');
    riskEl.textContent = task.risk;
    riskEl.className = 'status-badge ' + riskBadgeClass(task.risk);

    document.getElementById('drawer-task-title').textContent = task.title;

    const stepperEl = document.getElementById('drawer-workflow-stepper');
    if (stepperEl) {
      stepperEl.innerHTML = renderWorkflowStepper(task, { compact: false });
    }

    const archiveBtn = document.getElementById('btn-drawer-archive');
    if (archiveBtn) {
      archiveBtn.hidden = task.status === 'archived';
    }

    document.getElementById('drawer-status-select').value = task.status === 'archived' ? 'cancelled' : task.status;
    document.getElementById('drawer-task-hand').textContent = task.hand;

    const spawnInfo = document.getElementById('drawer-spawn-info');
    if (task.conversation_id || task.fallback_queue) {
      spawnInfo.hidden = false;
      spawnInfo.textContent = task.conversation_id
        ? '已关联 Antigravity 对话 ID: ' + task.conversation_id
        : '已写入离线回退队列: ' + task.fallback_queue;
    } else {
      spawnInfo.hidden = true;
      spawnInfo.textContent = '';
    }

    const checklistBox = document.getElementById('drawer-checklist');
    if (task.checklist.length === 0) {
      checklistBox.innerHTML = '<span class="muted-copy">暂无检查清单项</span>';
    } else {
      checklistBox.innerHTML = task.checklist
        .map(function (item, idx) {
          return (
            '<label class="check-item ' + (item.done ? 'is-done' : '') + '">' +
            '<input type="checkbox" data-check-index="' + (idx + 1) + '"' + (item.done ? ' checked' : '') + '>' +
            '<span>' + escapeHtml(item.text) + '</span>' +
            '</label>'
          );
        })
        .join('');
    }

    const notesEl = document.getElementById('drawer-notes');
    notesEl.textContent = task.notes || '无额外备注';

    renderDrawerEvents();
  }

  async function updateTaskStatus(taskId, newStatus, note) {
    if (!taskId) return;
    const payload = { status: newStatus };
    if (note) payload.note = note;
    try {
      await apiFetch('/api/tasks/' + encodeURIComponent(taskId), {
        method: 'PATCH',
        body: JSON.stringify(payload)
      });
      await loadSnapshot(true);
      showToast(newStatus === 'cancelled' ? '任务已归档' : '任务阶段已更新', 'success');
    } catch (err) {
      showToast('状态更新失败：' + err.message, 'error');
      renderTaskDrawerHeaderAndBody();
    }
  }

  async function loadTaskEvents(taskId) {
    const myToken = ++drawerEventsToken;
    state.drawerEventsStatus = 'loading';
    renderDrawerEvents();

    try {
      const data = await apiFetch('/api/tasks/' + encodeURIComponent(taskId) + '/events', { method: 'GET' });
      if (myToken !== drawerEventsToken || state.drawerTaskId !== taskId) return;
      state.drawerEventsStatus = 'ready';
      state.drawerEvents = Array.isArray(data)
        ? data
        : Array.isArray(data.events)
          ? data.events
          : [];
    } catch (err) {
      if (myToken !== drawerEventsToken || state.drawerTaskId !== taskId) return;
      state.drawerEventsStatus = 'error';
      state.drawerEvents = [{ title: '无法加载过程流', detail: err.message, level: 'error', actor: 'system' }];
    }
    renderDrawerEvents();
  }

  function renderDrawerEvents() {
    const list = document.getElementById('drawer-events');
    if (!list) return;
    if (state.drawerEventsStatus === 'loading') {
      list.innerHTML = '<div class="event-item"><div class="skeleton-line"></div></div>';
      return;
    }
    if (state.drawerEvents.length === 0) {
      list.innerHTML = '<div class="empty-state" style="padding:14px;"><p>暂无任务过程事件</p></div>';
      return;
    }
    list.innerHTML = state.drawerEvents
      .map(function (ev) {
        return (
          '<div class="event-item">' +
          '<div class="event-top">' +
          '<span class="event-actor">' + escapeHtml(ev.actor || 'system') + '</span>' +
          '<span class="event-time">' + escapeHtml(formatTime(ev.ts)) + '</span>' +
          '</div>' +
          '<div class="event-title">' + escapeHtml(ev.title || ev.type || '过程记录') + '</div>' +
          (ev.detail ? '<div class="event-detail">' + escapeHtml(ev.detail) + '</div>' : '') +
          '</div>'
        );
      })
      .join('');
  }

  // ---------- Modals & Drawers Coordination ----------

  function openCreateModal() {
    populateCreateHandSelect();
    document.getElementById('create-task-error').hidden = true;
    document.getElementById('ui-backdrop').hidden = false;
    document.getElementById('create-task-modal').hidden = false;
    document.getElementById('create-title').focus();
  }

  function closeCreateModal() {
    document.getElementById('create-task-modal').hidden = true;
    syncBackdrop();
  }

  const CATALOG_POOL_LABELS = {
    brains: '决策主脑',
    hands: '执行工具',
    channels: '通知与接入渠道'
  };

  const CATALOG_ADAPTER_LABELS = {
    cli: 'CLI',
    api: 'API',
    mcp: 'MCP',
    webhook: 'Webhook',
    exchange: '交换区'
  };

  function setCatalogTab(tabName) {
    const tab = tabName === 'custom' ? 'custom' : 'presets';
    state.catalogTab = tab;

    const tabPresets = document.getElementById('tab-catalog-presets');
    const tabCustom = document.getElementById('tab-catalog-custom');
    const panelPresets = document.getElementById('catalog-panel-presets');
    const panelCustom = document.getElementById('custom-pool-form');

    if (tabPresets) {
      tabPresets.classList.toggle('is-active', tab === 'presets');
      tabPresets.setAttribute('aria-selected', tab === 'presets' ? 'true' : 'false');
    }
    if (tabCustom) {
      tabCustom.classList.toggle('is-active', tab === 'custom');
      tabCustom.setAttribute('aria-selected', tab === 'custom' ? 'true' : 'false');
    }
    if (panelPresets) panelPresets.hidden = tab !== 'presets';
    if (panelCustom) panelCustom.hidden = tab !== 'custom';

    const errBox = document.getElementById('catalog-modal-error');
    if (errBox) errBox.hidden = true;
  }

  function setCatalogPoolFilter(pool) {
    state.catalogPoolFilter = ['all', 'brains', 'hands', 'channels'].includes(pool) ? pool : 'all';
    document.querySelectorAll('#catalog-pool-filters .filter-pill').forEach(function (btn) {
      btn.classList.toggle('is-active', btn.getAttribute('data-catalog-pool') === state.catalogPoolFilter);
    });
    renderPoolCatalog();
  }

  function openPoolCatalogModal() {
    const modal = document.getElementById('pool-catalog-modal');
    if (!modal) return;
    const errBox = document.getElementById('catalog-modal-error');
    if (errBox) errBox.hidden = true;
    setCatalogTab('presets');
    document.getElementById('ui-backdrop').hidden = false;
    modal.hidden = false;
    loadPoolCatalog();
  }

  function closePoolCatalogModal() {
    const modal = document.getElementById('pool-catalog-modal');
    if (modal) modal.hidden = true;
    syncBackdrop();
  }

  async function loadPoolCatalog() {
    state.catalogStatus = 'loading';
    state.catalogError = '';
    renderPoolCatalog();
    try {
      const data = await apiFetch('/api/pools/catalog', { method: 'GET' });
      state.catalogStatus = 'ready';
      state.catalogData = {
        brains: Array.isArray(data.brains) ? data.brains : [],
        hands: Array.isArray(data.hands) ? data.hands : [],
        channels: Array.isArray(data.channels) ? data.channels : [],
        summary: data.summary || {}
      };
    } catch (err) {
      state.catalogStatus = 'error';
      state.catalogError = err.message || '加载平台目录失败';
    }
    renderPoolCatalog();
  }

  function renderPoolCatalog() {
    const listEl = document.getElementById('catalog-presets-list');
    if (!listEl) return;

    if (state.catalogStatus === 'loading') {
      listEl.innerHTML =
        '<div class="catalog-card"><div class="skeleton-line" style="width:60%"></div><div class="skeleton-line" style="width:90%"></div></div>' +
        '<div class="catalog-card"><div class="skeleton-line" style="width:55%"></div><div class="skeleton-line" style="width:85%"></div></div>';
      return;
    }

    if (state.catalogStatus === 'error') {
      listEl.innerHTML =
        '<div class="inline-alert is-error" style="grid-column:1 / -1;margin:0;">' +
        '<span>' + escapeHtml(state.catalogError) + '</span>' +
        '<button type="button" class="btn btn-secondary btn-xs" id="btn-retry-catalog">重试</button>' +
        '</div>';
      const retry = document.getElementById('btn-retry-catalog');
      if (retry) retry.addEventListener('click', loadPoolCatalog);
      return;
    }

    const poolOrder = state.catalogPoolFilter === 'all'
      ? ['brains', 'hands', 'channels']
      : [state.catalogPoolFilter];
    const query = state.catalogSearch.trim().toLowerCase();

    const items = [];
    poolOrder.forEach(function (poolKey) {
      const group = Array.isArray(state.catalogData[poolKey]) ? state.catalogData[poolKey] : [];
      group.forEach(function (item) {
        if (!item) return;
        if (query) {
          const hay = [
            item.id,
            item.label,
            item.vendor,
            item.ecosystem,
            item.adapter_type,
            item.role,
            Array.isArray(item.tags) ? item.tags.join(' ') : ''
          ].join(' ').toLowerCase();
          if (!hay.includes(query)) return;
        }
        items.push(Object.assign({}, item, { pool: item.pool || poolKey }));
      });
    });

    if (items.length === 0) {
      listEl.innerHTML = '<div class="empty-state" style="grid-column:1 / -1;"><p>暂无匹配的平台预设，可切换至“自定义接入”标签手动添加。</p></div>';
      return;
    }

    listEl.innerHTML = items
      .map(function (item) {
        const poolKey = item.pool || 'hands';
        const poolLabel = CATALOG_POOL_LABELS[poolKey] || poolKey;
        const adapterLabel = CATALOG_ADAPTER_LABELS[item.adapter_type] || item.adapter_type || '';
        const tags = Array.isArray(item.tags) ? item.tags : [];
        const idSafe = escapeHtml(item.id);
        const poolSafe = escapeHtml(poolKey);
        const isInstalled = Boolean(item.installed);

        return (
          '<article class="catalog-card' + (isInstalled ? ' is-installed' : '') + '">' +
          '<div class="catalog-card-top">' +
          '<div class="catalog-card-title-row">' +
          '<div class="catalog-card-title-wrap">' +
          '<span class="catalog-card-name">' + escapeHtml(item.label || item.id) + '</span>' +
          '<span class="mono-id">' + idSafe + '</span>' +
          '</div>' +
          '<span class="status-badge">' + escapeHtml(poolLabel) + '</span>' +
          '</div>' +
          '<div class="catalog-card-tags">' +
          (item.vendor ? '<span class="catalog-tag">' + escapeHtml(item.vendor) + '</span>' : '') +
          (adapterLabel ? '<span class="catalog-tag">' + escapeHtml(adapterLabel) + '</span>' : '') +
          (item.ecosystem && item.ecosystem !== item.vendor
            ? '<span class="catalog-tag">' + escapeHtml(item.ecosystem) + '</span>'
            : '') +
          tags.slice(0, 3).map(function (tg) {
            return '<span class="catalog-tag">' + escapeHtml(tg) + '</span>';
          }).join('') +
          '</div>' +
          (item.role ? '<p class="catalog-card-role">' + escapeHtml(item.role) + '</p>' : '') +
          '</div>' +
          '<div class="catalog-card-foot">' +
          (isInstalled
            ? '<span class="status-badge is-success">已接入</span>' +
              '<span class="status-badge">' + (item.enabled ? '已启用' : '待命') + '</span>'
            : '<button type="button" class="btn btn-secondary btn-xs" data-catalog-install="' + poolSafe + '" data-catalog-id="' + idSafe + '" data-catalog-enabled="0">接入（默认待命）</button>' +
              '<button type="button" class="btn btn-primary btn-xs" data-catalog-install="' + poolSafe + '" data-catalog-id="' + idSafe + '" data-catalog-enabled="1">接入并启用</button>') +
          '</div>' +
          '</article>'
        );
      })
      .join('');
  }

  async function handleInstallCatalogPreset(pool, memberId, enabled, btn) {
    const errBox = document.getElementById('catalog-modal-error');
    if (errBox) errBox.hidden = true;
    const group = Array.isArray(state.catalogData[pool]) ? state.catalogData[pool] : [];
    const preset = group.find(function (x) { return x && x.id === memberId; }) || {};

    setButtonBusy(btn, true, '接入中…');
    try {
      const res = await apiFetch('/api/pools/add', {
        method: 'POST',
        body: JSON.stringify({
          pool: pool,
          id: memberId,
          label: preset.label || memberId,
          ecosystem: preset.ecosystem || '',
          role: preset.role || '',
          enabled: enabled
        })
      });
      if (res.catalog) {
        state.catalogData = {
          brains: Array.isArray(res.catalog.brains) ? res.catalog.brains : [],
          hands: Array.isArray(res.catalog.hands) ? res.catalog.hands : [],
          channels: Array.isArray(res.catalog.channels) ? res.catalog.channels : [],
          summary: res.catalog.summary || {}
        };
      } else {
        await loadPoolCatalog();
      }
      renderPoolCatalog();
      await loadSnapshot(true);
      showToast('已接入 ' + (preset.label || memberId) + (enabled ? ' 并启用' : '（默认待命）'), 'success');
    } catch (err) {
      if (errBox) {
        errBox.hidden = false;
        errBox.textContent = '接入失败：' + err.message;
      }
      showToast('接入失败：' + err.message, 'error');
    } finally {
      setButtonBusy(btn, false);
    }
  }

  async function handleCustomPoolSubmit(e) {
    e.preventDefault();
    const errBox = document.getElementById('catalog-modal-error');
    const submitBtn = document.getElementById('btn-submit-custom-pool');
    if (errBox) errBox.hidden = true;

    const pool = document.getElementById('custom-pool-select').value;
    const memberId = document.getElementById('custom-pool-id').value.trim();
    const label = document.getElementById('custom-pool-label').value.trim();
    const ecosystem = document.getElementById('custom-pool-ecosystem').value.trim();
    const role = document.getElementById('custom-pool-role').value.trim();
    const enabled = document.getElementById('custom-pool-enabled').checked;

    if (!/^[a-z0-9][a-z0-9_-]{0,47}$/.test(memberId)) {
      if (errBox) {
        errBox.hidden = false;
        errBox.textContent = '唯一标识需以小写字母或数字开头，仅允许小写字母、数字、下划线或短横线（最长 48 位）';
      }
      return;
    }
    if (!label) {
      if (errBox) {
        errBox.hidden = false;
        errBox.textContent = '请填写显示名称';
      }
      return;
    }

    setButtonBusy(submitBtn, true, '接入中…');
    try {
      const res = await apiFetch('/api/pools/add', {
        method: 'POST',
        body: JSON.stringify({
          pool: pool,
          id: memberId,
          label: label,
          ecosystem: ecosystem,
          role: role,
          enabled: enabled
        })
      });
      document.getElementById('custom-pool-form').reset();
      document.getElementById('custom-pool-select').value = pool;
      document.getElementById('custom-pool-enabled').checked = true;
      if (res.catalog) {
        state.catalogData = {
          brains: Array.isArray(res.catalog.brains) ? res.catalog.brains : [],
          hands: Array.isArray(res.catalog.hands) ? res.catalog.hands : [],
          channels: Array.isArray(res.catalog.channels) ? res.catalog.channels : [],
          summary: res.catalog.summary || {}
        };
      }
      closePoolCatalogModal();
      await loadSnapshot(true);
      showToast('已接入自定义成员：' + label, 'success');
    } catch (err) {
      if (errBox) {
        errBox.hidden = false;
        errBox.textContent = '自定义接入失败：' + err.message;
      }
      showToast('自定义接入失败：' + err.message, 'error');
    } finally {
      setButtonBusy(submitBtn, false);
    }
  }

  async function handleRemovePoolMember(pool, id, label, btn) {
    if (!btn || btn.disabled) return;
    const displayName = label || id;
    const confirmed = window.confirm(
      '确认从当前调度列表移除「' + displayName + '」(' + id + ')？\n移除后不会再显示在看板中，随时可通过「+ 接入平台 / 自定义」重新接入。'
    );
    if (!confirmed) return;

    const feedback = document.getElementById('fleet-feedback');
    if (feedback) feedback.hidden = true;
    setButtonBusy(btn, true, '移除中…');
    try {
      const res = await apiFetch('/api/pools/remove', {
        method: 'POST',
        body: JSON.stringify({ pool: pool, id: id })
      });
      if (res.catalog) {
        state.catalogData = {
          brains: Array.isArray(res.catalog.brains) ? res.catalog.brains : [],
          hands: Array.isArray(res.catalog.hands) ? res.catalog.hands : [],
          channels: Array.isArray(res.catalog.channels) ? res.catalog.channels : [],
          summary: res.catalog.summary || {}
        };
      }
      await loadSnapshot(true);
      showToast('已移除 ' + displayName, 'success');
    } catch (err) {
      if (feedback) {
        feedback.hidden = false;
        feedback.className = 'inline-alert is-error';
        feedback.textContent = err.message;
      }
      showToast('移除失败：' + err.message, 'error');
    } finally {
      setButtonBusy(btn, false);
    }
  }

  function toggleAssistantDrawer(force) {
    const dock = document.getElementById('assistant-dock');
    const toggleBtn = document.getElementById('btn-assistant-drawer');
    const next = typeof force === 'boolean' ? force : !state.assistantDrawerOpen;
    state.assistantDrawerOpen = next;
    dock.classList.toggle('is-open', next);
    if (toggleBtn) toggleBtn.setAttribute('aria-expanded', next ? 'true' : 'false');
    syncBackdrop();
  }

  function syncBackdrop() {
    const createModal = document.getElementById('create-task-modal');
    const catalogModal = document.getElementById('pool-catalog-modal');
    const taskDrawer = document.getElementById('task-drawer');
    const modalOpen = (createModal && !createModal.hidden) || (catalogModal && !catalogModal.hidden);
    const drawerOpen = taskDrawer && !taskDrawer.hidden;
    const assistantCompactOpen = state.assistantDrawerOpen && window.innerWidth <= 1219;
    document.getElementById('ui-backdrop').hidden = !(modalOpen || drawerOpen || assistantCompactOpen);
  }

  // ---------- Actions & Mutations ----------

  async function triggerProactiveScan(btn) {
    setButtonBusy(btn, true, '巡检中…');
    try {
      await apiFetch('/api/proactive/scan', { method: 'POST', body: '{}' });
      await loadSnapshot(true);
      showToast('主动巡检完成', 'success');
    } catch (err) {
      showToast('巡检失败：' + err.message, 'error');
    } finally {
      setButtonBusy(btn, false);
    }
  }

  async function handleProactiveAction(cardId, action, btn) {
    setButtonBusy(btn, true, '处理中…');
    try {
      const res = await apiFetch('/api/proactive/' + encodeURIComponent(cardId) + '/respond', {
        method: 'POST',
        body: JSON.stringify({ action: action })
      });
      await loadSnapshot(true);
      const convId = res.conversation_id || (res.spawn && res.spawn.conversation_id) || '';
      const fallbackQueue = res.fallback_queue || (res.dispatch && res.dispatch.package_path) || '';
      if (action === 'spawn' && (convId || fallbackQueue)) {
        showToast(
          convId
            ? '已创建新对话: ' + convId
            : '已入队等待执行: ' + fallbackQueue,
          'success'
        );
      } else {
        showToast('已更新待拍板项', 'success');
      }
    } catch (err) {
      showToast('操作失败：' + err.message, 'error');
    } finally {
      setButtonBusy(btn, false);
    }
  }

  function prefillAssistantWithCard(cardId) {
    const card = state.proactiveCards.find(function (c) { return String(c.id) === String(cardId); });
    if (!card) return;
    const input = document.getElementById('chat-input');
    if (!input) return;
    input.value =
      '关于待拍板项「' +
      (card.summary || card.title || card.id) +
      '」（来源：' +
      (card.source || '巡检') +
      '），请帮我分析风险并建议如何处理。';
    if (window.innerWidth <= 1219) {
      toggleAssistantDrawer(true);
    }
    input.focus();
  }

  async function handlePoolToggle(pool, id, currentEnabled, btn) {
    const feedback = document.getElementById('fleet-feedback');
    if (feedback) feedback.hidden = true;
    setButtonBusy(btn, true);
    try {
      await apiFetch('/api/pools/toggle', {
        method: 'POST',
        body: JSON.stringify({ pool: pool, id: id, enabled: !currentEnabled })
      });
      await loadSnapshot(true);
      showToast('已更新 ' + id + ' 状态', 'success');
    } catch (err) {
      if (feedback) {
        feedback.hidden = false;
        feedback.className = 'inline-alert is-error';
        feedback.textContent = err.message;
      }
      showToast(err.message, 'error');
    } finally {
      setButtonBusy(btn, false);
    }
  }

  async function handleSetPrimaryBrain(id, btn) {
    const feedback = document.getElementById('fleet-feedback');
    if (feedback) feedback.hidden = true;
    setButtonBusy(btn, true, '切换中…');
    try {
      await apiFetch('/api/pools/primary', {
        method: 'POST',
        body: JSON.stringify({ brain_id: id })
      });
      await loadSnapshot(true);
      showToast('主脑已切换为 ' + id, 'success');
    } catch (err) {
      if (feedback) {
        feedback.hidden = false;
        feedback.className = 'inline-alert is-error';
        feedback.textContent = err.message;
      }
      showToast('切换主脑失败：' + err.message, 'error');
    } finally {
      setButtonBusy(btn, false);
    }
  }

  async function handleBrainModeChange(mode) {
    const feedback = document.getElementById('fleet-feedback');
    if (feedback) feedback.hidden = true;
    try {
      await apiFetch('/api/pools/mode', {
        method: 'POST',
        body: JSON.stringify({ mode: mode })
      });
      await loadSnapshot(true);
      showToast('主脑协作模式已切换为 ' + mode, 'success');
    } catch (err) {
      if (feedback) {
        feedback.hidden = false;
        feedback.className = 'inline-alert is-error';
        feedback.textContent = err.message;
      }
      showToast('模式切换失败：' + err.message, 'error');
    }
  }

  async function handleBusSweep(dryRun, btn) {
    const out = document.getElementById('bus-sweep-result');
    setButtonBusy(btn, true, '巡检中…');
    try {
      const res = await apiFetch('/api/bus/sweep', {
        method: 'POST',
        body: JSON.stringify({ dry_run: dryRun })
      });
      if (out) {
        out.innerHTML =
          '<div class="stack">' +
          '<div class="btn-group">' +
          '<span class="status-badge is-success">' + (dryRun ? 'Dry Run 预览' : '巡检已执行') + '</span>' +
          (res.summary ? '<strong>' + escapeHtml(res.summary) + '</strong>' : '') +
          '</div>' +
          '<pre class="mono-id" style="margin:8px 0 0;white-space:pre-wrap;">' +
          escapeHtml(JSON.stringify(res, null, 2)) +
          '</pre>' +
          '</div>';
      }
      showToast(dryRun ? '闭环预览完成' : '闭环巡检完成', 'success');
    } catch (err) {
      if (out) {
        out.innerHTML = '<div class="inline-alert is-error" style="margin:0;">巡检失败：' + escapeHtml(err.message) + '</div>';
      }
    } finally {
      setButtonBusy(btn, false);
    }
  }

  // ---------- Assistant Chat & Attachments ----------

  const MAX_PENDING_ATTACHMENTS = 4;
  const MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024;
  const ALLOWED_ATTACHMENT_EXTS = ['.png', '.jpg', '.jpeg', '.webp', '.gif', '.pdf', '.txt', '.md', '.csv', '.json'];
  const ALLOWED_ATTACHMENT_MIMES = [
    'image/png',
    'image/jpeg',
    'image/webp',
    'image/gif',
    'application/pdf',
    'text/plain',
    'text/markdown',
    'text/x-markdown',
    'text/csv',
    'application/json'
  ];

  function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '0 B';
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1).replace(/\.0$/, '') + ' KB';
    return (n / (1024 * 1024)).toFixed(2).replace(/\.00$/, '') + ' MB';
  }

  function isAttachmentImage(att) {
    if (!att) return false;
    if (typeof att.is_image === 'boolean') return att.is_image;
    return String(att.mime_type || '').toLowerCase().startsWith('image/');
  }

  function getAttachmentUrl(att) {
    if (!att) return '';
    return att.preview_url || att.url || '';
  }

  function resolveAttachmentFilename(file) {
    if (file && file.name && String(file.name).trim()) {
      return String(file.name).trim();
    }
    const mime = String((file && file.type) || '').toLowerCase();
    const sub = mime.includes('/') ? mime.split('/')[1].split(';')[0] : 'png';
    const ext = sub === 'jpeg' ? 'jpg' : (sub || 'png');
    return 'pasted-image-' + Date.now() + '.' + ext;
  }

  function validateAttachmentFile(file) {
    if (!file) return '无效的文件';
    if (file.size > MAX_ATTACHMENT_BYTES) {
      return '附件「' + resolveAttachmentFilename(file) + '」超过 8 MB 限制';
    }
    const name = resolveAttachmentFilename(file).toLowerCase();
    const mime = String(file.type || '').toLowerCase().split(';')[0].trim();
    const dotIdx = name.lastIndexOf('.');
    const ext = dotIdx >= 0 ? name.slice(dotIdx) : '';
    const extOk = ext && ALLOWED_ATTACHMENT_EXTS.includes(ext);
    const mimeOk = mime && ALLOWED_ATTACHMENT_MIMES.includes(mime);
    if (!extOk && !mimeOk) {
      return '不支持的文件类型：' + resolveAttachmentFilename(file);
    }
    return '';
  }

  function readFileAsDataUrl(file) {
    return new Promise(function (resolve, reject) {
      const reader = new FileReader();
      reader.onload = function () {
        resolve(typeof reader.result === 'string' ? reader.result : '');
      };
      reader.onerror = function () {
        reject(new Error('读取文件失败'));
      };
      reader.readAsDataURL(file);
    });
  }

  function renderPendingAttachments() {
    const tray = document.getElementById('chat-pending-attachments');
    if (!tray) return;

    if (!Array.isArray(state.pendingAttachments) || state.pendingAttachments.length === 0) {
      tray.innerHTML = '';
      tray.hidden = true;
      return;
    }

    tray.hidden = false;
    tray.innerHTML = state.pendingAttachments
      .map(function (att, idx) {
        const name = att.original_name || att.filename || 'attachment';
        const sizeText = formatBytes(att.size_bytes);
        const url = getAttachmentUrl(att);
        const isImg = isAttachmentImage(att) && url;
        const thumbHtml = isImg
          ? '<img class="attach-thumb" src="' + escapeHtml(url) + '" alt="' + escapeHtml(name) + '">'
          : '<span class="attach-chip-icon" aria-hidden="true">' + I.get('fileText', 15) + '</span>';
        return (
          '<div class="attach-chip">' +
          thumbHtml +
          '<div class="attach-chip-meta">' +
          '<span class="attach-chip-name" title="' + escapeHtml(name) + '">' + escapeHtml(name) + '</span>' +
          '<span class="attach-chip-size">' + escapeHtml(sizeText) + '</span>' +
          '</div>' +
          '<button type="button" class="attach-remove" data-remove-attachment="' + idx + '" aria-label="移除附件 ' + escapeHtml(name) + '" title="移除">' +
          I.get('x', 12) +
          '</button>' +
          '</div>'
        );
      })
      .join('');
  }

  async function uploadFileToAttachments(file) {
    if (state.pendingAttachments.length >= MAX_PENDING_ATTACHMENTS) {
      showToast('单次最多添加 ' + MAX_PENDING_ATTACHMENTS + ' 个附件', 'error');
      return null;
    }
    const errMsg = validateAttachmentFile(file);
    if (errMsg) {
      showToast(errMsg, 'error');
      return null;
    }

    const filename = resolveAttachmentFilename(file);
    const mimeType = file.type || 'application/octet-stream';
    const dataUrl = await readFileAsDataUrl(file);
    const commaIdx = dataUrl.indexOf(',');
    const base64 = commaIdx >= 0 ? dataUrl.slice(commaIdx + 1) : '';
    if (!base64 && file.size > 0) {
      throw new Error('文件内容为空或无法编码');
    }

    const res = await apiFetch('/api/attachments', {
      method: 'POST',
      body: JSON.stringify({
        filename: filename,
        mime_type: mimeType,
        data_base64: base64
      })
    });

    const attachment = res.attachment || res;
    if (!attachment || !attachment.id) {
      throw new Error('服务端未返回有效附件信息');
    }
    if (state.pendingAttachments.length >= MAX_PENDING_ATTACHMENTS) {
      showToast('单次最多添加 ' + MAX_PENDING_ATTACHMENTS + ' 个附件', 'error');
      return null;
    }
    state.pendingAttachments.push(attachment);
    renderPendingAttachments();
    return attachment;
  }

  async function handleAttachmentFiles(fileList, sourceLabel) {
    const files = Array.from(fileList || []);
    if (files.length === 0) return;

    let uploadedCount = 0;
    for (let i = 0; i < files.length; i++) {
      if (state.pendingAttachments.length >= MAX_PENDING_ATTACHMENTS) {
        showToast('单次最多添加 ' + MAX_PENDING_ATTACHMENTS + ' 个附件', 'error');
        break;
      }
      try {
        const added = await uploadFileToAttachments(files[i]);
        if (added) uploadedCount++;
      } catch (err) {
        showToast('上传失败：' + err.message, 'error');
      }
    }

    if (uploadedCount > 0 && sourceLabel === 'paste') {
      showToast(uploadedCount > 1 ? '已粘贴 ' + uploadedCount + ' 张图片' : '已粘贴截图并就绪', 'success');
    }
  }

  function renderChatAttachments(attachments) {
    if (!Array.isArray(attachments) || attachments.length === 0) return '';
    return (
      '<div class="chat-attachments">' +
      attachments
        .map(function (att) {
          const name = att.original_name || att.filename || 'attachment';
          const url = getAttachmentUrl(att);
          const isImg = isAttachmentImage(att) && url;
          if (isImg) {
            return (
              '<a class="chat-attach-img-link" href="' +
              escapeHtml(url) +
              '" target="_blank" rel="noopener noreferrer" title="' +
              escapeHtml(name) +
              '">' +
              '<img class="chat-attach-thumb" src="' +
              escapeHtml(url) +
              '" alt="' +
              escapeHtml(name) +
              '">' +
              '</a>'
            );
          }
          const sizeLabel = att.size_bytes ? ' (' + formatBytes(att.size_bytes) + ')' : '';
          if (url) {
            return (
              '<a class="chat-attach-file" href="' +
              escapeHtml(url) +
              '" target="_blank" rel="noopener noreferrer" download="' +
              escapeHtml(name) +
              '" title="' +
              escapeHtml(name + sizeLabel) +
              '">' +
              I.get('fileText', 13) +
              '<span class="chat-attach-file-name">' +
              escapeHtml(name) +
              '</span>' +
              (att.size_bytes ? '<span class="chat-attach-file-size">' + escapeHtml(formatBytes(att.size_bytes)) + '</span>' : '') +
              '</a>'
            );
          }
          return (
            '<span class="chat-attach-file" title="' +
            escapeHtml(name + sizeLabel) +
            '">' +
            I.get('fileText', 13) +
            '<span class="chat-attach-file-name">' +
            escapeHtml(name) +
            '</span>' +
            (att.size_bytes ? '<span class="chat-attach-file-size">' + escapeHtml(formatBytes(att.size_bytes)) + '</span>' : '') +
            '</span>'
          );
        })
        .join('') +
      '</div>'
    );
  }

  function renderChatStream() {
    const stream = document.getElementById('chat-stream');
    if (!stream) return;
    const assistantName = getAssistantName();

    stream.innerHTML = state.chatMessages
      .map(function (msg) {
        const isUser = msg.role === 'user';
        const actions = Array.isArray(msg.actions) ? msg.actions : [];
        const attachments = Array.isArray(msg.attachments) ? msg.attachments : [];
        const hasText = Boolean(msg.text && String(msg.text).trim());
        return (
          '<div class="chat-bubble ' + (isUser ? 'is-user' : 'is-assistant') + '">' +
          '<div class="chat-meta">' +
          '<span>' + (isUser ? '你' : escapeHtml(assistantName)) + '</span>' +
          '<span>' +
          (msg.engine ? escapeHtml(msg.engine) + ' · ' : '') +
          escapeHtml(formatTime(msg.ts)) +
          '</span>' +
          '</div>' +
          (hasText ? '<div class="chat-text">' + formatChatMarkdown(msg.text) + '</div>' : '') +
          renderChatAttachments(attachments) +
          (actions.length > 0
            ? '<div class="chat-action-chips">' +
              actions
                .map(function (a, i) {
                  return (
                    '<button type="button" class="chip-btn" data-chat-action="' +
                    escapeHtml(msg.id) +
                    ':' +
                    i +
                    '">' +
                    escapeHtml(a.label || '查看') +
                    '</button>'
                  );
                })
                .join('') +
              '</div>'
            : '') +
          '</div>'
        );
      })
      .join('');

    stream.scrollTop = stream.scrollHeight;
  }

  async function sendChatMessage(text) {
    const trimmed = String(text || '').trim();
    if ((!trimmed && state.pendingAttachments.length === 0) || state.chatBusy) return;

    const pendingCopy = state.pendingAttachments.slice();
    state.pendingAttachments = [];
    renderPendingAttachments();

    state.chatBusy = true;
    const sendBtn = document.getElementById('btn-chat-send');
    setButtonBusy(sendBtn, true, '思考中');

    state.chatMessages.push({
      id: 'u-' + Date.now(),
      role: 'user',
      text: trimmed,
      ts: new Date().toISOString(),
      actions: [],
      attachments: pendingCopy
    });
    renderChatStream();

    try {
      const res = await apiFetch('/api/chat', {
        method: 'POST',
        body: JSON.stringify({ message: trimmed, attachments: pendingCopy })
      });

      const actions = Array.isArray(res.actions) ? res.actions.slice() : [];
      if (res.task_created && res.task_created.id) {
        const hasOpenTask = actions.some(function (a) {
          return a && a.type === 'open_task' && a.task_id === res.task_created.id;
        });
        if (!hasOpenTask) {
          actions.push({
            label: '打开任务 ' + res.task_created.id,
            type: 'open_task',
            task_id: res.task_created.id
          });
        }
      }
      if (res.spawned_conversation && res.spawned_conversation.id) {
        actions.push({
          label: '查看对话 ' + String(res.spawned_conversation.id).slice(0, 8),
          type: 'view_fleet'
        });
      }

      const replyText =
        res.reply ||
        (res.message && typeof res.message === 'object' ? res.message.content : res.message) ||
        '已处理。';

      state.chatMessages.push({
        id: 'a-' + Date.now(),
        role: 'assistant',
        text: replyText,
        engine: res.engine || state.pools.primaryBrainLabel,
        ts: new Date().toISOString(),
        actions: actions
      });

      if (res.task_created || res.refresh_snapshot) {
        scheduleSnapshotRefresh();
      }
    } catch (err) {
      state.chatMessages.push({
        id: 'e-' + Date.now(),
        role: 'assistant',
        text: '请求未能完成：' + err.message,
        engine: '系统提示',
        ts: new Date().toISOString(),
        actions: []
      });
    } finally {
      state.chatBusy = false;
      setButtonBusy(sendBtn, false);
      renderChatStream();
    }
  }

  // ---------- Event Wiring ----------

  function bindEvents() {
    document.getElementById('btn-theme-toggle').addEventListener('click', toggleTheme);
    document.getElementById('btn-new-task').addEventListener('click', openCreateModal);
    document.getElementById('btn-close-modal').addEventListener('click', closeCreateModal);
    document.getElementById('btn-cancel-modal').addEventListener('click', closeCreateModal);
    document.getElementById('btn-close-drawer').addEventListener('click', closeTaskDrawer);

    document.getElementById('primary-brain-pill').addEventListener('click', function () {
      switchView('fleet');
    });
    document.getElementById('btn-rail-fleet').addEventListener('click', function () {
      switchView('fleet');
    });
    document.getElementById('btn-goto-tasks').addEventListener('click', function () {
      switchView('tasks');
    });

    document.getElementById('btn-proactive-scan').addEventListener('click', function (e) {
      triggerProactiveScan(e.currentTarget);
    });
    document.getElementById('btn-overview-scan').addEventListener('click', function (e) {
      triggerProactiveScan(e.currentTarget);
    });

    document.getElementById('btn-assistant-drawer').addEventListener('click', function () {
      toggleAssistantDrawer();
    });
    document.getElementById('btn-close-assistant-drawer').addEventListener('click', function () {
      toggleAssistantDrawer(false);
    });

    document.getElementById('ui-backdrop').addEventListener('click', function () {
      const createModal = document.getElementById('create-task-modal');
      const catalogModal = document.getElementById('pool-catalog-modal');
      const taskDrawer = document.getElementById('task-drawer');
      if (createModal && !createModal.hidden) closeCreateModal();
      if (catalogModal && !catalogModal.hidden) closePoolCatalogModal();
      if (taskDrawer && !taskDrawer.hidden) closeTaskDrawer();
      if (state.assistantDrawerOpen) toggleAssistantDrawer(false);
    });

    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        const createModal = document.getElementById('create-task-modal');
        const catalogModal = document.getElementById('pool-catalog-modal');
        const taskDrawer = document.getElementById('task-drawer');
        if (catalogModal && !catalogModal.hidden) {
          closePoolCatalogModal();
          return;
        }
        if (createModal && !createModal.hidden) {
          closeCreateModal();
          return;
        }
        if (taskDrawer && !taskDrawer.hidden) {
          closeTaskDrawer();
          return;
        }
        if (state.assistantDrawerOpen && window.innerWidth <= 1219) {
          toggleAssistantDrawer(false);
        }
      }
    });

    // Navigation clicks
    document.querySelectorAll('.nav-item, .mobile-tab').forEach(function (btn) {
      btn.addEventListener('click', function () {
        switchView(btn.getAttribute('data-view'));
      });
    });

    // Tasks filters, archive toggle & mode
    document.getElementById('task-status-filters').addEventListener('click', function (e) {
      const btn = e.target.closest('[data-status]');
      if (!btn) return;
      setTaskStatusFilter(btn.getAttribute('data-status'));
    });

    document.getElementById('toggle-show-archived').addEventListener('change', function (e) {
      state.showArchived = Boolean(e.target.checked);
      renderTasksView();
    });

    document.getElementById('task-search-input').addEventListener('input', function (e) {
      state.taskSearch = e.target.value;
      renderTasksView();
    });

    document.getElementById('btn-mode-kanban').addEventListener('click', function () {
      state.taskViewMode = 'kanban';
      const kanbanBtn = document.getElementById('btn-mode-kanban');
      const listBtn = document.getElementById('btn-mode-list');
      kanbanBtn.classList.add('is-active');
      kanbanBtn.setAttribute('aria-pressed', 'true');
      listBtn.classList.remove('is-active');
      listBtn.setAttribute('aria-pressed', 'false');
      renderTasksView();
    });

    document.getElementById('btn-mode-list').addEventListener('click', function () {
      state.taskViewMode = 'list';
      const kanbanBtn = document.getElementById('btn-mode-kanban');
      const listBtn = document.getElementById('btn-mode-list');
      listBtn.classList.add('is-active');
      listBtn.setAttribute('aria-pressed', 'true');
      kanbanBtn.classList.remove('is-active');
      kanbanBtn.setAttribute('aria-pressed', 'false');
      renderTasksView();
    });

    // Delegated clicks inside center workspace (proactive cards, tasks, fleet)
    document.getElementById('center-main').addEventListener('click', function (e) {
      const openTaskBtn = e.target.closest('[data-open-task]');
      if (openTaskBtn) {
        openTaskDrawer(openTaskBtn.getAttribute('data-open-task'));
        return;
      }

      const pipelineBtn = e.target.closest('[data-pipeline-status]');
      if (pipelineBtn) {
        const nextStatus = pipelineBtn.getAttribute('data-pipeline-status');
        const target = nextStatus && nextStatus !== 'all' && state.taskFilter === nextStatus ? 'all' : nextStatus;
        setTaskStatusFilter(target);
        return;
      }

      const proActionBtn = e.target.closest('[data-proactive-action]');
      if (proActionBtn) {
        handleProactiveAction(
          proActionBtn.getAttribute('data-card-id'),
          proActionBtn.getAttribute('data-proactive-action'),
          proActionBtn
        );
        return;
      }

      const proAskBtn = e.target.closest('[data-proactive-ask]');
      if (proAskBtn) {
        prefillAssistantWithCard(proAskBtn.getAttribute('data-proactive-ask'));
        return;
      }

      const toggleBtn = e.target.closest('[data-pool-toggle]');
      if (toggleBtn) {
        handlePoolToggle(
          toggleBtn.getAttribute('data-pool-toggle'),
          toggleBtn.getAttribute('data-pool-id'),
          toggleBtn.getAttribute('data-enabled') === '1',
          toggleBtn
        );
        return;
      }

      const primaryBtn = e.target.closest('[data-set-primary]');
      if (primaryBtn) {
        handleSetPrimaryBrain(primaryBtn.getAttribute('data-set-primary'), primaryBtn);
        return;
      }

      const removeBtn = e.target.closest('[data-pool-remove]');
      if (removeBtn) {
        handleRemovePoolMember(
          removeBtn.getAttribute('data-pool-remove'),
          removeBtn.getAttribute('data-pool-id'),
          removeBtn.getAttribute('data-pool-label'),
          removeBtn
        );
      }
    });

    // Fleet controls
    document.getElementById('btn-open-catalog').addEventListener('click', openPoolCatalogModal);
    document.getElementById('btn-close-catalog-modal').addEventListener('click', closePoolCatalogModal);
    document.getElementById('btn-cancel-custom-pool').addEventListener('click', closePoolCatalogModal);
    document.getElementById('tab-catalog-presets').addEventListener('click', function () {
      setCatalogTab('presets');
    });
    document.getElementById('tab-catalog-custom').addEventListener('click', function () {
      setCatalogTab('custom');
    });
    document.getElementById('catalog-pool-filters').addEventListener('click', function (e) {
      const btn = e.target.closest('[data-catalog-pool]');
      if (!btn) return;
      setCatalogPoolFilter(btn.getAttribute('data-catalog-pool'));
    });
    document.getElementById('catalog-search-input').addEventListener('input', function (e) {
      state.catalogSearch = e.target.value;
      renderPoolCatalog();
    });
    document.getElementById('catalog-presets-list').addEventListener('click', function (e) {
      const btn = e.target.closest('[data-catalog-install]');
      if (!btn) return;
      handleInstallCatalogPreset(
        btn.getAttribute('data-catalog-install'),
        btn.getAttribute('data-catalog-id'),
        btn.getAttribute('data-catalog-enabled') === '1',
        btn
      );
    });
    document.getElementById('custom-pool-form').addEventListener('submit', handleCustomPoolSubmit);

    document.getElementById('brain-mode-select').addEventListener('change', function (e) {
      handleBrainModeChange(e.target.value);
    });
    document.getElementById('btn-fleet-refresh').addEventListener('click', function () {
      loadSnapshot(false);
      loadConversations();
    });
    document.getElementById('btn-refresh-conversations').addEventListener('click', loadConversations);
    document.getElementById('btn-bus-dry-run').addEventListener('click', function (e) {
      handleBusSweep(true, e.currentTarget);
    });
    document.getElementById('btn-bus-sweep').addEventListener('click', function (e) {
      handleBusSweep(false, e.currentTarget);
    });

    // Task Drawer actions: interactive 5-stage stepper + status select + archive button
    document.getElementById('drawer-workflow-stepper').addEventListener('click', function (e) {
      const stepBtn = e.target.closest('[data-workflow-stage]');
      if (!stepBtn || !state.drawerTaskId) return;
      const stage = stepBtn.getAttribute('data-workflow-stage');
      updateTaskStatus(state.drawerTaskId, stage);
    });

    document.getElementById('btn-drawer-archive').addEventListener('click', async function (e) {
      if (!state.drawerTaskId) return;
      const btn = e.currentTarget;
      setButtonBusy(btn, true, '归档中…');
      try {
        await updateTaskStatus(state.drawerTaskId, 'cancelled', '用户手动归档旧任务');
      } finally {
        setButtonBusy(btn, false);
      }
    });

    document.getElementById('drawer-status-select').addEventListener('change', function (e) {
      if (!state.drawerTaskId) return;
      updateTaskStatus(state.drawerTaskId, e.target.value);
    });

    document.getElementById('drawer-checklist').addEventListener('change', async function (e) {
      const box = e.target.closest('input[data-check-index]');
      if (!box || !state.drawerTaskId) return;
      const idx = Number(box.getAttribute('data-check-index'));
      try {
        await apiFetch('/api/tasks/' + encodeURIComponent(state.drawerTaskId), {
          method: 'PATCH',
          body: JSON.stringify({ check_index: idx, done: box.checked })
        });
        await loadSnapshot(true);
      } catch (err) {
        box.checked = !box.checked;
        showToast('检查项更新失败：' + err.message, 'error');
      }
    });

    document.getElementById('btn-drawer-spawn').addEventListener('click', async function (e) {
      if (!state.drawerTaskId) return;
      const btn = e.currentTarget;
      const model = document.getElementById('drawer-spawn-model').value;
      setButtonBusy(btn, true, '派发中…');
      try {
        const res = await apiFetch('/api/tasks/' + encodeURIComponent(state.drawerTaskId) + '/spawn', {
          method: 'POST',
          body: JSON.stringify({ model: model })
        });
        await loadSnapshot(true);
        await loadTaskEvents(state.drawerTaskId);
        const convId = res.conversation_id || (res.spawn && res.spawn.conversation_id) || '';
        const fallbackQueue = res.fallback_queue || (res.dispatch && res.dispatch.package_path) || '';
        showToast(
          convId
            ? '已创建对话 ' + convId
            : fallbackQueue
              ? '已入队等待执行: ' + fallbackQueue
              : '已入队等待执行',
          'success'
        );
      } catch (err) {
        showToast('创建对话失败：' + err.message, 'error');
      } finally {
        setButtonBusy(btn, false);
      }
    });

    document.getElementById('btn-refresh-task-events').addEventListener('click', function () {
      if (state.drawerTaskId) loadTaskEvents(state.drawerTaskId);
    });

    document.getElementById('drawer-event-form').addEventListener('submit', async function (e) {
      e.preventDefault();
      if (!state.drawerTaskId) return;
      const input = document.getElementById('drawer-event-input');
      const btn = document.getElementById('btn-append-event');
      const val = input.value.trim();
      if (!val) return;
      setButtonBusy(btn, true, '提交中');
      try {
        await apiFetch('/api/tasks/' + encodeURIComponent(state.drawerTaskId) + '/events', {
          method: 'POST',
          body: JSON.stringify({ title: val, detail: val, actor: 'user', level: 'info' })
        });
        input.value = '';
        await loadTaskEvents(state.drawerTaskId);
        showToast('过程记录已追加', 'success');
      } catch (err) {
        showToast('追加失败：' + err.message, 'error');
      } finally {
        setButtonBusy(btn, false);
      }
    });

    // Create Task Modal Submit
    document.getElementById('create-task-form').addEventListener('submit', async function (e) {
      e.preventDefault();
      const errBox = document.getElementById('create-task-error');
      const submitBtn = document.getElementById('btn-submit-task');
      errBox.hidden = true;

      const title = document.getElementById('create-title').value.trim();
      if (!title) {
        errBox.hidden = false;
        errBox.textContent = '请填写任务标题';
        return;
      }

      const rawChecklist = document.getElementById('create-checklist').value;
      const checklist = rawChecklist
        .split(/[\n;；]+/)
        .map(function (s) { return s.trim(); })
        .filter(Boolean);

      const payload = {
        title: title,
        risk: document.getElementById('create-risk').value,
        hand: document.getElementById('create-hand').value,
        checklist: checklist,
        notes: document.getElementById('create-notes').value.trim(),
        auto_spawn: document.getElementById('create-auto-spawn').checked,
        model: document.getElementById('create-model').value
      };

      setButtonBusy(submitBtn, true, '创建中…');
      try {
        const res = await apiFetch('/api/tasks', {
          method: 'POST',
          body: JSON.stringify(payload)
        });
        document.getElementById('create-task-form').reset();
        document.getElementById('create-auto-spawn').checked = true;
        closeCreateModal();
        await loadSnapshot(true);
        const createdId = (res.task && res.task.id) || res.id || '';
        showToast(createdId ? '任务 ' + createdId + ' 已创建并派发' : '任务已创建并派发', 'success');
      } catch (err) {
        errBox.hidden = false;
        errBox.textContent = '创建失败：' + err.message;
      } finally {
        setButtonBusy(submitBtn, false);
      }
    });

    // Memory View filters & Handoff form
    document.getElementById('btn-memory-refresh').addEventListener('click', loadMemory);
    document.getElementById('memory-search-input').addEventListener('input', function (e) {
      state.memorySearch = e.target.value;
      renderMemoryView();
    });
    document.getElementById('memory-kind-filter').addEventListener('change', function (e) {
      state.memoryKind = e.target.value;
      renderMemoryView();
    });

    document.getElementById('handoff-form').addEventListener('submit', async function (e) {
      e.preventDefault();
      const btn = document.getElementById('btn-save-handoff');
      const feedback = document.getElementById('memory-feedback');
      if (feedback) feedback.hidden = true;

      const splitLines = function (v) {
        return String(v || '')
          .split(/\r?\n/)
          .map(function (s) { return s.trim(); })
          .filter(Boolean);
      };

      const payload = {
        project: document.getElementById('handoff-project').value.trim(),
        goal: document.getElementById('handoff-goal').value.trim(),
        next_step: document.getElementById('handoff-next').value.trim(),
        completed: splitLines(document.getElementById('handoff-completed').value),
        open_issues: splitLines(document.getElementById('handoff-issues').value)
      };

      setButtonBusy(btn, true, '保存中…');
      try {
        await apiFetch('/api/memory/handoff', {
          method: 'POST',
          body: JSON.stringify(payload)
        });
        document.getElementById('handoff-form').reset();
        await loadMemory();
        showToast('跨会话交接已保存到记忆库', 'success');
      } catch (err) {
        if (feedback) {
          feedback.hidden = false;
          feedback.className = 'inline-alert is-error';
          feedback.textContent = '保存交接失败：' + err.message;
        }
        showToast('保存交接失败：' + err.message, 'error');
      } finally {
        setButtonBusy(btn, false);
      }
    });

    // Assistant Chat quick chips & composer
    document.querySelector('.quick-chips').addEventListener('click', function (e) {
      const chip = e.target.closest('[data-prompt]');
      if (!chip) return;
      sendChatMessage(chip.getAttribute('data-prompt'));
    });

    document.getElementById('chat-stream').addEventListener('click', function (e) {
      const btn = e.target.closest('[data-chat-action]');
      if (!btn) return;
      const parts = btn.getAttribute('data-chat-action').split(':');
      const msg = state.chatMessages.find(function (m) { return m.id === parts[0]; });
      if (!msg) return;
      const act = msg.actions[Number(parts[1])];
      if (!act) return;
      if (act.type === 'open_task' && act.task_id) {
        openTaskDrawer(act.task_id);
      } else if (act.type === 'view_fleet') {
        switchView('fleet');
      } else if (act.type === 'view_tasks') {
        switchView('tasks');
      } else if (act.type === 'view_memory') {
        switchView('memory');
      }
    });

    const chatInput = document.getElementById('chat-input');
    const chatForm = document.getElementById('chat-form');
    const chatFileInput = document.getElementById('chat-file-input');
    const attachBtn = document.getElementById('btn-chat-attach');
    const pendingTray = document.getElementById('chat-pending-attachments');

    attachBtn.addEventListener('click', function () {
      chatFileInput.click();
    });

    chatFileInput.addEventListener('change', function () {
      if (chatFileInput.files && chatFileInput.files.length > 0) {
        handleAttachmentFiles(chatFileInput.files, 'picker');
      }
      chatFileInput.value = '';
    });

    pendingTray.addEventListener('click', function (e) {
      const rmBtn = e.target.closest('[data-remove-attachment]');
      if (!rmBtn) return;
      const idx = Number(rmBtn.getAttribute('data-remove-attachment'));
      if (Number.isInteger(idx) && idx >= 0 && idx < state.pendingAttachments.length) {
        state.pendingAttachments.splice(idx, 1);
        renderPendingAttachments();
      }
    });

    chatInput.addEventListener('paste', function (e) {
      const cd = e.clipboardData;
      if (!cd) return;
      const imageFiles = [];
      if (cd.items && cd.items.length > 0) {
        for (let i = 0; i < cd.items.length; i++) {
          const item = cd.items[i];
          if (item && item.kind === 'file' && String(item.type || '').toLowerCase().startsWith('image/')) {
            const f = item.getAsFile();
            if (f) imageFiles.push(f);
          }
        }
      } else if (cd.files && cd.files.length > 0) {
        for (let j = 0; j < cd.files.length; j++) {
          const f = cd.files[j];
          if (f && String(f.type || '').toLowerCase().startsWith('image/')) {
            imageFiles.push(f);
          }
        }
      }
      if (imageFiles.length > 0) {
        e.preventDefault();
        handleAttachmentFiles(imageFiles, 'paste');
      }
    });

    chatForm.addEventListener('dragenter', function (e) {
      const types = e.dataTransfer && e.dataTransfer.types ? Array.from(e.dataTransfer.types) : [];
      if (types.includes('Files')) {
        e.preventDefault();
        chatForm.classList.add('is-dragover');
      }
    });

    chatForm.addEventListener('dragover', function (e) {
      const types = e.dataTransfer && e.dataTransfer.types ? Array.from(e.dataTransfer.types) : [];
      if (types.includes('Files')) {
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
        chatForm.classList.add('is-dragover');
      }
    });

    chatForm.addEventListener('dragleave', function (e) {
      if (!e.relatedTarget || !chatForm.contains(e.relatedTarget)) {
        chatForm.classList.remove('is-dragover');
      }
    });

    chatForm.addEventListener('drop', function (e) {
      e.preventDefault();
      chatForm.classList.remove('is-dragover');
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        handleAttachmentFiles(e.dataTransfer.files, 'drop');
      }
    });

    chatInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        const text = chatInput.value;
        if ((text.trim() || state.pendingAttachments.length > 0) && !state.chatBusy) {
          chatInput.value = '';
          sendChatMessage(text);
        }
      }
    });

    chatForm.addEventListener('submit', function (e) {
      e.preventDefault();
      const text = chatInput.value;
      if ((text.trim() || state.pendingAttachments.length > 0) && !state.chatBusy) {
        chatInput.value = '';
        sendChatMessage(text);
      }
    });

    window.addEventListener('resize', syncBackdrop);
  }

  // ---------- Boot ----------

  function init() {
    mountStaticIcons();
    bindEvents();
    renderChatStream();
    loadSnapshot(false);
    connectSSE();
  }

  window.CockpitUI = {
    showToast: showToast,
    safeRender: safeRender,
    refreshSnapshot: refreshSnapshot
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
