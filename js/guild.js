(function () {
  'use strict';

  const state = window.state;
  const GraphShared = window.GraphShared;
  const GUILD_PREFIX = 'ESI';

  const _userRoles = (window.state && window.state.user && window.state.user.roles) || [];
  const canClear = _userRoles.includes('1396112289832243282') || _userRoles.includes('554514823191199747');

  function themedPath(path) {
    var api = window.ThemeImages;
    return (api && typeof api.resolvePath === 'function') ? api.resolvePath(path) : path;
  }

  function themedKey(key, fallbackPath) {
    var api = window.ThemeImages;
    if (api && typeof api.resolveKey === 'function') return api.resolveKey(key, fallbackPath);
    return themedPath(fallbackPath || '');
  }

  // preload guild levels + territories (cached for offline)
  DataCache.cachedFetch('/api/guild/levels').then(function (r) { window.guildLevels = r.data; }).catch(function () {});
  DataCache.cachedFetch('/api/guild/territories').then(function (r) { window.guildTerritories = r.data; }).catch(function () {});

  /* graph config */
  const guildGraphState = { data: null, compareData: null, compareUsername: null, compareLoading: false, graphReady: false, compareCache: {}, debugLogged: false, compareDebugLogged: {}, memberLookup: {} };
  const GUILD_GRAPH_METRICS = [
    { key: 'playerCount',  label: 'Active Players',  decimals: 0 },
    { key: 'wars',         label: 'Wars',            decimals: 0 },
    { key: 'guildRaids',   label: 'Guild Raids',     decimals: 0 },
    { key: 'newMembers',   label: 'New Members',     decimals: 0 },
    { key: 'totalMembers', label: 'Total Members',   decimals: 0 },
  ];
  const GUILD_COMPARE_METRICS = [
    { key: 'wars',       label: 'Wars',        decimals: 0 },
    { key: 'guildRaids', label: 'Guild Raids',  decimals: 0 },
  ];
  const GUILD_OVERFLOW_KEY = 'overflowMembers';
  const GUILD_QUEUE_METRIC = { key: 'queueMembers', label: 'Queue', decimals: 0 };
  var GUILD_OVERFLOW_COLOR = null;
  const METRICS_DEBUG_ENABLED = /^(1|true|yes|on)$/i.test(
    (new URLSearchParams(window.location.search).get('metricsDebug') || '').trim()
  );

  const MAX_METRICS = 3;

  /* apply settings defaults */
  var _guildDefaultMetric = (window.esiSettings && window.esiSettings.get('guildDefaultMetric')) || 'playerCount';
  var _guildDefaultRange  = (window.esiSettings && window.esiSettings.get('guildDefaultRange'))  || 30;
  _guildDefaultRange = Math.max(2, Math.min(60, parseInt(_guildDefaultRange, 10) || 30));
  var _guildInitMetric = (GUILD_GRAPH_METRICS.some(m => m.key === _guildDefaultMetric)) ? _guildDefaultMetric : 'playerCount';

  const guildGraph = {
    metrics:          [_guildInitMetric],
    days:             _guildDefaultRange,
    canvas:           document.getElementById('guildGraphCanvas'),
    range:            document.getElementById('guildGraphRange'),
    daysLbl:          document.getElementById('guildGraphDaysLabel'),
    rowsWrap:         document.getElementById('guildGraphMetricRows'),
    addBtn:           document.getElementById('guildBtnAddMetric'),
    legendWrap:       document.getElementById('guildGraphLegend'),
    summaryWrap:      document.getElementById('guildGraphSummaries'),
    compareTrigger:   document.getElementById('guildCompareTrigger'),
    compareInputArea: document.getElementById('guildCompareInputArea'),
    compareInput:     document.getElementById('guildComparePlayerInput'),
    compareClearBtn:  document.getElementById('guildBtnCompareClear'),
    comparePill:      document.getElementById('guildComparePill'),
    comparePillName:  document.getElementById('guildComparePillName'),
    compareStatus:    document.getElementById('guildCompareStatus'),
    hoverModel:       null,
    selectedDayOffset: null,
  };
  function getGuildMetricConfig(metricKey) {
    if (metricKey === GUILD_QUEUE_METRIC.key) return GUILD_QUEUE_METRIC;
    return GUILD_GRAPH_METRICS.find(m => m.key === metricKey) || GUILD_COMPARE_METRICS.find(m => m.key === metricKey) || null;
  }

  function formatGuildGraphValue(metricKey, value) {
    if (!Number.isFinite(value)) return 'N/A';
    const metric = getGuildMetricConfig(metricKey);
    if (!metric) return Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });
    if (metric.decimals > 0) {
      return Number(value).toLocaleString(undefined, {
        minimumFractionDigits: metric.decimals,
        maximumFractionDigits: metric.decimals,
      });
    }
    const rounded = Math.round(value);
    if (Math.abs(value - rounded) < 0.001) return rounded.toLocaleString();
    return Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function ensureGuildGraphTooltip(canvas) {
    return GraphShared.ensureTooltip(canvas);
  }

  function ensureGuildGraphHoverGuides(canvas) {
    return GraphShared.ensureHoverGuides(canvas);
  }

  function hideGuildGraphHoverGuides(guides) {
    GraphShared.hideHoverGuides(guides);
  }

  function updateGuildGraphHoverGuides(guides, model, hoverPoint) {
    GraphShared.updateHoverGuides(guides, model, hoverPoint);
  }

  function resolveGuildGraphSelectedIndex(dayOffset, maxLen) {
    return GraphShared.resolveSelectedIndex(dayOffset, maxLen);
  }

  function updateGuildGraphPinnedGuide(guides, model) {
    return GraphShared.updatePinnedGuide(guides, model, guildGraph.selectedDayOffset);
  }

  function positionGuildGraphTooltip(tooltip, wrap, x, y) {
    GraphShared.positionTooltip(tooltip, wrap, x, y);
  }

  function initGuildGraphHover() {
    const canvas = guildGraph.canvas;
    if (!canvas) return;
    const tooltip = ensureGuildGraphTooltip(canvas);
    const guides = ensureGuildGraphHoverGuides(canvas);

    function hideHover() {
      tooltip.style.display = 'none';
      hideGuildGraphHoverGuides(guides);
    }

    canvas.addEventListener('mouseleave', hideHover);
    canvas.addEventListener('mousemove', function (e) {
      const model = guildGraph.hoverModel;
      if (!model || !model.series.length) { hideHover(); return; }

      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;

      const inPlot =
        mx >= model.pad.left &&
        mx <= model.pad.left + model.plotW &&
        my >= model.pad.top &&
        my <= model.pad.top + model.plotH;
      if (!inPlot) { hideHover(); return; }

      const maxLen = Math.max(1, model.maxLen || 1);
      let hoverIndex = 0;
      if (maxLen > 1) {
        hoverIndex = Math.round(((mx - model.pad.left) / model.plotW) * (maxLen - 1));
        hoverIndex = Math.max(0, Math.min(maxLen - 1, hoverIndex));
      }
      const hoverX = model.pad.left + (maxLen === 1 ? model.plotW / 2 : (hoverIndex / (maxLen - 1)) * model.plotW);
      updateGuildGraphHoverGuides(guides, model, { index: hoverIndex, x: hoverX });

      const rows = [];
      model.series.forEach(series => {
        const p = series.points[hoverIndex];
        if (!p) return;
        const metric = getGuildMetricConfig(series.key);
        const metricLabel = metric ? metric.label : series.key;
        const playerLabel = series.player ? series.player : null;
        let displayValue = p.value;
        if (series.key === GUILD_QUEUE_METRIC.key) {
          const totalData = guildGraphState.data.totalMembers
            ? guildGraphState.data.totalMembers.slice(60 - guildGraph.days)
            : [];
          const base = totalData[hoverIndex];
          if (Number.isFinite(base)) displayValue = Math.max(0, p.value - base);
        }
        rows.push({
          label: playerLabel ? `${metricLabel} · ${playerLabel}` : metricLabel,
          value: formatGuildGraphValue(series.key, displayValue),
          color: series.color,
          dashed: series.dashed,
        });
      });

      if (!rows.length) {
        tooltip.style.display = 'none';
        hideGuildGraphHoverGuides(guides);
        return;
      }

      tooltip.innerHTML = rows.map(r => `
      <div class="graph-hover-row">
        <span class="graph-hover-swatch" style="background:${r.color};${r.dashed ? 'opacity:0.5' : ''}"></span>
        <span class="graph-hover-label">${r.label}</span>
        <span class="graph-hover-value">${r.value}</span>
      </div>`).join('');
      tooltip.style.display = 'block';
      const offsetX = Number.isFinite(model.canvasOffsetX) ? model.canvasOffsetX : 0;
      const offsetY = Number.isFinite(model.canvasOffsetY) ? model.canvasOffsetY : 0;
      positionGuildGraphTooltip(tooltip, guides.wrap, mx + offsetX, my + offsetY);
    });
    canvas.addEventListener('click', function (e) {
      const model = guildGraph.hoverModel;
      if (!model || !model.series.length) return;

      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;

      const inPlot =
        mx >= model.pad.left &&
        mx <= model.pad.left + model.plotW &&
        my >= model.pad.top &&
        my <= model.pad.top + model.plotH;
      if (!inPlot) return;

      const maxLen = Math.max(1, model.maxLen || 1);
      let selectedIndex = 0;
      if (maxLen > 1) {
        selectedIndex = Math.round(((mx - model.pad.left) / model.plotW) * (maxLen - 1));
        selectedIndex = Math.max(0, Math.min(maxLen - 1, selectedIndex));
      }
      const selectedOffset = Math.max(0, (maxLen - 1) - selectedIndex);
      guildGraph.selectedDayOffset = guildGraph.selectedDayOffset === selectedOffset ? null : selectedOffset;
      refreshGuildGraph();
    });
  }

  initGuildGraphHover();

  /* lazy load: only fetch when guild panel is first shown */
  const API_BASE = window.location.origin;

  function cacheGuildMetricsDebug(resp) {
    if (!resp || !resp.debug) return;
    const guildDebug = {
      intervals: Array.isArray(resp.debug.intervals) ? resp.debug.intervals : [],
      dailyGuildRaids: Array.isArray(resp.debug.dailyGuildRaids) ? resp.debug.dailyGuildRaids : [],
    };
    window.guildStatsDebugCache = guildDebug;
    window.playtimeDebugCache = window.playtimeDebugCache || {};
    window.playtimeDebugCache.guild = guildDebug;
    if (resp.debug.rules) window.playtimeDebugCache.rules = resp.debug.rules;
  }

  function cacheGuildCompareMetricsPayload(username, resp) {
    if (!username || !resp) return;
    const key = username.toLowerCase();
    const metrics = resp.metrics || {};
    const existing = (window.playtimeCache && window.playtimeCache[key]) || {};
    const pick = (next, prev) => (Array.isArray(next) && next.length) ? next : (Array.isArray(prev) ? prev : []);
    window.playtimeCache = window.playtimeCache || {};
    window.playtimeCache[key] = Object.assign({}, existing, {
      username: resp.username || existing.username || username,
      dates: pick(resp.playtimeDates, existing.dates),
      metricDates: pick(resp.metricDates, existing.metricDates),
      data: pick(metrics.playtime, existing.data),
      wars: pick(metrics.wars, existing.wars),
      guildRaids: pick(metrics.guildRaids, existing.guildRaids),
    });
  }

  function cacheGuildCompareMetricsDebug(username, resp) {
    if (!resp || !resp.debug || !username) return;
    const key = username.toLowerCase();
    window.playtimeDebugCache = window.playtimeDebugCache || {};
    window.playtimeDebugCache.members = window.playtimeDebugCache.members || {};
    window.playtimeDebugCache.members[key] = {
      guildRaids: Array.isArray(resp.debug.guildRaids) ? resp.debug.guildRaids : [],
    };
    if (resp.debug.rules) window.playtimeDebugCache.rules = resp.debug.rules;
  }

  function maybeLogGuildDebug() {
    if (!METRICS_DEBUG_ENABLED || guildGraphState.debugLogged) return;
    guildGraphState.debugLogged = true;
  }

  function maybeLogGuildCompareDebug(username) {
    if (!METRICS_DEBUG_ENABLED || !username) return;
    const key = username.toLowerCase();
    if (guildGraphState.compareDebugLogged[key]) return;
    guildGraphState.compareDebugLogged[key] = true;
  }
  let guildLoaded = false;
  var _guildStatsTotalsP = null;
  var _currentGuildQueue = null;
  var _guildQueueRefreshPending = false;

  const GUILD_VIEWS = ['global', 'logs', 'snipes', 'statistics'];
  let _activeGuildView = 'global';
  const GUILD_GLOBAL_LABEL_LONG = 'Global Data';
  const GUILD_GLOBAL_LABEL_SHORT = 'Global';
  const GUILD_STATS_LABEL_LONG = 'Statistics';
  const GUILD_STATS_LABEL_SHORT = 'Stats';
  const GUILD_LOGS_LABEL_LONG = 'Guild Logs';
  const GUILD_LOGS_LABEL_SHORT = 'Logs';
  let _guildViewLabelRaf = null;

  const guildStatsState = {
    loaded: false,
    loading: false,
    data: null,
    filterRanks: new Set(),
    // dates are 'YYYY-MM-DD' strings
    filterAfter:  '',
    filterBefore: '',
  };

  function applyGuildViewLabelCompaction() {
    const globalBtn = document.getElementById('guildViewGlobal');
    const statsBtn = document.getElementById('guildViewStatistics');
    const logsBtn = document.getElementById('guildViewLogs');
    const selector = (globalBtn && globalBtn.closest('.view-selector'))
      || (statsBtn && statsBtn.closest('.view-selector'))
      || (logsBtn && logsBtn.closest('.view-selector'));
    if (!selector) return;
    if (selector.clientWidth <= 0) return;
    if (globalBtn) globalBtn.textContent = GUILD_GLOBAL_LABEL_LONG;

    if (statsBtn) statsBtn.textContent = GUILD_STATS_LABEL_LONG;
    if (logsBtn) logsBtn.textContent = GUILD_LOGS_LABEL_LONG;

    const needsCompaction = function () {
      const selectorOverflowing = selector.scrollWidth > selector.clientWidth + 1;
      return selectorOverflowing || guildViewSelectorNeedsCompaction(selector);
    };
    if (globalBtn && isGuildViewButtonVisible(globalBtn) && needsCompaction()) {
      globalBtn.textContent = GUILD_GLOBAL_LABEL_SHORT;
    }
    if (logsBtn && isGuildViewButtonVisible(logsBtn) && needsCompaction()) {
      logsBtn.textContent = GUILD_LOGS_LABEL_SHORT;
    }
    if (statsBtn && isGuildViewButtonVisible(statsBtn) && needsCompaction()) {
      statsBtn.textContent = GUILD_STATS_LABEL_SHORT;
    }
  }

  function isGuildViewButtonVisible(button) {
    if (!button || button.offsetParent === null) return false;
    const style = window.getComputedStyle(button);
    return style.display !== 'none' && style.visibility !== 'hidden';
  }

  function measureGuildViewButtonOneLineWidth(button) {
    if (!button) return 0;
    const previousWhiteSpace = button.style.whiteSpace;
    button.style.whiteSpace = 'nowrap';
    const style = window.getComputedStyle(button);
    const borderX = (parseFloat(style.borderLeftWidth) || 0) + (parseFloat(style.borderRightWidth) || 0);
    const width = button.scrollWidth + borderX;
    button.style.whiteSpace = previousWhiteSpace;
    return width;
  }

  function guildViewSelectorNeedsCompaction(selector) {
    if (!selector || selector.clientWidth <= 0) return false;
    const buttons = Array.from(selector.querySelectorAll('.view-btn')).filter(isGuildViewButtonVisible);
    if (!buttons.length) return false;
    const selectorStyle = window.getComputedStyle(selector);
    const gap = parseFloat(selectorStyle.columnGap || selectorStyle.gap) || 0;
    let requiredWidth = 0;
    buttons.forEach(function (button, index) {
      requiredWidth += measureGuildViewButtonOneLineWidth(button);
      if (index > 0) requiredWidth += gap;
    });
    return requiredWidth > selector.clientWidth + 1;
  }

  function scheduleGuildViewLabelCompaction() {
    if (_guildViewLabelRaf != null) cancelAnimationFrame(_guildViewLabelRaf);
    _guildViewLabelRaf = requestAnimationFrame(function () {
      _guildViewLabelRaf = null;
      applyGuildViewLabelCompaction();
    });
  }

  function tryLoad() {
    if (!guildLoaded) loadGuild();
  }

  // If page starts on #guild
  if (document.getElementById('panel-guild').classList.contains('active')) {
    tryLoad();
  }

  document.querySelector('[data-panel="guild"]').addEventListener('click', () => {
    setTimeout(tryLoad, 0);
  });

  /* redraw when the panel becomes visible (canvas is 0-width while hidden) */
  new MutationObserver(function () {
    if (document.getElementById('panel-guild').classList.contains('active') && guildGraphState.data) {
      refreshGuildGraph();
    }
    if (document.getElementById('panel-guild').classList.contains('active')) {
      scheduleGuildViewLabelCompaction();
      refreshGuildQueue();
    }
  }).observe(document.getElementById('panel-guild'), { attributes: true, attributeFilter: ['class'] });

  function refreshGuildQueue() {
    if (!guildLoaded || document.hidden || _guildQueueRefreshPending ||
        !document.getElementById('panel-guild').classList.contains('active')) return;
    _guildQueueRefreshPending = true;
    fetch('/api/guild/queue', { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .catch(function () { return { total: null, timestamp: null }; })
      .then(function (queue) {
        _guildQueueRefreshPending = false;
        _currentGuildQueue = queue;
        var value = document.getElementById('guildQueueValue');
        if (value) value.textContent = fmt(queue.total);
        if (guildStatsState.data && guildStatsState.data.queue) {
          guildStatsState.data.queue.current = queue;
          renderStatsQueue(guildStatsState.data.queue);
        }
      });
  }

  setInterval(refreshGuildQueue, 60000);
  document.addEventListener('visibilitychange', refreshGuildQueue);

  /* api */
  async function apiFetch(path) {
    const res = await fetch(API_BASE + path);
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.message || `Server error ${res.status}`);
    }
    return res.json();
  }

  async function loadGuild() {
    guildLoaded = true;
    const isRefetch = !!state.guildApiData;

    // try sessionStorage first
    const guildCacheUrl = '/api/guild/prefix/' + encodeURIComponent(GUILD_PREFIX);
    const cachedGuild = !isRefetch ? DataCache.readCache(guildCacheUrl) : null;

    // show cached data immediately if it exists
    if (cachedGuild && !isRefetch) {
      state.guildApiData = cachedGuild;
      document.getElementById('guildLoading').style.display = 'none';
      document.getElementById('guildError').style.display = 'none';
      renderGuild(cachedGuild);
    }

    var _guildFetchToast = null;
    var _gDone = 0, _gTotal = 0;
    const skipLoading = isRefetch || !!cachedGuild;
    if (!skipLoading) {
      setGuildLoading(true);
    } else if (typeof window.showProgressToast === 'function') {
      _guildFetchToast = window.showProgressToast('Fetching guild data\u2026');
      _guildFetchToast.addItem('api', 'Wynncraft API');
      _guildFetchToast.addItem('stats', 'Stats Database');
      _guildFetchToast.addItem('logs', 'Member Logs');
      _guildFetchToast.addItem('aspects', 'Aspects Data');
      _guildFetchToast.addItem('activity', 'Activity Data');
      _gTotal = 5;
    }
    var _gFinishMsgs = {
      success: '\u2713 Guild data loaded',
      fail:    '\u2715 Failed to load guild data',
      partial: '\u26a0 Guild data partially loaded',
    };
    function _gCheckDone() {
      _gDone++;
      if (_gDone >= _gTotal && _guildFetchToast) _guildFetchToast.finish(_gFinishMsgs);
    }

    // aspects data loaded at page start
    if (_guildFetchToast) {
      (window.aspectsDataPromise || Promise.resolve()).then(function () {
        if (_guildFetchToast) _guildFetchToast.updateItem('aspects', 'success');
        _gCheckDone();
      });
    }

    // kick off DB-backed fetches immediately
    _guildStatsTotalsP = DataCache.cachedFetch('/api/guild/stats')
      .then(function (r) { if (_guildFetchToast) _guildFetchToast.updateItem('stats', 'success'); _gCheckDone(); return r.data; })
      .catch(function () { if (_guildFetchToast) _guildFetchToast.updateItem('stats', 'error'); _gCheckDone(); return {}; });
    loadAndRenderGuildLogs()
      .then(function (ok) { if (_guildFetchToast) _guildFetchToast.updateItem('logs', ok ? 'success' : 'error'); _gCheckDone(); });
    loadAndRenderGuildSnipes();
    // graph is DB-backed, loads on its own
    var _gGraphP = initGuildGraph();
    if (_guildFetchToast) {
      _gGraphP.then(function (ok) {
        if (_guildFetchToast) _guildFetchToast.updateItem('activity', ok ? 'success' : 'error');
        _gCheckDone();
      });
    }

    try {
      const data = await apiFetch(guildCacheUrl);
      DataCache.writeCache(guildCacheUrl, data);
      state.guildApiData = data;
      renderGuild(data);
      document.getElementById('guildLoading').style.display = 'none';
      if (_guildFetchToast) _guildFetchToast.updateItem('api', 'success');
      _gCheckDone();
      setTimeout(function () { ensureGuildStatisticsLoaded(); }, 0);
    } catch (err) {
      if (_guildFetchToast) _guildFetchToast.updateItem('api', 'error');
      _gCheckDone();
      if (skipLoading && !_guildFetchToast) {
        if (typeof window.showToast === 'function') {
          window.showToast('\u26a0 ' + friendlyGuildError(err.message), 'error');
        }
      }
      if (!skipLoading) {
        // show failure state
        document.getElementById('guildLoading').style.display = 'none';
        document.getElementById('guildCardName').textContent = 'Unavailable';
        document.getElementById('guildCardPrefix').textContent = '';
        document.getElementById('guildCardLevel').textContent = '-';
        document.getElementById('guildCardOnline').textContent = '\u25cf Unavailable';
        document.getElementById('guildCardOnline').className = 'status-pill offline';
        document.getElementById('guildCardXpRow').innerHTML = '';
        document.getElementById('guildCardMembers').textContent = '-';
        document.getElementById('guildCardWars').textContent = '-';
        document.getElementById('guildCardFounded').textContent = '-';
        document.getElementById('guildCardOwner').textContent = '';
        document.getElementById('guildOwedCards').innerHTML = '';
        var failLabels = ['Guild Level','Members','Online Now','Queue','Total Wars','Guild Raids','Founded','Mobs Killed','Quests Completed','Chests Found','Content Done'];
        document.getElementById('guildStatsGrid').innerHTML = failLabels.map(function (lbl) {
          return '<div class="stat-list-row"><span class="stat-list-label">' + lbl + '</span><span class="stat-list-value" style="color:var(--text-faint)">-</span></div>';
        }).join('');
        document.getElementById('guildMembersTotal').textContent = '-';
        document.getElementById('guildMembersList').innerHTML = '';
        if (typeof window.showToast === 'function') {
          window.showToast('\u26a0 ' + friendlyGuildError(err.message), 'error', { persistent: true });
        }
      }
    }
  }

  function setGuildLoading(loading) {
    document.getElementById('guildLoading').style.display = loading ? 'flex' : 'none';
    document.getElementById('guildError').style.display   = 'none';
    if (loading) {
      // show layout immediately with placeholder text
      var contentEl = document.getElementById('guildContent');
      contentEl.style.display = 'block';
      document.getElementById('guildCardName').textContent = 'Loading\u2026';
      document.getElementById('guildCardPrefix').textContent = '';
      document.getElementById('guildCardLevel').innerHTML = 'Level <strong style="color:var(--text-faint)">\u2026</strong>';
      document.getElementById('guildCardOnline').textContent = '\u25cf Loading';
      document.getElementById('guildCardOnline').className = 'status-pill';
      document.getElementById('guildCardXpRow').innerHTML = '<span style="color:var(--text-faint);font-style:italic">Loading\u2026</span>';
      document.getElementById('guildCardMembers').innerHTML = '<strong style="color:var(--text-faint)">\u2026</strong> Members';
      document.getElementById('guildCardWars').innerHTML = '<strong style="color:var(--text-faint)">\u2026</strong> Wars';
      document.getElementById('guildCardFounded').innerHTML = 'Founded <strong style="color:var(--text-faint)">\u2026</strong>';
      document.getElementById('guildCardOwner').innerHTML = '♛ Owner: <strong style="color:var(--text-faint)">\u2026</strong>';
      // owed card placeholders
      document.getElementById('guildOwedCards').innerHTML =
        '<div class="owed-card"><div class="owed-value" style="color:var(--text-faint)">\u2026</div><div class="owed-label">Loading</div></div>' +
        '<div class="owed-card"><div class="owed-value" style="color:var(--text-faint)">\u2026</div><div class="owed-label">Loading</div></div>' +
        '<div class="owed-card"><div class="owed-value" style="color:var(--text-faint)">\u2026</div><div class="owed-label">Loading</div></div>';
      // stats placeholders
      var guildStatsLabels = ['Guild Level','Members','Online Now','Queue','Total Wars','Guild Raids','Founded','Mobs Killed','Quests Completed','Chests Found','Content Done'];
      var statsGrid = document.getElementById('guildStatsGrid');
      statsGrid.innerHTML = guildStatsLabels.map(function (lbl) {
        return '<div class="stat-list-row"><span class="stat-list-label">' + lbl + '</span><span class="stat-list-value" style="color:var(--text-faint);font-style:italic">\u2026</span></div>';
      }).join('');
      document.getElementById('guildRaidsCard').style.display = 'none';
      // members placeholder
      document.getElementById('guildMembersTotal').textContent = 'Loading\u2026';
      document.getElementById('guildMembersList').innerHTML = '<div style="padding:16px 20px;color:var(--text-faint);font-style:italic;font-weight:500;">Loading members\u2026</div>';
      // graph handles its own loading
      var splitEl = document.querySelector('#guildContent .guild-split-layout');
      if (splitEl) splitEl.style.display = '';
      switchGuildView('global');
    }
  }

  function setGuildError(msg) {
    document.getElementById('guildLoading').style.display = 'none';
    document.getElementById('guildError').style.display   = 'block';
    document.getElementById('guildError').textContent     = '\u26a0 ' + msg;
    document.getElementById('guildContent').style.display = 'none';
  }

  function friendlyGuildError(msg) {
    var text = String(msg || '').trim();
    var lower = text.toLowerCase();
    if (!text) return 'Could not load guild data. Try again shortly.';
    if (lower.includes('429') || lower.includes('rate limit'))
      return 'Wynncraft is rate-limiting requests. Please wait a moment.';
    if (lower.includes('timeout') || lower.includes('timed out') || lower.includes('too long'))
      return 'Wynncraft took too long to respond. Try again shortly.';
    if (lower.includes('could not reach') || lower.includes('network') || lower.includes('failed to fetch') || lower.includes('max retries') || lower.includes('connectionpool'))
      return 'Could not reach Wynncraft right now. Try again shortly.';
    if (lower.includes('server error') || lower.includes('502') || lower.includes('503'))
      return 'Wynncraft is having issues right now. Try again shortly.';
    return text.length > 80 ? text.substring(0, 77) + '\u2026' : text;
  }

  /* helpers */
  function fmt(n)     { return n == null ? 'N/A' : Number(n).toLocaleString(); }
  function fmtDate(iso) {
    if (!iso) return 'N/A';
    return new Date(iso).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
  }

  function capFirst(str) {
    return str ? str.charAt(0).toUpperCase() + str.slice(1) : str;
  }

  /* html escape helpers used by the ESI points popup */
  function escHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function escAttr(s) { return escHtml(s); }

  /* trim LE to 2 decimals, dropping trailing zeros (matches the `{:g}` style used by the bot) */
  function formatLe(n) {
    if (n == null || !Number.isFinite(Number(n))) return '0';
    const num = Number(n);
    if (Number.isInteger(num)) return num.toLocaleString();
    return Number(num.toFixed(2)).toString();
  }
  function formatInt(n) { return Number(n || 0).toLocaleString(); }

  /* value shown inside the ESI Points owed card */
  function formatGuildPointsCardValue(data) {
    if (!data || !data.available) return '<span style="color:var(--gold-light)">Coming soon</span>';
    const points = (data.current_cycle && data.current_cycle.total_points) || 0;
    return `${formatInt(points)}<span style="font-size:1rem;color:var(--text-dim)"></span>`;
  }

  /* flatten members into a sorted array */
  function flattenMembers(members) {
    const out = [];
    const ROLE_ORDER = ['owner','chief','strategist','captain','recruiter','recruit'];
    for (const role of ROLE_ORDER) {
      const group = members[role];
      if (!group || typeof group !== 'object') continue;
      for (const [name, data] of Object.entries(group)) {
        out.push({ ...data, name, role });
      }
    }
    out.sort((a, b) => (a.contributionRank || 999) - (b.contributionRank || 999));
    return out;
  }

  function resolveGuildMemberName(username) {
    const key = (username || '').trim().toLowerCase();
    if (!key) return null;
    return guildGraphState.memberLookup[key] || null;
  }

  /* total guild raids across all members */
  function aggregateGuildRaids(flatMembers) {
    const totals = {};
    let grandTotal = 0;
    for (const m of flatMembers) {
      const raids = (m.globalData && m.globalData.guildRaids) || m.guildRaids;
      if (!raids) continue;
      grandTotal += raids.total || 0;
      for (const [raidName, count] of Object.entries(raids.list || {})) {
        totals[raidName] = (totals[raidName] || 0) + count;
      }
    }
    return { total: grandTotal, list: totals };
  }

  /* count online */
  function countOnline(flatMembers) {
    return flatMembers.filter(m => m.online).length;
  }

  function getOnlinePlayers(flatMembers) {
    const ROLE_ORDER = ['owner', 'chief', 'strategist', 'captain', 'recruiter', 'recruit'];
    return flatMembers
      .filter(m => m.online)
      .sort((a, b) => ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role))
      .map(m => m.name);
  }

  /* render */
  function renderGuild(data) {
    const members     = data.members || {};
    const flatMembers = flattenMembers(members);
    const memberLookup = {};
    flatMembers.forEach(function (m) { memberLookup[m.name.toLowerCase()] = m.name; });
    guildGraphState.memberLookup = memberLookup;
    const onlinePlayers = getOnlinePlayers(flatMembers);
    const onlineCount = onlinePlayers.length;
    const raidsAgg    = aggregateGuildRaids(flatMembers);

    /* guild card */
    renderGuildCard(data, flatMembers, onlineCount, onlinePlayers);

    /* owed cards */
    const aspectsData = window.aspectsData || { total_aspects: 0, members: {} };
    const guildMemberNames = new Set(flatMembers.map(fm => (fm.name || '').toLowerCase()));
    const guildMemberUuids = new Set(flatMembers.map(fm => (fm.uuid || '').toLowerCase()).filter(Boolean));
    const owedAspects = Object.entries(aspectsData.members || {}).reduce((s, [uid, m]) => s + ((guildMemberUuids.has(uid.toLowerCase()) || guildMemberNames.has((m.name || '').toLowerCase())) ? (m.owed || 0) : 0), 0);
    const territories = Object.keys((window.guildTerritories || {}).territories || {}).length;
    const aspectIconGuildSrc = themedKey('aspect-icon-guild', '/images/aspect_icon.avif');
    const pointIconGuildSrc = themedKey('point-icon-guild', '/images/point_icon.png');
    const territoryIconSrc = themedPath('/images/territory_icon.png');
    // only show ESI members in the owed list
    const RANK_PRIORITY = { owner: 6, chief: 5, strategist: 4, captain: 3, recruiter: 2, recruit: 1 };

    const owedPlayers = Object.entries(aspectsData.members || {})
      .filter(([uid, m]) => m.owed > 0 && (guildMemberUuids.has(uid.toLowerCase()) || guildMemberNames.has((m.name || '').toLowerCase())))
      .map(([uid, m]) => m)
      .sort((a, b) => {
        if (b.owed !== a.owed) return b.owed - a.owed;
        const memberA = flatMembers.find(fm => fm.name === a.name);
        const memberB = flatMembers.find(fm => fm.name === b.name);
        return (RANK_PRIORITY[memberB?.role] || 0) - (RANK_PRIORITY[memberA?.role] || 0);
      });

    document.getElementById('guildOwedCards').innerHTML = `
      <div class="owed-card owed-card-clickable" id="owedAspectsCard">
        <div class="owed-icon"><img src="${aspectIconGuildSrc}" data-theme-img-key="aspect-icon-guild" alt="aspect" style="width:32px;height:32px;image-rendering:pixelated"></div>
        <div class="owed-value">${owedAspects}<span style="font-size:1rem;color:var(--text-dim)"> / 120</span></div>
        <div class="owed-label">Aspects Owed</div>
      </div>
      <div class="owed-card owed-card-clickable" id="esiPointsCard">
        <div class="owed-icon"><img src="${pointIconGuildSrc}" data-theme-img-key="point-icon-guild" alt="point" style="width:32px;height:32px;image-rendering:pixelated"></div>
        <div class="owed-value" id="esiPointsVal">${formatGuildPointsCardValue(window.esiPointsData)}</div>
        <div class="owed-label">ESI Points</div>
      </div>
      <div class="owed-card owed-card-clickable" id="territoriesCard">
        <div class="owed-icon"><img src="${territoryIconSrc}" data-theme-original="/images/territory_icon.png" alt="territory" style="width:32px;height:32px;image-rendering:pixelated"></div>
        <div class="owed-value">${fmt(territories)}</div>
        <div class="owed-label">Territories</div>
      </div>`;

    // popup
    const existingPopup = document.getElementById('owedAspectsPopup');
    if (existingPopup) existingPopup.remove();
    const existingOverlay = document.getElementById('owedAspectsOverlay');
    if (existingOverlay) existingOverlay.remove();

    // mutable copy so clears show up right away
    const localAspectsData = JSON.parse(JSON.stringify(aspectsData));

    function getOwedPlayers() {
      return Object.entries(localAspectsData.members || {})
        .filter(([uid, m]) => m.owed > 0 && (guildMemberUuids.has(uid.toLowerCase()) || guildMemberNames.has((m.name || '').toLowerCase())))
        .sort(([, a], [, b]) => {
          if (b.owed !== a.owed) return b.owed - a.owed;
          const memberA = flatMembers.find(fm => fm.name === a.name);
          const memberB = flatMembers.find(fm => fm.name === b.name);
          return (RANK_PRIORITY[memberB?.role] || 0) - (RANK_PRIORITY[memberA?.role] || 0);
        });
    }

    function getTotalOwed() {
      return Object.entries(localAspectsData.members || {}).reduce((s, [uid, m]) => s + ((guildMemberUuids.has(uid.toLowerCase()) || guildMemberNames.has((m.name || '').toLowerCase())) ? (m.owed || 0) : 0), 0);
    }

    function owedColor(n) {
      return n >= 105 ? 'var(--danger-mid)' : n >= 60 ? 'var(--orange)' : n >= 30 ? 'var(--gold-light)' : 'var(--online)';
    }

    const popup = document.createElement('div');
    popup.id = 'owedAspectsPopup';
    popup.className = 'owed-aspects-popup';
    document.body.appendChild(popup);

    const overlay = document.createElement('div');
    overlay.id = 'owedAspectsOverlay';
    overlay.className = 'owed-aspects-overlay';
    document.body.appendChild(overlay);

    function renderOwedPopup() {
      const total = getTotalOwed();
      const players = getOwedPlayers();
      const aspectIconGuildSrcCurrent = themedKey('aspect-icon-guild', '/images/aspect_icon.avif');
      popup.innerHTML = `
        <div class="owed-aspects-popup-header">
          <img src="${aspectIconGuildSrcCurrent}" data-theme-img-key="aspect-icon-guild" alt="aspect" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">Aspects Owed
            <span class="owed-aspects-popup-count" style="color:${owedColor(total)}">${total}/120</span>
          </span>
          <button class="owed-aspects-popup-close" id="owedAspectsClose">✕</button>
        </div>
        <div class="owed-aspects-popup-list">
          ${players.length
            ? players.map(([uuid, m]) => {
                const memberInfo = flatMembers.find(fm => fm.name === m.name);
                const role = memberInfo ? memberInfo.role : null;
                const badge = role ? `<span class="guild-rank-badge guild-rank-${role}">${capFirst(role)}</span>` : '';
                return `
                <div class="owed-aspects-row" data-uuid="${uuid}">
                  <span class="owed-aspects-player-name guild-log-name-link" data-username="${m.name}">${m.name}</span>${badge}
                  <div class="owed-aspects-right">
                    <span class="owed-aspects-player-count">${m.owed} owed</span>
                    ${canClear ? `<button class="owed-aspects-clear-btn" data-uuid="${uuid}" title="Clear aspects for ${m.name}">Clear</button>` : ''}
                  </div>
                </div>`;
              }).join('')
            : '<div class="owed-aspects-empty">No aspects owed</div>'
          }
        </div>`;

      popup.querySelectorAll('.guild-log-name-link').forEach(el => {
        el.addEventListener('click', () => { closeOwedPopup(); window.goToPlayer(el.dataset.username) });
      });

      popup.querySelectorAll('.owed-aspects-clear-btn').forEach(btn => {
        btn.addEventListener('click', async (e) => {
          e.stopPropagation();
          const uuid = btn.dataset.uuid;
          const member = localAspectsData.members[uuid];
          if (!member) return;

          btn.disabled = true;
          btn.textContent = '...';

          try {
            const res = await fetch('/api/guild/aspects/clear', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ uuid }),
            });
            if (!res.ok) throw new Error('Server error ' + res.status);

            // update local state
            member.owed = 0;
            localAspectsData.total_aspects = getTotalOwed();
            window.aspectsData = localAspectsData;

            // update the card
            const cardVal = document.querySelector('#owedAspectsCard .owed-value');
            if (cardVal) cardVal.innerHTML = `${localAspectsData.total_aspects}<span style="font-size:1rem;color:var(--text-dim)"> / 120</span>`;

            renderOwedPopup();
          } catch (err) {
            btn.disabled = false;
            btn.textContent = 'Clear';
            btn.classList.add('owed-aspects-clear-btn--error');
            btn.title = 'Failed: ' + err.message;
            setTimeout(() => {
              btn.classList.remove('owed-aspects-clear-btn--error');
              btn.title = 'Clear aspects for ' + member.name;
            }, 2000);
          }
        });
      });

      document.getElementById('owedAspectsClose').addEventListener('click', e => {
        e.stopPropagation();
        closeOwedPopup();
      });
    }

    window.Popup.register(popup, { overlay: overlay });

    function openOwedPopup()  { renderOwedPopup(); window.Popup.open(popup); }
    function closeOwedPopup() { window.Popup.close(popup); }

    document.getElementById('owedAspectsCard').addEventListener('click', openOwedPopup);

    /* ESI Points popup */
    const existingPointsPopup = document.getElementById('esiPointsPopup');
    if (existingPointsPopup) existingPointsPopup.remove();
    const existingPointsOverlay = document.getElementById('esiPointsOverlay');
    if (existingPointsOverlay) existingPointsOverlay.remove();

    const pointsPopup = document.createElement('div');
    pointsPopup.id = 'esiPointsPopup';
    pointsPopup.className = 'owed-aspects-popup esi-points-popup';
    document.body.appendChild(pointsPopup);

    const pointsOverlay = document.createElement('div');
    pointsOverlay.id = 'esiPointsOverlay';
    pointsOverlay.className = 'owed-aspects-overlay';
    document.body.appendChild(pointsOverlay);

    /* which tab is active inside the points popup: 'current' | 'previous' | 'both' */
    let pointsActiveTab = 'current';
    const memberRanksByName = new Map(flatMembers.map(m => [m.name.toLowerCase(), m.role]));
    const memberRanksByUuid = new Map(
      flatMembers.filter(m => m.uuid).map(m => [m.uuid.toLowerCase(), m.role])
    );

    function renderPointsPopup() {
      const data = window.esiPointsData || {};
      const pointIconGuildSrcCurrent = themedKey('point-icon-guild', '/images/point_icon.png');
      if (!data.available) {
        pointsPopup.innerHTML = `
          <div class="owed-aspects-popup-header">
            <span class="owed-aspects-popup-title">
              <img src="${pointIconGuildSrcCurrent}" data-theme-img-key="point-icon-guild" alt="point" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">ESI Points Leaderboard
            </span>
            <button class="owed-aspects-popup-close" id="esiPointsClose">\u2715</button>
          </div>
          <div class="owed-aspects-popup-list">
            <div class="owed-aspects-empty">ESI points data is not available yet.</div>
          </div>`;
        document.getElementById('esiPointsClose').addEventListener('click', e => { e.stopPropagation(); closePointsPopup(); });
        return;
      }

      const section = pointsActiveTab === 'current'  ? data.current_cycle
                    : pointsActiveTab === 'previous' ? data.previous_cycle
                    :                                  data.both;
      const players = (section && section.players) || [];
      const totalLe = section && section.total_le != null ? section.total_le : 0;
      const totalPoints = section && section.total_points != null ? section.total_points : 0;
      const label = (section && section.label) || '';

      pointsPopup.innerHTML = `
        <div class="owed-aspects-popup-header">
          <span class="owed-aspects-popup-title">
            <img src="${pointIconGuildSrcCurrent}" data-theme-img-key="point-icon-guild" alt="point" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">ESI Points Leaderboard
            <span class="owed-aspects-popup-count" style="color:var(--gold-light)">${formatInt(totalPoints)} EP</span>
          </span>
          <button class="owed-aspects-popup-close" id="esiPointsClose">\u2715</button>
        </div>
        <div class="esi-points-tabs" role="tablist">
          <button class="esi-points-tab ${pointsActiveTab === 'current'  ? 'active' : ''}" data-tab="current">Current Cycle</button>
          <button class="esi-points-tab ${pointsActiveTab === 'previous' ? 'active' : ''}" data-tab="previous">Previous Cycle</button>
          <button class="esi-points-tab ${pointsActiveTab === 'both'     ? 'active' : ''}" data-tab="both">Both</button>
        </div>
        <div class="esi-points-section-label">${escHtml(label)} \u00b7 ${formatInt(totalPoints)} pts across ${players.length} player${players.length === 1 ? '' : 's'}</div>
        <div class="owed-aspects-popup-list">
          ${players.length
            ? players.map(p => {
                const fallbackRank = String(p.rank || '').trim().toLowerCase();
                const role = memberRanksByUuid.get(String(p.uuid || '').trim().toLowerCase())
                  || memberRanksByName.get(String(p.username || '').trim().toLowerCase())
                  || (RANK_PRIORITY[fallbackRank] > 0 ? fallbackRank : '');
                const rank = role ? `<span class="guild-rank-badge guild-rank-${escAttr(role)}">${escHtml(capFirst(role))}</span>` : '';
                const posClass = p.position === 1 ? ' top1' : p.position === 2 ? ' top2' : p.position === 3 ? ' top3' : '';
                return `
                <div class="owed-aspects-row">
                  <span class="esi-points-position${posClass}">#${p.position}</span>
                  <span class="owed-aspects-player-name guild-log-name-link" data-username="${escAttr(p.username)}">${escHtml(p.username)}</span>${rank}
                  <div class="owed-aspects-right">
                    <span class="owed-aspects-player-count">${formatInt(p.points)} EP</span>
                  </div>
                </div>`;
              }).join('')
            : '<div class="owed-aspects-empty">No points recorded for this section.</div>'
          }
        </div>`;

      pointsPopup.querySelectorAll('.guild-log-name-link').forEach(el => {
        el.addEventListener('click', () => { closePointsPopup(); window.goToPlayer(el.dataset.username); });
      });
      pointsPopup.querySelectorAll('.esi-points-tab').forEach(btn => {
        btn.addEventListener('click', e => {
          e.stopPropagation();
          pointsActiveTab = btn.dataset.tab;
          renderPointsPopup();
        });
      });
      document.getElementById('esiPointsClose').addEventListener('click', e => {
        e.stopPropagation();
        closePointsPopup();
      });
    }

    window.Popup.register(pointsPopup, { overlay: pointsOverlay });

    function openPointsPopup()  { renderPointsPopup(); window.Popup.open(pointsPopup); }
    function closePointsPopup() { window.Popup.close(pointsPopup); }

    document.getElementById('esiPointsCard').addEventListener('click', openPointsPopup);

    // refresh the card + popup once the preloaded points data resolves
    (window.esiPointsDataPromise || Promise.resolve()).then(function () {
      const cardVal = document.getElementById('esiPointsVal');
      if (cardVal) cardVal.innerHTML = formatGuildPointsCardValue(window.esiPointsData);
      if (pointsPopup.classList.contains('open')) renderPointsPopup();
    });

    // territories popup
    const existingTerrPopup = document.getElementById('territoriesPopup');
    if (existingTerrPopup) existingTerrPopup.remove();
    const existingTerrOverlay = document.getElementById('territoriesOverlay');
    if (existingTerrOverlay) existingTerrOverlay.remove();

    const terrPopup = document.createElement('div');
    terrPopup.id = 'territoriesPopup';
    terrPopup.className = 'owed-aspects-popup';
    document.body.appendChild(terrPopup);

    const terrOverlay = document.createElement('div');
    terrOverlay.id = 'territoriesOverlay';
    terrOverlay.className = 'owed-aspects-overlay';
    document.body.appendChild(terrOverlay);

    function fmtTerrTimestamp(iso) {
      if (!iso) return 'Unknown';
      return new Date(iso).toLocaleString('en-GB', {
        day: '2-digit', month: 'short', year: 'numeric',
        hour: '2-digit', minute: '2-digit',
      });
    }

    function renderTerrPopup() {
      const terrData   = window.guildTerritories || {};
      const history    = (terrData.history || []).slice().reverse();
      const current    = terrData.territories || {};
      const lastUpdate = terrData.last_update ? fmtTerrTimestamp(terrData.last_update) : 'Unknown';
      const territoryIconSrcCurrent = themedPath('/images/territory_icon.png');
      const terrCountText = `${fmt(Object.keys(current).length)} held · updated ${lastUpdate}`;

      terrPopup.innerHTML = `
        <div class="owed-aspects-popup-header territories-popup-header">
          <span class="owed-aspects-popup-title">
            <span class="owed-aspects-popup-title-main">
              <img src="${territoryIconSrcCurrent}" data-theme-original="/images/territory_icon.png" alt="territory" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">Territories
            </span>
            <span class="owed-aspects-popup-count" style="color:var(--text-dim);font-size:0.85rem">${terrCountText}</span>
          </span>
          <button class="owed-aspects-popup-close" id="territoriesClose">✕</button>
        </div>
        <div class="owed-aspects-popup-list">
          ${history.length
            ? history.map(e => {
                const isCapture = e.type === 'Territory Captured';
                const color     = isCapture ? 'var(--online)' : 'var(--danger-mid)';
                const arrow     = isCapture ? '▲' : '▼';
                const transferPrefix = isCapture ? 'from' : 'to';
                const transferGuildRaw = String(isCapture ? (e.from_guild || '') : (e.to_guild || '')).trim() || 'Unknown';
                const transferGuildMatch = transferGuildRaw.match(/^(.*?)(\s*\([^()]*->[^()]*\)\s*)$/);
                const transferGuildName = transferGuildMatch ? (transferGuildMatch[1].trim() || transferGuildRaw) : transferGuildRaw;
                const transferGuildSuffix = transferGuildMatch ? transferGuildMatch[2].trim() : '';
                return `
                <div class="owed-aspects-row territory-history-row">
                  <span style="color:${color};font-weight:700;margin-right:0.5rem;flex-shrink:0">${arrow}</span>
                  <span class="territory-name">${escHtml(e.territory || 'Unknown Territory')}</span>
                  <div class="owed-aspects-right territory-history-meta">
                    <span class="territory-transfer-line">
                      <span class="territory-transfer-prefix">${transferPrefix}</span>
                      <span class="territory-transfer-guild" title="${escAttr(transferGuildRaw)}">${escHtml(transferGuildName)}</span>
                      ${transferGuildSuffix ? `<span class="territory-transfer-suffix">${escHtml(transferGuildSuffix)}</span>` : ''}
                    </span>
                    <span class="territory-transfer-timestamp">${fmtTerrTimestamp(e.timestamp)}</span>
                  </div>
                </div>`;
              }).join('')
            : '<div class="owed-aspects-empty">No territory history</div>'
          }
        </div>`;

      document.getElementById('territoriesClose').addEventListener('click', e => {
        e.stopPropagation();
        closeTerrPopup();
      });
      requestAnimationFrame(() => {
        const headerEl = terrPopup.querySelector('.territories-popup-header');
        const titleEl = headerEl ? headerEl.querySelector('.owed-aspects-popup-title') : null;
        if (!headerEl || !titleEl) return;
        headerEl.classList.remove('owed-aspects-popup-header--stacked');
        if (titleEl.scrollWidth > titleEl.clientWidth + 1) {
          headerEl.classList.add('owed-aspects-popup-header--stacked');
        }
      });
    }

    window.Popup.register(terrPopup, { overlay: terrOverlay });

    function openTerrPopup()  { renderTerrPopup(); window.Popup.open(terrPopup); }
    function closeTerrPopup() { window.Popup.close(terrPopup); }

    document.getElementById('territoriesCard').addEventListener('click', openTerrPopup);

    /* stats grid */
    const statsGrid = document.getElementById('guildStatsGrid');
    statsGrid.innerHTML = '';

    (_guildStatsTotalsP || DataCache.cachedFetch('/api/guild/stats').then(function (r) { return r.data; }).catch(function () { return {}; })).then(totals => {
      const stats = [
        { label: 'Guild Level',     val: fmt(data.level) + (data.xpPercent != null ? `  <span style="color:var(--text-faint);font-size:0.8em">(${data.xpPercent}%)</span>` : '') },
        { label: 'Members',          val: `${fmt(members.total || flatMembers.length)}` },
        { label: 'Online Now',       val: fmt(onlineCount) },
        { label: 'Queue',            val: _currentGuildQueue ? fmt(_currentGuildQueue.total) : fmt(totals.queueTotal) },
        { label: 'Total Wars',       val: fmt(data.wars) },
        { label: 'Guild Raids',      val: fmt(raidsAgg.total) },
        { label: 'Founded',          val: fmtDate(data.created) },
        { label: 'Mobs Killed',      val: totals.mobsKilled      != null ? fmt(totals.mobsKilled)      : 'N/A' },
        { label: 'Quests Completed', val: totals.questsCompleted != null ? fmt(totals.questsCompleted) : 'N/A' },
        { label: 'Chests Found',     val: totals.chestsFound     != null ? fmt(totals.chestsFound)     : 'N/A' },
        { label: 'Content Done',     val: totals.contentDone     != null ? fmt(totals.contentDone)     : 'N/A' },
      ];
      statsGrid.innerHTML = '';
      stats.forEach(s => {
        const el = document.createElement('div');
        el.className = 'stat-list-row';
        el.innerHTML = `<span class="stat-list-label">${s.label}</span><span class="stat-list-value"${s.label === 'Queue' ? ' id="guildQueueValue"' : ''}>${s.val}</span>`;
        statsGrid.appendChild(el);
      });
    });

    /* guild raids */
    renderGuildRaids(raidsAgg);

    /* members list */
    renderGuildMembers(flatMembers);

    /* show content */
    document.getElementById('guildContent').style.display = 'block';
    switchGuildView(_activeGuildView || 'global');
  }

  function renderGuildCard(data, flatMembers, onlineCount, onlinePlayers) {
    const members = data.members || {};
    const totalMembers = members.total || flatMembers.length;

    /* name + prefix */
    document.getElementById('guildCardName').textContent = data.name || 'Unknown Guild';
    document.getElementById('guildCardPrefix').textContent = '[' + (data.prefix || '???') + ']';

    /* level */
    const lvlEl = document.getElementById('guildCardLevel');
    lvlEl.innerHTML = 'Level <strong>' + fmt(data.level) + '</strong>';

    /* online count */
    const onlineEl = document.getElementById('guildCardOnline');
    onlineEl.textContent = '● ' + fmt(onlineCount) + ' Online';
    onlineEl.className = 'status-pill ' + (onlineCount > 0 ? 'online' : 'offline');
    const existingBodyTooltip = document.getElementById('guildOnlineBodyTooltip');
    if (existingBodyTooltip) existingBodyTooltip.remove();

    if (onlinePlayers && onlinePlayers.length > 0) {
      onlineEl.classList.add('has-online-tooltip');

      const tooltipEl = document.createElement('div');
      tooltipEl.id = 'guildOnlineBodyTooltip';
      tooltipEl.className = 'guild-online-tooltip';
      tooltipEl.style.cssText = 'display:none;position:fixed;z-index:9999;flex-direction:column;align-items:flex-start;';

      const tooltipTitleEl = document.createElement('span');
      tooltipTitleEl.className = 'guild-online-tooltip-title';
      tooltipTitleEl.textContent = 'Online Players';
      tooltipEl.appendChild(tooltipTitleEl);

      onlinePlayers.forEach(function (name) {
        const playerEl = document.createElement('span');
        playerEl.className = 'guild-online-tooltip-item';
        playerEl.textContent = name;
        playerEl.style.cursor = 'pointer';
        playerEl.addEventListener('click', function () { window.goToPlayer(name); });
        tooltipEl.appendChild(playerEl);
      });

      document.body.appendChild(tooltipEl);

      var hideTimer = null;
      var tooltipVisible = false;

      function positionOnlineTooltip() {
        var navBarEl   = document.querySelector('.navbar');
        var navH       = navBarEl ? navBarEl.offsetHeight : 64;
        var rect = onlineEl.getBoundingClientRect();

        // hide if the pill scrolled off-screen
        if (rect.bottom < navH || rect.top > window.innerHeight || rect.right < 0 || rect.left > window.innerWidth) {
          hideOnlineTooltip();
          return;
        }

        var margin = 8;
        var top  = rect.bottom + 6;
        var left = rect.left;

        // cap height to what's available below the pill
        var availH = window.innerHeight - top - margin;
        tooltipEl.style.maxHeight = Math.max(availH, 80) + 'px';
        tooltipEl.style.overflowY = 'auto';

        var tw = tooltipEl.offsetWidth;
        if (left + tw > window.innerWidth - margin) left = window.innerWidth - tw - margin;
        if (left < margin) left = margin;

        tooltipEl.style.top  = top  + 'px';
        tooltipEl.style.left = left + 'px';
      }

      function showOnlineTooltip() {
        clearTimeout(hideTimer);
        if (!tooltipVisible) {
          tooltipEl.style.display = 'flex';
          tooltipVisible = true;
          window.addEventListener('scroll', positionOnlineTooltip, true);
        }
        positionOnlineTooltip();
      }

      function hideOnlineTooltip() {
        clearTimeout(hideTimer);
        if (!tooltipVisible) return;
        tooltipEl.style.display = 'none';
        tooltipVisible = false;
        window.removeEventListener('scroll', positionOnlineTooltip, true);
      }

      function scheduleHide() {
        clearTimeout(hideTimer);
        hideTimer = setTimeout(hideOnlineTooltip, 120);
      }

      onlineEl.addEventListener('mouseenter', showOnlineTooltip);
      onlineEl.addEventListener('mouseleave', scheduleHide);
      tooltipEl.addEventListener('mouseenter', function () { clearTimeout(hideTimer); });
      tooltipEl.addEventListener('mouseleave', scheduleHide);

      var guildPanel = document.getElementById('panel-guild');
      if (guildPanel) {
        new MutationObserver(function () {
          if (!guildPanel.classList.contains('active')) hideOnlineTooltip();
        }).observe(guildPanel, { attributes: true, attributeFilter: ['class'] });
      }
    }

    /* xp bar */
    const xpRow = document.getElementById('guildCardXpRow');
    const xpPct   = data.xpPercent != null ? data.xpPercent : 0;
    const level   = data.level || 1;
    const GUILD_LEVELS = window.guildLevels || {};
    const xpNeeded = GUILD_LEVELS[String(level)] || null;
    const xpDone   = xpNeeded != null ? Math.round(xpNeeded * xpPct / 100) : null;
    const xpLeft   = xpNeeded != null ? xpNeeded - xpDone : null;
    const raidsLeft = xpNeeded != null ? Math.ceil((100 - xpPct) / 0.1) : null;

    function fmtXp(n) {
      if (n == null) return 'N/A';
      if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
      if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
      if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
      return n.toLocaleString();
    }

    const tooltipText = xpLeft != null
      ? `${fmtXp(xpLeft)} XP left <span style="color:var(--gold-light);font-weight:700"> • </span>${raidsLeft.toLocaleString()} raids to level up`
      : '';

    xpRow.innerHTML = `
      <span>XP Progress: <strong style="color:var(--gold-light)">${xpPct}%</strong></span>
      <div class="xp-bar-wrap" style="position:relative;">
        <div class="xp-bar-track" style="cursor: default;">
          <div class="xp-bar-fill" style="width:${xpPct}%"></div>
        </div>
        ${tooltipText ? `<div class="xp-bar-tooltip">${tooltipText}</div>` : ''}
      </div>`;
    
    if (tooltipText) {
      const xpTooltipEl = document.createElement('div');
      xpTooltipEl.className = 'xp-bar-tooltip';
      xpTooltipEl.innerHTML = tooltipText;
      document.body.appendChild(xpTooltipEl);

      const xpTrack = xpRow.querySelector('.xp-bar-track');
      xpTrack.addEventListener('mouseenter', () => { xpTooltipEl.style.display = 'block'; });
      xpTrack.addEventListener('mousemove', (e) => {
        const margin = 8;
        let left = e.clientX + 14;
        let top  = e.clientY + 14;
        if (left + xpTooltipEl.offsetWidth + margin > window.innerWidth) {
          left = e.clientX - xpTooltipEl.offsetWidth - 14;
        }
        if (top + xpTooltipEl.offsetHeight + margin > window.innerHeight) {
          top = e.clientY - xpTooltipEl.offsetHeight - 14;
        }
        xpTooltipEl.style.left = left + 'px';
        xpTooltipEl.style.top  = top  + 'px';
      });
      xpTrack.addEventListener('mouseleave', () => { xpTooltipEl.style.display = 'none'; });
    }

    /* detail stats */
    document.getElementById('guildCardMembers').innerHTML = '<strong>' + fmt(totalMembers) + '</strong> Members';
    document.getElementById('guildCardWars').innerHTML = '<strong>' + fmt(data.wars) + '</strong> Wars';
    document.getElementById('guildCardFounded').innerHTML = 'Founded <strong>' + fmtDate(data.created) + '</strong>';

    /* owner */
    const ownerEl = document.getElementById('guildCardOwner');
    let ownerName = null;
    const ownerGroup = (data.members || {}).owner;
    if (ownerGroup && typeof ownerGroup === 'object') {
      ownerName = Object.keys(ownerGroup)[0] || null;
    }
    ownerEl.innerHTML = ownerName
      ? '♛ Owner: <strong>' + ownerName + '</strong>'
      : '';
  }

  function renderGuildRaids(raidsAgg) {
    const card = document.getElementById('guildRaidsCard');
    if (!raidsAgg.total) { card.style.display = 'none'; return; }
    card.style.display = 'block';
    document.getElementById('guildRaidsTotal').textContent = 'Total: ' + fmt(raidsAgg.total);
    let html = '<div class="raid-list">';
    for (const [name, count] of Object.entries(raidsAgg.list)) {
      html += `<div class="raid-list-row"><span class="raid-list-name">${name}</span><span class="raid-list-count">${fmt(count)}</span></div>`;
    }
    document.getElementById('guildRaidsList').innerHTML = html + '</div>';
  }

  function renderGuildMembers(flatMembers) {
    document.getElementById('guildMembersTotal').textContent = flatMembers.length + ' members';
    let html = '';
    flatMembers.forEach((m, i) => {
      const rankClass = i === 0 ? 'top1' : i === 1 ? 'top2' : i === 2 ? 'top3' : '';
      const memberRaids = (m.globalData && m.globalData.guildRaids) || m.guildRaids;
      html += `
        <div class="guild-member-row">
          <span class="guild-member-rank-num ${rankClass}">#${m.contributionRank || (i + 1)}</span>
          <span class="guild-member-name guild-log-name-link" data-username="${m.name}">${m.name}</span>
          <span class="guild-rank-badge guild-rank-${m.role}">${capFirst(m.role)}</span>
          <span class="guild-member-contrib">${fmt(m.contributed)} XP</span>
          <span class="guild-member-raids">⚜ ${fmt(memberRaids ? memberRaids.total : 0)}</span>
        </div>`;
    });
    document.getElementById('guildMembersList').innerHTML = html;
    document.getElementById('guildMembersList').querySelectorAll('.guild-log-name-link').forEach(function(el) {
      el.addEventListener('click', function() { window.goToPlayer(el.dataset.username); });
    });
  }

  function renderGuildMetricRows() {
    guildGraph.rowsWrap.innerHTML = '';
    const available = isGuildComparing() ? GUILD_COMPARE_METRICS : GUILD_GRAPH_METRICS;

    // snap metrics to whatever's available right now
    guildGraph.metrics = guildGraph.metrics.filter(k => available.some(m => m.key === k));
    if (!guildGraph.metrics.length) guildGraph.metrics = [available[0].key];

    guildGraph.metrics.forEach((key, i) => guildGraph.rowsWrap.appendChild(buildGuildMetricRow(key, i, available)));
    guildGraph.addBtn.style.display = isGuildComparing() || guildGraph.metrics.length >= Math.min(MAX_METRICS, available.length) ? 'none' : '';
  }

  /* guild logs */
  async function loadAndRenderGuildLogs() {
    try {
      var result = await DataCache.cachedFetch('/api/guild/member-history');
      renderGuildLogs(result.data);
      return true;
    } catch (err) {
      document.getElementById('guildLogsList').innerHTML =
        '<div style="color:var(--text-dim);padding:1rem">Could not load logs: ' + err.message + '</div>';
      return false;
    }
  }

  function renderGuildLogs(events) {
    const ICONS = { member_joined: '✚', member_left: '➜]', rank_change_promote: '▲', rank_change_demote: '▼', level_change: '📊' };
    const rankBadge = (r) => r ? `<span class="guild-rank-badge guild-rank-${r}">${capFirst(r)}</span>` : '';

    function fmtTimestamp(iso) {
      if (!iso) return '';
      const d = new Date(iso);
      const now = new Date();
      const diffMs = now - d;
      const diffH = Math.floor(diffMs / 3600000);
      if (diffH < 24) return diffH + 'h ago';
      return Math.floor(diffH / 24) + 'd ago';
    }

    // filter noise, newest first
    const filtered = events
      .filter(e => e.type !== 'member_count_change')
      .slice()
      .reverse();

    let html = '';
    for (const e of filtered) {
      const icon = e.type === 'rank_change'
        ? (isHigherRank(e.new_rank, e.old_rank) ? ICONS.rank_change_promote : ICONS.rank_change_demote)
        : (ICONS[e.type] || '•');
      const time = fmtTimestamp(e.timestamp);
      let desc = '';

      if (e.type === 'member_joined') {
        desc = `<span class="guild-log-name guild-log-name-link" data-username="${e.username}">${e.username}</span> joined the guild as ${rankBadge(e.rank || 'recruit')}`;
      } else if (e.type === 'member_left') {
        desc = `<span class="guild-log-name guild-log-name-link" data-username="${e.username}">${e.username}</span> ${rankBadge(e.rank)} left the guild`;
      } else if (e.type === 'rank_change') {
        const isPromotion = isHigherRank(e.new_rank, e.old_rank);
        desc = `<span class="guild-log-name guild-log-name-link" data-username="${e.username}">${e.username}</span> was ${isPromotion ? 'promoted' : 'demoted'} ${rankBadge(e.old_rank)} → ${rankBadge(e.new_rank)}`;
      } else if (e.type === 'level_change') {
        desc = `<span style="color:var(--gold-light);font-weight:700">${e.guild_name || 'Empire of Sindria'}</span> has reached <span style="color:var(--gold-light);font-weight:700">Level ${e.new}</span>`;
      }

      if (!desc) continue;
      html += `
        <div class="guild-log-entry log-${e.type === 'rank_change' ? (isHigherRank(e.new_rank, e.old_rank) ? 'promote' : 'demote') : e.type === 'member_joined' ? 'join' : e.type === 'member_left' ? 'leave' : e.type.replace('member_', '')}">
          <div class="guild-log-icon">${icon}</div>
          <div class="guild-log-body">
            <div class="guild-log-desc">${desc}</div>
            <div class="guild-log-time">${time}</div>
          </div>
        </div>`;
    }
    document.getElementById('guildLogsList').innerHTML = html || '<div style="color:var(--text-dim);padding:1rem">No log entries found.</div>';
    document.getElementById('guildLogsList').querySelectorAll('.guild-log-name-link').forEach(function (el) {
      el.style.cursor = 'pointer';
      el.addEventListener('click', function () { window.goToPlayer(this.dataset.username); });
    });
  }

  // returns true if newRank is higher than oldRank
  function isHigherRank(newRank, oldRank) {
    const RANKS = ['recruit', 'recruiter', 'captain', 'strategist', 'chief', 'owner'];
    return RANKS.indexOf(newRank) > RANKS.indexOf(oldRank);
  }

  /* guild snipes */
  const SNIPE_ROLE_EMOJIS = { DPS: '\u2694\uFE0F', Tank: '\uD83D\uDEE1\uFE0F', Healer: '\u2764\uFE0F', Solo: '\uD83D\uDD31' };
  state.guildSnipesData = null;

  function _safeSanitize(html) {
    if (typeof DOMPurify !== 'undefined' && DOMPurify && typeof DOMPurify.sanitize === 'function') {
      return DOMPurify.sanitize(html);
    }
    return html;
  }

  async function loadAndRenderGuildSnipes() {
    try {
      const result = await DataCache.cachedFetch('/api/guild/snipes');
      const data = result.data || {};
      if (!data.available || !Array.isArray(data.snipes) || !data.snipes.length) {
        // Hide the button entirely when there's nothing to show.
        document.getElementById('guildViewSnipes').style.display = 'none';
        scheduleGuildViewLabelCompaction();
        return false;
      }
      state.guildSnipesData = data;
      document.getElementById('guildViewSnipes').style.display = '';
      scheduleGuildViewLabelCompaction();
      renderGuildSnipes(data);
      return true;
    } catch (err) {
      document.getElementById('guildViewSnipes').style.display = 'none';
      scheduleGuildViewLabelCompaction();
      return false;
    }
  }

  function snipeRoleBadge(role) {
    const r = role || 'Unknown';
    const key = String(r).toLowerCase();
    const emoji = SNIPE_ROLE_EMOJIS[r] || '';
    return '<span class="snipe-role-badge snipe-role-' + escAttr(key) + '">'
      + (emoji ? '<span class="snipe-role-emoji">' + emoji + '</span>' : '')
      + escHtml(r) + '</span>';
  }

  function fmtSnipeTimestamp(iso) {
    if (!iso) return 'Unknown';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return escHtml(iso);
    return d.toLocaleString('en-GB', {
      day: '2-digit', month: 'short', year: 'numeric',
      hour: '2-digit', minute: '2-digit',
    });
  }

  function renderGuildSnipes(data) {
    const snipes = Array.isArray(data.snipes) ? data.snipes : [];
    const players = Array.isArray(data.players) ? data.players : [];
    const stats = data.stats || {};

    // Build set of current guild members to detect ex-members
    const guildMembers = new Set();
    var guildData = state.guildApiData;
    if (guildData && guildData.members) {
      ['owner','chief','strategist','captain','recruiter','recruit'].forEach(function (role) {
        var group = guildData.members[role];
        if (group && typeof group === 'object') {
          Object.keys(group).forEach(function (n) { guildMembers.add(n); });
        }
      });
    }

    // Exclude players no longer in the guild
    const filteredPlayers = (guildMembers.size > 0
      ? players.filter(function (p) { return guildMembers.has(p.username); })
      : players.slice()
    ).sort(function (a, b) {
      const c = (b.snipe_count || 0) - (a.snipe_count || 0);
      if (c) return c;
      const p = (b.total_points || 0) - (a.total_points || 0);
      if (p) return p;
      return String(a.username || '').localeCompare(String(b.username || ''), undefined, { sensitivity: 'base' });
    });

    // Overall stats
    const statsGrid = document.getElementById('guildSnipesStatsGrid');
    if (statsGrid) {
      const rows = [
        { label: 'Total Snipes',             val: fmt(stats.total_snipes) },
        { label: 'Unique Snipers',           val: fmt(filteredPlayers.length) },
        { label: 'Avg Tower Damage',         val: fmt(Math.round(stats.avg_damage || 0)) },
        { label: 'Avg Tower Attack Speed',   val: (stats.avg_speed != null ? Number(stats.avg_speed).toFixed(2) : 'N/A') },
      ];
      statsGrid.innerHTML = _safeSanitize(rows.map(function (s) {
        return '<div class="stat-list-row">'
          + '<span class="stat-list-label">' + escHtml(s.label) + '</span>'
          + '<span class="stat-list-value">' + s.val + '</span>'
          + '</div>';
      }).join(''));
    }

    // Snipers leaderboard
    const playersTotal = document.getElementById('guildSnipesPlayersTotal');
    const playersList = document.getElementById('guildSnipesPlayersList');
    if (playersTotal) playersTotal.textContent = filteredPlayers.length + ' sniper' + (filteredPlayers.length === 1 ? '' : 's');
    if (playersList) {
      const playersHtml = filteredPlayers.map(function (p, i) {
        const rankClass = i === 0 ? 'top1' : i === 1 ? 'top2' : i === 2 ? 'top3' : '';
        const rolesHtml = Object.entries(p.roles || {})
          .sort((a, b) => b[1] - a[1])
          .map(([r, n]) => snipeRoleBadge(r) + '<span class="snipe-role-count">\u00D7' + fmt(n) + '</span>')
          .join('');
        return '<div class="snipe-player-row">'
          + '<span class="guild-member-rank-num ' + rankClass + '">#' + (i + 1) + '</span>'
          + '<span class="guild-member-name guild-log-name-link" data-username="' + escAttr(p.username) + '">' + escHtml(p.username || 'Unknown') + '</span>'
          + '<span class="snipe-player-roles">' + rolesHtml + '</span>'
          + '<span class="snipe-player-count" title="Snipes participated in">\u25C9 ' + fmt(p.snipe_count) + '</span>'
          + '</div>';
      }).join('');
      playersList.innerHTML = _safeSanitize(playersHtml
        || '<div style="color:var(--text-dim);padding:1rem">No snipers yet.</div>');
      playersList.querySelectorAll('.guild-log-name-link').forEach(function (el) {
        el.addEventListener('click', function () {
          const name = el.dataset.username;
          if (name) window.goToPlayer(name);
        });
      });
    }

    // Recent snipes
    const snipesTotal = document.getElementById('guildSnipesListTotal');
    const snipesList = document.getElementById('guildSnipesList');
    if (snipesTotal) snipesTotal.textContent = snipes.length + ' snipe' + (snipes.length === 1 ? '' : 's');
    if (snipesList) {
      const snipesHtml = snipes.map(function (s) {
        const allPlayers = s.players || [];
        const participants = allPlayers.map(function (pl) {
          var plLeftGuild = guildMembers.size > 0 && !guildMembers.has(pl.username);
          return '<div class="snipe-participant">'
            + snipeRoleBadge(pl.role)
            + '<span class="snipe-participant-name guild-log-name-link' + (plLeftGuild ? ' snipe-left-guild' : '') + '" data-username="' + escAttr(pl.username) + '">'
            + escHtml(pl.username || 'Unknown') + '</span>'
            + '</div>';
        }).join('');
        return '<div class="guild-snipe-entry">'
          + '<div class="guild-snipe-header">'
          +   '<span class="guild-snipe-time">' + escHtml(fmtSnipeTimestamp(s.timestamp)) + '</span>'
          + '</div>'
          + '<div class="guild-snipe-meta">'
          +   '<span class="guild-snipe-stat"><span class="guild-snipe-stat-label">Damage</span> <strong>' + fmt(Math.round(s.base_damage || 0)) + '</strong></span>'
          +   '<span class="guild-snipe-stat"><span class="guild-snipe-stat-label">Speed</span> <strong>' + (s.base_speed != null ? Number(s.base_speed).toFixed(2) : 'N/A') + '</strong></span>'
          +   '<span class="guild-snipe-stat"><span class="guild-snipe-stat-label">Players</span> <strong>' + fmt(allPlayers.length) + '</strong></span>'
          + '</div>'
          + '<div class="guild-snipe-participants">' + participants + '</div>'
          + '</div>';
      }).join('');
      snipesList.innerHTML = _safeSanitize(snipesHtml
        || '<div style="color:var(--text-dim);padding:1rem">No snipes recorded.</div>');
      snipesList.querySelectorAll('.guild-log-name-link').forEach(function (el) {
        el.addEventListener('click', function () {
          const name = el.dataset.username;
          if (name) window.goToPlayer(name);
        });
      });
    }
  }

  /* view toggle */
  document.getElementById('guildViewGlobal').addEventListener('click', () => { switchGuildView('global'); _onGuildStateChanged(); });
  document.getElementById('guildViewLogs').addEventListener('click',  () => { switchGuildView('logs');   _onGuildStateChanged(); });
  document.getElementById('guildViewSnipes').addEventListener('click', () => { switchGuildView('snipes'); _onGuildStateChanged(); });
  if (document.getElementById('guildViewStatistics')) {
    document.getElementById('guildViewStatistics').addEventListener('click', () => { switchGuildView('statistics'); _onGuildStateChanged(); });
  }
  if (document.getElementById('guildViewDownload')) {
    document.getElementById('guildViewDownload').addEventListener('click', () => { downloadGuildViews(); });
  }

  function switchGuildView(v) {
    if (GUILD_VIEWS.indexOf(v) === -1) v = 'global';
    _activeGuildView = v;
    document.getElementById('guildViewGlobal').classList.toggle('active', v === 'global');
    document.getElementById('guildViewLogs').classList.toggle('active',   v === 'logs');
    document.getElementById('guildViewSnipes').classList.toggle('active', v === 'snipes');
    const statBtn = document.getElementById('guildViewStatistics');
    if (statBtn) statBtn.classList.toggle('active', v === 'statistics');
    document.getElementById('guildGlobalView').style.display = v === 'global' ? 'block' : 'none';
    document.getElementById('guildLogsView').style.display   = v === 'logs'   ? 'block' : 'none';
    document.getElementById('guildSnipesView').style.display = v === 'snipes' ? 'block' : 'none';
    const statView = document.getElementById('guildStatisticsView');
    if (statView) statView.style.display = v === 'statistics' ? 'block' : 'none';
    if (v === 'statistics') ensureGuildStatisticsLoaded();
    scheduleGuildViewLabelCompaction();
  }

  window.buildGuildQueryString = function () {
    var params = new URLSearchParams();
    if (_activeGuildView && _activeGuildView !== 'global') {
      params.set('view', _activeGuildView);
    }
    if (Array.isArray(guildGraph.metrics) && guildGraph.metrics.length) {
      var isDefault = guildGraph.metrics.length === 1 && guildGraph.metrics[0] === _guildInitMetric;
      if (!isDefault) params.set('metrics', guildGraph.metrics.join(','));
    }
    if (guildGraph.days && guildGraph.days !== _guildDefaultRange) {
      params.set('range', String(guildGraph.days));
    }
    return params.toString();
  };

  function _onGuildStateChanged() {
    if (typeof window.updateHash === 'function') window.updateHash();
  }

  function applyGuildQueryParams() {
    var sp = new URLSearchParams(window.location.search || '');
    var view = (sp.get('view') || '').trim();
    if (view && GUILD_VIEWS.indexOf(view) !== -1) {
      switchGuildView(view);
    }
    var rawMetrics = sp.get('metrics');
    if (rawMetrics) {
      var validKeys = GUILD_GRAPH_METRICS.map(function (m) { return m.key; })
        .concat(GUILD_COMPARE_METRICS.map(function (m) { return m.key; }));
      var seen = {};
      var metrics = rawMetrics.split(',')
        .map(function (s) { return s.trim(); })
        .filter(function (k) {
          if (!k || validKeys.indexOf(k) === -1 || seen[k]) return false;
          seen[k] = true;
          return true;
        })
        .slice(0, MAX_METRICS);
      if (metrics.length) {
        guildGraph.metrics = metrics;
        if (typeof renderGuildMetricRows === 'function') renderGuildMetricRows();
        if (typeof refreshGuildGraph === 'function' && guildGraphState.data) refreshGuildGraph();
      }
    }
    var rawRange = parseInt(sp.get('range'), 10);
    if (Number.isFinite(rawRange) && guildGraph.range) {
      var min = parseInt(guildGraph.range.min, 10) || 2;
      var max = parseInt(guildGraph.range.max, 10) || 60;
      var range = Math.max(min, Math.min(max, rawRange));
      guildGraph.days = range;
      guildGraph.range.value = String(range);
      guildGraph.daysLbl.textContent = range + 'd';
      if (typeof refreshGuildGraph === 'function' && guildGraphState.data) refreshGuildGraph();
    }
  }

  window.addEventListener('popstate', applyGuildQueryParams);

  /* activity graph */
  function buildGuildMetricRow(metricKey, index, available) {
    available = available || (isGuildComparing() ? GUILD_COMPARE_METRICS : GUILD_GRAPH_METRICS);
    const row = document.createElement('div');
    row.className     = 'graph-metric-row';
    row.dataset.index = index;

    const dot = document.createElement('span');
    dot.className        = 'metric-color-dot';
    dot.style.background = GraphShared.getSeriesColors()[index].line;
    row.appendChild(dot);

    const sel = document.createElement('select');
    sel.className = 'graph-select';
    available.forEach(m => {
      const opt       = document.createElement('option');
      opt.value       = m.key;
      opt.textContent = m.label;
      sel.appendChild(opt);
    });
    sel.value = metricKey;
    sel.addEventListener('change', function () {
      const prev = guildGraph.metrics[index];
      const conflictIndex = guildGraph.metrics.indexOf(this.value);
      if (conflictIndex !== -1 && conflictIndex !== index) {
        guildGraph.metrics[conflictIndex] = prev;
      }
      guildGraph.metrics[index] = this.value;
      renderGuildMetricRows();
      refreshGuildGraph();
      _onGuildStateChanged();
    });
    row.appendChild(sel);

    if (guildGraph.metrics.length > 1) {
      const btn       = document.createElement('button');
      btn.className   = 'btn-remove-metric';
      btn.textContent = '\u00d7';
      btn.title       = 'Remove metric';
      btn.addEventListener('click', () => removeGuildMetric(index));
      row.appendChild(btn);
    }
    return row;
  }

  function renderGuildMetricRows() {
    guildGraph.rowsWrap.innerHTML = '';
    const available = isGuildComparing() ? GUILD_COMPARE_METRICS : GUILD_GRAPH_METRICS;

    guildGraph.metrics = guildGraph.metrics.filter(k => available.some(m => m.key === k));
    if (!guildGraph.metrics.length) guildGraph.metrics = [available[0].key];
    if (isGuildComparing()) guildGraph.metrics = [guildGraph.metrics[0]];

    guildGraph.metrics.forEach((key, i) => guildGraph.rowsWrap.appendChild(buildGuildMetricRow(key, i, available)));
    guildGraph.addBtn.style.display = isGuildComparing() || guildGraph.metrics.length >= Math.min(MAX_METRICS, available.length) ? 'none' : '';
  }

  function addGuildMetric() {
    if (isGuildComparing()) return;
    const available = GUILD_GRAPH_METRICS;
    if (guildGraph.metrics.length >= Math.min(MAX_METRICS, available.length)) return;
    const used = new Set(guildGraph.metrics);
    const next = available.find(m => !used.has(m.key)) || available[0];
    guildGraph.metrics.push(next.key);
    renderGuildMetricRows();
    refreshGuildGraph();
    _onGuildStateChanged();
  }

  function removeGuildMetric(index) {
    if (guildGraph.metrics.length <= 1) return;
    guildGraph.metrics.splice(index, 1);
    renderGuildMetricRows();
    refreshGuildGraph();
    _onGuildStateChanged();
  }

  /* apply saved range default to slider */
  guildGraph.range.value = _guildDefaultRange;
  guildGraph.daysLbl.textContent = _guildDefaultRange + 'd';
  applyGuildQueryParams();

  guildGraph.addBtn.addEventListener('click', addGuildMetric);
  guildGraph.range.addEventListener('input', function () {
    guildGraph.days = parseInt(this.value);
    guildGraph.daysLbl.textContent = guildGraph.days + 'd';
    refreshGuildGraph();
    _onGuildStateChanged();
  });

  /* guild graph compare */
  function isGuildComparing() {
    return !!(guildGraphState.compareData && guildGraphState.compareUsername);
  }

  function setGuildCompareStatus(msg, isError) {
    if (isError) {
      if (msg && typeof window.showToast === 'function') window.showToast('⚠ ' + msg, 'warn');
      guildGraph.compareStatus.textContent = '';
      guildGraph.compareStatus.className = 'compare-status';
      return;
    }
    guildGraph.compareStatus.textContent = msg;
    guildGraph.compareStatus.className = 'compare-status' + (msg ? ' loading' : '');
  }

  function setGuildCompareEnabled(enabled, loadingText) {
    const hint = loadingText || 'Loading activity data…';
    guildGraph.compareTrigger.style.pointerEvents = enabled ? '' : 'none';
    guildGraph.compareTrigger.style.opacity = enabled ? '' : '0.45';
    guildGraph.compareTrigger.style.cursor = enabled ? '' : 'not-allowed';
    guildGraph.compareTrigger.title = enabled ? '' : hint;
    guildGraph.compareInput.disabled = !enabled;
    if (!enabled && !isGuildComparing()) {
      guildGraph.compareInputArea.style.display = 'none';
      guildGraph.compareTrigger.style.display = '';
      setGuildCompareStatus(hint, false);
    } else if (enabled && !guildGraphState.compareLoading && !isGuildComparing()) {
      setGuildCompareStatus('', false);
    }
  }
  setGuildCompareEnabled(false, 'Loading activity data…');

  function cancelGuildCompareInput() {
    guildGraph.compareInputArea.style.display = 'none';
    guildGraph.compareTrigger.style.display   = '';
    setGuildCompareStatus('', false);
  }

  function clearGuildComparePlayer() {
    guildGraphState.compareData     = null;
    guildGraphState.compareUsername = null;
    guildGraph.comparePill.style.display      = 'none';
    guildGraph.compareInputArea.style.display = 'none';
    guildGraph.compareTrigger.style.display   = '';
    setGuildCompareStatus('', false);
    renderGuildMetricRows();
    refreshGuildGraph();
  }

  async function fetchGuildCompareData(username) {
    const key = username.toLowerCase();
    if (guildGraphState.compareCache[key]) {
      maybeLogGuildCompareDebug(username);
      return guildGraphState.compareCache[key];
    }
    const memberCache = window.playtimeCache && window.playtimeCache[key];
    const hasCachedMetrics = !!(memberCache && GUILD_COMPARE_METRICS.some(m => Array.isArray(memberCache[m.key]) && memberCache[m.key].length));
    let data = {};
    if (hasCachedMetrics) {
      GUILD_COMPARE_METRICS.forEach(m => {
        data[m.key] = pad60(memberCache[m.key] || []);
      });
    } else {
      try {
        const query = METRICS_DEBUG_ENABLED ? '?debug=1' : '';
        const res = await apiFetch(`/api/player/${encodeURIComponent(username)}/metrics-history${query}`);
        cacheGuildCompareMetricsPayload(username, res);
        cacheGuildCompareMetricsDebug(username, res);
        const memberData = (window.playtimeCache && window.playtimeCache[key]) || {};
        GUILD_COMPARE_METRICS.forEach(m => {
          data[m.key] = pad60(memberData[m.key] || []);
        });
      } catch (_) {
        GUILD_COMPARE_METRICS.forEach(m => { data[m.key] = Array(60).fill(0); });
      }
    }
    guildGraphState.compareCache[key] = data;
    maybeLogGuildCompareDebug(username);
    return data;
  }

  async function loadGuildComparePlayer(username) {
    if (!guildGraphState.graphReady || !guildGraphState.data) {
      setGuildCompareStatus('Wait for activity data to finish loading.', true);
      return;
    }
    const guildMemberName = resolveGuildMemberName(username);
    if (!guildMemberName) {
      setGuildCompareStatus('Only current guild members can be compared here.', true);
      return;
    }
    guildGraphState.compareLoading = true;
    setGuildCompareStatus('Loading…', false);
    try {
      guildGraphState.compareData     = await fetchGuildCompareData(guildMemberName);
      guildGraphState.compareUsername = guildMemberName;

      guildGraph.compareInputArea.style.display = 'none';
      guildGraph.compareTrigger.style.display   = 'none';
      guildGraph.comparePill.style.display      = '';
      guildGraph.comparePillName.textContent    = guildMemberName;
      setGuildCompareStatus('', false);

      // switch to a compare-compatible metric
      const currentMetric = guildGraph.metrics[0];
      const nextMetric = GUILD_COMPARE_METRICS.some(m => m.key === currentMetric)
        ? currentMetric
        : GUILD_COMPARE_METRICS[0].key;
      guildGraph.metrics = [nextMetric];
      renderGuildMetricRows();
      refreshGuildGraph();
      maybeLogGuildCompareDebug(guildMemberName);
    } catch (err) {
      setGuildCompareStatus('Could not load player data.', true);
    } finally {
      guildGraphState.compareLoading = false;
    }
  }

  guildGraph.compareTrigger.addEventListener('click', function () {
    if (!guildGraphState.graphReady || !guildGraphState.data) {
      setGuildCompareStatus('Wait for activity data to finish loading.', true);
      return;
    }
    guildGraph.compareTrigger.style.display   = 'none';
    guildGraph.compareInputArea.style.display = '';
    guildGraph.compareInput.value = '';
    setGuildCompareStatus('', false);
    guildGraph.compareInput.focus();
  });

  guildGraph.compareInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      const name = this.value.trim();
      if (!name) return;
      if (typeof window.esiTrySpaNavigateFromText === 'function' &&
          window.esiTrySpaNavigateFromText(name)) {
        cancelGuildCompareInput();
        return;
      }
      if (!guildGraphState.graphReady || !guildGraphState.data) {
        setGuildCompareStatus('Wait for activity data to finish loading.', true);
        return;
      }
      loadGuildComparePlayer(name);
    }
    if (e.key === 'Escape') cancelGuildCompareInput();
  });

  guildGraph.compareInput.addEventListener('blur', function () {
    setTimeout(function () {
      if (!guildGraphState.compareUsername && !guildGraphState.compareLoading && guildGraph.compareInputArea.style.display !== 'none') {
        cancelGuildCompareInput();
      }
    }, 200);
  });

  guildGraph.compareClearBtn.addEventListener('click', clearGuildComparePlayer);

  function pad60(arr) {
    return Array(Math.max(0, 60 - arr.length)).fill(0).concat(arr);
  }

  function setGuildGraphLoading(loading) {
    const canvas = guildGraph.canvas;
    const wrap   = canvas ? canvas.parentElement : null;
    if (!wrap) return;
    let loader = wrap.querySelector('.graph-loader');
    if (loading) {
      canvas.style.opacity = '0.3';
      if (!loader) {
        loader = document.createElement('div');
        loader.className = 'graph-loader';
        loader.textContent = 'Loading\u2026';
        loader.style.cssText = 'position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-size:0.9rem;color:var(--text-dim);pointer-events:none;';
        wrap.style.position = 'relative';
        wrap.appendChild(loader);
      }
      loader.style.display = 'flex';
    } else {
      canvas.style.opacity = '';
      if (loader) loader.style.display = 'none';
    }
  }

  async function initGuildGraph() {
    const canvas   = guildGraph.canvas;
    const wrap     = canvas ? canvas.parentElement : null;
    guildGraphState.graphReady = false;
    guildGraphState.data = null;
    setGuildCompareEnabled(false, 'Loading activity data\u2026');
    setGuildGraphLoading(true);

    function setGraphMessage(msg) {}
    function clearGraphMessage() {}

    // Hide add button and metric rows until data is ready
    guildGraph.addBtn.style.display = 'none';
    guildGraph.rowsWrap.innerHTML   = '';

    // Poll guild metrics-history until ready
    const MAX_ATTEMPTS = 40; // 40 × 3s = 2 min max
    let gs = null;
    const query = METRICS_DEBUG_ENABLED ? '?debug=1' : '';
    const path = `/api/guild/prefix/${encodeURIComponent(GUILD_PREFIX)}/metrics-history${query}`;

    for (let i = 0; i < MAX_ATTEMPTS; i++) {
      try {
        const resp = await apiFetch(path);
        cacheGuildMetricsDebug(resp);
        const metricDates = Array.isArray(resp.metricDates) ? resp.metricDates : (Array.isArray(resp.dates) ? resp.dates : []);
        const metrics = (resp && resp.metrics) ? resp.metrics : {};
        const hasHistory = metricDates.length > 0 || GUILD_GRAPH_METRICS.some(m => Array.isArray(metrics[m.key]) && metrics[m.key].length);
        if (hasHistory) {
          gs = { metricDates: metricDates };
          GUILD_GRAPH_METRICS.forEach(m => {
            gs[m.key] = Array.isArray(metrics[m.key]) ? metrics[m.key] : [];
          });
          gs[GUILD_OVERFLOW_KEY] = Array.isArray(metrics[GUILD_OVERFLOW_KEY]) ? metrics[GUILD_OVERFLOW_KEY] : [];
          window.guildStatsCache = gs;
          break;
        }
      } catch (e) {
        // keep polling
      }
      // Wait 3s but tick the message every second
      for (let s = 1; s <= 3; s++) {
        await new Promise(r => setTimeout(r, 1000));
        setGraphMessage(`Loading activity data… (${i * 3 + s}s)`);
      }
    }

    if (!gs) {
      setGuildGraphLoading(false);
      setGuildCompareEnabled(false, 'Activity data unavailable.');
      return false;
    }

    setGuildGraphLoading(false);

    const data = {};
    GUILD_GRAPH_METRICS.forEach(m => {
      data[m.key] = gs[m.key] ? pad60(gs[m.key]) : Array(60).fill(0);
    });
    data[GUILD_OVERFLOW_KEY] = gs[GUILD_OVERFLOW_KEY] ? pad60(gs[GUILD_OVERFLOW_KEY]) : Array(60).fill(0);
    guildGraphState.data     = data;
    guildGraph.selectedDayOffset = null;
    guildGraph.days          = parseInt(guildGraph.range.value);
    guildGraph.daysLbl.textContent = guildGraph.days + 'd';
    renderGuildMetricRows();
    refreshGuildGraph();
    guildGraphState.graphReady = true;
    setGuildCompareEnabled(true);
    maybeLogGuildDebug();
    return true;
  }

  function refreshGuildGraph() {
    if (!guildGraphState.data) return;
    const hasCompare = isGuildComparing();
    const rawSeries  = [];

    guildGraph.metrics.forEach((key, i) => {
      rawSeries.push({
        key,
        data:   guildGraphState.data[key] ? guildGraphState.data[key].slice(60 - guildGraph.days) : [],
        color:  GraphShared.getSeriesColors()[i],
        player: 'Guild',
        dashed: false,
      });
      if (!hasCompare && key === 'totalMembers') {
        const totalData = guildGraphState.data.totalMembers
          ? guildGraphState.data.totalMembers.slice(60 - guildGraph.days)
          : [];
        const overflowData = guildGraphState.data[GUILD_OVERFLOW_KEY]
          ? guildGraphState.data[GUILD_OVERFLOW_KEY].slice(60 - guildGraph.days)
          : [];
        const queueLineData = overflowData.map((overflowVal, idx) => {
          const baseVal = totalData[idx];
          if (!Number.isFinite(overflowVal) || !Number.isFinite(baseVal)) return null;
          return overflowVal > baseVal ? overflowVal : null;
        });
        const hasQueueDays = queueLineData.some(v => Number.isFinite(v));
        if (hasQueueDays) {
          rawSeries.push({
            key: GUILD_QUEUE_METRIC.key,
            data: queueLineData,
            color: GraphShared.getOverflowColor(),
            player: 'Guild',
            dashed: false,
            disableFill: true,
            fillBetweenBase: true,
            baseData: totalData,
            drawTransitionToBase: true,
          });
        }
      }
      if (hasCompare) {
        rawSeries.push({
          key,
          data:   guildGraphState.compareData[key] ? guildGraphState.compareData[key].slice(60 - guildGraph.days) : [],
          color:  GraphShared.getSeriesColors()[i],
          player: guildGraphState.compareUsername,
          dashed: true,
        });
      }
    });
    const drawSeries = rawSeries.slice();
    if (!hasCompare) {
      drawSeries.sort((a, b) => {
        if (a.key === GUILD_QUEUE_METRIC.key && b.key === 'totalMembers') return -1;
        if (a.key === 'totalMembers' && b.key === GUILD_QUEUE_METRIC.key) return 1;
        return 0;
      });
    }
    const maxLen = Math.max(0, ...drawSeries.map(s => (s.data && s.data.length) || 0));
    const selectedEndIndex = resolveGuildGraphSelectedIndex(guildGraph.selectedDayOffset, maxLen);
    drawGuildGraph(guildGraph.canvas, drawSeries);
    updateGuildLegend(rawSeries);
    updateGuildSummaries(rawSeries.filter(s => s.key !== GUILD_QUEUE_METRIC.key), selectedEndIndex);
  }

  function fmtYLabel(n) {
    if (Math.abs(n) >= 1000000) return (n / 1000000).toFixed(1) + 'M';
    if (Math.abs(n) >= 1000) return Math.round(n / 1000) + 'K';
    return String(Math.round(n * 10) / 10).replace('.', ',');
  }

  function drawGuildGraph(canvas, seriesList) {
    guildGraph.hoverModel = GraphShared.drawGraphCanvas(canvas, seriesList, {
      height: 220,
      selectedDayOffset: guildGraph.selectedDayOffset,
      formatYAxisLabel: fmtYLabel,
    });
  }

  function updateGuildLegend(seriesList) {
    guildGraph.legendWrap.innerHTML = '';
    if (isGuildComparing()) {
      const compareLegend = document.createElement('span');
      compareLegend.className = 'graph-legend-player-pair';
      compareLegend.innerHTML = `
        <span class="graph-legend-item"><span class="legend-line legend-line-player-solid"></span><span class="legend-player-tag">Guild</span></span>
        <span class="graph-legend-item"><span class="legend-line dashed legend-line-player-dashed"></span><span class="legend-player-tag compare">${guildGraphState.compareUsername}</span></span>`;
      guildGraph.legendWrap.appendChild(compareLegend);
      return;
    }
    const seenKeys = new Set();
    seriesList.forEach(s => {
      if (seenKeys.has(s.key)) return;
      seenKeys.add(s.key);
      const m    = getGuildMetricConfig(s.key);
      const item = document.createElement('span');
      item.className = 'graph-legend-item';
      item.innerHTML = `<span class="legend-line" style="background:${s.color.line}"></span> ${m ? m.label : s.key}`;
      guildGraph.legendWrap.appendChild(item);
    });
  }

  function updateGuildSummaries(seriesList, selectedEndIndex) {
    guildGraph.summaryWrap.innerHTML = '';
    const hasCompare = isGuildComparing();

    function appendSection(s, showLabel) {
      const data = s.data;
      if (!data || !data.length) return;
      const m   = getGuildMetricConfig(s.key);
      const dec = m ? m.decimals : 0;
      const f   = v => dec === 0 ? Math.round(v).toLocaleString() : v.toFixed(dec).replace('.', ',');
      const stats = GraphShared.computeSummaryStats(data, selectedEndIndex);
      if (!stats) return;
      const latest = stats.latest;
      const sum = stats.sum;
      const avg = stats.avg;
      const median = stats.median;
      const latestLabel = stats.latestLabel;
      const section = document.createElement('div');
      section.className = 'graph-summary-section';
      const labelHtml = showLabel === false
        ? ''
        : `<div class="graph-summary-label"><span class="metric-color-dot" style="background:${s.color.line}"></span>${m ? m.label : s.key}</div>`;
      section.innerHTML = `
        ${labelHtml}
        <div class="graph-summary">
          <div class="graph-stat-item"><span class="graph-stat-val">${f(latest)}</span><span class="graph-stat-lbl">${latestLabel}</span></div>
          <div class="graph-stat-item"><span class="graph-stat-val">${f(avg)}</span><span class="graph-stat-lbl">Average</span></div>
          <div class="graph-stat-item"><span class="graph-stat-val">${f(median)}</span><span class="graph-stat-lbl">Median</span></div>
          <div class="graph-stat-item"><span class="graph-stat-val positive">+${f(sum)}</span><span class="graph-stat-lbl">Total Δ</span></div>
        </div>`;
      guildGraph.summaryWrap.appendChild(section);
    }

    if (!hasCompare) {
      seriesList.forEach(s => appendSection(s, true));
    } else {
      [{ label: 'Guild', dashed: false }, { label: guildGraphState.compareUsername, dashed: true }].forEach(p => {
        const header = document.createElement('div');
        header.className = 'graph-summary-player-header';
        const lineClass = p.dashed ? 'player-line-sample dashed' : 'player-line-sample player-line-sample-solid';
        header.innerHTML = `<span class="${lineClass}"></span>${p.label}`;
        guildGraph.summaryWrap.appendChild(header);
        seriesList.filter(s => !!s.dashed === p.dashed).forEach(s => appendSection(s, false));
      });
    }
  }

  window.addEventListener('resize', () => {
    if (guildGraphState.data) refreshGuildGraph();
    scheduleGuildViewLabelCompaction();
  });
  window.addEventListener('themechange', () => { if (guildGraphState.data) { renderGuildMetricRows(); refreshGuildGraph(); } });
  window.addEventListener('frontend-metric-mask-updated', function () {
    if (state.guildApiData) {
      renderGuild(state.guildApiData);
      if (guildGraphState.data) refreshGuildGraph();
    }
  });
  scheduleGuildViewLabelCompaction();

  // init share buttons for all graph panels
  if (window.GraphShared && window.GraphShared.initShareButtons) {
    window.GraphShared.initShareButtons();
  }

  /* Statistics view */
  const STATS_RANK_ORDER = ['owner', 'chief', 'strategist', 'captain', 'recruiter', 'recruit'];
  const STATS_METRICS = [
    { key: 'playtime_hours',   label: 'Playtime (hours)',  decimals: 1 },
    { key: 'wars',             label: 'Wars',              decimals: 1 },
    { key: 'total_level',      label: 'Total Level',       decimals: 0 },
    { key: 'mobs_killed',      label: 'Mobs Killed',       decimals: 0 },
    { key: 'chests_found',     label: 'Chests Found',      decimals: 0 },
    { key: 'dungeons_total',   label: 'Dungeons Total',    decimals: 0 },
    { key: 'raids_total',      label: 'Raids Total',       decimals: 0 },
    { key: 'guild_raids',      label: 'Guild Raids Total', decimals: 0 },
    { key: 'world_events',     label: 'World Events',      decimals: 0 },
    { key: 'loot_runs',        label: 'Lootruns',          decimals: 0 },
    { key: 'caves',            label: 'Caves',             decimals: 0 },
    { key: 'completed_quests', label: 'Completed Quests',  decimals: 0 },
    { key: 'pvp_kills',        label: 'PvP Kills',         decimals: 0 },
    { key: 'pvp_deaths',       label: 'PvP Deaths',        decimals: 0 },
    { key: 'recruited',        label: 'Recruited Players', decimals: 1 },
    { key: 'event_points',     label: 'Event Points',      decimals: 1 },
    { key: 'quest_points',     label: 'Quest Points',      decimals: 1 },
  ];

  function ensureGuildStatisticsLoaded() {
    if (guildStatsState.loaded && guildStatsState.data) {
      renderGuildStatistics();
      return Promise.resolve(guildStatsState.data);
    }
    if (guildStatsState.loading) {
      return new Promise(function (resolve, reject) {
        var attempts = 0;
        var check = function () {
          if (guildStatsState.loaded && guildStatsState.data) return resolve(guildStatsState.data);
          if (!guildStatsState.loading) return reject(new Error('Statistics failed to load'));
          attempts++;
          if (attempts > 200) return reject(new Error('Statistics load timed out'));
          setTimeout(check, 50);
        };
        check();
      });
    }
    return loadGuildStatistics();
  }

  async function loadGuildStatistics() {
    guildStatsState.loading = true;
    const container = document.getElementById('guildStatisticsView');
    if (container) {
      const filterSummary = document.getElementById('guildStatsFilterSummary');
      if (filterSummary) filterSummary.textContent = 'Loading guild statistics\u2026';
    }
    try {
      const result = await DataCache.cachedFetch('/api/guild/statistics');
      const data = result && result.data;
      if (!data || !data.available) {
        renderGuildStatisticsUnavailable();
        throw new Error('Statistics not available');
      }
      if (_currentGuildQueue && data.queue) data.queue.current = _currentGuildQueue;
      guildStatsState.data = data;
      guildStatsState.loaded = true;
      buildGuildStatsRankChips();
      bindGuildStatsFilters();
      renderGuildStatistics();
      return data;
    } catch (err) {
      renderGuildStatisticsUnavailable(err && err.message);
      throw err;
    } finally {
      guildStatsState.loading = false;
    }
  }

  function renderGuildStatisticsUnavailable(msg) {
    const summary = document.getElementById('guildStatsFilterSummary');
    if (summary) {
      summary.textContent = msg
        ? '\u26a0 Could not load statistics: ' + msg
        : '\u26a0 Statistics are not available right now.';
    }
    ['guildStatsRankDist', 'guildStatsQueue', 'guildStatsFlow', 'guildStatsLeavesByRank',
     'guildStatsLeavesByTenure', 'guildStatsAverages', 'guildStatsEsiPointsByRank',
     'guildStatsSnipesByRank', 'guildStatsSnipeRolesByRank',
     'guildStatsTopRecruiters'].forEach(function (id) {
      const el = document.getElementById(id);
      if (el) el.innerHTML = '';
    });
  }

  function buildGuildStatsRankChips() {
    const wrap = document.getElementById('guildStatsRankChips');
    if (!wrap) return;
    wrap.innerHTML = '';
    STATS_RANK_ORDER.forEach(function (rank) {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'guild-stats-rank-chip guild-rank-' + rank;
      chip.dataset.rank = rank;
      chip.textContent = capFirst(rank);
      chip.addEventListener('click', function () {
        if (guildStatsState.filterRanks.has(rank)) {
          guildStatsState.filterRanks.delete(rank);
          chip.classList.remove('active');
        } else {
          guildStatsState.filterRanks.add(rank);
          chip.classList.add('active');
        }
        renderGuildStatistics();
      });
      wrap.appendChild(chip);
    });
  }

  function bindGuildStatsFilters() {
    const afterEl  = document.getElementById('guildStatsAfter');
    const beforeEl = document.getElementById('guildStatsBefore');
    const reset    = document.getElementById('guildStatsResetBtn');
    if (afterEl && !afterEl.dataset.bound) {
      afterEl.dataset.bound = '1';
      afterEl.addEventListener('change', function () {
        guildStatsState.filterAfter = this.value || '';
        renderGuildStatistics();
      });
    }
    if (beforeEl && !beforeEl.dataset.bound) {
      beforeEl.dataset.bound = '1';
      beforeEl.addEventListener('change', function () {
        guildStatsState.filterBefore = this.value || '';
        renderGuildStatistics();
      });
    }
    if (reset && !reset.dataset.bound) {
      reset.dataset.bound = '1';
      reset.addEventListener('click', function () {
        guildStatsState.filterRanks.clear();
        guildStatsState.filterAfter  = '';
        guildStatsState.filterBefore = '';
        if (afterEl)  afterEl.value  = '';
        if (beforeEl) beforeEl.value = '';
        document.querySelectorAll('#guildStatsRankChips .guild-stats-rank-chip').forEach(function (el) {
          el.classList.remove('active');
        });
        renderGuildStatistics();
      });
    }
  }

  function statsDateInRange(value) {
    const after  = guildStatsState.filterAfter;
    const before = guildStatsState.filterBefore;
    if (!after && !before) return true;
    if (!value) return false;
    const day = String(value).slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
    if (after && day < after) return false;
    if (before && day > before) return false;
    return true;
  }

  function statsFilterMemberByRank(m) {
    return !guildStatsState.filterRanks.size || guildStatsState.filterRanks.has(m.rank || '');
  }

  function statsFilterMember(m) {
    return statsFilterMemberByRank(m) && statsDateInRange(m.joined);
  }

  function statsFilterEvent(ev) {
    if (guildStatsState.filterRanks.size && !guildStatsState.filterRanks.has(ev.rank || '')) return false;
    return statsDateInRange(ev.timestamp);
  }

  function statsSumDays(days) {
    if (!days) return 0;
    let sum = 0;
    Object.keys(days).forEach(function (day) {
      if (statsDateInRange(day)) sum += Number(days[day]) || 0;
    });
    return sum;
  }

  function statsWindowSnipes(log) {
    const out = { count: 0, points: 0, roles: {} };
    (log || []).forEach(function (entry) {
      if (!statsDateInRange(entry[0])) return;
      out.count += 1;
      out.points += Number(entry[1]) || 0;
      const role = entry[2] || 'Unknown';
      out.roles[role] = (out.roles[role] || 0) + 1;
    });
    return out;
  }

  function statsScopeMembers(members) {
    if (!guildStatsState.filterAfter && !guildStatsState.filterBefore) return members;
    return members.map(function (m) {
      const snipes = statsWindowSnipes(m.snipe_log);
      return Object.assign({}, m, {
        esi_points:   statsSumDays(m.ep_days),
        recruited:    statsSumDays(m.recruited_days),
        snipe_count:  snipes.count,
        snipe_points: snipes.points,
        snipe_roles:  snipes.roles,
      });
    });
  }

  function statsAverage(values) {
    if (!values.length) return 0;
    let sum = 0;
    for (let i = 0; i < values.length; i++) sum += values[i];
    return sum / values.length;
  }

  function statsMedian(values) {
    if (!values.length) return 0;
    const arr = values.slice().sort((a, b) => a - b);
    const m = Math.floor(arr.length / 2);
    return arr.length % 2 ? arr[m] : (arr[m - 1] + arr[m]) / 2;
  }

  function statsFmt(value, decimals) {
    if (!Number.isFinite(value)) return '0';
    if (decimals && decimals > 0) {
      return Number(value).toLocaleString(undefined, {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
      });
    }
    return Math.round(value).toLocaleString();
  }

  function statsFmtTenure(seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0) return '\u2014';
    const days = seconds / 86400;
    if (days < 1) {
      const hrs = Math.max(1, Math.round(seconds / 3600));
      return hrs + 'h';
    }
    if (days < 30) return days.toFixed(1) + 'd';
    const months = days / 30.4375;
    if (months < 12) return months.toFixed(1) + 'mo';
    return (days / 365.25).toFixed(1) + 'y';
  }

  function statsParseIso(value) {
    if (!value) return null;
    const d = new Date(value);
    return isNaN(d.getTime()) ? null : d;
  }

  function statsWeeksBetween(timestamps) {
    if (!timestamps.length) return 0;
    let min = Infinity;
    let max = -Infinity;
    for (let i = 0; i < timestamps.length; i++) {
      const v = timestamps[i];
      if (v < min) min = v;
      if (v > max) max = v;
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) return 0;
    return Math.max(1, (max - min) / (7 * 86400000));
  }

  function statsBuildBar(label, value, total, color, valueText) {
    const pct = total > 0 ? (value / total) * 100 : 0;
    const widthPct = Math.max(0, Math.min(100, pct));
    return (
      '<div class="guild-stats-bar-row">' +
      '  <span class="guild-stats-bar-label">' + label + '</span>' +
      '  <div class="guild-stats-bar-track">' +
      '    <div class="guild-stats-bar-fill" style="width:' + widthPct.toFixed(2) + '%;background:' + color + '"></div>' +
      '  </div>' +
      '  <span class="guild-stats-bar-value">' + (valueText != null ? valueText : value) + '</span>' +
      '  <span class="guild-stats-bar-pct">' + pct.toFixed(1) + '%</span>' +
      '</div>'
    );
  }

  function statsRankColor(rank) {
    switch (rank) {
      case 'owner':      return 'var(--guild-owner)';
      case 'chief':      return 'var(--guild-chief)';
      case 'strategist': return 'var(--guild-strategist)';
      case 'captain':    return 'var(--guild-captain)';
      case 'recruiter':  return 'var(--guild-recruiter)';
      case 'recruit':    return 'var(--guild-recruit)';
      default:           return 'var(--text-faint)';
    }
  }

  function renderGuildStatistics() {
    if (!guildStatsState.data) return;
    const data = guildStatsState.data;
    const allMembers = data.members || [];
    const rankMembers = allMembers.filter(statsFilterMemberByRank);
    const joinedMembers = allMembers.filter(statsFilterMember);
    const scopedMembers = statsScopeMembers(rankMembers);

    const summary = document.getElementById('guildStatsFilterSummary');
    if (summary) {
      const parts = [];
      parts.push('Showing ' + rankMembers.length + ' / ' + allMembers.length + ' members');
      if (guildStatsState.filterAfter || guildStatsState.filterBefore) {
        parts.push(joinedMembers.length + ' joined in range');
      }
      if (guildStatsState.filterRanks.size) {
        parts.push('Ranks: ' + Array.from(guildStatsState.filterRanks).map(capFirst).join(', '));
      }
      if (guildStatsState.filterAfter)  parts.push('After ' + guildStatsState.filterAfter);
      if (guildStatsState.filterBefore) parts.push('Before ' + guildStatsState.filterBefore);
      summary.textContent = parts.join('  \u00b7  ');
    }

    renderStatsRankDistribution(joinedMembers);
    renderStatsQueue(data.queue);
    renderStatsFlow(data.joins, data.leaves);
    renderStatsLeavesByRank(data.leaves);
    renderStatsLeavesByTenure(data.leaves);
    renderStatsAverages(rankMembers);
    renderStatsEsiPointsByRank(scopedMembers);
    renderStatsSnipesByRank(scopedMembers);
    renderStatsSnipeRolesByRank(scopedMembers);
    renderStatsTopRecruiters(scopedMembers);
  }

  function renderStatsRankDistribution(members) {
    const wrap = document.getElementById('guildStatsRankDist');
    if (!wrap) return;

    if (!members.length) {
      wrap.innerHTML = '<div class="guild-stats-empty">No members match the current filters.</div>';
      return;
    }

    // Sort current players by their join date (newest first) before tallying
    const sorted = members.slice().sort(function (a, b) {
      const aj = a.joined || '';
      const bj = b.joined || '';
      if (aj === bj) return 0;
      return aj < bj ? 1 : -1;
    });

    const counts = {};
    STATS_RANK_ORDER.forEach(r => counts[r] = 0);
    sorted.forEach(m => {
      const r = m.rank || 'recruit';
      counts[r] = (counts[r] || 0) + 1;
    });
    const total = sorted.length;
    let html = '';
    STATS_RANK_ORDER.forEach(function (r) {
      const v = counts[r] || 0;
      html += statsBuildBar(
        '<span class="guild-rank-badge guild-rank-' + r + '">' + capFirst(r) + '</span>',
        v, total, statsRankColor(r), v.toLocaleString()
      );
    });
    wrap.innerHTML = html;
  }

  function renderStatsQueue(queue) {
    const wrap = document.getElementById('guildStatsQueue');
    if (!wrap || !queue) return;
    const rawHistory = Array.isArray(queue.history) ? queue.history : [];
    const history = rawHistory.filter(h => statsDateInRange(h.date || h.timestamp));
    const totals = history.map(h => Number(h.total) || 0);
    const dailyAvg = totals.length ? statsAverage(totals) : 0;
    const weeklyAvg = dailyAvg * 7;  // average people-days per week (avg daily * 7)
    const weeklyMean = totals.length ? statsAverage(weeklyChunk(totals, 7)) : 0;
    const median = statsMedian(totals);
    const max = totals.length ? Math.max.apply(null, totals) : 0;
    const current = queue.current ? fmt(queue.current.total) : 'N/A';
    wrap.innerHTML =
      '<div class="guild-stats-grid">' +
        statsCell('Current', current) +
        statsCell('Avg / day',    statsFmt(dailyAvg, 1)) +
        statsCell('Avg / week',   statsFmt(weeklyMean, 1)) +
        statsCell('Median / day', statsFmt(median, 1)) +
        statsCell('Peak / day',   max.toLocaleString()) +
        statsCell('Days sampled', totals.length.toLocaleString()) +
      '</div>';
  }

  function weeklyChunk(values, size) {
    if (!values.length) return [];
    const out = [];
    for (let i = 0; i < values.length; i += size) {
      const slice = values.slice(i, i + size);
      if (!slice.length) continue;
      let s = 0;
      for (let j = 0; j < slice.length; j++) s += slice[j];
      out.push(s / slice.length);
    }
    return out;
  }

  function statsCell(label, value) {
    return '<div class="guild-stats-cell"><span class="guild-stats-cell-value">' + value +
      '</span><span class="guild-stats-cell-label">' + label + '</span></div>';
  }

  function renderStatsFlow(joins, leaves) {
    const wrap = document.getElementById('guildStatsFlow');
    if (!wrap) return;
    joins  = (joins  || []).filter(statsFilterEvent);
    leaves = (leaves || []).filter(statsFilterEvent);
    const joinTs  = joins .map(j => +new Date(j.timestamp)).filter(t => Number.isFinite(t));
    const leaveTs = leaves.map(j => +new Date(j.timestamp)).filter(t => Number.isFinite(t));
    const allTs = joinTs.concat(leaveTs);
    const weeks = statsWeeksBetween(allTs);
    const joinsPerWeek  = joinTs.length  / Math.max(1, weeks);
    const leavesPerWeek = leaveTs.length / Math.max(1, weeks);
    const net = joinsPerWeek - leavesPerWeek;
    const netSign = net > 0 ? '+' : (net < 0 ? '\u2212' : '');
    wrap.innerHTML =
      '<div class="guild-stats-grid">' +
        statsCell('Joins (total)',     joinTs.length.toLocaleString()) +
        statsCell('Leaves (total)',    leaveTs.length.toLocaleString()) +
        statsCell('Joins / week',      statsFmt(joinsPerWeek, 1)) +
        statsCell('Leaves / week',     statsFmt(leavesPerWeek, 1)) +
        statsCell('Net / week',        netSign + statsFmt(Math.abs(net), 1)) +
        statsCell('Span (weeks)',      statsFmt(weeks, 1)) +
      '</div>';
  }

  function renderStatsLeavesByRank(leaves) {
    const wrap = document.getElementById('guildStatsLeavesByRank');
    if (!wrap) return;
    const list = (leaves || []).filter(statsFilterEvent);
    if (!list.length) {
      wrap.innerHTML = '<div class="guild-stats-empty">No leave events match the filters.</div>';
      return;
    }
    const counts = {};
    STATS_RANK_ORDER.forEach(r => counts[r] = 0);
    list.forEach(function (e) {
      const r = (e.rank || 'recruit').toLowerCase();
      counts[r] = (counts[r] || 0) + 1;
    });
    let html = '';
    STATS_RANK_ORDER.forEach(function (r) {
      html += statsBuildBar(
        '<span class="guild-rank-badge guild-rank-' + r + '">' + capFirst(r) + '</span>',
        counts[r] || 0, list.length, statsRankColor(r), (counts[r] || 0).toLocaleString()
      );
    });
    wrap.innerHTML = html;
  }

  function renderStatsLeavesByTenure(leaves) {
    const wrap = document.getElementById('guildStatsLeavesByTenure');
    if (!wrap) return;
    const list = (leaves || []).filter(statsFilterEvent).filter(e => Number.isFinite(e.tenure_seconds));
    if (!list.length) {
      wrap.innerHTML = '<div class="guild-stats-empty">No tenure data available for the filtered leaves.</div>';
      return;
    }
    const buckets = [
      { label: '< 1 day',     min: 0,                max: 86400 },
      { label: '1\u20137 days',  min: 86400,            max: 7 * 86400 },
      { label: '1\u20134 weeks', min: 7 * 86400,        max: 28 * 86400 },
      { label: '1\u20133 mo',    min: 28 * 86400,       max: 90 * 86400 },
      { label: '3\u20136 mo',    min: 90 * 86400,       max: 180 * 86400 },
      { label: '6\u201312 mo',   min: 180 * 86400,      max: 365 * 86400 },
      { label: '\u2265 1 year',  min: 365 * 86400,      max: Infinity },
    ];
    const counts = buckets.map(() => 0);
    let totalTenure = 0;
    list.forEach(function (e) {
      const t = e.tenure_seconds;
      totalTenure += t;
      for (let i = 0; i < buckets.length; i++) {
        if (t >= buckets[i].min && t < buckets[i].max) { counts[i]++; break; }
      }
    });
    const tenures = list.map(e => e.tenure_seconds).sort((a, b) => a - b);
    const median = tenures[Math.floor(tenures.length / 2)] || 0;
    const avg = totalTenure / list.length;
    let html =
      '<div class="guild-stats-grid" style="margin-bottom:0.6rem">' +
        statsCell('Avg tenure',    statsFmtTenure(avg)) +
        statsCell('Median tenure', statsFmtTenure(median)) +
        statsCell('Sample size',   list.length.toLocaleString()) +
      '</div>';
    buckets.forEach(function (b, i) {
      html += statsBuildBar(b.label, counts[i], list.length, 'var(--stats-bar)', counts[i].toLocaleString());
    });
    wrap.innerHTML = html;
  }

  function renderStatsAverages(members) {
    const wrap = document.getElementById('guildStatsAverages');
    if (!wrap) return;
    if (!members.length) { wrap.innerHTML = '<div class="guild-stats-empty">No members match the current filters.</div>'; return; }
    let html = '<div class="guild-stats-averages-grid">';
    STATS_METRICS.forEach(function (metric) {
      const values = members.map(m => Number(m[metric.key]) || 0);
      const avg = statsAverage(values);
      const med = statsMedian(values);
      const max = Math.max.apply(null, values);
      html +=
        '<div class="guild-stats-avg-card">' +
          '<div class="guild-stats-avg-label">' + metric.label + '</div>' +
          '<div class="guild-stats-avg-value">' + statsFmt(avg, metric.decimals) + '</div>' +
          '<div class="guild-stats-avg-meta">' +
            '<span>median ' + statsFmt(med, metric.decimals) + '</span>' +
            '<span>max ' + statsFmt(max, metric.decimals) + '</span>' +
          '</div>' +
        '</div>';
    });
    html += '</div>';
    wrap.innerHTML = html;
  }

  function renderStatsEsiPointsByRank(members) {
    const wrap = document.getElementById('guildStatsEsiPointsByRank');
    if (!wrap) return;
    if (!members.length) {
      wrap.innerHTML = '<div class="guild-stats-empty">No members match the current filters.</div>';
      return;
    }
    const totals = {};
    const counts = {};
    STATS_RANK_ORDER.forEach(function (r) { totals[r] = 0; counts[r] = 0; });
    let grandTotal = 0;
    members.forEach(function (m) {
      const r = m.rank || 'recruit';
      const pts = Number(m.esi_points) || 0;
      totals[r] = (totals[r] || 0) + pts;
      counts[r] = (counts[r] || 0) + 1;
      grandTotal += pts;
    });
    let html = '';
    STATS_RANK_ORDER.forEach(function (r) {
      const v = totals[r] || 0;
      const n = counts[r] || 0;
      const avg = n > 0 ? v / n : 0;
      const valueText = v.toLocaleString() + ' <span style="color:var(--text-faint);font-size:0.8em">(avg ' + statsFmt(avg, 1) + ')</span>';
      html += statsBuildBar(
        '<span class="guild-rank-badge guild-rank-' + r + '">' + capFirst(r) + '</span>',
        v, grandTotal, statsRankColor(r), valueText
      );
    });
    wrap.innerHTML = html;
  }

  function renderStatsSnipesByRank(members) {
    const wrap = document.getElementById('guildStatsSnipesByRank');
    if (!wrap) return;
    if (!members.length) {
      wrap.innerHTML = '<div class="guild-stats-empty">No members match the current filters.</div>';
      return;
    }
    const counts = {};
    const points = {};
    STATS_RANK_ORDER.forEach(function (r) { counts[r] = 0; points[r] = 0; });
    let totalSnipes = 0;
    members.forEach(function (m) {
      const r = m.rank || 'recruit';
      const c = Number(m.snipe_count) || 0;
      const p = Number(m.snipe_points) || 0;
      counts[r] = (counts[r] || 0) + c;
      points[r] = (points[r] || 0) + p;
      totalSnipes += c;
    });
    if (!totalSnipes) {
      wrap.innerHTML = '<div class="guild-stats-empty">No snipes recorded for the current filters.</div>';
      return;
    }
    let html = '';
    STATS_RANK_ORDER.forEach(function (r) {
      const v = counts[r] || 0;
      const p = points[r] || 0;
      const valueText = v.toLocaleString() +
        ' <span style="color:var(--text-faint);font-size:0.8em">(' + p.toLocaleString() + ' pts)</span>';
      html += statsBuildBar(
        '<span class="guild-rank-badge guild-rank-' + r + '">' + capFirst(r) + '</span>',
        v, totalSnipes, statsRankColor(r), valueText
      );
    });
    wrap.innerHTML = _safeSanitize(html);
  }

  function renderStatsSnipeRolesByRank(members) {
    const wrap = document.getElementById('guildStatsSnipeRolesByRank');
    if (!wrap) return;
    if (!members.length) {
      wrap.innerHTML = '<div class="guild-stats-empty">No members match the current filters.</div>';
      return;
    }
    const ROLE_ORDER = ['DPS', 'Tank', 'Healer', 'Solo'];
    const seenRoles = new Set();
    const byRank = {};
    STATS_RANK_ORDER.forEach(function (r) { byRank[r] = {}; });
    let grandTotal = 0;
    members.forEach(function (m) {
      const rank = m.rank || 'recruit';
      const roles = m.snipe_roles || {};
      Object.keys(roles).forEach(function (role) {
        const n = Number(roles[role]) || 0;
        if (!n) return;
        seenRoles.add(role);
        if (!byRank[rank]) byRank[rank] = {};
        byRank[rank][role] = (byRank[rank][role] || 0) + n;
        grandTotal += n;
      });
    });
    if (!grandTotal) {
      wrap.innerHTML = '<div class="guild-stats-empty">No snipe roles recorded for the current filters.</div>';
      return;
    }
    const orderedRoles = ROLE_ORDER.filter(function (r) { return seenRoles.has(r); })
      .concat(Array.from(seenRoles).filter(function (r) { return ROLE_ORDER.indexOf(r) === -1; }).sort());
    let html = '';
    STATS_RANK_ORDER.forEach(function (r) {
      const roles = byRank[r] || {};
      const rankTotal = orderedRoles.reduce(function (sum, role) { return sum + (roles[role] || 0); }, 0);
      if (!rankTotal) return;
      const badges = orderedRoles.map(function (role) {
        const n = roles[role] || 0;
        if (!n) return '';
        return snipeRoleBadge(role) +
          '<span class="snipe-role-count">\u00D7' + fmt(n) + '</span>';
      }).join('');
      html +=
        '<div class="guild-stats-snipe-rank-row">' +
          '<span class="guild-rank-badge guild-rank-' + r + '">' + capFirst(r) + '</span>' +
          '<span class="guild-stats-snipe-rank-roles">' + badges + '</span>' +
          '<span class="guild-stats-snipe-rank-total">' + rankTotal.toLocaleString() + '</span>' +
        '</div>';
    });
    wrap.innerHTML = _safeSanitize(html ||
      '<div class="guild-stats-empty">No snipe roles recorded for the current filters.</div>');
  }

  function renderStatsTopRecruiters(members) {
    const wrap = document.getElementById('guildStatsTopRecruiters');
    if (!wrap) return;
    const list = members
      .filter(m => (m.recruited || 0) > 0)
      .sort((a, b) => (b.recruited || 0) - (a.recruited || 0))
      .slice(0, 15);
    if (!list.length) {
      wrap.innerHTML = '<div class="guild-stats-empty">No recruits recorded for the current filters.</div>';
      return;
    }
    let html = '';
    list.forEach(function (m, i) {
      const rankClass = i === 0 ? 'top1' : i === 1 ? 'top2' : i === 2 ? 'top3' : '';
      const safeRank = m.rank ? String(m.rank).replace(/[^a-z]/gi, '') : '';
      const rank = safeRank ? '<span class="guild-rank-badge guild-rank-' + safeRank + '">' + escHtml(capFirst(safeRank)) + '</span>' : '';
      html +=
        '<div class="guild-stats-leaderboard-row">' +
          '<span class="guild-member-rank-num ' + rankClass + '">#' + (i + 1) + '</span>' +
          '<span class="guild-member-name guild-log-name-link" data-username="' + escAttr(m.username) + '">' +
            escHtml(m.username) +
          '</span>' +
          rank +
          '<span class="guild-stats-leaderboard-count">' + (m.recruited || 0).toLocaleString() + ' recruited</span>' +
        '</div>';
    });
    wrap.innerHTML = _safeSanitize(html);
    wrap.querySelectorAll('.guild-log-name-link').forEach(function (el) {
      el.addEventListener('click', function () { window.goToPlayer(el.dataset.username); });
    });
  }

  /* download visible views as JSON */
  function isGuildTabVisible(id) {
    const btn = document.getElementById(id);
    if (!btn) return false;
    return btn.style.display !== 'none' && window.getComputedStyle(btn).display !== 'none';
  }

  async function downloadGuildViews() {
    if (!window.DownloadViews) {
      if (typeof window.showToast === 'function') window.showToast('\u26a0 Download helper is not ready yet.', 'warn');
      return;
    }
    if (!state.guildApiData) {
      if (typeof window.showToast === 'function') window.showToast('\u26a0 No guild data loaded.', 'warn');
      return;
    }

    try {
      await ensureGuildStatisticsLoaded();
    } catch (err) { /* continue statistics */ }

    const files = [];

    if (isGuildTabVisible('guildViewGlobal')) {
      const data = state.guildApiData;
      const members = data.members || {};
      const flatMembers = flattenMembers(members);
      const onlinePlayers = getOnlinePlayers(flatMembers);
      const onlineCount = onlinePlayers.length;
      const totalMembers = members.total || flatMembers.length;
      const raidsAgg = aggregateGuildRaids(flatMembers);

      const ownerGroup = members.owner;
      const ownerName = ownerGroup && typeof ownerGroup === 'object'
        ? Object.keys(ownerGroup)[0] || null
        : null;

      const statsTotals = (window.DataCache && typeof window.DataCache.readCache === 'function'
        ? window.DataCache.readCache('/api/guild/stats')
        : null) || {};

      files.push({
        name: 'global.json',
        content: window.DownloadViews.stringify({
          profile: {
            name: data.name || 'Unknown Guild',
            prefix: data.prefix || null,
            level: fmt(data.level),
            xpPercent: data.xpPercent != null ? data.xpPercent : null,
            totalMembers: fmt(totalMembers),
            onlineNow: fmt(onlineCount),
            totalWars: fmt(data.wars),
            founded: fmtDate(data.created),
            owner: ownerName,
          },
          stats: {
            guildLevel: fmt(data.level) + (data.xpPercent != null ? ` (${data.xpPercent}%)` : ''),
            members: fmt(totalMembers),
            onlineNow: fmt(onlineCount),
            queue: _currentGuildQueue ? fmt(_currentGuildQueue.total) : fmt(statsTotals.queueTotal),
            totalWars: fmt(data.wars),
            guildRaids: fmt(raidsAgg.total),
            founded: fmtDate(data.created),
            mobsKilled: statsTotals.mobsKilled != null ? fmt(statsTotals.mobsKilled) : 'N/A',
            questsCompleted: statsTotals.questsCompleted != null ? fmt(statsTotals.questsCompleted) : 'N/A',
            chestsFound: statsTotals.chestsFound != null ? fmt(statsTotals.chestsFound) : 'N/A',
            contentDone: statsTotals.contentDone != null ? fmt(statsTotals.contentDone) : 'N/A',
          },
          raids: raidsAgg,
          members: flatMembers.map(function (m) {
            const memberRaids = (m.globalData && m.globalData.guildRaids) || m.guildRaids;
            return {
              name: m.name,
              role: capFirst(m.role),
              contributed: fmt(m.contributed) + ' XP',
              guildRaids: memberRaids ? fmt(memberRaids.total) : '0',
            };
          }),
          generated_at: new Date().toISOString(),
        }),
      });
    }

    if (isGuildTabVisible('guildViewLogs')) {
      const cached = window.DataCache && typeof window.DataCache.readCache === 'function'
        ? window.DataCache.readCache('/api/guild/member-history')
        : null;
      let events = [];
      if (Array.isArray(cached)) {
        events = cached;
      } else if (cached && cached.events) {
        events = cached.events;
      } else if (cached && cached.data && Array.isArray(cached.data)) {
        events = cached.data;
      } else if (cached && cached.data && cached.data.events) {
        events = cached.data.events;
      }
      const displayedEvents = events
        .filter(function (e) { return e.type !== 'member_count_change'; })
        .slice()
        .reverse();
      files.push({
        name: 'logs.json',
        content: window.DownloadViews.stringify({
          events: displayedEvents,
          generated_at: new Date().toISOString(),
        }),
      });
    }

    if (isGuildTabVisible('guildViewSnipes') && state.guildSnipesData) {
      const s = state.guildSnipesData;
      files.push({
        name: 'snipes.json',
        content: window.DownloadViews.stringify({
          stats: s.stats || {},
          players: s.players || [],
          snipes: s.snipes || [],
          generated_at: new Date().toISOString(),
        }),
      });
    }

    if (guildStatsState.data) {
      const data = guildStatsState.data;
      const allMembers = data.members || [];
      const rankMembers = allMembers.filter(statsFilterMemberByRank);
      const joinedMembers = allMembers.filter(statsFilterMember);
      const scopedMembers = statsScopeMembers(rankMembers);
      const filters = {
        ranks: Array.from(guildStatsState.filterRanks),
        after: guildStatsState.filterAfter || null,
        before: guildStatsState.filterBefore || null,
      };
      const summary = {
        totalMembers: allMembers.length,
        filteredMembers: rankMembers.length,
        joinedInRange: joinedMembers.length,
      };

      const rankDistribution = {};
      STATS_RANK_ORDER.forEach(function (r) { rankDistribution[r] = 0; });
      joinedMembers.forEach(function (m) {
        const r = m.rank || 'recruit';
        rankDistribution[r] = (rankDistribution[r] || 0) + 1;
      });

      const queue = data.queue || {};
      const rawHistory = Array.isArray(queue.history) ? queue.history : [];
      const history = rawHistory.filter(function (h) { return statsDateInRange(h.date || h.timestamp); });
      const totals = history.map(function (h) { return Number(h.total) || 0; });
      const dailyAvg = totals.length ? statsAverage(totals) : 0;
      const weeklyMean = totals.length ? statsAverage(weeklyChunk(totals, 7)) : 0;
      const queueMedian = statsMedian(totals);
      const queueMax = totals.length ? Math.max.apply(null, totals) : 0;
      const currentQueue = queue.current ? fmt(queue.current.total) : 'N/A';
      const queueActivity = {
        current: currentQueue,
        avgPerDay: statsFmt(dailyAvg, 1),
        avgPerWeek: statsFmt(weeklyMean, 1),
        medianPerDay: statsFmt(queueMedian, 1),
        peakPerDay: queueMax.toLocaleString(),
        daysSampled: totals.length.toLocaleString(),
      };

      const joins = (data.joins || []).filter(statsFilterEvent);
      const leaves = (data.leaves || []).filter(statsFilterEvent);
      const joinTs = joins.map(function (j) { return +new Date(j.timestamp); }).filter(Number.isFinite);
      const leaveTs = leaves.map(function (j) { return +new Date(j.timestamp); }).filter(Number.isFinite);
      const allTs = joinTs.concat(leaveTs);
      const weeks = statsWeeksBetween(allTs);
      const joinsPerWeek = joinTs.length / Math.max(1, weeks);
      const leavesPerWeek = leaveTs.length / Math.max(1, weeks);
      const netPerWeek = joinsPerWeek - leavesPerWeek;
      const joinsLeaves = {
        joinsTotal: joinTs.length,
        leavesTotal: leaveTs.length,
        joinsPerWeek: statsFmt(joinsPerWeek, 1),
        leavesPerWeek: statsFmt(leavesPerWeek, 1),
        netPerWeek: (netPerWeek > 0 ? '+' : (netPerWeek < 0 ? '\u2212' : '')) + statsFmt(Math.abs(netPerWeek), 1),
        spanWeeks: statsFmt(weeks, 1),
      };

      const leavesByRank = {};
      STATS_RANK_ORDER.forEach(function (r) { leavesByRank[r] = 0; });
      leaves.forEach(function (e) {
        const r = (e.rank || 'recruit').toLowerCase();
        leavesByRank[r] = (leavesByRank[r] || 0) + 1;
      });

      const TENURE_BUCKETS = [
        { label: '< 1 day',     min: 0,                max: 86400 },
        { label: '1\u20137 days',  min: 86400,            max: 7 * 86400 },
        { label: '1\u20134 weeks', min: 7 * 86400,        max: 28 * 86400 },
        { label: '1\u20133 mo',    min: 28 * 86400,       max: 90 * 86400 },
        { label: '3\u20136 mo',    min: 90 * 86400,       max: 180 * 86400 },
        { label: '6\u201312 mo',   min: 180 * 86400,      max: 365 * 86400 },
        { label: '\u2265 1 year',  min: 365 * 86400,      max: Infinity },
      ];
      const tenureList = leaves.filter(function (e) { return Number.isFinite(e.tenure_seconds); });
      const tenureCounts = TENURE_BUCKETS.map(function () { return 0; });
      let totalTenure = 0;
      tenureList.forEach(function (e) {
        const t = e.tenure_seconds;
        totalTenure += t;
        for (let i = 0; i < TENURE_BUCKETS.length; i++) {
          if (t >= TENURE_BUCKETS[i].min && t < TENURE_BUCKETS[i].max) { tenureCounts[i]++; break; }
        }
      });
      const tenures = tenureList.map(function (e) { return e.tenure_seconds; }).sort(function (a, b) { return a - b; });
      const tenureMedian = tenures[Math.floor(tenures.length / 2)] || 0;
      const tenureAvg = totalTenure / Math.max(1, tenureList.length);
      const leavesByTenure = {
        avgTenure: statsFmtTenure(tenureAvg),
        medianTenure: statsFmtTenure(tenureMedian),
        sampleSize: tenureList.length,
        buckets: TENURE_BUCKETS.map(function (b, i) { return { label: b.label, count: tenureCounts[i] }; }),
      };

      const esiTotals = {};
      const esiCounts = {};
      STATS_RANK_ORDER.forEach(function (r) { esiTotals[r] = 0; esiCounts[r] = 0; });
      let esiGrandTotal = 0;
      scopedMembers.forEach(function (m) {
        const r = m.rank || 'recruit';
        const pts = Number(m.esi_points) || 0;
        esiTotals[r] = (esiTotals[r] || 0) + pts;
        esiCounts[r] = (esiCounts[r] || 0) + 1;
        esiGrandTotal += pts;
      });
      const esiPointsByRank = { grandTotal: esiGrandTotal.toLocaleString() };
      STATS_RANK_ORDER.forEach(function (r) {
        esiPointsByRank[r] = {
          total: (esiTotals[r] || 0).toLocaleString(),
          count: esiCounts[r] || 0,
          average: statsFmt((esiCounts[r] || 0) > 0 ? esiTotals[r] / esiCounts[r] : 0, 1),
        };
      });

      const snipeCounts = {};
      const snipePoints = {};
      STATS_RANK_ORDER.forEach(function (r) { snipeCounts[r] = 0; snipePoints[r] = 0; });
      let totalSnipes = 0;
      scopedMembers.forEach(function (m) {
        const r = m.rank || 'recruit';
        const c = Number(m.snipe_count) || 0;
        const p = Number(m.snipe_points) || 0;
        snipeCounts[r] = (snipeCounts[r] || 0) + c;
        snipePoints[r] = (snipePoints[r] || 0) + p;
        totalSnipes += c;
      });
      const snipesByRank = { total: totalSnipes };
      STATS_RANK_ORDER.forEach(function (r) {
        snipesByRank[r] = { count: snipeCounts[r] || 0, points: snipePoints[r] || 0 };
      });

      const ROLE_ORDER = ['DPS', 'Tank', 'Healer', 'Solo'];
      const seenRoles = new Set();
      const rolesByRank = {};
      STATS_RANK_ORDER.forEach(function (r) { rolesByRank[r] = {}; });
      let rolesGrandTotal = 0;
      scopedMembers.forEach(function (m) {
        const rank = m.rank || 'recruit';
        const roles = m.snipe_roles || {};
        Object.keys(roles).forEach(function (role) {
          const n = Number(roles[role]) || 0;
          if (!n) return;
          seenRoles.add(role);
          if (!rolesByRank[rank]) rolesByRank[rank] = {};
          rolesByRank[rank][role] = (rolesByRank[rank][role] || 0) + n;
          rolesGrandTotal += n;
        });
      });
      const orderedRoles = Array.from(ROLE_ORDER).filter(function (r) { return seenRoles.has(r); })
        .concat(Array.from(seenRoles).filter(function (r) { return ROLE_ORDER.indexOf(r) === -1; }).sort());
      const snipeRolesByRank = { grandTotal: rolesGrandTotal, roles: orderedRoles };
      STATS_RANK_ORDER.forEach(function (r) {
        const roles = rolesByRank[r] || {};
        const rankTotal = orderedRoles.reduce(function (sum, role) { return sum + (roles[role] || 0); }, 0);
        if (!rankTotal) return;
        snipeRolesByRank[r] = {
          total: rankTotal,
          roles: orderedRoles.reduce(function (obj, role) {
            const n = roles[role] || 0;
            if (n) obj[role] = n;
            return obj;
          }, {}),
        };
      });

      const averages = {};
      if (rankMembers.length) {
        STATS_METRICS.forEach(function (metric) {
          const values = rankMembers.map(function (m) { return Number(m[metric.key]) || 0; });
          averages[metric.key] = {
            label: metric.label,
            average: statsFmt(statsAverage(values), metric.decimals),
            median: statsFmt(statsMedian(values), metric.decimals),
            max: statsFmt(Math.max.apply(null, values), metric.decimals),
          };
        });
      }

      const topRecruiters = scopedMembers
        .filter(function (m) { return (m.recruited || 0) > 0; })
        .sort(function (a, b) { return (b.recruited || 0) - (a.recruited || 0); })
        .slice(0, 15)
        .map(function (m) {
          return { username: m.username, rank: m.rank, recruited: m.recruited || 0 };
        });

      files.push({
        name: 'statistics.json',
        content: window.DownloadViews.stringify({
          filters: filters,
          summary: summary,
          displayed: {
            rankDistribution: rankDistribution,
            queueActivity: queueActivity,
            joinsLeaves: joinsLeaves,
            leavesByRank: leavesByRank,
            leavesByTenure: leavesByTenure,
            esiPointsByRank: esiPointsByRank,
            snipesByRank: snipesByRank,
            snipeRolesByRank: snipeRolesByRank,
            averages: averages,
            topRecruiters: topRecruiters,
          },
          generated_at: new Date().toISOString(),
        }),
      });
    }

    if (!files.length) {
      if (typeof window.showToast === 'function') window.showToast('\u26a0 No visible views to download.', 'warn');
      return;
    }

    window.DownloadViews.downloadZip((state.guildApiData.prefix || 'guild') + '_guild_views.zip', files);
  }

})();
