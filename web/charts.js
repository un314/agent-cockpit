'use strict';

(function (global) {
  const STAGE_PROGRESS_MAP = {
    queued: 10,
    pending_approval: 25,
    in_progress: 55,
    review: 85,
    blocked: 40,
    delivered: 100,
    cancelled: 0,
    archived: 0
  };

  const PIPELINE_STAGES = [
    { key: 'queued', label: '建档', color: 'var(--stage-queued)' },
    { key: 'pending_approval', label: '审批', color: 'var(--stage-approval)' },
    { key: 'in_progress', label: '执行', color: 'var(--stage-running)' },
    { key: 'review', label: '验收', color: 'var(--stage-review)' },
    { key: 'blocked', label: '阻塞', color: 'var(--stage-blocked)' },
    { key: 'delivered', label: '交付', color: 'var(--stage-delivered)' }
  ];

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function normalizeStatus(raw) {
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

  function truncateText(text, maxLen) {
    const clean = String(text || '')
      .replace(/\s+/g, ' ')
      .trim();
    if (!clean) return '';
    if (clean.length <= maxLen) return clean;
    return clean.slice(0, Math.max(1, maxLen - 1)).trim() + '…';
  }

  function formatIdleDuration(minutes) {
    if (!Number.isFinite(minutes) || minutes < 1) return '刚刚';
    if (minutes < 60) return Math.round(minutes) + ' 分钟';
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return hours + ' 小时';
    const days = Math.floor(hours / 24);
    return days + ' 天';
  }

  function getMinutesSinceUpdate(task) {
    const ts = task && (task.updated_at || task.ts || task.created_at);
    if (!ts) return 0;
    const ms = Date.parse(ts);
    if (!Number.isFinite(ms)) return 0;
    const diff = (Date.now() - ms) / 60000;
    return diff > 0 ? diff : 0;
  }

  function extractPurpose(task) {
    if (!task) return '暂无目的说明';
    const candidates = [task.purpose, task.summary, task.notes, task.note, task.description];

    if (Array.isArray(task.history)) {
      for (let i = task.history.length - 1; i >= 0; i--) {
        const entry = task.history[i];
        if (entry && entry.note && String(entry.note).trim()) {
          candidates.push(entry.note);
          break;
        }
      }
    }

    if (Array.isArray(task.checklist) && task.checklist.length > 0) {
      const first = task.checklist[0];
      const text = typeof first === 'string' ? first : (first && (first.text || first.label || first.title));
      if (text) candidates.push('首项：' + text);
    }

    for (let i = 0; i < candidates.length; i++) {
      const val = truncateText(candidates[i], 55);
      if (val) return val;
    }
    return '按标准工作流推进';
  }

  function computeImportanceMeta(task) {
    const status = normalizeStatus(task && task.status);
    const risk = String((task && (task.risk || task.risk_level)) || 'L1').toUpperCase();
    const checklistLen = Array.isArray(task && task.checklist) ? task.checklist.length : 0;

    let level = 'normal';
    let label = '常规';
    let shortLabel = '常';
    let baseScore = 1;
    let badgeClass = 'is-normal';

    if (risk === 'L3') {
      level = 'high';
      label = '高优先级';
      shortLabel = '高';
      baseScore = 3;
      badgeClass = 'is-high';
    } else if (risk === 'L2') {
      level = 'medium';
      label = '中优先级';
      shortLabel = '中';
      baseScore = 2;
      badgeClass = 'is-medium';
    }

    let boost = 0;
    if (status === 'blocked') {
      boost += 1.5;
      if (level === 'normal') {
        level = 'medium';
        label = '阻塞关注';
      }
    } else if (status === 'pending_approval') {
      boost += 0.6;
    }

    const checklistBonus = Math.min(checklistLen, 6) * 0.15;
    const score = Number((baseScore + boost + checklistBonus).toFixed(2));

    return {
      level: level,
      label: label,
      shortLabel: shortLabel,
      risk: risk,
      score: score,
      badgeClass: badgeClass,
      isBlocked: status === 'blocked'
    };
  }

  function computeProgressPct(task, status) {
    const checklist = Array.isArray(task && task.checklist) ? task.checklist : [];
    if (checklist.length > 0) {
      let done = 0;
      for (let i = 0; i < checklist.length; i++) {
        const item = checklist[i];
        if (item && (item.done || item.checked)) done++;
      }
      return Math.round((done / checklist.length) * 100);
    }
    return Object.prototype.hasOwnProperty.call(STAGE_PROGRESS_MAP, status)
      ? STAGE_PROGRESS_MAP[status]
      : 10;
  }

  function findHandEntry(pools, handId) {
    if (!pools || !handId) return null;
    const hands = pools.hands;
    if (Array.isArray(hands)) {
      return hands.find(function (h) {
        return h && (h.id === handId || h.name === handId);
      }) || null;
    }
    if (hands && typeof hands === 'object' && hands[handId]) {
      return Object.assign({ id: handId }, hands[handId]);
    }
    return null;
  }

  function computeTaskInsights(task, allTasks, pools) {
    const safeTask = task || {};
    const list = Array.isArray(allTasks) ? allTasks : [];
    const status = normalizeStatus(safeTask.status);
    const isActive = status !== 'delivered' && status !== 'archived';
    const importance = computeImportanceMeta(safeTask);
    const progressPct = computeProgressPct(safeTask, status);
    const purpose = extractPurpose(safeTask);

    // Weight percentage within active tasks (or non-archived tasks if current task is delivered)
    let cohort = list.filter(function (t) {
      const s = normalizeStatus(t && t.status);
      return s !== 'delivered' && s !== 'archived';
    });
    if (!isActive || cohort.length === 0) {
      cohort = list.filter(function (t) {
        return normalizeStatus(t && t.status) !== 'archived';
      });
    }
    if (cohort.length === 0) {
      cohort = list;
    }

    let weightPct = 0;
    if (status !== 'archived' && cohort.length > 0) {
      let totalScore = 0;
      for (let i = 0; i < cohort.length; i++) {
        totalScore += computeImportanceMeta(cohort[i]).score;
      }
      if (totalScore > 0) {
        weightPct = Math.max(1, Math.min(100, Math.round((importance.score / totalScore) * 100)));
      }
    }

    // Impact / blocking factors
    const factors = [];
    if (status === 'blocked') {
      factors.push({
        code: 'blocked',
        label: '状态阻塞',
        severity: 'error'
      });
    } else if (status === 'pending_approval') {
      factors.push({
        code: 'pending_approval',
        label: '待拍板审批',
        severity: 'warning'
      });
    }

    const reworkRounds = Number(safeTask.rework_rounds || 0);
    if (reworkRounds > 0) {
      factors.push({
        code: 'rework',
        label: '返工 ' + reworkRounds + ' 次',
        severity: 'warning'
      });
    }

    const handEntry = findHandEntry(pools, safeTask.hand);
    if (handEntry && handEntry.enabled === false) {
      factors.push({
        code: 'hand_disabled',
        label: '执行手 ' + (handEntry.label || safeTask.hand) + ' 已停用',
        severity: 'error'
      });
    }

    const idleMinutes = getMinutesSinceUpdate(safeTask);
    if (isActive && idleMinutes > 20) {
      const idleLabel = formatIdleDuration(idleMinutes);
      factors.push({
        code: 'stale',
        label: '静默 ' + idleLabel,
        severity: idleMinutes >= 180 ? 'error' : 'warning',
        minutes: Math.round(idleMinutes)
      });
    }

    // ETA / progress prediction text
    let etaText = '';
    if (status === 'delivered') {
      etaText = '已交付';
    } else if (status === 'archived') {
      etaText = '已归档';
    } else if (status === 'blocked') {
      etaText = '阻塞中 · 需人工解除';
    } else if (status === 'pending_approval') {
      etaText = '待拍板 · 审批后推进';
    } else if (idleMinutes >= 120) {
      etaText = '已静默 ' + formatIdleDuration(idleMinutes) + ' · 需核查';
    } else if (status === 'review') {
      etaText = '待验收 · 接近完成';
    } else if (status === 'in_progress') {
      etaText = '推进中 · 进度 ' + progressPct + '%';
    } else {
      etaText = '已建档 · 等待调度';
    }

    return {
      purpose: purpose,
      importance: importance,
      weightPct: weightPct,
      progressPct: progressPct,
      factors: factors,
      etaText: etaText,
      idleMinutes: Math.round(idleMinutes)
    };
  }

  function renderDonutChart(items, opts) {
    const options = opts || {};
    const size = Number(options.size) || 124;
    const centerValue = options.centerValue != null ? String(options.centerValue) : '0';
    const centerLabel = options.centerLabel != null ? String(options.centerLabel) : '总计';
    const list = Array.isArray(items) ? items : [];

    let total = 0;
    for (let i = 0; i < list.length; i++) {
      const v = Number(list[i] && list[i].value) || 0;
      if (v > 0) total += v;
    }

    const cx = size / 2;
    const cy = size / 2;
    const strokeWidth = Math.max(12, Math.round(size * 0.14));
    const r = (size - strokeWidth) / 2 - 2;
    const circumference = 2 * Math.PI * r;

    const nonZero = list.filter(function (it) {
      return (Number(it && it.value) || 0) > 0;
    });

    let segmentsSvg = '';
    if (total === 0 || nonZero.length === 0) {
      segmentsSvg =
        '<circle class="donut-track" cx="' + cx + '" cy="' + cy + '" r="' + r.toFixed(2) +
        '" fill="none" stroke="var(--border-subtle)" stroke-width="' + strokeWidth + '"></circle>';
    } else {
      segmentsSvg =
        '<circle class="donut-track" cx="' + cx + '" cy="' + cy + '" r="' + r.toFixed(2) +
        '" fill="none" stroke="var(--bg-subtle)" stroke-width="' + strokeWidth + '"></circle>';

      let accLen = 0;
      const gap = nonZero.length > 1 ? 1.8 : 0;
      for (let i = 0; i < nonZero.length; i++) {
        const it = nonZero[i];
        const val = Number(it.value) || 0;
        const rawLen = (val / total) * circumference;
        const segLen = Math.max(2, rawLen - gap);
        const offset = -accLen;
        accLen += rawLen;

        segmentsSvg +=
          '<circle cx="' + cx + '" cy="' + cy + '" r="' + r.toFixed(2) + '"' +
          ' fill="none"' +
          ' stroke="' + escapeHtml(it.color || 'var(--accent-primary)') + '"' +
          ' stroke-width="' + strokeWidth + '"' +
          ' stroke-dasharray="' + segLen.toFixed(2) + ' ' + circumference.toFixed(2) + '"' +
          ' stroke-dashoffset="' + offset.toFixed(2) + '"' +
          ' stroke-linecap="butt"' +
          ' transform="rotate(-90 ' + cx + ' ' + cy + ')">' +
          '<title>' + escapeHtml(it.label || '') + ': ' + val + '</title>' +
          '</circle>';
      }
    }

    const svgHtml =
      '<div class="donut-svg-box" style="width:' + size + 'px;height:' + size + 'px;">' +
      '<svg class="donut-svg" width="' + size + '" height="' + size + '" viewBox="0 0 ' + size + ' ' + size + '" role="img" aria-label="' + escapeHtml(centerLabel + ' ' + centerValue) + '">' +
      segmentsSvg +
      '</svg>' +
      '<div class="donut-center">' +
      '<span class="donut-center-val tabular">' + escapeHtml(centerValue) + '</span>' +
      '<span class="donut-center-lbl">' + escapeHtml(centerLabel) + '</span>' +
      '</div>' +
      '</div>';

    let legendHtml = '';
    if (list.length === 0 || total === 0) {
      legendHtml = '<div class="viz-empty">暂无统计数据</div>';
    } else {
      legendHtml =
        '<ul class="donut-legend">' +
        list
          .map(function (it) {
            const val = Number(it && it.value) || 0;
            const pct = total > 0 ? Math.round((val / total) * 100) : 0;
            return (
              '<li class="donut-legend-item' + (val === 0 ? ' is-zero' : '') + '">' +
              '<span class="donut-legend-left">' +
              '<span class="donut-dot" style="background:' + escapeHtml(it.color || 'var(--accent-primary)') + '"></span>' +
              '<span class="donut-legend-label" title="' + escapeHtml(it.label || '') + '">' + escapeHtml(it.label || '') + '</span>' +
              '</span>' +
              '<span class="donut-legend-right tabular">' +
              '<strong>' + val + '</strong>' +
              '<span class="donut-legend-pct">' + pct + '%</span>' +
              '</span>' +
              '</li>'
            );
          })
          .join('') +
        '</ul>';
    }

    return '<div class="donut-wrap">' + svgHtml + legendHtml + '</div>';
  }

  function renderHorizontalBars(items, opts) {
    const options = opts || {};
    const emptyText = options.emptyText || '暂无分布数据';
    const maxItems = Number(options.maxItems) || 8;
    const list = Array.isArray(items) ? items.slice(0, maxItems) : [];

    if (list.length === 0) {
      return '<div class="viz-empty">' + escapeHtml(emptyText) + '</div>';
    }

    let computedMax = 0;
    for (let i = 0; i < list.length; i++) {
      const v = Number(list[i].value) || 0;
      const m = Number(list[i].max) || 0;
      if (m > computedMax) computedMax = m;
      if (v > computedMax) computedMax = v;
    }
    if (computedMax <= 0) computedMax = 1;

    return (
      '<div class="hbar-list">' +
      list
        .map(function (it) {
          const val = Number(it.value) || 0;
          const pct = it.pct != null
            ? Math.max(0, Math.min(100, Number(it.pct) || 0))
            : Math.max(0, Math.min(100, Math.round((val / (Number(it.max) || computedMax)) * 100)));
          const display = it.displayValue != null ? String(it.displayValue) : String(val);
          const color = it.color || 'var(--accent-primary)';
          const badge = it.badge ? '<span class="hbar-badge">' + escapeHtml(it.badge) + '</span>' : '';
          const sub = it.subLabel ? '<span class="hbar-sub">' + escapeHtml(it.subLabel) + '</span>' : '';
          const barWidth = val > 0 ? Math.max(pct, 4) : 0;

          return (
            '<div class="hbar-row">' +
            '<div class="hbar-head">' +
            '<div class="hbar-label-group">' +
            '<span class="hbar-label" title="' + escapeHtml(it.label || '') + '">' + escapeHtml(it.label || '') + '</span>' +
            badge +
            sub +
            '</div>' +
            '<span class="hbar-value tabular">' + escapeHtml(display) + '</span>' +
            '</div>' +
            '<div class="hbar-track" role="progressbar" aria-valuenow="' + pct + '" aria-valuemin="0" aria-valuemax="100">' +
            '<div class="hbar-fill" style="width:' + barWidth + '%;background:' + escapeHtml(color) + ';"></div>' +
            '</div>' +
            '</div>'
          );
        })
        .join('') +
      '</div>'
    );
  }

  function renderPipelineBar(stageCounts) {
    const input = stageCounts || {};
    const counts = input.counts && typeof input.counts === 'object' ? input.counts : input;
    const activeFilter = input.activeFilter || 'all';

    let total = 0;
    for (let i = 0; i < PIPELINE_STAGES.length; i++) {
      const st = PIPELINE_STAGES[i];
      total += Number(counts[st.key]) || 0;
    }

    const blockedCount = Number(counts.blocked) || 0;
    const approvalCount = Number(counts.pending_approval) || 0;
    const deliveredCount = Number(counts.delivered) || 0;
    const activeCount = Math.max(0, total - deliveredCount);

    let healthHtml = '';
    if (total === 0) {
      healthHtml = '<span class="pipeline-health is-muted">暂无任务流转</span>';
    } else if (blockedCount > 0) {
      healthHtml = '<span class="pipeline-health is-error">存在 ' + blockedCount + ' 项阻塞任务</span>';
    } else if (approvalCount > 0) {
      healthHtml = '<span class="pipeline-health is-warning">有 ' + approvalCount + ' 项待拍板审批</span>';
    } else {
      healthHtml = '<span class="pipeline-health is-ok">流转顺畅 · 活跃 ' + activeCount + ' 项</span>';
    }

    let trackSegments = '';
    if (total === 0) {
      trackSegments = '<div class="pipeline-seg-empty"></div>';
    } else {
      trackSegments = PIPELINE_STAGES.map(function (st) {
        const c = Number(counts[st.key]) || 0;
        if (c <= 0) return '';
        const pct = ((c / total) * 100).toFixed(2);
        return (
          '<button type="button" class="pipeline-seg' + (activeFilter === st.key ? ' is-selected' : '') + '"' +
          ' data-pipeline-status="' + escapeHtml(st.key) + '"' +
          ' style="flex:' + c + ' 1 0%;background:' + st.color + ';"' +
          ' title="' + escapeHtml(st.label + '：' + c + ' 项 (' + Math.round((c / total) * 100) + '%)') + '"' +
          ' aria-label="筛选' + escapeHtml(st.label) + '任务">' +
          '</button>'
        );
      }).join('');
    }

    const allPill =
      '<button type="button" class="pipeline-pill' + (activeFilter === 'all' ? ' is-active' : '') + '" data-pipeline-status="all">' +
      '<span>全部</span>' +
      '<span class="pipeline-pill-count tabular">' + total + '</span>' +
      '</button>';

    const stagePills = PIPELINE_STAGES.map(function (st) {
      const c = Number(counts[st.key]) || 0;
      return (
        '<button type="button" class="pipeline-pill' +
        (activeFilter === st.key ? ' is-active' : '') +
        (c === 0 ? ' is-empty' : '') +
        '" data-pipeline-status="' + escapeHtml(st.key) + '">' +
        '<span class="pipeline-dot" style="background:' + st.color + ';"></span>' +
        '<span>' + escapeHtml(st.label) + '</span>' +
        '<span class="pipeline-pill-count tabular">' + c + '</span>' +
        '</button>'
      );
    }).join('');

    return (
      '<div class="pipeline-wrap">' +
      '<div class="pipeline-top">' +
      '<div class="pipeline-title-group">' +
      '<span class="pipeline-title">阶段流转分布</span>' +
      '<span class="pipeline-total tabular">共 ' + total + ' 项</span>' +
      '</div>' +
      healthHtml +
      '</div>' +
      '<div class="pipeline-bar" role="group" aria-label="任务阶段比例条">' + trackSegments + '</div>' +
      '<div class="pipeline-pills" role="group" aria-label="点击胶囊按阶段筛选">' + allPill + stagePills + '</div>' +
      '</div>'
    );
  }

  function getProgressColor(status, factors) {
    if (status === 'blocked') return 'var(--stage-blocked)';
    if (status === 'delivered') return 'var(--stage-delivered)';
    if (status === 'review') return 'var(--stage-review)';
    if (status === 'pending_approval') return 'var(--stage-approval)';
    if (factors && factors.some(function (f) { return f.severity === 'error'; })) {
      return 'var(--stage-blocked)';
    }
    return 'var(--stage-running)';
  }

  function renderTaskProgressTable(tasks, pools) {
    const list = Array.isArray(tasks) ? tasks : [];
    const active = list.filter(function (t) {
      const s = normalizeStatus(t && t.status);
      return s !== 'delivered' && s !== 'archived';
    });

    const displayList = active.length > 0
      ? active
      : list.filter(function (t) { return normalizeStatus(t && t.status) !== 'archived'; });

    if (displayList.length === 0) {
      return '<div class="viz-empty">当前暂无进行中或待处理任务</div>';
    }

    // Sort: blocked first, then high importance, then lower progress / active
    const sorted = displayList.slice().sort(function (a, b) {
      const ia = computeTaskInsights(a, list, pools);
      const ib = computeTaskInsights(b, list, pools);
      return ib.importance.score - ia.importance.score;
    });

    const rowsHtml = sorted
      .slice(0, 6)
      .map(function (t) {
        const status = normalizeStatus(t.status);
        const ins = computeTaskInsights(t, list, pools);
        const barColor = getProgressColor(status, ins.factors);

        let factorHtml = '<span class="factor-chip is-clear">无阻塞</span>';
        if (ins.factors.length > 0) {
          factorHtml = ins.factors
            .slice(0, 2)
            .map(function (f) {
              return (
                '<span class="factor-chip is-' + escapeHtml(f.severity) + '">' +
                escapeHtml(f.label) +
                '</span>'
              );
            })
            .join('');
        }

        return (
          '<button type="button" class="task-insight-row" data-open-task="' + escapeHtml(t.id) + '">' +
          '<div class="task-insight-head">' +
          '<span class="task-insight-title" title="' + escapeHtml(t.title) + '">' + escapeHtml(t.title) + '</span>' +
          '<div class="task-insight-badges">' +
          '<span class="importance-chip ' + escapeHtml(ins.importance.badgeClass) + '">' + escapeHtml(ins.importance.shortLabel) + '·' + escapeHtml(ins.importance.risk) + '</span>' +
          '<span class="weight-chip tabular" title="工作量权重占比">占 ' + ins.weightPct + '%</span>' +
          '</div>' +
          '</div>' +
          '<div class="task-insight-purpose" title="' + escapeHtml(ins.purpose) + '">' + escapeHtml(ins.purpose) + '</div>' +
          '<div class="task-insight-bar">' +
          '<div class="task-insight-track">' +
          '<div class="task-insight-fill" style="width:' + Math.max(ins.progressPct, 4) + '%;background:' + barColor + ';"></div>' +
          '</div>' +
          '<span class="task-insight-pct tabular">' + ins.progressPct + '%</span>' +
          '</div>' +
          '<div class="task-insight-foot">' +
          '<span class="task-insight-eta">' + escapeHtml(ins.etaText) + '</span>' +
          '<div class="task-insight-factors">' + factorHtml + '</div>' +
          '</div>' +
          '</button>'
        );
      })
      .join('');

    const footerNote = sorted.length > 6
      ? '<div class="viz-more-note">仅显示权重最高的 6 项（共 ' + sorted.length + ' 项）</div>'
      : '';

    return '<div class="task-insight-list">' + rowsHtml + '</div>' + footerNote;
  }

  global.CockpitCharts = {
    computeTaskInsights: computeTaskInsights,
    renderDonutChart: renderDonutChart,
    renderHorizontalBars: renderHorizontalBars,
    renderPipelineBar: renderPipelineBar,
    renderTaskProgressTable: renderTaskProgressTable
  };
})(window);
