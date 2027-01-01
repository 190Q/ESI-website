(function () {
  'use strict';

  var panel = document.getElementById('panel-quests');
  if (!panel) return;

  var board = null;
  var activeFilter = 'all';
  var search = '';
  var selectedTag = '';
  var selectedStatus = '';
  var loaded = false;
  var loading = false;
  var loadingUser = null;
  var dataUser = null;
  var refreshQueued = false;
  var cycleTimer = null;
  var countdownTimer = null;

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function request(url, options) {
    return fetch(url, Object.assign({ credentials: 'same-origin' }, options || {}))
      .then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (data) {
          return { ok: response.ok, status: response.status, data: data };
        });
      });
  }

  function post(url, data) {
    return request(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data || {}),
    });
  }

  function showToast(message, type) {
    if (window.showToast) window.showToast(message, type || 'info');
  }

  function formatDate(value) {
    return new Date(value).toLocaleString('en-GB', {
      timeZone: 'UTC', day: 'numeric', month: 'short', year: 'numeric',
      hour: '2-digit', minute: '2-digit',
    }) + ' UTC';
  }

  function renderAccessMessage(message) {
    panel.innerHTML =
      '<div class="quest-access">' +
        '<h1 class="panel-title">Quest Board</h1>' +
        '<p>' + esc(message) + '</p>' +
      '</div>';
  }

  function buildShell() {
    if (panel.querySelector('#questBoardContent')) return;
    panel.innerHTML =
      '<div class="shop-balance-wrap"><div id="questSummary" class="shop-balance-bar"></div></div>' +
      '<div id="questAlert"></div><div class="shop-main-layout">' +
        '<div id="questFilters" class="shop-filters"></div><div id="questBoardContent" class="shop-content">' +
        '<div class="shop-loading"><span class="loading-spinner"></span> Loading quests\u2026</div></div></div>' +
      '<div class="quest-modal-backdrop" id="questClaimBackdrop" aria-hidden="true"></div>';
  }

  function filterQuest(quest) {
    var matchesSearch = [quest.title, quest.description].concat(quest.tags || []).some(function (value) {
      return String(value || '').toLowerCase().indexOf(search.toLowerCase().trim()) !== -1;
    });
    var status = statusLabel(quest).kind;
    return matchesSearch && (activeFilter === 'all' || quest.cadence === activeFilter) &&
      (!selectedTag || (quest.tags || []).indexOf(selectedTag) !== -1) &&
      (!selectedStatus || status === selectedStatus);
  }

  function statusLabel(quest) {
    if (quest.active_claim) {
      return { text: String(quest.active_claim.status || 'pending').replace(/_/g, ' '), kind: 'pending' };
    }
    if (quest.completed) return { text: 'Complete', kind: 'complete' };
    if (!quest.is_open) return { text: quest.status === 'active' ? 'Closed' : quest.status, kind: 'closed' };
    if (quest.verification === 'tracked' && quest.progress && quest.progress.complete) {
      return { text: 'Ready to claim', kind: 'ready' };
    }
    return { text: quest.verification === 'tracked' ? 'In progress' : 'Open', kind: 'open' };
  }

  function renderProgress(quest) {
    if (quest.verification !== 'tracked') return '';
    var progress = quest.progress;
    if (!progress) {
      return board.linked ? '<div class="quest-blocked">Tracking data is not available yet.</div>' : '';
    }
    var ratio = Math.max(0, Math.min(1, Number(progress.ratio || 0))) * 100;
    var current = Number(progress.current || 0).toLocaleString('en-GB');
    var target = Number(progress.target || 0).toLocaleString('en-GB');
    var state = progress.available ? '' : ' quest-progress--unavailable';
    return '<div class="quest-progress' + state + '">' +
      '<div class="quest-progress-head"><span>' + esc(quest.metric_label || 'Progress') + '</span>' +
      '<strong>' + current + ' / ' + target + '</strong></div>' +
      '<div class="quest-progress-track"><span style="width:' + ratio.toFixed(1) + '%"></span></div>' +
      (!progress.available ? '<small>Tracking data is not available yet.</small>' : '') +
      (progress.tracking_since ? '<small>Tracking began ' + esc(formatDate(progress.tracking_since)) +
        '; earlier progress is unavailable.</small>' : '') +
      (progress.tracking_until ? '<small>Showing tracking data up to ' + esc(formatDate(progress.tracking_until)) +
        '.</small>' : '') +
    '</div>';
  }

  function renderQuest(quest) {
    var now = Date.now();
    var start = Date.parse(quest.starts_at || '');
    var end = Date.parse(quest.ends_at || '');
    var cycleEnd = Date.parse((board.cycle_ends_at || {})[quest.cadence] || '');
    var schedule = '';
    if (isFinite(start) && start > now) {
      schedule = 'Starts ' + formatDate(start);
    } else if (isFinite(end) && end > now && (quest.cadence === 'static' || !isFinite(cycleEnd) || end < cycleEnd)) {
      schedule = 'Ends ' + formatDate(end);
    }
    var action = '';
    if (quest.can_claim) {
      action = '<button class="quest-btn quest-btn--primary" data-quest-claim="' + esc(quest.id) + '">Claim reward</button>';
    } else if (quest.block_reason && quest.block_reason !== 'Progress incomplete.') {
      action = '<span class="quest-blocked">' + esc(quest.block_reason) + '</span>';
    }
    var rewards = window.QuestArt.rewardParts(quest).map(function (part) {
      return '<span class="quest-art-reward--' + esc(part.colour) + '">' + esc(part.text) + '</span>';
    }).join(' &amp; ') || 'No rewards';
    return '<article class="quest-card">' +
      (quest.is_new ? '<span class="shop-card-ribbon shop-card-ribbon--stock">New</span>' : '') +
      '<button type="button" class="quest-art-button" data-quest-view="' + esc(quest.id) +
        '" aria-label="Read full details for ' + esc(quest.title) + '">' +
        '<img class="quest-card-image" src="/images/questboard.png" alt="">' +
        '<span class="quest-art-copy" aria-hidden="true">' +
          '<span class="quest-art-title">' + esc(quest.title) + '</span>' +
          '<span class="quest-art-label">Requirement:</span>' +
          '<span class="quest-art-requirement">' + esc(quest.description || 'Quest requirement') + '</span>' +
          '<span class="quest-art-label">Reward:</span>' +
          '<span class="quest-art-rewards">' + rewards + '</span>' +
        '</span>' +
        '<span class="quest-art-hint">Read full details</span></button>' +
      '<div class="quest-card-body">' +
        (schedule ? '<div class="quest-schedule">' + esc(schedule) + '</div>' : '') +
        renderProgress(quest) +
        '<div class="quest-card-action"><span class="quest-cadence">' + esc(quest.cadence) + '</span>' + action + '</div>' +
      '</div>' +
    '</article>';
  }

  function updateCountdowns() {
    panel.querySelectorAll('[data-quest-cycle-end]').forEach(function (value) {
      var end = Date.parse(value.getAttribute('data-quest-cycle-end'));
      if (!isFinite(end)) {
        value.textContent = 'Unavailable';
        return;
      }
      var diff = Math.max(0, end - Date.now());
      var days = Math.floor(diff / 86400000);
      var hours = Math.floor((diff % 86400000) / 3600000);
      var minutes = Math.floor((diff % 3600000) / 60000);
      value.textContent = days + 'd ' + hours + 'h ' + minutes + 'm';
    });
  }

  function renderCycle(cadence, end) {
    return '<div class="bal-cycle"><span class="bal-cycle-label">' + cadence + ' reset</span>' +
      '<span class="bal-cycle-value" data-quest-cycle-end="' + esc(end || '') + '"></span></div>';
  }

  function renderBoard() {
    if (!board) return;
    buildShell();
    var previousSearch = document.getElementById('questSearch');
    var searchFocused = previousSearch && document.activeElement === previousSearch;
    var selectionStart = searchFocused ? previousSearch.selectionStart : null;
    var selectionEnd = searchFocused ? previousSearch.selectionEnd : null;
    var previousFilters = document.getElementById('questFilterBar');
    var filtersOpen = previousFilters && previousFilters.classList.contains('shop-filter-bar--open');
    var tagSet = {};
    (board.quests || []).forEach(function (quest) {
      (quest.tags || []).forEach(function (tag) { tagSet[tag] = true; });
    });
    var quests = board.quests || [];
    document.getElementById('questSummary').innerHTML = (board.maintenance_settings || {}).show_summary === false
      ? '<div class="bal-block"><span class="bal-block-label">Quest board</span><span class="bal-block-value">Under maintenance</span></div>'
      :
      '<div class="bal-blocks"><div class="bal-block"><span class="bal-block-label">Quest points</span>' +
      '<span class="bal-block-value">' + Number(board.quest_points || 0).toLocaleString('en-GB') + '</span></div>' +
      '<div class="bal-block"><span class="bal-block-label">Badge</span><span class="bal-block-value">' +
      esc(board.badge || 'No Badge') + '</span></div><div class="bal-block"><span class="bal-block-label">Available quests</span>' +
      '<span class="bal-block-value">' + quests.filter(function (quest) { return quest.is_open; }).length + '</span></div></div>' +
      '<div class="quest-cycles">' + renderCycle('Weekly', (board.cycle_ends_at || {}).weekly) +
      renderCycle('Monthly', (board.cycle_ends_at || {}).monthly) + '</div>';
    updateCountdowns();
    document.getElementById('questAlert').innerHTML = board.read_only
      ? '<div class="quest-alert">Quest board is under maintenance. Claims are temporarily unavailable.</div>'
      : !board.linked ? '<div class="quest-alert">Link a Minecraft account before claiming quests.</div>' : '';
    document.getElementById('questFilters').innerHTML =
      '<div class="shop-filter-bar" id="questFilterBar"><div class="sf-search-row">' +
      '<button type="button" id="questFilterToggle" class="sf-filter-btn" aria-label="Toggle filters" aria-expanded="false">' +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 5h16l-6 7v6l-4 2v-8z"/></svg></button>' +
      '<input type="search" id="questSearch" class="sf-search" placeholder="Search quests\u2026" aria-label="Search quests" value="' + esc(search) + '"></div>' +
      '<div class="sf-section"><span class="sf-section-title">Type</span><div class="sf-chips">' +
      ['all', 'weekly', 'monthly', 'static'].map(function (filter) {
        return '<button type="button" class="shop-chip' + (activeFilter === filter ? ' active' : '') +
          '" data-quest-filter="' + filter + '">' + esc(filter) + '</button>';
      }).join('') + '</div></div>' +
      '<div class="sf-section"><label class="sf-section-title" for="questTag">Category</label><select id="questTag" class="sf-select">' +
      '<option value="">All</option>' + Object.keys(tagSet).sort().map(function (tag) {
        return '<option value="' + esc(tag) + '"' + (selectedTag === tag ? ' selected' : '') + '>' + esc(tag) + '</option>';
      }).join('') + '</select></div>' +
      '<div class="sf-section"><label class="sf-section-title" for="questStatus">Status</label><select id="questStatus" class="sf-select">' +
      [['', 'All'], ['open', 'Open'], ['ready', 'Ready to claim'], ['pending', 'Pending'], ['complete', 'Complete'], ['closed', 'Closed']].map(function (item) {
        return '<option value="' + item[0] + '"' + (selectedStatus === item[0] ? ' selected' : '') + '>' + item[1] + '</option>';
      }).join('') + '</select></div><button type="button" id="questReset" class="sf-reset-btn">Reset Filters</button></div>';
    var filterBar = document.getElementById('questFilterBar');
    var toggle = document.getElementById('questFilterToggle');
    if (filtersOpen) {
      filterBar.classList.add('shop-filter-bar--open');
      toggle.setAttribute('aria-expanded', 'true');
    }
    if (searchFocused) {
      var searchInput = document.getElementById('questSearch');
      searchInput.focus({ preventScroll: true });
      searchInput.setSelectionRange(selectionStart, selectionEnd);
    }
    toggle.addEventListener('click', function () {
      var open = filterBar.classList.toggle('shop-filter-bar--open');
      toggle.setAttribute('aria-expanded', String(open));
    });
    document.getElementById('questSearch').addEventListener('input', function () { search = this.value; renderCards(); });
    filterBar.querySelectorAll('[data-quest-filter]').forEach(function (button) {
      button.addEventListener('click', function () {
        activeFilter = button.getAttribute('data-quest-filter');
        filterBar.querySelectorAll('[data-quest-filter]').forEach(function (chip) { chip.classList.toggle('active', chip === button); });
        renderCards();
      });
    });
    document.getElementById('questTag').addEventListener('change', function () { selectedTag = this.value; renderCards(); });
    document.getElementById('questStatus').addEventListener('change', function () { selectedStatus = this.value; renderCards(); });
    document.getElementById('questReset').addEventListener('click', function () {
      activeFilter = 'all'; search = ''; selectedTag = ''; selectedStatus = ''; renderBoard();
    });
    renderCards();
  }

  function refreshAfter(delay) {
    if (cycleTimer) clearTimeout(cycleTimer);
    cycleTimer = setTimeout(function () {
      cycleTimer = null;
      if (panel.classList.contains('active')) loadBoard(true);
      else loaded = false;
    }, delay);
  }

  function scheduleCycleRefresh() {
    if (cycleTimer) { clearTimeout(cycleTimer); cycleTimer = null; }
    if (countdownTimer) clearInterval(countdownTimer);
    countdownTimer = setInterval(updateCountdowns, 60000);
    var now = Date.now();
    var cycles = board.cycle_ends_at || {};
    var dates = [cycles.weekly, cycles.monthly];
    (board.quests || []).forEach(function (quest) { dates.push(quest.starts_at, quest.ends_at); });
    var upcoming = dates.map(function (date) { return Date.parse(date || ''); })
      .filter(function (date) { return isFinite(date) && date > now; });
    var delay = upcoming.length ? Math.max(1000, Math.min.apply(null, upcoming) - now + 1000) : 300000;
    delay = Math.min(300000, delay);
    refreshAfter(delay);
  }

  function renderCards() {
    if (!board) return;
    var quests = (board.quests || []).filter(filterQuest).sort(function (a, b) {
      return Number(!!b.is_new) - Number(!!a.is_new);
    });
    var content = document.getElementById('questBoardContent');
    if (!content) return;
    content.innerHTML = '<div class="quest-grid">' +
      (quests.length ? quests.map(renderQuest).join('') : '<div class="shop-empty">No quests match these filters.</div>') + '</div>';
    content.querySelectorAll('[data-quest-view]').forEach(function (button) {
      button.addEventListener('click', function () {
        var quest = (board.quests || []).find(function (entry) { return entry.id === button.getAttribute('data-quest-view'); });
        if (quest) openArtwork(quest);
      });
    });
    content.querySelectorAll('[data-quest-claim]').forEach(function (button) {
      button.addEventListener('click', function () {
        var id = button.getAttribute('data-quest-claim');
        var quest = (board.quests || []).find(function (entry) { return entry.id === id; });
        if (quest) openClaimModal(quest);
      });
    });
  }

  function closeClaimModal() {
    var backdrop = document.getElementById('questClaimBackdrop');
    if (backdrop) {
      backdrop.classList.remove('open');
      backdrop.setAttribute('aria-hidden', 'true');
      backdrop.innerHTML = '';
    }
  }

  function refreshOpenArtwork(previousBoard) {
    var backdrop = document.getElementById('questClaimBackdrop');
    var modal = backdrop && backdrop.querySelector('.quest-art-modal');
    if (!modal) return;
    var id = modal.getAttribute('data-quest-id');
    var current = (board.quests || []).find(function (quest) { return quest.id === id; });
    var previous = (previousBoard && previousBoard.quests || []).find(function (quest) { return quest.id === id; });
    if (!current) { closeClaimModal(); return; }
    if (JSON.stringify(current) === JSON.stringify(previous) &&
        JSON.stringify(board.claims) === JSON.stringify(previousBoard && previousBoard.claims)) return;
    var preview = modal.querySelector('.quest-art-preview');
    var previewOpen = preview && preview.open;
    var summaryFocused = preview && document.activeElement === preview.querySelector('summary');
    var focusedId = modal.contains(document.activeElement) && document.activeElement.id;
    var scrollTop = modal.scrollTop;
    openArtwork(current);
    modal = backdrop.querySelector('.quest-art-modal');
    preview = modal.querySelector('.quest-art-preview');
    if (previewOpen) preview.open = true;
    var focusTarget = summaryFocused ? preview.querySelector('summary') :
      focusedId ? modal.querySelector('#' + focusedId) : null;
    if (focusTarget) focusTarget.focus({ preventScroll: true });
    modal.scrollTop = scrollTop;
  }

  function openArtwork(quest) {
    var backdrop = document.getElementById('questClaimBackdrop');
    if (!backdrop) return;
    var status = statusLabel(quest);
    var start = Date.parse(quest.starts_at || '');
    var end = Date.parse(quest.ends_at || '');
    var submitted = Date.parse((quest.active_claim || {}).created_at || '');
    var latestClaim = (board.claims || []).find(function (claim) { return claim.quest_id === quest.id; });
    var alternate = window.QuestArt.rewardText(quest, 'all_ep');
    var canChooseAllEp = !!quest.allow_ep_alternative && Number(quest.le_amount || 0) > 0 &&
      alternate !== 'No rewards';
    var points = Number(quest.quest_points == null ? 1 : quest.quest_points);
    var cycle = quest.cadence === 'weekly' ? 'The weekly cycle resets on Monday at 14:00 UTC.' :
      quest.cadence === 'monthly' ? 'The monthly cycle resets on the first of the month at 14:00 UTC.' : '';
    var repeat = quest.once_only ? 'Can only be completed once.' :
      quest.cadence === 'static' ? 'Can be completed once per availability window.' : 'Can be completed once per cycle.';
    var verification = quest.verification === 'tracked'
      ? 'Progress is tracked automatically. Submit your claim for staff review after reaching the target.'
      : 'Submit a proof link, up to three images or a PDF, or a note for staff to review.';
    var target = !quest.progress && quest.verification === 'tracked' && Number(quest.metric_target) > 0
      ? '<p class="quest-detail-note">Target: ' + Number(quest.metric_target).toLocaleString('en-GB') + ' ' +
        esc(quest.metric_label || 'progress') + '</p>' : '';
    function detail(label, value) {
      return '<div class="quest-detail-item"><dt>' + esc(label) + '</dt><dd>' + esc(value) + '</dd></div>';
    }
    backdrop.innerHTML = '<div class="quest-modal quest-art-modal" data-quest-id="' + esc(quest.id) +
      '" role="dialog" aria-modal="true" aria-labelledby="questArtTitle">' +
      '<button type="button" class="quest-modal-close" id="questArtClose" aria-label="Close">&times;</button>' +
      '<h2 id="questArtTitle">' + esc(quest.title) + '</h2>' +
      '<p class="quest-art-description">' + esc(quest.description || 'No additional instructions.').replace(/\r?\n/g, '<br>') + '</p>' +
      '<section class="quest-detail-section"><h3>Your status</h3><dl class="quest-detail-grid">' +
        detail('Status', status.text) +
        (isFinite(submitted) ? detail('Claim submitted', formatDate(submitted)) : '') +
      '</dl>' + (quest.block_reason ? '<p class="quest-detail-note">' + esc(quest.block_reason) + '</p>' : '') +
      (latestClaim && latestClaim.status === 'rejected' && latestClaim.rejection_reason
        ? '<p class="quest-detail-note">Last claim denied: ' + esc(latestClaim.rejection_reason) + '</p>' : '') +
      '</section>' +
      '<section class="quest-detail-section"><h3>Completion</h3>' +
        '<p class="quest-detail-note">' + esc(verification) + '</p>' + target + renderProgress(quest) +
      '</section>' +
      '<section class="quest-detail-section"><h3>Rewards</h3><dl class="quest-detail-grid">' +
        detail('Reward', window.QuestArt.rewardText(quest)) +
        (canChooseAllEp ? detail('All EP option', alternate) : '') +
        detail('Quest points', points.toLocaleString('en-GB')) +
      '</dl>' + (Number(quest.le_amount || 0) > 0
        ? '<p class="quest-detail-note">LE is collected from HR, Strat or Chief after approval.</p>' : '') +
      '</section>' +
      '<section class="quest-detail-section"><h3>Availability</h3><dl class="quest-detail-grid">' +
        detail('Type', quest.cadence) +
        (isFinite(start) ? detail('Starts', formatDate(start)) : '') +
        (isFinite(end) ? detail('Ends', formatDate(end)) : '') +
        (!isFinite(start) && !isFinite(end) ? detail('Schedule', 'No scheduled dates') : '') +
        ((quest.tags || []).length ? detail('Categories', quest.tags.join(', ')) : '') +
      '</dl><p class="quest-detail-note">' + esc(repeat) + (cycle ? ' ' + esc(cycle) : '') + '</p></section>' +
      '<details class="quest-art-preview"><summary>View artwork</summary>' +
        '<canvas class="quest-card-image quest-art-full" data-quest-art="detail" role="img" aria-label="' +
        esc(quest.title) + ' quest board artwork"></canvas></details>' +
      (quest.can_claim ? '<div class="quest-modal-actions"><button type="button" class="quest-btn quest-btn--primary" id="questDetailsClaim">Claim reward</button></div>' : '') +
      '</div>';
    backdrop.classList.add('open');
    backdrop.setAttribute('aria-hidden', 'false');
    backdrop.onclick = function (event) { if (event.target === backdrop) closeClaimModal(); };
    document.getElementById('questArtClose').addEventListener('click', closeClaimModal);
    var claim = document.getElementById('questDetailsClaim');
    if (claim) claim.addEventListener('click', function () {
      var current = (board && board.quests || []).find(function (entry) { return entry.id === quest.id; });
      if (current && current.can_claim) openClaimModal(current);
      else {
        closeClaimModal();
        showToast('This quest is no longer available to claim.', 'warn');
      }
    });
    window.QuestArt.render(backdrop.querySelector('canvas'), quest);
  }

  function uploadProof(file) {
    if (!file) return Promise.resolve('');
    var form = new FormData();
    form.append('file', file, file.name.replace(/[^\w.-]/g, '_'));
    return request('/api/upload', { method: 'POST', body: form }).then(function (result) {
      var data = result.data || {};
      if (!result.ok || !data.url) {
        throw new Error(data.error || (result.status === 413
          ? 'Proof upload was rejected because it is too large.'
          : 'Proof upload failed (HTTP ' + result.status + ').'));
      }
      return data.url;
    });
  }

  function openClaimModal(quest) {
    var backdrop = document.getElementById('questClaimBackdrop');
    if (!backdrop) return;
    var selectedFiles = [];
    var needsProof = quest.verification === 'proof';
    var canChooseAllEp = !!quest.allow_ep_alternative && Number(quest.le_amount || 0) > 0 &&
      window.QuestArt.rewardText(quest, 'all_ep') !== 'No rewards';
    backdrop.innerHTML =
      '<div class="quest-modal" role="dialog" aria-modal="true" aria-labelledby="questClaimTitle">' +
        '<button type="button" class="quest-modal-close" id="questClaimClose" aria-label="Close">x</button>' +
        '<h2 id="questClaimTitle">Claim ' + esc(quest.title) + '</h2>' +
        '<p>' + (canChooseAllEp ? 'Select the reward you want to receive.' : 'Confirm your quest claim.') + '</p>' +
        '<form id="questClaimForm">' +
          '<label class="quest-choice"><input type="radio" name="rewardChoice" value="ep_le"' +
          (canChooseAllEp ? '' : ' checked') + '>' +
          '<span><strong>' + window.QuestArt.rewardText(quest) + '</strong>' +
          (Number(quest.le_amount || 0) > 0 ? '<small>LE is collected from HR, Strat or Chief after approval.</small>' : '') +
          '</span></label>' +
          (canChooseAllEp
            ? '<label class="quest-choice"><input type="radio" name="rewardChoice" value="all_ep" checked>' +
              '<span><strong>' + window.QuestArt.rewardText(quest, 'all_ep') + '</strong>' +
              '<small>All LE converted to clean EP.</small></span></label>'
            : '') +
          (needsProof
            ? '<label class="quest-form-label">Proof link<input id="questProofUrl" type="url" placeholder="https://..."></label>' +
              '<div class="quest-form-label"><span>Upload proof</span><div class="quest-file-control">' +
              '<input class="quest-file-input" id="questProofFile" type="file" accept=".png,.jpg,.jpeg,.gif,.webp,.avif,.pdf" multiple>' +
              '<label class="quest-btn" for="questProofFile">Choose files</label>' +
              '<span id="questProofFileName" aria-live="polite">No file selected</span></div>' +
              '<small>Paste or choose up to 3 images, or choose one PDF. Each file can be up to 5 MB. For video, use a link.</small></div>' +
              '<label class="quest-form-label">Notes<textarea id="questProofNote" rows="4" placeholder="Explain how you completed the quest."></textarea></label>'
            : '<p class="quest-modal-note">Your tracked progress will be submitted for staff review.</p>') +
          '<div class="quest-modal-actions"><button type="button" class="quest-btn" id="questClaimCancel">Cancel</button>' +
          '<button class="quest-btn quest-btn--primary" type="submit">Submit claim</button></div>' +
        '</form>' +
      '</div>';
    backdrop.classList.add('open');
    backdrop.setAttribute('aria-hidden', 'false');
    document.getElementById('questClaimClose').addEventListener('click', closeClaimModal);
    document.getElementById('questClaimCancel').addEventListener('click', closeClaimModal);
    backdrop.onclick = function (event) {
      if (event.target === backdrop) closeClaimModal();
    };
    var proofFile = document.getElementById('questProofFile');
    function renderFiles() {
      var names = document.getElementById('questProofFileName');
      names.innerHTML = selectedFiles.length ? selectedFiles.map(function (file, index) {
        return '<span class="quest-file-item"><span>' + esc(file.name) + '</span>' +
          '<button type="button" class="quest-file-remove" data-quest-remove-file="' + index +
          '" aria-label="Remove ' + esc(file.name) + '"></button></span>';
      }).join('') : 'No file selected';
      names.querySelectorAll('[data-quest-remove-file]').forEach(function (button) {
        button.addEventListener('click', function () {
          var index = Number(button.getAttribute('data-quest-remove-file'));
          selectedFiles.splice(index, 1);
          renderFiles();
          var next = names.querySelector('[data-quest-remove-file="' + Math.min(index, selectedFiles.length - 1) + '"]');
          (next || proofFile).focus();
        });
      });
    }
    function addFiles(files) {
      if (!files.length) return;
      var pdf = files.some(function (file) { return /\.pdf$/i.test(file.name); });
      if (files.some(function (file) { return !/\.(png|jpe?g|gif|webp|avif|pdf)$/i.test(file.name); })) {
        showToast('Choose PNG, JPG, GIF, WebP, AVIF or PDF files.', 'warn');
        return;
      }
      if (pdf && files.length > 1) {
        showToast('Choose up to 3 images or one PDF.', 'warn');
        return;
      }
      var next = pdf || (selectedFiles[0] && /\.pdf$/i.test(selectedFiles[0].name))
        ? files : selectedFiles.concat(files);
      if (next.length > 3) {
        showToast('Choose up to 3 proof images.', 'warn');
        return;
      }
      selectedFiles = next;
      renderFiles();
    }
    if (proofFile) proofFile.addEventListener('change', function () {
      addFiles(Array.from(this.files));
      this.value = '';
    });
    if (proofFile) proofFile.addEventListener('quest-proof-add', function (event) {
      if (!proofFile.disabled) addFiles(event.detail);
    });
    document.getElementById('questClaimForm').addEventListener('submit', function (event) {
      event.preventDefault();
      var submit = event.currentTarget.querySelector('[type="submit"]');
      var choice = event.currentTarget.querySelector('[name="rewardChoice"]:checked').value;
      var proofUrl = (document.getElementById('questProofUrl') || {}).value || '';
      var note = (document.getElementById('questProofNote') || {}).value || '';
      submit.disabled = true;
      submit.textContent = 'Submitting...';
      if (proofFile) proofFile.disabled = true;
      event.currentTarget.querySelectorAll('[data-quest-remove-file]').forEach(function (button) { button.disabled = true; });
      Promise.all(selectedFiles.map(uploadProof))
        .then(function (uploadedUrls) {
          return post('/api/quests/' + encodeURIComponent(quest.id) + '/claim', {
            reward_choice: choice,
            proof_url: proofUrl || uploadedUrls[0] || '',
            proof_files: uploadedUrls,
            proof_note: note,
          });
        })
        .then(function (result) {
          if (!result.ok) throw new Error(result.data.error || 'Unable to submit claim');
          closeClaimModal();
          showToast('Quest claim submitted.', 'success');
          loadBoard(true);
        })
        .catch(function (error) {
          showToast(error.message || 'Unable to submit claim.', 'warn');
          submit.disabled = false;
          submit.textContent = 'Submit claim';
          if (proofFile) proofFile.disabled = false;
          document.querySelectorAll('#questProofFileName [data-quest-remove-file]').forEach(function (button) {
            button.disabled = false;
          });
        });
    });
  }

  function loadBoard(force) {
    if (!panel.classList.contains('active') && !force) return;
    if (window.esiSessionPending) {
      buildShell();
      return;
    }
    if (!window.state || !window.state.loggedIn) {
      board = null;
      loaded = false;
      dataUser = null;
      if (cycleTimer) { clearTimeout(cycleTimer); cycleTimer = null; }
      if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null; }
      panel.innerHTML = '';
      return;
    }
    var user = String((window.state.user || {}).id || '');
    if (dataUser !== user) {
      board = null;
      loaded = false;
      dataUser = user;
      if (cycleTimer) { clearTimeout(cycleTimer); cycleTimer = null; }
      if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null; }
      if (panel.querySelector('#questBoardContent')) {
        closeClaimModal();
        document.getElementById('questSummary').innerHTML = '';
        document.getElementById('questFilters').innerHTML = '';
        document.getElementById('questAlert').innerHTML = '';
        document.getElementById('questBoardContent').innerHTML =
          '<div class="shop-loading"><span class="loading-spinner"></span> Loading quests\u2026</div>';
      }
    }
    buildShell();
    if (loading) {
      if (force || loadingUser !== user) refreshQueued = true;
      return;
    }
    if (loaded && !force) return;
    loading = true;
    loadingUser = user;
    request('/api/quests/me').then(function (result) {
      if (!window.state || !window.state.loggedIn || String((window.state.user || {}).id || '') !== user || dataUser !== user) return;
      if (!result.ok) {
        if (result.status === 403 || result.status === 503) {
          board = null;
          loaded = false;
          if (cycleTimer) { clearTimeout(cycleTimer); cycleTimer = null; }
          if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null; }
          renderAccessMessage(result.data.error || 'Quest board is unavailable.');
        } else if (loaded) {
          showToast(result.data.error || 'Unable to refresh quests.', 'warn');
          if (!cycleTimer) refreshAfter(60000);
        }
        else document.getElementById('questBoardContent').innerHTML =
          '<div class="shop-empty">' + esc(result.data.error || 'Quests are only available to guild members.') + '</div>';
        return;
      }
      var previousBoard = board;
      board = result.data;
      var changed = !loaded || JSON.stringify(previousBoard) !== JSON.stringify(board);
      loaded = true;
      if (changed) {
        renderBoard();
        refreshOpenArtwork(previousBoard);
      }
      scheduleCycleRefresh();
    }).catch(function () {
      if (dataUser !== user) return;
      if (loaded) {
        showToast('Unable to refresh quests right now.', 'warn');
        if (!cycleTimer) refreshAfter(60000);
      }
      else if (document.getElementById('questBoardContent')) document.getElementById('questBoardContent').innerHTML =
        '<div class="shop-empty">Unable to load quests right now.</div>';
    }).then(function () {
      loading = false;
      if (refreshQueued) {
        refreshQueued = false;
        loadBoard(true);
      }
    });
  }

  new MutationObserver(function () {
    if (panel.classList.contains('active')) loadBoard(loaded);
  }).observe(panel, { attributes: true, attributeFilter: ['class'] });

  window.questsOnLogin = function () {
    if (!window.state || !window.state.loggedIn || panel.classList.contains('active')) loadBoard(true);
  };
  window.loadQuestBoard = function () { loadBoard(true); };
  document.addEventListener('paste', function (event) {
    var backdrop = document.getElementById('questClaimBackdrop');
    var proofFile = document.getElementById('questProofFile');
    if (!panel.classList.contains('active') || !backdrop || !backdrop.classList.contains('open') ||
        !proofFile || !event.clipboardData) return;
    var extensions = {
      'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif',
      'image/webp': 'webp', 'image/avif': 'avif',
    };
    var items = event.clipboardData.items;
    var unsupportedImage = false;
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      if (item.kind !== 'file' || item.type.indexOf('image/') !== 0) continue;
      var extension = extensions[item.type];
      if (!extension) {
        unsupportedImage = true;
        continue;
      }
      var file = item.getAsFile();
      if (!file) continue;
      if (!file.name.toLowerCase().endsWith('.' + extension) &&
          !(extension === 'jpg' && /\.jpeg$/i.test(file.name))) {
        file = new File([file], 'pasted-image.' + extension, { type: file.type });
      }
      proofFile.dispatchEvent(new CustomEvent('quest-proof-add', { detail: [file] }));
      event.preventDefault();
      return;
    }
    if (unsupportedImage) showToast('Paste a PNG, JPG, GIF, WebP or AVIF image.', 'warn');
  });
  if (panel.classList.contains('active')) loadBoard();
}());
