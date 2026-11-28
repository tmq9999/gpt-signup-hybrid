// settings_panel.js — Tab "Settings" với sidebar dọc.
// Section đầu: cấu hình proxy pool (repeater nhiều proxy URL để xoay vòng).
//
// Nguồn dữ liệu: backend Settings Store qua /api/proxy/pool (GET/POST) +
// /api/proxy/test-all. KHÔNG dùng localStorage cho config (theo project rules).
(function () {
  "use strict";

  // ── Auth helper (reuse pattern app.js/hme.js) ──────────────────────────
  function api(path, opts) {
    opts = opts || {};
    var token =
      (window.GptUi && window.GptUi.getAuthToken && window.GptUi.getAuthToken()) || "";
    var headers = Object.assign(
      { "Content-Type": "application/json" },
      token ? { "X-API-Token": token } : {},
      opts.headers || {}
    );
    return fetch(path, Object.assign({}, opts, { headers: headers })).then(function (r) {
      if (!r.ok) {
        return r.text().then(function (t) {
          throw new Error("HTTP " + r.status + ": " + t);
        });
      }
      return r.json();
    });
  }

  var $ = function (id) { return document.getElementById(id); };

  function escHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  // Mask credential khi hiển thị trạng thái (user:pass@host → ***@host)
  function maskProxy(url) {
    if (!url) return "direct";
    var m = String(url).match(/^([a-z][a-z0-9+.-]*):\/\/([^@/]+)@(.+)$/i);
    return m ? m[1] + "://***@" + m[3] : url;
  }

  // ── State ──────────────────────────────────────────────────────────────
  var state = {
    rows: [],          // [{id, value}] — danh sách proxy đang edit
    mode: "round_robin",
    lastResults: null, // map proxy → {ok, public_ip, detail}
    loaded: false,
    busy: false,
  };
  var _rowSeq = 0;

  var dom = {};

  function cacheDom() {
    dom.section = $("settings-section-proxies");
    dom.rowsHost = $("proxy-pool-rows");
    dom.modeSelect = $("proxy-pool-mode");
    dom.summary = $("proxy-pool-summary");
    dom.btnAdd = $("proxy-pool-add");
    dom.btnPaste = $("proxy-pool-paste");
    dom.btnTestAll = $("proxy-pool-test-all");
    dom.btnSave = $("proxy-pool-save");
    dom.statusLine = $("proxy-pool-status");
    dom.loginFlow = $("login-flow-select");
    // KiotProxy rotation controls
    dom.kiotEnabled = $("kiotproxy-enabled-toggle");
    dom.kiotSummaryBadge = $("kiotproxy-summary-badge");
    dom.kiotRegion = $("kiotproxy-region");
    dom.kiotProtocol = $("kiotproxy-protocol");
    dom.kiotPolicy = $("kiotproxy-policy");
    dom.kiotAuthMode = $("kiotproxy-auth-mode");
    dom.kiotKeysTextarea = $("kiotproxy-keys-textarea");
    dom.kiotKeyCount = $("kiotproxy-key-count");
    dom.kiotBtnRotateAll = $("kiotproxy-btn-rotate-all");
    dom.kiotBtnCheckAll = $("kiotproxy-btn-check-all");
    dom.kiotBtnPushStatic = $("kiotproxy-btn-push-static");
    dom.kiotBtnSave = $("kiotproxy-btn-save");
    dom.kiotStatus = $("kiotproxy-status");
    dom.kiotTableWrap = $("kiotproxy-table-wrap");
    dom.kiotTbody = $("kiotproxy-keys-tbody");
    // Paste modal
    dom.pasteModal = $("proxy-paste-modal");
    dom.pasteTextarea = $("proxy-paste-textarea");
    dom.pasteClose = $("proxy-paste-close");
    dom.pasteCancel = $("proxy-paste-cancel");
    dom.pasteApply = $("proxy-paste-apply");
    // Sidebar
    dom.navItems = Array.prototype.slice.call(
      document.querySelectorAll("#tab-settings .settings-nav-item")
    );
    dom.panes = Array.prototype.slice.call(
      document.querySelectorAll("#tab-settings [data-settings-pane]")
    );
    // Telegram section
    dom.tgBotToken = $("telegram-bot-token");
    dom.tgChatId = $("telegram-chat-id");
    dom.tgSave = $("telegram-save");
    dom.tgTest = $("telegram-test");
    dom.tgStatus = $("telegram-status");
    dom.tgBadge = $("telegram-status-badge");
    // Gmail94 section (plaintext by explicit internal-tool requirement)
    dom.gmail94ApiKey = $("gmail94-api-key");
    dom.gmail94Save = $("gmail94-save");
    dom.gmail94Test = $("gmail94-test");
    dom.gmail94Status = $("gmail94-status");
    dom.gmail94Badge = $("gmail94-status-badge");
    // Multilogin section (token chỉ gửi trong request, không lưu ở client)
    dom.mlToken = $("ml-token");
    dom.mlLauncherUrl = $("ml-launcher-url");
    dom.mlProxyMode = $("ml-proxy-mode");
    dom.mlResidential = $("ml-residential-fields");
    dom.mlCountry = $("ml-country");
    dom.mlProtocol = $("ml-protocol");
    dom.mlSession = $("ml-session");
    dom.mlIspFields = $("ml-isp-fields");
    dom.mlIspId = $("ml-isp-id");
    dom.mlTraffic = $("ml-traffic");
    dom.mlTest = $("ml-test");
    dom.mlSave = $("ml-save");
    dom.mlApiToken = $("ml-api-token");
    dom.mlTokenExpiry = $("ml-token-expiry");
    dom.mlMintToken = $("ml-mint-token");
    dom.mlMintStatus = $("ml-mint-status");
    dom.mlStatus = $("ml-status");
    dom.mlBadge = $("ml-status-badge");
  }

  // ── Sidebar section switching ────────────────────────────────────────────
  function activateSection(sectionId) {
    dom.navItems.forEach(function (btn) {
      var on = btn.dataset.settingsSection === sectionId;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    dom.panes.forEach(function (pane) {
      pane.classList.toggle("active", pane.dataset.settingsPane === sectionId);
    });
  }

  // ── Row rendering ──────────────────────────────────────────────────────
  function makeRow(value) {
    return { id: "pp-" + _rowSeq++, value: value || "" };
  }

  function renderRows() {
    if (state.rows.length === 0) {
      dom.rowsHost.innerHTML =
        '<div class="proxy-pool-empty muted">Chưa có proxy nào. Bấm "Thêm proxy" hoặc "Dán hàng loạt".</div>';
      updateSummary();
      return;
    }
    var html = state.rows
      .map(function (row, idx) {
        var res = state.lastResults ? state.lastResults[row.value.trim()] : null;
        var dotCls = "proxy-dot";
        var statusTxt = "";
        if (res) {
          if (res.ok) {
            dotCls = "proxy-dot proxy-dot-ok";
            statusTxt = res.public_ip ? "IP " + escHtml(res.public_ip) : "live";
          } else {
            dotCls = "proxy-dot proxy-dot-fail";
            statusTxt = "dead";
          }
        }
        return (
          '<div class="proxy-pool-row" data-row-id="' + row.id + '">' +
            '<span class="proxy-pool-index">' + (idx + 1) + "</span>" +
            '<span class="' + dotCls + '" title="' + escHtml(statusTxt || "chưa test") + '"></span>' +
            '<input type="text" class="proxy-pool-input" data-row-id="' + row.id + '"' +
              ' value="' + escHtml(row.value) + '"' +
              ' placeholder="http://user:pass@host:port" spellcheck="false" autocomplete="off" />' +
            '<span class="proxy-pool-row-status">' + escHtml(statusTxt) + "</span>" +
            '<button class="icon-btn icon-danger proxy-pool-remove" data-row-id="' + row.id +
              '" type="button" title="Xoá" aria-label="Xoá proxy">' +
              (window.GptUi ? window.GptUi.icon("remove") : "×") +
            "</button>" +
          "</div>"
        );
      })
      .join("");
    dom.rowsHost.innerHTML = html;
    updateSummary();
  }

  function updateSummary() {
    var total = state.rows.filter(function (r) { return r.value.trim(); }).length;
    var live = 0;
    var dead = 0;
    if (state.lastResults) {
      state.rows.forEach(function (r) {
        var res = state.lastResults[r.value.trim()];
        if (res) { res.ok ? live++ : dead++; }
      });
    }
    var txt = total + " proxy";
    if (state.lastResults) txt += " · " + live + " live · " + dead + " dead";
    dom.summary.textContent = txt;
    dom.summary.className = "badge " + (dead > 0 ? "badge-warn" : (live > 0 ? "badge-success" : "badge-muted"));
  }

  // Sync giá trị từ input DOM về state (trước khi save/test)
  function syncRowsFromDom() {
    var inputs = dom.rowsHost.querySelectorAll(".proxy-pool-input");
    Array.prototype.forEach.call(inputs, function (inp) {
      var row = state.rows.find(function (r) { return r.id === inp.dataset.rowId; });
      if (row) row.value = inp.value;
    });
  }

  function collectProxies() {
    syncRowsFromDom();
    var seen = {};
    var out = [];
    state.rows.forEach(function (r) {
      var v = r.value.trim();
      if (v && !seen[v]) { seen[v] = 1; out.push(v); }
    });
    return out;
  }

  function setStatus(text, kind) {
    dom.statusLine.textContent = text || "";
    dom.statusLine.className = "proxy-pool-status muted" + (kind ? " proxy-pool-status-" + kind : "");
  }

  // ── Load from backend ──────────────────────────────────────────────────
  function load() {
    loadLoginFlow();
    loadKiotProxy();
    return api("/api/proxy/pool")
      .then(function (data) {
        state.mode = data.rotation_mode || "round_robin";
        dom.modeSelect.value = state.mode;
        var proxies = data.proxies || [];
        state.rows = proxies.map(function (p) { return makeRow(p); });
        if (state.rows.length === 0) state.rows.push(makeRow(""));
        state.loaded = true;
        renderRows();
        var rt = data.runtime || {};
        if (rt.total) {
          setStatus("Đã lưu " + rt.total + " proxy · " + (rt.live || 0) + " live.", null);
        }
      })
      .catch(function (err) {
        setStatus("Load thất bại: " + err.message, "fail");
      });
  }

  // ── Save ───────────────────────────────────────────────────────────────
  function save() {
    if (state.busy) return;
    var proxies = collectProxies();
    state.busy = true;
    dom.btnSave.disabled = true;
    setStatus("Đang lưu…", null);
    api("/api/proxy/pool", {
      method: "POST",
      body: JSON.stringify({ proxies: proxies, rotation_mode: dom.modeSelect.value }),
    })
      .then(function (data) {
        state.mode = data.rotation_mode;
        // Normalize lại danh sách theo backend (đã dedupe)
        state.rows = (data.proxies || []).map(function (p) { return makeRow(p); });
        if (state.rows.length === 0) state.rows.push(makeRow(""));
        state.lastResults = null;
        renderRows();
        var extra = data.settings_persist_error ? " (cảnh báo: " + data.settings_persist_error + ")" : "";
        setStatus("Đã lưu " + proxies.length + " proxy." + extra, data.settings_persist_error ? "fail" : "ok");
      })
      .catch(function (err) {
        setStatus("Lưu thất bại: " + err.message, "fail");
      })
      .finally(function () {
        state.busy = false;
        dom.btnSave.disabled = false;
      });
  }

  // ── Test All ─────────────────────────────────────────────────────────────
  function testAll() {
    if (state.busy) return;
    var proxies = collectProxies();
    if (proxies.length === 0) {
      setStatus("Không có proxy để test.", "fail");
      return;
    }
    state.busy = true;
    dom.btnTestAll.disabled = true;
    setStatus("Đang test " + proxies.length + " proxy…", null);
    api("/api/proxy/test-all", {
      method: "POST",
      body: JSON.stringify({ proxies: proxies }),
    })
      .then(function (data) {
        var map = {};
        (data.results || []).forEach(function (item) {
          map[item.proxy] = item;
        });
        state.lastResults = map;
        renderRows();
        setStatus(
          "Test xong: " + (data.live || 0) + " live / " + (data.dead || 0) + " dead / " + (data.total || 0) + " tổng.",
          (data.dead || 0) > 0 ? "fail" : "ok"
        );
      })
      .catch(function (err) {
        setStatus("Test thất bại: " + err.message, "fail");
      })
      .finally(function () {
        state.busy = false;
        dom.btnTestAll.disabled = false;
      });
  }

  // ── KiotProxy API Key Rotation section ──────────────────────────────────
  var kiotState = { loaded: false, busy: false, states: [] };

  function collectKiotKeys() {
    if (!dom.kiotKeysTextarea) return [];
    var raw = dom.kiotKeysTextarea.value || "";
    var parts = raw.split(/[\r\n,;]+/);
    var seen = {};
    var out = [];
    parts.forEach(function (item) {
      var v = String(item || "").trim();
      if (v.toLowerCase().indexOf("kiotproxy://") === 0) v = v.slice(12).trim();
      else if (v.toLowerCase().indexOf("kiot:") === 0) v = v.slice(5).trim();
      if (v && !/\s/.test(v) && !seen[v]) {
        seen[v] = 1;
        out.push(v);
      }
    });
    return out;
  }

  function updateKiotKeyCount() {
    var keys = collectKiotKeys();
    if (dom.kiotKeyCount) {
      dom.kiotKeyCount.textContent = keys.length + " key" + (keys.length === 1 ? "" : "s");
    }
  }

  function setKiotStatus(text, kind) {
    if (!dom.kiotStatus) return;
    dom.kiotStatus.textContent = text || "";
    dom.kiotStatus.className = "proxy-pool-status muted" + (kind ? " proxy-pool-status-" + kind : "");
  }

  function setKiotBusy(busy) {
    kiotState.busy = busy;
    if (dom.kiotBtnSave) dom.kiotBtnSave.disabled = busy;
    if (dom.kiotBtnRotateAll) dom.kiotBtnRotateAll.disabled = busy;
    if (dom.kiotBtnCheckAll) dom.kiotBtnCheckAll.disabled = busy;
    if (dom.kiotBtnPushStatic) dom.kiotBtnPushStatic.disabled = busy;
  }

  function renderKiotStates(snap) {
    snap = snap || {};
    var states = snap.states || kiotState.states || [];
    kiotState.states = states;
    var total = states.length;
    var live = states.filter(function (s) { return s.status === "live"; }).length;
    var dead = states.filter(function (s) { return s.status === "dead"; }).length;

    if (dom.kiotSummaryBadge) {
      var txt = total + " key" + (total === 1 ? "" : "s");
      if (live > 0 || dead > 0) {
        txt += " · " + live + " live";
        if (dead > 0) txt += " · " + dead + " dead";
      }
      dom.kiotSummaryBadge.textContent = txt;
      dom.kiotSummaryBadge.className =
        "badge " + (dead > 0 ? "badge-warn" : (live > 0 ? "badge-success" : "badge-muted"));
    }

    if (!dom.kiotTableWrap || !dom.kiotTbody) return;
    if (!states.length) {
      dom.kiotTableWrap.style.display = "none";
      dom.kiotTbody.innerHTML = "";
      return;
    }
    dom.kiotTableWrap.style.display = "block";
    dom.kiotTbody.innerHTML = states
      .map(function (st, idx) {
        var badgeCls = "badge-muted";
        var stLabel = st.status || "idle";
        if (st.status === "live") badgeCls = "badge-success";
        else if (st.status === "dead" || st.status === "error") badgeCls = "badge-warn";
        var proxyTxt = st.masked_proxy || st.raw_proxy || "—";
        var ipTxt = st.real_ip || "—";
        var locTxt = [st.location, st.region].filter(Boolean).join(" / ") || "—";
        var ttcTtl = (st.ttc != null ? st.ttc + "s" : "0s") + " / " + (st.ttl != null ? st.ttl + "s" : "0s");
        var errTitle = st.last_error ? ' title="' + escHtml(st.last_error) + '"' : "";
        return (
          "<tr>" +
            "<td>" + (idx + 1) + "</td>" +
            "<td><code>" + escHtml(st.masked_key || st.key) + "</code></td>" +
            "<td" + errTitle + '><span class="badge ' + badgeCls + '">' + escHtml(stLabel.toUpperCase()) + "</span></td>" +
            "<td><code>" + escHtml(proxyTxt) + "</code></td>" +
            "<td>" + escHtml(ipTxt) + "</td>" +
            "<td>" + escHtml(locTxt) + "</td>" +
            "<td>" + escHtml(ttcTtl) + "</td>" +
            "<td>" +
              '<button type="button" class="btn btn-ghost btn-small kiot-row-rotate" data-key="' + escHtml(st.key) + '" title="Đổi IP mới (/new) cho key này">↻ Xoay</button>' +
            "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function applyKiotConfig(data) {
    if (!dom.kiotKeysTextarea) return;
    dom.kiotEnabled.checked = data.enabled !== false;
    dom.kiotRegion.value = data.region || "";
    dom.kiotProtocol.value = data.protocol || "http";
    dom.kiotPolicy.value = data.rotation_policy || "new_then_current";
    dom.kiotAuthMode.value = data.auth_mode || "ip";
    dom.kiotKeysTextarea.value = (data.keys || []).join("\n");
    updateKiotKeyCount();
    renderKiotStates(data);
    kiotState.loaded = true;
  }

  function loadKiotProxy() {
    if (!dom.kiotKeysTextarea) return Promise.resolve();
    return api("/api/kiotproxy/config")
      .then(function (data) {
        applyKiotConfig(data);
      })
      .catch(function (err) {
        setKiotStatus("Load KiotProxy thất bại: " + err.message, "fail");
      });
  }

  function saveKiotProxy() {
    if (kiotState.busy || !dom.kiotKeysTextarea) return Promise.resolve();
    var keys = collectKiotKeys();
    setKiotBusy(true);
    setKiotStatus("Đang lưu cấu hình KiotProxy…", null);
    return api("/api/kiotproxy/config", {
      method: "POST",
      body: JSON.stringify({
        enabled: !!dom.kiotEnabled.checked,
        keys: keys,
        region: dom.kiotRegion.value,
        protocol: dom.kiotProtocol.value,
        rotation_policy: dom.kiotPolicy.value,
        auth_mode: dom.kiotAuthMode.value,
      }),
    })
      .then(function (data) {
        applyKiotConfig(data);
        var stateMsg = data.enabled
          ? ("Đã bật xoay " + keys.length + " key KiotProxy.")
          : ("Đã lưu " + keys.length + " key (đang tắt xoay).");
        setKiotStatus(stateMsg, "ok");
        return data;
      })
      .catch(function (err) {
        setKiotStatus("Lưu KiotProxy thất bại: " + err.message, "fail");
        throw err;
      })
      .finally(function () {
        setKiotBusy(false);
      });
  }

  function rotateOrCheckKiotAll(forceNew) {
    if (kiotState.busy || !dom.kiotKeysTextarea) return;
    var keys = collectKiotKeys();
    if (!keys.length) {
      setKiotStatus("Chưa có API Key KiotProxy nào trong ô nhập.", "fail");
      return;
    }
    setKiotBusy(true);
    var actionLabel = forceNew ? "Đang xoay IP mới (/new)" : "Đang kiểm tra proxy hiện tại (/current)";
    setKiotStatus(actionLabel + " cho " + keys.length + " key…", null);
    // Lưu cấu hình mới nhất trước khi xoay/kiểm tra
    api("/api/kiotproxy/config", {
      method: "POST",
      body: JSON.stringify({
        enabled: !!dom.kiotEnabled.checked,
        keys: keys,
        region: dom.kiotRegion.value,
        protocol: dom.kiotProtocol.value,
        rotation_policy: dom.kiotPolicy.value,
        auth_mode: dom.kiotAuthMode.value,
      }),
    })
      .then(function () {
        var ep = forceNew ? "/api/kiotproxy/rotate" : "/api/kiotproxy/current";
        return api(ep, {
          method: "POST",
          body: JSON.stringify({ keys: keys, force_new: !!forceNew }),
        });
      })
      .then(function (res) {
        if (res.snapshot) renderKiotStates(res.snapshot);
        else renderKiotStates({ states: res.results || [] });
        var errCount = (res.dead || 0) + (res.error || 0);
        setKiotStatus(
          "Hoàn tất: " + (res.live || 0) + " live / " + (res.dead || 0) + " dead / " + (res.total || 0) + " tổng.",
          errCount > 0 && (res.live || 0) === 0 ? "fail" : "ok"
        );
      })
      .catch(function (err) {
        setKiotStatus("Thao tác KiotProxy thất bại: " + err.message, "fail");
      })
      .finally(function () {
        setKiotBusy(false);
      });
  }

  function rotateSingleKiotKey(key) {
    if (kiotState.busy || !key) return;
    setKiotBusy(true);
    setKiotStatus("Đang xoay IP cho key…", null);
    api("/api/kiotproxy/rotate", {
      method: "POST",
      body: JSON.stringify({ keys: [key], force_new: true }),
    })
      .then(function (res) {
        if (res.snapshot) renderKiotStates(res.snapshot);
        var item = (res.results && res.results[0]) || {};
        if (item.status === "live") {
          setKiotStatus(
            "Đã xoay key " + (item.masked_key || "") + " -> IP " + (item.real_ip || item.masked_proxy || "OK") +
            " (TTC " + (item.ttc || 0) + "s)",
            "ok"
          );
        } else {
          setKiotStatus(
            "Key " + (item.masked_key || "") + " lỗi: " + (item.last_error || item.status),
            "fail"
          );
        }
      })
      .catch(function (err) {
        setKiotStatus("Xoay key thất bại: " + err.message, "fail");
      })
      .finally(function () {
        setKiotBusy(false);
      });
  }

  function pushKiotToStaticPool() {
    var states = kiotState.states || [];
    var liveProxies = [];
    states.forEach(function (st) {
      var p = st.raw_proxy || st.proxy_url;
      if (st.status === "live" && p) liveProxies.push(p);
    });
    if (!liveProxies.length) {
      setKiotStatus("Chưa có IP live nào từ KiotProxy. Hãy bấm 'Xoay IP' hoặc 'Kiểm tra Proxy hiện tại' trước.", "fail");
      return;
    }
    syncRowsFromDom();
    var existing = {};
    state.rows.forEach(function (r) {
      var v = r.value.trim();
      if (v) existing[v] = 1;
    });
    state.rows = state.rows.filter(function (r) { return r.value.trim(); });
    var added = 0;
    liveProxies.forEach(function (p) {
      if (!existing[p]) {
        existing[p] = 1;
        state.rows.push(makeRow(p));
        added++;
      }
    });
    if (state.rows.length === 0) state.rows.push(makeRow(""));
    renderRows();
    setKiotStatus("Đã đẩy " + added + " IP hiện tại xuống danh sách Proxy tĩnh bên dưới (bấm Lưu ở dưới nếu muốn giữ tĩnh).", "ok");
  }

  // ── Telegram section ─────────────────────────────────────────────────
  var tgState = { loaded: false, busy: false };
  var gmail94State = { loaded: false, busy: false };
  var mlState = { loaded: false, busy: false };

  function setTgStatus(text, kind) {
    if (!dom.tgStatus) return;
    dom.tgStatus.textContent = text || "";
    dom.tgStatus.className = "proxy-pool-status muted" + (kind ? " proxy-pool-status-" + kind : "");
  }

  function setTgBadge(configured) {
    if (!dom.tgBadge) return;
    dom.tgBadge.textContent = configured ? "đã cấu hình" : "chưa cấu hình";
    dom.tgBadge.className = "badge " + (configured ? "badge-success" : "badge-muted");
  }

  // ── Login flow (session.login_flow — setting toàn cục) ──────────────────
  function loadLoginFlow() {
    if (!dom.loginFlow) return Promise.resolve();
    return api("/api/settings/session.login_flow")
      .then(function (data) {
        dom.loginFlow.value = (data && data.value === "legacy") ? "legacy" : "anti409";
      })
      .catch(function () {
        dom.loginFlow.value = "anti409";  // 404/chưa set → default
      });
  }

  function saveLoginFlow() {
    if (!dom.loginFlow) return;
    var val = dom.loginFlow.value === "legacy" ? "legacy" : "anti409";
    api("/api/settings/session.login_flow", {
      method: "PUT",
      body: JSON.stringify({ value: val }),
    })
      .then(function () {
        setStatus("Login flow: " + val, "ok");
      })
      .catch(function (err) {
        setStatus("Lưu login flow thất bại: " + err.message, "fail");
      });
  }

  function loadTelegram() {
    if (!dom.tgBotToken) return Promise.resolve();
    return api("/api/telegram/config")
      .then(function (data) {
        dom.tgBotToken.value = data.bot_token || "";
        dom.tgChatId.value = data.chat_id || "";
        setTgBadge(!!data.configured);
        tgState.loaded = true;
      })
      .catch(function (err) {
        setTgStatus("Load thất bại: " + err.message, "fail");
      });
  }

  function saveTelegram() {
    if (tgState.busy) return;
    tgState.busy = true;
    dom.tgSave.disabled = true;
    setTgStatus("Đang lưu…", null);
    api("/api/telegram/config", {
      method: "POST",
      body: JSON.stringify({
        bot_token: dom.tgBotToken.value.trim(),
        chat_id: dom.tgChatId.value.trim(),
      }),
    })
      .then(function (data) {
        setTgBadge(!!data.configured);
        var extra = data.persist_error ? " (cảnh báo: " + data.persist_error + ")" : "";
        setTgStatus("Đã lưu." + extra, data.persist_error ? "fail" : "ok");
      })
      .catch(function (err) {
        setTgStatus("Lưu thất bại: " + err.message, "fail");
      })
      .finally(function () {
        tgState.busy = false;
        dom.tgSave.disabled = false;
      });
  }

  function testTelegram() {
    if (tgState.busy) return;
    tgState.busy = true;
    dom.tgTest.disabled = true;
    setTgStatus("Đang gửi test…", null);
    // Lưu trước rồi test để dùng giá trị mới nhất.
    api("/api/telegram/config", {
      method: "POST",
      body: JSON.stringify({
        bot_token: dom.tgBotToken.value.trim(),
        chat_id: dom.tgChatId.value.trim(),
      }),
    })
      .then(function () { return api("/api/telegram/test", { method: "POST" }); })
      .then(function () { setTgStatus("Đã gửi tin test — kiểm tra Telegram.", "ok"); })
      .catch(function (err) { setTgStatus("Test thất bại: " + err.message, "fail"); })
      .finally(function () {
        tgState.busy = false;
        dom.tgTest.disabled = false;
      });
  }

  function setGmail94Status(text, kind) {
    if (!dom.gmail94Status) return;
    dom.gmail94Status.textContent = text || "";
    dom.gmail94Status.className = "proxy-pool-status muted" + (kind ? " proxy-pool-status-" + kind : "");
  }

  function setGmail94Badge(configured) {
    if (!dom.gmail94Badge) return;
    dom.gmail94Badge.textContent = configured ? "đã cấu hình" : "chưa cấu hình";
    dom.gmail94Badge.className = "badge " + (configured ? "badge-success" : "badge-muted");
  }

  function loadGmail94() {
    if (!dom.gmail94ApiKey) return Promise.resolve();
    return api("/api/gmail94/config")
      .then(function (data) {
        dom.gmail94ApiKey.value = data.api_key || "";
        setGmail94Badge(!!data.configured);
        gmail94State.loaded = true;
      })
      .catch(function (err) {
        setGmail94Status("Load thất bại: " + err.message, "fail");
      });
  }

  function saveGmail94() {
    if (gmail94State.busy || !dom.gmail94ApiKey) return Promise.resolve();
    gmail94State.busy = true;
    dom.gmail94Save.disabled = true;
    setGmail94Status("Đang lưu…", null);
    return api("/api/gmail94/config", {
      method: "POST",
      body: JSON.stringify({ api_key: dom.gmail94ApiKey.value.trim() }),
    })
      .then(function (data) {
        dom.gmail94ApiKey.value = data.api_key || "";
        setGmail94Badge(!!data.configured);
        setGmail94Status("Đã lưu.", "ok");
        return data;
      })
      .catch(function (err) {
        setGmail94Status("Lưu thất bại: " + err.message, "fail");
        throw err;
      })
      .finally(function () {
        gmail94State.busy = false;
        dom.gmail94Save.disabled = false;
      });
  }

  function testGmail94() {
    if (gmail94State.busy || !dom.gmail94ApiKey) return;
    gmail94State.busy = true;
    dom.gmail94Test.disabled = true;
    dom.gmail94Save.disabled = true;
    setGmail94Status("Đang lưu và kiểm tra…", null);
    api("/api/gmail94/config", {
      method: "POST",
      body: JSON.stringify({ api_key: dom.gmail94ApiKey.value.trim() }),
    })
      .then(function (saved) {
        dom.gmail94ApiKey.value = saved.api_key || "";
        setGmail94Badge(!!saved.configured);
        return api("/api/gmail94/test", { method: "POST" });
      })
      .then(function (data) {
        var service = data.service_available ? "sẵn sàng" : "không khả dụng";
        var price = data.service_price == null ? "n/a" : data.service_price;
        setGmail94Status(
          "Tài khoản: " + data.account_name + " (" + data.account_email + ") · số dư " +
          data.balance + " · chatgpt " + service + " · giá " + price,
          data.service_available ? "ok" : "fail"
        );
      })
      .catch(function (err) {
        setGmail94Status("Test thất bại: " + err.message, "fail");
      })
      .finally(function () {
        gmail94State.busy = false;
        dom.gmail94Test.disabled = false;
        dom.gmail94Save.disabled = false;
      });
  }

  // ── Multilogin section ───────────────────────────────────────────────
  function setMLStatus(text, kind) {
    if (!dom.mlStatus) return;
    dom.mlStatus.textContent = text || "";
    dom.mlStatus.className = "proxy-pool-status muted" + (kind ? " proxy-pool-status-" + kind : "");
  }

  function setMLBadge(text, ok) {
    if (!dom.mlBadge) return;
    dom.mlBadge.textContent = text;
    dom.mlBadge.className = "badge " + (ok ? "badge-success" : "badge-muted");
  }

  // api() ném Error("HTTP <code>: <body>"); body lỗi Multilogin là {detail:{code,message}}.
  function mlErrorMessage(err) {
    var raw = String((err && err.message) || err || "");
    var idx = raw.indexOf(": ");
    if (raw.indexOf("HTTP ") === 0 && idx > 0) {
      try {
        var detail = JSON.parse(raw.slice(idx + 2)).detail;
        if (detail && typeof detail === "object" && detail.message) return detail.message;
        if (typeof detail === "string") return detail;
      } catch (e) { /* body không phải JSON: giữ nguyên */ }
    }
    return raw;
  }

  function formatBytes(n) {
    if (typeof n !== "number" || !isFinite(n) || n < 0) return "—";
    var units = ["B", "KiB", "MiB", "GiB", "TiB"];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? String(n) : n.toFixed(2)) + " " + units[i];
  }

  function updateMLModeFields() {
    var mode = dom.mlProxyMode.value;
    dom.mlResidential.hidden = mode !== "multilogin_residential";
    dom.mlIspFields.hidden = mode !== "multilogin_isp";
  }

  function populateMLIsp(proxies) {
    dom.mlIspId.innerHTML = "";
    (proxies || []).forEach(function (p) {
      var option = document.createElement("option");
      option.value = p.id;
      option.textContent = p.label ? p.label + " (" + p.id + ")" : p.id;
      dom.mlIspId.appendChild(option);
    });
    if (!dom.mlIspId.options.length) {
      var empty = document.createElement("option");
      empty.value = "";
      empty.textContent = "Không có ISP proxy";
      dom.mlIspId.appendChild(empty);
    }
  }

  // Chọn ISP đã lưu; nếu chưa có trong danh sách (chưa Test) thì thêm option tạm.
  function selectMLIsp(selectedId) {
    if (!selectedId) return;
    var found = Array.prototype.some.call(dom.mlIspId.options, function (o) { return o.value === selectedId; });
    if (!found) {
      var saved = document.createElement("option");
      saved.value = selectedId;
      saved.textContent = "Đã lưu (" + selectedId + ")";
      dom.mlIspId.appendChild(saved);
    }
    dom.mlIspId.value = selectedId;
  }
  function applyMLConfig(config) {
    dom.mlToken.value = "";
    dom.mlToken.placeholder = config.token_configured
      ? "•••• " + (config.token_last4 || "")
      : "Nhập token để thay đổi";
    dom.mlLauncherUrl.value = config.launcher_url || "";
    dom.mlProxyMode.value = config.proxy_mode || "custom";
    dom.mlCountry.value = config.proxy_country || "";
    dom.mlProtocol.value = config.proxy_protocol || "socks5";
    dom.mlSession.value = config.proxy_session || "sticky";
    selectMLIsp(config.isp_proxy_id || "");
    updateMLModeFields();
    setMLBadge(config.token_configured ? "đã cấu hình" : "chưa cấu hình", !!config.token_configured);
  }

  function readMLForm() {
    var mode = dom.mlProxyMode.value;
    var body = {
      token: dom.mlToken.value.trim(),
      proxy_mode: mode,
      proxy_country: dom.mlCountry.value.trim().toUpperCase(),
      proxy_protocol: dom.mlProtocol.value,
      proxy_session: dom.mlSession.value,
    };
    var launcher = dom.mlLauncherUrl.value.trim();
    if (launcher) body.launcher_url = launcher;
    if (mode === "multilogin_residential" && !/^[A-Z]{2}$/.test(body.proxy_country)) {
      throw new Error("Country phải gồm đúng 2 chữ cái (VD: US).");
    }
    if (mode === "multilogin_isp") {
      if (!dom.mlIspId.value) throw new Error("Hãy chọn một ISP proxy (bấm Test / Refresh để tải danh sách).");
      body.isp_proxy_id = dom.mlIspId.value;
    }
    if (!body.proxy_country) body.proxy_country = "US"; // server luôn yêu cầu 2 ký tự
    return body;
  }

  function setMLBusy(busy) {
    mlState.busy = busy;
    dom.mlSave.disabled = busy;
    dom.mlTest.disabled = busy;
    dom.mlMintToken.disabled = busy;
  }

  function setMLMintStatus(text, kind) {
    dom.mlMintStatus.textContent = text || "";
    dom.mlMintStatus.className = "proxy-pool-status muted" + (kind ? " proxy-pool-status-" + kind : "");
  }

  // Token tạm chỉ nằm trong ô nhập và body request; luôn xóa ô sau khi xong.
  function mintMultilogin() {
    if (mlState.busy || !dom.mlApiToken) return;
    var tempToken = dom.mlApiToken.value.trim();
    if (!tempToken) {
      setMLMintStatus("Hãy dán API token tạm từ Multilogin → Info.", "fail");
      return;
    }
    var expiry = dom.mlTokenExpiry.value;
    setMLBusy(true);
    setMLMintStatus("Đang tạo automation token…", null);
    api("/api/multilogin/automation-token", {
      method: "POST",
      body: JSON.stringify({ token: tempToken, expiry: expiry }),
    })
      .then(function () {
        return loadMultilogin().then(function () {
          setMLMintStatus("Đã tạo và lưu automation token (thời hạn " + expiry + ").", "ok");
        });
      })
      .catch(function (err) {
        setMLMintStatus("Tạo thất bại: " + mlErrorMessage(err), "fail");
      })
      .finally(function () {
        dom.mlApiToken.value = "";
        setMLBusy(false);
      });
  }

  function loadMultilogin() {
    if (!dom.mlToken) return Promise.resolve();
    return api("/api/multilogin/config")
      .then(function (config) {
        applyMLConfig(config);
        mlState.loaded = true;
      })
      .catch(function (err) {
        setMLStatus("Load thất bại: " + mlErrorMessage(err), "fail");
      });
  }

  function testMultilogin() {
    if (mlState.busy || !dom.mlToken) return;
    var body = { token: dom.mlToken.value.trim() };
    var launcher = dom.mlLauncherUrl.value.trim();
    if (launcher) body.launcher_url = launcher;
    var selected = dom.mlIspId.value;
    setMLBusy(true);
    setMLStatus("Đang kết nối…", null);
    api("/api/multilogin/test", { method: "POST", body: JSON.stringify(body) })
      .then(function (data) {
        populateMLIsp(data.isp_proxies);
        selectMLIsp(selected);
        dom.mlTraffic.textContent = formatBytes(data.traffic_bytes);
        setMLBadge("đã kết nối", true);
        setMLStatus(
          "Kết nối thành công · launcher " + (data.launcher_version || "?") +
          " · " + (data.isp_proxies || []).length + " ISP proxy.",
          "ok"
        );
      })
      .catch(function (err) {
        setMLBadge("kết nối lỗi", false);
        setMLStatus("Test thất bại: " + mlErrorMessage(err), "fail");
      })
      .finally(function () { setMLBusy(false); });
  }

  function saveMultilogin() {
    if (mlState.busy || !dom.mlToken) return;
    var body;
    try { body = readMLForm(); } catch (err) {
      setMLStatus(err.message, "fail");
      return;
    }
    setMLBusy(true);
    setMLStatus("Đang lưu…", null);
    api("/api/multilogin/config", { method: "POST", body: JSON.stringify(body) })
      .then(function (config) {
        applyMLConfig(config);
        setMLStatus("Đã lưu.", "ok");
      })
      .catch(function (err) {
        setMLBadge("lưu lỗi", false);
        setMLStatus("Lưu thất bại: " + mlErrorMessage(err), "fail");
      })
      .finally(function () { setMLBusy(false); });
  }
  // ── Paste modal ──────────────────────────────────────────────────────────
  function openPaste() {
    dom.pasteTextarea.value = "";
    dom.pasteModal.style.display = "flex";
    dom.pasteTextarea.focus();
  }
  function closePaste() {
    dom.pasteModal.style.display = "none";
  }
  function applyPaste() {
    var lines = dom.pasteTextarea.value.split("\n");
    syncRowsFromDom();
    var existing = {};
    state.rows.forEach(function (r) {
      var v = r.value.trim();
      if (v) existing[v] = 1;
    });
    // Bỏ row rỗng cuối nếu đang trống
    state.rows = state.rows.filter(function (r) { return r.value.trim(); });
    var added = 0;
    lines.forEach(function (line) {
      var v = line.trim();
      if (v && !existing[v]) {
        existing[v] = 1;
        state.rows.push(makeRow(v));
        added++;
      }
    });
    if (state.rows.length === 0) state.rows.push(makeRow(""));
    state.lastResults = null;
    renderRows();
    closePaste();
    setStatus("Đã thêm " + added + " proxy. Nhớ bấm Lưu.", null);
  }

  // ── Event wiring ───────────────────────────────────────────────────────
  function bindEvents() {
    dom.navItems.forEach(function (btn) {
      btn.addEventListener("click", function () {
        activateSection(btn.dataset.settingsSection);
      });
    });

    dom.btnAdd.addEventListener("click", function () {
      syncRowsFromDom();
      state.rows.push(makeRow(""));
      renderRows();
      // Focus input vừa thêm
      var inputs = dom.rowsHost.querySelectorAll(".proxy-pool-input");
      if (inputs.length) inputs[inputs.length - 1].focus();
    });

    dom.btnPaste.addEventListener("click", openPaste);
    dom.btnTestAll.addEventListener("click", testAll);
    dom.btnSave.addEventListener("click", save);

    if (dom.tgSave) dom.tgSave.addEventListener("click", saveTelegram);
    if (dom.tgTest) dom.tgTest.addEventListener("click", testTelegram);
    if (dom.gmail94Save) dom.gmail94Save.addEventListener("click", saveGmail94);
    if (dom.gmail94Test) dom.gmail94Test.addEventListener("click", testGmail94);
    if (dom.mlSave) dom.mlSave.addEventListener("click", saveMultilogin);
    if (dom.mlTest) dom.mlTest.addEventListener("click", testMultilogin);
    if (dom.mlMintToken) dom.mlMintToken.addEventListener("click", mintMultilogin);
    if (dom.mlProxyMode) dom.mlProxyMode.addEventListener("change", updateMLModeFields);
    if (dom.loginFlow) dom.loginFlow.addEventListener("change", saveLoginFlow);
    if (dom.kiotKeysTextarea) dom.kiotKeysTextarea.addEventListener("input", updateKiotKeyCount);
    if (dom.kiotBtnSave) dom.kiotBtnSave.addEventListener("click", saveKiotProxy);
    if (dom.kiotEnabled) dom.kiotEnabled.addEventListener("change", saveKiotProxy);
    if (dom.kiotBtnRotateAll) {
      dom.kiotBtnRotateAll.addEventListener("click", function () { rotateOrCheckKiotAll(true); });
    }
    if (dom.kiotBtnCheckAll) {
      dom.kiotBtnCheckAll.addEventListener("click", function () { rotateOrCheckKiotAll(false); });
    }
    if (dom.kiotBtnPushStatic) {
      dom.kiotBtnPushStatic.addEventListener("click", pushKiotToStaticPool);
    }
    if (dom.kiotTbody) {
      dom.kiotTbody.addEventListener("click", function (e) {
        var btn = e.target.closest(".kiot-row-rotate");
        if (!btn) return;
        rotateSingleKiotKey(btn.getAttribute("data-key"));
      });
    }

    dom.modeSelect.addEventListener("change", function () {
      state.mode = dom.modeSelect.value;
    });

    // Delegation: remove row + input edit invalidate test result
    dom.rowsHost.addEventListener("click", function (e) {
      var btn = e.target.closest(".proxy-pool-remove");
      if (!btn) return;
      syncRowsFromDom();
      state.rows = state.rows.filter(function (r) { return r.id !== btn.dataset.rowId; });
      if (state.rows.length === 0) state.rows.push(makeRow(""));
      renderRows();
    });

    dom.rowsHost.addEventListener("input", function (e) {
      var inp = e.target.closest(".proxy-pool-input");
      if (!inp) return;
      var row = state.rows.find(function (r) { return r.id === inp.dataset.rowId; });
      if (row) row.value = inp.value;
    });

    // Paste modal
    dom.pasteClose.addEventListener("click", closePaste);
    dom.pasteCancel.addEventListener("click", closePaste);
    dom.pasteApply.addEventListener("click", applyPaste);
    dom.pasteModal.addEventListener("click", function (e) {
      if (e.target === dom.pasteModal) closePaste();
    });
  }

  // ── Lazy-load khi mở tab Settings lần đầu ────────────────────────────────
  function init() {
    cacheDom();
    if (!dom.section) return; // tab không tồn tại
    bindEvents();
    activateSection("proxies");

    document.addEventListener("gpt:tab", function (e) {
      if (e.detail && e.detail.tab === "settings" && !state.loaded) {
        load();
      }
      if (e.detail && e.detail.tab === "settings" && !tgState.loaded) {
        loadTelegram();
      }
      if (e.detail && e.detail.tab === "settings" && !gmail94State.loaded) {
        loadGmail94();
      }
      if (e.detail && e.detail.tab === "settings" && !mlState.loaded) {
        loadMultilogin();
      }
    });

    // Nếu tab settings đã active sẵn lúc reload (ui.active_tab persisted)
    if (document.getElementById("tab-settings").classList.contains("active") && !state.loaded) {
      load();
      loadTelegram();
      loadGmail94();
      loadMultilogin();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
