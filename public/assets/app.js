(() => {
  const PMCS = (window.PMCS = window.PMCS || {});
  const {
    state,
    ICONS,
    ROLE_LABEL,
    $,
    esc,
    api,
    toast,
    isAdmin,
    hasPerm,
    canAccessRoute,
    getDefaultRoute,
    loadUserPrefs,
    saveUserLoc,
    initTheme,
    logout,
  } = PMCS;

  const {
    mountComboBox,
    openModal,
    closeModal,
    closeDrawer,
    openCommandPalette,
    closeCommandPalette,
    openOverlayMenu,
    closeOverlayMenu,
    closeOtherOverlayMenus,
    closeColFilterPop,
    closeMatSuggestPop,
    closeAllFloatingPops,
    initGlobalFloatTip,
    enhanceCheckboxes,
  } = PMCS.ui;

  let _globalLocCb = null;

  // ==================== Sidebar (3-Group BoardUI Navigation) ====================
  function renderNav() {
    const navEl = $("#sb-nav");
    if (!navEl) return;

    const groups = [
      {
        title: "日常业务",
        items: [
          { id: "dashboard", label: "概览看板", ic: ICONS.dashboard, perm: "dashboard" },
          { id: "inventory", label: "物料库存详情", ic: ICONS.inventory, perm: "inventory" },
          { id: "picking", label: "领料申请与提单", ic: ICONS.picking, perm: "picking" },
          {
            id: "print-center",
            label: "文件打印申请",
            ic: ICONS.printer,
            perm: "print-center",
            count: isAdmin() ? state.kpi.pending_print || 0 : 0,
            danger: isAdmin() && (state.kpi.pending_print || 0) > 0,
          },
          { id: "reservations", label: "项目预留调控", ic: ICONS.reservations, perm: "reservations", count: state.kpi.reserved_sku || 0 },
        ],
      },
      {
        title: "监控协同",
        items: [
          {
            id: hasPerm("unposted") ? "unposted" : "sap-picking",
            label: "SAP 领料与卡单",
            ic: ICONS.sapPicking,
            permFn: () => hasPerm("unposted") || hasPerm("sap-picking"),
            activeFn: (r) => r === "unposted" || r === "sap-picking",
            count: hasPerm("unposted") ? state.kpi.unposted_picking || 0 : 0,
            danger: true,
          },
          { id: "borrows", label: "特批借调审批", ic: ICONS.borrows, perm: "borrows", count: state.kpi.pending_borrow || 0, danger: (state.kpi.pending_borrow || 0) > 0 },
          {
            id: "audit",
            label: "领料留痕与预警",
            ic: ICONS.audit,
            perm: "audit",
            count: state.kpi.open_variance || 0,
            danger: (state.kpi.open_variance || 0) > 0,
          },
          { id: "rpa-monitor", label: "SAP 自动监控", ic: ICONS.bot, perm: "rpa-monitor" },
        ],
      },
      {
        title: "系统治理",
        items: [
          { id: "sync", label: "数据导入与同步", ic: ICONS.sync, perm: "sync" },
          { id: "users", label: "账号与权限管理", ic: ICONS.users, perm: "users" },
          { id: "backup", label: "基础字典与热备份", ic: ICONS.backup, perm: "backup" },
        ],
      },
    ];

    const visibleGroups = [];
    const sigParts = [state.user?.username || "", state.user?.role || ""];
    groups.forEach((grp) => {
      const visible = grp.items.filter((it) => (it.permFn ? it.permFn() : hasPerm(it.perm)));
      if (!visible.length) return;
      visibleGroups.push({ title: grp.title, items: visible });
      sigParts.push(grp.title + ":" + visible.map((it) => it.id).join(","));
    });
    const navSig = sigParts.join("|");

    if (navEl.dataset.navSig !== navSig || !navEl.children.length) {
      const htmlParts = [];
      visibleGroups.forEach((grp) => {
        if (htmlParts.length > 0) htmlParts.push(`<div class="sb-sep"></div>`);
        htmlParts.push(`<div class="sb-group-lbl">${esc(grp.title)}</div>`);
        grp.items.forEach((it) => {
          htmlParts.push(`
            <a href="#${esc(it.id)}" data-nav-id="${esc(it.id)}" title="${esc(it.label)}">
              ${it.ic}
              <span class="sb-label bui-collapsible">${esc(it.label)}</span>
            </a>`);
        });
      });
      navEl.innerHTML = htmlParts.join("");
      navEl.dataset.navSig = navSig;
    }

    // Update .active classes & .sb-count badges in place (0 <-> >0 safe)
    const itemMap = new Map();
    visibleGroups.forEach((grp) => grp.items.forEach((it) => itemMap.set(it.id, it)));

    navEl.querySelectorAll("a[data-nav-id]").forEach((a) => {
      const it = itemMap.get(a.dataset.navId);
      if (!it) return;
      const isActive = it.activeFn ? it.activeFn(state.route) : state.route === it.id;
      a.classList.toggle("active", !!isActive);

      const cnt = Number(it.count || 0);
      let badge = a.querySelector(".sb-count");
      if (cnt > 0) {
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "sb-count bui-collapsible";
          a.appendChild(badge);
        }
        badge.classList.toggle("danger", !!it.danger);
        const txt = String(cnt);
        if (badge.textContent !== txt) badge.textContent = txt;
      } else if (badge) {
        badge.remove();
      }
    });
  }

  function renderUserCard() {
    if (!state.user || !$("#team-card")) return;
    const ch = (state.user.real_name || state.user.username || "U")[0];
    $("#team-card").innerHTML = `
      <span class="av av-md av-blue">${esc(ch)}</span>
      <span class="t bui-collapsible">
        <b>${esc(state.user.real_name)}</b>
        <small>${esc(ROLE_LABEL[state.user.role] || state.user.role)} · ${esc(state.user.sap_username || "未绑SAP")}</small>
      </span>
      <span class="chev bui-collapsible">${ICONS.chev}</span>`;
  }

  // ==================== Global Topbar (Location Switcher + ⌘K + RBAC Bell) ====================
  function syncGlobalLocBar() {
    if (_globalLocCb && typeof _globalLocCb.setValue === "function") {
      _globalLocCb.setValue(state.storageLoc || "1001");
    }
  }

  function syncTopbarBell() {
    const bellBtn = $("#topbar-unposted-btn");
    if (!bellBtn) return;
    if (!state.user || !(hasPerm("unposted") || hasPerm("sap-picking"))) {
      bellBtn.classList.add("hidden");
      return;
    }
    bellBtn.classList.remove("hidden");
    const targetRoute = hasPerm("unposted") ? "unposted" : "sap-picking";
    bellBtn.setAttribute("href", "#" + targetRoute);
    const cnt = hasPerm("unposted") ? Number(state.kpi.all_unposted_picking || state.kpi.unposted_picking || 0) : 0;
    bellBtn.setAttribute(
      "data-tip",
      hasPerm("unposted")
        ? `SAP 未过账卡单监控（${cnt} 条待复核）`
        : "查看 SAP 领料全量记录"
    );
    bellBtn.innerHTML = `${ICONS.bell}${cnt > 0 ? `<span class="dot">${cnt > 99 ? "99+" : cnt}</span>` : ""}`;
  }

  function renderTopbar() {
    const locBar = $("#global-loc-bar");
    if (locBar) {
      _globalLocCb = mountComboBox(locBar, {
        items: [
          { id: "1001", initials: "01", label: "1001 键合原材料库", sub: "1001", avClass: "av-lime" },
          { id: "1004", initials: "04", label: "1004 湿法清洗库", sub: "1004", avClass: "av-blue" },
          { id: "1010", initials: "10", label: "1010 质检返修库", sub: "1010", avClass: "av-neutral" },
          { id: "ALL", initials: "全", label: "全部存储地点", sub: "ALL", avClass: "av-pink" },
        ],
        value: state.storageLoc || "1001",
        multiple: false,
        placeholder: "选择存储地点…",
        onChange: async (val) => {
          if (!val || val === state.storageLoc) return;
          const seq = ++_metaSeq;
          saveUserLoc(val);
          await refreshShellMeta();
          if (seq !== _metaSeq) return;
          renderRoute();
        },
      });
    }
    syncTopbarBell();
  }

  // ==================== Account Modals & Help Modal ====================
  function openHelpModal() {
    openModal(`
      <h2>PMCS 管控规则与操作说明</h2>
      <div style="font-size:13px;line-height:1.75;color:var(--color-text-secondary);margin-top:8px;">
        <p><b>1. 物料主数据与编码归一：</b>以 <code>AI-Material Data</code> 为准；外购件/标准件统一按 <b>MDM 编码</b> 对齐 SAP，外协件按 <b>物料编码</b> 对齐。</p>
        <p><b>2. 顶层预留防错领公式：</b>净可用现货 = <code>max(0, SAP库存 - 排队冻结 - SAP未过账卡单)</code>；公共池可用 = <code>max(0, 净可用现货 - 各项目预留汇总)</code>；本项目可领 = <code>本项目预留实分现货 + 公共池可用</code>，保护项目料不被误领并防止卡单超领。</p>
        <p><b>3. SAP 未过账卡单复核：</b><code>SAP Picking</code> 中 <b>过账发货无 X 标识</b> 的有效在途单据，领料提单时将强制弹出红色复核警示，防止 SAP 提同料号报错。</p>
        <p><b>4. 在途采购统计口径：</b><code>采购清单</code> AF 列（SAP入库）已自动剔除“已入库”和“已取消”。</p>
      </div>
      <div class="form-actions"><button type="button" class="btn btn-primary" id="hlp-ok">知道了</button></div>`);
    $("#hlp-ok").onclick = closeModal;
  }

  function openPwdModal() {
    openModal(`
      <h2>修改登录密码</h2>
      <label class="field"><span>原密码</span><input type="password" id="cp-o" value="" autocomplete="new-password"></label>
      <label class="field"><span>新密码（至少6位）</span><input type="password" id="cp-n" value="" autocomplete="new-password"></label>
      <div class="form-actions">
        <button type="button" class="btn" id="cp-c">取消</button>
        <button type="button" class="btn btn-primary" id="cp-ok">确认修改</button>
      </div>`);
    $("#cp-c").onclick = closeModal;
    $("#cp-ok").onclick = () =>
      PMCS.withButtonLock($("#cp-ok"), async () => {
        try {
          const res = await api("/api/user/password", {
            method: "PUT",
            body: { old_password: $("#cp-o").value, new_password: $("#cp-n").value },
          });
          if (res && res.token) {
            state.token = res.token;
            localStorage.setItem("pmcs-token", res.token);
          }
          toast("密码修改成功", "ok");
          closeModal();
        } catch (err) {
          toast(err.message, "error");
        }
      }, "修改中…");
  }

  function openSapCredModal() {
    if (!state.user) return;
    openModal(`
      <h2>绑定 / 更新本人 SAP 账号（Fernet 加密存储）</h2>
      <label class="field"><span>SAP 账号</span><input type="text" id="sc-u" value="${esc(state.user.sap_username || "")}"></label>
      <label class="field"><span>SAP 密码（${state.user.has_sap_pwd ? "已设置 · 不可查看，留空不变" : "可选"}）</span><input type="password" id="sc-p" value="" placeholder="${state.user.has_sap_pwd ? "已安全加密，不可查看；留空保持不变" : "仅用于后续全自动领料，加密存储不回显"}" data-tip="仅用于后续全自动领料，加密存储不回显" autocomplete="new-password"></label>
      <label class="field"><span>SAP 集团号</span><input type="text" id="sc-c" value="${esc(state.user.sap_client || "800")}"></label>
      <div class="form-actions">
        <button type="button" class="btn" id="sc-x">取消</button>
        <button type="button" class="btn btn-primary" id="sc-ok">保存绑定</button>
      </div>`);
    $("#sc-x").onclick = closeModal;
    $("#sc-ok").onclick = () =>
      PMCS.withButtonLock($("#sc-ok"), async () => {
        try {
          await api("/api/user/sap-cred", {
            method: "PUT",
            body: {
              sap_username: $("#sc-u").value,
              sap_password: $("#sc-p").value || null,
              sap_client: $("#sc-c").value,
            },
          });
          const me = await api("/api/auth/me");
          state.user = me.user;
          renderUserCard();
          toast("SAP 凭证已加密保存", "ok");
          closeModal();
        } catch (err) {
          toast(err.message, "error");
        }
      }, "保存中…");
  }

  // ==================== Metadata & Router ====================
  function _applySapDictPayload(d) {
    if (!d || typeof d !== "object") return;
    const cfg = d.config && typeof d.config === "object" ? d.config : null;
    const sd = d.sap_defaults && typeof d.sap_defaults === "object" ? d.sap_defaults : null;
    const merged = Object.assign({}, state.sapDefaults);
    if (cfg) {
      if (cfg.default_plant) merged.default_plant = cfg.default_plant;
      if (cfg.default_storage_loc) merged.default_storage_loc = cfg.default_storage_loc;
      if (Array.isArray(cfg.plants)) merged.plants = cfg.plants.slice();
      if (Array.isArray(cfg.picking_projects)) merged.picking_projects = cfg.picking_projects.slice();
      if (Array.isArray(cfg.picking_orders)) merged.picking_orders = cfg.picking_orders.slice();
      if (cfg.default_movement_type) merged.default_movement_type = cfg.default_movement_type;
      if (Array.isArray(cfg.editable_movement_types)) merged.editable_movement_types = cfg.editable_movement_types.slice();
      if (cfg.allow_edit_movement_type !== undefined) merged.allow_edit_movement_type = cfg.allow_edit_movement_type;
    }
    if (sd) {
      Object.assign(merged, sd);
    }
    state.sapDefaults = merged;
    if (Array.isArray(merged.picking_projects) && merged.picking_projects.length) {
      state.projects = merged.picking_projects.slice();
    } else if (Array.isArray(d.projects) && d.projects.length) {
      state.projects = d.projects.slice();
    }
    if (Array.isArray(d.reserved_projects)) {
      state.reservedProjects = d.reserved_projects.slice();
    }
    if (state.projects.length && (!state.pickProject || !state.projects.includes(state.pickProject))) {
      state.pickProject = state.projects[0];
    }
  }

  let _sapCfgTs = 0;
  let _sapCfgUser = "";
  let _sapCfgInflight = null;

  async function syncSapConfig(opts = {}) {
    if (!state.user) return;
    const uname = String(state.user.username || "");
    const force = !!(opts && opts.force);
    const nowMs = Date.now();
    if (!force && _sapCfgUser === uname && nowMs - _sapCfgTs < 5000) {
      return;
    }
    if (_sapCfgInflight && _sapCfgUser === uname && !force) {
      return _sapCfgInflight;
    }
    const req = (async () => {
      try {
        const d = await api("/api/config");
        _applySapDictPayload(d);
        _sapCfgTs = Date.now();
        _sapCfgUser = uname;
      } catch (_) {}
    })();
    _sapCfgInflight = req;
    try {
      await req;
    } finally {
      if (_sapCfgInflight === req) _sapCfgInflight = null;
    }
  }

  async function refreshShellMeta() {
    if (!state.user) return;
    try {
      if (hasPerm("dashboard")) {
        const d = await api(`/api/dashboard/summary?storage_loc=${encodeURIComponent(state.storageLoc)}`);
        if (d.kpi) state.kpi = d.kpi;
        _applySapDictPayload(d);
        _sapCfgTs = Date.now();
        _sapCfgUser = String(state.user.username || "");
      } else {
        await syncSapConfig({ force: true });
      }
      renderNav();
      syncTopbarBell();
    } catch (_) {}
  }

  let _routeSeq = 0;
  let _metaSeq = 0;
  let _currentRouteCleanup = null;

  function _runRouteCleanup() {
    if (typeof _currentRouteCleanup === "function") {
      try {
        _currentRouteCleanup();
      } catch (_) {}
    }
    _currentRouteCleanup = null;
  }

  async function renderRoute() {
    if (!state.user) return;
    const mySeq = ++_routeSeq;
    _runRouteCleanup();
    if (PMCS.views && typeof PMCS.views.stopRpaMonitorTimer === "function") {
      PMCS.views.stopRpaMonitorTimer();
    }
    closeAllFloatingPops();

    try {
      if (!canAccessRoute(state.route)) {
        state.route = getDefaultRoute();
        if (location.hash !== "#" + state.route) {
          location.hash = "#" + state.route;
          return;
        }
      }
      renderNav();
      syncTopbarBell();
      syncGlobalLocBar();

      const V = PMCS.views || {};
      const map = {
        dashboard: V.dashboard,
        inventory: V.inventory,
        picking: V.picking,
        "print-center": V.printCenter,
        "rpa-monitor": V.rpaMonitor,
        reservations: V.reservations,
        "sap-picking": V.sapPicking,
        unposted: V.unposted,
        borrows: V.borrows,
        audit: V.audit,
        sync: V.sync,
        users: V.users,
        backup: V.backup,
      };
      const fn = map[state.route] || map[getDefaultRoute()];
      if (typeof fn !== "function") {
        const mn = $("#main");
        if (mn) {
          mn.innerHTML = `<div class="pn" style="margin:12px 0;"><b>视图模块尚未加载：</b><code>${esc(state.route)}</code></div>`;
        }
        return;
      }
      const mn = $("#main");
      if (mn) {
        mn.classList.remove("bui-view-in");
        delete mn.dataset.manualEnter;
      }
      const cleanupFn = await fn();
      if (mySeq !== _routeSeq) {
        if (typeof cleanupFn === "function") {
          try { cleanupFn(); } catch (_) {}
        }
        return;
      }
      if (typeof cleanupFn === "function") {
        _currentRouteCleanup = cleanupFn;
      }
      if (mn) {
        if (typeof enhanceCheckboxes === "function") enhanceCheckboxes(mn);
        if (mn.dataset.manualEnter !== "1" && !(PMCS.motion && PMCS.motion.prefersReducedMotion())) {
          mn.classList.remove("bui-view-in");
          void mn.offsetWidth;
          mn.classList.add("bui-view-in");
        }
      }
    } catch (e) {
      console.error("[PMCS renderRoute error]", e);
      toast(e.message || "页面渲染失败", "error");
      const mn = $("#main");
      if (mn && !mn.innerHTML.trim()) {
        mn.innerHTML = `<div class="pn" style="margin:12px 0;color:var(--color-text-error-primary);"><b>页面加载异常：</b>${esc(e.message || String(e))}</div>`;
      }
    }
  }

  function navigate(route) {
    const target = String(route || "").replace(/^#/, "") || getDefaultRoute();
    const sameHash = location.hash === "#" + target;
    state.route = target;
    if (!sameHash) {
      location.hash = "#" + target;
    } else {
      renderRoute();
    }
  }

  // ==================== Boot ====================
  async function boot() {
    initGlobalFloatTip();
    initTheme();

    if ($("#ic-search")) $("#ic-search").innerHTML = ICONS.search;
    if ($("#ic-cmdk")) $("#ic-cmdk").innerHTML = ICONS.command;
    if ($("#ic-help")) $("#ic-help").innerHTML = ICONS.help;
    if ($("#btn-collapse")) $("#btn-collapse").innerHTML = ICONS.collapse;

    if ($("#btn-collapse")) {
      $("#btn-collapse").onclick = () => $("#sb").classList.toggle("mini");
    }
    if ($("#btn-help")) $("#btn-help").onclick = openHelpModal;
    if ($("#sb-search-btn")) $("#sb-search-btn").onclick = openCommandPalette;
    if ($("#btn-cmdk")) $("#btn-cmdk").onclick = openCommandPalette;

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".cb-wrap, .col-flt-pop, .col-flt-btn, .mat-sug-pop, [data-mat-sug-input], .team-wrap, #usr-batch-menu, #usr-batch-btn")) {
        closeAllFloatingPops();
        return;
      }
      if (!e.target.closest(".cb-wrap")) {
        document.querySelectorAll(".cb-wrap.open").forEach((w) => {
          if (typeof w._closePopover === "function") w._closePopover();
          else w.classList.remove("open");
        });
      }
      if (!e.target.closest(".team-wrap")) {
        const tm = $("#team-menu");
        if (tm && !tm.classList.contains("hidden") && tm.dataset.exiting !== "true") {
          closeOverlayMenu(tm);
        }
      }
      if (!e.target.closest("#usr-batch-btn, #usr-batch-menu")) {
        const ubm = $("#usr-batch-menu");
        if (ubm && !ubm.classList.contains("hidden") && ubm.dataset.exiting !== "true") {
          closeOverlayMenu(ubm);
        }
      }
      if (!e.target.closest(".col-flt-pop, .col-flt-btn")) closeColFilterPop();
      if (!e.target.closest(".mat-sug-pop, [data-mat-sug-input]")) closeMatSuggestPop();
      if (typeof closeOtherOverlayMenus === "function") closeOtherOverlayMenus(e.target);
    });

    // Global Keyboard Shortcuts: Ctrl+K / Cmd+K & Escape
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openCommandPalette();
        return;
      }
      if (e.key === "Escape") {
        if (closeAllFloatingPops()) {
          e.preventDefault();
          return;
        }
        if (document.querySelector(".bui-cmdk-backdrop:not([data-exiting='true'])")) {
          closeCommandPalette();
          return;
        }
        if (document.querySelector("#modal-root .bui-modal-backdrop:not([data-exiting='true']), #modal-root .modal-mask:not([data-exiting='true'])")) {
          closeModal();
          return;
        }
        if (document.querySelector("#drawer-root .bui-drawer-backdrop:not([data-exiting='true'])")) {
          closeDrawer();
        }
      }
    });

    if ($("#team-card")) {
      $("#team-card").setAttribute("aria-haspopup", "menu");
      $("#team-card").setAttribute("aria-expanded", "false");
      $("#team-card").onclick = (e) => {
        e.stopPropagation();
        const tm = $("#team-menu");
        if (!tm) return;
        if (tm.classList.contains("hidden") || tm.dataset.exiting === "true") {
          openOverlayMenu(tm, $("#team-card"), { placement: "top-start" });
        } else {
          closeOverlayMenu(tm);
        }
      };
    }
    if ($("#team-menu")) {
      $("#team-menu").onclick = (e) => {
        const act = e.target.closest("button")?.dataset.act;
        if (!act) return;
        closeOverlayMenu($("#team-menu"));
        if (act === "logout") logout();
        else if (act === "pwd") openPwdModal();
        else if (act === "sap-cred") openSapCredModal();
      };
    }

    if ($("#login-form")) {
      $("#login-form").onsubmit = (e) => {
        e.preventDefault();
        const subBtn = $("#login-form button[type='submit']");
        PMCS.withButtonLock(subBtn, async () => {
          try {
            const res = await api("/api/auth/login", {
              method: "POST",
              skipAuthRedirect: true,
              body: { username: $("#login-user").value.trim(), password: $("#login-pwd").value },
            });
            state.token = res.token;
            state.user = res.user;
            localStorage.setItem("pmcs-token", res.token);
            loadUserPrefs();
            $("#login-wall").classList.add("hidden");
            renderTopbar();
            await refreshShellMeta();
            renderUserCard();
            renderRoute();
            toast(`欢迎回来，${res.user.real_name}`, "ok");
          } catch (err) {
            toast(err.message, "error");
          }
        }, "登录中…");
      };
    }

    window.addEventListener("hashchange", () => {
      closeAllFloatingPops();
      if ($("#drawer-root") && $("#drawer-root").children.length) closeDrawer();
      if ($("#modal-root") && $("#modal-root").children.length) closeModal();
      state.route = (location.hash || "#dashboard").slice(1) || "dashboard";
      renderRoute();
    });

    if (state.token) {
      try {
        const me = await api("/api/auth/me");
        state.user = me.user;
        loadUserPrefs();
        renderTopbar();
        await refreshShellMeta();
        renderUserCard();
        renderRoute();
        return;
      } catch (_) {}
    }
    if ($("#login-wall")) $("#login-wall").classList.remove("hidden");
  }

  Object.assign(PMCS, {
    renderRoute,
    navigate,
    canAccessRoute,
    renderNav,
    renderTopbar,
    syncGlobalLocBar,
    syncTopbarBell,
    syncSapConfig,
    refreshShellMeta,
    openHelpModal,
    openSapCredModal,
    openPwdModal,
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
