/* gpt_signup_hybrid — Get Session tab logic */
(() => {
  'use strict';

  // ── LocalStorage keys ─────────────────────────────────────────────
  const LS_INPUT_SES = 'gpt_reg.input.session';

  // ── State ─────────────────────────────────────────────────────────
  const state = {
    jobs: new Map(),
    order: [],
    activeJobId: null,
    maxConcurrent: 1,
    activeBadgeFilter: '',
  };

  // ── DOM refs ──────────────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);
  const dom = {
    comboInput:      $('ses-combo-input'),
    btnRun:          $('ses-btn-run'),
    btnStopAll:      $('ses-btn-stop-all'),
    btnClearInput:   $('ses-btn-clear-input'),
    comboCount:      $('ses-combo-count'),
    jobTimeout:      $('ses-job-timeout'),
    loginAttempts:   $('ses-login-attempts'),
    autoRetryMax:    $('ses-auto-retry-max'),
    autoRetryDelay:  $('ses-auto-retry-delay'),
    reuseToggle:     $('ses-reuse-toggle'),
    cpaToggle:       $('ses-cpa-toggle'),
    btnOauthLink:    $('ses-btn-oauth-link'),
    cpaPanel:        $('ses-cpa-panel'),
    cpaDir:          $('ses-cpa-dir'),
    btnNewOauth:     $('ses-btn-new-oauth'),
    btnCopyOauth:    $('ses-btn-copy-oauth'),
    btnOpenOauth:    $('ses-btn-open-oauth'),
    cpaAuthUrl:      $('ses-cpa-auth-url'),
    cpaCallbackInput:$('ses-cpa-callback-input'),
    btnSubmitCallback:$('ses-btn-submit-callback'),
    cpaStatus:       $('ses-cpa-status'),
    jobList:         $('ses-job-list'),
    jobSummary:      $('ses-job-summary'),
    logPane:         $('ses-log-pane'),
    logTarget:       $('ses-log-target'),
    successPane:     $('ses-success-pane'),
    badgeFilters:    $('ses-badge-filters'),
    btnCopySuccess:  $('ses-btn-copy-success'),
    btnCopyTokens:   $('ses-btn-copy-tokens'),
    errorPane:       $('ses-error-pane'),
    btnCopyError:    $('ses-btn-copy-error'),
    btnRetryFailed:  $('ses-btn-retry-failed'),
    btnClearDone:    $('ses-btn-clear-done'),
    btnClearAll:     $('ses-btn-clear-all'),
  };

  // ── Helpers ───────────────────────────────────────────────────────
  function fmtDuration(secs) {
    if (secs == null) return '';
    if (secs < 60) return secs.toFixed(1) + 's';
    return Math.floor(secs / 60) + 'm' + Math.floor(secs % 60) + 's';
  }

  function escHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  async function api(path, opts = {}) {
    const token = window.GptUi.getAuthToken();
    const headers = {
      'Content-Type': 'application/json',
      ...(token ? { 'X-API-Token': token } : {}),
      ...(opts.headers || {}),
    };
    const r = await fetch(path, { ...opts, headers });
    if (r.status === 401 && window.GptUi.ensureAuthTokenOn401) {
      const newTok = await window.GptUi.ensureAuthTokenOn401();
      if (newTok) {
        const r2 = await fetch(path, {
          ...opts,
          headers: { ...headers, 'X-API-Token': newTok },
        });
        if (!r2.ok) {
          const t2 = await r2.text();
          throw new Error(`HTTP ${r2.status}: ${t2}`);
        }
        return r2.json();
      }
    }
    if (!r.ok) {
      const t = await r.text();
      throw new Error(`HTTP ${r.status}: ${t}`);
    }
    return r.json();
  }

  function hydrateConfigControls(cfg) {
    if (!cfg || typeof cfg !== 'object') return;
    if (typeof cfg.max_concurrent === 'number') {
      state.maxConcurrent = cfg.max_concurrent;
    }
    if (typeof cfg.job_timeout === 'number' && dom.jobTimeout) {
      dom.jobTimeout.value = cfg.job_timeout;
    }
    if (typeof cfg.login_attempts === 'number' && dom.loginAttempts) {
      dom.loginAttempts.value = cfg.login_attempts;
    }
    if (typeof cfg.auto_retry_max === 'number' && dom.autoRetryMax) {
      dom.autoRetryMax.value = cfg.auto_retry ? cfg.auto_retry_max : 0;
    }
    if (typeof cfg.auto_retry_delay === 'number' && dom.autoRetryDelay) {
      dom.autoRetryDelay.value = cfg.auto_retry_delay;
    }
    if (typeof cfg.reuse_enabled === 'boolean' && dom.reuseToggle) {
      dom.reuseToggle.checked = cfg.reuse_enabled;
    }
    if (typeof cfg.cpa_export_enabled === 'boolean' && dom.cpaToggle) {
      dom.cpaToggle.checked = cfg.cpa_export_enabled;
    }
    if (typeof cfg.cpa_auths_dir === 'string' && cfg.cpa_auths_dir.trim() && dom.cpaDir) {
      dom.cpaDir.value = cfg.cpa_auths_dir;
    }
  }

  // ── Combo counter ─────────────────────────────────────────────────
  function updateComboCount() {
    const lines = dom.comboInput.value.split('\n').filter((l) => {
      const s = l.trim();
      return s && !s.startsWith('#');
    });
    dom.comboCount.textContent = `${lines.length} combo${lines.length === 1 ? '' : 's'}`;
  }
  dom.comboInput.addEventListener('input', () => {
    updateComboCount();
    window.GptUi.persistTextarea(LS_INPUT_SES, dom.comboInput.value);
  });

  // ── Secrets & Session cache ───────────────────────────────────────
  const sessionCache = new Map(); // job_id → full session_data
  const secretsCache = new Map(); // job_id → {password, secret, access_token}
  let _secretsRefreshScheduled = false;

  async function refreshSecrets() {
    try {
      const data = await api('/api/session/jobs/secrets');
      secretsCache.clear();
      const map = data.secrets || {};
      for (const id of Object.keys(map)) {
        secretsCache.set(id, map[id] || {});
      }
      renderOutputs();
    } catch (err) {
      console.warn('[session] refreshSecrets failed:', err.message);
    }
  }

  function scheduleSecretsRefresh() {
    if (_secretsRefreshScheduled) return;
    _secretsRefreshScheduled = true;
    setTimeout(() => {
      _secretsRefreshScheduled = false;
      refreshSecrets();
    }, 250);
  }

  // ── Render job list ───────────────────────────────────────────────
  function renderJobs() {
    if (state.order.length === 0) {
      dom.jobList.innerHTML = '<div class="empty">Paste combos and click Get Session.</div>';
      dom.jobSummary.textContent = '0 total';
      return;
    }

    const stats = { queued: 0, running: 0, success: 0, error: 0, cancelled: 0 };
    const html = state.order.map((id, idx) => {
      const j = state.jobs.get(id);
      if (!j) return '';
      stats[j.status] = (stats[j.status] || 0) + 1;
      const cls = state.activeJobId === id ? 'job is-active' : 'job';

      let actionBtns = '';
      if (j.status === 'running') {
        actionBtns = `<button class="icon-btn icon-danger" data-action="stop" data-id="${escHtml(id)}" title="Stop">${window.GptUi.icon('stop')}</button>`;
      } else if (j.status === 'success') {
        actionBtns = `
          <button class="icon-btn" data-action="build-cpa" data-id="${escHtml(id)}" title="Build & Lưu CPA Codex OAuth JSON (codex-{hash}-{email}-{plan}.json)">CPA</button>
          <button class="icon-btn" data-action="reload" data-id="${escHtml(id)}" title="Reload session (cập nhật gói cước & coupon mới nhất)">${window.GptUi.icon('retry')}</button>
          <button class="icon-btn" data-action="download" data-id="${escHtml(id)}" title="Download JSON">${window.GptUi.icon('download')}</button>
          <button class="icon-btn" data-action="copy-json" data-id="${escHtml(id)}" title="Copy JSON">${window.GptUi.icon('copy')}</button>
          <button class="icon-btn" data-action="copy-token" data-id="${escHtml(id)}" title="Copy access token">${window.GptUi.icon('token')}</button>
        `;
      } else {
        actionBtns = `
          <button class="icon-btn" data-action="build-cpa" data-id="${escHtml(id)}" title="Build & Lưu CPA Codex OAuth JSON">${escHtml('CPA')}</button>
          <button class="icon-btn" data-action="retry" data-id="${escHtml(id)}" title="Retry">${window.GptUi.icon('retry')}</button>
        `;
      }

      const planBadge = j.plan_type
        ? `<span class="plan-badge plan-${escHtml(j.plan_type.toLowerCase())}">${escHtml(j.plan_type)}</span>`
        : '';
      const couponBadgesHtml = window.GptUi && window.GptUi.renderCouponBadges
        ? window.GptUi.renderCouponBadges(j.coupon_badges)
        : '';
      const cpaBadgeHtml = j.cpa_file
        ? `<span class="cpa-file-badge" title="Đã xuất CPA JSON: ${escHtml(j.cpa_file)}">CPA ✓ ${escHtml(j.cpa_file)}</span>`
        : '';

      return `
        <div class="${cls}" data-id="${escHtml(id)}">
          <div class="job-index">${idx + 1}</div>
          <div class="job-status status-${escHtml(j.status)}">${escHtml(j.status)}</div>
          <div class="job-main">
            <div class="job-email" title="${escHtml(j.email)}">
              <span class="job-email-text">${escHtml(j.email)}</span>
              ${planBadge}${couponBadgesHtml}${cpaBadgeHtml}
            </div>
          </div>
          <div class="job-duration">${escHtml(fmtDuration(j.duration))}</div>
          <div class="job-actions">
            ${actionBtns}
            <button class="icon-btn icon-danger" data-action="remove" data-id="${escHtml(id)}" title="Remove">${window.GptUi.icon('remove')}</button>
          </div>
        </div>
      `;
    }).join('');

    dom.jobList.innerHTML = html;
    dom.jobSummary.textContent = [
      `${state.order.length} total`,
      stats.running ? `${stats.running} running` : '',
      stats.queued ? `${stats.queued} queued` : '',
      stats.success ? `${stats.success} done` : '',
      stats.error ? `${stats.error} failed` : '',
      stats.cancelled ? `${stats.cancelled} cancelled` : '',
    ].filter(Boolean).join(' · ');
  }

  // ── Render Success & Error outputs ────────────────────────────────
  function _collectJobFilterTags(j) {
    const tags = [];
    if (j.plan_type) {
      tags.push(`plan:${String(j.plan_type).toLowerCase()}`);
    }
    if (Array.isArray(j.coupon_badges)) {
      for (const b of j.coupon_badges) tags.push(b);
    }
    return tags;
  }

  function _filterMeta(key) {
    if (key === 'plan:plus') return { cls: 'badge-trial-0d', filterLabel: '⭐ PLUS', label: 'Gói PLUS' };
    if (key === 'plan:team') return { cls: 'badge-team-trial', filterLabel: '👥 TEAM', label: 'Gói TEAM' };
    if (key === 'plan:free') return { cls: 'badge-card', filterLabel: 'FREE', label: 'Gói FREE' };
    if (window.GptUi && window.GptUi.resolveCouponBadgeSpec) {
      const spec = window.GptUi.resolveCouponBadgeSpec(key);
      if (spec) return spec;
    }
    return { cls: '', filterLabel: key.toUpperCase(), label: key };
  }

  function getFilteredTokenLines() {
    const tokens = [];
    for (const id of state.order) {
      const j = state.jobs.get(id);
      if (!j || j.status !== 'success') continue;
      const tags = _collectJobFilterTags(j);
      if (state.activeBadgeFilter && !tags.includes(state.activeBadgeFilter)) continue;
      const sec = secretsCache.get(id) || {};
      const cached = sessionCache.get(id) || {};
      const tok = sec.access_token || cached.accessToken || '';
      if (tok) tokens.push(tok);
    }
    return tokens;
  }

  function renderOutputs() {
    const successLines = [];
    const errorLines = [];
    const tagCounts = {};

    for (const id of state.order) {
      const j = state.jobs.get(id);
      if (!j) continue;
      if (j.status === 'success') {
        if (j.has_session && !sessionCache.has(id)) {
          loadSessionData(id);
        }
        const tags = _collectJobFilterTags(j);
        for (const t of tags) {
          tagCounts[t] = (tagCounts[t] || 0) + 1;
        }
        if (!state.activeBadgeFilter || tags.includes(state.activeBadgeFilter)) {
          const sec = secretsCache.get(id) || {};
          const pwd = sec.password || '';
          const secret = sec.secret || '';
          successLines.push(secret ? `${j.email}|${pwd}|${secret}` : `${j.email}|${pwd}`);
        }
      } else if (j.status === 'error') {
        errorLines.push(`${j.email}  →  ${j.error || 'unknown'}`);
      }
    }

    if (state.activeBadgeFilter && !tagCounts[state.activeBadgeFilter]) {
      state.activeBadgeFilter = '';
    }

    if (dom.badgeFilters) {
      const preferred = [
        'plan:plus', 'plan:team', 'plan:free',
        'trial_0d', 'momo_trial', 'plus_50_off', 'upi', 'card', 'apple_pay', 'gpay', 'link', 'team_trial',
      ];
      const extra = Object.keys(tagCounts).filter((k) => tagCounts[k] > 0 && !preferred.includes(k));
      const keys = preferred.filter((k) => tagCounts[k] > 0).concat(extra);
      dom.badgeFilters.innerHTML = keys.map((k) => {
        const spec = _filterMeta(k);
        const isActive = state.activeBadgeFilter === k ? ' is-active' : '';
        return `<button type="button" class="btn-badge-filter ${spec.cls || ''}${isActive}" data-badge-filter="${escHtml(k)}" title="Lọc tài khoản ${escHtml(spec.label)}">${escHtml(spec.filterLabel)} ( ${tagCounts[k]} )</button>`;
      }).join('');
    }

    if (dom.successPane) {
      dom.successPane.textContent = successLines.length
        ? successLines.join('\n')
        : 'Format: email|password|secret_2fa';
    }
    dom.errorPane.textContent = errorLines.length
      ? errorLines.join('\n')
      : 'No errors yet.';
  }

  if (dom.badgeFilters) {
    dom.badgeFilters.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-badge-filter]');
      if (!btn) return;
      const key = btn.dataset.badgeFilter || '';
      state.activeBadgeFilter = (state.activeBadgeFilter === key) ? '' : key;
      renderOutputs();
    });
  }

  function loadSessionData(jobId) {
    api(`/api/session/jobs/${jobId}`).then((data) => {
      if (data.session_data) {
        sessionCache.set(jobId, data.session_data);
      }
    }).catch(() => {});
  }

  // ── Render log ────────────────────────────────────────────────────
  function renderLog(jobId) {
    if (!jobId) {
      dom.logPane.textContent = '';
      dom.logTarget.textContent = '-';
      return;
    }
    const j = state.jobs.get(jobId);
    if (!j) return;
    dom.logTarget.textContent = j.email;
    api(`/api/session/jobs/${jobId}/log`).then((data) => {
      const lines = data.log || [];
      dom.logPane.innerHTML = lines.map((l) => {
        const cls = /(error|FAILED|fatal)/i.test(l) ? 'log-line-error' : 'log-line-info';
        return `<span class="${cls}">${escHtml(l)}\n</span>`;
      }).join('');
      dom.logPane.scrollTop = dom.logPane.scrollHeight;
    }).catch((err) => {
      dom.logPane.textContent = `[error] ${err.message}`;
    });
  }

  // ── Highlight dòng input tương ứng với job đang chọn ──────────────
  function highlightInputLine(jobId) {
    const j = state.jobs.get(jobId);
    if (!j || !j.email) return;
    const text = dom.comboInput.value;
    if (!text) return;
    const lines = text.split('\n');
    const target = j.email.trim().toLowerCase();
    let offset = 0;
    let foundIndex = -1;
    let start = 0;
    let end = 0;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const email = line.trim().split('|')[0].trim().toLowerCase();
      if (email === target) {
        foundIndex = i;
        start = offset;
        end = offset + line.length;
        break;
      }
      offset += line.length + 1;
    }
    if (foundIndex === -1) return;
    dom.comboInput.focus();
    dom.comboInput.setSelectionRange(start, end);
    const cs = getComputedStyle(dom.comboInput);
    const lineHeight = parseFloat(cs.lineHeight) || 16;
    const padTop = parseFloat(cs.paddingTop) || 0;
    const targetTop = padTop + foundIndex * lineHeight;
    dom.comboInput.scrollTop = Math.max(0, targetTop - dom.comboInput.clientHeight / 2);
  }

  // ── Job actions ───────────────────────────────────────────────────
  dom.jobList.addEventListener('click', (e) => {
    const actionBtn = e.target.closest('[data-action]');
    if (actionBtn) {
      const action = actionBtn.dataset.action;
      const id = actionBtn.dataset.id;
      e.stopPropagation();
      if (action === 'retry') {
        api(`/api/session/jobs/${id}/retry`, { method: 'POST' }).catch(async (err) => {
          await Dialog.alert({ message: err.message });
        });
      } else if (action === 'reload') {
        sessionCache.delete(id);
        api(`/api/session/jobs/${id}/retry`, { method: 'POST' }).catch(async (err) => {
          await Dialog.alert({ message: err.message });
        });
      } else if (action === 'stop' || action === 'remove') {
        api(`/api/session/jobs/${id}`, { method: 'DELETE' }).catch(async (err) => {
          await Dialog.alert({ message: err.message });
        });
      } else if (action === 'build-cpa') {
        actionBtn.disabled = true;
        window.GptUi.toast('Đang chạy luồng CPA Codex OAuth PKCE...', { type: 'info', duration: 2200 });
        api(`/api/session/jobs/${id}/build-cpa`, { method: 'POST' })
          .then((res) => {
            sessionCache.delete(id);
            window.GptUi.toast(`Đã lưu CPA JSON: ${res.file_name}`, { type: 'success', duration: 3500 });
          })
          .catch(async (err) => {
            await Dialog.alert({ message: 'Build CPA JSON lỗi: ' + err.message });
          })
          .finally(() => {
            actionBtn.disabled = false;
          });
      } else if (action === 'download' || action === 'copy-json' || action === 'copy-token') {
        const cached = sessionCache.get(id);
        if (cached) {
          doSessionAction(action, id, cached);
        } else {
          api(`/api/session/jobs/${id}`).then((data) => {
            if (data.session_data) {
              sessionCache.set(id, data.session_data);
              doSessionAction(action, id, data.session_data);
            }
          }).catch(async (err) => { await Dialog.alert({ message: err.message }); });
        }
      }
      return;
    }
    const row = e.target.closest('.job');
    if (row) {
      state.activeJobId = row.dataset.id;
      renderJobs();
      renderLog(state.activeJobId);
      highlightInputLine(state.activeJobId);
    }
  });

  function doSessionAction(action, jobId, sessionData) {
    const j = state.jobs.get(jobId);
    const email = j ? j.email : 'session';
    if (action === 'download') {
      const filename = `session.${email}.json`;
      const blob = new Blob([JSON.stringify(sessionData, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } else if (action === 'copy-json') {
      window.GptUi.copyWithToast(JSON.stringify(sessionData, null, 2), 'Đã copy Session JSON');
    } else if (action === 'copy-token') {
      if (sessionData.accessToken) {
        window.GptUi.copyWithToast(sessionData.accessToken, 'Đã copy Access Token');
      }
    }
  }

  // ── Run & Bulk action buttons ─────────────────────────────────────
  dom.btnRun.addEventListener('click', async () => {
    const combos = dom.comboInput.value.trim();
    if (!combos) { await Dialog.alert({ message: 'Paste combos first.' }); return; }
    dom.btnRun.disabled = true;
    try {
      const _modeMap = { single: 1, multi: 2, multi3: 3, multi5: 5, multi10: 10, multi20: 20, multi30: 30, multi50: 50, multi100: 100, multi200: 200 };
      const target = _modeMap[document.getElementById('mode').value] || 1;
      const timeoutVal = Math.max(30, Math.min(600, parseInt(dom.jobTimeout.value, 10) || 120));
      const loginTries = Math.max(1, Math.min(5, parseInt(dom.loginAttempts.value, 10) || 3));
      const retryMax = Math.max(0, Math.min(10, parseInt(dom.autoRetryMax.value, 10) || 0));
      const retryDelay = Math.max(5, Math.min(120, parseInt(dom.autoRetryDelay.value, 10) || 15));

      await api('/api/session/config', {
        method: 'POST',
        body: JSON.stringify({
          max_concurrent: target,
          job_timeout: timeoutVal,
          login_attempts: loginTries,
          auto_retry: retryMax > 0,
          auto_retry_max: retryMax,
          auto_retry_delay: retryDelay,
          reuse_enabled: dom.reuseToggle ? dom.reuseToggle.checked : true,
          cpa_export_enabled: dom.cpaToggle ? dom.cpaToggle.checked : true,
          cpa_auths_dir: dom.cpaDir && dom.cpaDir.value.trim() ? dom.cpaDir.value.trim() : undefined,
        }),
      });
      await api('/api/session/jobs', {
        method: 'POST',
        body: JSON.stringify({ combos, reg_mode: 'pure_request' }),
      });
    } catch (err) {
      await Dialog.alert({ message: 'Error: ' + err.message });
    } finally {
      dom.btnRun.disabled = false;
    }
  });

  dom.btnClearInput.addEventListener('click', () => {
    dom.comboInput.value = '';
    updateComboCount();
    window.GptUi.clearPersistedTextarea(LS_INPUT_SES);
  });

  dom.btnStopAll.addEventListener('click', async () => {
    try {
      const res = await api('/api/session/jobs/stop-all', { method: 'POST' });
      window.GptUi.toast(`Đã dừng ${res.stopped || 0} job`, { type: 'info' });
    } catch (err) {
      await Dialog.alert({ message: err.message });
    }
  });

  dom.btnClearDone.addEventListener('click', async () => {
    try {
      const res = await api('/api/session/jobs/clear-finished', { method: 'POST' });
      const latest = await api('/api/session/jobs');
      applySnapshot(latest.jobs || []);
      window.GptUi.toast(`Đã xoá ${res.removed || 0} job đã kết thúc`, { type: 'success' });
    } catch (err) {
      await Dialog.alert({ message: 'Clear Done lỗi: ' + err.message });
    }
  });

  if (dom.btnClearAll) {
    dom.btnClearAll.addEventListener('click', async () => {
      if (!(await Dialog.confirm({
        message: 'Xoá TẤT CẢ jobs trên tab Get Session (mọi trạng thái)?',
        danger: true,
        confirmLabel: 'Xoá tất cả',
      }))) return;
      try {
        const res = await api('/api/session/jobs/clear-all', { method: 'POST' });
        state.jobs.clear();
        state.order = [];
        sessionCache.clear();
        secretsCache.clear();
        state.activeJobId = null;
        renderJobs();
        renderOutputs();
        renderLog(null);
        window.GptUi.toast(`Đã xoá toàn bộ ${res.removed || 0} job`, { type: 'success' });
      } catch (err) {
        await Dialog.alert({ message: 'Clear All lỗi: ' + err.message });
      }
    });
  }

  if (dom.btnRetryFailed) {
    dom.btnRetryFailed.addEventListener('click', async () => {
      if (!(await Dialog.confirm({ message: 'Retry tất cả job bị error & cancelled?' }))) return;
      try {
        const res = await api('/api/session/jobs/retry-failed', { method: 'POST' });
        window.GptUi.toast(`Đã đưa ${res.retried || 0} job vào hàng đợi retry`, { type: 'success' });
      } catch (err) {
        await Dialog.alert({ message: 'Retry Failed lỗi: ' + err.message });
      }
    });
  }

  // ── Live config persistence handlers ──────────────────────────────
  async function pushSessionConfig(patch, toastMsg) {
    try {
      const updated = await api('/api/session/config', {
        method: 'POST',
        body: JSON.stringify(patch),
      });
      hydrateConfigControls(updated);
      if (toastMsg && window.GptUi.toast) {
        window.GptUi.toast(toastMsg, { type: 'success', duration: 1800 });
      }
    } catch (err) {
      await Dialog.alert({ message: 'Lưu cấu hình Get Session thất bại: ' + err.message });
    }
  }

  dom.jobTimeout.addEventListener('change', () => {
    const val = parseInt(dom.jobTimeout.value, 10);
    if (isNaN(val) || val < 30 || val > 600) {
      dom.jobTimeout.value = 120;
      return;
    }
    pushSessionConfig({ job_timeout: val }, `Timeout: ${val}s/job`);
  });

  if (dom.loginAttempts) {
    dom.loginAttempts.addEventListener('change', () => {
      const val = Math.max(1, Math.min(5, parseInt(dom.loginAttempts.value, 10) || 1));
      dom.loginAttempts.value = val;
      pushSessionConfig(
        { login_attempts: val },
        val === 1 ? 'Đã tắt retry login nội bộ (1 lần/job)' : `Login tries: ${val} lần/job`
      );
    });
  }

  if (dom.autoRetryMax) {
    dom.autoRetryMax.addEventListener('change', () => {
      const val = Math.max(0, Math.min(10, parseInt(dom.autoRetryMax.value, 10) || 0));
      dom.autoRetryMax.value = val;
      pushSessionConfig(
        { auto_retry: val > 0, auto_retry_max: val },
        val === 0 ? 'Đã TẮT Auto-retry' : `Auto-retry: tối đa ${val} lần`
      );
    });
  }

  if (dom.autoRetryDelay) {
    dom.autoRetryDelay.addEventListener('change', () => {
      const val = Math.max(5, Math.min(120, parseInt(dom.autoRetryDelay.value, 10) || 15));
      dom.autoRetryDelay.value = val;
      pushSessionConfig({ auto_retry_delay: val }, `Retry delay: ${val}s`);
    });
  }

  if (dom.reuseToggle) {
    dom.reuseToggle.addEventListener('change', () => {
      const enabled = dom.reuseToggle.checked;
      pushSessionConfig(
        { reuse_enabled: enabled },
        enabled ? 'Đã bật Reuse Session Cache' : 'Đã tắt Reuse Cache (luôn login mới)'
      );
    });
  }

  if (dom.cpaToggle) {
    dom.cpaToggle.addEventListener('change', () => {
      const enabled = dom.cpaToggle.checked;
      pushSessionConfig(
        { cpa_export_enabled: enabled },
        enabled ? 'Đã bật tự động xuất CPA Codex .json' : 'Đã tắt tự động xuất CPA .json'
      );
    });
  }

  if (dom.cpaDir) {
    dom.cpaDir.addEventListener('change', () => {
      const dir = dom.cpaDir.value.trim();
      if (!dir) return;
      pushSessionConfig({ cpa_auths_dir: dir }, `CPA Auths Dir: ${dir}`);
    });
  }

  // ── CPA Codex OAuth Link Generator & Callback Listener (Port 1455) ─
  let _activeCpaState = '';

  function setCpaStatus(msg, kind = '') {
    if (!dom.cpaStatus) return;
    dom.cpaStatus.textContent = msg;
    dom.cpaStatus.classList.remove('is-ok', 'is-err');
    if (kind === 'ok') dom.cpaStatus.classList.add('is-ok');
    if (kind === 'err') dom.cpaStatus.classList.add('is-err');
  }

  async function generateNewCpaOauthLink({ copyToClipboard = false, openTab = false } = {}) {
    try {
      setCpaStatus('Đang tạo link OAuth Codex PKCE & khởi động listener cổng 1455...');
      const dirVal = dom.cpaDir && dom.cpaDir.value.trim() ? dom.cpaDir.value.trim() : undefined;
      const info = await api('/api/session/cpa/oauth-link', {
        method: 'POST',
        body: JSON.stringify({ auths_dir: dirVal }),
      });
      _activeCpaState = info.state || '';
      if (dom.cpaAuthUrl) dom.cpaAuthUrl.value = info.url || '';
      if (dom.cpaDir && info.auths_dir) dom.cpaDir.value = info.auths_dir;
      const listenerNote = info.listener_active
        ? `Đang lắng nghe tự động tại http://localhost:${info.listener_port || 1455}/auth/callback`
        : `Cổng 1455 bận (${info.listener_error || 'dán URL callback thủ công bên trên'})`;
      setCpaStatus(
        `✓ Đã tạo link OAuth (state=${_activeCpaState.slice(0, 8)}...) · ${listenerNote} → Lưu về: ${info.auths_dir}`,
        'ok'
      );
      if (copyToClipboard && info.url) {
        window.GptUi.copyWithToast(info.url, 'Đã copy Link OAuth Codex chuẩn CPA');
      }
      if (openTab && info.url) {
        window.open(info.url, '_blank', 'noopener');
      }
      return info;
    } catch (err) {
      setCpaStatus(`✗ Lỗi tạo link OAuth: ${err.message}`, 'err');
      await Dialog.alert({ message: 'Tạo link OAuth lỗi: ' + err.message });
      return null;
    }
  }

  if (dom.btnOauthLink) {
    dom.btnOauthLink.addEventListener('click', async () => {
      if (!dom.cpaPanel) return;
      const wasHidden = dom.cpaPanel.hasAttribute('hidden');
      if (wasHidden) {
        dom.cpaPanel.removeAttribute('hidden');
        if (!dom.cpaAuthUrl || !dom.cpaAuthUrl.value) {
          await generateNewCpaOauthLink({ copyToClipboard: true });
        }
      } else {
        dom.cpaPanel.setAttribute('hidden', '');
      }
    });
  }

  if (dom.btnNewOauth) {
    dom.btnNewOauth.addEventListener('click', () => {
      generateNewCpaOauthLink({ copyToClipboard: true });
    });
  }

  if (dom.btnCopyOauth) {
    dom.btnCopyOauth.addEventListener('click', async () => {
      if (!dom.cpaAuthUrl || !dom.cpaAuthUrl.value) {
        await generateNewCpaOauthLink({ copyToClipboard: true });
        return;
      }
      window.GptUi.copyWithToast(dom.cpaAuthUrl.value, 'Đã copy Link OAuth Codex');
    });
  }

  if (dom.btnOpenOauth) {
    dom.btnOpenOauth.addEventListener('click', async () => {
      if (!dom.cpaAuthUrl || !dom.cpaAuthUrl.value) {
        await generateNewCpaOauthLink({ openTab: true });
        return;
      }
      window.open(dom.cpaAuthUrl.value, '_blank', 'noopener');
    });
  }

  if (dom.btnSubmitCallback) {
    dom.btnSubmitCallback.addEventListener('click', async () => {
      const cbUrl = dom.cpaCallbackInput ? dom.cpaCallbackInput.value.trim() : '';
      if (!cbUrl) {
        await Dialog.alert({ message: 'Hãy dán URL callback (http://localhost:1455/auth/callback?code=...&state=...) vào ô trước.' });
        return;
      }
      dom.btnSubmitCallback.disabled = true;
      try {
        setCpaStatus('Đang đổi authorization code → tokens và lưu file CPA .json...');
        const dirVal = dom.cpaDir && dom.cpaDir.value.trim() ? dom.cpaDir.value.trim() : undefined;
        const res = await api('/api/session/cpa/callback', {
          method: 'POST',
          body: JSON.stringify({
            callback_url: cbUrl,
            state: _activeCpaState || undefined,
            auths_dir: dirVal,
          }),
        });
        if (dom.cpaCallbackInput) dom.cpaCallbackInput.value = '';
        setCpaStatus(
          `✓ Đã lưu file CPA: ${res.file_name} (${res.email} · gói ${(res.plan_type || '').toUpperCase()}) tại ${res.display_dir}`,
          'ok'
        );
        window.GptUi.toast(`Đã lưu CPA JSON: ${res.file_name}`, { type: 'success', duration: 4000 });
      } catch (err) {
        setCpaStatus(`✗ Lỗi hứng callback: ${err.message}`, 'err');
        await Dialog.alert({ message: 'Hứng callback lỗi: ' + err.message });
      } finally {
        dom.btnSubmitCallback.disabled = false;
      }
    });
  }

  // ── Copy buttons ──────────────────────────────────────────────────
  if (dom.btnCopySuccess) {
    dom.btnCopySuccess.addEventListener('click', () => {
      const text = dom.successPane ? dom.successPane.textContent : '';
      if (!text || text.startsWith('Format:')) {
        window.GptUi.toast('Chưa có dữ liệu Success để copy', { type: 'warn' });
        return;
      }
      window.GptUi.copyWithToast(text, 'Đã copy danh sách tài khoản');
    });
  }

  if (dom.btnCopyTokens) {
    dom.btnCopyTokens.addEventListener('click', () => {
      const tokens = getFilteredTokenLines();
      if (!tokens.length) {
        window.GptUi.toast('Chưa có Access Token nào để copy', { type: 'warn' });
        return;
      }
      window.GptUi.copyWithToast(tokens.join('\n'), `Đã copy ${tokens.length} Access Token`);
    });
  }

  dom.btnCopyError.addEventListener('click', () => {
    window.GptUi.copyWithToast(dom.errorPane.textContent, 'Đã copy Error output');
  });

  // ── SSE (via SseBus) ──────────────────────────────────────────────
  function applySnapshot(jobs) {
    state.order = (jobs || []).map((j) => j.id);
    state.jobs.clear();
    for (const j of (jobs || [])) state.jobs.set(j.id, j);
    for (const cachedId of Array.from(sessionCache.keys())) {
      if (!state.jobs.has(cachedId)) sessionCache.delete(cachedId);
    }
    for (const cachedId of Array.from(secretsCache.keys())) {
      if (!state.jobs.has(cachedId)) secretsCache.delete(cachedId);
    }
    renderJobs();
    renderOutputs();
    scheduleSecretsRefresh();
  }

  function applyJobUpdate(j) {
    const prev = state.jobs.get(j.id);
    if (!prev) state.order.push(j.id);
    state.jobs.set(j.id, j);
    renderJobs();
    renderOutputs();
    if (j.status === 'success' || j.status === 'error') {
      scheduleSecretsRefresh();
    }
    if (state.activeJobId === j.id) renderLog(j.id);
    if (j.status === 'error' && (!prev || prev.status !== 'error') && window.GptUi?.playErrorAlert) {
      window.GptUi.playErrorAlert();
    }
  }

  function applyRemove(jobId) {
    state.jobs.delete(jobId);
    state.order = state.order.filter((id) => id !== jobId);
    sessionCache.delete(jobId);
    secretsCache.delete(jobId);
    if (state.activeJobId === jobId) { state.activeJobId = null; renderLog(null); }
    renderJobs();
    renderOutputs();
  }

  function applyLog(jobId, line) {
    if (state.activeJobId !== jobId) return;
    const cls = /(error|FAILED|fatal)/i.test(line) ? 'log-line-error' : 'log-line-info';
    const span = document.createElement('span');
    span.className = cls;
    span.textContent = line + '\n';
    dom.logPane.appendChild(span);
    dom.logPane.scrollTop = dom.logPane.scrollHeight;
  }

  SseBus.on('session', (data) => {
    if (data.type === 'snapshot') {
      hydrateConfigControls(data);
      applySnapshot(data.jobs);
    } else if (data.type === 'job') {
      applyJobUpdate(data.job);
    } else if (data.type === 'remove') {
      applyRemove(data.job_id);
    } else if (data.type === 'clear_finished') {
      api('/api/session/jobs').then((r) => applySnapshot(r.jobs)).catch(console.error);
    } else if (data.type === 'clear_all') {
      state.jobs.clear();
      state.order = [];
      sessionCache.clear();
      secretsCache.clear();
      state.activeJobId = null;
      renderJobs();
      renderOutputs();
      renderLog(null);
    } else if (data.type === 'log') {
      applyLog(data.job_id, data.line);
    } else if (data.type === 'cpa_saved') {
      const res = data.result || {};
      if (res.file_name) {
        setCpaStatus(
          `✓ Đã lưu file CPA: ${res.file_name} (${res.email || ''} · gói ${String(res.plan_type || '').toUpperCase()}) tại ${res.display_dir || ''}`,
          'ok'
        );
        if (window.GptUi && window.GptUi.toast) {
          window.GptUi.toast(`CPA JSON saved: ${res.file_name}`, { type: 'success', duration: 4000 });
        }
      }
    }
  });

  // ── Init ──────────────────────────────────────────────────────────
  const _savedSes = localStorage.getItem(LS_INPUT_SES);
  if (_savedSes) dom.comboInput.value = _savedSes;
  updateComboCount();

  // Fetch initial session config from server on load
  api('/api/session/config').then(hydrateConfigControls).catch(() => {});

  // Duration timer
  setInterval(() => {
    let hasRunning = false;
    for (const [, j] of state.jobs) {
      if (j.status === 'running' && j.started_at) {
        hasRunning = true;
        j.duration = (Date.now() / 1000) - j.started_at;
      }
    }
    if (hasRunning) renderJobs();
  }, 1000);
})();
