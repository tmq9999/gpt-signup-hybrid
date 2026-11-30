/* gpt_signup_hybrid — CPA Auth tab logic (Dedicated CPA Codex OAuth JSON Builder) */
(() => {
  'use strict';

  const LS_INPUT_CPA = 'gpt_reg.input.cpa';

  const state = {
    jobs: new Map(),
    order: [],
    activeJobId: null,
    maxConcurrent: 1,
    activeBadgeFilter: '',
    activeOauthState: '',
  };

  const $ = (id) => document.getElementById(id);
  const dom = {
    comboInput:       $('cpa-combo-input'),
    btnRun:           $('cpa-btn-run'),
    btnOauthLink:     $('cpa-btn-oauth-link'),
    btnStopAll:       $('cpa-btn-stop-all'),
    btnClearInput:    $('cpa-btn-clear-input'),
    comboCount:       $('cpa-combo-count'),
    jobTimeout:       $('cpa-job-timeout'),
    loginAttempts:    $('cpa-login-attempts'),
    autoRetryMax:     $('cpa-auto-retry-max'),
    autoRetryDelay:   $('cpa-auto-retry-delay'),
    authsDir:         $('cpa-auths-dir'),
    oauthPanel:       $('cpa-oauth-panel'),
    authUrl:          $('cpa-auth-url'),
    btnNewOauth:      $('cpa-btn-new-oauth'),
    btnCopyOauth:     $('cpa-btn-copy-oauth'),
    btnOpenOauth:     $('cpa-btn-open-oauth'),
    callbackInput:    $('cpa-callback-input'),
    btnSubmitCallback:$('cpa-btn-submit-callback'),
    oauthStatus:      $('cpa-oauth-status'),
    jobList:          $('cpa-job-list'),
    jobSummary:       $('cpa-job-summary'),
    logPane:          $('cpa-log-pane'),
    logTarget:        $('cpa-log-target'),
    successPane:      $('cpa-success-pane'),
    badgeFilters:     $('cpa-badge-filters'),
    btnCopyFiles:     $('cpa-btn-copy-files'),
    btnCopySuccess:   $('cpa-btn-copy-success'),
    errorPane:        $('cpa-error-pane'),
    btnCopyError:     $('cpa-btn-copy-error'),
    btnRetryFailed:   $('cpa-btn-retry-failed'),
    btnClearDone:     $('cpa-btn-clear-done'),
    btnClearAll:      $('cpa-btn-clear-all'),
  };

  if (!dom.comboInput) return;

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
    if (typeof cfg.auths_dir === 'string' && cfg.auths_dir.trim() && dom.authsDir) {
      dom.authsDir.value = cfg.auths_dir;
    }
  }

  function updateComboCount() {
    const lines = dom.comboInput.value.split('\n').filter((l) => {
      const s = l.trim();
      return s && !s.startsWith('#');
    });
    dom.comboCount.textContent = `${lines.length} combo${lines.length === 1 ? '' : 's'}`;
  }
  dom.comboInput.addEventListener('input', () => {
    updateComboCount();
    window.GptUi.persistTextarea(LS_INPUT_CPA, dom.comboInput.value);
  });

  const cpaDataCache = new Map(); // job_id -> full cpa_data
  const secretsCache = new Map(); // job_id -> {password, secret, cpa_file, access_token}
  let _secretsRefreshScheduled = false;

  async function refreshSecrets() {
    try {
      const data = await api('/api/cpa/jobs/secrets');
      secretsCache.clear();
      const map = data.secrets || {};
      for (const id of Object.keys(map)) {
        secretsCache.set(id, map[id] || {});
      }
      renderOutputs();
    } catch (err) {
      console.warn('[cpa] refreshSecrets failed:', err.message);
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

  function renderJobs() {
    if (state.order.length === 0) {
      dom.jobList.innerHTML = '<div class="empty">Paste combos and click Build CPA JSON.</div>';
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
          <button class="icon-btn" data-action="retry" data-id="${escHtml(id)}" title="Rebuild CPA JSON">${window.GptUi.icon('retry')}</button>
          <button class="icon-btn" data-action="download" data-id="${escHtml(id)}" title="Download CPA .json">${window.GptUi.icon('download')}</button>
          <button class="icon-btn" data-action="copy-json" data-id="${escHtml(id)}" title="Copy CPA JSON">${window.GptUi.icon('copy')}</button>
        `;
      } else {
        actionBtns = `<button class="icon-btn" data-action="retry" data-id="${escHtml(id)}" title="Retry">${window.GptUi.icon('retry')}</button>`;
      }

      const planBadge = j.plan_type
        ? `<span class="plan-badge plan-${escHtml(j.plan_type.toLowerCase())}">${escHtml(j.plan_type)}</span>`
        : '';
      const rtBadge = j.status === 'success' && j.has_refresh_token
        ? `<span class="plan-badge plan-plus" title="OAuth Refresh Token đầy đủ">RT ✓</span>`
        : '';
      const cpaBadge = j.cpa_file
        ? `<span class="cpa-file-badge" title="Đã lưu vào CLIProxyAPI/auths: ${escHtml(j.cpa_file)}">${escHtml(j.cpa_file)}</span>`
        : '';

      return `
        <div class="${cls}" data-id="${escHtml(id)}">
          <div class="job-index">${idx + 1}</div>
          <div class="job-status status-${escHtml(j.status)}">${escHtml(j.status)}</div>
          <div class="job-main">
            <div class="job-email" title="${escHtml(j.email)}">
              <span class="job-email-text">${escHtml(j.email)}</span>
              ${planBadge}${rtBadge}${cpaBadge}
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

  function _filterMeta(key) {
    if (key === 'plan:plus') return { cls: 'badge-trial-0d', filterLabel: '⭐ PLUS', label: 'Gói PLUS' };
    if (key === 'plan:team') return { cls: 'badge-team-trial', filterLabel: '👥 TEAM', label: 'Gói TEAM' };
    if (key === 'plan:pro') return { cls: 'badge-plus-discount', filterLabel: '💎 PRO', label: 'Gói PRO' };
    if (key === 'plan:free') return { cls: 'badge-card', filterLabel: 'FREE', label: 'Gói FREE' };
    return { cls: '', filterLabel: key.toUpperCase(), label: key };
  }

  function getFilteredFileNames() {
    const files = [];
    for (const id of state.order) {
      const j = state.jobs.get(id);
      if (!j || j.status !== 'success') continue;
      const tag = j.plan_type ? `plan:${String(j.plan_type).toLowerCase()}` : '';
      if (state.activeBadgeFilter && tag !== state.activeBadgeFilter) continue;
      if (j.cpa_file) files.push(j.cpa_file);
    }
    return files;
  }

  function renderOutputs() {
    const successLines = [];
    const errorLines = [];
    const tagCounts = {};

    for (const id of state.order) {
      const j = state.jobs.get(id);
      if (!j) continue;
      if (j.status === 'success') {
        const tag = j.plan_type ? `plan:${String(j.plan_type).toLowerCase()}` : '';
        if (tag) tagCounts[tag] = (tagCounts[tag] || 0) + 1;
        if (!state.activeBadgeFilter || tag === state.activeBadgeFilter) {
          const sec = secretsCache.get(id) || {};
          const pwd = sec.password || '';
          const secret = sec.secret || '';
          const fname = j.cpa_file || sec.cpa_file || '';
          const comboPart = secret ? `${j.email}|${pwd}|${secret}` : `${j.email}|${pwd}`;
          successLines.push(fname ? `${comboPart}  →  ${fname}` : comboPart);
        }
      } else if (j.status === 'error') {
        errorLines.push(`${j.email}  →  ${j.error || 'unknown'}`);
      }
    }

    if (state.activeBadgeFilter && !tagCounts[state.activeBadgeFilter]) {
      state.activeBadgeFilter = '';
    }

    if (dom.badgeFilters) {
      const keys = Object.keys(tagCounts).filter((k) => tagCounts[k] > 0);
      dom.badgeFilters.innerHTML = keys.map((k) => {
        const spec = _filterMeta(k);
        const isActive = state.activeBadgeFilter === k ? ' is-active' : '';
        return `<button type="button" class="btn-badge-filter ${spec.cls || ''}${isActive}" data-badge-filter="${escHtml(k)}" title="Lọc ${escHtml(spec.label)}">${escHtml(spec.filterLabel)} ( ${tagCounts[k]} )</button>`;
      }).join('');
    }

    if (dom.successPane) {
      dom.successPane.textContent = successLines.length
        ? successLines.join('\n')
        : 'Format: codex-{hash8}-{email}-{plan}.json → D:\\GeminiWorkspaceNew\\API Proxy Project\\CLIProxyAPI\\auths';
    }
    if (dom.errorPane) {
      dom.errorPane.textContent = errorLines.length
        ? errorLines.join('\n')
        : 'No errors yet.';
    }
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

  function renderLog(jobId) {
    if (!jobId) {
      dom.logPane.textContent = '';
      dom.logTarget.textContent = '-';
      return;
    }
    const j = state.jobs.get(jobId);
    if (!j) return;
    dom.logTarget.textContent = j.email;
    api(`/api/cpa/jobs/${jobId}/log`).then((data) => {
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

  dom.jobList.addEventListener('click', (e) => {
    const actionBtn = e.target.closest('[data-action]');
    if (actionBtn) {
      const action = actionBtn.dataset.action;
      const id = actionBtn.dataset.id;
      e.stopPropagation();
      if (action === 'retry') {
        cpaDataCache.delete(id);
        api(`/api/cpa/jobs/${id}/retry`, { method: 'POST' }).catch(async (err) => {
          await Dialog.alert({ message: err.message });
        });
      } else if (action === 'stop' || action === 'remove') {
        api(`/api/cpa/jobs/${id}`, { method: 'DELETE' }).catch(async (err) => {
          await Dialog.alert({ message: err.message });
        });
      } else if (action === 'download' || action === 'copy-json') {
        const cached = cpaDataCache.get(id);
        if (cached) {
          doCpaFileAction(action, id, cached);
        } else {
          api(`/api/cpa/jobs/${id}`).then((data) => {
            if (data.cpa_data) {
              cpaDataCache.set(id, data.cpa_data);
              doCpaFileAction(action, id, data.cpa_data);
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
    }
  });

  function doCpaFileAction(action, jobId, cpaData) {
    const storage = (cpaData && cpaData.storage) ? cpaData.storage : cpaData;
    const rt = storage && typeof storage.refresh_token === 'string' ? storage.refresh_token.trim() : '';
    if (rt.length < 20) {
      Dialog.alert({ message: 'Record này không có OAuth refresh_token hợp lệ — hãy bấm Retry để lấy lại.' });
      return;
    }
    const filename = (cpaData && cpaData.file_name) || 'codex-auth.json';
    if (action === 'download') {
      const blob = new Blob([JSON.stringify(storage, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } else if (action === 'copy-json') {
      window.GptUi.copyWithToast(JSON.stringify(storage, null, 2), `Đã copy ${filename}`);
    }
  }

  // ── Build CPA JSON (Automated Batch Combos) ───────────────────────
  dom.btnRun.addEventListener('click', async () => {
    const combos = dom.comboInput.value.trim();
    if (!combos) {
      await Dialog.alert({ message: 'Hãy nhập danh sách email|password|secret_2fa trước.' });
      return;
    }
    dom.btnRun.disabled = true;
    try {
      const _modeMap = { single: 1, multi: 2, multi3: 3, multi5: 5, multi10: 10, multi20: 20, multi30: 30, multi50: 50, multi100: 100, multi200: 200 };
      const target = _modeMap[document.getElementById('mode').value] || 1;
      const timeoutVal = Math.max(30, Math.min(600, parseInt(dom.jobTimeout.value, 10) || 120));
      const loginTries = Math.max(1, Math.min(5, parseInt(dom.loginAttempts.value, 10) || 2));
      const retryMax = Math.max(0, Math.min(10, parseInt(dom.autoRetryMax.value, 10) || 0));
      const retryDelay = Math.max(5, Math.min(120, parseInt(dom.autoRetryDelay.value, 10) || 15));
      const dirVal = dom.authsDir && dom.authsDir.value.trim() ? dom.authsDir.value.trim() : undefined;

      await api('/api/cpa/config', {
        method: 'POST',
        body: JSON.stringify({
          max_concurrent: target,
          job_timeout: timeoutVal,
          login_attempts: loginTries,
          auto_retry: retryMax > 0,
          auto_retry_max: retryMax,
          auto_retry_delay: retryDelay,
          auths_dir: dirVal,
        }),
      });
      await api('/api/cpa/jobs', {
        method: 'POST',
        body: JSON.stringify({ combos }),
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
    window.GptUi.clearPersistedTextarea(LS_INPUT_CPA);
  });

  dom.btnStopAll.addEventListener('click', async () => {
    try {
      const res = await api('/api/cpa/jobs/stop-all', { method: 'POST' });
      window.GptUi.toast(`Đã dừng ${res.stopped || 0} CPA job`, { type: 'info' });
    } catch (err) {
      await Dialog.alert({ message: err.message });
    }
  });

  dom.btnClearDone.addEventListener('click', async () => {
    try {
      const res = await api('/api/cpa/jobs/clear-finished', { method: 'POST' });
      const latest = await api('/api/cpa/jobs');
      applySnapshot(latest.jobs || []);
      window.GptUi.toast(`Đã xoá ${res.removed || 0} job đã kết thúc`, { type: 'success' });
    } catch (err) {
      await Dialog.alert({ message: 'Clear Done lỗi: ' + err.message });
    }
  });

  if (dom.btnClearAll) {
    dom.btnClearAll.addEventListener('click', async () => {
      if (!(await Dialog.confirm({
        message: 'Xoá TẤT CẢ jobs trên tab CPA Auth (mọi trạng thái)?',
        danger: true,
        confirmLabel: 'Xoá tất cả',
      }))) return;
      try {
        const res = await api('/api/cpa/jobs/clear-all', { method: 'POST' });
        state.jobs.clear();
        state.order = [];
        cpaDataCache.clear();
        secretsCache.clear();
        state.activeJobId = null;
        renderJobs();
        renderOutputs();
        renderLog(null);
        window.GptUi.toast(`Đã xoá toàn bộ ${res.removed || 0} CPA job`, { type: 'success' });
      } catch (err) {
        await Dialog.alert({ message: 'Clear All lỗi: ' + err.message });
      }
    });
  }

  if (dom.btnRetryFailed) {
    dom.btnRetryFailed.addEventListener('click', async () => {
      if (!(await Dialog.confirm({ message: 'Retry tất cả CPA job bị error & cancelled?' }))) return;
      try {
        const res = await api('/api/cpa/jobs/retry-failed', { method: 'POST' });
        window.GptUi.toast(`Đã đưa ${res.retried || 0} job vào hàng đợi retry`, { type: 'success' });
      } catch (err) {
        await Dialog.alert({ message: 'Retry Failed lỗi: ' + err.message });
      }
    });
  }

  // ── Live config persistence ───────────────────────────────────────
  async function pushCpaConfig(patch, toastMsg) {
    try {
      const updated = await api('/api/cpa/config', {
        method: 'POST',
        body: JSON.stringify(patch),
      });
      hydrateConfigControls(updated);
      if (toastMsg && window.GptUi.toast) {
        window.GptUi.toast(toastMsg, { type: 'success', duration: 1800 });
      }
    } catch (err) {
      await Dialog.alert({ message: 'Lưu cấu hình CPA Auth thất bại: ' + err.message });
    }
  }

  dom.jobTimeout.addEventListener('change', () => {
    const val = parseInt(dom.jobTimeout.value, 10);
    if (isNaN(val) || val < 30 || val > 600) {
      dom.jobTimeout.value = 120;
      return;
    }
    pushCpaConfig({ job_timeout: val }, `Timeout: ${val}s/job`);
  });

  if (dom.loginAttempts) {
    dom.loginAttempts.addEventListener('change', () => {
      const val = Math.max(1, Math.min(5, parseInt(dom.loginAttempts.value, 10) || 1));
      dom.loginAttempts.value = val;
      pushCpaConfig(
        { login_attempts: val },
        val === 1 ? 'Đã tắt retry login nội bộ (1 lần/job)' : `Login tries: ${val} lần/job`
      );
    });
  }

  if (dom.autoRetryMax) {
    dom.autoRetryMax.addEventListener('change', () => {
      const val = Math.max(0, Math.min(10, parseInt(dom.autoRetryMax.value, 10) || 0));
      dom.autoRetryMax.value = val;
      pushCpaConfig(
        { auto_retry: val > 0, auto_retry_max: val },
        val === 0 ? 'Đã TẮT Auto-retry' : `Auto-retry: tối đa ${val} lần`
      );
    });
  }

  if (dom.autoRetryDelay) {
    dom.autoRetryDelay.addEventListener('change', () => {
      const val = Math.max(5, Math.min(120, parseInt(dom.autoRetryDelay.value, 10) || 15));
      dom.autoRetryDelay.value = val;
      pushCpaConfig({ auto_retry_delay: val }, `Retry delay: ${val}s`);
    });
  }

  if (dom.authsDir) {
    dom.authsDir.addEventListener('change', () => {
      const dir = dom.authsDir.value.trim();
      if (!dir) return;
      pushCpaConfig({ auths_dir: dir }, `CPA Auths Dir: ${dir}`);
    });
  }

  // ── Manual OAuth Link (1455) & Callback Panel ─────────────────────
  function setOauthStatus(msg, kind = '') {
    if (!dom.oauthStatus) return;
    dom.oauthStatus.textContent = msg;
    dom.oauthStatus.classList.remove('is-ok', 'is-err');
    if (kind === 'ok') dom.oauthStatus.classList.add('is-ok');
    if (kind === 'err') dom.oauthStatus.classList.add('is-err');
  }

  async function generateNewOauthLink({ copyToClipboard = false, openTab = false } = {}) {
    try {
      setOauthStatus('Đang sinh link OAuth Codex PKCE...');
      const dirVal = dom.authsDir && dom.authsDir.value.trim() ? dom.authsDir.value.trim() : undefined;
      const info = await api('/api/cpa/oauth-link', {
        method: 'POST',
        body: JSON.stringify({ auths_dir: dirVal }),
      });
      state.activeOauthState = info.state || '';
      if (dom.authUrl) dom.authUrl.value = info.url || '';
      setOauthStatus(
        `✓ Đã sinh link OAuth (state=${state.activeOauthState.slice(0, 8)}...) → Lưu về: ${info.auths_dir}`,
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
      setOauthStatus(`✗ Lỗi tạo link OAuth: ${err.message}`, 'err');
      await Dialog.alert({ message: 'Tạo link OAuth lỗi: ' + err.message });
      return null;
    }
  }

  if (dom.btnOauthLink) {
    dom.btnOauthLink.addEventListener('click', async () => {
      if (!dom.oauthPanel) return;
      const wasHidden = dom.oauthPanel.hasAttribute('hidden');
      if (wasHidden) {
        dom.oauthPanel.removeAttribute('hidden');
        if (!dom.authUrl || !dom.authUrl.value) {
          await generateNewOauthLink({ copyToClipboard: true });
        }
      } else {
        dom.oauthPanel.setAttribute('hidden', '');
      }
    });
  }

  if (dom.btnNewOauth) {
    dom.btnNewOauth.addEventListener('click', () => {
      generateNewOauthLink({ copyToClipboard: true });
    });
  }

  if (dom.btnCopyOauth) {
    dom.btnCopyOauth.addEventListener('click', async () => {
      if (!dom.authUrl || !dom.authUrl.value) {
        await generateNewOauthLink({ copyToClipboard: true });
        return;
      }
      window.GptUi.copyWithToast(dom.authUrl.value, 'Đã copy Link OAuth Codex');
    });
  }

  if (dom.btnOpenOauth) {
    dom.btnOpenOauth.addEventListener('click', async () => {
      if (!dom.authUrl || !dom.authUrl.value) {
        await generateNewOauthLink({ openTab: true });
        return;
      }
      window.open(dom.authUrl.value, '_blank', 'noopener');
    });
  }

  if (dom.btnSubmitCallback) {
    dom.btnSubmitCallback.addEventListener('click', async () => {
      const cbUrl = dom.callbackInput ? dom.callbackInput.value.trim() : '';
      if (!cbUrl) {
        await Dialog.alert({ message: 'Hãy dán URL callback (http://localhost:1455/auth/callback?code=...&state=...) vào ô trước.' });
        return;
      }
      dom.btnSubmitCallback.disabled = true;
      try {
        setOauthStatus('Đang đổi authorization code → tokens và lưu file CPA .json...');
        const dirVal = dom.authsDir && dom.authsDir.value.trim() ? dom.authsDir.value.trim() : undefined;
        const res = await api('/api/cpa/callback', {
          method: 'POST',
          body: JSON.stringify({
            callback_url: cbUrl,
            state: state.activeOauthState || undefined,
            auths_dir: dirVal,
          }),
        });
        if (dom.callbackInput) dom.callbackInput.value = '';
        setOauthStatus(
          `✓ Đã lưu file CPA: ${res.file_name} (${res.email} · gói ${(res.plan_type || '').toUpperCase()}) tại ${res.display_dir}`,
          'ok'
        );
        window.GptUi.toast(`Đã lưu CPA JSON: ${res.file_name}`, { type: 'success', duration: 4000 });
      } catch (err) {
        setOauthStatus(`✗ Lỗi hứng callback: ${err.message}`, 'err');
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
      window.GptUi.copyWithToast(text, 'Đã copy danh sách kết quả CPA');
    });
  }

  if (dom.btnCopyFiles) {
    dom.btnCopyFiles.addEventListener('click', () => {
      const files = getFilteredFileNames();
      if (!files.length) {
        window.GptUi.toast('Chưa có file CPA .json nào để copy', { type: 'warn' });
        return;
      }
      window.GptUi.copyWithToast(files.join('\n'), `Đã copy ${files.length} tên file CPA .json`);
    });
  }

  dom.btnCopyError.addEventListener('click', () => {
    window.GptUi.copyWithToast(dom.errorPane.textContent, 'Đã copy Error output');
  });

  // ── SSE (channel: 'cpa') ──────────────────────────────────────────
  function applySnapshot(jobs) {
    state.order = (jobs || []).map((j) => j.id);
    state.jobs.clear();
    for (const j of (jobs || [])) state.jobs.set(j.id, j);
    for (const cachedId of Array.from(cpaDataCache.keys())) {
      if (!state.jobs.has(cachedId)) cpaDataCache.delete(cachedId);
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
    cpaDataCache.delete(jobId);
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

  SseBus.on('cpa', (data) => {
    if (data.type === 'snapshot') {
      hydrateConfigControls(data);
      applySnapshot(data.jobs);
    } else if (data.type === 'job') {
      applyJobUpdate(data.job);
    } else if (data.type === 'remove') {
      applyRemove(data.job_id);
    } else if (data.type === 'clear_finished') {
      api('/api/cpa/jobs').then((r) => applySnapshot(r.jobs)).catch(console.error);
    } else if (data.type === 'clear_all') {
      state.jobs.clear();
      state.order = [];
      cpaDataCache.clear();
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
        setOauthStatus(
          `✓ Đã lưu file CPA: ${res.file_name} (${res.email || ''} · gói ${String(res.plan_type || '').toUpperCase()}) tại ${res.display_dir || ''}`,
          'ok'
        );
      }
    }
  });

  // ── Init ──────────────────────────────────────────────────────────
  const _savedCpa = localStorage.getItem(LS_INPUT_CPA);
  if (_savedCpa) dom.comboInput.value = _savedCpa;
  updateComboCount();

  api('/api/cpa/config').then(hydrateConfigControls).catch(() => {});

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
