(function () {
  'use strict';

  const state = window.state;
  const GraphShared = window.GraphShared;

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

  /* graph config */
  const graphState = { data: null, dataUsername: null, dataUuid: null, compareData: null, compareUsername: null, compareInGuild: null, compareLoading: false, graphReady: false, graphCache: {}, debugLogged: {}, debugFetchTried: {} };
  const GRAPH_METRICS = [
    { key: 'playtime',    label: 'Playtime',      min: 0.5, max: 8,    decimals: 1 },
    { key: 'wars',        label: 'Wars',          min: 0,   max: 10,   decimals: 0 },
    { key: 'guildRaids',  label: 'Guild Raids',   min: 0,   max: 4,    decimals: 0 },
    { key: 'mobsKilled',  label: 'Mobs Killed',   min: 100, max: 3000, decimals: 0 },
    { key: 'chestsFound', label: 'Chests Found',  min: 5,   max: 150,  decimals: 0 },
    { key: 'questsDone',  label: 'Quests Done',   min: 0,   max: 5,    decimals: 0 },
    { key: 'totalLevel',  label: 'Total Level',   min: 0,   max: 3,    decimals: 0 },
    { key: 'contentDone', label: 'Content Done',  min: 0,   max: 2,    decimals: 1 },
    { key: 'dungeons',    label: 'Dungeons',      min: 0,   max: 8,    decimals: 0 },
    { key: 'raids',       label: 'Raids',         min: 0,   max: 5,    decimals: 0 },
    { key: 'worldEvents', label: 'World Events',  min: 0,   max: 10,   decimals: 0 },
    { key: 'caves',       label: 'Caves',         min: 0,   max: 3,    decimals: 0 },
  ];
  const METRICS_DEBUG_ENABLED = /^(1|true|yes|on)$/i.test(
    (new URLSearchParams(window.location.search).get('metricsDebug') || '').trim()
  );
  function getMetricMaskApi() {
    return window.FrontendMetricMasks || null;
  }
  function playerMaskContextFromIdentity(username, uuid) {
    return { username: username || '', uuid: uuid || '' };
  }
  function playerMaskContextFromPlayer(playerObj) {
    if (!playerObj || typeof playerObj !== 'object') return playerMaskContextFromIdentity('', '');
    return playerMaskContextFromIdentity(playerObj.username, playerObj.uuid);
  }
  function isPlayerMetricMasked(metricKey, ctx) {
    var api = getMetricMaskApi();
    return !!(api && typeof api.isMetricMaskedForUser === 'function' && api.isMetricMaskedForUser(ctx, metricKey));
  }
  function maskPlayerMetricValue(metricKey, value, ctx) {
    return isPlayerMetricMasked(metricKey, ctx) ? 0 : value;
  }
  function maskedPlayerSeries(metricKey, series, ctx) {
    var api = getMetricMaskApi();
    if (api && typeof api.maskSeriesForUser === 'function') return api.maskSeriesForUser(ctx, metricKey, series);
    return series;
  }
  let pendingGraphFocus = null;
  let pendingGraphMetrics = null;
  let questProofRequest = 0;

  function clearQuestProof() {
    questProofRequest++;
    const proof = document.getElementById('playerQuestProof');
    if (proof) proof.remove();
  }

  function loadQuestProof(username, claimId) {
    clearQuestProof();
    if (!username || !claimId) return;
    const graph = document.getElementById('graphPanelCompare');
    if (!graph || !graph.parentElement) return;
    const proof = document.createElement('section');
    proof.id = 'playerQuestProof';
    proof.className = 'player-quest-proof';
    proof.textContent = 'Loading quest proof...';
    graph.parentElement.insertBefore(proof, graph);
    const requestId = questProofRequest;
    fetch('/api/admin/quests/claims/' + encodeURIComponent(claimId) + '/proof', { credentials: 'same-origin' })
      .then(response => {
        if (!response.ok) throw new Error('Proof unavailable');
        return response.json();
      })
      .then(data => {
        if (requestId !== questProofRequest) return;
        if (String(data.username || '').toLowerCase() !== username.toLowerCase()) throw new Error('Wrong player');
        proof.textContent = '';
        const heading = document.createElement('strong');
        heading.textContent = 'Automatic quest proof: ' + (data.quest_title || 'Quest');
        proof.appendChild(heading);
        const details = document.createElement('p');
        const number = value => Number(value).toLocaleString('en-GB');
        details.textContent = (data.progress_metric_label || 'Tracked progress') + ': ' +
          number(data.progress_delta) + (data.progress_target == null ? '' : ' / ' + number(data.progress_target)) +
          (data.progress_start == null || data.progress_end == null ? '' :
            ' (from ' + number(data.progress_start) + ' to ' + number(data.progress_end) + ')');
        proof.appendChild(details);
        if (data.progress_started_at) {
          const date = new Date(data.progress_started_at);
          if (!isNaN(date.getTime())) {
            const since = document.createElement('p');
            since.textContent = 'Tracking window starts ' + date.toLocaleString('en-GB', {
              timeZone: 'UTC', day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
            }) + ' UTC';
            proof.appendChild(since);
          }
        }
        if (data.progress_metric_inferred) {
          const note = document.createElement('p');
          note.textContent = 'The original metric and target were not recorded; those shown are the current quest settings.';
          proof.appendChild(note);
        }
      })
      .catch(() => {
        if (requestId === questProofRequest) proof.textContent = 'Quest proof is unavailable or you do not have access.';
      });
  }

  /* dom refs */
  const searchBtn   = document.getElementById('searchPlayerBtn');
  const playerInput = document.getElementById('playerInput');
  const SEARCH_BUTTON_LABELS = {
    idle: 'Look Up',
    loading: 'Looking up\u2026',
  };
  let _searchButtonState = 'idle';
  function _buildSearchButtonIconSvg() {
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'btn-search-icon');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('xmlns', ns);
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M15.7955 15.8111L21 21M18 10.5C18 14.6421 14.6421 18 10.5 18C6.35786 18 3 14.6421 3 10.5C3 6.35786 6.35786 3 10.5 3C14.6421 3 18 6.35786 18 10.5Z');
    path.setAttribute('stroke', '#000000');
    path.setAttribute('stroke-width', '2');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(path);
    return svg;
  }

  function _ensureSearchButtonStructure() {
    if (!searchBtn) return null;
    var icon = searchBtn.querySelector('.btn-search-icon');
    var label = searchBtn.querySelector('.btn-search-text');
    var spinner = searchBtn.querySelector('.btn-search-loading-icon');
    if (spinner) spinner.remove();
    if (!icon || !label) {
      searchBtn.textContent = '';
      icon = _buildSearchButtonIconSvg();
      label = document.createElement('span');
      label.className = 'btn-search-text';
      searchBtn.appendChild(icon);
      searchBtn.appendChild(label);
    }
    return { icon: icon, label: label };
  }

  function _isSearchButtonCompactNeeded() {
    const wrap = document.querySelector('.player-search-wrap');
    if (!wrap || !searchBtn) return false;
    return (wrap.scrollWidth - wrap.clientWidth) > 1 || (searchBtn.scrollWidth - searchBtn.clientWidth) > 1;
  }

  function _renderSearchButtonLabel() {
    const refs = _ensureSearchButtonStructure();
    if (!refs) return;
    const fullLabel = _searchButtonState === 'loading'
      ? SEARCH_BUTTON_LABELS.loading
      : SEARCH_BUTTON_LABELS.idle;
    const loading = _searchButtonState === 'loading';

    refs.label.textContent = fullLabel;
    searchBtn.classList.toggle('is-loading', loading);
    searchBtn.classList.remove('icon-only');
    refs.label.style.display = '';
    refs.icon.style.removeProperty('display');

    const useCompact = _isSearchButtonCompactNeeded();
    searchBtn.classList.toggle('icon-only', useCompact);
    refs.label.style.display = useCompact ? 'none' : '';
    if (useCompact && loading) {
      refs.icon.style.setProperty('display', 'none', 'important');
    } else {
      refs.icon.style.removeProperty('display');
    }
    searchBtn.setAttribute('aria-label', _searchButtonState === 'loading' ? 'Looking up player' : 'Look up player');
    searchBtn.setAttribute('title', _searchButtonState === 'loading' ? 'Looking up player' : 'Look Up');
  }

  /* apply default player from settings */
  var _defaultPlayer = (window.esiSettings && window.esiSettings.get('defaultPlayer')) || '';
  if (_defaultPlayer && _defaultPlayer !== '190Q' && !playerInput.value) {
    playerInput.value = _defaultPlayer;
  }

  /* events */
  function _parsePlayerSearchInput(raw) {
    var s = (raw || '').trim();
    if (!s) return null;
    if (!/[\/?]/.test(s) && !/^https?:/i.test(s)) return null;
    var url;
    try {
      url = new URL(s, window.location.origin);
    } catch (e) {
      return null;
    }
    var parts = url.pathname.replace(/^\/+/, '').split('/').filter(Boolean);
    if (!parts.length) return null;
    if (parts[0] === 'player' && parts[1]) {
      return { panel: 'player', username: decodeURIComponent(parts[1]), search: url.search };
    }
    if (parts[0] === 'guild' || parts[0] === 'bot' || parts[0] === 'events') {
      return { panel: parts[0], search: url.search };
    }
    return null;
  }

  function _trySpaNavigateFromText(raw) {
    var parsedLink = _parsePlayerSearchInput(raw);
    if (!parsedLink) return false;
    var newPath = parsedLink.panel === 'player'
      ? '/player/' + encodeURIComponent(parsedLink.username)
      : '/' + parsedLink.panel;
    var newUrl = newPath + (parsedLink.search || '');
    if (window.location.pathname + window.location.search !== newUrl) {
      history.pushState(null, '', newUrl);
    }
    navigateFromPath();
    if (parsedLink.panel !== 'player') {
      try { window.dispatchEvent(new PopStateEvent('popstate')); } catch (e) {}
    }
    return true;
  }
  window.esiTrySpaNavigateFromText = _trySpaNavigateFromText;

  function _runPlayerSearch() {
    var raw = playerInput.value.trim();
    if (!raw) return;
    if (_trySpaNavigateFromText(raw)) return;
    lookupPlayer(raw);
    updateHash();
  }

  searchBtn.addEventListener('click', _runPlayerSearch);
  playerInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') _runPlayerSearch();
  });
  window.addEventListener('resize', _renderSearchButtonLabel);
  window.addEventListener('orientationchange', _renderSearchButtonLabel);
  if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === 'function') {
    document.fonts.ready.then(_renderSearchButtonLabel).catch(function () {});
  }
  setTimeout(_renderSearchButtonLabel, 0);

  document.getElementById('viewGlobal').addEventListener('click',    () => { switchView('global');      updateHash(); });
  document.getElementById('viewCharacter').addEventListener('click', () => { switchView('character');   updateHash(); });
  document.getElementById('viewRankHistory').addEventListener('click', () => { switchView('rankHistory'); updateHash(); });
  document.getElementById('viewSnipes').addEventListener('click',    () => { switchView('snipes');      updateHash(); });
  document.getElementById('viewDownload').addEventListener('click',  () => { downloadPlayerViews(); });

  const PLAYER_VIEWS = ['global', 'character', 'rankHistory', 'snipes'];
  const PLAYER_GLOBAL_LABEL_LONG = 'Global Data';
  const PLAYER_GLOBAL_LABEL_SHORT = 'Global';
  const PLAYER_CHARACTER_LABEL_LONG = 'Character View';
  const PLAYER_CHARACTER_LABEL_SHORT = 'Characters';
  const PLAYER_CHARACTER_LABEL_XSHORT = 'Chars';
  const PLAYER_RANK_HISTORY_LABEL_LONG = 'Rank History';
  const PLAYER_RANK_HISTORY_LABEL_SHORT = 'Ranks';
  let _playerViewLabelRaf = null;

  function switchView(v) {
    state.currentView = v;
    document.getElementById('viewGlobal').classList.toggle('active',       v === 'global');
    document.getElementById('viewCharacter').classList.toggle('active',    v === 'character');
    document.getElementById('viewRankHistory').classList.toggle('active',  v === 'rankHistory');
    document.getElementById('viewSnipes').classList.toggle('active',       v === 'snipes');
    document.getElementById('globalView').style.display       = v === 'global'      ? 'block' : 'none';
    document.getElementById('characterView').style.display    = v === 'character'   ? 'block' : 'none';
    document.getElementById('rankHistoryView').style.display  = v === 'rankHistory' ? 'block' : 'none';
    document.getElementById('snipesView').style.display       = v === 'snipes'      ? 'block' : 'none';
    if (v === 'rankHistory') renderRankHistory();
    schedulePlayerViewLabelCompaction();
  }

  function _updateViewSelector() {
    var sel = document.querySelector('#playerContent .view-selector');
    if (!sel) return;
    var visible = Array.from(sel.querySelectorAll('.view-btn'))
      .filter(function (b) { return b.style.display !== 'none'; }).length;
    sel.style.display = visible > 1 ? '' : 'none';
    schedulePlayerViewLabelCompaction();
  }

  function isPlayerViewButtonVisible(button) {
    if (!button || button.offsetParent === null) return false;
    const style = window.getComputedStyle(button);
    return style.display !== 'none' && style.visibility !== 'hidden';
  }

  function measurePlayerViewButtonOneLineWidth(button) {
    if (!button) return 0;
    const previousWhiteSpace = button.style.whiteSpace;
    button.style.whiteSpace = 'nowrap';
    const style = window.getComputedStyle(button);
    const borderX = (parseFloat(style.borderLeftWidth) || 0) + (parseFloat(style.borderRightWidth) || 0);
    const width = button.scrollWidth + borderX;
    button.style.whiteSpace = previousWhiteSpace;
    return width;
  }

  function playerViewSelectorNeedsCompaction(selector) {
    if (!selector || selector.clientWidth <= 0) return false;
    const buttons = Array.from(selector.querySelectorAll('.view-btn')).filter(isPlayerViewButtonVisible);
    if (!buttons.length) return false;
    const selectorStyle = window.getComputedStyle(selector);
    const gap = parseFloat(selectorStyle.columnGap || selectorStyle.gap) || 0;
    let requiredWidth = 0;
    buttons.forEach(function (button, index) {
      requiredWidth += measurePlayerViewButtonOneLineWidth(button);
      if (index > 0) requiredWidth += gap;
    });
    return requiredWidth > selector.clientWidth + 1;
  }

  function applyPlayerViewLabelCompaction() {
    const globalBtn = document.getElementById('viewGlobal');
    const characterBtn = document.getElementById('viewCharacter');
    const rankHistoryBtn = document.getElementById('viewRankHistory');
    const selector = (globalBtn && globalBtn.closest('.view-selector'))
      || (characterBtn && characterBtn.closest('.view-selector'))
      || (rankHistoryBtn && rankHistoryBtn.closest('.view-selector'));
    if (!selector) return;
    if (selector.clientWidth <= 0) return;

    if (globalBtn) globalBtn.textContent = PLAYER_GLOBAL_LABEL_LONG;
    if (characterBtn) characterBtn.textContent = PLAYER_CHARACTER_LABEL_LONG;
    if (rankHistoryBtn) rankHistoryBtn.textContent = PLAYER_RANK_HISTORY_LABEL_LONG;

    const needsCompaction = function () {
      const selectorOverflowing = selector.scrollWidth > selector.clientWidth + 1;
      return selectorOverflowing || playerViewSelectorNeedsCompaction(selector);
    };
    if (globalBtn && isPlayerViewButtonVisible(globalBtn) && needsCompaction()) {
      globalBtn.textContent = PLAYER_GLOBAL_LABEL_SHORT;
    }
    if (characterBtn && isPlayerViewButtonVisible(characterBtn) && needsCompaction()) {
      characterBtn.textContent = PLAYER_CHARACTER_LABEL_SHORT;
    }
    if (rankHistoryBtn && isPlayerViewButtonVisible(rankHistoryBtn) && needsCompaction()) {
      rankHistoryBtn.textContent = PLAYER_RANK_HISTORY_LABEL_SHORT;
    }
    if (characterBtn && isPlayerViewButtonVisible(characterBtn) && needsCompaction()) {
      characterBtn.textContent = PLAYER_CHARACTER_LABEL_XSHORT;
    }
  }

  function schedulePlayerViewLabelCompaction() {
    if (_playerViewLabelRaf != null) cancelAnimationFrame(_playerViewLabelRaf);
    _playerViewLabelRaf = requestAnimationFrame(function () {
      _playerViewLabelRaf = null;
      applyPlayerViewLabelCompaction();
    });
  }

  /* player snipes */
  const SNIPE_ROLE_EMOJIS = { DPS: '\u2694\uFE0F', Tank: '\uD83D\uDEE1\uFE0F', Healer: '\u2764\uFE0F', Solo: '\uD83D\uDD31' };

  function _safeSanitize(html) {
    if (typeof DOMPurify !== 'undefined' && DOMPurify && typeof DOMPurify.sanitize === 'function') {
      return DOMPurify.sanitize(html);
    }
    return html;
  }

  function snipeRoleBadgePlayer(role) {
    const r = role || 'Unknown';
    const key = String(r).toLowerCase();
    const emoji = SNIPE_ROLE_EMOJIS[r] || '';
    return '<span class="snipe-role-badge snipe-role-' + escapeHtml(key) + '">'
      + (emoji ? '<span class="snipe-role-emoji">' + emoji + '</span>' : '')
      + escapeHtml(r) + '</span>';
  }

  function fmtSnipeTimestamp(iso) {
    if (!iso) return 'Unknown';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return escapeHtml(iso);
    return d.toLocaleString('en-GB', {
      day: '2-digit', month: 'short', year: 'numeric',
      hour: '2-digit', minute: '2-digit',
    });
  }

  function renderPlayerSnipes(data) {
    const snipes = (data && Array.isArray(data.snipes)) ? data.snipes : [];
    const stats = (data && data.stats) || {};
    const me = (data && data.username) || '';

    // Stats grid
    const statsGrid = document.getElementById('playerSnipesStatsGrid');
    if (statsGrid) {
      const rolesMap = stats.roles || {};
      const rolesText = Object.keys(rolesMap).length
        ? Object.entries(rolesMap)
            .sort((a, b) => b[1] - a[1])
            .map(([r, n]) => escapeHtml(r) + ': ' + fmt(n))
            .join('  \u00B7  ')
        : 'N/A';
      const lastSnipeText = stats.last_snipe ? fmtSnipeTimestamp(stats.last_snipe) : 'N/A';
      const rows = [
        { label: 'Snipes Participated',       val: fmt(stats.total_snipes) },
        { label: 'Primary Role',              val: snipeRoleBadgePlayer(stats.primary_role) },
        { label: 'Avg Tower Damage',          val: fmt(Math.round(stats.avg_damage || 0)) },
        { label: 'Avg Tower Attack Speed',    val: (stats.avg_speed != null ? Number(stats.avg_speed).toFixed(2) : 'N/A') },
        { label: 'Last Snipe',                val: escapeHtml(lastSnipeText) },
        { label: 'Role Breakdown',            val: rolesText },
      ];
      statsGrid.innerHTML = _safeSanitize(rows.map(function (s) {
        return '<div class="stat-list-row">'
          + '<span class="stat-list-label">' + escapeHtml(s.label) + '</span>'
          + '<span class="stat-list-value">' + s.val + '</span>'
          + '</div>';
      }).join(''));
    }

    // Snipes list
    const snipesTotalEl = document.getElementById('playerSnipesListTotal');
    const snipesListEl = document.getElementById('playerSnipesList');
    if (snipesTotalEl) snipesTotalEl.textContent = snipes.length + ' snipe' + (snipes.length === 1 ? '' : 's');
    if (snipesListEl) {
      const meLow = String(me).toLowerCase();
      const html = snipes.map(function (s) {
        const participants = (s.players || []).map(function (pl) {
          const isMe = String(pl.username || '').toLowerCase() === meLow;
          return '<div class="snipe-participant' + (isMe ? ' snipe-participant-me' : '') + '">'
            + snipeRoleBadgePlayer(pl.role)
            + '<span class="snipe-participant-name guild-log-name-link" data-username="' + escapeHtml(pl.username) + '">'
            + escapeHtml(pl.username || 'Unknown') + '</span>'
            + '</div>';
        }).join('');
        return '<div class="guild-snipe-entry">'
          + '<div class="guild-snipe-header">'
          +   '<span class="guild-snipe-time">' + escapeHtml(fmtSnipeTimestamp(s.timestamp)) + '</span>'
          +   '<span class="guild-snipe-header-right">'
          +     (s.my_role ? snipeRoleBadgePlayer(s.my_role) : '')
          +   '</span>'
          + '</div>'
          + '<div class="guild-snipe-meta">'
          +   '<span class="guild-snipe-stat"><span class="guild-snipe-stat-label">Damage</span> <strong>' + fmt(Math.round(s.base_damage || 0)) + '</strong></span>'
          +   '<span class="guild-snipe-stat"><span class="guild-snipe-stat-label">Speed</span> <strong>' + (s.base_speed != null ? Number(s.base_speed).toFixed(2) : 'N/A') + '</strong></span>'
          +   '<span class="guild-snipe-stat"><span class="guild-snipe-stat-label">Team</span> <strong>' + fmt((s.players || []).length) + '</strong></span>'
          + '</div>'
          + '<div class="guild-snipe-participants">' + participants + '</div>'
          + '</div>';
      }).join('');
      snipesListEl.innerHTML = _safeSanitize(html
        || '<div style="color:var(--text-dim);padding:1rem">No snipes recorded.</div>');
      snipesListEl.querySelectorAll('.guild-log-name-link').forEach(function (el) {
        el.addEventListener('click', function () {
          const name = el.dataset.username;
          if (name) window.goToPlayer(name);
        });
      });
    }
  }

  function renderRankHistory() {
    const el = document.getElementById('rankHistoryContent');
    const data = state.rankHistory;
    if (!el) return;
    if (!data || !data.rank_changes || !data.rank_changes.length) {
      el.innerHTML = '<div class="info-card"><div class="info-card-header">Rank History</div>' +
        '<div style="padding:16px 20px;color:var(--text-faint);font-style:italic">No rank history available.</div></div>';
      return;
    }
    const capFirst = s => s ? s.charAt(0).toUpperCase() + s.slice(1) : s;
    const fmtTs = iso => {
      if (!iso) return 'Unknown';
      return new Date(iso).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
    };
    let rows = '';
    let changes = data.rank_changes;
    if (data.joined) {
      const joinTime = new Date(data.joined).getTime();
      changes = changes.filter(c => c.timestamp && new Date(c.timestamp).getTime() >= joinTime);
    }
    const RANK_ORDER = ['recruit', 'recruiter', 'captain', 'strategist', 'chief', 'owner'];
    changes.slice().reverse().forEach(c => {
      const isPromotion = RANK_ORDER.indexOf(c.to) > RANK_ORDER.indexOf(c.from);
      const icon = isPromotion ? '▲' : '▼';
      const iconColor = isPromotion ? 'var(--gold-light)' : 'var(--warn)';
      rows += `<div class="rank-history-entry">
        <span class="rank-history-icon" style="color:${iconColor}">${icon}</span>
        <span class="guild-rank-badge guild-rank-${c.from}">${capFirst(c.from)}</span>
        <span style="color:var(--text-faint);margin:0 4px">→</span>
        <span class="guild-rank-badge guild-rank-${c.to}">${capFirst(c.to)}</span>
        <span class="rank-history-date">${fmtTs(c.timestamp)}</span>
      </div>`;
    });
    if (data.joined) {
      rows += `<div class="rank-history-entry">
        <span class="rank-history-icon" style="color:var(--online)">✚</span>
        <span class="rank-history-label">Joined guild</span>
        <span class="rank-history-date">${fmtTs(data.joined)}</span>
      </div>`;
    }
    el.innerHTML = `<div class="info-card">
      <div class="info-card-header">Rank History</div>
      <div class="rank-history-list">${rows}</div>
    </div>`;
  }

  document.getElementById('charSelect').addEventListener('change', function () {
    renderCharacter(this.value);
  });

  /* api */
  const API_BASE = window.location.origin;

  async function apiFetch(path) {
    const res = await fetch(API_BASE + path);
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.message || `Server error ${res.status}`);
    }
    return res.json();
  }
  function parseDateKeyUtc(dateKey) {
    if (typeof dateKey !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(dateKey)) return null;
    const d = new Date(dateKey + 'T00:00:00Z');
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function toUtcDateKey(value) {
    if (typeof value !== 'string' || !value.trim()) return null;
    const raw = value.trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return null;
    const y = d.getUTCFullYear();
    const m = String(d.getUTCMonth() + 1).padStart(2, '0');
    const day = String(d.getUTCDate()).padStart(2, '0');
    return y + '-' + m + '-' + day;
  }

  function getUtcDayOffset(dateObj) {
    if (!dateObj || Number.isNaN(dateObj.getTime())) return NaN;
    const now = new Date();
    const todayUtc = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
    const targetUtc = Date.UTC(dateObj.getUTCFullYear(), dateObj.getUTCMonth(), dateObj.getUTCDate());
    return Math.round((todayUtc - targetUtc) / 86400000);
  }

  function normalizeGraphFocus(graphFocus) {
    if (!graphFocus || typeof graphFocus !== 'object') return null;
    if (typeof graphFocus.week === 'string') {
      const parts = graphFocus.week.split('_');
      if (parts.length !== 2) return null;
      const startDate = parseDateKeyUtc(parts[0]);
      const endDate = parseDateKeyUtc(parts[1]);
      if (!startDate || !endDate) return null;
      const startOffset = getUtcDayOffset(startDate);
      const endOffset = getUtcDayOffset(endDate);
      if (!Number.isFinite(startOffset) || !Number.isFinite(endOffset)) return null;
      const olderOffset = Math.max(startOffset, endOffset);
      const newerOffset = Math.min(startOffset, endOffset);
      if (olderOffset < 0) return null;
      return {
        rangeDays: olderOffset + 1,
        selectedDayOffset: Math.max(0, newerOffset),
        weekStartKey: parts[0],
        weekEndKey: parts[1],
      };
    }
    if (!Number.isFinite(graphFocus.rangeDays)) return null;
    return {
      rangeDays: Math.max(2, Math.round(graphFocus.rangeDays)),
      selectedDayOffset: Number.isFinite(graphFocus.selectedDayOffset) ? Math.max(0, Math.round(graphFocus.selectedDayOffset)) : null,
    };
  }

  function consumePendingGraphFocus() {
    const focus = pendingGraphFocus;
    pendingGraphFocus = null;
    return focus;
  }

  function consumePendingGraphMetrics() {
    const metrics = pendingGraphMetrics;
    pendingGraphMetrics = null;
    return metrics;
  }

  function resolveGraphFocusFromWeekData(graphFocus, username) {
    if (!graphFocus || !graphFocus.weekStartKey || !graphFocus.weekEndKey || !username) return null;
    const cache = window.playtimeCache && window.playtimeCache[username.toLowerCase()];
    if (!cache) return null;
    const dates = Array.isArray(cache.dates) && cache.dates.length
      ? cache.dates
      : (Array.isArray(cache.metricDates) ? cache.metricDates : []);
    const data = Array.isArray(cache.data) ? cache.data : [];
    const rawLen = Math.min(dates.length, data.length);
    if (!rawLen) return null;

    let first = -1;
    let last = -1;
    for (let i = 0; i < rawLen; i++) {
      const dayKey = toUtcDateKey(dates[i]);
      if (!dayKey) continue;
      if (dayKey >= graphFocus.weekStartKey && dayKey <= graphFocus.weekEndKey) {
        if (first === -1) first = i;
        last = i;
      }
    }
    if (first === -1 || last === -1) return null;

    const padCount = Math.max(0, 60 - rawLen);
    const paddedStart = padCount + first;
    const paddedEnd = padCount + last;
    if (paddedStart > 59 || paddedEnd > 59) return null;

    return {
      rangeDays: Math.max(2, 60 - paddedStart),
      selectedDayOffset: Math.max(0, 59 - paddedEnd),
    };
  }

  function applyPendingGraphFocus(graphFocus, maxDataPoints, username) {
    if (!graphFocus) return;
    const resolved = resolveGraphFocusFromWeekData(graphFocus, username) || graphFocus;
    const rangeMin = parseInt(compareGraph.range.min, 10) || 2;
    const rangeMaxRaw = parseInt(compareGraph.range.max, 10) || 60;
    const dataCap = Number.isFinite(maxDataPoints) && maxDataPoints > 0 ? Math.round(maxDataPoints) : rangeMaxRaw;
    const rangeMax = Math.max(rangeMin, Math.min(rangeMaxRaw, dataCap));
    const rangeDays = Math.max(rangeMin, Math.min(rangeMax, Math.round(resolved.rangeDays)));
    compareGraph.days = rangeDays;
    compareGraph.range.value = String(rangeDays);
    compareGraph.daysLbl.textContent = rangeDays + 'd';
    if (resolved.selectedDayOffset != null) {
      compareGraph.selectedDayOffset = Math.max(0, Math.min(rangeDays - 1, Math.round(resolved.selectedDayOffset)));
    }
  }

  var _lastGraphHover = 0;
  function trackContent(kind, props) {
    try {
      if (window.ESITrack) window.ESITrack.event(kind, props);
    } catch (e) { /* never let analytics break the page */ }
  }

  async function lookupPlayer(username, options) {
    if (!username) return;
    clearQuestProof();
    trackContent('search', { scope: 'player', q: username });
    trackContent('graph', { action: 'view', graph: 'player-activity' });
    var focusDays = options && options.graphFocus && options.graphFocus.rangeDays;
    if (focusDays) {
      trackContent('graph', { action: 'range', graph: 'player-activity', range: focusDays + 'd' });
    }
    searchBtn.disabled = true;
    _searchButtonState = 'loading';
    _renderSearchButtonLabel();
    pendingGraphFocus = normalizeGraphFocus(options && options.graphFocus);
    pendingGraphMetrics = options && Array.isArray(options.graphMetrics) ? options.graphMetrics : null;

    // if re-fetching the same player, keep the old UI up while it's loading
    const isRefetch = !!(state.playerData && state.playerData.username &&
      state.playerData.username.toLowerCase() === username.toLowerCase());

    // same player and graph already loaded then just switch the metric/focus, skip all fetches
    if (isRefetch && graphState.graphReady && graphState.data && (pendingGraphFocus || pendingGraphMetrics)) {
      var focus   = consumePendingGraphFocus();
      var metrics = consumePendingGraphMetrics();
      if (focus) {
        applyPendingGraphFocus(focus, graphState.data.playtime ? graphState.data.playtime.length : 60, username);
      }
      if (metrics && metrics.length) {
        var available = getAvailableMetrics();
        var valid = metrics.filter(function (k) { return available.some(function (m) { return m.key === k; }); });
        if (valid.length) compareGraph.metrics = valid;
      }
      renderMetricRows();
      refreshCompareGraph();
      searchBtn.disabled = false;
      _searchButtonState = 'idle';
      _renderSearchButtonLabel();
      return;
    }

    // check sessionStorage first (survives page refresh)
    const playerCacheUrl = '/api/player/' + encodeURIComponent(username);
    const cachedPlayer = !isRefetch ? DataCache.readCache(playerCacheUrl) : null;

    // show cached data instantly so there's no flash of loading state
    if (cachedPlayer && !isRefetch) {
      state.playerData = cachedPlayer;
      state.guildData = null;
      document.getElementById('playerLoading').style.display = 'none';
      document.getElementById('playerError').style.display = 'none';
      renderPlayer(cachedPlayer, null);
      if (cachedPlayer.guild && cachedPlayer.guild.prefix) {
        var cg = DataCache.readCache('/api/guild/prefix/' + encodeURIComponent(cachedPlayer.guild.prefix));
        if (cg) { state.guildData = cg; updatePlayerGuildXp(cachedPlayer, cg); }
      }
    }

    const skipLoading = isRefetch || !!cachedPlayer;

    // kill any old progress toast
    if (state._fetchToast) { state._fetchToast.dismiss(); state._fetchToast = null; }

    var _pDone = 0, _pTotal = 0;
    delete graphState.graphCache[username.toLowerCase()];
    if (!skipLoading) {
      setPlayerLoading(true, username);
    } else if (typeof window.showProgressToast === 'function') {
      var pt = window.showProgressToast('Fetching player data\u2026');
      pt.addItem('api', 'Wynncraft API');
      pt.addItem('graph', 'Activity Data');
      pt.addItem('aspects', 'Aspects Data');
      _pTotal = 3;
      state._fetchToast = pt;
    }

    var _finishMsgs = {
      success: '\u2713 Player data loaded',
      fail:    '\u2715 Failed to load player data',
      partial: '\u26a0 Player data partially loaded',
    };
    function _pCheckDone() {
      _pDone++;
      if (_pDone >= _pTotal && state._fetchToast) { state._fetchToast.finish(_finishMsgs); state._fetchToast = null; }
    }

    // aspects data loads at page start
    if (state._fetchToast) {
      (window.aspectsDataPromise || Promise.resolve()).then(function () {
        if (state._fetchToast) state._fetchToast.updateItem('aspects', 'success');
        _pCheckDone();
      });
    }

    // graph loads independently from the profile API call
    var graphP = initGraphIndependent(username, isRefetch);
    if (graphP && state._fetchToast) {
      graphP.then(function (ok) {
        if (state._fetchToast) state._fetchToast.updateItem('graph', ok ? 'success' : 'error');
        _pCheckDone();
      });
    }

    // profile/stats API call (doesn't block the graph)
    try {
      const _playerRes = await fetch(API_BASE + playerCacheUrl);
      if (!_playerRes.ok) {
        const _body = await _playerRes.json().catch(() => ({}));
        throw new Error(_body.message || `Server error ${_playerRes.status}`);
      }
      const player = await _playerRes.json();
      const _isFallback = !!_playerRes.headers.get('X-Wynncraft-Fallback');
      if (_isFallback && typeof window.showToast === 'function') {
        window.showToast('\u26a0 Full player data unavailable - character data may be missing.', 'warn');
      }
      DataCache.writeCache(playerCacheUrl, player);
      if (state._fetchToast) state._fetchToast.updateItem('api', 'success');

      state.playerData = player;
      state.guildData  = null;
      renderPlayer(player, null, _isFallback);
      document.getElementById('playerLoading').style.display = 'none';

      // rank history for ESI members
      if (isEsiGuildMember(player) && state._rankHistoryP) {
        if (state._fetchToast) { state._fetchToast.addItem('rankHistory', 'Rank History'); _pTotal++; }
        state._rankHistoryP.then(function (ok) {
          if (state._fetchToast) state._fetchToast.updateItem('rankHistory', ok ? 'success' : 'error');
          _pCheckDone();
        });
      }

      // guild data in the background, doesn't block the render
      if (player.guild && player.guild.prefix) {
        if (state._fetchToast) { state._fetchToast.addItem('guild', 'Guild Data'); _pTotal++; }
        var guildCacheUrl = '/api/guild/prefix/' + encodeURIComponent(player.guild.prefix);
        apiFetch(guildCacheUrl)
          .then(function (guild) {
            DataCache.writeCache(guildCacheUrl, guild);
            state.guildData = guild;
            updatePlayerGuildXp(player, guild);
            if (state._fetchToast) state._fetchToast.updateItem('guild', 'success');
            _pCheckDone();
          })
          .catch(function () {
            if (state._fetchToast) state._fetchToast.updateItem('guild', 'error');
            _pCheckDone();
          });
      }
      _pCheckDone(); // api done
    } catch (err) {
      var _hadProgressToast = !!state._fetchToast;
      if (state._fetchToast) state._fetchToast.updateItem('api', 'error');
      _pCheckDone(); // api done (failed) - may null state._fetchToast
      // only show a standalone error toast if there wasn't already a progress toast
      if (!_hadProgressToast && skipLoading && typeof window.showToast === 'function') {
        window.showToast('\u26a0 ' + friendlyPlayerLookupError(err.message, username), 'error');
      }
      if (!skipLoading) {
        // replace loading state with failure placeholders
        document.getElementById('playerLoading').style.display = 'none';
        document.getElementById('playerName').textContent = username;
        document.getElementById('playerOnlineStatus').textContent = '\u25cf Unavailable';
        document.getElementById('playerOnlineStatus').className = 'status-pill offline';
        document.getElementById('playerLastSeen').textContent = '';
        document.getElementById('playerFirstJoin').textContent = '';
        document.getElementById('playerGuild').textContent = '';
        document.getElementById('playerGuild').parentElement.style.display = 'none';
        document.getElementById('guildXpRow').innerHTML = '';
        document.getElementById('owedCards').innerHTML = '';
        document.getElementById('owedCards').style.display = 'none';
        var failLabels = ['Playtime','Wars','Mobs Killed','Chests Found','Quests Done','Total Level','Content Done','Dungeons','Raids','Guild Raids','World Events','Caves'];
        document.getElementById('globalStatsGrid').innerHTML = failLabels.map(function (lbl) {
          return '<div class="stat-list-row"><span class="stat-list-label">' + lbl + '</span><span class="stat-list-value" style="color:var(--text-faint)">-</span></div>';
        }).join('');
        if (typeof window.showToast === 'function') {
          window.showToast('\u26a0 ' + friendlyPlayerLookupError(err.message, username), 'error', { persistent: true });
        }
      }
    } finally {
      searchBtn.disabled = false;
      _searchButtonState = 'idle';
      _renderSearchButtonLabel();
    }
  }

  function setPlayerLoading(loading, username) {
    document.getElementById('playerLoading').style.display = loading ? 'flex' : 'none';
    document.getElementById('playerError').style.display   = 'none';
    if (loading) {
      // show the layout immediately with placeholder text everywhere
      var contentEl = document.getElementById('playerContent');
      contentEl.style.display = 'block';
      var skinEl = document.getElementById('playerSkin');
      skinEl.style.visibility = 'hidden';
      skinEl.removeAttribute('src');
      document.getElementById('playerName').textContent = 'Loading\u2026';
      document.getElementById('playerRankBadge').style.display = 'none';
      document.getElementById('playerOnlineStatus').textContent = '\u25cf Loading';
      document.getElementById('playerOnlineStatus').className = 'status-pill';
      document.getElementById('playerLastSeen').textContent = 'Loading\u2026';
      document.getElementById('playerFirstJoin').textContent = 'Loading\u2026';
      document.getElementById('playerGuild').textContent = 'Loading\u2026';
      document.getElementById('playerGuild').parentElement.style.display = '';
      document.getElementById('playerGuildRank').textContent = '';
      document.getElementById('guildXpRow').innerHTML = '<span style="color:var(--text-faint);font-style:italic">Loading\u2026</span>';
      // owed cards placeholders
      var owedEl = document.getElementById('owedCards');
      owedEl.style.display = '';
      owedEl.innerHTML =
        '<div class="owed-card"><div class="owed-value" style="color:var(--text-faint)">\u2026</div><div class="owed-label">Loading</div></div>' +
        '<div class="owed-card"><div class="owed-value" style="color:var(--text-faint)">\u2026</div><div class="owed-label">Loading</div></div>';
      // stats grid placeholders
      var statsLabels = ['Playtime','Wars','Mobs Killed','Chests Found','Quests Done','Total Level','Content Done','Dungeons','Raids','Guild Raids','World Events','Caves'];
      var globalGrid = document.getElementById('globalStatsGrid');
      globalGrid.innerHTML = statsLabels.map(function (lbl) {
        return '<div class="stat-list-row"><span class="stat-list-label">' + lbl + '</span><span class="stat-list-value" style="color:var(--text-faint);font-style:italic">\u2026</span></div>';
      }).join('');
      document.getElementById('globalRaidsCard').style.display = 'none';
      document.getElementById('globalDungeonsCard').style.display = 'none';
      // hide view buttons until real data arrives
      clearPlayerDecorations();
      document.querySelector('#playerContent .view-selector').style.display = 'none';
      document.getElementById('viewRankHistory').style.display = 'none';
      document.getElementById('viewSnipes').style.display = 'none';
      document.getElementById('characterView').style.display = 'none';
      document.getElementById('rankHistoryView').style.display = 'none';
      document.getElementById('snipesView').style.display = 'none';
      // graph handles its own loading state
      var splitEl = document.querySelector('#playerContent .player-split-layout');
      if (splitEl) splitEl.style.display = '';
      setGraphLoading(true);
      setPlayerCompareEnabled(false, 'Loading activity data\u2026');
      compareGraph.daysLbl.textContent = parseInt(compareGraph.range.value) + 'd';
      switchView(state.currentView || 'global');
    }
  }

  function setPlayerError(msg) {
    document.getElementById('playerLoading').style.display = 'none';
    document.getElementById('playerError').style.display   = 'block';
    document.getElementById('playerError').textContent     = '\u26a0 ' + msg;
    document.getElementById('playerContent').style.display = 'none';
  }

  /* helpers */
  function fmt(n)      { return n == null ? 'N/A' : Number(n).toLocaleString(); }
  function fmtHours(h) { return h == null ? 'N/A' : Number(h).toFixed(1).replace('.', ',') + ' hrs'; }
  function fmtDate(iso) {
    if (!iso) return 'N/A';
    return new Date(iso).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
  }
  function fmtRelative(iso) {
    if (!iso) return '';
    const diff = Date.now() - new Date(iso).getTime();
    const mins = Math.floor(diff / 60000);
    if (mins < 2)  return 'just now';
    if (mins < 60) return `${mins}m ago`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24)  return `${hrs}h ago`;
    return `${Math.floor(hrs / 24)}d ago`;
  }

  function isEsiGuildMember(player) {
    if (!player || !player.guild) return false;
    const guildPrefix = (player.guild.prefix || '').toUpperCase();
    const guildName   = (player.guild.name   || '').toLowerCase();
    return guildPrefix === 'ESI' || guildName === 'empire of sindria';
  }

  function friendlyApiError(msg, subject) {
    var text = String(msg || '').trim();
    var lower = text.toLowerCase();
    var label = subject || 'data';
    if (!text) return 'Could not fetch ' + label + '. Please try again.';
    if (lower.includes('not found') || lower.includes('404'))
      return label.charAt(0).toUpperCase() + label.slice(1) + ' was not found. Check the name and try again.';
    if (lower.includes('too many requests') || lower.includes('rate limit') || lower.includes('429'))
      return 'Too many requests. Please slow down and try again.';
    if (lower.includes('timeout') || lower.includes('timed out') || lower.includes('too long'))
      return 'Wynncraft took too long to respond. Try again shortly.';
    if (lower.includes('could not reach') || lower.includes('network') || lower.includes('failed to fetch') || lower.includes('max retries') || lower.includes('connectionpool'))
      return 'Could not reach Wynncraft right now. Try again shortly.';
    if (lower.includes('server error') || lower.includes('502') || lower.includes('503'))
      return 'Wynncraft is having issues right now. Try again shortly.';
    // keep it short for the toast
    return text.length > 80 ? text.substring(0, 77) + '\u2026' : text;
  }

  function friendlyPlayerLookupError(msg, username) {
    return friendlyApiError(msg, username ? '"' + username + '"' : 'player data');
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, ch => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    })[ch]);
  }

  /* ESI points number formatters (match the bot's `:g` style) */
  function formatLe(n) {
    if (n == null || !Number.isFinite(Number(n))) return '0';
    const num = Number(n);
    if (Number.isInteger(num)) return num.toLocaleString();
    return Number(num.toFixed(2)).toString();
  }
  function formatInt(n) { return Number(n || 0).toLocaleString(); }
  function capFirstSimple(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }

  /* decorations (Discord medals) */
  var _decorationsReq = 0;
  var _cachedPlayerMedals = [];
  var _medalsRenderRaf = 0;
  var _medalTooltipEl = null;
  var _medalPlayerCtx = { username: '', uuid: '' };
  var _medalDetailsCache = null;
  var _medalDetailsReq = 0;
  var _medalPopup = null;
  var _medalOverlay = null;
  var MEDAL_SIZE_PX = 35;
  var MEDAL_GAP_PX = 6;
  var MEDAL_MAX_RATIO = 0.33;
  var MEDAL_MAX_TOTAL = 8;
  function getMedalTooltipEl() {
    if (_medalTooltipEl && document.body.contains(_medalTooltipEl)) return _medalTooltipEl;
    _medalTooltipEl = document.createElement('div');
    _medalTooltipEl.id = 'profileMedalTooltip';
    _medalTooltipEl.className = 'profile-medal-tooltip';
    _medalTooltipEl.innerHTML =
      '<span class="profile-medal-tooltip-name"></span>' +
      '<span class="profile-medal-tooltip-hint">Click for more info</span>';
    document.body.appendChild(_medalTooltipEl);
    return _medalTooltipEl;
  }
  function hideMedalTooltip() {
    if (!_medalTooltipEl) return;
    _medalTooltipEl.style.display = 'none';
  }
  function positionMedalTooltip(e, tooltipEl) {
    var margin = 8;
    var left = e.clientX + 14;
    var top  = e.clientY + 14;
    if (left + tooltipEl.offsetWidth + margin > window.innerWidth) {
      left = e.clientX - tooltipEl.offsetWidth - 14;
    }
    if (top + tooltipEl.offsetHeight + margin > window.innerHeight) {
      top = e.clientY - tooltipEl.offsetHeight - 14;
    }
    tooltipEl.style.left = left + 'px';
    tooltipEl.style.top  = top  + 'px';
  }
  function ensureMedalPopup() {
    if (_medalPopup && document.body.contains(_medalPopup)) return _medalPopup;
    var existingPopup = document.getElementById('playerMedalsPopup');
    var existingOverlay = document.getElementById('playerMedalsOverlay');
    if (existingPopup) existingPopup.remove();
    if (existingOverlay) existingOverlay.remove();

    _medalPopup = document.createElement('div');
    _medalPopup.id = 'playerMedalsPopup';
    _medalPopup.className = 'owed-aspects-popup player-medals-popup';
    document.body.appendChild(_medalPopup);

    _medalOverlay = document.createElement('div');
    _medalOverlay.id = 'playerMedalsOverlay';
    _medalOverlay.className = 'owed-aspects-overlay';
    document.body.appendChild(_medalOverlay);

    if (window.Popup) {
      window.Popup.register(_medalPopup, {
        overlay: _medalOverlay,
        onClose: function () { hideMedalInfoTooltip(true); },
      });
    }
    return _medalPopup;
  }
  function closeMedalPopup() {
    hideMedalInfoTooltip(true);
    if (_medalPopup && window.Popup) window.Popup.close(_medalPopup);
  }
  function formatMedalPct(pct) {
    if (pct == null || !Number.isFinite(Number(pct))) return null;
    var n = Number(pct);
    if (Number.isInteger(n)) return String(n);
    return n.toFixed(1).replace(/\.0$/, '');
  }
  function formatMedalAwardDate(iso) {
    if (!iso) return '';
    return new Date(iso + (String(iso).length <= 10 ? 'T00:00:00' : '')).toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
  }

  /* Medal descriptions */
  var MEDAL_DESCRIPTIONS = {
    'Sindrian Eagle': 'The highest honour in the realm, the Sindrian Eagle is bestowed upon those who have played a pivotal role in the Empire.',
    'Order of Sindria': 'Awarded to those who the guild holds in high esteem, and have dutifully contributed to its success.',
    'Medal of Valliance': 'Awarded to members who have shown leadership and dedication to our guild\u2019s military, contributing greatly to our guild military\u2019s success throughout numerous battles.',
    'Medal of Valiance': 'Awarded to members who have shown leadership and dedication to our guild\u2019s military, contributing greatly to our guild military\u2019s success throughout numerous battles.',
    'Medal of Brilliance': 'Awarded to members who have distinguished themselves over their peers through significant contributions to the guild of any kind. Members who earn this medal take the initiative to do things for the guild without being asked to.',
    'Medal of Inspiration': 'Awarded to members who have taken full advantage of their talents to bring glory to our Empire, be it through song, art, or building skills.',
    'Medal of Benevolence': 'Awarded to members who have spared no expense in helping the guild grow, generously offering donations to the guild bank, or using their bombs and totems to the benefit of their fellow citizens.',
    'Medal of Fellowship': 'Awarded to active members of the ESI community, who frequently chat with and help out other guild members. The conversations they start tend to be fun and interesting - Quality, not Quantity.',
    'Medal of Allegiance': 'Awarded to those who have been in the guild for over 6 months without any serious infractions or criticisms.',
  };
  var _medalInfoTooltipEl = null;
  var _medalInfoTooltipHideTimer = null;
  var _medalInfoTooltipVisible = false;
  function getMedalInfoTooltipEl() {
    if (_medalInfoTooltipEl && document.body.contains(_medalInfoTooltipEl)) return _medalInfoTooltipEl;
    _medalInfoTooltipEl = document.createElement('div');
    _medalInfoTooltipEl.className = 'account-info-tooltip player-medals-info-tooltip';
    _medalInfoTooltipEl.style.display = 'none';
    document.body.appendChild(_medalInfoTooltipEl);
    _medalInfoTooltipEl.addEventListener('mouseenter', function () {
      clearTimeout(_medalInfoTooltipHideTimer);
    });
    _medalInfoTooltipEl.addEventListener('mouseleave', function () {
      hideMedalInfoTooltip();
    });
    return _medalInfoTooltipEl;
  }
  function hideMedalInfoTooltip(immediate) {
    clearTimeout(_medalInfoTooltipHideTimer);
    function hideNow() {
      if (!_medalInfoTooltipEl) return;
      _medalInfoTooltipEl.style.display = 'none';
      _medalInfoTooltipVisible = false;
    }
    if (immediate) hideNow();
    else _medalInfoTooltipHideTimer = setTimeout(hideNow, 120);
  }
  function showMedalInfoTooltip(anchor, data) {
    clearTimeout(_medalInfoTooltipHideTimer);
    var tip = getMedalInfoTooltipEl();
    tip.innerHTML = '';

    var title = document.createElement('div');
    title.className = 'account-info-tooltip-title';
    title.textContent = data.title || '';
    tip.appendChild(title);

    var body = document.createElement('div');
    body.className = 'account-info-tooltip-body';
    body.textContent = data.body || '';
    tip.appendChild(body);

    tip.style.display = 'block';
    _medalInfoTooltipVisible = true;

    var popup = anchor.closest('.player-medals-popup') || _medalPopup;
    var popupRect = popup ? popup.getBoundingClientRect() : null;
    var anchorRect = anchor.getBoundingClientRect();
    var margin = 10;
    var tw = tip.offsetWidth;
    var th = tip.offsetHeight;
    if (!popupRect || popupRect.right + margin + tw > window.innerWidth - margin) {
      tip.style.display = 'none';
      _medalInfoTooltipVisible = false;
      return;
    }

    var top = anchorRect.top;
    var left = popupRect.right + margin;
    if (top + th > window.innerHeight - margin) top = window.innerHeight - th - margin;
    if (top < margin) top = margin;

    tip.style.top = top + 'px';
    tip.style.left = left + 'px';
  }
  function attachMedalInfoTooltip(element, data) {
    if (!element || !data || !data.body) return;
    element.classList.add('player-medals-entry--has-desc');
    element.addEventListener('mouseenter', function () {
      showMedalInfoTooltip(element, data);
    });
    element.addEventListener('mouseleave', function () {
      hideMedalInfoTooltip();
    });
  }
  function medalDescriptionFor(medal) {
    if (!medal) return null;
    var name = medal.name || '';
    return MEDAL_DESCRIPTIONS[name] || null;
  }

  function renderMedalPopupBody(data, loading) {
    var popup = ensureMedalPopup();
    var username = (_medalPlayerCtx.username || (data && data.username) || 'Player');
    var titleName = escapeHtml(username);
    hideMedalInfoTooltip(true);

    if (loading) {
      popup.innerHTML =
        '<div class="owed-aspects-popup-header">' +
          '<span class="owed-aspects-popup-title">Medals for ' + titleName + '</span>' +
          '<button class="owed-aspects-popup-close" id="playerMedalsClose" type="button">\u2715</button>' +
        '</div>' +
        '<div class="owed-aspects-popup-list player-medals-popup-list">' +
          '<div class="owed-aspects-empty">Loading\u2026</div>' +
        '</div>';
      var closeLoading = document.getElementById('playerMedalsClose');
      if (closeLoading) closeLoading.addEventListener('click', function (e) {
        e.stopPropagation();
        closeMedalPopup();
      });
      return;
    }

    var medals = (data && data.medals) || [];
    var listHtml;
    if (!medals.length) {
      listHtml = '<div class="owed-aspects-empty">No medal records found for ' + titleName + '.</div>';
    } else {
      listHtml = medals.map(function (medal, idx) {
        var name = escapeHtml(medal.name || 'Medal');
        var icon = medal.icon
          ? '<img class="player-medals-entry-icon" src="' + escapeHtml(medal.icon) + '" alt="">'
          : '<span class="player-medals-entry-icon player-medals-entry-icon--empty" aria-hidden="true"></span>';

        var countHtml = medal.count != null
          ? '<span class="player-medals-entry-count">x' + escapeHtml(String(medal.count)) + '</span>'
          : '';

        var awards = medal.awards || [];
        var dates = [];
        var reasons = [];
        awards.forEach(function (award) {
          if (award && award.date) dates.push(formatMedalAwardDate(award.date));
          if (award && award.reason) reasons.push(String(award.reason));
        });

        var pctRaw = Number(medal.holder_pct);
        var hasPct = medal.holder_pct != null && Number.isFinite(pctRaw);
        var pctClamped = hasPct ? Math.max(0, Math.min(100, pctRaw)) : 0;
        var pctLabel = hasPct ? formatMedalPct(pctRaw) : null;

        var barHtml = hasPct
          ? '<div class="player-medals-entry-bar-row">' +
              '<div class="player-medals-entry-bar-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + escapeHtml(String(pctClamped)) + '" aria-label="Held by ' + escapeHtml(pctLabel) + '% of guild">' +
                '<div class="player-medals-entry-bar-fill" style="width:' + pctClamped + '%"></div>' +
              '</div>' +
              '<span class="player-medals-entry-bar-pct">' + escapeHtml(pctLabel) + '% of guild</span>' +
            '</div>'
          : '';

        var datesHtml = dates.length
          ? '<div class="player-medals-entry-dates">' + escapeHtml(dates.join(' \u00b7 ')) + '</div>'
          : (!medal.has_details && !hasPct
            ? '<div class="player-medals-entry-dates player-medals-entry-dates--muted">No award history yet</div>'
            : '');

        var reasonsHtml = reasons.length
          ? '<div class="player-medals-entry-reasons">' +
              reasons.map(function (reason) {
                return '<div class="player-medals-entry-reason">' + escapeHtml(reason) + '</div>';
              }).join('') +
            '</div>'
          : '';

        return '<div class="player-medals-entry" data-medal-idx="' + idx + '">' +
          '<div class="player-medals-entry-main">' +
            icon +
            '<div class="player-medals-entry-body">' +
              '<div class="player-medals-entry-top">' +
                '<span class="player-medals-entry-name">' + name + '</span>' +
                countHtml +
              '</div>' +
              barHtml +
              datesHtml +
              reasonsHtml +
            '</div>' +
          '</div>' +
        '</div>';
      }).join('');
    }

    popup.innerHTML =
      '<div class="owed-aspects-popup-header">' +
        '<span class="owed-aspects-popup-title">Medals for ' + titleName +
          (medals.length
            ? '<span class="owed-aspects-popup-count">' + medals.length + '</span>'
            : '') +
        '</span>' +
        '<button class="owed-aspects-popup-close" id="playerMedalsClose" type="button">\u2715</button>' +
      '</div>' +
      '<div class="owed-aspects-popup-list player-medals-popup-list">' + listHtml + '</div>';

    var closeBtn = document.getElementById('playerMedalsClose');
    if (closeBtn) closeBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      closeMedalPopup();
    });

    // Attach description tooltips
    popup.querySelectorAll('.player-medals-entry[data-medal-idx]').forEach(function (el) {
      var idx = Number(el.getAttribute('data-medal-idx'));
      var medal = medals[idx];
      if (!medal) return;
      var desc = medalDescriptionFor(medal);
      if (!desc) return;
      var title = (medal.name || 'Medal') + (medal.abbr ? ' [' + medal.abbr + ']' : '');
      attachMedalInfoTooltip(el, { title: title, body: desc });
    });
  }
  function openMedalPopup() {
    hideMedalTooltip();
    ensureMedalPopup();
    var username = _medalPlayerCtx.username;
    var uuid = _medalPlayerCtx.uuid;
    if (!username && !uuid) return;

    if (_medalDetailsCache
        && _medalDetailsCache.username === username
        && _medalDetailsCache.uuid === uuid) {
      renderMedalPopupBody(_medalDetailsCache.data, false);
      if (window.Popup) window.Popup.open(_medalPopup);
      return;
    }

    renderMedalPopupBody(null, true);
    if (window.Popup) window.Popup.open(_medalPopup);

    var reqId = ++_medalDetailsReq;
    var url = API_BASE + '/api/player/' + encodeURIComponent(username || '_') + '/medals';
    if (uuid) url += '?uuid=' + encodeURIComponent(uuid);
    fetch(url)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (reqId !== _medalDetailsReq) return;
        if (!data) {
          renderMedalPopupBody({ username: username, medals: [] }, false);
          return;
        }
        _medalDetailsCache = { username: username, uuid: uuid, data: data };
        renderMedalPopupBody(data, false);
      })
      .catch(function () {
        if (reqId !== _medalDetailsReq) return;
        renderMedalPopupBody({ username: username, medals: [] }, false);
      });
  }
  function schedulePlayerDecorationsRender() {
    if (_medalsRenderRaf) return;
    _medalsRenderRaf = requestAnimationFrame(function () {
      _medalsRenderRaf = 0;
      applyPlayerDecorationsRender();
    });
  }
  function applyPlayerDecorationsRender() {
    var medalsEl = document.getElementById('playerMedalsRow');
    if (!medalsEl) return;
    hideMedalTooltip();
    medalsEl.textContent = '';
    if (!_cachedPlayerMedals.length) return;
    var profileCardEl = medalsEl.closest('.profile-card');
    var cardWidth = profileCardEl ? profileCardEl.clientWidth : 0;
    if (!cardWidth) return;
    var maxMedalsWidth = cardWidth * MEDAL_MAX_RATIO;
    var totalCount = Math.min(_cachedPlayerMedals.length, MEDAL_MAX_TOTAL);
    var requiredWidth = (totalCount * MEDAL_SIZE_PX) + ((totalCount - 1) * MEDAL_GAP_PX);
    if (requiredWidth > maxMedalsWidth) return;
    var tooltipEl = getMedalTooltipEl();
    var nameEl = tooltipEl.querySelector('.profile-medal-tooltip-name');
    _cachedPlayerMedals.slice(0, totalCount).forEach(function (m) {
      var wrap = document.createElement('div');
      wrap.className = 'profile-medal';
      wrap.setAttribute('role', 'button');
      wrap.setAttribute('tabindex', '0');
      wrap.setAttribute('aria-label', (m.name || 'Medal') + '. Click for more info');
      var img = document.createElement('img');
      img.className = 'profile-medal-img';
      img.src = m.icon;
      img.alt = m.name || '';
      wrap.appendChild(img);
      wrap.addEventListener('mouseenter', function () {
        nameEl.textContent = m.name || 'Medal';
        tooltipEl.style.display = 'flex';
      });
      wrap.addEventListener('mousemove', function (e) {
        positionMedalTooltip(e, tooltipEl);
      });
      wrap.addEventListener('mouseleave', hideMedalTooltip);
      wrap.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        openMedalPopup();
      });
      wrap.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          openMedalPopup();
        }
      });
      medalsEl.appendChild(wrap);
    });
  }
  function clearPlayerDecorations() {
    _cachedPlayerMedals = [];
    _medalDetailsCache = null;
    hideMedalTooltip();
    schedulePlayerDecorationsRender();
  }
  function renderPlayerDecorations(medals) {
    _cachedPlayerMedals = (medals || []).slice(0, MEDAL_MAX_TOTAL);
    schedulePlayerDecorationsRender();
  }
  function fetchPlayerDecorations(username, uuid) {
    _medalPlayerCtx = { username: username || '', uuid: uuid || '' };
    _medalDetailsCache = null;
    if (!username) { clearPlayerDecorations(); return; }
    var reqId = ++_decorationsReq;
    fetch(API_BASE + '/api/player/' + encodeURIComponent(username) + '/decorations')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        // only apply if this is still the latest lookup
        if (reqId !== _decorationsReq) return;
        if (!data) { clearPlayerDecorations(); return; }
        renderPlayerDecorations(data.medals || []);
      })
      .catch(function () {
        if (reqId === _decorationsReq) clearPlayerDecorations();
      });
  }

  /* render player */
  function renderPlayer(p, guild, isFallback) {
    /* skin */
    const skinEl = document.getElementById('playerSkin');
    skinEl.style.visibility = '';
    skinEl.src = `/api/proxy/avatar/${p.uuid}?size=80&overlay`;
    skinEl.onerror = () => { skinEl.src = `https://mc-heads.net/avatar/${p.username}/80`; };

    /* name */
    document.getElementById('playerName').textContent = p.username || 'N/A';

    /* medals + badge decorations (fetched async) */
    fetchPlayerDecorations(p.username, p.uuid);

    /* rank badge */
    const rankEl  = document.getElementById('playerRankBadge');
    const support = (p.supportRank || 'player').toLowerCase();
    if (support == 'player') {
      rankEl.style.display = 'none';
    } else {
      rankEl.style.display = '';
      rankEl.textContent = support.replace('plus', '+').toUpperCase();
      rankEl.className   = 'profile-rank-badge rank-' + support;
    }

    /* online/offline */
    const onlineEl = document.getElementById('playerOnlineStatus');
    if (p.online) {
      onlineEl.innerHTML  = '● Online';
      onlineEl.className  = 'status-pill online';
    } else {
      onlineEl.innerHTML  = '● Offline';
      onlineEl.className  = 'status-pill offline';
    }

    /* last seen + first join */
    const lastSeenEl = document.getElementById('playerLastSeen');
    if (!p.online && p.lastJoin) {
      lastSeenEl.textContent = 'Last seen: ' + fmtRelative(p.lastJoin) + ' (' + fmtDate(p.lastJoin) + ')';
    } else if (p.online && p.server) {
      lastSeenEl.textContent = 'Server: ' + p.server;
    } else {
      lastSeenEl.textContent = '';
    }
    document.getElementById('playerFirstJoin').textContent = 'First joined: ' + fmtDate(p.firstJoin);

    /* guild info */
    const guildEl     = document.getElementById('playerGuild');
    const guildRankEl = document.getElementById('playerGuildRank');
    const guildXpRow  = document.getElementById('guildXpRow');
    if (p.guild) {
      guildEl.parentElement.style.display = '';
      guildXpRow.style.display = '';
      guildEl.textContent = '⚜ ' + (p.guild.name || p.guild.prefix);
      // only make the guild name clickable if it's ESI
      if ((p.guild.prefix || '').toUpperCase() === 'ESI' || (p.guild.name || '').toLowerCase() === 'empire of sindria') {
        guildEl.style.cursor = 'pointer';
        guildEl.classList.add('guild-log-name-link');
        guildEl.onclick = function() {
          const guildNavBtn = document.querySelector('[data-panel="guild"]');
          if (guildNavBtn) guildNavBtn.click();
          else if (window.switchToPanel) window.switchToPanel('guild');
          history.pushState(null, '', '/guild');
        };
      } else {
        guildEl.style.cursor = '';
        guildEl.classList.remove('guild-log-name-link');
        guildEl.onclick = null;
      }
      const stars = p.guild.rankStars ? ' ' + p.guild.rankStars : '';
      guildRankEl.textContent = (p.guild.rank || '') + stars;

      // if they're a recruit/recruiter in ESI, clicking the rank goes to promotions
      const isEsi = (p.guild.prefix || '').toUpperCase() === 'ESI' || (p.guild.name || '').toLowerCase() === 'empire of sindria';
      const isRecruit   = (p.guild.rank || '').toLowerCase() === 'recruit';
      const isRecruiter = (p.guild.rank || '').toLowerCase() === 'recruiter';

      var canViewPromotions = typeof window.hasJurorPlus === 'function' && window.hasJurorPlus();
      if (isEsi && (isRecruit || isRecruiter) && canViewPromotions) {
        guildRankEl.style.cursor = 'pointer';
        guildRankEl.style.textDecorationColor = 'rgba(212,160,23,0.4)';
        guildRankEl.onclick = function() {
          if (window.switchToPanel) window.switchToPanel('promotions');
          history.pushState(null, '', '/promotions');
          setTimeout(function() {
            // Switch to correct tab
            var tab = isRecruiter ? 'captain' : 'recruiter';
            var tabBtn = document.querySelector('.prom-tab[data-tab="' + tab + '"]');
            if (tabBtn) tabBtn.click();
            // Fill search
            var searchEl = document.getElementById('promSearch');
            if (searchEl) {
              searchEl.value = p.username;
              searchEl.dispatchEvent(new Event('input'));
            }
          }, 150);
        };
      } else {
        guildRankEl.style.cursor = '';
        guildRankEl.style.textDecoration = '';
        guildRankEl.onclick = null;
      }

      if (guild && guild.members) {
        let memberData = null;
        for (const roleGroup of Object.values(guild.members)) {
          if (typeof roleGroup === 'object' && !Array.isArray(roleGroup)) {
            for (const [name, data] of Object.entries(roleGroup)) {
              if (name === p.username) { memberData = data; break; }
            }
          }
          if (memberData) break;
        }
        if (memberData) {
          const contrib    = memberData.contributed || 0;
          const contribRnk = memberData.contributionRank || 'N/A';
          const joinedStr  = memberData.joined ? ' &nbsp;·&nbsp; Joined: <strong style="color:var(--gold-light)">' + fmtDate(memberData.joined) + '</strong>' : '';
          guildXpRow.innerHTML = `
            <span>Guild XP Contributed: <strong style="color:var(--gold-light)">${fmt(contrib)}</strong>
            &nbsp;·&nbsp; Contribution Rank: <strong style="color:var(--gold-light)">#${contribRnk}</strong>${joinedStr}</span>`;
        } else {
          guildXpRow.innerHTML = '';
        }
      } else if (guild) {
        guildXpRow.innerHTML = '';
      }
    } else {
      guildEl.parentElement.style.display = 'none';
      guildXpRow.style.display = 'none';
    }

    /* track guild membership for metric filtering */
    state.playerInGuild = isEsiGuildMember(p);

    /* re-render metric rows now that guild membership is known */
    if (graphState.graphReady) {
      const graphPlayer = graphState.dataUsername || '';
      const samePlayer = !!graphPlayer &&
        graphPlayer.toLowerCase() === (p.username || '').toLowerCase();
      if (samePlayer && graphState.dataUuid !== (p.uuid || '')) {
        graphState.dataUuid = p.uuid || '';
      }
      const availableMetrics = getAvailableMetrics();
      let usableMetrics = compareGraph.metrics.filter(function (k) {
        return availableMetrics.some(function (m) { return m.key === k; });
      });
      if (!usableMetrics.length) usableMetrics = [availableMetrics[0].key];
      if (usableMetrics.length !== compareGraph.metrics.length ||
          usableMetrics.some(function (k, i) { return k !== compareGraph.metrics[i]; })) {
        compareGraph.metrics = usableMetrics;
      }
      renderMetricRows();
      if (samePlayer) refreshCompareGraph();
    }

    /* rank history button (ESI members only) */
    const rankHistBtn = document.getElementById('viewRankHistory');
    if (rankHistBtn) {
      rankHistBtn.style.display = 'none';
      state._rankHistoryP = null;
      if (isEsiGuildMember(p)) {
        state._rankHistoryP = fetch('/api/player/' + encodeURIComponent(p.username) + '/rank-history')
          .then(r => r.ok ? r.json() : { rank_changes: [] })
          .then(data => {
            if (data.rank_changes && data.rank_changes.length) {
              rankHistBtn.style.display = '';
              _updateViewSelector();
              state.rankHistory = data;
            } else {
              state.rankHistory = null;
            }
            return true;
          })
          .catch(() => { state.rankHistory = null; return false; });
      } else {
        state.rankHistory = null;
      }
    }

    /* snipes button */
    const snipesBtn = document.getElementById('viewSnipes');
    if (snipesBtn) {
      snipesBtn.style.display = 'none';
      state.playerSnipes = null;
      state._snipesP = fetch('/api/player/' + encodeURIComponent(p.username) + '/snipes')
        .then(r => r.ok ? r.json() : { available: false })
        .then(data => {
          if (data && data.available && data.found && Array.isArray(data.snipes) && data.snipes.length) {
            state.playerSnipes = data;
            snipesBtn.style.display = '';
            _updateViewSelector();
            renderPlayerSnipes(data);
          } else {
            state.playerSnipes = null;
          }
          return true;
        })
        .catch(() => { state.playerSnipes = null; return false; });
    }

    /* global stats */
    const g = p.globalData || {};
    const maskCtx = playerMaskContextFromPlayer(p);
    const globalGrid = document.getElementById('globalStatsGrid');
    globalGrid.innerHTML = '';
    const globalStats = [
      { val: fmtHours(maskPlayerMetricValue('playtime', p.playtime, maskCtx)), label: 'Playtime'     },
      { val: fmt(maskPlayerMetricValue('wars', g.wars, maskCtx)), label: 'Wars'         },
      { val: fmt(maskPlayerMetricValue('mobsKilled', g.mobsKilled, maskCtx)), label: 'Mobs Killed'  },
      { val: fmt(maskPlayerMetricValue('chestsFound', g.chestsFound, maskCtx)), label: 'Chests Found' },
      { val: fmt(maskPlayerMetricValue('questsDone', g.completedQuests, maskCtx)), label: 'Quests Done'  },
      { val: fmt(maskPlayerMetricValue('totalLevel', g.totalLevel, maskCtx)), label: 'Total Level'  },
      { val: fmt(maskPlayerMetricValue('contentDone', g.contentCompletion, maskCtx)), label: 'Content Done' },
      { val: fmt(maskPlayerMetricValue('dungeons', g.dungeons ? g.dungeons.total : null, maskCtx)), label: 'Dungeons'     },
      { val: fmt(maskPlayerMetricValue('raids', g.raids ? g.raids.total : null, maskCtx)), label: 'Raids'        },
      { val: fmt(maskPlayerMetricValue('guildRaids', g.guildRaids ? g.guildRaids.total : null, maskCtx)), label: 'Guild Raids'  },
      { val: fmt(maskPlayerMetricValue('worldEvents', g.worldEvents, maskCtx)), label: 'World Events' },
      { val: fmt(maskPlayerMetricValue('caves', g.caves, maskCtx)), label: 'Caves'        },
    ];
    globalStats.forEach(s => {
      const el = document.createElement('div');
      el.className = 'stat-list-row';
      el.innerHTML = `<span class="stat-list-label">${s.label}</span><span class="stat-list-value">${s.val}</span>`;
      globalGrid.appendChild(el);
    });

    /* owed cards */
    const owedEl = document.getElementById('owedCards');
    if (isEsiGuildMember(p)) {
      const aspectsData = window.aspectsData || { members: {} };
      const playerUuid  = Object.entries(aspectsData.members || {}).find(([uid, m]) => uid === p.uuid || (m && m.name && m.name.toLowerCase() === (p.username || '').toLowerCase()));
      const playerAspectsUuid  = playerUuid ? playerUuid[0] : (p.uuid || null);
      const playerEntry = playerAspectsUuid ? (aspectsData.members && aspectsData.members[playerAspectsUuid]) : null;
      owedEl.style.display = '';
      const aspectIconPlayerSrc = themedKey('aspect-icon-player', '/images/aspect_icon.avif');
      const pointIconPlayerSrc = themedKey('point-icon-player', '/images/point_icon.png');

      // mutable copy so clears show up right away
      const localAspectsData = JSON.parse(JSON.stringify(aspectsData));

      function getPlayerOwed() {
        const entry = playerAspectsUuid && localAspectsData.members[playerAspectsUuid];
        return entry ? (entry.owed || 0) : 0;
      }

      function owedColor(n) {
        return n >= 105 ? 'var(--danger-mid)' : n >= 60 ? 'var(--orange)' : n >= 30 ? 'var(--gold-light)' : 'var(--online)';
      }

      owedEl.innerHTML = `
        <div class="owed-card owed-card-clickable" id="playerOwedAspectsCard">
          <div class="owed-icon"><img src="${aspectIconPlayerSrc}" data-theme-img-key="aspect-icon-player" alt="aspect" style="width:32px;height:32px;image-rendering:pixelated"></div>
          <div class="owed-value" id="playerOwedAspectsVal">${fmt(getPlayerOwed())}</div>
          <div class="owed-label">Owed Aspects</div>
        </div>
        <div class="owed-card owed-card-clickable" id="playerEsiPointsCard">
          <div class="owed-icon"><img src="${pointIconPlayerSrc}" data-theme-img-key="point-icon-player" alt="point" style="width:32px;height:32px;image-rendering:pixelated"></div>
          <div class="owed-value" id="playerEsiPointsVal"><span style="color:var(--text-faint)">\u2026</span></div>
          <div class="owed-label">ESI Points</div>
        </div>`;

      // clean up any leftover popup from the previous lookup
      const existingPopup   = document.getElementById('playerOwedAspectsPopup');
      const existingOverlay = document.getElementById('playerOwedAspectsOverlay');
      if (existingPopup)   existingPopup.remove();
      if (existingOverlay) existingOverlay.remove();

      const popup = document.createElement('div');
      popup.id = 'playerOwedAspectsPopup';
      popup.className = 'owed-aspects-popup';
      document.body.appendChild(popup);

      const overlay = document.createElement('div');
      overlay.id = 'playerOwedAspectsOverlay';
      overlay.className = 'owed-aspects-overlay';
      document.body.appendChild(overlay);

      function renderPlayerOwedPopup() {
        const owed = getPlayerOwed();
        const name = p.username;
        const aspectIconPlayerSrcCurrent = themedKey('aspect-icon-player', '/images/aspect_icon.avif');
        popup.innerHTML = `
          <div class="owed-aspects-popup-header">
            <span class="owed-aspects-popup-title">
              <img src="${aspectIconPlayerSrcCurrent}" data-theme-img-key="aspect-icon-player" alt="aspect" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">Aspects Owed
              <span class="owed-aspects-popup-count" style="color:${owedColor(owed)}">${owed}</span>
            </span>
            <button class="owed-aspects-popup-close" id="playerOwedAspectsClose">✕</button>
          </div>
          <div class="owed-aspects-popup-list">
            ${playerAspectsUuid && owed > 0
              ? `<div class="owed-aspects-row">
                    <span class="owed-aspects-player-name">${name}</span>
                    <div class="owed-aspects-right">
                      <span class="owed-aspects-player-count">${owed} owed</span>
                      ${canClear ? `<button class="owed-aspects-clear-btn" id="playerOwedClearBtn" title="Clear aspects for ${name}">Clear</button>` : ''}
                    </div>
                  </div>`
              : '<div class="owed-aspects-empty">No aspects owed</div>'
            }
          </div>`;

        document.getElementById('playerOwedAspectsClose').addEventListener('click', e => {
          e.stopPropagation();
          closePlayerOwedPopup();
        });

        const clearBtn = document.getElementById('playerOwedClearBtn');
        if (clearBtn) {
          clearBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            clearBtn.disabled = true;
            clearBtn.textContent = '...';
            try {
              const res = await fetch('/api/guild/aspects/clear', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ uuid: playerAspectsUuid }),
              });
              if (!res.ok) throw new Error('Server error ' + res.status);

              localAspectsData.members[playerAspectsUuid].owed = 0;
              window.aspectsData = localAspectsData;

              // update the card immediately
              const cardVal = document.getElementById('playerOwedAspectsVal');
              if (cardVal) cardVal.textContent = '0';

              renderPlayerOwedPopup();
            } catch (err) {
              clearBtn.disabled = false;
              clearBtn.textContent = 'Clear';
              clearBtn.classList.add('owed-aspects-clear-btn--error');
              clearBtn.title = 'Failed: ' + err.message;
              setTimeout(() => {
                clearBtn.classList.remove('owed-aspects-clear-btn--error');
                clearBtn.title = 'Clear aspects for ' + p.username;
              }, 2000);
            }
          });
        }
      }

      window.Popup.register(popup, { overlay: overlay });

      function openPlayerOwedPopup()  { renderPlayerOwedPopup(); window.Popup.open(popup); }
      function closePlayerOwedPopup() { window.Popup.close(popup); }

      document.getElementById('playerOwedAspectsCard').addEventListener('click', openPlayerOwedPopup);

      /* ESI Points popup + data */
      const existingPtsPopup   = document.getElementById('playerEsiPointsPopup');
      const existingPtsOverlay = document.getElementById('playerEsiPointsOverlay');
      if (existingPtsPopup)   existingPtsPopup.remove();
      if (existingPtsOverlay) existingPtsOverlay.remove();

      const ptsPopup = document.createElement('div');
      ptsPopup.id = 'playerEsiPointsPopup';
      ptsPopup.className = 'owed-aspects-popup esi-points-popup';
      document.body.appendChild(ptsPopup);

      const ptsOverlay = document.createElement('div');
      ptsOverlay.id = 'playerEsiPointsOverlay';
      ptsOverlay.className = 'owed-aspects-overlay';
      document.body.appendChild(ptsOverlay);

      let playerPointsData = null;
      let playerPointsTab = 'current';

      function renderPlayerPointsPopup() {
        const name = p.username;
        const pointIconPlayerSrcCurrent = themedKey('point-icon-player', '/images/point_icon.png');
        if (!playerPointsData) {
          ptsPopup.innerHTML = `
            <div class="owed-aspects-popup-header">
              <span class="owed-aspects-popup-title">
                <img src="${pointIconPlayerSrcCurrent}" data-theme-img-key="point-icon-player" alt="point" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">ESI Points
              </span>
              <button class="owed-aspects-popup-close" id="playerEsiPointsClose">\u2715</button>
            </div>
            <div class="owed-aspects-popup-list">
              <div class="owed-aspects-empty">Loading\u2026</div>
            </div>`;
          document.getElementById('playerEsiPointsClose').addEventListener('click', e => { e.stopPropagation(); closePlayerPointsPopup(); });
          return;
        }
        if (!playerPointsData.available) {
          ptsPopup.innerHTML = `
            <div class="owed-aspects-popup-header">
              <span class="owed-aspects-popup-title">
                <img src="${pointIconPlayerSrcCurrent}" data-theme-img-key="point-icon-player" alt="point" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">ESI Points
              </span>
              <button class="owed-aspects-popup-close" id="playerEsiPointsClose">\u2715</button>
            </div>
            <div class="owed-aspects-popup-list">
              <div class="owed-aspects-empty">ESI points data is not available yet.</div>
            </div>`;
          document.getElementById('playerEsiPointsClose').addEventListener('click', e => { e.stopPropagation(); closePlayerPointsPopup(); });
          return;
        }
        if (playerPointsData.found === false) {
          ptsPopup.innerHTML = `
            <div class="owed-aspects-popup-header">
              <span class="owed-aspects-popup-title">
                <img src="${pointIconPlayerSrcCurrent}" data-theme-img-key="point-icon-player" alt="point" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">ESI Points for ${escapeHtml(name)}
              </span>
              <button class="owed-aspects-popup-close" id="playerEsiPointsClose">\u2715</button>
            </div>
            <div class="owed-aspects-popup-list">
              <div class="owed-aspects-empty">No ESI points records for ${escapeHtml(name)} yet.</div>
            </div>`;
          document.getElementById('playerEsiPointsClose').addEventListener('click', e => { e.stopPropagation(); closePlayerPointsPopup(); });
          return;
        }

        const section = playerPointsTab === 'current'  ? playerPointsData.current_cycle
                      : playerPointsTab === 'previous' ? playerPointsData.previous_cycle
                      :                                  playerPointsData.both;
        const history = (section && section.history) || [];
        const headerPts = section && section.points != null ? section.points : 0;
        const sectionShort = (section && section.short_label) || '';
        const rankRow = section && section.leaderboard_position
          ? `<div class="esi-points-rank-row">Guild rank <strong>#${section.leaderboard_position}</strong> of ${section.leaderboard_size}${sectionShort ? ` (${escapeHtml(sectionShort)})` : ''}</div>`
          : '';
        const hrRank = playerPointsData.guild_rank;
        const hrNote = (hrRank === 'strategist' || hrRank === 'chief' || hrRank === 'owner')
          ? '<div class="esi-points-rank-row" style="color:var(--text-faint);font-style:italic">HR rank: Guild Raids, Wars and Quests do not count toward LE.</div>'
          : '';

        ptsPopup.innerHTML = `
          <div class="owed-aspects-popup-header">
            <span class="owed-aspects-popup-title">
              <img src="${pointIconPlayerSrcCurrent}" data-theme-img-key="point-icon-player" alt="point" style="width:16px;height:16px;image-rendering:pixelated;vertical-align:middle;margin-right:6px">ESI Points for ${escapeHtml(playerPointsData.username || name)}
              <span class="owed-aspects-popup-count" style="color:var(--gold-light)">${formatInt(headerPts)} EP</span>
            </span>
            <button class="owed-aspects-popup-close" id="playerEsiPointsClose">\u2715</button>
          </div>
          <div class="esi-points-tabs" role="tablist">
            <button class="esi-points-tab ${playerPointsTab === 'current'  ? 'active' : ''}" data-tab="current">Current Cycle</button>
            <button class="esi-points-tab ${playerPointsTab === 'previous' ? 'active' : ''}" data-tab="previous">Previous Cycle</button>
            <button class="esi-points-tab ${playerPointsTab === 'both'     ? 'active' : ''}" data-tab="both">Both</button>
          </div>
          <div class="esi-points-section-summary">
            <div class="esi-points-section-label">${escapeHtml(section.label || '')}</div>
            <div class="esi-points-section-totals">
              <span>${formatInt(section.clean_ep != null ? section.clean_ep : section.points || 0)} CEP / ${formatInt(section.dirty_ep || 0)} DEP</span>
              <span style="color:var(--text-faint)">\u00b7</span>
              <span>${history.length} entr${history.length === 1 ? 'y' : 'ies'}</span>
            </div>
          </div>
          ${rankRow}${hrNote}
          <div class="owed-aspects-popup-list">
            ${history.length
              ? history.map(r => {
                  const ts = (r.timestamp || '').substring(0, 10);
                  const pts = r.points_gained || 0;
                  const sign = pts > 0 ? '+' : '';
                  const color = pts >= 0 ? 'var(--online)' : 'var(--danger)';
                  const dirtyTag = r.is_dirty ? '<span style="font-size:0.65rem;color:var(--orange);margin-left:0.35rem;font-weight:600" title="Dirty EP (excluded from LE for HR)">DIRTY</span>' : '';
                  return `
                  <div class="owed-aspects-row">
                    <span style="font-family:var(--font-heading);font-size:0.75rem;color:var(--text-faint);min-width:85px">${escapeHtml(ts)}</span>
                    <span class="esi-points-reason">${escapeHtml(r.reason || 'Unknown')}${dirtyTag}</span>
                    <div class="owed-aspects-right">
                      <span class="owed-aspects-player-count" style="color:${color}">${sign}${formatInt(pts)} pts</span>
                      <span style="font-size:0.72rem;color:var(--text-faint);margin-left:0.5rem">Cycle ${r.cycle_id}</span>
                    </div>
                  </div>`;
                }).join('')
              : '<div class="owed-aspects-empty">No entries recorded for this section.</div>'
            }
          </div>`;

        ptsPopup.querySelectorAll('.esi-points-tab').forEach(btn => {
          btn.addEventListener('click', e => {
            e.stopPropagation();
            playerPointsTab = btn.dataset.tab;
            renderPlayerPointsPopup();
          });
        });
        document.getElementById('playerEsiPointsClose').addEventListener('click', e => {
          e.stopPropagation();
          closePlayerPointsPopup();
        });
      }

      window.Popup.register(ptsPopup, { overlay: ptsOverlay });

      function openPlayerPointsPopup()  { renderPlayerPointsPopup(); window.Popup.open(ptsPopup); }
      function closePlayerPointsPopup() { window.Popup.close(ptsPopup); }

      document.getElementById('playerEsiPointsCard').addEventListener('click', openPlayerPointsPopup);

      // fetch the player's points (with LE/history) and update the card value
      fetch('/api/player/' + encodeURIComponent(p.username) + '/points')
        .then(r => r.ok ? r.json() : { available: false })
        .then(data => {
          const maskApi = getMetricMaskApi();
          playerPointsData = (maskApi && typeof maskApi.applyPlayerPointsDataForDisplay === 'function')
            ? maskApi.applyPlayerPointsDataForDisplay(data, {
                ...playerMaskContextFromIdentity(p.username, data && data.uuid),
                guild_rank: p.guild && p.guild.rank,
              })
            : data;
          const cardVal = document.getElementById('playerEsiPointsVal');
          if (cardVal) {
            if (!playerPointsData.available) {
              cardVal.innerHTML = '<span style="color:var(--gold-light)">Coming soon</span>';
            } else if (playerPointsData.found === false) {
              cardVal.innerHTML = '0<span style="font-size:1rem;color:var(--text-dim)"></span>';
            } else {
              const pts = playerPointsData.current_cycle && playerPointsData.current_cycle.points != null ? playerPointsData.current_cycle.points : 0;
              cardVal.innerHTML = formatInt(pts) + '<span style="font-size:1rem;color:var(--text-dim)"></span>';
            }
          }
          if (ptsPopup.classList.contains('open')) renderPlayerPointsPopup();
        })
        .catch(() => {
          playerPointsData = { available: false };
          const cardVal = document.getElementById('playerEsiPointsVal');
          if (cardVal) cardVal.innerHTML = '<span style="color:var(--gold-light)">Coming soon</span>';
        });

    } else {
      owedEl.style.display = 'none';
      owedEl.innerHTML = '';
    }

    /* dungeons + raids */
    var maskedDungeons = g.dungeons;
    if (isPlayerMetricMasked('dungeons', maskCtx)) {
      maskedDungeons = null;
    }
    renderGlobalSection('globalDungeons', 'globalDungeonsCard', 'globalDungeonsTotal', maskedDungeons);
    var maskedRaids = g.raids;
    var maskedGuildRaids = g.guildRaids;
    if (isPlayerMetricMasked('raids', maskCtx)) {
      maskedRaids = null;
      maskedGuildRaids = null;
    } else if (isPlayerMetricMasked('guildRaids', maskCtx)) {
      maskedGuildRaids = { total: 0, list: {} };
    }
    const combinedRaids = combineRaidData(maskedRaids, maskedGuildRaids);
    renderGlobalRaidSection('globalRaids', 'globalRaidsCard', 'globalRaidsTotal', combinedRaids);

    /* characters */
    const chars   = isFallback ? {} : (p.characters || {});
    const hasChars = Object.keys(chars).length > 0;
    if (isFallback) {
      document.getElementById('viewCharacter').style.display = 'none';
      document.getElementById('characterView').style.display = 'none';
    } else {
      document.getElementById('viewCharacter').style.display = hasChars ? '' : 'none';
    }
    _updateViewSelector();
    buildCharSelect(chars);

    document.getElementById('playerContent').style.display = 'block';
    switchView(state.currentView || 'global');
  }

  /* raid/dungeon helpers */
  function combineRaidData(raids, guildRaids) {
    const hasRaids = raids      && raids.list      && Object.keys(raids.list).length      > 0;
    const hasGuild = guildRaids && guildRaids.list && Object.keys(guildRaids.list).length > 0;
    if (!hasRaids && !hasGuild) return null;
    const list = {};
    if (hasRaids) {
      for (const [name, count] of Object.entries(raids.list)) {
        list[name] = { total: count, guild: 0 };
      }
    }
    if (hasGuild) {
      for (const [name, count] of Object.entries(guildRaids.list)) {
        if (list[name]) { list[name].guild = count; }
        else            { list[name] = { total: count, guild: count }; }
      }
    }
    return {
      list,
      total:      (raids      && raids.total)      || 0,
      guildTotal: (guildRaids && guildRaids.total) || 0,
    };
  }

  function renderGlobalSection(containerId, cardId, totalId, data) {
    const card      = document.getElementById(cardId);
    const container = document.getElementById(containerId);
    const totalEl   = document.getElementById(totalId);
    if (!data || !data.list || Object.keys(data.list).length === 0) { card.style.display = 'none'; return; }
    card.style.display  = 'block';
    totalEl.textContent = 'Total: ' + fmt(data.total);
    let html = '<div class="raid-list">';
    for (const [name, count] of Object.entries(data.list)) {
      html += `<div class="raid-list-row"><span class="raid-list-name">${name}</span><span class="raid-list-count">${fmt(count)}</span></div>`;
    }
    container.innerHTML = html + '</div>';
  }

  function renderGlobalRaidSection(containerId, cardId, totalId, data) {
    const card      = document.getElementById(cardId);
    const container = document.getElementById(containerId);
    const totalEl   = document.getElementById(totalId);
    if (!data || !data.list || Object.keys(data.list).length === 0) { card.style.display = 'none'; return; }
    card.style.display = 'block';
    let totalText = 'Total: ' + fmt(data.total);
    if (data.guildTotal) totalText += ' · Guild: ' + fmt(data.guildTotal);
    totalEl.textContent = totalText;
    let html = '<div class="raid-list">';
    for (const [name, entry] of Object.entries(data.list)) {
      const pct       = entry.total > 0 ? Math.round((entry.guild / entry.total) * 100) : 0;
      const guildInfo = entry.guild > 0
        ? `<span class="raid-list-guild">${fmt(entry.guild)} guild (${pct}%)</span>`
        : '';
      html += `<div class="raid-list-row"><span class="raid-list-name">${name}</span><span class="raid-list-counts"><span class="raid-list-count">${fmt(entry.total)}</span>${guildInfo}</span></div>`;
    }
    container.innerHTML = html + '</div>';
  }

  /* character selector */
  function buildCharSelect(characters) {
    const sel      = document.getElementById('charSelect');
    sel.innerHTML  = '';
    const charList = Object.entries(characters);

    charList.sort((a, b) => {
      const aActive = state.playerData && state.playerData.activeCharacter === a[0] ? 1 : 0;
      const bActive = state.playerData && state.playerData.activeCharacter === b[0] ? 1 : 0;
      if (aActive !== bActive) return bActive - aActive;
      return (b[1].level || 0) - (a[1].level || 0);
    });

    charList.forEach(([uuid, char]) => {
      const type   = char.type || 'Unknown';
      const reskin = char.reskin   ? ` (${char.reskin})` : '';
      const lvl    = char.level    || '?';
      const gm     = char.gamemode && char.gamemode.length ? ` [${char.gamemode.join(',')}]` : '';
      const nick   = char.nickname ? ` "${char.nickname}"` : '';
      const active = state.playerData && state.playerData.activeCharacter === uuid ? '★ ' : '';
      const opt    = document.createElement('option');
      opt.value       = uuid;
      opt.textContent = `${active}${type}${reskin}${nick} Lv.${lvl}${gm}`;
      sel.appendChild(opt);
    });

    if (charList.length > 0) renderCharacter(charList[0][0]);
  }

  function renderCharacter(uuid) {
    const chars = state.playerData && state.playerData.characters;
    if (!chars || !chars[uuid]) return;
    const c         = chars[uuid];
    const maskCtx   = playerMaskContextFromPlayer(state.playerData || {});
    const container = document.getElementById('charDetails');

    const type  = c.type   || 'Unknown';
    const reskin = c.reskin || null;
    const gm    = c.gamemode && c.gamemode.length ? c.gamemode : null;
    const nick  = c.nickname || null;

    /* stats */
    const mainStats = [
      { label: 'Level',                val: c.level || '?'                       },
      { label: 'Total Level',          val: fmt(maskPlayerMetricValue('totalLevel', c.totalLevel, maskCtx)) },
      { label: 'Playtime',             val: fmtHours(maskPlayerMetricValue('playtime', c.playtime, maskCtx)) },
      { label: 'Wars',                 val: fmt(maskPlayerMetricValue('wars', c.wars, maskCtx)) },
      { label: 'Logins',               val: fmt(c.logins)                        },
      { label: 'Deaths',               val: fmt(c.deaths)                        },
      { label: 'Content Completion',   val: fmt(maskPlayerMetricValue('contentDone', c.contentCompletion, maskCtx)) },
      { label: 'Mobs Killed',          val: fmt(maskPlayerMetricValue('mobsKilled', c.mobsKilled, maskCtx)) },
      { label: 'Chests',               val: fmt(maskPlayerMetricValue('chestsFound', c.chestsFound, maskCtx)) },
      { label: 'Caves',                val: fmt(maskPlayerMetricValue('caves', c.caves, maskCtx)) },
      { label: 'PvP Kills',            val: fmt(c.pvp ? c.pvp.kills   : null)    },
      { label: 'PvP Deaths',           val: fmt(c.pvp ? c.pvp.deaths  : null)    },
    ];
    const statsHtml = mainStats.map(s => `
      <div class="stat-list-row">
        <span class="stat-list-label">${s.label}</span>
        <span class="stat-list-value">${s.val}</span>
      </div>`).join('');

    /* professions */
    const profs    = c.professions || {};
    const profRows = Object.entries(profs).map(([name, data]) => {
      const lvl = data.level      || 1;
      const xp  = data.xpPercent  || 0;
      return `<tr>
        <td>${name}</td>
        <td>
          <div class="prof-level-bar">
            <span class="prof-level-num">${lvl}</span>
            <div class="prof-bar-track"><div class="prof-bar-fill" style="width:${xp}%"></div></div>
            <span style="font-size:0.72rem;color:var(--text-faint);min-width:32px;text-align:right">${String(xp).replace('.', ',')}%</span>
          </div>
        </td>
      </tr>`;
    }).join('');

    /* dungeons */
    const dungData  = isPlayerMetricMasked('dungeons', maskCtx) ? null : (c.dungeons || {});
    const dungCells = dungData && dungData.list && Object.keys(dungData.list).length > 0
      ? Object.entries(dungData.list).map(([n, v]) =>
          `<div class="raid-list-row"><span class="raid-list-name">${n}</span><span class="raid-list-count">${fmt(v)}</span></div>`
        ).join('')
      : '<div style="padding:14px 16px;color:var(--text-faint);font-style:italic;">None recorded</div>';

    /* raids */
    const raidData  = isPlayerMetricMasked('raids', maskCtx) ? null : (c.raids || {});
    const raidCells = raidData && raidData.list && Object.keys(raidData.list).length > 0
      ? Object.entries(raidData.list).map(([n, v]) =>
          `<div class="raid-list-row"><span class="raid-list-name">${n}</span><span class="raid-list-count">${fmt(v)}</span></div>`
        ).join('')
      : '<div style="padding:14px 16px;color:var(--text-faint);font-style:italic;">None recorded</div>';

    const questCount = isPlayerMetricMasked('questsDone', maskCtx) ? 0 : (c.quests ? c.quests.length : 0);
    const worldEventsVal = maskPlayerMetricValue('worldEvents', c.worldEvents, maskCtx);

    container.innerHTML = `
      <div class="char-profile-card">
        <div class="char-type-row">
          <span class="char-class-name">${type}${reskin ? ' / ' + reskin : ''}</span>
          ${nick ? `<span class="char-badge">"${nick}"</span>` : ''}
          ${gm   ? gm.map(g => `<span class="char-badge ironman">${g}</span>`).join('') : ''}
        </div>
        <div style="font-size:0.85rem;color:var(--text-dim);display:flex;gap:20px;flex-wrap:wrap">
          <span>Quests: <strong style="color:var(--gold-light)">${questCount}</strong></span>
          ${fmt(c.discoveries) !== 'N/A' ? `<span>Discoveries: <strong style="color:var(--gold-light)">${fmt(c.discoveries)}</strong></span>` : ''}
          ${fmt(worldEventsVal)  !== 'N/A' ? `<span>World Events: <strong style="color:var(--gold-light)">${fmt(worldEventsVal)}</strong></span>`  : ''}
        </div>
      </div>

      <div class="global-stats-list">${statsHtml}</div>

      <div class="info-card">
        <div class="collapsible-header">
          Professions <span class="collapsible-arrow">▼</span>
        </div>
        <div class="collapsible-body">
          <table class="prof-table">${profRows}</table>
        </div>
      </div>

      ${dungData && dungData.list && Object.keys(dungData.list).length > 0 ? `
      <div class="info-card">
        <div class="collapsible-header">
          Dungeons &nbsp;<span style="color:var(--text-faint);font-size:0.85em">Total: ${fmt(dungData.total || 0)}</span>
          <span class="collapsible-arrow">▼</span>
        </div>
        <div class="collapsible-body">
          <div class="raid-list">${dungCells}</div>
        </div>
      </div>` : ''}

      ${raidData && raidData.list && Object.keys(raidData.list).length > 0 ? `
      <div class="info-card">
        <div class="collapsible-header">
          Raids &nbsp;<span style="color:var(--text-faint);font-size:0.85em">Total: ${fmt(raidData.total || 0)}</span>
          <span class="collapsible-arrow">▼</span>
        </div>
        <div class="collapsible-body">
          <div class="raid-list">${raidCells}</div>
        </div>
      </div>` : ''}
    `;

    /* wire collapsibles */
    container.querySelectorAll('.collapsible-header').forEach(function (header) {
      header.addEventListener('click', function () {
        window.toggleCollapse(header);
      });
    });
  }

  /* update guild XP once guild data comes in */
  function updatePlayerGuildXp(p, guild) {
    const guildXpRow = document.getElementById('guildXpRow');
    if (!guildXpRow || !p.guild) return;
    if (guild && guild.members) {
      let memberData = null;
      for (const roleGroup of Object.values(guild.members)) {
        if (typeof roleGroup === 'object' && !Array.isArray(roleGroup)) {
          for (const [name, data] of Object.entries(roleGroup)) {
            if (name === p.username) { memberData = data; break; }
          }
        }
        if (memberData) break;
      }
      if (memberData) {
        const contrib    = memberData.contributed || 0;
        const contribRnk = memberData.contributionRank || 'N/A';
        const joinedStr  = memberData.joined ? ' &nbsp;·&nbsp; Joined: <strong style="color:var(--gold-light)">' + fmtDate(memberData.joined) + '</strong>' : '';
        guildXpRow.innerHTML = `
          <span>Guild XP Contributed: <strong style="color:var(--gold-light)">${fmt(contrib)}</strong>
          &nbsp;·&nbsp; Contribution Rank: <strong style="color:var(--gold-light)">#${contribRnk}</strong>${joinedStr}</span>`;
      }
    }
  }

  /* collapsible toggle (used by onclick in the html) */
  window.toggleCollapse = function (header) {
    header.classList.toggle('open');
    const body = header.nextElementSibling;
    if (body) body.classList.toggle('open');
  };

  function formatPlayerGraphValue(metricKey, value) {
    if (!Number.isFinite(value)) return 'N/A';
    const metric = GRAPH_METRICS.find(m => m.key === metricKey);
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

  function ensureGraphTooltip(canvas) {
    return GraphShared.ensureTooltip(canvas);
  }

  function ensureGraphHoverGuides(canvas) {
    return GraphShared.ensureHoverGuides(canvas);
  }

  function hideGraphHoverGuides(guides) {
    GraphShared.hideHoverGuides(guides);
  }

  function updateGraphHoverGuides(guides, model, hoverPoint) {
    GraphShared.updateHoverGuides(guides, model, hoverPoint);
  }

  function resolveGraphSelectedIndex(dayOffset, maxLen) {
    return GraphShared.resolveSelectedIndex(dayOffset, maxLen);
  }

  function updateGraphPinnedGuide(guides, model) {
    return GraphShared.updatePinnedGuide(guides, model, compareGraph.selectedDayOffset);
  }

  function positionGraphTooltip(tooltip, wrap, x, y) {
    GraphShared.positionTooltip(tooltip, wrap, x, y);
  }

  function initCompareGraphHover() {
    const canvas = compareGraph.canvas;
    if (!canvas) return;
    const tooltip = ensureGraphTooltip(canvas);
    const guides = ensureGraphHoverGuides(canvas);

    function hideHover() {
      tooltip.style.display = 'none';
      hideGraphHoverGuides(guides);
    }

    canvas.addEventListener('mouseleave', hideHover);
    canvas.addEventListener('mousemove', function (e) {
    var nowMs = Date.now();
    if (nowMs - _lastGraphHover > 5000) {
      _lastGraphHover = nowMs;
      trackContent('graph', { action: 'hover', graph: 'player-activity' });
    }
      const model = compareGraph.hoverModel;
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
      updateGraphHoverGuides(guides, model, { index: hoverIndex, x: hoverX });

      const rows = [];
      model.series.forEach(series => {
        const p = series.points[hoverIndex];
        if (!p) return;
        const metric = GRAPH_METRICS.find(m => m.key === series.key);
        const metricLabel = metric ? `${metric.label}` : series.key;
        const playerLabel = model.hasCompare ? ` · ${series.player}` : '';
        rows.push({
          label: metricLabel + playerLabel,
          value: formatPlayerGraphValue(series.key, p.value),
          color: series.color,
          dashed: !!series.dashed,
        });
      });

      if (!rows.length) {
        tooltip.style.display = 'none';
        hideGraphHoverGuides(guides);
        return;
      }

      tooltip.innerHTML = rows.map(r => `
        <div class="graph-hover-row">
          <span class="graph-hover-swatch${r.dashed ? ' dashed' : ''}" style="${r.dashed ? 'color:' + r.color : 'background:' + r.color}"></span>
          <span class="graph-hover-label">${escapeHtml(r.label)}</span>
          <span class="graph-hover-value">${escapeHtml(r.value)}</span>
        </div>`).join('');
      tooltip.style.display = 'block';
      const offsetX = Number.isFinite(model.canvasOffsetX) ? model.canvasOffsetX : 0;
      const offsetY = Number.isFinite(model.canvasOffsetY) ? model.canvasOffsetY : 0;
      positionGraphTooltip(tooltip, guides.wrap, mx + offsetX, my + offsetY);
    });
    canvas.addEventListener('click', function (e) {
      const model = compareGraph.hoverModel;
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
      compareGraph.selectedDayOffset = compareGraph.selectedDayOffset === selectedOffset ? null : selectedOffset;
      refreshCompareGraph();
    });
  }


  /* activity graph */
  const MAX_METRICS = 3;

  /* apply settings defaults */
  var _defaultMetric = (window.esiSettings && window.esiSettings.get('defaultGraphMetric')) || '';
  var _defaultRange  = (window.esiSettings && window.esiSettings.get('defaultGraphRange'))  || 30;
  _defaultRange = Math.max(2, Math.min(60, parseInt(_defaultRange, 10) || 30));
  var _initMetric = (_defaultMetric && GRAPH_METRICS.some(m => m.key === _defaultMetric)) ? _defaultMetric : 'playtime';

  const compareGraph = {
    metrics:       [_initMetric],
    days:          _defaultRange,
    canvas:        document.getElementById('graphCanvas'),
    range:         document.getElementById('graphDaysRange'),
    daysLbl:       document.getElementById('graphDaysLabel'),
    rowsWrap:      document.getElementById('graphMetricRows'),
    addBtn:        document.getElementById('btnAddMetric'),
    legendWrap:    document.getElementById('graphLegend'),
    summaryWrap:   document.getElementById('graphSummaries'),
    compareTrigger:  document.getElementById('compareTrigger'),
    compareInputArea:document.getElementById('compareInputArea'),
    compareInput:    document.getElementById('comparePlayerInput'),
    comparePill:     document.getElementById('comparePill'),
    comparePillName: document.getElementById('comparePillName'),
    compareClearBtn: document.getElementById('btnCompareClear'),
    compareStatus:   document.getElementById('compareStatus'),
    hoverModel:      null,
    selectedDayOffset: null,
  };
  function setPlayerCompareEnabled(enabled, loadingText) {
    const hint = loadingText || 'Loading activity data…';
    compareGraph.compareTrigger.style.pointerEvents = enabled ? '' : 'none';
    compareGraph.compareTrigger.style.opacity = enabled ? '' : '0.45';
    compareGraph.compareTrigger.style.cursor = enabled ? '' : 'not-allowed';
    compareGraph.compareTrigger.title = enabled ? '' : hint;
    compareGraph.compareInput.disabled = !enabled;
    if (!enabled && !isComparing()) {
      compareGraph.compareInputArea.style.display = 'none';
      compareGraph.compareTrigger.style.display = '';
      setCompareStatus(hint, false);
    } else if (enabled && !graphState.compareLoading && !isComparing()) {
      setCompareStatus('', false);
    }
  }

  initCompareGraphHover();
  setPlayerCompareEnabled(false, 'Loading activity data…');

  /* apply saved range default to the slider */
  compareGraph.range.value = _defaultRange;
  compareGraph.daysLbl.textContent = _defaultRange + 'd';

  function getAvailableMetrics() {
    const compareLocksToPlaytime = isComparing() && graphState.compareInGuild === false;
    const allowGuildMetrics = state.playerInGuild && !compareLocksToPlaytime;
    return allowGuildMetrics ? GRAPH_METRICS : GRAPH_METRICS.filter(m => m.key === 'playtime');
  }

  function buildMetricRow(metricKey, index) {
    const row = document.createElement('div');
    row.className    = 'graph-metric-row';
    row.dataset.index = index;

    const dot = document.createElement('span');
    dot.className        = 'metric-color-dot';
    dot.style.background = GraphShared.getSeriesColors()[index].line;
    row.appendChild(dot);

    const available = getAvailableMetrics();
    if (available.length <= 1) {
      const lbl = document.createElement('span');
      lbl.className = 'graph-metric-label';
      const m = available.find(x => x.key === metricKey) || available[0];
      lbl.textContent = m.label;
      row.appendChild(lbl);
    } else {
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
        // swap if another row already uses this metric
        const prev = compareGraph.metrics[index];
        const conflictIndex = compareGraph.metrics.indexOf(this.value);
        if (conflictIndex !== -1 && conflictIndex !== index) {
          compareGraph.metrics[conflictIndex] = prev;
        }
      compareGraph.metrics[index] = this.value;
        renderMetricRows();
        refreshCompareGraph();
        updateHash();
      });
      row.appendChild(sel);
    }

    if (compareGraph.metrics.length > 1) {
      const btn       = document.createElement('button');
      btn.className   = 'btn-remove-metric';
      btn.textContent = '\u00d7';
      btn.title       = 'Remove this metric';
      btn.addEventListener('click', () => removeMetric(index));
      row.appendChild(btn);
    }
    return row;
  }

  function isComparing() {
    return !!(graphState.compareData && graphState.compareUsername);
  }

  function renderMetricRows() {
    compareGraph.rowsWrap.innerHTML = '';
    const available = getAvailableMetrics();

    // Hide the entire metric row area when locked to playtime-only
    const lockedToPlaytime = available.length <= 1;
    compareGraph.rowsWrap.style.display = lockedToPlaytime ? 'none' : '';
    compareGraph.addBtn.style.display   = lockedToPlaytime || isComparing() || compareGraph.metrics.length >= Math.min(MAX_METRICS, available.length) ? 'none' : '';

    if (!lockedToPlaytime) {
      compareGraph.metrics.forEach((key, i) => compareGraph.rowsWrap.appendChild(buildMetricRow(key, i)));
    }
  }

  function addMetric() {
    const available = getAvailableMetrics();
    if (compareGraph.metrics.length >= Math.min(MAX_METRICS, available.length)) return;
    const used = new Set(compareGraph.metrics);
    const next = available.find(m => !used.has(m.key)) || available[0];
    compareGraph.metrics.push(next.key);
    renderMetricRows();
    refreshCompareGraph();
    updateHash();
  }

  function removeMetric(index) {
    if (compareGraph.metrics.length <= 1) return;
    compareGraph.metrics.splice(index, 1);
    renderMetricRows();
    refreshCompareGraph();
    updateHash();
  }

  compareGraph.addBtn.addEventListener('click', addMetric);
  compareGraph.range.addEventListener('input', function () {
    compareGraph.days = parseInt(this.value);
    compareGraph.daysLbl.textContent = compareGraph.days + 'd';
    refreshCompareGraph();
    updateHash();
  });
  compareGraph.daysLbl.textContent = parseInt(compareGraph.range.value) + 'd';

  /* compare player */
  compareGraph.compareTrigger.addEventListener('click', function () {
    if (!graphState.graphReady || !graphState.data) {
      setCompareStatus('Wait for activity data to finish loading.', true);
      return;
    }
    compareGraph.compareTrigger.style.display  = 'none';
    compareGraph.compareInputArea.style.display = '';
    compareGraph.compareInput.value = '';
    setCompareStatus('', false);
    compareGraph.compareInput.focus();
  });

  compareGraph.compareInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      const name = this.value.trim();
      if (!name) return;
      if (typeof window.esiTrySpaNavigateFromText === 'function' &&
          window.esiTrySpaNavigateFromText(name)) {
        cancelCompareInput();
        return;
      }
      if (!graphState.graphReady || !graphState.data) {
        setCompareStatus('Wait for activity data to finish loading.', true);
        return;
      }
      if (state.playerData && name.toLowerCase() === state.playerData.username.toLowerCase()) {
        setCompareStatus('Pick a different player to compare.', true);
        return;
      }
      loadComparePlayer(name);
    }
    if (e.key === 'Escape') cancelCompareInput();
  });

  compareGraph.compareInput.addEventListener('blur', function () {
    setTimeout(function () {
      if (!graphState.compareUsername && !graphState.compareLoading && compareGraph.compareInputArea.style.display !== 'none') {
        cancelCompareInput();
      }
    }, 200);
  });

  compareGraph.compareClearBtn.addEventListener('click', clearComparePlayer);

  function cancelCompareInput() {
    compareGraph.compareInputArea.style.display = 'none';
    compareGraph.compareTrigger.style.display   = '';
    setCompareStatus('', false);
  }

  function setCompareStatus(msg, isError) {
    if (isError) {
      if (msg && typeof window.showToast === 'function') {
        window.showToast('⚠ ' + msg, 'warn');
      }
      compareGraph.compareStatus.textContent = '';
      compareGraph.compareStatus.className = 'compare-status';
      return;
    }
    compareGraph.compareStatus.textContent = msg;
    compareGraph.compareStatus.className = 'compare-status' + (msg ? ' loading' : '');
  }

  async function loadComparePlayer(username) {
    if (!graphState.graphReady || !graphState.data) {
      setCompareStatus('Wait for activity data to finish loading.', true);
      return;
    }
    graphState.compareLoading = true;
    setCompareStatus('Loading\u2026', false);
    try {
      const comparePlayer = await apiFetch('/api/player/' + encodeURIComponent(username));
      graphState.compareInGuild  = isEsiGuildMember(comparePlayer);
      graphState.compareData = await fetchGraphData(username, graphState.compareInGuild);
      graphState.compareUsername = username;

      compareGraph.compareInputArea.style.display = 'none';
      compareGraph.compareTrigger.style.display   = 'none';
      compareGraph.comparePill.style.display      = '';
      compareGraph.comparePillName.textContent    = username;
      setCompareStatus('', false);

      const availableMetrics = getAvailableMetrics();
      const currentMetric = compareGraph.metrics[0];
      const nextMetric = availableMetrics.some(m => m.key === currentMetric)
        ? currentMetric
        : availableMetrics[0].key;
      compareGraph.metrics = [nextMetric];
      renderMetricRows();
      refreshCompareGraph();
    } catch (err) {
      setCompareStatus(friendlyPlayerLookupError(err.message, username), true);
    } finally {
      graphState.compareLoading = false;
    }
  }

  function clearComparePlayer() {
    graphState.compareData     = null;
    graphState.compareUsername = null;
    graphState.compareInGuild  = null;

    /* reset compare UI */
    compareGraph.comparePill.style.display      = 'none';
    compareGraph.compareInputArea.style.display = 'none';
    compareGraph.compareTrigger.style.display   = '';
    setCompareStatus('', false);

    renderMetricRows();
    refreshCompareGraph();
  }

  function pad60(arr) {
    return Array(Math.max(0, 60 - arr.length)).fill(0).concat(arr);
  }

  function cachePlayerMetricsPayload(username, resp) {
    if (!username || !resp) return;
    const key = username.toLowerCase();
    const metrics = resp.metrics || {};
    const cached = {
      username: resp.username || username,
      dates: Array.isArray(resp.playtimeDates) ? resp.playtimeDates : (Array.isArray(resp.dates) ? resp.dates : []),
      metricDates: Array.isArray(resp.metricDates) ? resp.metricDates : (Array.isArray(resp.dates) ? resp.dates : []),
      data: Array.isArray(metrics.playtime) ? metrics.playtime : [],
    };
    GRAPH_METRICS.forEach(m => {
      if (m.key === 'playtime') return;
      cached[m.key] = Array.isArray(metrics[m.key]) ? metrics[m.key] : [];
    });
    window.playtimeCache = window.playtimeCache || {};
    window.playtimeCache[key] = cached;
  }

  function cachePlayerMetricsDebugPayload(username, resp) {
    if (!resp || !resp.debug || !username) return;
    const key = username.toLowerCase();
    window.playtimeDebugCache = window.playtimeDebugCache || {};
    window.playtimeDebugCache.members = window.playtimeDebugCache.members || {};
    window.playtimeDebugCache.members[key] = {
      guildRaids: Array.isArray(resp.debug.guildRaids) ? resp.debug.guildRaids : [],
    };
    if (resp.debug.rules) window.playtimeDebugCache.rules = resp.debug.rules;
  }

  function maybeLogPlayerMetricsDebug(username) {
    if (!METRICS_DEBUG_ENABLED || !username) return;
    const key = username.toLowerCase();
    if (graphState.debugLogged[key]) return;
    graphState.debugLogged[key] = true;
  }

  var _bulkRefreshInFlight = null;
  var _bulkRefreshTs = 0;
  var BULK_REFRESH_COOLDOWN_MS = 30000;
  function refreshBulkActivityCache() {
    if (_bulkRefreshInFlight) return _bulkRefreshInFlight;
    if (Date.now() - _bulkRefreshTs < BULK_REFRESH_COOLDOWN_MS) return Promise.resolve(false);
    _bulkRefreshTs = Date.now();
    _bulkRefreshInFlight = fetch(API_BASE + '/api/guild/activity')
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (payload) {
        var members = payload && payload.members;
        if (!members || typeof members !== 'object' || !Object.keys(members).length) return false;
        window.playtimeCache = members;
        window.guildStatsCache = payload.guild || window.guildStatsCache || {};
        DataCache.writeCache('/api/guild/activity', payload);
        return true;
      })
      .catch(function () { return false; })
      .then(function (ok) {
        _bulkRefreshInFlight = null;
        return ok;
      });
    return _bulkRefreshInFlight;
  }

  function isAllZeroGraphData(data) {
    return Object.keys(data).every(function (k) {
      var arr = data[k];
      return !Array.isArray(arr) || !arr.some(function (v) { return Number(v) !== 0; });
    });
  }

  async function fetchGraphData(username, inGuildExpected) {
    const key = username.toLowerCase();
    if (graphState.graphCache[key]) {
      return graphState.graphCache[key];
    }

    // wait for the bulk prefetch to finish first
    if (window.playtimePrefetchReady) await window.playtimePrefetchReady;

    let cached = window.playtimeCache && window.playtimeCache[key];
    if (!cached && await refreshBulkActivityCache()) {
      cached = window.playtimeCache && window.playtimeCache[key];
    }

    let playtimeArr = [];
    let fallbackMetrics = {};

    if (cached) {
      playtimeArr = cached.data || [];
    } else {
      try {
        const res = await apiFetch(`/api/player/${encodeURIComponent(username)}/metrics-history`);
        fallbackMetrics = (res && res.metrics) || {};
        playtimeArr = Array.isArray(fallbackMetrics.playtime) ? fallbackMetrics.playtime : [];
      } catch (_) {
        try {
          const res = await apiFetch(`/api/player/${encodeURIComponent(username)}/playtime-history`);
          playtimeArr = res.data || [];
        } catch (_) {}
      }
    }

    const data = {};
    GRAPH_METRICS.forEach(m => {
      const fallback = fallbackMetrics[m.key];
      if (m.key === 'playtime') {
        data[m.key] = pad60(playtimeArr.length ? playtimeArr : (fallback || []));
      } else if (cached && Array.isArray(cached[m.key]) && cached[m.key].length) {
        data[m.key] = pad60(cached[m.key]);
      } else if (Array.isArray(fallback) && fallback.length) {
        data[m.key] = pad60(fallback);
      } else {
        data[m.key] = Array(60).fill(0);
      }
    });

    // an empty graph is usually data that was not ready yet, so do not memoise it
    if (!isAllZeroGraphData(data)) {
      graphState.graphCache[key] = data;
    }
    return data;
  }

  function setGraphLoading(loading) {
    const canvas   = compareGraph.canvas;
    const wrap     = canvas ? canvas.parentElement : null;
    if (!wrap) return;
    let loader = wrap.querySelector('.graph-loader');
    if (loading) {
      canvas.style.opacity = '0.3';
      if (!loader) {
        loader = document.createElement('div');
        loader.className = 'graph-loader';
        loader.textContent = 'Loading…';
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

  async function initGraph() {
    const graphFocus = consumePendingGraphFocus();
    const requestedMetrics = consumePendingGraphMetrics();
    compareGraph.days = parseInt(compareGraph.range.value);
    compareGraph.daysLbl.textContent = compareGraph.days + 'd';
    const username = state.playerData && state.playerData.username;
    graphState.graphReady = false;
    graphState.data = null;

    // hide controls while loading
    compareGraph.addBtn.style.display = 'none';
    compareGraph.rowsWrap.innerHTML   = '';

    compareGraph.metrics = [_initMetric];
    compareGraph.selectedDayOffset = null;
    clearComparePlayer();
    setPlayerCompareEnabled(false, 'Loading activity data…');

    setGraphLoading(true);
    try {
      graphState.data = await fetchGraphData(username || '', state.playerInGuild);
      applyPendingGraphFocus(
        graphFocus,
        graphState.data && graphState.playtime ? graphState.data.playtime.length : 60,
        username || ''
      );
      if (requestedMetrics && requestedMetrics.length) {
        const available = getAvailableMetrics();
        const valid = requestedMetrics.filter(k => available.some(m => m.key === k));
        if (valid.length) compareGraph.metrics = valid;
      }
      renderMetricRows();
      refreshCompareGraph();
      graphState.graphReady = true;
      setPlayerCompareEnabled(true);
    } finally {
      setGraphLoading(false);
      if (!graphState.graphReady) {
        setPlayerCompareEnabled(false, 'Activity data unavailable.');
      }
    }
  }

  /* Run graph initialization independently - not tied to API call */
  function initGraphIndependent(username, isRefetch) {
    var graphFocus = consumePendingGraphFocus();
    var requestedMetrics = consumePendingGraphMetrics();

    if (!isRefetch) {
      graphState.graphReady = false;
      graphState.data = null;
      compareGraph.metrics = [_initMetric];
      compareGraph.selectedDayOffset = null;
      compareGraph.addBtn.style.display = 'none';
      compareGraph.rowsWrap.innerHTML = '';
      clearComparePlayer();
      setPlayerCompareEnabled(false, 'Loading activity data\u2026');
      setGraphLoading(true);
    }

    return fetchGraphData(username, true).then(function (data) {
      graphState.data = data;
      graphState.dataUsername = username;
      graphState.dataUuid = (state.playerData && state.playerData.username &&
        state.playerData.username.toLowerCase() === username.toLowerCase())
        ? (state.playerData.uuid || '')
        : '';
      compareGraph.days = parseInt(compareGraph.range.value);
      compareGraph.daysLbl.textContent = compareGraph.days + 'd';
      var _allMetricKeys = GRAPH_METRICS.map(function (m) { return m.key; });
      if (!isRefetch) {
        applyPendingGraphFocus(
          graphFocus,
          data && data.playtime ? data.playtime.length : 60,
          username
        );
        if (requestedMetrics && requestedMetrics.length) {
          var valid = requestedMetrics.filter(function (k) { return _allMetricKeys.indexOf(k) !== -1; });
          if (valid.length) compareGraph.metrics = valid.slice(0, MAX_METRICS);
        }
        renderMetricRows();
      } else {
        var hasNewFocus = !! graphFocus;
        var hasNewMetrics = !! (requestedMetrics && requestedMetrics.length);
        if (hasNewFocus) {
          applyPendingGraphFocus(
            graphFocus,
            data && data.playtime ? data.playtime.length : 60,
            username
          )
        }
        if (hasNewMetrics) {
          var valid = requestedMetrics.filter(function (k) { return _allMetricKeys.indexOf(k) !== -1; });
          if (valid.length) compareGraph.metrics = valid.slice(0, MAX_METRICS);
        }
        if (hasNewFocus || hasNewMetrics) renderMetricRows();
      }
      refreshCompareGraph();
      graphState.graphReady = true;
      setPlayerCompareEnabled(true);
      return true;
    }).catch(function () {
      if (!isRefetch) {
        setPlayerCompareEnabled(false, 'Activity data unavailable.');
      }
      return false;
    }).finally(function () {
      if (!isRefetch) {
        setGraphLoading(false);
      }
    });
  }

  function seededRand(s) { var x = Math.sin(s * 9301 + 49297) * 49297; return x - Math.floor(x); }
  function expandData(daily, mult) {
    if (mult <= 1 || daily.length < 2) return daily;
    var out = [];
    for (var i = 0; i < daily.length - 1; i++) {
      var a = daily[i], b = daily[i + 1], diff = Math.abs(b - a) || 1;
      for (var j = 0; j < mult; j++) {
        out.push(Math.max(0, a + (b - a) * (j / mult) + (seededRand(i * mult + j + a) - 0.5) * diff * 0.3));
      }
    }
    out.push(daily[daily.length - 1]);
    return out;
  }

  function refreshCompareGraph() {
    if (!graphState.data) return;
    const hasCompare = !!(graphState.compareData && graphState.compareUsername);
    const mainName = graphState.dataUsername
      || (state.playerData && state.playerData.username)
      || 'Player';
    const mainCtx = playerMaskContextFromIdentity(mainName, graphState.dataUuid || '');
    const rawSeries  = [];

    compareGraph.metrics.forEach((key, i) => {
      let mainArr;
      mainArr = graphState.data[key].slice(60 - compareGraph.days);
      mainArr = maskedPlayerSeries(key, mainArr, mainCtx);

      rawSeries.push({
        key,
        data:   mainArr,
        color:  GraphShared.getSeriesColors()[i],
        player: mainName,
        dashed: false,
      });

      if (hasCompare) {
        let cmpArr;
        cmpArr = graphState.compareData[key].slice(60 - compareGraph.days);
        cmpArr = maskedPlayerSeries(key, cmpArr, playerMaskContextFromIdentity(graphState.compareUsername, ''));

        rawSeries.push({
          key,
          data:   cmpArr,
        color:  GraphShared.getSeriesColors()[i],
        player: graphState.compareUsername,
        dashed: true,
        });
      }
    });
    const maxLen = Math.max(0, ...rawSeries.map(s => (s.data && s.data.length) || 0));
    const selectedEndIndex = resolveGraphSelectedIndex(compareGraph.selectedDayOffset, maxLen);

    const drawSeries = rawSeries.map(s => ({ ...s, data: expandData(s.data, 1) }));
    drawCompareGraph(compareGraph.canvas, drawSeries);
    updateCompareLegend(rawSeries, hasCompare, mainName);
    updateCompareSummaries(rawSeries, hasCompare, mainName, selectedEndIndex);
  }

  function drawCompareGraph(canvas, seriesList) {
    compareGraph.hoverModel = GraphShared.drawGraphCanvas(canvas, seriesList, {
      height: 220,
      xLabelMinGap: 28,
      selectedDayOffset: compareGraph.selectedDayOffset,
      formatYAxisLabel: function (val) {
        return String(Math.round(val * 10) / 10).replace('.', ',');
      },
    });
  }

  function updateCompareLegend(seriesList, hasCompare, mainName) {
    const wrap = compareGraph.legendWrap;
    wrap.innerHTML = '';

    /* Deduplicate by metric key - show one legend entry per metric */
    const seenKeys = new Set();
    seriesList.forEach(s => {
      if (seenKeys.has(s.key)) return;
      seenKeys.add(s.key);
      const m    = GRAPH_METRICS.find(x => x.key === s.key);
      const item = document.createElement('span');
      item.className = 'graph-legend-item';
      item.innerHTML = `<span class="legend-line" style="background:${s.color.line}"></span> ${m ? m.label : s.key}`;
      wrap.appendChild(item);
    });

    /* If comparing, add player key indicators */
    if (hasCompare) {
      const sep = document.createElement('span');
      sep.className = 'graph-legend-player-pair graph-legend-player-pair--right';
      sep.innerHTML = `
        <span class="graph-legend-item"><span class="legend-line legend-line-player-solid"></span><span class="legend-player-tag">${mainName}</span></span>
        <span class="graph-legend-item"><span class="legend-line dashed legend-line-player-dashed"></span><span class="legend-player-tag compare">${graphState.compareUsername}</span></span>`;
      wrap.appendChild(sep);
    }
  }

  function updateCompareSummaries(seriesList, hasCompare, mainName, selectedEndIndex) {
    const wrap = compareGraph.summaryWrap;
    wrap.innerHTML = '';

    if (!hasCompare) {
      /* Single-player mode - original layout grouped by metric */
      seriesList.forEach(s => {
        appendSummarySection(wrap, s, true, selectedEndIndex);
      });
    } else {
      /* Two-player mode - group by player */
      const players = [
        { name: mainName,                    dashed: false },
        { name: graphState.compareUsername,   dashed: true  },
      ];
      players.forEach(p => {
        const header = document.createElement('div');
        header.className = 'graph-summary-player-header';
        const lineClass = p.dashed ? 'player-line-sample dashed' : 'player-line-sample player-line-sample-solid';
        header.innerHTML = `<span class="${lineClass}"></span>${p.name}`;
        wrap.appendChild(header);
        seriesList.filter(s => !!s.dashed === p.dashed).forEach(s => {
          appendSummarySection(wrap, s, false, selectedEndIndex);
        });
      });
    }
  }

  function appendSummarySection(wrap, s, showLabel, selectedEndIndex) {
    const data = s.data;
    if (!data || data.length === 0) return;
    const m   = GRAPH_METRICS.find(x => x.key === s.key);
    const dec = m ? m.decimals : 1;
    const f   = v => dec === 0 ? Math.round(v).toLocaleString() : v.toFixed(dec).replace('.', ',');
    const stats = GraphShared.computeSummaryStats(data, selectedEndIndex, { stripLeadingZeroes: true });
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
        <div class="graph-stat-item"><span class="graph-stat-val positive">+${f(sum)}</span><span class="graph-stat-lbl">Total \u0394</span></div>
      </div>`;
    wrap.appendChild(section);
  }

  window.addEventListener('resize', function () {
    schedulePlayerDecorationsRender();
    if (graphState.data) refreshCompareGraph();
    schedulePlayerViewLabelCompaction();
  });
  window.addEventListener('themechange', () => { if (graphState.data) { renderMetricRows(); refreshCompareGraph(); } });
  window.addEventListener('frontend-metric-mask-updated', function () {
    if (state.playerData) {
      renderPlayer(state.playerData, state.guildData);
      if (graphState.data) refreshCompareGraph();
    }
  });

  /* download visible views as JSON */
  function isPlayerTabVisible(id) {
    const btn = document.getElementById(id);
    if (!btn) return false;
    return btn.style.display !== 'none' && window.getComputedStyle(btn).display !== 'none';
  }

  async function downloadPlayerViews() {
    if (!window.DownloadViews) {
      if (typeof window.showToast === 'function') window.showToast('\u26a0 Download helper is not ready yet.', 'warn');
      return;
    }
    if (!state.playerData) {
      if (typeof window.showToast === 'function') window.showToast('\u26a0 No player data loaded.', 'warn');
      return;
    }

    const username = state.playerData.username || 'player';
    const files = [];

    if (isPlayerTabVisible('viewGlobal')) {
      const p = state.playerData;
      const maskCtx = playerMaskContextFromPlayer(p);
      const g = p.globalData || {};

      const aspectsData = window.aspectsData || { total_aspects: 0, members: {} };
      const playerUuid = p.uuid || '';
      const playerName = (p.username || '').toLowerCase();
      const playerEntry = Object.entries(aspectsData.members || {}).find(function (_ref) {
        var uid = _ref[0];
        var m = _ref[1];
        return uid.toLowerCase() === playerUuid.toLowerCase() || (m && m.name && m.name.toLowerCase() === playerName);
      });
      const owedAspects = playerEntry ? (playerEntry[1].owed || 0) : 0;

      let esiPoints = 0;
      try {
        const ptsRes = await fetch('/api/player/' + encodeURIComponent(p.username) + '/points');
        const ptsData = ptsRes.ok ? await ptsRes.json() : { available: false };
        const maskApi = getMetricMaskApi();
        const maskedPts = (maskApi && typeof maskApi.applyPlayerPointsDataForDisplay === 'function')
          ? maskApi.applyPlayerPointsDataForDisplay(ptsData, playerMaskContextFromIdentity(p.username, ptsData && ptsData.uuid))
          : ptsData;
        if (maskedPts && maskedPts.available) {
          esiPoints = maskedPts.current_cycle && maskedPts.current_cycle.points != null ? maskedPts.current_cycle.points : 0;
        }
      } catch (_ptsErr) {
        esiPoints = 0;
      }

      const maskedDungeons = isPlayerMetricMasked('dungeons', maskCtx) ? null : g.dungeons;
      const dungeonList = maskedDungeons && maskedDungeons.list ? maskedDungeons.list : null;

      let maskedRaids = g.raids;
      let maskedGuildRaids = g.guildRaids;
      if (isPlayerMetricMasked('raids', maskCtx)) {
        maskedRaids = null;
        maskedGuildRaids = null;
      } else if (isPlayerMetricMasked('guildRaids', maskCtx)) {
        maskedGuildRaids = { total: 0, list: {} };
      }
      const combinedRaids = combineRaidData(maskedRaids, maskedGuildRaids);
      const raidList = combinedRaids && combinedRaids.list ? Object.entries(combinedRaids.list).map(function (_ref) {
        var name = _ref[0];
        var entry = _ref[1];
        return { name: name, total: entry.total || 0, guild: entry.guild || 0 };
      }) : null;

      files.push({
        name: 'global.json',
        content: window.DownloadViews.stringify({
          profile: {
            username: p.username,
            uuid: p.uuid,
            online: p.online,
            server: p.server || null,
            firstJoin: p.firstJoin || null,
            lastJoin: p.lastJoin || null,
            supportRank: (p.supportRank || 'player').toUpperCase(),
            guild: p.guild || null,
          },
          stats: {
            playtime: fmtHours(maskPlayerMetricValue('playtime', p.playtime, maskCtx)),
            wars: fmt(maskPlayerMetricValue('wars', g.wars, maskCtx)),
            mobsKilled: fmt(maskPlayerMetricValue('mobsKilled', g.mobsKilled, maskCtx)),
            chestsFound: fmt(maskPlayerMetricValue('chestsFound', g.chestsFound, maskCtx)),
            questsDone: fmt(maskPlayerMetricValue('questsDone', g.completedQuests, maskCtx)),
            totalLevel: fmt(maskPlayerMetricValue('totalLevel', g.totalLevel, maskCtx)),
            contentDone: fmt(maskPlayerMetricValue('contentDone', g.contentCompletion, maskCtx)),
            dungeons: fmt(maskPlayerMetricValue('dungeons', g.dungeons ? g.dungeons.total : null, maskCtx)),
            raids: fmt(maskPlayerMetricValue('raids', g.raids ? g.raids.total : null, maskCtx)),
            guildRaids: fmt(maskPlayerMetricValue('guildRaids', g.guildRaids ? g.guildRaids.total : null, maskCtx)),
            worldEvents: fmt(maskPlayerMetricValue('worldEvents', g.worldEvents, maskCtx)),
            caves: fmt(maskPlayerMetricValue('caves', g.caves, maskCtx)),
            owedAspects: owedAspects,
            esiPoints: esiPoints,
          },
          dungeons: dungeonList,
          raids: raidList,
          generated_at: new Date().toISOString(),
        }),
      });
    }

    if (isPlayerTabVisible('viewCharacter')) {
      const sel = document.getElementById('charSelect');
      const chars = state.playerData.characters || {};
      const selectedUuid = sel ? sel.value : Object.keys(chars)[0];
      const selectedChar = selectedUuid ? chars[selectedUuid] : null;
      if (selectedChar) {
        const maskCtx = playerMaskContextFromPlayer(state.playerData || {});
        const type = selectedChar.type || 'Unknown';
        const reskin = selectedChar.reskin || null;
        const gm = selectedChar.gamemode && selectedChar.gamemode.length ? selectedChar.gamemode : null;
        const nick = selectedChar.nickname || null;
        const profs = selectedChar.professions || {};
        const professions = Object.entries(profs).map(function (_ref) {
          var name = _ref[0], data = _ref[1];
          return { name: name, level: data.level || 1, xpPercent: data.xpPercent || 0 };
        });
        const dungData = selectedChar.dungeons || {};
        const raidData = selectedChar.raids || {};
        const questCount = selectedChar.quests ? selectedChar.quests.length : 0;
        const worldEventsVal = maskPlayerMetricValue('worldEvents', selectedChar.worldEvents, maskCtx);
        files.push({
          name: 'character.json',
          content: window.DownloadViews.stringify({
            selectedCharacterUuid: selectedUuid || null,
            summary: {
              class: type + (reskin ? ' / ' + reskin : ''),
              nickname: nick,
              gamemode: gm,
            },
            stats: {
              level: selectedChar.level || '?',
              totalLevel: fmt(maskPlayerMetricValue('totalLevel', selectedChar.totalLevel, maskCtx)),
              playtime: fmtHours(maskPlayerMetricValue('playtime', selectedChar.playtime, maskCtx)),
              wars: fmt(maskPlayerMetricValue('wars', selectedChar.wars, maskCtx)),
              logins: fmt(selectedChar.logins),
              deaths: fmt(selectedChar.deaths),
              contentCompletion: fmt(maskPlayerMetricValue('contentDone', selectedChar.contentCompletion, maskCtx)),
              mobsKilled: fmt(maskPlayerMetricValue('mobsKilled', selectedChar.mobsKilled, maskCtx)),
              chestsFound: fmt(maskPlayerMetricValue('chestsFound', selectedChar.chestsFound, maskCtx)),
              caves: fmt(maskPlayerMetricValue('caves', selectedChar.caves, maskCtx)),
              pvpKills: fmt(selectedChar.pvp ? selectedChar.pvp.kills : null),
              pvpDeaths: fmt(selectedChar.pvp ? selectedChar.pvp.deaths : null),
              quests: questCount,
              discoveries: fmt(selectedChar.discoveries),
              worldEvents: fmt(worldEventsVal),
            },
            professions: professions,
            dungeons: dungData.list || null,
            raids: raidData.list || null,
            generated_at: new Date().toISOString(),
          }),
        });
      } else {
        files.push({
          name: 'character.json',
          content: window.DownloadViews.stringify({ selectedCharacterUuid: selectedUuid || null, character: null, generated_at: new Date().toISOString() }),
        });
      }
    }

    if (isPlayerTabVisible('viewRankHistory') && state.rankHistory) {
      files.push({
        name: 'rankHistory.json',
        content: window.DownloadViews.stringify({
          data: state.rankHistory,
          generated_at: new Date().toISOString(),
        }),
      });
    }

    if (isPlayerTabVisible('viewSnipes') && state.playerSnipes) {
      const s = state.playerSnipes;
      files.push({
        name: 'snipes.json',
        content: window.DownloadViews.stringify({
          username: s.username || username,
          stats: s.stats || {},
          snipes: s.snipes || [],
          generated_at: new Date().toISOString(),
        }),
      });
    }

    if (!files.length) {
      if (typeof window.showToast === 'function') window.showToast('\u26a0 No visible views to download.', 'warn');
      return;
    }

    window.DownloadViews.downloadZip(username + '_player_views.zip', files);
  }

  /* Path routing */
  // Map a data-panel identifier to its URL path.
  function panelToPath(panel) {
    if (panel === 'events-manage')  return '/events/manage';
    if (panel === 'quests-admin')   return '/quests/manage';
    if (panel === 'shop-admin')     return '/shop/admin';
    if (panel === 'creator-studio') return '/shop/studio';
    if (panel === 'guild-info')     return '/guild/info';
    if (panel === 'guild-health')   return '/guild/health';
    return '/' + panel;
  }

  // Map a URL pathname back to a data-panel id (and optional sub-segment).
  function pathToPanel(parts) {
    var panel = parts[0] || 'player';
    if (panel === 'events' && parts[1] === 'manage') return 'events-manage';
    if (panel === 'quests' && parts[1] === 'manage') return 'quests-admin';
    if (panel === 'shop'   && parts[1] === 'admin')  return 'shop-admin';
    if (panel === 'shop'   && parts[1] === 'studio') return 'creator-studio';
    if (panel === 'guild'  && parts[1] === 'info')   return 'guild-info';
    if (panel === 'guild'  && parts[1] === 'health') return 'guild-health';
    return panel;
  }

  function buildPlayerQueryString() {
    var params = new URLSearchParams();
    var proof = new URLSearchParams(window.location.search).get('quest_proof');
    if (proof && document.getElementById('playerQuestProof') &&
        window.location.pathname === '/player/' + encodeURIComponent(playerInput.value.trim())) {
      params.set('quest_proof', proof);
    }
    var view = state.currentView || 'global';
    if (view && view !== 'global') params.set('view', view);
    if (compareGraph && Array.isArray(compareGraph.metrics) && compareGraph.metrics.length) {
      var metrics = compareGraph.metrics.slice();
      // Only encode when it's not just the saved default single metric
      var isDefault = metrics.length === 1 && metrics[0] === _initMetric;
      if (!isDefault) params.set('metrics', metrics.join(','));
    }
    if (compareGraph && compareGraph.days && compareGraph.days !== _defaultRange) {
      params.set('range', String(compareGraph.days));
    }
    return params.toString();
  }

  function updateHash() {
    const activeNav = document.querySelector('.nav-item.active');
    const panel     = activeNav ? activeNav.dataset.panel : 'player';
    let path        = panelToPath(panel);
    if (panel === 'player' && playerInput.value.trim()) {
      path += '/' + encodeURIComponent(playerInput.value.trim());
    }

    var qs = '';
    if (panel === 'player') {
      qs = buildPlayerQueryString();
    } else if (panel === 'guild' && typeof window.buildGuildQueryString === 'function') {
      qs = window.buildGuildQueryString();
    }

    var fullUrl = path + (qs ? '?' + qs : '');
    var currentSearch = (window.location.search || '').replace(/^\?/, '');
    if (window.location.pathname !== path) {
      history.pushState(null, '', fullUrl);
    } else if (currentSearch !== qs) {
      // Same path, just state changes
      history.replaceState(null, '', fullUrl);
    }
  }

  function parsePlayerQueryParams(search) {
    var sp = new URLSearchParams(search || '');
    var rawView = (sp.get('view') || '').trim();
    var view = PLAYER_VIEWS.indexOf(rawView) !== -1 ? rawView : null;

    var metrics = null;
    var rawMetrics = sp.get('metrics');
    if (rawMetrics) {
      var validKeys = GRAPH_METRICS.map(function (m) { return m.key; });
      var requested = rawMetrics.split(',').map(function (s) { return s.trim(); }).filter(Boolean);
      var seen = {};
      var unique = [];
      requested.forEach(function (k) {
        if (validKeys.indexOf(k) === -1 || seen[k]) return;
        seen[k] = true;
        unique.push(k);
      });
      if (unique.length) metrics = unique.slice(0, MAX_METRICS);
    }

    var range = null;
    var rawRange = parseInt(sp.get('range'), 10);
    if (Number.isFinite(rawRange)) {
      var min = parseInt(compareGraph.range.min, 10) || 2;
      var max = parseInt(compareGraph.range.max, 10) || 60;
      range = Math.max(min, Math.min(max, rawRange));
    }

    return { view: view, metrics: metrics, range: range, questProof: sp.get('quest_proof') };
  }

  function applyPlayerStateFromQuery(parsed) {
    if (!parsed) return;
    if (parsed.range != null) {
      compareGraph.days = parsed.range;
      compareGraph.range.value = String(parsed.range);
      compareGraph.daysLbl.textContent = parsed.range + 'd';
    }
    if (parsed.view) {
      switchView(parsed.view);
    }
  }

  var _deepLinkReported = false;
  function reportDeepLink(panel) {
    if (_deepLinkReported) return;
    _deepLinkReported = true;
    try {
      if (!window.ESITrack) return;
      var path = window.location.pathname || '/';
      if (!path || path === '/') return;
      window.ESITrack.event('deep_link', {
        target: path.slice(0, 120),
        ok: !!document.getElementById('panel-' + panel),
      });
    } catch (e) { /* analytics must never break routing */ }
  }

  function navigateFromPath() {
    var pathname = window.location.pathname;
    // strip leading slash and split
    var stripped = pathname.replace(/^\//, '');
    var parts    = stripped.split('/');
    var panel    = pathToPanel(parts);
    var username = (panel === 'player' && parts[1]) ? decodeURIComponent(parts[1]) : null;
    var parsed   = panel === 'player' ? parsePlayerQueryParams(window.location.search) : null;
    if (panel === 'player' && username) {
      var currentPlayer = state.playerData ? state.playerData.username : '';
      playerInput.value = username;
      // look up if it's a different player than what's already loaded
      if (username.toLowerCase() !== currentPlayer.toLowerCase()) {
        lookupPlayer(username, parsed && parsed.metrics ? { graphMetrics: parsed.metrics } : null);
      } else if (parsed && parsed.metrics && parsed.metrics.length && graphState.graphReady) {
        // Same player already loaded so just swap the metric set immediately
        var available = getAvailableMetrics();
        var valid = parsed.metrics.filter(function (k) {
          return available.some(function (m) { return m.key === k; });
        });
        if (valid.length) {
          compareGraph.metrics = valid;
          renderMetricRows();
          refreshCompareGraph();
        }
      }
      // Apply view/range immediately
      if (parsed) applyPlayerStateFromQuery(parsed);
      loadQuestProof(username, parsed && parsed.questProof);
    } else if (panel === 'player') {
      playerInput.value = '';
      clearQuestProof();
    } else {
      clearQuestProof();
    }
    if (window.switchToPanel) window.switchToPanel(panel);
    reportDeepLink(panel);
  }

  window.addEventListener('popstate', navigateFromPath);

  /* Auto-lookup when panel becomes active with no data loaded, or redraw graph */
  var playerPanel = document.getElementById('panel-player');
  new MutationObserver(function () {
    if (playerPanel.classList.contains('active')) {
      schedulePlayerViewLabelCompaction();
      if (!state.playerData) {
        if (searchBtn.disabled) return;
        var username = playerInput.value.trim();
        if (username) lookupPlayer(username);
      } else if (graphState.data) {
        // Graph may have loaded while panel was hidden (canvas width was 0) - redraw
        refreshCompareGraph();
      }
    }
  }).observe(playerPanel, { attributes: true, attributeFilter: ['class'] });

  /* Init */
  window.lookupPlayer = lookupPlayer;
  window.updateHash   = updateHash;
  navigateFromPath();

  // init share buttons for all graph panels
  if (window.GraphShared && window.GraphShared.initShareButtons) {
    window.GraphShared.initShareButtons();
  }

})();
