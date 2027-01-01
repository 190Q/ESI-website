(function () {
  'use strict';

  var panel = document.getElementById('panel-quests-admin');
  if (!panel) return;

  var activeTab = 'quests';
  var adminTabs = ['quests', 'queue', 'logs', 'users'];
  var questRanks = ['emperor', 'archduke', 'grand duke', 'duke', 'count', 'viscount', 'knight', 'squire'];
  var state = { quests: [], metrics: [], queue: { pending_claims: [], le_tickets: [] }, players: [], logs: [] };
  var queueFilter = 'all';
  var queueSort = 'oldest';
  var playerFilters = { search: '', activity: '', sort: 'name' };
  var playerPage = 1;
  var openPlayer = null;
  var logFilters = { view: 'activity', actor: '', target: '', action: '', date_from: '', date_to: '' };
  var logPage = 1;
  var logPages = 1;
  var logRequest = 0;
  var reordering = false;
  var loaded = false;
  var playersLoaded = false;
  var playersError = null;
  var loading = false;
  var loadingUser = null;
  var dataUser = null;
  var refreshQueued = false;
  var adminInfo = null;
  var badgeRequest = 0;
  var badgeUser = null;
  var sessionGeneration = 0;
  var proofImageTrigger = null;
  var userIcons = {
    chevron: '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>',
    gear: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
    permissions: '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M22.3,16.7l1.4-1.4L20,11.6l-5.8,5.8c-0.5-0.3-1.1-0.4-1.7-0.4C10.6,17,9,18.6,9,20.5s1.6,3.5,3.5,3.5s3.5-1.6,3.5-3.5 c0-0.6-0.2-1.2-0.4-1.7l1.9-1.9l2.3,2.3l1.4-1.4l-2.3-2.3l1.1-1.1L22.3,16.7z M12.5,22c-0.8,0-1.5-0.7-1.5-1.5s0.7-1.5,1.5-1.5s1.5,0.7,1.5,1.5S13.3,22,12.5,22z"/><path d="M2,19c0-3.9,3.1-7,7-7c2,0,3.9,0.9,5.3,2.4l1.5-1.3c-0.9-1-1.9-1.8-3.1-2.3C14.1,9.7,15,7.9,15,6c0-3.3-2.7-6-6-6 S3,2.7,3,6c0,1.9,0.9,3.7,2.4,4.8C2.2,12.2,0,15.3,0,19v5h8v-2H2V19z M5,6c0-2.2,1.8-4,4-4s4,1.8,4,4s-1.8,4-4,4S5,8.2,5,6z"/></svg>',
  };

  function syncTabFromUrl() {
    if (window.location.pathname.replace(/\/$/, '') !== '/quests/manage') return;
    var tab = String(new URLSearchParams(window.location.search).get('tab') || '').trim().toLowerCase();
    if (tab === 'players') tab = 'users';
    activeTab = adminTabs.indexOf(tab) === -1 ? 'quests' : tab;
  }

  function writeTabToUrl() {
    if (window.location.pathname.replace(/\/$/, '') !== '/quests/manage') return;
    var params = new URLSearchParams(window.location.search);
    params.set('tab', activeTab);
    var url = window.location.pathname + '?' + params.toString() + window.location.hash;
    if (url !== window.location.pathname + window.location.search + window.location.hash) {
      history.replaceState(history.state, '', url);
    }
  }

  function adminSettings() {
    return (adminInfo && adminInfo.effective_admin_settings) || {};
  }

  function permissionName(level) {
    if (Number(level) === 0.5) return 'HR';
    return ['None', 'Quest Manager', 'Parliament', 'Owner'][Number(level)] || 'None';
  }

  function canShow(tab) {
    var settings = adminSettings();
    var flag = { quests: 'show_quests_tab', queue: 'show_queue_tab', logs: 'show_logs_tab', users: 'show_users_tab' }[tab];
    return settings.admin_visible !== false && settings[flag] !== false;
  }

  function canEdit(section) {
    var flag = { quests: 'allow_quest_edit', queue: 'allow_queue_actions', users: 'allow_user_edit' }[section];
    return canShow(section) && adminSettings()[flag] !== false;
  }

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

  function put(url, data) {
    return request(url, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data || {}),
    });
  }

  function showToast(message, type) {
    if (window.showToast) window.showToast(message, type || 'info');
  }

  function formatDate(value) {
    if (!value) return 'Not set';
    var date = new Date(value);
    if (isNaN(date.getTime())) return String(value);
    return date.toLocaleString('en-GB', {
      timeZone: 'UTC',
      day: 'numeric',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    }) + ' UTC';
  }

  function isoToLocal(value) {
    if (!value) return '';
    var date = new Date(value);
    if (isNaN(date.getTime())) return '';
    var pad = function (number) { return String(number).padStart(2, '0'); };
    return date.getUTCFullYear() + '-' + pad(date.getUTCMonth() + 1) + '-' + pad(date.getUTCDate()) +
      'T' + pad(date.getUTCHours()) + ':' + pad(date.getUTCMinutes());
  }

  function localToIso(value) {
    if (!value) return null;
    var parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value);
    if (!parts) return null;
    var date = new Date(Date.UTC(
      Number(parts[1]),
      Number(parts[2]) - 1,
      Number(parts[3]),
      Number(parts[4]),
      Number(parts[5])
    ));
    return isNaN(date.getTime()) ? null : date.toISOString();
  }

  function renderAccess(message) {
    panel.innerHTML =
      '<div class="quest-access"><h1 class="panel-title">Manage Quest Board</h1>' +
      '<p>' + esc(message) + '</p></div>';
  }

  function queueCount() {
    return (state.queue.pending_claims || []).length + (state.queue.le_tickets || []).length +
      (state.queue.privilege_approvals || []).length;
  }

  function updateMaintenance(changes, keepOpen) {
    return post('/api/admin/quests/state', changes).then(function (result) {
      if (!result.ok || !result.data.ok) throw new Error(result.data.error || 'Unable to update maintenance settings');
      if (!keepOpen) closeModal();
      if (adminInfo && result.data.settings) adminInfo.settings = result.data.settings;
      loaded = false;
      preloadBadge();
      if (window.loadQuestBoard) window.loadQuestBoard();
      loadAdmin(true);
      showToast('Quest maintenance settings updated.', 'success');
      return true;
    }).catch(function (error) {
      showToast(error.message || 'Unable to update settings.', 'warn');
      return false;
    });
  }

  function renderStateBanner() {
    var banner = document.getElementById('qaStateBanner');
    if (!banner) return;
    var owner = !!(adminInfo && adminInfo.can_toggle);
    var enabled = !adminInfo || !adminInfo.settings || adminInfo.settings.enabled !== false;
    if (!owner && enabled) { banner.style.display = 'none'; return; }
    banner.style.display = '';
    banner.innerHTML = '<div class="sa-state-meta"><span class="sa-state-pill sa-state-pill--' +
      (enabled ? 'on">Quest board ON' : 'off">Quest board OFF') + '</span>' +
      '<span class="sa-state-text">' + (enabled ? 'Live mode: users can access the quest board.' :
        'Maintenance mode: available sections depend on the owner settings.') + '</span></div>' +
      (owner ? '<div class="sa-state-actions"><button class="shop-modal-btn shop-modal-btn--cancel sa-state-maint-btn" id="qaMaintenance">Maintenance settings</button>' +
      '<button class="shop-modal-btn shop-modal-btn--confirm sa-state-toggle" id="qaToggleState">Turn quest board ' +
      (enabled ? 'off' : 'on') + '</button></div>' : '');
    var toggle = document.getElementById('qaToggleState');
    if (toggle) toggle.addEventListener('click', function () {
      toggle.disabled = true;
      updateMaintenance({ enabled: !enabled }).then(function (saved) {
        if (!saved) toggle.disabled = false;
      });
    });
    var maintenance = document.getElementById('qaMaintenance');
    if (maintenance) maintenance.addEventListener('click', openMaintenance);
  }

  function openMaintenance() {
    var settings = (adminInfo && adminInfo.settings) || {};
    var groups = [
      { key: 'board', title: 'Quest Board', fields: [
        ['board_visible', 'Show quest board during maintenance', 'If disabled, users only see a maintenance screen.'],
        ['show_quests', 'Show quests (read-only)', 'Controls visibility of quest cards during maintenance.'],
        ['show_summary', 'Show quest points and badge', 'Controls visibility of quest points and badge.'],
        ['show_claims', 'Show claim history', 'Controls visibility of claim history.'],
      ] },
      { key: 'admin', title: 'Manage Quests', fields: [
        ['admin_visible', 'Show Manage Quests', 'Master toggle for all quest management controls.'],
        ['show_quests_tab', 'Show Quests tab', 'Controls visibility of the quests tab.'],
        ['allow_quest_edit', 'Allow quest edits', 'Prevents creating, editing and deleting quests when off.'],
        ['show_queue_tab', 'Show Queue tab', 'Controls visibility of the queue tab.'],
        ['allow_queue_actions', 'Allow queue actions', 'Prevents reviewing claims and rewards when off.'],
        ['show_logs_tab', 'Show Logs tab', 'Controls visibility of activity and changes logs.'],
        ['show_users_tab', 'Show Users tab', 'Controls visibility of user management.'],
        ['allow_user_edit', 'Allow user edits and bans', 'Prevents changes to user permissions and bans when off.'],
      ] },
    ];
    var audiences = [['normal_users', 'Users'], ['quest_managers', 'Quest Managers'], ['parliament_admins', 'Parliament']];
    function section(group) {
      var values = settings[group.key] || {};
      var selected = values.affected_user_types || [];
      return '<div class="sa-maint-tab-panel" data-qa-maint-panel="' + group.key + '"' +
        (group.key === 'admin' ? ' style="display:none"' : '') +
        '><div class="sa-maint-settings-note">' + (group.key === 'board'
          ? 'Use these toggles to control quest board visibility during maintenance.'
          : 'These toggles control Manage Quests during maintenance.') + '</div><div class="sa-maint-toggle-list">' +
        group.fields.map(function (field) {
          return '<div class="sa-maint-toggle-row"><span class="sa-maint-toggle-text"><strong>' + esc(field[1]) +
            '</strong><span>' + esc(field[2]) + '</span></span><label class="settings-toggle"><input type="checkbox" data-qa-setting="' + group.key + ':' +
            field[0] + '"' + (values[field[0]] !== false ? ' checked' : '') +
            '><span class="settings-toggle-track"><span class="settings-toggle-thumb"></span></span></label></div>';
        }).join('') + '</div><div class="sa-maint-audience-section"><label class="shop-modal-input-label">Affected user types</label>' +
        '<div class="ie-rank-chips">' + audiences.map(function (audience) {
          var status = selected.indexOf('!' + audience[0]) !== -1 ? -1 : selected.indexOf(audience[0]) !== -1 ? 1 : 0;
          return '<button type="button" class="ie-rank-chip sa-maint-audience-chip" data-qa-audience="' + group.key + ':' +
            audience[0] + '" data-state="' + status + '">' + audience[1] + '</button>';
        }).join('') + '</div><div class="ie-hint ie-rank-legend">' +
        '<span class="ie-rl-dot" style="background:var(--border)"></span>Neutral (no filter) &ensp;' +
        '<span class="ie-rl-dot" style="background:var(--gold)"></span>Include &ensp;' +
        '<span class="ie-rl-dot" style="background:var(--danger)"></span>Exclude &ensp;- click to cycle</div>' +
        '<div class="sa-maint-settings-note">OWNER is never affected by maintenance settings.</div></div></div>';
    }
    openModal('<button class="modal-close" data-qa-modal-close aria-label="Close">&times;</button>' +
      '<div class="shop-modal-title">Maintenance settings</div><div class="shop-modal-body sa-maint-settings-body">' +
      '<div class="sa-maint-eta-block">' +
      '<label class="shop-modal-input-label" for="qaMaintenanceEta">Maintenance ETA (UTC)</label>' +
      '<div class="sa-maint-eta-row"><input type="datetime-local" class="shop-modal-input" id="qaMaintenanceEta" value="' +
      esc(isoToLocal((settings.board || {}).eta_iso)) + '">' +
      '<button type="button" class="shop-modal-btn shop-modal-btn--cancel sa-maint-clear-btn" id="qaClearEta">Clear</button></div>' +
      '<div class="sa-maint-eta-status" id="qaMaintenanceEtaStatus"></div></div>' +
      '<div class="shop-tabs sa-maint-tab-nav">' + groups.map(function (group, index) {
        return '<button type="button" class="shop-tab sa-maint-tab-btn' + (index ? '' : ' active') +
          '" data-qa-maint-tab="' + group.key + '">' + group.title + '</button>';
      }).join('') + '</div><div class="sa-maint-settings-scroll">' + groups.map(section).join('') +
      '</div></div><div class="shop-modal-actions">' +
      '<button class="shop-modal-btn shop-modal-btn--cancel" data-qa-modal-close>Cancel</button>' +
      '<button class="shop-modal-btn shop-modal-btn--confirm" id="qaSaveMaintenance">Save settings</button></div>', 'sa-maint-modal');
    var etaInput = document.getElementById('qaMaintenanceEta');
    var saveButton = document.getElementById('qaSaveMaintenance');
    function readSettings() {
      var result = { board: {}, admin: {} };
      panel.querySelectorAll('[data-qa-setting]').forEach(function (input) {
        var key = input.getAttribute('data-qa-setting').split(':');
        result[key[0]][key[1]] = input.checked;
      });
      groups.forEach(function (group) { result[group.key].affected_user_types = []; });
      panel.querySelectorAll('[data-qa-audience]').forEach(function (button) {
        var key = button.getAttribute('data-qa-audience').split(':');
        var status = Number(button.getAttribute('data-state'));
        if (status) result[key[0]].affected_user_types.push((status < 0 ? '!' : '') + key[1]);
      });
      result.board.eta_iso = localToIso(etaInput.value);
      return result;
    }
    var baseline = JSON.stringify(readSettings());
    function refreshMaintenance() {
      var eta = localToIso(etaInput.value);
      document.getElementById('qaMaintenanceEtaStatus').textContent = !eta
        ? 'No ETA set. The quest board stays off until you turn it back on manually.'
        : Date.now() >= new Date(eta).getTime()
          ? 'ETA reached (' + formatDate(eta) + '). The owner will be notified once a state check runs.'
          : 'ETA is ' + formatDate(eta) + '. The owner gets a one-time DM reminder when it expires.';
      if (!saveButton.disabled) saveButton.style.display = JSON.stringify(readSettings()) === baseline ? 'none' : '';
    }
    function syncDependencies(group, changed) {
      function input(key) { return panel.querySelector('[data-qa-setting="' + group + ':' + key + '"]'); }
      var master = input(group === 'board' ? 'board_visible' : 'admin_visible');
      var sections = group === 'board' ? ['show_quests', 'show_summary', 'show_claims'] :
        ['show_quests_tab', 'show_queue_tab', 'show_logs_tab', 'show_users_tab'];
      var permissions = { allow_quest_edit: 'show_quests_tab', allow_queue_actions: 'show_queue_tab', allow_user_edit: 'show_users_tab' };
      if (changed === master.getAttribute('data-qa-setting').split(':')[1] && !master.checked) {
        groups.filter(function (item) { return item.key === group; })[0].fields.forEach(function (field) {
          if (field[0] !== changed) input(field[0]).checked = false;
        });
      } else {
        if (group === 'admin') {
          if (permissions[changed] && input(changed).checked) input(permissions[changed]).checked = true;
          Object.keys(permissions).forEach(function (key) {
            if (!input(permissions[key]).checked) input(key).checked = false;
          });
        }
        master.checked = sections.some(function (key) { return input(key).checked; });
      }
    }
    panel.querySelectorAll('[data-qa-setting]').forEach(function (input) {
      input.addEventListener('change', function () {
        var key = input.getAttribute('data-qa-setting').split(':');
        syncDependencies(key[0], key[1]);
        refreshMaintenance();
      });
    });
    etaInput.addEventListener('input', refreshMaintenance);
    document.getElementById('qaClearEta').addEventListener('click', function () {
      etaInput.value = '';
      refreshMaintenance();
    });
    panel.querySelectorAll('[data-qa-maint-tab]').forEach(function (button) {
      button.addEventListener('click', function () {
        var selected = button.getAttribute('data-qa-maint-tab');
        panel.querySelectorAll('[data-qa-maint-tab]').forEach(function (tab) {
          tab.classList.toggle('active', tab === button);
        });
        panel.querySelectorAll('[data-qa-maint-panel]').forEach(function (section) {
          section.style.display = section.getAttribute('data-qa-maint-panel') === selected ? '' : 'none';
        });
      });
    });
    panel.querySelectorAll('[data-qa-audience]').forEach(function (button) {
      button.addEventListener('click', function () {
        var status = Number(button.getAttribute('data-state'));
        button.setAttribute('data-state', status === 0 ? '1' : status === 1 ? '-1' : '0');
        refreshMaintenance();
      });
    });
    saveButton.addEventListener('click', function () {
      var result = readSettings();
      var submitted = JSON.stringify(result);
      if (submitted === baseline) return;
      if (etaInput.value && !result.board.eta_iso) { showToast('Invalid ETA date/time.', 'warn'); return; }
      saveButton.disabled = true;
      saveButton.textContent = 'Saving\u2026';
      updateMaintenance(result, true).then(function (saved) {
        if (saved) baseline = submitted;
        saveButton.disabled = false;
        saveButton.textContent = 'Save settings';
        if (saveButton.isConnected) refreshMaintenance();
      });
    });
    refreshMaintenance();
  }

  function renderShell() {
    var tabs = [
      ['quests', 'Quests'],
      ['queue', 'Queue'],
      ['logs', 'Logs'],
      ['users', 'Users'],
    ];
    if (!panel.querySelector('#qaTabs')) {
      panel.innerHTML =
        '<div class="panel-header">' +
          '<h1 class="panel-title">Manage Quests</h1>' +
          '<p class="panel-subtitle" id="qaSubtitle"></p>' +
        '</div>' +
        '<div class="sa-state-banner" id="qaStateBanner"></div>' +
        '<div class="shop-tabs" id="qaTabs">' + tabs.map(function (tab) {
          return '<button class="shop-tab" data-qa-tab="' + tab[0] + '">' + esc(tab[1]) + '</button>';
        }).join('') + '</div>' +
        '<div id="qaContent"></div>' +
        '<div class="shop-modal-backdrop" id="qaModalBackdrop" aria-hidden="true"></div>';
      panel.querySelectorAll('[data-qa-tab]').forEach(function (button) {
        button.addEventListener('click', function () {
          activeTab = button.getAttribute('data-qa-tab') || 'quests';
          playersError = null;
          writeTabToUrl();
          renderShell();
          if (activeTab === 'users' && !playersLoaded) loadAdmin(true);
        });
      });
    }
    document.getElementById('qaSubtitle').textContent = adminInfo && adminInfo.le_only
      ? 'View quests and manage LE payouts. Weekly resets are Monday 14:00 UTC; monthly resets are the first at 14:00 UTC.'
      : 'Create and review quests. Weekly resets are Monday 14:00 UTC; monthly resets are the first at 14:00 UTC.';
    var visibleTabs = tabs.filter(function (tab) { return canShow(tab[0]); });
    if (!canShow(activeTab) && visibleTabs.length) activeTab = visibleTabs[0][0];
    writeTabToUrl();
    panel.querySelectorAll('[data-qa-tab]').forEach(function (button) {
      button.style.display = canShow(button.getAttribute('data-qa-tab')) ? '' : 'none';
      button.classList.toggle('active', button.getAttribute('data-qa-tab') === activeTab);
    });
    renderStateBanner();
    var queueButton = panel.querySelector('[data-qa-tab="queue"]');
    var badge = queueButton.querySelector('.sa-badge');
    if (queueCount()) {
      if (!badge) {
        badge = document.createElement('span');
        badge.className = 'sa-badge';
        queueButton.appendChild(badge);
      }
      badge.textContent = queueCount();
    } else if (badge) badge.remove();
    renderContent();
  }

  function renderQuestList() {
    var content = document.getElementById('qaContent');
    var quests = state.quests || [];
    var editable = canEdit('quests');
    var viewable = !!(adminInfo && adminInfo.le_only);
    content.innerHTML =
      (editable ? '<div class="qa-list-toolbar"><button class="shop-modal-btn shop-modal-btn--confirm" id="qaCreateBtn">+ New Quest</button></div>' : '') +
      (quests.length ? '<div class="sa-table ie-item-table qa-quest-table' + (editable || viewable ? '' : ' ie-item-table--ro') +
      '" id="qaQuestTable"><div class="sa-row sa-header ie-row-cols">' +
      '<span></span><span>Name</span><span>ID</span><span>Cadence</span><span>Schedule</span><span>Rewards</span><span>Status</span>' +
      (editable || viewable ? '<span>Controls</span>' : '') + '</div>' +
      quests.map(function (quest) {
        var schedule = quest.cadence === 'static'
          ? 'Static quest'
          : 'Ends on ' + formatDate(quest.ends_at);
        return '<div class="sa-row' + (quest.status === 'active' ? '' : ' sa-row--inactive') +
          '" draggable="' + editable + '" data-qa-quest-row="' + esc(quest.id) + '">' +
          '<span class="sa-grip" data-label="Order"' + (editable ? ' title="Drag to reorder"' : ' style="opacity:0.2;cursor:default"') +
          '><svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
          '<circle cx="9" cy="6" r="1.5"/><circle cx="15" cy="6" r="1.5"/><circle cx="9" cy="12" r="1.5"/>' +
          '<circle cx="15" cy="12" r="1.5"/><circle cx="9" cy="18" r="1.5"/><circle cx="15" cy="18" r="1.5"/></svg></span>' +
          '<span class="sa-item-name" data-label="Name">' + esc(quest.title) + '</span>' +
          '<span class="sa-item-id" data-label="ID">' + esc(quest.id) + '</span>' +
          '<span data-label="Cadence"><span class="sa-pill sa-pill--cat">' + esc(quest.cadence) + '</span></span>' +
          '<span data-label="Schedule">' + esc(schedule) + '</span>' +
          '<span data-label="Rewards">' + window.QuestArt.rewardText(quest) + ' | ' +
          Number(quest.quest_points || 0).toLocaleString('en-GB') + ' points</span>' +
          '<span data-label="Status">' + (editable ? '<select class="sa-filter-input" aria-label="Status for ' + esc(quest.title) +
          '" data-qa-status="' + esc(quest.id) + '">' + options([
            { value: 'draft', label: 'Draft' }, { value: 'active', label: 'Active' }, { value: 'archived', label: 'Archived' },
          ], quest.status) + '</select>' : esc(String(quest.status || '').replace(/^./, function (letter) {
            return letter.toUpperCase();
          }))) + '</span>' +
          (editable ? '<span class="sa-actions-cell" data-label="Controls">' +
          '<button class="sa-action-btn ie-edit-btn" data-qa-edit="' + esc(quest.id) + '">Edit</button>' +
          '<button class="sa-action-btn sa-action-btn--danger" data-qa-delete="' + esc(quest.id) + '">Delete</button></span>' :
          viewable ? '<span class="sa-actions-cell" data-label="Controls"><button class="sa-action-btn" data-qa-view="' +
          esc(quest.id) + '">View</button></span>' : '') +
        '</div>';
      }).join('') + '</div>' : '<div class="shop-empty">No quests created yet.</div>');
    var create = document.getElementById('qaCreateBtn');
    if (create) create.addEventListener('click', function () { openQuestEditor(null); });
    function moveQuest(from, to) {
      if (reordering || from < 0 || to < 0 || from === to || to >= quests.length) return;
      var order = quests.map(function (quest) { return quest.id; });
      order.splice(to, 0, order.splice(from, 1)[0]);
      reordering = true;
      post('/api/admin/quests/reorder', { ordered_ids: order }).then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to reorder quests');
        var byId = {};
        quests.forEach(function (quest) { byId[quest.id] = quest; });
        state.quests = order.map(function (id) { return byId[id]; });
        if (activeTab === 'quests') renderQuestList();
        loadAdmin(true);
      }).catch(function (error) {
        showToast(error.message || 'Unable to reorder quests.', 'warn');
      }).then(function () { reordering = false; });
    }
    var dragged = null;
    content.querySelectorAll('[data-qa-quest-row]').forEach(function (row) {
      row.addEventListener('dragstart', function (event) {
        if (!editable) { event.preventDefault(); return; }
        if (event.target.closest('button, select, input, .cs-trigger')) { event.preventDefault(); return; }
        dragged = row.getAttribute('data-qa-quest-row');
        row.classList.add('sa-row--dragging');
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', dragged);
      });
      row.addEventListener('dragend', function () {
        dragged = null;
        row.classList.remove('sa-row--dragging');
        content.querySelectorAll('.sa-row--over').forEach(function (over) { over.classList.remove('sa-row--over'); });
      });
      row.addEventListener('dragover', function (event) {
        if (!dragged || row.getAttribute('data-qa-quest-row') === dragged) return;
        event.preventDefault();
        content.querySelectorAll('.sa-row--over').forEach(function (over) { over.classList.remove('sa-row--over'); });
        row.classList.add('sa-row--over');
      });
      row.addEventListener('drop', function (event) {
        event.preventDefault();
        row.classList.remove('sa-row--over');
        var target = row.getAttribute('data-qa-quest-row');
        moveQuest(quests.findIndex(function (quest) { return quest.id === dragged; }),
          quests.findIndex(function (quest) { return quest.id === target; }));
      });
    });
    content.querySelectorAll('[data-qa-edit]').forEach(function (button) {
      button.addEventListener('click', function () {
        var id = button.getAttribute('data-qa-edit');
        openQuestEditor((state.quests || []).find(function (quest) { return quest.id === id; }) || null);
      });
    });
    content.querySelectorAll('[data-qa-view]').forEach(function (button) {
      button.addEventListener('click', function () {
        var id = button.getAttribute('data-qa-view');
        var quest = (state.quests || []).find(function (item) { return item.id === id; });
        if (quest) openQuestEditor(quest, true);
      });
    });
    content.querySelectorAll('[data-qa-status]').forEach(function (select) {
      select.addEventListener('change', function () {
        setQuestStatus(select.getAttribute('data-qa-status'), select.value);
      });
    });
    content.querySelectorAll('[data-qa-delete]').forEach(function (button) {
      button.addEventListener('click', function () {
        var id = button.getAttribute('data-qa-delete');
        if (window.confirm('Delete this quest? Archived quests are safer when claims exist.')) deleteQuest(id);
      });
    });
  }

  function proofHtml(claim) {
    var links = [];
    var proofUrl = claim.proof_url || '';
    var proofUrls = Array.isArray(claim.proof_files) ? claim.proof_files.slice() : [];
    if (proofUrl && proofUrls.indexOf(proofUrl) === -1) proofUrls.push(proofUrl);
    var images = [];
    var otherProofs = [];
    proofUrls.forEach(function (url) {
      var localProof = /^\/uploads\/[a-f0-9]{16}_[^/?#\s]+$/i.test(url);
      var discordImage = /^https:\/\/cdn\.discordapp\.com\/[^?#]*\.(png|jpe?g|gif|webp|avif)(?:[?#]|$)/i.test(url);
      if ((localProof && /\.(png|jpe?g|gif|webp|avif)$/i.test(url)) || discordImage) images.push(url);
      else otherProofs.push(url);
    });
    if (images.length) {
      links.push('<div class="qa-proof-media"><div><strong>Submitted proof</strong></div>' +
        '<div class="qa-proof-image-gallery qa-proof-image-gallery--' + images.length + '">' +
        images.map(function (url, index) {
          return '<div class="qa-proof-image-item"><button type="button" class="qa-proof-image-button" data-qa-proof-image="' + esc(url) +
            '" aria-label="Enlarge proof image for ' + esc(claim.username || 'this claim') + '">' +
            '<img src="' + esc(url) + '" alt="Submitted quest proof ' + (index + 1) +
            '" loading="lazy" referrerpolicy="no-referrer"></button>' +
            '<span class="qa-proof-image-error" hidden>Could not load the image. The file may be missing.</span></div>';
        }).join('') + '</div>' +
        '<span class="qa-proof-image-hint">Select ' + (images.length === 1 ? 'the image' : 'an image') + ' to enlarge it.</span>' +
        '<div class="qa-proof-image-links">' + images.map(function (url, index) {
          return '<a data-qa-proof-link="' + index + '" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' +
            (images.length === 1 ? 'Open proof' : 'Open image ' + (index + 1)) + '</a>';
        }).join('') + '</div></div>');
    }
    otherProofs.forEach(function (url) {
      var localProof = /^\/uploads\/[a-f0-9]{16}_[^/?#\s]+$/i.test(url);
      if (localProof && /\.pdf$/i.test(url)) {
        links.push('<div class="qa-proof-media"><div><strong>Submitted proof</strong></div>' +
          '<iframe class="qa-proof-pdf" data-qa-proof-pdf src="' + esc(url) + '" title="Submitted quest proof PDF" loading="lazy"></iframe>' +
          '<span class="qa-proof-pdf-error" hidden>Could not load the PDF. The file may be missing.</span>' +
          '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">Open proof</a></div>');
      } else if (/^https?:\/\//i.test(url)) {
        links.push('<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">Open proof link</a>');
      } else if (localProof) {
        links.push('<span>This proof file type cannot be displayed.</span>');
      } else {
        return;
      }
    });
    if (claim.proof_note) links.push('<span>Proof note: ' + esc(claim.proof_note).replace(/\r?\n/g, '<br>') + '</span>');
    if (claim.is_override) links.push('<span>Staff override' +
      (claim.override_note ? ': ' + esc(claim.override_note) : '') + '</span>');
    if (claim.progress_delta != null) {
      var metric = claim.progress_metric_label || 'Tracked progress';
      var target = claim.progress_target == null ? '' : ' / ' + Number(claim.progress_target).toLocaleString('en-GB');
      links.push('<span>Automatic proof: ' + esc(metric) + ' &mdash; ' +
        Number(claim.progress_delta).toLocaleString('en-GB') + target +
        (claim.progress_start != null && claim.progress_end != null
          ? ' (from ' + Number(claim.progress_start).toLocaleString('en-GB') +
            ' to ' + Number(claim.progress_end).toLocaleString('en-GB') + ')' : '') + '</span>');
      if (claim.progress_metric_inferred) {
        links.push('<span>The original metric and target were not recorded; those shown are the current quest settings.</span>');
      }
      if (claim.progress_started_at) links.push('<span>Tracking window starts ' + esc(formatDate(claim.progress_started_at)) + '</span>');
      var graphMetrics = {
        wars: 'wars', dungeons_total: 'dungeons', raids_total: 'raids',
        mobs_killed: 'mobsKilled', chests_found: 'chestsFound', world_events: 'worldEvents',
        caves: 'caves', completed_quests: 'questsDone',
      };
      var key = claim.progress_metric_key || '';
      var graphMetric = key.indexOf('guild_raids_') === 0 ? 'guildRaids' : graphMetrics[key];
      if (claim.username) {
        var params = new URLSearchParams({ view: 'global' });
        params.set('quest_proof', claim.claim_id || claim.id);
        if (graphMetric) params.set('metrics', graphMetric);
        var start = Date.parse(claim.progress_started_at || '');
        if (isFinite(start)) {
          params.set('range', Math.min(60, Math.max(2, Math.ceil((Date.now() - start) / 86400000) + 1)));
        }
        links.push('<a href="/player/' + encodeURIComponent(claim.username) + '?' + esc(params.toString()) +
          '#playerQuestProof" target="_blank" rel="noopener">Review on player panel</a>');
        if (graphMetric) links.push('<span>Player graphs show daily activity for up to 60 days and may differ from this snapshot.</span>');
        if (key.indexOf('guild_raids_') === 0 && key !== 'guild_raids_total') {
          links.push('<span>The player graph shows total guild raids, not individual raid types.</span>');
        } else if (!graphMetric) {
          links.push('<span>This metric is not available in the player activity graph.</span>');
        }
      }
    }
    if (!links.length) links.push('<span>No proof was recorded for this claim.</span>');
    if (claim.reward_error) links.push('<span class="qa-error">' + esc(claim.reward_error) + '</span>');
    return '<div class="qa-proof">' + links.join('<br>') + '</div>';
  }

  function renderQueue() {
    var content = document.getElementById('qaContent');
    var claims = state.queue.pending_claims || [];
    var tickets = state.queue.le_tickets || [];
    var approvals = state.queue.privilege_approvals || [];
    var leOnly = !!(adminInfo && adminInfo.le_only);
    if (leOnly) queueFilter = 'rewards';
    var items = claims.map(function (claim) { return { type: 'claims', data: claim }; })
      .concat(tickets.map(function (ticket) { return { type: 'rewards', data: ticket }; }))
      .concat(approvals.map(function (approval) { return { type: 'permissions', data: approval }; }));
    items.sort(function (a, b) {
      var comparison = (a.data.created_at || '').localeCompare(b.data.created_at || '');
      return queueSort === 'oldest' ? comparison : -comparison;
    });
    var filters = leOnly ? [['rewards', 'LE rewards', tickets.length]] : [
      ['all', 'All', items.length],
      ['claims', 'Claims', claims.length],
      ['rewards', 'LE rewards', tickets.length],
    ];
    if (adminInfo && adminInfo.can_toggle) filters.push(['permissions', 'Permissions', approvals.length]);
    var visible = items.filter(function (item) { return queueFilter === 'all' || queueFilter === item.type; });
    content.innerHTML = '<div class="sa-q-filters">' + filters.map(function (filter) {
      return '<button class="sa-q-pill' + (queueFilter === filter[0] ? ' active' : '') +
        '" data-qa-filter="' + filter[0] + '">' + filter[1] + ' <span class="sa-q-count">' + filter[2] + '</span></button>';
    }).join('') + '<button class="sa-q-sort qa-sort-button" data-qa-sort>' +
      (queueSort === 'oldest' ? 'Oldest first' : 'Newest first') + '</button></div>' +
      (visible.length ? visible.map(function (item) {
        var entry = item.data;
        var isClaim = item.type === 'claims';
        var isPermission = item.type === 'permissions';
        var title = entry.quest_title || entry.quest_id;
        return '<article class="sa-q-card"><div class="sa-q-header"><div class="sa-q-header-left">' +
          '<span class="sa-q-user">' + esc(entry.username || entry.discord_id) + '</span><div class="sa-q-tags">' +
          '<span class="sa-q-type ' + (isClaim ? 'sa-q-type--purchase' : 'sa-q-type--donation') + '">' +
          (isClaim ? 'Quest claim' : isPermission ? 'Permission request' : 'LE reward') + '</span><span class="sa-q-slug">' +
          esc(isPermission ? entry.discord_id : title) +
          '</span></div></div><span class="sa-q-date">' + esc(formatDate(entry.created_at)) + '</span></div>' +
          (isPermission ? '<div class="sa-q-note">Requested: ' + esc(permissionName(entry.requested_level)) +
          ' | Previous: ' + esc(permissionName(entry.previous_level)) + '</div>' :
          isClaim ? '<div class="sa-q-note">' + window.QuestArt.rewardText(entry, entry.reward_choice) + '</div>' +
          proofHtml(entry) : '<div class="sa-q-metrics"><div class="sa-q-metric"><span class="sa-q-metric-label">Reward</span>' +
          '<span class="sa-q-metric-value">' + window.QuestArt.rewardText(entry) + '</span></div></div>') +
          '<div class="sa-q-actions">' + (isPermission
            ? '<button class="sa-q-btn sa-q-btn--primary" data-qa-permission-decision="approve" data-id="' + esc(entry.id) + '">Approve</button>' +
              '<button class="sa-q-btn sa-q-btn--reject" data-qa-permission-decision="reject" data-id="' + esc(entry.id) + '">Deny</button>'
            : !canEdit('queue') ? '' : isClaim
            ? '<button class="sa-q-btn sa-q-btn--primary" data-qa-approve="' + esc(entry.id) + '">Approve</button>' +
              '<button class="sa-q-btn sa-q-btn--reject" data-qa-reject="' + esc(entry.id) + '">Deny</button>'
            : '<button class="sa-q-btn sa-q-btn--primary" data-qa-paid="' + esc(entry.id) + '">Mark paid</button>') +
          '</div></article>';
      }).join('') : '<div class="shop-empty sa-q-empty">No items in queue</div>');
    content.querySelectorAll('[data-qa-filter]').forEach(function (button) {
      button.addEventListener('click', function () { queueFilter = button.getAttribute('data-qa-filter'); renderQueue(); });
    });
    content.querySelector('[data-qa-sort]').addEventListener('click', function () {
      queueSort = queueSort === 'oldest' ? 'newest' : 'oldest';
      renderQueue();
    });
    content.querySelectorAll('[data-qa-proof-image]').forEach(function (button) {
      var image = button.querySelector('img');
      image.addEventListener('error', function () {
        var item = button.parentElement;
        var gallery = item.parentElement;
        var media = gallery.parentElement;
        var index = Array.prototype.indexOf.call(gallery.children, item);
        button.hidden = true;
        item.querySelector('.qa-proof-image-error').hidden = false;
        if (!gallery.querySelector('[data-qa-proof-image]:not([hidden])')) {
          media.querySelector('.qa-proof-image-hint').hidden = true;
        }
        if (button.getAttribute('data-qa-proof-image').indexOf('/uploads/') === 0) {
          media.querySelector('[data-qa-proof-link="' + index + '"]').hidden = true;
        }
      });
      button.addEventListener('click', function () {
        openProofImage(button);
      });
    });
    content.querySelectorAll('[data-qa-proof-pdf]').forEach(function (pdf) {
      fetch(pdf.getAttribute('src'), { method: 'HEAD' }).then(function (response) {
        if (response.status !== 404 && response.status !== 410) return;
        pdf.hidden = true;
        pdf.parentElement.querySelector('a').hidden = true;
        pdf.parentElement.querySelector('.qa-proof-pdf-error').hidden = false;
      }).catch(function () {});
    });
    content.querySelectorAll('[data-qa-approve]').forEach(function (button) {
      button.addEventListener('click', function () { reviewClaim(button.getAttribute('data-qa-approve')); });
    });
    content.querySelectorAll('[data-qa-reject]').forEach(function (button) {
      button.addEventListener('click', function () {
        var id = button.getAttribute('data-qa-reject');
        var claim = claims.find(function (entry) { return entry.id === id; });
        openDenial('claim', id, claim && claim.reward_error);
      });
    });
    content.querySelectorAll('[data-qa-paid]').forEach(function (button) {
      button.addEventListener('click', function () { markLePaid(button.getAttribute('data-qa-paid')); });
    });
    content.querySelectorAll('[data-qa-permission-decision]').forEach(function (button) {
      button.addEventListener('click', function () {
        if (button.getAttribute('data-qa-permission-decision') === 'reject') {
          openDenial('permission', button.getAttribute('data-id'));
          return;
        }
        button.disabled = true;
        post('/api/admin/quests/privilege-approvals/' + encodeURIComponent(button.getAttribute('data-id')) +
          '/' + button.getAttribute('data-qa-permission-decision'), {}).then(function (result) {
          if (!result.ok) throw new Error(result.data.error || 'Unable to review permission request');
          showToast('Permission request reviewed.', 'success');
          loadAdmin(true);
        }).catch(function (error) { button.disabled = false; showToast(error.message, 'warn'); });
      });
    });
  }

  function renderPlayers() {
    var content = document.getElementById('qaContent');
    if (!playersLoaded) {
      content.innerHTML = playersError ? '<div class="shop-empty">' + esc(playersError) + '</div>' :
        '<div class="shop-loading"><span class="loading-spinner"></span> Loading users\u2026</div>';
      return;
    }
    var focused = document.activeElement && document.activeElement.id === 'qaPlayerSearch';
    var cursor = focused ? document.activeElement.selectionStart : 0;
    var cursorEnd = focused ? document.activeElement.selectionEnd : 0;
    var search = playerFilters.search.toLowerCase().trim();
    var players = (state.players || []).filter(function (player) {
      var matches = [player.username, player.uuid, player.discord_id].some(function (value) {
        return String(value || '').toLowerCase().indexOf(search) !== -1;
      }) || (player.aliases || []).some(function (alias) { return String(alias || '').toLowerCase().indexOf(search) !== -1; });
      if (playerFilters.activity === 'pending') matches = matches && player.pending > 0;
      if (playerFilters.activity === 'completed') matches = matches && player.completed > 0;
      return matches;
    });
    players.sort(function (a, b) {
      if (playerFilters.sort === 'name') return (a.username || a.uuid || '').localeCompare(b.username || b.uuid || '');
      if (playerFilters.sort === 'claims') return (b.claims || 0) - (a.claims || 0);
      if (playerFilters.sort === 'recent') return (b.last_updated || '').localeCompare(a.last_updated || '');
      return (b.quest_points || 0) - (a.quest_points || 0);
    });
    var pages = Math.max(1, Math.ceil(players.length / 10));
    playerPage = Math.min(playerPage, pages);
    var shown = players.slice((playerPage - 1) * 10, playerPage * 10);
    var activityOptions = [
      { value: '', label: 'All users' }, { value: 'pending', label: 'Pending claims' },
      { value: 'completed', label: 'Completed quests' },
    ];
    var sortOptions = [
      { value: 'name', label: 'A\u2192Z' }, { value: 'points', label: 'Most quest points' },
      { value: 'claims', label: 'Most claims' }, { value: 'recent', label: 'Most recent' },
    ];
    content.innerHTML = '<div class="sa-filter-bar">' +
      '<input class="sa-filter-input" id="qaPlayerSearch" placeholder="Search username\u2026" maxlength="32" value="' +
      esc(playerFilters.search) + '">' +
      '<select class="sa-filter-input" id="qaPlayerActivity" aria-label="Filter users">' +
      options(activityOptions, playerFilters.activity) + '</select>' +
      '<select class="sa-filter-input" id="qaPlayerSort" aria-label="Sort users">' +
      options(sortOptions, playerFilters.sort) + '</select></div>' +
      '<div class="su-count">' + players.length + ' user' + (players.length === 1 ? '' : 's') + '</div>' +
      (shown.length ? '<div class="sa-table su-table qa-player-table"><div class="sa-row sa-header su-row">' +
        '<span></span><span>User</span><span>Quest points</span><span>Badge</span><span>Claims</span><span>Last activity</span><span>Status</span><span>Privileges</span><span></span></div>' +
        shown.map(function (player) {
          var isOpen = openPlayer === player.uuid;
          var history = player.history || [];
          var isUuid = /^[0-9a-f]{8}-/i.test(player.uuid || '');
          var name = player.username || (isUuid ? player.uuid.substring(0, 8) + '\u2026' : player.uuid) || player.discord_id;
          var tag = player.discord_id || (player.username && isUuid ? player.uuid.substring(0, 8) + '\u2026' : '');
          var canManage = canEdit('users') && adminInfo && Number(adminInfo.level) >= 2 && player.discord_id && player.roles_verified !== false &&
            player.discord_id !== String((window.state.user || {}).id || '') &&
            Math.max(Number(player.rank_level || 0), Number(player.default_rank_level || 0)) < Number(adminInfo.level);
          var isActive = player.last_updated && player.last_updated >= new Date(Date.now() - 30 * 24 * 3600000).toISOString();
          var isDefault = player.permission_override_level == null;
          return '<div class="sa-row su-row su-user-row' + (isOpen ? ' su-row--open' : '') +
            '" data-qa-player="' + esc(player.uuid) + '" role="button" tabindex="0" aria-expanded="' + isOpen + '">' +
            '<span class="su-expand" data-label="Details">' + userIcons.chevron + '</span>' +
            '<span class="su-user-cell" data-label="User"><span class="su-username">' + esc(name) +
            '</span>' + (tag ? '<span class="su-tag">' + esc(tag) + '</span>' : '') + '</span>' +
            '<span class="su-ep-total" data-label="Quest points">' + Number(player.quest_points || 0).toLocaleString() + '</span>' +
            '<span data-label="Badge"><span class="su-status su-status--creator">' + esc(player.badge || 'No Badge') + '</span></span>' +
            '<span data-label="Claims">' + Number(player.claims || 0).toLocaleString() + '</span>' +
            '<span class="su-date" data-label="Last activity">' + esc(formatDate(player.last_updated)) + '</span>' +
            '<span class="su-status-cell" data-label="Status">' +
              (player.board_banned ? '<span class="su-status su-status--banned">Board ban</span>' : '') +
              (player.admin_banned ? '<span class="su-status su-status--banned">Admin ban</span>' : '') +
              '<span class="su-status su-status--' + (isActive ? 'active">Active' : 'inactive">Inactive') + '</span></span>' +
            '<span class="su-priv-cell" data-label="Privileges"><span class="su-status su-status--priv-' +
              (player.rank_level >= 3 ? 'owner' : !isDefault ? 'override' : player.rank_level >= 2 ? 'parliament' : player.rank_level >= 1 ? 'chief' : 'default') +
              '" title="' + (isDefault ? 'Default privilege level' : 'Custom privilege override') + '">' +
              esc(player.roles_verified === false ? 'Unverified' : player.hr_access ? 'HR' :
                player.rank_level ? permissionName(player.rank_level) : 'Default') + '</span></span>' +
            '<span class="su-manage-cell' + (canManage ? '' : ' su-manage-cell--empty') + '" data-label="Manage">' + (canManage ?
              '<button class="su-manage-btn su-perm-btn" data-qa-permissions="' + esc(player.uuid) + '" title="Edit permissions" aria-label="Edit permissions">' + userIcons.permissions + '</button>' +
              '<button class="su-manage-btn" data-qa-manage="' + esc(player.uuid) + '" title="Manage user" aria-label="Manage user">' + userIcons.gear + '</button>' : '') +
            '</span></div>' +
            (isOpen ? '<div class="su-drawer"><div class="su-metrics">' +
              [[player.quest_points || 0, 'Quest points'], [player.completed || 0, 'Completed'],
                [player.pending || 0, 'Pending'], [player.claims || 0, 'Claims']].map(function (metric) {
                  return '<div class="su-metric"><div class="su-metric-val">' + esc(metric[0]) +
                    '</div><div class="su-metric-lbl">' + esc(metric[1]) + '</div></div>';
                }).join('') + '</div><div class="su-cards"><div class="su-card"><div class="su-card-title">Account</div>' +
              '<div class="su-card-row"><span>UUID</span><span>' +
              esc(String(player.uuid || '').indexOf('discord:') === 0 ? 'Not linked' : player.uuid) + '</span></div>' +
              '<div class="su-card-row"><span>Discord ID</span><span>' + esc(player.discord_id || 'Not available') +
              '</span></div></div><div class="su-card"><div class="su-card-title">Recent quests</div>' +
              (history.length ? history.map(function (claim) {
                return '<div class="su-card-row"><span>' + esc(claim.quest) + '</span><span>' +
                  esc(String(claim.status).replace(/_/g, ' ')) + '</span></div>';
              }).join('') : '<div class="su-card-row"><span>No claims yet.</span></div>') + '</div></div></div>' : '');
        }).join('') + '</div><div class="sa-pagination">' +
        '<button class="shop-modal-btn shop-modal-btn--cancel sa-page-btn" data-qa-page="prev"' +
        (playerPage <= 1 ? ' disabled' : '') + '>Prev</button><span class="sa-page-info">Page ' + playerPage +
        ' of ' + pages + '</span><button class="shop-modal-btn shop-modal-btn--cancel sa-page-btn" data-qa-page="next"' +
        (playerPage >= pages ? ' disabled' : '') + '>Next</button></div>'
        : '<div class="shop-empty">No users found.</div>');
    var searchInput = document.getElementById('qaPlayerSearch');
    searchInput.addEventListener('input', function () {
      playerFilters.search = this.value; playerPage = 1; openPlayer = null; renderPlayers();
    });
    if (focused) { searchInput.focus(); searchInput.setSelectionRange(cursor, cursorEnd); }
    document.getElementById('qaPlayerActivity').addEventListener('change', function () {
      playerFilters.activity = this.value; playerPage = 1; openPlayer = null; renderPlayers();
    });
    document.getElementById('qaPlayerSort').addEventListener('change', function () {
      playerFilters.sort = this.value; playerPage = 1; openPlayer = null; renderPlayers();
    });
    content.querySelectorAll('[data-qa-player]').forEach(function (row) {
      function toggle() {
        var uuid = row.getAttribute('data-qa-player');
        openPlayer = openPlayer === uuid ? null : uuid;
        renderPlayers();
      }
      row.addEventListener('click', function (event) { if (!event.target.closest('button')) toggle(); });
      row.addEventListener('keydown', function (event) {
        if (event.target.closest('button')) return;
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toggle(); }
      });
    });
    content.querySelectorAll('[data-qa-manage]').forEach(function (button) {
      button.addEventListener('click', function () {
        var player = players.find(function (item) { return item.uuid === button.getAttribute('data-qa-manage'); });
        if (player) openPlayerManagement(player);
      });
    });
    content.querySelectorAll('[data-qa-permissions]').forEach(function (button) {
      button.addEventListener('click', function () {
        var player = players.find(function (item) { return item.uuid === button.getAttribute('data-qa-permissions'); });
        if (player) openPlayerPermissions(player);
      });
    });
    content.querySelectorAll('[data-qa-page]').forEach(function (button) {
      button.addEventListener('click', function () {
        playerPage += button.getAttribute('data-qa-page') === 'prev' ? -1 : 1;
        openPlayer = null;
        renderPlayers();
      });
    });
  }

  function savePlayerAccess(player, path, data, button) {
    button.disabled = true;
    post('/api/admin/quests/users/' + encodeURIComponent(player.discord_id) + path, data)
      .then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to update user');
        closeModal();
        showToast('Quest user updated.', 'success');
        loadAdmin(true);
      }).catch(function (error) {
        button.disabled = false;
        showToast(error.message || 'Unable to update user.', 'warn');
      });
  }

  function openPlayerPermissions(player, pending) {
    var current = player.hr_access ? 0.5 : Number(player.rank_level || 0);
    var defaultLevel = Number(player.default_rank_level || 0);
    if (!defaultLevel && player.hr_role) defaultLevel = 0.5;
    var isDefault = player.permission_override_level == null;
    var maxLevel = Math.min(2, Number((adminInfo || {}).level || 0) - 1);
    var selected = pending == null ? current : pending;
    var hints = { 0: 'No Manage Quests access', 0.5: 'View quests and manage LE payouts',
      1: 'Quest management access', 2: 'Full quest administration' };
    openModal('<button class="modal-close" data-qa-modal-close aria-label="Close">&times;</button>' +
      '<div class="shop-modal-title">Edit permissions \u00b7 ' + esc(player.username || player.discord_id) + '</div>' +
      '<div class="shop-modal-body su-perm-body"><div class="su-manage-section">' +
      '<div class="su-manage-section-title">Permission level</div><div class="su-perm-summary">' +
      '<div><span class="su-perm-summary-label">Current</span><strong id="qaPermCurrent"></strong></div>' +
      '<div><span class="su-perm-summary-label">Default</span><strong>' + esc(permissionName(defaultLevel)) + '</strong></div>' +
      '<div><span class="su-perm-summary-label">Source</span><strong id="qaPermSource"></strong></div></div>' +
      '<div class="su-perm-chips" id="qaPermChips">' + [0, 0.5, 1, 2].filter(function (level) {
        if (level === 0.5 && !(player.hr_role && (defaultLevel === 0.5 || current === 0.5))) return false;
        return level <= maxLevel;
      }).map(function (level) {
        return '<button type="button" class="su-perm-chip' + (level === defaultLevel ? ' su-perm-chip--default' : '') +
          '" data-qa-perm-level="' + level + '"><span class="su-perm-chip-label">' + esc(permissionName(level)) +
          (level === defaultLevel ? ' (default)' : '') + '</span><span class="su-perm-chip-hint">' + hints[level] + '</span></button>';
      }).join('') + '</div><div class="ie-hint">You can assign up to <strong>' +
      esc(permissionName(maxLevel)) + '</strong> (your level minus one).</div>' +
      '<div class="su-perm-warning su-perm-warning--hidden" id="qaPermWarning">' +
      'This is not the user\'s default permission level. Confirm before applying a custom override.</div>' +
      '</div></div><div class="shop-modal-actions su-perm-actions">' +
      '<button type="button" class="shop-modal-btn shop-modal-btn--cancel" id="qaResetPermission">Reset to default</button>' +
      '<button type="button" class="shop-modal-btn shop-modal-btn--confirm" id="qaSavePermission">Save</button></div>', 'qa-user-modal');
    function sync() {
      var dirty = selected !== current;
      panel.querySelectorAll('[data-qa-perm-level]').forEach(function (chip) {
        chip.classList.toggle('active', Number(chip.getAttribute('data-qa-perm-level')) === selected);
      });
      document.getElementById('qaPermCurrent').textContent = permissionName(dirty ? selected : current);
      document.getElementById('qaPermSource').textContent = dirty
        ? selected === defaultLevel && !isDefault ? 'Reset to default (pending save)' : 'Custom override (pending save)'
        : !isDefault ? 'Custom override' : current < defaultLevel ? 'Privilege not approved' : 'Default (Discord roles)';
      document.getElementById('qaPermWarning').classList.toggle('su-perm-warning--hidden', !dirty || selected === defaultLevel);
      document.getElementById('qaResetPermission').style.display = isDefault ? 'none' : '';
      document.getElementById('qaSavePermission').style.display = dirty ? '' : 'none';
    }
    panel.querySelectorAll('[data-qa-perm-level]').forEach(function (chip) {
      chip.addEventListener('click', function () { selected = Number(chip.getAttribute('data-qa-perm-level')); sync(); });
    });
    function confirmPermission(reset) {
      var title = reset ? 'Reset to default' : 'Confirm permission change';
      var text = reset ? 'Reset to the default privilege level (' + permissionName(defaultLevel) + ')?' :
        'Apply ' + permissionName(selected) + ' as a custom permission override?';
      openModal('<button class="modal-close" id="qaPermCancelClose" aria-label="Close">&times;</button>' +
        '<div class="shop-modal-title">' + title + '</div><div class="shop-modal-body">' + esc(text) + '</div>' +
        '<div class="shop-modal-actions"><button class="shop-modal-btn shop-modal-btn--cancel" id="qaPermCancel">Cancel</button>' +
        '<button class="shop-modal-btn shop-modal-btn--confirm" id="qaPermConfirm">' + (reset ? 'Reset' : 'Confirm') + '</button></div>', 'qa-user-modal');
      document.getElementById('qaPermCancelClose').onclick = document.getElementById('qaPermCancel').onclick =
        function () { openPlayerPermissions(player, selected); };
      document.getElementById('qaPermConfirm').onclick = function () {
        savePlayerAccess(player, '/permissions', reset ? { reset: true } : { level: selected }, this);
      };
    }
    document.getElementById('qaSavePermission').addEventListener('click', function () {
      if (selected === current) return;
      confirmPermission((selected === defaultLevel || selected === 0.5) && !isDefault);
    });
    document.getElementById('qaResetPermission').addEventListener('click', function () {
      if (defaultLevel > maxLevel) { showToast('Cannot reset to a level above your own.', 'warn'); return; }
      confirmPermission(true);
    });
    sync();
  }

  function openPlayerManagement(player) {
    openModal('<button class="modal-close" data-qa-modal-close aria-label="Close">&times;</button>' +
      '<div class="shop-modal-title">Manage ' + esc(player.username || player.discord_id) + '</div>' +
      '<div class="shop-modal-body su-manage-body"><div class="su-manage-section">' +
      '<div class="su-manage-section-title">Access Control</div><div class="su-manage-actions">' +
      ['board', 'admin'].map(function (scope) {
        var banned = scope === 'board' ? player.board_banned : player.admin_banned;
        return '<button class="shop-modal-btn shop-modal-btn--' + (banned ? 'confirm' : 'cancel') +
          ' su-manage-action-btn" data-qa-ban="' + scope + '"' +
          (banned ? '' : ' style="color:var(--danger);border-color:var(--danger)"') + '>' +
          (banned ? 'Unban from ' : 'Ban from ') + (scope === 'board' ? 'quest board' : 'manage quests') + '</button>';
      }).join('') + '</div></div></div>', 'qa-user-modal');
    panel.querySelectorAll('[data-qa-ban]').forEach(function (button) {
      button.addEventListener('click', function () {
        var scope = button.getAttribute('data-qa-ban');
        var banned = !(scope === 'board' ? player.board_banned : player.admin_banned);
        var label = scope === 'board' ? 'quest board' : 'manage quests';
        openModal('<button class="modal-close" id="qaBanClose" aria-label="Close">&times;</button>' +
          '<div class="shop-modal-title">' + (banned ? 'Ban ' : 'Unban ') + esc(player.username || player.discord_id) +
          ' from ' + label + '</div><div class="shop-modal-body">' +
          (banned ? '<label class="shop-modal-input-label" for="qaBanReason">Reason (required)</label>' +
            '<textarea class="shop-modal-input" id="qaBanReason" placeholder="Reason for ban\u2026" maxlength="200" rows="2"></textarea>' :
            '<p>Are you sure you want to restore access?</p>') +
          '<p style="color:var(--text-faint);font-size:0.75rem;margin:6px 0 0">The user will be notified via DM.</p></div>' +
          '<div class="shop-modal-actions"><button class="shop-modal-btn shop-modal-btn--cancel" id="qaBanCancel">Cancel</button>' +
          '<button class="shop-modal-btn shop-modal-btn--' + (banned ? 'cancel' : 'confirm') + '" id="qaBanConfirm"' +
          (banned ? ' style="color:var(--danger);border-color:var(--danger)"' : '') + '>' +
          (banned ? 'Ban user' : 'Unban user') + '</button></div>', 'qa-user-modal');
        document.getElementById('qaBanClose').onclick = document.getElementById('qaBanCancel').onclick =
          function () { openPlayerManagement(player); };
        document.getElementById('qaBanConfirm').onclick = function () {
          var reason = banned ? document.getElementById('qaBanReason').value.trim() : '';
          if (banned && !reason) { showToast('Reason is required.', 'warn'); return; }
          savePlayerAccess(player, '/ban', { scope: scope, banned: banned, reason: reason }, this);
        };
      });
    });
  }

  function renderLogs() {
    var content = document.getElementById('qaContent');
    var logs = state.logs || [];
    var actions = logFilters.view === 'changes'
      ? ['quest_created', 'quest_updated', 'quest_status', 'quest_deleted', 'quests_reordered',
        'quest_permission_requested', 'quest_permission_approved', 'quest_permission_rejected',
        'quest_permission_set', 'quest_permission_reset', 'quest_board_banned', 'quest_board_unbanned',
        'quest_admin_banned', 'quest_admin_unbanned', 'quest_settings_updated']
      : ['claim_submitted', 'claim_approved', 'claim_rejected', 'claim_rewarded', 'claim_reward_failed',
        'claim_override', 'le_ticket_created', 'le_paid'];
    function label(value) {
      return String(value || '').replace(/_/g, ' ').replace(/\b\w/g, function (letter) { return letter.toUpperCase(); });
    }
    function detailValue(value, key) {
      if (value == null || value === '') return 'Not set';
      if (key === 'reward_choice') return value === 'all_ep' ? 'All EP' : value === 'ep_le' ? 'EP + LE' : String(value);
      if ((key === 'level' || key === 'requested_level' || key === 'previous_level') && typeof value === 'number') {
        return permissionName(value);
      }
      if (typeof value === 'boolean') return value ? 'Yes' : 'No';
      if (Array.isArray(value)) return value.length ? value.map(function (item) { return detailValue(item); }).join(', ') : 'None';
      if (typeof value === 'object') {
        if ('before' in value && 'after' in value) return detailValue(value.before) + ' → ' + detailValue(value.after);
        return Object.keys(value).map(function (field) {
          return label(field) + ': ' + detailValue(value[field], field);
        }).join(', ') || 'None';
      }
      return String(value);
    }
    content.innerHTML = '<div class="sa-filter-bar qa-log-filters">' +
      '<select class="sa-filter-input" id="qaLogView" aria-label="Log category">' +
        options([{ value: 'activity', label: 'Activity' }, { value: 'changes', label: 'Changes' }], logFilters.view) + '</select>' +
      '<input class="sa-filter-input" id="qaLogActor" placeholder="Actor" aria-label="Actor" value="' + esc(logFilters.actor) + '">' +
      '<input class="sa-filter-input" id="qaLogTarget" placeholder="Quest or target" aria-label="Quest or target" value="' + esc(logFilters.target) + '">' +
      '<select class="sa-filter-input" id="qaLogAction" aria-label="Action"><option value="">All actions</option>' +
        options(actions.map(function (action) { return { value: action, label: label(action) }; }), logFilters.action) + '</select>' +
      '<input type="date" class="sa-filter-input" id="qaLogFrom" aria-label="From date" value="' + esc(logFilters.date_from) + '">' +
      '<input type="date" class="sa-filter-input" id="qaLogTo" aria-label="To date" value="' + esc(logFilters.date_to) + '">' +
      '<button type="button" class="shop-modal-btn shop-modal-btn--confirm" id="qaLogSearch">Search</button></div>' +
      '<div class="sa-table qa-log-table"><div class="sa-row sa-header"><span>Time</span><span>Actor</span><span>Action</span><span>Target</span><span>Details</span></div>' +
      (logs.length ? logs.map(function (entry) {
        var details = entry.display_details || entry.details || {};
        var summary = Object.keys(details).map(function (key) {
          return (key === 'message' ? '' : label(key) + ': ') + detailValue(details[key], key);
        }).join(' | ');
        return '<div class="sa-row"><span data-label="Time">' + esc(formatDate(entry.timestamp)) +
          '</span><span data-label="Actor">' + esc(entry.actor) +
          '</span><span data-label="Action"><span class="sa-log-type sa-log-type--change">' + esc(label(entry.action)) +
          '</span></span><span data-label="Target">' + esc(entry.target_name || 'Unknown target') +
          '</span><span data-label="Details">' + esc(summary || 'No additional details were recorded.') + '</span></div>';
      }).join('') : '<div class="shop-empty">No records found.</div>') + '</div>' +
      '<div class="sa-pagination"><button class="shop-modal-btn shop-modal-btn--cancel sa-page-btn" data-qa-log-page="-1"' +
      (logPage <= 1 ? ' disabled' : '') + '>Prev</button><span class="sa-page-info">Page ' + logPage + ' of ' + logPages +
      '</span><button class="shop-modal-btn shop-modal-btn--cancel sa-page-btn" data-qa-log-page="1"' +
      (logPage >= logPages ? ' disabled' : '') + '>Next</button></div>';
    document.getElementById('qaLogView').addEventListener('change', function () {
      logFilters.view = this.value;
      logFilters.action = '';
      logPage = 1;
      loadLogs();
    });
    document.getElementById('qaLogSearch').addEventListener('click', function () {
      logFilters.actor = document.getElementById('qaLogActor').value.trim();
      logFilters.target = document.getElementById('qaLogTarget').value.trim();
      logFilters.action = document.getElementById('qaLogAction').value;
      logFilters.date_from = document.getElementById('qaLogFrom').value;
      logFilters.date_to = document.getElementById('qaLogTo').value;
      logPage = 1;
      loadLogs();
    });
    content.querySelectorAll('[data-qa-log-page]').forEach(function (button) {
      button.addEventListener('click', function () {
        logPage += Number(button.getAttribute('data-qa-log-page'));
        loadLogs();
      });
    });
  }

  function logUrl() {
    var params = new URLSearchParams(logFilters);
    params.set('page', logPage);
    return '/api/admin/quests/logs?' + params.toString();
  }

  function loadLogs() {
    var sequence = ++logRequest;
    var generation = sessionGeneration;
    request(logUrl()).then(function (result) {
      if (sequence !== logRequest || generation !== sessionGeneration) return;
      if (!result.ok) throw new Error(result.data.error || 'Unable to load logs');
      state.logs = result.data.logs || [];
      logPage = result.data.page || 1;
      logPages = result.data.total_pages || 1;
      if (activeTab === 'logs') renderLogs();
    }).catch(function (error) { showToast(error.message || 'Unable to load logs.', 'warn'); });
  }

  function renderContent() {
    if (!canShow(activeTab)) {
      document.getElementById('qaContent').innerHTML = '<div class="shop-empty">Manage Quests is unavailable during maintenance.</div>';
      return;
    }
    if (!loaded) {
      document.getElementById('qaContent').innerHTML =
        '<div class="shop-loading"><span class="loading-spinner"></span> Loading quests\u2026</div>';
      return;
    }
    if (activeTab === 'quests') renderQuestList();
    if (activeTab === 'queue') renderQueue();
    if (activeTab === 'users') renderPlayers();
    if (activeTab === 'logs') renderLogs();
  }

  function closeModal() {
    var backdrop = document.getElementById('qaModalBackdrop');
    if (!backdrop) return;
    if (window.CustomSelect) window.CustomSelect.close();
    backdrop.classList.remove('open');
    backdrop.setAttribute('aria-hidden', 'true');
    backdrop.onkeydown = null;
    backdrop.innerHTML = '';
    if (proofImageTrigger && proofImageTrigger.isConnected) proofImageTrigger.focus();
    proofImageTrigger = null;
  }

  function openModal(content, modalClass) {
    var backdrop = document.getElementById('qaModalBackdrop');
    if (!backdrop) return;
    backdrop.innerHTML = '<div class="shop-modal ' + (modalClass || 'ie-modal qa-modal') +
      '" role="dialog" aria-modal="true">' + content + '</div>';
    backdrop.classList.add('open');
    backdrop.setAttribute('aria-hidden', 'false');
    backdrop.onclick = function (event) {
      if (event.target === backdrop) closeModal();
    };
    backdrop.querySelectorAll('[data-qa-modal-close]').forEach(function (button) {
      button.addEventListener('click', closeModal);
    });
    if (window.CustomSelect) backdrop.querySelectorAll('select').forEach(function (select) {
      window.CustomSelect.upgrade(select);
    });
  }

  function openProofImage(button) {
    proofImageTrigger = button;
    var url = button.getAttribute('data-qa-proof-image');
    openModal(
      '<button type="button" class="modal-close" data-qa-modal-close aria-label="Close">&times;</button>' +
      '<div class="shop-modal-title" id="qaProofTitle">Quest proof</div>' +
      '<div class="qa-proof-image-view"><img src="' + esc(url) + '" alt="Submitted quest proof" referrerpolicy="no-referrer"></div>' +
      '<div class="shop-modal-actions"><button type="button" class="shop-modal-btn shop-modal-btn--cancel" data-qa-proof-zoom>View full size</button>' +
      '<button type="button" class="shop-modal-btn shop-modal-btn--confirm" data-qa-modal-close>Close</button></div>',
      'qa-proof-modal'
    );
    var backdrop = document.getElementById('qaModalBackdrop');
    var modal = backdrop.querySelector('.qa-proof-modal');
    modal.setAttribute('aria-labelledby', 'qaProofTitle');
    var zoom = modal.querySelector('[data-qa-proof-zoom]');
    zoom.addEventListener('click', function () {
      var zoomed = modal.classList.toggle('qa-proof-modal--zoomed');
      zoom.textContent = zoomed ? 'Fit to window' : 'View full size';
    });
    backdrop.onkeydown = function (event) { if (event.key === 'Escape') closeModal(); };
    modal.querySelector('[data-qa-modal-close]').focus();
  }

  function options(values, selected) {
    return values.map(function (value) {
      var item = typeof value === 'string' ? { value: value, label: value } : value;
      var key = item.value != null ? item.value : item.key;
      return '<option value="' + esc(key) + '"' +
        (key === selected ? ' selected' : '') + '>' +
        esc(item.label || key) + '</option>';
    }).join('');
  }

  function openQuestEditor(quest, viewOnly) {
    var editing = !!quest;
    quest = quest || {
      cadence: 'weekly', base_ep: 40, le_amount: 4, quest_points: 1,
      allow_ep_alternative: true, tags: [], once_only: false,
    };
    var tags = (quest.tags || []).slice();
    var ranks = quest.visible_to_ranks || [];
    var existingTags = {};
    (state.quests || []).forEach(function (item) {
      (item.tags || []).forEach(function (tag) { existingTags[tag] = true; });
    });
    function numericField(label, name, value, maxLength) {
      return '<div class="ie-field"><label class="ie-label" for="qa-' + name + '">' + label + '</label>' +
        '<input class="ie-input ie-num" id="qa-' + name + '" name="' + name +
        '" type="text" inputmode="numeric" pattern="[0-9]+" maxlength="' + maxLength +
        '" required value="' + esc(value == null ? '' : value) + '"></div>';
    }
    function toggle(name, label, checked) {
      return '<div class="sa-maint-toggle-row"><span class="sa-maint-toggle-text"><strong>' + label +
        '</strong></span><label class="settings-toggle"><input type="checkbox" name="' + name + '"' +
        (checked ? ' checked' : '') + ' aria-label="' + label +
        '"><span class="settings-toggle-track"><span class="settings-toggle-thumb"></span></span></label></div>';
    }
    openModal(
      '<button type="button" class="modal-close" data-qa-modal-close aria-label="Close">&times;</button>' +
      '<div class="shop-modal-title">' + (viewOnly ? 'View Quest' : editing ? 'Edit Quest' : 'New Quest') + '</div>' +
      '<form id="qaQuestForm"><div class="ie-form-scroll">' +
      '<div class="ie-section"><div class="ie-section-title">Basic Info</div><div class="ie-row">' +
      '<div class="ie-field ie-field--wide"><label class="ie-label" for="qaTitle">Title</label>' +
      '<input id="qaTitle" name="title" class="ie-input" required maxlength="80" value="' + esc(quest.title || '') + '"></div>' +
      '<div class="ie-field"><label class="ie-label" for="qaCadence">Cadence</label><select id="qaCadence" name="cadence" class="ie-input">' +
      options([{ value: 'weekly', label: 'Weekly' }, { value: 'monthly', label: 'Monthly' },
        { value: 'static', label: 'Static' }], quest.cadence) + '</select></div></div>' +
      '<div class="ie-field ie-field--full"><label class="ie-label" for="qaTags">Tags</label>' +
      '<div class="ie-tag-container" id="qaTagContainer"><input id="qaTags" class="ie-tag-ghost" list="qaTagList" ' +
      'placeholder="Type and press Space or Enter"></div><datalist id="qaTagList">' +
      Object.keys(existingTags).sort().map(function (tag) { return '<option value="' + esc(tag) + '">'; }).join('') +
      '</datalist>' + (viewOnly ? '' : '<div class="ie-hint">Press <code>Space</code> or <code>Enter</code> to add, ' +
      '<code>Backspace</code> on empty to remove last</div>') + '</div>' +
      '<div class="ie-field ie-field--full"><label class="ie-label" for="qaDescription">Requirement</label>' +
      '<textarea id="qaDescription" name="description" class="ie-input ie-textarea" maxlength="500" rows="4">' +
      esc(quest.description || '') + '</textarea></div></div>' +
      '<div class="ie-section"><div class="ie-section-title">Tracking &amp; Schedule</div><div class="ie-row">' +
      '<div class="ie-field"><label class="ie-label" for="qaMetric">Metric</label><select id="qaMetric" name="metric_key" class="ie-input">' +
      '<option value="">None (proof required)</option>' + options(state.metrics || [], quest.metric_key || '') + '</select></div>' +
      numericField('Target', 'metric_target', quest.metric_target, 6) + '</div>' +
      '<div class="ie-hint" id="qaCycleHint">Weekly and monthly quests follow their automatic cycle.</div>' +
      (quest.legacy_schedule ? '<div class="ie-hint">Old date limits still apply until removed.</div>' +
        toggle('clear_legacy_schedule', 'Remove old date limits', false) : '') +
      '<div class="ie-row" id="qaStaticSchedule"><div class="ie-field"><label class="ie-label" for="qaStart">Starts (UTC)</label>' +
      '<input id="qaStart" name="starts_at" class="ie-input" type="datetime-local" value="' + esc(quest.cadence === 'static' ? isoToLocal(quest.starts_at) : '') + '"></div>' +
      '<div class="ie-field"><label class="ie-label" for="qaEnd">Ends (UTC)</label>' +
      '<input id="qaEnd" name="ends_at" class="ie-input" type="datetime-local" value="' + esc(quest.cadence === 'static' ? isoToLocal(quest.ends_at) : '') + '"></div></div>' +
      toggle('once_only', 'Complete once only', quest.once_only) + '</div>' +
      '<div class="ie-section"><div class="ie-section-title">Rewards</div><div class="ie-row">' +
      numericField('Base EP', 'base_ep', quest.base_ep, 6) + numericField('LE', 'le_amount', quest.le_amount, 6) +
      numericField('Quest points', 'quest_points', quest.quest_points, 4) + '</div>' +
      toggle('allow_ep_alternative', 'Allow all-EP option', quest.allow_ep_alternative !== false) + '</div>' +
      '<div class="ie-section"><div class="ie-section-title">Visibility</div>' +
      '<div class="ie-field ie-field--full"><label class="ie-label">Visible to ranks</label>' +
      '<div class="ie-rank-chips">' + questRanks.map(function (rank) {
        var status = ranks.indexOf('!' + rank) !== -1 ? -1 : ranks.indexOf(rank) !== -1 ? 1 : 0;
        var label = rank.split(' ').map(function (word) { return word[0].toUpperCase() + word.slice(1); }).join(' ');
        return '<button type="button" class="ie-rank-chip" data-qa-rank="' + esc(rank) +
          '" data-state="' + status + '">' + esc(label) + '</button>';
      }).join('') + '</div><div class="ie-hint ie-rank-legend">' +
      '<span class="ie-rl-dot" style="background:var(--border)"></span>Neutral (no filter) &ensp;' +
      '<span class="ie-rl-dot" style="background:var(--gold)"></span>Include &ensp;' +
      '<span class="ie-rl-dot" style="background:var(--danger)"></span>Exclude' +
      (viewOnly ? '' : ' &ensp;- click to cycle') + '</div></div>' +
      '<div class="ie-row"><div class="ie-field"><label class="ie-label" for="qaJoinedFrom">Joined from (UTC)</label>' +
      '<input id="qaJoinedFrom" name="joined_from" class="ie-input" type="date" value="' + esc(quest.joined_from || '') + '"></div>' +
      '<div class="ie-field"><label class="ie-label" for="qaJoinedTo">Joined to (UTC)</label>' +
      '<input id="qaJoinedTo" name="joined_to" class="ie-input" type="date" value="' + esc(quest.joined_to || '') + '"></div></div>' +
      '<div class="ie-hint">Dates are inclusive. Leave blank for no restriction. If set, members need a linked account and a known guild join date.</div></div>' +
      '<div class="ie-section"><div class="ie-section-title">Quest Board Preview</div>' +
      '<canvas class="quest-card-image qa-art-preview" data-quest-art="preview" role="img" aria-label="Quest board preview"></canvas>' +
      (editing && !viewOnly ? '</div><div class="ie-section"><button type="button" class="sa-action-btn" data-qa-override="' +
        esc(quest.id) + '">Grant override</button>' : '') +
      '</div></div><div class="shop-modal-actions"><button type="button" class="shop-modal-btn shop-modal-btn--cancel" data-qa-modal-close>' +
      (viewOnly ? 'Close' : 'Cancel') + '</button>' +
      (viewOnly ? '' : '<button type="submit" class="shop-modal-btn shop-modal-btn--confirm">Save quest</button>') + '</div></form>'
    );
    var formElement = document.getElementById('qaQuestForm');
    var submit = formElement.querySelector('[type="submit"]');
    var baseline;
    formElement.querySelectorAll('[data-qa-rank]').forEach(function (chip) {
      chip.addEventListener('click', function () {
        var status = Number(chip.dataset.state);
        chip.dataset.state = status === 0 ? 1 : status === 1 ? -1 : 0;
        updateSaveButton();
      });
    });
    var override = formElement.querySelector('[data-qa-override]');
    if (override) override.addEventListener('click', function () { openOverrideEditor(quest); });
    var tagContainer = document.getElementById('qaTagContainer');
    var tagInput = document.getElementById('qaTags');
    function renderTags() {
      tagContainer.querySelectorAll('.ie-tag-pill').forEach(function (pill) { pill.remove(); });
      tags.forEach(function (tag, index) {
        var pill = document.createElement('span');
        pill.className = 'ie-tag-pill';
        pill.appendChild(document.createTextNode(tag));
        if (!viewOnly) {
          var remove = document.createElement('button');
          remove.type = 'button';
          remove.className = 'ie-tag-x';
          remove.setAttribute('aria-label', 'Remove ' + tag);
          remove.textContent = '\u00d7';
          remove.addEventListener('click', function () { tags.splice(index, 1); renderTags(); });
          pill.appendChild(remove);
        }
        tagContainer.insertBefore(pill, tagInput);
      });
      tagInput.placeholder = tags.length || viewOnly ? '' : 'Type and press Space or Enter';
      updateSaveButton();
    }
    function addTag() {
      var value = tagInput.value.replace(/,/g, '').trim().slice(0, 25);
      if (value && tags.length < 10 && !tags.some(function (tag) { return tag.toLowerCase() === value.toLowerCase(); })) {
        tags.push(value);
      }
      tagInput.value = '';
      renderTags();
    }
    tagInput.addEventListener('keydown', function (event) {
      if (event.key === 'Enter' || event.key === ' ' || event.key === ',') {
        event.preventDefault(); addTag();
      } else if (event.key === 'Backspace' && !tagInput.value && tags.length) {
        tags.pop(); renderTags();
      }
    });
    tagInput.addEventListener('blur', function () { if (tagInput.value.trim()) addTag(); });
    tagContainer.addEventListener('click', function (event) { if (event.target === tagContainer) tagInput.focus(); });
    renderTags();
    formElement.querySelectorAll('.ie-num').forEach(function (input) {
      input.addEventListener('input', function () { input.value = input.value.replace(/\D/g, ''); });
    });
    var metric = document.getElementById('qaMetric');
    var target = document.getElementById('qa-metric_target');
    var cadence = document.getElementById('qaCadence');
    function updateSchedule() {
      document.getElementById('qaStaticSchedule').hidden = cadence.value !== 'static';
      document.getElementById('qaCycleHint').hidden = cadence.value === 'static';
    }
    cadence.addEventListener('change', updateSchedule);
    updateSchedule();
    function updatePreview() {
      target.disabled = !metric.value;
      target.required = !!metric.value;
      target.setCustomValidity(metric.value && Number(target.value) <= 0 ? 'Enter a target greater than zero.' : '');
      if (window.QuestArt) window.QuestArt.render(formElement.querySelector('[data-quest-art]'), {
        title: formElement.elements.title.value,
        description: formElement.elements.description.value,
        metric_key: metric.value,
        base_ep: formElement.elements.base_ep.value,
        le_amount: formElement.elements.le_amount.value,
      });
    }
    formElement.addEventListener('input', updatePreview);
    metric.addEventListener('change', updatePreview);
    updatePreview();
    if (viewOnly) {
      formElement.querySelectorAll('input, select, textarea, button:not([data-qa-modal-close])').forEach(function (element) {
        if (element.tagName === 'TEXTAREA') element.readOnly = true;
        else element.disabled = true;
      });
      return;
    }
    function readQuest() {
      var form = new FormData(formElement);
      return {
        title: form.get('title'),
        description: form.get('description'),
        cadence: form.get('cadence'),
        tags: tags,
        visible_to_ranks: Array.from(formElement.querySelectorAll('[data-qa-rank]')).reduce(function (selected, chip) {
          if (chip.dataset.state !== '0') selected.push((chip.dataset.state === '-1' ? '!' : '') + chip.dataset.qaRank);
          return selected;
        }, []),
        joined_from: form.get('joined_from') || null,
        joined_to: form.get('joined_to') || null,
        metric_key: form.get('metric_key'),
        metric_target: form.get('metric_target'),
        starts_at: form.get('cadence') === 'static' ? localToIso(form.get('starts_at')) : null,
        ends_at: form.get('cadence') === 'static' ? localToIso(form.get('ends_at')) : null,
        base_ep: form.get('base_ep'),
        le_amount: form.get('le_amount'),
        quest_points: form.get('quest_points'),
        once_only: form.get('once_only') === 'on',
        clear_legacy_schedule: form.get('clear_legacy_schedule') === 'on',
        allow_ep_alternative: form.get('allow_ep_alternative') === 'on',
      };
    }
    function updateSaveButton() {
      if (editing && submit && baseline !== undefined && !submit.disabled) {
        submit.style.display = JSON.stringify(readQuest()) === baseline ? 'none' : '';
      }
    }
    if (editing) {
      baseline = JSON.stringify(readQuest());
      formElement.addEventListener('input', updateSaveButton);
      formElement.addEventListener('change', updateSaveButton);
      updateSaveButton();
    }
    formElement.addEventListener('submit', function (event) {
      event.preventDefault();
      if (submit.disabled) return;
      if (tagInput.value.trim()) addTag();
      var payload = readQuest();
      if (editing && JSON.stringify(payload) === baseline) {
        updateSaveButton();
        return;
      }
      submit.disabled = true;
      var save = editing
        ? put('/api/admin/quests/' + encodeURIComponent(quest.id), payload)
        : post('/api/admin/quests', payload);
      save.then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to save quest');
        closeModal();
        showToast('Quest saved.', 'success');
        loadAdmin(true);
      }).catch(function (error) {
        showToast(error.message || 'Unable to save quest.', 'warn');
        submit.disabled = false;
        updateSaveButton();
      });
    });
  }

  function openOverrideEditor(quest) {
    openModal(
      '<button type="button" class="modal-close" data-qa-modal-close aria-label="Close">&times;</button>' +
      '<div class="shop-modal-title">Grant override: ' + esc(quest.title) + '</div>' +
      '<div class="shop-modal-body">Award this quest outside normal verification.</div>' +
      '<form id="qaOverrideForm"><div class="ie-form-scroll">' +
      '<div class="ie-field"><label class="ie-label" for="qaOverrideDiscord">Discord ID</label>' +
      '<input id="qaOverrideDiscord" class="ie-input" name="discord_id" required inputmode="numeric"></div>' +
      '<div class="ie-field"><label class="ie-label" for="qaOverrideReward">Reward</label>' +
      '<select id="qaOverrideReward" class="ie-input" name="reward_choice"><option value="ep_le">' +
      window.QuestArt.rewardText(quest) + '</option>' +
      (quest.allow_ep_alternative && Number(quest.le_amount || 0) > 0 &&
        window.QuestArt.rewardText(quest, 'all_ep') !== 'No rewards'
        ? '<option value="all_ep">' + window.QuestArt.rewardText(quest, 'all_ep') + ' (all EP)</option>' : '') + '</select></div>' +
      '<div class="ie-field"><label class="ie-label" for="qaOverrideReason">Reason</label>' +
      '<textarea id="qaOverrideReason" class="ie-input ie-textarea" name="note" rows="3" required></textarea></div></div>' +
      '<div class="shop-modal-actions"><button type="button" class="shop-modal-btn shop-modal-btn--cancel" data-qa-modal-close>Cancel</button>' +
      '<button type="submit" class="shop-modal-btn shop-modal-btn--confirm">Grant override</button></div></form>'
    );
    document.getElementById('qaOverrideForm').addEventListener('submit', function (event) {
      event.preventDefault();
      var form = new FormData(event.currentTarget);
      post('/api/admin/quests/override', {
        discord_id: form.get('discord_id'),
        quest_id: quest.id,
        reward_choice: form.get('reward_choice'),
        note: form.get('note'),
      }).then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to grant override');
        closeModal();
        showToast('Quest override granted.', 'success');
        loadAdmin(true);
      }).catch(function (error) {
        showToast(error.message || 'Unable to grant override.', 'warn');
      });
    });
  }

  function setQuestStatus(id, status) {
    post('/api/admin/quests/' + encodeURIComponent(id) + '/status', { status: status })
      .then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to update quest');
        showToast('Quest status updated.', 'success');
        loadAdmin(true);
      })
      .catch(function (error) {
        showToast(error.message || 'Unable to update quest.', 'warn');
        renderQuestList();
      });
  }

  function deleteQuest(id) {
    request('/api/admin/quests/' + encodeURIComponent(id), { method: 'DELETE' })
      .then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to delete quest');
        showToast('Quest deleted.', 'success');
        loadAdmin(true);
      })
      .catch(function (error) { showToast(error.message || 'Unable to delete quest.', 'warn'); });
  }

  function openDenial(type, id, rewardError) {
    var isClaim = type === 'claim';
    openModal('<button type="button" class="modal-close" data-qa-modal-close aria-label="Close">&times;</button>' +
      '<div class="shop-modal-title">Deny ' + (isClaim ? 'quest claim' : 'permission request') + '</div>' +
      '<form id="qaDenyForm"><div class="shop-modal-body">' +
      (rewardError ? '<p class="qa-error">Some rewards may already have been granted. Denying this claim will not undo them.</p>' : '') +
      '<label class="shop-modal-input-label" for="qaDenyReason">Reason (required)</label>' +
      '<textarea class="shop-modal-input" id="qaDenyReason" maxlength="300" rows="3" required></textarea>' +
      '</div><div class="shop-modal-actions"><button type="button" class="shop-modal-btn shop-modal-btn--cancel" data-qa-modal-close>Cancel</button>' +
      '<button type="submit" class="shop-modal-btn shop-modal-btn--confirm">Deny</button></div></form>', 'qa-user-modal');
    var form = document.getElementById('qaDenyForm');
    var input = document.getElementById('qaDenyReason');
    input.focus();
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var reason = input.value.trim();
      if (!reason) { showToast('Reason is required.', 'warn'); return; }
      var submit = form.querySelector('[type="submit"]');
      submit.disabled = true;
      var url = isClaim ? '/api/admin/quests/claims/' + encodeURIComponent(id) + '/review' :
        '/api/admin/quests/privilege-approvals/' + encodeURIComponent(id) + '/reject';
      post(url, isClaim ? { action: 'reject', reason: reason } : { reason: reason }).then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to deny request');
        closeModal();
        showToast(isClaim ? 'Quest claim denied.' : 'Permission request denied.', 'success');
        loadAdmin(true);
      }).catch(function (error) {
        submit.disabled = false;
        showToast(error.message || 'Unable to deny request.', 'warn');
      });
    });
  }

  function reviewClaim(id) {
    post('/api/admin/quests/claims/' + encodeURIComponent(id) + '/review', { action: 'approve' })
      .then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to review claim');
        showToast('Quest claim approved.', 'success');
        loadAdmin(true);
      })
      .catch(function (error) { showToast(error.message || 'Unable to review claim.', 'warn'); });
  }

  function markLePaid(id) {
    var note = window.prompt('Optional fulfilment note:');
    if (note === null) return;
    post('/api/admin/quests/le-tickets/' + encodeURIComponent(id) + '/paid', { note: note })
      .then(function (result) {
        if (!result.ok) throw new Error(result.data.error || 'Unable to mark LE as paid');
        showToast('LE reward marked as paid.', 'success');
        loadAdmin(true);
      })
      .catch(function (error) { showToast(error.message || 'Unable to mark LE as paid.', 'warn'); });
  }

  function loadAdmin(force) {
    if (!panel.classList.contains('active')) return;
    if (!window.state || !window.state.loggedIn) {
      if (window.esiSessionPending) {
        if (!panel.querySelector('#qaTabs')) renderShell();
        return;
      }
      if (!panel.querySelector('.auth-gate')) {
        if (window.renderAuthGate) window.renderAuthGate(panel);
        else renderAccess('Log in with Discord to manage quests.');
      }
      return;
    }
    var user = String((window.state.user || {}).id || '');
    if (dataUser !== user) {
      if (dataUser !== null) {
        closeModal();
        state = { quests: [], metrics: [], queue: { pending_claims: [], le_tickets: [] }, players: [], logs: [] };
      }
      dataUser = user;
      loaded = false;
      playersLoaded = false;
      playersError = null;
    }
    if (!panel.querySelector('#qaTabs') || !loaded) renderShell();
    if (loading) {
      if (force || loadingUser !== user) refreshQueued = true;
      return;
    }
    if (loaded && !force) return;
    loading = true;
    loadingUser = user;
    var generation = sessionGeneration;
    var logsSequence = ++logRequest;
    var fetchPlayers = false;
    request('/api/admin/quests/state').then(function (result) {
      if (!result.ok) throw new Error(result.data.error || 'Unable to load quest permissions');
      if (generation !== sessionGeneration || !window.state || !window.state.loggedIn ||
          String((window.state.user || {}).id || '') !== user || dataUser !== user) return null;
      adminInfo = result.data;
      if (window.applyQuestAccess) window.applyQuestAccess(adminInfo, user);
      if (adminInfo.can_manage === false) {
        renderAccess(adminInfo.admin_banned ? 'You have been banned from Manage Quests.' :
          adminInfo.privilege_pending ? 'Your quest management privileges are pending owner approval.' : 'Insufficient permissions.');
        return null;
      }
      renderShell();
      var empty = Promise.resolve({ ok: true, data: {} });
      fetchPlayers = canShow('users') && activeTab === 'users';
      var players = fetchPlayers ? request('/api/admin/quests/users').then(function (result) {
        if (!result.ok || Array.isArray(result.data.users)) return result;
        return request('/api/admin/quests/players').then(function (fallback) {
          if (fallback.ok) fallback.data.users = fallback.data.players || [];
          return fallback;
        });
      }) : empty;
      return Promise.all([
        canShow('quests') ? request('/api/admin/quests') : empty,
        canShow('queue') ? request('/api/admin/quests/queue') : empty,
        canShow('logs') ? request(logUrl()) : empty,
        players,
      ]).then(function (results) { return { results: results, fetchedPlayers: fetchPlayers }; });
    }).then(function (response) {
      if (!response) return;
      if (generation !== sessionGeneration || !window.state || !window.state.loggedIn ||
          String((window.state.user || {}).id || '') !== user || dataUser !== user) return;
      var results = response.results;
      var failed = results.find(function (result) { return !result.ok; });
      if (failed) throw new Error(failed.data.error || 'Unable to load quest management');
      state.quests = results[0].data.quests || [];
      state.metrics = results[0].data.metrics || [];
      state.queue = results[1].data;
      if (response.fetchedPlayers) {
        state.players = results[3].data.users || [];
        playersLoaded = true;
        playersError = null;
      }
      if (logsSequence === logRequest) {
        state.logs = results[2].data.logs || [];
        logPage = results[2].data.page || 1;
        logPages = results[2].data.total_pages || 1;
      }
      loaded = true;
      renderShell();
      updateNavBadge(queueCount());
    }).catch(function (error) {
      if (!window.state || !window.state.loggedIn || String((window.state.user || {}).id || '') !== user || dataUser !== user) return;
      if (loaded && !playersLoaded && (fetchPlayers || activeTab === 'users')) {
        playersError = error.message || 'Could not load users.';
        if (activeTab === 'users') renderPlayers();
      } else if (loaded) showToast(error.message || 'Unable to refresh quest management.', 'warn');
      else if (panel.querySelector('#qaContent')) panel.querySelector('#qaContent').innerHTML =
        '<div class="shop-empty">' + esc(error.message || 'Unable to load quest management.') + '</div>';
    }).then(function () {
      loading = false;
      if (refreshQueued) {
        refreshQueued = false;
        loadAdmin(true);
      }
    });
  }

  function preloadBadge() {
    var sequence = ++badgeRequest;
    if (!window.state || !window.state.loggedIn) {
      sessionGeneration++;
      logRequest++;
      if (loading) refreshQueued = true;
      closeModal();
      dataUser = null;
      loaded = false;
      playersLoaded = false;
      playersError = null;
      openPlayer = null;
      state = { quests: [], metrics: [], queue: { pending_claims: [], le_tickets: [] }, players: [], logs: [] };
      adminInfo = null;
      badgeUser = null;
      window._questServerAccess = null;
      updateNavBadge(0);
      return;
    }
    var user = String((window.state.user || {}).id || '');
    if (badgeUser !== user) {
      badgeUser = user;
      adminInfo = null;
      updateNavBadge(0);
    }
    request('/api/admin/quests/state').then(function (result) {
      if (sequence !== badgeRequest || !window.state || !window.state.loggedIn ||
          String((window.state.user || {}).id || '') !== user || !result.ok) return;
      var previous = adminInfo;
      adminInfo = result.data;
      if (window.applyQuestAccess) window.applyQuestAccess(adminInfo, user);
      if (previous) {
        var settingsChanged = JSON.stringify(previous.settings) !== JSON.stringify(adminInfo.settings);
        var accessChanged = previous.can_manage !== adminInfo.can_manage || previous.le_only !== adminInfo.le_only ||
          previous.level !== adminInfo.level || previous.admin_banned !== adminInfo.admin_banned ||
          JSON.stringify(previous.effective_admin_settings) !== JSON.stringify(adminInfo.effective_admin_settings);
        if (settingsChanged || accessChanged) {
          if (panel.classList.contains('active')) loadAdmin(true);
          else loaded = false;
        }
        var boardPanel = document.getElementById('panel-quests');
        if ((settingsChanged || previous.board_banned !== adminInfo.board_banned) &&
            boardPanel && boardPanel.classList.contains('active') && window.loadQuestBoard) window.loadQuestBoard();
      }
      if (adminInfo.can_manage === false || !canShow('queue')) {
        updateNavBadge(0);
        return;
      }
      return request('/api/admin/quests/queue').then(function (queue) {
        if (sequence !== badgeRequest || !window.state || !window.state.loggedIn ||
            String((window.state.user || {}).id || '') !== user || !queue.ok) return;
        var data = queue.data;
        var count = (data.pending_claims || []).length + (data.le_tickets || []).length +
          (data.privilege_approvals || []).length;
        updateNavBadge(count);
      });
    }).catch(function () {});
  }

  function updateNavBadge(count) {
    var nav = document.querySelector('[data-panel="quests-admin"]');
    if (!nav) return;
    var badge = nav.querySelector('.nav-upcoming-badge');
    if (count) {
      if (!badge) {
        badge = document.createElement('span');
        badge.className = 'nav-upcoming-badge';
        badge.setAttribute('aria-hidden', 'true');
        nav.appendChild(badge);
      }
      badge.textContent = count > 9 ? '9+' : String(count);
      nav.setAttribute('title', count + ' pending item' + (count === 1 ? '' : 's') + ' in queue');
    } else {
      if (badge) badge.remove();
      nav.removeAttribute('title');
    }
  }

  new MutationObserver(function () {
    if (!panel.classList.contains('active')) return;
    var previous = activeTab;
    syncTabFromUrl();
    if (loaded && activeTab !== previous && panel.querySelector('#qaTabs')) renderShell();
    loadAdmin(activeTab === 'users' && !playersLoaded);
  }).observe(panel, { attributes: true, attributeFilter: ['class'] });

  window.addEventListener('popstate', function () {
    if (window.location.pathname.replace(/\/$/, '') !== '/quests/manage') return;
    syncTabFromUrl();
    if (!panel.classList.contains('active') || !panel.querySelector('#qaTabs')) return;
    renderShell();
    if (activeTab === 'users' && !playersLoaded) loadAdmin(true);
  });

  window.questsAdminOnLogin = function () {
    if (panel.classList.contains('active')) loadAdmin();
    preloadBadge();
  };
  window.preloadQuestAdminBadge = preloadBadge;
  if (window.state && window.state.loggedIn) preloadBadge();
  setInterval(function () { if (window.state && window.state.loggedIn) preloadBadge(); }, 60000);
  if (panel.classList.contains('active')) { syncTabFromUrl(); loadAdmin(); }
}());
