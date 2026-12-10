(function () {
  'use strict';

  var panel = document.getElementById('panel-applications');
  if (!panel) return;

  var guildApplications = null;
  var creator = null;
  var config = null;
  var selected = null;
  var dataUser = '';
  var generation = 0;
  var errors = {};

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function formRequirements(form) {
    var items = (form.requirements || []).slice();
    if (form.requireRank && !items.some(function (item) {
      return item.toLowerCase().indexOf(form.requireRank.toLowerCase()) !== -1;
    })) items.unshift('Must be at least ' + form.requireRank + ' rank.');
    if (form.requireCitizen && !items.some(function (item) {
      return item.toLowerCase().indexOf('citizen') !== -1;
    })) items.unshift('Must have the Sindrian Citizen role.');
    return items;
  }

  function userId() {
    return window.state && window.state.loggedIn && window.state.user
      ? String(window.state.user.id || '') : '';
  }

  function roles() {
    return (window.state && window.state.user && window.state.user.roles) || [];
  }

  function formatDate(value) {
    var date = new Date(value);
    return value && !isNaN(date.getTime())
      ? date.toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' }) : 'Unknown';
  }

  function pending(type) {
    if (!guildApplications) return null;
    return guildApplications.some(function (app) { return app.type === type; });
  }

  function creatorBlocked() {
    if (!creator) return true;
    var app = creator.application || {};
    return !!creator.is_creator || app.status === 'pending' ||
      !!(creator.cooldown_ends_at && Date.parse(creator.cooldown_ends_at) > Date.now());
  }

  window.ESIApplications = {
    isPending: pending,
    creatorStatus: function () { return creator; },
    creatorFailed: function () { return !!errors.creator; },
    creatorBlocked: creatorBlocked,
    refresh: refresh,
  };

  function notify() {
    window.dispatchEvent(new Event('esi-applications-updated'));
  }

  function request(url, options) {
    return fetch(url, Object.assign({ credentials: 'same-origin' }, options || {}))
      .then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (data) {
          return { ok: response.ok, status: response.status, data: data };
        });
      });
  }

  function refresh() {
    var current = ++generation;
    var id = userId();
    if (dataUser !== id) {
      selected = null;
      panel.innerHTML = '';
    }
    dataUser = id;
    guildApplications = null;
    creator = null;
    config = null;
    errors = {};
    notify();
    if (!id || window.esiSessionPending) {
      selected = null;
      render();
      return;
    }
    render();

    function valid() {
      return current === generation && userId() === id && !window.esiSessionPending;
    }

    function update() {
      if (!valid()) return;
      notify();
      render();
    }

    window.ESIApplicationConfig.ready.then(function () {
      if (!valid()) return;
      config = window.ESIApplicationConfig.get();
      if (!config.loaded) errors.config = true;
      update();
    });
    request('/api/applications').then(function (result) {
      if (!valid()) return;
      if (result.ok && Array.isArray(result.data.applications)) guildApplications = result.data.applications;
      else errors.guild = true;
      update();
    }).catch(function () {
      if (!valid()) return;
      errors.guild = true;
      update();
    });
    request('/api/shop/creator-apply/status').then(function (result) {
      if (!valid()) return;
      if (result.ok) creator = result.data;
      else errors.creator = true;
      update();
    }).catch(function () {
      if (!valid()) return;
      errors.creator = true;
      update();
    });
  }

  function formEntries() {
    if (!config || !config.loaded) return [];
    var forms = config.forms || {};
    var entries = [];
    (config.ranks || []).slice().reverse().forEach(function (role) {
      var type = (role.promotion || {}).formType;
      if (type && forms[type]) entries.push({ type: type, form: forms[type], role: role, group: 'Rank' });
    });
    (config.echelons || []).forEach(function (role) {
      if (role.applyForm && forms[role.applyForm]) {
        entries.push({ type: role.applyForm, form: forms[role.applyForm], role: role, group: 'Echelon' });
      }
    });
    return entries;
  }

  function availability(entry) {
    var userRoles = roles();
    var appPending = pending(entry.type);
    if (appPending === null) return { text: errors.guild ? 'Status unavailable' : 'Checking status...', disabled: true };
    if (appPending) return { text: 'Application pending', disabled: true };
    if (entry.group === 'Rank') {
      var ranks = config.ranks || [];
      var target = ranks.indexOf(entry.role);
      if (target >= 0 && ranks.slice(0, target + 1).some(function (rank) { return userRoles.indexOf(rank.id) !== -1; })) {
        return { text: 'Rank already held or surpassed', disabled: true };
      }
    } else if (userRoles.indexOf(entry.role.id) !== -1) {
      return { text: 'Role already held', disabled: true };
    }
    if (!window.ESIApplicationConfig.canApply(userRoles, entry.form)) {
      var requirement = entry.form.requireRank ? 'Requires ' + entry.form.requireRank + ' rank or above' : 'Requires Sindrian Citizen';
      return { text: requirement, disabled: true };
    }
    return { text: 'Available to apply', disabled: false };
  }

  function creatorAvailability() {
    if (!creator) return { text: errors.creator ? 'Status unavailable' : 'Checking status...', disabled: true };
    if (!config || !config.loaded) return { text: 'Checking requirements...', disabled: true };
    if (creator.is_creator) return { text: 'Already a Creator', disabled: true };
    if ((creator.application || {}).status === 'pending') return { text: 'Application pending', disabled: true };
    if (creator.cooldown_ends_at && Date.parse(creator.cooldown_ends_at) > Date.now()) {
      return { text: 'Reapply after ' + formatDate(creator.cooldown_ends_at), disabled: true };
    }
    if (!(config.ranks || []).some(function (rank) { return roles().indexOf(rank.id) !== -1; })) {
      return { text: 'Requires guild membership', disabled: true };
    }
    if (!config.citizen || roles().indexOf(config.citizen.id) === -1) {
      return { text: 'Requires Sindrian Citizen', disabled: true };
    }
    return { text: 'Available to apply', disabled: false };
  }

  function requirements(items) {
    if (!items || !items.length) return '';
    return '<ul class="applications-requirements">' + items.map(function (item) {
      return '<li>' + esc(item) + '</li>';
    }).join('') + '</ul>';
  }

  function pendingCard(app, isCreator) {
    var delivery = app.delivery_status;
    var attention = delivery === 'failed' || delivery === 'needs_review';
    var note = attention
      ? '<p class="applications-attention">This application needs staff attention. <button type="button" class="applications-contact">Contact staff</button></p>'
      : (delivery === 'posting' || delivery === 'poll_posting')
        ? '<p class="applications-meta">Your application is being sent for review.</p>' : '';
    var details = '';
    if (!isCreator && Array.isArray(app.questions) && app.questions.length) {
      details = '<details class="applications-answers"><summary>View your answers</summary>' +
        app.questions.map(function (question, index) {
          return '<div><strong>' + esc(question) + '</strong><p>' + esc((app.answers || [])[index] || '') + '</p></div>';
        }).join('') + '</details>';
    }
    return '<article class="applications-card applications-pending-card">' +
      '<div class="applications-card-heading"><h3>' + esc(app.title || (isCreator ? 'Creator Application' : app.type)) +
      '</h3><span class="applications-badge">Pending</span></div>' +
      '<p class="applications-meta">Submitted ' + esc(formatDate(app.submitted_at)) + '</p>' +
      (app.poll_expires_at && !attention ? '<p class="applications-meta">Poll closes ' + esc(formatDate(app.poll_expires_at)) + '</p>' : '') +
      note + details + '</article>';
  }

  function availableCard(entry) {
    var status = availability(entry);
    return '<article class="applications-card applications-available-card">' +
      '<h3>' + esc(entry.form.title) + '</h3>' +
      '<p>' + esc(entry.role.desc || '') + '</p>' + requirements(formRequirements(entry.form)) +
      '<p class="applications-manual">Additional requirements are reviewed by staff.</p>' +
      '<div class="applications-card-action"><span>' + esc(status.text) + '</span>' +
      '<button type="button" class="applications-button" data-application-type="' + esc(entry.type) + '"' +
      (status.disabled ? ' disabled' : '') + '>Apply</button></div></article>';
  }

  function creatorCard() {
    var status = creatorAvailability();
    return '<article class="applications-card applications-available-card">' +
      '<h3>Creator Application</h3><p>Creators can submit and manage shop listings. ' +
      'Listings are reviewed by Parliament, and fulfilled sales earn 35% as Dirty EP.</p>' +
      requirements(['Must be a guild member and a Sindrian Citizen.']) +
      '<p class="applications-manual">Shop eligibility is checked when you apply.</p>' +
      '<div class="applications-card-action"><span>' + esc(status.text) + '</span>' +
      '<button type="button" class="applications-button" data-application-type="creator"' +
      (status.disabled ? ' disabled' : '') + '>Apply</button></div></article>';
  }

  function renderList() {
    var list = (guildApplications || []).slice();
    if (creator && (creator.application || {}).status === 'pending') {
      list.push(Object.assign({ title: 'Creator Application', isCreator: true }, creator.application));
    }
    var pendingContent = list.map(function (app) { return pendingCard(app, app.isCreator); }).join('');
    if (!list.length) {
      var emptyText = errors.guild || errors.creator ? 'Application status is unavailable.'
        : guildApplications && creator ? 'You have no pending applications.' : 'Checking your applications...';
      pendingContent = '<div class="applications-empty">' + emptyText + '</div>';
    }
    var alert = errors.guild || errors.creator || errors.config
      ? '<div class="applications-error" role="alert">Some application information could not be loaded. Use Refresh to try again.</div>' : '';
    var entries = formEntries();
    var groups = ['Rank', 'Echelon'].map(function (group) {
      var cards = entries.filter(function (entry) { return entry.group === group; }).map(availableCard).join('');
      return cards ? '<h3 class="applications-group-title">' + group + '</h3><div class="applications-grid">' + cards + '</div>' : '';
    }).join('');
    panel.innerHTML = '<div class="applications-page">' +
      '<header class="applications-header"><div><h1 class="panel-title">Applications</h1>' +
      '<p>Apply for a role and keep track of your applications here.</p></div>' +
      '<button type="button" class="applications-button applications-refresh">Refresh</button></header>' + alert +
      '<section><h2>Your pending applications</h2><div class="applications-grid">' + pendingContent + '</div></section>' +
      '<section><h2>Available applications</h2>' +
      (!config && !errors.config ? '<div class="applications-empty">Loading applications...</div>' : groups) +
      (config && config.loaded ? '<h3 class="applications-group-title">Creator</h3><div class="applications-grid">' + creatorCard() + '</div>' : '') +
      '</section></div>';
  }

  function renderForm(type) {
    var entry = formEntries().find(function (item) { return item.type === type; });
    var isCreator = type === 'creator';
    if (!isCreator && !entry) { selected = null; renderList(); return; }
    var form = isCreator ? {
      title: 'Creator Application',
      requirements: ['Must be a guild member and a Sindrian Citizen.'],
      questions: config.creatorQuestions,
    } : entry.form;
    panel.innerHTML = '<div class="applications-page"><button type="button" class="applications-back">Back to applications</button>' +
      '<div class="applications-form"><h1 class="panel-title">' + esc(form.title) + '</h1>' +
      '<h2>Requirements</h2>' + requirements(formRequirements(form)) +
      '<p class="applications-manual">Other requirements and eligibility may be reviewed by staff.</p>' +
      '<form id="applicationsForm" novalidate>' + (form.questions || []).map(function (question, index) {
        var max = isCreator ? question.maxLength : 2000;
        return '<div class="applications-field"><label for="applicationQuestion' + index + '">' +
          (index + 1) + '. ' + esc(isCreator ? question.text : question) + '</label><textarea id="applicationQuestion' + index +
          '" maxlength="' + max + '" rows="4" required></textarea></div>';
      }).join('') + '<p class="applications-form-message" role="alert"></p>' +
      '<button type="submit" class="applications-button applications-submit">Submit application</button></form></div></div>';

    var confirmed = false;
    var timer;
    panel.querySelector('#applicationsForm').addEventListener('submit', function (event) {
      event.preventDefault();
      var formEl = event.currentTarget;
      var message = formEl.querySelector('.applications-form-message');
      var fields = Array.prototype.slice.call(formEl.querySelectorAll('textarea'));
      var answers = fields.map(function (field) { return field.value.trim(); });
      var missing = answers.indexOf('');
      if (missing !== -1) {
        message.textContent = 'Please answer all questions.';
        fields[missing].focus();
        return;
      }
      var currentEntry = formEntries().find(function (item) { return item.type === type; });
      var status = isCreator ? creatorAvailability() : currentEntry && availability(currentEntry);
      if (!status || status.disabled) {
        message.textContent = status ? status.text : 'Application status is unavailable.';
        window.dispatchEvent(new Event('esi-applications-changed'));
        return;
      }
      var button = formEl.querySelector('.applications-submit');
      if (!confirmed) {
        confirmed = true;
        message.textContent = 'Please confirm that you want to submit this application.';
        button.textContent = 'Confirm submission';
        timer = setTimeout(function () {
          confirmed = false;
          button.textContent = 'Submit application';
          message.textContent = '';
        }, 5000);
        return;
      }
      clearTimeout(timer);
      confirmed = false;
      button.disabled = true;
      button.textContent = 'Submitting...';
      button.dataset.submitting = 'true';
      var id = userId();
      request(isCreator ? '/api/shop/creator-apply' : '/api/applications', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(isCreator ? { answers: answers } : { type: type, answers: answers }),
      }).then(function (result) {
        if (userId() !== id) return;
        if (result.ok && result.data.ok !== false) {
          selected = null;
          if (window.showToast) window.showToast('Application submitted.', 'success');
          window.dispatchEvent(new Event('esi-applications-changed'));
        } else {
          message.textContent = result.data.error || 'Could not submit the application.';
          delete button.dataset.submitting;
          button.disabled = false;
          button.textContent = 'Submit application';
          if (result.status === 409) window.dispatchEvent(new Event('esi-applications-changed'));
        }
      }).catch(function () {
        if (userId() !== id) return;
        message.textContent = 'Network error. Please try again.';
        delete button.dataset.submitting;
        button.disabled = false;
        button.textContent = 'Submit application';
      });
    });
  }

  function render() {
    if (!userId()) {
      panel.innerHTML = '';
      if (window.esiSessionPending) {
        panel.innerHTML = '<div class="applications-empty">Checking your session...</div>';
      } else if (window.renderAuthGate) {
        window.renderAuthGate(panel);
      }
      return;
    }
    if (window.esiSessionPending) {
      panel.innerHTML = '<div class="applications-empty">Checking your session...</div>';
      return;
    }
    if (!panel.classList.contains('active')) return;
    if (selected && panel.querySelector('#applicationsForm')) {
      var button = panel.querySelector('.applications-submit');
      var message = panel.querySelector('.applications-form-message');
      var entry = formEntries().find(function (item) { return item.type === selected; });
      var status = selected === 'creator' ? creatorAvailability() : entry && availability(entry);
      if (!button.dataset.submitting) {
        button.disabled = !status || status.disabled;
        if (button.disabled) {
          message.textContent = status ? status.text : 'Checking requirements...';
          message.dataset.status = 'true';
        } else if (message.dataset.status) {
          message.textContent = '';
          delete message.dataset.status;
        }
      }
      return;
    }
    if (selected && config && config.loaded) renderForm(selected);
    else renderList();
  }

  panel.addEventListener('click', function (event) {
    var apply = event.target.closest('[data-application-type]');
    if (apply && !apply.disabled) {
      selected = apply.getAttribute('data-application-type');
      renderForm(selected);
      panel.scrollIntoView({ block: 'start' });
    } else if (event.target.closest('.applications-back')) {
      selected = null;
      renderList();
    } else if (event.target.closest('.applications-refresh')) {
      window.dispatchEvent(new Event('esi-applications-changed'));
    } else if (event.target.closest('.applications-contact')) {
      var help = document.getElementById('helpBtn');
      if (help) help.click();
    }
  });

  window.addEventListener('esi-applications-changed', refresh);
  new MutationObserver(function () {
    if (panel.classList.contains('active')) {
      selected = null;
      window.dispatchEvent(new Event('esi-applications-changed'));
    }
  }).observe(panel, { attributes: true, attributeFilter: ['class'] });
  refresh();
}());
