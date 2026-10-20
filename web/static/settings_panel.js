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
    // GPMLogin section
    dom.gpmApiPort = $("gpm-api-port");
    dom.gpmGroupId = $("gpm-group-id");
    dom.gpmTest = $("gpm-test");
    dom.gpmSave = $("gpm-save");
    dom.gpmStatus = $("gpm-status");
    dom.gpmBadge = $("gpm-status-badge");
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

  // ── Telegram section ─────────────────────────────────────────────────
  var tgState = { loaded: false, busy: false };
  var gmail94State = { loaded: false, busy: false };
  var gpmState = { loaded: false, busy: false };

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

  function setGPMStatus(text, kind) {
    if (!dom.gpmStatus) return;
    dom.gpmStatus.textContent = text || "";
    dom.gpmStatus.className = "proxy-pool-status muted" + (kind ? " proxy-pool-status-" + kind : "");
  }

  function setGPMBadge(text, connected) {
    if (!dom.gpmBadge) return;
    dom.gpmBadge.textContent = text;
    dom.gpmBadge.className = "badge " + (connected ? "badge-success" : "badge-muted");
  }

  function readGPMPort() {
    var port = Number(dom.gpmApiPort.value);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      throw new Error("API port phải là số nguyên từ 1 đến 65535.");
    }
    return port;
  }

  function populateGPMGroups(groups, selectedId) {
    dom.gpmGroupId.innerHTML = "";
    (groups || []).forEach(function (group) {
      var option = document.createElement("option");
      option.value = group.id;
      option.textContent = group.name + " (" + group.id + ")";
      dom.gpmGroupId.appendChild(option);
    });
    if (selectedId && (groups || []).some(function (group) { return group.id === selectedId; })) {
      dom.gpmGroupId.value = selectedId;
    }
    if (!dom.gpmGroupId.options.length) {
      var empty = document.createElement("option");
      empty.value = "";
      empty.textContent = "Không có group";
      dom.gpmGroupId.appendChild(empty);
    }
  }

  function refreshGPMGroups(port, selectedId) {
    return api("/api/gpmlogin/test", {
      method: "POST",
      body: JSON.stringify({ port: port, group_id: null }),
    }).then(function (data) {
      populateGPMGroups(data.groups, selectedId);
      setGPMBadge("đã kết nối", true);
      setGPMStatus(
        "Kết nối thành công" + (data.sender ? " · " + data.sender : "") +
        " · " + (data.groups || []).length + " group.",
        "ok"
      );
      return data;
    });
  }

  function loadGPMLogin() {
    if (!dom.gpmApiPort) return Promise.resolve();
    return api("/api/gpmlogin/config")
      .then(function (config) {
        dom.gpmApiPort.value = config.port || 9495;
        return refreshGPMGroups(config.port || 9495, config.group_id).catch(function (err) {
          if (config.group_id) populateGPMGroups([{ id: config.group_id, name: config.group_name || "Group đã lưu" }], config.group_id);
          setGPMBadge("kết nối lỗi", false);
          setGPMStatus("Test thất bại: " + err.message, "fail");
        });
      })
      .finally(function () { gpmState.loaded = true; });
  }

  function testGPMLogin() {
    if (gpmState.busy || !dom.gpmApiPort) return;
    var port;
    try { port = readGPMPort(); } catch (err) {
      setGPMStatus(err.message, "fail");
      return;
    }
    var selected = dom.gpmGroupId.value;
    gpmState.busy = true;
    dom.gpmTest.disabled = true;
    setGPMStatus("Đang kết nối…", null);
    refreshGPMGroups(port, selected)
      .catch(function (err) {
        setGPMBadge("kết nối lỗi", false);
        setGPMStatus("Test thất bại: " + err.message, "fail");
      })
      .finally(function () {
        gpmState.busy = false;
        dom.gpmTest.disabled = false;
      });
  }

  function saveGPMLogin() {
    if (gpmState.busy || !dom.gpmApiPort) return;
    var port;
    try { port = readGPMPort(); } catch (err) {
      setGPMStatus(err.message, "fail");
      return;
    }
    var groupId = dom.gpmGroupId.value;
    if (!groupId) {
      setGPMStatus("Hãy chọn một group GPMLogin.", "fail");
      return;
    }
    gpmState.busy = true;
    dom.gpmSave.disabled = true;
    dom.gpmTest.disabled = true;
    setGPMStatus("Đang kiểm tra và lưu…", null);
    api("/api/gpmlogin/config", {
      method: "POST",
      body: JSON.stringify({ port: port, group_id: groupId }),
    })
      .then(function (data) {
        populateGPMGroups(data.groups, data.group_id);
        setGPMBadge("đã cấu hình", true);
        setGPMStatus("Đã lưu · " + data.group_name, "ok");
      })
      .catch(function (err) {
        setGPMBadge("lưu lỗi", false);
        setGPMStatus("Lưu thất bại: " + err.message, "fail");
      })
      .finally(function () {
        gpmState.busy = false;
        dom.gpmSave.disabled = false;
        dom.gpmTest.disabled = false;
      });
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
    if (dom.gpmSave) dom.gpmSave.addEventListener("click", saveGPMLogin);
    if (dom.gpmTest) dom.gpmTest.addEventListener("click", testGPMLogin);
    if (dom.loginFlow) dom.loginFlow.addEventListener("change", saveLoginFlow);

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
      if (e.detail && e.detail.tab === "settings" && !gpmState.loaded) {
        loadGPMLogin();
      }
    });

    // Nếu tab settings đã active sẵn lúc reload (ui.active_tab persisted)
    if (document.getElementById("tab-settings").classList.contains("active") && !state.loaded) {
      load();
      loadTelegram();
      loadGmail94();
      loadGPMLogin();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
