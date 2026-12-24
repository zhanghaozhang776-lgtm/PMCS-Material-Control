(() => {
  const PMCS = (window.PMCS = window.PMCS || {});

  const ALL_MODULES = [
    "dashboard",
    "inventory",
    "picking",
    "print-center",
    "rpa-monitor",
    "reservations",
    "sap-picking",
    "unposted",
    "borrows",
    "audit",
    "sync",
    "users",
    "backup",
  ];

  const ICONS = {
    dashboard: '<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="9" rx="2"/><rect x="14" y="3" width="7" height="5" rx="2"/><rect x="14" y="12" width="7" height="9" rx="2"/><rect x="3" y="16" width="7" height="5" rx="2"/></svg>',
    inventory: '<svg class="ic" viewBox="0 0 24 24"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>',
    sapPicking: '<svg class="ic" viewBox="0 0 24 24"><path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="9" y="3" width="6" height="4" rx="1"/><path d="M9 12h6"/><path d="M9 16h4"/></svg>',
    picking: '<svg class="ic" viewBox="0 0 24 24"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>',
    reservations: '<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>',
    unposted: '<svg class="ic" viewBox="0 0 24 24"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>',
    borrows: '<svg class="ic" viewBox="0 0 24 24"><path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>',
    audit: '<svg class="ic" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>',
    sync: '<svg class="ic" viewBox="0 0 24 24"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg>',
    users: '<svg class="ic" viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
    backup: '<svg class="ic" viewBox="0 0 24 24"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/></svg>',
    search: '<svg class="ic" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>',
    collapse: '<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="3"/><path d="M9 3v18"/></svg>',
    chev: '<svg class="ic" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg>',
    chevronDown: '<svg class="ic" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg>',
    chevronRight: '<svg class="ic" viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"/></svg>',
    plus: '<svg class="ic" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
    download: '<svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
    upload: '<svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
    bell: '<svg class="ic" viewBox="0 0 24 24"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>',
    calendar: '<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
    eye: '<svg class="ic" viewBox="0 0 24 24"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>',
    pointer: '<svg class="ic" viewBox="0 0 24 24"><path d="m4 4 7.07 17 2.51-7.39L21 11.07z"/></svg>',
    command: '<svg class="ic" viewBox="0 0 24 24"><path d="M15 6v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3V6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3"/></svg>',
    drawer: '<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M15 3v18"/></svg>',
    check: '<svg class="ic" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>',
    x: '<svg class="ic" viewBox="0 0 24 24"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>',
    alert: '<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>',
    fileText: '<svg class="ic" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><polyline points="10 9 9 9 8 9"/></svg>',
    refresh: '<svg class="ic" viewBox="0 0 24 24"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg>',
    trash: '<svg class="ic" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>',
    edit: '<svg class="ic" viewBox="0 0 24 24"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>',
    help: '<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
    sun: '<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>',
    moon: '<svg class="ic" viewBox="0 0 24 24"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>',
    filter: '<svg class="ic" viewBox="0 0 24 24"><polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/></svg>',
    more: '<svg class="ic" viewBox="0 0 24 24"><circle cx="5" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.6" fill="currentColor" stroke="none"/></svg>',
    bot: '<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="10" rx="2"/><circle cx="12" cy="5" r="2"/><path d="M12 7v4"/><line x1="8" y1="16" x2="8" y2="16"/><line x1="16" y1="16" x2="16" y2="16"/></svg>',
    printer: '<svg class="ic" viewBox="0 0 24 24"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>',
  };

  const ROLE_LABEL = {
    ENGINEER_ADMIN: "物料管理工程师",
    ADMIN: "系统管理员",
    DESIGNER: "研发设计师",
    PM: "项目经理",
    BUYER: "采购员",
    WAREHOUSE: "仓管员",
  };

  const LOC_NAMES = {
    "1001": "1001 · 键合原材料库",
    "1004": "1004 · 湿法清洗原材料库",
    "1010": "1010 · 质检返修库",
    "ALL": "全部存储地点",
  };

  const state = {
    token: localStorage.getItem("pmcs-token") || "",
    user: null,
    route: ((location.hash || "#dashboard").replace(/^#/, "") || "dashboard"),
    storageLoc: "1001",
    projects: [],
    reservedProjects: [],
    kpi: {},
    pickProject: "",
    pickQuery: "",
    pickOnlyStock: true,
    pickOnlyUnposted: false,
    batchCart: new Map(),
    sapDefaults: {
      default_plant: "3300",
      default_storage_loc: "1001",
      plants: ["3300"],
      picking_projects: [],
      picking_orders: [],
      default_movement_type: "261",
      editable_movement_types: ["261", "201", "221", "311"],
      allow_edit_movement_type: true,
      recent_orders: [],
    },
    viewPrefs: {},
  };

  const $ = (s, p = document) => p.querySelector(s);
  const $$ = (s, p = document) => Array.from(p.querySelectorAll(s));
  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const fmt = (n) => {
    const v = Number(n || 0);
    return Number.isInteger(v) ? String(v) : v.toFixed(2).replace(/\.?0+$/, "");
  };

  function userScopeKey(base) {
    const uname = state.user && state.user.username ? String(state.user.username).trim().toLowerCase() : "";
    return uname ? `${base}::${uname}` : "";
  }

  function loadUserPrefs() {
    const pk = userScopeKey("pmcs-view-prefs");
    const lk = userScopeKey("pmcs-loc");
    try {
      state.viewPrefs = pk ? JSON.parse(localStorage.getItem(pk) || "{}") : {};
    } catch (e) {
      state.viewPrefs = {};
    }
    state.storageLoc = (lk && localStorage.getItem(lk)) || "1001";
    if (PMCS.syncGlobalLocBar) PMCS.syncGlobalLocBar();
  }

  function saveUserLoc(loc) {
    state.storageLoc = loc || "1001";
    const lk = userScopeKey("pmcs-loc");
    if (lk) {
      try { localStorage.setItem(lk, state.storageLoc); } catch (e) {}
    }
    if (PMCS.syncGlobalLocBar) PMCS.syncGlobalLocBar();
  }

  function getViewPref(key, fallback = {}) {
    return Object.assign({}, fallback, state.viewPrefs[key] || {});
  }

  function setViewPref(key, patch) {
    state.viewPrefs[key] = Object.assign({}, state.viewPrefs[key] || {}, patch);
    const pk = userScopeKey("pmcs-view-prefs");
    if (pk) {
      try { localStorage.setItem(pk, JSON.stringify(state.viewPrefs)); } catch (e) {}
    }
  }

  // ==================== BoardUI Motion Primitives (PMCS.motion) ====================
  function prefersReducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function animateEnter(el, keyframes, opts = {}) {
    if (!el) return null;
    try { el._buiAnim?.cancel(); } catch (_) {}
    el._buiAnim = null;
    el._buiExiting = false;
    delete el.dataset.exiting;
    if (opts.origin) el.style.transformOrigin = opts.origin;
    if (prefersReducedMotion() || typeof el.animate !== "function") {
      el.style.opacity = "";
      el.style.transform = "";
      el.style.filter = "";
      return null;
    }
    const {
      duration = 200,
      easing = "cubic-bezier(0.22, 1, 0.36, 1)",
      fill = "both",
      clearOnFinish = true,
    } = opts;
    const anim = el.animate(keyframes, { duration, easing, fill });
    el._buiAnim = anim;
    const clear = () => {
      if (el._buiAnim === anim) el._buiAnim = null;
      if (clearOnFinish) {
        try { anim.cancel(); } catch (_) {}
      }
    };
    anim.onfinish = clear;
    anim.oncancel = () => {
      if (el._buiAnim === anim) el._buiAnim = null;
    };
    return anim;
  }

  function cancelExit(el) {
    if (!el) return;
    el._buiExiting = false;
    delete el.dataset.exiting;
    if (el._buiExitTimer) {
      clearTimeout(el._buiExitTimer);
      el._buiExitTimer = null;
    }
    if (el._buiExitAnim) {
      try { el._buiExitAnim.cancel(); } catch (_) {}
      el._buiExitAnim = null;
    }
    if (el._buiAnim) {
      try { el._buiAnim.cancel(); } catch (_) {}
      el._buiAnim = null;
    }
    el._buiExitPromise = null;
    el.classList.remove("leaving", "hidden");
    el.style.pointerEvents = "";
  }

  function animateExitAndRemove(el, keyframes, opts = {}) {
    if (!el) return Promise.resolve();
    if (el._buiExiting || el.dataset.exiting === "true") {
      return el._buiExitPromise || Promise.resolve();
    }
    el._buiExiting = true;
    el.dataset.exiting = "true";
    if (el._buiAnim) {
      try { el._buiAnim.cancel(); } catch (_) {}
      el._buiAnim = null;
    }
    const {
      duration = 180,
      easing = "ease-out",
      onFinish = null,
      hideClass = null,
    } = opts;

    let finished = false;
    const finish = () => {
      if (finished || !el._buiExiting) return;
      finished = true;
      if (el._buiExitTimer) {
        clearTimeout(el._buiExitTimer);
        el._buiExitTimer = null;
      }
      el._buiExiting = false;
      delete el.dataset.exiting;
      if (el._buiExitAnim) {
        try { el._buiExitAnim.cancel(); } catch (_) {}
        el._buiExitAnim = null;
      }
      el._buiExitPromise = null;
      el.classList.remove("leaving");
      el.style.pointerEvents = "";
      if (hideClass) {
        el.classList.add(hideClass);
      } else if (el.isConnected) {
        el.remove();
      }
      if (typeof onFinish === "function") onFinish(el);
    };

    if (prefersReducedMotion() || typeof el.animate !== "function") {
      finish();
      return Promise.resolve();
    }

    el.style.pointerEvents = "none";
    const anim = el.animate(keyframes, { duration, easing, fill: "forwards" });
    el._buiExitAnim = anim;
    const p = new Promise((resolve) => {
      const done = () => {
        finish();
        resolve();
      };
      anim.onfinish = done;
      anim.oncancel = () => {
        if (el._buiExitTimer) {
          clearTimeout(el._buiExitTimer);
          el._buiExitTimer = null;
        }
        resolve();
      };
      el._buiExitTimer = setTimeout(done, duration + 40);
    });
    el._buiExitPromise = p;
    return p;
  }

  function collapseToggle(el, open, opts = {}) {
    if (!el) return;
    const {
      duration = 300,
      easing = "cubic-bezier(0.22, 1, 0.36, 1)",
      onDone = null,
    } = opts;

    const wasRunning = !!el._buiCollapseAnim;
    const prevCs = getComputedStyle(el);
    const curH = el.getBoundingClientRect().height;
    const curOp = parseFloat(prevCs.opacity);
    const curPt = prevCs.paddingTop;
    const curPb = prevCs.paddingBottom;
    const curBb = prevCs.borderBottomWidth;

    if (el._buiCollapseTimer) {
      clearTimeout(el._buiCollapseTimer);
      el._buiCollapseTimer = null;
    }
    if (el._buiCollapseAnim) {
      try { el._buiCollapseAnim.cancel(); } catch (_) {}
      el._buiCollapseAnim = null;
    }

    const resetStyles = () => {
      el.style.height = "";
      el.style.overflow = "";
      el.style.paddingTop = "";
      el.style.paddingBottom = "";
      el.style.borderBottomWidth = "";
      el.style.opacity = "";
      el.style.filter = "";
    };

    if (prefersReducedMotion() || typeof el.animate !== "function") {
      el.classList.toggle("hidden", !open);
      resetStyles();
      if (typeof onDone === "function") onDone();
      return;
    }

    if (open) {
      el.classList.remove("hidden");
      resetStyles();
      const targetCs = getComputedStyle(el);
      const endH = el.getBoundingClientRect().height;
      const endPt = targetCs.paddingTop;
      const endPb = targetCs.paddingBottom;
      const endBb = targetCs.borderBottomWidth;
      const startH = wasRunning ? curH : 0;
      const startOp = wasRunning && Number.isFinite(curOp) ? curOp : 0;
      const startPt = wasRunning ? curPt : "0px";
      const startPb = wasRunning ? curPb : "0px";
      const startBb = wasRunning ? curBb : "0px";

      el.style.overflow = "hidden";
      const anim = el.animate(
        [
          {
            height: `${startH}px`,
            paddingTop: startPt,
            paddingBottom: startPb,
            borderBottomWidth: startBb,
            opacity: startOp,
            filter: startOp < 0.5 ? "blur(4px)" : "blur(0px)",
          },
          {
            height: `${endH}px`,
            paddingTop: endPt,
            paddingBottom: endPb,
            borderBottomWidth: endBb,
            opacity: 1,
            filter: "blur(0px)",
          },
        ],
        { duration, easing, fill: "forwards" }
      );
      el._buiCollapseAnim = anim;
      const finishOpen = () => {
        if (el._buiCollapseAnim !== anim) return;
        el._buiCollapseAnim = null;
        if (el._buiCollapseTimer) {
          clearTimeout(el._buiCollapseTimer);
          el._buiCollapseTimer = null;
        }
        try { anim.cancel(); } catch (_) {}
        resetStyles();
        if (typeof onDone === "function") onDone();
      };
      anim.onfinish = finishOpen;
      el._buiCollapseTimer = setTimeout(finishOpen, duration + 40);
    } else {
      if (el.classList.contains("hidden")) {
        if (typeof onDone === "function") onDone();
        return;
      }
      el.style.overflow = "hidden";
      const anim = el.animate(
        [
          {
            height: `${curH}px`,
            paddingTop: curPt,
            paddingBottom: curPb,
            borderBottomWidth: curBb,
            opacity: Number.isFinite(curOp) ? curOp : 1,
            filter: "blur(0px)",
          },
          {
            height: "0px",
            paddingTop: "0px",
            paddingBottom: "0px",
            borderBottomWidth: "0px",
            opacity: 0,
            filter: "blur(4px)",
          },
        ],
        { duration, easing, fill: "forwards" }
      );
      el._buiCollapseAnim = anim;
      const finishClose = () => {
        if (el._buiCollapseAnim !== anim) return;
        el._buiCollapseAnim = null;
        if (el._buiCollapseTimer) {
          clearTimeout(el._buiCollapseTimer);
          el._buiCollapseTimer = null;
        }
        el.classList.add("hidden");
        try { anim.cancel(); } catch (_) {}
        resetStyles();
        if (typeof onDone === "function") onDone();
      };
      anim.onfinish = finishClose;
      el._buiCollapseTimer = setTimeout(finishClose, duration + 40);
    }
  }

  function flipReflow(container, childrenSelector, mutateFn, opts = {}) {
    const { duration = 300, easing = "cubic-bezier(0.22, 1, 0.36, 1)" } = opts;
    const firstRects = new Map();
    if (container && !prefersReducedMotion()) {
      container.querySelectorAll(childrenSelector).forEach((ch) => {
        firstRects.set(ch, ch.getBoundingClientRect());
      });
    }
    if (typeof mutateFn === "function") mutateFn();
    if (!container || prefersReducedMotion() || typeof Element.prototype.animate !== "function") return;
    container.querySelectorAll(childrenSelector).forEach((ch) => {
      if (ch.dataset.exiting === "true") return;
      const first = firstRects.get(ch);
      if (!first) return;
      const last = ch.getBoundingClientRect();
      const dx = first.left - last.left;
      const dy = first.top - last.top;
      if (Math.abs(dx) > 0.5 || Math.abs(dy) > 0.5) {
        try { ch._buiFlipAnim?.cancel(); } catch (_) {}
        ch._buiFlipAnim = ch.animate(
          [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "translate(0, 0)" }],
          { duration, easing }
        );
      }
    });
  }

  function countUp(el, endVal, opts = {}) {
    if (!el) return;
    const { duration = 320, formatter, fromVal } = opts;
    const target = Number(endVal);
    if (!Number.isFinite(target)) {
      el.textContent = typeof formatter === "function" ? formatter(endVal) : String(endVal ?? "");
      return;
    }
    const fmtFn = typeof formatter === "function" ? formatter : (v) => fmt(v);
    const prevAttr = el.getAttribute("data-prev-val");
    if (prevAttr !== null && Number(prevAttr) === target) {
      return;
    }
    const start =
      fromVal !== undefined && Number.isFinite(Number(fromVal))
        ? Number(fromVal)
        : prevAttr !== null && Number.isFinite(Number(prevAttr))
        ? Number(prevAttr)
        : 0;
    el.setAttribute("data-prev-val", String(target));

    if (el._buiCountRaf) {
      cancelAnimationFrame(el._buiCountRaf);
      el._buiCountRaf = null;
    }

    if (prefersReducedMotion()) {
      el.textContent = fmtFn(target);
      return;
    }

    el.classList.remove("bui-number-fade");
    void el.offsetWidth;
    el.classList.add("bui-number-fade");

    if (start === target) {
      el.textContent = fmtFn(target);
      return;
    }

    const t0 = performance.now();
    const isInt = Number.isInteger(target) && Number.isInteger(start);
    const step = (now) => {
      const p = Math.min(1, (now - t0) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      const cur = start + (target - start) * eased;
      el.textContent = fmtFn(isInt ? Math.round(cur) : Number(cur.toFixed(2)));
      if (p < 1 && el.isConnected) {
        el._buiCountRaf = requestAnimationFrame(step);
      } else {
        el._buiCountRaf = null;
        el.textContent = fmtFn(target);
      }
    };
    el._buiCountRaf = requestAnimationFrame(step);
  }

  function revealStagger(container, itemSelector, opts = {}) {
    if (!container) return;
    const items = Array.from(container.querySelectorAll(itemSelector));
    if (!items.length || prefersReducedMotion() || typeof Element.prototype.animate !== "function") return;
    const {
      stepMs = 35,
      duration = 380,
      y = 10,
      blur = 3,
      easing = "cubic-bezier(0.22, 1, 0.36, 1)",
    } = opts;
    items.forEach((item, i) => {
      const delay = Math.min(i, 12) * stepMs;
      const anim = item.animate(
        [
          { opacity: 0, transform: `translateY(${y}px)`, filter: `blur(${blur}px)` },
          { opacity: 1, transform: "translateY(0)", filter: "blur(0px)" },
        ],
        { duration, delay, easing, fill: "both" }
      );
      anim.onfinish = () => {
        try { anim.cancel(); } catch (_) {}
      };
    });
  }

  const motion = {
    prefersReducedMotion,
    animateEnter,
    animateExitAndRemove,
    cancelExit,
    collapseToggle,
    flipReflow,
    countUp,
    revealStagger,
  };

  // ==================== BoardUI Bottom-End Stacked Toast ====================
  let _toastStackBound = false;
  let _toastStackPaused = false;

  function dismissToast(el) {
    if (!el || el._buiToastDismissed || el.dataset.exiting === "true") return;
    el._buiToastDismissed = true;
    if (el._toastTimer) {
      clearTimeout(el._toastTimer);
      el._toastTimer = null;
    }
    try { el._toastBarAnim?.cancel(); } catch (_) {}
    const box = el.parentElement;
    if (box && el.isConnected) {
      const boxRect = box.getBoundingClientRect();
      const elRect = el.getBoundingClientRect();
      flipReflow(
        box,
        ".toast:not([data-exiting='true'])",
        () => {
          el.style.position = "absolute";
          el.style.top = `${elRect.top - boxRect.top}px`;
          el.style.left = `${elRect.left - boxRect.left}px`;
          el.style.width = `${elRect.width}px`;
        },
        { duration: 300, easing: "cubic-bezier(0.22, 1, 0.36, 1)" }
      );
    }
    animateExitAndRemove(
      el,
      [
        { opacity: 1, transform: "translateY(0) scale(1)", filter: "blur(0px)" },
        { opacity: 0, transform: "translateY(8px) scale(0.96)", filter: "blur(3px)" },
      ],
      { duration: 180, easing: "ease-out" }
    );
  }

  function setToastStackPaused(box, paused) {
    _toastStackPaused = !!paused;
    if (!box) return;
    box.querySelectorAll(".toast:not([data-exiting='true'])").forEach((el) => {
      if (el._buiToastDismissed) return;
      if (_toastStackPaused) {
        if (el._toastTimer) {
          clearTimeout(el._toastTimer);
          el._toastTimer = null;
          el._toastRemaining = Math.max(0, el._toastRemaining - (performance.now() - el._toastStartedAt));
        }
        try { el._toastBarAnim?.pause(); } catch (_) {}
      } else {
        if (!el._toastTimer && el._toastRemaining > 0) {
          el._toastStartedAt = performance.now();
          try { el._toastBarAnim?.play(); } catch (_) {}
          el._toastTimer = setTimeout(() => dismissToast(el), el._toastRemaining);
        }
      }
    });
  }

  function ensureToastStackEvents(box) {
    if (!box || _toastStackBound) return;
    _toastStackBound = true;
    box.addEventListener("pointerenter", () => setToastStackPaused(box, true));
    box.addEventListener("pointerleave", () => {
      if (!box.contains(document.activeElement)) setToastStackPaused(box, false);
    });
    box.addEventListener("focusin", () => setToastStackPaused(box, true));
    box.addEventListener("focusout", (e) => {
      if (!box.contains(e.relatedTarget) && !box.matches(":hover")) setToastStackPaused(box, false);
    });
  }

  function toast(msg, type = "", duration = 3000) {
    const box = $("#toast-box");
    if (!box) return;
    ensureToastStackEvents(box);

    const normType =
      type === "err" || type === "error"
        ? "error"
        : type === "ok" || type === "success"
        ? "ok"
        : type === "warn" || type === "warning"
        ? "warn"
        : "info";

    const iconSvg =
      normType === "ok"
        ? ICONS.check
        : normType === "error" || normType === "warn"
        ? ICONS.alert
        : ICONS.bell;

    // Burst >3 eviction with 180ms animated exit
    const active = Array.from(box.querySelectorAll(".toast:not([data-exiting='true'])"));
    while (active.length >= 3) {
      const oldest = active.shift();
      dismissToast(oldest);
    }

    const el = document.createElement("div");
    el.className = "toast bui-toast toast-" + normType;
    el.setAttribute("role", normType === "error" ? "alert" : "status");
    el.innerHTML = `
      <span class="bui-toast-icon" aria-hidden="true">${iconSvg}</span>
      <div class="bui-toast-body"></div>
      <button type="button" class="bui-toast-close" aria-label="关闭">${ICONS.x}</button>
      <span class="bui-toast-bar" aria-hidden="true"></span>`;
    el.querySelector(".bui-toast-body").textContent = String(msg ?? "");
    el.querySelector(".bui-toast-close").onclick = () => dismissToast(el);

    flipReflow(
      box,
      ".toast:not([data-exiting='true'])",
      () => box.appendChild(el),
      { duration: 300, easing: "cubic-bezier(0.22, 1, 0.36, 1)" }
    );

    animateEnter(
      el,
      [
        { opacity: 0, transform: "translateY(12px) scale(0.97)", filter: "blur(4px)" },
        { opacity: 1, transform: "translateY(0) scale(1)", filter: "blur(0px)" },
      ],
      { duration: 250, easing: "ease-out" }
    );

    const barEl = el.querySelector(".bui-toast-bar");
    el._toastRemaining = duration;
    el._toastStartedAt = performance.now();
    if (barEl && !prefersReducedMotion() && typeof barEl.animate === "function") {
      el._toastBarAnim = barEl.animate(
        [{ transform: "scaleX(1)" }, { transform: "scaleX(0)" }],
        { duration, easing: "linear", fill: "forwards" }
      );
      if (_toastStackPaused) el._toastBarAnim.pause();
    }
    if (!_toastStackPaused) {
      el._toastTimer = setTimeout(() => dismissToast(el), duration);
    }
  }

  async function api(url, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (state.token) headers["Authorization"] = "Bearer " + state.token;
    const fetchOpts = Object.assign({}, opts, { headers });
    if (fetchOpts.body && !(fetchOpts.body instanceof FormData) && typeof fetchOpts.body === "object") {
      headers["Content-Type"] = "application/json";
      fetchOpts.body = JSON.stringify(fetchOpts.body);
    }
    const res = await fetch(url, fetchOpts);
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) {
      if (!opts.skipAuthRedirect) {
        if (state.token) logout(false);
        throw new Error(typeof data.detail === "string" ? data.detail : "登录已过期，请重新登录");
      }
      const err = new Error(typeof data.detail === "string" ? data.detail : data.detail?.message || "用户名或密码错误");
      err.status = 401;
      err.payload = data.detail;
      throw err;
    }
    if (!res.ok) {
      const err = new Error(typeof data.detail === "string" ? data.detail : data.detail?.message || "请求失败");
      err.status = res.status;
      err.payload = data.detail;
      throw err;
    }
    return data;
  }

  function isAdmin() {
    return !!(state.user && ["ENGINEER_ADMIN", "ADMIN"].includes(state.user.role));
  }

  function hasPerm(mod) {
    if (!state.user) return false;
    if (isAdmin()) return true;
    const perms = state.user.permissions;
    if (Array.isArray(perms)) return perms.includes(mod);
    return ["inventory", "picking", "print-center"].includes(mod);
  }

  function canAccessRoute(route) {
    if (route === "unposted" || route === "sap-picking") {
      return hasPerm("unposted") || hasPerm("sap-picking");
    }
    return hasPerm(route);
  }

  function getDefaultRoute() {
    const order = [
      "dashboard",
      "inventory",
      "picking",
      "print-center",
      "rpa-monitor",
      "reservations",
      "sap-picking",
      "unposted",
      "borrows",
      "audit",
      "sync",
      "users",
      "backup",
    ];
    return order.find((m) => hasPerm(m)) || "inventory";
  }

  function setCrumbs(title, section = "") {
    document.title = `${title} · PMCS 物料管控`;
    const el = $("#topbar-crumbs");
    if (!el) return;
    if (section) {
      el.innerHTML = `<span>PMCS</span><span class="crumb-sep">/</span><span>${esc(section)}</span><span class="crumb-sep">/</span><span class="crumb-cur">${esc(title)}</span>`;
    } else {
      el.innerHTML = `<span>PMCS</span><span class="crumb-sep">/</span><span class="crumb-cur">${esc(title)}</span>`;
    }
  }

  // ==================== BoardUI Theme & Click-Origin Circular Reveal ====================
  let _themeVtSeq = 0;
  let _activeThemeVt = null;

  function getThemeMode() {
    return document.documentElement.classList.contains("dark") || document.documentElement.dataset.theme === "dark"
      ? "dark"
      : "light";
  }

  function syncThemeDom(isDark) {
    const mode = isDark ? "dark" : "light";
    document.documentElement.classList.toggle("dark", isDark);
    document.documentElement.dataset.theme = mode;
    try {
      localStorage.setItem("pmcs-theme", mode);
      localStorage.setItem("boardui:theme", mode);
    } catch (e) {}
    const tog = $("#theme-toggle");
    if (tog && tog.checked !== isDark) tog.checked = isDark;
    const lbl = $("#theme-lbl");
    if (lbl) lbl.textContent = isDark ? "深色模式" : "浅色模式";
  }

  function createBlurCircleMask() {
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><defs><filter id="b"><feGaussianBlur stdDeviation="2"/></filter></defs><circle cx="50" cy="50" r="42" fill="white" filter="url(#b)"/></svg>`;
    return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
  }

  function applyThemeWithTransition(isDark, sourceEvent) {
    if (prefersReducedMotion() || typeof document.startViewTransition !== "function") {
      syncThemeDom(isDark);
      return;
    }

    if (_activeThemeVt && typeof _activeThemeVt.skipTransition === "function") {
      try { _activeThemeVt.skipTransition(); } catch (_) {}
      _activeThemeVt = null;
    }

    let x = window.innerWidth / 2;
    let y = window.innerHeight / 2;
    if (sourceEvent && typeof sourceEvent.clientX === "number" && (sourceEvent.clientX !== 0 || sourceEvent.clientY !== 0)) {
      x = sourceEvent.clientX;
      y = sourceEvent.clientY;
    } else {
      const sw = $("#theme-switch") || $("#theme-toggle");
      if (sw) {
        const rect = sw.getBoundingClientRect();
        x = rect.left + rect.width / 2;
        y = rect.top + rect.height / 2;
      }
    }

    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const radius = Math.hypot(Math.max(x, vw - x), Math.max(y, vh - y));
    const finalSize = Math.ceil(radius * 2.5);
    const finalX = x - finalSize / 2;
    const finalY = y - finalSize / 2;
    const maskUrl = createBlurCircleMask();

    const styleId = "boardui-theme-transition-style";
    let styleEl = document.getElementById(styleId);
    if (styleEl) styleEl.remove();
    styleEl = document.createElement("style");
    styleEl.id = styleId;
    styleEl.textContent = `
      ::view-transition-new(root) {
        mask-image: ${maskUrl};
        -webkit-mask-image: ${maskUrl};
        mask-repeat: no-repeat;
        -webkit-mask-repeat: no-repeat;
        mask-position: ${x}px ${y}px;
        -webkit-mask-position: ${x}px ${y}px;
        mask-size: 0px 0px;
        -webkit-mask-size: 0px 0px;
        animation: buiThemeReveal 820ms cubic-bezier(0.16, 1, 0.3, 1) forwards;
      }
      @keyframes buiThemeReveal {
        from {
          mask-position: ${x}px ${y}px;
          -webkit-mask-position: ${x}px ${y}px;
          mask-size: 0px 0px;
          -webkit-mask-size: 0px 0px;
        }
        to {
          mask-position: ${finalX}px ${finalY}px;
          -webkit-mask-position: ${finalX}px ${finalY}px;
          mask-size: ${finalSize}px ${finalSize}px;
          -webkit-mask-size: ${finalSize}px ${finalSize}px;
        }
      }
    `;
    document.head.appendChild(styleEl);

    const seq = ++_themeVtSeq;
    document.documentElement.classList.add("theme-transitioning");
    const vt = document.startViewTransition(() => {
      syncThemeDom(isDark);
    });
    _activeThemeVt = vt;

    const cleanup = () => {
      if (seq !== _themeVtSeq) return;
      _activeThemeVt = null;
      document.documentElement.classList.remove("theme-transitioning");
      const el = document.getElementById(styleId);
      if (el) el.remove();
      syncThemeDom(getThemeMode() === "dark");
    };
    if (vt && vt.finished) vt.finished.then(cleanup, cleanup);
    else setTimeout(cleanup, 900);
  }

  function initTheme() {
    const isDark = getThemeMode() === "dark";
    syncThemeDom(isDark);
    const tog = $("#theme-toggle");
    if (tog) {
      let lastClickEv = null;
      const sw = $("#theme-switch") || tog;
      sw.addEventListener("pointerdown", (e) => {
        lastClickEv = e && (e.clientX !== 0 || e.clientY !== 0) ? e : null;
      });
      tog.addEventListener("keydown", () => {
        lastClickEv = null;
      });
      tog.onchange = (e) => {
        const ev = lastClickEv;
        lastClickEv = null;
        applyThemeWithTransition(!!e.target.checked, ev);
      };
    }
  }

  async function withButtonLock(btn, asyncFn, loadingText = "处理中…") {
    if (!btn) return await asyncFn();
    if (btn.disabled || btn.dataset.pmcsLock === "1") return;
    const origHtml = btn.innerHTML;
    const origDisabled = btn.disabled;
    btn.dataset.pmcsLock = "1";
    btn.disabled = true;
    btn.classList.add("is-loading");
    if (loadingText) btn.textContent = loadingText;
    try {
      return await asyncFn();
    } finally {
      delete btn.dataset.pmcsLock;
      if (btn.isConnected) {
        btn.innerHTML = origHtml;
        btn.disabled = origDisabled;
        btn.classList.remove("is-loading");
      }
    }
  }

  function logout(showMsg = true) {
    if (PMCS.views && typeof PMCS.views.stopRpaMonitorTimer === "function") {
      PMCS.views.stopRpaMonitorTimer();
    }
    if (PMCS.ui && typeof PMCS.ui.closeAllFloatingPops === "function") {
      PMCS.ui.closeAllFloatingPops();
    }
    if (PMCS.ui && typeof PMCS.ui.closeDrawer === "function") PMCS.ui.closeDrawer();
    if (PMCS.ui && typeof PMCS.ui.closeModal === "function") PMCS.ui.closeModal();

    state.token = "";
    state.user = null;
    state.kpi = null;
    state.projects = [];
    state.reservedProjects = [];
    state.pickProject = "";
    state.sapDefaults = {
      default_plant: "3300",
      default_storage_loc: "1001",
      plants: ["3300"],
      picking_projects: [],
      picking_orders: [],
      default_movement_type: "261",
      editable_movement_types: ["261", "201", "221", "311"],
      allow_edit_movement_type: true,
      recent_orders: [],
    };
    state.viewPrefs = {};
    state.storageLoc = "1001";
    state.pickQuery = "";
    state.batchCart.clear();
    localStorage.removeItem("pmcs-token");
    if ($("#main")) $("#main").innerHTML = "";
    if ($("#login-wall")) $("#login-wall").classList.remove("hidden");
    if (showMsg) toast("已退出登录");
  }

  function _parseDispositionFilename(disp, fallback = "download") {
    if (!disp) return fallback;
    const mStar = /filename\*\s*=\s*UTF-8''([^;\r\n]+)/i.exec(disp);
    if (mStar && mStar[1]) {
      try { return decodeURIComponent(mStar[1].trim().replace(/^"|"$/g, "")); } catch (_) {}
    }
    const mBasic = /filename\s*=\s*"?([^";\r\n]+)"?/i.exec(disp);
    if (mBasic && mBasic[1]) return mBasic[1].trim();
    return fallback;
  }

  async function _fetchAuthedBlob(url) {
    const headers = {};
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    const resp = await fetch(url, { headers });
    if (resp.status === 401) {
      logout(false);
      throw new Error("登录状态已失效，请重新登录");
    }
    if (!resp.ok) {
      let msg = `请求失败 (${resp.status})`;
      try {
        const j = await resp.json();
        if (j && j.detail) msg = String(j.detail);
      } catch (_) {}
      throw new Error(msg);
    }
    const blob = await resp.blob();
    const disp = resp.headers.get("content-disposition") || "";
    return { blob, disp };
  }

  async function downloadAuthedFile(url, fallbackName = "download") {
    const { blob, disp } = await _fetchAuthedBlob(url);
    const fname = _parseDispositionFilename(disp, fallbackName);
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 60000);
  }

  async function openAuthedFile(url, fallbackName = "preview.pdf") {
    const preWin = window.open("about:blank", "_blank");
    if (preWin) {
      try {
        preWin.document.title = `正在加载 ${fallbackName}…`;
      } catch (_) {}
    }
    let blob;
    try {
      const res = await _fetchAuthedBlob(url);
      blob = res.blob;
    } catch (err) {
      if (preWin && !preWin.closed) preWin.close();
      throw err;
    }
    const viewBlob = blob.type ? blob : new Blob([blob], { type: "application/pdf" });
    const objUrl = URL.createObjectURL(viewBlob);
    if (preWin && !preWin.closed) {
      preWin.location.href = objUrl;
    } else {
      const win = window.open(objUrl, "_blank");
      if (!win) {
        toast("浏览器拦截了预览弹窗，请允许本站点弹出窗口，或点击右侧下载按钮", "warn");
      }
    }
    setTimeout(() => URL.revokeObjectURL(objUrl), 300000);
  }

  async function loadAuthedImg(imgEl, url, onError) {
    if (!imgEl || !url) return;
    try {
      const { blob } = await _fetchAuthedBlob(url);
      const objUrl = URL.createObjectURL(blob);
      imgEl.onload = () => setTimeout(() => URL.revokeObjectURL(objUrl), 60000);
      imgEl.src = objUrl;
    } catch (_) {
      if (typeof onError === "function") onError();
      else {
        imgEl.style.display = "none";
        if (imgEl.nextElementSibling) imgEl.nextElementSibling.classList.remove("hidden");
      }
    }
  }

  document.addEventListener("click", (ev) => {
    const el = ev.target && ev.target.closest ? ev.target.closest("[data-auth-href]") : null;
    if (!el) return;
    ev.preventDefault();
    const url = el.getAttribute("data-auth-href");
    if (!url) return;
    const mode = el.getAttribute("data-auth-mode") || "download";
    const name = el.getAttribute("data-auth-name") || "download";
    const fn = mode === "open" ? openAuthedFile : downloadAuthedFile;
    fn(url, name).catch((err) => toast(err.message || "文件获取失败", "error"));
  });

  Object.assign(PMCS, {
    state,
    ICONS,
    ROLE_LABEL,
    LOC_NAMES,
    ALL_MODULES,
    $,
    $$,
    esc,
    fmt,
    api,
    toast,
    isAdmin,
    hasPerm,
    canAccessRoute,
    getDefaultRoute,
    loadUserPrefs,
    saveUserLoc,
    getViewPref,
    setViewPref,
    setCrumbs,
    initTheme,
    applyThemeWithTransition,
    getThemeMode,
    withButtonLock,
    downloadAuthedFile,
    openAuthedFile,
    loadAuthedImg,
    logout,
    motion,
    views: PMCS.views || {},
    ops: PMCS.ops || {},
    ui: PMCS.ui || {},
  });
})();
